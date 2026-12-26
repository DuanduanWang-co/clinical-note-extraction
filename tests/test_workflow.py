import json

import pytest

from app.core.config import Settings
from app.core.prompts import load_prompt
from app.providers.base import Completion, ProviderError
from app.providers.deepseek import DeepSeekProvider
from app.providers.fake import FakeProvider
from app.services.extraction import InvalidOutput
from app.workflows.extraction import run

NOTE = "过敏史：青霉素过敏。"


def reply(*pairs) -> str:
    return json.dumps({"items": [
        {"category": "allergy", "name": name, "status": "present", "evidence": evidence}
        for name, evidence in pairs
    ]})


def test_run_checks_every_item():
    provider = FakeProvider(reply(("青霉素", "青霉素过敏"), ("头孢", "头孢过敏")))
    result = run(provider, NOTE, "提示词")
    assert [(c.item.name, c.verdict) for c in result.items] == [("青霉素", "verified"), ("头孢", "not_found")]
    assert provider.calls == [("提示词", NOTE)]
    assert (result.prompt_tokens, result.completion_tokens) == (1, 1)


def test_format_error_is_retried_with_reason():
    provider = FakeProvider('{"items": [{"name": "x"}]}', "", reply(("青霉素", "青霉素过敏")))
    result = run(provider, NOTE, "提示词")
    assert len(result.items) == 1 and result.calls == 3
    assert result.completion_tokens == 3
    assert "items.0.category" in provider.calls[1][1]


def test_truncated_output_is_retried():
    cut = Completion(reply(("青霉素", "青霉素过敏")), truncated=True)
    provider = FakeProvider(cut, reply())
    assert run(provider, NOTE, "提示词").items == []
    assert "cut off" in provider.calls[1][1]


def test_gives_up_after_repeated_bad_output():
    provider = FakeProvider("坏", "坏", "坏", reply())
    with pytest.raises(InvalidOutput):
        run(provider, NOTE, "提示词")
    assert len(provider.calls) == 3


def test_missing_api_key_is_reported():
    with pytest.raises(ProviderError, match="DEEPSEEK_API_KEY"):
        DeepSeekProvider(Settings())


def test_api_key_is_not_printed():
    assert "secret" not in repr(Settings(api_key="secret"))


@pytest.mark.parametrize("name", ["extraction_zh_v1", "extraction_en_v1", "extraction_en_v2"])
def test_prompts_load(name):
    prompt = load_prompt(name)
    assert '"items"' in prompt and prompt == prompt.strip()
