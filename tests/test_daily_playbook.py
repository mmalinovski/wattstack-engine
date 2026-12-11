"""Tests for the Daily Megawatt Brief Growth Playbook (Telegram + Ops Desk)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.config import Settings
from src.dashboard.app import (
    create_dashboard_app,
    due_pipeline_mode,
    due_playbook_slot,
    format_friendly_date,
    format_timestamp_parts,
)
from src.publishers.playbook import (
    build_daily_playbook,
    format_playbook_telegram_html,
    send_daily_playbook_telegram,
    trigger_github_pipeline_workflow,
)


def _prague_dt(year: int, month: int, day: int, hour: int = 9) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=ZoneInfo("Europe/Prague"))


def test_every_weekday_includes_x_linkedin_and_reddit() -> None:
    """Every single day Mon–Sun must include X, LinkedIn, and Reddit steps."""
    # 2026-12-07 is Monday through 2026-12-13 Sunday
    for day in range(7, 14):
        pb = build_daily_playbook(now=_prague_dt(2026, 12, day), slot="morning")
        channels = {step.channel for step in pb.steps}
        assert "X" in channels, f"Missing X on {pb.weekday_name}"
        assert "LINKEDIN" in channels, f"Missing LinkedIn on {pb.weekday_name}"
        assert "REDDIT" in channels, f"Missing Reddit on {pb.weekday_name}"

        if pb.weekday_name in {"Monday", "Wednesday", "Friday"}:
            assert pb.is_publish_day is True
            assert "BEEHIIV" in channels
        else:
            assert pb.is_publish_day is False


def test_publish_slot_includes_live_issue_and_all_channels() -> None:
    issue = {
        "publish_date": "2026-12-09",
        "subject_line": "Paper Megawatts vs. 2038 Grid Reality",
        "qa_score": 9.5,
        "status": "draft",
    }
    pb = build_daily_playbook(
        now=_prague_dt(2026, 12, 9, hour=12),
        latest_issue=issue,
        slot="publish",
    )
    rendered = format_playbook_telegram_html(pb)

    assert "14:00 TRANSATLANTIC LAUNCH NUDGE" in rendered
    assert "Paper Megawatts vs. 2038 Grid Reality" in rendered
    assert "QA 9.5/10" in rendered
    assert "[BEEHIIV]" in rendered
    assert "[X]" in rendered
    assert "[LINKEDIN]" in rendered
    assert "[REDDIT]" in rendered
    assert len(rendered) <= 4000


@pytest.mark.asyncio
async def test_send_daily_playbook_telegram_strips_tokens_and_sends_html() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    cfg = Settings(
        _env_file=None,
        telegram_bot_token=SecretStr("123456:TEST_TOKEN\n"),
        telegram_chat_id=" 9268079679 \n",
    )
    pb = build_daily_playbook(now=_prague_dt(2026, 12, 10), slot="morning", settings=cfg)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await send_daily_playbook_telegram(pb, settings=cfg, http_client=client)

    assert res["telegram"] == "sent"
    assert captured["url"] == "https://api.telegram.org/bot123456:TEST_TOKEN/sendMessage"
    assert '"parse_mode":"HTML"' in str(captured["body"]).replace(" ", "")


@pytest.mark.asyncio
async def test_send_daily_playbook_handles_failure_gracefully() -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="telegram outage")

    cfg = Settings(
        _env_file=None,
        telegram_bot_token=SecretStr("123456:TEST_TOKEN"),
        telegram_chat_id="9268079679",
    )
    pb = build_daily_playbook(now=_prague_dt(2026, 12, 10), slot="morning", settings=cfg)

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as client:
        res = await send_daily_playbook_telegram(pb, settings=cfg, http_client=client)

    assert str(res["telegram"]).startswith("failed:")


def test_dashboard_renders_playbook_panel_and_send_action() -> None:
    cfg = Settings(
        _env_file=None,
        wattstack_env="development",
        dashboard_auth_enabled=False,
        dashboard_admin_emails="",
        supabase_url="",
        supabase_service_role_key=SecretStr(""),
        telegram_bot_token=SecretStr(""),
        telegram_chat_id="",
    )
    app = create_dashboard_app(settings=cfg)
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    assert "Today&#39;s Growth Playbook" in resp.text or "Today's Growth Playbook" in resp.text
    assert "Send to Telegram" in resp.text
    assert "playbook-checkbox" in resp.text

    post_resp = client.post("/actions/send-playbook")
    assert post_resp.status_code == 200
    assert "Telegram skipped" in post_resp.text

    trigger_resp = client.post("/actions/trigger-pipeline")
    assert trigger_resp.status_code == 200
    assert "GitHub trigger skipped" in trigger_resp.text

    issue_partial = client.get("/partials/issue?updated=1")
    assert issue_partial.status_code == 200
    assert "updated automatically" in issue_partial.text

    sse_resp = client.get("/events/stream?once=true")
    assert sse_resp.status_code == 200
    assert "text/event-stream" in sse_resp.headers["content-type"]
    assert "event: connected" in sse_resp.text
    assert "issue_key" in sse_resp.text


def test_friendly_cet_and_utc_timestamp_formatting() -> None:
    winter = format_timestamp_parts("2026-12-08T22:12:17.978382+00:00")
    assert winter["local"] == "08 Dec 2026, 23:12 CET"
    assert winter["utc"] == "22:12 UTC"

    cross_midnight = format_timestamp_parts("2026-12-08T23:30:00+00:00")
    assert cross_midnight["local"] == "09 Dec 2026, 00:30 CET"
    assert cross_midnight["utc"] == "08 Dec, 23:30 UTC"

    summer = format_timestamp_parts("2026-07-15T11:00:00Z")
    assert summer["local"] == "15 Jul 2026, 13:00 CEST"
    assert summer["utc"] == "11:00 UTC"

    assert format_friendly_date("2026-12-08") == "Tue, 08 Dec 2026"


def test_due_playbook_slot_schedule_rules() -> None:
    tz = ZoneInfo("Europe/Prague")
    # Every day at 09:00 CET -> morning
    assert due_playbook_slot(datetime(2026, 12, 10, 9, 0, tzinfo=tz)) == "morning"  # Thu
    assert due_playbook_slot(datetime(2026, 12, 13, 9, 0, tzinfo=tz)) == "morning"  # Sun
    assert due_playbook_slot(datetime(2026, 12, 10, 9, 1, tzinfo=tz)) is None

    # Mon/Wed/Fri at 14:00 CET -> publish; Tue/Thu -> None
    assert due_playbook_slot(datetime(2026, 12, 7, 14, 0, tzinfo=tz)) == "publish"  # Mon
    assert due_playbook_slot(datetime(2026, 12, 9, 14, 0, tzinfo=tz)) == "publish"  # Wed
    assert due_playbook_slot(datetime(2026, 12, 11, 14, 0, tzinfo=tz)) == "publish"  # Fri
    assert due_playbook_slot(datetime(2026, 12, 10, 14, 0, tzinfo=tz)) is None  # Thu
    assert due_playbook_slot(datetime(2026, 12, 8, 14, 0, tzinfo=tz)) is None  # Tue


def test_due_pipeline_mode_0815_cet() -> None:
    tz = ZoneInfo("Europe/Prague")
    # Mon/Wed/Fri 08:15 -> full
    assert due_pipeline_mode(datetime(2026, 12, 7, 8, 15, tzinfo=tz)) == "full"
    assert due_pipeline_mode(datetime(2026, 12, 9, 8, 15, tzinfo=tz)) == "full"
    assert due_pipeline_mode(datetime(2026, 12, 11, 8, 15, tzinfo=tz)) == "full"
    # Tue/Thu 08:15 -> scout
    assert due_pipeline_mode(datetime(2026, 12, 8, 8, 15, tzinfo=tz)) == "scout"
    assert due_pipeline_mode(datetime(2026, 12, 10, 8, 15, tzinfo=tz)) == "scout"
    # Sat/Sun or other minute -> None
    assert due_pipeline_mode(datetime(2026, 12, 12, 8, 15, tzinfo=tz)) is None
    assert due_pipeline_mode(datetime(2026, 12, 13, 8, 15, tzinfo=tz)) is None
    assert due_pipeline_mode(datetime(2026, 12, 11, 8, 16, tzinfo=tz)) is None


@pytest.mark.asyncio
async def test_trigger_github_pipeline_workflow_dispatches_and_handles_errors() -> None:
    captured: dict[str, object] = {}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(204)

    cfg = Settings(
        _env_file=None,
        github_workflow_token=SecretStr("github_pat_test_123\n"),
        github_repo="mmalinovski/wattstack-engine",
        github_pipeline_workflow="wattstack_pipeline.yml",
        github_workflow_ref="main",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        res = await trigger_github_pipeline_workflow(mode="full", settings=cfg, http_client=client)

    assert res["github"] == "dispatched"
    assert (
        captured["url"]
        == "https://api.github.com/repos/mmalinovski/wattstack-engine/actions/workflows/wattstack_pipeline.yml/dispatches"
    )
    assert captured["auth"] == "Bearer github_pat_test_123"
    assert '"mode":"full"' in str(captured["body"]).replace(" ", "")

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
        err = await trigger_github_pipeline_workflow(mode="scout", settings=cfg, http_client=client)
    assert str(err["github"]).startswith("failed:")


