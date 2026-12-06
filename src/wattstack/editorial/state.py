"""LangGraph state and structured agent output contracts."""

from __future__ import annotations

from typing import Any, Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, Field

from wattstack.db.models import ChartSpec, ClaimCitation, EditorialDraft, IssueType, RawSignal


class TriagedSignalItem(BaseModel):
    raw_signal_id: UUID
    relevance_score: float = Field(ge=0.0, le=1.0)
    is_relevant: bool
    translated_text: str | None = None
    key_facts: list[str] = Field(default_factory=list)


class TriageBatchOutput(BaseModel):
    items: list[TriagedSignalItem]


class ResearchBriefOutput(BaseModel):
    headline_angle: str
    transatlantic_thesis: str
    evidence_bullets: list[str]
    primary_signal_ids: list[UUID]


class WriterDraftOutput(BaseModel):
    title: str
    subtitle: str
    body_markdown: str
    citations: list[ClaimCitation]


class FactCheckVerdictOutput(BaseModel):
    passed: bool
    verified_citations: list[ClaimCitation]
    issues_found: list[str] = Field(default_factory=list)
    revision_instructions: str = ""


class EditorialState(TypedDict, total=False):
    issue_type: IssueType
    raw_signals: list[RawSignal]
    triaged_signals: list[RawSignal]
    research_brief: dict[str, Any]
    draft: EditorialDraft | None
    chart_spec: ChartSpec | None
    fact_check_passed: bool
    fact_check_report: dict[str, Any]
    revision_feedback: str
    revision_count: int
    max_revisions: int
    status: Literal["running", "passed", "needs_human_review", "aborted"]
