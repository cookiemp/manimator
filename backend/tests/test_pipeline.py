"""Unit tests for RenderPipeline state machine, two-pass rendering, ratchet, soft budget, and runner syntax."""

from __future__ import annotations

import ast
from types import SimpleNamespace
from typing import Any

from manimator.contracts import (
    DefectType,
    JobRecord,
    JobState,
    SafeErrorCode,
    VisualQAResult,
)
from manimator.llm import LLMRouter
from manimator.pipeline import PipelineConfig, RenderPipeline
from manimator.sandbox import MANIM_RUNNER_SCRIPT, FakeSandboxRunner, SandboxResult
from manimator.store import InMemoryJobStore
from manimator.telemetry import NoopTraceSink

FAKE_KEY = "AIza" + "C" * 35

VALID_CODE = """\
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        self.play(Create(Circle(radius=1)))
        self.wait(1)
"""

VALID_CODE_V2 = """\
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        self.play(Create(Square(side_length=2)))
        self.wait(1)
"""

BROKEN_AST_CODE = """\
import os
from manim import *
class GeneratedScene(Scene):
    def construct(self):
        self.play(Create(Circle(radius=1)))
"""


def _resp(text: str) -> Any:
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=50),
    )


def _make_llm(outcomes: list[Any]) -> LLMRouter:
    queue = list(outcomes)

    class _FakeModels:
        def generate_content(self, **_kwargs: Any) -> Any:
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

    return LLMRouter(
        api_key=FAKE_KEY,
        is_byok=True,
        fast_models=("gemini-2.5-flash",),
        code_models=("gemini-2.5-pro",),
        client_factory=lambda _k: SimpleNamespace(models=_FakeModels()),
        sleep_fn=lambda _s: None,
    )


def _seed(store: InMemoryJobStore, job_id: str = "11111111-1111-4111-8111-111111111111") -> JobRecord:
    return store.seed_job(
        JobRecord(
            id=job_id,
            prompt="Animate a circle",
            prompt_hash="hash-circle",
            state=JobState.QUEUED,
        )
    )


def test_manim_runner_script_is_valid_python() -> None:
    tree = ast.parse(MANIM_RUNNER_SCRIPT)
    assert tree is not None


def test_pipeline_happy_path_two_pass_and_trace_flush() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    llm = _make_llm(
        [
            _resp("1. Draw circle\n2. Wait 1s"),
            _resp(f"```python\n{VALID_CODE}\n```"),
            _resp('{"passed": true, "defects": [], "fix_instruction": ""}'),
        ]
    )
    sandbox = FakeSandboxRunner(
        [
            SandboxResult(
                exit_code=0,
                video_bytes=b"DRAFT_MP4",
                keyframes=(("frame_25.png", b"\x89PNG1"), ("frame_60.png", b"\x89PNG2")),
                duration_ms=200,
            ),
            SandboxResult(exit_code=0, video_bytes=b"FINAL_MP4", duration_ms=400),
        ]
    )
    trace = NoopTraceSink()
    pipeline = RenderPipeline(store=store, llm=llm, sandbox=sandbox, trace_sink=trace)

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE
    assert result.visual_qa_warning is False
    assert result.video_url is not None
    assert len(result.keyframe_urls) == 2
    assert [(q, kf) for _, q, kf in sandbox.calls] == [("ql", True), ("qm", False)]
    assert store.get_cache("hash-circle") is not None
    assert trace.flushed is True
    assert trace.finished_status == "COMPLETE"


def test_pipeline_cas_double_claim_skips_execution() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    store.claim_job(job.id, "worker-first")

    sandbox = FakeSandboxRunner()
    pipeline = RenderPipeline(store=store, llm=_make_llm([]), sandbox=sandbox)
    assert pipeline.run(job.id, "worker-second") is None
    assert sandbox.calls == []


def test_pipeline_ast_failure_triggers_fix_then_succeeds() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    llm = _make_llm(
        [
            _resp("Plan"),
            _resp(BROKEN_AST_CODE),  # Fails AST (import os)
            _resp(VALID_CODE),  # Fixed by FIX_ERROR
        ]
    )
    sandbox = FakeSandboxRunner(
        [
            SandboxResult(exit_code=0, video_bytes=b"DRAFT_MP4"),
            SandboxResult(exit_code=0, video_bytes=b"FINAL_MP4"),
        ]
    )
    pipeline = RenderPipeline(
        store=store,
        llm=llm,
        sandbox=sandbox,
        config=PipelineConfig(enable_visual_qa=False),
    )

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE
    assert result.attempt_code == 1
    assert len(sandbox.calls) == 2  # Never ran sandbox on broken AST code!


def test_pipeline_unconditional_ratchet_promotes_working_code_on_bad_vqa_rewrite() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    llm = _make_llm(
        [
            _resp("Plan"),
            _resp(VALID_CODE),  # Draft 1 succeeds -> snapshotted as best_code!
            _resp('{"passed": false, "defects": ["severe_overlap"], "fix_instruction": "Move label"}'),
            _resp(BROKEN_AST_CODE),  # Fix 1 produces invalid AST
            _resp(BROKEN_AST_CODE),  # Fix 2 produces invalid AST -> hits MAX_CODE_RETRIES
            _resp(BROKEN_AST_CODE),  # Fix 3 (if reached)
        ]
    )
    sandbox = FakeSandboxRunner(
        [
            SandboxResult(
                exit_code=0,
                video_bytes=b"DRAFT_OK",
                keyframes=(("frame_25.png", b"\x89PNG1"),),
            ),
            SandboxResult(exit_code=0, video_bytes=b"FINAL_FROM_RATCHET"),
        ]
    )
    pipeline = RenderPipeline(
        store=store,
        llm=llm,
        sandbox=sandbox,
        config=PipelineConfig(max_code_retries=1, max_visual_retries=2, max_total_fixes_hosted=3),
    )

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE
    assert result.visual_qa_warning is True
    assert result.generated_code == VALID_CODE.strip()
    # Ratchet renders are NOT cached globally
    assert store.get_cache("hash-circle") is None


def test_pipeline_soft_budget_cleanly_fails_and_flushes_trace() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    ticks = iter([0.0, 400.0, 401.0, 402.0])  # Exceeds 310s soft budget before AST/draft
    llm = _make_llm([_resp("Plan"), _resp(VALID_CODE)])
    trace = NoopTraceSink()
    pipeline = RenderPipeline(
        store=store,
        llm=llm,
        sandbox=FakeSandboxRunner(),
        trace_sink=trace,
        config=PipelineConfig(soft_budget_seconds=310.0),
        clock=lambda: next(ticks, 405.0),
    )

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.FAILED
    assert result.error_code == SafeErrorCode.WORKER_TIMEOUT
    assert trace.flushed is True
    assert trace.finished_error_code == SafeErrorCode.WORKER_TIMEOUT.value


def test_pipeline_llm_error_maps_to_safe_code_and_flushes() -> None:
    class _Auth401(Exception):
        code = 401

    store = InMemoryJobStore()
    job = store.seed_job(
        JobRecord(
            id="99999999-1111-4111-8111-111111111111",
            prompt="Animate a square",
            prompt_hash="hash-sq",
            state=JobState.QUEUED,
            is_byok=True,
        )
    )
    trace = NoopTraceSink()
    pipeline = RenderPipeline(
        store=store,
        llm=_make_llm([_Auth401(f"Invalid key {FAKE_KEY}")]),
        sandbox=FakeSandboxRunner(),
        trace_sink=trace,
    )

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.FAILED
    assert result.error_code == SafeErrorCode.INVALID_BYOK_KEY
    assert trace.flushed is True


def test_pipeline_ownership_loss_aborts_without_burning_final_render() -> None:
    store = InMemoryJobStore()
    job = _seed(store)

    class _ReconcilingSandbox(FakeSandboxRunner):
        def render(self, script: str, quality: Any, *, extract_keyframes: bool = False) -> SandboxResult:
            # Simulate stale-job reconciliation marking the job FAILED mid-draft
            store.jobs[job.id] = store.jobs[job.id].model_copy(
                update={"state": JobState.FAILED, "error_code": SafeErrorCode.WORKER_TIMEOUT}
            )
            return super().render(script, quality, extract_keyframes=extract_keyframes)

    sandbox = _ReconcilingSandbox([SandboxResult(exit_code=0, video_bytes=b"DRAFT")])
    trace = NoopTraceSink()
    pipeline = RenderPipeline(
        store=store,
        llm=_make_llm([_resp("Plan"), _resp(VALID_CODE)]),
        sandbox=sandbox,
        trace_sink=trace,
        config=PipelineConfig(enable_visual_qa=False),
    )

    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.FAILED
    assert result.error_code == SafeErrorCode.WORKER_TIMEOUT
    assert len(sandbox.calls) == 1  # Aborted BEFORE FINAL_RENDER_UPLOAD!
    assert trace.finished_error_code == SafeErrorCode.WORKER_TIMEOUT.value


def test_pipeline_vqa_transient_error_ratchets_working_code() -> None:
    class _Err503(Exception):
        code = 503

    store = InMemoryJobStore()
    job = _seed(store)
    llm = _make_llm([_resp("Plan"), _resp(VALID_CODE), _Err503("503 unavailable"), _Err503("503 unavailable")])
    sandbox = FakeSandboxRunner(
        [
            SandboxResult(exit_code=0, video_bytes=b"DRAFT", keyframes=(("frame_25.png", b"\x89PNG"),)),
            SandboxResult(exit_code=0, video_bytes=b"FINAL"),
        ]
    )
    pipeline = RenderPipeline(store=store, llm=llm, sandbox=sandbox)
    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE
    assert result.visual_qa_warning is True
    assert store.get_cache("hash-circle") is None


def test_pipeline_empty_keyframes_with_vqa_enabled_sets_warning_and_skips_cache() -> None:
    store = InMemoryJobStore()
    job = _seed(store)
    llm = _make_llm([_resp("Plan"), _resp(VALID_CODE)])
    sandbox = FakeSandboxRunner(
        [
            SandboxResult(exit_code=0, video_bytes=b"DRAFT", keyframes=()),
            SandboxResult(exit_code=0, video_bytes=b"FINAL"),
        ]
    )
    pipeline = RenderPipeline(store=store, llm=llm, sandbox=sandbox, config=PipelineConfig(enable_visual_qa=True))
    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE
    assert result.visual_qa_warning is True
    assert store.get_cache("hash-circle") is None


def test_pipeline_trace_sink_outage_does_not_orphan_job() -> None:
    class _BrokenTraceSink:
        def start_trace(self, *_a: Any, **_kw: Any) -> str:
            raise RuntimeError("langfuse down")

        def span(self, *_a: Any, **_kw: Any) -> None:
            raise RuntimeError("langfuse down")

        def finish_trace(self, *_a: Any, **_kw: Any) -> None:
            raise RuntimeError("langfuse down")

    store = InMemoryJobStore()
    job = _seed(store)
    pipeline = RenderPipeline(
        store=store,
        llm=_make_llm([_resp("Plan"), _resp(VALID_CODE)]),
        sandbox=FakeSandboxRunner(
            [SandboxResult(exit_code=0, video_bytes=b"D"), SandboxResult(exit_code=0, video_bytes=b"F")]
        ),
        trace_sink=_BrokenTraceSink(),
        config=PipelineConfig(enable_visual_qa=False),
    )
    result = pipeline.run(job.id, "worker-1")
    assert result is not None
    assert result.state == JobState.COMPLETE


def test_modal_sandbox_runner_missing_result_json_returns_clean_error(monkeypatch: Any) -> None:
    import sys
    from manimator.sandbox import ModalSandboxRunner

    terminated = []

    class _FakeProc:
        returncode = 137

        def wait(self) -> int:
            return 137

    class _FakeFilesystem:
        def write_text(self, _text: str, _path: str) -> None:
            return None

        def read_text(self, path: str) -> str:
            raise FileNotFoundError(path)

        def read_bytes(self, path: str) -> bytes:
            raise FileNotFoundError(path)

    class _FakeSandbox:
        filesystem = _FakeFilesystem()

        def exec(self, *_a: Any, **_kw: Any) -> _FakeProc:
            return _FakeProc()

        def terminate(self) -> None:
            terminated.append(True)

    fake_modal = SimpleNamespace(Sandbox=SimpleNamespace(create=lambda *_a, **_kw: _FakeSandbox()))
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    runner = ModalSandboxRunner(app=object(), image=object())
    res = runner.render("from manim import *", "ql")
    assert res.exit_code == 137
    assert "result.json" in res.stderr
    assert terminated == [True]


def test_modal_app_hmac_verification_and_smoke_scene_syntax(monkeypatch: Any) -> None:
    import base64
    import hashlib
    import hmac as hmac_mod
    import importlib
    import sys

    class _FakeImage:
        def pip_install(self, *_a: Any) -> _FakeImage:
            return self
        def apt_install(self, *_a: Any) -> _FakeImage:
            return self
        def run_commands(self, *_a: Any) -> _FakeImage:
            return self
        def add_local_dir(self, *_a: Any, **_kw: Any) -> _FakeImage:
            return self

    class _FakeApp:
        def __init__(self, _name: str) -> None:
            pass
        def function(self, **_kw: Any) -> Any:
            return lambda fn: fn

    fake_modal = SimpleNamespace(
        App=_FakeApp,
        Image=SimpleNamespace(debian_slim=lambda **_kw: _FakeImage()),
        Secret=SimpleNamespace(from_name=lambda _n: object()),
        asgi_app=lambda: (lambda fn: fn),
    )
    monkeypatch.setitem(sys.modules, "modal", fake_modal)
    sys.modules.pop("manimator.modal_app", None)
    modal_app = importlib.import_module("manimator.modal_app")

    # Smoke scene base64 decodes to valid Python
    smoke_src = base64.b64decode(modal_app._SMOKE_SCENE_B64).decode("utf-8")
    ast.parse(smoke_src)

    # HMAC strict ASCII & hex validation
    secret = "test-webhook-secret"
    body = b'{"job_id":"11111111-1111-4111-8111-111111111111"}'
    ts = "1700000000"
    sig = hmac_mod.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()

    assert modal_app.verify_hmac_signature(secret=secret, timestamp_header=ts, signature_header=sig, raw_body=body, now=1700000010) is True
    assert modal_app.verify_hmac_signature(secret=secret, timestamp_header=ts, signature_header="dead" + chr(233), raw_body=body, now=1700000010) is False
    assert modal_app.verify_hmac_signature(secret=secret, timestamp_header="\u0661\u0667\u0660\u0660\u0660\u0660\u0660\u0660\u0660\u0660", signature_header=sig, raw_body=body, now=1700000010) is False
    assert modal_app.verify_hmac_signature(secret=secret, timestamp_header="-5", signature_header=sig, raw_body=body, now=0) is False
    assert modal_app.verify_hmac_signature(secret=secret, timestamp_header=ts, signature_header=sig, raw_body=body, now=1700000100) is False
