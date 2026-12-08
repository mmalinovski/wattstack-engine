"""Beehiiv v2 publisher: chart upload/attachment, sponsor footer slot, and scheduled draft creation."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from markdown_it import MarkdownIt

from src.config import Settings, get_settings
from src.db import get_supabase_client

logger = logging.getLogger(__name__)

BEEHIIV_API_BASE = "https://api.beehiiv.com/v2"
_MD_TO_HTML = MarkdownIt("commonmark", {"html": False, "breaks": True, "typographer": True})


def upload_chart_to_storage(
    chart_path: str | Path,
    *,
    settings: Settings | None = None,
    db_client: Any | None = None,
) -> str | None:
    """Upload rendered 1200x675 PNG to Supabase Storage and return its public URL."""
    cfg = settings or get_settings()
    path = Path(chart_path)
    if not path.exists():
        logger.warning("Chart file does not exist for upload: %s", path)
        return None
    if db_client is None and not cfg.has_supabase:
        return None

    try:
        sb = db_client or get_supabase_client(cfg)
        storage_key = f"issues/{path.name}"
        png_bytes = path.read_bytes()
        bucket = sb.storage.from_(cfg.supabase_chart_bucket)
        bucket.upload(
            path=storage_key,
            file=png_bytes,
            file_options={"content-type": "image/png", "upsert": "true"},
        )
        public_url = bucket.get_public_url(storage_key)
        return str(public_url)
    except Exception as exc:
        logger.warning("Chart storage upload skipped/failed for %s: %s", path, exc)
        return None


def attach_chart_url_in_markdown(markdown_body: str, chart_url: str | None) -> str:
    """Replace local PNG image paths in Markdown with the hosted chart URL."""
    if not chart_url:
        return markdown_body
    updated = re.sub(
        r"!\[([^\]]*)\]\((?!https?://)[^)]+\.png\)",
        rf"![\1]({chart_url})",
        markdown_body,
    )
    if chart_url not in updated:
        updated = f"![Megawatt Brief Data Chart]({chart_url})\n\n{updated}"
    return updated


def append_sponsor_footer(
    markdown_body: str,
    *,
    sponsor_url: str | None = None,
    cta_text: str | None = None,
    settings: Settings | None = None,
) -> str:
    """Append a clean, institutional self-serve sponsor slot footer."""
    cfg = settings or get_settings()
    url = (sponsor_url or cfg.sponsor_url).strip()
    cta = (cta_text or cfg.sponsor_footer_cta).strip()
    footer = (
        "\n\n---\n"
        "### Partner With Megawatt Brief\n"
        f"{cta} "
        f"[Book a self-serve sponsor slot →]({url})\n"
    )
    if url in markdown_body:
        return markdown_body
    return markdown_body.rstrip() + footer


async def create_beehiiv_scheduled_draft(
    *,
    subject_line: str,
    markdown_body: str,
    fact_check_passed: bool,
    chart_path: str | Path | None = None,
    chart_public_url: str | None = None,
    scheduled_at: datetime | None = None,
    subtitle: str = "",
    status: str = "draft",
    settings: Settings | None = None,
    db_client: Any | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Upload/attach the chart, add the self-serve sponsor footer, and create a Beehiiv post.

    Enforces Engineering Standard #3: refuses to push if `fact_check_passed` is False.
    """
    if not fact_check_passed:
        raise ValueError("Refusing Beehiiv publish: fact_check_passed must be True.")

    cfg = settings or get_settings()
    api_key = cfg.beehiiv_api_key.get_secret_value().strip()
    pub_id = cfg.beehiiv_publication_id.strip()
    if not api_key or not pub_id:
        raise RuntimeError(
            "Beehiiv credentials not configured. Set BEEHIIV_API_KEY and BEEHIIV_PUBLICATION_ID in .env."
        )

    hosted_chart_url = chart_public_url
    if not hosted_chart_url and chart_path:
        hosted_chart_url = upload_chart_to_storage(chart_path, settings=cfg, db_client=db_client)

    enriched_markdown = attach_chart_url_in_markdown(markdown_body, hosted_chart_url)
    enriched_markdown = append_sponsor_footer(enriched_markdown, settings=cfg)
    body_html = _MD_TO_HTML.render(enriched_markdown)

    payload: dict[str, Any] = {
        "title": subject_line,
        "subtitle": subtitle,
        "body_content": body_html,
        "status": status,
    }
    if hosted_chart_url:
        payload["thumbnail_url"] = hosted_chart_url
    # Beehiiv v2 only allows `scheduled_at` when status == "confirmed"
    if scheduled_at is not None and status == "confirmed":
        payload["scheduled_at"] = scheduled_at.isoformat()

    url = f"{BEEHIIV_API_BASE}/publications/{pub_id}/posts"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=25.0)
    try:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json().get("data", {})
    finally:
        if owns_client:
            await client.aclose()

    return {
        "beehiiv_post_id": data.get("id"),
        "web_url": data.get("web_url"),
        "status": data.get("status", status),
        "scheduled_at": scheduled_at.isoformat() if scheduled_at else None,
        "chart_url": hosted_chart_url,
    }
