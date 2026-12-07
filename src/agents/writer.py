"""Stage 4 (writer.py): Gemini 2.5 Pro newsletter, subject lines, LinkedIn post & X thread writer."""

from __future__ import annotations

import logging
from typing import Any

from src.agents.state import (
    BRAND_BIBLE_PROMPT,
    EditorialState,
    WriterPackage,
    call_gemini_structured,
    compact_json,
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
        numbers_clause = ", ".join(num_parts) if num_parts else "Terms undisclosed"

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
        def _compact_event(ev: dict[str, Any] | None) -> dict[str, Any]:
            if not ev:
                return {}
            return {
                "raw_signal_id": ev.get("raw_signal_id"),
                "region": ev.get("region"),
                "source_name": ev.get("source_name"),
                "raw_url": ev.get("raw_url"),
                "title": ev.get("title"),
                "english_summary": ev.get("english_summary"),
                "metrics_json": ev.get("metrics_json"),
                "raw_text": str(ev.get("raw_text") or "")[:1800],
            }

        prompt = (
            "Draft the WattStack B2B intelligence issue using ONLY verified facts from LEAD_SIGNAL, "
            "RADAR_EVENTS, and ENTITY_CONTEXT.\n\n"
            "STRICT DELIVERABLES:\n"
            "1. `subject_lines`: Exactly 3 DISTINCT high-CTR, numbers-first subject lines (<= 68 chars each so they never clip on mobile):\n"
            "   - Option 1: Hard capacity/CapEx headline angle\n"
            "   - Option 2: Regulatory/grid bottleneck mechanism angle\n"
            "   - Option 3: Operator/investor bottom-line consequence angle\n"
            "2. `preview_text`: 1 crisp 80-130 character Beehiiv inbox teaser complementing the subject line (numbers-first, zero AI clichés).\n"
            "3. `newsletter_markdown`: Target 400-550 words in crisp Markdown with this EXACT section order:\n"
            "   - `# <Punchy Numbers-First Headline>` (include core entity + verified figure)\n"
            "   - `## Lead Signal` — 3 tight, substantive paragraphs (~220-280 words):\n"
            "     * Paragraph 1 (The Fact): Open immediately with the hardest verified number(s), filing/action, entity, and clickable `[Source](raw_url)`. No warm-up sentences.\n"
            "     * Paragraph 2 (The Mechanism): Explain the concrete physical or financial bottleneck (grid capex, substation congestion, interconnection queue rules, grid-forming BESS inertia, tariff recovery) using ONLY verified facts from LEAD_SIGNAL and ENTITY_CONTEXT. Never invent numbers.\n"
            "     * Paragraph 3 (The Bottom Line): 1-2 blunt sentences on what this shifts for hyperscalers, utilities, or BESS developers.\n"
            f"   - Embedded chart on its own line: `![Chart Title]({state.get('chart_path', '')})`\n"
            "   - `## Transatlantic Radar` (EXACT SPELLING REQUIRED — never misspell 'Transatlantic') with 5 bullets strictly formatted as:\n"
            "     `- **[US]** — What happened → **Hard metric / figure** → Blunt operational or capital takeaway ([Source](raw_url))`\n"
            "     `- **[EU]** — What happened → **Hard metric / figure** → Blunt operational or capital takeaway ([Source](raw_url))`\n"
            "     * CRITICAL RULE FOR THE MIDDLE `→ The numbers →` SLOT: It MUST contain concrete verified digits/metrics from that event "
            "(e.g., `EUR 14.8B capex`, `GBP 9B savings; 2 BESS + 6 synchronous condensers`, `1,800 MW / $2.4B through 2028`, or docket/date). "
            "NEVER put vague non-numbers like `Impacts incoming data centers` or `Covers market rules` in the middle slot. "
            "If an event genuinely has zero numbers in its raw text, write `Terms undisclosed` — never invent figures.\n"
            "4. `linkedin_post`: 1 high-engagement institutional LinkedIn post (120-180 words) built to accompany the 1200x675 PNG chart:\n"
            "   - Lines 1-2: Scroll-stopping numbers-first hook visible above the '...see more' fold.\n"
            "   - Body: 3-5 tight verified bullets comparing US vs EU grid/BESS data.\n"
            "   - Close: 1 blunt institutional takeaway + clean CTA (`Primary filings tracked weekly in WattStack.`). Zero hashtag spam.\n"
            "5. `x_thread`: 3-4 sharp tweets (<= 255 chars each):\n"
            "   - Tweet 1: Sharpest single verified figure + `[Chart]` cue — NO external URL in Tweet 1 (to protect reach).\n"
            "   - Tweets 2-3: Crisp US vs EU numbers breakdown.\n"
            "   - Final tweet: Primary source URL + 1-line WattStack CTA.\n\n"
            "GOLD-STANDARD STYLE EXAMPLE (FOR VOICE & STRUCTURE ONLY — NEVER COPY ANY FACTS, ENTITIES, OR NUMBERS FROM THIS EXAMPLE):\n"
            "```\n"
            "# TenneT Commits €14.8B to Grid Expansion as European High-Voltage Backlogs Bite\n\n"
            "## Lead Signal\n"
            "TenneT deployed €14.8 billion in grid capital expenditure across Germany and the Netherlands, "
            "pushing transmission investment to a new annual ceiling as industrial and compute loads compete for substation headroom ([Source](https://example.invalid/tennet)).\n\n"
            "The spend concentrates on high-voltage onshore corridors and offshore links where congestion curtailment has eroded dispatch margins. "
            "For data center developers siting in Frankfurt and Amsterdam, balance-sheet scale at the TSO level matters less than delivery sequencing: "
            "capital budgets clear approvals years before HVDC converters and 380 kV substations energize.\n\n"
            "Bottom line: European TSOs are no longer capital-constrained — they are supply-chain and permitting constrained, keeping firm megawatts scarce through decade-end.\n\n"
            "![Transatlantic Grid Capex](chart.png)\n\n"
            "## Transatlantic Radar\n"
            "- **[US]** — PJM cleared capacity auction prices at record levels → **$269.92/MW-day for 2025/2026** → Reprices behind-the-meter nuclear and gas co-location across Northern Virginia ([Source](https://example.invalid/pjm))\n"
            "- **[EU]** — NESO contracted grid-forming storage and stability assets → **£9 billion consumer savings; 2 BESS + 6 synchronous condensers** → Validates grid-forming inverters as direct replacements for retired thermal inertia ([Source](https://example.invalid/neso))\n"
            "```\n\n"
            f"LEAD_SIGNAL:{compact_json(_compact_event(state.get('lead_signal')))}\n"
            f"RADAR_EVENTS:{compact_json([_compact_event(ev) for ev in (state.get('radar_events') or [])])}\n"
            f"ENTITY_CONTEXT:{compact_json(state.get('entity_context') or [])}\n"
            f"CHART_DATASET:{compact_json(state.get('chart_dataset') or {})}"
            f"{revision_block}"
        )
        package = call_gemini_structured(
            model=cfg.gemini_pro_model,
            prompt=prompt,
            response_schema=WriterPackage,
            system_instruction=BRAND_BIBLE_PROMPT,
            temperature=0.25,
            thinking_budget=1024,
            settings=cfg,
        )

    return {
        "subject_lines": package.subject_lines,
        "preview_text": package.preview_text,
        "newsletter_markdown": package.newsletter_markdown,
        "linkedin_post": package.linkedin_post,
        "x_thread": package.x_thread,
    }
