"""Daily Megawatt Brief growth & publishing playbook (Telegram + Ops Desk).

Generates weekday-specific action checklists covering Beehiiv publishing (Mon/Wed/Fri)
and daily multi-channel distribution across X, LinkedIn, and Reddit every day of the week.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx

from src.config import Settings, get_settings

logger = logging.getLogger(__name__)

# Battle-tested quick links from the Megawatt Brief 90-day playbook
X_SNIPER_VOICES_URL = (
    "https://x.com/search?q=%28from%3ASemiAnalysis_+OR+from%3AJesseJenkins+OR+from%3ADougLewinEnergy"
    "+OR+from%3AGridStatusIO+OR+from%3AModoEnergy+OR+from%3ARobGramlichDC+OR+from%3Adatacenterdyn"
    "+OR+from%3AUtilityDive+OR+from%3ABrianJanous%29+%28grid+OR+power+OR+MW+OR+GW+OR+BESS+OR+storage"
    "+OR+ERCOT+OR+PJM+OR+FERC+OR+%22data+center%22%29&src=typed_query&f=live"
)
X_SNIPER_AI_POWER_URL = (
    "https://x.com/search?q=%28%22data+center%22+OR+%22data+centers%22+OR+hyperscaler%29+"
    "%28ERCOT+OR+PJM+OR+FERC+OR+MW+OR+GW+OR+grid+OR+power%29+lang%3Aen+min_faves%3A20"
    "&src=typed_query&f=live"
)
X_SNIPER_GRID_BESS_URL = (
    "https://x.com/search?q=%28ERCOT+OR+PJM+OR+FERC+OR+TenneT+OR+NESO+OR+BESS%29+"
    "%28interconnection+OR+queue+OR+storage+OR+GW+OR+%22data+center%22%29+lang%3Aen+min_faves%3A15"
    "&src=typed_query&f=live"
)
REDDIT_ENERGY_TOP_URL = "https://www.reddit.com/r/energy/top/?t=day"
REDDIT_DATACENTER_HOT_URL = "https://www.reddit.com/r/datacenter/hot/"
REDDIT_CLEANENERGY_TOP_URL = "https://www.reddit.com/r/CleanEnergy/top/?t=week"
LINKEDIN_FEED_URL = "https://www.linkedin.com/feed/"
BEEHIIV_APP_URL = "https://app.beehiiv.com"

SAFETY_REMINDER = (
    "Safety rules: <260 chars & 0 links in X replies · 0 links in Reddit comments "
    "(<24h threads) · Beehiiv link in 1st comment on LinkedIn & Reddit [OC]."
)

PlaybookSlot = Literal["morning", "publish"]


@dataclass(frozen=True)
class ActionLink:
    label: str
    url: str


@dataclass(frozen=True)
class PlaybookStep:
    id: str
    channel: str  # BEEHIIV | X | LINKEDIN | REDDIT | OPS
    title: str
    detail: str
    links: tuple[ActionLink, ...] = ()


@dataclass(frozen=True)
class DailyPlaybook:
    date_iso: str
    weekday_name: str
    slot: PlaybookSlot
    is_publish_day: bool
    theme: str
    estimated_minutes: int
    steps: tuple[PlaybookStep, ...]
    latest_issue_summary: str | None = None
    latest_issue_status: str | None = None
    safety_note: str = SAFETY_REMINDER
    extra_links: tuple[ActionLink, ...] = field(default_factory=tuple)


def _format_issue_line(issue: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if not issue:
        return None, None
    subject = str(issue.get("subject_line") or "Untitled Draft").strip()
    pub_date = str(issue.get("publish_date") or "").strip()
    status = str(issue.get("status") or "draft").strip().lower()
    qa = issue.get("qa_score")
    qa_str = f"QA {float(qa):.1f}/10" if qa is not None else "QA n/a"
    prefix = f"[{pub_date}] " if pub_date else ""
    return f"{prefix}{subject} ({qa_str} · {status.upper()})", status


def build_daily_playbook(
    *,
    now: datetime | None = None,
    latest_issue: dict[str, Any] | None = None,
    slot: PlaybookSlot = "morning",
    settings: Settings | None = None,
) -> DailyPlaybook:
    """Build the weekday-specific Megawatt Brief operating checklist."""
    cfg = settings or get_settings()
    try:
        tz = ZoneInfo(cfg.playbook_timezone)
    except Exception:
        tz = ZoneInfo("Europe/Prague")

    local_now = now.astimezone(tz) if now is not None else datetime.now(tz)
    date_iso = local_now.date().isoformat()
    weekday_idx = local_now.weekday()  # 0=Mon ... 6=Sun
    weekday_name = local_now.strftime("%A")
    is_publish_day = weekday_idx in (0, 2, 4)  # Mon, Wed, Fri

    ops_url = cfg.ops_desk_url.rstrip("/")
    beehiiv_pub = cfg.beehiiv_pub_url.rstrip("/")
    issue_summary, issue_status = _format_issue_line(latest_issue)

    if slot == "publish":
        steps = (
            PlaybookStep(
                id="publish-beehiiv",
                channel="BEEHIIV",
                title="Verify today's Megawatt Brief issue is live on Beehiiv",
                detail=(
                    "If you haven't published or scheduled today's draft yet, open Ops Desk, "
                    "click 'Copy for Beehiiv', and hit Publish now (peak US+EU overlap window!)."
                ),
                links=(
                    ActionLink("Open Ops Desk", ops_url),
                    ActionLink("Open Beehiiv", BEEHIIV_APP_URL),
                ),
            ),
            PlaybookStep(
                id="publish-x-thread",
                channel="X",
                title="Drop 3-tweet Chart Thread on @MegawattBrief (US East awake!)",
                detail=(
                    "14:00 CET = 08:00 AM US East / 13:00 UK. Attach the 1200x675 PNG chart to Tweet #1 "
                    "(0 URLs in Tweet #1), verified US vs. EU bullets in Tweet #2, and live Beehiiv link in Tweet #3."
                ),
                links=(
                    ActionLink("X Sniper #1 (Top Voices)", X_SNIPER_VOICES_URL),
                    ActionLink("Open Ops Desk", ops_url),
                ),
            ),
            PlaybookStep(
                id="publish-linkedin-chart",
                channel="LINKEDIN",
                title="Post Chart natively on LinkedIn (Martin M.)",
                detail=(
                    "Upload the PNG chart + copy from Ops Desk in one combined post (no link in body). "
                    "Drop your live Beehiiv issue link in the 1st comment right after posting."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="publish-engage-sprint",
                channel="REDDIT",
                title="10-min engagement sprint (X + LinkedIn + Reddit)",
                detail=(
                    "Drop 3 sharp data replies on X (<260 chars, 0 links), 2 comments on LinkedIn energy posts, "
                    "and 1–2 casual comments on fresh Reddit threads."
                ),
                links=(
                    ActionLink("X AI Power", X_SNIPER_AI_POWER_URL),
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                ),
            ),
        )
        return DailyPlaybook(
            date_iso=date_iso,
            weekday_name=weekday_name,
            slot="publish",
            is_publish_day=True,
            theme="14:00 TRANSATLANTIC SOCIAL LAUNCH",
            estimated_minutes=15,
            steps=steps,
            latest_issue_summary=issue_summary,
            latest_issue_status=issue_status,
            extra_links=(
                ActionLink("Ops Desk", ops_url),
                ActionLink("Live Newsletter", beehiiv_pub),
            ),
        )

    # Morning daily checklist — every day covers X, LinkedIn, and Reddit!
    if is_publish_day:
        day_bonus = {
            0: "Check scraper health & review weekend filings in Ops Desk.",
            2: "Check Monday's open rate in Beehiiv (target 45%+) before publishing today's issue.",
            4: "Review weekly subscriber growth & top-performing chart before the weekend.",
        }[weekday_idx]
        steps = (
            PlaybookStep(
                id="beehiiv-publish",
                channel="BEEHIIV",
                title="Morning coffee (5 min): Review & schedule/publish today's fresh issue",
                detail=(
                    "Today's automated draft ran at 08:15 CET and is waiting in Ops Desk. "
                    "Click 'Copy for Beehiiv', paste into Beehiiv, and publish now or schedule for 13:00 CET."
                ),
                links=(
                    ActionLink("Open Ops Desk", ops_url),
                    ActionLink("Open Beehiiv", BEEHIIV_APP_URL),
                ),
            ),
            PlaybookStep(
                id="x-daily",
                channel="X",
                title="14:00 CET: Post Chart Thread + 3–5 sniper replies on @MegawattBrief",
                detail=(
                    "At 14:00 CET (US East 08:00 AM), post today's 3-tweet chart thread (PNG in Tweet #1, "
                    "link in Tweet #3) and leave 3–5 data-drop replies (<260 chars, 0 links)."
                ),
                links=(
                    ActionLink("X Top Voices", X_SNIPER_VOICES_URL),
                    ActionLink("X AI Power", X_SNIPER_AI_POWER_URL),
                ),
            ),
            PlaybookStep(
                id="linkedin-daily",
                channel="LINKEDIN",
                title="Post Chart on LinkedIn + 2–3 comments on energy feeds",
                detail=(
                    "Publish today's PNG chart natively on Martin M. (Beehiiv link in 1st comment) "
                    "and leave 2–3 sharp comments on Modo Energy, Data Center Dynamics, or Jesse Jenkins posts."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="reddit-daily",
                channel="REDDIT",
                title="Leave 1–2 casual, link-free comments on Reddit (<24h posts)",
                detail=(
                    "Keep daily karma climbing cleanly on r/datacenter (or r/energy once past 7d & 20 karma). "
                    "Keep comments natural, short, and 100% link-free."
                ),
                links=(
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                ),
            ),
            PlaybookStep(
                id="ops-check",
                channel="OPS",
                title="Quick 2-min Ops & KPI check",
                detail=day_bonus,
                links=(
                    ActionLink("Ops Desk", ops_url),
                    ActionLink("Live Site", beehiiv_pub),
                ),
            ),
        )
        theme = "MORNING PUBLISH + 14:00 SOCIAL LAUNCH"
        minutes = 20
    elif weekday_idx == 1:  # Tuesday
        steps = (
            PlaybookStep(
                id="x-tue",
                channel="X",
                title="Drop 4–5 sharp data replies on @MegawattBrief",
                detail=(
                    "Open Sniper Feeds #1–#3, find fresh posts (<10 replies), and reply with 1 verified "
                    "US/EU grid number (<260 chars, 0 links, 0 hashtags)."
                ),
                links=(
                    ActionLink("X Top Voices", X_SNIPER_VOICES_URL),
                    ActionLink("X Grid/BESS", X_SNIPER_GRID_BESS_URL),
                ),
            ),
            PlaybookStep(
                id="linkedin-tue",
                channel="LINKEDIN",
                title="3 comments on LinkedIn + follow 5 target accounts",
                detail=(
                    "Leave 3 data-backed comments on US/EU grid, BESS, or hyperscaler posts. "
                    "Click '+ Follow' (not bulk Connect) on 5 energy/data-center leaders."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="reddit-tue",
                channel="REDDIT",
                title="2–3 link-free comments on r/energy & r/datacenter",
                detail=(
                    "Sort by Top Today (<24h old, 30–300+ upvotes). Add one transatlantic filing number "
                    "(TenneT, NESO, EIA, FERC) to build karma toward 20+ for [OC] chart drops."
                ),
                links=(
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                ),
            ),
            PlaybookStep(
                id="beehiiv-swap",
                channel="BEEHIIV",
                title="Outreach: 1 Beehiiv Recommendation swap DM",
                detail=(
                    "Message 1 non-competing climate, AI-hardware, or energy-finance newsletter founder "
                    "(500–3,000 subs) to swap free Beehiiv Recommendations."
                ),
                links=(ActionLink("Open Beehiiv", BEEHIIV_APP_URL),),
            ),
        )
        theme = "DAILY GROWTH & AUDIENCE SNIPING"
        minutes = 15
    elif weekday_idx == 3:  # Thursday
        steps = (
            PlaybookStep(
                id="x-thu",
                channel="X",
                title="Drop 4–5 sniper replies + 1 standalone chart stat on X",
                detail=(
                    "Leave 4–5 sharp replies (<260 chars, 0 links) on X Sniper feeds, plus 1 punchy "
                    "US vs. EU stat post from Wednesday's issue."
                ),
                links=(
                    ActionLink("X Top Voices", X_SNIPER_VOICES_URL),
                    ActionLink("X AI Power", X_SNIPER_AI_POWER_URL),
                ),
            ),
            PlaybookStep(
                id="linkedin-thu",
                channel="LINKEDIN",
                title="3 sharp LinkedIn comments + engage on yesterday's post",
                detail=(
                    "Reply to anyone who commented on Wednesday's chart post, then leave 3 thoughtful "
                    "comments on fresh utility, BESS, or AI-power posts."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="reddit-thu",
                channel="REDDIT",
                title="Reddit [OC] Chart Drop (if >=20 karma) or 3 warmup comments",
                detail=(
                    "If karma >=20: post your best 1200x675 PNG chart natively as an [OC] Image Post "
                    "to ONE subreddit (r/energy or r/datacenter) with source + Beehiiv in 1st comment. "
                    "Otherwise post 3 link-free comments on fresh <24h threads."
                ),
                links=(
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                    ActionLink("r/CleanEnergy", REDDIT_CLEANENERGY_TOP_URL),
                ),
            ),
            PlaybookStep(
                id="ops-thu",
                channel="OPS",
                title="Check scraper health & reply to Beehiiv reader emails",
                detail=(
                    "Confirm all scouts ran green in Ops Desk ahead of Friday's issue and reply to "
                    "any subscriber responses to boost Primary Inbox placement."
                ),
                links=(
                    ActionLink("Open Ops Desk", ops_url),
                    ActionLink("Open Beehiiv", BEEHIIV_APP_URL),
                ),
            ),
        )
        theme = "REDDIT [OC] + MULTI-CHANNEL GROWTH"
        minutes = 20
    elif weekday_idx == 5:  # Saturday
        steps = (
            PlaybookStep(
                id="x-sat",
                channel="X",
                title="1 weekend chart/stat post + 2–3 replies on X",
                detail=(
                    "Post 1 clean US vs. EU comparison stat from this week's issues and leave 2–3 "
                    "concise replies on weekend grid/AI threads (<260 chars, 0 links)."
                ),
                links=(
                    ActionLink("X AI Power", X_SNIPER_AI_POWER_URL),
                    ActionLink("X Grid/BESS", X_SNIPER_GRID_BESS_URL),
                ),
            ),
            PlaybookStep(
                id="linkedin-sat",
                channel="LINKEDIN",
                title="2 comments on LinkedIn + review post impressions",
                detail=(
                    "Leave 2 sharp comments on weekend energy reads and check which chart format "
                    "drove the most profile views this week."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="reddit-sat",
                channel="REDDIT",
                title="2 link-free comments on top weekend Reddit threads",
                detail=(
                    "Drop 2 thoughtful comments on fresh <24h r/energy or r/datacenter posts and "
                    "check your comment karma progress."
                ),
                links=(
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                ),
            ),
            PlaybookStep(
                id="kpi-sat",
                channel="OPS",
                title="5-min Weekly KPI review in Beehiiv",
                detail=(
                    "Check Open Rate (target 45%+), CTR (4%+), and Acquisition Sources to see whether "
                    "X, LinkedIn, or Reddit brought the most subscribers."
                ),
                links=(ActionLink("Open Beehiiv", BEEHIIV_APP_URL),),
            ),
        )
        theme = "WEEKEND PULSE & WEEKLY KPIS"
        minutes = 15
    else:  # Sunday
        steps = (
            PlaybookStep(
                id="x-sun",
                channel="X",
                title="2–3 high-signal replies on X Sniper feeds",
                detail=(
                    "Scan weekend posts from Top Voices & AI Power feeds and drop 2–3 sharp "
                    "one-sentence data replies (<260 chars, 0 links)."
                ),
                links=(
                    ActionLink("X Top Voices", X_SNIPER_VOICES_URL),
                    ActionLink("X AI Power", X_SNIPER_AI_POWER_URL),
                ),
            ),
            PlaybookStep(
                id="linkedin-sun",
                channel="LINKEDIN",
                title="2 LinkedIn comments + follow 3–5 energy/DC leaders",
                detail=(
                    "Engage on 2 energy/data-center posts and follow a few new utility VPs or "
                    "BESS developers so Monday's feed is primed."
                ),
                links=(ActionLink("Open LinkedIn", LINKEDIN_FEED_URL),),
            ),
            PlaybookStep(
                id="reddit-sun",
                channel="REDDIT",
                title="2 link-free comments on r/energy or r/datacenter",
                detail=(
                    "Keep daily Reddit presence steady on fresh <24h threads with 30–300+ upvotes."
                ),
                links=(
                    ActionLink("r/energy Top", REDDIT_ENERGY_TOP_URL),
                    ActionLink("r/datacenter", REDDIT_DATACENTER_HOT_URL),
                ),
            ),
            PlaybookStep(
                id="ops-sun",
                channel="OPS",
                title="Verify Ops Desk scrapers are green for Monday",
                detail=(
                    "Quick 1-minute glance at scraper_runs so Monday's 12:00 CET automated issue "
                    "runs smoothly."
                ),
                links=(ActionLink("Open Ops Desk", ops_url),),
            ),
        )
        theme = "LIGHT ENGAGEMENT & MONDAY PREP"
        minutes = 10

    return DailyPlaybook(
        date_iso=date_iso,
        weekday_name=weekday_name,
        slot="morning",
        is_publish_day=is_publish_day,
        theme=theme,
        estimated_minutes=minutes,
        steps=steps,
        latest_issue_summary=issue_summary,
        latest_issue_status=issue_status,
        extra_links=(
            ActionLink("Ops Desk", ops_url),
            ActionLink("Beehiiv", BEEHIIV_APP_URL),
        ),
    )


def format_playbook_telegram_html(playbook: DailyPlaybook) -> str:
    """Format a DailyPlaybook as compact, clickable Telegram HTML (<4096 chars)."""
    icon = "🚀" if playbook.slot == "publish" else "⚡"
    slot_label = (
        "14:00 TRANSATLANTIC LAUNCH NUDGE"
        if playbook.slot == "publish"
        else "DAILY GROWTH PLAYBOOK"
    )

    lines: list[str] = [
        f"{icon} <b>MEGAWATT BRIEF — {html.escape(slot_label)}</b>",
        f"<b>{html.escape(playbook.weekday_name)}, {html.escape(playbook.date_iso)}</b> · "
        f"{html.escape(playbook.theme)} (~{playbook.estimated_minutes} min)",
    ]

    if playbook.latest_issue_summary:
        lines.append(f"📰 <i>Latest draft:</i> {html.escape(playbook.latest_issue_summary)}")

    lines.append("")

    for idx, step in enumerate(playbook.steps, start=1):
        link_html = ""
        if step.links:
            anchors = " · ".join(
                f'<a href="{html.escape(link.url, quote=True)}">{html.escape(link.label)}</a>'
                for link in step.links
            )
            link_html = f"\n    🔗 {anchors}"

        lines.append(
            f"<b>{idx}. [{html.escape(step.channel)}] {html.escape(step.title)}</b>\n"
            f"    {html.escape(step.detail)}{link_html}"
        )

    lines.append("")
    lines.append(f"🛡 <i>{html.escape(playbook.safety_note)}</i>")

    rendered = "\n".join(lines)
    return rendered[:4000]


async def send_daily_playbook_telegram(
    playbook: DailyPlaybook,
    *,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send the formatted DailyPlaybook to Telegram (fault-isolated, never crashes)."""
    cfg = settings or get_settings()
    tg_token = cfg.telegram_bot_token.get_secret_value().strip()
    tg_chat = str(cfg.telegram_chat_id or "").strip()
    text_html = format_playbook_telegram_html(playbook)

    if not tg_token or not tg_chat:
        return {"telegram": "skipped", "reason": "missing_credentials", "preview": text_html}

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        resp = await client.post(
            f"https://api.telegram.org/bot{tg_token}/sendMessage",
            json={
                "chat_id": tg_chat,
                "text": text_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        resp.raise_for_status()
        return {"telegram": "sent", "date": playbook.date_iso, "slot": playbook.slot}
    except Exception as exc:
        logger.warning("Daily playbook Telegram send failed (non-fatal): %s", exc)
        return {"telegram": f"failed: {type(exc).__name__}", "error": str(exc)}
    finally:
        if owns_client:
            await client.aclose()


PipelineMode = Literal["full", "scout", "editorial"]


async def trigger_github_pipeline_workflow(
    *,
    mode: PipelineMode = "full",
    dry_run: bool = False,
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Trigger `wattstack_pipeline.yml` via GitHub Actions `workflow_dispatch` (starts in ~3s)."""
    cfg = settings or get_settings()
    token = cfg.github_workflow_token.get_secret_value().strip()
    repo = cfg.github_repo.strip()
    workflow = cfg.github_pipeline_workflow.strip()
    ref = cfg.github_workflow_ref.strip() or "main"

    if not token or not repo or not workflow:
        return {"github": "skipped", "reason": "missing_github_workflow_token"}

    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    inputs: dict[str, str] = {"mode": mode}
    if dry_run:
        inputs["dry_run"] = "true"
    payload = {"ref": ref, "inputs": inputs}

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            detail = ""
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("message"):
                    detail = str(body["message"])
            except Exception:
                detail = resp.text[:160].strip()
            logger.warning(
                "GitHub workflow_dispatch HTTP %s (non-fatal): %s",
                resp.status_code,
                detail,
            )
            return {
                "github": f"failed: HTTP {resp.status_code}",
                "status_code": resp.status_code,
                "error": detail,
            }
        return {
            "github": "dispatched",
            "mode": mode,
            "repo": repo,
            "workflow": workflow,
            "status_code": resp.status_code,
        }
    except Exception as exc:
        logger.warning("GitHub workflow_dispatch failed (non-fatal): %s", exc)
        return {"github": f"failed: {type(exc).__name__}", "error": str(exc)}
    finally:
        if owns_client:
            await client.aclose()
