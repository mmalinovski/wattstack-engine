"""Async BaseScout with Gemini embeddings, Firecrawl client, and fault-isolated Supabase logging."""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from src.config import Settings, get_settings
from src.db import (
    EMBEDDING_DIM,
    SignalRegion,
    insert_signal,
    log_scraper_run,
)

logger = logging.getLogger(__name__)


class ScoutSignal(BaseModel):
    """Normalized signal emitted by any scout before embedding & DB upsert."""

    source_name: str
    region: SignalRegion
    original_language: str = "en"
    raw_url: str
    title: str
    raw_text: str
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ScoutResult(BaseModel):
    """Execution telemetry for a single scout run."""

    source_name: str
    region: SignalRegion
    status: str = "success"
    items_fetched: int = 0
    items_inserted: int = 0
    items_skipped_dup: int = 0
    duration_ms: int = 0
    error_message: str | None = None
    sample_signals: list[ScoutSignal] = Field(default_factory=list)


def parse_rfc_or_iso_date(raw: str | None) -> datetime:
    """Parse RSS RFC-2822 or ISO-8601 dates, falling back to UTC now."""
    if not raw:
        return datetime.now(UTC)
    raw_str = raw.strip()
    try:
        dt = parsedate_to_datetime(raw_str)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(raw_str.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC)


def strip_html(text: str) -> str:
    """Convert raw HTML snippets to clean single-spaced plain text."""
    if "<" not in text:
        return re.sub(r"\s+", " ", text).strip()
    soup = BeautifulSoup(text, "html.parser")
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


class GeminiEmbedder:
    """Async wrapper over Google GenAI text-embedding model (768 dimensions)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: Any | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            if not self.settings.has_gemini:
                raise RuntimeError("GEMINI_API_KEY is not configured in `.env`.")
            from google import genai

            self._client = genai.Client(
                api_key=self.settings.gemini_api_key.get_secret_value(),
                http_options={"api_version": "v1beta"},
            )
        return self._client

    def _embed_sync(self, text: str) -> list[float]:
        from google.genai import types

        client = self._get_client()
        truncated = text[:8000]
        response = client.models.embed_content(
            model=self.settings.gemini_embedding_model,
            contents=truncated,
            config=types.EmbedContentConfig(
                output_dimensionality=self.settings.embedding_dimensions or EMBEDDING_DIM
            ),
        )
        embeddings = getattr(response, "embeddings", None) or []
        if not embeddings:
            raise ValueError("Gemini embed_content returned no embeddings.")
        return list(embeddings[0].values)

    def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
        from google.genai import types

        if not texts:
            return []
        client = self._get_client()
        truncated = [t[:8000] for t in texts]
        response = client.models.embed_content(
            model=self.settings.gemini_embedding_model,
            contents=truncated,
            config=types.EmbedContentConfig(
                output_dimensionality=self.settings.embedding_dimensions or EMBEDDING_DIM
            ),
        )
        embeddings = getattr(response, "embeddings", None) or []
        if len(embeddings) != len(texts):
            raise ValueError(
                f"Gemini batch embed_content returned {len(embeddings)} embeddings for {len(texts)} inputs."
            )
        return [list(item.values) for item in embeddings]

    async def embed(self, text: str) -> list[float]:
        """Generate a 768-d embedding without blocking the asyncio event loop."""
        return await asyncio.to_thread(self._embed_sync, text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Batch-embed multiple texts in a single Gemini API request."""
        return await asyncio.to_thread(self._embed_batch_sync, texts)


async def firecrawl_scrape_page(
    url: str,
    client: httpx.AsyncClient,
    settings: Settings,
) -> dict[str, Any]:
    """Scrape a page using Firecrawl v1 API (`markdown` + `links`) when configured.

    Falls back to a direct async HTTP GET if `FIRECRAWL_API_KEY` is not set,
    returning `{"markdown": ..., "html": ..., "links": [...], "via": "firecrawl"|"httpx"}`.
    """
    api_key = settings.firecrawl_api_key.get_secret_value()
    if api_key:
        endpoint = f"{settings.firecrawl_base_url.rstrip('/')}/scrape"
        resp = await client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "url": url,
                "formats": ["markdown", "links"],
                "onlyMainContent": True,
            },
            timeout=45.0,
        )
        resp.raise_for_status()
        payload = resp.json().get("data", {})
        return {
            "markdown": payload.get("markdown", ""),
            "html": payload.get("html", ""),
            "links": payload.get("links", []),
            "metadata": payload.get("metadata", {}),
            "via": "firecrawl",
        }

    resp = await client.get(url, timeout=25.0)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    links = [
        urljoin(url, str(a["href"]))
        for a in soup.find_all("a", href=True)
    ]
    return {
        "markdown": soup.get_text("\n", strip=True),
        "html": resp.text,
        "links": links,
        "metadata": {},
        "via": "httpx",
    }


def extract_markdown_links(markdown: str, base_url: str) -> list[tuple[str, str]]:
    """Extract `(title, absolute_url)` tuples from Firecrawl markdown output."""
    matches = re.findall(r"\[([^\]]{12,240})\]\(([^)\s]+)\)", markdown)
    results: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_title, raw_href in matches:
        title = re.sub(r"\s+", " ", raw_title).strip()
        href = urljoin(base_url, raw_href.strip())
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        results.append((title, href))
    return results


async def fetch_article_excerpt(
    url: str,
    client: httpx.AsyncClient,
    *,
    max_chars: int = 2800,
) -> str:
    """Fetch a clean plain-text excerpt from a primary news/filing page so hard MW/CapEx figures are captured."""
    try:
        resp = await client.get(url, timeout=15.0)
        resp.raise_for_status()
        if "html" not in (resp.headers.get("content-type") or "").lower():
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        for noisy in soup.select("script, style, nav, footer, header, aside, form"):
            noisy.decompose()
        container = soup.select_one("article, main, .news-detail, .post-content") or soup.body
        if not container:
            return ""
        paragraphs = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            for p in container.select("p, li")
        ]
        meaningful = [p for p in paragraphs if len(p) >= 35]
        text = "\n".join(meaningful) if meaningful else re.sub(
            r"\s+", " ", container.get_text(" ", strip=True)
        )
        return text[:max_chars].strip()
    except Exception as exc:
        logger.debug("Article excerpt fetch skipped for %s: %s", url, exc)
        return ""


class BaseScout(ABC):
    """Base class for every async WattStack ingestion scout.

    Guarantees:
    - Fully async execution
    - Graceful error handling (never crashes `asyncio.gather` pipeline)
    - Logs execution status to `scraper_runs` (when not in `dry_run`)
    - Upserts unique URLs into `raw_signals` with Gemini 768-d embeddings
    """

    source_name: str = "base_scout"
    region: SignalRegion = "US"
    original_language: str = "en"
    is_free_api: bool = True
    timeout_seconds: float = 25.0

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def build_http_client(self) -> httpx.AsyncClient:
        verify: ssl.SSLContext | bool = True
        try:
            import truststore

            verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:
            verify = True

        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_seconds),
            verify=verify,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (compatible; WattStackEngine/0.1; +https://wattstack.io)"
                ),
                "Accept": "application/json, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
            },
            follow_redirects=True,
        )

    @abstractmethod
    async def fetch(self, client: httpx.AsyncClient) -> list[ScoutSignal]:
        """Fetch raw signals from the primary regulatory, filing, or grid source."""

    async def run(
        self,
        *,
        dry_run: bool = False,
        db_client: Any | None = None,
        embedder: GeminiEmbedder | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_items: int | None = None,
    ) -> ScoutResult:
        """Execute this scout end-to-end inside a strict fault-isolation boundary."""
        started = time.perf_counter()
        result = ScoutResult(source_name=self.source_name, region=self.region)

        owns_client = http_client is None
        client = http_client or self.build_http_client()
        emb = embedder or (GeminiEmbedder(self.settings) if self.settings.has_gemini else None)

        try:
            signals = await self.fetch(client)
            if max_items is not None:
                signals = signals[:max_items]

            result.items_fetched = len(signals)
            result.sample_signals = signals[:3]

            if not dry_run:
                embeddings_list: list[list[float] | None] = [None] * len(signals)
                if emb is not None and signals:
                    texts = [f"{sig.title}\n\n{sig.raw_text}" for sig in signals]
                    if hasattr(emb, "embed_batch"):
                        try:
                            embeddings_list = list(await emb.embed_batch(texts))
                        except Exception as batch_exc:
                            logger.warning(
                                "Batch embedding failed for %s (%s); falling back per-item.",
                                self.source_name,
                                batch_exc,
                            )
                            embeddings_list = [None] * len(signals)
                    if all(vec is None for vec in embeddings_list):
                        for idx, text in enumerate(texts):
                            try:
                                embeddings_list[idx] = await emb.embed(text)
                            except Exception as emb_exc:
                                logger.warning(
                                    "Embedding generation failed for %s (%s): %s",
                                    self.source_name,
                                    signals[idx].raw_url,
                                    emb_exc,
                                )

                for sig, embedding_vec in zip(signals, embeddings_list, strict=False):
                    inserted = await asyncio.to_thread(
                        insert_signal,
                        source_name=sig.source_name,
                        region=sig.region,
                        original_language=sig.original_language,
                        raw_url=sig.raw_url,
                        title=sig.title,
                        raw_text=sig.raw_text,
                        embedding=embedding_vec,
                        scraped_at=sig.scraped_at,
                        similarity_threshold=self.settings.vector_dedup_threshold,
                        client=db_client,
                        settings=self.settings,
                    )
                    if inserted is not None:
                        result.items_inserted += 1
                    else:
                        result.items_skipped_dup += 1

            result.status = "success"
        except Exception as exc:
            result.status = "failed"
            result.error_message = f"{type(exc).__name__}: {exc}"[:1000]
            logger.exception("Scout '%s' failed gracefully: %s", self.source_name, exc)
        finally:
            if owns_client:
                await client.aclose()
            result.duration_ms = int((time.perf_counter() - started) * 1000)

            if not dry_run:
                await asyncio.to_thread(
                    log_scraper_run,
                    source_name=self.source_name,
                    status="success" if result.status == "success" else "failed",
                    items_fetched=result.items_fetched,
                    error_message=result.error_message,
                    client=db_client,
                    settings=self.settings,
                )

        return result
