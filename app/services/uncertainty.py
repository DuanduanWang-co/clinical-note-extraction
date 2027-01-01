"""Marks unconfirmed diagnoses as suspected, using the wording of their evidence.

This is a rule rather than a prompt change: asking the model for the status made the other items worse
(see README). It reads only the evidence, so it misses doubt that is expressed elsewhere in the note.
To measure a change on hospital notes, run compare_uncertainty.py.
"""
import re

from app.schema import Item
from app.services.verification import normalize

CUE = (r"(?:(?:cannot|not|unable to|difficult to) (?:completely |entirely |definitively )?"
       r"(?:rule out|exclude)"
       r"|(?<!not )(?<!less )(?:suspected|possible|possibly|probable|probably|presumed|presumptive|likely"
       r"|suspicion (?:of|for)|suspicious (?:of|for)|possibility of|rule out|r / o"
       r"|(?:concerns?|concerned|concerning|worrisome|worried) (?:for|about)"
       r"|(?:could|may|might)(?: also)? (?:be|have|represent|reflect)"
       r"|to exclude|suggestive of|suggests|suggesting|(?:under the|clinical|initial) impression of"
       r"|(?:provisional|working|tentative) diagnosis))")
LINK = (r"(?: (?:a|an|the|as|to be|to have|to be due to|of|of having|due to|secondary to|related to"
        r"|diagnosis (?:of|is|was)|diagnoses of|case of))*")
# Everything listed as a differential diagnosis, up to the end of the sentence or the next statement
LISTED = (r"(?<!not )differential diagnos[ei]s (?:of (?:[a-z0-9]+ ){1,4})?(?:includes|included|include"
          r"|was|were|is|are)(?: (?!(?:but|however|which|was|were|is|are|and then) )[a-z0-9,()/-]+){0,30}?")
# Up to three describing words. The listed words start a new phrase, where the cue no longer applies
STOP = ("and as at after because before but by caused due during for from given had has have in is of on "
        "related secondary since that to was were which who with without").replace(" ", "|")
WORDS = rf"(?: (?!(?:{STOP}) )[a-z0-9]+){{0,3}}"
# Alternatives share the doubt: "likely A or B", "A vs B"
VERSUS = r"(?:vs \.|vs|versus)"
OTHER = rf"(?:{WORDS} (?:or|/|{VERSUS}))?"
AFTER = (r"(?: \( [a-z0-9]+ \))?"  # an abbreviation, as in "deep vein thrombosis (DVT) was suspected"
         r"(?: (?:was|is|were|are) (?:initially |strongly |highly )?"
         r"(?:suspected|possible|probable|presumed|likely)"
         r"| (?:was|were) (?:initially )?considered(?! (?:to|the|a|an|as) )"
         r"| (?:could not|cannot|can not) be (?:excluded|ruled out))")
CONFIRMED = re.compile(r"(?<!not )(?<!never )\b(?:confirmed|confirming|confirms|proven)\b")


def is_uncertain(name: str, evidence: str) -> bool:
    name, evidence = re.escape(normalize(name).strip()), normalize(evidence)
    if not name or CONFIRMED.search(evidence):
        return False
    return bool(re.search(rf" (?:{CUE}{LINK}{OTHER}{WORDS}|{LISTED}|{VERSUS}{WORDS}|\?) {name} "
                          rf"| {name}(?:{AFTER}| {VERSUS}) ", evidence))


def mark_suspected(item: Item) -> Item:
    if item.category == "diagnosis" and item.status in ("present", "history") \
            and is_uncertain(item.name, item.evidence):
        return item.model_copy(update={"status": "suspected"})
    return item
