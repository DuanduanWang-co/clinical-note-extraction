import json

import pytest

from app.core.prompts import Prompts, load_prompts
from app.providers.base import ProviderError
from app.providers.fake import FakeProvider
from app.services.extraction import fill
from app.workflows.extraction import run_agent

NOTE = "过敏史：青霉素过敏。血压 158/96 mmHg，长期服用氨氯地平。"
PROMPTS = Prompts("系统", "补漏 {items} {note}", "修正 {items} {note}")
GOOD = ("青霉素", "青霉素过敏")
FAKE = ("头孢", "头孢过敏")          # 依据是编造的
MISQUOTED = ("青霉素", "对青霉素类过敏")  # 名称对，依据被改写
MISNAMED = ("高血压", "血压 158/96")  # 依据真实，名称对不上


def reply(*pairs) -> str:
    return json.dumps({"items": [
        {"category": "allergy", "name": name, "status": "present", "evidence": evidence}
        for name, evidence in pairs
    ]})


def revision(action: str, name=None, evidence=None, key: int = 0) -> str:
    return json.dumps({"revisions": [{"id": key, "action": action, "name": name, "evidence": evidence}]})


def agent(*replies, recall=False):
    provider = FakeProvider(*replies)
    return run_agent(provider, NOTE, PROMPTS, recall), provider


def names(result) -> list:
    return [c.item.name for c in result.items]


def test_clean_result_passes_without_revision():
    result, _ = agent(reply(GOOD))
    assert result.calls == 1 and not result.needs_review


def test_recall_adds_new_items_and_skips_repeats():
    result, _ = agent(reply(GOOD), reply(GOOD, ("氨氯地平", "长期服用氨氯地平")), recall=True)
    assert [(c.item.name, c.origin) for c in result.items] == [("青霉素", "extract"), ("氨氯地平", "recall")]
    assert [c.needs_review for c in result.items] == [False, True]


def test_recall_is_off_by_default():
    provider = FakeProvider(reply(GOOD), reply(("氨氯地平", "长期服用氨氯地平")))
    result = run_agent(provider, NOTE, PROMPTS)
    assert names(result) == ["青霉素"] and len(provider.calls) == 1


def test_only_failed_items_are_sent_for_revision():
    result, provider = agent(reply(GOOD, FAKE), revision("drop", key=1))
    question = provider.calls[1][1]
    assert "头孢" in question and '"name": "青霉素"' not in question
    assert names(result) == ["青霉素"]


def test_fix_is_checked_again():
    result, _ = agent(reply(MISQUOTED), revision("fix", *GOOD))
    assert names(result) == ["青霉素"]
    assert result.items[0].original_name == "青霉素" and not result.needs_review


def test_bad_fix_is_retried_then_sent_to_human():
    result, _ = agent(reply(FAKE), revision("fix", *FAKE), revision("fix", *FAKE), reply())
    assert result.calls == 3  # 抽取、两轮修正，之后停止
    assert result.items[0].needs_review


def test_kept_item_goes_to_human_without_asking_again():
    result, _ = agent(reply(MISNAMED), revision("keep"))
    assert result.calls == 2 and result.items[0].needs_review


def test_dropping_fabricated_evidence_is_recorded():
    result, _ = agent(reply(FAKE), revision("drop"))
    assert result.items == [] and result.dropped[0].item.name == "头孢"
    assert result.needs_review


def test_item_with_real_evidence_is_never_dropped():
    result, _ = agent(reply(MISNAMED), revision("drop"))
    assert names(result) == ["高血压"] and result.items[0].needs_review and result.dropped == []


def test_unknown_id_is_ignored():
    result, _ = agent(reply(GOOD, FAKE), revision("drop", key=0), revision("drop", key=9))
    assert names(result) == ["青霉素", "头孢"]


def test_later_failure_keeps_earlier_result():
    result, _ = agent(reply(GOOD, FAKE), ProviderError("断网"), ProviderError("断网"), recall=True)
    assert names(result) == ["青霉素", "头孢"]
    assert len(result.notices) == 2 and result.needs_review


def test_first_extraction_failure_is_raised():
    with pytest.raises(ProviderError):
        agent(ProviderError("断网"))


def test_fix_to_existing_item_is_merged():
    partial = ("氨氯", "服用了氨氯")
    full = ("氨氯地平", "长期服用氨氯地平")
    result, _ = agent(reply(full, partial), revision("fix", *full, key=1))
    assert names(result) == ["氨氯地平"]


def test_fix_that_loses_meaning_is_rejected():
    note = "Her pupils were dilated."
    bad = json.dumps({"items": [{"category": "abnormal_finding", "name": "dilated pupils",
                                 "status": "present", "evidence": note}]})
    shorten = revision("fix", "pupils", note)
    provider = FakeProvider(bad, shorten, shorten)
    result = run_agent(provider, note, PROMPTS)
    assert names(result) == ["dilated pupils"] and result.items[0].needs_review
    assert "it lost: dilated" in provider.calls[2][1]


def test_fix_cannot_swap_one_drug_for_another():
    result, _ = agent(reply(FAKE), revision("fix", *GOOD), revision("keep"))
    assert names(result) == ["头孢"] and result.items[0].needs_review


def test_note_with_placeholder_text_is_untouched():
    assert fill("{items}|{note}", "原文 {items}", []) == "[]|原文 {items}"


@pytest.mark.parametrize("names", [
    ("extraction_zh_v1", "recall_zh_v2", "revise_zh_v2"),
    ("extraction_en_v2", "recall_en_v2", "revise_en_v2"),
])
def test_templates_have_placeholders(names):
    prompts = load_prompts(*names)
    for template in (prompts.recall, prompts.revise):
        assert template.count("{note}") == 1 and template.count("{items}") == 1
