import json

import pytest

from pipelines import prepare_data
from pipelines.prepare_data import load_gold, load_ignored, prepare, split_ids, validate

TEXT = "No fever. Father had asthma."
ANN = (
    "T1\tSign_symptom 3 8\tfever\nE1\tSign_symptom:T1 \nA1\tPOLARITY E1 NEG\n"
    "T2\tFamily_history 10 27\tFather had asthma\nT3\tDisease_disorder 21 27\tasthma\n"
)


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare_data, "SPLIT_SIZES", {"dev": 1, "test": 2})
    folder = tmp_path / "source"
    folder.mkdir()
    for i in range(4):
        (folder / f"{i}.txt").write_text(f"{TEXT} Case {i}.", encoding="utf-8")
        (folder / f"{i}.ann").write_text(ANN, encoding="utf-8")
    return folder


def test_load_gold_reads_status_and_position():
    assert [(g["name"], g["status"], g["start"], g["end"]) for g in load_gold(ANN)] == [
        ("fever", "negated", 3, 8),
        ("asthma", "family", 21, 27),
    ]


def test_only_uncertain_diseases_are_marked():
    ann = ANN + "A2\tPOLARITY T3 UNCERTAIN\n"
    assert [g["uncertain"] for g in load_gold(ann)] == [False, True]
    assert not any(g["uncertain"] for g in load_gold(ANN.replace("NEG", "UNCERTAIN")))


def test_validate_accepts_discontinuous_span():
    assert validate("left upper arm", "T1\tSign_symptom 0 4;11 14\tleft arm") == ([], [])


def test_validate_rejects_shifted_annotation():
    errors, _ = validate(TEXT, "T1\tSign_symptom 4 9\tfever")
    assert len(errors) == 1


def test_validate_only_warns_for_unscored_label():
    errors, warnings = validate(TEXT, "T1\tDosage 4 9\tfever\nT2\tSign_symptom 3 8\tfever")
    assert errors == [] and len(warnings) == 1


@pytest.mark.parametrize("ann", [
    "T1\tSign_symptom x 8\tfever",
    "T1\tSign_symptom 3 8",
    "E1\tSign_symptom:T9 ",
])
def test_validate_rejects_broken_annotation(ann):
    assert validate(TEXT, ann)[0]


def test_split_is_stable_and_disjoint():
    ids = [str(i) for i in range(200)]
    first, again = split_ids(ids), split_ids(reversed(ids))
    assert first == again
    assert len(first["dev"]) == 20 and len(first["test"]) == 50
    assert not set(first["dev"]) & set(first["test"])


def test_prepare_writes_splits(source, tmp_path):
    output = tmp_path / "out"
    assert prepare(source, output)["errors"] == []
    lines = (output / "test.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["gold"][0]["name"] == "fever"


@pytest.mark.parametrize("break_it", [
    lambda folder: (folder / "0.ann").unlink(),
    lambda folder: (folder / "0.txt").write_text("", encoding="utf-8"),
    lambda folder: (folder / "0.txt").write_bytes((folder / "1.txt").read_bytes()),
    lambda folder: (folder / "0.txt").write_bytes(b"\xb7\xa2"),
])
def test_prepare_writes_nothing_on_error(source, tmp_path, break_it):
    break_it(source)
    assert prepare(source, tmp_path / "out")["errors"]
    assert not (tmp_path / "out").exists()


def test_load_ignored_separates_tests_and_values():
    ann = "T1\tLab_value 0 4\thigh\nT2\tDiagnostic_procedure 5 8\tCRP\nT3\tDiagnostic_procedure 9 12\tCRP"
    assert load_ignored(ann) == {"tests": ["CRP"], "values": ["high"]}
