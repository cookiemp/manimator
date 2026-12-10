"""Tests for JobStore (InMemory + Supabase), CAS guards, contract parity, and Storage pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import sys

import pytest

from manimator.contracts import (
    DefectType,
    JobRecord,
    JobState,
    SafeErrorCode,
    VisualQAResult,
)
from manimator.store import (
    FinalizeMetrics,
    InMemoryJobStore,
    RenderArtifacts,
    SupabaseJobStore,
)


def _queued_job(
    job_id: str = "11111111-1111-4111-8111-111111111111",
    *,
    prompt: str = "A circle turning into a square",
    prompt_hash: str = "hash-1",
    parent_job_id: str | None = None,
    updated_at: datetime | None = None,
) -> JobRecord:
    return JobRecord(
        id=job_id,
        prompt=prompt,
        prompt_hash=prompt_hash,
        state=JobState.QUEUED,
        parent_job_id=parent_job_id,
        updated_at=updated_at,
    )


def test_claim_job_is_atomic_cas() -> None:
    store = InMemoryJobStore()
    store.seed_job(_queued_job())

    first = store.claim_job("11111111-1111-4111-8111-111111111111", "worker-A")
    assert first is not None
    assert first.state == JobState.PLAN
    assert first.worker_run_id == "worker-A"

    second = store.claim_job("11111111-1111-4111-8111-111111111111", "worker-B")
    assert second is None


def test_advance_state_enforces_owner_forbidden_targets_and_non_terminal_guard() -> None:
    store = InMemoryJobStore()
    job_id = "11111111-1111-4111-8111-111111111111"
    store.seed_job(_queued_job(job_id))
    store.claim_job(job_id, "worker-A")

    # Cannot transition back to QUEUED or directly to COMPLETE/FAILED via advance_state
    with pytest.raises(ValueError):
        store.advance_state(job_id, "worker-A", JobState.QUEUED)
    with pytest.raises(ValueError):
        store.advance_state(job_id, "worker-A", JobState.COMPLETE)
    with pytest.raises(ValueError):
        store.advance_state(job_id, "worker-A", JobState.FAILED)

    assert store.advance_state(job_id, "worker-B", JobState.GENERATE_CODE) is False
    assert store.advance_state(job_id, "worker-A", JobState.GENERATE_CODE, attempt_code=1) is True
    assert store.get_job(job_id).state == JobState.GENERATE_CODE  # type: ignore[union-attr]

    assert store.finalize_failure(
        job_id,
        "worker-A",
        error_code=SafeErrorCode.SANDBOX_TIMEOUT,
        metrics=FinalizeMetrics(latency_ms=5000, attempt_code=1),
    ) is True
    assert store.advance_state(job_id, "worker-A", JobState.FINAL_RENDER_UPLOAD) is False


def test_finalize_success_uploads_worker_scoped_artifacts_and_populates_cache() -> None:
    store = InMemoryJobStore()
    job_id = "22222222-2222-4222-8222-222222222222"
    store.seed_job(_queued_job(job_id, prompt_hash="hash-ok"))
    store.claim_job(job_id, "worker-A")

    completed = store.finalize_success(
        job_id,
        "worker-A",
        code="from manim import *\n# ok",
        artifacts=RenderArtifacts(
            video_bytes=b"MP4DATA",
            keyframes=(("frame_25.png", b"PNG1"), ("frame_60.png", b"PNG2")),
        ),
        visual_qa=VisualQAResult(passed=True),
        metrics=FinalizeMetrics(latency_ms=1234, estimated_cost_usd=0.002, langfuse_trace_id="tr_1"),
        cacheable=True,
    )
    assert completed.state == JobState.COMPLETE
    assert completed.video_url == f"https://cdn.test/manimator-videos/renders/{job_id}/worker-A/final.mp4"
    assert len(completed.keyframe_urls) == 2
    assert store.storage[f"renders/{job_id}/worker-A/final.mp4"] == b"MP4DATA"

    cached = store.get_cache("hash-ok")
    assert cached is not None
    assert cached.video_url == completed.video_url
    assert cached.hit_count == 1


def test_finalize_success_skips_cache_on_vqa_warning_or_followup_and_rejects_bad_metrics() -> None:
    with pytest.raises(ValueError):
        FinalizeMetrics(latency_ms=-1)
    with pytest.raises(ValueError):
        FinalizeMetrics(latency_ms=10, attempt_code=-1)

    store = InMemoryJobStore()
    j1 = "33333333-3333-4333-8333-333333333333"
    store.seed_job(_queued_job(j1, prompt_hash="hash-warn"))
    store.claim_job(j1, "w1")
    store.finalize_success(
        j1,
        "w1",
        code="code",
        artifacts=RenderArtifacts(video_bytes=b"MP4"),
        visual_qa=VisualQAResult(passed=False, defects=(DefectType.SEVERE_OVERLAP,)),
        metrics=FinalizeMetrics(latency_ms=100, visual_qa_warning=True),
        cacheable=True,
    )
    assert store.get_cache("hash-warn") is None

    j2 = "44444444-4444-4444-8444-444444444444"
    store.seed_job(_queued_job(j2, prompt_hash="hash-edit", parent_job_id=j1))
    store.claim_job(j2, "w2")
    store.finalize_success(
        j2,
        "w2",
        code="code2",
        artifacts=RenderArtifacts(video_bytes=b"MP4"),
        visual_qa=VisualQAResult(passed=True),
        metrics=FinalizeMetrics(latency_ms=100),
        cacheable=True,
    )
    assert store.get_cache("hash-edit") is None


def test_reconcile_stale_job_handles_naive_datetime_and_blocks_zombie() -> None:
    store = InMemoryJobStore()
    job_id = "55555555-5555-4555-8555-555555555555"
    # Naive datetime normalized to UTC by JobRecord validator
    old_naive = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=500)
    store.seed_job(_queued_job(job_id, updated_at=old_naive))
    store.claim_job(job_id, "worker-Z")
    store.jobs[job_id] = store.jobs[job_id].model_copy(update={"updated_at": old_naive.replace(tzinfo=UTC)})

    reconciled = store.reconcile_stale_job(job_id, stale_seconds=420)
    assert reconciled is not None
    assert reconciled.state == JobState.FAILED
    assert reconciled.error_code == SafeErrorCode.WORKER_TIMEOUT
    assert store.advance_state(job_id, "worker-Z", JobState.FINAL_RENDER_UPLOAD) is False


def test_supabase_job_store_prechecks_cas_before_upload_and_uses_atomic_rpcs() -> None:
    uploaded: list[tuple[str, dict[str, Any]]] = []
    removed: list[list[str]] = []
    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeStorageBucket:
        def upload(self, *, path: str, file: bytes, file_options: dict[str, Any]) -> None:
            uploaded.append((path, file_options))

        def get_public_url(self, path: str) -> str:
            return f"https://proj.supabase.co/storage/v1/object/public/manimator-videos/{path}"

        def remove(self, paths: list[str]) -> None:
            removed.append(list(paths))

    class _FakeQuery:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def select(self, *_a: Any) -> _FakeQuery:
            return self

        def update(self, *_a: Any) -> _FakeQuery:
            return self

        def upsert(self, *_a: Any, **_kw: Any) -> _FakeQuery:
            return self

        def eq(self, *_a: Any) -> _FakeQuery:
            return self

        def limit(self, *_a: Any) -> _FakeQuery:
            return self

        @property
        def not_(self) -> _FakeQuery:
            return self

        def in_(self, *_a: Any) -> _FakeQuery:
            return self

        def execute(self) -> Any:
            return SimpleNamespace(data=self._rows)

    class _FakeClient:
        def __init__(self, job_row: dict[str, Any], update_rows: list[dict[str, Any]]) -> None:
            self._job_row = job_row
            self._update_rows = update_rows
            self._select_calls = 0
            self.storage = SimpleNamespace(from_=lambda _b: _FakeStorageBucket())

        def table(self, name: str) -> _FakeQuery:
            if name == "jobs":
                self._select_calls += 1
                # First call is pre-check select; second call is CAS update
                return _FakeQuery([self._job_row] if self._select_calls == 1 else self._update_rows)
            return _FakeQuery([])

        def rpc(self, fn: str, params: dict[str, Any]) -> _FakeQuery:
            rpc_calls.append((fn, params))
            return _FakeQuery([])

    # Case 1: Zombie worker fails pre-check -> ZERO Storage uploads
    zombie_client = _FakeClient(
        {"id": "j1", "prompt": "p", "prompt_hash": "h", "state": "PLAN", "worker_run_id": "owner-1"},
        [],
    )
    sb_store = SupabaseJobStore(zombie_client)
    with pytest.raises(RuntimeError, match="invalid owner"):
        sb_store.finalize_success(
            "j1",
            "zombie-2",
            code="c",
            artifacts=RenderArtifacts(video_bytes=b"MP4"),
            visual_qa=None,
            metrics=FinalizeMetrics(latency_ms=10),
            cacheable=False,
        )
    assert uploaded == []

    # Case 2: Lost race after upload -> uses upsert=true AND cleans up uploaded paths
    race_client = _FakeClient(
        {"id": "j1", "prompt": "p", "prompt_hash": "h", "state": "PLAN", "worker_run_id": "owner-1"},
        [],  # CAS update returns 0 rows
    )
    sb_race = SupabaseJobStore(race_client)
    with pytest.raises(RuntimeError, match="invalid owner"):
        sb_race.finalize_success(
            "j1",
            "owner-1",
            code="c",
            artifacts=RenderArtifacts(video_bytes=b"MP4", keyframes=(("f25.png", b"PNG"),)),
            visual_qa=None,
            metrics=FinalizeMetrics(latency_ms=10),
            cacheable=False,
        )
    assert len(uploaded) == 2
    assert all(opts["upsert"] == "true" for _, opts in uploaded)
    assert removed == [["renders/j1/owner-1/final.mp4", "renders/j1/owner-1/f25.png"]]

    # Case 3: get_cache and reconcile_stale_job invoke atomic RPCs
    sb_race.get_cache("hash-1")
    sb_race.reconcile_stale_job("j1", stale_seconds=420)
    assert rpc_calls == [
        ("increment_prompt_cache_hit", {"p_prompt_hash": "hash-1"}),
        ("reconcile_stale_job", {"p_job_id": "j1", "p_stale_seconds": 420}),
    ]


def test_sql_contract_parity_and_prune_storage_helpers() -> None:
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts_dir))
    try:
        import check_contracts
        import prune_storage

        assert check_contracts.check_contracts() == []
        # Comment-injected / mismatched SQL is caught
        bad_sql = "alter table jobs add constraint jobs_state_check check (state in ('QUEUED', 'BOGUS'));"
        assert len(check_contracts.check_contracts(bad_sql)) > 0

        # URL unquoting & trailing slash safety
        assert (
            prune_storage._extract_storage_path(
                "https://x.supabase.co/storage/v1/object/public/manimator-videos/renders/j1/frame%201.png"
            )
            == "renders/j1/frame 1.png"
        )
        assert (
            prune_storage._extract_storage_path(
                "https://x.supabase.co/storage/v1/object/public/manimator-videos/"
            )
            is None
        )
    finally:
        sys.path.pop(0)
