"""Modal App: Slim Ingress (<2s cold start) + Heavy ManimCE Orchestrator + Hardened Sandbox.

NOTE: Top-level imports are strictly stdlib + `modal` so `ingress_image` (which intentionally
does NOT install `manimator` or `contracts/`) can import this module cleanly with <2s cold start.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import modal

try:
    from fastapi import Request as _FastAPIRequest
except ImportError:  # pragma: no cover - slim/local test envs without fastapi
    _FastAPIRequest = Any  # type: ignore[misc,assignment]

APP_NAME = "manimator-v2"
SECRET_NAME = "manimator-secrets"
HMAC_MAX_SKEW_SECONDS = 60
MAX_DISPATCH_BODY_BYTES = 64 * 1024

_ASCII_TS_RE = re.compile(r"^[0-9]{1,12}$")
_HEX_SIG_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_HERE = Path(__file__).resolve()
REPO_ROOT = _HERE.parents[2] if len(_HERE.parents) > 2 else _HERE.parent

app = modal.App(APP_NAME)

# 1. Slim Ingress image (<2s cold start) for HMAC-verified async job dispatch
ingress_image = modal.Image.debian_slim(python_version="3.11").pip_install(
    "fastapi>=0.115.0", "pydantic>=2.7.0"
)

# 2. Heavy ManimCE + minimal TeX Live + FFmpeg image for Orchestrator & Sandbox
_TEXMF_HARDENING_B64 = base64.b64encode(
    b"shell_escape = f\nopenin_any = p\nopenout_any = p\n"
).decode("ascii")

_SMOKE_SCENE_B64 = base64.b64encode(
    (
        "from manim import *\n"
        "class Smoke(Scene):\n"
        "    def construct(self):\n"
        '        self.play(Write(MathTex(r"\\int_0^\\infty e^{-x^2}\\,dx")), FadeIn(Text("ok")))\n'
    ).encode("utf-8")
).decode("ascii")

_base_manim_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "build-essential",
        "pkg-config",
        "ffmpeg",
        "libpango1.0-dev",
        "libcairo2-dev",
        "texlive-base",
        "texlive-latex-recommended",
        "texlive-latex-extra",
        "texlive-science",
        "texlive-fonts-recommended",
        "cm-super",
        "dvisvgm",
        "fonts-dejavu-core",
        "fontconfig",
        "procps",
    )
    .pip_install(
        "manim==0.19.0",
        "google-genai>=1.0.0",
        "pydantic>=2.7.0",
        "cryptography>=42.0.0",
        "supabase>=2.10.0",
        "langfuse>=2.50.0,<3.0.0",
    )
    .run_commands(
        "useradd -m -s /bin/sh manimuser",
        "fc-cache -f",
        f"echo '{_TEXMF_HARDENING_B64}' | base64 -d > /etc/texmf/texmf.d/99-manimator-hardening.cnf && update-texmf",
        "test \"$(kpsewhich -var-value=openin_any)\" = \"p\" && test \"$(kpsewhich -var-value=shell_escape)\" = \"f\"",
        # Bake TeX format & font caches under /home/manimuser at build time (base64 avoids shell quoting bugs)
        f"echo '{_SMOKE_SCENE_B64}' | base64 -d > /tmp/smoke.py && chown manimuser:manimuser /tmp/smoke.py",
        "su - manimuser -c 'manim -ql --media_dir /tmp/smoke_media --output_file smoke.mp4 /tmp/smoke.py Smoke'",
        "rm -rf /tmp/smoke.py /tmp/smoke_media",
    )
)

if getattr(modal, "is_local", lambda: True)():
    manim_image = (
        _base_manim_image.add_local_dir(
            str(REPO_ROOT / "contracts"),
            remote_path="/app/contracts",
            copy=True,
        )
        .add_local_dir(
            str(REPO_ROOT / "backend" / "manimator"),
            remote_path="/app/manimator",
            copy=True,
            ignore=["__pycache__", "*.pyc"],
        )
        .run_commands(
            "python -c \"import sys; sys.path.insert(0, '/app'); from manimator.sandbox import MANIM_RUNNER_SCRIPT; open('/opt/manim_runner.py', 'w', encoding='utf-8').write(MANIM_RUNNER_SCRIPT)\"",
            "chmod 0700 /opt/manim_runner.py",
            "chown root:root /opt/manim_runner.py",
        )
    )
else:
    manim_image = _base_manim_image


def verify_hmac_signature(
    *,
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    raw_body: bytes,
    now: int | None = None,
) -> bool:
    """Verify strict ASCII X-Timestamp (within 60s) and 64-char hex HMAC-SHA256 signature."""
    if not secret or not timestamp_header or not signature_header:
        return False
    ts_str = timestamp_header.strip()
    sig_str = signature_header.strip()
    if not _ASCII_TS_RE.fullmatch(ts_str) or not _HEX_SIG_RE.fullmatch(sig_str):
        return False

    ts = int(ts_str)
    if ts <= 0:
        return False
    current = int(time.time()) if now is None else now
    if abs(current - ts) > HMAC_MAX_SKEW_SECONDS:
        return False

    mac = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("ascii") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(mac.encode("ascii"), sig_str.lower().encode("ascii"))


@app.function(
    image=manim_image,
    timeout=360,
    secrets=[modal.Secret.from_name(SECRET_NAME)],
)
def run_render_job(
    job_id: str,
    sealed_byok: str | None = None,
    previous_code: str | None = None,
) -> dict[str, Any]:
    """Orchestrator worker: holds secrets, unseals BYOK in RAM only, runs pipeline + isolated Sandbox."""
    import sys

    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from supabase import create_client

    from manimator.contracts import SafeErrorCode
    from manimator.llm import LLMRouter
    from manimator.pipeline import PipelineConfig, RenderPipeline
    from manimator.sandbox import ModalSandboxRunner
    from manimator.scrubbing import (
        BYOKError,
        configure_safe_logging,
        map_exception_to_safe_error,
        secret_scope,
        unseal_byok_key,
    )
    from manimator.store import FinalizeMetrics, SupabaseJobStore
    from manimator.telemetry import build_trace_sink
    from manimator.visual_qa import deterministic_pixel_precheck

    configure_safe_logging()
    worker_run_id = f"modal-{uuid.uuid4().hex}"

    sb_url = os.environ["SUPABASE_URL"]
    sb_key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    priv_pem_raw = os.getenv("BYOK_SEAL_PRIVATE_KEY", "")

    with secret_scope(
        os.getenv("GEMINI_API_KEY"),
        sb_key,
        priv_pem_raw,
        sealed_byok,
        os.getenv("LANGFUSE_SECRET_KEY"),
        os.getenv("MODAL_WEBHOOK_HMAC_SECRET"),
    ):
        store = SupabaseJobStore(create_client(sb_url, sb_key))
        job_preview = store.get_job(job_id)
        if job_preview is None:
            return {"job_id": job_id, "state": "NOT_FOUND", "error_code": None}

        is_byok = bool(job_preview.is_byok)
        byok_key: str | None = None

        if is_byok:
            if not sealed_byok:
                claimed = store.claim_job(job_id, worker_run_id)
                if claimed is not None:
                    store.finalize_failure(
                        job_id,
                        worker_run_id,
                        error_code=SafeErrorCode.INVALID_BYOK_KEY,
                        metrics=FinalizeMetrics(latency_ms=0),
                    )
                return {"job_id": job_id, "state": "FAILED", "error_code": SafeErrorCode.INVALID_BYOK_KEY.value}

            if not priv_pem_raw.strip():
                claimed = store.claim_job(job_id, worker_run_id)
                if claimed is not None:
                    store.finalize_failure(
                        job_id,
                        worker_run_id,
                        error_code=SafeErrorCode.INTERNAL_ERROR,
                        metrics=FinalizeMetrics(latency_ms=0),
                    )
                return {"job_id": job_id, "state": "FAILED", "error_code": SafeErrorCode.INTERNAL_ERROR.value}

            priv_pem = priv_pem_raw.replace("\\n", "\n")
            try:
                byok_key = unseal_byok_key(sealed_byok, job_id, priv_pem)
            except BYOKError:
                claimed = store.claim_job(job_id, worker_run_id)
                if claimed is not None:
                    store.finalize_failure(
                        job_id,
                        worker_run_id,
                        error_code=SafeErrorCode.INVALID_BYOK_KEY,
                        metrics=FinalizeMetrics(latency_ms=0),
                    )
                return {"job_id": job_id, "state": "FAILED", "error_code": SafeErrorCode.INVALID_BYOK_KEY.value}

        with secret_scope(byok_key):
            try:
                llm = LLMRouter(api_key=byok_key, is_byok=is_byok)
            except Exception as exc:
                safe_err = map_exception_to_safe_error(exc, is_byok=is_byok)
                claimed = store.claim_job(job_id, worker_run_id)
                if claimed is not None:
                    store.finalize_failure(
                        job_id,
                        worker_run_id,
                        error_code=safe_err,
                        metrics=FinalizeMetrics(latency_ms=0),
                    )
                return {"job_id": job_id, "state": "FAILED", "error_code": safe_err.value}

            sandbox_app = modal.App.lookup(APP_NAME, create_if_missing=True)
            sandbox_image = (
                modal.Image.from_id(os.environ["MODAL_IMAGE_ID"])
                if os.environ.get("MODAL_IMAGE_ID")
                else manim_image
            )
            sandbox = ModalSandboxRunner(app=sandbox_app, image=sandbox_image)
            pipeline = RenderPipeline(
                store=store,
                llm=llm,
                sandbox=sandbox,
                trace_sink=build_trace_sink(),
                config=PipelineConfig(enable_visual_qa=True),
                pixel_precheck=deterministic_pixel_precheck,
            )
            result = pipeline.run(job_id, worker_run_id, previous_code=previous_code)
            return {
                "job_id": job_id,
                "state": result.state.value if result else "SKIPPED",
                "video_url": result.video_url if result else None,
                "error_code": result.error_code.value if (result and result.error_code) else None,
            }


@app.function(
    image=ingress_image,
    secrets=[modal.Secret.from_name(SECRET_NAME)],
)
@modal.asgi_app()
def ingress_api():
    """Slim FastAPI ingress (<2s cold start) that authenticates Vercel HMAC and spawns run_render_job."""
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, ValidationError

    web_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @web_app.exception_handler(RequestValidationError)
    async def _static_validation_error(_request: _FastAPIRequest, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "INVALID_REQUEST"})

    class DispatchBody(BaseModel):
        job_id: uuid.UUID
        sealed_byok: str | None = None
        previous_code: str | None = None

    @web_app.post("/dispatch")
    async def dispatch(request: _FastAPIRequest) -> JSONResponse:
        raw_body = await request.body()
        if len(raw_body) > MAX_DISPATCH_BODY_BYTES:
            return JSONResponse(status_code=413, content={"error": "PAYLOAD_TOO_LARGE"})

        secret = os.environ.get("MODAL_WEBHOOK_HMAC_SECRET", "")
        if not verify_hmac_signature(
            secret=secret,
            timestamp_header=request.headers.get("x-timestamp"),
            signature_header=request.headers.get("x-signature"),
            raw_body=raw_body,
        ):
            raise HTTPException(status_code=401, detail="UNAUTHORIZED")

        try:
            body = DispatchBody.model_validate_json(raw_body)
        except ValidationError:
            return JSONResponse(status_code=400, content={"error": "INVALID_REQUEST"})

        await run_render_job.spawn.aio(
            job_id=str(body.job_id),
            sealed_byok=body.sealed_byok,
            previous_code=body.previous_code,
        )
        return JSONResponse(status_code=202, content={"accepted": True, "job_id": str(body.job_id)})

    return web_app
