from evaluate import dedupe, is_ignored, match, term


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
