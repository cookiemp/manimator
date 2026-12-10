"""Tests for secret scrubbing, root logger filtering, RSA-OAEP BYOK sealing, and safe errors."""

from __future__ import annotations

import logging

import pytest

from manimator.contracts import SafeErrorCode
from manimator.scrubbing import (
    REDACTED,
    BYOKError,
    SecretScrubFilter,
    generate_rsa_keypair_pem,
    map_exception_to_safe_error,
    scrub_payload,
    scrub_secrets,
    seal_byok_key,
    secret_scope,
    unseal_byok_key,
    validate_byok_key_format,
)

FAKE_BYOK_KEY = "AIza" + "A" * 35
FAKE_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.signature_payload_12345"
FAKE_LF_SECRET = "sk-lf-12345678-abcd-efgh"


def test_validate_byok_key_format() -> None:
    assert validate_byok_key_format(FAKE_BYOK_KEY) is True
    assert validate_byok_key_format("AIzaShort") is False
    assert validate_byok_key_format("not-a-key") is False
    assert validate_byok_key_format("") is False


def test_scrub_secrets_redacts_context_regex_and_nested_payload() -> None:
    with secret_scope(FAKE_BYOK_KEY, "custom+secret/token"):
        raw = (
            f"GET https://api.example.com?key={FAKE_BYOK_KEY} "
            f"Authorization: Bearer {FAKE_JWT} "
            f"X-Gemini-API-Key: {FAKE_BYOK_KEY} "
            f"langfuse={FAKE_LF_SECRET} "
            f"encoded=custom%2Bsecret%2Ftoken"
        )
        cleaned = scrub_secrets(raw)
        assert FAKE_BYOK_KEY not in cleaned
        assert FAKE_JWT not in cleaned
        assert FAKE_LF_SECRET not in cleaned
        assert "custom%2Bsecret%2Ftoken" not in cleaned
        assert REDACTED in cleaned

        payload = {"headers": {"x-gemini-api-key": FAKE_BYOK_KEY}, "items": [FAKE_JWT]}
        scrubbed_payload = scrub_payload(payload)
        assert scrubbed_payload["headers"]["x-gemini-api-key"] == REDACTED
        assert scrubbed_payload["items"][0] == REDACTED


def test_secret_scrub_filter_scrubs_msg_args_and_exc_info() -> None:
    logger = logging.getLogger("test.manimator.scrub")
    logger.setLevel(logging.DEBUG)
    records: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = CaptureHandler()
    handler.addFilter(SecretScrubFilter())
    logger.addHandler(handler)
    logger.propagate = False

    try:
        with secret_scope(FAKE_BYOK_KEY):
            try:
                raise RuntimeError(f"Upstream error for key={FAKE_BYOK_KEY}")
            except RuntimeError:
                logger.error("Failed request with %s", FAKE_BYOK_KEY, exc_info=True)
    finally:
        logger.removeHandler(handler)

    assert len(records) == 1
    rec = records[0]
    assert FAKE_BYOK_KEY not in rec.getMessage()
    assert rec.args is None
    assert rec.exc_info is None
    assert rec.exc_text is not None
    assert FAKE_BYOK_KEY not in rec.exc_text
    assert REDACTED in rec.exc_text


def test_rsa_oaep_byok_seal_and_unseal_roundtrip_and_guards() -> None:
    priv_pem, pub_pem = generate_rsa_keypair_pem()
    job_id = "11111111-2222-4333-8444-555555555555"

    token = seal_byok_key(FAKE_BYOK_KEY, job_id, pub_pem, ttl_seconds=600, now=1_000_000)
    assert FAKE_BYOK_KEY not in token

    # Valid unseal
    assert unseal_byok_key(token, job_id, priv_pem, now=1_000_100) == FAKE_BYOK_KEY

    # Wrong job_id rejected (anti-replay)
    with pytest.raises(BYOKError, match="job_id mismatch"):
        unseal_byok_key(token, "99999999-2222-4333-8444-555555555555", priv_pem, now=1_000_100)

    # Expired token rejected
    with pytest.raises(BYOKError, match="expired"):
        unseal_byok_key(token, job_id, priv_pem, now=1_000_601)

    # Tampered token rejected without leaking key
    with pytest.raises(BYOKError) as exc_info:
        unseal_byok_key("invalid-base64!!!", job_id, priv_pem, now=1_000_100)
    assert FAKE_BYOK_KEY not in str(exc_info.value)


def test_map_exception_to_safe_error_never_leaks_raw_message() -> None:
    class FakeHTTPError(Exception):
        def __init__(self, code: int, msg: str) -> None:
            super().__init__(msg)
            self.code = code

    assert map_exception_to_safe_error(FakeHTTPError(401, FAKE_BYOK_KEY), is_byok=True) == SafeErrorCode.INVALID_BYOK_KEY
    assert map_exception_to_safe_error(FakeHTTPError(401, "secret"), is_byok=False) == SafeErrorCode.LLM_UNAVAILABLE
    assert map_exception_to_safe_error(FakeHTTPError(400, "400 INVALID_ARGUMENT: API_KEY_INVALID"), is_byok=True) == SafeErrorCode.INVALID_BYOK_KEY
    assert map_exception_to_safe_error(FakeHTTPError(429, "quota"), is_byok=False) == SafeErrorCode.LLM_RATE_LIMITED
    assert map_exception_to_safe_error(TimeoutError("60s"), is_byok=False) == SafeErrorCode.SANDBOX_TIMEOUT
    assert map_exception_to_safe_error(RuntimeError("boom"), is_byok=False) == SafeErrorCode.INTERNAL_ERROR

    from manimator.llm import LLMAuthError, LLMRateLimitError, LLMUnavailableError

    assert map_exception_to_safe_error(LLMAuthError("auth"), is_byok=True) == SafeErrorCode.INVALID_BYOK_KEY
    assert map_exception_to_safe_error(LLMAuthError("auth"), is_byok=False) == SafeErrorCode.LLM_UNAVAILABLE
    assert map_exception_to_safe_error(LLMRateLimitError("rl")) == SafeErrorCode.LLM_RATE_LIMITED
    assert map_exception_to_safe_error(LLMUnavailableError("down")) == SafeErrorCode.LLM_UNAVAILABLE


def test_scrubbing_quoted_headers_bytes_padded_jwt_and_child_logger() -> None:
    import io
    from manimator.scrubbing import configure_safe_logging

    assert "super_secret_token_123" not in scrub_secrets('{"Authorization": "Bearer super_secret_token_123"}')
    assert "super_secret_token_123" not in scrub_secrets("Headers({'x-goog-api-key': 'super_secret_token_123'})")
    assert "super_secret_token_123" not in scrub_secrets("GET https://example.com?access_token=super_secret_token_123")
    assert "signature12345" not in scrub_secrets("eyJhbGciOiJIUzI1NiJ9.eyJhIjoxfQ==.signature12345")
    assert "eyJyb2xlIjoic2VydmljZV9yb2xlIn0" not in scrub_secrets("eyJhbGciOiJub25lIn0.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.")

    payload = scrub_payload({"headers": {"x-gemini-api-key": "custom-secret"}, "raw": FAKE_BYOK_KEY.encode()})
    assert payload["headers"]["x-gemini-api-key"] == REDACTED
    assert FAKE_BYOK_KEY.encode() not in payload["raw"]

    # Child logger + handler added AFTER configure_safe_logging
    configure_safe_logging()
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        logging.getLogger("manimator.child_regression").error("Key leaked: %s", FAKE_BYOK_KEY)
    finally:
        root.removeHandler(handler)
    assert FAKE_BYOK_KEY not in buf.getvalue()
    assert REDACTED in buf.getvalue()


def test_unseal_rejects_bool_exp_and_non_dict_json() -> None:
    import base64
    import json
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    priv_pem, pub_pem = generate_rsa_keypair_pem()
    pub = serialization.load_pem_public_key(pub_pem)

    def _raw_seal(obj: object) -> str:
        ct = pub.encrypt(
            json.dumps(obj).encode("utf-8"),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        return base64.urlsafe_b64encode(ct).decode("ascii")

    with pytest.raises(BYOKError, match="Malformed"):
        unseal_byok_key(_raw_seal({"k": FAKE_BYOK_KEY, "job_id": "j1", "exp": True}), "j1", priv_pem, now=0)
    with pytest.raises(BYOKError, match="Malformed"):
        unseal_byok_key(_raw_seal([FAKE_BYOK_KEY, "j1", 9999999999]), "j1", priv_pem, now=0)
