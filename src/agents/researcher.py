"""Stage 2 (researcher.py): Lead Signal + 3 US / 2 EU Radar selection, entity history, and chart dataset."""

from __future__ import annotations

import logging
from typing import Any

from src.agents.state import (
    BRAND_BIBLE_PROMPT,
    ChartDatasetItem,
    ChartSpecPayload,
    EditorialState,
    call_gemini_structured,
    compact_json,
)
from src.config import Settings, get_settings
from src.db import get_supabase_client

logger = logging.getLogger(__name__)


def _has_hard_numbers(event: dict[str, Any]) -> bool:
    metrics = event.get("metrics_json") or {}
    return bool(metrics.get("mw") is not None or metrics.get("capex") is not None)


def select_lead_and_transatlantic_radar(
    scored_events: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Pick #1 highest-scoring quantitative event as Lead Signal + top 5 diverse Radar (3 US / 2 EU)."""
    ordered = sorted(
        scored_events,
        key=lambda e: (
            1 if _has_hard_numbers(e) else 0,
            int(e.get("impact_score", 0)),
            float((e.get("metrics_json") or {}).get("mw") or 0),
            float((e.get("metrics_json") or {}).get("capex") or 0),
        ),
        reverse=True,
    )
    lead = ordered[0]
    remaining = ordered[1:]

    def _pick_diverse(pool: list[dict[str, Any]], target: int, max_per_source: int = 2) -> list[dict[str, Any]]:
        picked: list[dict[str, Any]] = []
        source_counts: dict[str, int] = {}
        # First pass: honor max_per_source diversity cap
        for ev in pool:
            if len(picked) >= target:
                break
            src = str(ev.get("source_name") or "unknown")
            if source_counts.get(src, 0) >= max_per_source:
                continue
            picked.append(ev)
            source_counts[src] = source_counts.get(src, 0) + 1
        # Second pass: backfill if pool didn't have enough distinct sources
        picked_ids = {str(e["raw_signal_id"]) for e in picked}
        for ev in pool:
            if len(picked) >= target:
                break
            if str(ev["raw_signal_id"]) not in picked_ids:
                picked.append(ev)
                picked_ids.add(str(ev["raw_signal_id"]))
        return picked

    us_pool = [e for e in remaining if e.get("region") == "US"]
    eu_pool = [e for e in remaining if e.get("region") == "EU"]

    selected: list[dict[str, Any]] = []
    selected.extend(_pick_diverse(us_pool, 3, max_per_source=2))
    selected.extend(_pick_diverse(eu_pool, 2, max_per_source=2))

    # Backfill to 5 if one region has fewer than target events (preferring distinct sources first)
    selected_ids = {str(e["raw_signal_id"]) for e in selected}
    source_counts: dict[str, int] = {}
    for ev in selected:
        src = str(ev.get("source_name") or "unknown")
        source_counts[src] = source_counts.get(src, 0) + 1
    for enforce_cap in (True, False):
        for event in remaining:
            if len(selected) >= 5:
                break
            if str(event["raw_signal_id"]) in selected_ids:
                continue
            src = str(event.get("source_name") or "unknown")
            if enforce_cap and source_counts.get(src, 0) >= 2:
                continue
            selected.append(event)
            selected_ids.add(str(event["raw_signal_id"]))
            source_counts[src] = source_counts.get(src, 0) + 1

    # Order radar cleanly: US first then EU (sorted by hard-number presence & score)
    selected.sort(
        key=lambda e: (
            0 if e.get("region") == "US" else 1,
            0 if _has_hard_numbers(e) else 1,
            -int(e.get("impact_score", 0)),
        )
    )
    return lead, selected[:5]


def _query_entity_context(
    entity_names: list[str],
    state: EditorialState,
    cfg: Settings,
    db_client: Any | None = None,
) -> list[dict[str, Any]]:
    """Query the `entities` table (or mock_entities in `--test`) for historical context."""
    unique_names = sorted({n.strip() for n in entity_names if n and n.strip()})
    if not unique_names:
        return []

    if state.get("mock_entities") is not None:
        lowered = {n.lower() for n in unique_names}
        return [
            ent
            for ent in state.get("mock_entities", [])
            if str(ent.get("name", "")).lower() in lowered
        ]

    if state.get("dry_run") or (db_client is None and not cfg.has_supabase):
        return []

    try:
        sb = db_client or get_supabase_client(cfg)
        resp = sb.table("entities").select("*").in_("name", unique_names).execute()
        return list(resp.data or [])
    except Exception as exc:
        logger.warning("Failed to query entities table: %s", exc)
        return []


def _short_chart_label(loc: str, entities: list[Any], max_len: int = 26) -> str:
    clean_loc = loc.replace("Northern Virginia", "N. Virginia").strip()
    if entities:
        ent = str(entities[0]).replace(" Energy", "").replace(" Corp", "").strip()
        label = clean_loc if ent.lower() in clean_loc.lower() else f"{ent} — {clean_loc}"
    else:
        label = clean_loc
    if len(label) <= max_len:
        return label
    cut = label[: max_len - 1].rsplit(" ", 1)[0].rstrip(" —-/,:")
    return (cut or label[: max_len - 1].rstrip()) + "…"


def _is_chart_spec_sane(spec: ChartSpecPayload) -> bool:
    """Reject mixed-unit or unreadable LLM chart specs (e.g., 2,000 MW vs 14,800,000,000 EUR)."""
    if not spec.labels or not spec.datasets:
        return False
    pos_vals = [
        float(v)
        for ds in spec.datasets
        for v in ds.data
        if v is not None and float(v) > 0
    ]
    if not pos_vals:
        return False
    # Reject >50x scale distortion (almost always a mixed MW vs raw currency bug)
    if len(pos_vals) >= 2 and (max(pos_vals) / min(pos_vals)) > 50.0:
        return False
    # Reject raw unscaled 10-digit numbers (> 50,000,000) unless scaled cleanly
    return max(pos_vals) < 50_000_000


def _build_deterministic_chart_dataset(
    lead: dict[str, Any],
    radar: list[dict[str, Any]],
) -> ChartSpecPayload:
    """Build a 100% raw_signals-grounded single-unit chart (all MW or all CapEx in Billions)."""
    candidates = [lead, *radar]
    mw_us: list[tuple[str, float, str, str]] = []
    mw_eu: list[tuple[str, float, str, str]] = []
    capex_us: list[tuple[str, float, str, str]] = []
    capex_eu: list[tuple[str, float, str, str]] = []

    source_display_names = {
        "us_eia_power": "US EIA",
        "ferc_rss": "FERC",
        "sec_edgar_filings": "SEC EDGAR",
        "pjm_firecrawl": "PJM",
        "ercot_firecrawl": "ERCOT",
        "neso_tec_queue": "NESO TEC Queue",
        "eu_ted_tenders": "EU TED",
        "bnetza_tennet_de": "TenneT / BNetzA",
        "rte_france": "RTE France",
        "entsoe_tso": "ENTSO-E",
        "eirgrid_ireland": "EirGrid",
        "neso_uk": "NESO UK",
    }

    for ev in candidates:
        metrics = ev.get("metrics_json") or {}
        loc = str(metrics.get("location") or ev.get("source_name") or "Signal")
        entities = metrics.get("entities") or []
        short_label = _short_chart_label(loc, entities, max_len=26)
        raw_src = str(ev.get("source_name", ""))
        pretty_src = source_display_names.get(raw_src, raw_src)
        sig_id = str(ev["raw_signal_id"])

        mw = metrics.get("mw")
        if mw is not None and float(mw) > 0:
            entry = (short_label, float(mw), sig_id, pretty_src)
            (mw_us if ev.get("region") == "US" else mw_eu).append(entry)

        capex = metrics.get("capex")
        if capex is not None and float(capex) > 0:
            capex_b = round(float(capex) / 1_000_000_000, 2)
            if capex_b > 0:
                c_entry = (short_label, capex_b, sig_id, pretty_src)
                (capex_us if ev.get("region") == "US" else capex_eu).append(c_entry)

    # Prefer MW capacity chart if >= 2 MW data points (or more MW than CapEx); else CapEx in Billions
    use_capex = len(mw_us) + len(mw_eu) < 2 and (len(capex_us) + len(capex_eu) >= len(mw_us) + len(mw_eu))
    if use_capex and (capex_us or capex_eu):
        us_points, eu_points = capex_us, capex_eu
        combined = [*us_points[:4], *eu_points[:3]]
        labels = [c[0] for c in combined]
        us_series = [c[1] if c in us_points else 0.0 for c in combined]
        eu_series = [c[1] if c in eu_points else 0.0 for c in combined]
        signal_ids = [c[2] for c in combined]
        sources = sorted({c[3] for c in combined if c[3]})
        return ChartSpecPayload(
            chart_type="horizontalBar",
            title="Transatlantic Grid & BESS Capital Commitments",
            subtitle="Verified capital expenditures and consumer savings (billions, local currency)",
            y_axis_label="Filing / Operator",
            x_axis_label="Capital Scale (Billions)",
            labels=labels,
            datasets=[
                ChartDatasetItem(label="US Filings (B)", data=us_series, color="amber"),
                ChartDatasetItem(label="EU Filings (B)", data=eu_series, color="ice_blue"),
            ],
            source_attribution=", ".join(sources),
            value_suffix="B",
            raw_signal_ids=signal_ids,
        )

    combined = [*mw_us[:4], *mw_eu[:3]]
    labels = [c[0] for c in combined]
    us_series = [c[1] if c in mw_us else 0.0 for c in combined]
    eu_series = [c[1] if c in mw_eu else 0.0 for c in combined]
    signal_ids = [c[2] for c in combined]
    sources = sorted({c[3] for c in combined if c[3]})

    return ChartSpecPayload(
        chart_type="horizontalBar",
        title="Transatlantic AI Power & Grid Additions Tracked This Cycle",
        subtitle="Verified MW capacity from primary US & EU regulatory, ISO/TSO, and utility filings",
        y_axis_label="Project / Filing",
        x_axis_label="Capacity (MW)",
        labels=labels,
        datasets=[
            ChartDatasetItem(label="US Filings (MW)", data=us_series, color="amber"),
            ChartDatasetItem(label="EU Filings (MW)", data=eu_series, color="ice_blue"),
        ],
        source_attribution=", ".join(sources),
        value_suffix=" MW",
        raw_signal_ids=signal_ids,
    )


def researcher_node(
    state: EditorialState,
    *,
    settings: Settings | None = None,
    db_client: Any | None = None,
) -> dict[str, Any]:
    """Select Lead Signal + 3 US / 2 EU Radar, load entity history, and build Chart.js JSON dataset."""
    cfg = settings or get_settings()
    scored_events = state.get("scored_events", [])
    if not scored_events:
        return {"final_status": "aborted"}

    lead, radar = select_lead_and_transatlantic_radar(scored_events)

    mentioned_entities: list[str] = []
    for ev in [lead, *radar]:
        ents = (ev.get("metrics_json") or {}).get("entities") or []
        mentioned_entities.extend(str(e) for e in ents)

    entity_context = _query_entity_context(mentioned_entities, state, cfg, db_client)

    use_mock = bool(state.get("use_mock_llm") or not cfg.has_gemini)
    if use_mock:
        chart_spec = _build_deterministic_chart_dataset(lead, radar)
    else:
        def _slim_event(ev: dict[str, Any]) -> dict[str, Any]:
            return {
                "raw_signal_id": ev.get("raw_signal_id"),
                "region": ev.get("region"),
                "source_name": ev.get("source_name"),
                "title": ev.get("title"),
                "english_summary": ev.get("english_summary"),
                "metrics_json": ev.get("metrics_json"),
            }

        prompt = (
            "Prepare a publication-grade horizontal bar Chart.js JSON dataset (`chart_type: 'horizontalBar'`) "
            "visualizing the single cleanest quantitative comparison across LEAD_SIGNAL and RADAR_EVENTS. "
            "Use ONLY exact verified numbers from the supplied events. Highlight US vs EU using "
            "`amber` (Electric Amber) for US and `ice_blue` (Ice Blue) for EU.\n\n"
            "STRICT READABILITY & UNIT RULES (ZERO EXCEPTIONS):\n"
            "1. SINGLE UNIT ONLY: Every bar MUST share the exact same unit and scale — e.g., ALL bars in MW, "
            "OR ALL bars in Billions (e.g. `14.8` and `9.0` with `value_suffix: 'B'`). NEVER mix MW and currency on one chart!\n"
            "2. COMPACT NUMBERS ONLY: Never output raw 9-11 digit numbers like `14800000000`! Always scale billions to compact decimals "
            "(e.g. `14.8` with `value_suffix: 'B'` and `x_axis_label: 'Capex / Value (Billions)'`), or MW as clean numbers (e.g. `1800` with `value_suffix: ' MW'`).\n"
            "3. CRISP LABELS: Keep every bar label <= 24 characters (e.g. 'PJM (VA/PA)', 'TenneT — Frankfurt'). Never use 'Value' as an axis label.\n"
            "4. PRIMARY SOURCE ATTRIBUTION ONLY: In `source_attribution`, list ONLY primary agencies/TSOs/filings "
            "(e.g. 'FERC, SEC EDGAR, ERCOT, TenneT, RTE') — never write 'WattStack Research'.\n"
            "5. INCLUDE 3-6 BARS whenever at least 3 single-unit figures exist.\n\n"
            f"LEAD_SIGNAL:{compact_json(_slim_event(lead))}\n"
            f"RADAR_EVENTS:{compact_json([_slim_event(ev) for ev in radar])}\n"
            f"ENTITY_HISTORY:{compact_json(entity_context)}"
        )
        chart_spec = call_gemini_structured(
            model=cfg.gemini_pro_model,
            prompt=prompt,
            response_schema=ChartSpecPayload,
            system_instruction=BRAND_BIBLE_PROMPT,
            temperature=0.1,
            thinking_budget=512,
            settings=cfg,
        )
        if not _is_chart_spec_sane(chart_spec):
            logger.warning(
                "LLM chart spec failed scale/unit sanity check (labels=%s); falling back to deterministic single-unit chart.",
                chart_spec.labels,
            )
            chart_spec = _build_deterministic_chart_dataset(lead, radar)

    return {
        "lead_signal": lead,
        "radar_events": radar,
        "entity_context": entity_context,
        "chart_dataset": chart_spec.model_dump(mode="json"),
    }
