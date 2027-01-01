import json

import pytest

from app.core.prompts import CODES, load_prompt
from app.providers.fake import FakeProvider
from app.repositories.codes import Candidate
from app.schema import Item
from app.services.coding import MAX_CANDIDATES, find_candidates, suggest
from app.services.extraction import InvalidOutput

LIBRARY = {"ALS": [], "amyotrophic lateral sclerosis": ["G12.21", "G12.20"], "hypertension": ["I10", "I15.0"]}


def search(name, limit):
    return [Candidate(code, f"title {code}", name, False) for code in LIBRARY.get(name, [])][:limit]


def item(name):
    return Item(category="diagnosis", name=name, status="present", evidence=f"He has {name}.")


def terms(*entries):
    return json.dumps({"diagnoses": [{"id": key, "terms": list(words)} for key, words in entries]})


def choices(*entries):
    return json.dumps({"choices": [{"id": key, "code": code} for key, code in entries]})


def codes(provider, *names):
    found = suggest(provider, search, [item(name) for name in names], "TERMS", "CHOOSE")
    return [suggestion.chosen and suggestion.chosen.code for suggestion in found]


def test_rewritten_name_finds_the_code():
    provider = FakeProvider(terms((0, ["amyotrophic lateral sclerosis"]), (1, [])),
                            choices((1, "I10"), (0, "G12.21")))
    assert codes(provider, "ALS", "hypertension") == ["G12.21", "I10"]
    assert [system for system, _ in provider.calls] == ["TERMS", "CHOOSE"]
    shown = json.loads(provider.calls[1][1])
    assert shown[0]["candidates"] == {"G12.21": "title G12.21", "G12.20": "title G12.20"}


@pytest.mark.parametrize("reply", [
    choices((0, "Z99.99")),  # made up
    choices((0, "G12.21")),  # a real code, but not a candidate here
    choices((0, None)),
    choices((7, "I10")),     # unknown id
    choices(),
])
def test_only_a_candidate_can_be_chosen(reply):
    assert codes(FakeProvider(terms(), reply), "hypertension") == [None]


def test_without_candidates_the_model_is_not_asked_to_choose():
    provider = FakeProvider(terms())
    assert codes(provider, "ALS") == [None] and len(provider.calls) == 1


def test_no_items_means_no_calls():
    provider = FakeProvider()
    assert codes(provider) == [] and not provider.calls


def test_unusable_replies_are_reported():
    with pytest.raises(InvalidOutput):
        codes(FakeProvider("x", "x", "x"), "hypertension")


def test_candidates_are_taken_in_turn_and_limited():
    def many(name, limit):
        return [Candidate(f"{name}{n}", "", name, False) for n in range(limit)]
    found = [candidate.code for candidate in find_candidates(many, ["a", "b", "a"])]
    assert found[:4] == ["a0", "b0", "a1", "b1"] and len(found) == MAX_CANDIDATES


def test_prompts_exist():
    assert all("JSON" in load_prompt(name) for name in CODES)
