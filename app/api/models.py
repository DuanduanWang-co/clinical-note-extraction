"""Request and response formats. Kept apart from internal types so refactoring does not affect callers."""
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.repositories.store import Action, Job, JobStatus, Review, Role, State, StoredItem, Summary
from app.schema import Category, Item, Status
from app.services.verification import Verdict, find_spans
from app.workflows.extraction import Origin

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


class ItemIn(BaseModel):
    """An item written by a reviewer."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Category
    name: str = Field(min_length=1, max_length=500)
    detail: str = Field(default="", max_length=2000)
    status: Status
    evidence: str = Field(min_length=1, max_length=5000, description="Verbatim quote from the note")

    def to_item(self) -> Item:
        return Item(**self.model_dump())


class ReviewIn(BaseModel):
    """confirm: the model's item is right. reset: undo the last decision."""
    model_config = ConfigDict(extra="forbid")

    action: Literal["confirm", "edit", "remove", "reset"]
    item: ItemIn | None = None

    @model_validator(mode="after")
    def item_only_for_edit(self) -> Self:
        if (self.action == "edit") != (self.item is not None):
            raise ValueError("item is required for edit and not allowed otherwise")
        return self


class UserOut(BaseModel):
    name: str
    role: Role


class ItemContent(BaseModel):
    category: Category
    name: str
    detail: str
    status: Status
    evidence: str


class ItemOut(ItemContent):
    """The top-level fields are the model's output and never change; current includes the review."""
    id: int
    verdict: Verdict
    origin: Origin
    original_name: str | None
    needs_review: bool
    state: State
    current: ItemContent
    spans: list[tuple[int, int]] = Field(description="Where the current evidence appears in the note")
    reviewed_by: str | None
    reviewed_at: datetime | None

    @classmethod
    def build(cls, stored: StoredItem, note: str) -> Self:
        checked, review = stored.checked, stored.review
        return cls(**checked.item.model_dump(), id=stored.id, verdict=checked.verdict, origin=checked.origin,
                   original_name=checked.original_name, needs_review=checked.needs_review, state=stored.state,
                   current=ItemContent(**stored.current.model_dump()),
                   spans=find_spans(note, stored.current.evidence),
                   reviewed_by=review.reviewer if review else None,
                   reviewed_at=review.created_at if review else None)


class ReviewOut(BaseModel):
    item_id: int | None
    action: Action
    reviewer: str
    created_at: datetime
    content: ItemContent | None

    @classmethod
    def build(cls, review: Review) -> Self:
        content = ItemContent(**review.content.model_dump()) if review.content else None
        return cls(item_id=review.item_id, action=review.action, reviewer=review.reviewer,
                   created_at=review.created_at, content=content)


class ResultOut(BaseModel):
    needs_review: bool
    pending: int = Field(description="Items still waiting for a decision")
    review_complete: bool
    items: list[ItemOut]
    dropped: list[ItemOut]
    history: list[ReviewOut]
    notices: list[str]
    calls: int
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def build(cls, job: Job, items: list[StoredItem], history: list[Review]) -> Self:
        result = job.result
        return cls(needs_review=result.needs_review, notices=result.notices, calls=result.calls,
                   pending=sum(i.state == "pending" for i in items),
                   review_complete=bool(history) and history[-1].action == "complete",
                   items=[ItemOut.build(i, job.note) for i in items if not i.dropped],
                   dropped=[ItemOut.build(i, job.note) for i in items if i.dropped],
                   history=[ReviewOut.build(r) for r in history],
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

    @classmethod
    def build(cls, job: Job, **extra) -> Self:
        return cls(id=job.id, status=job.status, submitted_by=job.owner_name, created_at=job.created_at,
                   started_at=job.started_at, finished_at=job.finished_at, model=job.model,
                   prompts=job.prompts, error=job.error, **extra)


class DetailOut(JobOut):
    note: str
    result: ResultOut | None


class SummaryOut(BaseModel):
    id: str
    status: JobStatus
    submitted_by: str | None
    created_at: datetime
    excerpt: str
    items: int
    pending: int
    review_complete: bool

    @classmethod
    def build(cls, s: Summary) -> Self:
        return cls(id=s.id, status=s.status, submitted_by=s.owner_name, created_at=s.created_at,
                   excerpt=s.excerpt, items=s.items, pending=s.pending, review_complete=s.complete)


class ListOut(BaseModel):
    total: int
    extractions: list[SummaryOut]
