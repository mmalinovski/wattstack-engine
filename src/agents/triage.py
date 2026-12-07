"""Stage 1 (triage.py): Gemini 2.5 Flash triage, translation, fluff removal, metric extraction & scoring."""

from __future__ import annotations

import logging
import re
from typing import Any

from src.agents.state import (
    EditorialState,
    ExtractedHardMetrics,
    TriageBatchResponse,
    TriagedSignalResult,
    call_gemini_structured,
    compact_json,
)
from src.config import Settings, get_settings
from src.db import insert_scored_event

logger = logging.getLogger(__name__)

_PR_FLUFF_MARKERS = (
    "award",
    "holiday schedule",
    "sustainability pledge",
    "earth day",
    "celebrates",
    "named one of",
    "diversity",
    "proud to announce our brand",
)

_MW_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(GW|MW)\b", re.IGNORECASE)
_CAPEX_RE = re.compile(
    r"(?:(\$|€|£)\s*(\d+(?:[.,]\d+)?)\s*(billion|million|bn|mn|B|M)?|"
    r"(\d+(?:[.,]\d+)?)\s*(billion|million|bn|mn)?\s*(USD|EUR|GBP))",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(202[5-9]|203[0-9]|Q[1-4]\s*202\d)\b", re.IGNORECASE)


def _mock_triage_signal(sig: dict[str, Any]) -> TriagedSignalResult:
    """Deterministic offline triage used only when `--test` runs without a live GEMINI_API_KEY."""
    text = f"{sig.get('title', '')} {sig.get('raw_text', '')}"
    lowered = text.lower()

    if any(m in lowered for m in _PR_FLUFF_MARKERS):
        return TriagedSignalResult(
            raw_signal_id=str(sig["id"]),
            is_pr_fluff=True,
            english_summary=str(sig.get("title", "")),
            impact_score=1,
            category="regulatory",
            entities=[],
            metrics=ExtractedHardMetrics(),
        )

    # Extract MW (converting GW -> MW)
    mw_val: float | None = None
    mw_match = _MW_RE.search(text)
    if mw_match:
        num = float(mw_match.group(1).replace(",", ""))
        unit = mw_match.group(2).upper()
        mw_val = num * 1000.0 if unit == "GW" else num

    # Extract CapEx + currency
    capex_val: float | None = None
    currency: str | None = None
    capex_match = _CAPEX_RE.search(text)
    if capex_match:
        if capex_match.group(1):
            sym = capex_match.group(1)
            currency = {"$": "USD", "€": "EUR", "£": "GBP"}[sym]
            num = float(capex_match.group(2).replace(",", ""))
            scale = (capex_match.group(3) or "").lower()
        else:
            num = float(capex_match.group(4).replace(",", ""))
            scale = (capex_match.group(5) or "").lower()
            currency = capex_match.group(6).upper()
        if scale in ("billion", "bn", "b"):
            capex_val = num * 1_000_000_000
        elif scale in ("million", "mn", "m"):
            capex_val = num * 1_000_000
        else:
            capex_val = num

    timeline_match = _YEAR_RE.search(text)
    timeline = timeline_match.group(1) if timeline_match else None

    # Lightweight German/French translation hint if mock signal provides english_translation
    english_summary = str(
        sig.get("mock_english_summary") or sig.get("title") or sig.get("raw_text", "")[:180]
    )

    if any(k in lowered for k in ("co-location", "data center", "rechenzentrum", "centre de données", "hyperscale")):
        category = "data_center_power"
    elif any(k in lowered for k in ("bess", "battery", "batteriespeicher", "storage")):
        category = "bess"
    elif any(k in lowered for k in ("transformer", "switchgear", "vertiv", "eaton", "ge vernova")):
        category = "equipment_oem"
    elif any(k in lowered for k in ("queue", "interconnection", "anschluss", "raccordement", "substation")):
        category = "grid_queue"
    else:
        category = "regulatory"

    # Impact score 1-10 weighted by hard MW, CapEx, and core data-center/queue relevance
    score = 5
    if mw_val and mw_val >= 1000:
        score += 3
    elif mw_val and mw_val >= 300:
        score += 2
    elif mw_val:
        score += 1
    if capex_val and capex_val >= 500_000_000:
        score += 1
    if category in ("data_center_power", "grid_queue"):
        score += 1
    if "mock_impact_score" in sig:
        score = int(sig["mock_impact_score"])
    score = max(1, min(10, score))

    entities = list(sig.get("mock_entities") or [])
    if not entities:
        for candidate in (
            "PJM",
            "FERC",
            "ERCOT",
            "Dominion Energy",
            "Constellation Energy",
            "Vistra Corp",
            "TenneT",
            "BNetzA",
            "EirGrid",
            "NESO",
            "RTE",
            "Vertiv",
            "GE Vernova",
        ):
            if candidate.lower() in lowered:
                entities.append(candidate)

    location = str(sig.get("mock_location") or ("United States" if sig.get("region") == "US" else "European Union"))

    return TriagedSignalResult(
        raw_signal_id=str(sig["id"]),
        is_pr_fluff=False,
        english_summary=english_summary,
        impact_score=score,
        category=category,  # type: ignore[arg-type]
        entities=entities,
        metrics=ExtractedHardMetrics(
            mw=mw_val,
            capex=capex_val,
            currency=currency,
            location=location,
            timeline=timeline,
            raw_quotes=[str(sig.get("raw_text", ""))[:220]],
        ),
    )


def triage_node(
    state: EditorialState,
    *,
    settings: Settings | None = None,
    db_client: Any | None = None,
) -> dict[str, Any]:
    """Triage raw_signals using `gemini-2.5-flash`, drop PR fluff, extract metrics, save `scored_events`."""
    cfg = settings or get_settings()
    raw_signals = state.get("raw_signals", [])
    if not raw_signals:
        return {"scored_events": [], "final_status": "aborted"}

    use_mock = bool(state.get("use_mock_llm") or not cfg.has_gemini)
    dry_run = bool(state.get("dry_run", False))

    if use_mock:
        batch = TriageBatchResponse(events=[_mock_triage_signal(s) for s in raw_signals])
    else:
        all_triaged: list[TriagedSignalResult] = []
        chunk_size = 25
        for start in range(0, len(raw_signals), chunk_size):
            chunk = raw_signals[start : start + chunk_size]
            prompt_payload = [
                {
                    "raw_signal_id": str(s["id"]),
                    "source_name": s.get("source_name"),
                    "region": s.get("region"),
                    "original_language": s.get("original_language", "en"),
                    "raw_url": s.get("raw_url"),
                    "title": str(s.get("title") or "")[:240],
                    "raw_text": str(s.get("raw_text") or "")[:2000],
                }
                for s in chunk
            ]
            prompt = (
                "Triage each raw signal for Megawatt Brief (Transatlantic AI Data Center Power, Grid Queues, BESS).\n"
                "STRICT RULES:\n"
                "1. `english_summary`: Write 1-2 crisp, numbers-first institutional sentences (Entity + Action + Hard Metric). "
                "Translate non-English (`original_language != 'en'`) cleanly into blunt English.\n"
                "2. `is_pr_fluff = true` if the item is generic corporate PR, a static navigation/overview page "
                "(e.g. a generic landing page with no dated announcement), or lacks concrete operational/financial news.\n"
                "3. Extract hard metrics strictly from the text (NEVER invent):\n"
                "   - `mw`: convert GW to MW (e.g. 1.8 GW -> 1800).\n"
                "   - `capex`: raw base numeric amount (e.g. €14.8B -> 14800000000, $640M -> 640000000).\n"
                "   - `currency`: ISO 3-letter code (`USD`, `EUR`, `GBP`).\n"
                "   - `location`: concise grid zone/region (e.g. `PJM (VA/PA)`, `Frankfurt (DE)`, `ERCOT West Texas`).\n"
                "   - `timeline`: delivery year, effective date, or docket ID if stated.\n"
                "   - `raw_quotes`: 1-2 short verbatim snippets supporting the extracted numbers.\n"
                "4. `impact_score` (1-10) for AI Data Center Power:\n"
                "   - 8-10: MUST contain explicit hard numbers (MW/GW, CapEx/currency, tariff rate, or concrete filing date/docket).\n"
                "   - 5-7: Concrete dated regulatory/grid action with partial quantitative detail.\n"
                "   - 1-4: Static overview pages, vague announcements with zero numbers, or low-impact admin notices.\n\n"
                f"RAW_SIGNALS:{compact_json(prompt_payload)}"
            )
            chunk_resp = call_gemini_structured(
                model=cfg.gemini_flash_model,
                prompt=prompt,
                response_schema=TriageBatchResponse,
                system_instruction=(
                    "You are an institutional energy-markets triage analyst. Never hallucinate numbers. "
                    "Output strict JSON matching the schema."
                ),
                temperature=0.0,
                thinking_budget=512,
                settings=cfg,
            )
            all_triaged.extend(chunk_resp.events)
        batch = TriageBatchResponse(events=all_triaged)

    signal_by_id = {str(s["id"]): s for s in raw_signals}
    scored_events: list[dict[str, Any]] = []

    for item in batch.events:
        raw = signal_by_id.get(item.raw_signal_id)
        if not raw:
            continue

        status = "discarded" if item.is_pr_fluff or item.impact_score < 4 else "pending"
        metrics_json = item.metrics.model_dump(mode="json")
        metrics_json["entities"] = item.entities

        event_record: dict[str, Any] = {
            "raw_signal_id": item.raw_signal_id,
            "region": raw.get("region", "US"),
            "source_name": raw.get("source_name", ""),
            "raw_url": raw.get("raw_url", ""),
            "original_language": raw.get("original_language", "en"),
            "title": raw.get("title", ""),
            "raw_text": raw.get("raw_text", ""),
            "english_summary": item.english_summary,
            "impact_score": item.impact_score,
            "category": item.category,
            "metrics_json": metrics_json,
            "status": status,
        }

        if not dry_run and (db_client is not None or cfg.has_supabase):
            try:
                saved = insert_scored_event(
                    raw_signal_id=item.raw_signal_id,
                    english_summary=item.english_summary,
                    impact_score=item.impact_score,
                    category=item.category,
                    metrics_json=metrics_json,
                    status=status,  # type: ignore[arg-type]
                    client=db_client,
                    settings=cfg,
                )
                if saved and saved.get("id"):
                    event_record["id"] = saved["id"]
            except Exception as exc:
                logger.warning("Failed to persist scored_event for %s: %s", item.raw_signal_id, exc)

        if status != "discarded":
            scored_events.append(event_record)

    scored_events.sort(key=lambda e: int(e.get("impact_score", 0)), reverse=True)
    logger.info(
        "Triage kept %d/%d signals (dropped %d PR/low-impact).",
        len(scored_events),
        len(raw_signals),
        len(raw_signals) - len(scored_events),
    )
    return {"scored_events": scored_events}
