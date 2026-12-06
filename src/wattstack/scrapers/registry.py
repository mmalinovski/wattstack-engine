"""Scraper registry and fault-isolated pipeline runner."""

from __future__ import annotations

import asyncio
import logging

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import ScraperRun
from wattstack.scrapers.base import BaseScraper
from wattstack.scrapers.entsoe import EntsoeScraper
from wattstack.scrapers.ferc import FercScraper
from wattstack.scrapers.pjm_queue import PjmQueueScraper

logger = logging.getLogger(__name__)

DEFAULT_SCRAPERS: list[type[BaseScraper]] = [
    FercScraper,
    PjmQueueScraper,
    EntsoeScraper,
]


async def run_all_scrapers(
    repo: SignalRepository,
    settings: Settings | None = None,
    scrapers: list[BaseScraper] | None = None,
) -> list[ScraperRun]:
    """Execute all configured scrapers concurrently without ever crashing the pipeline."""
    cfg = settings or get_settings()
    instances = scrapers if scrapers is not None else [cls(cfg) for cls in DEFAULT_SCRAPERS]

    async def _run_one(scraper: BaseScraper) -> ScraperRun:
        return await scraper.execute(repo)

    runs = await asyncio.gather(*[_run_one(s) for s in instances])
    succeeded = sum(1 for r in runs if r.status == "success")
    failed = sum(1 for r in runs if r.status == "failed")
    logger.info(
        "Scraper batch complete: total=%d succeeded=%d failed=%d",
        len(runs),
        succeeded,
        failed,
    )
    return list(runs)
