"""Secret scrubbing, safe logging, RSA-OAEP BYOK envelope sealing, and safe error mapping."""

from __future__ import annotations

import base64
import dataclasses
import hmac
import json
import logging
import re
import time
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from manimator.contracts import SafeErrorCode

REDACTED = "[REDACTED]"
DEFAULT_BYOK_TTL_SECONDS = 600
BYOK_KEY_PATTERN = re.compile(r"^AIza[0-9A-Za-z_-]{35}$")

_ACTIVE_SECRETS: ContextVar[tuple[str, ...]] = ContextVar(
    "manimator_active_secrets", default=()
)

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "authorization",
        "x-gemini-api-key",
        "x-goog-api-key",
        "apikey",
        "api_key",
        "api-key",
        "access_token",
        "token",
        "secret",
        "password",
        "byok_key",
        "sealed_byok",
        "gemini_api_key",
        "gemini-api-key",
        "langfuse_secret_key",
        "supabase_service_role_key",
        "private_key",
        "x-signature",
    }
)

_REGEX_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Google API keys (full or truncated >= 20 suffix chars)
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), REDACTED),
    # JWTs (including optional base64 padding and alg=none empty signature)
    (
        re.compile(
            r"eyJ[A-Za-z0-9_-]{10,}={0,2}\.eyJ[A-Za-z0-9_-]{4,}={0,2}\.[A-Za-z0-9_-]*={0,2}"
        ),
        REDACTED,
    ),
    # Langfuse keys
    (re.compile(r"(?:sk|pk)-lf-[A-Za-z0-9_-]{8,}"), REDACTED),
    # Supabase new secret key format
    (re.compile(r"sb_secret_[A-Za-z0-9_-]{10,}"), REDACTED),
    # URL query parameters carrying keys/tokens
    (
        re.compile(
            r"([?&](?:key|api_key|apikey|token|access_token|auth|secret)=)[^&\s\"'<>]+",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
    # Quoted or unquoted Authorization / API key headers or key=value / JSON / httpx.Headers pairs
    (
        re.compile(
            r"([\"']?(?:authorization|x-gemini-api-key|x-goog-api-key|apikey|api[_-]?key|access_token)[\"']?\s*[:=]\s*[\"']?(?:(?:bearer|basic)\s+)?)[^\s\"',;\}]+",
            re.IGNORECASE,
        ),
        rf"\1{REDACTED}",
    ),
)

_RECORD_FACTORY_INSTALLED = False


class BYOKError(Exception):
    """Raised when BYOK key validation or RSA-OAEP unsealing fails."""


def validate_byok_key_format(api_key: str) -> bool:
    """Validate that a user-supplied Gemini API key matches Google's key format."""
    return isinstance(api_key, str) and bool(BYOK_KEY_PATTERN.fullmatch(api_key.strip()))


@contextmanager
def secret_scope(*secrets: str | None) -> Iterator[None]:
    """Bind per-task secrets into the ContextVar so all logs/traces scrub them automatically."""
    current = list(_ACTIVE_SECRETS.get())
    added: list[str] = []
    for raw in secrets:
        if not raw:
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        added.append(stripped)
        encoded = quote(stripped, safe="")
        if encoded != stripped:
            added.append(encoded)
    token = _ACTIVE_SECRETS.set(tuple(current + added))
    try:
        yield
    finally:
        _ACTIVE_SECRETS.reset(token)


def scrub_secrets(text: str, extra_secrets: Iterable[str | None] = ()) -> str:
    """Redact all active context secrets, explicit extra secrets, and known secret patterns."""
    if not text:
        return text

    candidates: set[str] = set(_ACTIVE_SECRETS.get())
    for secret in extra_secrets:
        if secret and secret.strip():
            s = secret.strip()
            candidates.add(s)
            encoded = quote(s, safe="")
            if encoded != s:
                candidates.add(encoded)

    result = text
    # Replace longest secrets first so shorter substrings cannot leave fragments behind.
    for secret in sorted(candidates, key=len, reverse=True):
        if secret in result:
            result = result.replace(secret, REDACTED)

    for pattern, replacement in _REGEX_SCRUB_PATTERNS:
        result = pattern.sub(replacement, result)

    return result


def scrub_payload(obj: Any, extra_secrets: Iterable[str | None] = ()) -> Any:
    """Recursively scrub strings, bytes, and sensitive dict keys inside nested payloads."""
    extra_tuple = tuple(extra_secrets)
    if isinstance(obj, str):
        return scrub_secrets(obj, extra_tuple)
    if isinstance(obj, (bytes, bytearray)):
        decoded = bytes(obj).decode("utf-8", errors="replace")
        return scrub_secrets(decoded, extra_tuple).encode("utf-8")
    if isinstance(obj, dict):
        scrubbed: dict[Any, Any] = {}
        for k, v in obj.items():
            clean_k = scrub_payload(k, extra_tuple)
            if isinstance(k, str) and k.strip().lower() in _SENSITIVE_KEY_NAMES:
                scrubbed[clean_k] = REDACTED
            else:
                scrubbed[clean_k] = scrub_payload(v, extra_tuple)
        return scrubbed
    if isinstance(obj, list):
        return [scrub_payload(item, extra_tuple) for item in obj]
    if isinstance(obj, tuple):
        return tuple(scrub_payload(item, extra_tuple) for item in obj)
    if isinstance(obj, (set, frozenset)):
        return type(obj)(scrub_payload(item, extra_tuple) for item in obj)
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return scrub_payload(obj.model_dump(mode="json"), extra_tuple)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return scrub_payload(dataclasses.asdict(obj), extra_tuple)
    if isinstance(obj, BaseException):
        return scrub_secrets(f"{type(obj).__name__}: {obj}", extra_tuple)
    return obj


def _scrub_log_record(record: logging.LogRecord) -> None:
    try:
        formatted = record.getMessage()
    except Exception:
        formatted = str(record.msg)
    record.msg = scrub_secrets(formatted)
    record.args = None

    if record.exc_info:
        exc_formatted = "".join(traceback.format_exception(*record.exc_info))
        record.exc_text = scrub_secrets(exc_formatted)
        record.exc_info = None
    elif record.exc_text:
        record.exc_text = scrub_secrets(record.exc_text)


class SecretScrubFilter(logging.Filter):
    """Logging filter that scrubs msg, args, and exc_info/exc_text on every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        _scrub_log_record(record)
        return True


def configure_safe_logging(level: int = logging.INFO) -> None:
    """Install record-factory scrubbing + handler filters and quiet noisy HTTP SDK loggers."""
    global _RECORD_FACTORY_INSTALLED
    if not _RECORD_FACTORY_INSTALLED:
        base_factory = logging.getLogRecordFactory()

        def _scrubbing_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = base_factory(*args, **kwargs)
            _scrub_log_record(record)
            return record

        logging.setLogRecordFactory(_scrubbing_factory)
        _RECORD_FACTORY_INSTALLED = True

    root = logging.getLogger()
    root.setLevel(level)
    scrub_filter = SecretScrubFilter()

    if not any(isinstance(f, SecretScrubFilter) for f in root.filters):
        root.addFilter(scrub_filter)
    for handler in root.handlers:
        if not any(isinstance(f, SecretScrubFilter) for f in handler.filters):
            handler.addFilter(scrub_filter)

    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def generate_rsa_keypair_pem() -> tuple[bytes, bytes]:
    """Generate an RSA-2048 PEM keypair for BYOK envelope sealing (dev/test helper)."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def seal_byok_key(
    api_key: str,
    job_id: str,
    public_key_pem: bytes | str,
    *,
    ttl_seconds: int = DEFAULT_BYOK_TTL_SECONDS,
    now: int | None = None,
) -> str:
    """Encrypt a BYOK Gemini API key into a job-bound, TTL-bounded RSA-OAEP-SHA256 envelope."""
    if not isinstance(api_key, str) or not validate_byok_key_format(api_key):
        raise BYOKError("Invalid Gemini API key format.")
    cleaned_key = api_key.strip()
    if not isinstance(job_id, str) or not job_id.strip():
        raise BYOKError("job_id is required to seal a BYOK key.")

    pub_bytes = (
        public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else public_key_pem
    )
    pub_key = serialization.load_pem_public_key(pub_bytes)
    if not isinstance(pub_key, rsa.RSAPublicKey):
        raise BYOKError("BYOK seal public key must be an RSA public key.")

    ts = int(time.time()) if now is None else now
    payload = json.dumps(
        {"k": cleaned_key, "job_id": job_id, "exp": ts + ttl_seconds},
        separators=(",", ":"),
    ).encode("utf-8")

    ciphertext = pub_key.encrypt(
        payload,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return base64.urlsafe_b64encode(ciphertext).decode("ascii")


def unseal_byok_key(
    sealed_token: str,
    expected_job_id: str,
    private_key_pem: bytes | str,
    *,
    now: int | None = None,
) -> str:
    """Decrypt and verify a job-bound RSA-OAEP-SHA256 BYOK envelope."""
    if not sealed_token or not expected_job_id:
        raise BYOKError("Missing sealed BYOK token or expected job_id.")

    priv_bytes = (
        private_key_pem.encode("utf-8")
        if isinstance(private_key_pem, str)
        else private_key_pem
    )
    try:
        priv_key = serialization.load_pem_private_key(priv_bytes, password=None)
        if not isinstance(priv_key, rsa.RSAPrivateKey):
            raise BYOKError("BYOK seal private key must be an RSA private key.")
        padded = sealed_token + "=" * (-len(sealed_token) % 4)
        ciphertext = base64.urlsafe_b64decode(padded.encode("ascii"))
        plaintext = priv_key.decrypt(
            ciphertext,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        data = json.loads(plaintext.decode("utf-8"))
    except BYOKError:
        raise
    except Exception as exc:
        raise BYOKError("Failed to decrypt BYOK envelope.") from exc

    if not isinstance(data, dict):
        raise BYOKError("Malformed BYOK envelope payload.")

    key = data.get("k")
    token_job_id = data.get("job_id")
    exp = data.get("exp")

    if (
        not isinstance(key, str)
        or not isinstance(token_job_id, str)
        or isinstance(exp, bool)
        or not isinstance(exp, int)
    ):
        raise BYOKError("Malformed BYOK envelope payload.")

    if not hmac.compare_digest(token_job_id, expected_job_id):
        raise BYOKError("BYOK envelope job_id mismatch.")

    ts = int(time.time()) if now is None else now
    if exp < ts:
        raise BYOKError("BYOK envelope has expired.")

    if not validate_byok_key_format(key):
        raise BYOKError("Decrypted BYOK key has invalid format.")

    return key


def map_exception_to_safe_error(
    exc: BaseException, *, is_byok: bool = False
) -> SafeErrorCode:
    """Map an arbitrary exception to a fixed user-safe SafeErrorCode (never leaks raw text)."""
    if isinstance(exc, BYOKError):
        return SafeErrorCode.INVALID_BYOK_KEY
    if isinstance(exc, TimeoutError):
        return SafeErrorCode.SANDBOX_TIMEOUT

    error_kind = getattr(exc, "safe_error_kind", None)
    if error_kind == "auth":
        return SafeErrorCode.INVALID_BYOK_KEY if is_byok else SafeErrorCode.LLM_UNAVAILABLE
    if error_kind == "rate_limit":
        return SafeErrorCode.LLM_RATE_LIMITED
    if error_kind == "unavailable":
        return SafeErrorCode.LLM_UNAVAILABLE

    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code in (401, 403):
        return SafeErrorCode.INVALID_BYOK_KEY if is_byok else SafeErrorCode.LLM_UNAVAILABLE
    if status_code == 429:
        return SafeErrorCode.LLM_RATE_LIMITED
    if isinstance(status_code, int) and 500 <= status_code < 600:
        return SafeErrorCode.LLM_UNAVAILABLE

    msg_lower = str(exc).lower()
    if any(
        token in msg_lower
        for token in (
            "api_key_invalid",
            "api key not valid",
            "api key expired",
            "api key not found",
            "permission_denied",
        )
    ) or (
        "api key" in msg_lower
        and ("invalid" in msg_lower or "not valid" in msg_lower or "unauth" in msg_lower)
    ):
        return SafeErrorCode.INVALID_BYOK_KEY if is_byok else SafeErrorCode.LLM_UNAVAILABLE
    if (
        re.search(r"\b429\b", msg_lower)
        or "resource_exhausted" in msg_lower
        or "quota" in msg_lower
    ):
        return SafeErrorCode.LLM_RATE_LIMITED

    return SafeErrorCode.INTERNAL_ERROR
