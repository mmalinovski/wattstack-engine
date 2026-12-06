"""FastAPI + HTMX Admin Dashboard to monitor scraper health, review drafts, and view metrics."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository, get_repository
from wattstack.scrapers.registry import run_all_scrapers

TEMPLATES_DIR = Path(__file__).parent / "templates"


def create_admin_app(
    repo: SignalRepository | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create the FastAPI + HTMX internal admin application."""
    cfg = settings or get_settings()
    repository = repo or get_repository(cfg)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    app = FastAPI(title="WattStack Engine — Admin", version="0.1.0")
    app.state.repo = repository
    app.state.settings = cfg

    @app.get("/health", response_class=JSONResponse)
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "env": cfg.wattstack_env,
            "supabase_configured": cfg.has_supabase,
            "gemini_configured": cfg.has_gemini,
        }

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "env": cfg.wattstack_env,
                "supabase_configured": cfg.has_supabase,
                "metrics": repository.get_dashboard_metrics(),
                "scraper_runs": repository.list_recent_scraper_runs(limit=20),
                "drafts": repository.list_drafts(limit=20),
            },
        )

    @app.get("/partials/metrics", response_class=HTMLResponse)
    async def partial_metrics(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/metrics_cards.html",
            context={"metrics": repository.get_dashboard_metrics()},
        )

    @app.get("/partials/scraper-health", response_class=HTMLResponse)
    async def partial_scraper_health(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/scraper_health.html",
            context={"scraper_runs": repository.list_recent_scraper_runs(limit=20)},
        )

    @app.post("/actions/run-scrapers", response_class=HTMLResponse)
    async def action_run_scrapers(request: Request) -> HTMLResponse:
        await run_all_scrapers(repository, cfg)
        return templates.TemplateResponse(
            request=request,
            name="partials/scraper_health.html",
            context={"scraper_runs": repository.list_recent_scraper_runs(limit=20)},
        )

    @app.get("/partials/drafts", response_class=HTMLResponse)
    async def partial_drafts(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/drafts_list.html",
            context={"drafts": repository.list_drafts(limit=20)},
        )

    @app.post("/actions/drafts/{draft_id}/status", response_class=HTMLResponse)
    async def action_update_draft_status(
        request: Request,
        draft_id: UUID,
        status: Literal["in_review", "approved", "rejected"] = Form(...),
    ) -> HTMLResponse:
        updated = repository.update_draft_status(draft_id, status)
        if updated is None:
            raise HTTPException(status_code=404, detail="Draft not found")
        return templates.TemplateResponse(
            request=request,
            name="partials/drafts_list.html",
            context={"drafts": repository.list_drafts(limit=20)},
        )

    return app


app = create_admin_app()
