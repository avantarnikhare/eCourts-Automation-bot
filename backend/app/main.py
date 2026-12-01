from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import update

from app.config import settings
from app.database import Base, SessionLocal, engine
from app import models  # noqa: F401
from app.models import AutomationJob
from app.routes import router


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with SessionLocal() as db:
        await db.execute(
            update(AutomationJob)
            .where(AutomationJob.status.in_(("queued", "waiting_for_captcha", "running")))
            .values(status="failed", error="The API restarted before this search completed.")
        )
        await db.commit()
    yield
    await engine.dispose()


app = FastAPI(title="eCourts Local Automation API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
app.include_router(router)
