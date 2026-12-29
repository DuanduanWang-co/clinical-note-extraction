"""Checks the adapter with a fake SDK client, offline."""
from types import SimpleNamespace as NS

import pytest

from app.core.config import Settings
from app.providers import deepseek
from app.providers.base import Completion, ProviderError


def make(monkeypatch, create):
    client = NS(chat=NS(completions=NS(create=create)))
    monkeypatch.setattr(deepseek, "OpenAI", lambda **_: client)
    return deepseek.DeepSeekProvider(Settings(api_key="x"))


def response(content, reason="stop"):
    return NS(choices=[NS(message=NS(content=content), finish_reason=reason)],
              usage=NS(prompt_tokens=3, completion_tokens=4))


def test_reads_text_usage_and_truncation(monkeypatch):
    result = make(monkeypatch, lambda **_: response("{}", "length")).complete("s", "u")
    assert result == Completion("{}", prompt_tokens=3, completion_tokens=4, truncated=True)


def test_empty_content_becomes_empty_text(monkeypatch):
    assert make(monkeypatch, lambda **_: response(None)).complete("s", "u").text == ""


def test_sdk_error_is_wrapped(monkeypatch):
    def fail(**_):
        raise deepseek.OpenAIError("boom")

    with pytest.raises(ProviderError, match="OpenAIError"):
        make(monkeypatch, fail).complete("s", "u")
