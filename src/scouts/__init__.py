"""Async US + EU primary-source ingestion layer (scouts) for WattStack Engine."""

from src.scouts.base import BaseScout, ScoutResult, ScoutSignal
from src.scouts.eu_feeds import EU_SCOUTS
from src.scouts.us_feeds import US_SCOUTS

ALL_SCOUTS = [*US_SCOUTS, *EU_SCOUTS]

__all__ = ["ALL_SCOUTS", "BaseScout", "EU_SCOUTS", "ScoutResult", "ScoutSignal", "US_SCOUTS"]
