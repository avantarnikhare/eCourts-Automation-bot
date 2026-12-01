import asyncio
import os
import sys
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from playwright.async_api import async_playwright
from pydantic import ValidationError
from uvicorn import Config

from app.automation import _require_windows_proactor_loop, run_search_background
from app.database import SessionLocal, engine
from app.models import CaseEvent, CaseRecord, OrderDocument
from app.schemas import CaptchaRequest


class CaptchaRequestTests(unittest.TestCase):
    def test_accepts_six_character_answer(self) -> None:
        request = CaptchaRequest(answer="A1B2C3", captcha_token=uuid.uuid4())
        self.assertEqual(request.answer, "A1B2C3")

    def test_rejects_answers_with_other_lengths(self) -> None:
        for answer in ("A1B2C", "A1B2C3D"):
            with self.subTest(answer=answer), self.assertRaises(ValidationError):
                CaptchaRequest(answer=answer, captcha_token=uuid.uuid4())


@unittest.skipUnless(
    os.environ.get("RUN_DATABASE_TESTS") == "1",
    "set RUN_DATABASE_TESTS=1 to use the configured PostgreSQL database",
)
class CaseRelationshipPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_case_relationships_can_be_updated_after_flush(self) -> None:
        cnr = "TEST" + uuid.uuid4().hex[:12].upper()
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                async with SessionLocal(bind=connection) as db:
                    case = CaseRecord(cnr=cnr, events=[], documents=[])
                    db.add(case)
                    await db.flush()
                    case.events = [
                        CaseEvent(
                            position=0,
                            event_date="test",
                            description="transaction rollback test",
                        )
                    ]
                    case.documents.append(
                        OrderDocument(
                            title="test",
                            source_url="https://example.invalid/test.pdf",
                            local_path="test.pdf",
                        )
                    )
                    await db.flush()
                    self.assertEqual(len(case.events), 1)
                    self.assertEqual(len(case.documents), 1)
            finally:
                if transaction.is_active:
                    await transaction.rollback()


@unittest.skipUnless(sys.platform == "win32", "Windows event-loop behavior")
class WindowsPlaywrightLoopTests(unittest.TestCase):
    def test_reload_config_uses_proactor_loop(self) -> None:
        config = Config(
            "app.main:app",
            reload=True,
            loop="app.windows_event_loop:windows_proactor_loop_factory",
        )
        with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
            loop_type = runner.run(self._running_loop_type())
        self.assertIs(loop_type, asyncio.ProactorEventLoop)

    @unittest.skipUnless(
        os.environ.get("RUN_PLAYWRIGHT_BROWSER_TEST") == "1",
        "set RUN_PLAYWRIGHT_BROWSER_TEST=1 to launch Chromium",
    )
    def test_async_playwright_launches_chromium(self) -> None:
        async def launch_browser() -> str:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                try:
                    return browser.version
                finally:
                    await browser.close()

        config = Config(
            "app.main:app",
            reload=True,
            loop="app.windows_event_loop:windows_proactor_loop_factory",
        )
        with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
            version = runner.run(launch_browser())
        self.assertTrue(version)

    def test_selector_loop_is_rejected(self) -> None:
        async def check_loop() -> None:
            with self.assertRaisesRegex(RuntimeError, "Proactor event loop"):
                _require_windows_proactor_loop()

        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(check_loop())

    async def _running_loop_type(self) -> type[asyncio.AbstractEventLoop]:
        return type(asyncio.get_running_loop())


class BackgroundSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_error_is_recorded_without_escaping(self) -> None:
        job_id = uuid.uuid4()
        with (
            patch(
                "app.automation.run_search",
                new=AsyncMock(side_effect=RuntimeError("browser startup failed")),
            ),
            patch("app.automation._set_job", new=AsyncMock()) as set_job,
        ):
            await run_search_background(job_id, "A" * 16)

        set_job.assert_awaited_once_with(
            job_id, "failed", error="browser startup failed"
        )

    async def test_status_write_error_does_not_escape_background_task(self) -> None:
        with (
            patch(
                "app.automation.run_search",
                new=AsyncMock(side_effect=RuntimeError("browser startup failed")),
            ),
            patch(
                "app.automation._set_job",
                new=AsyncMock(side_effect=RuntimeError("database unavailable")),
            ),
        ):
            await run_search_background(uuid.uuid4(), "A" * 16)


if __name__ == "__main__":
    unittest.main()
