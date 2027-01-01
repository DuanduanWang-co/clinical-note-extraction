"""Load prompts from configs/prompts/.

Evaluation caches are named by version, so never edit an existing version; add a new one instead.
"""
from dataclasses import dataclass

from app.core.config import ROOT

PROMPTS = ROOT / "configs" / "prompts"
# Versions in use: extraction, recall, revision
CURRENT = ("extraction_en_v4", "recall_en_v2", "revise_en_v2")
CODES = ("code_terms_en_v1", "code_choice_en_v1")  # wording of the classification, choosing a code
QUESTIONS = ("answer_en_v1", "search_en_v2")  # about one note, across notes


@dataclass(frozen=True)
class Prompts:
    extract: str  # system prompt shared by all three requests so the rules stay consistent
    recall: str   # recall template with {note} and {items}
    revise: str   # revision template with {note} and {items}


def load_prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").removesuffix("\n")


def load_prompts(extraction: str, recall: str, revise: str) -> Prompts:
    return Prompts(load_prompt(extraction), load_prompt(recall), load_prompt(revise))
