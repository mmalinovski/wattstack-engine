"""US PJM Interconnection queue, capacity auction, and large-load announcements scraper."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import feedparser
import httpx

from wattstack.db.models import RawSignal, Region, Topic
from wattstack.scrapers.base import BaseScraper

PJM_KEYWORDS = (
    "data center",
    "queue",
    "interconnection",
    "capacity",
    "auction",
    "bess",
    "storage",
    "battery",
    "load forecast",
    "transmission",
    "mw",
    "gw",
)


def _classify_pjm_topic(text: str) -> Topic:
    lowered = text.lower()
    if any(k in lowered for k in ("data center", "load forecast", "large load")):
        return "data_center_power"
    if any(k in lowered for k in ("storage", "battery", "bess")):
        return "bess"
    if any(k in lowered for k in ("queue", "interconnection", "transmission")):
        return "grid_queue"
    return "regulatory"


class PjmQueueScraper(BaseScraper):
    """Scrapes PJM Inside Lines RSS for interconnection queue and Northern Virginia load news."""

    name = "pjm_insidelines"
    region: Region = "US"
    feed_url = "https://insidelines.pjm.com/feed/"

    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        response = await client.get(self.feed_url)
        response.raise_for_status()

        parsed = feedparser.parse(response.text)
        signals: list[RawSignal] = []

        for entry in parsed.entries:
            title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            summary = (entry.get("summary") or "").strip()
            if not title or not link:
                continue

            combined = f"{title}\n\n{summary}"
            if not any(kw in combined.lower() for kw in PJM_KEYWORDS):
                continue

            pub_dt: datetime | None = None
            raw_pub = entry.get("published")
            if raw_pub:
                try:
                    dt = parsedate_to_datetime(raw_pub)
                    pub_dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
                except (TypeError, ValueError):
                    pub_dt = None

            signals.append(
                RawSignal(
                    source_name=self.name,
                    region=self.region,
                    topic=_classify_pjm_topic(combined),
                    external_id=entry.get("id") or link,
                    source_url=link,
                    title=title,
                    published_at=pub_dt,
                    language="en",
                    raw_text=combined,
                    structured_data={"feed_url": self.feed_url, "iso": "PJM"},
                )
            )

        return signals
