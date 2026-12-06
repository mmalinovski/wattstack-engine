"""Unit tests verifying src/config.py, supabase/migrations/001_init.sql syntax, and src/db.py helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from src.config import Settings
from src.db import (
    COSINE_DEDUP_THRESHOLD,
    EMBEDDING_DIM,
    cosine_similarity,
    insert_signal,
    is_duplicate_signal,
    log_scraper_run,
)

ROOT = Path(__file__).resolve().parents[1]
INIT_SQL_PATH = ROOT / "supabase" / "migrations" / "001_init.sql"


def _strip_sql_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def _extract_table_block(sql: str, table_name: str) -> str:
    pattern = re.compile(
        rf"create\s+table\s+if\s+not\s+exists\s+public\.{re.escape(table_name)}\s*\((.*?)\);",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(sql)
    assert match is not None, f"Missing CREATE TABLE block for '{table_name}'"
    return match.group(1)


def test_src_config_loads_pydantic_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("SUPABASE_URL", "https://wattstack.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role")
    monkeypatch.setenv("VECTOR_DEDUP_THRESHOLD", "0.88")

    cfg = Settings(_env_file=None)
    assert cfg.gemini_api_key.get_secret_value() == "test-gemini-key"
    assert cfg.gemini_flash_model == "gemini-2.5-flash"
    assert cfg.gemini_pro_model == "gemini-2.5-pro"
    assert cfg.vector_dedup_threshold == pytest.approx(0.88)
    assert cfg.embedding_dimensions == 768
    assert cfg.has_gemini and cfg.has_supabase


def test_init_sql_syntax_and_balanced_delimiters() -> None:
    assert INIT_SQL_PATH.exists(), "supabase/migrations/001_init.sql must exist"
    raw_sql = INIT_SQL_PATH.read_text(encoding="utf-8")
    cleaned = _strip_sql_comments(raw_sql).strip()

    assert cleaned, "001_init.sql must not be empty"
    assert cleaned.endswith(";"), "001_init.sql must end with a semicolon"
    assert cleaned.count("$$") % 2 == 0, "Unbalanced dollar-quoted $$ blocks in SQL"
    assert cleaned.count("'") % 2 == 0, "Unbalanced single quotes in SQL"

    depth = 0
    for ch in cleaned:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            assert depth >= 0, "Unexpected closing parenthesis in SQL"
    assert depth == 0, f"Unbalanced parentheses in SQL (remaining depth={depth})"


def test_init_sql_enables_pgvector_enums_and_five_exact_tables() -> None:
    sql = _strip_sql_comments(INIT_SQL_PATH.read_text(encoding="utf-8"))
    lowered = sql.lower()

    assert 'create extension if not exists "vector";' in lowered
    assert "enum ('us', 'eu')" in lowered
    assert "enum ('pending', 'used', 'discarded')" in lowered
    assert "enum ('draft', 'approved', 'scheduled', 'published')" in lowered

    raw_signals = _extract_table_block(sql, "raw_signals").lower()
    for col in (
        "id ",
        "source_name",
        "region",
        "original_language",
        "raw_url text not null unique",
        "title",
        "raw_text",
        "scraped_at",
        "embedding vector(768)",
    ):
        assert col in raw_signals

    scored_events = _extract_table_block(sql, "scored_events").lower()
    for col in (
        "id ",
        "raw_signal_id uuid not null references public.raw_signals(id)",
        "english_summary",
        "impact_score integer",
        "category",
        "metrics_json jsonb",
        "status public.scored_event_status",
    ):
        assert col in scored_events

    entities = _extract_table_block(sql, "entities").lower()
    for col in (
        "id ",
        "name text not null unique",
        "entity_type",
        "region public.signal_region",
        "notes_history jsonb",
        "updated_at",
    ):
        assert col in entities

    published_issues = _extract_table_block(sql, "published_issues").lower()
    for col in (
        "id ",
        "publish_date date",
        "subject_line",
        "markdown_body",
        "chart_path",
        "social_posts_json jsonb",
        "qa_score double precision",
        "status public.issue_status",
        "beehiiv_post_id",
    ):
        assert col in published_issues

    scraper_runs = _extract_table_block(sql, "scraper_runs").lower()
    for col in ("id ", "source_name", "status", "items_fetched", "error_message", "ran_at"):
        assert col in scraper_runs

    assert "create or replace function public.match_similar_signals" in lowered
    assert "similarity_threshold double precision default 0.88" in lowered


class _FakeResponse:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _FakeTableQuery:
    def __init__(self, store: list[dict[str, Any]], unique_field: str | None = None) -> None:
        self._store = store
        self._unique_field = unique_field
        self._payload: dict[str, Any] = {}
        self._ignore_duplicates = False

    def upsert(
        self,
        payload: dict[str, Any],
        on_conflict: str | None = None,
        ignore_duplicates: bool = False,
    ) -> _FakeTableQuery:
        self._payload = payload
        self._unique_field = on_conflict
        self._ignore_duplicates = ignore_duplicates
        return self

    def insert(self, payload: dict[str, Any]) -> _FakeTableQuery:
        self._payload = payload
        return self

    def execute(self) -> _FakeResponse:
        if self._unique_field:
            key_val = self._payload.get(self._unique_field)
            for row in self._store:
                if row.get(self._unique_field) == key_val:
                    return _FakeResponse([] if self._ignore_duplicates else [row])
        row = {"id": f"row-{len(self._store) + 1}", **self._payload}
        self._store.append(row)
        return _FakeResponse([row])


class _FakeRpcCall:
    def __init__(self, rows: list[dict[str, Any]], params: dict[str, Any]) -> None:
        self._rows = rows
        self._params = params

    def execute(self) -> _FakeResponse:
        query_vec = self._params["query_embedding"]
        threshold = self._params["similarity_threshold"]
        limit = self._params["match_count"]
        matches = []
        for row in self._rows:
            emb = row.get("embedding")
            if emb is None:
                continue
            sim = cosine_similarity(query_vec, emb)
            if sim > threshold:
                matches.append({**row, "similarity": sim})
        matches.sort(key=lambda r: r["similarity"], reverse=True)
        return _FakeResponse(matches[:limit])


class _FakeSupabaseClient:
    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "raw_signals": [],
            "scraper_runs": [],
        }

    def table(self, name: str) -> _FakeTableQuery:
        return _FakeTableQuery(self.tables.setdefault(name, []))

    def rpc(self, fn_name: str, params: dict[str, Any]) -> _FakeRpcCall:
        assert fn_name == "match_similar_signals"
        return _FakeRpcCall(self.tables["raw_signals"], params)


def _basis_embedding(index: int) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    vec[index] = 1.0
    return vec


def test_db_insert_signal_deduplicates_above_088_cosine() -> None:
    fake_sb = _FakeSupabaseClient()
    base_vec = _basis_embedding(0)

    first = insert_signal(
        source_name="pjm_insidelines",
        region="US",
        raw_url="https://insidelines.pjm.com/signal-1",
        title="PJM clears 900 MW data center load",
        raw_text="PJM cleared 900 MW of data center load.",
        embedding=base_vec,
        client=fake_sb,
    )
    assert first is not None
    assert len(fake_sb.tables["raw_signals"]) == 1

    # Near-identical vector (cosine ~ 0.995 > 0.88) -> must be skipped
    near_dup_vec = list(base_vec)
    near_dup_vec[1] = 0.1
    assert cosine_similarity(base_vec, near_dup_vec) > COSINE_DEDUP_THRESHOLD

    is_dup, match = is_duplicate_signal(near_dup_vec, client=fake_sb)
    assert is_dup is True
    assert match is not None

    skipped = insert_signal(
        source_name="ferc_orders",
        region="US",
        raw_url="https://ferc.gov/signal-1-repost",
        title="Duplicate story on PJM 900 MW load",
        raw_text="Same story from another wire.",
        embedding=near_dup_vec,
        client=fake_sb,
    )
    assert skipped is None
    assert len(fake_sb.tables["raw_signals"]) == 1

    # Distinct orthogonal vector (cosine = 0.0 <= 0.88) -> must insert
    distinct_vec = _basis_embedding(5)
    second = insert_signal(
        source_name="entsoe_news",
        region="EU",
        raw_url="https://entsoe.eu/bess-2025",
        title="Germany adds 1.2 GW grid-scale BESS",
        raw_text="ENTSO-E reports 1.2 GW BESS connection.",
        embedding=distinct_vec,
        client=fake_sb,
    )
    assert second is not None
    assert len(fake_sb.tables["raw_signals"]) == 2


def test_db_log_scraper_run_and_graceful_failure() -> None:
    fake_sb = _FakeSupabaseClient()
    row = log_scraper_run(
        source_name="entsoe_news",
        status="failed",
        items_fetched=0,
        error_message="HTTP 503 Service Unavailable",
        client=fake_sb,
    )
    assert row is not None
    assert row["source_name"] == "entsoe_news"
    assert row["status"] == "failed"
    assert row["items_fetched"] == 0
    assert "503" in row["error_message"]

    # Must not raise even if Supabase client itself fails
    class BrokenClient:
        def table(self, name: str) -> Any:
            raise ConnectionError("Supabase unreachable")

    assert (
        log_scraper_run(
            source_name="ferc_orders",
            status="failed",
            error_message="timeout",
            client=BrokenClient(),
        )
        is None
    )
