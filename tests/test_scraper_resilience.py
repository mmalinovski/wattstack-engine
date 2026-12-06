"""Tests for scraper fault isolation & scraper_runs logging (Engineering Standard #2)."""

from __future__ import annotations

import httpx
import pytest

from wattstack.db.client import InMemoryRepository
from wattstack.db.models import RawSignal
from wattstack.scrapers.base import BaseScraper
from wattstack.scrapers.registry import run_all_scrapers


class CrashingScraper(BaseScraper):
    name = "crashing_tso"
    region = "EU"

    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        raise RuntimeError("Upstream TSO endpoint returned HTTP 503")


class HealthyScraper(BaseScraper):
    name = "healthy_iso"
    region = "US"

    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        return [
            RawSignal(
                source_name=self.name,
                region="US",
                topic="grid_queue",
                source_url="https://example.org/pjm/order-2025",
                title="PJM clears 450 MW BESS interconnection in Dominion zone",
                raw_text="PJM cleared 450 MW of battery storage valued at $620 million in 2025.",
            )
        ]


@pytest.mark.asyncio
async def test_crashing_scraper_logs_failure_without_crashing_pipeline() -> None:
    repo = InMemoryRepository()
    runs = await run_all_scrapers(
        repo=repo,
        scrapers=[CrashingScraper(), HealthyScraper()],
    )

    assert len(runs) == 2
    by_name = {r.scraper_name: r for r in runs}

    assert by_name["crashing_tso"].status == "failed"
    assert by_name["crashing_tso"].error_type == "RuntimeError"
    assert "HTTP 503" in (by_name["crashing_tso"].error_message or "")
    assert by_name["crashing_tso"].traceback is not None

    assert by_name["healthy_iso"].status == "success"
    assert by_name["healthy_iso"].signals_fetched == 1
    assert by_name["healthy_iso"].signals_inserted == 1

    # Both runs must be persisted to scraper_runs
    stored_runs = repo.list_recent_scraper_runs(limit=10)
    assert len(stored_runs) == 2
    assert len(repo.list_raw_signals()) == 1
