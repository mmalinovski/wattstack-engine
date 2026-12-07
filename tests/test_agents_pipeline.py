"""Unit tests for the src/agents/ LangGraph multi-agent editorial pipeline."""

from __future__ import annotations

from typing import Any

from src.agents.chart_maker import render_chart_html
from src.agents.graph import build_editorial_graph, build_mock_test_fixtures
from src.agents.researcher import researcher_node, select_lead_and_transatlantic_radar
from src.agents.state import EditorialState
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
    assert "WATTSTACK" in html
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
