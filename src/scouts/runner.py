"""Concurrent scout runner with Rich summary table and `--dry-run` live CLI test mode.

Usage:
    python -m src.scouts.runner --dry-run
    python -m src.scouts.runner --dry-run --all
    python -m src.scouts.runner --region US
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any

from rich.console import Console
from rich.table import Table

from src.config import Settings, get_settings
from src.scouts.base import BaseScout, GeminiEmbedder, ScoutResult
from src.scouts.eu_feeds import EU_SCOUTS
from src.scouts.us_feeds import US_SCOUTS

logger = logging.getLogger(__name__)

ALL_SCOUT_CLASSES: list[type[BaseScout]] = [*US_SCOUTS, *EU_SCOUTS]


def select_scouts(
    *,
    region: str | None = None,
    only_free: bool = False,
    settings: Settings | None = None,
) -> list[BaseScout]:
    """Instantiate scouts filtered by region and/or free RSS/API availability."""
    cfg = settings or get_settings()
    selected: list[BaseScout] = []
    for cls in ALL_SCOUT_CLASSES:
        if region and cls.region != region.upper():
            continue
        if only_free and not cls.is_free_api:
            continue
        selected.append(cls(cfg))
    return selected


async def run_scouts(
    scouts: list[BaseScout] | None = None,
    *,
    dry_run: bool = False,
    region: str | None = None,
    only_free: bool = False,
    max_items: int | None = None,
    db_client: Any | None = None,
    embedder: GeminiEmbedder | None = None,
    settings: Settings | None = None,
) -> list[ScoutResult]:
    """Run all selected scouts concurrently using `asyncio.gather`."""
    cfg = settings or get_settings()
    instances = (
        scouts
        if scouts is not None
        else select_scouts(region=region, only_free=only_free, settings=cfg)
    )
    if not instances:
        return []

    shared_embedder = embedder
    if shared_embedder is None and not dry_run and cfg.has_gemini:
        shared_embedder = GeminiEmbedder(cfg)

    results = await asyncio.gather(
        *[
            scout.run(
                dry_run=dry_run,
                db_client=db_client,
                embedder=shared_embedder,
                max_items=max_items,
            )
            for scout in instances
        ]
    )
    return list(results)


def render_summary_table(
    results: list[ScoutResult],
    *,
    dry_run: bool = False,
    console: Console | None = None,
) -> None:
    """Print a clean Rich summary table of scout runs (and live samples in dry-run)."""
    out = console or Console(width=120)
    mode_label = "DRY-RUN (no DB writes)" if dry_run else "LIVE INGESTION"

    table = Table(title=f"WattStack Scouts Summary — {mode_label}", show_lines=True)
    table.add_column("Source", style="bold cyan", no_wrap=True)
    table.add_column("Region", style="magenta", justify="center", no_wrap=True)
    table.add_column("Status", justify="center", no_wrap=True)
    table.add_column("Fetched", justify="right", no_wrap=True)
    table.add_column("Inserted", justify="right", no_wrap=True)
    table.add_column("Dupes", justify="right", no_wrap=True)
    table.add_column("Time", justify="right", no_wrap=True)
    table.add_column("Notes / Sample Headline", overflow="fold")

    total_fetched = 0
    total_inserted = 0
    succeeded = 0

    for res in results:
        total_fetched += res.items_fetched
        total_inserted += res.items_inserted
        if res.status == "success":
            succeeded += 1
            status_cell = "[bold green]SUCCESS[/bold green]"
        else:
            status_cell = "[bold red]FAILED[/bold red]"

        if res.error_message:
            note = f"[red]{res.error_message[:140]}[/red]"
        elif res.sample_signals:
            note = res.sample_signals[0].title[:120]
        else:
            note = "[dim]0 matching signals[/dim]"

        table.add_row(
            res.source_name,
            res.region,
            status_cell,
            str(res.items_fetched),
            "—" if dry_run else str(res.items_inserted),
            "—" if dry_run else str(res.items_skipped_dup),
            f"{res.duration_ms} ms",
            note,
        )

    out.print(table)
    out.print(
        f"[bold]Totals:[/bold] scouts={len(results)} "
        f"succeeded={succeeded} failed={len(results) - succeeded} "
        f"fetched={total_fetched}"
        + ("" if dry_run else f" inserted={total_inserted}")
    )

    if dry_run:
        out.print("\n[bold yellow]Sample Live Signals (Dry-Run Preview):[/bold yellow]")
        for res in results:
            if not res.sample_signals:
                continue
            out.print(f"\n[bold cyan]{res.source_name}[/bold cyan] ({res.region}):")
            for sig in res.sample_signals[:2]:
                out.print(f"  • [{sig.original_language}] {sig.title}")
                out.print(f"    [dim]{sig.raw_url}[/dim]")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.scouts.runner",
        description="Run WattStack US + EU ingestion scouts concurrently.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch live signals from free RSS/API feeds without writing to Supabase or calling Gemini.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Include Firecrawl-primary scouts during --dry-run.",
    )
    parser.add_argument(
        "--region",
        choices=["US", "EU"],
        default=None,
        help="Optionally restrict execution to US or EU scouts.",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=10,
        help="Maximum items per scout to retain/process (default: 10).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    settings = get_settings()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else getattr(logging, settings.wattstack_log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    only_free = bool(args.dry_run and not args.all)
    results = asyncio.run(
        run_scouts(
            dry_run=args.dry_run,
            region=args.region,
            only_free=only_free,
            max_items=args.max_items,
            settings=settings,
        )
    )
    render_summary_table(results, dry_run=args.dry_run)

    succeeded_with_data = [r for r in results if r.status == "success" and r.items_fetched > 0]
    if args.dry_run and not succeeded_with_data:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
