"""把病历文本交给模型，得到校验过格式的条目。"""
from app.providers.base import Completion, Provider
from app.schema import Extraction, Item


def extract(provider: Provider, note: str, prompt: str) -> tuple[list[Item], Completion]:
    completion = provider.complete(prompt, note)
    return Extraction.model_validate_json(completion.text).items, completion
