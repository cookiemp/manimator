"""Sync required backend secrets from local .env into Modal's `manimator-secrets` without printing values."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"

MODAL_SECRET_KEYS = (
    "GEMINI_API_KEY",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "GEMINI_FAST_MODELS",
    "GEMINI_CODE_MODELS",
    "MODAL_WEBHOOK_HMAC_SECRET",
    "BYOK_SEAL_PRIVATE_KEY",
)


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        values[key] = val
    return values


def main() -> int:
    if not ENV_PATH.is_file():
        print("Missing .env file.", file=sys.stderr)
        return 1

    env = parse_env(ENV_PATH)
    missing = [k for k in MODAL_SECRET_KEYS if not env.get(k)]
    if missing:
        print(f"Missing required keys in .env: {missing}", file=sys.stderr)
        return 1

    cmd = [sys.executable, "-m", "modal", "secret", "create", "manimator-secrets", "--force"]
    for key in MODAL_SECRET_KEYS:
        cmd.append(f"{key}={env[key]}")

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print("Failed to sync Modal secret `manimator-secrets`.", file=sys.stderr)
        print(proc.stderr[-500:], file=sys.stderr)
        return proc.returncode

    print(f"Synced {len(MODAL_SECRET_KEYS)} keys into Modal secret `manimator-secrets`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
