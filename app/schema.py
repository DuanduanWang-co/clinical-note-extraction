"""Data structures for extraction results."""
from typing import Literal, Self

from pydantic import BaseModel, field_validator, model_validator

Category = Literal["diagnosis", "medication", "allergy", "abnormal_finding"]
Status = Literal["present", "suspected", "negated", "history", "family"]


class Item(BaseModel):
    category: Category
    name: str            # diagnosis, drug, allergen or abnormal finding
    detail: str = ""     # dose, value, time and so on
    status: Status       # see the extraction prompt for definitions
    evidence: str        # verbatim quote from the note

    @field_validator("detail", mode="before")
    @classmethod
    def detail_null_to_empty(cls, value):
        """With nothing to add, the model sometimes returns null instead of an empty string."""
        return "" if value is None else value


class Extraction(BaseModel):
    items: list[Item]


class Revision(BaseModel):
    """The model's decision on one failed item. Category and status cannot change in this step."""
    id: int
    action: Literal["fix", "keep", "drop"]
    name: str | None = None
    evidence: str | None = None

    @model_validator(mode="after")
    def fix_needs_content(self) -> Self:
        if self.action == "fix" and not (self.name and self.evidence):
            raise ValueError("fix requires both name and evidence")
        return self


class Revisions(BaseModel):
    revisions: list[Revision]


class Answer(BaseModel):
    """The model's answer about one note."""
    answerable: bool
    answer: str = ""
    quotes: list[str] = []

    @model_validator(mode="after")
    def answer_needs_quotes(self) -> Self:
        if self.answerable and not (self.answer.strip() and any(quote.strip() for quote in self.quotes)):
            raise ValueError("an answer requires text and at least one quote")
        return self


class Condition(BaseModel):
    label: str
    names: list[str] = []
    category: Category | None = None  # set when every item of the category fits
    statuses: list[Status] = ["present", "suspected", "history"]
    match: Literal["has", "lacks"] = "has"


class Group(BaseModel):
    """Different names for the same thing, counted as one."""
    label: str
    names: list[str]


class Search(BaseModel):
    """A question about many notes, turned into a search that a program can run."""
    kind: Literal["find", "count", "unsupported"]
    reason: str = ""
    conditions: list[Condition] = []
    count_category: Category | None = None
    count_statuses: list[Status] = ["present", "suspected", "history"]
    count_groups: list[Group] = []

    @model_validator(mode="after")
    def complete(self) -> Self:
        if self.kind == "find" and not self.conditions:
            raise ValueError("find requires at least one condition")
        if self.kind == "count" and self.count_category is None:
            raise ValueError("count requires count_category")
        return self


class OfficialTerms(BaseModel):
    """What the classification may call one diagnosis."""
    id: int
    terms: list[str]


class TermList(BaseModel):
    diagnoses: list[OfficialTerms]


class CodeChoice(BaseModel):
    """The code the model picked for one diagnosis, or null if no candidate fits."""
    id: int
    code: str | None


class CodeChoices(BaseModel):
    choices: list[CodeChoice]
