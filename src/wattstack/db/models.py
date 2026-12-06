"""Pydantic v2 domain models mirroring the Supabase schema."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

Region = Literal["US", "EU", "TRANSATLANTIC"]
Topic = Literal["data_center_power", "grid_queue", "bess", "regulatory", "ppa", "other"]
ScraperStatus = Literal["running", "success", "partial", "failed"]
TriageStatus = Literal["pending", "relevant", "archived", "used"]
DraftStatus = Literal["draft", "in_review", "approved", "published", "rejected"]
FactCheckStatus = Literal["pending", "passed", "failed"]
IssueType = Literal["newsletter", "daily_chart"]
Channel = Literal["beehiiv", "linkedin", "x"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def compute_content_hash(source_name: str, source_url: str, title: str) -> str:
    """Deterministic SHA-256 deduplication key for raw signals."""
    payload = f"{source_name.strip().lower()}|{source_url.strip()}|{title.strip()}".encode()
    return hashlib.sha256(payload).hexdigest()


class ScraperRun(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    scraper_name: str
    region: Region
    status: ScraperStatus = "running"
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    duration_ms: int | None = None
    signals_fetched: int = 0
    signals_inserted: int = 0
    error_type: str | None = None
    error_message: str | None = None
    traceback: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RawSignal(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    scraper_run_id: UUID | None = None
    source_name: str
    region: Region
    topic: Topic = "other"
    external_id: str | None = None
    source_url: str
    title: str
    published_at: datetime | None = None
    language: str = "en"
    raw_text: str
    translated_text: str | None = None
    structured_data: dict[str, Any] = Field(default_factory=dict)
    content_hash: str = ""
    embedding: list[float] | None = None
    triage_score: float | None = None
    triage_status: TriageStatus = "pending"
    created_at: datetime = Field(default_factory=utc_now)

    def ensure_hash(self) -> str:
        if not self.content_hash:
            self.content_hash = compute_content_hash(
                self.source_name, self.source_url, self.title
            )
        return self.content_hash


class ExtractedMetric(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    raw_signal_id: UUID
    source_url: str
    metric_name: str
    value_numeric: float
    unit: str
    entity_name: str | None = None
    jurisdiction: str | None = None
    effective_date: date | None = None
    quote_excerpt: str


class ClaimCitation(BaseModel):
    """Traces a single numeric/date claim in generated copy back to raw_signals."""

    claim_text: str
    raw_signal_id: UUID
    source_url: str
    source_excerpt: str
    verified: bool = False
    discrepancy_note: str | None = None


class EditorialDraft(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    issue_type: IssueType = "newsletter"
    title: str
    subtitle: str | None = None
    body_markdown: str
    citations: list[ClaimCitation] = Field(default_factory=list)
    fact_check_status: FactCheckStatus = "pending"
    fact_check_report: dict[str, Any] = Field(default_factory=dict)
    brand_bible_violations: list[str] = Field(default_factory=list)
    status: DraftStatus = "draft"
    revision_count: int = 0
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ChartSpec(BaseModel):
    """Structured Chart.js specification rendered to 1200x675 PNG via Playwright."""

    chart_type: Literal["bar", "line", "horizontalBar", "stackedBar"] = "bar"
    title: str
    subtitle: str
    source_line: str
    y_axis_label: str = ""
    x_axis_label: str = ""
    labels: list[str]
    datasets: list[dict[str, Any]]
    raw_signal_ids: list[UUID] = Field(default_factory=list)
    annotation_note: str | None = None


class ChartAsset(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    draft_id: UUID | None = None
    title: str
    subtitle: str | None = None
    source_line: str
    chart_spec: dict[str, Any]
    raw_signal_ids: list[UUID] = Field(default_factory=list)
    png_path: str | None = None
    storage_url: str | None = None
    width: int = 1200
    height: int = 675
    created_at: datetime = Field(default_factory=utc_now)


class PublicationRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    draft_id: UUID | None = None
    chart_asset_id: UUID | None = None
    channel: Channel
    external_post_id: str | None = None
    external_url: str | None = None
    status: Literal["queued", "drafted", "published", "failed"] = "queued"
    published_at: datetime | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
