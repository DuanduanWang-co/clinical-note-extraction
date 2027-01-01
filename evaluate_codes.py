"""Measure how often the right ICD-10-CM code is found, and with --model how often it is the one suggested.

Usage: python evaluate_codes.py --split train --misses
       python evaluate_codes.py --split train --model deepseek

Without --model it only searches, which is free. With it, the model is called and costs money; replies are
cached in outputs/codes/. Only the public sample is sent.
"""
import argparse
import csv
import hashlib
import json
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.core.config import load_settings
from app.core.prompts import CODES, load_prompt
from app.providers.base import Completion, Meter
from app.providers.chat import ChatProvider
from app.repositories.codes import CodeLibrary
from app.schema import Item
from app.services.coding import MAX_CANDIDATES, suggest
from pipelines.prepare_icd10 import LIBRARY

SAMPLE = Path("data/icd10/codiesp_sample.tsv")
CUTOFFS = (1, 5, 10, 20)
CACHE = Path("outputs/codes")
BATCH = 10  # diagnoses per request, about as many as in one note


class CachedProvider:
    """Saves every reply, so the same request is paid for once."""

    def __init__(self, model_id: str):
        settings = load_settings()
        self.provider = ChatProvider(settings.model(model_id), settings)
        self.model = self.provider.model

    def complete(self, system: str, user: str) -> Completion:
        key = hashlib.sha256(json.dumps([self.model, system, user]).encode()).hexdigest()[:24]
        path = CACHE / f"{key}.json"
        if path.exists():
            return Completion(**json.loads(path.read_text(encoding="utf-8")))
        completion = self.provider.complete(system, user)
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(vars(completion), ensure_ascii=False), encoding="utf-8")
        return completion


def read_sample(path: Path, split: str) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as file:
        return [row for row in csv.DictReader(file, delimiter="\t", quoting=csv.QUOTE_NONE)
                if row["split"] == split]


def same(found: str, expected: str, extension: bool = False) -> bool:
    """Exact match. The library stops before the 7th character, so that one is not compared."""
    return found == expected or (extension and expected[:7].rstrip("X").rstrip(".") == found)


def rank(codes: list, expected, match: Callable) -> int | None:
    return next((place for place, code in enumerate(codes, 1) if match(code, expected)), None)


def hit(candidate, row: dict, known: bool) -> bool:
    """An older code that has since been divided, such as R51, is found if one of its parts is."""
    return same(candidate.code, row["code"], candidate.extension) or (
        not known and candidate.code.startswith(row["code"]))


def evaluate_suggestions(library: CodeLibrary, rows: list[dict], model_id: str, misses: bool) -> None:
    provider = CachedProvider(model_id)
    prompts = [load_prompt(name) for name in CODES]
    # The sample has no English sentence for each name, so the name is all the model sees
    items = [Item(category="diagnosis", name=row["english"], status="present", evidence=row["english"])
             for row in rows]
    suggestions = []
    with ThreadPoolExecutor(4) as pool:
        batches = [items[start:start + BATCH] for start in range(0, len(items), BATCH)]
        meters = [Meter(provider) for _ in batches]
        for batch in pool.map(lambda meter, part: suggest(meter, library.search, part, *prompts),
                              meters, batches):
            suggestions += batch
    found = right = category = none = 0
    for row, suggestion in zip(rows, suggestions, strict=True):
        known, chosen = library.has(row["code"]), suggestion.chosen
        listed = any(hit(candidate, row, known) for candidate in suggestion.candidates)
        correct = chosen is not None and hit(chosen, row, known)
        found, right, none = found + listed, right + correct, none + (chosen is None)
        category += chosen is not None and chosen.code[:3] == row["code"][:3]
        if misses and not correct:
            print("  ", row["english"], row["code"], "was listed" if listed else "not listed",
                  f"{chosen.code} {chosen.title}" if chosen else "none", sep=" | ")
    total, given = len(rows), len(rows) - none
    print(f"{model_id} with {', '.join(CODES)}: {total} diagnoses")
    print(f"  right code among the {MAX_CANDIDATES} candidates  {found / total:.1%}")
    print(f"  right code suggested                 {right / total:.1%}")
    print(f"  right category suggested             {category / total:.1%}")
    print(f"  no code suggested                    {none / total:.1%}")
    print(f"  right when a code was suggested      {right / given:.1%}" if given else "  nothing suggested")
    calls, sent, received = (sum(getattr(meter, name) for meter in meters)
                             for name in ("calls", "prompt_tokens", "completion_tokens"))
    print(f"  {calls} calls, {sent} + {received} tokens")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["train", "dev"], default="train")
    parser.add_argument("--misses", action="store_true",
                        help="list the names whose code was not in the first 10")
    parser.add_argument("--model", help="also let this model choose, for example deepseek (costs money)")
    args = parser.parse_args()
    library = CodeLibrary(LIBRARY)
    rows = read_sample(SAMPLE, args.split)
    if args.model:
        evaluate_suggestions(library, rows, args.model, args.misses)
        return
    exact, category, misses, outdated = [], [], [], 0
    for row in rows:
        found = library.search(row["english"], max(CUTOFFS))
        known = library.has(row["code"])
        place = rank(found, row, lambda candidate, row, known=known: hit(candidate, row, known))
        exact.append(place)
        category.append(rank(found, row["code"], lambda c, code: c.code[:3] == code[:3]))
        outdated += not known
        if place is None or place > 10:
            misses.append((row["english"], row["code"], "" if known else "not in this version",
                           [c.code for c in found[:4]]))
    print(f"{args.split}: {len(rows)} diagnoses, "
          f"{outdated} with a code that is not in ICD-10-CM {library.version}")
    for title, places in (("exact code", exact), ("same category (first 3 characters)", category)):
        cells = [f"first {n}: {sum(p is not None and p <= n for p in places) / len(places):.1%}"
                 for n in CUTOFFS]
        print(f"  {title:36}", "  ".join(cells))
    if args.misses:
        for miss in misses:
            print("  ", *miss, sep=" | ")


if __name__ == "__main__":
    main()
