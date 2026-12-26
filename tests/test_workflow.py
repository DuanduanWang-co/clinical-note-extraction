import json

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.prompts import load_prompt
from app.providers.base import ProviderError
from app.providers.deepseek import DeepSeekProvider
from app.providers.fake import FakeProvider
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


def test_run_rejects_malformed_output():
    with pytest.raises(ValidationError):
        run(FakeProvider('{"items": [{"name": "x"}]}'), NOTE, "提示词")


def test_missing_api_key_is_reported():
    with pytest.raises(ProviderError, match="DEEPSEEK_API_KEY"):
        DeepSeekProvider(Settings())


def test_api_key_is_not_printed():
    assert "secret" not in repr(Settings(api_key="secret"))


@pytest.mark.parametrize("name", ["extraction_zh_v1", "extraction_en_v1", "extraction_en_v2"])
def test_prompts_load(name):
    prompt = load_prompt(name)
    assert '"items"' in prompt and prompt == prompt.strip()
