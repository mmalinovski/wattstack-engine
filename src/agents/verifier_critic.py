"""Stage 5 (verifier_critic.py): Fact-Checker + Brand Bible Editor with revision routing (max 3 loops)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from src.agents.state import (
    BRAND_BIBLE_PROMPT,
    EditorialState,
    VerifierCriticResult,
    call_gemini_structured,
    compact_json,
    find_cliche_violations,
)
from src.config import Settings, get_settings

logger = logging.getLogger(__name__)

_MW_RE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(GW|MW|MWh|GWh)\b", re.IGNORECASE)
_CURRENCY_RE = re.compile(
    r"(?:[$€£]\s*\d+(?:[.,]\d+)?(?:\s*(?:billion|million|bn|mn))?"
    r"|\b\d+(?:[.,]\d+)?\s*(?:USD|EUR|GBP)\b)",
    re.IGNORECASE,
)
_YEAR_DATE_RE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|20\d{2})\b")
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\((https?://[^)\s]+)\)")
_RADAR_LINE_RE = re.compile(
    r"^\s*-\s+\*\*\[(US|EU)\]\*\*\s+—\s*(.+?)\s*→\s*(.+?)\s*→\s*(.+)$",
    re.MULTILINE,
)
_RADAR_HEADING_RE = re.compile(r"^##\s+Transatlantic Radar\s*$", re.MULTILINE)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).lower().replace(",", "")


def _build_ground_truth_corpus(
    raw_signals: list[dict[str, Any]],
    entity_context: list[dict[str, Any]],
) -> tuple[str, set[str]]:
    parts: list[str] = []
    valid_urls: set[str] = set()
    for sig in raw_signals:
        url = str(sig.get("raw_url", "")).strip()
        if url:
            valid_urls.add(url)
        parts.append(str(sig.get("title", "")))
        parts.append(str(sig.get("raw_text", "")))
        parts.append(str(sig.get("mock_english_summary", "")))
        # Also allow converted MW <-> GW equivalence from raw text
        for num_str, unit in _MW_RE.findall(f"{sig.get('title', '')} {sig.get('raw_text', '')}"):
            val = float(num_str.replace(",", ""))
            if unit.upper() == "GW":
                parts.append(f"{val * 1000:g} MW {int(val * 1000):,} MW")
            elif unit.upper() == "MW" and val >= 1000:
                parts.append(f"{val / 1000:g} GW")
    for ent in entity_context:
        parts.append(str(ent.get("name", "")))
        parts.append(json.dumps(ent.get("notes_history", []), default=str))
    return _norm(" ".join(parts)), valid_urls


def deterministic_fact_and_format_audit(state: EditorialState) -> dict[str, Any]:
    """Run deterministic Fact-Check + Brand Bible + Structural format checks."""
    raw_signals = state.get("raw_signals", [])
    entity_context = state.get("entity_context", [])
    newsletter = state.get("newsletter_markdown", "")
    subjects = state.get("subject_lines", [])
    linkedin = state.get("linkedin_post", "")
    x_thread = state.get("x_thread", [])

    all_copy = "\n".join([*subjects, newsletter, linkedin, *x_thread])
    corpus_norm, valid_urls = _build_ground_truth_corpus(raw_signals, entity_context)

    unsupported: list[str] = []

    # 1. Cross-check MW/GW/MWh figures
    for match in _MW_RE.finditer(all_copy):
        token = match.group(0)
        if _norm(token) not in corpus_norm:
            unsupported.append(f"Unsupported capacity figure: '{token}'")

    # 2. Cross-check currency figures
    for match in _CURRENCY_RE.finditer(all_copy):
        token = match.group(0)
        num_core = re.findall(r"\d+(?:[.,]\d+)?", token)
        if _norm(token) not in corpus_norm and not (
            num_core and all(n.replace(",", "") in corpus_norm for n in num_core)
        ):
            unsupported.append(f"Unsupported currency amount: '{token}'")

    # 3. Cross-check years/dates
    for match in _YEAR_DATE_RE.finditer(all_copy):
        token = match.group(0)
        if token not in corpus_norm:
            unsupported.append(f"Unsupported date/year: '{token}'")

    # 4. Cross-check clickable URLs trace back to raw_signals.raw_url
    found_urls = _MD_LINK_RE.findall(newsletter)
    for url in found_urls:
        if url not in valid_urls:
            unsupported.append(f"Untraced source link URL: '{url}'")

    # 5. Brand Bible banned AI clichés
    cliches = find_cliche_violations(all_copy)

    # 6. Structural format checks
    format_issues: list[str] = []
    if len(subjects) != 3:
        format_issues.append(f"Expected exactly 3 subject lines, got {len(subjects)}.")
    radar_matches = list(_RADAR_LINE_RE.finditer(newsletter))
    expected_radar = min(5, len(state.get("radar_events", [])))
    if expected_radar > 0 and not _RADAR_HEADING_RE.search(newsletter):
        format_issues.append(
            "Newsletter markdown must contain the exact heading `## Transatlantic Radar` (check spelling)."
        )
    if len(radar_matches) < expected_radar:
        format_issues.append(
            f"Expected {expected_radar} Radar bullets in '[US/EU] — What happened → The numbers → Why it matters' format, found {len(radar_matches)}."
        )
    for idx, match in enumerate(radar_matches, start=1):
        numbers_slot = match.group(3).strip()
        if not re.search(r"\d", numbers_slot) and "undisclosed" not in numbers_slot.lower():
            format_issues.append(
                f"Radar bullet #{idx} middle slot ('{numbers_slot}') must contain a concrete figure/number or 'Terms undisclosed'."
            )
    lead_url = str((state.get("lead_signal") or {}).get("raw_url", "")).strip()
    radar_event_urls = {str(ev.get("raw_url", "")).strip() for ev in (state.get("radar_events") or [])}
    if (
        lead_url
        and lead_url not in radar_event_urls
        and any(lead_url in m.group(0) for m in radar_matches)
    ):
        format_issues.append(
            "Do not duplicate the Lead Signal inside `## Transatlantic Radar`; cover only the distinct RADAR_EVENTS."
        )
    word_count = len(re.findall(r"\b\w+\b", newsletter))
    if expected_radar >= 3 and word_count < 180:
        format_issues.append(
            f"Newsletter draft is too thin ({word_count} words); expand Lead Signal to 2-3 substantive paragraphs (~400-550 words total)."
        )
    if state.get("chart_path") and "![" not in newsletter:
        format_issues.append("Newsletter markdown is missing the embedded chart reference.")
    if not found_urls:
        format_issues.append("Newsletter markdown has no clickable source links.")

    return {
        "unsupported_claims": unsupported,
        "cliche_violations": cliches,
        "format_issues": format_issues,
        "fact_check_passed": len(unsupported) == 0,
    }


def verifier_critic_node(
    state: EditorialState,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Fact-Checker + Brand Bible Editor node (routes back to writer if failed or score < 9)."""
    cfg = settings or get_settings()
    audit = deterministic_fact_and_format_audit(state)
    use_mock = bool(state.get("use_mock_llm") or not cfg.has_gemini)

    has_deterministic_failure = bool(
        (not audit["fact_check_passed"]) or audit["cliche_violations"] or audit["format_issues"]
    )
    current_revisions = int(state.get("revision_count", 0))
    max_revisions = int(state.get("max_revisions", 3))

    if use_mock or (has_deterministic_failure and current_revisions + 1 < max_revisions):
        if not use_mock and has_deterministic_failure:
            logger.info(
                "Deterministic QA caught violations before LLM verifier; fast-routing directly back to writer."
            )
        score = 9.5
        if audit["cliche_violations"]:
            score -= 2.5 * len(audit["cliche_violations"])
        if audit["format_issues"]:
            score -= 1.0 * len(audit["format_issues"])
        if audit["unsupported_claims"]:
            score -= 2.0 * len(audit["unsupported_claims"])
        score = max(1.0, min(10.0, round(score, 1)))

        llm_verdict = VerifierCriticResult(
            fact_check_passed=bool(audit["fact_check_passed"]),
            unsupported_claims=list(audit["unsupported_claims"]),
            editor_score=score,
            brand_bible_notes=list(audit["format_issues"]),
            revision_notes="; ".join(
                [*audit["unsupported_claims"], *audit["cliche_violations"], *audit["format_issues"]]
            ),
        )
    else:
        featured_ids = {
            str(ev.get("raw_signal_id"))
            for ev in [
                *([state["lead_signal"]] if state.get("lead_signal") else []),
                *(state.get("radar_events") or []),
            ]
            if ev.get("raw_signal_id")
        }
        scoped_signals = [
            {
                "id": str(s.get("id", "")),
                "source_name": s.get("source_name"),
                "region": s.get("region"),
                "raw_url": s.get("raw_url"),
                "title": s.get("title"),
                "raw_text": str(s.get("raw_text") or "")[:2000],
            }
            for s in state.get("raw_signals", [])
            if not featured_ids or str(s.get("id", "")) in featured_ids
        ]
        prompt = (
            "You are Megawatt Brief's combined Fact-Checker & Senior Editor.\n"
            "1. FACT-CHECK: Cross-check EVERY number, MW figure, currency amount, date, entity, and URL "
            "in the draft against RAW_SIGNALS and ENTITY_CONTEXT. Set `fact_check_passed=false` if ANY claim is unsupported.\n"
            "2. EDITOR SCORE (1-10): Score strictly on Stratechery x SemiAnalysis narrative quality (score < 9 if it reads like a dry press-release summary):\n"
            "   - Thesis Headline frames tension/paradox (not a flat 'Company Announces X' press release).\n"
            "   - Lead Signal tells a cohesive 3-4 paragraph STORY (~280-360 words): opens with a sharp paradox + verified number, weaves in 1-2 related filings to show a bigger pattern, uses punchy sentence rhythm, and explicitly calls out winners vs. losers.\n"
            "   - Exact heading `## Transatlantic Radar` (never misspelled) covering ONLY distinct RADAR_EVENTS (never duplicate LEAD_SIGNAL).\n"
            "   - Every Radar bullet's middle `→ The numbers →` slot contains concrete digits/dates or `Terms undisclosed` (never vague filler).\n"
            "   - Subject lines offer 3 distinct angles (<= 68 chars); LinkedIn post has a sharp paradox hook; X thread tweet #1 has NO external link.\n"
            "   - Zero banned clichés or corporate consulting filler.\n"
            "3. If `fact_check_passed=false` or `editor_score < 9`, provide exact, actionable `revision_notes`.\n\n"
            f"DETERMINISTIC_AUDIT:{compact_json(audit)}\n"
            f"SUBJECT_LINES:{compact_json(state.get('subject_lines'))}\n"
            f"NEWSLETTER_MARKDOWN:\n{state.get('newsletter_markdown', '')}\n\n"
            f"LINKEDIN_POST:\n{state.get('linkedin_post', '')}\n\n"
            f"X_THREAD:{compact_json(state.get('x_thread'))}\n"
            f"RAW_SIGNALS:{compact_json(scoped_signals)}\n"
            f"ENTITY_CONTEXT:{compact_json(state.get('entity_context') or [])}"
        )
        llm_verdict = call_gemini_structured(
            model=cfg.gemini_pro_model,
            prompt=prompt,
            response_schema=VerifierCriticResult,
            system_instruction=BRAND_BIBLE_PROMPT,
            temperature=0.0,
            thinking_budget=512,
            settings=cfg,
        )

    all_unsupported = list(dict.fromkeys([*audit["unsupported_claims"], *llm_verdict.unsupported_claims]))
    cliches = list(audit["cliche_violations"])
    fact_passed = bool(audit["fact_check_passed"] and llm_verdict.fact_check_passed and not all_unsupported)

    # Cap score below 9 whenever deterministic Brand Bible clichés or format violations exist
    editor_score = float(llm_verdict.editor_score)
    if cliches or audit["format_issues"] or not fact_passed:
        editor_score = min(editor_score, 8.0)

    needs_revision = (not fact_passed) or (editor_score < 9.0)

    revision_parts: list[str] = []
    if all_unsupported:
        revision_parts.append("Fix unsupported claims: " + "; ".join(all_unsupported))
    if cliches:
        revision_parts.append("Remove banned AI clichés: " + ", ".join(cliches))
    if audit["format_issues"]:
        revision_parts.append("Fix format issues: " + "; ".join(audit["format_issues"]))
    if llm_verdict.revision_notes and llm_verdict.revision_notes not in " ".join(revision_parts):
        revision_parts.append(llm_verdict.revision_notes)

    next_revision_count = current_revisions + (1 if needs_revision else 0)
    final_status = (
        "approved_ready"
        if not needs_revision
        else ("needs_human_review" if next_revision_count >= max_revisions else "needs_human_review")
    )

    return {
        "fact_check_passed": fact_passed,
        "unsupported_claims": all_unsupported,
        "editor_score": editor_score,
        "brand_bible_violations": cliches,
        "revision_notes": "\n".join(revision_parts),
        "revision_count": next_revision_count,
        "final_status": final_status,
    }
