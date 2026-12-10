"""Tests for canonical prompt normalization and deterministic cache-key hashing."""

from __future__ import annotations

import pytest

from manimator.hashing import (
    MAX_PROMPT_LENGTH,
    canonicalize_prompt,
    compute_code_hash,
    compute_prompt_hash,
)


def test_canonicalize_collapses_whitespace_and_strips_zero_width() -> None:
    raw = "  Explain\u200b  Fourier\n\tTransform\u200d  "
    assert canonicalize_prompt(raw) == "Explain Fourier Transform"
    # Idempotent
    assert canonicalize_prompt(canonicalize_prompt(raw)) == "Explain Fourier Transform"
    # Vertical tab / form feed / NEL preserve word boundaries
    assert canonicalize_prompt("Hello\x0bWorld\x0cTest\x85End") == "Hello World Test End"


def test_render_request_enforces_canonical_prompt() -> None:
    from pydantic import ValidationError
    from manimator.contracts import RenderRequest

    req = RenderRequest(prompt="  Hello\u200b  World ")
    assert req.prompt == "Hello World"
    with pytest.raises(ValidationError):
        RenderRequest(prompt="   \u200b\n\t  ")
    with pytest.raises(ValidationError):
        RenderRequest(prompt="\ufdfa" * 100)  # expands > 1500 under NFKC


def test_canonicalize_nfkc_normalizes_unicode() -> None:
    assert canonicalize_prompt("Ｆｏｕｒｉｅｒ") == "Fourier"


def test_canonicalize_rejects_empty_and_oversized() -> None:
    with pytest.raises(ValueError):
        canonicalize_prompt("   \u200b\n\t  ")
    with pytest.raises(ValueError):
        canonicalize_prompt("a" * (MAX_PROMPT_LENGTH + 1))


def test_prompt_hash_is_deterministic_and_version_scoped() -> None:
    h1 = compute_prompt_hash("A circle turning into a square", prompt_version="v2.0.0")
    h2 = compute_prompt_hash("  A  circle\nturning into a square ", prompt_version="v2.0.0")
    h3 = compute_prompt_hash("A circle turning into a square", prompt_version="v2.1.0")
    assert h1 == h2
    assert h1 != h3


def test_prompt_hash_distinguishes_follow_up_edits_by_code_hash() -> None:
    base = compute_prompt_hash("Make the curve red")
    edit_a = compute_prompt_hash(
        "Make the curve red", previous_code="from manim import *\n# scene A\n"
    )
    edit_a_crlf = compute_prompt_hash(
        "Make the curve red", previous_code="from manim import *\r\n# scene A\r\n"
    )
    edit_b = compute_prompt_hash(
        "Make the curve red", previous_code="from manim import *\n# scene B\n"
    )
    assert base != edit_a
    assert edit_a == edit_a_crlf
    assert edit_a != edit_b
    assert compute_code_hash("x = 1\r\n") == compute_code_hash("x = 1\n")
