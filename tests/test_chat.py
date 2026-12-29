"""Checks the adapter with a fake SDK client, offline."""
from types import SimpleNamespace as NS

import httpx2
import pytest

from app.core.config import DEEPSEEK, Settings
from app.providers import chat
from app.providers.base import Completion, ProviderError

CONFIG = DEEPSEEK.with_key("x")


def make(monkeypatch, create, config=CONFIG):
    client = NS(chat=NS(completions=NS(create=create)))
    monkeypatch.setattr(chat, "OpenAI", lambda **_: client)
    return chat.ChatProvider(config, Settings())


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
        raise chat.OpenAIError("boom")

    with pytest.raises(ProviderError, match="OpenAIError"):
        make(monkeypatch, fail).complete("s", "u")


GEMINI = '[{"error": {"code": 400, "message": "Please pass a valid API key"}}]'
GROK = '{"code": "invalid-argument", "error": "Incorrect API key provided."}'


@pytest.mark.parametrize(("status", "body", "message"), [
    (401, "", "DeepSeek rejected the API key"), (402, "", "The DeepSeek account has no balance left"),
    (400, GEMINI, "DeepSeek rejected the API key"), (400, GROK, "DeepSeek rejected the API key"),
    (400, "Bad temperature", "DeepSeek call failed (APIStatusError)"),
    (404, "", "DeepSeek does not offer the model deepseek-v4-flash to this account"),
    (418, "", "DeepSeek call failed (APIStatusError)")])
def test_status_errors_are_explained_without_the_sdk_text(monkeypatch, status, body, message):
    def fail(**_):
        response = httpx2.Response(status, text=body, request=httpx2.Request("POST", "http://localhost"))
        raise chat.APIStatusError("Incorrect API key sk-abc", response=response, body=None)

    with pytest.raises(ProviderError) as caught:
        make(monkeypatch, fail).complete("s", "u")
    assert str(caught.value) == message


def test_options_the_model_does_not_support_are_left_out(monkeypatch):
    sent = {}

    def create(**options):
        sent.update(options)
        return NS(choices=response("```json\n{}\n```").choices, usage=None)

    config = CONFIG.model_copy(update={"json_mode": False, "temperature": None})
    assert make(monkeypatch, create, config).complete("s", "u") == Completion("{}")
    assert set(sent) == {"model", "messages"}
