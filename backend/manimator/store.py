"""Deep JobStore seam: atomic CAS claiming, guarded state transitions, Storage finalization, and cache lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from manimator.contracts import (
    PROMPT_VERSION,
    TERMINAL_STATES,
    JobRecord,
    JobState,
    SafeErrorCode,
    VisualQAResult,
)

STORAGE_BUCKET = "manimator-videos"
IMMUTABLE_CACHE_CONTROL = "31536000"
DEFAULT_STALE_SECONDS = 420
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_FORBIDDEN_ADVANCE_TARGETS: frozenset[JobState] = frozenset({JobState.QUEUED}) | TERMINAL_STATES


@dataclass(frozen=True)
class CacheEntry:
    prompt_hash: str
    prompt_version: str
    canonical_prompt: str
    generated_code: str
    video_url: str
    video_size_bytes: int = 0
    keyframe_urls: tuple[str, ...] = ()
    visual_qa_result: VisualQAResult | None = None
    langfuse_trace_id: str | None = None
    source_job_id: str | None = None
    is_preset: bool = False
    preset_title: str | None = None
    hit_count: int = 0


@dataclass(frozen=True)
class FinalizeMetrics:
    latency_ms: int
    estimated_cost_usd: float = 0.0
    langfuse_trace_id: str | None = None
    attempt_code: int = 0
    attempt_visual: int = 0
    visual_qa_warning: bool = False

    def __post_init__(self) -> None:
        if self.latency_ms < 0:
            raise ValueError("latency_ms must be non-negative.")
        if self.estimated_cost_usd < 0:
            raise ValueError("estimated_cost_usd must be non-negative.")
        if self.attempt_code < 0 or self.attempt_visual < 0:
            raise ValueError("attempt counters must be non-negative.")


@dataclass(frozen=True)
class RenderArtifacts:
    video_bytes: bytes
    keyframes: tuple[tuple[str, bytes], ...] = field(default_factory=tuple)


@runtime_checkable
class JobStore(Protocol):
    """Narrow deep interface hiding Postgres state guards, Storage uploads, and cache upserts."""

    def get_job(self, job_id: str) -> JobRecord | None: ...

    def get_cache(self, prompt_hash: str) -> CacheEntry | None: ...

    def claim_job(self, job_id: str, worker_run_id: str) -> JobRecord | None: ...

    def advance_state(
        self,
        job_id: str,
        worker_run_id: str,
        state: JobState,
        *,
        attempt_code: int | None = None,
        attempt_visual: int | None = None,
        generated_code: str | None = None,
        langfuse_trace_id: str | None = None,
    ) -> bool: ...

    def finalize_success(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        code: str,
        artifacts: RenderArtifacts,
        visual_qa: VisualQAResult | None,
        metrics: FinalizeMetrics,
        cacheable: bool,
    ) -> JobRecord: ...

    def finalize_failure(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        error_code: SafeErrorCode,
        metrics: FinalizeMetrics,
    ) -> bool: ...

    def reconcile_stale_job(
        self, job_id: str, *, stale_seconds: int = DEFAULT_STALE_SECONDS
    ) -> JobRecord | None: ...


def _sanitize_filename(filename: str) -> str:
    if not filename or ".." in filename or not _SAFE_FILENAME_RE.fullmatch(filename):
        raise ValueError(f"Unsafe artifact filename: {filename!r}")
    return filename


def _row_to_job(row: dict[str, Any]) -> JobRecord:
    vqa_raw = row.get("visual_qa_result")
    vqa = VisualQAResult.model_validate(vqa_raw) if isinstance(vqa_raw, dict) else None
    err_raw = row.get("error_code")
    err = SafeErrorCode(err_raw) if err_raw else None
    return JobRecord(
        id=str(row["id"]),
        prompt=str(row["prompt"]),
        prompt_hash=str(row["prompt_hash"]),
        state=JobState(row["state"]),
        parent_job_id=row.get("parent_job_id"),
        worker_run_id=row.get("worker_run_id"),
        attempt_code=int(row.get("attempt_code") or 0),
        attempt_visual=int(row.get("attempt_visual") or 0),
        is_byok=bool(row.get("is_byok", False)),
        is_preset=bool(row.get("is_preset", False)),
        visual_qa_warning=bool(row.get("visual_qa_warning", False)),
        generated_code=row.get("generated_code"),
        video_url=row.get("video_url"),
        keyframe_urls=list(row.get("keyframe_urls") or []),
        visual_qa_result=vqa,
        error_code=err,
        langfuse_trace_id=row.get("langfuse_trace_id"),
        latency_ms=row.get("latency_ms"),
        estimated_cost_usd=(
            float(row["estimated_cost_usd"]) if row.get("estimated_cost_usd") is not None else None
        ),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _row_to_cache_entry(row: dict[str, Any]) -> CacheEntry:
    vqa_raw = row.get("visual_qa_result")
    vqa = VisualQAResult.model_validate(vqa_raw) if isinstance(vqa_raw, dict) else None
    return CacheEntry(
        prompt_hash=str(row["prompt_hash"]),
        prompt_version=str(row["prompt_version"]),
        canonical_prompt=str(row["canonical_prompt"]),
        generated_code=str(row["generated_code"]),
        video_url=str(row["video_url"]),
        video_size_bytes=int(row.get("video_size_bytes") or 0),
        keyframe_urls=tuple(row.get("keyframe_urls") or []),
        visual_qa_result=vqa,
        langfuse_trace_id=row.get("langfuse_trace_id"),
        source_job_id=row.get("source_job_id"),
        is_preset=bool(row.get("is_preset", False)),
        preset_title=row.get("preset_title"),
        hit_count=int(row.get("hit_count") or 0),
    )


class InMemoryJobStore:
    """In-memory JobStore adapter enforcing the exact same CAS & state invariants as Postgres."""

    def __init__(self, *, base_cdn_url: str = "https://cdn.test/manimator-videos") -> None:
        self._base_cdn_url = base_cdn_url.rstrip("/")
        self.jobs: dict[str, JobRecord] = {}
        self.cache: dict[str, CacheEntry] = {}
        self.storage: dict[str, bytes] = {}

    def seed_job(self, job: JobRecord) -> JobRecord:
        now = datetime.now(UTC)
        seeded = job.model_copy(
            update={
                "created_at": job.created_at or now,
                "updated_at": job.updated_at or now,
            }
        )
        self.jobs[seeded.id] = seeded
        return seeded

    def get_job(self, job_id: str) -> JobRecord | None:
        return self.jobs.get(job_id)

    def get_cache(self, prompt_hash: str) -> CacheEntry | None:
        entry = self.cache.get(prompt_hash)
        if entry is None:
            return None
        updated = CacheEntry(**{**entry.__dict__, "hit_count": entry.hit_count + 1})
        self.cache[prompt_hash] = updated
        return updated

    def claim_job(self, job_id: str, worker_run_id: str) -> JobRecord | None:
        job = self.jobs.get(job_id)
        if job is None or job.state != JobState.QUEUED:
            return None
        claimed = job.model_copy(
            update={
                "state": JobState.PLAN,
                "worker_run_id": worker_run_id,
                "updated_at": datetime.now(UTC),
            }
        )
        self.jobs[job_id] = claimed
        return claimed

    def advance_state(
        self,
        job_id: str,
        worker_run_id: str,
        state: JobState,
        *,
        attempt_code: int | None = None,
        attempt_visual: int | None = None,
        generated_code: str | None = None,
        langfuse_trace_id: str | None = None,
    ) -> bool:
        if state in _FORBIDDEN_ADVANCE_TARGETS:
            raise ValueError(
                f"advance_state cannot transition directly to {state.value}; use claim_job/finalize_*."
            )
        job = self.jobs.get(job_id)
        if job is None or job.worker_run_id != worker_run_id or job.state in TERMINAL_STATES:
            return False
        updates: dict[str, Any] = {"state": state, "updated_at": datetime.now(UTC)}
        if attempt_code is not None:
            if attempt_code < 0:
                raise ValueError("attempt_code must be non-negative.")
            updates["attempt_code"] = attempt_code
        if attempt_visual is not None:
            if attempt_visual < 0:
                raise ValueError("attempt_visual must be non-negative.")
            updates["attempt_visual"] = attempt_visual
        if generated_code is not None:
            updates["generated_code"] = generated_code
        if langfuse_trace_id:
            updates["langfuse_trace_id"] = langfuse_trace_id
        self.jobs[job_id] = job.model_copy(update=updates)
        return True

    def finalize_success(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        code: str,
        artifacts: RenderArtifacts,
        visual_qa: VisualQAResult | None,
        metrics: FinalizeMetrics,
        cacheable: bool,
    ) -> JobRecord:
        job = self.jobs.get(job_id)
        if job is None or job.worker_run_id != worker_run_id or job.state in TERMINAL_STATES:
            raise RuntimeError(f"Cannot finalize job {job_id}: invalid owner or already terminal.")

        prefix = f"renders/{job_id}/{worker_run_id}"
        video_path = f"{prefix}/final.mp4"
        self.storage[video_path] = artifacts.video_bytes
        video_url = f"{self._base_cdn_url}/{video_path}"

        keyframe_urls: list[str] = []
        for filename, png_bytes in artifacts.keyframes:
            safe_name = _sanitize_filename(filename)
            kf_path = f"{prefix}/{safe_name}"
            self.storage[kf_path] = png_bytes
            keyframe_urls.append(f"{self._base_cdn_url}/{kf_path}")

        completed = job.model_copy(
            update={
                "state": JobState.COMPLETE,
                "generated_code": code,
                "video_url": video_url,
                "keyframe_urls": keyframe_urls,
                "visual_qa_result": visual_qa,
                "visual_qa_warning": metrics.visual_qa_warning,
                "attempt_code": metrics.attempt_code,
                "attempt_visual": metrics.attempt_visual,
                "langfuse_trace_id": metrics.langfuse_trace_id or job.langfuse_trace_id,
                "latency_ms": metrics.latency_ms,
                "estimated_cost_usd": metrics.estimated_cost_usd,
                "updated_at": datetime.now(UTC),
            }
        )
        self.jobs[job_id] = completed

        if cacheable and not metrics.visual_qa_warning and job.parent_job_id is None:
            existing = self.cache.get(job.prompt_hash)
            self.cache[job.prompt_hash] = CacheEntry(
                prompt_hash=job.prompt_hash,
                prompt_version=PROMPT_VERSION,
                canonical_prompt=job.prompt,
                generated_code=code,
                video_url=video_url,
                video_size_bytes=len(artifacts.video_bytes),
                keyframe_urls=tuple(keyframe_urls),
                visual_qa_result=visual_qa,
                langfuse_trace_id=completed.langfuse_trace_id,
                source_job_id=job.id,
                is_preset=existing.is_preset if existing else False,
                preset_title=existing.preset_title if existing else None,
                hit_count=existing.hit_count if existing else 0,
            )

        return completed

    def finalize_failure(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        error_code: SafeErrorCode,
        metrics: FinalizeMetrics,
    ) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.worker_run_id != worker_run_id or job.state in TERMINAL_STATES:
            return False
        self.jobs[job_id] = job.model_copy(
            update={
                "state": JobState.FAILED,
                "error_code": error_code,
                "attempt_code": metrics.attempt_code,
                "attempt_visual": metrics.attempt_visual,
                "langfuse_trace_id": metrics.langfuse_trace_id or job.langfuse_trace_id,
                "latency_ms": metrics.latency_ms,
                "estimated_cost_usd": metrics.estimated_cost_usd,
                "updated_at": datetime.now(UTC),
            }
        )
        return True

    def reconcile_stale_job(
        self, job_id: str, *, stale_seconds: int = DEFAULT_STALE_SECONDS
    ) -> JobRecord | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if job.state in TERMINAL_STATES or job.updated_at is None:
            return job
        cutoff = datetime.now(UTC) - timedelta(seconds=stale_seconds)
        if job.updated_at < cutoff:
            failed = job.model_copy(
                update={
                    "state": JobState.FAILED,
                    "error_code": SafeErrorCode.WORKER_TIMEOUT,
                    "updated_at": datetime.now(UTC),
                }
            )
            self.jobs[job_id] = failed
            return failed
        return job


class SupabaseJobStore:
    """Production JobStore adapter backed by Supabase Postgres (service_role) & Storage."""

    def __init__(self, client: Any, *, bucket: str = STORAGE_BUCKET) -> None:
        self._client = client
        self._bucket = bucket

    def get_job(self, job_id: str) -> JobRecord | None:
        res = self._client.table("jobs").select("*").eq("id", job_id).limit(1).execute()
        rows = res.data or []
        return _row_to_job(rows[0]) if rows else None

    def get_cache(self, prompt_hash: str) -> CacheEntry | None:
        res = self._client.rpc(
            "increment_prompt_cache_hit", {"p_prompt_hash": prompt_hash}
        ).execute()
        rows = res.data or []
        return _row_to_cache_entry(rows[0]) if rows else None

    def claim_job(self, job_id: str, worker_run_id: str) -> JobRecord | None:
        res = (
            self._client.table("jobs")
            .update(
                {
                    "state": JobState.PLAN.value,
                    "worker_run_id": worker_run_id,
                }
            )
            .eq("id", job_id)
            .eq("state", JobState.QUEUED.value)
            .execute()
        )
        rows = res.data or []
        return _row_to_job(rows[0]) if rows else None

    def advance_state(
        self,
        job_id: str,
        worker_run_id: str,
        state: JobState,
        *,
        attempt_code: int | None = None,
        attempt_visual: int | None = None,
        generated_code: str | None = None,
        langfuse_trace_id: str | None = None,
    ) -> bool:
        if state in _FORBIDDEN_ADVANCE_TARGETS:
            raise ValueError(
                f"advance_state cannot transition directly to {state.value}; use claim_job/finalize_*."
            )
        payload: dict[str, Any] = {"state": state.value}
        if attempt_code is not None:
            if attempt_code < 0:
                raise ValueError("attempt_code must be non-negative.")
            payload["attempt_code"] = attempt_code
        if attempt_visual is not None:
            if attempt_visual < 0:
                raise ValueError("attempt_visual must be non-negative.")
            payload["attempt_visual"] = attempt_visual
        if generated_code is not None:
            payload["generated_code"] = generated_code
        if langfuse_trace_id:
            payload["langfuse_trace_id"] = langfuse_trace_id

        res = (
            self._client.table("jobs")
            .update(payload)
            .eq("id", job_id)
            .eq("worker_run_id", worker_run_id)
            .not_.in_("state", [s.value for s in TERMINAL_STATES])
            .execute()
        )
        return bool(res.data)

    def _upload_public(self, path: str, data: bytes, content_type: str) -> str:
        storage_api = self._client.storage.from_(self._bucket)
        storage_api.upload(
            path=path,
            file=data,
            file_options={
                "content-type": content_type,
                "cache-control": IMMUTABLE_CACHE_CONTROL,
                "upsert": "true",
            },
        )
        return str(storage_api.get_public_url(path))

    def finalize_success(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        code: str,
        artifacts: RenderArtifacts,
        visual_qa: VisualQAResult | None,
        metrics: FinalizeMetrics,
        cacheable: bool,
    ) -> JobRecord:
        # Pre-check ownership & non-terminal status BEFORE uploading to Storage
        existing = self.get_job(job_id)
        if (
            existing is None
            or existing.worker_run_id != worker_run_id
            or existing.state in TERMINAL_STATES
        ):
            raise RuntimeError(f"Cannot finalize job {job_id}: invalid owner or already terminal.")

        prefix = f"renders/{job_id}/{worker_run_id}"
        uploaded_paths: list[str] = []
        try:
            video_path = f"{prefix}/final.mp4"
            video_url = self._upload_public(video_path, artifacts.video_bytes, "video/mp4")
            uploaded_paths.append(video_path)

            keyframe_urls: list[str] = []
            for fname, png_bytes in artifacts.keyframes:
                safe_name = _sanitize_filename(fname)
                kf_path = f"{prefix}/{safe_name}"
                kf_url = self._upload_public(kf_path, png_bytes, "image/png")
                uploaded_paths.append(kf_path)
                keyframe_urls.append(kf_url)
        except Exception:
            if uploaded_paths:
                try:
                    self._client.storage.from_(self._bucket).remove(uploaded_paths)
                except Exception:
                    pass
            raise

        update_payload: dict[str, Any] = {
            "state": JobState.COMPLETE.value,
            "generated_code": code,
            "video_url": video_url,
            "keyframe_urls": keyframe_urls,
            "visual_qa_result": visual_qa.model_dump(mode="json") if visual_qa else None,
            "visual_qa_warning": metrics.visual_qa_warning,
            "attempt_code": metrics.attempt_code,
            "attempt_visual": metrics.attempt_visual,
            "latency_ms": metrics.latency_ms,
            "estimated_cost_usd": metrics.estimated_cost_usd,
        }
        if metrics.langfuse_trace_id:
            update_payload["langfuse_trace_id"] = metrics.langfuse_trace_id

        res = (
            self._client.table("jobs")
            .update(update_payload)
            .eq("id", job_id)
            .eq("worker_run_id", worker_run_id)
            .not_.in_("state", [s.value for s in TERMINAL_STATES])
            .execute()
        )
        rows = res.data or []
        if not rows:
            # Lost CAS race between pre-check and update: clean up our worker-scoped uploads
            try:
                self._client.storage.from_(self._bucket).remove(uploaded_paths)
            except Exception:
                pass
            raise RuntimeError(f"Cannot finalize job {job_id}: invalid owner or already terminal.")

        completed = _row_to_job(rows[0])

        if cacheable and not metrics.visual_qa_warning and completed.parent_job_id is None:
            self._client.table("prompt_cache").upsert(
                {
                    "prompt_hash": completed.prompt_hash,
                    "prompt_version": PROMPT_VERSION,
                    "canonical_prompt": completed.prompt,
                    "generated_code": code,
                    "video_url": video_url,
                    "video_size_bytes": len(artifacts.video_bytes),
                    "keyframe_urls": keyframe_urls,
                    "visual_qa_result": visual_qa.model_dump(mode="json") if visual_qa else None,
                    "langfuse_trace_id": completed.langfuse_trace_id,
                    "source_job_id": completed.id,
                    "last_accessed_at": datetime.now(UTC).isoformat(),
                },
                on_conflict="prompt_hash",
            ).execute()

        return completed

    def finalize_failure(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        error_code: SafeErrorCode,
        metrics: FinalizeMetrics,
    ) -> bool:
        payload: dict[str, Any] = {
            "state": JobState.FAILED.value,
            "error_code": error_code.value,
            "attempt_code": metrics.attempt_code,
            "attempt_visual": metrics.attempt_visual,
            "latency_ms": metrics.latency_ms,
            "estimated_cost_usd": metrics.estimated_cost_usd,
        }
        if metrics.langfuse_trace_id:
            payload["langfuse_trace_id"] = metrics.langfuse_trace_id

        res = (
            self._client.table("jobs")
            .update(payload)
            .eq("id", job_id)
            .eq("worker_run_id", worker_run_id)
            .not_.in_("state", [s.value for s in TERMINAL_STATES])
            .execute()
        )
        return bool(res.data)

    def reconcile_stale_job(
        self, job_id: str, *, stale_seconds: int = DEFAULT_STALE_SECONDS
    ) -> JobRecord | None:
        res = self._client.rpc(
            "reconcile_stale_job",
            {"p_job_id": job_id, "p_stale_seconds": stale_seconds},
        ).execute()
        rows = res.data or []
        return _row_to_job(rows[0]) if rows else None
