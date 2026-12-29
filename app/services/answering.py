"""Questions about one note, and searches across notes.

One note: the model answers and must quote the note. A program checks the quotes, and an answer that cannot
be traced to the note is withheld. A real quote does not prove that the answer follows from it, so readers
still need to compare the two.

Across notes: the model only turns the question into a search. A program runs it on the extracted items, so
the notes listed and the numbers are never made up.
"""
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from app.providers.base import Provider
from app.schema import Answer, Category, Condition, Item, Search
from app.services.extraction import ask
from app.services.verification import contains, normalize

MAX_NAMES = 3000  # keeps the request to the model at a reasonable size
Outcome = Literal["answered", "not_in_note", "untraceable"]


@dataclass(frozen=True)
class NoteAnswer:
    outcome: Outcome
    answer: str = ""
    quotes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class NoteItems:
    """The current items of one note."""
    id: str
    excerpt: str
    items: list[Item]


@dataclass(frozen=True)
class Count:
    name: str
    notes: int
    names: list[str]  # the names counted together


@dataclass(frozen=True)
class SearchResult:
    search: Search
    matches: list[NoteItems]          # only the items that met a condition
    counts: list[Count]               # most common first
    notices: list[str]


def answer_note(provider: Provider, note: str, question: str, prompt: str) -> NoteAnswer:
    request = f"<note>\n{note}\n</note>\n\nQuestion: {question}"
    message = request
    for _ in range(2):
        reply = ask(provider, prompt, message, Answer)
        if not reply.answerable:
            return NoteAnswer("not_in_note")
        if all(contains(note, quote) for quote in reply.quotes):
            return NoteAnswer("answered", reply.answer, list(dict.fromkeys(reply.quotes)))
        message = (f"{request}\n\n---\nIn your previous reply, at least one quote was not a continuous "
                   "verbatim passage of the note. Reply again, copying every quote exactly.")
    return NoteAnswer("untraceable")


def list_names(notes: list[NoteItems]) -> tuple[dict[Category, list[str]], bool]:
    """Distinct names by category, and whether rarer ones were left out to stay within MAX_NAMES."""
    counts: Counter = Counter()
    spelling: dict[tuple, str] = {}
    for note in notes:
        for key, name in {(i.category, normalize(i.name)): i.name for i in note.items}.items():
            counts[key] += 1
            spelling.setdefault(key, name)
    names: dict[Category, list[str]] = {}
    for key, _ in counts.most_common(MAX_NAMES):
        names.setdefault(key[0], []).append(spelling[key])
    ordered = {category: sorted(group, key=str.lower) for category, group in names.items()}
    return ordered, len(counts) > MAX_NAMES


def plan_search(provider: Provider, names: dict[Category, list[str]], question: str,
                prompt: str) -> Search:
    listing = "\n\n".join(f"{category}:\n" + "\n".join(group) for category, group in names.items())
    return ask(provider, prompt, f"<names>\n{listing}\n</names>\n\nQuestion: {question}", Search)


def fitting(condition: Condition, items: list[Item]) -> list[Item]:
    names = {normalize(name) for name in condition.names}
    return [item for item in items if item.status in condition.statuses
            and (normalize(item.name) in names or item.category == condition.category)]


def run_search(search: Search, notes: list[NoteItems]) -> tuple[list[NoteItems], list[Count]]:
    if search.kind == "unsupported":
        return [], []
    matches = []
    for note in notes:
        found = [(condition, fitting(condition, note.items)) for condition in search.conditions]
        if all(bool(items) == (condition.match == "has") for condition, items in found):
            shown = [item for item in note.items if any(item in items for _, items in found)]
            matches.append(NoteItems(note.id, note.excerpt, shown))
    if search.kind == "find":
        return matches, []

    kept = {note.id for note in matches}
    # A name in several groups counts in the first one only
    group_of = {normalize(name): index for index, group in reversed(list(enumerate(search.count_groups)))
                for name in group.names}
    notes_with: dict[int | str, set[str]] = {}
    spelling: dict[int | str, dict[str, str]] = {}
    for note in notes:
        for item in note.items if note.id in kept else []:
            if item.category == search.count_category and item.status in search.count_statuses:
                name = normalize(item.name)
                key = group_of.get(name, name)
                notes_with.setdefault(key, set()).add(note.id)
                spelling.setdefault(key, {}).setdefault(name, item.name)
    counts = []
    for key, ids in notes_with.items():
        names = sorted(spelling[key].values(), key=str.lower)
        label = search.count_groups[key].label if len(names) > 1 else names[0]
        counts.append(Count(label, len(ids), names))
    return matches, sorted(counts, key=lambda count: (-count.notes, count.name.lower()))


def search_notes(provider: Provider, notes: list[NoteItems], question: str, prompt: str) -> SearchResult:
    names, shortened = list_names(notes)
    search = plan_search(provider, names, question, prompt)
    known = {normalize(name): name for group in names.values() for name in group}
    conditions = [c.model_copy(update={"names": list(dict.fromkeys(
        known[key] for key in map(normalize, c.names) if key in known))}) for c in search.conditions]
    search = search.model_copy(update={"conditions": conditions})
    matches, counts = run_search(search, notes)
    notices = [f"Only the {MAX_NAMES} most common names were considered."] if shortened else []
    return SearchResult(search, matches, counts, notices)
