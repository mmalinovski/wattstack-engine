#!/usr/bin/env python3
"""Create a confirmed Supabase Auth admin user for the WattStack Ops Dashboard.

Usage:
    uv run python scripts/create_admin_user.py --email you@example.com
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.db import get_supabase_client  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a confirmed Supabase Auth admin user.")
    parser.add_argument("--email", required=True, help="Admin email address.")
    args = parser.parse_args()

    password = getpass.getpass("Enter password (min 8 chars): ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Error: passwords do not match.", file=sys.stderr)
        return 1
    if len(password) < 8:
        print("Error: password must be at least 8 characters.", file=sys.stderr)
        return 1

    sb = get_supabase_client()
    resp = sb.auth.admin.create_user(
        {
            "email": args.email.strip().lower(),
            "password": password,
            "email_confirm": True,
        }
    )
    user = getattr(resp, "user", None)
    print(f"Created confirmed admin user: {getattr(user, 'email', args.email)} (id={getattr(user, 'id', 'ok')})")
    print(f"Add to .env: DASHBOARD_AUTH_ENABLED=true and DASHBOARD_ADMIN_EMAILS={args.email.strip().lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
