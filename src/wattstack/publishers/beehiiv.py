"""Beehiiv v2 newsletter publisher for WattStack's 3x/week B2B briefing."""

from __future__ import annotations

import httpx

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import EditorialDraft, PublicationRecord, utc_now


class BeehiivPublisher:
    """Publishes verified editorial drafts to Beehiiv via the v2 Posts API."""

    base_url = "https://api.beehiiv.com/v2"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def publish_draft(
        self,
        draft: EditorialDraft,
        repo: SignalRepository,
        status: str = "draft",
    ) -> PublicationRecord:
        """Create a Beehiiv post (defaults to `draft` until human approval)."""
        if draft.fact_check_status != "passed":
            raise ValueError(
                "Refusing to publish draft to Beehiiv: fact_check_status must be 'passed'."
            )

        api_key = self.settings.beehiiv_api_key.get_secret_value()
        pub_id = self.settings.beehiiv_publication_id
        if not api_key or not pub_id:
            raise RuntimeError("Set BEEHIIV_API_KEY and BEEHIIV_PUBLICATION_ID in .env.")

        record = PublicationRecord(draft_id=draft.id, channel="beehiiv", status="queued")
        url = f"{self.base_url}/publications/{pub_id}/posts"
        payload = {
            "title": draft.title,
            "subtitle": draft.subtitle or "",
            "content_markdown": draft.body_markdown,
            "status": status,
        }

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json().get("data", {})
            record.external_post_id = data.get("id")
            record.external_url = data.get("web_url")
            record.status = "published" if status == "confirmed" else "drafted"
            record.published_at = utc_now() if status == "confirmed" else None
        except Exception as exc:
            record.status = "failed"
            record.error_message = str(exc)[:1000]
            repo.log_publication(record)
            raise

        return repo.log_publication(record)
