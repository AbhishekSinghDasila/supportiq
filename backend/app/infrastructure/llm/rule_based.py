"""Deterministic keyword classifier.

Used (1) as the graceful-degradation fallback when the LLM is unavailable and
(2) inside the fake provider for tests and key-less local development.
"""
from __future__ import annotations

from app.domain.models import Classification, Priority, Sentiment

_CATEGORY_KEYWORDS = {
    "billing": ("invoice", "charge", "charged", "refund", "payment", "billing", "subscription", "price"),
    "technical": ("error", "bug", "crash", "broken", "not working", "500", "timeout", "api", "fails"),
    "account": ("password", "login", "log in", "account", "2fa", "locked", "email change", "sign in"),
    "shipping": ("delivery", "shipping", "shipped", "package", "tracking", "courier", "arrive"),
    "feature_request": ("feature", "would be nice", "suggestion", "could you add", "request"),
}
_URGENT = ("urgent", "asap", "immediately", "outage", "down for everyone", "data loss", "security breach")
_HIGH = ("cannot", "can't", "unable", "blocked", "charged twice", "locked out")
_NEGATIVE = ("angry", "terrible", "worst", "unacceptable", "frustrated", "disappointed", "ridiculous")
_POSITIVE = ("thanks", "thank you", "great", "love", "awesome", "appreciate")


def rule_based_classify(text: str) -> Classification:
    t = text.lower()
    scores = {cat: sum(kw in t for kw in kws) for cat, kws in _CATEGORY_KEYWORDS.items()}
    category, hits = max(scores.items(), key=lambda kv: kv[1])
    if hits == 0:
        category = "other"
    if any(k in t for k in _URGENT):
        priority = Priority.URGENT
    elif any(k in t for k in _HIGH):
        priority = Priority.HIGH
    elif category == "feature_request":
        priority = Priority.LOW
    else:
        priority = Priority.MEDIUM
    if any(k in t for k in _NEGATIVE):
        sentiment = Sentiment.NEGATIVE
    elif any(k in t for k in _POSITIVE):
        sentiment = Sentiment.POSITIVE
    else:
        sentiment = Sentiment.NEUTRAL
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    first_line = first_line.removeprefix("Subject:").strip()
    return Classification(
        category=category,
        priority=priority,
        sentiment=sentiment,
        summary=first_line[:200],
        confidence=0.4 if hits else 0.2,  # low confidence: heuristics, not understanding
        model="rule-based",
    )
