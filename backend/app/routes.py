import uuid
import logging
from pathlib import Path
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.automation import get_captcha_token, request_captcha_refresh, submit_captcha
from app.config import settings
from app.database import get_db
from app.models import AutomationJob, CaseRecord, OrderDocument
from app.schemas import (
    CaptchaRefreshRequest,
    CaptchaRequest,
    CaseRead,
    DashboardRead,
    DeleteRequest,
    DeleteResult,
    JobRead,
    SearchRequest,
)

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger(__name__)
ACTIVE_STATUSES = ("running", "waiting_for_captcha")


def _job_response(
    job: AutomationJob,
    *,
    queue_position: int | None = None,
    average_seconds: int = 120,
) -> JobRead:
    now = datetime.now(timezone.utc)
    created_at = job.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    wait_ended_at = job.started_at or (now if job.status == "queued" else None)
    if wait_ended_at is not None and wait_ended_at.tzinfo is None:
        wait_ended_at = wait_ended_at.replace(tzinfo=timezone.utc)
    waiting_seconds = (
        max(0, int((wait_ended_at - created_at).total_seconds()))
        if wait_ended_at is not None
        else 0
    )
    estimate = (
        max(0, int((queue_position or 0) * average_seconds / settings.max_concurrent_searches))
        if queue_position is not None
        else None
    )
    return JobRead.model_validate(job).model_copy(
        update={
            "captcha_token": get_captcha_token(job.id),
            "queue_position": queue_position,
            "waiting_seconds": waiting_seconds,
            "estimated_wait_seconds": estimate,
        }
    )


async def _create_job(cnr: str, db: AsyncSession) -> AutomationJob:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:cnr))"), {"cnr": cnr})
    active_job = await db.scalar(
        select(AutomationJob.id)
        .where(
            AutomationJob.cnr == cnr,
            AutomationJob.status.in_(("queued", *ACTIVE_STATUSES)),
        )
        .limit(1)
    )
    if active_job is not None:
        raise HTTPException(
            status_code=409,
            detail="A search for this CNR is already queued or running.",
        )

    job = AutomationJob(cnr=cnr, status="queued", progress=0)
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


async def _delete_jobs(
    request: DeleteRequest,
    db: AsyncSession,
) -> DeleteResult:
    query = select(AutomationJob).with_for_update()
    if request.clear_all:
        query = query.where(AutomationJob.status.not_in(ACTIVE_STATUSES))
    else:
        query = query.where(AutomationJob.id.in_(request.ids or []))
    jobs = list((await db.scalars(query)).all())
    if any(job.status in ACTIVE_STATUSES for job in jobs):
        raise HTTPException(
            status_code=409,
            detail="Running searches cannot be deleted. Wait for them to finish first.",
        )
    for job in jobs:
        await db.delete(job)
    await db.commit()
    for job in jobs:
        captcha_path = settings.storage_path / "captchas" / f"{job.id}.png"
        captcha_path.unlink(missing_ok=True)
    return DeleteResult(deleted=len(jobs))


async def _delete_cases(
    request: DeleteRequest,
    db: AsyncSession,
) -> DeleteResult:
    query = select(CaseRecord).options(selectinload(CaseRecord.documents)).with_for_update()
    if not request.clear_all:
        query = query.where(CaseRecord.id.in_(request.ids or []))
    cases = list((await db.scalars(query)).all())
    documents = [document.local_path for case in cases for document in case.documents]
    for case in cases:
        await db.delete(case)
    await db.commit()

    orders_root = (settings.storage_path / "orders").resolve()
    for document_path in documents:
        path = Path(document_path).resolve()
        if path.is_relative_to(orders_root) and path.is_file():
            try:
                path.unlink()
            except OSError:
                logger.exception("Could not remove deleted case document %s", path)
    return DeleteResult(deleted=len(cases))


@router.get("/health")
async def health(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


@router.post("/jobs", response_model=JobRead, status_code=202)
async def create_job(
    payload: SearchRequest,
    db: AsyncSession = Depends(get_db),
) -> JobRead:
    cnr = payload.cnr.upper()
    job = await _create_job(cnr, db)
    return _job_response(job, queue_position=1)


@router.get("/jobs", response_model=list[JobRead])
async def list_jobs(db: AsyncSession = Depends(get_db)) -> list[JobRead]:
    result = await db.scalars(
        select(AutomationJob)
        .order_by(AutomationJob.created_at.desc(), AutomationJob.id.desc())
        .limit(100)
    )
    jobs = list(result)
    queued_ids = list(
        await db.scalars(
            select(AutomationJob.id)
            .where(AutomationJob.status == "queued")
            .order_by(AutomationJob.created_at, AutomationJob.id)
        )
    )
    queue_positions = {job_id: index + 1 for index, job_id in enumerate(queued_ids)}
    average_seconds = await db.scalar(
        select(func.avg(func.extract("epoch", AutomationJob.finished_at - AutomationJob.started_at)))
        .where(
            AutomationJob.status == "completed",
            AutomationJob.started_at.is_not(None),
            AutomationJob.finished_at.is_not(None),
        )
    )
    avg = max(30, min(600, int(average_seconds or 120)))
    return [
        _job_response(
            job,
            queue_position=queue_positions.get(job.id),
            average_seconds=avg,
        )
        for job in jobs
    ]


@router.get("/jobs/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobRead:
    job = await db.get(AutomationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return _job_response(job)


@router.post("/jobs/{job_id}/retry", response_model=JobRead, status_code=202)
async def retry_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobRead:
    previous = await db.get(AutomationJob, job_id)
    if previous is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if previous.status != "failed":
        raise HTTPException(status_code=409, detail="Only failed searches can be retried.")
    job = await _create_job(previous.cnr, db)
    return _job_response(job, queue_position=1)


@router.delete("/jobs/{job_id}", response_model=DeleteResult)
async def delete_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> DeleteResult:
    result = await _delete_jobs(DeleteRequest(ids=[job_id]), db)
    if result.deleted == 0:
        raise HTTPException(status_code=404, detail="Job not found.")
    return result


@router.post("/jobs/delete", response_model=DeleteResult)
async def delete_selected_jobs(
    request: DeleteRequest,
    db: AsyncSession = Depends(get_db),
) -> DeleteResult:
    return await _delete_jobs(request, db)


@router.get("/jobs/{job_id}/captcha-image")
async def get_captcha_image(
    job_id: uuid.UUID,
    token: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    job = await db.get(AutomationJob, job_id)
    if (
        job is None
        or job.status != "waiting_for_captcha"
        or get_captcha_token(job_id) != token
    ):
        raise HTTPException(status_code=404, detail="No CAPTCHA is currently awaiting input.")
    storage_root = settings.storage_path
    image = (storage_root / "captchas" / f"{job_id}.png").resolve()
    if not image.is_relative_to(storage_root) or not image.is_file():
        raise HTTPException(status_code=404, detail="CAPTCHA image is no longer available.")
    return FileResponse(image, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/jobs/{job_id}/captcha", status_code=202)
async def answer_captcha(
    job_id: uuid.UUID,
    payload: CaptchaRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    job = await db.get(AutomationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if (
        job.status != "waiting_for_captcha"
        or not await submit_captcha(job_id, payload.answer, payload.captcha_token)
    ):
        raise HTTPException(
            status_code=409,
            detail="This CAPTCHA has expired or was already submitted. Refresh the job for a fresh challenge.",
        )
    return {"status": "submitted"}


@router.post("/jobs/{job_id}/captcha/refresh", status_code=202)
async def refresh_captcha(
    job_id: uuid.UUID,
    payload: CaptchaRefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    job = await db.get(AutomationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if (
        job.status != "waiting_for_captcha"
        or not request_captcha_refresh(job_id, payload.captcha_token)
    ):
        raise HTTPException(
            status_code=409,
            detail="This CAPTCHA has expired or is already being processed. Wait for the current challenge to finish refreshing.",
        )
    return {"status": "refreshing"}


@router.get("/cases", response_model=list[CaseRead])
async def list_cases(db: AsyncSession = Depends(get_db)) -> list[CaseRecord]:
    result = await db.scalars(
        select(CaseRecord)
        .options(selectinload(CaseRecord.events), selectinload(CaseRecord.documents))
        .order_by(CaseRecord.last_fetched_at.desc())
        .limit(100)
    )
    return list(result)


@router.get("/dashboard", response_model=DashboardRead)
async def dashboard_data(db: AsyncSession = Depends(get_db)) -> DashboardRead:
    return DashboardRead(jobs=await list_jobs(db), cases=await list_cases(db))


@router.delete("/cases/{cnr}", response_model=DeleteResult)
async def delete_case(cnr: str, db: AsyncSession = Depends(get_db)) -> DeleteResult:
    case = await db.scalar(
        select(CaseRecord)
        .where(CaseRecord.cnr == cnr.upper())
        .options(selectinload(CaseRecord.documents))
        .with_for_update()
    )
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found.")
    request = DeleteRequest(ids=[case.id])
    return await _delete_cases(request, db)


@router.post("/cases/delete", response_model=DeleteResult)
async def delete_selected_cases(
    request: DeleteRequest,
    db: AsyncSession = Depends(get_db),
) -> DeleteResult:
    return await _delete_cases(request, db)


@router.get("/cases/{cnr}", response_model=CaseRead)
async def get_case(cnr: str, db: AsyncSession = Depends(get_db)) -> CaseRecord:
    case = await db.scalar(
        select(CaseRecord)
        .where(CaseRecord.cnr == cnr.upper())
        .options(selectinload(CaseRecord.events), selectinload(CaseRecord.documents))
    )
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found.")
    return case


@router.get("/documents/{document_id}")
async def get_document(document_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> FileResponse:
    document = await db.get(OrderDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    storage_root = (settings.storage_path / "orders").resolve()
    path = Path(document.local_path).resolve()
    if not path.is_relative_to(storage_root) or not path.is_file():
        raise HTTPException(status_code=404, detail="Stored document is unavailable.")
    return FileResponse(path, media_type="application/pdf", filename=path.name)
