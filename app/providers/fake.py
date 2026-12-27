"""不联网的假模型，供测试使用：依次返回预设内容，并记录收到的输入。"""
from app.providers.base import Completion, ProviderError


class FakeProvider:
    model = "fake"

    def __init__(self, *replies: str | Completion | Exception):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> Completion:
        self.calls.append((system, user))
        if not self.replies:
            raise ProviderError("假模型没有更多预设回复")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Completion):
            return reply
        return Completion(reply, prompt_tokens=1, completion_tokens=1)
