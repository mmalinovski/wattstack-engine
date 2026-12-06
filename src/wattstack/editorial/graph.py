"""Compiled LangGraph editorial workflow with fact-check revision loop."""

from __future__ import annotations

from typing import Literal

from langgraph.graph import END, START, StateGraph

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import IssueType, RawSignal
from wattstack.editorial.nodes import EditorialNodes
from wattstack.editorial.state import EditorialState
from wattstack.llm.client import GeminiClient


def _route_after_triage(state: EditorialState) -> Literal["research", "end"]:
    if not state.get("triaged_signals"):
        return "end"
    return "research"


def _route_after_fact_check(state: EditorialState) -> Literal["chart_spec", "writer", "end"]:
    if state.get("fact_check_passed"):
        return "chart_spec"
    revision_count = state.get("revision_count", 0)
    max_revisions = state.get("max_revisions", 2)
    if revision_count <= max_revisions:
        return "writer"
    return "end"


def build_editorial_graph(llm: GeminiClient, repo: SignalRepository):
    """Build and compile the WattStack multi-agent LangGraph StateGraph."""
    nodes = EditorialNodes(llm=llm, repo=repo)

    graph = StateGraph(EditorialState)
    graph.add_node("triage", nodes.triage_node)
    graph.add_node("research", nodes.research_node)
    graph.add_node("writer", nodes.writer_node)
    graph.add_node("fact_check", nodes.fact_check_node)
    graph.add_node("chart_spec", nodes.chart_spec_node)

    graph.add_edge(START, "triage")
    graph.add_conditional_edges(
        "triage",
        _route_after_triage,
        {"research": "research", "end": END},
    )
    graph.add_edge("research", "writer")
    graph.add_edge("writer", "fact_check")
    graph.add_conditional_edges(
        "fact_check",
        _route_after_fact_check,
        {
            "chart_spec": "chart_spec",
            "writer": "writer",
            "end": END,
        },
    )
    graph.add_edge("chart_spec", END)

    return graph.compile()


def run_editorial_pipeline(
    repo: SignalRepository,
    llm: GeminiClient,
    raw_signals: list[RawSignal] | None = None,
    issue_type: IssueType = "newsletter",
    settings: Settings | None = None,
) -> EditorialState:
    """Execute the end-to-end editorial graph and return the final EditorialState."""
    cfg = settings or get_settings()
    signals = (
        raw_signals if raw_signals is not None else repo.list_raw_signals(triage_status="pending")
    )
    compiled = build_editorial_graph(llm=llm, repo=repo)
    initial_state: EditorialState = {
        "issue_type": issue_type,
        "raw_signals": signals,
        "revision_count": 0,
        "max_revisions": cfg.max_fact_check_revisions,
        "status": "running",
    }
    return compiled.invoke(initial_state)
