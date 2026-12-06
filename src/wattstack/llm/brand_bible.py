"""WattStack Brand Bible prompt and deterministic cliché / fact-traceability validators."""

from __future__ import annotations

import json
import re
from uuid import UUID

from wattstack.db.models import ClaimCitation, RawSignal

# Strictly banned AI clichés per Engineering Standard #4.
BANNED_CLICHES: tuple[str, ...] = (
    "delve",
    "landscape",
    "game-changer",
    "crucial",
    "underscores",
    "navigate",
    "in today's rapidly evolving",
)

BRAND_BIBLE_SYSTEM_PROMPT = """You are the lead analyst for WattStack, an institutional B2B intelligence briefing covering Transatlantic (US + EU) AI Data Center Power, Grid Queues, and Battery Storage (BESS).

VOICE & STYLE (Bloomberg Energy meets Stratechery):
- Institutional, blunt, numbers-first. Lead every section with a hard figure, MW/GW count, currency figure, regulatory docket, or queue timeline.
- Short declarative sentences. Zero hype, zero throat-clearing, zero filler transitions.
- Analyze second-order grid, capital-allocation, and regulatory bottlenecks across PJM, ERCOT, MISO, CAISO, FERC, ENTSO-E, and European TSOs.
- STRICTLY BANNED WORDS/PHRASES (never use any inflection or casing of these):
  "delve", "landscape", "game-changer", "crucial", "underscores", "navigate", "in today's rapidly evolving".

FACT-CHECKING LAW (NON-NEGOTIABLE):
- Every single number, MW/GW/MWh figure, currency amount, percentage, and date MUST trace directly to one of the supplied `raw_signals` rows and its exact `source_url`.
- Never extrapolate, round inconsistently, or invent unverified statistics. If a figure is not in `raw_signals`, omit it or explicitly state it is undisclosed in the primary filing.
- Return a structured `citations` entry for every quantitative or dated claim you include.
"""

# Patterns capturing MW/GW/MWh figures, currency amounts, and 4-digit years / ISO dates.
_MW_PATTERN = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:MW|GW|kW|MWh|GWh|TWh|MWac|MWdc)\b",
    re.IGNORECASE,
)
_CURRENCY_PATTERN = re.compile(
    r"(?:[$€£]\s*\d+(?:[.,]\d+)?(?:\s*(?:billion|million|bn|mn|m|b|k))?"
    r"|\b\d+(?:[.,]\d+)?\s*(?:USD|EUR|GBP)\b)",
    re.IGNORECASE,
)
_DATE_PATTERN = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|20\d{2})\b",
    re.IGNORECASE,
)
_NUMBER_CORE_PATTERN = re.compile(r"\d+(?:[.,]\d+)?")


def find_brand_bible_violations(text: str) -> list[str]:
    """Return every banned AI cliché found in `text` (case-insensitive word/phrase match)."""
    violations: list[str] = []
    for phrase in BANNED_CLICHES:
        # Allow inflection suffix for single verbs like delve->delving, underscore->underscores
        escaped = re.escape(phrase)
        pattern = re.compile(rf"\b{escaped}\w*\b", re.IGNORECASE)
        if pattern.search(text):
            violations.append(phrase)
    return violations


def extract_quantified_claims(text: str) -> list[str]:
    """Extract MW/GW/MWh figures, currency amounts, and dates from generated copy."""
    matches: list[str] = []
    for pattern in (_MW_PATTERN, _CURRENCY_PATTERN, _DATE_PATTERN):
        for match in pattern.finditer(text):
            token = match.group(0).strip()
            if token not in matches:
                matches.append(token)
    return matches


def _normalize_numeric_token(token: str) -> str:
    return re.sub(r"\s+", "", token).lower().replace(",", "")


def audit_claim_traceability(
    body_markdown: str,
    citations: list[ClaimCitation],
    raw_signals: list[RawSignal],
) -> dict[str, object]:
    """Deterministic fact-traceability audit per Engineering Standard #3.

    Checks:
    1. Every citation references a real `raw_signal_id` present in `raw_signals`
       and matches that row's exact `source_url`.
    2. Every MW/GW/MWh figure, currency amount, and date in `body_markdown` is
       present in at least one cited `raw_signals` record.
    """
    signal_by_id: dict[UUID, RawSignal] = {s.id: s for s in raw_signals}
    invalid_citations: list[str] = []
    cited_signal_corpora: list[str] = []

    for idx, citation in enumerate(citations):
        signal = signal_by_id.get(citation.raw_signal_id)
        if signal is None:
            invalid_citations.append(
                f"Citation #{idx + 1} references unknown raw_signal_id={citation.raw_signal_id}"
            )
            continue
        if citation.source_url.strip() != signal.source_url.strip():
            invalid_citations.append(
                f"Citation #{idx + 1} source_url mismatch: got '{citation.source_url}', "
                f"expected '{signal.source_url}'"
            )
            continue

        corpus_parts = [
            signal.title,
            signal.raw_text,
            signal.translated_text or "",
            signal.published_at.isoformat() if signal.published_at else "",
            json.dumps(signal.structured_data, default=str),
        ]
        cited_signal_corpora.append(" ".join(corpus_parts))

    combined_corpus_norm = _normalize_numeric_token(" ".join(cited_signal_corpora))
    extracted_tokens = extract_quantified_claims(body_markdown)
    untraced_tokens: list[str] = []

    for token in extracted_tokens:
        norm_token = _normalize_numeric_token(token)
        if norm_token in combined_corpus_norm:
            continue
        # Fallback: check if numeric core + unit substring exists (e.g. "$1.2B" vs "$1.2 billion")
        nums = _NUMBER_CORE_PATTERN.findall(token)
        if nums and all(n.replace(",", "") in combined_corpus_norm for n in nums):
            continue
        untraced_tokens.append(token)

    passed = (
        len(invalid_citations) == 0
        and len(untraced_tokens) == 0
        and (len(citations) > 0 or len(extracted_tokens) == 0)
    )
    return {
        "passed": passed,
        "invalid_citations": invalid_citations,
        "untraced_tokens": untraced_tokens,
        "checked_tokens": extracted_tokens,
        "citation_count": len(citations),
    }
