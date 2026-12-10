"""Canonical prompt normalization and deterministic cache-key hashing.

The exact string returned by `canonicalize_prompt` MUST be fed to both
`compute_prompt_hash` and the LLM so hash normalization can never diverge from
what the model interprets.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from manimator.contracts import PROMPT_VERSION

MAX_PROMPT_LENGTH = 1500
_WHITESPACE_RE = re.compile(r"\s+")
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})


def canonicalize_prompt(raw: str) -> str:
    """Normalize a user prompt into a safe, deterministic canonical form."""
    if not isinstance(raw, str):
        raise ValueError("Prompt must be a string.")

    normalized = unicodedata.normalize("NFKC", raw)
    # Convert all whitespace (including \x0b, \x0c, \x85) to spaces before stripping Cc/Cf/Cs.
    chars: list[str] = []
    for ch in normalized:
        if ch.isspace():
            chars.append(" ")
        elif unicodedata.category(ch) not in _CONTROL_CATEGORIES:
            chars.append(ch)
    collapsed = _WHITESPACE_RE.sub(" ", "".join(chars)).strip()

    if not collapsed:
        raise ValueError("Prompt must not be empty.")
    if len(collapsed) > MAX_PROMPT_LENGTH:
        raise ValueError(f"Prompt exceeds maximum length of {MAX_PROMPT_LENGTH} characters.")
    return collapsed


def compute_code_hash(code: str) -> str:
    """Deterministic SHA-256 hash of a Manim script with normalized line endings."""
    normalized = code.replace("\r\n", "\n").replace("\r", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_prompt_hash(
    prompt: str,
    *,
    prompt_version: str = PROMPT_VERSION,
    previous_code: str | None = None,
) -> str:
    """Compute a collision-free SHA-256 cache key for a canonical prompt and optional parent code."""
    canonical = canonicalize_prompt(prompt)
    prev_hash = compute_code_hash(previous_code) if previous_code is not None else None
    payload = json.dumps(
        [prompt_version, canonical, prev_hash],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
