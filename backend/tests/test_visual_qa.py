"""Tests for deterministic $0 pixel pre-check (blank & frozen frame detection)."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

from manimator.contracts import DefectType
from manimator.visual_qa import deterministic_pixel_precheck


def _png_bytes(color: tuple[int, int, int], *, rect: tuple[int, int, int, int] | None = None) -> bytes:
    img = Image.new("RGB", (320, 180), color)
    if rect is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle(rect, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_populated_animated_keyframes_pass_precheck() -> None:
    frames = (
        ("frame_25.png", _png_bytes((0, 0, 0), rect=(20, 20, 80, 80))),
        ("frame_60.png", _png_bytes((0, 0, 0), rect=(100, 40, 180, 120))),
        ("frame_95.png", _png_bytes((0, 0, 0), rect=(200, 60, 280, 140))),
    )
    assert deterministic_pixel_precheck(frames) is None


def test_single_blank_fadeout_frame_is_not_false_positive() -> None:
    frames = (
        ("frame_25.png", _png_bytes((0, 0, 0), rect=(20, 20, 100, 100))),
        ("frame_60.png", _png_bytes((0, 0, 0), rect=(120, 40, 220, 140))),
        ("frame_95.png", _png_bytes((0, 0, 0))),  # final fade-out
    )
    assert deterministic_pixel_precheck(frames) is None


def test_all_blank_frames_caught_as_blank_frame() -> None:
    frames = (
        ("frame_25.png", _png_bytes((0, 0, 0))),
        ("frame_60.png", _png_bytes((0, 0, 0))),
        ("frame_95.png", _png_bytes((0, 0, 0))),
    )
    res = deterministic_pixel_precheck(frames)
    assert res is not None
    assert res.passed is False
    assert DefectType.BLANK_FRAME in res.defects


def test_identical_static_frames_caught_as_frozen() -> None:
    static_png = _png_bytes((15, 20, 35), rect=(60, 40, 260, 140))
    frames = (
        ("frame_25.png", static_png),
        ("frame_60.png", static_png),
        ("frame_95.png", static_png),
    )
    res = deterministic_pixel_precheck(frames)
    assert res is not None
    assert res.passed is False
    assert DefectType.WRONG_SUBJECT in res.defects


def test_corrupt_png_caught_safely() -> None:
    res = deterministic_pixel_precheck((("frame_25.png", b"not-a-png"),))
    assert res is not None
    assert res.passed is False
    assert DefectType.BLANK_FRAME in res.defects


def test_blank_then_frozen_frames_are_caught() -> None:
    blank = _png_bytes((0, 0, 0))
    static = _png_bytes((0, 0, 0), rect=(80, 40, 240, 140))
    res = deterministic_pixel_precheck(
        (("frame_25.png", blank), ("frame_60.png", static), ("frame_95.png", static))
    )
    assert res is not None
    assert DefectType.WRONG_SUBJECT in res.defects


def test_corner_touching_tiny_artifact_does_not_bypass_blank_check() -> None:
    tiny_corner = _png_bytes((0, 0, 0), rect=(0, 0, 2, 2))
    res = deterministic_pixel_precheck(
        (("frame_25.png", tiny_corner), ("frame_60.png", tiny_corner), ("frame_95.png", tiny_corner))
    )
    assert res is not None
    assert DefectType.BLANK_FRAME in res.defects


def test_small_moving_dot_on_static_axes_passes_precheck() -> None:
    def _frame(dot_x: int) -> bytes:
        img = Image.new("RGB", (854, 480), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.line([(50, 240), (800, 240)], fill=(180, 180, 180), width=3)
        draw.ellipse([(dot_x - 6, 234), (dot_x + 6, 246)], fill=(255, 255, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    frames = (
        ("frame_25.png", _frame(200)),
        ("frame_60.png", _frame(420)),
        ("frame_95.png", _frame(640)),
    )
    assert deterministic_pixel_precheck(frames) is None
