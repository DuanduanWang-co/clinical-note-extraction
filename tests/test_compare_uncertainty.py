"""All sentences here are made up."""
import csv
import sys
from importlib.util import find_spec

import pytest

import compare_uncertainty as cu


def mention(text, name, label="possible", note="n1"):
    start = text.index(name)
    return cu.Mention(note, text, start, start + len(name), label)


def write(path, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, rows[0])
        writer.writeheader()
        writer.writerows(rows)


def make_dataset(folder, start="9"):
    write(folder / "entity_annotations.csv", [
        {"entity_id": "1", "note_id": "n1", "start": 0, "end": 1, "entity_label": "disorder"},
        {"entity_id": "2", "note_id": "n1", "start": 0, "end": 1, "entity_label": "medication"}])
    row = {"entity_id": "1", "note_id": "n1", "text": "Possible pneumonia.", "entity_text": "pneumonia",
           "entity_start": start, "entity_end": "18", "assertion_label": "possible"}
    write(folder / "assertion_sentences.csv", [row, {**row, "entity_id": "2"}])


def test_only_disorders_are_loaded(tmp_path):
    make_dataset(tmp_path)
    [loaded] = cu.load_mentions(tmp_path)
    assert (loaded.name, loaded.label) == ("pneumonia", "possible")


def test_split_is_fixed_and_by_note():
    mentions = [mention("Possible pneumonia.", "pneumonia", note=f"n{i % 10}") for i in range(30)]
    parts = cu.split_notes(mentions, dev_notes=4)
    dev, test = ({m.note_id for m in parts[name]} for name in ("dev", "test"))
    assert len(dev) == 4 and len(test) == 6 and not dev & test
    assert cu.split_notes(mentions[::-1], dev_notes=4)["dev"][0].note_id in dev


def test_scores():
    mentions = [mention("Possible pneumonia.", "pneumonia", label, note)
                for label, note in [("possible", "a"), ("possible", "b"), ("present", "b"), ("absent", "c")]]
    report = cu.run(mentions, {"ours": lambda m: m.label != "absent" and m.note_id == "b"})
    ours = report["all"]["methods"]["ours"]
    assert ours["counts"] == {"found": 1, "missed": 1, "wrong": 1, "correct": 1}
    assert ours["precision"] == ours["recall"] == ours["f1"] == 0.5
    assert ours["flagged_by_label"] == {"possible": 1, "present": 1}
    assert report["present_or_possible"]["mentions"] == 3
    assert report["all"]["methods"]["none"]["f1"] == 0


def test_either_flags_what_one_of_them_flags():
    mentions = [mention("Possible pneumonia.", "pneumonia", note=note) for note in "abc"]
    report = cu.run(mentions, {"ours": lambda m: m.note_id == "a", "medspacy": lambda m: m.note_id == "b"})
    assert report["all"]["methods"]["either"]["counts"] == {"found": 2, "missed": 1}


def test_errors_do_not_quote_the_data(tmp_path, monkeypatch):
    make_dataset(tmp_path, start="SECRET")
    monkeypatch.setattr(cu, "DATA", tmp_path)
    monkeypatch.setattr(sys, "argv", ["compare_uncertainty.py"])
    with pytest.raises(SystemExit) as stopped:
        cu.main()
    assert "ValueError" in str(stopped.value) and "SECRET" not in str(stopped.value)


@pytest.mark.parametrize("text, name, expected", [
    ("Findings are concerning for possible pneumonia.", "pneumonia", True),
    ("Pneumonia was treated with antibiotics.", "Pneumonia", False),
    ("No evidence of pneumonia.", "pneumonia", False),
])
def test_medspacy(text, name, expected):
    if not find_spec("medspacy"):
        pytest.skip("medspaCy is installed in its own environment")
    assert cu.load_medspacy()(mention(text, name)) is expected
