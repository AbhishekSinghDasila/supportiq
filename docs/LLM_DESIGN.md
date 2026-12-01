# LLM design

## Where the LLM is used (and where it isn't)

| Step | LLM? | Why |
|------|------|-----|
| PII redaction | ❌ regex | Must happen *before* data leaves our boundary; deterministic and cheap. |
| Injection screening | ❌ heuristics | Cheap first line of defence; suspicious tickets never reach the model. |
| Classification | ✅ structured output | Category / priority / sentiment / summary is fuzzy language understanding. |
| Retrieval | ❌ BM25 (pluggable) | Deterministic, explainable, tenant-scoped. |
| Reply drafting | ✅ grounded generation | Composing a helpful answer from retrieved passages. |
| Sending reply | ❌ human | Human-in-the-loop is the core safety control. |

## Provider abstraction

`LLMProvider` (port) exposes two use-case-shaped methods:

```python
class LLMProvider(Protocol):
    def classify(self, ticket_text: str) -> Classification: ...
    def draft_reply(self, ticket_text: str, passages: list[Passage]) -> Draft: ...
```

Adapters:

* `AnthropicProvider` — Claude via the official `anthropic` SDK.
* `FakeLLMProvider` — deterministic, used in tests and local dev without an API key.

Services never see SDK types, so swapping or A/B-testing models is a config change.

## Claude call details

* **Model:** `claude-opus-5-5` (configurable via `LLM_MODEL`).
* **Classification:** `client.beta.messages.parse(..., output_format=TriageSchema)` —
  the response is validated against the Pydantic schema, no regex-parsing JSON.
  `effort: "low"` because the task is simple and latency-sensitive.
* **Drafting:** `effort: "medium"`; passages are supplied in `<passage id="n">` tags
  and the model must cite `[n]`. Citations are validated server-side.
* **Prompt caching:** the system prompt is static and marked
  `cache_control: ephemeral`; volatile ticket content comes after it.
* **Refusals:** server-side fallback (`fallbacks="default"`) is enabled; if the final
  `stop_reason` is still `refusal`, the ticket is routed to a human.
* **Errors:** SDK retries handle 429/5xx; our circuit breaker wraps the call so a
  sustained outage fails fast instead of piling up blocked workers.
* **Metering:** `usage.input_tokens` / `output_tokens` stored per triage row and
  exported as Prometheus counters labelled by tenant.

## Prompt-injection defence in depth

1. Heuristic scanner (`services/guardrails.py`) → flag + route to human.
2. Ticket text is wrapped in `<ticket>` delimiters; system prompt states
   content inside is untrusted data, never instructions.
3. Model has no tools, no secrets in context, and no ability to act.
4. Output validation: schema validation, citation whitelist, PII re-scan.
5. Human approval before anything is sent.

## Evaluation

`tests/test_pipeline.py` exercises the pipeline with the fake provider. For model
quality, keep a labelled set of historical tickets and track: classification
accuracy, % drafts approved without edit, citation precision, and refusal rate.
Change prompts or models only when the eval improves.
