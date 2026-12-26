"""模型调用的统一接口。换模型只需新增一个实现，其他层不用改。"""
from dataclasses import dataclass
from typing import Protocol


class ProviderError(RuntimeError):
    """模型不可用或没有返回可用内容。"""


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Provider(Protocol):
    def complete(self, system: str, user: str) -> Completion:
        """返回模型输出的 JSON 文本。"""
        ...
