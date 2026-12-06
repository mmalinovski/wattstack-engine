"""EU ENTSO-E grid development, adequacy, and battery storage (BESS) scraper."""

from __future__ import annotations

from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from wattstack.db.models import RawSignal, Region, Topic
from wattstack.scrapers.base import BaseScraper

EU_KEYWORDS = (
    "data centre",
    "data center",
    "storage",
    "battery",
    "bess",
    "grid",
    "interconnector",
    "flexibility",
    "tyndp",
    "adequacy",
    "connection",
    "queue",
    "congestion",
    "mw",
    "gw",
)


def _classify_eu_topic(text: str) -> Topic:
    lowered = text.lower()
    if any(k in lowered for k in ("data centre", "data center", "hyperscale")):
        return "data_center_power"
    if any(k in lowered for k in ("battery", "bess", "storage", "flexibility")):
        return "bess"
    if any(k in lowered for k in ("queue", "connection", "interconnector", "congestion", "tyndp")):
        return "grid_queue"
    return "regulatory"


class EntsoeScraper(BaseScraper):
    """Scrapes ENTSO-E newsroom for European TSO grid capacity, congestion, and BESS signals."""

    name = "entsoe_news"
    region: Region = "EU"
    news_url = "https://www.entsoe.eu/news/"

    async def fetch_signals(self, client: httpx.AsyncClient) -> list[RawSignal]:
        response = await client.get(self.news_url)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        signals: list[RawSignal] = []

        for article in soup.select("article, .news-item, .post"):
            link_tag = article.find("a", href=True)
            if not link_tag:
                continue

            title = link_tag.get_text(" ", strip=True)
            href = urljoin(self.news_url, str(link_tag["href"]))
            body_text = article.get_text(" ", strip=True)
            if not title or not href:
                continue

            if not any(kw in body_text.lower() for kw in EU_KEYWORDS):
                continue

            signals.append(
                RawSignal(
                    source_name=self.name,
                    region=self.region,
                    topic=_classify_eu_topic(body_text),
                    external_id=href,
                    source_url=href,
                    title=title,
                    language="en",
                    raw_text=body_text,
                    structured_data={"source_page": self.news_url, "body": "ENTSO-E"},
                )
            )

        return signals
