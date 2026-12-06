"""Resilient BaseScraper guaranteeing graceful failure and Supabase scraper_runs logging."""

from __future__ import annotations

import logging
import time
import traceback as tb
from abc import ABC, abstractmethod

import httpx

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import RawSignal, Region, ScraperRun, utc_now

logger = logging.getLogger(__name__)


class BaseScraper(ABC):
    """Base class for every WattStack primary-source scraper.

    Engineering Standard #2:
    Every scraper MUST fail gracefully (log errors to `scraper_runs` and never
    crash the full pipeline).
    """

    name: str = "base"
    region: Region = "TRANSATLANTIC"
    timeout_seconds: float = 25.0
    user_agent: str = "WattStackEngine/0.1 (+https://wattstack.io; B2B grid intelligence)"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def build_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_seconds),
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
        )

    @abstractmethod
    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        """Fetch and normalize raw signals from the primary regulatory or grid source."""

    async def execute(
        self,
        repo: SignalRepository,
        client: httpx.AsyncClient | None = None,
    ) -> ScraperRun:
        """Run the scraper inside a strict fault-isolation boundary.

        Always persists a `ScraperRun` record (`success` or `failed`) and never
        propagates exceptions to the pipeline caller.
        """
        started_perf = time.perf_counter()
        run = ScraperRun(
            scraper_name=self.name,
            region=self.region,
            status="running",
            started_at=utc_now(),
        )
        self._safe_log_run(repo, run)

        owns_client = client is None
        http_client = client or self.build_http_client()
        try:
            signals = await self.fetch_signals(http_client)
            for signal in signals:
                signal.scraper_run_id = run.id
                signal.ensure_hash()

            inserted = repo.upsert_raw_signals(signals)
            run.status = "success"
            run.signals_fetched = len(signals)
            run.signals_inserted = inserted
            logger.info(
                "Scraper '%s' succeeded: fetched=%d inserted=%d",
                self.name,
                run.signals_fetched,
                run.signals_inserted,
            )
        except Exception as exc:
            run.status = "failed"
            run.error_type = type(exc).__name__
            run.error_message = str(exc)[:1000]
            run.traceback = tb.format_exc()[-4000:]
            logger.exception("Scraper '%s' failed gracefully: %s", self.name, exc)
        finally:
            if owns_client:
                await http_client.aclose()
            run.finished_at = utc_now()
            run.duration_ms = int((time.perf_counter() - started_perf) * 1000)
            self._safe_log_run(repo, run)

        return run

    def _safe_log_run(self, repo: SignalRepository, run: ScraperRun) -> None:
        try:
            repo.log_scraper_run(run)
        except Exception as log_exc:
            # Never allow telemetry failure to crash the pipeline either.
            logger.error(
                "Failed to persist scraper_run for '%s' (status=%s): %s",
                self.name,
                run.status,
                log_exc,
            )
