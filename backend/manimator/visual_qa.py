"""Deterministic $0 pixel pre-check for extracted Manim keyframes (blank & frozen frame detection)."""

from __future__ import annotations

import io
from collections.abc import Sequence

from PIL import Image

from manimator.contracts import DefectType, VisualQAResult

_MAX_PIXELS = 4_000_000  # Bomb guard checked on header before decompression (<= 4 MP)
_THUMB_SIZE = (160, 90)
_BG_DIFF_THRESHOLD = 12
_MIN_NON_BG_RATIO = 0.0012  # 0.12% non-background pixels required
_MIN_MOTION_DELTA = 0.05  # Mean RGB delta across populated frames
_PIXEL_CHANGE_THRESHOLD = 15
_MIN_CHANGED_PIXEL_RATIO = 0.0004  # Allows small moving dots (~6+ pixels on 160x90)


def _decode_thumb_rgb(png_bytes: bytes) -> list[tuple[int, int, int]]:
    with Image.open(io.BytesIO(png_bytes)) as img:
        w, h = img.size
        if w <= 0 or h <= 0 or (w * h) > _MAX_PIXELS:
            raise ValueError(f"Keyframe dimensions {w}x{h} exceed {_MAX_PIXELS} pixel limit.")
        rgb = img.convert("RGB").resize(_THUMB_SIZE, Image.Resampling.BOX)
        raw = rgb.tobytes()
        return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]


def _estimate_bg_rgb(pixels: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    """Per-channel median background estimate (immune to corner-touching foreground objects)."""
    n = len(pixels)
    mid = n // 2
    rs = sorted(p[0] for p in pixels)
    gs = sorted(p[1] for p in pixels)
    bs = sorted(p[2] for p in pixels)
    return (rs[mid], gs[mid], bs[mid])


def _is_blank_frame(pixels: list[tuple[int, int, int]]) -> bool:
    if not pixels:
        return True
    bg_r, bg_g, bg_b = _estimate_bg_rgb(pixels)
    non_bg = 0
    for r, g, b in pixels:
        if (
            abs(r - bg_r) > _BG_DIFF_THRESHOLD
            or abs(g - bg_g) > _BG_DIFF_THRESHOLD
            or abs(b - bg_b) > _BG_DIFF_THRESHOLD
        ):
            non_bg += 1
    return (non_bg / len(pixels)) < _MIN_NON_BG_RATIO


def _frame_motion_metrics(
    a: list[tuple[int, int, int]], b: list[tuple[int, int, int]]
) -> tuple[float, float]:
    if not a or len(a) != len(b):
        return (0.0, 0.0)
    total = 0
    changed = 0
    for (r1, g1, b1), (r2, g2, b2) in zip(a, b):
        dr = abs(r1 - r2)
        dg = abs(g1 - g2)
        db = abs(b1 - b2)
        total += dr + dg + db
        if dr > _PIXEL_CHANGE_THRESHOLD or dg > _PIXEL_CHANGE_THRESHOLD or db > _PIXEL_CHANGE_THRESHOLD:
            changed += 1
    return (total / (len(a) * 3.0), changed / len(a))


def deterministic_pixel_precheck(
    keyframes: Sequence[tuple[str, bytes]],
) -> VisualQAResult | None:
    """Fast ($0) pixel check before calling Gemini Vision.

    Returns a failing `VisualQAResult` on objective blank-frame or zero-motion defects,
    or `None` when frames look populated and animated so Gemini Vision should inspect them.
    """
    if not keyframes:
        return None

    decoded: list[tuple[str, list[tuple[int, int, int]]]] = []
    for name, png_bytes in keyframes:
        try:
            decoded.append((name, _decode_thumb_rgb(png_bytes)))
        except Exception:
            return VisualQAResult(
                passed=False,
                defects=(DefectType.BLANK_FRAME,),
                fix_instruction=f"Keyframe `{name}` could not be decoded as a valid PNG.",
            )

    blank_names: list[str] = []
    populated: list[tuple[str, list[tuple[int, int, int]]]] = []
    for name, px in decoded:
        if _is_blank_frame(px):
            blank_names.append(name)
        else:
            populated.append((name, px))

    if len(blank_names) == len(decoded) or len(blank_names) >= 2:
        return VisualQAResult(
            passed=False,
            defects=(DefectType.BLANK_FRAME,),
            fix_instruction=(
                f"Keyframes {blank_names} are blank/empty. Ensure objects are visibly drawn "
                "early and remain on screen across the animation timeline."
            ),
        )

    # Check motion across populated (non-blank) frames only so blank-then-frozen is caught
    if len(populated) >= 2:
        max_delta = 0.0
        max_changed_ratio = 0.0
        for i in range(len(populated)):
            for j in range(i + 1, len(populated)):
                delta, changed_ratio = _frame_motion_metrics(populated[i][1], populated[j][1])
                if delta > max_delta:
                    max_delta = delta
                if changed_ratio > max_changed_ratio:
                    max_changed_ratio = changed_ratio
        if max_delta < _MIN_MOTION_DELTA and max_changed_ratio < _MIN_CHANGED_PIXEL_RATIO:
            return VisualQAResult(
                passed=False,
                defects=(DefectType.WRONG_SUBJECT,),
                fix_instruction=(
                    "The animation is completely static across populated keyframes. "
                    "Add visible step-by-step animations (Create, Write, Transform, .animate)."
                ),
            )

    return None
