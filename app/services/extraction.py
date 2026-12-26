"""与模型的三种对话：抽取、补漏、修正。只负责提问和解析，不决定流程。"""
import json
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.providers.base import Provider, ProviderError
from app.schema import Extraction, Item, Revision, Revisions

FORMAT_RETRIES = 2
T = TypeVar("T", bound=BaseModel)


class InvalidOutput(ProviderError):
    """多次重试后，模型输出仍然无法解析。"""


def describe(error: ValidationError) -> str:
    """只说明哪里不对，不带出病历内容。"""
    details = error.errors(include_input=False, include_url=False)[:3]
    return "; ".join(f"{'.'.join(map(str, d['loc'])) or 'JSON'}: {d['msg']}" for d in details)


def ask(provider: Provider, system: str, user: str, shape: type[T]) -> T:
    """提问并解析。输出为空、被截断或格式不对时，带着原因重问。"""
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
    raise InvalidOutput(f"模型连续 {FORMAT_RETRIES + 1} 次输出无法使用：{problem}")


def fill(template: str, note: str, items: list[dict]) -> str:
    # 病历最后填入，避免其中恰好出现的占位符被替换
    listing = json.dumps(items, ensure_ascii=False, indent=1)
    return template.replace("{items}", listing).replace("{note}", note)


def extract(provider: Provider, note: str, prompt: str) -> list[Item]:
    return ask(provider, prompt, note, Extraction).items


def find_missed(provider: Provider, note: str, items: list[Item], system: str, template: str) -> list[Item]:
    listing = [{"category": i.category, "name": i.name, "status": i.status} for i in items]
    return ask(provider, system, fill(template, note, listing), Extraction).items


def revise(provider: Provider, note: str, problems: dict[int, tuple[Item, str]],
           system: str, template: str) -> dict[int, Revision]:
    """problems 为 {编号: (条目, 问题说明)}，返回 {编号: 修正}。"""
    listing = [
        {"id": key, "category": item.category, "name": item.name, "status": item.status,
         "evidence": item.evidence, "problem": problem}
        for key, (item, problem) in problems.items()
    ]
    revisions = ask(provider, system, fill(template, note, listing), Revisions).revisions
    return {r.id: r for r in revisions if r.id in problems}
