"""抽取流程：抽取 → 依据核查。main.py 和 evaluate.py 共用。"""
from dataclasses import dataclass

from app.providers.base import Provider
from app.schema import Item
from app.services.extraction import extract
from app.services.verification import Verdict, verify


@dataclass(frozen=True)
class CheckedItem:
    item: Item
    verdict: Verdict


@dataclass(frozen=True)
class ExtractionResult:
    items: list[CheckedItem]
    prompt_tokens: int
    completion_tokens: int


def check(items: list[Item], note: str) -> list[CheckedItem]:
    return [CheckedItem(item, verify(item, note)) for item in items]


def run(provider: Provider, note: str, prompt: str) -> ExtractionResult:
    items, completion = extract(provider, note, prompt)
    return ExtractionResult(check(items, note), completion.prompt_tokens, completion.completion_tokens)
