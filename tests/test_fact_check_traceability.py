"""Tests for deterministic fact-check traceability to raw_signals (Engineering Standard #3)."""

from __future__ import annotations

from uuid import uuid4

from wattstack.db.models import ClaimCitation, RawSignal
from wattstack.llm.brand_bible import audit_claim_traceability


def _sample_signal() -> RawSignal:
    return RawSignal(
        source_name="pjm_insidelines",
        region="US",
        topic="data_center_power",
        source_url="https://insidelines.pjm.com/sample-2025",
        title="PJM Dominion Load Forecast Rises 850 MW",
        raw_text=(
            "On 2025-02-14, PJM projected 850 MW of incremental data center load "
            "backed by $1.4 billion in transmission upgrades."
        ),
    )


def test_traceability_passes_when_all_numbers_and_urls_match() -> None:
    sig = _sample_signal()
    body = (
        "PJM added 850 MW of incremental data center load on 2025-02-14, "
        "requiring $1.4 billion in grid reinforcements."
    )
    citations = [
        ClaimCitation(
            claim_text="850 MW on 2025-02-14 requiring $1.4 billion",
            raw_signal_id=sig.id,
            source_url=sig.source_url,
            source_excerpt="PJM projected 850 MW ... $1.4 billion",
        )
    ]

    result = audit_claim_traceability(body, citations, [sig])
    assert result["passed"] is True
    assert result["invalid_citations"] == []
    assert result["untraced_tokens"] == []


def test_traceability_rejects_untraced_mw_and_mismatched_url() -> None:
    sig = _sample_signal()
    body = "PJM added 999 MW of load on 2025-02-14."
    bad_citations = [
        ClaimCitation(
            claim_text="999 MW",
            raw_signal_id=sig.id,
            source_url="https://wrong-domain.example.com",
            source_excerpt="fabricated",
        ),
        ClaimCitation(
            claim_text="unknown signal",
            raw_signal_id=uuid4(),
            source_url=sig.source_url,
            source_excerpt="missing",
        ),
    ]

    result = audit_claim_traceability(body, bad_citations, [sig])
    assert result["passed"] is False
    assert len(result["invalid_citations"]) == 2
    assert "999 MW" in result["untraced_tokens"]
