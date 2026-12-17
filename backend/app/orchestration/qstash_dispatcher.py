"""Optional Upstash QStash transactional outbox dispatcher & JWT signature verifier.

Preserves PostgreSQL as the single source of truth for job state:
  - Writes `JobDispatchOutbox` in the same DB transaction as `AsyncValidationJob`
    with an opaque `{"job_id": ...}` payload (never sends user source code to QStash).
  - Verifies QStash HS256 `Upstash-Signature` JWTs with signing-key rotation
    (`QSTASH_CURRENT_SIGNING_KEY` and `QSTASH_NEXT_SIGNING_KEY`), destination binding (`sub`),
    issuer (`iss == "Upstash"`), timestamps (`nbf`/`exp`), and SHA-256 body digest.
  - Recovers cleanly via `flush_pending_outbox()` when DB commit succeeds but QStash publish fails.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database.models import AsyncValidationJob, JobDispatchOutbox

QSTASH_PUBLISH_BASE = "https://qstash.upstash.io/v2/publish"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    pad = "=" * ((4 - len(encoded) % 4) % 4)
    return base64.urlsafe_b64decode(encoded + pad)


class QStashSignatureError(RuntimeError):
    """Raised when a QStash webhook signature is missing, invalid, expired, or misbound."""


def sign_qstash_test_jwt(
    *,
    body_bytes: bytes,
    destination_url: str,
    signing_key: str,
    now_ts: int | None = None,
    ttl_seconds: int = 300,
) -> str:
    """Create a valid Upstash-compatible HS256 JWT (used in automated regression tests)."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    header = {"alg": "HS256", "typ": "JWT"}
    body_hash = _b64url_encode(hashlib.sha256(body_bytes).digest())
    claims = {
        "iss": "Upstash",
        "sub": destination_url,
        "nbf": ts - 5,
        "exp": ts + ttl_seconds,
        "iat": ts,
        "jti": uuid.uuid4().hex,
        "body": body_hash,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    c_b64 = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{c_b64}".encode("ascii")
    sig = hmac.new(signing_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{c_b64}.{_b64url_encode(sig)}"


def verify_qstash_signature(
    *,
    signature_jwt: str,
    body_bytes: bytes,
    expected_url: str,
    current_signing_key: str,
    next_signing_key: str = "",
    now_ts: int | None = None,
    clock_skew_seconds: int = 30,
) -> dict[str, Any]:
    """Verify QStash `Upstash-Signature` JWT supporting signing-key rotation & destination binding."""
    keys = [k.strip() for k in (current_signing_key, next_signing_key) if k and k.strip()]
    if not keys:
        raise QStashSignatureError("QStash signing keys are not configured (fail-closed).")
    token = (signature_jwt or "").strip()
    parts = token.split(".")
    if len(parts) != 3:
        raise QStashSignatureError("Malformed Upstash-Signature JWT.")

    h_b64, c_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        claims = json.loads(_b64url_decode(c_b64).decode("utf-8"))
        supplied_sig = _b64url_decode(s_b64)
    except Exception as exc:
        raise QStashSignatureError(f"Failed to decode Upstash-Signature JWT: {exc}") from exc

    if header.get("alg") != "HS256":
        raise QStashSignatureError(f"Unsupported JWT alg: {header.get('alg')}")

    signing_input = f"{h_b64}.{c_b64}".encode("ascii")
    verified = False
    for key in keys:
        expected_sig = hmac.new(key.encode("utf-8"), signing_input, hashlib.sha256).digest()
        if hmac.compare_digest(supplied_sig, expected_sig):
            verified = True
            break
    if not verified:
        raise QStashSignatureError("Invalid QStash HMAC signature (neither current nor next key matched).")

    if claims.get("iss") != "Upstash":
        raise QStashSignatureError(f"Unexpected JWT issuer: {claims.get('iss')!r}")
    if not (expected_url or "").strip():
        raise QStashSignatureError("Expected destination URL is not configured (fail-closed).")
    if claims.get("sub") != expected_url:
        raise QStashSignatureError(
            f"Destination URL binding mismatch: expected {expected_url!r}, got {claims.get('sub')!r}"
        )

    ts = int(time.time()) if now_ts is None else int(now_ts)
    exp = claims.get("exp")
    nbf = claims.get("nbf")
    if exp is None or ts > int(exp) + clock_skew_seconds:
        raise QStashSignatureError("QStash signature JWT has expired.")
    if nbf is not None and ts + clock_skew_seconds < int(nbf):
        raise QStashSignatureError("QStash signature JWT is not yet valid (nbf).")

    expected_body_hash = _b64url_encode(hashlib.sha256(body_bytes).digest())
    actual_body_hash = str(claims.get("body") or "")
    # Accept both padded and unpadded base64url SHA-256 digests
    if not hmac.compare_digest(actual_body_hash.rstrip("="), expected_body_hash):
        raise QStashSignatureError("QStash request body SHA-256 digest mismatch.")

    return claims


def enqueue_outbox_event(
    db: Session,
    *,
    job_id: str,
    destination_url: str,
    provider: str = "qstash",
    now: datetime | None = None,
) -> JobDispatchOutbox:
    """Add an opaque outbox record inside the caller's DB transaction (never includes user code)."""
    cur = now or _utcnow()
    row = JobDispatchOutbox(
        outbox_id=f"out_{uuid.uuid4().hex[:12]}",
        job_id=job_id,
        provider=provider,
        destination_url=destination_url,
        payload={"job_id": job_id},
        status="pending",
        attempts=0,
        next_attempt_at=cur,
        created_at=cur,
        updated_at=cur,
    )
    db.add(row)
    db.flush()
    return row


class QStashDispatcher:
    """Publishes opaque job dispatch notifications from `job_dispatch_outbox` to Upstash QStash."""

    def __init__(
        self,
        *,
        token: str,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 10.0,
        max_attempts: int = 5,
        publish_lease_seconds: int = 30,
    ) -> None:
        self.token = (token or "").strip()
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self.publish_lease_seconds = max(5, int(publish_lease_seconds))

    def _mark_terminal_dispatch_failure(
        self,
        db: Session,
        row: JobDispatchOutbox,
        *,
        controller: Any | None = None,
        now: datetime,
    ) -> None:
        """Transition an un-dispatched job to failed when outbox retries are exhausted."""
        job = db.get(AsyncValidationJob, row.job_id)
        if job is not None and job.status in {"queued", "starting_worker"}:
            job.status = "failed"
            job.error = {
                "code": "DISPATCH_FAILED",
                "message": f"Event dispatch failed after {row.attempts} attempts: {row.last_error or 'unknown error'}",
                "retryable": True,
            }
            job.completed_at = now
            job.updated_at = now
            if controller is not None and job.reserved_seconds > 0:
                controller.release_reserved_capacity(db, reserved_seconds=job.reserved_seconds, now=now)
                job.reserved_seconds = 0

    def publish_row(
        self,
        db: Session,
        row: JobDispatchOutbox,
        *,
        controller: Any | None = None,
        now: datetime | None = None,
    ) -> bool:
        cur = now or _utcnow()
        claim_token = uuid.uuid4().hex
        lease_until = cur + timedelta(seconds=self.publish_lease_seconds)

        # Atomic fenced claim: claims pending rows OR stale publishing rows whose lease expired.
        claimed = (
            db.query(JobDispatchOutbox)
            .filter(
                JobDispatchOutbox.outbox_id == row.outbox_id,
                or_(
                    JobDispatchOutbox.status == "pending",
                    (
                        (JobDispatchOutbox.status == "publishing")
                        & or_(
                            JobDispatchOutbox.lease_expires_at.is_(None),
                            JobDispatchOutbox.lease_expires_at <= cur,
                        )
                    ),
                ),
            )
            .update(
                {
                    JobDispatchOutbox.status: "publishing",
                    JobDispatchOutbox.lease_token: claim_token,
                    JobDispatchOutbox.lease_expires_at: lease_until,
                    JobDispatchOutbox.updated_at: cur,
                },
                synchronize_session=False,
            )
        )
        if claimed != 1:
            db.rollback()
            return False
        db.commit()
        db.refresh(row)

        if not self.token:
            next_attempts = row.attempts + 1
            terminal = next_attempts >= self.max_attempts
            updated = (
                db.query(JobDispatchOutbox)
                .filter(
                    JobDispatchOutbox.outbox_id == row.outbox_id,
                    JobDispatchOutbox.status == "publishing",
                    JobDispatchOutbox.lease_token == claim_token,
                )
                .update(
                    {
                        JobDispatchOutbox.attempts: next_attempts,
                        JobDispatchOutbox.last_error: "QSTASH_TOKEN is not configured (fail-closed).",
                        JobDispatchOutbox.next_attempt_at: cur + timedelta(seconds=30 * next_attempts),
                        JobDispatchOutbox.status: "failed" if terminal else "pending",
                        JobDispatchOutbox.lease_token: None,
                        JobDispatchOutbox.lease_expires_at: None,
                        JobDispatchOutbox.updated_at: cur,
                    },
                    synchronize_session=False,
                )
            )
            if updated == 1 and terminal:
                db.refresh(row)
                self._mark_terminal_dispatch_failure(db, row, controller=controller, now=cur)
            db.commit()
            return False

        url = f"{QSTASH_PUBLISH_BASE}/{row.destination_url}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Upstash-Deduplication-Id": row.job_id,
            "Upstash-Retries": "3",
        }
        try:
            if self._http_client is not None:
                resp = self._http_client.post(url, headers=headers, json=row.payload, timeout=self.timeout_seconds)
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.post(url, headers=headers, json=row.payload)
            resp.raise_for_status()
            # Fenced completion: only transition if our publish claim_token is still active
            updated = (
                db.query(JobDispatchOutbox)
                .filter(
                    JobDispatchOutbox.outbox_id == row.outbox_id,
                    JobDispatchOutbox.status == "publishing",
                    JobDispatchOutbox.lease_token == claim_token,
                )
                .update(
                    {
                        JobDispatchOutbox.status: "published",
                        JobDispatchOutbox.attempts: row.attempts + 1,
                        JobDispatchOutbox.published_at: cur,
                        JobDispatchOutbox.last_error: None,
                        JobDispatchOutbox.lease_token: None,
                        JobDispatchOutbox.lease_expires_at: None,
                        JobDispatchOutbox.updated_at: cur,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            return updated == 1
        except Exception as exc:
            next_attempts = row.attempts + 1
            terminal = next_attempts >= self.max_attempts
            updated = (
                db.query(JobDispatchOutbox)
                .filter(
                    JobDispatchOutbox.outbox_id == row.outbox_id,
                    JobDispatchOutbox.status == "publishing",
                    JobDispatchOutbox.lease_token == claim_token,
                )
                .update(
                    {
                        JobDispatchOutbox.attempts: next_attempts,
                        JobDispatchOutbox.last_error: str(exc)[:500],
                        JobDispatchOutbox.next_attempt_at: cur + timedelta(seconds=min(300, 15 * (2 ** (next_attempts - 1)))),
                        JobDispatchOutbox.status: "failed" if terminal else "pending",
                        JobDispatchOutbox.lease_token: None,
                        JobDispatchOutbox.lease_expires_at: None,
                        JobDispatchOutbox.updated_at: cur,
                    },
                    synchronize_session=False,
                )
            )
            if updated == 1 and terminal:
                db.refresh(row)
                self._mark_terminal_dispatch_failure(db, row, controller=controller, now=cur)
            db.commit()
            return False

    def reclaim_stale_publishing(
        self,
        db: Session,
        *,
        now: datetime | None = None,
    ) -> int:
        """Reclaim outbox rows stranded in `publishing` after a process crash."""
        cur = now or _utcnow()
        reclaimed = (
            db.query(JobDispatchOutbox)
            .filter(
                JobDispatchOutbox.status == "publishing",
                or_(
                    JobDispatchOutbox.lease_expires_at.is_(None),
                    JobDispatchOutbox.lease_expires_at <= cur,
                ),
            )
            .update(
                {
                    JobDispatchOutbox.status: "pending",
                    JobDispatchOutbox.lease_token: None,
                    JobDispatchOutbox.lease_expires_at: None,
                    JobDispatchOutbox.next_attempt_at: cur,
                    JobDispatchOutbox.last_error: "Recovered stale publishing lease after crash",
                    JobDispatchOutbox.updated_at: cur,
                },
                synchronize_session=False,
            )
        )
        if reclaimed:
            db.commit()
        return int(reclaimed or 0)

    def flush_pending_outbox(
        self,
        db: Session,
        *,
        controller: Any | None = None,
        limit: int = 20,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Recover stale publishing leases AND pending outbox rows whose publication failed."""
        cur = now or _utcnow()
        reclaimed = self.reclaim_stale_publishing(db, now=cur)
        rows = (
            db.query(JobDispatchOutbox)
            .filter(
                JobDispatchOutbox.status == "pending",
                JobDispatchOutbox.next_attempt_at <= cur,
            )
            .order_by(JobDispatchOutbox.created_at.asc())
            .limit(limit)
            .all()
        )
        published = 0
        failed = 0
        for row in rows:
            if self.publish_row(db, row, controller=controller, now=cur):
                published += 1
            else:
                failed += 1
        return {
            "reclaimed_stale_publishing": reclaimed,
            "scanned": len(rows),
            "published": published,
            "deferred_or_failed": failed,
        }
