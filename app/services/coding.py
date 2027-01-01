"""Suggests an ICD-10-CM code for each diagnosis.

1. The model rewrites the names in the wording of the classification.
2. A keyword search finds candidates for the original and the rewritten names.
3. The model chooses one candidate, or none.
4. A program checks that the choice is one of the candidates, so a code can never be made up.

It can still be the wrong candidate, so a person has to confirm it.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass
from itertools import zip_longest

from app.providers.base import Provider
from app.repositories.codes import Candidate
from app.schema import CodeChoices, Item, TermList
from app.services.extraction import ask

MAX_CANDIDATES = 20  # shown to the model for each diagnosis
MAX_TERMS = 3
Search = Callable[[str, int], list[Candidate]]


@dataclass(frozen=True)
class Suggestion:
    candidates: list[Candidate]
    chosen: Candidate | None


def rewrite(provider: Provider, items: list[Item], prompt: str) -> list[list[str]]:
    """Search terms for each item; empty where the model gave none."""
    listing = [{"id": key, "name": item.name, "evidence": item.evidence} for key, item in enumerate(items)]
    reply = ask(provider, prompt, json.dumps(listing, ensure_ascii=False), TermList)
    terms = {entry.id: entry.terms[:MAX_TERMS] for entry in reply.diagnoses}
    return [terms.get(key, []) for key in range(len(items))]


def find_candidates(search: Search, names: list[str]) -> list[Candidate]:
    """Take the best result of every name, then the second best, and so on."""
    results = [search(name, MAX_CANDIDATES) for name in dict.fromkeys(names)]
    merged: dict[str, Candidate] = {}
    for row in zip_longest(*results):
        for candidate in row:
            if candidate:
                merged.setdefault(candidate.code, candidate)
    return list(merged.values())[:MAX_CANDIDATES]


def choose(provider: Provider, items: list[Item], candidates: list[list[Candidate]],
           prompt: str) -> list[Candidate | None]:
    listing = [{"id": key, "name": item.name, "status": item.status, "evidence": item.evidence,
                "candidates": {candidate.code: candidate.title for candidate in found}}
               for key, (item, found) in enumerate(zip(items, candidates, strict=True)) if found]
    if not listing:
        return [None] * len(items)
    reply = ask(provider, prompt, json.dumps(listing, ensure_ascii=False), CodeChoices)
    codes = {choice.id: choice.code for choice in reply.choices}
    return [next((candidate for candidate in found if candidate.code == codes.get(key)), None)
            for key, found in enumerate(candidates)]


def suggest(provider: Provider, search: Search, items: list[Item], terms_prompt: str,
            choice_prompt: str) -> list[Suggestion]:
    """One suggestion per item, in the same order. Two model calls, whatever the number of items."""
    if not items:
        return []
    terms = rewrite(provider, items, terms_prompt)
    candidates = [find_candidates(search, [item.name, *extra])
                  for item, extra in zip(items, terms, strict=True)]
    chosen = choose(provider, items, candidates, choice_prompt)
    return [Suggestion(found, choice) for found, choice in zip(candidates, chosen, strict=True)]
