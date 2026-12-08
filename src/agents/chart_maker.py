"""Stage 3 (chart_maker.py): Publication-grade 1200x675 Dark Slate PNG chart via HTML + Chart.js + Playwright."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.agents.state import ChartSpecPayload, EditorialState
from src.config import Settings, get_settings

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"
VENDOR_CHARTJS_PATH = TEMPLATES_DIR / "vendor" / "chart.umd.min.js"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug[:60] or "wattstack-chart"


def _clean_short_label(label: str, max_len: int = 28) -> str:
    text = re.sub(r"\s+", " ", str(label)).strip()
    if len(text) <= max_len:
        return text
    # Trim on word boundary so we never cut a word in half (e.g. "Northern Virgin…")
    cut = text[: max_len - 1].rsplit(" ", 1)[0].rstrip(" —-/,:")
    return (cut or text[: max_len - 1].rstrip()) + "…"


def sanitize_chart_spec(payload: dict[str, Any]) -> dict[str, Any]:
    """Enforce crisp labels and auto-scale raw billions/millions so charts are always readable."""
    spec = dict(payload)
    spec["labels"] = [_clean_short_label(lbl, max_len=28) for lbl in (spec.get("labels") or [])]

    datasets = [dict(ds) for ds in (spec.get("datasets") or [])]
    positive_vals = [
        float(v)
        for ds in datasets
        for v in (ds.get("data") or [])
        if v is not None and float(v) > 0
    ]

    suffix = str(spec.get("value_suffix") or "")
    if positive_vals:
        min_pos = min(positive_vals)
        # Auto-scale raw billions (>= 1B) down to compact Billions (e.g. 14,800,000,000 -> 14.8)
        if min_pos >= 1_000_000_000:
            for ds in datasets:
                ds["data"] = [round(float(v) / 1_000_000_000, 2) if v else 0.0 for v in (ds.get("data") or [])]
            if "b" not in suffix.lower():
                suffix = f"{suffix.rstrip()}B".strip()
            if str(spec.get("x_axis_label", "")).strip().lower() in ("", "value"):
                spec["x_axis_label"] = "Value (Billions)"
        elif min_pos >= 1_000_000:
            for ds in datasets:
                ds["data"] = [round(float(v) / 1_000_000, 1) if v else 0.0 for v in (ds.get("data") or [])]
            if "m" not in suffix.lower():
                suffix = f"{suffix.rstrip()}M".strip()
            if str(spec.get("x_axis_label", "")).strip().lower() in ("", "value"):
                spec["x_axis_label"] = "Value (Millions)"

    if str(spec.get("x_axis_label", "")).strip().lower() == "value" and suffix:
        spec["x_axis_label"] = f"Verified Scale ({suffix.strip()})"

    spec["value_suffix"] = suffix
    spec["datasets"] = datasets
    return spec


def render_chart_html(chart_spec: dict[str, Any] | ChartSpecPayload) -> str:
    """Render the standalone Dark Slate (#0F172A) Chart.js HTML document."""
    raw_payload = (
        chart_spec.model_dump(mode="json")
        if isinstance(chart_spec, ChartSpecPayload)
        else dict(chart_spec)
    )
    payload = sanitize_chart_spec(raw_payload)
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    inline_js = (
        VENDOR_CHARTJS_PATH.read_text(encoding="utf-8") if VENDOR_CHARTJS_PATH.exists() else ""
    )
    template = env.get_template("wattstack_chart.html")
    return template.render(
        chart=payload,
        chart_json=json.dumps(payload),
        inline_chartjs=inline_js,
    )


async def render_chart_png_async(
    chart_spec: dict[str, Any] | ChartSpecPayload,
    output_path: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Render the Chart.js template to a crisp 1200x675 PNG via headless Chromium."""
    cfg = settings or get_settings()
    payload = (
        chart_spec.model_dump(mode="json")
        if isinstance(chart_spec, ChartSpecPayload)
        else dict(chart_spec)
    )

    out_dir = cfg.chart_output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    target = output_path or (out_dir / f"{_slugify(str(payload.get('title', 'chart')))}.png")
    target.parent.mkdir(parents=True, exist_ok=True)

    html = render_chart_html(payload)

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
                path=str(target),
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

    logger.info("Rendered %dx%d PNG chart -> %s", cfg.chart_width, cfg.chart_height, target)
    return target


def render_chart_png(
    chart_spec: dict[str, Any] | ChartSpecPayload,
    output_path: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Synchronous entrypoint safe to call from both sync code and inside a running event loop."""
    from concurrent.futures import ThreadPoolExecutor

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            render_chart_png_async(chart_spec, output_path=output_path, settings=settings)
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            asyncio.run,
            render_chart_png_async(chart_spec, output_path=output_path, settings=settings),
        ).result()


def chart_maker_node(
    state: EditorialState,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """LangGraph node: render `chart_dataset` into a 1200x675 PNG and return `chart_path`."""
    chart_dataset = state.get("chart_dataset")
    if not chart_dataset:
        return {"chart_path": ""}

    labels = chart_dataset.get("labels") or []
    datasets = chart_dataset.get("datasets") or []
    has_positive_data = any(
        v is not None and float(v) > 0
        for ds in datasets
        for v in (ds.get("data") or [])
    )
    if not labels or not has_positive_data:
        logger.warning(
            "Skipping chart rendering because chart_dataset has no numeric bars (labels=%d).",
            len(labels),
        )
        return {"chart_path": ""}

    explicit_out = state.get("chart_output_path")
    output_path = Path(explicit_out) if explicit_out else None

    png_path = render_chart_png(chart_dataset, output_path=output_path, settings=settings)
    return {"chart_path": str(png_path)}
