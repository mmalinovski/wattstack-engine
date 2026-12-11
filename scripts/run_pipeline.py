#!/usr/bin/env python3
"""Master CLI entry point for WattStack Engine (Railway / Render cron & manual runs).

Usage:
    python scripts/run_pipeline.py --mode=full
    python scripts/run_pipeline.py --mode=scout
    python scripts/run_pipeline.py --mode=editorial
    python scripts/run_pipeline.py --mode=editorial --test --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Allow running directly as `python scripts/run_pipeline.py` from any working directory
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rich.console import Console  # noqa: E402

from src.agents.graph import build_mock_test_fixtures, run_editorial_graph  # noqa: E402
from src.config import Settings, get_settings  # noqa: E402
from src.db import (  # noqa: E402
    get_supabase_client,
    list_used_signal_ids,
    mark_scored_events_used,
    save_published_issue,
)
from src.publishers.beehiiv import upload_chart_to_storage  # noqa: E402
from src.publishers.notify import dispatch_or_notify  # noqa: E402
from src.scouts.runner import render_summary_table, run_scouts  # noqa: E402

logger = logging.getLogger(__name__)


def _load_recent_raw_signals(
    settings: Settings,
    *,
    lookback_hours: int = 72,
    fallback_lookback_hours: int = 336,
    limit: int = 50,
    include_used: bool = False,
) -> list[dict[str, Any]]:
    sb = get_supabase_client(settings)

    def _query_window(hours: int, row_limit: int) -> list[dict[str, Any]]:
        cutoff = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
        resp = (
            sb.table("raw_signals")
            .select("id,source_name,region,original_language,raw_url,title,raw_text,scraped_at")
            .gte("scraped_at", cutoff)
            .order("scraped_at", desc=True)
            .limit(row_limit)
            .execute()
        )
        return list(resp.data or [])

    rows = _query_window(lookback_hours, limit)
    if include_used:
        return rows

    used_ids = list_used_signal_ids(client=sb, settings=settings)
    fresh = [r for r in rows if str(r.get("id", "")) not in used_ids]

    # If the 72h window lacks balanced US+EU volume, widen to 14 days (unused signals only)
    us_fresh = sum(1 for r in fresh if str(r.get("region", "")).upper() == "US")
    eu_fresh = sum(1 for r in fresh if str(r.get("region", "")).upper() == "EU")
    if len(fresh) < 12 or us_fresh < 3 or eu_fresh < 3:
        wider_rows = _query_window(fallback_lookback_hours, max(limit, 80))
        wider_fresh = [r for r in wider_rows if str(r.get("id", "")) not in used_ids]
        if len(wider_fresh) > len(fresh):
            logger.info(
                "Widened signal window from %dh (%d fresh: %d US, %d EU) to %dh (%d fresh)",
                lookback_hours,
                len(fresh),
                us_fresh,
                eu_fresh,
                fallback_lookback_hours,
                len(wider_fresh),
            )
            fresh = wider_fresh

    if fresh:
        return fresh[:limit]
    logger.info("All recent signals were previously used; falling back to latest window.")
    return rows


async def execute_pipeline(
    *,
    mode: str,
    dry_run: bool = False,
    test_mode: bool = False,
    include_used: bool = False,
    region: str | None = None,
    max_items: int = 10,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Execute WattStack pipeline in `scout`, `editorial`, or `full` mode."""
    cfg = settings or get_settings()
    console = Console(width=120)
    summary: dict[str, Any] = {"mode": mode, "dry_run": dry_run, "test_mode": test_mode}
    scraper_runs_telemetry: list[dict[str, Any]] = []

    # 1. SCOUT PHASE
    if mode in ("scout", "full"):
        only_free = bool(dry_run or test_mode)
        scout_results = await run_scouts(
            dry_run=dry_run or test_mode,
            region=region,
            only_free=only_free,
            max_items=max_items,
            settings=cfg,
        )
        render_summary_table(scout_results, dry_run=dry_run or test_mode, console=console)
        scraper_runs_telemetry = [
            {
                "source_name": r.source_name,
                "status": r.status,
                "items_fetched": r.items_fetched,
                "error_message": r.error_message,
            }
            for r in scout_results
        ]
        summary["scouts"] = {
            "total": len(scout_results),
            "succeeded": sum(1 for r in scout_results if r.status == "success"),
            "fetched": sum(r.items_fetched for r in scout_results),
        }

    # 2. EDITORIAL + DISTRIBUTION PHASE
    if mode in ("editorial", "full"):
        if test_mode or not cfg.has_supabase:
            raw_signals, mock_entities = build_mock_test_fixtures()
            use_mock_llm = test_mode or not cfg.has_gemini
        else:
            raw_signals = _load_recent_raw_signals(cfg, include_used=include_used)
            mock_entities = None
            use_mock_llm = not cfg.has_gemini

        if not raw_signals:
            logger.warning("No raw_signals available for editorial pipeline; exiting cleanly.")
            summary["editorial"] = {"status": "skipped_no_signals"}
            return summary

        final_state = await asyncio.to_thread(
            run_editorial_graph,
            raw_signals=raw_signals,
            dry_run=dry_run or test_mode,
            use_mock_llm=use_mock_llm,
            mock_entities=mock_entities,
            max_revisions=3,
            settings=cfg,
        )

        if final_state.get("final_status") == "aborted" or not final_state.get("newsletter_markdown"):
            logger.warning(
                "Editorial pipeline aborted (no high-impact signals survived triage); skipping publish/save."
            )
            summary["editorial"] = {"status": "aborted_no_qualifying_signals"}
            return summary

        subject_lines = final_state.get("subject_lines") or ["Megawatt Brief Grid Briefing"]
        primary_subject = subject_lines[0]
        preview_text = str(final_state.get("preview_text") or "")
        newsletter_md = final_state.get("newsletter_markdown", "")
        linkedin_post = final_state.get("linkedin_post", "")
        x_thread = final_state.get("x_thread", [])
        qa_score = float(final_state.get("editor_score", 0.0))
        fact_passed = bool(final_state.get("fact_check_passed", False))
        chart_path = final_state.get("chart_path")

        # Always save latest local preview artifacts for local Ops Dashboard
        out_md = Path("output/sample_newsletter.md")
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(newsletter_md, encoding="utf-8")

        # Upload PNG chart to Supabase Storage so remote Ops Dashboard (Railway) & Beehiiv share the URL
        hosted_chart_url: str | None = None
        if not (dry_run or test_mode) and chart_path and cfg.has_supabase:
            hosted_chart_url = upload_chart_to_storage(chart_path, settings=cfg)

        persisted_chart_ref = hosted_chart_url or chart_path

        dispatch_result: dict[str, Any]
        if dry_run or test_mode:
            dispatch_result = {
                "action": "dry_run_skipped_dispatch",
                "issue_status": "draft",
                "eligible_for_auto_publish": bool(
                    cfg.auto_publish and qa_score >= 9.0 and fact_passed
                ),
            }
        else:
            dispatch_result = await dispatch_or_notify(
                subject_line=primary_subject,
                markdown_body=newsletter_md,
                linkedin_post=linkedin_post,
                x_thread=x_thread,
                qa_score=qa_score,
                fact_check_passed=fact_passed,
                chart_path=chart_path,
                chart_url=hosted_chart_url,
                scraper_runs=scraper_runs_telemetry,
                revision_notes=final_state.get("revision_notes", ""),
                settings=cfg,
            )

            if cfg.has_supabase:
                beehiiv_id = (dispatch_result.get("beehiiv") or {}).get("beehiiv_post_id")
                save_published_issue(
                    publish_date=datetime.now(UTC).date(),
                    subject_line=primary_subject,
                    markdown_body=newsletter_md,
                    chart_path=persisted_chart_ref,
                    social_posts_json={
                        "generated_at": datetime.now(UTC).isoformat(),
                        "subject_lines": subject_lines,
                        "preview_text": preview_text,
                        "linkedin_post": linkedin_post,
                        "x_thread": x_thread,
                        "social_schedule": dispatch_result.get("social"),
                    },
                    qa_score=qa_score,
                    status=dispatch_result.get("issue_status", "draft"),
                    beehiiv_post_id=beehiiv_id,
                    settings=cfg,
                )

                # Mark featured Lead Signal + Radar stories as 'used' so next issue stays fresh
                featured_events = [
                    *( [final_state["lead_signal"]] if final_state.get("lead_signal") else [] ),
                    *(final_state.get("radar_events") or []),
                ]
                used_signal_ids = [
                    str(ev["raw_signal_id"])
                    for ev in featured_events
                    if ev.get("raw_signal_id")
                ]
                mark_scored_events_used(used_signal_ids, settings=cfg)

        summary["editorial"] = {
            "subject_line": primary_subject,
            "qa_score": qa_score,
            "fact_check_passed": fact_passed,
            "chart_path": persisted_chart_ref,
            "dispatch": dispatch_result,
        }
        console.print(
            f"\n[bold green]Pipeline ({mode}) finished:[/bold green] "
            f"QA={qa_score:.1f}/10 | Fact-Check={fact_passed} | "
            f"Action={dispatch_result.get('action')}"
        )

    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/run_pipeline.py",
        description="WattStack Engine master cron & manual pipeline CLI.",
    )
    parser.add_argument(
        "--mode",
        choices=["full", "scout", "editorial"],
        default="full",
        help="Pipeline mode: full (scout -> editorial -> dispatch), scout only, or editorial only.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without writing to Supabase or dispatching to Beehiiv/Social/Telegram/Slack.",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Use realistic mock signals and offline LLM mode for fast local verification.",
    )
    parser.add_argument(
        "--include-used",
        action="store_true",
        help="Include previously used raw_signals when regenerating an issue from the latest window.",
    )
    parser.add_argument(
        "--region",
        choices=["US", "EU"],
        default=None,
        help="Optional region filter for scout mode.",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=10,
        help="Maximum signals per scout (default: 10).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.wattstack_log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    asyncio.run(
        execute_pipeline(
            mode=args.mode,
            dry_run=args.dry_run,
            test_mode=args.test,
            include_used=args.include_used,
            region=args.region,
            max_items=args.max_items,
            settings=settings,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
