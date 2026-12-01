import asyncio
import base64
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from playwright.async_api import Error as PlaywrightError, async_playwright
from pydantic import ValidationError
from uvicorn import Config

from app.automation import (
    CaptchaSession,
    SearchFailure,
    captcha_sessions,
    _failure_details,
    _find_captcha_input,
    _invalid_cnr_message,
    _require_windows_proactor_loop,
    _capture_captcha,
    _refresh_portal_captcha,
    request_captcha_refresh,
    _validate_case_result,
    run_search_background,
)
from app.database import SessionLocal, engine
from app.job_queue import _claim_next_job
from app.models import AutomationJob, CaseEvent, CaseRecord, OrderDocument
from app.routes import _job_response
from app.schemas import CaptchaRefreshRequest, CaptchaRequest, DeleteRequest


class CaptchaRequestTests(unittest.TestCase):
    def test_accepts_six_character_answer(self) -> None:
        request = CaptchaRequest(answer="A1B2C3", captcha_token=uuid.uuid4())
        self.assertEqual(request.answer, "A1B2C3")

    def test_trims_answer_without_changing_its_case(self) -> None:
        request = CaptchaRequest(answer=" ab12cd ", captcha_token=uuid.uuid4())
        self.assertEqual(request.answer, "ab12cd")

    def test_rejects_answers_with_other_lengths(self) -> None:
        for answer in ("A1B2C", "A1B2C3D", " ab12c "):
            with self.subTest(answer=answer), self.assertRaises(ValidationError):
                CaptchaRequest(answer=answer, captcha_token=uuid.uuid4())

    def test_refresh_request_requires_a_captcha_token(self) -> None:
        request = CaptchaRefreshRequest(captcha_token=uuid.uuid4())
        self.assertIsInstance(request.captcha_token, uuid.UUID)


class JobQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_marks_job_running_before_returning_it(self) -> None:
        job = AutomationJob(id=uuid.uuid4(), cnr="A" * 16, status="queued")

        class Result:
            def scalar_one_or_none(self):
                return job

        class Session:
            statement = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def execute(self, statement):
                self.statement = statement
                return Result()

            async def commit(self):
                return None

        session = Session()
        with patch("app.job_queue.SessionLocal", return_value=session):
            claimed = await _claim_next_job()

        self.assertEqual(claimed, (job.id, job.cnr))
        self.assertEqual(job.status, "running")
        self.assertEqual(job.progress, 5)
        self.assertIsNotNone(job.started_at)
        from sqlalchemy.dialects import postgresql

        statement = str(session.statement.compile(dialect=postgresql.dialect()))
        self.assertIn("FOR UPDATE SKIP LOCKED", statement)


class JobResponseTests(unittest.TestCase):
    def test_computed_wait_time_is_added_after_orm_validation(self) -> None:
        now = datetime.now().astimezone()
        job = AutomationJob(
            id=uuid.uuid4(),
            cnr="A" * 16,
            status="queued",
            error=None,
            error_category=None,
            technical_error=None,
            progress=0,
            case_id=None,
            created_at=now,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )

        response = _job_response(job, queue_position=3)

        self.assertEqual(response.queue_position, 3)
        self.assertGreaterEqual(response.waiting_seconds, 0)
        self.assertIsNotNone(response.estimated_wait_seconds)


class FailureAndDeletionSchemaTests(unittest.TestCase):
    def test_invalid_cnr_is_recognized_from_portal_message(self) -> None:
        self.assertEqual(
            _invalid_cnr_message("No case found for this CNR"),
            "No case found for this CNR",
        )
        self.assertIsNone(_invalid_cnr_message("Case details loaded successfully"))

    def test_empty_or_invalid_portal_results_cannot_complete(self) -> None:
        with self.assertRaisesRegex(SearchFailure, "could not find this CNR"):
            _validate_case_result("No case found for this CNR", {}, [])
        with self.assertRaisesRegex(SearchFailure, "search homepage instead"):
            _validate_case_result(
                "e-Courts Services District and Taluka Courts Search Menu CNR Number Case Status",
                {},
                [],
            )
        with self.assertRaisesRegex(SearchFailure, "did not contain case details"):
            _validate_case_result("A generic portal page with no extracted tables " * 4, {}, [])

    def test_actual_case_fields_or_matching_cnr_are_required(self) -> None:
        _validate_case_result(
            "Case Type Civil Petitioner Example Respondent Example",
            {"Case Type": "Civil", "Petitioner": "Example"},
            [],
        )
        _validate_case_result(
            "CNR Number ABCDE12345678901",
            {"CNR Number": "ABCDE12345678901"},
            [],
            "ABCDE12345678901",
        )
        with self.assertRaises(SearchFailure):
            _validate_case_result("A response", {"Search Menu": "CNR"}, [], "ABCDE12345678901")

    def test_failure_messages_are_separate_from_technical_diagnostics(self) -> None:
        category, message = _failure_details(SearchFailure("CNR not found.", "invalid_cnr"))
        self.assertEqual(category, "invalid_cnr")
        self.assertEqual(message, "CNR not found.")

        category, message = _failure_details(TimeoutError())
        self.assertEqual(category, "portal_timeout")
        self.assertIn("portal", message.lower())

        category, _message = _failure_details(OSError("disk full"))
        self.assertEqual(category, "storage_error")

    def test_delete_requires_selected_ids_or_explicit_clear_all(self) -> None:
        self.assertEqual(DeleteRequest(ids=[uuid.uuid4()]).clear_all, False)
        self.assertTrue(DeleteRequest(clear_all=True).clear_all)
        for values in ({}, {"ids": [uuid.uuid4()], "clear_all": True}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                DeleteRequest(**values)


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

        set_job.assert_awaited_once()
        self.assertEqual(set_job.await_args.args, (job_id, "failed"))
        self.assertEqual(set_job.await_args.kwargs["error_category"], "search_error")
        self.assertIn("did not complete", set_job.await_args.kwargs["error"])
        self.assertIn("browser startup failed", set_job.await_args.kwargs["technical_error"])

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


class CaptchaCaptureTests(unittest.IsolatedAsyncioTestCase):
    captcha_png = b"\x89PNG\r\n\x1a\ncaptcha-fixture"

    async def test_captcha_input_is_scoped_to_the_cnr_form(self) -> None:
        class FakeLocator:
            first = None

            def __init__(self) -> None:
                self.first = self

            async def count(self) -> int:
                return 1

        class FakePage:
            selector = ""

            def locator(self, selector):
                self.selector = selector
                return FakeLocator()

        page = FakePage()
        await _find_captcha_input(page)

        self.assertIn("#div_captcha_cnr", page.selector)
        self.assertIn(":visible", page.selector)

    async def test_refresh_request_signals_only_the_current_token(self) -> None:
        job_id = uuid.uuid4()
        token = uuid.uuid4()
        future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        captcha_sessions[job_id] = CaptchaSession(answer=future, token=token)
        try:
            self.assertTrue(request_captcha_refresh(job_id, token))
            self.assertIsNone(future.result())
            self.assertFalse(request_captcha_refresh(job_id, token))
            self.assertFalse(request_captcha_refresh(job_id, uuid.uuid4()))
        finally:
            captcha_sessions.pop(job_id, None)

    async def test_refresh_uses_portal_control_and_waits_for_replacement(self) -> None:
        class FakeImage:
            def __init__(self, page) -> None:
                self.page = page

            async def wait_for(self, **_kwargs) -> None:
                return None

            async def get_attribute(self, _name):
                return self.page.image_source

        class FakeButton:
            def __init__(self, page) -> None:
                self.page = page

            async def count(self) -> int:
                return 1

            async def click(self, **_kwargs) -> None:
                self.page.clicked_refresh = True
                self.page.image_source = "fresh-challenge"

        class FakePage:
            image_source = "old-challenge"
            clicked_refresh = False

            def locator(self, selector):
                if selector == '#div_captcha_cnr a[title="Refresh Image"]':
                    self.refresh_selector = selector
                    return type("Buttons", (), {"first": FakeButton(self)})()
                return type("Images", (), {"last": FakeImage(self)})()

            async def wait_for_function(self, _expression, *, arg, **_kwargs) -> None:
                self.waited_for_source = arg

        page = FakePage()
        await _refresh_portal_captcha(page)

        self.assertTrue(page.clicked_refresh)
        self.assertEqual(page.refresh_selector, '#div_captcha_cnr a[title="Refresh Image"]')
        self.assertEqual(page.waited_for_source, "old-challenge")
        self.assertEqual(page.image_source, "fresh-challenge")

    async def test_unloaded_captcha_image_fails_with_retryable_category(self) -> None:
        class FakeImage:
            async def wait_for(self, **_kwargs) -> None:
                return None

            async def scroll_into_view_if_needed(self, **_kwargs) -> None:
                return None

            async def evaluate(self, _expression):
                return {
                    "src": "https://portal.invalid/captcha?broken=1",
                    "naturalWidth": 0,
                    "naturalHeight": 0,
                }

            async def bounding_box(self):
                return {"x": 1, "y": 2, "width": 140, "height": 45}

        class FakePage:
            screenshot_calls = 0

            async def wait_for_function(self, *_args, **_kwargs) -> None:
                return None

            def locator(self, _selector):
                return type("Images", (), {"last": FakeImage()})()

            async def screenshot(self, **_kwargs) -> None:
                self.screenshot_calls += 1

            async def wait_for_timeout(self, _milliseconds) -> None:
                return None

        with tempfile.TemporaryDirectory() as directory:
            page = FakePage()
            with self.assertRaises(SearchFailure) as raised:
                await _capture_captcha(page, Path(directory) / "captcha.png")

        self.assertEqual(raised.exception.category, "captcha_image_error")
        self.assertEqual(page.screenshot_calls, 0)

    async def test_detached_image_is_requeried_and_latest_image_is_captured(self) -> None:
        class FakeImage:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail

            async def wait_for(self, **_kwargs) -> None:
                return None

            async def scroll_into_view_if_needed(self, **_kwargs) -> None:
                return None

            async def evaluate(self, _expression):
                if self.fail:
                    self.fail = False
                    raise PlaywrightError("Element is not attached to the DOM")
                return {
                    "src": "https://portal.invalid/captcha?fresh=1",
                    "naturalWidth": 140,
                    "naturalHeight": 45,
                    "png": base64.b64encode(CaptchaCaptureTests.captcha_png).decode("ascii"),
                }

        class FakePage:
            def __init__(self) -> None:
                self.locator_calls = 0

            async def wait_for_function(self, *_args, **_kwargs) -> None:
                return None

            def locator(self, _selector):
                self.locator_calls += 1
                image = FakeImage(fail=self.locator_calls == 1)
                return type("Images", (), {"last": image})()

            async def wait_for_timeout(self, _milliseconds) -> None:
                return None

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "captcha.png"
            page = FakePage()
            await _capture_captcha(page, destination)

            self.assertTrue(destination.is_file())
            self.assertEqual(destination.read_bytes(), self.captcha_png)
            self.assertEqual(page.locator_calls, 2)

    async def test_image_replaced_before_capture_retries_latest_image(self) -> None:
        class FakeImage:
            def __init__(self, attempt: int) -> None:
                self.attempt = attempt

            async def wait_for(self, **_kwargs) -> None:
                return None

            async def evaluate(self, _expression):
                if self.attempt == 1:
                    return None
                return {
                    "src": "https://portal.invalid/captcha?fresh=2",
                    "naturalWidth": 140,
                    "naturalHeight": 45,
                    "png": base64.b64encode(CaptchaCaptureTests.captcha_png).decode("ascii"),
                }

        class FakePage:
            def __init__(self) -> None:
                self.locator_calls = 0

            async def wait_for_function(self, *_args, **_kwargs) -> None:
                return None

            def locator(self, _selector):
                self.locator_calls += 1
                image = FakeImage(self.locator_calls)
                return type("Images", (), {"last": image})()

            async def wait_for_timeout(self, _milliseconds) -> None:
                return None

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "captcha.png"
            page = FakePage()
            await _capture_captcha(page, destination)

            self.assertEqual(destination.read_bytes(), self.captcha_png)
            self.assertEqual(page.locator_calls, 2)


if __name__ == "__main__":
    unittest.main()
