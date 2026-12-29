"""Request and response formats. Kept apart from internal types so refactoring does not affect callers."""
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.repositories.store import Job, JobStatus
from app.schema import Category, Status
from app.services.verification import Verdict
from app.workflows.extraction import CheckedItem, ExtractionResult, Origin

MAX_NOTE_LENGTH = 20_000


class ExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(max_length=MAX_NOTE_LENGTH,
                      description="English clinical note. Do not submit real patient data")

    @field_validator("note")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("note must not be blank")
        return value


class ItemOut(BaseModel):
    category: Category
    name: str
    detail: str
    status: Status
    evidence: str
    verdict: Verdict
    origin: Origin
    original_name: str | None
    needs_review: bool

    @classmethod
    def build(cls, checked: CheckedItem) -> Self:
        return cls(**checked.item.model_dump(), verdict=checked.verdict, origin=checked.origin,
                   original_name=checked.original_name, needs_review=checked.needs_review)


class ResultOut(BaseModel):
    needs_review: bool
    items: list[ItemOut]
    dropped: list[ItemOut]
    notices: list[str]
    calls: int
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def build(cls, result: ExtractionResult) -> Self:
        return cls(needs_review=result.needs_review, notices=result.notices, calls=result.calls,
                   items=[ItemOut.build(c) for c in result.items],
                   dropped=[ItemOut.build(c) for c in result.dropped],
                   prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens)


class JobOut(BaseModel):
    id: str
    status: JobStatus
    submitted_by: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    model: str | None
    prompts: dict[str, str] | None
    error: str | None
    result: ResultOut | None

    @classmethod
    def build(cls, job: Job) -> Self:
        return cls(id=job.id, status=job.status, submitted_by=job.owner_name, created_at=job.created_at,
                   started_at=job.started_at, finished_at=job.finished_at, model=job.model,
                   prompts=job.prompts, error=job.error,
                   result=ResultOut.build(job.result) if job.result else None)
