"""Common interface for model calls. To switch models, add an implementation; other layers stay the same."""
from dataclasses import dataclass
from typing import Protocol


class ProviderError(RuntimeError):
    """The model is unavailable or returned nothing usable."""


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    truncated: bool = False


class Provider(Protocol):
    model: str  # model name, stored with each result

    def complete(self, system: str, user: str) -> Completion:
        """Return the model's JSON output as text."""
        ...


class Meter:
    """Wraps any Provider and adds up the calls and tokens of one run."""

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
