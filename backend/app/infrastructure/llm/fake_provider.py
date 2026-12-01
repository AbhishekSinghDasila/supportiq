"""Deterministic LLM stand-in for tests and local development without an API key."""
from __future__ import annotations

from dataclasses import replace

from app.domain.models import Classification, Draft, Passage
from app.infrastructure.llm.rule_based import rule_based_classify


class FakeLLMProvider:
    name = "fake"

    def __init__(self) -> None:
        self.fail_with: Exception | None = None  # tests can inject failures
        self.calls = 0

    def _maybe_fail(self) -> None:
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with

    def classify(self, ticket_text: str) -> Classification:
        self._maybe_fail()
        c = rule_based_classify(ticket_text)
        return replace(c, confidence=0.9, model="fake-llm", input_tokens=len(ticket_text) // 4, output_tokens=40)

    def draft_reply(self, ticket_text: str, passages: list[Passage]) -> Draft:
        self._maybe_fail()
        if not passages:
            return Draft(text="I couldn't find this in our help center; a teammate will follow up shortly.",
                         citations=[], grounded=False, model="fake-llm")
        top = passages[0]
        text = (
            "Hi there,\n\nThanks for reaching out. "
            f"According to our guide \"{top.title}\": {top.text} [1]\n\n"
            "Let us know if that resolves it.\n\nBest regards,\nSupport team"
        )
        return Draft(text=text, citations=[top.chunk_id], grounded=True, model="fake-llm",
                     input_tokens=len(ticket_text) // 4 + 200, output_tokens=len(text) // 4)
