"""Tests for stage-agnostic LLMRouter: tier routing, fallback chains, structured JSON, BYOK isolation."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from manimator.contracts import DefectType, VisualQAResult
from manimator.llm import (
    LLMAuthError,
    LLMRateLimitError,
    LLMRouter,
)
from manimator.prompts import extract_python_code
from manimator.scrubbing import BYOKError

FAKE_BYOK_KEY = "AIza" + "B" * 35


class _FakeHTTPError(Exception):
    def __init__(self, code: int, msg: str) -> None:
        super().__init__(msg)
        self.code = code


class _FakeModelsAPI:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _fake_response(text: str, in_tok: int = 100, out_tok: int = 50) -> Any:
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=in_tok,
            candidates_token_count=out_tok,
        ),
    )


def test_byok_mode_forbids_env_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_BYOK_KEY)
    with pytest.raises(BYOKError):
        LLMRouter(api_key=None, is_byok=True)
    with pytest.raises(BYOKError):
        LLMRouter(api_key="invalid-key", is_byok=True)


def test_code_tier_falls_back_on_429_and_tracks_backoff() -> None:
    fake_api = _FakeModelsAPI(
        [
            _FakeHTTPError(429, "RESOURCE_EXHAUSTED"),
            _fake_response("from manim import *\n# ok", in_tok=200, out_tok=80),
        ]
    )
    sleeps: list[float] = []
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        code_models=("gemini-2.5-pro", "gemini-2.5-flash"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=sleeps.append,
        backoff_base_s=0.25,
    )

    resp = router.generate_text("code", "sys", "user")
    assert resp.usage.model == "gemini-2.5-flash"
    assert resp.usage.input_tokens == 200
    assert resp.usage.output_tokens == 80
    assert resp.usage.backoff_ms == 250
    assert sleeps == [0.25]
    assert [c["model"] for c in fake_api.calls] == ["gemini-2.5-pro", "gemini-2.5-flash"]


def test_auth_401_fails_immediately_without_fallback() -> None:
    fake_api = _FakeModelsAPI([_FakeHTTPError(401, "API_KEY_INVALID")])
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        code_models=("gemini-2.5-pro", "gemini-2.5-flash"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(LLMAuthError):
        router.generate_text("code", "sys", "user")
    assert len(fake_api.calls) == 1


def test_all_models_429_raises_rate_limit_error() -> None:
    fake_api = _FakeModelsAPI(
        [
            _FakeHTTPError(429, "rate limit"),
            _FakeHTTPError(429, "rate limit"),
            _FakeHTTPError(429, "rate limit"),
            _FakeHTTPError(429, "rate limit"),
        ]
    )
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        code_models=("gemini-2.5-pro", "gemini-2.5-flash"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(LLMRateLimitError):
        router.generate_text("code", "sys", "user")
    assert len(fake_api.calls) == 4


def test_second_pass_recovers_from_transient_503_spike() -> None:
    fake_api = _FakeModelsAPI(
        [
            _FakeHTTPError(503, "UNAVAILABLE"),
            _FakeHTTPError(503, "UNAVAILABLE"),
            _fake_response("recovered on pass 2", in_tok=50, out_tok=20),
        ]
    )
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        fast_models=("gemini-2.5-flash", "gemini-3-flash-preview"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=lambda _s: None,
    )
    resp = router.generate_text("fast", "sys", "user")
    assert resp.text == "recovered on pass 2"
    assert [c["model"] for c in fake_api.calls] == [
        "gemini-2.5-flash",
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
    ]


def test_generate_structured_parses_visual_qa_json_with_images() -> None:
    fake_api = _FakeModelsAPI(
        [
            _fake_response(
                '{"passed": false, "defects": ["severe_overlap"], "fix_instruction": "Shift label UP"}'
            )
        ]
    )
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        fast_models=("gemini-2.5-flash",),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
    )

    resp = router.generate_structured(
        "fast",
        "sys",
        "inspect frames",
        VisualQAResult,
        images=[b"\x89PNG\r\n\x1a\n1", b"\x89PNG\r\n\x1a\n2", b"\x89PNG\r\n\x1a\n3"],
    )
    assert resp.parsed.passed is False
    assert resp.parsed.defects == (DefectType.SEVERE_OVERLAP,)
    assert resp.parsed.fix_instruction == "Shift label UP"
    assert len(fake_api.calls[0]["contents"]) == 4  # 1 text + 3 PNG parts


def test_structured_falls_back_on_malformed_json_and_strips_fences() -> None:
    fake_api = _FakeModelsAPI(
        [
            _fake_response("{broken json"),
            _fake_response('```json\n{"passed": true, "defects": [], "fix_instruction": ""}\n```'),
        ]
    )
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        fast_models=("m1", "m2"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=lambda _s: None,
    )
    resp = router.generate_structured("fast", "sys", "inspect", VisualQAResult)
    assert resp.parsed.passed is True
    assert resp.usage.model == "m2"


def test_400_number_not_misclassified_and_expired_key_is_auth() -> None:
    from manimator.llm import LLMUnavailableError, _classify_error

    assert _classify_error(_FakeHTTPError(400, "400 INVALID_ARGUMENT: input exceeds 5000 tokens")) == "fatal"
    assert _classify_error(_FakeHTTPError(400, "400 INVALID_ARGUMENT: bad param 4290")) == "fatal"
    assert _classify_error(_FakeHTTPError(400, "API key expired.")) == "auth"

    with pytest.raises(ValueError):
        LLMRouter(api_key=FAKE_BYOK_KEY, is_byok=True, fast_models=())
    with pytest.raises(ValueError):
        LLMRouter(api_key=FAKE_BYOK_KEY, is_byok=True, backoff_base_s=float("inf"))

    # Empty text on m1 falls back to m2
    fake_api = _FakeModelsAPI([_fake_response(""), _fake_response("ok")])
    router = LLMRouter(
        api_key=FAKE_BYOK_KEY,
        is_byok=True,
        fast_models=("m1", "m2"),
        client_factory=lambda _k: SimpleNamespace(models=fake_api),
        sleep_fn=lambda _s: None,
    )
    assert router.generate_text("fast", "sys", "u").text == "ok"


def test_extract_python_code_strips_markdown_fences_and_prose() -> None:
    fenced = "```python\nfrom manim import *\nprint('hi')\n```"
    assert extract_python_code(fenced) == "from manim import *\nprint('hi')"
    with_prose = "Here is your script:\n```python\nfrom manim import *\n```\nHope that helps!"
    assert extract_python_code(with_prose) == "from manim import *"
