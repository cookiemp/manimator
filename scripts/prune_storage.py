"""Off-hot-path Storage + prompt_cache + expired rate_limits pruning script.

Paginates past PostgREST's 1,000-row cap, counts preset bytes in total budget (while never
deleting presets), removes Storage objects safely without aborting the loop on transient
errors, and prunes expired rate_limits buckets.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlparse

DEFAULT_MAX_BYTES = 700 * 1024 * 1024  # 700 MB safety ceiling under Supabase 1 GB Free Tier
BUCKET = "manimator-videos"
PAGE_SIZE = 1000


def _extract_storage_path(public_url: str, bucket: str = BUCKET) -> str | None:
    marker = f"/object/public/{bucket}/"
    parsed = urlparse(public_url)
    idx = parsed.path.find(marker)
    if idx == -1:
        return None
    rel = unquote(parsed.path[idx + len(marker) :]).strip("/")
    return rel or None


def _fetch_all_cache_rows(client: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = (
            client.table("prompt_cache")
            .select("prompt_hash, video_url, keyframe_urls, video_size_bytes, is_preset, last_accessed_at")
            .order("last_accessed_at", desc=False)
            .range(offset, offset + PAGE_SIZE - 1)
            .execute()
            .data
            or []
        )
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    return rows


def prune_storage(client: Any, *, max_bytes: int = DEFAULT_MAX_BYTES, dry_run: bool = False) -> int:
    rows = _fetch_all_cache_rows(client)
    total_bytes = sum(int(r.get("video_size_bytes") or 0) for r in rows)

    if not dry_run:
        cutoff = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        try:
            client.table("rate_limits").delete().lt("window_expires_at", cutoff).execute()
        except Exception as exc:
            print(f"Warning: failed to prune expired rate_limits: {exc}", file=sys.stderr)

    if total_bytes <= max_bytes:
        print(
            f"Storage within budget: {total_bytes / (1024 * 1024):.1f} MB <= {max_bytes / (1024 * 1024):.1f} MB"
        )
        return 0

    removed = 0
    for row in rows:
        if total_bytes <= max_bytes:
            break
        if row.get("is_preset"):
            continue

        prompt_hash = row["prompt_hash"]
        paths: list[str] = []
        vpath = _extract_storage_path(str(row.get("video_url") or ""))
        if not vpath:
            print(f"Warning: skipping prompt_cache={prompt_hash} (unparseable video_url)", file=sys.stderr)
            continue
        paths.append(vpath)
        for kf_url in row.get("keyframe_urls") or []:
            kf_path = _extract_storage_path(str(kf_url))
            if kf_path:
                paths.append(kf_path)

        if dry_run:
            print(f"[DRY RUN] Would delete prompt_cache={prompt_hash} and paths={paths}")
            total_bytes -= int(row.get("video_size_bytes") or 0)
            removed += 1
            continue

        # Delete cache row first so concurrent readers never hit deleted Storage URLs,
        # then remove Storage objects; log but continue if a Storage remove fails transiently.
        client.table("prompt_cache").delete().eq("prompt_hash", prompt_hash).execute()
        try:
            client.storage.from_(BUCKET).remove(paths)
        except Exception as exc:
            print(
                f"Warning: storage.remove failed for prompt_cache={prompt_hash} paths={paths}: {exc}",
                file=sys.stderr,
            )
            continue

        total_bytes -= int(row.get("video_size_bytes") or 0)
        removed += 1

    print(f"Pruned {removed} non-preset cache entries.")
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Prune oldest non-preset Manimator Storage assets.")
    parser.add_argument("--max-mb", type=int, default=700)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        print("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.", file=sys.stderr)
        return 1

    from supabase import create_client

    client = create_client(url, key)
    prune_storage(client, max_bytes=args.max_mb * 1024 * 1024, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
