"""Stage 2 (researcher.py): Lead Signal + 3 US / 2 EU Radar selection, entity history, and chart dataset."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.agents.state import (
    BRAND_BIBLE_PROMPT,
    ChartDatasetItem,
    ChartSpecPayload,
    EditorialState,
    call_gemini_structured,
)
from src.config import Settings, get_settings
from src.db import get_supabase_client

logger = logging.getLogger(__name__)


def select_lead_and_transatlantic_radar(
    scored_events: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Pick #1 highest-scoring event as Lead Signal + top 5 remaining aiming for 3 US / 2 EU."""
    ordered = sorted(
        scored_events,
        key=lambda e: (int(e.get("impact_score", 0)), float((e.get("metrics_json") or {}).get("mw") or 0)),
        reverse=True,
    )
    lead = ordered[0]
    remaining = ordered[1:]

    us_pool = [e for e in remaining if e.get("region") == "US"]
    eu_pool = [e for e in remaining if e.get("region") == "EU"]

    selected: list[dict[str, Any]] = []
    selected.extend(us_pool[:3])
    selected.extend(eu_pool[:2])

    # Backfill to 5 if one region has fewer than target events
    selected_ids = {str(e["raw_signal_id"]) for e in selected}
    for event in remaining:
        if len(selected) >= 5:
            break
        if str(event["raw_signal_id"]) not in selected_ids:
            selected.append(event)
            selected_ids.add(str(event["raw_signal_id"]))

    # Order radar cleanly: US first then EU (sorted by score within each region)
    selected.sort(
        key=lambda e: (0 if e.get("region") == "US" else 1, -int(e.get("impact_score", 0)))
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


def _build_deterministic_chart_dataset(
    lead: dict[str, Any],
    radar: list[dict[str, Any]],
) -> ChartSpecPayload:
    """Build a 100% raw_signals-grounded Transatlantic MW comparison chart when running offline."""
    candidates = [lead, *radar]
    us_points: list[tuple[str, float, str, str]] = []
    eu_points: list[tuple[str, float, str, str]] = []

    source_display_names = {
        "ferc_rss": "FERC",
        "sec_edgar_filings": "SEC EDGAR",
        "pjm_firecrawl": "PJM",
        "ercot_firecrawl": "ERCOT",
        "eu_ted_tenders": "EU TED",
        "bnetza_tennet_de": "TenneT / BNetzA",
        "rte_france": "RTE France",
        "entsoe_tso": "ENTSO-E",
        "eirgrid_ireland": "EirGrid",
        "neso_uk": "NESO UK",
    }

    for ev in candidates:
        metrics = ev.get("metrics_json") or {}
        mw = metrics.get("mw")
        if mw is None:
            continue
        loc = str(metrics.get("location") or ev.get("source_name") or "Signal")
        entities = metrics.get("entities") or []
        if entities:
            ent = str(entities[0])
            short_label = loc if ent.lower() in loc.lower() else f"{ent} — {loc}"
        else:
            short_label = loc
        if len(short_label) > 34:
            short_label = short_label[:33].rstrip(" —-") + "…"
        raw_src = str(ev.get("source_name", ""))
        pretty_src = source_display_names.get(raw_src, raw_src)
        entry = (short_label, float(mw), str(ev["raw_signal_id"]), pretty_src)
        if ev.get("region") == "US":
            us_points.append(entry)
        else:
            eu_points.append(entry)

    combined = [*us_points[:4], *eu_points[:3]]
    labels = [c[0] for c in combined]
    us_series = [c[1] if c in us_points else 0.0 for c in combined]
    eu_series = [c[1] if c in eu_points else 0.0 for c in combined]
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
        prompt = (
            "Prepare a structured Chart.js JSON dataset visualizing the single most compelling "
            "quantitative comparison across our Lead Signal and Transatlantic Radar events. "
            "Use ONLY exact verified numbers from the supplied events. Highlight US vs EU using "
            "`amber` (Electric Amber) for US and `ice_blue` (Ice Blue) for EU. "
            "CRITICAL UNIT RULE: Every bar/point on the chart MUST share the exact same unit and scale "
            "(e.g., all values in MW, OR all values in billions USD/EUR — NEVER mix MW and raw euros/dollars on the same axis).\n\n"
            f"LEAD_SIGNAL:\n{json.dumps(lead, indent=2, default=str)}\n\n"
            f"RADAR_EVENTS:\n{json.dumps(radar, indent=2, default=str)}\n\n"
            f"ENTITY_HISTORY:\n{json.dumps(entity_context, indent=2, default=str)}"
        )
        chart_spec = call_gemini_structured(
            model=cfg.gemini_pro_model,
            prompt=prompt,
            response_schema=ChartSpecPayload,
            system_instruction=BRAND_BIBLE_PROMPT,
            temperature=0.1,
            settings=cfg,
        )

    return {
        "lead_signal": lead,
        "radar_events": radar,
        "entity_context": entity_context,
        "chart_dataset": chart_spec.model_dump(mode="json"),
    }
