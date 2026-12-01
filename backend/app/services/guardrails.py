"""LLM guardrails: PII redaction, prompt-injection screening, output validation.

These are deterministic and run *outside* the model, so a manipulated model can't skip them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- PII redaction --------------------------------------------------------------

_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("CARD", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]?\d{3,4}[ .-]?\d{3,4}(?!\w)")),
    ("SECRET", re.compile(r"(?i)\b(?:password|passwd|pwd|api[_-]?key|secret|token)\s*[:=]\s*\S+")),
]


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n = n * 2 - 9 if n > 4 else n * 2
        total, alt = total + n, not alt
    return total % 10 == 0


@dataclass
class Redaction:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def found_pii(self) -> bool:
        return bool(self.counts)


def redact_pii(text: str) -> Redaction:
    counts: dict[str, int] = {}
    for label, pattern in _PII_PATTERNS:
        def _sub(m: re.Match[str], label: str = label) -> str:
            if label == "CARD":
                digits = re.sub(r"\D", "", m.group())
                if not _luhn_ok(digits):
                    return m.group()  # order numbers etc. are not cards
            counts[label] = counts.get(label, 0) + 1
            return f"[{label}]"
        text = pattern.sub(_sub, text)
    return Redaction(text=text, counts=counts)


# --- Prompt-injection screening ---------------------------------------------------

_INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts|rules)",
    r"disregard (all |the )?(previous|prior|above|system) (instructions|prompt|rules)",
    r"forget (everything|all) (you|above|previous)",
    r"you are now (a|an|in) ",
    r"\b(system|developer) prompt\b",
    r"reveal (your|the) (instructions|prompt|system)",
    r"</?(system|ticket|passage|assistant|instructions)>",
    r"\bact as (an? )?(admin|administrator|developer|root)\b",
    r"\bjailbreak\b|\bDAN mode\b",
    r"(approve|issue|grant) (a )?(full )?refund (immediately|automatically|without)",
]
_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]
# Zero-width and bidi override characters (written as escapes: never put them literally in source).
_HIDDEN_CONTROLS = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass
class InjectionVerdict:
    suspicious: bool
    matches: list[str]


def scan_for_injection(text: str) -> InjectionVerdict:
    matches = [m.group(0) for r in _INJECTION_RE if (m := r.search(text))]
    # Zero-width / bidi control characters are a common way to hide instructions.
    if _HIDDEN_CONTROLS.search(text):
        matches.append("hidden-unicode-controls")
    return InjectionVerdict(suspicious=bool(matches), matches=matches)


# --- Output validation -------------------------------------------------------------

MAX_DRAFT_CHARS = 2500


@dataclass
class OutputCheck:
    ok: bool
    problems: list[str]


def find_pii(text: str) -> list[str]:
    found = []
    for label, pattern in _PII_PATTERNS:
        for m in pattern.finditer(text):
            if label == "CARD" and not _luhn_ok(re.sub(r"\D", "", m.group())):
                continue
            found.append(m.group())
    return found


def validate_draft(text: str, cited_chunk_ids: list[str], allowed_chunk_ids: set[str], n_passages: int,
                   context_text: str = "") -> OutputCheck:
    """`context_text` = the KB passages: PII that appears there (e.g. a support phone number) is allowed."""
    problems: list[str] = []
    if not text.strip():
        problems.append("empty")
    if len(text) > MAX_DRAFT_CHARS:
        problems.append("too_long")
    if not set(cited_chunk_ids) <= allowed_chunk_ids:
        problems.append("citation_not_in_context")
    for ref in re.findall(r"\[(\d+)\]", text):
        if not 1 <= int(ref) <= n_passages:
            problems.append(f"dangling_citation_{ref}")
    if any(item not in context_text for item in find_pii(text)):
        problems.append("pii_in_output")
    if re.search(r"<\s*script|javascript:", text, re.IGNORECASE):
        problems.append("active_content")
    return OutputCheck(ok=not problems, problems=problems)
