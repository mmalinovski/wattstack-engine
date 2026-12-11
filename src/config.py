"""Centralized environment configuration loaded strictly via pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from `.env` and environment variables.

    Engineering Standard #1: Never hardcode API keys; always load from `.env`.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime
    wattstack_env: Literal["development", "staging", "production"] = "development"
    wattstack_log_level: str = "INFO"

    # Google GenAI SDK (google-genai)
    gemini_api_key: SecretStr = Field(default=SecretStr(""), description="Google GenAI API key")
    gemini_flash_model: str = Field(
        default="gemini-2.5-flash",
        description="Fast model for triage, translation, and structured extraction.",
    )
    gemini_pro_model: str = Field(
        default="gemini-2.5-pro",
        description="Reasoning model for deep research, writing, and fact-checking.",
    )
    gemini_embedding_model: str = Field(default="text-embedding-004")

    # Supabase (PostgreSQL + pgvector + Auth)
    supabase_url: str = Field(default="", description="Supabase project URL")
    supabase_service_role_key: SecretStr = Field(
        default=SecretStr(""),
        description="Supabase secret/service_role key for server-side ingestion & publishing",
    )
    supabase_anon_key: SecretStr = Field(
        default=SecretStr(""),
        description="Optional Supabase publishable/anon key for user Auth sign-in",
    )

    # Ops Dashboard Auth (Supabase Auth + email allowlist)
    dashboard_auth_enabled: bool = Field(
        default=False,
        description="Require Supabase Auth login for the Ops Dashboard (auto-enforced when admin emails are set or in production).",
    )
    dashboard_admin_emails: str = Field(
        default="",
        description="Comma-separated allowlist of admin emails permitted to access the Ops Dashboard.",
    )

    # Vector similarity deduplication (cosine similarity > 0.88)
    vector_dedup_threshold: float = Field(default=0.88, ge=0.0, le=1.0)
    embedding_dimensions: int = Field(default=768, ge=1)

    # Primary regulatory / grid data sources & Firecrawl
    entsoe_api_token: SecretStr = Field(default=SecretStr(""))
    pjm_api_key: SecretStr = Field(default=SecretStr(""))
    firecrawl_api_key: SecretStr = Field(default=SecretStr(""))
    firecrawl_base_url: str = Field(default="https://api.firecrawl.dev/v1")
    sec_user_agent: str = Field(
        default="WattStackEngine/0.1 (research@wattstack.io)",
        description="SEC EDGAR requires an identifying User-Agent header.",
    )

    # Publishing channels & Exception-Only automation
    auto_publish: bool = Field(
        default=False,
        description="Exception-Only mode: auto-schedule when qa_score >= 9.0 and fact_check_passed.",
    )
    supabase_chart_bucket: str = Field(default="charts")
    sponsor_url: str = Field(default="https://tally.so/r/gb04vJ")
    sponsor_footer_cta: str = Field(
        default="Reach US & EU AI data center power, grid, and BESS decision-makers."
    )

    beehiiv_api_key: SecretStr = Field(default=SecretStr(""))
    beehiiv_publication_id: str = Field(default="")

    social_provider: Literal["typefully", "buffer", "webhook"] = Field(default="typefully")
    typefully_api_key: SecretStr = Field(default=SecretStr(""))
    buffer_access_token: SecretStr = Field(default=SecretStr(""))
    buffer_linkedin_profile_id: str = Field(default="")
    buffer_x_profile_id: str = Field(default="")
    social_webhook_url: str = Field(default="")
    social_schedule_hour_est: int = Field(default=8, ge=0, le=23)

    # Ops Notifications (Telegram / Slack) & Daily Playbook
    telegram_bot_token: SecretStr = Field(default=SecretStr(""))
    telegram_chat_id: str = Field(default="")
    slack_webhook_url: SecretStr = Field(default=SecretStr(""))
    ops_desk_url: str = Field(
        default="https://wattstack-engine-production.up.railway.app",
        description="Public URL of the Megawatt Brief Ops Desk for daily playbook links.",
    )
    beehiiv_pub_url: str = Field(
        default="https://megawatt-brief.beehiiv.com",
        description="Public Beehiiv newsletter URL.",
    )
    playbook_timezone: str = Field(
        default="Europe/Prague",
        description="IANA timezone used to render daily playbook dates and weekday plans.",
    )
    playbook_scheduler_enabled: bool = Field(
        default=True,
        description="Run the exact-time 08:15 / 09:00 / 14:00 CET scheduler inside the Ops Desk server.",
    )
    github_workflow_token: SecretStr = Field(
        default=SecretStr(""),
        description="Fine-grained GitHub PAT (Actions:write) to trigger GitHub Actions via workflow_dispatch.",
    )
    github_repo: str = Field(
        default="mmalinovski/wattstack-engine",
        description="GitHub owner/repo for workflow_dispatch pipeline triggers.",
    )
    github_pipeline_workflow: str = Field(
        default="wattstack_pipeline.yml",
        description="GitHub Actions workflow filename for the WattStack pipeline.",
    )
    github_workflow_ref: str = Field(
        default="main",
        description="Git branch ref used when dispatching GitHub Actions workflows.",
    )

    linkedin_access_token: SecretStr = Field(default=SecretStr(""))
    linkedin_author_urn: str = Field(default="")

    x_api_key: SecretStr = Field(default=SecretStr(""))
    x_api_secret: SecretStr = Field(default=SecretStr(""))
    x_access_token: SecretStr = Field(default=SecretStr(""))
    x_access_token_secret: SecretStr = Field(default=SecretStr(""))

    # Chart rendering (1200x675 crisp PNG via Playwright)
    chart_output_dir: Path = Field(default=Path("output/charts"))
    chart_width: int = Field(default=1200)
    chart_height: int = Field(default=675)

    # Editorial loop guardrails
    max_fact_check_revisions: int = Field(default=2, ge=0, le=5)

    # Admin UI (FastAPI + HTMX)
    admin_host: str = Field(default="127.0.0.1")
    admin_port: int = Field(default=8000, ge=1, le=65535)
    admin_basic_auth_token: SecretStr = Field(default=SecretStr(""))

    @property
    def has_supabase(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key.get_secret_value())

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key.get_secret_value())

    @property
    def admin_email_allowlist(self) -> set[str]:
        return {
            email.strip().lower()
            for email in self.dashboard_admin_emails.split(",")
            if email.strip()
        }

    @property
    def require_dashboard_auth(self) -> bool:
        return bool(
            self.dashboard_auth_enabled
            or self.admin_email_allowlist
            or self.wattstack_env == "production"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
