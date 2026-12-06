# WattStack Engine

Autonomous B2B intelligence engine covering **Transatlantic (US + EU) AI Data Center Power, Grid Queues, and Battery Storage (BESS)**.

## Architecture
- **Scrapers (`src/wattstack/scrapers/`)**: Fault-isolated US (FERC, PJM) and EU (ENTSO-E) scrapers that guarantee every run or failure is logged to Supabase `scraper_runs` without crashing the pipeline.
- **Database (`supabase/migrations/001_init.sql`, `src/db.py`, `src/wattstack/db/`)**: Supabase PostgreSQL + `pgvector` schema creating `raw_signals`, `scored_events`, `entities`, `published_issues`, and `scraper_runs`, plus cosine similarity (`> 0.88`) vector deduplication helpers.
- **LLM & Editorial Loop (`src/wattstack/llm/`, `src/wattstack/editorial/`)**: LangGraph multi-agent workflow powered by `google-genai`:
  - `gemini-2.5-flash` for triage, translation, and extraction
  - `gemini-2.5-pro` for deep research, Brand Bible drafting, and adversarial fact-checking
  - Deterministic Python verification enforcing Brand Bible banned clichés and 100% traceability of every MW figure, currency amount, and date back to a `raw_signals` row and `source_url`.
- **Chart Renderer (`src/wattstack/charts/`)**: HTML/CSS + Chart.js rendered to crisp **1200×675 PNGs** via Playwright.
- **Publishers (`src/wattstack/publishers/`)**: Beehiiv v2 (3x/week newsletter), LinkedIn, and X daily chart publishers—each hard-gated on `fact_check_status == "passed"`.
- **Admin UI (`src/wattstack/admin/`)**: FastAPI + HTMX internal desk to monitor scraper health, review/approve drafts, and inspect pipeline metrics.

## Quickstart

1. Install `uv` (if not installed) — it automatically downloads Python 3.12 per `.python-version`:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```
2. Install dependencies and Playwright Chromium:
   ```bash
   uv sync
   uv run playwright install chromium
   ```
3. Configure environment variables (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
4. Apply `supabase/migrations/0001_initial_schema.sql` to your Supabase project.
5. Run commands:
   ```bash
   # Live dry-run of US + EU free scouts
   uv run python -m src.scouts.runner --dry-run

   # Mock LangGraph editorial pipeline + real 1200x675 Playwright PNG chart
   uv run python -m src.agents.graph --test

   # Master cron CLI (full | scout | editorial)
   uv run python scripts/run_pipeline.py --mode=full
   uv run python scripts/run_pipeline.py --mode=scout
   uv run python scripts/run_pipeline.py --mode=editorial --test --dry-run

   # Dark-mode FastAPI + HTMX Internal Ops Dashboard
   uv run uvicorn src.dashboard.app:app --reload
   ```
6. Run unit tests:
   ```bash
   uv run pytest
   ```
