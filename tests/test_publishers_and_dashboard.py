"""Unit tests for src/publishers/, src/dashboard/app.py, and scripts/run_pipeline.py."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from scripts.run_pipeline import build_parser, execute_pipeline
from src.config import Settings
from src.dashboard.app import create_dashboard_app
from src.publishers.beehiiv import append_sponsor_footer, create_beehiiv_scheduled_draft
from src.publishers.notify import dispatch_or_notify
from src.publishers.social import next_publish_slot_est, schedule_social_posts


@pytest.mark.asyncio
@respx.mock
async def test_beehiiv_attaches_chart_sponsor_footer_and_enforces_fact_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEEHIIV_API_KEY", "bh-secret")
    monkeypatch.setenv("BEEHIIV_PUBLICATION_ID", "pub_123")
    monkeypatch.setenv("SPONSOR_URL", "https://wattstack.io/sponsor")
    cfg = Settings(_env_file=None)

    with pytest.raises(ValueError, match="fact_check_passed"):
        await create_beehiiv_scheduled_draft(
            subject_line="Blocked Draft",
            markdown_body="Copy",
            fact_check_passed=False,
            settings=cfg,
        )

    captured_json: dict[str, Any] = {}

    def _capture(request: httpx.Request) -> httpx.Response:
        import json

        captured_json.update(json.loads(request.content.decode()))
        return httpx.Response(
            201,
            json={"data": {"id": "post_987", "web_url": "https://wattstack.beehiiv.com/p/test", "status": "draft"}},
        )

    respx.post("https://api.beehiiv.com/v2/publications/pub_123/posts").mock(side_effect=_capture)

    res = await create_beehiiv_scheduled_draft(
        subject_line="1,800 MW PJM Co-Location Tariff",
        markdown_body="Lead text\n\n![Chart](output/charts/demo.png)",
        fact_check_passed=True,
        chart_public_url="https://cdn.wattstack.io/charts/demo.png",
        scheduled_at=datetime(2026, 12, 7, 13, 0, tzinfo=UTC),
        settings=cfg,
    )

    assert res["beehiiv_post_id"] == "post_987"
    assert "https://cdn.wattstack.io/charts/demo.png" in captured_json["body_content"]
    assert "https://wattstack.io/sponsor" in captured_json["body_content"]
    assert captured_json["thumbnail_url"] == "https://cdn.wattstack.io/charts/demo.png"
    assert "scheduled_at" not in captured_json  # omitted when status == 'draft'
    assert append_sponsor_footer("Body", settings=cfg).count("https://wattstack.io/sponsor") == 1


@pytest.mark.asyncio
@respx.mock
async def test_social_schedules_8am_est_and_dispatches_typefully_and_webhook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sunday Dec 6, 2026 18:00 UTC -> next Mon/Wed/Fri 8:00 AM EST is Mon Dec 7, 2026 08:00 EST (13:00 UTC)
    slot = next_publish_slot_est(now=datetime(2026, 12, 6, 18, 0, tzinfo=UTC), hour_est=8)
    slot_est = slot.astimezone(ZoneInfo("America/New_York"))
    assert slot_est.weekday() == 0  # Monday
    assert slot_est.hour == 8
    assert slot_est.minute == 0

    monkeypatch.setenv("SOCIAL_PROVIDER", "typefully")
    monkeypatch.setenv("TYPEFULLY_API_KEY", "tf-secret")
    cfg = Settings(_env_file=None)

    respx.post("https://api.typefully.com/v1/drafts/").mock(
        return_value=httpx.Response(200, json={"id": "tf_draft_1"})
    )
    out = await schedule_social_posts(
        linkedin_post="PJM 1,800 MW filing.",
        x_thread=["1/ PJM 1,800 MW.", "2/ Source link."],
        fact_check_passed=True,
        chart_url="https://cdn.wattstack.io/chart.png",
        scheduled_at_utc=slot,
        settings=cfg,
    )
    assert out["provider"] == "typefully"
    assert out["x_draft_id"] == "tf_draft_1"
    assert out["linkedin_draft_id"] == "tf_draft_1"

    # Webhook provider
    monkeypatch.setenv("SOCIAL_PROVIDER", "webhook")
    monkeypatch.setenv("SOCIAL_WEBHOOK_URL", "https://hooks.example.com/social")
    cfg_wh = Settings(_env_file=None)
    respx.post("https://hooks.example.com/social").mock(return_value=httpx.Response(200, json={"ok": True}))
    wh_out = await schedule_social_posts(
        linkedin_post="PJM 1,800 MW filing.",
        x_thread=["1/ PJM 1,800 MW."],
        fact_check_passed=True,
        scheduled_at_utc=slot,
        settings=cfg_wh,
    )
    assert wh_out["provider"] == "webhook"
    assert wh_out["status_code"] == 200


@pytest.mark.asyncio
@respx.mock
async def test_exception_only_mode_auto_publishes_vs_pauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_PUBLISH", "true")
    monkeypatch.setenv("BEEHIIV_API_KEY", "bh-key")
    monkeypatch.setenv("BEEHIIV_PUBLICATION_ID", "pub_1")
    monkeypatch.setenv("SOCIAL_PROVIDER", "webhook")
    monkeypatch.setenv("SOCIAL_WEBHOOK_URL", "https://hooks.example.com/social")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/X")
    cfg_auto = Settings(_env_file=None)

    bh_route = respx.post("https://api.beehiiv.com/v2/publications/pub_1/posts").mock(
        return_value=httpx.Response(201, json={"data": {"id": "bh_auto_1", "status": "confirmed"}})
    )
    soc_route = respx.post("https://hooks.example.com/social").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    slack_route = respx.post("https://hooks.slack.com/services/T/B/X").mock(
        return_value=httpx.Response(200, text="ok")
    )

    # Case 1: AUTO_PUBLISH=true, qa_score=9.5, fact_check_passed=True -> auto_scheduled!
    auto_res = await dispatch_or_notify(
        subject_line="1,800 MW PJM Filing",
        markdown_body="Verified copy",
        linkedin_post="LinkedIn copy",
        x_thread=["1/ Tweet"],
        qa_score=9.5,
        fact_check_passed=True,
        scraper_runs=[{"source_name": "ferc_rss", "status": "success"}],
        settings=cfg_auto,
    )
    assert auto_res["action"] == "auto_scheduled"
    assert auto_res["issue_status"] == "scheduled"
    assert bh_route.called
    assert soc_route.called
    assert slack_route.called

    # Case 2: qa_score=8.4 (< 9.0) -> MUST pause & request manual approval
    bh_calls_before = bh_route.call_count
    paused_res = await dispatch_or_notify(
        subject_line="Low QA Draft",
        markdown_body="Needs polish",
        linkedin_post="LI",
        x_thread=["1/ Tweet"],
        qa_score=8.4,
        fact_check_passed=True,
        settings=cfg_auto,
    )
    assert paused_res["action"] == "manual_approval_requested"
    assert paused_res["issue_status"] == "draft"
    assert bh_route.call_count == bh_calls_before  # did not push to Beehiiv!


def test_ops_dashboard_renders_panels_and_approve_push(tmp_path: Path) -> None:
    png_file = tmp_path / "test-chart.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")

    cfg = Settings(_env_file=None, chart_output_dir=tmp_path)
    app = create_dashboard_app(settings=cfg)
    app.state.store._local_issues["issue-1"] = {
        "id": "issue-1",
        "publish_date": "2026-12-06",
        "subject_line": "1,800 MW PJM Co-Location Tariff",
        "markdown_body": "# Lead Signal\n1,800 MW approved.",
        "chart_path": str(png_file),
        "social_posts_json": {
            "subject_lines": ["Option 1", "Option 2", "Option 3"],
            "preview_text": "Plus: Northern Virginia 1,450 MW load & Frankfurt 380 kV substation.",
            "linkedin_post": "PJM cleared 1,800 MW co-location tariff.",
            "x_thread": ["1/ PJM 1,800 MW.", "2/ Primary filing link."],
        },
        "qa_score": 9.5,
        "status": "draft",
        "beehiiv_post_id": None,
    }
    app.state.store._local_runs.append(
        {
            "source_name": "sec_edgar_filings",
            "status": "success",
            "items_fetched": 7,
            "error_message": None,
            "ran_at": "2026-12-06T18:00:00+00:00",
        }
    )
    app.state.store._local_events.append(
        {
            "impact_score": 10,
            "category": "data_center_power",
            "english_summary": "FERC ordered PJM co-location tariff for 1,800 MW.",
            "metrics_json": {"mw": 1800, "location": "PJM (VA/PA)", "timeline": "2028"},
            "status": "pending",
        }
    )

    client = TestClient(app)
    assert client.get("/health").status_code == 200

    home = client.get("/")
    assert home.status_code == 200
    assert "Copy for Beehiiv" in home.text
    assert "Copy Preview Text" in home.text
    assert "Approve &amp; Push to Beehiiv" in home.text
    assert "Download / Open Chart PNG" in home.text
    assert "Copy LinkedIn Post" in home.text
    assert "Copy X Thread" in home.text
    assert "1,800 MW PJM Co-Location Tariff" in home.text
    assert "<h1>Lead Signal</h1>" in home.text
    assert "sec_edgar_filings" in home.text
    assert "10/10" in home.text

    chart_resp = client.get("/charts/test-chart.png")
    assert chart_resp.status_code == 200
    assert chart_resp.headers["content-type"] == "image/png"

    push_resp = client.post("/actions/issues/issue-1/approve-push")
    assert push_resp.status_code == 200
    assert "approved" in push_resp.text.lower()


@pytest.mark.asyncio
async def test_run_pipeline_cli_editorial_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = build_parser()
    parsed = parser.parse_args(["--mode=editorial", "--test", "--dry-run"])
    assert parsed.mode == "editorial"
    assert parsed.test is True
    assert parsed.dry_run is True

    monkeypatch.setattr(
        "src.agents.graph.chart_maker_node",
        lambda state, settings=None: {"chart_path": "output/charts/cli-test.png"},
    )
    summary = await execute_pipeline(
        mode="editorial",
        dry_run=True,
        test_mode=True,
        settings=Settings(_env_file=None),
    )
    assert summary["editorial"]["fact_check_passed"] is True
    assert summary["editorial"]["qa_score"] >= 9.0
    assert summary["editorial"]["dispatch"]["action"] == "dry_run_skipped_dispatch"


@pytest.mark.asyncio
@respx.mock
async def test_telegram_notification_strips_newline_and_isolates_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.publishers.notify import send_ops_notification

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "12345:ABC-SECRET\n")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999999\n")
    cfg = Settings(_env_file=None)

    route = respx.post("https://api.telegram.org/bot12345:ABC-SECRET/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    res = await send_ops_notification(
        headline="Test Alert",
        summary_text="Body",
        qa_score=9.5,
        fact_check_passed=True,
        settings=cfg,
    )
    assert route.called
    assert res["telegram"] == "sent"

    # Even if Telegram returns 500, send_ops_notification must not crash the pipeline
    respx.post("https://api.telegram.org/bot12345:ABC-SECRET/sendMessage").mock(
        return_value=httpx.Response(500, text="server error")
    )
    res_err = await send_ops_notification(
        headline="Test Alert",
        summary_text="Body",
        qa_score=9.5,
        fact_check_passed=True,
        settings=cfg,
    )
    assert str(res_err["telegram"]).startswith("failed:")
