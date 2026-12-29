"""Offline fake model for tests: returns preset replies in order and records its inputs."""
from app.providers.base import Completion, ProviderError


class FakeProvider:
    model = "fake"

    def __init__(self, *replies: str | Completion | Exception):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> Completion:
        self.calls.append((system, user))
        if not self.replies:
            raise ProviderError("The fake model has no replies left")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Completion):
            return reply
        return Completion(reply, prompt_tokens=1, completion_tokens=1)
