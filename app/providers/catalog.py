"""Chooses the model for a request, with the shared key or the user's own."""
from collections.abc import Callable
from dataclasses import dataclass

from app.core.config import ModelConfig, Settings
from app.providers.base import Provider, ProviderError
from app.providers.chat import ChatProvider


class ModelUnavailable(ProviderError):
    """No such model, or it needs a key that was not given."""


@dataclass(frozen=True)
class Choice:
    model_id: str
    provider: Provider
    own_key: bool  # own keys are never stored, so this choice cannot be repeated after a restart


class Catalog:
    def __init__(self, models: tuple[ModelConfig, ...], build: Callable[[ModelConfig], Provider]):
        self.models = models
        self.build = build
        self.shared = {m.id: build(m) for m in models if m.api_key or not m.needs_key}

    @classmethod
    def from_settings(cls, settings: Settings) -> "Catalog":
        return cls(settings.models, lambda config: ChatProvider(config, settings))

    @classmethod
    def only(cls, provider: Provider) -> "Catalog":
        """A single ready-made provider, for tests."""
        config = ModelConfig(id="only", label="Only", base_url="http://localhost", model="x", needs_key=False)
        return cls((config,), lambda _: provider)

    def choose(self, model_id: str | None = None, key: str = "", name: str = "") -> Choice:
        """name replaces the model name, only with an own key: the shared key must not pay for any model."""
        config = next((m for m in self.models if m.id == model_id or not model_id), None)
        if config is None:
            raise ModelUnavailable("This model is not available")
        if key and config.needs_key:
            own = config.with_key(key).model_copy(update={"model": name or config.model})
            return Choice(config.id, self.build(own), own_key=True)
        if name and name != config.model:
            raise ModelUnavailable("Another model name can only be used with your own API key")
        if config.id not in self.shared:
            raise ModelUnavailable(f"Enter your own API key for {config.label} first")
        return Choice(config.id, self.shared[config.id], own_key=False)
