"""Dark-mode internal Ops Dashboard (FastAPI + HTMX) for WattStack Engine.

Panels:
1. Latest generated issue preview + rendered 1200x675 PNG chart + 1-click "Approve & Push to Beehiiv"
2. Scraper health status table (`scraper_runs`) with live "Run Scouts Now" trigger
3. Top recent `scored_events` with impact score and extracted hard metrics
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from src.battery_passport.router import create_battery_passport_router
from src.config import Settings, get_settings
from src.dashboard.auth import (
    clear_auth_cookies,
    set_auth_cookies,
    sign_in_admin,
    verify_session_from_request,
)
from src.db import get_supabase_client
from src.publishers.beehiiv import (
    append_sponsor_footer,
    attach_chart_url_in_markdown,
    create_beehiiv_scheduled_draft,
)
from src.publishers.playbook import (
    PipelineMode,
    PlaybookSlot,
    build_daily_playbook,
    send_daily_playbook_telegram,
    trigger_github_pipeline_workflow,
)
from src.publishers.social import next_publish_slot_est
from src.scouts.runner import run_scouts

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"


class DashboardStore:
    """Data access adapter over Supabase (`001_init.sql`) with local file/demo fallback."""

    def __init__(
        self,
        settings: Settings | None = None,
        db_client: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._db_client = db_client
        self._local_issues: dict[str, dict[str, Any]] = {}
        self._local_runs: list[dict[str, Any]] = []
        self._local_events: list[dict[str, Any]] = []

    def _client(self) -> Any | None:
        if self._db_client is not None:
            return self._db_client
        if self.settings.has_supabase:
            return get_supabase_client(self.settings)
        return None

    def get_latest_issue(self) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("published_issues")
                    .select("*")
                    .order("publish_date", desc=True)
                    .limit(10)
                    .execute()
                )
                rows = list(resp.data or [])
                if rows:
                    top_date = rows[0].get("publish_date")
                    same_day = [r for r in rows if r.get("publish_date") == top_date]
                    # Prefer newest same-day issue (and hosted https:// chart URLs for cloud deploys)
                    indexed_same_day = list(enumerate(same_day))
                    indexed_same_day.sort(
                        key=lambda pair: (
                            1 if str(pair[1].get("chart_path") or "").startswith("https://") else 0,
                            str((pair[1].get("social_posts_json") or {}).get("generated_at") or ""),
                            pair[0],
                        ),
                        reverse=True,
                    )
                    return indexed_same_day[0][1]
            except Exception as exc:
                logger.warning("Failed to fetch published_issues: %s", exc)

        if self._local_issues:
            return list(self._local_issues.values())[-1]

        # Local preview fallback using `python -m src.agents.graph --test` output
        sample_md = Path("output/sample_newsletter.md")
        sample_png = Path("output/charts/wattstack-test-chart.png")
        if sample_md.exists():
            body = sample_md.read_text(encoding="utf-8")
            first_line = body.splitlines()[0].lstrip("# ").strip() if body else "Sample WattStack Issue"
            issue = {
                "id": "local-sample-issue",
                "publish_date": datetime.now(UTC).date().isoformat(),
                "subject_line": first_line,
                "markdown_body": body,
                "chart_path": str(sample_png) if sample_png.exists() else None,
                "social_posts_json": {},
                "qa_score": 9.5,
                "status": "draft",
                "beehiiv_post_id": None,
            }
            self._local_issues[issue["id"]] = issue
            return issue
        return None

    def get_issue_by_id(self, issue_id: str) -> dict[str, Any] | None:
        sb = self._client()
        if sb is not None:
            try:
                resp = sb.table("published_issues").select("*").eq("id", issue_id).limit(1).execute()
                rows = list(resp.data or [])
                if rows:
                    return rows[0]
            except Exception as exc:
                logger.warning("Failed to fetch issue %s: %s", issue_id, exc)
        return self._local_issues.get(issue_id)

    def mark_issue_pushed(
        self,
        issue_id: str,
        *,
        status: str,
        beehiiv_post_id: str | None = None,
    ) -> dict[str, Any] | None:
        patch: dict[str, Any] = {"status": status}
        if beehiiv_post_id:
            patch["beehiiv_post_id"] = beehiiv_post_id

        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("published_issues")
                    .update(patch)
                    .eq("id", issue_id)
                    .execute()
                )
                rows = list(resp.data or [])
                if rows:
                    return rows[0]
            except Exception as exc:
                logger.warning("Failed to update published_issues %s: %s", issue_id, exc)

        issue = self._local_issues.get(issue_id)
        if issue is not None:
            issue.update(patch)
            return issue
        return None

    def list_scraper_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("scraper_runs")
                    .select("*")
                    .order("ran_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                return list(resp.data or [])
            except Exception as exc:
                logger.warning("Failed to fetch scraper_runs: %s", exc)
        return self._local_runs[:limit]

    def list_scored_events(self, limit: int = 15) -> list[dict[str, Any]]:
        sb = self._client()
        if sb is not None:
            try:
                resp = (
                    sb.table("scored_events")
                    .select("*")
                    .order("impact_score", desc=True)
                    .limit(limit)
                    .execute()
                )
                return list(resp.data or [])
            except Exception as exc:
                logger.warning("Failed to fetch scored_events: %s", exc)
        return self._local_events[:limit]

    def get_live_fingerprint(self) -> dict[str, str]:
        """Lightweight change-detection keys for SSE live-refresh without flickering."""
        issue = self.get_latest_issue()
        issue_key = ""
        if issue:
            social = issue.get("social_posts_json") or {}
            gen_at = social.get("generated_at", "") if isinstance(social, dict) else ""
            issue_key = "|".join(
                str(part or "")
                for part in (
                    issue.get("id"),
                    issue.get("publish_date"),
                    issue.get("status"),
                    issue.get("qa_score"),
                    issue.get("chart_path"),
                    gen_at,
                )
            )
        runs = self.list_scraper_runs(limit=1)
        scrapers_key = ""
        if runs:
            top = runs[0]
            scrapers_key = "|".join(
                str(top.get(k) or "") for k in ("ran_at", "source_name", "status", "items_fetched")
            )
        return {"issue_key": issue_key, "scrapers_key": scrapers_key}


_MD_RENDERER = MarkdownIt("commonmark", {"html": False, "breaks": True, "typographer": True})


def _parse_iso_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def format_timestamp_parts(value: Any, tz_name: str = "Europe/Prague") -> dict[str, str]:
    """Convert an ISO timestamp into friendly local (CET/CEST) and UTC display parts."""
    dt = _parse_iso_datetime(value)
    if dt is None:
        fallback = str(value).strip() if value else "—"
        return {"local": fallback, "utc": ""}
    try:
        local_tz = ZoneInfo(tz_name)
    except Exception:
        local_tz = ZoneInfo("Europe/Prague")
    dt_utc = dt.astimezone(UTC)
    dt_local = dt_utc.astimezone(local_tz)
    tz_abbr = dt_local.tzname() or "CET"
    return {
        "local": f"{dt_local.strftime('%d %b %Y, %H:%M')} {tz_abbr}",
        "utc": f"{dt_utc.strftime('%H:%M')} UTC"
        if dt_utc.date() == dt_local.date()
        else f"{dt_utc.strftime('%d %b, %H:%M')} UTC",
    }


def format_friendly_date(value: Any) -> str:
    """Convert a YYYY-MM-DD date string to e.g. 'Tue, 08 Dec 2026'."""
    if isinstance(value, datetime):
        return value.strftime("%a, %d %b %Y")
    if isinstance(value, date):
        return value.strftime("%a, %d %b %Y")
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            parsed = date.fromisoformat(raw[:10])
            return parsed.strftime("%a, %d %b %Y")
        except ValueError:
            return raw
    return "—"


def _chart_url_for_template(chart_path: str | None) -> str | None:
    if not chart_path:
        return None
    if chart_path.startswith(("http://", "https://", "/")):
        return chart_path
    return f"/charts/{Path(chart_path).name}"


def _render_newsletter_preview_html(markdown_body: str | None) -> str:
    """Safely render issue Markdown to styled HTML preview (raw HTML disabled)."""
    if not markdown_body:
        return ""
    # Strip inline local chart image tag since the dedicated 1200x675 chart card sits alongside it
    cleaned = re.sub(r"!\[[^\]]*\]\((?!https?://)[^)]+\.png\)\s*", "", markdown_body)
    html = _MD_RENDERER.render(cleaned)
    # Open external source links safely in a new tab
    html = re.sub(
        r'<a href="(https?://[^"]+)">',
        r'<a href="\1" target="_blank" rel="noopener noreferrer">',
        html,
    )
    # Highlight [US] in amber and [EU] in ice blue inside Radar bullets
    html = html.replace("<strong>[US]</strong>", '<span class="region-tag region-us">US</span>')
    html = html.replace("<strong>[EU]</strong>", '<span class="region-tag region-eu">EU</span>')
    return html


def _build_beehiiv_clipboard_html(issue: dict[str, Any] | None, cfg: Settings) -> str:
    """Build clean semantic HTML (with hosted chart + sponsor footer) ready to paste into Beehiiv."""
    if not issue:
        return ""
    md_body = str(issue.get("markdown_body") or "")
    chart_path = str(issue.get("chart_path") or "")
    hosted_url = chart_path if chart_path.startswith("https://") else None
    enriched = attach_chart_url_in_markdown(md_body, hosted_url)
    enriched = append_sponsor_footer(enriched, settings=cfg)
    return _MD_RENDERER.render(enriched)


def _extract_social_kit(issue: dict[str, Any] | None) -> dict[str, Any]:
    if not issue:
        return {
            "subject_lines": [],
            "preview_text": "",
            "linkedin_post": "",
            "x_thread": [],
            "x_thread_text": "",
        }
    social = issue.get("social_posts_json") or {}
    if not isinstance(social, dict):
        social = {}
    subjects = [str(s) for s in (social.get("subject_lines") or []) if s]
    preview_text = str(social.get("preview_text") or "").strip()
    linkedin = str(social.get("linkedin_post") or "").strip()
    x_list = [str(t).strip() for t in (social.get("x_thread") or []) if str(t).strip()]
    return {
        "subject_lines": subjects,
        "preview_text": preview_text,
        "linkedin_post": linkedin,
        "x_thread": x_list,
        "x_thread_text": "\n\n".join(x_list),
    }


def _issue_template_context(
    issue: dict[str, Any] | None,
    cfg: Settings,
    push_feedback: dict[str, str] | None = None,
) -> dict[str, Any]:
    preview_md = (
        append_sponsor_footer(str(issue.get("markdown_body") or ""), settings=cfg)
        if issue
        else ""
    )
    return {
        "issue": issue,
        "issue_html": _render_newsletter_preview_html(preview_md) if preview_md else "",
        "beehiiv_clipboard_html": _build_beehiiv_clipboard_html(issue, cfg),
        "chart_img_url": _chart_url_for_template(issue.get("chart_path")) if issue else None,
        "social_kit": _extract_social_kit(issue),
        "push_feedback": push_feedback,
    }


def due_playbook_slot(now_local: datetime) -> PlaybookSlot | None:
    """Return the Telegram playbook slot due at `now_local` (Europe/Prague), or None."""
    if now_local.hour == 9 and now_local.minute == 0:
        return "morning"
    if now_local.weekday() in (0, 2, 4) and now_local.hour == 14 and now_local.minute == 0:
        return "publish"
    return None


def due_pipeline_mode(now_local: datetime) -> Literal["full", "scout"] | None:
    """Return the GitHub Actions pipeline mode due at `now_local` (08:15 CET weekdays)."""
    if now_local.hour == 8 and now_local.minute == 15:
        if now_local.weekday() in (0, 2, 4):  # Mon, Wed, Fri
            return "full"
        if now_local.weekday() in (1, 3):  # Tue, Thu
            return "scout"
    return None


def create_dashboard_app(
    *,
    settings: Settings | None = None,
    db_client: Any | None = None,
    auth_client: Any | None = None,
) -> FastAPI:
    """Build the dark-mode FastAPI + HTMX Ops Dashboard with optional Supabase Auth."""
    cfg = settings or get_settings()
    store = DashboardStore(settings=cfg, db_client=db_client)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["dt_parts"] = lambda val: format_timestamp_parts(
        val, tz_name=cfg.playbook_timezone
    )
    templates.env.filters["friendly_date"] = format_friendly_date

    has_telegram = bool(
        cfg.telegram_bot_token.get_secret_value().strip() and str(cfg.telegram_chat_id or "").strip()
    )
    has_github_trigger = bool(
        cfg.github_workflow_token.get_secret_value().strip() and cfg.github_repo.strip()
    )
    fired_events: set[tuple[str, str]] = set()

    def _record_fired(key: tuple[str, str]) -> bool:
        if key in fired_events:
            return False
        fired_events.add(key)
        if len(fired_events) > 60:
            fired_events.clear()
            fired_events.add(key)
        return True

    async def _playbook_scheduler_loop() -> None:
        try:
            tz = ZoneInfo(cfg.playbook_timezone)
        except Exception:
            tz = ZoneInfo("Europe/Prague")
        logger.info(
            "Ops scheduler started (tz=%s, pipeline=08:15 Mon-Fri [%s], "
            "morning=09:00 daily, launch=14:00 Mon/Wed/Fri [%s])",
            tz.key,
            "ON" if has_github_trigger else "OFF",
            "ON" if has_telegram else "OFF",
        )
        while True:
            try:
                now_local = datetime.now(tz)
                date_iso = now_local.date().isoformat()

                # 1. Exact-time 08:15 CET GitHub Actions workflow_dispatch trigger
                pipeline_mode: PipelineMode | None = due_pipeline_mode(now_local)
                if pipeline_mode and has_github_trigger and _record_fired((date_iso, f"pipeline:{pipeline_mode}")):
                    dispatch_res = await trigger_github_pipeline_workflow(
                        mode=pipeline_mode,
                        dry_run=False,
                        settings=cfg,
                    )
                    logger.info(
                        "Scheduled GitHub workflow_dispatch fired (%s mode=%s): %s",
                        date_iso,
                        pipeline_mode,
                        dispatch_res,
                    )

                # 2. Exact-time 09:00 CET daily & 14:00 CET Mon/Wed/Fri Telegram playbook
                slot = due_playbook_slot(now_local)
                if slot and has_telegram and _record_fired((date_iso, f"playbook:{slot}")):
                    issue = await asyncio.to_thread(store.get_latest_issue)
                    playbook = build_daily_playbook(
                        now=now_local,
                        latest_issue=issue,
                        slot=slot,
                        settings=cfg,
                    )
                    res = await send_daily_playbook_telegram(playbook, settings=cfg)
                    logger.info(
                        "Scheduled playbook fired (%s %s): %s",
                        playbook.date_iso,
                        slot,
                        res,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Ops scheduler tick error (non-fatal): %s", exc)
            await asyncio.sleep(30)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        task: asyncio.Task[None] | None = None
        if cfg.playbook_scheduler_enabled and (has_telegram or has_github_trigger):
            task = asyncio.create_task(_playbook_scheduler_loop())
            _app.state.playbook_scheduler_running = True
        else:
            _app.state.playbook_scheduler_running = False
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            _app.state.playbook_scheduler_running = False

    app = FastAPI(title="WattStack Engine — Ops Dashboard", version="0.1.0", lifespan=lifespan)
    app.state.store = store
    app.state.settings = cfg
    app.state.playbook_scheduler_running = False

    public_paths = {"/health", "/login", "/logout"}
    public_prefixes = ("/bp/",)

    @app.middleware("http")
    async def supabase_auth_middleware(request: Request, call_next: Any) -> Response:
        request.state.user_email = None
        if (
            not cfg.require_dashboard_auth
            or request.url.path in public_paths
            or request.url.path.startswith(public_prefixes)
        ):
            return await call_next(request)

        email, refreshed = verify_session_from_request(
            request,
            settings=cfg,
            auth_client=auth_client,
        )
        if not email:
            if request.headers.get("HX-Request") == "true":
                return Response(status_code=401, headers={"HX-Redirect": "/login"})
            return RedirectResponse(url="/login", status_code=303)

        request.state.user_email = email
        response: Response = await call_next(request)
        if refreshed:
            set_auth_cookies(
                response,
                access_token=refreshed["access_token"],
                refresh_token=refreshed.get("refresh_token"),
                settings=cfg,
            )
        return response

    @app.get("/health", response_class=JSONResponse)
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "env": cfg.wattstack_env,
            "auto_publish": cfg.auto_publish,
            "auth_enabled": cfg.require_dashboard_auth,
            "supabase_configured": cfg.has_supabase,
            "gemini_configured": cfg.has_gemini,
            "telegram_configured": has_telegram,
            "github_pipeline_trigger_configured": has_github_trigger,
            "playbook_scheduler_running": bool(app.state.playbook_scheduler_running),
            "playbook_timezone": cfg.playbook_timezone,
        }

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": None, "email": ""},
        )

    @app.post("/login", response_model=None)
    async def login_submit(
        request: Request,
        email: str = Form(...),
        password: str = Form(...),
    ) -> Response:
        session, error = sign_in_admin(
            email=email,
            password=password,
            settings=cfg,
            auth_client=auth_client,
        )
        if error or not session:
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={"error": error or "Authentication failed.", "email": email},
                status_code=401,
            )

        redirect = RedirectResponse(url="/", status_code=303)
        set_auth_cookies(
            redirect,
            access_token=session["access_token"],
            refresh_token=session.get("refresh_token"),
            settings=cfg,
        )
        return redirect

    @app.post("/logout")
    async def logout() -> RedirectResponse:
        redirect = RedirectResponse(url="/login", status_code=303)
        clear_auth_cookies(redirect)
        return redirect

    @app.get("/charts/{filename}")
    async def serve_chart_png(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        candidate = cfg.chart_output_dir / safe_name
        if not candidate.exists():
            raise HTTPException(status_code=404, detail="Chart PNG not found")
        return FileResponse(path=str(candidate), media_type="image/png")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        issue = store.get_latest_issue()
        playbook = build_daily_playbook(latest_issue=issue, slot="morning", settings=cfg)
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "env": cfg.wattstack_env,
                "auto_publish": cfg.auto_publish,
                "auth_enabled": cfg.require_dashboard_auth,
                "user_email": getattr(request.state, "user_email", None),
                "supabase_configured": cfg.has_supabase,
                "playbook": playbook,
                "playbook_feedback": None,
                "scraper_runs": store.list_scraper_runs(limit=20),
                "scored_events": store.list_scored_events(limit=15),
                **_issue_template_context(issue, cfg, push_feedback=None),
            },
        )

    @app.post("/actions/send-playbook", response_class=HTMLResponse)
    async def action_send_playbook(request: Request) -> HTMLResponse:
        issue = store.get_latest_issue()
        playbook = build_daily_playbook(latest_issue=issue, slot="morning", settings=cfg)
        res = await send_daily_playbook_telegram(playbook, settings=cfg)
        tg_status = str(res.get("telegram") or "")
        if tg_status == "sent":
            feedback = {
                "kind": "ok",
                "message": (
                    f"Sent {playbook.weekday_name}'s Growth Playbook ({playbook.date_iso}) to Telegram."
                ),
            }
        elif tg_status == "skipped":
            feedback = {
                "kind": "warn",
                "message": (
                    "Telegram skipped: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in environment."
                ),
            }
        else:
            feedback = {
                "kind": "warn",
                "message": f"Telegram send failed ({tg_status}). Check bot token and chat ID.",
            }
        return templates.TemplateResponse(
            request=request,
            name="partials/daily_playbook.html",
            context={"playbook": playbook, "playbook_feedback": feedback},
        )

    @app.post("/actions/trigger-pipeline", response_class=HTMLResponse)
    async def action_trigger_pipeline(request: Request) -> HTMLResponse:
        issue = store.get_latest_issue()
        playbook = build_daily_playbook(latest_issue=issue, slot="morning", settings=cfg)
        res = await trigger_github_pipeline_workflow(mode="full", dry_run=False, settings=cfg)
        gh_status = str(res.get("github") or "")
        if gh_status == "dispatched":
            feedback = {
                "kind": "ok",
                "message": (
                    f"Triggered full GitHub Actions pipeline ({cfg.github_pipeline_workflow}). "
                    "Fresh draft + chart will land in ~2–3 minutes!"
                ),
            }
        elif gh_status == "skipped":
            feedback = {
                "kind": "warn",
                "message": (
                    "GitHub trigger skipped: set GITHUB_WORKFLOW_TOKEN in Railway Variables "
                    "(fine-grained PAT with Actions: Read and write)."
                ),
            }
        else:
            err_detail = str(res.get("error") or "").strip()
            detail_suffix = f" — {err_detail}" if err_detail else ""
            feedback = {
                "kind": "warn",
                "message": (
                    f"GitHub trigger failed ({gh_status}{detail_suffix}). "
                    "Check GITHUB_WORKFLOW_TOKEN (needs Actions: Read and write)."
                ),
            }
        return templates.TemplateResponse(
            request=request,
            name="partials/daily_playbook.html",
            context={"playbook": playbook, "playbook_feedback": feedback},
        )

    @app.get("/partials/issue", response_class=HTMLResponse)
    async def partial_issue(request: Request, updated: int = 0) -> HTMLResponse:
        issue = store.get_latest_issue()
        feedback = (
            {
                "kind": "ok",
                "message": "New issue data received — preview & chart updated automatically.",
            }
            if updated
            else None
        )
        return templates.TemplateResponse(
            request=request,
            name="partials/issue_preview.html",
            context=_issue_template_context(issue, cfg, push_feedback=feedback),
        )

    @app.get("/events/stream")
    async def events_stream(request: Request, once: bool = False) -> StreamingResponse:
        """Server-Sent Events stream that pushes updates the moment new data arrives."""

        async def _generator() -> AsyncIterator[str]:
            last = await asyncio.to_thread(store.get_live_fingerprint)
            yield f"event: connected\ndata: {json.dumps(last)}\n\n"
            if once:
                return
            ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                await asyncio.sleep(5)
                if await request.is_disconnected():
                    break
                ticks += 1
                try:
                    current = await asyncio.to_thread(store.get_live_fingerprint)
                except Exception as exc:
                    logger.warning("SSE fingerprint poll failed (non-fatal): %s", exc)
                    continue

                if current["issue_key"] != last["issue_key"]:
                    last["issue_key"] = current["issue_key"]
                    yield f"event: issue_updated\ndata: {json.dumps(current)}\n\n"
                if current["scrapers_key"] != last["scrapers_key"]:
                    last["scrapers_key"] = current["scrapers_key"]
                    yield f"event: scrapers_updated\ndata: {json.dumps(current)}\n\n"
                elif ticks % 5 == 0:
                    yield ": keepalive\n\n"

        return StreamingResponse(
            _generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/partials/scrapers", response_class=HTMLResponse)
    async def partial_scrapers(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/scraper_table.html",
            context={"scraper_runs": store.list_scraper_runs(limit=20)},
        )

    @app.get("/partials/events", response_class=HTMLResponse)
    async def partial_events(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/events_table.html",
            context={"scored_events": store.list_scored_events(limit=15)},
        )

    @app.post("/actions/run-scouts", response_class=HTMLResponse)
    async def action_run_scouts(request: Request) -> HTMLResponse:
        dry_run = not cfg.has_supabase and db_client is None
        results = await run_scouts(
            dry_run=dry_run,
            only_free=dry_run,
            max_items=5,
            db_client=db_client,
            settings=cfg,
        )
        if dry_run:
            now_iso = datetime.now(UTC).isoformat()
            store._local_runs = [
                {
                    "source_name": r.source_name,
                    "status": r.status,
                    "items_fetched": r.items_fetched,
                    "error_message": r.error_message,
                    "ran_at": now_iso,
                }
                for r in results
            ] + store._local_runs
        return templates.TemplateResponse(
            request=request,
            name="partials/scraper_table.html",
            context={"scraper_runs": store.list_scraper_runs(limit=20)},
        )

    @app.post("/actions/issues/{issue_id}/approve-push", response_class=HTMLResponse)
    async def action_approve_and_push(request: Request, issue_id: str) -> HTMLResponse:
        issue = store.get_issue_by_id(issue_id)
        if not issue:
            raise HTTPException(status_code=404, detail="Issue not found")

        qa_score = float(issue.get("qa_score") or 0.0)
        has_beehiiv = bool(cfg.beehiiv_api_key.get_secret_value() and cfg.beehiiv_publication_id)
        feedback: dict[str, str]

        if has_beehiiv:
            slot = next_publish_slot_est(hour_est=cfg.social_schedule_hour_est)
            try:
                beehiiv_res = await create_beehiiv_scheduled_draft(
                    subject_line=str(issue.get("subject_line", "WattStack Briefing")),
                    markdown_body=str(issue.get("markdown_body", "")),
                    fact_check_passed=qa_score > 0.0,
                    chart_path=issue.get("chart_path"),
                    scheduled_at=slot,
                    status="draft",
                    settings=cfg,
                    db_client=db_client,
                )
                updated = store.mark_issue_pushed(
                    issue_id,
                    status="scheduled",
                    beehiiv_post_id=beehiiv_res.get("beehiiv_post_id"),
                ) or issue
                feedback = {
                    "kind": "ok",
                    "message": (
                        f"Pushed to Beehiiv (post_id={beehiiv_res.get('beehiiv_post_id')}, "
                        f"slot={slot.strftime('%Y-%m-%d %H:%M UTC')})."
                    ),
                }
            except Exception as exc:
                updated = store.mark_issue_pushed(issue_id, status="approved") or issue
                feedback = {
                    "kind": "warn",
                    "message": (
                        f"Marked APPROVED, but Beehiiv API returned an error ({exc}). "
                        "Use 'Copy for Beehiiv' below to paste directly into Beehiiv Free!"
                    ),
                }
        else:
            updated = store.mark_issue_pushed(issue_id, status="approved") or issue
            feedback = {
                "kind": "warn",
                "message": (
                    "Marked APPROVED. Use 'Copy for Beehiiv' below to paste straight into Beehiiv Free "
                    "(or set BEEHIIV_API_KEY + BEEHIIV_PUBLICATION_ID on a Pro plan for direct API push)."
                ),
            }

        return templates.TemplateResponse(
            request=request,
            name="partials/issue_preview.html",
            context=_issue_template_context(updated, cfg, push_feedback=feedback),
        )

    bp_router, bp_store = create_battery_passport_router(settings=cfg, db_client=db_client)
    app.include_router(bp_router)
    app.state.bp_store = bp_store

    return app


app = create_dashboard_app()
