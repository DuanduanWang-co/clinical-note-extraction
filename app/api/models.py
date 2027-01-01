"""Request and response formats. Kept apart from internal types so refactoring does not affect callers."""
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.providers.base import Meter
from app.repositories.codes import Candidate
from app.repositories.store import (
    Action,
    CodeState,
    Job,
    JobStatus,
    Review,
    Role,
    State,
    StoredItem,
    Summary,
)
from app.schema import Category, Condition, Item, Status
from app.services.answering import NoteAnswer, Outcome, SearchResult
from app.services.verification import Verdict, find_spans
from app.workflows.coding import can_have_code
from app.workflows.extraction import Origin

MAX_NOTE_LENGTH = 20_000
MAX_QUESTION_LENGTH = 500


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


class CodeIn(BaseModel):
    """The code a reviewer wants for an item; null if it should have none."""
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(max_length=10)


class CodeSearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=500)


class QuestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=MAX_QUESTION_LENGTH)


class UserOut(BaseModel):
    name: str
    role: Role
    codes: str | None = Field(description="Version of the ICD-10-CM library; null if codes are not available")


class ModelOut(BaseModel):
    id: str
    label: str
    model: str
    host: str = Field(description="Where notes and questions are sent")
    needs_key: bool = Field(description="False for a local model without keys")
    has_shared_key: bool = Field(description="If false, send your own key in X-Model-Key")


class CodeOut(BaseModel):
    code: str
    title: str
    extension: bool = Field(description="The full code needs a 7th character, which is not given here")

    @classmethod
    def build(cls, candidate: Candidate) -> Self:
        return cls(code=candidate.code, title=candidate.title, extension=candidate.extension)


class CodingOut(BaseModel):
    state: CodeState = Field(description="suggested: by the model, not checked by a person")
    code: CodeOut | None
    candidates: list[CodeOut] = Field(description="What the model could choose from")
    reviewed_by: str | None
    reviewed_at: datetime | None

    @classmethod
    def build(cls, stored: StoredItem) -> Self:
        state, code = stored.coding
        review = stored.code_review if state in ("confirmed", "cleared") else None
        suggestion = stored.checked.coding
        return cls(state=state, code=CodeOut.build(code) if code else None,
                   candidates=[CodeOut.build(c) for c in suggestion.candidates] if suggestion else [],
                   reviewed_by=review.reviewer if review else None,
                   reviewed_at=review.created_at if review else None)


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
    mentions: list[tuple[int, int]] = Field(description="Where the current name appears in that evidence")
    coding: CodingOut | None = Field(description="ICD-10-CM code; only for diagnoses the patient has or had")
    reviewed_by: str | None
    reviewed_at: datetime | None

    @classmethod
    def build(cls, stored: StoredItem, note: str) -> Self:
        checked, review = stored.checked, stored.review
        spans = find_spans(note, stored.current.evidence)
        mentions = [(start + a, start + b) for start, end in spans
                    for a, b in find_spans(note[start:end], stored.current.name)]
        return cls(**checked.item.model_dump(), id=stored.id, verdict=checked.verdict, origin=checked.origin,
                   original_name=checked.original_name, needs_review=checked.needs_review, state=stored.state,
                   current=ItemContent(**stored.current.model_dump()),
                   spans=spans, mentions=mentions,
                   coding=CodingOut.build(stored) if can_have_code(stored.current) else None,
                   reviewed_by=review.reviewer if review else None,
                   reviewed_at=review.created_at if review else None)


class ReviewOut(BaseModel):
    item_id: int | None
    action: Action
    reviewer: str
    created_at: datetime
    content: ItemContent | None
    code: CodeOut | None = Field(description="For the action code; null if the code was removed")

    @classmethod
    def build(cls, review: Review) -> Self:
        content = ItemContent(**review.content.model_dump()) if review.content else None
        return cls(item_id=review.item_id, action=review.action, reviewer=review.reviewer,
                   created_at=review.created_at, content=content,
                   code=CodeOut.build(review.code) if review.code else None)


class ResultOut(BaseModel):
    needs_review: bool
    pending: int = Field(description="Items still waiting for a decision")
    review_complete: bool
    items: list[ItemOut]
    dropped: list[ItemOut]
    history: list[ReviewOut]
    notices: list[str]
    code_notice: str | None = Field(description="Why codes are missing, if they could not be suggested")
    calls: int
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def build(cls, job: Job, items: list[StoredItem], history: list[Review]) -> Self:
        result = job.result
        return cls(needs_review=result.needs_review, notices=result.notices, calls=result.calls,
                   code_notice=result.code_notice, pending=sum(i.state == "pending" for i in items),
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


class FoundOut(BaseModel):
    category: Category
    name: str
    status: Status


class SummaryOut(BaseModel):
    id: str
    status: JobStatus
    submitted_by: str | None
    created_at: datetime
    excerpt: str
    items: int
    found: list[FoundOut] = Field(description="What was extracted, after any review")
    pending: int
    review_complete: bool

    @classmethod
    def build(cls, s: Summary) -> Self:
        return cls(id=s.id, status=s.status, submitted_by=s.owner_name, created_at=s.created_at,
                   excerpt=s.excerpt, items=len(s.found), pending=s.pending, review_complete=s.complete,
                   found=[FoundOut(category=i.category, name=i.name, status=i.status) for i in s.found])


class ListOut(BaseModel):
    total: int
    extractions: list[SummaryOut]


class UsageOut(BaseModel):
    model: str
    calls: int
    prompt_tokens: int
    completion_tokens: int

    @classmethod
    def build(cls, meter: Meter) -> Self:
        return cls(model=meter.model, calls=meter.calls, prompt_tokens=meter.prompt_tokens,
                   completion_tokens=meter.completion_tokens)


class QuoteOut(BaseModel):
    text: str
    spans: list[tuple[int, int]] = Field(description="Where the quote appears in the note")


class AnswerOut(BaseModel):
    outcome: Outcome = Field(description="untraceable: a quote was not in the note, answer withheld")
    answer: str
    quotes: list[QuoteOut]
    usage: UsageOut

    @classmethod
    def build(cls, answer: NoteAnswer, meter: Meter, note: str) -> Self:
        return cls(outcome=answer.outcome, answer=answer.answer, usage=UsageOut.build(meter),
                   quotes=[QuoteOut(text=quote, spans=find_spans(note, quote)) for quote in answer.quotes])


class MatchOut(BaseModel):
    id: str
    excerpt: str
    items: list[ItemContent]


class CountOut(BaseModel):
    name: str
    notes: int
    names: list[str] = Field(description="The names counted together")


class SearchOut(BaseModel):
    kind: Literal["find", "count", "unsupported"]
    reason: str
    conditions: list[Condition] = Field(description="How the question was read; a note must meet all")
    count_category: Category | None
    searched: int = Field(description="Number of finished notes searched")
    matches: list[MatchOut]
    counts: list[CountOut]
    notices: list[str]
    usage: UsageOut

    @classmethod
    def build(cls, result: SearchResult, meter: Meter, searched: int) -> Self:
        search = result.search
        return cls(kind=search.kind, reason=search.reason, conditions=search.conditions,
                   count_category=search.count_category, searched=searched, notices=result.notices,
                   matches=[MatchOut(id=m.id, excerpt=m.excerpt,
                                     items=[ItemContent(**i.model_dump()) for i in m.items])
                            for m in result.matches],
                   counts=[CountOut(name=c.name, notes=c.notes, names=c.names) for c in result.counts],
                   usage=UsageOut.build(meter))
