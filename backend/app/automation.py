import asyncio
import logging
import re
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import (
    Locator,
    Page,
    Error,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import SessionLocal
from app.models import AutomationJob, CaseEvent, CaseRecord, OrderDocument

logger = logging.getLogger(__name__)
PORTAL_URL = "https://services.ecourts.gov.in/ecourtindia_v6/?code=english&lang=English"
PORTAL_HOST = "services.ecourts.gov.in"
MAX_PDF_BYTES = 25 * 1024 * 1024


def _require_windows_proactor_loop() -> None:
    if sys.platform == "win32" and not isinstance(
        asyncio.get_running_loop(), asyncio.ProactorEventLoop
    ):
        raise RuntimeError(
            "Playwright requires a Windows Proactor event loop. "
            "Start the API with `python -m app.serve`."
        )


@dataclass
class CaptchaSession:
    answer: asyncio.Future[str]
    token: uuid.UUID


captcha_sessions: dict[uuid.UUID, CaptchaSession] = {}
CAPTCHA_WAIT_SECONDS = 300


async def _set_job(job_id: uuid.UUID, status: str, *, error: str | None = None,
                   case_id: uuid.UUID | None = None) -> None:
    async with SessionLocal() as db:
        job = await db.get(AutomationJob, job_id)
        if job is not None:
            job.status = status
            job.error = error
            if case_id is not None:
                job.case_id = case_id
            await db.commit()


async def _find_input(page: Page, selector: str, label: str) -> Locator:
    locator = page.locator(selector).first
    if await locator.count() == 0:
        raise RuntimeError(f"The eCourts page no longer exposes the expected {label} field.")
    return locator


async def _find_textbox(page: Page, accessible_name: str, selector: str, label: str) -> Locator:
    locator = page.get_by_role("textbox", name=re.compile(accessible_name, re.I)).first
    if await locator.count() == 0:
        return await _find_input(page, selector, label)
    return locator


async def _capture_captcha(page: Page, image: Locator, destination: Path) -> None:
    await image.wait_for(state="visible", timeout=20000)
    await image.scroll_into_view_if_needed(timeout=10000)
    await image.evaluate("(element) => element.decode()")
    box = await image.bounding_box()
    if box is None or box["width"] <= 0 or box["height"] <= 0:
        raise RuntimeError("The official portal's CAPTCHA image is not visible.")

    last_timeout: PlaywrightTimeoutError | None = None
    for attempt in range(2):
        try:
            await image.screenshot(
                path=str(destination),
                timeout=15000,
                animations="disabled",
            )
            if destination.is_file() and destination.stat().st_size:
                return
            raise RuntimeError("The CAPTCHA screenshot was empty.")
        except PlaywrightTimeoutError as exc:
            last_timeout = exc
            logger.warning(
                "CAPTCHA element screenshot timed out (attempt %s); trying again",
                attempt + 1,
            )
            if attempt == 0:
                await page.wait_for_timeout(300)

    try:
        box = await image.bounding_box()
        if box is None or box["width"] <= 0 or box["height"] <= 0:
            raise RuntimeError("The official portal's CAPTCHA image is no longer visible.")
        await page.screenshot(
            path=str(destination),
            clip=box,
            timeout=15000,
            animations="disabled",
        )
        if destination.is_file() and destination.stat().st_size:
            logger.warning("CAPTCHA captured using the page-level screenshot fallback")
            return
        raise RuntimeError("The CAPTCHA screenshot was empty.")
    except PlaywrightTimeoutError as exc:
        raise RuntimeError(
            "The CAPTCHA image could not be captured after retries. Please start a new search."
        ) from (last_timeout or exc)


def _captcha_rejection_message(body_text: str) -> str | None:
    rejection = re.compile(
        r"(?:captcha.{0,40}(?:invalid|wrong|incorrect|expired|mismatch|does not match)"
        r"|(?:invalid|wrong|incorrect|expired).{0,40}captcha"
        r"|(?:please\s+)?enter\s+(?:a\s+)?valid\s+captcha)",
        re.I,
    )
    for line in body_text.splitlines():
        message = re.sub(r"\s+", " ", line).strip()
        if rejection.search(message):
            return message[:300]
    return None


async def _page_details(page: Page) -> tuple[str, str, str, dict[str, str], list[dict[str, str]]]:
    details: dict[str, str] = {}
    events: list[dict[str, str]] = []
    tables = page.locator("table")
    for table_index in range(await tables.count()):
        table = tables.nth(table_index)
        rows = table.locator("tr")
        row_count = await rows.count()
        first_row = rows.nth(0) if row_count else None
        has_header = bool(first_row and await first_row.locator("th").count())
        headings = (
            [text.strip().lower() for text in await first_row.locator("th, td").all_inner_texts()]
            if first_row
            else []
        )
        is_history = has_header and any(
            word in " ".join(headings) for word in ("business", "hearing", "purpose", "date")
        )
        for row_index in range(row_count):
            cells = [text.strip() for text in await rows.nth(row_index).locator("th, td").all_inner_texts()]
            cells = [re.sub(r"\s+", " ", cell) for cell in cells if cell.strip()]
            if len(cells) >= 2 and not is_history:
                details[cells[0].rstrip(":")] = " ".join(cells[1:])
            elif len(cells) >= 2 and is_history and row_index > 0:
                events.append({"event_date": cells[0], "description": " | ".join(cells[1:])})

    def find_value(*labels: str) -> str:
        for key, value in details.items():
            if any(label in key.lower() for label in labels):
                return value
        return ""

    title = find_value("case title", "petitioner", "plaintiff", "appellant")
    respondent = find_value("respondent", "defendant")
    if title and respondent and respondent not in title:
        title = f"{title} vs {respondent}"
    title = title or (await page.title()).strip()
    status = find_value("case status", "status")
    court = find_value("court")
    return title[:500], status[:200], court[:500], details, events


async def _save_documents(page: Page, case: CaseRecord, job_id: uuid.UUID) -> None:
    links = page.locator("a[href]")
    orders_dir = settings.storage_path / "orders"
    orders_dir.mkdir(parents=True, exist_ok=True)
    saved = 0
    existing_urls = {document.source_url for document in case.documents}
    for index in range(await links.count()):
        link = links.nth(index)
        href = await link.get_attribute("href")
        if not href or ".pdf" not in href.lower() or saved >= 10:
            continue
        absolute_url = await link.evaluate("(element) => element.href")
        parsed = urlparse(absolute_url)
        if parsed.scheme != "https" or parsed.hostname != PORTAL_HOST or absolute_url in existing_urls:
            continue
        response = await page.request.get(absolute_url, timeout=30000)
        if not response.ok or urlparse(response.url).hostname != PORTAL_HOST:
            continue
        content_type = response.headers.get("content-type", "").lower()
        content_length = response.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > MAX_PDF_BYTES:
            logger.warning("Skipping oversized document linked from job %s", job_id)
            continue
        body = await response.body()
        if "pdf" not in content_type and not body.startswith(b"%PDF-"):
            continue
        if len(body) > MAX_PDF_BYTES:
            logger.warning("Skipping oversized document linked from job %s", job_id)
            continue
        filename = f"{job_id}-{saved + 1}.pdf"
        destination = orders_dir / filename
        destination.write_bytes(body)
        title = (await link.inner_text()).strip() or "Order or judgment"
        case.documents.append(
            OrderDocument(
                title=title[:500],
                source_url=absolute_url,
                local_path=str(destination),
            )
        )
        existing_urls.add(absolute_url)
        saved += 1


async def run_search(job_id: uuid.UUID, cnr: str) -> None:
    captcha_path = settings.storage_path / "captchas" / f"{job_id}.png"
    temporary_captcha_path = captcha_path.with_suffix(".tmp.png")
    browser = None
    try:
        _require_windows_proactor_loop()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            captcha_path.parent.mkdir(parents=True, exist_ok=True)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + CAPTCHA_WAIT_SECONDS
            retry_message = None
            while True:
                await page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
                cnr_input = await _find_textbox(
                    page,
                    r"Enter 16 digit CNR number",
                    'input[name*="cnr" i], input[id*="cnr" i], input[placeholder*="CNR" i]',
                    "CNR",
                )
                captcha_input = await _find_textbox(
                    page,
                    r"Enter Captcha",
                    'input[name*="captcha" i], input[id*="captcha" i]',
                    "CAPTCHA",
                )
                captcha_image = page.locator('img[src*="securimage_show.php"]').first
                if await captcha_image.count() == 0:
                    raise RuntimeError("The official portal's CAPTCHA image was not found.")
                await cnr_input.fill(cnr)
                await _capture_captcha(page, captcha_image, temporary_captcha_path)
                temporary_captcha_path.replace(captcha_path)

                future = loop.create_future()
                token = uuid.uuid4()
                captcha_sessions[job_id] = CaptchaSession(answer=future, token=token)
                await _set_job(job_id, "waiting_for_captcha", error=retry_message)
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                answer = await asyncio.wait_for(future, timeout=remaining)
                await _set_job(job_id, "running")

                await captcha_input.fill(answer)
                search_button = page.get_by_role(
                    "button", name=re.compile(r"Search case by CNR number", re.I)
                ).first
                if await search_button.count() == 0:
                    search_button = page.get_by_role(
                        "button", name=re.compile(r"^\s*search\s*$", re.I)
                    ).first
                if await search_button.count():
                    await search_button.click()
                else:
                    submit = page.locator('input[type="submit"], button[type="submit"]').first
                    if await submit.count() == 0:
                        raise RuntimeError("The official portal's Search button was not found.")
                    await submit.click()
                try:
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    await page.wait_for_timeout(1500)

                body_text = await page.locator("body").inner_text()
                rejection = _captcha_rejection_message(body_text)
                if rejection is None:
                    break
                captcha_sessions.pop(job_id, None)
                retry_message = (
                    f'The portal rejected the CAPTCHA ("{rejection}"). '
                    "A fresh CAPTCHA is ready; enter it to retry."
                )
                deadline = loop.time() + CAPTCHA_WAIT_SECONDS

            title, status, court, details, events = await _page_details(page)
            if len(body_text.strip()) < 80:
                response_excerpt = re.sub(r"\s+", " ", body_text).strip()[:300]
                raise RuntimeError(
                    "The portal returned no usable case details"
                    + (f": {response_excerpt}" if response_excerpt else " for this CNR.")
                )

            async with SessionLocal() as db:
                case = await db.scalar(
                    select(CaseRecord)
                    .where(CaseRecord.cnr == cnr)
                    .options(selectinload(CaseRecord.events), selectinload(CaseRecord.documents))
                )
                if case is None:
                    case = CaseRecord(cnr=cnr, events=[], documents=[])
                    db.add(case)
                    await db.flush()
                case.title = title
                case.status = status
                case.court = court
                case.details = details
                case.last_fetched_at = datetime.now(timezone.utc)
                case.events = [
                    CaseEvent(position=index, event_date=event["event_date"], description=event["description"])
                    for index, event in enumerate(events)
                ]
                await _save_documents(page, case, job_id)
                await db.flush()
                case_id = case.id
                job = await db.get(AutomationJob, job_id)
                if job is not None:
                    job.status = "completed"
                    job.error = None
                    job.case_id = case_id
                await db.commit()
    except asyncio.TimeoutError:
        await _set_job(
            job_id,
            "failed",
            error="Timed out waiting for CAPTCHA entry. Start a new search to receive a fresh challenge.",
        )
    except Exception as exc:
        logger.exception("eCourts search job %s failed", job_id)
        await _set_job(job_id, "failed", error=str(exc)[:1000])
    finally:
        captcha_sessions.pop(job_id, None)
        temporary_captcha_path.unlink(missing_ok=True)
        captcha_path.unlink(missing_ok=True)
        if browser is not None:
            try:
                await browser.close()
            except Error:
                logger.warning("Browser cleanup failed for eCourts search job %s", job_id, exc_info=True)


async def run_search_background(job_id: uuid.UUID, cnr: str) -> None:
    try:
        await run_search(job_id, cnr)
    except Exception as exc:
        logger.exception("Unhandled eCourts background job failure for %s", job_id)
        try:
            await _set_job(job_id, "failed", error=str(exc)[:1000])
        except Exception:
            logger.exception("Could not save failure status for eCourts job %s", job_id)


def get_captcha_token(job_id: uuid.UUID) -> uuid.UUID | None:
    session = captcha_sessions.get(job_id)
    return session.token if session is not None and not session.answer.done() else None


async def submit_captcha(job_id: uuid.UUID, answer: str, token: uuid.UUID) -> bool:
    session = captcha_sessions.get(job_id)
    if session is None or session.token != token or session.answer.done():
        return False
    session.answer.set_result(answer)
    return True
