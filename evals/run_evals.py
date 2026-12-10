"""Baseline-and-Delta Eval Runner for Manimator V2.

Compares three variants under the EXACT SAME unified judge (exit_code == 0 + deterministic
pixel pre-check + unified Gemini Vision Visual QA rubric):
1. `v1_legacy`: Frozen V1 prompt (with legacy MathTex bug) + `gemini-2.5-flash`, 0 retries.
2. `v1_clean`:  V2 clean ManimCE cheat sheet + code-tier LLMRouter (`gemini-3-flash-preview` / `gemini-2.5-flash`), 0 retries (single-shot).
3. `v2_agentic`: Full V2 pipeline (PLAN -> CODE -> AST -> Draft -> Pixel Precheck -> Visual QA -> FIX -> Final).

Supports JSONL checkpointing (`evals/results.jsonl`), `--variant`, `--limit`, and Markdown table output.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT / "evals") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "evals"))

from manimator.contracts import JobRecord, JobState, VisualQAResult
from manimator.hashing import canonicalize_prompt, compute_prompt_hash
from manimator.llm import LLMRouter
from manimator.pipeline import PipelineConfig, RenderPipeline
from manimator.prompts import (
    build_code_prompts,
    build_visual_qa_prompts,
    extract_python_code,
)
from manimator.sandbox import SandboxRunner
from manimator.store import InMemoryJobStore
from manimator.telemetry import NoopTraceSink, estimate_gemini_cost_usd
from manimator.visual_qa import deterministic_pixel_precheck
from v1_legacy_prompt import V1_LEGACY_MODEL, build_v1_legacy_prompt

Variant = Literal["v1_legacy", "v1_clean", "v2_agentic"]
PROMPTS_PATH = REPO_ROOT / "evals" / "prompts.json"
DEFAULT_RESULTS_PATH = REPO_ROOT / "evals" / "results.jsonl"


@dataclass(frozen=True)
class EvalRecord:
    prompt_id: str
    tier: str
    variant: Variant
    compiled: bool
    visual_passed: bool
    vqa_caught_and_fixed: bool
    attempt_code: int
    attempt_visual: int
    exec_latency_s: float
    backoff_s: float
    cost_usd: float
    error_code: str | None = None


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return ordered[int(k)]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def load_checkpoints(path: Path) -> dict[tuple[str, str], EvalRecord]:
    done: dict[tuple[str, str], EvalRecord] = {}
    if not path.is_file():
        return done
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        rec = EvalRecord(**raw)
        done[(rec.prompt_id, rec.variant)] = rec
    return done


def append_checkpoint(path: Path, record: EvalRecord) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(record)) + "\n")


def _unified_visual_judge(
    judge_llm: LLMRouter,
    canonical_prompt: str,
    keyframes: tuple[tuple[str, bytes], ...],
) -> tuple[bool, float]:
    """Score any variant's rendered keyframes using the exact same deterministic + VLM judge."""
    if not keyframes:
        return False, 0.0
    pre = deterministic_pixel_precheck(keyframes)
    if pre is not None and not pre.passed:
        return False, 0.0
    sys_p, user_p = build_visual_qa_prompts(canonical_prompt)
    resp = judge_llm.generate_structured(
        "fast",
        sys_p,
        user_p,
        VisualQAResult,
        images=[png for _, png in keyframes],
    )
    cost = estimate_gemini_cost_usd(resp.usage)
    return bool(resp.parsed.passed and not resp.parsed.defects), cost


def run_single_shot_variant(
    *,
    prompt_id: str,
    tier: str,
    variant: Literal["v1_legacy", "v1_clean"],
    prompt_text: str,
    sandbox: SandboxRunner,
    llm: LLMRouter,
    judge_llm: LLMRouter,
) -> EvalRecord:
    canonical = canonicalize_prompt(prompt_text)
    t0 = time.perf_counter()
    backoff_ms = 0
    cost = 0.0

    try:
        if variant == "v1_legacy":
            resp = llm.generate_text("fast", "", build_v1_legacy_prompt(canonical))
        else:
            sys_p, user_p = build_code_prompts(canonical, "Implement the requested animation cleanly.")
            resp = llm.generate_text("code", sys_p, user_p)
        backoff_ms += resp.usage.backoff_ms
        cost += estimate_gemini_cost_usd(resp.usage)
        code = extract_python_code(resp.text)
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        return EvalRecord(
            prompt_id=prompt_id,
            tier=tier,
            variant=variant,
            compiled=False,
            visual_passed=False,
            vqa_caught_and_fixed=False,
            attempt_code=0,
            attempt_visual=0,
            exec_latency_s=round(max(0.0, elapsed - backoff_ms / 1000.0), 2),
            backoff_s=round(backoff_ms / 1000.0, 2),
            cost_usd=round(cost, 6),
            error_code=type(exc).__name__,
        )

    try:
        render_res = sandbox.render(code, "ql", extract_keyframes=True)
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        return EvalRecord(
            prompt_id=prompt_id,
            tier=tier,
            variant=variant,
            compiled=False,
            visual_passed=False,
            vqa_caught_and_fixed=False,
            attempt_code=0,
            attempt_visual=0,
            exec_latency_s=round(max(0.0, elapsed - backoff_ms / 1000.0), 2),
            backoff_s=round(backoff_ms / 1000.0, 2),
            cost_usd=round(cost, 6),
            error_code=f"SANDBOX_ERROR:{type(exc).__name__}",
        )

    exec_elapsed = time.perf_counter() - t0
    compiled = render_res.exit_code == 0 and bool(render_res.video_bytes)
    visual_ok = False
    err_code: str | None = None if compiled else f"EXIT_{render_res.exit_code}"
    if compiled:
        try:
            visual_ok, _judge_cost = _unified_visual_judge(judge_llm, canonical, render_res.keyframes)
        except Exception as exc:
            visual_ok = False
            err_code = f"JUDGE_ERROR:{type(exc).__name__}"

    return EvalRecord(
        prompt_id=prompt_id,
        tier=tier,
        variant=variant,
        compiled=compiled,
        visual_passed=visual_ok,
        vqa_caught_and_fixed=False,
        attempt_code=0,
        attempt_visual=0,
        exec_latency_s=round(max(0.0, exec_elapsed - backoff_ms / 1000.0), 2),
        backoff_s=round(backoff_ms / 1000.0, 2),
        cost_usd=round(cost, 6),
        error_code=err_code,
    )


def run_v2_agentic_variant(
    *,
    prompt_id: str,
    tier: str,
    prompt_text: str,
    sandbox: SandboxRunner,
    llm: LLMRouter,
) -> EvalRecord:
    canonical = canonicalize_prompt(prompt_text)
    store = InMemoryJobStore()
    job_id = f"eval-{prompt_id}"
    store.seed_job(
        JobRecord(
            id=job_id,
            prompt=canonical,
            prompt_hash=compute_prompt_hash(canonical),
            state=JobState.QUEUED,
        )
    )
    trace = NoopTraceSink()
    pipeline = RenderPipeline(
        store=store,
        llm=llm,
        sandbox=sandbox,
        trace_sink=trace,
        config=PipelineConfig(enable_visual_qa=True, cacheable=False),
        pixel_precheck=deterministic_pixel_precheck,
    )

    t0 = time.perf_counter()
    res = pipeline.run(job_id, "eval-worker")
    elapsed = time.perf_counter() - t0

    backoff_ms = sum(sp.usage.backoff_ms for sp in trace.spans if sp.usage is not None)
    compiled = res is not None and res.state == JobState.COMPLETE
    visual_ok = (
        compiled
        and not bool(res.visual_qa_warning)
        and res.visual_qa_result is not None
        and res.visual_qa_result.passed
        and not res.visual_qa_result.defects
    )
    vqa_caught_fixed = visual_ok and (res.attempt_visual > 0)

    return EvalRecord(
        prompt_id=prompt_id,
        tier=tier,
        variant="v2_agentic",
        compiled=compiled,
        visual_passed=visual_ok,
        vqa_caught_and_fixed=vqa_caught_fixed,
        attempt_code=res.attempt_code if res else 0,
        attempt_visual=res.attempt_visual if res else 0,
        exec_latency_s=round(max(0.0, elapsed - backoff_ms / 1000.0), 2),
        backoff_s=round(backoff_ms / 1000.0, 2),
        cost_usd=round(float(res.estimated_cost_usd or 0.0), 6) if res else 0.0,
        error_code=res.error_code.value if (res and res.error_code) else None,
    )


def render_markdown_table(records: list[EvalRecord]) -> str:
    """Summarize EvalRecords into a Baseline-vs-Delta Markdown benchmark table."""
    variants: list[Variant] = ["v1_legacy", "v1_clean", "v2_agentic"]
    by_var: dict[str, list[EvalRecord]] = {v: [r for r in records if r.variant == v] for v in variants}

    v1_legacy_rate = (
        100.0 * sum(r.visual_passed for r in by_var["v1_legacy"]) / len(by_var["v1_legacy"])
        if by_var["v1_legacy"]
        else None
    )

    lines = [
        "| Variant | N | Compile Pass (%) | Visual Pass (%) | Delta vs V1-Legacy | VQA Catch & Fix (%) | p50 Latency (s) | p95 Latency (s) | Avg Cost / Pass (¢) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for v in variants:
        rows = by_var[v]
        if not rows:
            continue
        n = len(rows)
        comp_pct = 100.0 * sum(r.compiled for r in rows) / n
        vis_pct = 100.0 * sum(r.visual_passed for r in rows) / n
        delta_str = (
            "—"
            if v == "v1_legacy" or v1_legacy_rate is None
            else f"{vis_pct - v1_legacy_rate:+.1f}%"
        )
        vqa_pct = 100.0 * sum(r.vqa_caught_and_fixed for r in rows) / n
        latencies = [r.exec_latency_s for r in rows]
        p50 = statistics.median(latencies)
        p95 = _percentile(latencies, 95.0)
        passed_rows = [r for r in rows if r.visual_passed]
        cost_str = (
            f"{(sum(r.cost_usd for r in passed_rows) / len(passed_rows)) * 100.0:.2f}¢"
            if passed_rows
            else "—"
        )
        lines.append(
            f"| `{v}` | {n} | {comp_pct:.1f}% | {vis_pct:.1f}% | {delta_str} | "
            f"{vqa_pct:.1f}% | {p50:.1f}s | {p95:.1f}s | {cost_str} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Manimator V1 vs V2 benchmark evals on Modal.")
    parser.add_argument(
        "--variant",
        choices=["v1_legacy", "v1_clean", "v2_agentic", "all"],
        default="all",
    )
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--ids", type=str, default="", help="Comma-separated prompt IDs to run")
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_PATH)
    parser.add_argument("--table-only", action="store_true")
    args = parser.parse_args()

    # Load repo .env if present (never overrides already-exported env vars)
    env_file = REPO_ROOT / ".env"
    if env_file.is_file():
        import os

        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v

    existing = load_checkpoints(args.results)
    if args.table_only:
        print(render_markdown_table(list(existing.values())))
        return 0

    all_prompts = json.loads(PROMPTS_PATH.read_text(encoding="utf-8"))
    if args.ids:
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        prompts = [p for p in all_prompts if p["id"] in wanted]
    else:
        prompts = all_prompts[: args.limit]
    variants: list[Variant] = (
        ["v1_legacy", "v1_clean", "v2_agentic"]
        if args.variant == "all"
        else [args.variant]  # type: ignore[list-item]
    )

    import modal
    from manimator.modal_app import manim_image
    from manimator.sandbox import ModalSandboxRunner

    legacy_llm = LLMRouter(fast_models=(V1_LEGACY_MODEL,))
    v2_llm = LLMRouter()
    judge_llm = LLMRouter(fast_models=("gemini-2.5-flash",))

    eval_app = modal.App("manimator-evals")
    with modal.enable_output(), eval_app.run():
        sandbox = ModalSandboxRunner(app=eval_app, image=manim_image)
        for item in prompts:
            pid = item["id"]
            tier = item["tier"]
            text = item["prompt"]
            for variant in variants:
                if (pid, variant) in existing:
                    continue
                if variant == "v1_legacy":
                    rec = run_single_shot_variant(
                        prompt_id=pid,
                        tier=tier,
                        variant="v1_legacy",
                        prompt_text=text,
                        sandbox=sandbox,
                        llm=legacy_llm,
                        judge_llm=judge_llm,
                    )
                elif variant == "v1_clean":
                    rec = run_single_shot_variant(
                        prompt_id=pid,
                        tier=tier,
                        variant="v1_clean",
                        prompt_text=text,
                        sandbox=sandbox,
                        llm=v2_llm,
                        judge_llm=judge_llm,
                    )
                else:
                    rec = run_v2_agentic_variant(
                        prompt_id=pid,
                        tier=tier,
                        prompt_text=text,
                        sandbox=sandbox,
                        llm=v2_llm,
                    )
                append_checkpoint(args.results, rec)
                existing[(pid, variant)] = rec
                print(f"[{variant}] {pid}: compiled={rec.compiled} visual={rec.visual_passed} cost=${rec.cost_usd:.5f}")

    print("\n" + render_markdown_table(list(existing.values())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
