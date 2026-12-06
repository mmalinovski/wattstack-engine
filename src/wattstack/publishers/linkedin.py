"""LinkedIn daily chart + B2B insight publisher."""

from __future__ import annotations

from pathlib import Path

import httpx

from wattstack.config import Settings, get_settings
from wattstack.db.client import SignalRepository
from wattstack.db.models import ChartAsset, EditorialDraft, PublicationRecord, utc_now


class LinkedInPublisher:
    """Publishes daily WattStack data charts and numbers-first commentary to LinkedIn."""

    api_base = "https://api.linkedin.com/rest"
    api_version = "202501"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def publish_daily_chart(
        self,
        draft: EditorialDraft,
        chart: ChartAsset,
        repo: SignalRepository,
    ) -> PublicationRecord:
        if draft.fact_check_status != "passed":
            raise ValueError(
                "Refusing to publish to LinkedIn: fact_check_status must be 'passed'."
            )

        token = self.settings.linkedin_access_token.get_secret_value()
        author = self.settings.linkedin_author_urn
        if not token or not author:
            raise RuntimeError("Set LINKEDIN_ACCESS_TOKEN and LINKEDIN_AUTHOR_URN in .env.")

        record = PublicationRecord(
            draft_id=draft.id,
            chart_asset_id=chart.id,
            channel="linkedin",
            status="queued",
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Linkedin-Version": self.api_version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                image_urn: str | None = None
                if chart.png_path and Path(chart.png_path).exists():
                    init_resp = await client.post(
                        f"{self.api_base}/images?action=initializeUpload",
                        headers=headers,
                        json={"initializeUploadRequest": {"owner": author}},
                    )
                    init_resp.raise_for_status()
                    upload_val = init_resp.json()["value"]
                    upload_url = upload_val["uploadUrl"]
                    image_urn = upload_val["image"]

                    png_bytes = Path(chart.png_path).read_bytes()
                    put_resp = await client.put(
                        upload_url,
                        headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                        content=png_bytes,
                    )
                    put_resp.raise_for_status()

                post_body: dict[str, object] = {
                    "author": author,
                    "commentary": f"{draft.title}\n\n{draft.body_markdown}",
                    "visibility": "PUBLIC",
                    "distribution": {
                        "feedDistribution": "MAIN_FEED",
                        "targetEntities": [],
                        "thirdPartyDistributionChannels": [],
                    },
                    "lifecycleState": "PUBLISHED",
                }
                if image_urn:
                    post_body["content"] = {"media": {"title": chart.title, "id": image_urn}}

                post_resp = await client.post(
                    f"{self.api_base}/posts",
                    headers=headers,
                    json=post_body,
                )
                post_resp.raise_for_status()
                record.external_post_id = post_resp.headers.get("x-restli-id")
                record.status = "published"
                record.published_at = utc_now()
        except Exception as exc:
            record.status = "failed"
            record.error_message = str(exc)[:1000]
            repo.log_publication(record)
            raise

        return repo.log_publication(record)
