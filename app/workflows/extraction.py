"""抽取流程，main.py 和 evaluate.py 共用。

run     单次：抽取 → 依据核查
refine  在已有结果上：只重问核查不合格的条目（最多两轮）→ 仍不合格的转人工

补漏（修正前再问一次有没有遗漏）默认关闭，用 recall=True 打开：开发集上补出的条目
只有不到一半是对的，用药召回率没有提升。打开时，补漏得到的条目一律转人工。
"""
from dataclasses import dataclass, field, replace
from typing import Literal

from app.core.prompts import Prompts
from app.providers.base import Meter, Provider, ProviderError
from app.schema import Item
from app.services.extraction import extract, find_missed, revise
from app.services.verification import Verdict, lost_words, normalize, verify

Origin = Literal["extract", "recall"]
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
    original_name: str | None = None  # 修正前的名称，没修正过则为 None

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
    dropped: list[CheckedItem] = field(default_factory=list)  # 依据是编造的，且模型同意删除
    notices: list[str] = field(default_factory=list)          # 没能完成的步骤，整篇需要人工看

    @property
    def needs_review(self) -> bool:
        return bool(self.notices or self.dropped) or any(checked.needs_review for checked in self.items)


def check(items: list[Item], note: str, origin: Origin = "extract") -> list[CheckedItem]:
    return [CheckedItem(item, verify(item, note), origin) for item in items]


def unique(items: list[CheckedItem]) -> list[CheckedItem]:
    """类别、名称、状态都相同时只留一条，优先留通过核查的，其次留先出现的。"""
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
    """后续步骤失败时保留已有结果并写入 notices，不会让整篇作废。"""
    meter = Meter(provider)
    items, dropped, notices = list(base.items), list(base.dropped), list(base.notices)

    if recall:
        try:
            known = [checked.item for checked in items]
            items += check(find_missed(meter, note, known, prompts.extract, prompts.recall), note, "recall")
        except ProviderError as error:
            notices.append(f"补漏未完成：{error}")
    items = unique(items)

    confirmed: set[int] = set()  # 模型坚持原样的条目，不再重问，直接转人工
    current = dict(enumerate(items))
    rejected: dict[int, str] = {}  # 被拒绝的修正及原因，下一轮告诉模型
    for _ in range(MAX_REVISIONS):
        problems = {key: (checked.item, PROBLEMS[checked.verdict] + rejected.get(key, ""))
                    for key, checked in current.items() if checked.failed and key not in confirmed}
        if not problems:
            break
        try:
            revisions = revise(meter, note, problems, prompts.extract, prompts.revise)
        except ProviderError as error:
            notices.append(f"修正未完成：{error}")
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
                confirmed.add(key)  # keep；或者依据真实存在却要删除，交给人判断

    return ExtractionResult(
        items=unique(list(current.values())),
        prompt_tokens=base.prompt_tokens + meter.prompt_tokens,
        completion_tokens=base.completion_tokens + meter.completion_tokens,
        calls=base.calls + meter.calls,
        dropped=dropped,
        notices=notices,
    )


def run_agent(provider: Provider, note: str, prompts: Prompts, recall: bool = False) -> ExtractionResult:
    return refine(provider, note, run(provider, note, prompts.extract), prompts, recall)
