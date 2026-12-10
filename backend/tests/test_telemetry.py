"""Tests for LangfuseTraceSink BYOK/secret scrubbing, flush-in-finally, and cost estimation."""

from __future__ import annotations

from typing import Any

from manimator.contracts import LLMUsage
from manimator.scrubbing import REDACTED, secret_scope
from manimator.telemetry import (
    LangfuseTraceSink,
    NoopTraceSink,
    build_trace_sink,
    estimate_gemini_cost_usd,
)

FAKE_BYOK = "AIza" + "Z" * 35


class _FakeLangfuseTrace:
    def __init__(self, trace_id: str, metadata: dict[str, Any]) -> None:
        self.id = trace_id
        self.metadata = metadata
        self.generations: list[dict[str, Any]] = []
        self.spans: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []

    def generation(self, **kwargs: Any) -> None:
        self.generations.append(kwargs)

    def span(self, **kwargs: Any) -> None:
        self.spans.append(kwargs)

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class _FakeLangfuseClient:
    def __init__(self, *, fail_update: bool = False) -> None:
        self.traces: list[_FakeLangfuseTrace] = []
        self.flushed = 0
        self._fail_update = fail_update

    def trace(self, *, id: str, name: str, metadata: dict[str, Any]) -> _FakeLangfuseTrace:
        tr = _FakeLangfuseTrace(id, metadata)
        if self._fail_update:
            def _boom(**_kw: Any) -> None:
                raise RuntimeError("update failed")
            tr.update = _boom  # type: ignore[method-assign]
        self.traces.append(tr)
        return tr

    def flush(self) -> None:
        self.flushed += 1


def test_langfuse_trace_sink_scrubs_byok_and_flushes_in_finally() -> None:
    client = _FakeLangfuseClient()
    sink = LangfuseTraceSink(client)

    with secret_scope(FAKE_BYOK):
        tid = sink.start_trace("job-1", {"x-gemini-api-key": FAKE_BYOK, "note": f"key={FAKE_BYOK}"})
        assert tid
        sink.span(
            "GENERATE_CODE",
            input_data={"headers": {"X-Gemini-API-Key": FAKE_BYOK}},
            output_data=f"error with {FAKE_BYOK}",
            usage=LLMUsage(model="gemini-2.5-pro", input_tokens=1000, output_tokens=500, latency_ms=250),
            cost_usd=0.00625,
        )
        sink.span("AST_STATIC_VALIDATE", output_data={"stderr": f"Bearer {FAKE_BYOK}"})
        sink.finish_trace("COMPLETE")

    assert client.flushed == 1
    tr = client.traces[0]
    assert tr.metadata["x-gemini-api-key"] == REDACTED
    assert FAKE_BYOK not in tr.metadata["note"]
    assert tr.generations[0]["input"]["headers"]["X-Gemini-API-Key"] == REDACTED
    assert FAKE_BYOK not in tr.generations[0]["output"]
    assert FAKE_BYOK not in tr.spans[0]["output"]["stderr"]


def test_langfuse_trace_sink_flushes_even_if_update_raises() -> None:
    client = _FakeLangfuseClient(fail_update=True)
    sink = LangfuseTraceSink(client)
    sink.start_trace("job-2")
    try:
        sink.finish_trace("FAILED", error_code="INTERNAL_ERROR")
    except RuntimeError:
        pass
    assert client.flushed == 1


def test_build_trace_sink_falls_back_to_noop_when_unconfigured(monkeypatch: Any) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    assert isinstance(build_trace_sink(), NoopTraceSink)


def test_estimate_gemini_cost_matches_prefixed_and_versioned_models() -> None:
    u_pro = LLMUsage(model="models/gemini-2.5-pro-preview-05-06", input_tokens=1_000_000, output_tokens=0)
    u_flash = LLMUsage(model="gemini-2.5-flash", input_tokens=1_000_000, output_tokens=0)
    assert estimate_gemini_cost_usd(u_pro) == 1.25
    assert estimate_gemini_cost_usd(u_flash) == 0.15


def test_scrub_payload_redacts_dataclasses_and_exceptions() -> None:
    from dataclasses import dataclass
    from manimator.scrubbing import scrub_payload

    @dataclass
    class _Box:
        msg: str

    with secret_scope(FAKE_BYOK):
        assert FAKE_BYOK not in str(scrub_payload(_Box(msg=f"leak {FAKE_BYOK}")))
        assert FAKE_BYOK not in str(scrub_payload(RuntimeError(f"boom {FAKE_BYOK}")))
