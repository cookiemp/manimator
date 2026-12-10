"""Canonical domain contracts loaded from contracts/job-contract.json."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _load_contract_json() -> dict[str, object]:
    candidates = [
        Path(__file__).resolve().parents[2] / "contracts" / "job-contract.json",
        Path("/app/contracts/job-contract.json"),
    ]
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(
        "contracts/job-contract.json not found in repository root or /app/contracts/"
    )


_CONTRACT = _load_contract_json()

PROMPT_VERSION: str = str(_CONTRACT["promptVersion"])


class JobState(StrEnum):
    QUEUED = "QUEUED"
    PLAN = "PLAN"
    GENERATE_CODE = "GENERATE_CODE"
    AST_STATIC_VALIDATE = "AST_STATIC_VALIDATE"
    SANDBOX_RENDER_DRAFT = "SANDBOX_RENDER_DRAFT"
    VISUAL_QA_CRITIC = "VISUAL_QA_CRITIC"
    FIX_ERROR = "FIX_ERROR"
    FINAL_RENDER_UPLOAD = "FINAL_RENDER_UPLOAD"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"


class DefectType(StrEnum):
    BLANK_FRAME = "blank_frame"
    TEXT_CLIPPED_OFFSCREEN = "text_clipped_offscreen"
    SEVERE_OVERLAP = "severe_overlap"
    WRONG_SUBJECT = "wrong_subject"


class SafeErrorCode(StrEnum):
    INVALID_PROMPT = "INVALID_PROMPT"
    INVALID_BYOK_KEY = "INVALID_BYOK_KEY"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    DAILY_CAP_EXCEEDED = "DAILY_CAP_EXCEEDED"
    CONCURRENCY_LIMIT_EXCEEDED = "CONCURRENCY_LIMIT_EXCEEDED"
    DISPATCH_FAILED = "DISPATCH_FAILED"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_RATE_LIMITED = "LLM_RATE_LIMITED"
    AST_VALIDATION_FAILED = "AST_VALIDATION_FAILED"
    SANDBOX_RENDER_FAILED = "SANDBOX_RENDER_FAILED"
    SANDBOX_TIMEOUT = "SANDBOX_TIMEOUT"
    VIDEO_TOO_LARGE = "VIDEO_TOO_LARGE"
    STORAGE_UPLOAD_FAILED = "STORAGE_UPLOAD_FAILED"
    WORKER_TIMEOUT = "WORKER_TIMEOUT"
    INTERNAL_ERROR = "INTERNAL_ERROR"


TERMINAL_STATES: frozenset[JobState] = frozenset(
    JobState(s) for s in _CONTRACT["terminalStates"]  # type: ignore[union-attr]
)


def _assert_contract_parity() -> None:
    if [s.value for s in JobState] != _CONTRACT["jobStates"]:
        raise RuntimeError("JobState enum diverged from contracts/job-contract.json")
    if [d.value for d in DefectType] != _CONTRACT["defectTypes"]:
        raise RuntimeError("DefectType enum diverged from contracts/job-contract.json")
    if [e.value for e in SafeErrorCode] != _CONTRACT["safeErrorCodes"]:
        raise RuntimeError("SafeErrorCode enum diverged from contracts/job-contract.json")


SAFE_ERROR_MESSAGES: dict[SafeErrorCode, str] = {
    SafeErrorCode.INVALID_PROMPT: "Prompt must be between 1 and 1,500 characters.",
    SafeErrorCode.INVALID_BYOK_KEY: "The provided Gemini API key is invalid or unauthorized.",
    SafeErrorCode.RATE_LIMIT_EXCEEDED: "Hourly rate limit reached. Try again later or enable BYOK mode.",
    SafeErrorCode.DAILY_CAP_EXCEEDED: "Daily hosted render cap reached. Try again tomorrow or enable BYOK mode.",
    SafeErrorCode.CONCURRENCY_LIMIT_EXCEEDED: "Too many animations are rendering right now. Please retry shortly.",
    SafeErrorCode.DISPATCH_FAILED: "Could not dispatch the render worker. Please retry.",
    SafeErrorCode.LLM_UNAVAILABLE: "The AI code generator is temporarily unavailable. Please retry.",
    SafeErrorCode.LLM_RATE_LIMITED: "Upstream AI model rate limit reached. Please retry shortly.",
    SafeErrorCode.AST_VALIDATION_FAILED: "Generated animation code failed safety or ManimCE validation.",
    SafeErrorCode.SANDBOX_RENDER_FAILED: "Manim failed to render this animation after retries.",
    SafeErrorCode.SANDBOX_TIMEOUT: "Animation rendering exceeded the sandbox time limit.",
    SafeErrorCode.VIDEO_TOO_LARGE: "Rendered video exceeded the 12 MB output size limit.",
    SafeErrorCode.STORAGE_UPLOAD_FAILED: "Failed to store the rendered animation. Please retry.",
    SafeErrorCode.WORKER_TIMEOUT: "The render job timed out before completion.",
    SafeErrorCode.INTERNAL_ERROR: "An unexpected internal error occurred.",
}


def _assert_error_messages_parity() -> None:
    if set(SAFE_ERROR_MESSAGES.keys()) != set(SafeErrorCode):
        raise RuntimeError("SAFE_ERROR_MESSAGES diverged from SafeErrorCode enum")


_assert_contract_parity()
_assert_error_messages_parity()


class ValidationIssue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    line: int | None = None
    col: int | None = None


class ValidationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    valid: bool
    issues: tuple[ValidationIssue, ...] = ()
    duration_ms: float = 0.0

    def format_feedback(self) -> str:
        if self.valid:
            return "OK"
        lines: list[str] = []
        for issue in self.issues:
            loc = f" (line {issue.line})" if issue.line is not None else ""
            lines.append(f"- [{issue.code}]{loc}: {issue.message}")
        return "\n".join(lines)


class VisualQAResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    defects: tuple[DefectType, ...] = ()
    fix_instruction: str = ""

    @model_validator(mode="after")
    def _validate_consistency(self) -> VisualQAResult:
        if self.passed and self.defects:
            raise ValueError("VisualQAResult cannot have passed=True with non-empty defects.")
        return self


class LLMUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    backoff_ms: int = 0


class LLMTextResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    usage: LLMUsage


T = TypeVar("T", bound=BaseModel)


class LLMStructuredResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(frozen=True)

    parsed: T
    raw_text: str
    usage: LLMUsage


class RenderRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt: str = Field(min_length=1, max_length=1500)
    parent_job_id: str | None = None
    is_byok: bool = False

    @field_validator("prompt")
    @classmethod
    def _canonicalize_and_check_prompt(cls, value: str) -> str:
        from manimator.hashing import canonicalize_prompt

        return canonicalize_prompt(value)


class JobRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    prompt: str
    prompt_hash: str
    state: JobState
    parent_job_id: str | None = None
    worker_run_id: str | None = None
    attempt_code: int = 0
    attempt_visual: int = 0
    is_byok: bool = False
    is_preset: bool = False
    visual_qa_warning: bool = False
    generated_code: str | None = None
    video_url: str | None = None
    keyframe_urls: list[str] = Field(default_factory=list)
    visual_qa_result: VisualQAResult | None = None
    error_code: SafeErrorCode | None = None
    langfuse_trace_id: str | None = None
    latency_ms: int | None = None
    estimated_cost_usd: float | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("created_at", "updated_at")
    @classmethod
    def _ensure_utc_datetime(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
