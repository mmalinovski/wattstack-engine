---
trigger: always_on
---

# WattStack Engine — Project Rules

## Mission
We are building an autonomous B2B intelligence engine ("WattStack") covering **Transatlantic (US + EU) AI Data Center Power, Grid Queues, and Battery Storage (BESS)**. It scrapes primary regulatory/grid sources, verifies facts, generates publication-grade data charts, publishes a 3x/week newsletter via Beehiiv, and auto-posts daily charts to LinkedIn/X.

## Tech Stack
- Language: Python 3.11+ (backend/agents) with `uv` or `poetry` for dependency management.
- Orchestration: LangGraph for the multi-agent editorial loop.
- Database: Supabase (PostgreSQL + pgvector).
- LLMs: Google GenAI SDK (`google-genai`) — use `gemini-2.5-flash` for triage/translation/extraction and `gemini-2.5-pro` for deep research, writing, and fact-checking.
- Chart Rendering: HTML/CSS + Chart.js rendered to crisp 1200x675 PNGs via Playwright.
- Admin UI: Lightweight Streamlit or FastAPI + HTMX internal dashboard to monitor scraper health, review drafts, and view metrics.

## Strict Engineering Standards
1. Never hardcode API keys; always load from `.env` via `pydantic-settings`.
2. Every scraper must fail gracefully (log error to Supabase `scraper_runs`, never crash the full pipeline).
3. Fact-checking is sacred: every number, MW figure, currency amount, and date in generated copy MUST trace back to a `raw_signals` row and source URL.
4. Brand Bible (for all Writer prompts): Institutional, blunt, numbers-first tone (Bloomberg Energy meets Stratechery). Strictly ban AI clichés ("delve", "landscape", "game-changer", "crucial", "underscores", "navigate", "in today's rapidly evolving").
