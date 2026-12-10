"""Unit tests for ManimCE v0.19 distilled prompt rules and conditional domain addenda."""

from __future__ import annotations

from manimator.prompts import (
    MANIMCE_V019_CHEAT_SHEET,
    build_code_prompts,
    build_fix_prompts,
    select_domain_addenda,
)


def test_core_cheat_sheet_includes_layout_and_anti_pattern_invariants() -> None:
    assert "scale_to_fit_width(12.2)" in MANIMCE_V019_CHEAT_SHEET
    assert "NEVER call `self.add(mob)`" in MANIMCE_V019_CHEAT_SHEET
    assert "NEVER end on a blank screen" in MANIMCE_V019_CHEAT_SHEET


def test_simple_prompt_stays_compact_without_domain_addenda() -> None:
    addenda = select_domain_addenda("Animate a blue circle turning into a red square.")
    assert addenda == ""
    sys_prompt, _ = build_code_prompts("Animate a blue circle turning into a red square.", "1. Draw circle.")
    assert "3D Scene Recipes" not in sys_prompt
    assert "Dynamic ValueTracker" not in sys_prompt
    assert "Matrix & Linear Algebra" not in sys_prompt


def test_complex_prompts_inject_targeted_3d_tracker_and_matrix_addenda() -> None:
    sys_3d, _ = build_code_prompts("Render a 3D Lorenz attractor with two orbits.", "Use ThreeDScene.")
    assert "3D Scene Recipes" in sys_3d
    assert "add_fixed_in_frame_mobjects" in sys_3d
    assert "Dynamic ValueTracker" in sys_3d  # 'orbit' triggers tracker/traced path recipe
    assert "Matrix & Linear Algebra" not in sys_3d

    sys_fix, _ = build_fix_prompts(
        "Show a 2x2 matrix linear transformation of basis vectors.",
        "class GeneratedScene(Scene): pass",
        "SyntaxError",
    )
    assert "Matrix & Linear Algebra" in sys_fix
    assert "3D Scene Recipes" not in sys_fix
