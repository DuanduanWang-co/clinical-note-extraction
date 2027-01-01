"""Build the searchable ICD-10-CM library from the CDC files.

Usage: python -m pipelines.prepare_icd10

Each code is stored with every wording the CDC files give for it: its title, its inclusion terms, and the
entries of the disease index and the neoplasm table, such as "high blood pressure" for I10.
"""
import argparse
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.repositories.codes import write_library

SOURCE = Path("data/external/icd10cm")
LIBRARY = Path("data/processed/icd10cm.db")
NEOPLASMS = {"2": "malignant", "3": "secondary malignant metastasis", "4": "carcinoma in situ", "5": "benign",
             "6": "uncertain behavior", "7": "unspecified behavior mass tumor"}
MAX_FORMS = 8


@dataclass
class Code:
    code: str
    title: str
    parent: str | None
    extension: bool = False  # needs a 7th character, such as A for the first visit
    children: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)


def text_of(element: ET.Element | None) -> str:
    return " ".join("".join(element.itertext()).split()) if element is not None else ""


def read_tabular(root: ET.Element) -> dict[str, Code]:
    codes: dict[str, Code] = {}

    def add(element: ET.Element, parent: str | None, extension: bool) -> None:
        code = Code(text_of(element.find("name")), text_of(element.find("desc")), parent,
                    extension or element.find("sevenChrDef") is not None)
        code.terms = [text_of(note) for kind in ("inclusionTerm", "includes")
                      for note in element.findall(f"{kind}/note")]
        codes[code.code] = code
        for child in element.findall("diag"):
            code.children.append(text_of(child.find("name")))
            add(child, code.code, code.extension)

    for element in root.iterfind("chapter/section/diag"):
        add(element, None, False)
    return codes


def title_forms(element: ET.Element | None) -> list[str]:
    """Ways to read an index title. Words in <nemod> are optional and left out.

    "Infarct, infarction" lists two forms of one word, so each is used alone. "benign, intracranial" does not.
    """
    if element is None:
        return [""]
    optional = {id(part) for part in element.iter("nemod")}
    words = (element.text or "") + "".join(
        ("" if id(part) in optional else text_of(part)) + " " + (part.tail or "") for part in element)
    title = " ".join(words.split())
    forms = [form.strip() for form in title.split(",")]
    related = len(forms) > 1 and all(forms) and len({form[:4].lower() for form in forms}) == 1
    return forms if related else [title]


def read_index(root: ET.Element) -> Iterator[tuple[str, str]]:
    """Yield (wording, code). A nested entry is read together with the entries above it."""
    def walk(element: ET.Element, above: list[str]) -> Iterator[tuple[str, str]]:
        forms = title_forms(element.find("title"))
        wordings = [f"{start} {form}".strip() for start in above for form in forms]
        for wording in wordings:
            for code in element.findall("code"):
                yield wording, text_of(code)
            for cell in element.findall("cell"):
                if cell.get("col") in NEOPLASMS:
                    yield f"{NEOPLASMS[cell.get('col')]} {wording}", text_of(cell)
        for child in element.findall("term"):
            yield from walk(child, wordings[:MAX_FORMS])

    for element in root.iterfind("letter/mainTerm"):
        yield from walk(element, [""])


def usable(codes: dict[str, Code], code: str) -> str | None:
    """The code to suggest for an entry. A group of codes stands for its unspecified member, if it has one."""
    code = code.rstrip("-").rstrip(".")
    while code in codes and codes[code].children:
        plain = [child for child in codes[code].children
                 if re.search(r"\bunspecified\b", codes[child].title, re.IGNORECASE)]
        if not plain:
            return None
        code = plain[-1]
    return code if code in codes else None


def build(tabular: ET.Element, indexes: list[ET.Element]) -> tuple[list[tuple], list[tuple]]:
    """Return rows (code, title, extension) and (code, wording). Only codes without subdivisions are kept."""
    codes = read_tabular(tabular)
    wordings = {(code.code, code.title) for code in codes.values() if not code.children}
    for code in codes.values():
        if target := usable(codes, code.code):
            wordings.update((target, term) for term in code.terms)
    for root in indexes:
        for wording, code in read_index(root):
            if target := usable(codes, code):
                wordings.add((target, wording))
    rows = [(code.code, code.title, code.extension) for code in codes.values() if not code.children]
    return rows, sorted(wordings)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=LIBRARY)
    args = parser.parse_args()
    found = {name: sorted(args.source.glob(f"icd10cm-{name}*.xml"))
             for name in ("tabular", "index", "neoplasm")}
    if missing := [name for name, paths in found.items() if not paths]:
        sys.exit(f"Missing ICD-10-CM files in {args.source}: {', '.join(missing)}")
    roots = {name: ET.parse(paths[-1]).getroot() for name, paths in found.items()}
    codes, wordings = build(roots["tabular"], [roots["index"], roots["neoplasm"]])
    version = text_of(roots["tabular"].find("version"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_library(args.output, version, codes, wordings)
    print(f"ICD-10-CM {version}: {len(codes)} codes, {len(wordings)} wordings, saved to {args.output}")


if __name__ == "__main__":
    main()
