import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.automation import get_captcha_token, run_search_background, submit_captcha
from app.config import settings
from app.database import get_db
from app.models import AutomationJob, CaseRecord, OrderDocument
from app.schemas import CaptchaRequest, CaseRead, JobRead, SearchRequest

router = APIRouter(prefix="/api/v1")


@router.get("/health")
async def health(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


@router.post("/jobs", response_model=JobRead, status_code=202)
async def create_job(
    payload: SearchRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> JobRead:
    cnr = payload.cnr.upper()
    job = AutomationJob(cnr=cnr, status="queued")
    db.add(job)
    await db.commit()
    await db.refresh(job)
    background_tasks.add_task(run_search_background, job.id, cnr)
    return JobRead.model_validate(job)


@router.get("/jobs", response_model=list[JobRead])
async def list_jobs(db: AsyncSession = Depends(get_db)) -> list[JobRead]:
    result = await db.scalars(select(AutomationJob).order_by(AutomationJob.created_at.desc()).limit(50))
    return [
        JobRead.model_validate(job).model_copy(update={"captcha_token": get_captcha_token(job.id)})
        for job in result
    ]


@router.get("/jobs/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobRead:
    job = await db.get(AutomationJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return JobRead.model_validate(job).model_copy(
        update={"captcha_token": get_captcha_token(job.id)}
    )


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


@router.get("/cases", response_model=list[CaseRead])
async def list_cases(db: AsyncSession = Depends(get_db)) -> list[CaseRecord]:
    result = await db.scalars(
        select(CaseRecord)
        .options(selectinload(CaseRecord.events), selectinload(CaseRecord.documents))
        .order_by(CaseRecord.last_fetched_at.desc())
        .limit(100)
    )
    return list(result)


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
