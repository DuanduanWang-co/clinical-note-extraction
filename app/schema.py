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
