"""Audited AES-256-GCM encryption for sensitive transactional email outbox payloads.

Security invariants:
  - Uses `cryptography.hazmat.primitives.ciphers.aead.AESGCM` (no custom crypto).
  - Dedicated 32-byte key (`EMAIL_OUTBOX_ENCRYPTION_KEY`), strictly separate from
    `EMAIL_OTP_HMAC_SECRET`.
  - Unique 96-bit CSPRNG nonce (`os.urandom(12)`) per encryption.
  - Binds delivery metadata via AAD (`delivery_id|idempotency_key|template_name|recipient_email`)
    so encrypted payloads cannot be transplanted across outbox rows or recipients.
  - Versioned envelope format (`v1:<b64url_nonce>:<b64url_ciphertext_with_tag>`) to support
    future key rotation.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.app.config.settings import Settings, settings as default_settings

MIN_SECRET_BYTES = 32
NONCE_BYTES = 12


class OutboxCryptoConfigError(RuntimeError):
    """Raised when required OTP or outbox cryptographic secrets are missing or weak."""


class OutboxDecryptionError(RuntimeError):
    """Raised when an encrypted outbox payload fails integrity or AAD verification."""


def parse_secret_bytes(raw_value: str, *, name: str, min_bytes: int = MIN_SECRET_BYTES) -> bytes:
    """Decode a hex, base64url/base64, or raw UTF-8 secret and enforce minimum entropy length."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        raise OutboxCryptoConfigError(f"{name} is not configured.")

    # 1. Exact hex-encoded 32+ byte secret (e.g. 64 hex chars -> 32 bytes)
    if len(cleaned) >= min_bytes * 2 and len(cleaned) % 2 == 0:
        try:
            decoded_hex = bytes.fromhex(cleaned)
            if len(decoded_hex) >= min_bytes:
                return decoded_hex
        except ValueError:
            pass

    # 2. Base64 / Base64URL encoded secret
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            padded = cleaned + "=" * ((4 - len(cleaned) % 4) % 4)
            decoded_b64 = decoder(padded.encode("ascii"))
            if len(decoded_b64) >= min_bytes:
                return decoded_b64
        except (ValueError, binascii.Error, UnicodeEncodeError):
            pass

    # 3. Raw UTF-8 secret string (must be at least min_bytes long)
    raw_bytes = cleaned.encode("utf-8")
    if len(raw_bytes) < min_bytes:
        raise OutboxCryptoConfigError(
            f"{name} must provide at least {min_bytes} bytes of entropy (got {len(raw_bytes)} bytes)."
        )
    return raw_bytes


def derive_aes256_key(raw_key: str) -> bytes:
    """Resolve a 32-byte AES-256 key from `EMAIL_OUTBOX_ENCRYPTION_KEY`."""
    secret_bytes = parse_secret_bytes(raw_key, name="EMAIL_OUTBOX_ENCRYPTION_KEY", min_bytes=MIN_SECRET_BYTES)
    if len(secret_bytes) == 32:
        return secret_bytes
    return hashlib.sha256(secret_bytes).digest()


def build_outbox_aad(
    *,
    delivery_id: str,
    idempotency_key: str,
    template_name: str,
    recipient_email: str,
) -> bytes:
    return f"{delivery_id}|{idempotency_key}|{template_name}|{recipient_email.strip().lower()}".encode("utf-8")


def encrypt_outbox_payload(
    *,
    html_body: str,
    text_body: str,
    aad: bytes,
    key: bytes,
    key_version: str = "v1",
) -> str:
    """Encrypt rendered HTML & plain-text email bodies using AES-256-GCM."""
    if len(key) != 32:
        raise OutboxCryptoConfigError("AES-256-GCM requires a 32-byte key.")
    plaintext = json.dumps({"html_body": html_body, "text_body": text_body}, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    b64_nonce = base64.urlsafe_b64encode(nonce).decode("ascii")
    b64_ct = base64.urlsafe_b64encode(ciphertext).decode("ascii")
    return f"{key_version}:{b64_nonce}:{b64_ct}"


def decrypt_outbox_payload(*, envelope: str, aad: bytes, key: bytes) -> tuple[str, str]:
    """Decrypt and authenticate an AES-256-GCM outbox payload envelope."""
    if not envelope or envelope.count(":") != 2:
        raise OutboxDecryptionError("Malformed encrypted outbox payload envelope.")
    if len(key) != 32:
        raise OutboxCryptoConfigError("AES-256-GCM requires a 32-byte key.")
    _version, b64_nonce, b64_ct = envelope.split(":", 2)
    try:
        nonce = base64.urlsafe_b64decode(b64_nonce.encode("ascii"))
        ciphertext = base64.urlsafe_b64decode(b64_ct.encode("ascii"))
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
        parsed = json.loads(plaintext.decode("utf-8"))
        return str(parsed["html_body"]), str(parsed["text_body"])
    except (InvalidTag, ValueError, KeyError, binascii.Error) as exc:
        raise OutboxDecryptionError("Failed to authenticate or decrypt outbox email payload.") from exc


def get_otp_hmac_secret(cfg: Settings | None = None) -> bytes:
    """Return validated `EMAIL_OTP_HMAC_SECRET` bytes (fail-closed when missing or weak)."""
    c = cfg or default_settings
    return parse_secret_bytes(c.email_otp_hmac_secret, name="EMAIL_OTP_HMAC_SECRET", min_bytes=MIN_SECRET_BYTES)


def get_outbox_encryption_key(cfg: Settings | None = None) -> bytes:
    """Return validated 32-byte AES-256 key from `EMAIL_OUTBOX_ENCRYPTION_KEY` (fail-closed)."""
    c = cfg or default_settings
    return derive_aes256_key(c.email_outbox_encryption_key)


def validate_otp_production_secrets(cfg: Settings | None = None) -> None:
    """Fail closed if OTP verification is enabled without distinct, high-entropy secrets."""
    c = cfg or default_settings
    hmac_key = get_otp_hmac_secret(c)
    enc_key = parse_secret_bytes(
        c.email_outbox_encryption_key,
        name="EMAIL_OUTBOX_ENCRYPTION_KEY",
        min_bytes=MIN_SECRET_BYTES,
    )
    if hmac_key == enc_key:
        raise OutboxCryptoConfigError(
            "EMAIL_OTP_HMAC_SECRET and EMAIL_OUTBOX_ENCRYPTION_KEY must be distinct secrets."
        )
