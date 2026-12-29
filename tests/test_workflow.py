import json

import pytest

from app.core.config import DEEPSEEK, Settings
from app.core.prompts import load_prompt
from app.providers.base import Completion, ProviderError
from app.providers.chat import ChatProvider
from app.providers.fake import FakeProvider
from app.services.extraction import InvalidOutput
from app.workflows.extraction import run

NOTE = "Allergies: penicillin allergy."


def reply(*pairs) -> str:
    return json.dumps({"items": [
        {"category": "allergy", "name": name, "status": "present", "evidence": evidence}
        for name, evidence in pairs
    ]})


def test_run_checks_every_item():
    provider = FakeProvider(reply(("penicillin", "penicillin allergy"),
                                  ("cephalosporin", "cephalosporin allergy")))
    result = run(provider, NOTE, "prompt")
    assert [(c.item.name, c.verdict) for c in result.items] == [
        ("penicillin", "verified"), ("cephalosporin", "not_found")]
    assert provider.calls == [("prompt", NOTE)]
    assert (result.prompt_tokens, result.completion_tokens) == (1, 1)


def test_format_error_is_retried_with_reason():
    provider = FakeProvider('{"items": [{"name": "x"}]}', "", reply(("penicillin", "penicillin allergy")))
    result = run(provider, NOTE, "prompt")
    assert len(result.items) == 1 and result.calls == 3
    assert result.completion_tokens == 3
    assert "items.0.category" in provider.calls[1][1]


def test_truncated_output_is_retried():
    cut = Completion(reply(("penicillin", "penicillin allergy")), truncated=True)
    provider = FakeProvider(cut, reply())
    assert run(provider, NOTE, "prompt").items == []
    assert "cut off" in provider.calls[1][1]


def test_gives_up_after_repeated_bad_output():
    provider = FakeProvider("bad", "bad", "bad", reply())
    with pytest.raises(InvalidOutput):
        run(provider, NOTE, "prompt")
    assert len(provider.calls) == 3


def test_missing_api_key_is_reported():
    with pytest.raises(ProviderError, match="DEEPSEEK_API_KEY"):
        ChatProvider(DEEPSEEK, Settings())


def test_api_key_is_not_printed():
    config = DEEPSEEK.with_key("secret")
    assert "secret" not in repr(Settings((config,))) + config.model_dump_json()


@pytest.mark.parametrize("name", ["extraction_en_v1", "extraction_en_v2", "extraction_en_v3",
                                  "extraction_en_v4"])
def test_prompts_load(name):
    prompt = load_prompt(name)
    assert '"items"' in prompt and prompt == prompt.strip()
