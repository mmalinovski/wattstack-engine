"""Tests for Brand Bible banned AI clichés (Engineering Standard #4)."""

from __future__ import annotations

from wattstack.llm.brand_bible import BANNED_CLICHES, find_brand_bible_violations


def test_detects_all_banned_cliches() -> None:
    sample = (
        "In today's rapidly evolving energy landscape, it is crucial to delve into "
        "how this game-changer underscores why utilities must navigate grid queues."
    )
    hits = find_brand_bible_violations(sample)
    for phrase in BANNED_CLICHES:
        assert phrase in hits


def test_clean_institutional_copy_passes() -> None:
    copy = (
        "PJM capacity clearing prices jumped to $269.92/MW-day for 2025/2026, "
        "reflecting 7.5 GW of Northern Virginia data center load additions and "
        "a 4.8-year median interconnection study backlog."
    )
    assert find_brand_bible_violations(copy) == []
