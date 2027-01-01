"""Compare the suspected-diagnosis rule with medspaCy on MIMIC-IV-Ext-EntityCoding.

Usage: .venv-medspacy/Scripts/python compare_uncertainty.py --split dev

Runs on this computer only and calls no model. The data use agreement forbids sharing the notes, so this
prints and saves totals only, and errors are reported without their message, which could quote a note.
"""
import argparse
import csv
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from types import ModuleType

from app.services.uncertainty import is_uncertain

DATA = Path("data/external/mimic/entitycoding")
OUTPUT = Path("outputs/uncertainty")
DEV_NOTES = 100
SAMPLES = 2000  # bootstrap samples
# In the app the rule only sees items the model called present or past, so negated ones rarely reach it
APP_LIKE = ("present", "possible")


@dataclass(frozen=True)
class Mention:
    note_id: str
    text: str
    start: int
    end: int
    label: str

    @property
    def name(self) -> str:
        return self.text[self.start:self.end]


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def load_mentions(folder: Path) -> list[Mention]:
    """Disorders that have an assertion label, each with its sentence."""
    disorders = {row["entity_id"] for row in read_rows(folder / "entity_annotations.csv")
                 if row["entity_label"] == "disorder"}
    return [Mention(row["note_id"], row["text"], int(row["entity_start"]), int(row["entity_end"]),
                    row["assertion_label"])
            for row in read_rows(folder / "assertion_sentences.csv") if row["entity_id"] in disorders]


def split_notes(mentions: list[Mention], dev_notes: int = DEV_NOTES) -> dict[str, list[Mention]]:
    """Fixed split by note, so no note is in both parts."""
    notes = sorted({mention.note_id for mention in mentions})
    random.Random(42).shuffle(notes)
    dev = set(notes[:dev_notes])
    return {"dev": [m for m in mentions if m.note_id in dev],
            "test": [m for m in mentions if m.note_id not in dev]}


def our_rule(mention: Mention) -> bool:
    return is_uncertain(mention.name, mention.text)


def load_medspacy() -> Callable[[Mention], bool]:
    """medspaCy with its default tokenizer, sentence splitter and ConText rules."""
    # medspaCy imports QuickUMLS, a dictionary lookup not used here that needs a C++ compiler to install
    if "quickumls" not in sys.modules and not find_spec("quickumls"):
        sys.modules["quickumls"] = ModuleType("quickumls")
        sys.modules["quickumls"].spacy_component = None
    import medspacy
    from loguru import logger

    logger.remove()  # its debug messages can quote the text
    nlp = medspacy.load(medspacy_enable=["medspacy_tokenizer", "medspacy_pyrush", "medspacy_context"])
    context = nlp.get_pipe("medspacy_context")

    def predict(mention: Mention) -> bool:
        with nlp.select_pipes(disable=["medspacy_context"]):
            doc = nlp(mention.text)
        span = doc.char_span(mention.start, mention.end, label="DISORDER", alignment_mode="expand")
        doc.ents = [span]
        context(doc)
        return bool(doc.ents[0]._.is_uncertain)

    return predict


def scores(counts: Counter) -> dict[str, float]:
    found, wrong, missed = counts["found"], counts["wrong"], counts["missed"]
    return {"precision": found / (found + wrong) if found + wrong else 0.0,
            "recall": found / (found + missed) if found + missed else 0.0,
            "f1": 2 * found / (2 * found + wrong + missed) if found + wrong + missed else 0.0}


def count_by_note(mentions: list[Mention], predicted: list[bool]) -> dict[str, Counter]:
    notes = defaultdict(Counter)
    for mention, flagged in zip(mentions, predicted, strict=True):
        actual = mention.label == "possible"
        outcome = ("found" if flagged else "missed") if actual else ("wrong" if flagged else "correct")
        notes[mention.note_id][outcome] += 1
    return notes


def total(notes: dict[str, Counter], chosen) -> Counter:
    result = Counter()
    for note in chosen:
        result.update(notes[note])
    return result


def interval(values: list[float]) -> list[float]:
    values = sorted(values)
    return [values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]]


def compare(mentions: list[Mention], predictions: dict[str, list[bool]], samples: int = SAMPLES) -> dict:
    """Scores with 95% intervals. Whole notes are resampled, because mentions in one note are alike."""
    by_note = {name: count_by_note(mentions, flags) for name, flags in predictions.items()}
    notes = sorted({mention.note_id for mention in mentions})
    rng = random.Random(42)
    resampled = {name: [] for name in predictions}
    for _ in range(samples):
        chosen = rng.choices(notes, k=len(notes))  # the same notes for every method
        for name in predictions:
            resampled[name].append(scores(total(by_note[name], chosen)))
    methods = {}
    for name, flags in predictions.items():
        counts = total(by_note[name], notes)
        flagged = Counter(m.label for m, flag in zip(mentions, flags, strict=True) if flag)
        methods[name] = {
            **scores(counts), "counts": dict(counts),
            "intervals": {key: interval([s[key] for s in resampled[name]])
                          for key in ("precision", "recall", "f1")},
            "flagged_by_label": dict(flagged),
        }
    report = {"notes": len(notes), "mentions": len(mentions),
              "labels": dict(Counter(mention.label for mention in mentions)), "methods": methods}
    if {"ours", "medspacy"} <= predictions.keys():
        pairs = zip(resampled["medspacy"], resampled["ours"], strict=True)
        report["f1_medspacy_minus_ours"] = {
            "value": methods["medspacy"]["f1"] - methods["ours"]["f1"],
            "interval": interval([theirs["f1"] - ours["f1"] for theirs, ours in pairs])}
    return report


def run(mentions: list[Mention], detectors: dict[str, Callable[[Mention], bool]]) -> dict:
    predictions = {"none": [False] * len(mentions)}
    for name, detect in detectors.items():
        predictions[name] = [detect(mention) for mention in mentions]
    if {"ours", "medspacy"} <= predictions.keys():
        predictions["either"] = [a or b for a, b in
                                 zip(predictions["ours"], predictions["medspacy"], strict=True)]
    kept = [index for index, mention in enumerate(mentions) if mention.label in APP_LIKE]
    return {"all": compare(mentions, predictions),
            "present_or_possible": compare([mentions[i] for i in kept],
                                           {name: [flags[i] for i in kept]
                                            for name, flags in predictions.items()})}


def show(title: str, report: dict) -> None:
    print(f"\n{title}: {report['mentions']} disorders in {report['notes']} notes, labels {report['labels']}")
    for name, method in report["methods"].items():
        cells = []
        for key in ("precision", "recall", "f1"):
            low, high = method["intervals"][key]
            cells.append(f"{key} {method[key]:6.1%} ({low:.1%} to {high:.1%})")
        print(f"  {name:9}", "  ".join(cells))
        print(f"  {'':9} flagged by true label: {method['flagged_by_label']}")
    if difference := report.get("f1_medspacy_minus_ours"):
        low, high = difference["interval"]
        print(f"  F1, medspaCy minus ours: {difference['value']:+.1%} ({low:+.1%} to {high:+.1%})")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    args = parser.parse_args()
    folder = next((path.parent for path in DATA.glob("**/assertion_sentences.csv")), None)
    if folder is None:
        sys.exit(f"The dataset was not found in {DATA}")
    try:
        mentions = split_notes(load_mentions(folder))[args.split]
        report = run(mentions, {"ours": our_rule, "medspacy": load_medspacy()})
    except Exception as error:  # the message could quote a note
        trace = error.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        place = f"{Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}"
        sys.exit(f"Stopped by {type(error).__name__} at {place}. "
                 "The message is hidden because it could quote a note.")
    show("All labels", report["all"])
    show("Present or possible only", report["present_or_possible"])
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / f"{args.split}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nTotals saved to {path}")


if __name__ == "__main__":
    main()
