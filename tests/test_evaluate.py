from evaluate import dedupe, match, term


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
