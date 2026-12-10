"""Explicit, traceable RenderPipeline state machine with two-pass rendering, soft budget, and ratchet."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from manimator.contracts import (
    JobRecord,
    JobState,
    SafeErrorCode,
    VisualQAResult,
)
from manimator.llm import LLMRateLimitError, LLMRouter, LLMUnavailableError
from manimator.prompts import (
    build_code_prompts,
    build_fix_prompts,
    build_plan_prompts,
    build_visual_qa_prompts,
    extract_python_code,
)
from manimator.sandbox import SandboxResult, SandboxRunner
from manimator.scrubbing import map_exception_to_safe_error, scrub_secrets
from manimator.store import FinalizeMetrics, JobStore, RenderArtifacts
from manimator.telemetry import NoopTraceSink, TraceSink, estimate_gemini_cost_usd
from manimator.validator import validate_manim_code

MAX_CODE_RETRIES = 2
MAX_VISUAL_RETRIES = 2
MAX_TOTAL_FIXES_HOSTED = 3
MAX_TOTAL_FIXES_BYOK = 4
DEFAULT_SOFT_BUDGET_SECONDS = 310.0


class _OwnershipLostError(Exception):
    """Internal control-flow signal when DB CAS ownership is lost (e.g. reconciled stale job)."""


@dataclass(frozen=True)
class PipelineConfig:
    max_code_retries: int = MAX_CODE_RETRIES
    max_visual_retries: int = MAX_VISUAL_RETRIES
    max_total_fixes_hosted: int = MAX_TOTAL_FIXES_HOSTED
    max_total_fixes_byok: int = MAX_TOTAL_FIXES_BYOK
    soft_budget_seconds: float = DEFAULT_SOFT_BUDGET_SECONDS
    enable_visual_qa: bool = True
    cacheable: bool = True


class RenderPipeline:
    """Orchestrates PLAN -> GENERATE_CODE -> AST -> DRAFT -> VQA -> FIX -> FINAL_RENDER_UPLOAD."""

    def __init__(
        self,
        *,
        store: JobStore,
        llm: LLMRouter,
        sandbox: SandboxRunner,
        trace_sink: TraceSink | None = None,
        config: PipelineConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        pixel_precheck: Callable[[tuple[tuple[str, bytes], ...]], VisualQAResult | None] | None = None,
    ) -> None:
        self._store = store
        self._llm = llm
        self._sandbox = sandbox
        self._trace = trace_sink or NoopTraceSink()
        self._cfg = config or PipelineConfig()
        self._clock = clock
        self._pixel_precheck = pixel_precheck

    def _safe_start_trace(self, job_id: str, metadata: dict[str, Any]) -> str | None:
        try:
            return self._trace.start_trace(job_id, metadata)
        except Exception:
            return None

    def _safe_span(self, name: str, **kwargs: Any) -> None:
        try:
            self._trace.span(name, **kwargs)
        except Exception:
            pass

    def _safe_finish_trace(self, status: str, *, error_code: str | None = None) -> None:
        try:
            self._trace.finish_trace(status, error_code=error_code)
        except Exception:
            pass

    def _advance_or_abort(
        self,
        job_id: str,
        worker_run_id: str,
        state: JobState,
        **fields: Any,
    ) -> None:
        ok = self._store.advance_state(job_id, worker_run_id, state, **fields)
        if not ok:
            raise _OwnershipLostError()

    def run(
        self,
        job_id: str,
        worker_run_id: str,
        *,
        previous_code: str | None = None,
    ) -> JobRecord | None:
        """Execute a queued render job end-to-end. Returns None if another worker already claimed it."""
        job = self._store.claim_job(job_id, worker_run_id)
        if job is None:
            return None

        start_ts = self._clock()
        total_cost = 0.0
        attempt_code = 0
        attempt_visual = 0
        total_fixes = 0
        max_total_fixes = (
            self._cfg.max_total_fixes_byok if job.is_byok else self._cfg.max_total_fixes_hosted
        )

        trace_id: str | None = None
        best_code: str | None = None
        best_keyframes: tuple[tuple[str, bytes], ...] = ()
        best_vqa: VisualQAResult | None = None
        final_status = "FAILED"
        final_error_code: SafeErrorCode | None = None

        def _elapsed_s() -> float:
            return max(0.0, self._clock() - start_ts)

        def _elapsed_ms() -> int:
            return int(_elapsed_s() * 1000)

        def _budget_exceeded() -> bool:
            return _elapsed_s() >= self._cfg.soft_budget_seconds

        def _metrics(*, warning: bool = False) -> FinalizeMetrics:
            return FinalizeMetrics(
                latency_ms=_elapsed_ms(),
                estimated_cost_usd=round(total_cost, 6),
                langfuse_trace_id=trace_id,
                attempt_code=attempt_code,
                attempt_visual=attempt_visual,
                visual_qa_warning=warning,
            )

        try:
            trace_id = self._safe_start_trace(
                job_id,
                {"prompt_hash": job.prompt_hash, "is_byok": job.is_byok, "has_parent": job.parent_job_id is not None},
            )
            if trace_id:
                self._advance_or_abort(job_id, worker_run_id, JobState.PLAN, langfuse_trace_id=trace_id)

            # 1. PLAN
            plan_sys, plan_user = build_plan_prompts(job.prompt, previous_code=previous_code)
            plan_resp = self._llm.generate_text("fast", plan_sys, plan_user)
            plan_cost = estimate_gemini_cost_usd(plan_resp.usage)
            total_cost += plan_cost
            plan_text = plan_resp.text
            self._safe_span("PLAN", input_data=job.prompt, output_data=plan_text, usage=plan_resp.usage, cost_usd=plan_cost)

            # 2. GENERATE_CODE
            self._advance_or_abort(job_id, worker_run_id, JobState.GENERATE_CODE)
            code_sys, code_user = build_code_prompts(job.prompt, plan_text, previous_code=previous_code)
            code_resp = self._llm.generate_text("code", code_sys, code_user)
            code_cost = estimate_gemini_cost_usd(code_resp.usage)
            total_cost += code_cost
            current_code = extract_python_code(code_resp.text)
            self._safe_span("GENERATE_CODE", output_data=current_code, usage=code_resp.usage, cost_usd=code_cost)

            last_failure_code = SafeErrorCode.SANDBOX_RENDER_FAILED
            visual_qa_warning = False
            verified_code: str | None = None

            # 3. Validation -> Draft Render -> Visual QA -> Fix Loop
            while True:
                if _budget_exceeded():
                    last_failure_code = SafeErrorCode.WORKER_TIMEOUT
                    break

                # 3a. AST_STATIC_VALIDATE
                self._advance_or_abort(
                    job_id,
                    worker_run_id,
                    JobState.AST_STATIC_VALIDATE,
                    attempt_code=attempt_code,
                    attempt_visual=attempt_visual,
                    generated_code=current_code,
                )
                val = validate_manim_code(current_code)
                self._safe_span(
                    "AST_STATIC_VALIDATE",
                    output_data={"valid": val.valid, "issues": [i.model_dump() for i in val.issues], "duration_ms": val.duration_ms},
                )
                if not val.valid:
                    last_failure_code = SafeErrorCode.AST_VALIDATION_FAILED
                    if attempt_code >= self._cfg.max_code_retries or total_fixes >= max_total_fixes:
                        break
                    attempt_code += 1
                    total_fixes += 1
                    try:
                        current_code, fix_cost = self._run_fix(
                            job_id, worker_run_id, job.prompt, current_code, val.format_feedback(), plan_text, attempt_code, attempt_visual
                        )
                        total_cost += fix_cost
                    except (LLMUnavailableError, LLMRateLimitError):
                        if best_code is not None:
                            break
                        raise
                    continue

                if _budget_exceeded():
                    last_failure_code = SafeErrorCode.WORKER_TIMEOUT
                    break

                # 3b. SANDBOX_RENDER_DRAFT (-ql, 480p15)
                self._advance_or_abort(
                    job_id,
                    worker_run_id,
                    JobState.SANDBOX_RENDER_DRAFT,
                    attempt_code=attempt_code,
                    attempt_visual=attempt_visual,
                )
                draft: SandboxResult = self._sandbox.render(
                    current_code, "ql", extract_keyframes=self._cfg.enable_visual_qa
                )
                self._safe_span(
                    "SANDBOX_RENDER_DRAFT",
                    output_data={
                        "exit_code": draft.exit_code,
                        "timed_out": draft.timed_out,
                        "video_too_large": draft.video_too_large,
                        "duration_ms": draft.duration_ms,
                        "keyframes": len(draft.keyframes),
                        "stderr": scrub_secrets(draft.stderr),
                    },
                )
                if draft.exit_code != 0 or not draft.video_bytes:
                    if draft.timed_out:
                        last_failure_code = SafeErrorCode.SANDBOX_TIMEOUT
                    elif draft.video_too_large:
                        last_failure_code = SafeErrorCode.VIDEO_TOO_LARGE
                    else:
                        last_failure_code = SafeErrorCode.SANDBOX_RENDER_FAILED

                    if attempt_code >= self._cfg.max_code_retries or total_fixes >= max_total_fixes:
                        break
                    attempt_code += 1
                    total_fixes += 1
                    feedback = scrub_secrets(draft.stderr) or f"Sandbox exited with code {draft.exit_code}."
                    try:
                        current_code, fix_cost = self._run_fix(
                            job_id, worker_run_id, job.prompt, current_code, feedback, plan_text, attempt_code, attempt_visual
                        )
                        total_cost += fix_cost
                    except (LLMUnavailableError, LLMRateLimitError):
                        if best_code is not None:
                            break
                        raise
                    continue

                # Draft succeeded! Run optional deterministic pixel pre-check before ratcheting.
                precheck_fail = (
                    self._pixel_precheck(draft.keyframes)
                    if (self._pixel_precheck and draft.keyframes)
                    else None
                )
                if precheck_fail is not None and not precheck_fail.passed:
                    if best_code is None:
                        last_failure_code = SafeErrorCode.SANDBOX_RENDER_FAILED
                    if attempt_visual >= self._cfg.max_visual_retries or total_fixes >= max_total_fixes:
                        break
                    attempt_visual += 1
                    total_fixes += 1
                    feedback = f"Deterministic frame check failed ({[d.value for d in precheck_fail.defects]}): {precheck_fail.fix_instruction}"
                    try:
                        current_code, fix_cost = self._run_fix(
                            job_id, worker_run_id, job.prompt, current_code, feedback, plan_text, attempt_code, attempt_visual
                        )
                        total_cost += fix_cost
                    except (LLMUnavailableError, LLMRateLimitError):
                        if best_code is not None:
                            break
                        raise
                    continue

                # Snapshot best working code and clear any stale previous VQA result
                best_code = current_code
                best_keyframes = draft.keyframes
                best_vqa = None

                # 3c. VISUAL_QA_CRITIC (if enabled)
                if not self._cfg.enable_visual_qa:
                    verified_code = current_code
                    break

                if not draft.keyframes:
                    # VQA requested but no keyframes extracted -> never silently cache as VQA-verified
                    visual_qa_warning = True
                    verified_code = current_code
                    break

                if _budget_exceeded():
                    break

                self._advance_or_abort(
                    job_id,
                    worker_run_id,
                    JobState.VISUAL_QA_CRITIC,
                    attempt_code=attempt_code,
                    attempt_visual=attempt_visual,
                )
                vqa_sys, vqa_user = build_visual_qa_prompts(job.prompt)
                try:
                    vqa_resp = self._llm.generate_structured(
                        "fast",
                        vqa_sys,
                        vqa_user,
                        VisualQAResult,
                        images=[png for _, png in draft.keyframes],
                    )
                except (LLMUnavailableError, LLMRateLimitError) as vqa_exc:
                    # Transient VQA outage after working draft -> ratchet best_code with warning
                    self._safe_span("VISUAL_QA_CRITIC_ERROR", output_data={"error": type(vqa_exc).__name__})
                    break

                vqa_cost = estimate_gemini_cost_usd(vqa_resp.usage)
                total_cost += vqa_cost
                vqa_result = vqa_resp.parsed
                best_vqa = vqa_result
                self._safe_span(
                    "VISUAL_QA_CRITIC",
                    output_data=vqa_result.model_dump(mode="json"),
                    usage=vqa_resp.usage,
                    cost_usd=vqa_cost,
                )

                if vqa_result.passed and not vqa_result.defects:
                    verified_code = current_code
                    break

                if attempt_visual >= self._cfg.max_visual_retries or total_fixes >= max_total_fixes:
                    break

                attempt_visual += 1
                total_fixes += 1
                defect_names = ", ".join(d.value for d in vqa_result.defects)
                feedback = f"Visual QA defects [{defect_names}]: {vqa_result.fix_instruction}"
                try:
                    current_code, fix_cost = self._run_fix(
                        job_id, worker_run_id, job.prompt, current_code, feedback, plan_text, attempt_code, attempt_visual
                    )
                    total_cost += fix_cost
                except (LLMUnavailableError, LLMRateLimitError):
                    break

            # Unconditional best-working-code ratchet
            if verified_code is None and best_code is not None:
                verified_code = best_code
                visual_qa_warning = True

            if verified_code is None:
                final_error_code = last_failure_code
                self._store.finalize_failure(
                    job_id, worker_run_id, error_code=last_failure_code, metrics=_metrics()
                )
                return self._store.get_job(job_id)

            # Guard FINAL_RENDER_UPLOAD against soft budget exhaustion
            if _budget_exceeded():
                final_error_code = SafeErrorCode.WORKER_TIMEOUT
                self._store.finalize_failure(
                    job_id, worker_run_id, error_code=SafeErrorCode.WORKER_TIMEOUT, metrics=_metrics()
                )
                return self._store.get_job(job_id)

            # 4. FINAL_RENDER_UPLOAD (-qm, 720p30)
            self._advance_or_abort(
                job_id,
                worker_run_id,
                JobState.FINAL_RENDER_UPLOAD,
                attempt_code=attempt_code,
                attempt_visual=attempt_visual,
                generated_code=verified_code,
            )
            final_res = self._sandbox.render(verified_code, "qm", extract_keyframes=False)
            self._safe_span(
                "FINAL_RENDER_UPLOAD",
                output_data={
                    "exit_code": final_res.exit_code,
                    "timed_out": final_res.timed_out,
                    "video_too_large": final_res.video_too_large,
                    "duration_ms": final_res.duration_ms,
                    "video_bytes": len(final_res.video_bytes or b""),
                },
            )
            if final_res.exit_code != 0 or not final_res.video_bytes:
                err = (
                    SafeErrorCode.SANDBOX_TIMEOUT
                    if final_res.timed_out
                    else SafeErrorCode.VIDEO_TOO_LARGE
                    if final_res.video_too_large
                    else SafeErrorCode.SANDBOX_RENDER_FAILED
                )
                final_error_code = err
                self._store.finalize_failure(job_id, worker_run_id, error_code=err, metrics=_metrics())
                return self._store.get_job(job_id)

            completed = self._store.finalize_success(
                job_id,
                worker_run_id,
                code=verified_code,
                artifacts=RenderArtifacts(video_bytes=final_res.video_bytes, keyframes=best_keyframes),
                visual_qa=best_vqa,
                metrics=_metrics(warning=visual_qa_warning),
                cacheable=self._cfg.cacheable,
            )
            final_status = "COMPLETE"
            return completed

        except _OwnershipLostError:
            current = self._store.get_job(job_id)
            final_status = current.state.value if current else "FAILED"
            final_error_code = current.error_code if current else SafeErrorCode.WORKER_TIMEOUT
            return current
        except Exception as exc:
            safe_err = map_exception_to_safe_error(exc, is_byok=job.is_byok)
            final_error_code = safe_err
            self._store.finalize_failure(
                job_id, worker_run_id, error_code=safe_err, metrics=_metrics()
            )
            return self._store.get_job(job_id)
        finally:
            self._safe_finish_trace(
                final_status,
                error_code=final_error_code.value if final_error_code else None,
            )

    def _run_fix(
        self,
        job_id: str,
        worker_run_id: str,
        canonical_prompt: str,
        broken_code: str,
        feedback: str,
        plan_text: str,
        attempt_code: int,
        attempt_visual: int,
    ) -> tuple[str, float]:
        self._advance_or_abort(
            job_id,
            worker_run_id,
            JobState.FIX_ERROR,
            attempt_code=attempt_code,
            attempt_visual=attempt_visual,
        )
        fix_sys, fix_user = build_fix_prompts(canonical_prompt, broken_code, feedback, plan=plan_text)
        fix_resp = self._llm.generate_text("code", fix_sys, fix_user)
        fix_cost = estimate_gemini_cost_usd(fix_resp.usage)
        fixed_code = extract_python_code(fix_resp.text)
        self._safe_span(
            "FIX_ERROR",
            input_data={"feedback": feedback},
            output_data=fixed_code,
            usage=fix_resp.usage,
            cost_usd=fix_cost,
        )
        return fixed_code, fix_cost
