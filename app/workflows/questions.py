"""Answers questions while the caller waits. Nothing is stored."""
from threading import BoundedSemaphore

from app.core.prompts import QUESTIONS, load_prompt
from app.providers.base import Meter, Provider
from app.services.answering import NoteAnswer, NoteItems, SearchResult, answer_note, search_notes


class TooManyQuestions(RuntimeError):
    """The limit of questions answered at the same time is reached."""


class Questions:
    def __init__(self, max_questions: int = 4):
        self.answer_prompt, self.search_prompt = (load_prompt(name) for name in QUESTIONS)
        self.slots = BoundedSemaphore(max_questions)

    def about_note(self, provider: Provider, note: str, question: str) -> tuple[NoteAnswer, Meter]:
        return self._run(answer_note, provider, note, question, self.answer_prompt)

    def across(self, provider: Provider, notes: list[NoteItems], question: str) -> tuple[SearchResult, Meter]:
        return self._run(search_notes, provider, notes, question, self.search_prompt)

    def _run(self, step, provider: Provider, *arguments):
        if not self.slots.acquire(blocking=False):
            raise TooManyQuestions
        try:
            meter = Meter(provider)
            return step(meter, *arguments), meter
        finally:
            self.slots.release()
