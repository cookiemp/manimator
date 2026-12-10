"""Auto-scrubbing observability seam (TraceSink protocol + LangfuseTraceSink + NoopTraceSink)."""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from manimator.contracts import LLMUsage
from manimator.scrubbing import scrub_payload, scrub_secrets

# Approximate USD per 1M tokens (input, output) for Gemini 2.5 models
_MODEL_PRICING_PREFIXES: tuple[tuple[str, tuple[float, float]], ...] = (
    ("gemini-3-flash", (0.30, 1.20)),
    ("gemini-2.5-pro", (1.25, 10.00)),
    ("gemini-2.5-flash", (0.15, 0.60)),
)


def estimate_gemini_cost_usd(usage: LLMUsage) -> float:
    """Estimate USD cost for a single Gemini LLM call (matches versioned/prefixed model IDs)."""
    normalized = usage.model.strip().lower()
    if normalized.startswith("models/"):
        normalized = normalized[len("models/") :]
    in_rate, out_rate = (0.30, 1.20)
    for prefix, rates in _MODEL_PRICING_PREFIXES:
        if normalized.startswith(prefix):
            in_rate, out_rate = rates
            break
    return round(
        (usage.input_tokens * in_rate + usage.output_tokens * out_rate) / 1_000_000.0,
        6,
    )


@runtime_checkable
class TraceSink(Protocol):
    """Deep observability seam; implementations MUST scrub all payloads and flush on finish."""

    def start_trace(self, job_id: str, metadata: dict[str, Any] | None = None) -> str: ...

    def span(
        self,
        name: str,
        *,
        input_data: Any = None,
        output_data: Any = None,
        usage: LLMUsage | None = None,
        cost_usd: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def finish_trace(self, status: str, *, error_code: str | None = None) -> None: ...


@dataclass
class RecordedSpan:
    name: str
    input_data: Any = None
    output_data: Any = None
    usage: LLMUsage | None = None
    cost_usd: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class NoopTraceSink:
    """In-memory auto-scrubbing TraceSink adapter for tests and local runs without Langfuse."""

    def __init__(self) -> None:
        self.trace_id: str | None = None
        self.trace_metadata: dict[str, Any] = {}
        self.spans: list[RecordedSpan] = []
        self.finished_status: str | None = None
        self.finished_error_code: str | None = None
        self.flushed: bool = False

    def start_trace(self, job_id: str, metadata: dict[str, Any] | None = None) -> str:
        self.trace_id = f"trace_{uuid.uuid4().hex[:16]}"
        self.trace_metadata = scrub_payload({"job_id": job_id, **(metadata or {})})
        self.spans = []
        self.finished_status = None
        self.finished_error_code = None
        self.flushed = False
        return self.trace_id

    def span(
        self,
        name: str,
        *,
        input_data: Any = None,
        output_data: Any = None,
        usage: LLMUsage | None = None,
        cost_usd: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.spans.append(
            RecordedSpan(
                name=name,
                input_data=scrub_payload(input_data),
                output_data=scrub_payload(output_data),
                usage=usage,
                cost_usd=cost_usd,
                metadata=scrub_payload(metadata or {}),
            )
        )

    def finish_trace(self, status: str, *, error_code: str | None = None) -> None:
        self.finished_status = status
        self.finished_error_code = error_code
        self.flushed = True


class LangfuseTraceSink:
    """Production Langfuse TraceSink: scrubs EVERY payload via `scrub_payload` and flushes in `finally`."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._trace: Any = None
        self.trace_id: str | None = None

    def start_trace(self, job_id: str, metadata: dict[str, Any] | None = None) -> str:
        trace_id = uuid.uuid4().hex
        safe_meta = scrub_payload({"job_id": job_id, **(metadata or {})})
        self._trace = self._client.trace(
            id=trace_id,
            name="manimator.render",
            metadata=safe_meta,
        )
        self.trace_id = str(getattr(self._trace, "id", None) or trace_id)
        return self.trace_id

    def span(
        self,
        name: str,
        *,
        input_data: Any = None,
        output_data: Any = None,
        usage: LLMUsage | None = None,
        cost_usd: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self._trace is None:
            return
        safe_input = scrub_payload(input_data)
        safe_output = scrub_payload(output_data)
        safe_meta = scrub_payload(
            {
                **(metadata or {}),
                "estimated_cost_usd": round(cost_usd, 6),
                **({"latency_ms": usage.latency_ms, "backoff_ms": usage.backoff_ms} if usage else {}),
            }
        )
        safe_name = scrub_secrets(name)
        if usage is not None and hasattr(self._trace, "generation"):
            self._trace.generation(
                name=safe_name,
                model=scrub_secrets(usage.model),
                input=safe_input,
                output=safe_output,
                usage={
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "total": usage.input_tokens + usage.output_tokens,
                },
                metadata=safe_meta,
            )
        elif hasattr(self._trace, "span"):
            self._trace.span(
                name=safe_name,
                input=safe_input,
                output=safe_output,
                metadata=safe_meta,
            )

    def finish_trace(self, status: str, *, error_code: str | None = None) -> None:
        try:
            if self._trace is not None and hasattr(self._trace, "update"):
                self._trace.update(
                    output=scrub_payload(
                        {
                            "status": scrub_secrets(status),
                            "error_code": scrub_secrets(error_code) if error_code else None,
                        }
                    )
                )
        finally:
            if hasattr(self._client, "flush"):
                self._client.flush()


def build_trace_sink() -> TraceSink:
    """Return a LangfuseTraceSink if Langfuse env vars are configured, otherwise NoopTraceSink."""
    public_key = (os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()
    secret_key = (os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
    if not public_key or not secret_key:
        return NoopTraceSink()

    try:
        from langfuse import Langfuse

        host = (os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com").strip()
        client = Langfuse(public_key=public_key, secret_key=secret_key, host=host)
        return LangfuseTraceSink(client)
    except Exception as exc:
        logging.getLogger("manimator.telemetry").warning(
            "Langfuse initialization failed; falling back to NoopTraceSink: %s",
            type(exc).__name__,
        )
        return NoopTraceSink()
