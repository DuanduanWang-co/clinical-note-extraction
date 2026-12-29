"""Checks that each extracted item is supported by the note.

This is a literal check only. It cannot judge meaning, such as whether a negated status is right.
"""
import re
import unicodedata
from typing import Literal

from app.schema import Item

# Words that can be lost without changing the meaning
FILLERS = set("a an and at by for from in of on or the to with".split())
Verdict = Literal["verified", "review", "not_found"]

# Words and numbers stay whole; every other character is its own token
TOKEN = re.compile(r"[a-z]+|\d+|[^\sa-z\d]")


def normalize(text: str) -> str:
    """Unify character width and case, then join tokens with spaces and pad both ends."""
    tokens = TOKEN.findall(unicodedata.normalize("NFKC", text).lower())
    return f" {' '.join(tokens)} " if tokens else ""


def contains(text: str, part: str) -> bool:
    """Whether part appears in text as whole tokens, never inside a word."""
    needle = normalize(part)
    return bool(needle) and needle in normalize(text)


def lost_words(old: str, new: str) -> list[str]:
    """Meaningful words lost by a rename, e.g. dilated pupils -> pupils loses dilated."""
    remaining = set(normalize(new).split())
    return [word for word in normalize(old).split()
            if word.isalnum() and word not in FILLERS and word not in remaining]


def verify(item: Item, note: str) -> Verdict:
    if not contains(note, item.evidence):
        return "not_found"   # the evidence is made up or reworded
    if not contains(item.evidence, item.name):
        return "review"      # the evidence is real but does not contain the name
    return "verified"
