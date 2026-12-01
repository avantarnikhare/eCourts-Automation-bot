import asyncio
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import SessionLocal
from app.models import AutomationJob

logger = logging.getLogger(__name__)


async def _claim_next_job() -> tuple[uuid.UUID, str] | None:
    async with SessionLocal() as db:
        result = await db.execute(
            select(AutomationJob)
            .where(AutomationJob.status == "queued")
            .order_by(AutomationJob.created_at, AutomationJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = result.scalar_one_or_none()
        if job is None:
            return None

        job.status = "running"
        job.progress = 5
        job.started_at = datetime.now(timezone.utc)
        job.error = None
        job.error_category = None
        job.technical_error = None
        await db.commit()
        return job.id, job.cnr


async def run_worker(worker_number: int) -> None:
    from app.automation import run_search_background

    while True:
        try:
            job = await _claim_next_job()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Worker %s could not claim a queued search job", worker_number)
            await asyncio.sleep(2)
            continue
        if job is None:
            await asyncio.sleep(0.75)
            continue

        job_id, cnr = job
        logger.info("Worker %s picked up search job %s", worker_number, job_id)
        await run_search_background(job_id, cnr)
