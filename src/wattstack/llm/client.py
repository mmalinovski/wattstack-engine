"""Google GenAI SDK wrapper routing Flash (triage/extraction) and Pro (research/writing/fact-check)."""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel

from wattstack.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)


class GeminiClient:
    """Thin wrapper over `google-genai` enforcing WattStack's Flash vs Pro model routing."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        if not self.settings.has_gemini:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Set it in `.env` before invoking Gemini."
            )
        from google import genai

        self._client = genai.Client(
            api_key=self.settings.gemini_api_key.get_secret_value(),
            http_options={"api_version": "v1beta"},
        )

    def generate_flash_structured(
        self,
        prompt: str,
        response_schema: type[T],
        system_instruction: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        """Use `gemini-2.5-flash` for triage, translation, and structured extraction."""
        return self._generate_structured(
            model=self.settings.gemini_flash_model,
            prompt=prompt,
            response_schema=response_schema,
            system_instruction=system_instruction,
            temperature=temperature,
        )

    def generate_pro_structured(
        self,
        prompt: str,
        response_schema: type[T],
        system_instruction: str | None = None,
        temperature: float = 0.2,
    ) -> T:
        """Use `gemini-2.5-pro` for deep research, writing, and fact-checking."""
        return self._generate_structured(
            model=self.settings.gemini_pro_model,
            prompt=prompt,
            response_schema=response_schema,
            system_instruction=system_instruction,
            temperature=temperature,
        )

    def _generate_structured(
        self,
        model: str,
        prompt: str,
        response_schema: type[T],
        system_instruction: str | None,
        temperature: float,
    ) -> T:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=response_schema,
        )
        response = self._client.models.generate_content(
            model=model,
            contents=prompt,
            config=config,
        )
        if not response.text:
            raise ValueError(f"Empty response from Gemini model '{model}'.")
        return response_schema.model_validate_json(response.text)

    def embed_text(self, text: str) -> list[float]:
        """Generate a 768-dim embedding for pgvector storage and retrieval."""
        response = self._client.models.embed_content(
            model=self.settings.gemini_embedding_model,
            contents=text,
        )
        embeddings = getattr(response, "embeddings", None) or []
        if not embeddings:
            raise ValueError("No embeddings returned by Gemini.")
        return list(embeddings[0].values)
