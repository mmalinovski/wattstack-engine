"""Stage 6 (graph.py): Compiled LangGraph StateGraph + `python -m src.agents.graph --test` CLI.

Pipeline topology:
    START -> triage -> researcher -> chart_maker -> writer -> verifier_critic
                                                       ^            |
                                                       |__(revise)__|  (max 3 loops if failed or score < 9)
                                                                    v
                                                                   END
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from rich.console import Console
from rich.panel import Panel

from src.agents.chart_maker import chart_maker_node
from src.agents.researcher import researcher_node
from src.agents.state import EditorialState
from src.agents.triage import triage_node
from src.agents.verifier_critic import verifier_critic_node
from src.agents.writer import writer_node
from src.config import Settings, get_settings

logger = logging.getLogger(__name__)


def _route_after_triage(state: EditorialState) -> Literal["researcher", "end"]:
    scored = state.get("scored_events") or []
    if len(scored) < 2:
        logger.warning(
            "Only %d qualifying signal(s) survived triage (minimum 2 required for an issue); aborting editorial run.",
            len(scored),
        )
        return "end"
    return "researcher"


def _route_after_verifier(state: EditorialState) -> Literal["writer", "end"]:
    passed = bool(state.get("fact_check_passed", False))
    score = float(state.get("editor_score", 0.0))
    revisions = int(state.get("revision_count", 0))
    max_revisions = int(state.get("max_revisions", 3))

    if passed and score >= 9.0:
        return "end"
    if revisions < max_revisions:
        logger.info(
            "Verifier routed back to writer (revision %d/%d, fact_check=%s, score=%.1f)",
            revisions,
            max_revisions,
            passed,
            score,
        )
        return "writer"
    logger.warning("Max editorial revision loops (%d) reached; exiting for human review.", max_revisions)
    return "end"


def build_editorial_graph(
    *,
    settings: Settings | None = None,
    db_client: Any | None = None,
):
    """Build and compile WattStack's multi-agent LangGraph StateGraph."""
    cfg = settings or get_settings()

    graph = StateGraph(EditorialState)
    graph.add_node("triage", lambda s: triage_node(s, settings=cfg, db_client=db_client))
    graph.add_node("researcher", lambda s: researcher_node(s, settings=cfg, db_client=db_client))
    graph.add_node("chart_maker", lambda s: chart_maker_node(s, settings=cfg))
    graph.add_node("writer", lambda s: writer_node(s, settings=cfg))
    graph.add_node("verifier_critic", lambda s: verifier_critic_node(s, settings=cfg))

    graph.add_edge(START, "triage")
    graph.add_conditional_edges(
        "triage",
        _route_after_triage,
        {"researcher": "researcher", "end": END},
    )
    graph.add_edge("researcher", "chart_maker")
    graph.add_edge("chart_maker", "writer")
    graph.add_edge("writer", "verifier_critic")
    graph.add_conditional_edges(
        "verifier_critic",
        _route_after_verifier,
        {"writer": "writer", "end": END},
    )

    return graph.compile()


def run_editorial_graph(
    raw_signals: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    use_mock_llm: bool = False,
    mock_entities: list[dict[str, Any]] | None = None,
    chart_output_path: str | None = None,
    max_revisions: int = 3,
    settings: Settings | None = None,
    db_client: Any | None = None,
) -> EditorialState:
    """Invoke the compiled editorial StateGraph and return the final state."""
    cfg = settings or get_settings()
    compiled = build_editorial_graph(settings=cfg, db_client=db_client)
    initial_state: EditorialState = {
        "raw_signals": raw_signals,
        "dry_run": dry_run,
        "use_mock_llm": use_mock_llm,
        "revision_count": 0,
        "max_revisions": max_revisions,
    }
    if mock_entities is not None:
        initial_state["mock_entities"] = mock_entities
    if chart_output_path:
        initial_state["chart_output_path"] = chart_output_path

    return compiled.invoke(initial_state)


def build_mock_test_fixtures() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Realistic Transatlantic US + EU mock `raw_signals` (incl. DE/FR & PR fluff) + `entities`."""
    raw_signals: list[dict[str, Any]] = [
        {
            "id": "sig-us-001",
            "source_name": "ferc_rss",
            "region": "US",
            "original_language": "en",
            "raw_url": "https://www.ferc.gov/dockets/EL25-49-pjm-colocation",
            "title": "FERC Directs PJM to Establish 1,800 MW Co-Located Large Load Tariff",
            "raw_text": (
                "On 2026-11-18, FERC issued Order EL25-49 directing PJM Interconnection to file "
                "a standardized co-location tariff covering 1,800 MW of nuclear-adjacent data center "
                "load in Northern Virginia and Pennsylvania, backed by $2.4 billion in network upgrades "
                "targeted for 2028 commercial operation."
            ),
            "mock_english_summary": (
                "FERC ordered PJM to formalize a co-location tariff for 1,800 MW of nuclear-adjacent "
                "data center load backed by $2.4 billion in transmission upgrades through 2028."
            ),
            "mock_impact_score": 10,
            "mock_location": "PJM (VA/PA)",
            "mock_entities": ["FERC", "PJM", "Constellation Energy"],
        },
        {
            "id": "sig-us-002",
            "source_name": "sec_edgar_filings",
            "region": "US",
            "original_language": "en",
            "raw_url": "https://www.sec.gov/Archives/edgar/data/715957/dominion-10q-2026.htm",
            "title": "Dominion Energy 10-Q: Virginia Data Center Contracted Capacity Jumps 1,450 MW",
            "raw_text": (
                "Dominion Energy disclosed in its Q3 2026 Form 10-Q that contracted Northern Virginia "
                "data center demand increased by 1,450 MW sequentially, lifting 500 kV transmission "
                "capex to $1.9 billion through 2029."
            ),
            "mock_english_summary": (
                "Dominion Energy added 1,450 MW of contracted Northern Virginia data center load in Q3 2026 "
                "and lifted 500 kV transmission capex to $1.9 billion through 2029."
            ),
            "mock_impact_score": 9,
            "mock_location": "Northern Virginia",
            "mock_entities": ["Dominion Energy"],
        },
        {
            "id": "sig-us-003",
            "source_name": "ercot_firecrawl",
            "region": "US",
            "original_language": "en",
            "raw_url": "https://www.ercot.com/news/release/2026-11-large-load-bess",
            "title": "ERCOT Approves 1,100 MW Co-Located BESS + AI Campus Cluster in West Texas",
            "raw_text": (
                "ERCOT cleared interconnection agreements for 1,100 MW of 4-hour battery energy storage "
                "paired with flexible AI compute campuses in West Texas, representing $890 million in "
                "storage capex scheduled to energize in 2027."
            ),
            "mock_english_summary": (
                "ERCOT cleared 1,100 MW of 4-hour BESS paired with flexible AI data center campuses in "
                "West Texas ($890 million capex, 2027 energization)."
            ),
            "mock_impact_score": 8,
            "mock_location": "ERCOT West Texas",
            "mock_entities": ["ERCOT", "Vistra Corp"],
        },
        {
            "id": "sig-us-004",
            "source_name": "sec_edgar_filings",
            "region": "US",
            "original_language": "en",
            "raw_url": "https://www.sec.gov/Archives/edgar/data/1674101/vertiv-8k-2026.htm",
            "title": "Vertiv 8-K: Liquid-Cooling & Switchgear Backlog Expands to $7.8 Billion",
            "raw_text": (
                "Vertiv Holdings reported an 8-K order update highlighting $7.8 billion in backlog "
                "and 650 MW of high-density liquid-cooled switchgear deliveries slated for 2027."
            ),
            "mock_english_summary": (
                "Vertiv expanded its data center power and thermal backlog to $7.8 billion with 650 MW "
                "of high-density switchgear deliveries scheduled for 2027."
            ),
            "mock_impact_score": 8,
            "mock_location": "US / Global OEM",
            "mock_entities": ["Vertiv"],
        },
        {
            "id": "sig-eu-001",
            "source_name": "bnetza_tennet_de",
            "region": "EU",
            "original_language": "de",
            "raw_url": "https://www.tennet.eu/news/frankfurt-380kv-bess-2026",
            "title": "TenneT vergibt 920 MW Netzanschluss und 380-kV-Umspannwerk im Raum Frankfurt",
            "raw_text": (
                "TenneT TSO und die Bundesnetzagentur genehmigen ein 380-kV-Umspannwerk mit 920 MW "
                "Anschlusskapazität für Rechenzentren und Batteriespeicher im Raum Frankfurt bei "
                "Investitionen von €1.1 billion bis 2028."
            ),
            "mock_english_summary": (
                "TenneT and BNetzA approved a 380 kV Frankfurt substation unlocking 920 MW for data "
                "centers and grid-scale BESS at €1.1 billion capex through 2028."
            ),
            "mock_impact_score": 9,
            "mock_location": "Frankfurt (DE)",
            "mock_entities": ["TenneT", "BNetzA"],
        },
        {
            "id": "sig-eu-002",
            "source_name": "rte_france",
            "region": "EU",
            "original_language": "fr",
            "raw_url": "https://www.rte-france.com/actualites/raccordement-780mw-paris-2026",
            "title": "RTE accélère le raccordement haute tension de 780 MW pour centres de données en Île-de-France",
            "raw_text": (
                "RTE annonce une procédure accélérée de raccordement 225 kV pour 780 MW de centres de "
                "données en Île-de-France avec €640 million d'investissements réseau livrés en 2027."
            ),
            "mock_english_summary": (
                "RTE launched fast-track 225 kV grid connections for 780 MW of Île-de-France data "
                "centers backed by €640 million in substation reinforcement for 2027."
            ),
            "mock_impact_score": 8,
            "mock_location": "Paris / Île-de-France",
            "mock_entities": ["RTE"],
        },
        {
            "id": "sig-eu-003",
            "source_name": "eu_ted_tenders",
            "region": "EU",
            "original_language": "en",
            "raw_url": "https://ted.europa.eu/en/notice/-/detail/612044-2026",
            "title": "NESO & National Grid Tender 500 MW Grid-Forming BESS & 400 kV Transformers",
            "raw_text": (
                "EU TED tender 612044-2026 covers 500 MW of grid-forming BESS inverters and 400 kV "
                "autotransformers valued at €420 million for 2027 commissioning."
            ),
            "mock_english_summary": (
                "A €420 million tender seeks 500 MW of grid-forming BESS and 400 kV autotransformers "
                "for 2027 delivery."
            ),
            "mock_impact_score": 7,
            "mock_location": "UK / North Sea",
            "mock_entities": ["NESO"],
        },
        {
            "id": "sig-fluff-001",
            "source_name": "ferc_rss",
            "region": "US",
            "original_language": "en",
            "raw_url": "https://example.org/pr/earth-day-award",
            "title": "Utility Celebrates Earth Day Sustainability Pledge and Corporate Brand Award",
            "raw_text": "Company is proud to announce our brand won a sustainability pledge award.",
            "mock_impact_score": 1,
        },
    ]

    mock_entities: list[dict[str, Any]] = [
        {
            "name": "PJM",
            "entity_type": "ISO",
            "region": "US",
            "notes_history": [
                {
                    "date": "2026-07-30",
                    "note": "PJM Base Residual Auction cleared sharply higher as Northern Virginia load projections accelerated.",
                }
            ],
        },
        {
            "name": "TenneT",
            "entity_type": "TSO",
            "region": "EU",
            "notes_history": [
                {
                    "date": "2026-09-15",
                    "note": "TenneT prioritized 380 kV substation reinforcement in Frankfurt and Amsterdam congestion zones.",
                }
            ],
        },
    ]
    return raw_signals, mock_entities


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.agents.graph",
        description="Run WattStack's LangGraph multi-agent editorial pipeline.",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run end-to-end with realistic US + EU mock signals and render a 1200x675 PNG chart.",
    )
    parser.add_argument(
        "--live-llm",
        action="store_true",
        help="Force live Gemini API calls during --test (requires GEMINI_API_KEY in .env).",
    )
    parser.add_argument(
        "--chart-out",
        type=str,
        default="output/charts/wattstack-test-chart.png",
        help="Output path for the rendered 1200x675 PNG chart.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    if not args.test:
        parser.error("Pass --test to run the mock editorial pipeline, or invoke run_editorial_graph() from code.")

    settings = get_settings()
    use_mock_llm = not (args.live_llm and settings.has_gemini)
    if args.live_llm and not settings.has_gemini:
        logger.warning("--live-llm requested but GEMINI_API_KEY is unset; falling back to offline mock LLM.")

    raw_signals, mock_entities = build_mock_test_fixtures()
    final_state = run_editorial_graph(
        raw_signals=raw_signals,
        dry_run=True,
        use_mock_llm=use_mock_llm,
        mock_entities=mock_entities,
        chart_output_path=args.chart_out,
        max_revisions=3,
        settings=settings,
    )

    out_md = Path("output/sample_newsletter.md")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(final_state.get("newsletter_markdown", ""), encoding="utf-8")

    console = Console(width=110)
    console.print(
        Panel.fit(
            f"[bold green]Editorial Pipeline Complete[/bold green]\n"
            f"Mode: {'Live Gemini' if not use_mock_llm else 'Offline Mock LLM + Real Playwright Chart'}\n"
            f"Fact-Check Passed: [bold]{final_state.get('fact_check_passed')}[/bold]\n"
            f"Editor Score: [bold]{final_state.get('editor_score')}/10[/bold]\n"
            f"Revisions Used: {final_state.get('revision_count')}/{final_state.get('max_revisions')}\n"
            f"Chart PNG: [cyan]{final_state.get('chart_path')}[/cyan]\n"
            f"Newsletter File: [cyan]{out_md}[/cyan]",
            title="WattStack Editorial QA Summary",
        )
    )

    console.print("\n[bold amber]Subject Line Options:[/bold amber]")
    for idx, subj in enumerate(final_state.get("subject_lines", []), start=1):
        console.print(f"  {idx}. {subj}")

    console.print("\n[bold cyan]Newsletter Markdown:[/bold cyan]\n")
    console.print(final_state.get("newsletter_markdown", ""))

    console.print("\n[bold cyan]LinkedIn Chart Post:[/bold cyan]\n")
    console.print(final_state.get("linkedin_post", ""))

    console.print("\n[bold cyan]X Thread:[/bold cyan]")
    for tweet in final_state.get("x_thread", []):
        console.print(f"  • {tweet}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
