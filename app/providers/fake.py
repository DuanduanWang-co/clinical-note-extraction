"""不联网的假模型，供测试使用：依次返回预设内容，并记录收到的输入。"""
from app.providers.base import Completion, ProviderError


class FakeProvider:
    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> Completion:
        self.calls.append((system, user))
        if not self.replies:
            raise ProviderError("假模型没有更多预设回复")
        return Completion(self.replies.pop(0), prompt_tokens=1, completion_tokens=1)
