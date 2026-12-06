"""Typer CLI entrypoints for WattStack Engine."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Literal

import typer

from wattstack.charts.renderer import render_chart_png
from wattstack.config import get_settings
from wattstack.db.client import get_repository
from wattstack.db.models import ChartSpec
from wattstack.editorial.graph import run_editorial_pipeline
from wattstack.llm.client import GeminiClient
from wattstack.scrapers.registry import run_all_scrapers

app = typer.Typer(help="WattStack Engine — Transatlantic AI Data Center Power, Grid & BESS CLI.")


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


@app.command()
def scrape() -> None:
    """Run all registered US + EU scrapers with fault-isolated Supabase logging."""
    settings = get_settings()
    _configure_logging(settings.wattstack_log_level)
    repo = get_repository(settings)
    runs = asyncio.run(run_all_scrapers(repo=repo, settings=settings))
    for run in runs:
        typer.echo(
            f"[{run.status.upper()}] {run.scraper_name} ({run.region}): "
            f"fetched={run.signals_fetched} inserted={run.signals_inserted} "
            f"duration={run.duration_ms}ms"
            + (f" error={run.error_message}" if run.error_message else "")
        )


@app.command()
def editorial(
    issue_type: Literal["newsletter", "daily_chart"] = typer.Option(
        "newsletter", help="Editorial output format to generate."
    ),
) -> None:
    """Run the LangGraph multi-agent editorial and fact-checking pipeline."""
    settings = get_settings()
    _configure_logging(settings.wattstack_log_level)
    repo = get_repository(settings)
    llm = GeminiClient(settings)
    final_state = run_editorial_pipeline(
        repo=repo,
        llm=llm,
        issue_type=issue_type,
        settings=settings,
    )
    draft = final_state.get("draft")
    typer.echo(
        f"Editorial pipeline finished: status={final_state.get('status')} "
        f"fact_check_passed={final_state.get('fact_check_passed')} "
        f"revisions={final_state.get('revision_count')}"
    )
    if draft:
        typer.echo(f"Draft ID: {draft.id} | Title: {draft.title}")


@app.command("render-demo-chart")
def render_demo_chart(
    output: Path = typer.Option(Path("output/charts/demo-grid-queue.png"), help="PNG output path"),
) -> None:
    """Render a sample 1200x675 WattStack PNG chart via Playwright to verify local setup."""
    settings = get_settings()
    spec = ChartSpec(
        chart_type="bar",
        title="PJM vs. EU TSO Interconnection Backlog (Demo Fixture)",
        subtitle="Illustrative layout verification chart — replace with verified raw_signals data",
        source_line="Demo Fixture (verify Playwright + Chart.js 1200x675 rendering)",
        y_axis_label="GW in Active Queue",
        labels=["PJM", "ERCOT", "MISO", "DE (50Hz/Amprion)", "UK (NESO)"],
        datasets=[
            {"label": "BESS + Hybrid (GW)", "data": [110, 145, 78, 62, 95]},
            {"label": "Large Load / Data Centers (GW)", "data": [34, 41, 18, 14, 22]},
        ],
    )
    asset = asyncio.run(render_chart_png(spec=spec, output_path=output, settings=settings))
    typer.echo(f"Rendered {asset.width}x{asset.height} PNG -> {asset.png_path}")


@app.command()
def admin(
    host: str | None = typer.Option(None, help="Bind host (defaults to ADMIN_HOST)"),
    port: int | None = typer.Option(None, help="Bind port (defaults to ADMIN_PORT)"),
) -> None:
    """Start the FastAPI + HTMX internal admin dashboard."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "wattstack.admin.app:app",
        host=host or settings.admin_host,
        port=port or settings.admin_port,
        reload=settings.wattstack_env == "development",
    )


if __name__ == "__main__":
    app()
