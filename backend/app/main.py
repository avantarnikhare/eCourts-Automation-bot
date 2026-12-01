import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.config import settings
from app.database import Base, SessionLocal, engine
from app import models  # noqa: F401
from app.job_queue import run_worker
from app.routes import router

logger = logging.getLogger(__name__)
WORKER_LOCK_KEY = 684_109_273


async def _acquire_worker_lock() -> AsyncConnection | None:
    if engine.dialect.name != "postgresql":
        raise RuntimeError("The durable job queue requires PostgreSQL.")

    connection = await engine.connect()
    try:
        acquired = await connection.scalar(
            text("SELECT pg_try_advisory_lock(:lock_key)"),
            {"lock_key": WORKER_LOCK_KEY},
        )
    except Exception:
        await connection.close()
        raise
    if not acquired:
        await connection.close()
        logger.info("Another API process owns the search queue worker.")
        return None
    return connection


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    worker_connection: AsyncConnection | None = None
    workers: list[asyncio.Task[None]] = []
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(
                text(
                    "ALTER TABLE automation_jobs "
                    "ADD COLUMN IF NOT EXISTS error_category VARCHAR(40), "
                    "ADD COLUMN IF NOT EXISTS technical_error TEXT, "
                    "ADD COLUMN IF NOT EXISTS progress INTEGER NOT NULL DEFAULT 0, "
                    "ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ, "
                    "ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ"
                )
            )
            await connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_automation_jobs_status_created_at "
                    "ON automation_jobs (status, created_at)"
                )
            )

        worker_connection = await _acquire_worker_lock()
        if worker_connection is not None:
            async with SessionLocal() as db:
                await db.execute(
                    text(
                        "UPDATE automation_jobs "
                        "SET status = 'failed', progress = 0, "
                        "error = 'The API restarted while this search was active. Retry the job to continue.', "
                        "error_category = 'interrupted', "
                        "technical_error = 'Worker process stopped before the job reached a terminal state.', "
                        "finished_at = now(), updated_at = now() "
                        "WHERE status IN ('running', 'waiting_for_captcha')"
                    )
                )
                await db.commit()
            workers = [
                asyncio.create_task(run_worker(index + 1), name=f"ecourts-search-worker-{index + 1}")
                for index in range(settings.max_concurrent_searches)
            ]

        yield
    finally:
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        try:
            if worker_connection is not None:
                try:
                    await worker_connection.execute(
                        text("SELECT pg_advisory_unlock(:lock_key)"),
                        {"lock_key": WORKER_LOCK_KEY},
                    )
                finally:
                    await worker_connection.close()
        finally:
            await engine.dispose()


app = FastAPI(title="eCourts Local Automation API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(router)
