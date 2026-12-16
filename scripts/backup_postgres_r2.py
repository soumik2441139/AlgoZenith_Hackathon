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


def select_expired_backup_sets(
    objects: list[dict[str, Any]],
    *,
    retention_days: int = 30,
    now: datetime | None = None,
) -> list[str]:
    """Group `.dump.enc` + `.manifest.json` pairs into complete backup sets and return expired keys (H8).

    Always preserves at least the 3 most recent complete backup sets.
    """
    sets: dict[str, dict[str, Any]] = {}
    for obj in objects:
        key = str(obj["key"])
        if key.endswith(".dump.enc"):
            base = key[: -len(".dump.enc")]
        elif key.endswith(".manifest.json"):
            base = key[: -len(".manifest.json")]
        else:
            continue
        lm = obj["last_modified"]
        if lm.tzinfo is None:
            lm = lm.replace(tzinfo=timezone.utc)
        entry = sets.setdefault(base, {"keys": [], "last_modified": lm})
        entry["keys"].append(key)
        if lm > entry["last_modified"]:
            entry["last_modified"] = lm

    # Orphan objects are not recoverable backups and cannot displace complete
    # pairs from the three-set safety floor. Leave orphan cleanup explicit.
    complete = [entry for entry in sets.values()
                if any(key.endswith('.dump.enc') for key in entry['keys'])
                and any(key.endswith('.manifest.json') for key in entry['keys'])]
    ordered = sorted(complete, key=lambda s: s["last_modified"], reverse=True)
    cur = now or datetime.now(timezone.utc)
    cutoff = cur - timedelta(days=max(1, retention_days))
    expired_keys: list[str] = []
    for idx, entry in enumerate(ordered):
        if idx < 3:
            continue
        if entry["last_modified"] < cutoff:
            expired_keys.extend(entry["keys"])
    return expired_keys


class R2StorageClient:
    """S3-compatible Cloudflare R2 client for encrypted backup upload, verification, and retention (H8)."""

    def __init__(
        self,
        *,
        bucket: str,
        account_id: str = "",
        access_key_id: str = "",
        secret_access_key: str = "",
        s3_client: Any | None = None,
    ) -> None:
        self.bucket = bucket.strip()
        if not self.bucket:
            raise ValueError("R2_BUCKET_NAME is required.")
        if s3_client is not None:
            self._s3 = s3_client
            return
        if not (account_id.strip() and access_key_id.strip() and secret_access_key.strip()):
            raise ValueError("R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY are required.")
        import boto3

        endpoint = f"https://{account_id.strip()}.r2.cloudflarestorage.com"
        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key_id.strip(),
            aws_secret_access_key=secret_access_key.strip(),
            region_name="auto",
        )

    def upload_file(self, local_path: Path, key: str) -> None:
        data = local_path.read_bytes()
        self._s3.put_object(Bucket=self.bucket, Key=key, Body=data)

    def download_file(self, key: str, dest_path: Path) -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        resp = self._s3.get_object(Bucket=self.bucket, Key=key)
        body = resp["Body"]
        raw = body.read() if hasattr(body, "read") else bytes(body)
        dest_path.write_bytes(raw)
        return dest_path

    def list_objects(self, prefix: str = "codedna-pg/") -> list[dict[str, Any]]:
        resp = self._s3.list_objects_v2(Bucket=self.bucket, Prefix=prefix)
        out: list[dict[str, Any]] = []
        for item in resp.get("Contents") or []:
            out.append({"key": item["Key"], "last_modified": item["LastModified"]})
        return out

    def delete_keys(self, keys: list[str]) -> int:
        deleted = 0
        for key in keys:
            self._s3.delete_object(Bucket=self.bucket, Key=key)
            deleted += 1
        return deleted


def upload_and_verify_backup_set(
    r2: R2StorageClient,
    *,
    enc_path: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
    verify_dir: Path,
    prefix: str = "codedna-pg/",
) -> dict[str, Any]:
    """Upload encrypted dump + manifest to R2 and download both back to verify remote integrity (H8)."""
    enc_key = f"{prefix}{enc_path.name}"
    manifest_key = f"{prefix}{manifest_path.name}"
    r2.upload_file(enc_path, enc_key)
    r2.upload_file(manifest_path, manifest_key)

    dl_enc = verify_dir / f"remote-verify-{enc_path.name}"
    dl_manifest = verify_dir / f"remote-verify-{manifest_path.name}"
    r2.download_file(enc_key, dl_enc)
    r2.download_file(manifest_key, dl_manifest)

    remote_cipher_sha = sha256_file(dl_enc)
    if remote_cipher_sha != manifest["ciphertext_sha256"]:
        raise ValueError(
            f"Remote R2 ciphertext SHA-256 mismatch: expected {manifest['ciphertext_sha256']}, got {remote_cipher_sha}"
        )
    remote_manifest = json.loads(dl_manifest.read_text(encoding="utf-8"))
    if remote_manifest.get("plaintext_sha256") != manifest["plaintext_sha256"]:
        raise ValueError("Remote R2 manifest plaintext_sha256 mismatch.")

    return {
        "enc_key": enc_key,
        "manifest_key": manifest_key,
        "remote_verified": True,
        "downloaded_enc_path": dl_enc,
        "downloaded_manifest_path": dl_manifest,
    }


def apply_remote_retention(
    r2: R2StorageClient,
    *,
    prefix: str = "codedna-pg/",
    retention_days: int = 30,
    now: datetime | None = None,
) -> list[str]:
    """Prune expired complete backup sets in R2 while keeping at least the newest 3 sets."""
    objects = r2.list_objects(prefix=prefix)
    expired = select_expired_backup_sets(objects, retention_days=retention_days, now=now)
    if expired:
        r2.delete_keys(expired)
    return expired


def secure_delete_file(path: Path) -> None:
    """Best-effort overwrite with zero bytes before unlinking sensitive plaintext dumps."""
    if not path.exists() or not path.is_file():
        return
    try:
        size = path.stat().st_size
        if size > 0:
            with path.open("r+b") as fh:
                remaining = size
                chunk = b"\x00" * min(65536, size)
                while remaining > 0:
                    to_write = min(len(chunk), remaining)
                    fh.write(chunk[:to_write])
                    remaining -= to_write
                fh.flush()
                os.fsync(fh.fileno())
    except OSError:
        pass
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


CORE_DR_TABLES: tuple[str, ...] = (
    "profiles",
    "user_accounts",
    "user_sessions",
    "problems",
    "submissions",
    "validation_sessions",
    "test_results",
    "mistake_records",
    "mutation_reports",
    "async_jobs",
    "execution_spend_reservations",
    "ai_spend_reservations",
)

# (child_table, child_col, parent_table, parent_col, nullable)
CRITICAL_FK_CHECKS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("user_accounts", "profile_id", "profiles", "profile_id", False),
    ("user_sessions", "profile_id", "profiles", "profile_id", False),
    ("user_sessions", "user_id", "user_accounts", "user_id", True),
    ("submissions", "profile_id", "profiles", "profile_id", False),
    ("validation_sessions", "profile_id", "profiles", "profile_id", False),
    ("test_results", "session_id", "validation_sessions", "session_id", False),
    ("mistake_records", "profile_id", "profiles", "profile_id", False),
    ("mistake_records", "session_id", "validation_sessions", "session_id", False),
    ("mutation_reports", "session_id", "validation_sessions", "session_id", False),
    ("async_jobs", "profile_id", "profiles", "profile_id", False),
)


def _normalize_sa_url(database_url: str) -> str:
    url = database_url.strip()
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    return url


def _inspect_database_state(database_url: str) -> dict[str, Any]:
    from sqlalchemy import create_engine, inspect as sa_inspect, text

    eng = create_engine(_normalize_sa_url(database_url), future=True)
    try:
        inspector = sa_inspect(eng)
        existing_tables = set(inspector.get_table_names())
        alembic_rev: str | None = None
        table_counts: dict[str, int] = {}
        fk_orphans: dict[str, int] = {}

        with eng.connect() as conn:
            if "alembic_version" in existing_tables:
                row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
                alembic_rev = str(row[0]) if row and row[0] is not None else None

            for table in CORE_DR_TABLES:
                if table in existing_tables:
                    count = conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one()
                    table_counts[table] = int(count)

            for child_t, child_c, parent_t, parent_c, nullable in CRITICAL_FK_CHECKS:
                if child_t in existing_tables and parent_t in existing_tables:
                    null_clause = f'c."{child_c}" IS NOT NULL AND ' if nullable else ""
                    sql = (
                        f'SELECT COUNT(*) FROM "{child_t}" c '
                        f'WHERE {null_clause}NOT EXISTS ('
                        f'SELECT 1 FROM "{parent_t}" p WHERE p."{parent_c}" = c."{child_c}")'
                    )
                    orphans = int(conn.execute(text(sql)).scalar_one())
                    fk_orphans[f"{child_t}.{child_c}->{parent_t}.{parent_c}"] = orphans

        return {
            "alembic_revision": alembic_rev,
            "table_counts": table_counts,
            "fk_orphans": fk_orphans,
        }
    finally:
        eng.dispose()


def verify_restored_database(
    restored_url: str,
    *,
    source_url: str = "",
    expected_alembic_revision: str = "",
) -> dict[str, Any]:
    """Verify Alembic revision, core table row counts, and FK referential integrity on a restored DB."""
    restored_state = _inspect_database_state(restored_url)
    source_state: dict[str, Any] | None = None
    mismatches: list[str] = []

    if expected_alembic_revision.strip():
        if restored_state["alembic_revision"] != expected_alembic_revision.strip():
            mismatches.append(
                f"Alembic revision mismatch: expected {expected_alembic_revision.strip()!r}, "
                f"got {restored_state['alembic_revision']!r}"
            )

    if source_url.strip():
        source_state = _inspect_database_state(source_url)
        if source_state["alembic_revision"] != restored_state["alembic_revision"]:
            mismatches.append(
                f"Alembic revision mismatch vs source: source={source_state['alembic_revision']!r}, "
                f"restored={restored_state['alembic_revision']!r}"
            )
        for table, src_count in source_state["table_counts"].items():
            restored_count = restored_state["table_counts"].get(table)
            if restored_count != src_count:
                mismatches.append(f"Row-count mismatch on {table}: source={src_count}, restored={restored_count}")

    for fk_name, orphan_count in restored_state["fk_orphans"].items():
        if orphan_count > 0:
            mismatches.append(f"Foreign-key orphan violation on {fk_name}: {orphan_count} orphan rows")

    if mismatches:
        raise RuntimeError("Post-restore database verification failed: " + "; ".join(mismatches))

    return {
        "verified": True,
        "alembic_revision": restored_state["alembic_revision"],
        "table_counts": restored_state["table_counts"],
        "source_table_counts": source_state["table_counts"] if source_state else None,
        "fk_orphans": restored_state["fk_orphans"],
    }


def run_pg_restore(dump_path: Path, target_database_url: str) -> dict[str, Any]:
    """Restore a custom-format PostgreSQL dump into a disposable target database (H8).

    Uses `pg_restore` to emit SQL and applies via `psql --set ON_ERROR_STOP=1` when `psql`
    is present (filtering PG17's `SET transaction_timeout` for PG16 server compatibility),
    falling back to direct `pg_restore --dbname=...`.
    """
    pg_restore = shutil.which("pg_restore")
    if not pg_restore:
        raise FileNotFoundError("pg_restore binary not found in PATH.")

    psql = shutil.which("psql")
    if psql:
        extract = subprocess.run(
            [pg_restore, "--clean", "--if-exists", "--no-owner", "--no-privileges", "-f", "-", str(dump_path)],
            capture_output=True,
            check=False,
        )
        if extract.returncode != 0:
            raise RuntimeError(f"pg_restore extract failed: {extract.stderr.decode('utf-8', errors='replace')}")
        sql_lines = [
            line
            for line in extract.stdout.decode("utf-8", errors="replace").splitlines()
            if not line.strip().startswith("SET transaction_timeout")
        ]
        apply_proc = subprocess.run(
            [psql, "--set", "ON_ERROR_STOP=1", target_database_url],
            input=("\n".join(sql_lines) + "\n").encode("utf-8"),
            capture_output=True,
            check=False,
        )
        if apply_proc.returncode != 0:
            raise RuntimeError(f"psql restore failed: {apply_proc.stderr.decode('utf-8', errors='replace')}")
        return {"restored": True, "dump_path": str(dump_path)}

    proc = subprocess.run(
        [
            pg_restore,
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            f"--dbname={target_database_url}",
            str(dump_path),
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_restore failed: {proc.stderr.decode('utf-8', errors='replace')}")
    return {"restored": True, "dump_path": str(dump_path)}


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CodeDNA encrypted PostgreSQL backup & R2 upload utility")
    parser.add_argument("--output-dir", default="backups", help="Local directory for encrypted backup artifacts")
    parser.add_argument("--source-file", default="", help="Optional local file to encrypt instead of running pg_dump")
    parser.add_argument("--verify-restore", action="store_true", help="Decrypt and verify SHA-256 after upload/encryption")
    parser.add_argument("--restore-target-url", default="", help="Optional disposable PostgreSQL URL for real pg_restore verification")
    parser.add_argument("--local-only", action="store_true", help="Skip remote R2 upload (explicit local testing only)")
    parser.add_argument("--r2-prefix", default="codedna-pg/", help="Object key prefix inside the R2 bucket")
    parser.add_argument("--retention-days", type=int, default=30, help="Retention window in days for remote backup sets")
    args = parser.parse_args(argv)

    passphrase = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()
    hc_url = os.environ.get("HEALTHCHECKS_PING_URL", "").strip()
    if not passphrase:
        print("BACKUP_ENCRYPTION_KEY is required.", file=sys.stderr)
        return 2

    ping_healthchecks(hc_url, suffix="/start")
    generated_raw_dump: Path | None = None
    source_db_url = ""
    try:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if args.source_file:
            raw_dump = Path(args.source_file)
        else:
            source_db_url = (os.environ.get("DIRECT_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
            if not source_db_url:
                raise ValueError("DIRECT_DATABASE_URL or DATABASE_URL is required for pg_dump.")
            raw_dump = run_pg_dump(source_db_url, out_dir / f"codedna-{ts}.dump")
            generated_raw_dump = raw_dump

        enc_path = out_dir / f"codedna-{ts}.dump.enc"
        try:
            manifest = encrypt_backup_file(raw_dump, enc_path, passphrase)
        finally:
            if generated_raw_dump is not None:
                secure_delete_file(generated_raw_dump)
                generated_raw_dump = None

        manifest_path = out_dir / f"codedna-{ts}.manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        remote_info: dict[str, Any] | None = None
        verify_enc_source = enc_path
        if not args.local_only:
            r2 = R2StorageClient(
                bucket=os.environ.get("R2_BUCKET_NAME", ""),
                account_id=os.environ.get("R2_ACCOUNT_ID", ""),
                access_key_id=os.environ.get("R2_ACCESS_KEY_ID", ""),
                secret_access_key=os.environ.get("R2_SECRET_ACCESS_KEY", ""),
            )
            remote_info = upload_and_verify_backup_set(
                r2,
                enc_path=enc_path,
                manifest_path=manifest_path,
                manifest=manifest,
                verify_dir=out_dir,
                prefix=args.r2_prefix,
            )
            verify_enc_source = remote_info["downloaded_enc_path"]

        restore_verification: dict[str, Any] | None = None
        if args.verify_restore or args.restore_target_url:
            verify_path = out_dir / f"codedna-{ts}.verify.dump"
            try:
                decrypt_and_verify_backup(verify_enc_source, verify_path, passphrase, manifest["plaintext_sha256"])
                if args.restore_target_url:
                    run_pg_restore(verify_path, args.restore_target_url)
                    restore_verification = verify_restored_database(
                        args.restore_target_url,
                        source_url=source_db_url,
                    )
            finally:
                secure_delete_file(verify_path)

        pruned_keys: list[str] = []
        if not args.local_only and remote_info is not None:
            pruned_keys = apply_remote_retention(
                r2,
                prefix=args.r2_prefix,
                retention_days=args.retention_days,
            )
            for p in (remote_info["downloaded_enc_path"], remote_info["downloaded_manifest_path"]):
                if p.exists():
                    p.unlink()

        summary = {
            **manifest,
            "remote_uploaded": not args.local_only,
            "remote_verified": bool(remote_info and remote_info.get("remote_verified")),
            "restore_verification": restore_verification,
            "pruned_keys": pruned_keys,
        }
        # H8: Ping Healthchecks success ONLY AFTER remote upload + verification + restore checks succeed
        ping_healthchecks(hc_url, body=f"backup ok remote={not args.local_only} sha256={manifest['ciphertext_sha256'][:16]}")
        print(json.dumps(summary, indent=2))
        return 0
    except Exception as exc:
        ping_healthchecks(hc_url, suffix="/fail", body=str(exc)[:200])
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if generated_raw_dump is not None:
            secure_delete_file(generated_raw_dump)


if __name__ == "__main__":
    raise SystemExit(main())
