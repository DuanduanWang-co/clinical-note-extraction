"""Prepare evaluation data: read -> validate -> convert -> write JSONL.

Usage: python -m pipelines.prepare_data

Any error stops all writing, so metrics are never computed from broken annotations.
"""
import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

SOURCE = Path("data/external/maccrobat")
PROCESSED = Path("data/processed")
SPLIT_SIZES = {"dev": 20, "test": 50}

CATEGORIES = {
    "Disease_disorder": "problem",
    "Medication": "medication",
    "Sign_symptom": "problem",
}
# Tests and lab values: annotated, but not problems, so extracting them is neither right nor wrong
IGNORED_LABELS = {"Diagnostic_procedure": "tests", "Lab_value": "values"}
# Labels that affect the metrics; problems with other labels are only warnings
SCORED_LABELS = {*CATEGORIES, *IGNORED_LABELS, "History", "Family_history"}


# ---------- Read ----------

def read_documents(source: Path) -> tuple[dict, list]:
    """Return ({id: (text, annotations)}, errors)."""
    texts = {p.stem: p for p in source.rglob("*.txt")}
    anns = {p.stem: p for p in source.rglob("*.ann")}
    errors = [f"{doc}: missing .ann file" for doc in sorted(texts.keys() - anns.keys())]
    errors += [f"{doc}: missing .txt file" for doc in sorted(anns.keys() - texts.keys())]
    documents = {}
    for doc in sorted(texts.keys() & anns.keys()):
        try:
            documents[doc] = (texts[doc].read_text(encoding="utf-8"), anns[doc].read_text(encoding="utf-8"))
        except UnicodeDecodeError as error:
            errors.append(f"{doc}: not UTF-8 ({error.reason})")
    return documents, errors


def parse_ann(ann: str) -> tuple[dict, dict, set]:
    """Parse brat annotations into (entities, event targets, negated ids).

    Entities are {id: (label, [(start, end), ...], text)}; discontinuous ones have several pieces.
    """
    spans, events, negated = {}, {}, set()
    for line in ann.split("\n"):
        key, *fields = line.split("\t", 2)
        if key.startswith("T"):
            label, offsets = fields[0].split(" ", 1)
            pieces = [tuple(map(int, piece.split())) for piece in offsets.split(";")]
            spans[key] = (label, pieces, fields[1])
        elif key.startswith("E"):
            events[key] = re.split(r"[ :]", fields[0])[1]
        elif key.startswith("A"):
            attribute = fields[0].split()
            if attribute[0] == "POLARITY" and attribute[2] == "NEG":
                negated.add(attribute[1])
    return spans, events, negated


def uncertain_ids(ann: str) -> set:
    """Entities marked as uncertain. Unlike the status, this can be combined with history or family."""
    _, events, _ = parse_ann(ann)
    marks = (line.split("\t")[1].split() for line in ann.split("\n") if line.startswith("A"))
    return {events.get(mark[1], mark[1]) for mark in marks
            if mark[0] == "POLARITY" and mark[2] == "UNCERTAIN"}


# ---------- Validate ----------

def validate(text: str, ann: str) -> tuple[list, list]:
    """Check one document and return (errors, warnings)."""
    if not text.strip():
        return ["the text is empty"], []
    try:
        spans, events, negated = parse_ann(ann)
    except (IndexError, ValueError) as error:
        return [f"cannot parse the annotations ({error})"], []

    errors, warnings = [], []
    for key, (label, pieces, expected) in spans.items():
        actual = " ".join(text[start:end] for start, end in pieces)
        if actual != expected:
            target = errors if label in SCORED_LABELS else warnings
            target.append(f"{key} {label} does not match the text: annotated {expected!r}, found {actual!r}")
    for key, target_key in events.items():
        if target_key not in spans:
            errors.append(f"{key} points to missing entity {target_key}")
    for key in sorted(negated):
        if key not in spans and key not in events:
            errors.append(f"negation points to missing {key}")
    if not any(label in CATEGORIES for label, _, _ in spans.values()):
        warnings.append("no scored annotations")
    return errors, warnings


def find_duplicates(documents: dict) -> list:
    """Documents with the same text would leak between the dev and test sets."""
    seen, errors = {}, []
    for doc, (text, _) in documents.items():
        body = " ".join(text.split())
        if body and body in seen:
            errors.append(f"{doc}: same text as {seen[body]}")
        seen.setdefault(body, doc)
    return errors


# ---------- Convert ----------

def load_gold(ann: str) -> list:
    """Convert to a list of {category, name, status, uncertain, start, end}.

    Keeps every mention; evaluation removes duplicates."""
    spans, events, negated = parse_ann(ann)
    uncertain = uncertain_ids(ann)
    negated_spans = {events.get(target, target) for target in negated}
    bounds = [(label, pieces[0][0], pieces[-1][1]) for label, pieces, _ in spans.values()]

    def inside(label: str, start: int, end: int) -> bool:
        return any(name == label and s <= start and end <= e for name, s, e in bounds)

    gold = []
    for key, (label, pieces, text) in spans.items():
        if label not in CATEGORIES:
            continue
        start, end = pieces[0][0], pieces[-1][1]
        if key in negated_spans:
            status = "negated"
        elif inside("Family_history", start, end):
            status = "family"
        elif inside("History", start, end):
            status = "history"
        else:
            status = "present"
        gold.append({"category": CATEGORIES[label], "name": text, "status": status,
                     "uncertain": key in uncertain and label == "Disease_disorder",
                     "start": start, "end": end})
    return gold


def load_ignored(ann: str) -> dict:
    """Return {"tests": test names, "values": lab values}, each without duplicates."""
    spans, _, _ = parse_ann(ann)
    return {
        kind: list(dict.fromkeys(text for name, _, text in spans.values() if name == label))
        for label, kind in IGNORED_LABELS.items()
    }


def split_ids(ids) -> dict:
    """Fixed split. Changing it makes old and new results incomparable."""
    ids = sorted(ids)
    random.Random(42).shuffle(ids)
    result, begin = {}, 0
    for name, size in SPLIT_SIZES.items():
        result[name] = ids[begin:begin + size]
        begin += size
    return result


# ---------- Write ----------

def write_jsonl(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


def prepare(source: Path, output: Path) -> dict:
    """Run every step and return a report. On errors, report["errors"] is non-empty and no data is written."""
    documents, errors = read_documents(source)
    warnings = []
    errors += find_duplicates(documents)
    for doc, (text, ann) in documents.items():
        doc_errors, doc_warnings = validate(text, ann)
        errors += [f"{doc}: {message}" for message in doc_errors]
        warnings += [f"{doc}: {message}" for message in doc_warnings]
    needed = sum(SPLIT_SIZES.values())
    if len(documents) < needed:
        errors.append(f"only {len(documents)} valid documents, the split needs at least {needed}")

    report = {"documents": len(documents), "errors": errors, "warnings": warnings, "splits": {}}
    if errors:
        return report

    output.mkdir(parents=True, exist_ok=True)
    for name, ids in split_ids(documents).items():
        records = [
            {"id": doc, "source": "maccrobat", "lang": "en",
             "text": documents[doc][0], "gold": load_gold(documents[doc][1]),
             "ignored": load_ignored(documents[doc][1])}
            for doc in ids
        ]
        write_jsonl(output / f"{name}.jsonl", records)
        gold = [item for record in records for item in record["gold"]]
        report["splits"][name] = {
            "documents": len(records),
            "category": dict(Counter(item["category"] for item in gold)),
            "status": dict(Counter(item["status"] for item in gold)),
        }
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=PROCESSED)
    args = parser.parse_args()

    report = prepare(args.source, args.output)
    print(f"Read {report['documents']} documents, {len(report['errors'])} errors, "
          f"{len(report['warnings'])} warnings")
    for message in report["warnings"]:
        print(f"[warning] {message}")
    for message in report["errors"]:
        print(f"[error] {message}")
    if report["errors"]:
        sys.exit("Validation failed. No data was written.")
    for name, stats in report["splits"].items():
        print(f"{name}: {stats['documents']} documents, categories {stats['category']}, "
              f"statuses {stats['status']}")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
