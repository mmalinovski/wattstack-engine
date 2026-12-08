"""Unit tests for the src/agents/ LangGraph multi-agent editorial pipeline."""

from __future__ import annotations

from typing import Any

from src.agents.chart_maker import render_chart_html, sanitize_chart_spec
from src.agents.graph import build_editorial_graph, build_mock_test_fixtures
from src.agents.researcher import (
    _is_chart_spec_sane,
    researcher_node,
    select_lead_and_transatlantic_radar,
)
from src.agents.state import ChartDatasetItem, ChartSpecPayload, EditorialState
from src.agents.triage import triage_node
from src.agents.verifier_critic import verifier_critic_node
from src.agents.writer import writer_node


def test_triage_drops_pr_fluff_and_extracts_hard_metrics() -> None:
    signals, _ = build_mock_test_fixtures()
    out = triage_node({"raw_signals": signals, "dry_run": True, "use_mock_llm": True})
    scored = out["scored_events"]

    # 8 input signals -> 1 PR fluff dropped -> 7 retained
    assert len(scored) == 7
    assert all(ev["raw_signal_id"] != "sig-fluff-001" for ev in scored)

    top = scored[0]
    assert top["raw_signal_id"] == "sig-us-001"
    assert top["impact_score"] == 10
    assert top["metrics_json"]["mw"] == 1800.0
    assert top["metrics_json"]["currency"] == "USD"
    assert top["metrics_json"]["capex"] == 2_400_000_000.0


def test_researcher_selects_lead_and_3_us_2_eu_radar() -> None:
    signals, entities = build_mock_test_fixtures()
    triaged = triage_node({"raw_signals": signals, "dry_run": True, "use_mock_llm": True})
    lead, radar = select_lead_and_transatlantic_radar(triaged["scored_events"])

    assert lead["raw_signal_id"] == "sig-us-001"
    assert len(radar) == 5
    us_count = sum(1 for ev in radar if ev["region"] == "US")
    eu_count = sum(1 for ev in radar if ev["region"] == "EU")
    assert us_count == 3
    assert eu_count == 2

    res = researcher_node(
        {
            "scored_events": triaged["scored_events"],
            "mock_entities": entities,
            "dry_run": True,
            "use_mock_llm": True,
        }
    )
    assert len(res["entity_context"]) >= 2
    assert res["chart_dataset"]["labels"]
    assert res["chart_dataset"]["source_attribution"]


def test_chart_html_contains_required_dark_slate_palette_and_watermark() -> None:
    html = render_chart_html(
        {
            "chart_type": "horizontalBar",
            "title": "Transatlantic AI Power",
            "subtitle": "MW tracked",
            "y_axis_label": "Project",
            "x_axis_label": "MW",
            "labels": ["PJM", "TenneT"],
            "datasets": [
                {"label": "US", "data": [1800, 0], "color": "amber"},
                {"label": "EU", "data": [0, 920], "color": "ice_blue"},
            ],
            "source_attribution": "FERC, TenneT",
            "value_suffix": " MW",
        }
    )
    assert "#0F172A" in html
    assert "#F59E0B" in html
    assert "#38BDF8" in html
    assert "MEGAWATT BRIEF" in html
    assert "FERC, TenneT" in html


def test_verifier_critic_flags_hallucinated_numbers_and_cliches() -> None:
    signals, entities = build_mock_test_fixtures()
    triaged = triage_node({"raw_signals": signals, "dry_run": True, "use_mock_llm": True})
    researched = researcher_node(
        {
            "scored_events": triaged["scored_events"],
            "mock_entities": entities,
            "dry_run": True,
            "use_mock_llm": True,
        }
    )
    bad_state: EditorialState = {
        "raw_signals": signals,
        "entity_context": researched["entity_context"],
        "lead_signal": researched["lead_signal"],
        "radar_events": researched["radar_events"],
        "chart_path": "output/charts/test.png",
        "use_mock_llm": True,
        "revision_count": 0,
        "max_revisions": 3,
        "subject_lines": ["Only one subject line"],
        "newsletter_markdown": (
            "In today's rapidly evolving landscape, it is crucial to delve into 9999 MW "
            "at $88 billion from [Fake](https://fake.invalid/no)."
        ),
        "linkedin_post": "This game-changer underscores everything.",
        "x_thread": ["1/ Navigate the 9999 MW queue."],
    }

    verdict = verifier_critic_node(bad_state)
    assert verdict["fact_check_passed"] is False
    assert verdict["editor_score"] < 9.0
    assert len(verdict["unsupported_claims"]) >= 3
    assert "delve" in verdict["brand_bible_violations"]
    assert "landscape" in verdict["brand_bible_violations"]
    assert verdict["revision_count"] == 1


def test_compiled_graph_loops_up_to_3_revisions_and_clean_draft_passes(monkeypatch) -> None:
    signals, entities = build_mock_test_fixtures()

    # Stub chart_maker_node so unit test runs instantly without launching Chromium
    monkeypatch.setattr(
        "src.agents.graph.chart_maker_node",
        lambda state, settings=None: {"chart_path": "output/charts/unit-test-chart.png"},
    )

    graph = build_editorial_graph()
    result = graph.invoke(
        {
            "raw_signals": signals,
            "mock_entities": entities,
            "dry_run": True,
            "use_mock_llm": True,
            "revision_count": 0,
            "max_revisions": 3,
        }
    )

    assert result["fact_check_passed"] is True
    assert result["editor_score"] >= 9.0
    assert result["brand_bible_violations"] == []
    assert len(result["subject_lines"]) == 3
    assert result["preview_text"]
    assert len(result["radar_events"]) == 5
    assert "![Transatlantic AI Power" in result["newsletter_markdown"]

    # Also verify max 3 revision loop cap when writer keeps emitting a cliché
    calls: dict[str, int] = {"writer": 0}

    def _always_cliche_writer(state: EditorialState, settings: Any = None) -> dict[str, Any]:
        calls["writer"] += 1
        out = writer_node(state, settings=settings)
        out["newsletter_markdown"] = out["newsletter_markdown"] + "\nThis game-changer is crucial."
        return out

    monkeypatch.setattr("src.agents.graph.writer_node", _always_cliche_writer)
    capped_graph = build_editorial_graph()
    capped = capped_graph.invoke(
        {
            "raw_signals": signals,
            "mock_entities": entities,
            "dry_run": True,
            "use_mock_llm": True,
            "revision_count": 0,
            "max_revisions": 3,
        }
    )
    assert calls["writer"] == 3  # max 3 writer->verifier loops
    assert capped["revision_count"] == 3
    assert capped["editor_score"] < 9.0


def test_researcher_prioritizes_hard_numbers_and_caps_source_repetition() -> None:
    events = [
        {
            "raw_signal_id": "ercot-stub-1",
            "region": "US",
            "source_name": "ercot_queue",
            "impact_score": 9,
            "english_summary": "ERCOT updated large load integration page.",
            "metrics_json": {},
        },
        {
            "raw_signal_id": "ercot-stub-2",
            "region": "US",
            "source_name": "ercot_queue",
            "impact_score": 9,
            "english_summary": "ERCOT issued RFI on data centers.",
            "metrics_json": {},
        },
        {
            "raw_signal_id": "ercot-stub-3",
            "region": "US",
            "source_name": "ercot_queue",
            "impact_score": 8,
            "english_summary": "ERCOT posted BESS rules page.",
            "metrics_json": {},
        },
        {
            "raw_signal_id": "ferc-hard-1",
            "region": "US",
            "source_name": "ferc_filings",
            "impact_score": 8,
            "english_summary": "FERC approved 1,200 MW transmission upgrade.",
            "metrics_json": {"mw": 1200.0},
        },
        {
            "raw_signal_id": "tennet-hard-1",
            "region": "EU",
            "source_name": "tennet_tso",
            "impact_score": 9,
            "english_summary": "TenneT committed EUR 14.8 billion in grid capex.",
            "metrics_json": {"capex": 14_800_000_000.0, "currency": "EUR"},
        },
        {
            "raw_signal_id": "neso-hard-1",
            "region": "EU",
            "source_name": "neso_uk",
            "impact_score": 8,
            "english_summary": "NESO awarded GBP 9 billion stability contracts.",
            "metrics_json": {"capex": 9_000_000_000.0, "currency": "GBP"},
        },
        {
            "raw_signal_id": "rte-hard-1",
            "region": "EU",
            "source_name": "rte_france",
            "impact_score": 8,
            "english_summary": "RTE scheduled 600 MW substation upgrade in Marseille.",
            "metrics_json": {"mw": 600.0},
        },
    ]

    lead, radar = select_lead_and_transatlantic_radar(events)

    # Hard-number TenneT event (score 9 + capex) beats number-less ERCOT stub (score 9, no metrics)
    assert lead["raw_signal_id"] == "tennet-hard-1"
    assert len(radar) == 5
    # ERCOT capped at <= 2 in Radar so FERC gets included instead of 3 ERCOT stubs
    ercot_in_radar = [ev for ev in radar if ev["source_name"] == "ercot_queue"]
    assert len(ercot_in_radar) <= 2
    assert any(ev["raw_signal_id"] == "ferc-hard-1" for ev in radar)


def test_verifier_catches_misspelled_radar_heading_hollow_metrics_and_new_filler() -> None:
    signals, entities = build_mock_test_fixtures()
    triaged = triage_node({"raw_signals": signals, "dry_run": True, "use_mock_llm": True})
    researched = researcher_node(
        {
            "scored_events": triaged["scored_events"],
            "mock_entities": entities,
            "dry_run": True,
            "use_mock_llm": True,
        }
    )
    url = signals[0]["raw_url"]
    bad_state: EditorialState = {
        "raw_signals": signals,
        "entity_context": researched["entity_context"],
        "lead_signal": researched["lead_signal"],
        "radar_events": researched["radar_events"],
        "chart_path": "output/charts/test.png",
        "use_mock_llm": True,
        "revision_count": 0,
        "max_revisions": 3,
        "subject_lines": ["Sub 1", "Sub 2", "Sub 3"],
        "newsletter_markdown": (
            "# Short Stub\n\n"
            "Unprecedented demand creates heightened regulatory pressure.\n\n"
            "![Chart](output/charts/test.png)\n\n"
            "## Transantile Radar\n"
            f"- **[US]** — ERCOT updated guidelines → Impacts incoming data centers → Tightens rules ([Source]({url}))\n"
            f"- **[US]** — FERC filing → Covers market rules → Shifts siting ([Source]({url}))\n"
            f"- **[US]** — PJM queue → 1,800 MW → Tightens grid ([Source]({url}))\n"
            f"- **[EU]** — TenneT spend → €1.2 billion → Expands grid ([Source]({url}))\n"
            f"- **[EU]** — NESO update → Terms undisclosed → Adds inertia ([Source]({url}))\n"
        ),
        "linkedin_post": "Short post.",
        "x_thread": ["1/ Short", "2/ Thread"],
    }

    verdict = verifier_critic_node(bad_state)
    assert verdict["editor_score"] < 9.0
    assert "unprecedented" in verdict["brand_bible_violations"]
    assert "heightened regulatory" in verdict["brand_bible_violations"]
    notes = verdict["revision_notes"]
    assert "## Transatlantic Radar" in notes
    assert "Impacts incoming data centers" in notes
    assert "too thin" in notes


def test_chart_sanitizer_and_mixed_unit_guardrail() -> None:
    # Mixed-unit bug (2,000 MW vs 14,800,000,000 EUR) must be rejected by _is_chart_spec_sane
    broken = ChartSpecPayload(
        chart_type="horizontalBar",
        title="Broken Mixed Unit Chart",
        subtitle="Bad scale",
        y_axis_label="Operator",
        x_axis_label="Value",
        labels=["TenneT Offshore", "TenneT Capex"],
        datasets=[ChartDatasetItem(label="EU", data=[2000, 14_800_000_000], color="ice_blue")],
        source_attribution="TenneT",
    )
    assert _is_chart_spec_sane(broken) is False

    # Raw unscaled billions should auto-scale cleanly to compact billions with word-boundary labels
    sanitized = sanitize_chart_spec(
        {
            "chart_type": "horizontalBar",
            "title": "EU Grid Capex",
            "subtitle": "Billions",
            "y_axis_label": "Operator",
            "x_axis_label": "Value",
            "labels": ["TenneT Grid Investments Europe Long Name", "NESO Grid Stability"],
            "datasets": [{"label": "EU", "data": [14_800_000_000, 9_000_000_000], "color": "ice_blue"}],
            "source_attribution": "TenneT, NESO",
            "value_suffix": "",
        }
    )
    assert sanitized["datasets"][0]["data"] == [14.8, 9.0]
    assert sanitized["value_suffix"] == "B"
    assert sanitized["x_axis_label"] == "Value (Billions)"
    assert len(sanitized["labels"][0]) <= 28


def test_chart_maker_skips_rendering_empty_chart() -> None:
    from src.agents.chart_maker import chart_maker_node

    out = chart_maker_node(
        {
            "chart_dataset": {
                "labels": [],
                "datasets": [{"label": "US", "data": [], "color": "amber"}],
            }
        }
    )
    assert out == {"chart_path": ""}
