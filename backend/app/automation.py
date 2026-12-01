import asyncio
import base64
import logging
import re
import socket
import sys
import traceback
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import SessionLocal
from app.models import AutomationJob, CaseEvent, CaseRecord, OrderDocument

logger = logging.getLogger(__name__)
PORTAL_URL = "https://services.ecourts.gov.in/ecourtindia_v6/?code=english&lang=English"
PORTAL_HOST = "services.ecourts.gov.in"
MAX_PDF_BYTES = 25 * 1024 * 1024
CAPTCHA_CONTAINER_SELECTOR = "#div_captcha_cnr"
CAPTCHA_IMAGE_SELECTOR = (
    f'{CAPTCHA_CONTAINER_SELECTOR} img[src*="securimage_show.php"]:visible'
)
CASE_DETAIL_LABELS = {
    "case number",
    "case status",
    "case title",
    "case type",
    "cnr number",
    "court",
    "court name",
    "date of filing",
    "decision date",
    "district",
    "filing number",
    "first hearing date",
    "petitioner",
    "registration number",
    "respondent",
}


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
    answer: asyncio.Future[str | None]
    token: uuid.UUID


captcha_sessions: dict[uuid.UUID, CaptchaSession] = {}
CAPTCHA_WAIT_SECONDS = 300


class SearchFailure(Exception):
    def __init__(self, message: str, category: str) -> None:
        super().__init__(message)
        self.category = category


async def _set_job(
    job_id: uuid.UUID,
    status: str,
    *,
    error: str | None = None,
    error_category: str | None = None,
    technical_error: str | None = None,
    progress: int | None = None,
    case_id: uuid.UUID | None = None,
) -> None:
    async with SessionLocal() as db:
        job = await db.get(AutomationJob, job_id)
        if job is not None:
            job.status = status
            job.error = error
            job.error_category = error_category
            job.technical_error = technical_error
            if progress is not None:
                job.progress = progress
            if case_id is not None:
                job.case_id = case_id
            if status in {"completed", "failed"}:
                job.finished_at = datetime.now(timezone.utc)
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


async def _find_captcha_input(page: Page) -> Locator:
    locator = page.locator(
        f'{CAPTCHA_CONTAINER_SELECTOR} input[placeholder*="Captcha" i]:visible, '
        f'{CAPTCHA_CONTAINER_SELECTOR} input[name*="captcha" i]:visible, '
        f'{CAPTCHA_CONTAINER_SELECTOR} input[id*="captcha" i]:visible'
    ).first
    if await locator.count() == 0:
        return await _find_textbox(
            page,
            r"Enter Captcha",
            'input[name*="captcha" i], input[id*="captcha" i]',
            "CAPTCHA",
        )
    return locator


async def _capture_captcha(page: Page, destination: Path) -> None:
    last_error: Error | None = None
    for attempt in range(3):
        try:
            await page.wait_for_function(
                """() => {
                    const images = Array.from(document.querySelectorAll(
                        '#div_captcha_cnr img[src*="securimage_show.php"]'
                    )).filter(image => {
                        const box = image.getBoundingClientRect();
                        const style = getComputedStyle(image);
                        return image.isConnected && style.display !== "none"
                            && style.visibility !== "hidden" && box.width > 0 && box.height > 0;
                    });
                    const image = images[images.length - 1];
                    return Boolean(image && image.complete && image.naturalWidth > 0
                        && image.naturalHeight > 0);
                }""",
                timeout=8000,
            )
            image = page.locator(CAPTCHA_IMAGE_SELECTOR).last
            await image.wait_for(state="visible", timeout=5000)
            capture = await image.evaluate(
                """element => {
                    if (!element.isConnected || !element.complete
                        || element.naturalWidth <= 0 || element.naturalHeight <= 0) {
                        return null;
                    }
                    const canvas = document.createElement("canvas");
                    canvas.width = element.naturalWidth;
                    canvas.height = element.naturalHeight;
                    const context = canvas.getContext("2d");
                    if (!context) return null;
                    context.drawImage(element, 0, 0);
                    return {
                        src: element.currentSrc || element.src,
                        naturalWidth: element.naturalWidth,
                        naturalHeight: element.naturalHeight,
                        png: canvas.toDataURL("image/png").split(",", 2)[1]
                    };
                }"""
            )
            if not isinstance(capture, dict) or not capture.get("src"):
                logger.warning("Latest CAPTCHA image was not ready for capture")
            else:
                try:
                    image_bytes = base64.b64decode(capture.get("png", ""), validate=True)
                except (ValueError, TypeError):
                    image_bytes = b""
                if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                    destination.write_bytes(image_bytes)
                    return
                logger.warning("Latest CAPTCHA image could not be encoded")
        except Error as exc:
            last_error = exc
            logger.warning(
                "CAPTCHA image changed during capture (attempt %s): %s",
                attempt + 1,
                exc,
            )

        destination.unlink(missing_ok=True)
        if attempt < 2:
            await page.wait_for_timeout(300)

    failure = SearchFailure(
        "The portal's CAPTCHA image kept refreshing or could not be loaded. "
        "Start a new search to request a fresh challenge.",
        "captcha_image_error",
    )
    raise failure from last_error


async def _refresh_portal_captcha(page: Page) -> None:
    try:
        image = page.locator(CAPTCHA_IMAGE_SELECTOR).last
        await image.wait_for(state="visible", timeout=5000)
        old_source = await image.get_attribute("src")
        if not old_source:
            raise SearchFailure(
                "The current portal CAPTCHA image could not be identified.",
                "captcha_refresh_error",
            )

        refresh_button = page.locator(
            f'{CAPTCHA_CONTAINER_SELECTOR} a[title="Refresh Image"]'
        ).first
        if await refresh_button.count() == 0:
            raise SearchFailure(
                "The official portal did not provide a CAPTCHA refresh control.",
                "captcha_refresh_error",
            )
        await refresh_button.click(timeout=10000)
        await page.wait_for_function(
            """previousSource => {
                const images = Array.from(document.querySelectorAll(
                    '#div_captcha_cnr img[src*="securimage_show.php"]'
                )).filter(image => {
                    const box = image.getBoundingClientRect();
                    const style = getComputedStyle(image);
                    return image.isConnected && style.display !== "none"
                        && style.visibility !== "hidden" && box.width > 0 && box.height > 0;
                });
                const image = images[images.length - 1];
                return Boolean(image
                    && image.getAttribute("src") !== previousSource
                    && image.complete && image.naturalWidth > 0 && image.naturalHeight > 0);
            }""",
            arg=old_source,
            timeout=20000,
            polling=250,
        )
    except SearchFailure:
        raise
    except Error as exc:
        raise SearchFailure(
            "The official portal could not refresh the CAPTCHA. The current challenge "
            "remains available; try again or start a new search.",
            "captcha_refresh_error",
        ) from exc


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


def _invalid_cnr_message(body_text: str) -> str | None:
    rejection = re.compile(
        r"(?:invalid\s+(?:16\s*digit\s*)?CNR|CNR\s+(?:number\s+)?not\s+found"
        r"|no\s+(?:case|record|data)\s+found|record\s+not\s+found)",
        re.I,
    )
    for line in body_text.splitlines():
        message = re.sub(r"\s+", " ", line).strip()
        if rejection.search(message):
            return message[:300]
    return None


async def _wait_for_case_response(page: Page, cnr: str) -> None:
    try:
        await page.wait_for_function(
            """expectedCnr => {
                const normalize = value => (value || "").replace(/\\s+/g, " ").trim();
                const rows = Array.from(document.querySelectorAll("table tr"));
                const labels = new Set(rows.map(row =>
                    normalize(row.querySelector("th, td")?.innerText).toLowerCase()
                ).filter(label =>
                    /^(case number|case status|case title|case type|cnr number|court|court name|date of filing|decision date|district|filing number|first hearing date|petitioner|registration number|respondent)$/.test(label)
                ));
                const hasCnr = rows.some(row =>
                    normalize(row.innerText).toUpperCase().includes(expectedCnr.toUpperCase())
                );
                const hasHistory = Array.from(document.querySelectorAll("table")).some(table => {
                    const text = normalize(table.innerText).toLowerCase();
                    return /business|hearing|purpose/.test(text)
                        && table.querySelectorAll("tr").length > 1;
                });
                const body = document.body?.innerText || "";
                const explicitResponse = /invalid\\s+(?:16\\s*digit\\s*)?CNR|CNR\\s+(?:number\\s+)?not\\s+found|no\\s+(?:case|record|data)\\s+found|record\\s+not\\s+found|captcha.{0,40}(?:invalid|wrong|incorrect|expired|mismatch|does not match)|(?:invalid|wrong|incorrect|expired).{0,40}captcha|enter\\s+(?:a\\s+)?valid\\s+captcha/i.test(body);
                return labels.size >= 2 || hasCnr || hasHistory || explicitResponse;
            }""",
            arg=cnr,
            timeout=25000,
            polling=500,
        )
    except PlaywrightTimeoutError:
        return


def _has_case_data(
    details: dict[str, str],
    events: list[dict[str, str]],
    cnr: str | None = None,
) -> bool:
    if events:
        return True

    recognized_labels = {
        re.sub(r"\s+", " ", label).strip().lower()
        for label, value in details.items()
        if value.strip() and re.sub(r"\s+", " ", label).strip().lower() in CASE_DETAIL_LABELS
    }
    if len(recognized_labels) >= 2:
        return True
    return bool(
        cnr
        and any(
            re.sub(r"\s+", " ", label).strip().lower() == "cnr number"
            and value.strip().upper() == cnr.upper()
            for label, value in details.items()
        )
    )


def _validate_case_result(
    body_text: str,
    details: dict[str, str],
    events: list[dict[str, str]],
    cnr: str | None = None,
) -> None:
    invalid_cnr = _invalid_cnr_message(body_text)
    if invalid_cnr:
        raise SearchFailure(f"The portal could not find this CNR: {invalid_cnr}", "invalid_cnr")
    if not _has_case_data(details, events, cnr):
        normalized_body = re.sub(r"\s+", " ", body_text).strip().lower()
        if (
            "search menu" in normalized_body
            and ("district and taluka courts" in normalized_body or "e-courts services" in normalized_body)
        ):
            message = (
                "The portal returned its search homepage instead of case details or history. "
                "Confirm the CNR and retry when the portal is available."
            )
        else:
            message = (
                "The portal response did not contain case details or case history. "
                "Confirm the CNR and retry when the portal is available."
            )
        raise SearchFailure(
            message,
            "portal_response",
        )


def _failure_details(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, SearchFailure):
        return exc.category, str(exc)
    if isinstance(exc, SQLAlchemyError):
        return "database_error", "Case data could not be saved to the database. Retry the search."
    if isinstance(exc, (ConnectionError, socket.gaierror)):
        return "network_error", "A network error interrupted the portal search. Check connectivity and retry."
    if isinstance(exc, (PlaywrightTimeoutError, TimeoutError)):
        return "portal_timeout", "The eCourts portal took too long to respond. Retry the search."
    if isinstance(exc, Error):
        text = str(exc).lower()
        if any(word in text for word in ("net::", "connection", "dns", "network", "socket")):
            return "network_error", "A network error interrupted the portal search. Check connectivity and retry."
        return "browser_error", "The browser could not complete the portal search. Retry the search."
    if isinstance(exc, OSError):
        return "storage_error", "A local file could not be saved. Check storage permissions and free space, then retry."
    return "search_error", "The search did not complete. Retry the job or review its technical details."


async def _goto_with_retry(page: Page) -> None:
    for attempt in range(3):
        try:
            await page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
            return
        except (PlaywrightTimeoutError, Error):
            if attempt == 2:
                raise
            logger.warning("eCourts portal navigation failed; retrying attempt %s", attempt + 2)
            await asyncio.sleep(attempt + 1)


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
    browser_context = None
    search_succeeded = False
    body_text = ""
    try:
        _require_windows_proactor_loop()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            browser_context = await browser.new_context()
            page = await browser_context.new_page()
            captcha_path.parent.mkdir(parents=True, exist_ok=True)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + CAPTCHA_WAIT_SECONDS
            retry_message = None
            retry_category = None
            while True:
                await _goto_with_retry(page)
                cnr_input = await _find_textbox(
                    page,
                    r"Enter 16 digit CNR number",
                    'input[name*="cnr" i], input[id*="cnr" i], input[placeholder*="CNR" i]',
                    "CNR",
                )
                captcha_input = await _find_captcha_input(page)
                await cnr_input.fill(cnr)
                await _capture_captcha(page, temporary_captcha_path)
                temporary_captcha_path.replace(captcha_path)

                while True:
                    future: asyncio.Future[str | None] = loop.create_future()
                    token = uuid.uuid4()
                    captcha_sessions[job_id] = CaptchaSession(answer=future, token=token)
                    await _set_job(
                        job_id,
                        "waiting_for_captcha",
                        error=retry_message,
                        error_category=retry_category,
                        progress=20,
                    )
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    answer = await asyncio.wait_for(future, timeout=remaining)
                    if answer is not None:
                        captcha_sessions.pop(job_id, None)
                        break

                    try:
                        await _refresh_portal_captcha(page)
                    except SearchFailure as exc:
                        logger.warning("CAPTCHA refresh failed for job %s: %s", job_id, exc)
                        retry_message = str(exc)
                        retry_category = exc.category
                    else:
                        retry_message = "A fresh CAPTCHA is ready. Enter the new challenge."
                        retry_category = None
                    await _capture_captcha(page, temporary_captcha_path)
                    temporary_captcha_path.replace(captcha_path)
                    deadline = loop.time() + CAPTCHA_WAIT_SECONDS

                await _set_job(job_id, "running", progress=55)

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
                    await page.wait_for_load_state("domcontentloaded", timeout=10000)
                except PlaywrightTimeoutError:
                    logger.warning("eCourts response navigation timed out for job %s", job_id)
                await _wait_for_case_response(page, cnr)
                body_text = await page.locator("body").inner_text()
                rejection = _captcha_rejection_message(body_text)
                if rejection is None:
                    break
                captcha_sessions.pop(job_id, None)
                retry_message = (
                    f'The portal rejected the CAPTCHA ("{rejection}"). '
                    "A fresh CAPTCHA is ready; enter it to retry."
                )
                retry_category = "captcha_rejected"
                deadline = loop.time() + CAPTCHA_WAIT_SECONDS

            await _set_job(job_id, "running", progress=75)
            title, status, court, details, events = await _page_details(page)
            _validate_case_result(body_text, details, events, cnr)

            await _set_job(job_id, "running", progress=85)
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
                    job.error_category = None
                    job.technical_error = None
                    job.progress = 100
                    job.finished_at = datetime.now(timezone.utc)
                    job.case_id = case_id
                await db.commit()
                search_succeeded = True
    except asyncio.TimeoutError:
        await _set_job(
            job_id,
            "failed",
            error="Timed out waiting for CAPTCHA entry. Start a new search to receive a fresh challenge.",
            error_category="captcha_timeout",
            technical_error=traceback.format_exc()[-8000:],
            progress=0,
        )
    except SearchFailure as exc:
        logger.warning("eCourts search job %s failed: %s", job_id, exc)
        technical_error = f"{type(exc).__name__}: {exc}"
        if exc.__cause__ is not None:
            technical_error += f"\n{type(exc.__cause__).__name__}: {exc.__cause__}"
        if exc.category == "portal_response" and body_text:
            excerpt = re.sub(r"\s+", " ", body_text).strip()[:1000]
            if excerpt:
                technical_error += f"\nPortal response: {excerpt}"
        await _set_job(
            job_id,
            "failed",
            error=str(exc),
            error_category=exc.category,
            technical_error=technical_error,
            progress=0,
        )
    except Exception as exc:
        logger.exception("eCourts search job %s failed", job_id)
        category, message = _failure_details(exc)
        await _set_job(
            job_id,
            "failed",
            error=message,
            error_category=category,
            technical_error=traceback.format_exc()[-8000:],
            progress=0,
        )
    finally:
        captcha_sessions.pop(job_id, None)
        cleanup_paths = [temporary_captcha_path, captcha_path]
        orders_dir = settings.storage_path / "orders"
        if not search_succeeded and orders_dir.exists():
            cleanup_paths.extend(orders_dir.glob(f"{job_id}-*.pdf"))
        for path in cleanup_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not clean up search artifact %s", path, exc_info=True)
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
            category, message = _failure_details(exc)
            await _set_job(
                job_id,
                "failed",
                error=message,
                error_category=category,
                technical_error=traceback.format_exc()[-8000:],
                progress=0,
            )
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


def request_captcha_refresh(job_id: uuid.UUID, token: uuid.UUID) -> bool:
    session = captcha_sessions.get(job_id)
    if session is None or session.token != token or session.answer.done():
        return False
    session.answer.set_result(None)
    return True
