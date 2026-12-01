import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class SearchRequest(BaseModel):
    cnr: str = Field(pattern=r"^[A-Za-z0-9]{16}$")


class CaptchaRequest(BaseModel):
    answer: str = Field(pattern=r"^[A-Za-z0-9]{6}$")
    captcha_token: uuid.UUID


class JobRead(BaseModel):
    id: uuid.UUID
    cnr: str
    status: str
    error: str | None
    case_id: uuid.UUID | None
    captcha_token: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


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
