import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SearchRequest(BaseModel):
    cnr: str = Field(pattern=r"^[A-Za-z0-9]{16}$")


class CaptchaRequest(BaseModel):
    answer: str = Field(pattern=r"^[A-Z0-9]{6}$")
    captcha_token: uuid.UUID

    @field_validator("answer", mode="before")
    @classmethod
    def normalize_answer(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class CaptchaRefreshRequest(BaseModel):
    captcha_token: uuid.UUID


class JobRead(BaseModel):
    id: uuid.UUID
    cnr: str
    status: str
    error: str | None
    error_category: str | None
    technical_error: str | None
    progress: int
    case_id: uuid.UUID | None
    captcha_token: uuid.UUID | None = None
    queue_position: int | None = None
    waiting_seconds: int = 0
    estimated_wait_seconds: int | None = None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


class DeleteRequest(BaseModel):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    clear_all: bool = False

    @model_validator(mode="after")
    def require_selection_or_clear_all(self) -> "DeleteRequest":
        if self.clear_all == bool(self.ids):
            raise ValueError("Provide selected IDs or set clear_all to true.")
        return self


class DeleteResult(BaseModel):
    deleted: int
    skipped: int = 0


class EventRead(BaseModel):
    event_date: str
    description: str
    model_config = ConfigDict(from_attributes=True)


class DocumentRead(BaseModel):
    id: uuid.UUID
    title: str
    downloaded_at: datetime
    model_config = ConfigDict(from_attributes=True)


class CaseRead(BaseModel):
    id: uuid.UUID
    cnr: str
    title: str
    status: str
    court: str
    details: dict
    last_fetched_at: datetime
    events: list[EventRead]
    documents: list[DocumentRead]
    model_config = ConfigDict(from_attributes=True)


class DashboardRead(BaseModel):
    jobs: list[JobRead]
    cases: list[CaseRead]
