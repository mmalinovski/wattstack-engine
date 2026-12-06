"""X (Twitter) daily chart publisher via X API v2."""

from __future__ import annotations

import httpx

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import ChartAsset, EditorialDraft, PublicationRecord, utc_now


class XPublisher:
    """Publishes daily WattStack chart commentary to X."""

    tweets_url = "https://api.x.com/2/tweets"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def publish_daily_chart(
        self,
        draft: EditorialDraft,
        chart: ChartAsset,
        repo: SignalRepository,
        media_id: str | None = None,
    ) -> PublicationRecord:
        if draft.fact_check_status != "passed":
            raise ValueError("Refusing to publish to X: fact_check_status must be 'passed'.")

        bearer = self.settings.x_access_token.get_secret_value()
        if not bearer:
            raise RuntimeError("Set X_ACCESS_TOKEN (OAuth 2.0 user context token) in .env.")

        record = PublicationRecord(
            draft_id=draft.id,
            chart_asset_id=chart.id,
            channel="x",
            status="queued",
        )
        # Keep post tight and numbers-first within X character budget.
        text = f"{draft.title}\n\n{draft.body_markdown}".strip()
        if len(text) > 275:
            text = text[:272].rstrip() + "..."

        payload: dict[str, object] = {"text": text}
        if media_id:
            payload["media"] = {"media_ids": [media_id]}

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    self.tweets_url,
                    headers={
                        "Authorization": f"Bearer {bearer}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                tweet_id = resp.json().get("data", {}).get("id")
                record.external_post_id = tweet_id
                record.external_url = f"https://x.com/i/web/status/{tweet_id}" if tweet_id else None
                record.status = "published"
                record.published_at = utc_now()
        except Exception as exc:
            record.status = "failed"
            record.error_message = str(exc)[:1000]
            repo.log_publication(record)
            raise

        return repo.log_publication(record)
