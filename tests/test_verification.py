from app.schema import Item
from app.services.verification import find_spans, lost_words, verify

NOTE = "Allergies: penicillin allergy. Blood pressure 158/96 mmHg."


def make(name: str, evidence: str) -> Item:
    return Item(category="allergy", name=name, status="present", evidence=evidence)


def test_verified():
    assert verify(make("penicillin", "penicillin allergy"), NOTE) == "verified"


def test_ignores_width_and_spaces():
    assert verify(make("blood pressure", "Blood pressure 158\uff0f96mmHg"), NOTE) == "verified"


def test_name_not_in_evidence():
    assert verify(make("cephalosporin", "penicillin allergy"), NOTE) == "review"


def test_fabricated_evidence():
    assert verify(make("cephalosporin", "cephalosporin allergy"), NOTE) == "not_found"


def test_empty_evidence():
    assert verify(make("penicillin", "  "), NOTE) == "not_found"


def test_no_match_inside_english_word():
    note = "The patient denied painful urination."
    assert verify(make("pain", "painful urination"), note) == "review"


def test_lost_words_ignores_order_and_fillers():
    assert lost_words("right upper quadrant pain", "pain in the right upper quadrant") == []
    assert lost_words("neuroendocrine tumor", "neuroendocrine (carcinoid) tumor") == []


def test_lost_words_finds_dropped_meaning():
    assert lost_words("impaired motor skills", "Motor skills") == ["impaired"]
    assert lost_words("elevated blood pressure", "blood pressure") == ["elevated"]


def test_spans_point_into_the_original_text():
    text = "Fever.\r\nNo  FEVER\uff0c feverish. \ufb01ne"
    assert [text[a:b] for a, b in find_spans(text, "fever")] == ["Fever", "FEVER"]
    assert [text[a:b] for a, b in find_spans(text, "no fever,")] == ["No  FEVER\uff0c"]
    assert [text[a:b] for a, b in find_spans(text, "fine")] == ["\ufb01ne"]
    assert find_spans(text, "cough") == find_spans(text, " ") == []
