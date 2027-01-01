"""Adds ICD-10-CM suggestions to a finished extraction. A failure here never loses the extraction."""
from dataclasses import replace

from app.core.prompts import CODES, load_prompt
from app.providers.base import Meter, Provider, ProviderError
from app.repositories.codes import CodeLibrary
from app.schema import Item
from app.services.coding import suggest
from app.workflows.extraction import ExtractionResult

BATCH = 10  # diagnoses per request, as in evaluate_codes.py


def can_have_code(item: Item) -> bool:
    """Diagnoses of the patient. A code for an absent or a relative's disease would say the patient has it."""
    return item.category == "diagnosis" and item.status in ("present", "suspected", "history")


class Coder:
    def __init__(self, library: CodeLibrary):
        self.library = library
        self.prompts = [load_prompt(name) for name in CODES]
        terms, choice = CODES
        self.versions = {"code_terms": terms, "code_choice": choice, "codes": f"ICD-10-CM {library.version}"}

    def add_codes(self, provider: Provider, result: ExtractionResult) -> ExtractionResult:
        meter, notice, items = Meter(provider), None, list(result.items)
        wanted = [key for key, checked in enumerate(items) if can_have_code(checked.item)]
        try:
            for start in range(0, len(wanted), BATCH):
                keys = wanted[start:start + BATCH]
                found = suggest(meter, self.library.search, [items[key].item for key in keys], *self.prompts)
                for key, suggestion in zip(keys, found, strict=True):
                    items[key] = replace(items[key], coding=suggestion)
        except ProviderError as error:
            notice = f"Codes were not suggested for every diagnosis: {error}"
        return replace(result, items=items, code_notice=notice, calls=result.calls + meter.calls,
                       prompt_tokens=result.prompt_tokens + meter.prompt_tokens,
                       completion_tokens=result.completion_tokens + meter.completion_tokens)
