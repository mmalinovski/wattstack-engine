"""Supabase database helpers for WattStack Engine (aligned with 001_init.sql).

Provides clean helpers for:
- Inserting raw signals with URL + pgvector cosine similarity deduplication (> 0.88)
- Logging scraper runs gracefully without crashing the pipeline
- Managing scored_events, entities, and published_issues
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any, Literal

from src.config import Settings, get_settings

logger = logging.getLogger(__name__)

SignalRegion = Literal["US", "EU"]
ScoredEventStatus = Literal["pending", "used", "discarded"]
IssueStatus = Literal["draft", "approved", "scheduled", "published"]
ScraperRunStatus = Literal["running", "success", "partial", "failed"]

COSINE_DEDUP_THRESHOLD: float = 0.88
EMBEDDING_DIM: int = 768


def get_supabase_client(settings: Settings | None = None) -> Any:
    """Create a Supabase client from pydantic-settings (never hardcoded credentials)."""
    cfg = settings or get_settings()
    if not cfg.has_supabase:
        raise RuntimeError(
            "Supabase credentials missing. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env."
        )
    from supabase import create_client

    return create_client(
        cfg.supabase_url,
        cfg.supabase_service_role_key.get_secret_value(),
    )


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if len(vec_a) != len(vec_b) or not vec_a:
        raise ValueError("Vectors must be non-empty and have matching dimensions.")
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def find_similar_signals(
    embedding: Sequence[float],
    threshold: float = COSINE_DEDUP_THRESHOLD,
    limit: int = 5,
    client: Any | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Query `raw_signals` via pgvector RPC for rows with cosine similarity > `threshold`."""
    sb = client or get_supabase_client(settings)
    response = sb.rpc(
        "match_similar_signals",
        {
            "query_embedding": list(embedding),
            "similarity_threshold": float(threshold),
            "match_count": int(limit),
        },
    ).execute()
    rows = list(response.data or [])
    # Enforce strict > threshold guard even if an upstream mock/RPC uses >=.
    return [row for row in rows if float(row.get("similarity", 0.0)) > threshold]


def is_duplicate_signal(
    embedding: Sequence[float],
    threshold: float = COSINE_DEDUP_THRESHOLD,
    client: Any | None = None,
    settings: Settings | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """Return `(True, top_match)` if an existing raw signal has cosine similarity > 0.88."""
    matches = find_similar_signals(
        embedding=embedding,
        threshold=threshold,
        limit=1,
        client=client,
        settings=settings,
    )
    if matches:
        return True, matches[0]
    return False, None


def insert_signal(
    *,
    source_name: str,
    region: SignalRegion,
    raw_url: str,
    title: str,
    raw_text: str,
    original_language: str = "en",
    embedding: Sequence[float] | None = None,
    scraped_at: datetime | None = None,
    deduplicate: bool = True,
    similarity_threshold: float = COSINE_DEDUP_THRESHOLD,
    client: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Insert a signal into `raw_signals` with URL + vector cosine (> 0.88) deduplication.

    Returns the inserted row dict, or `None` when skipped as a duplicate.
    """
    sb = client or get_supabase_client(settings)

    if embedding is not None:
        if len(embedding) != EMBEDDING_DIM:
            raise ValueError(
                f"Expected embedding length {EMBEDDING_DIM}, got {len(embedding)}."
            )
        if deduplicate:
            duplicate, match = is_duplicate_signal(
                embedding=embedding,
                threshold=similarity_threshold,
                client=sb,
                settings=settings,
            )
            if duplicate:
                logger.info(
                    "Skipping near-duplicate signal '%s' (cosine=%.4f > %.2f, matched_id=%s)",
                    title,
                    float(match.get("similarity", 0.0)) if match else 0.0,
                    similarity_threshold,
                    match.get("id") if match else None,
                )
                return None

    payload: dict[str, Any] = {
        "source_name": source_name,
        "region": region,
        "original_language": original_language,
        "raw_url": raw_url,
        "title": title,
        "raw_text": raw_text,
        "scraped_at": (scraped_at or datetime.now(UTC)).isoformat(),
    }
    if embedding is not None:
        payload["embedding"] = list(embedding)

    resp = (
        sb.table("raw_signals")
        .upsert(payload, on_conflict="raw_url", ignore_duplicates=True)
        .execute()
    )
    rows = list(resp.data or [])
    return rows[0] if rows else None


def log_scraper_run(
    *,
    source_name: str,
    status: ScraperRunStatus,
    items_fetched: int = 0,
    error_message: str | None = None,
    ran_at: datetime | None = None,
    client: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Persist a scraper execution record to `scraper_runs`.

    Engineering Standard #2: Never crash the pipeline if logging itself fails.
    """
    payload: dict[str, Any] = {
        "source_name": source_name,
        "status": status,
        "items_fetched": items_fetched,
        "error_message": error_message[:1000] if error_message else None,
        "ran_at": (ran_at or datetime.now(UTC)).isoformat(),
    }
    try:
        sb = client or get_supabase_client(settings)
        resp = sb.table("scraper_runs").insert(payload).execute()
        rows = list(resp.data or [])
        return rows[0] if rows else payload
    except Exception as exc:
        logger.error("Failed to log scraper_run for '%s': %s", source_name, exc)
        return None


def insert_scored_event(
    *,
    raw_signal_id: str,
    english_summary: str,
    impact_score: int,
    category: str,
    metrics_json: dict[str, Any] | None = None,
    status: ScoredEventStatus = "pending",
    client: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Insert a triaged & scored event referencing `raw_signals(id)`."""
    sb = client or get_supabase_client(settings)
    payload = {
        "raw_signal_id": raw_signal_id,
        "english_summary": english_summary,
        "impact_score": impact_score,
        "category": category,
        "metrics_json": metrics_json or {},
        "status": status,
    }
    resp = sb.table("scored_events").insert(payload).execute()
    rows = list(resp.data or [])
    return rows[0] if rows else None


def mark_scored_events_used(
    raw_signal_ids: Sequence[str],
    *,
    client: Any | None = None,
    settings: Settings | None = None,
) -> int:
    """Mark featured `scored_events` rows as `used` so subsequent issues never repeat them."""
    ids = [str(rid).strip() for rid in raw_signal_ids if str(rid).strip()]
    if not ids:
        return 0
    try:
        sb = client or get_supabase_client(settings)
        resp = (
            sb.table("scored_events")
            .update({"status": "used"})
            .in_("raw_signal_id", ids)
            .execute()
        )
        return len(resp.data or [])
    except Exception as exc:
        logger.warning("Failed to mark scored_events as used: %s", exc)
        return 0


def list_used_signal_ids(
    *,
    limit: int = 200,
    client: Any | None = None,
    settings: Settings | None = None,
) -> set[str]:
    """Return `raw_signal_id` values already used in previously generated issues."""
    try:
        sb = client or get_supabase_client(settings)
        resp = (
            sb.table("scored_events")
            .select("raw_signal_id")
            .eq("status", "used")
            .limit(limit)
            .execute()
        )
        return {
            str(row["raw_signal_id"])
            for row in (resp.data or [])
            if row.get("raw_signal_id")
        }
    except Exception as exc:
        logger.warning("Failed to list used raw_signal_ids: %s", exc)
        return set()


def upsert_entity(
    *,
    name: str,
    entity_type: str,
    region: SignalRegion,
    notes_history: list[dict[str, Any]] | None = None,
    client: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Create or update a tracked entity (TSO, utility, hyperscaler, BESS developer)."""
    sb = client or get_supabase_client(settings)
    payload = {
        "name": name,
        "entity_type": entity_type,
        "region": region,
        "notes_history": notes_history or [],
        "updated_at": datetime.now(UTC).isoformat(),
    }
    resp = sb.table("entities").upsert(payload, on_conflict="name").execute()
    rows = list(resp.data or [])
    return rows[0] if rows else None


def save_published_issue(
    *,
    publish_date: date,
    subject_line: str,
    markdown_body: str,
    chart_path: str | None = None,
    social_posts_json: dict[str, Any] | None = None,
    qa_score: float | None = None,
    status: IssueStatus = "draft",
    beehiiv_post_id: str | None = None,
    client: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Persist a newsletter / daily chart issue into `published_issues`."""
    sb = client or get_supabase_client(settings)
    payload = {
        "publish_date": publish_date.isoformat(),
        "subject_line": subject_line,
        "markdown_body": markdown_body,
        "chart_path": chart_path,
        "social_posts_json": social_posts_json or {},
        "qa_score": qa_score,
        "status": status,
        "beehiiv_post_id": beehiiv_post_id,
    }
    resp = sb.table("published_issues").insert(payload).execute()
    rows = list(resp.data or [])
    return rows[0] if rows else None
