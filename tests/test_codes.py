import xml.etree.ElementTree as ET

import pytest

from app.repositories.codes import CodeLibrary, write_library
from evaluate_codes import SAMPLE, rank, read_sample, same
from pipelines.prepare_icd10 import build, usable

TABULAR = """<t><version>2027</version><chapter><section>
<diag><name>I10</name><desc>Essential (primary) hypertension</desc>
  <includes><note>high blood pressure</note></includes></diag>
<diag><name>N28</name><desc>Other disorders of kidney</desc>
  <diag><name>N28.9</name><desc>Disorder of kidney, unspecified</desc></diag></diag>
<diag><name>M25</name><desc>Other joint disorder</desc>
  <diag><name>M25.56</name><desc>Pain in knee</desc>
    <diag><name>M25.561</name><desc>Pain in right knee</desc></diag>
    <diag><name>M25.562</name><desc>Pain in left knee</desc></diag>
    <diag><name>M25.569</name><desc>Pain in unspecified knee</desc></diag></diag></diag>
<diag><name>S05</name><desc>Injury of eye</desc><sevenChrDef/>
  <diag><name>S05.3</name><desc>Laceration of eye</desc></diag></diag>
<diag><name>C50</name><desc>Malignant neoplasm of breast</desc></diag>
<diag><name>C79.9</name><desc>Secondary malignant neoplasm</desc></diag>
<diag><name>G93.2</name><desc>Benign intracranial hypertension</desc></diag>
</section></chapter></t>"""
INDEX = """<i><letter>
<mainTerm><title>Hypertension, hypertensive<nemod>(accelerated) (benign)</nemod></title><code>I10</code>
  <term level="1"><title>benign, intracranial</title><code>G93.2</code></term></mainTerm>
<mainTerm><title>Pain</title><term level="1"><title>knee</title><code>M25.56-</code></term></mainTerm>
<mainTerm><title>Ghost</title><code>Z99.99</code></mainTerm>
</letter></i>"""
NEOPLASM = """<i><letter><mainTerm><title>Neoplasm</title>
<term level="1"><title>breast</title><cell col="2">C50</cell><cell col="9">I10</cell></term>
</mainTerm></letter></i>"""


@pytest.fixture
def library(tmp_path):
    codes, wordings = build(ET.fromstring(TABULAR), [ET.fromstring(INDEX), ET.fromstring(NEOPLASM)])
    path = tmp_path / "codes.db"
    write_library(path, "2027", codes, wordings)
    return CodeLibrary(path)


def found(library, name):
    return [candidate.code for candidate in library.search(name)]


def test_index_wordings():
    codes, wordings = build(ET.fromstring(TABULAR), [ET.fromstring(INDEX), ET.fromstring(NEOPLASM)])
    assert {"I10", "M25.569"} <= {code for code, *_ in codes} and "M25.56" not in {code for code, *_ in codes}
    assert {("I10", "Hypertension"), ("I10", "hypertensive"), ("I10", "high blood pressure"),
            ("G93.2", "Hypertension benign, intracranial"), ("M25.569", "Pain knee"),
            ("C50", "malignant Neoplasm breast")} <= set(wordings)
    assert not any("Ghost" in wording or "accelerated" in wording for _, wording in wordings)


@pytest.mark.parametrize("name, code", [
    ("high blood pressure", "I10"),
    ("Hypertension", "I10"),
    ("renal disorder", "N28.9"),
    ("breast cancer", "C50"),
    ("knee pain", "M25.569"),
    ("pain in the left knee", "M25.562"),
])
def test_best_match(library, name, code):
    assert found(library, name)[0] == code


def test_secondary_to_is_not_read_as_metastasis(library):
    assert "C79.9" not in found(library, "hypertension secondary to knee")
    assert "C79.9" in found(library, "metastasis")


@pytest.mark.parametrize("name", ["", "of the left", '"', "zzz", "NOT OR (", "pain*"])
def test_odd_names_do_not_fail(library, name):
    assert isinstance(library.search(name), list)


def test_limit_and_extension(library):
    assert len(library.search("pain in the left knee", 1)) == 1
    [candidate] = library.search("laceration")
    assert candidate.code == "S05.3" and candidate.extension
    assert library.has("S05.3XXA") and library.has("I10") and not library.has("I10.9")


def test_missing_library(tmp_path):
    with pytest.raises(FileNotFoundError, match="prepare_icd10"):
        CodeLibrary(tmp_path / "none.db")


def test_group_without_unspecified_member_has_no_code():
    from pipelines.prepare_icd10 import Code
    assert usable({"A": Code("A", "a", None, children=["A.1"]), "A.1": Code("A.1", "b", "A")}, "A") is None


def test_matching():
    assert same("S05.3", "S05.3XXA", True) and not same("S05.3", "S05.3XXA", False)
    assert rank(["a", "b"], "b", str.__eq__) == 2 and rank(["a"], "b", str.__eq__) is None
    assert {len(read_sample(SAMPLE, split)) for split in ("train", "dev")} == {130}
