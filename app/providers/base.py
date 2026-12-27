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
    truncated: bool = False


class Provider(Protocol):
    model: str  # 模型名称，和结果一起保存

    def complete(self, system: str, user: str) -> Completion:
        """返回模型输出的 JSON 文本。"""
        ...


class Meter:
    """包在任意 Provider 外面，累计一次流程里的调用次数和 token。"""

    def __init__(self, provider: Provider):
        self.provider = provider
        self.model = provider.model
        self.calls = self.prompt_tokens = self.completion_tokens = 0

    def complete(self, system: str, user: str) -> Completion:
        completion = self.provider.complete(system, user)
        self.calls += 1
        self.prompt_tokens += completion.prompt_tokens
        self.completion_tokens += completion.completion_tokens
        return completion
