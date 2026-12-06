"""LangGraph nodes implementing WattStack's multi-agent editorial loop."""

from __future__ import annotations

import json
import logging
from typing import Any

from wattstack.db.client import SignalRepository
from wattstack.db.models import ChartSpec, EditorialDraft, RawSignal
from wattstack.editorial.state import (
    EditorialState,
    FactCheckVerdictOutput,
    ResearchBriefOutput,
    TriageBatchOutput,
    WriterDraftOutput,
)
from wattstack.llm.brand_bible import (
    BRAND_BIBLE_SYSTEM_PROMPT,
    audit_claim_traceability,
    find_brand_bible_violations,
)
from wattstack.llm.client import GeminiClient

logger = logging.getLogger(__name__)


def _serialize_signals_for_prompt(signals: list[RawSignal]) -> str:
    payload = [
        {
            "raw_signal_id": str(s.id),
            "source_name": s.source_name,
            "region": s.region,
            "topic": s.topic,
            "source_url": s.source_url,
            "title": s.title,
            "published_at": s.published_at.isoformat() if s.published_at else None,
            "language": s.language,
            "text": s.translated_text or s.raw_text,
            "structured_data": s.structured_data,
        }
        for s in signals
    ]
    return json.dumps(payload, indent=2)


class EditorialNodes:
    """Node handlers bound to a GeminiClient and SignalRepository."""

    def __init__(self, llm: GeminiClient, repo: SignalRepository) -> None:
        self.llm = llm
        self.repo = repo

    def triage_node(self, state: EditorialState) -> dict[str, Any]:
        """Stage 1 (gemini-2.5-flash): Triage relevance, translate non-English EU filings, extract facts."""
        signals = state.get("raw_signals", [])
        if not signals:
            return {"triaged_signals": [], "status": "aborted"}

        prompt = (
            "Triage the following regulatory/grid/BESS signals for WattStack "
            "(Transatlantic US+EU AI Data Center Power, Grid Queues, and Battery Storage). "
            "Score each signal from 0.0 to 1.0, mark `is_relevant=true` if score >= 0.65, "
            "translate non-English text into English in `translated_text`, and list verifiable numeric facts.\n\n"
            f"RAW_SIGNALS:\n{_serialize_signals_for_prompt(signals)}"
        )
        result = self.llm.generate_flash_structured(
            prompt=prompt,
            response_schema=TriageBatchOutput,
            system_instruction="You are a strict energy-markets triage analyst. Output valid JSON only.",
        )

        by_id = {s.id: s for s in signals}
        relevant: list[RawSignal] = []

        for item in result.items:
            signal = by_id.get(item.raw_signal_id)
            if not signal:
                continue
            status = "relevant" if item.is_relevant else "archived"
            signal.triage_score = item.relevance_score
            signal.triage_status = status
            if item.translated_text:
                signal.translated_text = item.translated_text
            self.repo.update_signal_triage(
                signal_id=signal.id,
                triage_status=status,
                triage_score=item.relevance_score,
                translated_text=item.translated_text,
            )
            if item.is_relevant:
                relevant.append(signal)

        relevant.sort(key=lambda s: s.triage_score or 0.0, reverse=True)
        return {"triaged_signals": relevant}

    def research_node(self, state: EditorialState) -> dict[str, Any]:
        """Stage 2 (gemini-2.5-pro): Synthesize transatlantic thesis grounded exclusively in raw_signals."""
        signals = state.get("triaged_signals") or state.get("raw_signals", [])
        if not signals:
            return {"research_brief": {}, "status": "aborted"}

        prompt = (
            "Build a deep institutional research brief comparing US and EU grid bottlenecks, "
            "AI data center load additions, and BESS deployment using ONLY the raw_signals below. "
            "Every evidence bullet must include the exact `raw_signal_id` and `source_url`.\n\n"
            f"TRIAGED_SIGNALS:\n{_serialize_signals_for_prompt(signals)}"
        )
        brief = self.llm.generate_pro_structured(
            prompt=prompt,
            response_schema=ResearchBriefOutput,
            system_instruction=BRAND_BIBLE_SYSTEM_PROMPT,
        )
        return {"research_brief": brief.model_dump(mode="json")}

    def writer_node(self, state: EditorialState) -> dict[str, Any]:
        """Stage 3 (gemini-2.5-pro): Draft institutional copy under the Brand Bible."""
        signals = state.get("triaged_signals") or state.get("raw_signals", [])
        issue_type = state.get("issue_type", "newsletter")
        brief = state.get("research_brief", {})
        revision_feedback = state.get("revision_feedback", "")
        revision_count = state.get("revision_count", 0)

        format_guide = (
            "Write a 600-900 word B2B newsletter briefing with: (1) Headline + Deck, "
            "(2) The Numbers That Matter (3-5 bulleted figures with inline source links), "
            "(3) Deep Dive Analysis, (4) Transatlantic Watchlist."
            if issue_type == "newsletter"
            else "Write a crisp 120-200 word daily chart commentary suitable for LinkedIn and X."
        )

        feedback_block = (
            f"\n\nREVISION FEEDBACK FROM FACT-CHECKER (FIX EVERY ITEM):\n{revision_feedback}\n"
            if revision_feedback
            else ""
        )

        prompt = (
            f"{format_guide}\n\n"
            f"RESEARCH_BRIEF:\n{json.dumps(brief, indent=2)}\n\n"
            f"PRIMARY_RAW_SIGNALS:\n{_serialize_signals_for_prompt(signals)}"
            f"{feedback_block}"
        )

        written = self.llm.generate_pro_structured(
            prompt=prompt,
            response_schema=WriterDraftOutput,
            system_instruction=BRAND_BIBLE_SYSTEM_PROMPT,
            temperature=0.25,
        )

        existing = state.get("draft")
        draft = EditorialDraft(
            id=existing.id if existing else EditorialDraft(title="", body_markdown="").id,
            issue_type=issue_type,
            title=written.title,
            subtitle=written.subtitle,
            body_markdown=written.body_markdown,
            citations=written.citations,
            revision_count=revision_count,
            status="draft",
        )
        return {"draft": draft}

    def fact_check_node(self, state: EditorialState) -> dict[str, Any]:
        """Stage 4 (gemini-2.5-pro + deterministic audit): Enforce zero hallucinations & zero clichés."""
        draft = state.get("draft")
        signals = state.get("triaged_signals") or state.get("raw_signals", [])
        if draft is None:
            return {"fact_check_passed": False, "status": "aborted"}

        # 1. Deterministic Brand Bible cliché scan
        cliche_hits = find_brand_bible_violations(
            f"{draft.title}\n{draft.subtitle or ''}\n{draft.body_markdown}"
        )

        # 2. Deterministic numeric/date/URL traceability audit
        trace_audit = audit_claim_traceability(
            body_markdown=draft.body_markdown,
            citations=draft.citations,
            raw_signals=signals,
        )

        # 3. Adversarial semantic verification via gemini-2.5-pro
        prompt = (
            "You are WattStack's adversarial fact-checker. Verify EVERY number, MW/GW figure, "
            "currency amount, entity name, and date in the draft against PRIMARY_RAW_SIGNALS. "
            "Fail the draft if ANY claim is unsupported, misquoted, or missing an exact raw_signal_id + source_url.\n\n"
            f"DRAFT:\n{draft.model_dump_json(indent=2)}\n\n"
            f"DETERMINISTIC_AUDIT:\n{json.dumps(trace_audit, indent=2)}\n\n"
            f"PRIMARY_RAW_SIGNALS:\n{_serialize_signals_for_prompt(signals)}"
        )
        verdict = self.llm.generate_pro_structured(
            prompt=prompt,
            response_schema=FactCheckVerdictOutput,
            system_instruction=(
                "Fact-checking is sacred. Reject any unsupported number, MW figure, currency, or date."
            ),
            temperature=0.0,
        )

        all_issues: list[str] = list(verdict.issues_found)
        if cliche_hits:
            all_issues.append(f"Brand Bible banned clichés detected: {', '.join(cliche_hits)}")
        for err in trace_audit["invalid_citations"]:  # type: ignore[index]
            all_issues.append(str(err))
        if trace_audit["untraced_tokens"]:  # type: ignore[index]
            all_issues.append(
                f"Untraced numeric/date tokens: {', '.join(trace_audit['untraced_tokens'])}"  # type: ignore[index]
            )

        passed = bool(verdict.passed and trace_audit["passed"] and not cliche_hits)
        report = {
            "passed": passed,
            "llm_verdict_passed": verdict.passed,
            "deterministic_trace_audit": trace_audit,
            "brand_bible_violations": cliche_hits,
            "issues": all_issues,
        }

        draft.citations = verdict.verified_citations or draft.citations
        draft.brand_bible_violations = cliche_hits
        draft.fact_check_report = report
        draft.fact_check_status = "passed" if passed else "failed"

        next_revision_count = state.get("revision_count", 0) + (0 if passed else 1)
        max_revisions = state.get("max_revisions", 2)

        if passed:
            draft.status = "in_review"
            self.repo.save_draft(draft)
        elif next_revision_count > max_revisions:
            # Never auto-approve a draft that failed fact-checking.
            draft.status = "in_review"
            self.repo.save_draft(draft)

        feedback_lines = all_issues[:]
        if verdict.revision_instructions:
            feedback_lines.append(verdict.revision_instructions)

        return {
            "draft": draft,
            "fact_check_passed": passed,
            "fact_check_report": report,
            "revision_count": next_revision_count,
            "revision_feedback": "\n- ".join(feedback_lines),
            "status": "passed" if passed else "needs_human_review",
        }

    def chart_spec_node(self, state: EditorialState) -> dict[str, Any]:
        """Stage 5 (gemini-2.5-pro): Produce a Chart.js specification backed by verified raw_signals."""
        draft = state.get("draft")
        signals = state.get("triaged_signals") or state.get("raw_signals", [])
        if draft is None:
            return {"chart_spec": None}

        prompt = (
            "Design a single high-signal publication-grade Chart.js specification (1200x675) "
            "that visualizes the most compelling quantitative comparison from the verified draft. "
            "Every data point MUST come strictly from PRIMARY_RAW_SIGNALS, and `source_line` must "
            "name the primary regulatory/grid sources.\n\n"
            f"VERIFIED_DRAFT:\n{draft.title}\n\n{draft.body_markdown}\n\n"
            f"PRIMARY_RAW_SIGNALS:\n{_serialize_signals_for_prompt(signals)}"
        )
        spec = self.llm.generate_pro_structured(
            prompt=prompt,
            response_schema=ChartSpec,
            system_instruction="You are a financial & energy data visualization editor (Bloomberg/FT style).",
            temperature=0.1,
        )
        return {"chart_spec": spec}
