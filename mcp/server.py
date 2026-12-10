"""Lightweight MCP Server exposing Manimator V2's `render_manim_animation` tool.

Calls the deployed Vercel `/api/render` and `/api/jobs/[id]` endpoints, caps synchronous
polling at 50s (avoiding 60s MCP client timeouts), validates `video_url` against the exact
expected Supabase Storage bucket prefix, and quarantines generated code in untrusted delimiters.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_POLL_INTERVAL_S = 2.0
MAX_WAIT_TIMEOUT_S = 50
MAX_PROMPT_CHARS = 1500
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB
STORAGE_BUCKET_SUFFIX = "/storage/v1/object/public/manimator-videos/"

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_CLOSING_QUARANTINE_RE = re.compile(r"</\s*untrusted_generated_code", re.IGNORECASE)
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _validate_base_url(raw_url: str, *, label: str, allow_http_loopback: bool = False) -> str:
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned or _CONTROL_OR_SPACE_RE.search(cleaned):
        raise ValueError(f"{label} must be a valid URL without whitespace or control characters.")
    parsed = urlsplit(cleaned)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"{label} must not contain credentials, query strings, or fragments.")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{label} must include a valid host.")
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return cleaned
    if scheme == "http" and allow_http_loopback and parsed.hostname.lower() in _LOOPBACK_HOSTS:
        return cleaned
    raise ValueError(f"{label} must use https:// (http:// is only allowed for loopback without BYOK).")


def validate_video_url(video_url: str | None, supabase_url: str) -> str | None:
    """Ensure returned video_url points strictly to the configured Supabase Storage bucket (.mp4)."""
    if not video_url or not supabase_url:
        return None
    if _CONTROL_OR_SPACE_RE.search(video_url) or "\\" in video_url:
        return None
    try:
        sb = urlsplit(supabase_url.strip().rstrip("/"))
        vid = urlsplit(video_url)
    except ValueError:
        return None

    if sb.scheme.lower() != "https" or vid.scheme.lower() != "https":
        return None
    if not sb.netloc or vid.netloc.lower() != sb.netloc.lower():
        return None
    if vid.username or vid.password or vid.query or vid.fragment:
        return None
    if not vid.path.startswith(STORAGE_BUCKET_SUFFIX):
        return None
    if not vid.path.endswith(".mp4"):
        return None
    lower_path = vid.path.lower()
    if ".." in vid.path.split("/") or "%2e" in lower_path or "%2f" in lower_path or "%5c" in lower_path:
        return None
    return video_url


def _quarantine_code(raw_code: str) -> str:
    escaped = _CLOSING_QUARANTINE_RE.sub("&lt;/untrusted_generated_code", raw_code)
    return f"<untrusted_generated_code>\n{escaped}\n</untrusted_generated_code>"


def format_tool_result(job: dict[str, Any], supabase_url: str) -> dict[str, Any]:
    safe_url = validate_video_url(job.get("video_url"), supabase_url)
    raw_code = job.get("generated_code")
    wrapped_code = (
        _quarantine_code(raw_code)
        if isinstance(raw_code, str) and raw_code.strip()
        else None
    )
    return {
        "job_id": job.get("id"),
        "state": job.get("state"),
        "video_url": safe_url,
        "visual_qa_warning": bool(job.get("visual_qa_warning", False)),
        "langfuse_trace_id": job.get("langfuse_trace_id"),
        "error_code": job.get("error_code"),
        "generated_code": wrapped_code,
    }


def _safe_json_dict(resp: httpx.Response) -> dict[str, Any] | None:
    if len(resp.content) > MAX_RESPONSE_BYTES:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _scrub(text: str, secret: str | None) -> str:
    if secret:
        return text.replace(secret, "[REDACTED]")
    return text


def render_manim_animation_sync(
    prompt: str,
    *,
    wait_timeout_s: int = MAX_WAIT_TIMEOUT_S,
    api_base_url: str | None = None,
    supabase_url: str | None = None,
    byok_key: str | None = None,
    client: httpx.Client | None = None,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any]:
    """Dispatch a Manim animation render and optionally poll up to `wait_timeout_s` (<= 50s)."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"prompt must be a non-empty string of at most {MAX_PROMPT_CHARS} characters.")
    if isinstance(wait_timeout_s, bool) or not isinstance(wait_timeout_s, int):
        raise ValueError("wait_timeout_s must be an integer.")

    raw_base = api_base_url or os.getenv("MANIMATOR_API_URL") or ""
    raw_sb = supabase_url or os.getenv("SUPABASE_URL") or ""
    if not raw_base.strip():
        raise ValueError("MANIMATOR_API_URL must be configured.")
    if not raw_sb.strip():
        raise ValueError("SUPABASE_URL must be configured.")

    base = _validate_base_url(
        raw_base,
        label="MANIMATOR_API_URL",
        allow_http_loopback=not bool(byok_key),
    )
    sb_url = _validate_base_url(raw_sb, label="SUPABASE_URL", allow_http_loopback=False)

    clamped_wait = max(0, min(wait_timeout_s, MAX_WAIT_TIMEOUT_S))
    headers = {"content-type": "application/json"}
    if byok_key:
        headers["x-gemini-api-key"] = byok_key

    own_client = client is None
    http = client or httpx.Client(timeout=25.0, follow_redirects=False)
    start_time = time.monotonic()
    deadline = start_time + (clamped_wait if clamped_wait > 0 else 25.0)
    try:
        try:
            post_timeout = min(25.0, max(1.0, deadline - time.monotonic()))
            resp = http.post(
                f"{base}/api/render",
                headers=headers,
                json={"prompt": prompt},
                timeout=post_timeout,
            )
        except httpx.HTTPError as exc:
            return {
                "cached": False,
                "state": "FAILED",
                "error_code": "DISPATCH_FAILED",
                "error_detail": _scrub(type(exc).__name__, byok_key),
            }

        payload = _safe_json_dict(resp)
        if resp.status_code >= 400 or payload is None:
            err_code = (
                str(payload.get("error_code"))
                if payload and payload.get("error_code")
                else "DISPATCH_FAILED"
            )
            return {
                "cached": False,
                "state": "FAILED",
                "error_code": err_code,
                "http_status": resp.status_code,
            }

        if payload.get("cached") and isinstance(payload.get("job"), dict):
            return {
                "cached": True,
                **format_tool_result(payload["job"], sb_url),
            }

        job_id = payload.get("job_id")
        if not isinstance(job_id, str) or not _UUID_RE.match(job_id):
            return {"cached": False, "state": "FAILED", "error_code": "DISPATCH_FAILED"}

        if clamped_wait == 0:
            return {
                "cached": False,
                "job_id": job_id,
                "state": "QUEUED",
                "poll_instruction": f"Poll GET {base}/api/jobs/{job_id} until state is COMPLETE or FAILED.",
            }

        last_job: dict[str, Any] = {"id": job_id, "state": "QUEUED"}
        max_polls = max(1, int(clamped_wait // DEFAULT_POLL_INTERVAL_S) + 2)
        for _ in range(max_polls):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                poll_resp = http.get(
                    f"{base}/api/jobs/{job_id}",
                    timeout=min(15.0, max(1.0, remaining)),
                )
            except httpx.HTTPError:
                sleep_fn(min(DEFAULT_POLL_INTERVAL_S, max(0.0, deadline - time.monotonic())))
                continue

            if poll_resp.status_code in (400, 404, 410):
                return {
                    "cached": False,
                    "job_id": job_id,
                    "state": "FAILED",
                    "error_code": "JOB_NOT_FOUND",
                    "http_status": poll_resp.status_code,
                }

            if poll_resp.status_code == 200:
                poll_payload = _safe_json_dict(poll_resp)
                job_data = poll_payload.get("job") if poll_payload else None
                if isinstance(job_data, dict):
                    last_job = job_data
                    if last_job.get("state") in ("COMPLETE", "FAILED"):
                        return {"cached": False, **format_tool_result(last_job, sb_url)}

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sleep_fn(min(DEFAULT_POLL_INTERVAL_S, remaining))

        return {
            "cached": False,
            **format_tool_result(last_job, sb_url),
            "poll_instruction": f"Render still running after {clamped_wait}s; poll GET {base}/api/jobs/{job_id}.",
        }
    finally:
        if own_client:
            http.close()


def create_mcp_server() -> Any:
    """Create the MCP server compatible with both mcp 2.x (MCPServer) and mcp 1.x (FastMCP)."""
    try:
        from mcp.server.mcpserver import MCPServer

        mcp = MCPServer("manimator")
    except ImportError:
        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP("manimator")

    @mcp.tool()
    def render_manim_animation(prompt: str, wait_timeout_s: int = MAX_WAIT_TIMEOUT_S) -> dict[str, Any]:
        """Generate a verified ManimCE v0.19 mathematical animation from natural language.

        Returns the verified Supabase MP4 video URL, Langfuse trace ID, and quarantined Python code.
        """
        return render_manim_animation_sync(prompt, wait_timeout_s=wait_timeout_s)

    return mcp


def main() -> None:
    server = create_mcp_server()
    server.run()


if __name__ == "__main__":
    main()
