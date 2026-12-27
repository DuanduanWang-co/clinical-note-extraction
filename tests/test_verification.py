from app.schema import Item
from app.services.verification import lost_words, verify

NOTE = "过敏史：青霉素过敏。血压 158/96 mmHg。"


def make(name: str, evidence: str) -> Item:
    return Item(category="allergy", name=name, status="present", evidence=evidence)


def test_verified():
    assert verify(make("青霉素", "青霉素过敏"), NOTE) == "verified"


def test_ignores_width_and_spaces():
    assert verify(make("血压", "血压158/96mmHg"), NOTE) == "verified"


def test_name_not_in_evidence():
    assert verify(make("头孢", "青霉素过敏"), NOTE) == "review"


def test_fabricated_evidence():
    assert verify(make("头孢", "头孢过敏"), NOTE) == "not_found"


def test_empty_evidence():
    assert verify(make("青霉素", "  "), NOTE) == "not_found"


def test_no_match_inside_english_word():
    note = "The patient denied painful urination."
    assert verify(make("pain", "painful urination"), note) == "review"


def test_lost_words_ignores_order_and_fillers():
    assert lost_words("right upper quadrant pain", "pain in the right upper quadrant") == []
    assert lost_words("neuroendocrine tumor", "neuroendocrine (carcinoid) tumor") == []


def test_lost_words_finds_dropped_meaning():
    assert lost_words("impaired motor skills", "Motor skills") == ["impaired"]
    assert lost_words("血压升高", "血压") == ["升", "高"]
