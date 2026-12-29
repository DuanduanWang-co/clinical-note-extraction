import json

import pytest

from app.core.prompts import CURRENT, Prompts, load_prompts
from app.providers.base import ProviderError
from app.providers.fake import FakeProvider
from app.services.extraction import fill
from app.workflows.extraction import run_agent

NOTE = "Allergies: penicillin allergy. Blood pressure 158/96 mmHg, on long-term amlodipine."
PROMPTS = Prompts("system", "recall {items} {note}", "revise {items} {note}")
GOOD = ("penicillin", "penicillin allergy")
FAKE = ("cephalosporin", "cephalosporin allergy")  # the evidence is made up
MISQUOTED = ("penicillin", "allergic to penicillin")  # right name, reworded evidence
MISNAMED = ("hypertension", "Blood pressure 158/96")  # real evidence, different name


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
    result, _ = agent(reply(GOOD), reply(GOOD, ("amlodipine", "on long-term amlodipine")), recall=True)
    assert [(c.item.name, c.origin) for c in result.items] == [
        ("penicillin", "extract"), ("amlodipine", "recall")]
    assert [c.needs_review for c in result.items] == [False, True]


def test_recall_is_off_by_default():
    provider = FakeProvider(reply(GOOD), reply(("amlodipine", "on long-term amlodipine")))
    result = run_agent(provider, NOTE, PROMPTS)
    assert names(result) == ["penicillin"] and len(provider.calls) == 1


def test_only_failed_items_are_sent_for_revision():
    result, provider = agent(reply(GOOD, FAKE), revision("drop", key=1))
    question = provider.calls[1][1]
    assert "cephalosporin" in question and '"name": "penicillin"' not in question
    assert names(result) == ["penicillin"]


def test_fix_is_checked_again():
    result, _ = agent(reply(MISQUOTED), revision("fix", *GOOD))
    assert names(result) == ["penicillin"]
    assert result.items[0].original_name == "penicillin" and not result.needs_review


def test_bad_fix_is_retried_then_sent_to_human():
    result, _ = agent(reply(FAKE), revision("fix", *FAKE), revision("fix", *FAKE), reply())
    assert result.calls == 3  # extraction and two revision rounds, then stop
    assert result.items[0].needs_review


def test_kept_item_goes_to_human_without_asking_again():
    result, _ = agent(reply(MISNAMED), revision("keep"))
    assert result.calls == 2 and result.items[0].needs_review


def test_dropping_fabricated_evidence_is_recorded():
    result, _ = agent(reply(FAKE), revision("drop"))
    assert result.items == [] and result.dropped[0].item.name == "cephalosporin"
    assert result.needs_review


def test_item_with_real_evidence_is_never_dropped():
    result, _ = agent(reply(MISNAMED), revision("drop"))
    assert names(result) == ["hypertension"] and result.items[0].needs_review and result.dropped == []


def test_unknown_id_is_ignored():
    result, _ = agent(reply(GOOD, FAKE), revision("drop", key=0), revision("drop", key=9))
    assert names(result) == ["penicillin", "cephalosporin"]


def test_later_failure_keeps_earlier_result():
    result, _ = agent(reply(GOOD, FAKE), ProviderError("offline"), ProviderError("offline"), recall=True)
    assert names(result) == ["penicillin", "cephalosporin"]
    assert len(result.notices) == 2 and result.needs_review


def test_first_extraction_failure_is_raised():
    with pytest.raises(ProviderError):
        agent(ProviderError("offline"))


def test_fix_to_existing_item_is_merged():
    partial = ("amlodipine", "took amlodipine")
    full = ("long-term amlodipine", "on long-term amlodipine")
    result, _ = agent(reply(full, partial), revision("fix", *full, key=1))
    assert names(result) == ["long-term amlodipine"]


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
    assert names(result) == ["cephalosporin"] and result.items[0].needs_review


def test_note_with_placeholder_text_is_untouched():
    assert fill("{items}|{note}", "note {items}", []) == "[]|note {items}"


def test_templates_have_placeholders():
    prompts = load_prompts(*CURRENT)
    for template in (prompts.recall, prompts.revise):
        assert template.count("{note}") == 1 and template.count("{items}") == 1


def test_unconfirmed_diagnosis_is_marked_suspected():
    note = "She was treated for possible sepsis."
    found = json.dumps({"items": [{"category": "diagnosis", "name": "sepsis", "status": "present",
                                   "evidence": "treated for possible sepsis"}]})
    result = run_agent(FakeProvider(found), note, PROMPTS)
    assert result.items[0].item.status == "suspected" and not result.needs_review
