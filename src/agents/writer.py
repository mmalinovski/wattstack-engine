"""Stage 4 (writer.py): Gemini 2.5 Pro newsletter, subject lines, LinkedIn post & X thread writer."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.agents.state import (
    BRAND_BIBLE_PROMPT,
    EditorialState,
    WriterPackage,
    call_gemini_structured,
)
from src.config import Settings, get_settings

logger = logging.getLogger(__name__)


def _format_capex(capex: float | None, currency: str | None) -> str:
    if capex is None:
        return ""
    sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get((currency or "USD").upper(), "")
    if capex >= 1_000_000_000:
        val = f"{capex / 1_000_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{sym}{val} billion"
    if capex >= 1_000_000:
        val = f"{capex / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{sym}{val} million"
    return f"{sym}{capex:,.0f}"


def _format_mw(mw: float | None) -> str:
    if mw is None:
        return ""
    if mw >= 1000 and mw % 100 == 0:
        gw = mw / 1000.0
        return f"{gw:g} GW ({int(mw):,} MW)"
    return f"{mw:,.0f} MW"


def _build_offline_writer_package(state: EditorialState) -> WriterPackage:
    """Generate a Brand Bible compliant, 100% raw_signals-grounded sample package for offline `--test`."""
    lead = state["lead_signal"]
    radar = state.get("radar_events", [])
    chart_dataset = state.get("chart_dataset", {})
    chart_path = state.get("chart_path", "output/charts/wattstack-chart.png")
    entity_context = state.get("entity_context", [])

    lead_m = lead.get("metrics_json") or {}
    lead_mw = _format_mw(lead_m.get("mw"))
    lead_capex = _format_capex(lead_m.get("capex"), lead_m.get("currency"))
    lead_loc = lead_m.get("location") or lead.get("region", "US")
    lead_timeline = lead_m.get("timeline") or "near-term"
    lead_url = lead.get("raw_url", "")
    lead_title = lead.get("title", "Lead Grid Filing")
    lead_summary = lead.get("english_summary", "")

    history_sentence = ""
    if entity_context:
        first_ent = entity_context[0]
        notes = first_ent.get("notes_history") or []
        if notes:
            latest_note = notes[-1]
            note_text = latest_note.get("note", "") if isinstance(latest_note, dict) else str(latest_note)
            if note_text:
                history_sentence = f" Historical context on {first_ent.get('name')}: {note_text}"

    subject_lines = [
        f"{lead_mw or 'Grid Bottleneck'}: {lead_loc} sets new pricing floor for AI power",
        f"WattStack: {lead_mw or 'New Filing'} in {lead_loc} + EU substation & BESS bottlenecks",
        f"{lead_capex or lead_mw}: Who actually gets firm grid capacity by {lead_timeline}",
    ]

    radar_locs = [
        str((ev.get("metrics_json") or {}).get("location") or ev.get("region", ""))
        for ev in radar[:2]
    ]
    preview_text = (
        f"Plus: {', '.join(loc for loc in radar_locs if loc)} grid & BESS filings, "
        f"{lead_capex or lead_mw or 'verified capacity'} terms, and transatlantic queue signals."
    )[:140]

    radar_lines: list[str] = []
    for ev in radar:
        region = ev.get("region", "US")
        m = ev.get("metrics_json") or {}
        mw_str = _format_mw(m.get("mw"))
        capex_str = _format_capex(m.get("capex"), m.get("currency"))
        timeline_str = m.get("timeline") or ""
        loc_str = m.get("location") or region
        num_parts = [p for p in (mw_str, capex_str, timeline_str) if p]
        numbers_clause = ", ".join(num_parts) if num_parts else "Primary filing terms disclosed"

        what_happened = ev.get("english_summary") or ev.get("title", "")
        why_matters = (
            f"Tightens firm interconnection economics in {loc_str} and shifts hyperscaler siting "
            f"toward shovel-ready substations and co-located BESS."
            if region == "US"
            else f"Signals European TSO capex moving into high-voltage hardware and storage to ease {loc_str} congestion."
        )
        radar_lines.append(
            f"- **[{region}]** — {what_happened} → {numbers_clause} → {why_matters} "
            f"([Primary Filing]({ev.get('raw_url', '')}))"
        )

    chart_title = chart_dataset.get("title", "Transatlantic AI Power & Grid Additions")
    chart_source = chart_dataset.get("source_attribution", "Primary US & EU filings")

    lead_metrics_clause = " | ".join(
        p for p in (lead_mw, lead_capex, f"Timeline: {lead_timeline}" if lead_timeline else "") if p
    )

    newsletter_md = "\n".join(
        [
            f"# {lead_title}",
            "",
            "## Lead Signal",
            (
                f"{lead_summary} Key verified terms: **{lead_metrics_clause}** in **{lead_loc}** "
                f"([Primary Source]({lead_url})).{history_sentence}"
            ),
            "",
            (
                "Capital allocation across US and EU power markets now turns on physical substation "
                "headroom and firm interconnection dates rather than headline PPA announcements. "
                "Hyperscalers locking multi-hundred-megawatt sites ahead of transformer lead-time "
                "constraints capture multi-year deployment advantages, while late entrants absorb "
                "higher network upgrade deposits and elongated queue studies."
            ),
            "",
            f"![{chart_title}]({chart_path})",
            f"*{chart_title}. Source: {chart_source}.*",
            "",
            "## Transatlantic Radar",
            *radar_lines,
            "",
            "---",
            "*WattStack tracks primary US + EU regulatory dockets, ISO/TSO queues, and utility filings. Every figure traces to source documents.*",
        ]
    )

    linkedin_post = (
        f"{lead_mw or 'Transatlantic Grid Alert'}: {lead_loc} just reset the bar for AI data center power.\n\n"
        f"{lead_summary}\n\n"
        f"Verified numbers:\n"
        f"• Capacity / Value: {lead_metrics_clause}\n"
        f"• Transatlantic spread: {len([e for e in radar if e.get('region') == 'US'])} US + "
        f"{len([e for e in radar if e.get('region') == 'EU'])} EU grid & BESS filings tracked in this issue\n\n"
        f"Full breakdown + primary source links in WattStack ({lead_url})."
    )

    x_thread = [
        f"1/ {lead_mw} in {lead_loc} ({lead_capex or lead_timeline}): {lead_summary} [Chart attached]",
        (
            f"2/ US vs. EU grid bottlenecks this cycle — {len(radar)} primary filings across FERC, "
            f"PJM, SEC 10-Q/8-K, EU TED, and European TSOs show where firm MW are actually clearing."
        ),
        f"3/ Primary filing: {lead_url}",
    ]

    return WriterPackage(
        subject_lines=subject_lines,
        preview_text=preview_text,
        newsletter_markdown=newsletter_md,
        linkedin_post=linkedin_post,
        x_thread=x_thread,
    )


def writer_node(
    state: EditorialState,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Draft 3 subject lines, ~500-word newsletter, LinkedIn post, and X thread via `gemini-2.5-pro`."""
    cfg = settings or get_settings()
    if not state.get("lead_signal"):
        return {"final_status": "aborted"}

    use_mock = bool(state.get("use_mock_llm") or not cfg.has_gemini)
    revision_notes = state.get("revision_notes", "")

    if use_mock:
        package = _build_offline_writer_package(state)
    else:
        revision_block = (
            f"\n\nMANDATORY REVISION NOTES FROM FACT-CHECKER & EDITOR (FIX EVERY POINT):\n{revision_notes}\n"
            if revision_notes
            else ""
        )
        prompt = (
            "Draft the WattStack B2B intelligence issue using ONLY verified facts from LEAD_SIGNAL, "
            "RADAR_EVENTS, and ENTITY_CONTEXT.\n\n"
            "STRICT DELIVERABLES:\n"
            "1. `subject_lines`: Exactly 3 high-CTR, numbers-first subject lines.\n"
            "2. `preview_text`: 1 crisp 80-130 character Beehiiv email preview teaser (numbers-first, zero AI clichés).\n"
            "3. `newsletter_markdown`: ~500 words in Markdown containing:\n"
            "   - Lead Signal section (blunt institutional thesis + verified figures + clickable source link)\n"
            f"   - Embedded chart reference using exact path: `![Chart Title]({state.get('chart_path', '')})`\n"
            "   - `## Transatlantic Radar` with exactly 5 bullets strictly formatted as:\n"
            "     `- **[US]** — What happened → The numbers → Why it matters ([Source](raw_url))`\n"
            "     `- **[EU]** — What happened → The numbers → Why it matters ([Source](raw_url))`\n"
            "4. `linkedin_post`: 1 sharp LinkedIn post built to accompany the 1200x675 PNG chart.\n"
            "5. `x_thread`: 3-4 concise tweets forming 1 X thread with primary source link.\n\n"
            f"LEAD_SIGNAL:\n{json.dumps(state.get('lead_signal'), indent=2, default=str)}\n\n"
            f"RADAR_EVENTS:\n{json.dumps(state.get('radar_events'), indent=2, default=str)}\n\n"
            f"ENTITY_CONTEXT:\n{json.dumps(state.get('entity_context'), indent=2, default=str)}\n\n"
            f"CHART_DATASET:\n{json.dumps(state.get('chart_dataset'), indent=2, default=str)}"
            f"{revision_block}"
        )
        package = call_gemini_structured(
            model=cfg.gemini_pro_model,
            prompt=prompt,
            response_schema=WriterPackage,
            system_instruction=BRAND_BIBLE_PROMPT,
            temperature=0.25,
            settings=cfg,
        )

    return {
        "subject_lines": package.subject_lines,
        "preview_text": package.preview_text,
        "newsletter_markdown": package.newsletter_markdown,
        "linkedin_post": package.linkedin_post,
        "x_thread": package.x_thread,
    }
