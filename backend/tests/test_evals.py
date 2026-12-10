"""Tests for eval dataset integrity, JSONL checkpointing, and Markdown benchmark table formatting."""

from __future__ import annotations

import json
import sys
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"


def test_eval_prompts_dataset_has_20_unique_tiered_prompts() -> None:
    prompts = json.loads((EVALS_DIR / "prompts.json").read_text(encoding="utf-8"))
    assert len(prompts) == 20
    ids = [p["id"] for p in prompts]
    assert len(set(ids)) == 20
    tiers = [p["tier"] for p in prompts]
    assert tiers.count("easy") == 7
    assert tiers.count("medium") == 7
    assert tiers.count("hard") == 6


def test_eval_checkpoint_and_markdown_table_generation(tmp_path: Path) -> None:
    sys.path.insert(0, str(EVALS_DIR))
    try:
        import run_evals

        recs = [
            run_evals.EvalRecord("easy_01", "easy", "v1_legacy", True, False, False, 0, 0, 12.0, 0.0, 0.001),
            run_evals.EvalRecord("easy_02", "easy", "v1_legacy", True, True, False, 0, 0, 14.0, 0.0, 0.001),
            run_evals.EvalRecord("easy_01", "easy", "v2_agentic", True, True, True, 0, 1, 20.0, 0.5, 0.005),
            run_evals.EvalRecord("easy_02", "easy", "v2_agentic", True, True, False, 0, 0, 18.0, 0.0, 0.003),
        ]
        ckpt = tmp_path / "results.jsonl"
        for r in recs:
            run_evals.append_checkpoint(ckpt, r)

        loaded = run_evals.load_checkpoints(ckpt)
        assert len(loaded) == 4
        table = run_evals.render_markdown_table(list(loaded.values()))
        assert "`v1_legacy`" in table
        assert "`v2_agentic`" in table
        assert "+50.0%" in table
        assert "50.0%" in table  # VQA catch & fix rate
    finally:
        sys.path.pop(0)
