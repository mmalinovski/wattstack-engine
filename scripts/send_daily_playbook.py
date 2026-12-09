"""CLI entrypoint to send the daily Megawatt Brief action playbook to Telegram.

Usage:
    uv run python scripts/send_daily_playbook.py --slot morning
    uv run python scripts/send_daily_playbook.py --slot publish
    uv run python scripts/send_daily_playbook.py --slot morning --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_settings  # noqa: E402
from src.dashboard.app import DashboardStore  # noqa: E402
from src.publishers.playbook import (  # noqa: E402
    PlaybookSlot,
    build_daily_playbook,
    format_playbook_telegram_html,
    send_daily_playbook_telegram,
)

logger = logging.getLogger("wattstack.daily_playbook")


async def run(
    *,
    slot: PlaybookSlot,
    dry_run: bool = False,
    date_override: str | None = None,
) -> dict[str, object]:
    settings = get_settings()
    tz = ZoneInfo(settings.playbook_timezone)

    now_dt: datetime | None = None
    if date_override:
        parsed = datetime.strptime(date_override, "%Y-%m-%d")
        now_dt = parsed.replace(hour=9, minute=0, tzinfo=tz)

    latest_issue = None
    if settings.has_supabase:
        try:
            store = DashboardStore(settings=settings)
            latest_issue = store.get_latest_issue()
        except Exception as exc:
            logger.warning("Could not fetch latest issue from Supabase (continuing): %s", exc)

    playbook = build_daily_playbook(
        now=now_dt,
        latest_issue=latest_issue,
        slot=slot,
        settings=settings,
    )

    if dry_run:
        print(format_playbook_telegram_html(playbook))
        return {"telegram": "dry_run", "date": playbook.date_iso, "slot": playbook.slot}

    result = await send_daily_playbook_telegram(playbook, settings=settings)
    logger.info("Daily playbook delivery: %s", result)
    print(f"Daily playbook ({playbook.weekday_name} {playbook.date_iso}, slot={slot}): {result}")
    return result


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="Send Megawatt Brief daily playbook to Telegram")
    parser.add_argument(
        "--slot",
        choices=["morning", "publish"],
        default="morning",
        help="morning = 09:00 CET daily plan; publish = 12:30 CET Mon/Wed/Fri publish sprint",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print formatted playbook without calling Telegram",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Optional YYYY-MM-DD override to preview a specific weekday",
    )
    args = parser.parse_args()
    asyncio.run(run(slot=args.slot, dry_run=args.dry_run, date_override=args.date))


if __name__ == "__main__":
    main()
