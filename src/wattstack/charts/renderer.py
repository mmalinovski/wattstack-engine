"""Render ChartSpec objects into crisp 1200x675 PNGs using HTML/CSS + Chart.js + Playwright."""

from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import UUID

from jinja2 import Environment, FileSystemLoader, select_autoescape

from wattstack.config import Settings, get_settings
from wattstack.db.models import ChartAsset, ChartSpec

TEMPLATES_DIR = Path(__file__).parent / "templates"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return slug[:64] or "wattstack-chart"


def render_chart_html(spec: ChartSpec) -> str:
    """Render the standalone Chart.js HTML document for a ChartSpec."""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("chart.html")
    return template.render(
        spec=spec,
        spec_json=json.dumps(spec.model_dump(mode="json")),
    )


async def render_chart_png(
    spec: ChartSpec,
    output_path: Path | None = None,
    draft_id: UUID | None = None,
    settings: Settings | None = None,
) -> ChartAsset:
    """Render a ChartSpec to a crisp 1200x675 PNG via headless Chromium (Playwright)."""
    cfg = settings or get_settings()
    target_dir = cfg.chart_output_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    final_path = output_path or (target_dir / f"{_slugify(spec.title)}.png")
    final_path.parent.mkdir(parents=True, exist_ok=True)

    html = render_chart_html(spec)

    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            page = await browser.new_page(
                viewport={"width": cfg.chart_width, "height": cfg.chart_height},
                device_scale_factor=1,
            )
            await page.set_content(html, wait_until="networkidle")
            await page.wait_for_function("window.__WATTSTACK_CHART_READY__ === true", timeout=15000)
            await page.screenshot(
                path=str(final_path),
                type="png",
                clip={
                    "x": 0,
                    "y": 0,
                    "width": cfg.chart_width,
                    "height": cfg.chart_height,
                },
            )
        finally:
            await browser.close()

    return ChartAsset(
        draft_id=draft_id,
        title=spec.title,
        subtitle=spec.subtitle,
        source_line=spec.source_line,
        chart_spec=spec.model_dump(mode="json"),
        raw_signal_ids=spec.raw_signal_ids,
        png_path=str(final_path),
        width=cfg.chart_width,
        height=cfg.chart_height,
    )
