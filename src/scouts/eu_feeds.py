"""EU primary-source scouts: EU TED API v3 + ENTSO-E, EirGrid, BNetzA/TenneT, NESO (UK), RTE (France)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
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
from src.scouts.us_feeds import _DailyTradeRssScout

logger = logging.getLogger(__name__)

EU_GRID_KEYWORDS: tuple[str, ...] = (
    # English
    "data centre",
    "data center",
    "substation",
    "transformer",
    "interconnector",
    "interconnection",
    "connection",
    "queue",
    "battery",
    "bess",
    "energy storage",
    "storage",
    "flexibility",
    "congestion",
    "transmission",
    "hvdc",
    "grid",
    "adequacy",
    "tyndp",
    "mw",
    "gw",
    # German (BNetzA / TenneT)
    "stromnetz",
    "netzausbau",
    "netzanschluss",
    "rechenzentrum",
    "rechenzentren",
    "batteriespeicher",
    "großspeicher",
    "umspannwerk",
    "transformator",
    "höchstspannung",
    "speicher",
    # French (RTE)
    "raccordement",
    "centre de données",
    "centres de données",
    "stockage",
    "batterie",
    "poste électrique",
    "transformateur",
    "réseau",
    "haute tension",
    "interconnexion",
)


def _matches_eu(text: str) -> bool:
    lowered = text.lower()
    return any(kw in lowered for kw in EU_GRID_KEYWORDS)


def _extract_localized_value(val: Any) -> tuple[str, str]:
    """Extract `(text, lang)` from EU TED multilingual field structures."""
    if isinstance(val, str):
        return val.strip(), "en"
    if isinstance(val, list) and val:
        return _extract_localized_value(val[0])
    if isinstance(val, dict):
        if "eng" in val:
            text, _ = _extract_localized_value(val["eng"])
            return text, "en"
        for lang_code, content in val.items():
            text, _ = _extract_localized_value(content)
            if text:
                return text, str(lang_code)[:2].lower()
    return "", "en"


class EuTedScout(BaseScout):
    """EU TED (Tenders Electronic Daily) API v3 query for HV substations, transformers, and BESS tenders."""

    source_name = "eu_ted_tenders"
    region: SignalRegion = "EU"
    is_free_api = True
    api_url = "https://api.ted.europa.eu/v3/notices/search"

    # CPV codes:
    # 31170000 = Transformers | 31210000 = Switchgear / control | 31440000 = Batteries
    # 45232220 = Substation construction work | 45232221 = Transformer substation
    ted_query = "classification-cpv IN (31170000 31210000 31440000 45232220 45232221)"

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y%m%d")
        payload = {
            "query": f"{self.ted_query} AND publication-date >= {since}",
            "fields": [
                "publication-number",
                "notice-title",
                "buyer-name",
                "publication-date",
                "classification-cpv",
                "total-value",
                "total-value-cur",
                "estimated-value-proc",
                "estimated-value-cur-proc",
            ],
            "limit": 25,
            "page": 1,
            "scope": "ACTIVE",
        }
        resp = await client.post(
            self.api_url,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            json=payload,
            timeout=30.0,
        )
        resp.raise_for_status()
        data = resp.json()
        notices = data.get("notices") or data.get("results") or []

        signals: list[ScoutSignal] = []
        for notice in notices:
            pub_num = str(notice.get("publication-number") or "").strip()
            if not pub_num:
                continue

            title, lang = _extract_localized_value(notice.get("notice-title"))
            buyer, _ = _extract_localized_value(notice.get("buyer-name"))
            pub_date = str(notice.get("publication-date") or "")
            cpvs = notice.get("classification-cpv") or []
            cpv_str = ", ".join(str(c) for c in cpvs) if isinstance(cpvs, list) else str(cpvs)

            raw_val = notice.get("total-value") or notice.get("estimated-value-proc")
            raw_cur = notice.get("total-value-cur") or notice.get("estimated-value-cur-proc")
            cur_code = raw_cur[0] if isinstance(raw_cur, list) and raw_cur else (str(raw_cur) if raw_cur else "EUR")
            val_clause = ""
            if raw_val is not None:
                try:
                    num_val = float(raw_val[0] if isinstance(raw_val, list) else raw_val)
                    # Skip minor sub-€500k procurement orders when explicit value is disclosed
                    if cur_code.upper() in ("EUR", "GBP", "USD") and num_val < 500_000:
                        continue
                    if num_val >= 1_000_000_000:
                        val_clause = f" | Estimated Value: {num_val / 1_000_000_000:.2f} billion {cur_code}"
                    elif num_val >= 1_000_000:
                        val_clause = f" | Estimated Value: {num_val / 1_000_000:.1f} million {cur_code}"
                    else:
                        val_clause = f" | Estimated Value: {num_val:,.0f} {cur_code}"
                except (TypeError, ValueError):
                    pass

            if not title:
                title = f"EU TED Grid/BESS Tender {pub_num}"

            notice_url = f"https://ted.europa.eu/en/notice/-/detail/{pub_num}"
            raw_text = (
                f"EU TED Tender {pub_num} | Buyer: {buyer or 'Undisclosed'} | "
                f"Published: {pub_date or 'N/A'}{val_clause} | CPV: {cpv_str or 'N/A'}\n\n{title}"
            )

            signals.append(
                ScoutSignal(
                    source_name=self.source_name,
                    region=self.region,
                    original_language=lang or "en",
                    raw_url=notice_url,
                    title=f"[EU TED] {title}",
                    raw_text=raw_text,
                    scraped_at=parse_rfc_or_iso_date(pub_date),
                )
            )

        # Prioritize tenders with disclosed multi-million values first
        signals.sort(key=lambda s: 1 if "Estimated Value:" in s.raw_text else 0, reverse=True)
        return signals[:10]


class NesoTecQueueScout(BaseScout):
    """UK NESO live Transmission Entry Capacity (TEC) Register CKAN API scout for utility-scale BESS."""

    source_name = "neso_tec_queue"
    region: SignalRegion = "EU"
    original_language = "en"
    is_free_api = True
    ckan_search_url = "https://api.neso.energy/api/3/action/package_search"
    ckan_datastore_url = "https://api.neso.energy/api/3/action/datastore_search"
    portal_url = "https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register"

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        pkg_resp = await client.get(
            self.ckan_search_url,
            params={"q": "TEC Register", "rows": 1},
            timeout=20.0,
        )
        pkg_resp.raise_for_status()
        results = pkg_resp.json().get("result", {}).get("results", [])
        if not results:
            return []
        resources = results[0].get("resources", [])
        active_res = next((r for r in resources if r.get("datastore_active")), None)
        if not active_res:
            return []

        resource_id = active_res["id"]
        last_mod = str(active_res.get("last_modified") or "")
        ds_resp = await client.get(
            self.ckan_datastore_url,
            params={"resource_id": resource_id, "q": "Energy Storage", "limit": 100},
            timeout=20.0,
        )
        ds_resp.raise_for_status()
        records = ds_resp.json().get("result", {}).get("records", [])

        large_bess: list[tuple[float, dict[str, Any]]] = []
        seen_projects: set[str] = set()
        for rec in records:
            plant = str(rec.get("Plant Type") or "").lower()
            if "storage" not in plant and "battery" not in plant:
                continue
            mw_raw = rec.get("Cumulative Total Capacity (MW)") or rec.get("MW Connected") or rec.get("MW Increase / Decrease")
            try:
                mw = float(mw_raw)
            except (TypeError, ValueError):
                continue
            if mw < 200.0:
                continue
            proj = str(rec.get("Project Name") or "").strip()
            if not proj or proj.lower() in seen_projects:
                continue
            seen_projects.add(proj.lower())
            large_bess.append((mw, rec))

        large_bess.sort(key=lambda pair: pair[0], reverse=True)
        signals: list[ScoutSignal] = []
        for mw, rec in large_bess[:2]:
            proj = str(rec.get("Project Name") or "GB Storage Project").strip()
            customer = str(rec.get("Customer Name") or "Developer undisclosed").strip()
            site = str(rec.get("Connection Site") or "GB Transmission").strip()
            status = str(rec.get("Project Status") or "Active").strip()
            eff = str(rec.get("MW Effective From") or "").strip()
            host_to = str(rec.get("HOST TO") or "NESO").strip()
            plant_type = str(rec.get("Plant Type") or "Energy Storage System").strip()
            proj_id = str(rec.get("Project Number") or rec.get("Project ID") or rec.get("_id") or "").strip()
            slug = proj_id or proj.lower().replace(" ", "-")[:40]
            url = f"{self.portal_url}#{slug}"
            title = f"NESO TEC Queue: {proj} ({mw:,.0f} MW {plant_type} at {site})"
            raw_text = (
                f"UK NESO Transmission Entry Capacity (TEC) Register update ({last_mod[:10] or 'live'}): "
                f"{customer} holds {mw:,.0f} MW of {plant_type} capacity for {proj} "
                f"connecting at {site} (Host TO: {host_to}, Status: {status}"
                + (f", Effective: {eff}" if eff else "")
                + ")."
            )
            signals.append(
                ScoutSignal(
                    source_name=self.source_name,
                    region=self.region,
                    original_language="en",
                    raw_url=url,
                    title=title,
                    raw_text=raw_text,
                    scraped_at=parse_rfc_or_iso_date(last_mod),
                )
            )
        return signals


class _FirecrawlTsoBaseScout(BaseScout):
    """Shared Firecrawl / HTML / RSS scraper base for European TSO newsrooms."""

    region: SignalRegion = "EU"
    page_urls: tuple[str, ...] = ()
    rss_urls: tuple[str, ...] = ()

    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        signals: list[ScoutSignal] = []
        seen_urls: set[str] = set()
        errors: list[Exception] = []
        any_source_ok = False

        # 1. Try RSS feeds first when available (fast, structured, zero-key)
        for rss_url in self.rss_urls:
            try:
                resp = await client.get(rss_url)
                resp.raise_for_status()
                any_source_ok = True
                parsed = feedparser.parse(resp.text)
                for entry in parsed.entries:
                    title = strip_html(entry.get("title") or "")
                    link = (entry.get("link") or "").strip()
                    summary = strip_html(entry.get("summary") or entry.get("description") or "")
                    if not title or not link or link in seen_urls:
                        continue
                    combined = f"{title}\n\n{summary}".strip()
                    if not _matches_eu(combined):
                        continue
                    seen_urls.add(link)
                    signals.append(
                        ScoutSignal(
                            source_name=self.source_name,
                            region=self.region,
                            original_language=self.original_language,
                            raw_url=link,
                            title=title,
                            raw_text=combined,
                            scraped_at=parse_rfc_or_iso_date(
                                entry.get("published") or entry.get("updated")
                            ),
                        )
                    )
            except Exception as exc:
                errors.append(exc)
                logger.warning("%s RSS fetch failed (%s): %s", self.source_name, rss_url, exc)

        # 2. Scrape HTML/JS pages via Firecrawl (or httpx fallback)
        for page_url in self.page_urls:
            try:
                scraped = await firecrawl_scrape_page(page_url, client, self.settings)
                any_source_ok = True
                if scraped.get("via") == "firecrawl":
                    candidates = extract_markdown_links(scraped.get("markdown", ""), page_url)
                else:
                    soup = BeautifulSoup(scraped.get("html", ""), "html.parser")
                    candidates = []
                    for tag in soup.select("article a[href], .news a[href], main a[href]"):
                        txt = strip_html(tag.get_text(" ", strip=True))
                        href = urljoin(page_url, str(tag["href"]))
                        if len(txt) >= 24:
                            candidates.append((txt, href))

                matched: list[tuple[str, str]] = []
                for title, href in candidates:
                    if href in seen_urls or not _matches_eu(title):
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
                    body = f"{title}\n\n{excerpt}".strip() if excerpt else f"{self.source_name} update ({page_url}): {title}"
                    signals.append(
                        ScoutSignal(
                            source_name=self.source_name,
                            region=self.region,
                            original_language=self.original_language,
                            raw_url=href,
                            title=title,
                            raw_text=body,
                        )
                    )
            except Exception as exc:
                errors.append(exc)
                logger.warning("%s page scrape failed (%s): %s", self.source_name, page_url, exc)

        if not signals and not any_source_ok and errors:
            raise errors[0]

        return signals


class EntsoeScout(_FirecrawlTsoBaseScout):
    """ENTSO-E pan-European TSO newsroom & grid adequacy scout."""

    source_name = "entsoe_tso"
    original_language = "en"
    is_free_api = True
    page_urls = ("https://www.entsoe.eu/news/",)


class EirGridScout(_FirecrawlTsoBaseScout):
    """EirGrid (Ireland) — Dublin data center load & transmission constraint scout."""

    source_name = "eirgrid_ireland"
    original_language = "en"
    is_free_api = False
    page_urls = ("https://www.eirgrid.ie/news",)


class BnetzaTennetScout(_FirecrawlTsoBaseScout):
    """Bundesnetzagentur (BNetzA) & TenneT Germany — grid expansion, BESS & data center scout."""

    source_name = "bnetza_tennet_de"
    original_language = "de"
    is_free_api = True
    rss_urls = (
        "https://www.bundesnetzagentur.de/SiteGlobals/Functions/RSSFeed/DE/RSSNewsfeed/RSSNewsfeed_Pressemitteilungen.xml",
    )
    page_urls = ("https://www.tennet.eu/news",)


class NesoUkScout(_FirecrawlTsoBaseScout):
    """NESO (UK National Energy System Operator) — connections queue reform & BESS scout."""

    source_name = "neso_uk"
    original_language = "en"
    is_free_api = False
    page_urls = ("https://www.neso.energy/news",)


class RteFranceScout(_FirecrawlTsoBaseScout):
    """RTE (France) — French HV grid connections, nuclear/BESS & data center scout."""

    source_name = "rte_france"
    original_language = "fr"
    is_free_api = False
    page_urls = ("https://www.rte-france.com/actualites",)


class EnergyStorageNewsScout(_DailyTradeRssScout):
    """Energy-Storage.news daily RSS — US, UK & EU utility-scale BESS deals & MW/MWh financings."""

    source_name = "energy_storage_news"
    region: SignalRegion = "EU"
    auto_detect_region = True
    require_us_or_eu = True
    max_articles = 6
    rss_url = "https://www.energy-storage.news/feed/"


EU_SCOUTS: list[type[BaseScout]] = [
    EnergyStorageNewsScout,
    NesoTecQueueScout,
    EuTedScout,
    EntsoeScout,
    EirGridScout,
    BnetzaTennetScout,
    NesoUkScout,
    RteFranceScout,
]
