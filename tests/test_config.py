"""Tests for pydantic-settings configuration (Engineering Standard #1)."""

from __future__ import annotations

from wattstack.config import Settings


def test_default_models_and_no_hardcoded_secrets(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    settings = Settings(_env_file=None)
    assert settings.gemini_flash_model == "gemini-2.5-flash"
    assert settings.gemini_pro_model == "gemini-2.5-pro"
    assert settings.gemini_api_key.get_secret_value() == ""
    assert settings.supabase_service_role_key.get_secret_value() == ""
    assert settings.chart_width == 1200
    assert settings.chart_height == 675
    assert not settings.has_gemini
    assert not settings.has_supabase


def test_settings_loads_from_env(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-secret")

    settings = Settings(_env_file=None)
    assert settings.has_gemini
    assert settings.has_supabase
    assert settings.gemini_api_key.get_secret_value() == "test-key-123"
