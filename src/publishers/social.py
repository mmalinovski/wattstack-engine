"""Social publisher: schedules LinkedIn & X chart posts for 8:00 AM EST via Typefully, Buffer, or webhook."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from src.config import Settings, get_settings

logger = logging.getLogger(__name__)

EASTERN_TZ = ZoneInfo("America/New_York")
# 3x/week WattStack newsletter publish days: Mon (0), Wed (2), Fri (4)
PUBLISH_WEEKDAYS: tuple[int, ...] = (0, 2, 4)


def next_publish_slot_est(
    *,
    now: datetime | None = None,
    hour_est: int = 8,
    weekdays: tuple[int, ...] = PUBLISH_WEEKDAYS,
) -> datetime:
    """Compute the next 8:00 AM EST/EDT slot on a WattStack publish day (returns UTC datetime)."""
    ref_utc = now or datetime.now(UTC)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=UTC)
    ref_est = ref_utc.astimezone(EASTERN_TZ)

    for offset in range(8):
        candidate_date = (ref_est + timedelta(days=offset)).date()
        if candidate_date.weekday() not in weekdays:
            continue
        candidate_est = datetime(
            candidate_date.year,
            candidate_date.month,
            candidate_date.day,
            hour_est,
            0,
            0,
            tzinfo=EASTERN_TZ,
        )
        if candidate_est > ref_est:
            return candidate_est.astimezone(UTC)

    # Fallback: next day at 8:00 AM EST
    tomorrow = (ref_est + timedelta(days=1)).date()
    return datetime(
        tomorrow.year, tomorrow.month, tomorrow.day, hour_est, 0, 0, tzinfo=EASTERN_TZ
    ).astimezone(UTC)


async def _schedule_via_typefully(
    *,
    linkedin_post: str,
    x_thread: list[str],
    chart_url: str | None,
    scheduled_at_utc: datetime,
    settings: Settings,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    api_key = settings.typefully_api_key.get_secret_value()
    if not api_key:
        raise RuntimeError("Set TYPEFULLY_API_KEY in .env when SOCIAL_PROVIDER=typefully.")

    x_content = "\n\n\n\n".join(x_thread)
    if chart_url:
        x_content = f"{x_content}\n\n{chart_url}"
    li_content = f"{linkedin_post}\n\n{chart_url}" if chart_url else linkedin_post

    headers = {
        "X-API-KEY": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    x_resp = await client.post(
        "https://api.typefully.com/v1/drafts/",
        headers=headers,
        json={
            "content": x_content,
            "threadify": False,
            "schedule-date": scheduled_at_utc.isoformat(),
        },
    )
    x_resp.raise_for_status()

    li_resp = await client.post(
        "https://api.typefully.com/v1/drafts/",
        headers=headers,
        json={
            "content": li_content,
            "schedule-date": scheduled_at_utc.isoformat(),
        },
    )
    li_resp.raise_for_status()

    return {
        "provider": "typefully",
        "scheduled_at": scheduled_at_utc.isoformat(),
        "x_draft_id": x_resp.json().get("id"),
        "linkedin_draft_id": li_resp.json().get("id"),
    }


async def _schedule_via_buffer(
    *,
    linkedin_post: str,
    x_thread: list[str],
    chart_url: str | None,
    scheduled_at_utc: datetime,
    settings: Settings,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    token = settings.buffer_access_token.get_secret_value()
    if not token:
        raise RuntimeError("Set BUFFER_ACCESS_TOKEN in .env when SOCIAL_PROVIDER=buffer.")

    results: dict[str, Any] = {
        "provider": "buffer",
        "scheduled_at": scheduled_at_utc.isoformat(),
        "updates": [],
    }
    targets = [
        (settings.buffer_linkedin_profile_id, linkedin_post),
        (settings.buffer_x_profile_id, x_thread[0] if x_thread else ""),
    ]
    for profile_id, text in targets:
        if not profile_id or not text:
            continue
        form_data: dict[str, Any] = {
            "access_token": token,
            "profile_ids[]": profile_id,
            "text": text,
            "scheduled_at": scheduled_at_utc.isoformat(),
        }
        if chart_url:
            form_data["media[photo]"] = chart_url
        resp = await client.post("https://api.bufferapp.com/1/updates/create.json", data=form_data)
        resp.raise_for_status()
        results["updates"].append(resp.json())

    return results


async def _schedule_via_webhook(
    *,
    linkedin_post: str,
    x_thread: list[str],
    chart_url: str | None,
    chart_path: str | None,
    scheduled_at_utc: datetime,
    settings: Settings,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    webhook_url = settings.social_webhook_url
    if not webhook_url:
        raise RuntimeError("Set SOCIAL_WEBHOOK_URL in .env when SOCIAL_PROVIDER=webhook.")

    payload = {
        "scheduled_at_utc": scheduled_at_utc.isoformat(),
        "scheduled_at_est": scheduled_at_utc.astimezone(EASTERN_TZ).isoformat(),
        "linkedin_post": linkedin_post,
        "x_thread": x_thread,
        "chart_url": chart_url,
        "chart_path": chart_path,
    }
    resp = await client.post(webhook_url, json=payload)
    resp.raise_for_status()
    return {
        "provider": "webhook",
        "scheduled_at": scheduled_at_utc.isoformat(),
        "status_code": resp.status_code,
    }


async def schedule_social_posts(
    *,
    linkedin_post: str,
    x_thread: list[str],
    fact_check_passed: bool,
    chart_url: str | None = None,
    chart_path: str | None = None,
    scheduled_at_utc: datetime | None = None,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Auto-schedule LinkedIn & X chart posts for 8:00 AM EST via configured social provider."""
    if not fact_check_passed:
        raise ValueError("Refusing social scheduling: fact_check_passed must be True.")

    cfg = settings or get_settings()
    slot = scheduled_at_utc or next_publish_slot_est(hour_est=cfg.social_schedule_hour_est)

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=25.0)
    try:
        if cfg.social_provider == "typefully":
            return await _schedule_via_typefully(
                linkedin_post=linkedin_post,
                x_thread=x_thread,
                chart_url=chart_url,
                scheduled_at_utc=slot,
                settings=cfg,
                client=client,
            )
        if cfg.social_provider == "buffer":
            return await _schedule_via_buffer(
                linkedin_post=linkedin_post,
                x_thread=x_thread,
                chart_url=chart_url,
                scheduled_at_utc=slot,
                settings=cfg,
                client=client,
            )
        return await _schedule_via_webhook(
            linkedin_post=linkedin_post,
            x_thread=x_thread,
            chart_url=chart_url,
            chart_path=chart_path,
            scheduled_at_utc=slot,
            settings=cfg,
            client=client,
        )
    finally:
        if owns_client:
            await client.aclose()
