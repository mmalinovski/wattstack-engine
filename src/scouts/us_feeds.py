"""US primary-source scouts: FERC RSS, SEC EDGAR 8-K/10-Q watcher, PJM & ERCOT Firecrawl scrapers."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urljoin

import feedparser
import httpx
from bs4 import BeautifulSoup

from src.db import SignalRegion
from src.scouts.base import (
    BaseScout,
    ScoutSignal,
    extract_markdown_links,
    fetch_article_excerpt,
    firecrawl_scrape_page,
    parse_rfc_or_iso_date,
    strip_html,
)

logger = logging.getLogger(__name__)

FERC_KEYWORDS: tuple[str, ...] = (
    "data center",
    "data-center",
    "co-location",
    "colocation",
    "co-located",
    "interconnection",
    "transmission",
    "large load",
    "tariff",
    "battery",
    "bess",
    "storage",
    "pjm",
    "ercot",
    "miso",
    "caiso",
    "order 2023",
    "order 1920",
    "megawatt",
    "mw",
    "gw",
)

SEC_WATCHLIST: dict[str, str] = {
    "Dominion Energy": "0000715957",
    "NextEra Energy": "0000753308",
    "Constellation Energy": "0001868275",
    "Vistra Corp": "0001692819",
    "GE Vernova": "0001996810",
    "Vertiv Holdings": "0001674101",
    "Eaton Corp": "0001551182",
}

SEC_POWER_KEYWORDS: tuple[str, ...] = (
    "data center",
    "datacenter",
    "hyperscale",
    "interconnection",
    "power purchase",
    "ppa",
    "large load",
    "battery",
    "bess",
    "energy storage",
    "transformer",
    "switchgear",
    "substation",
    "grid",
    "transmission",
    "nuclear",
    "megawatt",
    "gigawatt",
    "cooling",
    "thermal",
    "co-location",
    "tariff",
)

PJM_KEYWORDS: tuple[str, ...] = (
    "data center",
    "large load",
    "queue",
    "interconnection",
    "capacity",
    "auction",
    "transmission",
    "storage",
    "battery",
    "bess",
    "load forecast",
    "reliability",
    "mw",
    "gw",
)

ERCOT_KEYWORDS: tuple[str, ...] = (
    "data center",
    "large load",
    "flexible load",
    "interconnection",
    "queue",
    "battery",
    "bess",
    "storage",
    "transmission",
    "substation",
    "peak demand",
    "reserve",
    "mw",
    "gw",
)


def _matches_any(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(kw in lowered for kw in keywords)


class FercScout(BaseScout):
    """FERC recent orders & dockets via FERC RSS with official Federal Register FERC API fallback."""

    source_name = "ferc_rss"
    region: SignalRegion = "US"
    is_free_api = True
    feed_urls: tuple[str, ...] = (
        "https://www.ferc.gov/news-events/news/rss",
        "https://www.ferc.gov/rss.xml",
    )
    federal_register_api_url = (
        "https://www.federalregister.gov/api/v1/documents.json"
        "?conditions[agencies][]=federal-energy-regulatory-commission&per_page=25"
    )

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        last_exc: Exception | None = None
        feed_text: str | None = None

        for url in self.feed_urls:
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                if "<rss" in resp.text.lower() or "<feed" in resp.text.lower():
                    feed_text = resp.text
                    break
            except Exception as exc:
                last_exc = exc

        if feed_text is not None:
            parsed = feedparser.parse(feed_text)
            signals: list[ScoutSignal] = []

            for entry in parsed.entries:
                title = strip_html(entry.get("title") or "")
                link = (entry.get("link") or "").strip()
                summary = strip_html(entry.get("summary") or entry.get("description") or "")
                if not title or not link:
                    continue

                combined = f"{title}\n\n{summary}".strip()
                if not _matches_any(combined, FERC_KEYWORDS):
                    continue

                signals.append(
                    ScoutSignal(
                        source_name=self.source_name,
                        region=self.region,
                        original_language="en",
                        raw_url=link,
                        title=title,
                        raw_text=combined,
                        scraped_at=parse_rfc_or_iso_date(
                            entry.get("published") or entry.get("updated")
                        ),
                    )
                )
            return signals

        # Fallback: official US Federal Register JSON API for FERC filings/orders
        try:
            fr_resp = await client.get(self.federal_register_api_url)
            fr_resp.raise_for_status()
            docs = fr_resp.json().get("results", [])
        except Exception as fr_exc:
            raise last_exc or fr_exc from fr_exc

        signals = []
        for doc in docs:
            title = strip_html(doc.get("title") or "")
            link = (doc.get("html_url") or "").strip()
            abstract = strip_html(doc.get("abstract") or doc.get("excerpts") or "")
            docket = ", ".join(doc.get("docket_ids") or [])
            if not title or not link:
                continue

            combined = f"{title}\nDocket: {docket or 'N/A'}\n\n{abstract}".strip()
            if not _matches_any(combined, FERC_KEYWORDS):
                continue

            signals.append(
                ScoutSignal(
                    source_name=self.source_name,
                    region=self.region,
                    original_language="en",
                    raw_url=link,
                    title=f"[FERC] {title}",
                    raw_text=combined,
                    scraped_at=parse_rfc_or_iso_date(doc.get("publication_date")),
                )
            )

        return signals


_SEC_METRIC_RE = re.compile(
    r"(?:\$\s*\d+(?:[.,]\d+)?\s*(?:billion|million|bn|mn|B|M)?"
    r"|\b\d+(?:[.,]\d+)?\s*(?:GW|MW|GWh|MWh|megawatt|gigawatt)\b)",
    re.IGNORECASE,
)


def _extract_high_signal_sec_excerpts(html_text: str, max_chars: int = 3200) -> str:
    """Pull the highest-signal MW/GW/$B power & data-center paragraphs from an SEC 10-Q/8-K body."""
    soup = BeautifulSoup(html_text, "html.parser")
    for noisy in soup.select("script, style, ix\\:hidden"):
        noisy.decompose()
    blocks: list[str] = []
    for tag in soup.select("p, div, li, tr"):
        if tag.find(["p", "table"]):
            continue
        txt = re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip()
        if 45 <= len(txt) <= 900:
            blocks.append(txt)

    if not blocks:
        return strip_html(html_text)[:max_chars]

    scored: list[tuple[int, str]] = []
    seen: set[str] = set()
    for blk in blocks:
        key = blk[:90].lower()
        if key in seen:
            continue
        seen.add(key)
        lowered = blk.lower()
        kw_hits = sum(1 for kw in SEC_POWER_KEYWORDS if kw in lowered)
        metric_hits = len(_SEC_METRIC_RE.findall(blk))
        if kw_hits == 0 and metric_hits == 0:
            continue
        score = kw_hits * 3 + metric_hits * 5
        if any(k in lowered for k in ("data center", "hyperscale", "capital expenditure", "capex", "backlog", "megawatt", "gigawatt")):
            score += 6
        scored.append((score, blk))

    if not scored:
        return strip_html(html_text)[:max_chars]

    scored.sort(key=lambda pair: pair[0], reverse=True)
    selected: list[str] = []
    total = 0
    for _, blk in scored[:8]:
        if total + len(blk) + 2 > max_chars:
            break
        selected.append(blk)
        total += len(blk) + 2
    return "\n\n".join(selected)


class EiaTodayInEnergyScout(BaseScout):
    """Official U.S. Energy Information Administration (EIA) power, BESS & capacity additions scout."""

    source_name = "us_eia_power"
    region: SignalRegion = "US"
    is_free_api = True
    rss_url = "https://www.eia.gov/rss/todayinenergy.xml"
    power_keywords: tuple[str, ...] = (
        "electricity",
        "electric",
        "power",
        "grid",
        "battery",
        "storage",
        "bess",
        "generation",
        "capacity",
        "megawatt",
        "gigawatt",
        "mw",
        "gw",
        "nuclear",
        "natural gas",
        "solar",
        "wind",
        "transmission",
        "data center",
        "ercot",
        "pjm",
        "caiso",
        "miso",
    )
    exclude_keywords: tuple[str, ...] = (
        "refiner",
        "gasoline",
        "diesel",
        "crude oil",
        "jet fuel",
        "propane",
        "motor fuel",
    )

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        resp = await client.get(self.rss_url, timeout=20.0)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)

        matched: list[tuple[str, str, str, str | None]] = []
        seen_urls: set[str] = set()
        for entry in parsed.entries:
            title = strip_html(entry.get("title", ""))
            summary = strip_html(entry.get("summary", "") or entry.get("description", ""))
            link = str(entry.get("link", "")).strip()
            if not title or not link or link in seen_urls:
                continue
            combined = f"{title} {summary}".lower()
            if any(ex in combined for ex in self.exclude_keywords):
                continue
            if not any(kw in combined for kw in self.power_keywords):
                continue
            seen_urls.add(link)
            matched.append((title, summary, link, entry.get("published") or entry.get("updated")))

        top = matched[:6]
        excerpts = list(
            await asyncio.gather(*[fetch_article_excerpt(link, client) for _, _, link, _ in top])
        )
        signals: list[ScoutSignal] = []
        for (title, summary, link, pub_raw), excerpt in zip(top, excerpts, strict=False):
            body = f"{title}\n\n{excerpt or summary}".strip()
            signals.append(
                ScoutSignal(
                    source_name=self.source_name,
                    region=self.region,
                    original_language="en",
                    raw_url=link,
                    title=title,
                    raw_text=body[:3500],
                    scraped_at=parse_rfc_or_iso_date(pub_raw),
                )
            )
        return signals


class SecEdgarScout(BaseScout):
    """SEC EDGAR Submissions JSON watcher for recent 8-K/10-Q filings from key utilities & OEMs."""

    source_name = "sec_edgar_filings"
    region: SignalRegion = "US"
    is_free_api = True
    target_forms: tuple[str, ...] = ("8-K", "10-Q")
    max_filings_per_company: int = 3

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        headers = {
            "User-Agent": self.settings.sec_user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json, text/html, application/xml;q=0.9, */*;q=0.8",
        }
        # SEC requests <= 10 req/s; limit concurrency politely.
        sem = asyncio.Semaphore(3)
        signals: list[ScoutSignal] = []

        async def _fetch_company(company_name: str, cik: str) -> list[ScoutSignal]:
            async with sem:
                sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
                resp = await client.get(sub_url, headers=headers)
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()

                recent = data.get("filings", {}).get("recent", {})
                forms = recent.get("form", [])
                accession_numbers = recent.get("accessionNumber", [])
                filing_dates = recent.get("filingDate", [])
                primary_docs = recent.get("primaryDocument", [])
                descriptions = recent.get("primaryDocDescription", [])
                items_list = recent.get("items", [])

                company_signals: list[ScoutSignal] = []
                checked = 0
                cik_int = str(int(cik))

                for idx, form in enumerate(forms):
                    if form not in self.target_forms:
                        continue
                    if checked >= self.max_filings_per_company:
                        break
                    checked += 1

                    acc = str(accession_numbers[idx])
                    acc_nodash = acc.replace("-", "")
                    doc = str(primary_docs[idx]) if idx < len(primary_docs) else ""
                    fdate = str(filing_dates[idx]) if idx < len(filing_dates) else ""
                    desc = str(descriptions[idx]) if idx < len(descriptions) else form
                    items = items_list[idx] if idx < len(items_list) else []
                    items_str = ", ".join(items) if isinstance(items, list) else str(items or "")

                    doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"

                    excerpt = ""
                    try:
                        # Fetch up to 450 KB and extract the highest-signal MW/GW/$B paragraphs
                        doc_resp = await client.get(
                            doc_url,
                            headers={**headers, "Range": "bytes=0-460799"},
                        )
                        if doc_resp.status_code in (200, 206):
                            excerpt = _extract_high_signal_sec_excerpts(doc_resp.text, max_chars=3200)
                    except Exception as doc_exc:
                        logger.debug("SEC filing body fetch skipped for %s: %s", doc_url, doc_exc)

                    metadata_text = (
                        f"{company_name} Form {form} filed {fdate}. "
                        f"Items: {items_str or 'N/A'}. Description: {desc}."
                    )
                    combined = f"{metadata_text}\n\n{excerpt}".strip()

                    # Keep filings that mention power/data-center terms OR any 10-Q/8-K earnings/material event
                    if not (_matches_any(combined, SEC_POWER_KEYWORDS) or form == "10-Q"):
                        continue

                    company_signals.append(
                        ScoutSignal(
                            source_name=self.source_name,
                            region=self.region,
                            original_language="en",
                            raw_url=doc_url,
                            title=f"{company_name} ({form}, {fdate}): {desc or 'SEC Filing'}",
                            raw_text=combined[:4000],
                            scraped_at=parse_rfc_or_iso_date(fdate),
                        )
                    )

                return company_signals

        batches = await asyncio.gather(
            *[_fetch_company(name, cik) for name, cik in SEC_WATCHLIST.items()],
            return_exceptions=True,
        )
        for batch in batches:
            if isinstance(batch, Exception):
                logger.warning("SEC EDGAR company fetch failed: %s", batch)
                continue
            signals.extend(batch)

        if not signals and all(isinstance(b, Exception) for b in batches):
            raise RuntimeError("All SEC EDGAR company submission fetches failed.")

        return signals


class PjmFirecrawlScout(BaseScout):
    """Firecrawl-based scout for PJM Interconnection news & queue updates (with RSS fallback)."""

    source_name = "pjm_firecrawl"
    region: SignalRegion = "US"
    is_free_api = True
    news_url = "https://insidelines.pjm.com/"
    rss_url = "https://insidelines.pjm.com/feed/"
    queue_url = "https://www.pjm.com/planning/service-requests/serial-service-request-status"

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        signals: list[ScoutSignal] = []

        # 1. If Firecrawl key is present, scrape PJM queue & Inside Lines via Firecrawl
        if self.settings.firecrawl_api_key.get_secret_value():
            for page_url in (self.news_url, self.queue_url):
                try:
                    scraped = await firecrawl_scrape_page(page_url, client, self.settings)
                    markdown = scraped.get("markdown", "")
                    for title, href in extract_markdown_links(markdown, page_url):
                        if not _matches_any(title, PJM_KEYWORDS):
                            continue
                        signals.append(
                            ScoutSignal(
                                source_name=self.source_name,
                                region=self.region,
                                original_language="en",
                                raw_url=href,
                                title=title,
                                raw_text=f"PJM update ({page_url}): {title}",
                            )
                        )
                except Exception as exc:
                    logger.warning("Firecrawl scrape failed for %s: %s", page_url, exc)

        # 2. Always enrich (or fallback when Firecrawl key unset) with PJM Inside Lines RSS
        try:
            resp = await client.get(self.rss_url)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.text)
            seen_urls = {s.raw_url for s in signals}
            for entry in parsed.entries:
                title = strip_html(entry.get("title") or "")
                link = (entry.get("link") or "").strip()
                summary = strip_html(entry.get("summary") or "")
                if not title or not link or link in seen_urls:
                    continue
                combined = f"{title}\n\n{summary}".strip()
                if not _matches_any(combined, PJM_KEYWORDS):
                    continue
                seen_urls.add(link)
                signals.append(
                    ScoutSignal(
                        source_name=self.source_name,
                        region=self.region,
                        original_language="en",
                        raw_url=link,
                        title=title,
                        raw_text=combined,
                        scraped_at=parse_rfc_or_iso_date(entry.get("published")),
                    )
                )
        except Exception as exc:
            if not signals:
                raise exc
            logger.warning("PJM RSS fallback failed after Firecrawl succeeded: %s", exc)

        return signals


class ErcotFirecrawlScout(BaseScout):
    """Firecrawl-based scout for ERCOT news releases and grid condition/queue updates."""

    source_name = "ercot_firecrawl"
    region: SignalRegion = "US"
    is_free_api = False
    target_urls: tuple[str, ...] = (
        "https://www.ercot.com/news/release",
        "https://www.ercot.com/gridinfo/resource",
    )

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        signals: list[ScoutSignal] = []
        seen_urls: set[str] = set()
        errors: list[Exception] = []

        for page_url in self.target_urls:
            try:
                scraped = await firecrawl_scrape_page(page_url, client, self.settings)
                if scraped.get("via") == "firecrawl":
                    candidates = extract_markdown_links(scraped.get("markdown", ""), page_url)
                else:
                    soup = BeautifulSoup(scraped.get("html", ""), "html.parser")
                    candidates = []
                    for a in soup.find_all("a", href=True):
                        txt = strip_html(a.get_text(" ", strip=True))
                        href = urljoin(page_url, str(a["href"]))
                        if len(txt) >= 15:
                            candidates.append((txt, href))

                matched: list[tuple[str, str]] = []
                for title, href in candidates:
                    if href in seen_urls or not _matches_any(title, ERCOT_KEYWORDS):
                        continue
                    seen_urls.add(href)
                    matched.append((title, href))

                budget = max(0, 5 - len(signals))
                excerpts: list[str] = []
                if budget > 0 and matched:
                    excerpts = list(
                        await asyncio.gather(
                            *[fetch_article_excerpt(href, client) for _, href in matched[:budget]]
                        )
                    )
                for idx, (title, href) in enumerate(matched):
                    excerpt = excerpts[idx] if idx < len(excerpts) else ""
                    body = f"{title}\n\n{excerpt}".strip() if excerpt else f"ERCOT update ({page_url}): {title}"
                    signals.append(
                        ScoutSignal(
                            source_name=self.source_name,
                            region=self.region,
                            original_language="en",
                            raw_url=href,
                            title=title,
                            raw_text=body,
                        )
                    )
            except Exception as exc:
                errors.append(exc)
                logger.warning("ERCOT scrape failed for %s: %s", page_url, exc)

        if not signals and errors:
            raise errors[0]

        return signals


TRADE_POWER_KEYWORDS: tuple[str, ...] = (
    "data center",
    "data centre",
    "hyperscal",
    "megawatt",
    "gigawatt",
    " mw",
    " gw",
    "mwh",
    "gwh",
    "bess",
    "battery storage",
    "energy storage",
    "interconnection",
    "grid queue",
    "substation",
    "transformer",
    "transmission",
    "pjm",
    "ercot",
    "ferc",
    "miso",
    "caiso",
    "spp",
    "iso-ne",
    "nyiso",
    "capacity auction",
    "capacity market",
    "utility capex",
    "grid upgrade",
    "gas turbine",
    "nuclear",
    "smr",
    "hvdc",
    "curtailment",
    "tariff",
    "large load",
)

EU_LOCATION_HINTS: tuple[str, ...] = (
    " uk ",
    "u.k.",
    "britain",
    "british",
    "london",
    "england",
    "scotland",
    "scottish",
    "wales",
    "ireland",
    "irish",
    "dublin",
    "germany",
    "german",
    "frankfurt",
    "berlin",
    "netherlands",
    "dutch",
    "amsterdam",
    "france",
    "french",
    "paris",
    "spain",
    "spanish",
    "madrid",
    "italy",
    "italian",
    "milan",
    "sweden",
    "swedish",
    "norway",
    "norwegian",
    "denmark",
    "danish",
    "finland",
    "finnish",
    "greece",
    "greek",
    "poland",
    "polish",
    "belgium",
    "belgian",
    "austria",
    "austrian",
    "czech",
    "romania",
    "portugal",
    "switzerland",
    "europe",
    "european",
    " eu ",
    "neso",
    "ofgem",
    "tennet",
    "eirgrid",
    "bnetza",
    "entso-e",
    " rte ",
)

US_LOCATION_HINTS: tuple[str, ...] = (
    "u.s.",
    " us ",
    "us$",
    "united states",
    "texas",
    "ercot",
    "pjm",
    "ferc",
    "caiso",
    "miso",
    "iso-ne",
    "nyiso",
    "virginia",
    "arizona",
    "california",
    "ohio",
    "pennsylvania",
    "indiana",
    "georgia",
    "new york",
    "new mexico",
    "nevada",
    "wyoming",
    "north carolina",
    "illinois",
    "michigan",
    "oregon",
    "utah",
    "oklahoma",
    "nextera",
    " doe ",
)


def detect_transatlantic_region(
    text: str,
    default_region: SignalRegion | None,
) -> SignalRegion | None:
    """Infer US vs EU region for transatlantic feeds; returns None if neither matches and no default."""
    lowered = f" {text.lower()} "
    has_eu = any(hint in lowered for hint in EU_LOCATION_HINTS)
    has_us = any(hint in lowered for hint in US_LOCATION_HINTS)
    if has_eu and not has_us:
        return "EU"
    if has_us and not has_eu:
        return "US"
    if has_eu and has_us:
        return default_region or "EU"
    return default_region


class _DailyTradeRssScout(BaseScout):
    """Shared free daily RSS scout with niche keyword filtering and concurrent excerpt fetch."""

    is_free_api = True
    rss_url: str = ""
    auto_detect_region: bool = False
    require_us_or_eu: bool = False
    max_articles: int = 5
    keywords: tuple[str, ...] = TRADE_POWER_KEYWORDS
    exclude_keywords: tuple[str, ...] = (
        "podcast",
        "webinar",
        "sponsored",
        "opinion:",
        "ev charger",
        "electric car",
        "heat pump",
        "rooftop solar",
    )

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        resp = await client.get(
            self.rss_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; MegawattBriefBot/1.0)"},
            follow_redirects=True,
            timeout=20.0,
        )
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)

        matched: list[tuple[str, str, str, Any, SignalRegion]] = []
        seen_urls: set[str] = set()
        for entry in parsed.entries:
            title = strip_html(entry.get("title") or "")
            link = (entry.get("link") or "").strip()
            summary = strip_html(entry.get("summary") or entry.get("description") or "")
            if not title or not link or link in seen_urls:
                continue
            combined = f"{title} {summary}".lower()
            if any(ex in combined for ex in self.exclude_keywords):
                continue
            if not any(kw in combined for kw in self.keywords):
                continue
            if self.require_us_or_eu:
                detected = detect_transatlantic_region(f"{title} {summary}", default_region=None)
                if detected is None:
                    continue
                sig_region = detected
            elif self.auto_detect_region:
                sig_region = detect_transatlantic_region(f"{title} {summary}", self.region) or self.region
            else:
                sig_region = self.region
            seen_urls.add(link)
            matched.append((title, summary, link, entry.get("published") or entry.get("updated"), sig_region))

        top = matched[: self.max_articles]
        excerpts = list(
            await asyncio.gather(*[fetch_article_excerpt(link, client) for _, _, link, _, _ in top])
        )
        signals: list[ScoutSignal] = []
        for (title, summary, link, pub_raw, sig_region), excerpt in zip(top, excerpts, strict=False):
            body = f"{title}\n\n{excerpt or summary}".strip()
            signals.append(
                ScoutSignal(
                    source_name=self.source_name,
                    region=sig_region,
                    original_language="en",
                    raw_url=link,
                    title=title,
                    raw_text=body[:3500],
                    scraped_at=parse_rfc_or_iso_date(pub_raw),
                )
            )
        return signals


class UtilityDiveScout(_DailyTradeRssScout):
    """Utility Dive daily RSS — US FERC, PJM, ERCOT, utility CapEx & data center tariffs."""

    source_name = "utility_dive_us"
    region: SignalRegion = "US"
    rss_url = "https://www.utilitydive.com/feeds/news/"


class DataCenterDynamicsScout(_DailyTradeRssScout):
    """Data Center Dynamics RSS — US & EU hyperscale MW campuses, power & substations."""

    source_name = "datacenter_dynamics"
    region: SignalRegion = "US"
    auto_detect_region = True
    require_us_or_eu = True
    rss_url = "https://www.datacenterdynamics.com/en/rss/"
    keywords = (
        "mw",
        "gw",
        "power",
        "grid",
        "substation",
        "battery",
        "bess",
        "nuclear",
        "gas",
        "turbine",
        "utility",
        "energy",
        "interconnection",
        "ercot",
        "pjm",
        "neso",
        "tennet",
        "eirgrid",
        "transformer",
        "billion",
        "million",
        "data center",
        "data centre",
    )


class CanaryMediaScout(_DailyTradeRssScout):
    """Canary Media daily RSS — US grid modernization, BESS, transmission & large load."""

    source_name = "canary_media_us"
    region: SignalRegion = "US"
    rss_url = "https://www.canarymedia.com/rss.rss"


US_SCOUTS: list[type[BaseScout]] = [
    EiaTodayInEnergyScout,
    UtilityDiveScout,
    DataCenterDynamicsScout,
    CanaryMediaScout,
    FercScout,
    SecEdgarScout,
    PjmFirecrawlScout,
    ErcotFirecrawlScout,
]
