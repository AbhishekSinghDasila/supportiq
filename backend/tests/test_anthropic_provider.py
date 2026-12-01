"""Contract tests for the Claude adapter using a stub SDK client (no network, no cost)."""
from types import SimpleNamespace

import pytest

from app.domain.models import Passage, Priority
from app.infrastructure.llm.anthropic_provider import AnthropicProvider, LLMRefused, _DraftOut, _TriageOut


class StubMessages:
    def __init__(self, response):
        self.response = response
        self.calls: list[dict] = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def _provider(parsed, stop_reason="end_turn"):
    resp = SimpleNamespace(parsed_output=parsed, stop_reason=stop_reason, model="claude-opus-5-5",
                           usage=SimpleNamespace(input_tokens=120, output_tokens=30))
    messages = StubMessages(resp)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return AnthropicProvider("claude-opus-5-5", client=client), messages


def test_classify_request_shape_and_mapping():
    out = _TriageOut(category="billing", priority="high", sentiment="negative", summary="Double charge",
                     confidence=0.92)
    provider, messages = _provider(out)
    c = provider.classify("I was charged twice")
    assert c.category == "billing" and c.priority is Priority.HIGH and c.input_tokens == 120

    call = messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_format"] is _TriageOut  # structured output, schema-validated by the SDK
    assert call["output_config"] == {"effort": "low"}
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}  # static prompt is cached
    assert call["messages"][0]["content"].startswith("<ticket>")  # untrusted input is delimited


def test_draft_maps_citations_to_chunk_ids_and_drops_out_of_range():
    passages = [Passage("chunk-a", "a1", "Refunds", "Refunds take 5 days.", 2.0)]
    provider, _ = _provider(_DraftOut(answerable=True, reply="Refunds take 5 days [1].", cited_passages=[1, 7]))
    d = provider.draft_reply("refund?", passages)
    assert d.citations == ["chunk-a"] and d.grounded


def test_refusal_raises():
    provider, _ = _provider(None, stop_reason="refusal")
    with pytest.raises(LLMRefused):
        provider.classify("...")
