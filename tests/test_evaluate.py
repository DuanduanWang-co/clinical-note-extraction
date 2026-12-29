import json

import pytest

import evaluate
from app.providers.base import ProviderError
from app.providers.fake import FakeProvider
from app.schema import Item
from evaluate import dedupe, is_ignored, match, term, to_scored


def item(name: str, status: str = "present", category: str = "problem") -> dict:
    return {"category": category, "name": name, "status": status}


def test_term_merges_plurals():
    assert term("masses") == term("mass")
    assert term("lesions") == term("lesion")
    assert term("diagnosis") == "diagnosis"


def test_dedupe_keeps_different_status():
    assert len(dedupe([item("mass"), item("masses"), item("mass", "negated")])) == 2


def test_match_prefers_same_status():
    gold = [item("breast cancer"), item("breast cancer", "negated")]
    assert match(gold, [item("breast cancer", "negated")]) == [(0, 1)]


def test_lab_item_is_ignored():
    assert is_ignored(item("elevated bilirubin"), [item("jaundice")], {"tests": ["bilirubin"], "values": []})


def test_item_related_to_gold_is_not_ignored():
    assert not is_ignored(item("liver mass"), [item("mass")], {"tests": ["liver"], "values": []})


def test_medication_is_never_ignored():
    assert not is_ignored(item("insulin", category="medication"), [], {"tests": ["insulin"], "values": []})


def test_unrelated_item_is_not_ignored():
    assert not is_ignored(item("fever"), [], {"tests": ["bilirubin"], "values": []})


def test_generic_lab_value_needs_exact_name():
    ignored = {"tests": [], "values": ["enlarged", "round nuclei"]}
    assert not is_ignored(item("enlarged appendix"), [], ignored)
    assert is_ignored(item("round nuclei"), [], ignored)


def test_suspected_is_scored_as_present():
    suspected = Item(category="diagnosis", name="sepsis", status="suspected", evidence="possible sepsis")
    scored = to_scored(suspected)
    assert (scored["category"], scored["status"]) == ("problem", "present")
    assert suspected.status == "suspected"


EMPTY = '{"items": []}'
FOUND = json.dumps({"items": [
    {"category": "medication", "name": "aspirin", "status": "present", "evidence": "took aspirin"}]})


def test_agent_result_survives_cache(tmp_path, monkeypatch):
    provider = FakeProvider(EMPTY, FOUND)
    monkeypatch.setattr(evaluate, "OUTPUT", tmp_path)
    monkeypatch.setattr(evaluate, "get_provider", lambda offline: provider)
    first = evaluate.predict_agent("1", "He took aspirin.", "v2", fresh=False, recall=True)
    again = evaluate.predict_agent("1", "He took aspirin.", "v2", fresh=False, recall=True)
    assert first == again and first.items[0].origin == "recall"
    assert len(provider.calls) == 2


def test_recall_and_default_do_not_share_cache(tmp_path, monkeypatch):
    provider = FakeProvider(EMPTY, FOUND)
    monkeypatch.setattr(evaluate, "OUTPUT", tmp_path)
    monkeypatch.setattr(evaluate, "get_provider", lambda offline: provider)
    evaluate.predict_agent("1", "He took aspirin.", "v2", fresh=False, recall=True)
    assert evaluate.predict_agent("1", "He took aspirin.", "v2", fresh=False).items == []


def test_incomplete_result_is_not_cached(tmp_path, monkeypatch):
    provider = FakeProvider(EMPTY, ProviderError("offline"))
    monkeypatch.setattr(evaluate, "OUTPUT", tmp_path)
    monkeypatch.setattr(evaluate, "get_provider", lambda offline: provider)
    assert evaluate.predict_agent("1", "note", "v2", fresh=False, recall=True).notices
    assert not list(tmp_path.rglob("*agent*"))


def test_offline_never_builds_a_provider():
    with pytest.raises(ProviderError):
        evaluate.get_provider(offline=True)
