"""Generate a local .env (if missing) with pre-filled RSA-2048 BYOK keys and HMAC secrets."""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from manimator.scrubbing import generate_rsa_keypair_pem

EXAMPLE_TEXT = """\
# Copy to .env and fill in your values
GEMINI_API_KEY=
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=https://cloud.langfuse.com
GEMINI_FAST_MODELS=gemini-2.5-flash,gemini-3-flash-preview
GEMINI_CODE_MODELS=gemini-3-flash-preview,gemini-2.5-flash
MODAL_WEBHOOK_HMAC_SECRET=
RATE_LIMIT_SALT=
BYOK_SEAL_PUBLIC_KEY=
BYOK_SEAL_PRIVATE_KEY=
"""


def main() -> int:
    (ROOT / ".env.example").write_text(EXAMPLE_TEXT, encoding="utf-8")
    env_path = ROOT / ".env"
    if env_path.exists():
        print(".env already exists; left untouched.")
        return 0

    priv, pub = generate_rsa_keypair_pem()
    priv_s = priv.decode("utf-8").strip().replace("\n", "\\n")
    pub_s = pub.decode("utf-8").strip().replace("\n", "\\n")
    hmac_s = secrets.token_hex(32)
    salt_s = secrets.token_hex(32)

    env_text = (
        "# === Fill in these 4 values ===\n"
        "GEMINI_API_KEY=\n"
        "SUPABASE_SERVICE_ROLE_KEY=\n"
        "LANGFUSE_PUBLIC_KEY=\n"
        "LANGFUSE_SECRET_KEY=\n"
        "LANGFUSE_HOST=https://cloud.langfuse.com\n"
        "\n"
        "# === Pre-filled for you (no action needed) ===\n"
        "SUPABASE_URL=https://ataoootsgxahovycrlux.supabase.co\n"
        "GEMINI_FAST_MODELS=gemini-2.5-flash\n"
        "GEMINI_CODE_MODELS=gemini-2.5-pro,gemini-2.5-flash\n"
        f"MODAL_WEBHOOK_HMAC_SECRET={hmac_s}\n"
        f"RATE_LIMIT_SALT={salt_s}\n"
        f'BYOK_SEAL_PUBLIC_KEY="{pub_s}"\n'
        f'BYOK_SEAL_PRIVATE_KEY="{priv_s}"\n'
    )
    env_path.write_text(env_text, encoding="utf-8")
    print("Created .env (gitignored) and .env.example with fresh RSA-2048 & HMAC secrets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
