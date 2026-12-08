"""Telegram / Slack Ops notifications & Exception-Only auto-publish gate."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from src.config import Settings, get_settings
from src.publishers.beehiiv import create_beehiiv_scheduled_draft
from src.publishers.social import next_publish_slot_est, schedule_social_posts

logger = logging.getLogger(__name__)


def _format_scraper_health_summary(scraper_runs: list[dict[str, Any]] | None) -> str:
    if not scraper_runs:
        return "No recent scraper telemetry"
    total = len(scraper_runs)
    failed = [r for r in scraper_runs if r.get("status") == "failed"]
    if not failed:
        return f"All {total} scouts healthy"
    failed_names = ", ".join(str(r.get("source_name", "unknown")) for r in failed[:4])
    return f"{total - len(failed)}/{total} healthy (failed: {failed_names})"


async def send_ops_notification(
    *,
    headline: str,
    summary_text: str,
    qa_score: float,
    fact_check_passed: bool,
    scraper_runs: list[dict[str, Any]] | None = None,
    chart_path: str | Path | None = None,
    chart_url: str | None = None,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send formatted Ops summary (+ chart image) to Telegram and/or Slack."""
    cfg = settings or get_settings()
    scraper_line = _format_scraper_health_summary(scraper_runs)
    message = (
        f"⚡ {headline}\n"
        f"• QA Score: {qa_score:.1f}/10 | Fact-Check: {'PASS' if fact_check_passed else 'FAIL'}\n"
        f"• Scraper Health: {scraper_line}\n\n"
        f"{summary_text[:700]}"
    )

    delivery: dict[str, Any] = {"telegram": "skipped", "slack": "skipped"}
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)

    try:
        # 1. Telegram notification (photo with caption when chart exists, else text)
        tg_token = cfg.telegram_bot_token.get_secret_value().strip()
        tg_chat = str(cfg.telegram_chat_id or "").strip()
        if tg_token and tg_chat:
            try:
                tg_base = f"https://api.telegram.org/bot{tg_token}"
                png_file = Path(chart_path) if chart_path else None
                if png_file and png_file.exists():
                    with png_file.open("rb") as fh:
                        resp = await client.post(
                            f"{tg_base}/sendPhoto",
                            data={"chat_id": tg_chat, "caption": message[:1024]},
                            files={"photo": (png_file.name, fh, "image/png")},
                        )
                else:
                    resp = await client.post(
                        f"{tg_base}/sendMessage",
                        json={"chat_id": tg_chat, "text": message[:4000]},
                    )
                resp.raise_for_status()
                delivery["telegram"] = "sent"
            except Exception as exc:
                logger.warning("Telegram notification failed (non-fatal): %s", exc)
                delivery["telegram"] = f"failed: {type(exc).__name__}"

        # 2. Slack Incoming Webhook notification (Block Kit)
        slack_url = cfg.slack_webhook_url.get_secret_value().strip()
        if slack_url:
            try:
                blocks: list[dict[str, Any]] = [
                    {
                        "type": "header",
                        "text": {"type": "plain_text", "text": headline[:150]},
                    },
                    {
                        "type": "section",
                        "fields": [
                            {"type": "mrkdwn", "text": f"*QA Score:*\n{qa_score:.1f}/10"},
                            {
                                "type": "mrkdwn",
                                "text": f"*Fact-Check:*\n{'PASS ✅' if fact_check_passed else 'FAIL ❌'}",
                            },
                            {"type": "mrkdwn", "text": f"*Scraper Health:*\n{scraper_line}"},
                        ],
                    },
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": summary_text[:2500]},
                    },
                ]
                if chart_url:
                    blocks.append(
                        {
                            "type": "image",
                            "image_url": chart_url,
                            "alt_text": "Megawatt Brief 1200x675 Chart",
                        }
                    )
                resp = await client.post(slack_url, json={"text": headline, "blocks": blocks})
                resp.raise_for_status()
                delivery["slack"] = "sent"
            except Exception as exc:
                logger.warning("Slack notification failed (non-fatal): %s", exc)
                delivery["slack"] = f"failed: {type(exc).__name__}"
    finally:
        if owns_client:
            await client.aclose()

    return delivery


async def dispatch_or_notify(
    *,
    subject_line: str,
    markdown_body: str,
    linkedin_post: str,
    x_thread: list[str],
    qa_score: float,
    fact_check_passed: bool,
    chart_path: str | Path | None = None,
    chart_url: str | None = None,
    scraper_runs: list[dict[str, Any]] | None = None,
    revision_notes: str = "",
    settings: Settings | None = None,
    db_client: Any | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Exception-Only distribution gate:

    - If AUTO_PUBLISH=true AND qa_score >= 9.0 AND fact_check_passed == True:
        Auto-schedule to Beehiiv + Social (8:00 AM EST) and send confirmation ping.
    - Otherwise:
        Pause and send manual approval alert to Telegram/Slack.
    """
    cfg = settings or get_settings()
    eligible_for_auto = bool(cfg.auto_publish and qa_score >= 9.0 and fact_check_passed)

    if eligible_for_auto:
        slot_utc = next_publish_slot_est(hour_est=cfg.social_schedule_hour_est)
        beehiiv_res = await create_beehiiv_scheduled_draft(
            subject_line=subject_line,
            markdown_body=markdown_body,
            fact_check_passed=fact_check_passed,
            chart_path=chart_path,
            chart_public_url=chart_url,
            scheduled_at=slot_utc,
            status="confirmed",
            settings=cfg,
            db_client=db_client,
            http_client=http_client,
        )
        social_res = await schedule_social_posts(
            linkedin_post=linkedin_post,
            x_thread=x_thread,
            fact_check_passed=fact_check_passed,
            chart_url=beehiiv_res.get("chart_url"),
            chart_path=str(chart_path) if chart_path else None,
            scheduled_at_utc=slot_utc,
            settings=cfg,
            http_client=http_client,
        )
        notify_res = await send_ops_notification(
            headline=f"AUTO-SCHEDULED: {subject_line}",
            summary_text=(
                f"Scheduled for 8:00 AM EST ({slot_utc.isoformat()}).\n"
                f"Beehiiv Post ID: {beehiiv_res.get('beehiiv_post_id')}\n"
                f"Social Provider: {social_res.get('provider')}"
            ),
            qa_score=qa_score,
            fact_check_passed=fact_check_passed,
            scraper_runs=scraper_runs,
            chart_path=chart_path,
            chart_url=beehiiv_res.get("chart_url"),
            settings=cfg,
            http_client=http_client,
        )
        return {
            "action": "auto_scheduled",
            "issue_status": "scheduled",
            "scheduled_at": slot_utc.isoformat(),
            "beehiiv": beehiiv_res,
            "social": social_res,
            "notifications": notify_res,
        }

    # Manual review required
    reasons: list[str] = []
    if not cfg.auto_publish:
        reasons.append("AUTO_PUBLISH=false")
    if not fact_check_passed:
        reasons.append("fact_check_passed=false")
    if qa_score < 9.0:
        reasons.append(f"qa_score={qa_score:.1f} < 9.0")

    preview_excerpt = markdown_body[:450]
    if revision_notes:
        preview_excerpt = f"Flags: {revision_notes[:300]}\n\n{preview_excerpt}"

    notify_res = await send_ops_notification(
        headline=f"APPROVAL REQUIRED: {subject_line}",
        summary_text=(
            f"Paused for manual review ({', '.join(reasons)}).\n\n"
            f"Draft preview:\n{preview_excerpt}"
        ),
        qa_score=qa_score,
        fact_check_passed=fact_check_passed,
        scraper_runs=scraper_runs,
        chart_path=chart_path,
        chart_url=chart_url,
        settings=cfg,
        http_client=http_client,
    )
    return {
        "action": "manual_approval_requested",
        "issue_status": "draft",
        "reasons": reasons,
        "notifications": notify_res,
    }
