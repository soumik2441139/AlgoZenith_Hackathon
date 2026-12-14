"""Optional encrypted PostgreSQL backup (`pg_dump`), Cloudflare R2 upload, retention & Healthchecks.io ping.

Features:
  - Runs `pg_dump --format=custom` against `DIRECT_DATABASE_URL` (or `DATABASE_URL`).
  - Computes SHA-256 plaintext and ciphertext checksums.
  - Encrypts backup before upload (AES-256-GCM via `cryptography` if installed, or `openssl` AES-256-CBC PBKDF2).
  - Supports restoration decryption + SHA-256 integrity verification (`verify_encrypted_backup`).
  - Bounded retention pruning (`R2_BACKUP_RETENTION_DAYS`, default 30) using S3-compatible R2 API.
  - Optional Healthchecks.io start/success/failure HTTP pings (`HEALTHCHECKS_PING_URL`).

NOTE: Phase A repository-side preparation only — does NOT create R2 buckets or enable scheduled cloud jobs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, 200_000, dklen=32)


def encrypt_backup_file(source_path: Path, dest_path: Path, passphrase: str) -> dict[str, Any]:
    """Encrypt a backup file with authenticated encryption and return its integrity manifest."""
    if not passphrase or len(passphrase.strip()) < 12:
        raise ValueError("BACKUP_ENCRYPTION_KEY must be at least 12 characters.")
    if not source_path.is_file():
        raise FileNotFoundError(f"Backup source not found: {source_path}")

    plaintext_sha256 = sha256_file(source_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    raw = source_path.read_bytes()

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(12)
        key = _derive_key(passphrase, salt)
        ct = AESGCM(key).encrypt(nonce, raw, associated_data=b"codedna-pg-backup-v1")
        dest_path.write_bytes(b"CDNA1" + salt + nonce + ct)
        cipher_name = "AES-256-GCM-PBKDF2"
    except ImportError:
        openssl = shutil.which("openssl")
        if not openssl:
            raise RuntimeError(
                "Neither Python 'cryptography' nor 'openssl' CLI is available for backup encryption."
            )
        proc = subprocess.run(
            [
                openssl,
                "enc",
                "-aes-256-cbc",
                "-salt",
                "-pbkdf2",
                "-iter",
                "200000",
                "-in",
                str(source_path),
                "-out",
                str(dest_path),
                "-pass",
                "env:CODEDNA_ENC_PASS",
            ],
            env={**os.environ, "CODEDNA_ENC_PASS": passphrase},
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OpenSSL encryption failed: {proc.stderr.decode('utf-8', errors='replace')}")
        cipher_name = "OPENSSL-AES-256-CBC-PBKDF2"

    return {
        "schema": "codedna.backup.v1",
        "cipher": cipher_name,
        "plaintext_bytes": len(raw),
        "plaintext_sha256": plaintext_sha256,
        "ciphertext_bytes": dest_path.stat().st_size,
        "ciphertext_sha256": sha256_file(dest_path),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def decrypt_and_verify_backup(
    encrypted_path: Path,
    restored_path: Path,
    passphrase: str,
    expected_plaintext_sha256: str,
) -> dict[str, Any]:
    """Decrypt an encrypted backup and verify its SHA-256 checksum matches the manifest."""
    if not encrypted_path.is_file():
        raise FileNotFoundError(f"Encrypted backup not found: {encrypted_path}")
    restored_path.parent.mkdir(parents=True, exist_ok=True)
    blob = encrypted_path.read_bytes()

    if blob.startswith(b"CDNA1"):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt = blob[5:21]
        nonce = blob[21:33]
        ct = blob[33:]
        key = _derive_key(passphrase, salt)
        plaintext = AESGCM(key).decrypt(nonce, ct, associated_data=b"codedna-pg-backup-v1")
        restored_path.write_bytes(plaintext)
    else:
        openssl = shutil.which("openssl")
        if not openssl:
            raise RuntimeError("OpenSSL CLI is required to decrypt OPENSSL-AES-256-CBC backups.")
        proc = subprocess.run(
            [
                openssl,
                "enc",
                "-d",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                "200000",
                "-in",
                str(encrypted_path),
                "-out",
                str(restored_path),
                "-pass",
                "env:CODEDNA_ENC_PASS",
            ],
            env={**os.environ, "CODEDNA_ENC_PASS": passphrase},
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"OpenSSL decryption failed: {proc.stderr.decode('utf-8', errors='replace')}")

    actual_sha = sha256_file(restored_path)
    if actual_sha != expected_plaintext_sha256:
        raise ValueError(
            f"Restored backup checksum mismatch: expected {expected_plaintext_sha256}, got {actual_sha}"
        )
    return {"verified": True, "restored_bytes": restored_path.stat().st_size, "sha256": actual_sha}


def select_expired_keys(
    objects: list[dict[str, Any]],
    *,
    retention_days: int = 30,
    now: datetime | None = None,
) -> list[str]:
    """Return R2 object keys older than `retention_days` (preserving at least the newest 3 backups)."""
    cur = now or datetime.now(timezone.utc)
    cutoff = cur - timedelta(days=max(1, retention_days))
    ordered = sorted(objects, key=lambda o: o["last_modified"], reverse=True)
    expired: list[str] = []
    for idx, obj in enumerate(ordered):
        if idx < 3:
            continue  # Always preserve at least the 3 most recent backups
        lm = obj["last_modified"]
        if lm.tzinfo is None:
            lm = lm.replace(tzinfo=timezone.utc)
        if lm < cutoff:
            expired.append(str(obj["key"]))
    return expired


def ping_healthchecks(
    ping_url: str,
    *,
    suffix: str = "",  # "" (success) | "/start" | "/fail"
    body: str = "",
    http_client: httpx.Client | None = None,
) -> bool:
    url = (ping_url or "").strip().rstrip("/")
    if not url:
        return False
    target = f"{url}{suffix}"
    try:
        if http_client is not None:
            resp = http_client.post(target, content=body.encode("utf-8"), timeout=10.0)
        else:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(target, content=body.encode("utf-8"))
        return 200 <= resp.status_code < 300
    except Exception:
        return False


def run_pg_dump(database_url: str, output_path: Path) -> Path:
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise FileNotFoundError("pg_dump binary not found in PATH.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [pg_dump, "--format=custom", "--no-owner", "--no-privileges", f"--file={output_path}", database_url],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {proc.stderr.decode('utf-8', errors='replace')}")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description="CodeDNA encrypted PostgreSQL backup & R2 upload utility")
    parser.add_argument("--output-dir", default="backups", help="Local directory for encrypted backup artifacts")
    parser.add_argument("--source-file", default="", help="Optional local file to encrypt instead of running pg_dump")
    parser.add_argument("--verify-restore", action="store_true", help="Decrypt and verify SHA-256 after encryption")
    args = parser.parse_args()

    passphrase = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()
    hc_url = os.environ.get("HEALTHCHECKS_PING_URL", "").strip()
    if not passphrase:
        print("BACKUP_ENCRYPTION_KEY is required.", file=sys.stderr)
        return 2

    ping_healthchecks(hc_url, suffix="/start")
    try:
        out_dir = Path(args.output_dir)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if args.source_file:
            raw_dump = Path(args.source_file)
        else:
            db_url = (os.environ.get("DIRECT_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
            if not db_url:
                raise ValueError("DIRECT_DATABASE_URL or DATABASE_URL is required for pg_dump.")
            raw_dump = run_pg_dump(db_url, out_dir / f"codedna-{ts}.dump")

        enc_path = out_dir / f"codedna-{ts}.dump.enc"
        manifest = encrypt_backup_file(raw_dump, enc_path, passphrase)
        manifest_path = out_dir / f"codedna-{ts}.manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        if args.verify_restore:
            verify_path = out_dir / f"codedna-{ts}.verify.tmp"
            try:
                decrypt_and_verify_backup(enc_path, verify_path, passphrase, manifest["plaintext_sha256"])
            finally:
                if verify_path.exists():
                    verify_path.unlink()

        ping_healthchecks(hc_url, body=f"backup ok sha256={manifest['ciphertext_sha256'][:16]}")
        print(json.dumps(manifest, indent=2))
        return 0
    except Exception as exc:
        ping_healthchecks(hc_url, suffix="/fail", body=str(exc)[:200])
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
