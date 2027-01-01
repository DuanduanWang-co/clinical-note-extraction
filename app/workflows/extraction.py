"""Extraction workflow shared by main.py and evaluate.py.

run     one pass: extract -> check evidence
refine  on an existing result: re-ask only about failed items (up to two rounds) -> human review;
        finally mark unconfirmed diagnoses as suspected

Recall (asking once for missed items before revising) is off by default; turn it on with recall=True. On the
dev set under half of the recalled items were right and medication recall did not improve. When it is on,
recalled items always go to human review.
"""
from dataclasses import dataclass, field, replace
from typing import Literal

from app.core.prompts import Prompts
from app.providers.base import Meter, Provider, ProviderError
from app.schema import Item
from app.services.coding import Suggestion
from app.services.extraction import extract, find_missed, revise
from app.services.uncertainty import mark_suspected
from app.services.verification import Verdict, lost_words, normalize, verify

Origin = Literal["extract", "recall", "human"]  # human: added by a reviewer
MAX_REVISIONS = 2
PROBLEMS = {
    "not_found": "evidence is not a continuous verbatim quote from the text",
    "review": "name does not appear in evidence word for word",
}


@dataclass(frozen=True)
class CheckedItem:
    item: Item
    verdict: Verdict
    origin: Origin = "extract"
    original_name: str | None = None  # name before revision, None if never revised
    coding: Suggestion | None = None  # suggested code, None if none was looked for

    @property
    def failed(self) -> bool:
        return self.verdict != "verified"

    @property
    def needs_review(self) -> bool:
        return self.failed or self.origin == "recall"


@dataclass(frozen=True)
class ExtractionResult:
    items: list[CheckedItem]
    prompt_tokens: int
    completion_tokens: int
    calls: int = 1
    dropped: list[CheckedItem] = field(default_factory=list)  # made-up evidence, and the model agreed to drop
    notices: list[str] = field(default_factory=list)          # unfinished steps; the whole note needs review
    code_notice: str | None = None  # codes are missing; the extraction itself is complete

    @property
    def needs_review(self) -> bool:
        return bool(self.notices or self.dropped) or any(checked.needs_review for checked in self.items)


def check(items: list[Item], note: str, origin: Origin = "extract") -> list[CheckedItem]:
    return [CheckedItem(item, verify(item, note), origin) for item in items]


def unique(items: list[CheckedItem]) -> list[CheckedItem]:
    """Keep one item per category, name and status: one that passed if possible, else the first."""
    kept: dict[tuple, CheckedItem] = {}
    for checked in items:
        key = (checked.item.category, normalize(checked.item.name), checked.item.status)
        if key not in kept or (kept[key].needs_review and not checked.needs_review):
            kept[key] = checked
    return list(kept.values())


def run(provider: Provider, note: str, prompt: str) -> ExtractionResult:
    meter = Meter(provider)
    items = extract(meter, note, prompt)
    return ExtractionResult(check(items, note), meter.prompt_tokens, meter.completion_tokens, meter.calls)


def refine(provider: Provider, note: str, base: ExtractionResult, prompts: Prompts,
           recall: bool = False) -> ExtractionResult:
    """If a later step fails, keep the results so far and add a notice instead of losing the whole note."""
    meter = Meter(provider)
    items, dropped, notices = list(base.items), list(base.dropped), list(base.notices)

    if recall:
        try:
            known = [checked.item for checked in items]
            items += check(find_missed(meter, note, known, prompts.extract, prompts.recall), note, "recall")
        except ProviderError as error:
            notices.append(f"Recall not completed: {error}")
    items = unique(items)

    confirmed: set[int] = set()  # items the model insists on; do not ask again, send to a human
    current = dict(enumerate(items))
    rejected: dict[int, str] = {}  # rejected fixes and why, told to the model next round
    for _ in range(MAX_REVISIONS):
        problems = {key: (checked.item, PROBLEMS[checked.verdict] + rejected.get(key, ""))
                    for key, checked in current.items() if checked.failed and key not in confirmed}
        if not problems:
            break
        try:
            revisions = revise(meter, note, problems, prompts.extract, prompts.revise)
        except ProviderError as error:
            notices.append(f"Revision not completed: {error}")
            break
        for key, revision in revisions.items():
            checked = current[key]
            lost = lost_words(checked.item.name, revision.name or "") if revision.action == "fix" else []
            if lost:
                rejected[key] = f"; your last fix was rejected because it lost: {', '.join(lost)}"
            elif revision.action == "fix":
                item = checked.item.model_copy(update={"name": revision.name, "evidence": revision.evidence})
                current[key] = replace(checked, item=item, verdict=verify(item, note),
                                       original_name=checked.original_name or checked.item.name)
            elif revision.action == "drop" and checked.verdict == "not_found":
                dropped.append(current.pop(key))
            else:
                confirmed.add(key)  # kept, or a drop despite real evidence: let a human decide

    final = [replace(checked, item=mark_suspected(checked.item)) for checked in current.values()]
    return ExtractionResult(
        items=unique(final),
        prompt_tokens=base.prompt_tokens + meter.prompt_tokens,
        completion_tokens=base.completion_tokens + meter.completion_tokens,
        calls=base.calls + meter.calls,
        dropped=dropped,
        notices=notices,
    )


def run_agent(provider: Provider, note: str, prompts: Prompts, recall: bool = False) -> ExtractionResult:
    return refine(provider, note, run(provider, note, prompts.extract), prompts, recall)
