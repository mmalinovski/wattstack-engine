"""Supabase repository wrapper with an in-memory fallback for local dev/testing."""

from __future__ import annotations

import logging
from typing import Any, Protocol
from uuid import UUID

from wattstack.config import Settings, get_settings
from wattstack.db.models import (
    ChartAsset,
    EditorialDraft,
    ExtractedMetric,
    PublicationRecord,
    RawSignal,
    ScraperRun,
)

logger = logging.getLogger(__name__)


class SignalRepository(Protocol):
    """Storage protocol satisfied by both SupabaseRepository and InMemoryRepository."""

    def log_scraper_run(self, run: ScraperRun) -> ScraperRun: ...
    def upsert_raw_signals(self, signals: list[RawSignal]) -> int: ...
    def list_recent_scraper_runs(self, limit: int = 25) -> list[dict[str, Any]]: ...
    def list_raw_signals(
        self, triage_status: str | None = None, limit: int = 50
    ) -> list[RawSignal]: ...
    def update_signal_triage(
        self,
        signal_id: UUID,
        triage_status: str,
        triage_score: float,
        translated_text: str | None = None,
    ) -> None: ...
    def insert_extracted_metrics(self, metrics: list[ExtractedMetric]) -> int: ...
    def save_draft(self, draft: EditorialDraft) -> EditorialDraft: ...
    def list_drafts(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]: ...
    def update_draft_status(self, draft_id: UUID, status: str) -> dict[str, Any] | None: ...
    def save_chart_asset(self, asset: ChartAsset) -> ChartAsset: ...
    def log_publication(self, pub: PublicationRecord) -> PublicationRecord: ...
    def get_dashboard_metrics(self) -> dict[str, Any]: ...


class SupabaseRepository:
    """Production Supabase repository using service-role credentials from Settings."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        if not self.settings.has_supabase:
            raise RuntimeError(
                "Supabase is not configured. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env."
            )
        from supabase import create_client

        self._client = create_client(
            self.settings.supabase_url,
            self.settings.supabase_service_role_key.get_secret_value(),
        )

    def log_scraper_run(self, run: ScraperRun) -> ScraperRun:
        payload = run.model_dump(mode="json")
        self._client.table("scraper_runs").upsert(payload, on_conflict="id").execute()
        return run

    def upsert_raw_signals(self, signals: list[RawSignal]) -> int:
        if not signals:
            return 0
        rows = []
        for signal in signals:
            signal.ensure_hash()
            row = signal.model_dump(mode="json", exclude_none=True)
            rows.append(row)
        resp = (
            self._client.table("raw_signals")
            .upsert(rows, on_conflict="content_hash", ignore_duplicates=True)
            .execute()
        )
        return len(resp.data or [])

    def list_recent_scraper_runs(self, limit: int = 25) -> list[dict[str, Any]]:
        resp = (
            self._client.table("scraper_runs")
            .select("*")
            .order("started_at", desc=True)
            .limit(limit)
            .execute()
        )
        return list(resp.data or [])

    def list_raw_signals(
        self, triage_status: str | None = None, limit: int = 50
    ) -> list[RawSignal]:
        query = self._client.table("raw_signals").select("*").order("created_at", desc=True)
        if triage_status:
            query = query.eq("triage_status", triage_status)
        resp = query.limit(limit).execute()
        return [RawSignal.model_validate(row) for row in (resp.data or [])]

    def update_signal_triage(
        self,
        signal_id: UUID,
        triage_status: str,
        triage_score: float,
        translated_text: str | None = None,
    ) -> None:
        patch: dict[str, Any] = {
            "triage_status": triage_status,
            "triage_score": triage_score,
        }
        if translated_text is not None:
            patch["translated_text"] = translated_text
        self._client.table("raw_signals").update(patch).eq("id", str(signal_id)).execute()

    def insert_extracted_metrics(self, metrics: list[ExtractedMetric]) -> int:
        if not metrics:
            return 0
        rows = [m.model_dump(mode="json") for m in metrics]
        resp = self._client.table("extracted_metrics").insert(rows).execute()
        return len(resp.data or [])

    def save_draft(self, draft: EditorialDraft) -> EditorialDraft:
        payload = draft.model_dump(mode="json")
        self._client.table("editorial_drafts").upsert(payload, on_conflict="id").execute()
        return draft

    def list_drafts(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        query = self._client.table("editorial_drafts").select("*").order("created_at", desc=True)
        if status:
            query = query.eq("status", status)
        resp = query.limit(limit).execute()
        return list(resp.data or [])

    def update_draft_status(self, draft_id: UUID, status: str) -> dict[str, Any] | None:
        resp = (
            self._client.table("editorial_drafts")
            .update({"status": status})
            .eq("id", str(draft_id))
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    def save_chart_asset(self, asset: ChartAsset) -> ChartAsset:
        payload = asset.model_dump(mode="json")
        self._client.table("chart_assets").upsert(payload, on_conflict="id").execute()
        return asset

    def log_publication(self, pub: PublicationRecord) -> PublicationRecord:
        payload = pub.model_dump(mode="json")
        self._client.table("publications").upsert(payload, on_conflict="id").execute()
        return pub

    def get_dashboard_metrics(self) -> dict[str, Any]:
        runs = self.list_recent_scraper_runs(limit=100)
        drafts = self.list_drafts(limit=100)
        signals = self.list_raw_signals(limit=200)
        total_runs = len(runs)
        failed_runs = sum(1 for r in runs if r.get("status") == "failed")
        return {
            "total_signals": len(signals),
            "relevant_signals": sum(1 for s in signals if s.triage_status == "relevant"),
            "scraper_runs": total_runs,
            "scraper_success_rate": (
                round(((total_runs - failed_runs) / total_runs) * 100, 1) if total_runs else 100.0
            ),
            "drafts_in_review": sum(
                1 for d in drafts if d.get("status") in {"draft", "in_review"}
            ),
            "drafts_approved": sum(
                1 for d in drafts if d.get("status") in {"approved", "published"}
            ),
        }


class InMemoryRepository:
    """In-memory repository for unit tests and local dry-runs without Supabase."""

    def __init__(self) -> None:
        self.scraper_runs: dict[UUID, ScraperRun] = {}
        self.raw_signals: dict[str, RawSignal] = {}
        self.extracted_metrics: list[ExtractedMetric] = []
        self.drafts: dict[UUID, EditorialDraft] = {}
        self.chart_assets: dict[UUID, ChartAsset] = {}
        self.publications: dict[UUID, PublicationRecord] = {}

    def log_scraper_run(self, run: ScraperRun) -> ScraperRun:
        self.scraper_runs[run.id] = run.model_copy(deep=True)
        return run

    def upsert_raw_signals(self, signals: list[RawSignal]) -> int:
        inserted = 0
        for signal in signals:
            content_hash = signal.ensure_hash()
            if content_hash not in self.raw_signals:
                self.raw_signals[content_hash] = signal.model_copy(deep=True)
                inserted += 1
        return inserted

    def list_recent_scraper_runs(self, limit: int = 25) -> list[dict[str, Any]]:
        ordered = sorted(
            self.scraper_runs.values(),
            key=lambda r: r.started_at,
            reverse=True,
        )[:limit]
        return [r.model_dump(mode="json") for r in ordered]

    def list_raw_signals(
        self, triage_status: str | None = None, limit: int = 50
    ) -> list[RawSignal]:
        items = list(self.raw_signals.values())
        if triage_status:
            items = [s for s in items if s.triage_status == triage_status]
        items.sort(key=lambda s: s.created_at, reverse=True)
        return items[:limit]

    def update_signal_triage(
        self,
        signal_id: UUID,
        triage_status: str,
        triage_score: float,
        translated_text: str | None = None,
    ) -> None:
        for signal in self.raw_signals.values():
            if signal.id == signal_id:
                signal.triage_status = triage_status  # type: ignore[assignment]
                signal.triage_score = triage_score
                if translated_text is not None:
                    signal.translated_text = translated_text
                break

    def insert_extracted_metrics(self, metrics: list[ExtractedMetric]) -> int:
        self.extracted_metrics.extend(metrics)
        return len(metrics)

    def save_draft(self, draft: EditorialDraft) -> EditorialDraft:
        self.drafts[draft.id] = draft.model_copy(deep=True)
        return draft

    def list_drafts(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        items = list(self.drafts.values())
        if status:
            items = [d for d in items if d.status == status]
        items.sort(key=lambda d: d.created_at, reverse=True)
        return [d.model_dump(mode="json") for d in items[:limit]]

    def update_draft_status(self, draft_id: UUID, status: str) -> dict[str, Any] | None:
        draft = self.drafts.get(draft_id)
        if not draft:
            return None
        draft.status = status  # type: ignore[assignment]
        return draft.model_dump(mode="json")

    def save_chart_asset(self, asset: ChartAsset) -> ChartAsset:
        self.chart_assets[asset.id] = asset.model_copy(deep=True)
        return asset

    def log_publication(self, pub: PublicationRecord) -> PublicationRecord:
        self.publications[pub.id] = pub.model_copy(deep=True)
        return pub

    def get_dashboard_metrics(self) -> dict[str, Any]:
        runs = list(self.scraper_runs.values())
        failed = sum(1 for r in runs if r.status == "failed")
        total = len(runs)
        return {
            "total_signals": len(self.raw_signals),
            "relevant_signals": sum(
                1 for s in self.raw_signals.values() if s.triage_status == "relevant"
            ),
            "scraper_runs": total,
            "scraper_success_rate": round(((total - failed) / total) * 100, 1) if total else 100.0,
            "drafts_in_review": sum(
                1 for d in self.drafts.values() if d.status in {"draft", "in_review"}
            ),
            "drafts_approved": sum(
                1 for d in self.drafts.values() if d.status in {"approved", "published"}
            ),
        }


def get_repository(settings: Settings | None = None) -> SignalRepository:
    """Return SupabaseRepository when configured, otherwise InMemoryRepository."""
    cfg = settings or get_settings()
    if cfg.has_supabase:
        return SupabaseRepository(cfg)
    logger.warning("Supabase credentials not set; falling back to InMemoryRepository.")
    return InMemoryRepository()
