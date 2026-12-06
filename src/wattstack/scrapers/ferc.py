"""US FERC regulatory filings and interconnection order scraper."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import feedparser
import httpx

from wattstack.db.models import RawSignal, Region, Topic
from wattstack.scrapers.base import BaseScraper

FERC_KEYWORDS = (
    "data center",
    "co-location",
    "colocation",
    "interconnection",
    "transmission",
    "storage",
    "battery",
    "bess",
    "pjm",
    "ercot",
    "miso",
    "caiso",
    "order 2023",
    "large load",
    "megawatt",
    "mw",
    "gw",
)


def _classify_topic(text: str) -> Topic:
    lowered = text.lower()
    if any(k in lowered for k in ("data center", "co-location", "colocation", "large load")):
        return "data_center_power"
    if any(k in lowered for k in ("battery", "bess", "energy storage")):
        return "bess"
    if any(k in lowered for k in ("interconnection", "queue", "order 2023", "transmission")):
        return "grid_queue"
    return "regulatory"


def _parse_date(raw_date: str | None) -> datetime | None:
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


class FercScraper(BaseScraper):
    """Scrapes FERC news & regulatory RSS feeds for US power/interconnection orders."""

    name = "ferc_orders"
    region: Region = "US"
    feed_url = "https://www.ferc.gov/news-events/news/rss"

    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        response = await client.get(self.feed_url)
        response.raise_for_status()

        parsed = feedparser.parse(response.text)
        signals: list[RawSignal] = []

        for entry in parsed.entries:
            title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            summary = (entry.get("summary") or entry.get("description") or "").strip()
            if not title or not link:
                continue

            combined = f"{title}\n\n{summary}"
            if not any(kw in combined.lower() for kw in FERC_KEYWORDS):
                continue

            signals.append(
                RawSignal(
                    source_name=self.name,
                    region=self.region,
                    topic=_classify_topic(combined),
                    external_id=entry.get("id") or link,
                    source_url=link,
                    title=title,
                    published_at=_parse_date(entry.get("published")),
                    language="en",
                    raw_text=combined,
                    structured_data={"feed_url": self.feed_url},
                )
            )

        return signals
