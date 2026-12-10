"""Stage-agnostic Gemini LLM router built on the official `google-genai` SDK.

Handles:
- Tiered model routing (`fast` for PLAN/VISUAL_QA, `code` for GENERATE_CODE/FIX_ERROR).
- Env-configurable model fallback chains (`GEMINI_FAST_MODELS`, `GEMINI_CODE_MODELS`).
- Automatic fallback on transient 429 / 5xx / timeout / malformed-JSON errors with separate backoff tracking.
- Strict BYOK isolation: when `is_byok=True`, NEVER falls back to `os.environ["GEMINI_API_KEY"]`.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from manimator.contracts import LLMStructuredResponse, LLMTextResponse, LLMUsage
from manimator.scrubbing import BYOKError, validate_byok_key_format

ModelTier = Literal["fast", "code"]
T = TypeVar("T", bound=BaseModel)

DEFAULT_FAST_MODELS: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite-preview",
)
DEFAULT_CODE_MODELS: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite-preview",
)

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
_TRANSIENT_CODE_RE = re.compile(r"\b(?:500|502|503|504)\b")
_RATE_LIMIT_CODE_RE = re.compile(r"\b429\b")


class LLMError(Exception):
    """Base error raised by LLMRouter."""

    safe_error_kind: str = "unavailable"


class LLMAuthError(LLMError):
    """Raised on 401/403/invalid-key authentication failure (never retried across fallback models)."""

    safe_error_kind: str = "auth"


class LLMRateLimitError(LLMError):
    """Raised when all fallback models are exhausted by 429 rate limits."""

    safe_error_kind: str = "rate_limit"


class LLMUnavailableError(LLMError):
    """Raised when all fallback models fail with transient/server/malformed-output errors."""

    safe_error_kind: str = "unavailable"


def _parse_model_list(env_value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if not env_value:
        return default
    models = tuple(m.strip() for m in env_value.split(",") if m.strip())
    return models or default


def _normalize_explicit_models(models: Sequence[str], label: str) -> tuple[str, ...]:
    cleaned = tuple(m.strip() for m in models if isinstance(m, str) and m.strip())
    if not cleaned:
        raise ValueError(f"{label} must contain at least one non-empty model name.")
    return cleaned


def _strip_json_fence(raw_text: str) -> str:
    text = raw_text.strip()
    match = _JSON_FENCE_RE.match(text)
    return match.group(1).strip() if match else text


def _classify_error(exc: BaseException) -> Literal["auth", "rate_limit", "transient", "fatal"]:
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = str(exc).lower()

    if status in (401, 403) or any(
        phrase in msg
        for phrase in (
            "api_key_invalid",
            "api key not valid",
            "api key expired",
            "api key not found",
            "permission_denied",
        )
    ):
        return "auth"

    if status == 429:
        return "rate_limit"
    if status == 404:
        return "transient"  # Allow falling back if a configured model ID is retired/unavailable
    if isinstance(status, int) and 500 <= status < 600:
        return "transient"
    if status in (400, 422):
        return "fatal"
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "transient"

    if _RATE_LIMIT_CODE_RE.search(msg) or "resource_exhausted" in msg or "rate limit" in msg:
        return "rate_limit"
    if _TRANSIENT_CODE_RE.search(msg) or "timed out" in msg or "unavailable" in msg:
        return "transient"
    return "fatal"


def _extract_usage(response: Any, model: str, latency_ms: int, backoff_ms: int) -> LLMUsage:
    meta = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(meta, "prompt_token_count", 0) or 0) if meta else 0
    out_tok = int(getattr(meta, "candidates_token_count", 0) or 0) if meta else 0
    return LLMUsage(
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        latency_ms=latency_ms,
        backoff_ms=backoff_ms,
    )


class LLMRouter:
    """Deep, stage-agnostic Gemini client wrapper with fallback routing and BYOK isolation."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        is_byok: bool = False,
        fast_models: Sequence[str] | None = None,
        code_models: Sequence[str] | None = None,
        client_factory: Callable[[str], Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        backoff_base_s: float = 0.5,
    ) -> None:
        if not math.isfinite(backoff_base_s) or backoff_base_s < 0:
            raise ValueError("backoff_base_s must be a finite non-negative number.")

        self._is_byok = is_byok
        self._sleep_fn = sleep_fn
        self._backoff_base_s = backoff_base_s

        if is_byok:
            if not api_key or not validate_byok_key_format(api_key):
                raise BYOKError("A valid Gemini API key is required in BYOK mode.")
            resolved_key = api_key.strip()
        else:
            explicit = api_key.strip() if isinstance(api_key, str) else ""
            resolved_key = explicit or (os.getenv("GEMINI_API_KEY") or "").strip()
            if not resolved_key:
                raise LLMAuthError("Hosted GEMINI_API_KEY is not configured.")

        self._fast_models = (
            _normalize_explicit_models(fast_models, "fast_models")
            if fast_models is not None
            else _parse_model_list(os.getenv("GEMINI_FAST_MODELS"), DEFAULT_FAST_MODELS)
        )
        self._code_models = (
            _normalize_explicit_models(code_models, "code_models")
            if code_models is not None
            else _parse_model_list(os.getenv("GEMINI_CODE_MODELS"), DEFAULT_CODE_MODELS)
        )

        factory = client_factory or (
            lambda k: genai.Client(api_key=k, http_options=types.HttpOptions(timeout=60_000))
        )
        self._client = factory(resolved_key)

    def models_for_tier(self, tier: ModelTier) -> tuple[str, ...]:
        if tier == "fast":
            return self._fast_models
        if tier == "code":
            return self._code_models
        raise ValueError(f"Unsupported model tier: {tier!r}")

    def generate_text(
        self,
        tier: ModelTier,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
    ) -> LLMTextResponse:
        config = types.GenerateContentConfig(
            system_instruction=system.strip() or None,
            temperature=temperature,
        )

        def _parse_text(response: Any, usage: LLMUsage) -> LLMTextResponse:
            text = (getattr(response, "text", None) or "").strip()
            if not text:
                raise ValueError("Model returned an empty text response.")
            return LLMTextResponse(text=text, usage=usage)

        return self._call_with_fallback(tier, contents=user, config=config, parser=_parse_text)

    def generate_structured(
        self,
        tier: ModelTier,
        system: str,
        user: str,
        schema: type[T],
        *,
        images: Sequence[bytes] | None = None,
        temperature: float = 0.1,
    ) -> LLMStructuredResponse[T]:
        contents: Any = user
        if images:
            parts: list[Any] = [types.Part.from_text(text=user)]
            for img_bytes in images:
                parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/png"))
            contents = parts

        config = types.GenerateContentConfig(
            system_instruction=system.strip() or None,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=schema,
        )

        def _parse_structured(response: Any, usage: LLMUsage) -> LLMStructuredResponse[T]:
            raw_text = (getattr(response, "text", None) or "").strip()
            if not raw_text:
                raise ValueError("Model returned an empty structured response.")
            cleaned = _strip_json_fence(raw_text)
            parsed = schema.model_validate_json(cleaned)
            return LLMStructuredResponse(parsed=parsed, raw_text=cleaned, usage=usage)

        return self._call_with_fallback(
            tier, contents=contents, config=config, parser=_parse_structured
        )

    def _call_with_fallback(
        self,
        tier: ModelTier,
        *,
        contents: Any,
        config: types.GenerateContentConfig,
        parser: Callable[[Any, LLMUsage], Any],
    ) -> Any:
        base_models = self.models_for_tier(tier)
        # Up to 2 passes across configured models so brief 503/burst-RPM spikes self-heal.
        attempt_models = (*base_models, *base_models)

        total_backoff_ms = 0
        saw_rate_limit = False
        last_exc: BaseException | None = None

        for idx, model in enumerate(attempt_models):
            start = time.perf_counter()
            try:
                response = self._client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
                latency_ms = int((time.perf_counter() - start) * 1000)
                usage = _extract_usage(response, model, latency_ms, total_backoff_ms)
                return parser(response, usage)
            except (ValidationError, ValueError) as exc:
                # Empty or malformed JSON output from one model -> fall back to next model.
                last_exc = exc
            except Exception as exc:
                kind = _classify_error(exc)
                last_exc = exc
                if kind == "auth":
                    raise LLMAuthError("Gemini API authentication failed.") from exc
                if kind == "rate_limit":
                    saw_rate_limit = True
                if kind == "fatal":
                    raise LLMUnavailableError(
                        "Gemini API call failed with non-retryable error."
                    ) from exc

            if idx < len(attempt_models) - 1 and self._backoff_base_s > 0:
                delay_s = min(4.0, self._backoff_base_s * (2**idx))
                self._sleep_fn(delay_s)
                total_backoff_ms += int(delay_s * 1000)

        if saw_rate_limit:
            raise LLMRateLimitError("All configured Gemini models were rate-limited.") from last_exc
        raise LLMUnavailableError("All configured Gemini models failed.") from last_exc
