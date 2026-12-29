"""The three model requests: extract, recall, revise. Asks and parses only; workflows live elsewhere."""
import json
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.providers.base import Provider, ProviderError
from app.schema import Extraction, Item, Revision, Revisions

FORMAT_RETRIES = 2
T = TypeVar("T", bound=BaseModel)


class InvalidOutput(ProviderError):
    """The model output still cannot be parsed after several retries."""


def describe(error: ValidationError) -> str:
    """Say what is wrong without including any note text."""
    details = error.errors(include_input=False, include_url=False)[:3]
    return "; ".join(f"{'.'.join(map(str, d['loc'])) or 'JSON'}: {d['msg']}" for d in details)


def ask(provider: Provider, system: str, user: str, shape: type[T]) -> T:
    """Ask and parse. If the reply is empty, cut off or malformed, ask again and say why."""
    message, problem = user, ""
    for _ in range(FORMAT_RETRIES + 1):
        completion = provider.complete(system, message)
        if completion.truncated:
            problem = "the reply was cut off because it was too long; keep detail and evidence short"
        else:
            try:
                return shape.model_validate_json(completion.text)
            except ValidationError as error:
                problem = describe(error)
        message = (f"{user}\n\n---\nYour previous reply could not be used: {problem}. "
                   "Reply again with the complete JSON only.")
    raise InvalidOutput(f"The model gave {FORMAT_RETRIES + 1} unusable replies in a row: {problem}")


def fill(template: str, note: str, items: list[dict]) -> str:
    # Fill in the note last so placeholder-like text inside it is left alone
    listing = json.dumps(items, ensure_ascii=False, indent=1)
    return template.replace("{items}", listing).replace("{note}", note)


def extract(provider: Provider, note: str, prompt: str) -> list[Item]:
    return ask(provider, prompt, note, Extraction).items


def find_missed(provider: Provider, note: str, items: list[Item], system: str, template: str) -> list[Item]:
    listing = [{"category": i.category, "name": i.name, "status": i.status} for i in items]
    return ask(provider, system, fill(template, note, listing), Extraction).items


def revise(provider: Provider, note: str, problems: dict[int, tuple[Item, str]],
           system: str, template: str) -> dict[int, Revision]:
    """problems maps id to (item, problem); returns id to revision."""
    listing = [
        {"id": key, "category": item.category, "name": item.name, "status": item.status,
         "evidence": item.evidence, "problem": problem}
        for key, (item, problem) in problems.items()
    ]
    revisions = ask(provider, system, fill(template, note, listing), Revisions).revisions
    return {r.id: r for r in revisions if r.id in problems}
