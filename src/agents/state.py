"""Shared LangGraph state, Pydantic structured output schemas, Gemini helpers, and Brand Bible rules."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Literal, TypedDict, TypeVar

from pydantic import BaseModel, Field

from src.config import Settings, get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
_GENAI_CLIENT_CACHE: dict[str, Any] = {}

# Engineering Standard #4: strictly banned AI clichés & corporate consulting filler
BANNED_CLICHES: tuple[str, ...] = (
    "delve",
    "landscape",
    "game-changer",
    "crucial",
    "underscores",
    "navigate",
    "in today's rapidly evolving",
    "unprecedented",
    "heightened scrutiny",
    "heightened regulatory",
    "rapidly growing",
    "massive power consumers",
    "comes alongside",
    "signaling that",
    "directly impacting",
    "continues to scale",
    "align their project pipelines",
    "primary financial levers",
)

BRAND_BIBLE_PROMPT = """You are the lead energy-markets columnist and editor for Megawatt Brief (Transatlantic US + EU AI Data Center Power, Grid Queues, and Battery Storage).

VOICE & NARRATIVE CRAFT (Stratechery meets SemiAnalysis & Bloomberg Energy):
- Write a STORY with a sharp point of view — NEVER a dry press-release summary or consulting slide.
- Every issue must frame ONE clear paradox, tension, or fight (e.g., record capex vs. physical copper/substation scarcity; software-speed AI demand colliding with decade-long grid physics).
- Connect the dots: weave the Lead Signal together with 1-2 other verified filings from this cycle so the reader sees the *pattern*, not isolated headlines.
- Sentence rhythm matters: alternate crisp 6-10 word punchy sentences with dense, data-backed lines. Address the reader directly like a sharp peer, using fresh phrasing every issue (never fall back on stock newsletter catchphrases).
- Call out winners and losers bluntly (hyperscalers, BESS developers, TSOs, utilities, equipment OEMs).
- Zero corporate-report filler ("continues to scale its balance sheet", "addressing severe bottlenecks", "align their project pipelines", "mega-projects", "marks a major step").
- Always spell the roundup heading literally: `## Transatlantic Radar`.
- STRICTLY BANNED WORDS/PHRASES (never use any casing or inflection):
  "delve", "landscape", "game-changer", "crucial", "underscores", "navigate", "in today's rapidly evolving",
  "unprecedented", "heightened scrutiny", "heightened regulatory", "rapidly growing",
  "massive power consumers", "comes alongside", "signaling that", "directly impacting",
  "continues to scale", "align their project pipelines", "primary financial levers".

FACT-CHECKING LAW (SACRED):
- Analysis, thesis, and plain-English explanation are encouraged — INVENTED FACTS ARE FORBIDDEN.
- Every number, MW/GW/MWh figure, currency amount, date, docket, entity, and URL MUST trace directly to the supplied `raw_signals` rows and exact `raw_url`.
- Never invent, extrapolate, or alter any figure not explicitly present in `raw_signals`.
"""


class ExtractedHardMetrics(BaseModel):
    mw: float | None = Field(default=None, description="Capacity in MW (convert GW to MW if stated)")
    capex: float | None = Field(default=None, description="Numeric capital expenditure or tariff value")
    currency: str | None = Field(default=None, description="ISO currency code e.g. USD, EUR, GBP")
    location: str | None = Field(default=None, description="ISO/TSO zone, state, or country")
    timeline: str | None = Field(default=None, description="Delivery year, effective date, or queue wait")
    raw_quotes: list[str] = Field(
        default_factory=list,
        description="Short verbatim excerpts from the raw signal supporting every extracted metric",
    )


class TriagedSignalResult(BaseModel):
    raw_signal_id: str
    is_pr_fluff: bool = Field(description="True if marketing/PR fluff with no hard operational/financial facts")
    english_summary: str = Field(description="Crisp 1-2 sentence English summary (translated if non-English)")
    impact_score: int = Field(ge=1, le=10, description="1-10 impact score for AI Data Center Power")
    category: Literal["data_center_power", "grid_queue", "bess", "regulatory", "equipment_oem"]
    entities: list[str] = Field(default_factory=list, description="Key utilities, TSOs, hyperscalers, OEMs")
    metrics: ExtractedHardMetrics = Field(default_factory=ExtractedHardMetrics)


class TriageBatchResponse(BaseModel):
    events: list[TriagedSignalResult]


class ChartDatasetItem(BaseModel):
    label: str
    data: list[float]
    color: Literal["amber", "ice_blue", "slate_light"] = "amber"


class ChartSpecPayload(BaseModel):
    chart_type: Literal["bar", "horizontalBar", "line", "stackedBar"] = "bar"
    title: str
    subtitle: str
    y_axis_label: str
    x_axis_label: str = ""
    labels: list[str]
    datasets: list[ChartDatasetItem]
    source_attribution: str
    value_suffix: str = ""
    raw_signal_ids: list[str] = Field(default_factory=list)


class WriterPackage(BaseModel):
    subject_lines: list[str] = Field(min_length=3, max_length=3)
    preview_text: str = Field(
        default="",
        description="Crisp 70-130 character email inbox preview teaser complementing the subject line.",
    )
    newsletter_markdown: str
    linkedin_post: str
    x_thread: list[str] = Field(min_length=2, max_length=6)


class VerifierCriticResult(BaseModel):
    fact_check_passed: bool
    unsupported_claims: list[str] = Field(default_factory=list)
    editor_score: float = Field(ge=1.0, le=10.0)
    brand_bible_notes: list[str] = Field(default_factory=list)
    revision_notes: str = ""


class EditorialState(TypedDict, total=False):
    # Inputs
    raw_signals: list[dict[str, Any]]
    mock_entities: list[dict[str, Any]]
    dry_run: bool
    use_mock_llm: bool
    chart_output_path: str

    # Stage 1: Triage
    scored_events: list[dict[str, Any]]

    # Stage 2: Researcher
    lead_signal: dict[str, Any]
    radar_events: list[dict[str, Any]]
    entity_context: list[dict[str, Any]]
    chart_dataset: dict[str, Any]

    # Stage 3: Chart Maker
    chart_path: str

    # Stage 4: Writer
    subject_lines: list[str]
    preview_text: str
    newsletter_markdown: str
    linkedin_post: str
    x_thread: list[str]

    # Stage 5: Verifier / Critic
    fact_check_passed: bool
    unsupported_claims: list[str]
    editor_score: float
    brand_bible_violations: list[str]
    revision_notes: str
    revision_count: int
    max_revisions: int
    final_status: Literal["approved_ready", "needs_human_review", "aborted"]


def find_cliche_violations(text: str) -> list[str]:
    """Deterministically detect every banned AI cliché (any casing/inflection)."""
    hits: list[str] = []
    for phrase in BANNED_CLICHES:
        pattern = re.compile(rf"\b{re.escape(phrase)}\w*\b", re.IGNORECASE)
        if pattern.search(text):
            hits.append(phrase)
    return hits


def compact_json(obj: Any) -> str:
    """Serialize prompt JSON compactly without indentation bloat (~25% fewer input tokens)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def _get_cached_genai_client(api_key: str) -> Any:
    client = _GENAI_CLIENT_CACHE.get(api_key)
    if client is None:
        from google import genai

        client = genai.Client(
            api_key=api_key,
            http_options={"api_version": "v1beta", "timeout": 90_000},
        )
        _GENAI_CLIENT_CACHE[api_key] = client
    return client


def call_gemini_structured(
    *,
    model: str,
    prompt: str,
    response_schema: type[T],
    system_instruction: str,
    temperature: float = 0.15,
    thinking_budget: int | None = None,
    settings: Settings | None = None,
) -> T:
    """Invoke `google-genai` with cached HTTP client, strict Pydantic JSON schema, and 503/429/404 fallback."""
    cfg = settings or get_settings()
    if not cfg.has_gemini:
        raise RuntimeError("GEMINI_API_KEY is not configured in `.env`.")
    from google.genai import errors as genai_errors
    from google.genai import types

    client = _get_cached_genai_client(cfg.gemini_api_key.get_secret_value().strip())
    candidate_models = list(
        dict.fromkeys([model, "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3-flash-preview"])
    )
    last_err: Exception | None = None

    for candidate in candidate_models:
        use_thinking = thinking_budget is not None
        for attempt in range(3):
            started = time.perf_counter()
            config_kwargs: dict[str, Any] = {
                "system_instruction": system_instruction,
                "temperature": temperature,
                "response_mime_type": "application/json",
                "response_schema": response_schema,
            }
            if use_thinking and hasattr(types, "ThinkingConfig"):
                config_kwargs["thinking_config"] = types.ThinkingConfig(
                    thinking_budget=thinking_budget
                )
            try:
                response = client.models.generate_content(
                    model=candidate,
                    contents=prompt,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                if not response.text:
                    raise ValueError(f"Gemini model '{candidate}' returned an empty payload.")
                elapsed = time.perf_counter() - started
                logger.info(
                    "Gemini '%s' (%s) completed in %.1fs",
                    candidate,
                    response_schema.__name__,
                    elapsed,
                )
                return response_schema.model_validate_json(response.text)
            except genai_errors.APIError as exc:
                last_err = exc
                if exc.code == 400 and use_thinking:
                    # Gracefully fall back if a candidate model rejects ThinkingConfig
                    use_thinking = False
                    continue
                if exc.code in (404, 429, 504):
                    # 404 = unavailable; 429 = quota exhausted; 504 = slow model timeout -> immediately try next model
                    break
                if exc.code in (500, 502, 503):
                    time.sleep(2.5 * (attempt + 1))
                    continue
                raise
            except TimeoutError as exc:
                last_err = exc
                logger.warning("Gemini '%s' timed out; switching fallback model.", candidate)
                break

    raise last_err or RuntimeError("All Gemini model attempts failed.")
