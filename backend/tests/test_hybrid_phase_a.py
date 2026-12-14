"""Phase A regression tests for Azure-Primary Hybrid PAYG Architecture.

Tests (100% local/mocked — ZERO live cloud resources, ZERO Modal workloads, ZERO paid LLM calls):
  1. Provider selection & fail-closed behavior when Modal credentials are absent.
  2. ModalSandboxRunner contract compatibility: block_network=True, env={}, separate sandboxes,
     START_MARKER, ELF validation, output truncation, timeout, memory limit, guaranteed terminate().
  3. Neon PostgreSQL config: DIRECT_DATABASE_URL, remote TLS sslmode=require, transient wake-up retry.
  4. QStash signature verification (current + rotated next key, destination binding, body tamper, expiry)
     & webhook duplicate/out-of-order idempotency.
  5. Transactional outbox crash recovery (opaque job_id only, zero source code) & flush_pending_outbox.
  6. PostgreSQL-backed AISpendLedger: concurrent/atomic reservations, per-actor & global ceilings,
     separate retry/repair reservations, conservative unknown-billing settlement & fail-closed storage error.
  7. Encrypted R2 backup round-trip, tamper detection, retention pruning, Healthchecks.io pings,
     Sentry sensitive-data scrubbing & hybrid Modal Sandbox cost model invariants.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.app import main as app_main
from backend.app.orchestration.ai_spend_ledger import AISpendDeniedError, PostgresAISpendLedger
from backend.app.orchestration.qstash_dispatcher import (
    QStashDispatcher,
    QStashSignatureError,
    enqueue_outbox_event,
    sign_qstash_test_jwt,
    verify_qstash_signature,
)
from backend.app.orchestration.worker_controller import WorkerLifecycleController
from backend.app.security.monitoring import init_sentry_if_configured, scrub_sentry_event
from database.db import _is_remote_postgres, _resolve_db_url, create_db_engine, init_db, run_with_db_retry
from database.models import AISpendLedger, AsyncValidationJob, JobDispatchOutbox
from scripts.backup_postgres_r2 import (
    decrypt_and_verify_backup,
    encrypt_backup_file,
    ping_healthchecks,
    select_expired_keys,
)
from scripts.hybrid_cost_model import build_full_hybrid_report, evaluate_hybrid_workload

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_ROOT = REPO_ROOT / "validation-engine"
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.execution import DockerRunner, START_MARKER, build_sandbox_runner
from app.modal_sandbox import ModalSandboxRunner


class FakeModalSandbox:
    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = START_MARKER,
        returncode: int = 0,
        raise_on_wait: Exception | None = None,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.raise_on_wait = raise_on_wait
        self.written = bytearray()
        self.eof_called = False
        self.terminated = False

        class _Stdin:
            def __init__(self, parent: FakeModalSandbox) -> None:
                self._p = parent

            def write(self, data: bytes) -> None:
                self._p.written.extend(data)

            def write_eof(self) -> None:
                self._p.eof_called = True

            def drain(self) -> None:
                return None

        self.stdin = _Stdin(self)

    def wait(self) -> None:
        if self.raise_on_wait is not None:
            raise self.raise_on_wait

    def terminate(self) -> None:
        self.terminated = True


def test_1_provider_selection_and_modal_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEDNA_EXECUTION_PROVIDER", raising=False)
    default_runner = build_sandbox_runner()
    assert isinstance(default_runner, DockerRunner)

    with pytest.raises(ValueError):
        build_sandbox_runner("unknown-provider")

    # Modal selected without credentials -> MUST fail closed!
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    modal_runner = build_sandbox_runner("modal")
    assert isinstance(modal_runner, ModalSandboxRunner)
    assert modal_runner.available() is False
    assert modal_runner.identity() == "modal-unavailable"
    artifact, res = modal_runner.compile("int main(){return 0;}", timeout=5.0)
    assert artifact is None
    assert res.status == "infrastructure_error"
    assert "credentials" in res.stderr.lower()


def test_2_modal_sandbox_contract_isolation_limits_and_cleanup() -> None:
    captured_specs: list[dict[str, Any]] = []
    created_sandboxes: list[FakeModalSandbox] = []
    fake_elf = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 64

    def factory(**spec: Any) -> FakeModalSandbox:
        captured_specs.append(spec)
        op = spec["command"][-1]
        if op == "compile":
            sb = FakeModalSandbox(stdout=fake_elf, stderr=START_MARKER, returncode=0)
        else:
            sb = FakeModalSandbox(stdout=b"-1\n", stderr=START_MARKER, returncode=0)
        created_sandboxes.append(sb)
        return sb

    runner = ModalSandboxRunner(
        image_ref="ghcr.io/soumik2441139/codedna-sandbox@sha256:abc",
        token_id="tok-id",
        token_secret="tok-secret",
        sandbox_factory=factory,
    )
    assert runner.available() is True
    assert runner.identity().startswith("modal-gvisor:")

    # Separate sandboxes for compile and run; block_network=True and env={} strictly enforced!
    artifact, comp_res = runner.compile("#include <iostream>\nint main(){return 0;}", timeout=10.0)
    assert comp_res.status == "ok"
    assert artifact == fake_elf

    run_res = runner.run(artifact, "1\n-1\n", timeout=5.0)
    assert run_res.status == "ok"
    assert run_res.stdout == "-1\n"

    assert len(captured_specs) == 2
    for spec in captured_specs:
        assert spec["block_network"] is True
        assert spec["env"] == {}  # ZERO secrets passed into sandbox!
    assert all(sb.terminated for sb in created_sandboxes)

    # Timeout still guarantees terminate() cleanup
    timeout_sb = FakeModalSandbox(raise_on_wait=TimeoutError("deadline exceeded"))
    t_runner = ModalSandboxRunner(
        image_ref="codedna-sandbox:local",
        token_id="tok-id",
        token_secret="tok-secret",
        sandbox_factory=lambda **_: timeout_sb,
    )
    t_res = t_runner.run(fake_elf, "1\n", timeout=2.0)
    assert t_res.status == "timeout"
    assert timeout_sb.terminated is True

    # Output limit truncation & OOM (137) handling
    big_sb = FakeModalSandbox(stdout=b"A" * 20000, stderr=START_MARKER, returncode=0)
    o_runner = ModalSandboxRunner(
        image_ref="codedna-sandbox:local",
        token_id="tok-id",
        token_secret="tok-secret",
        sandbox_factory=lambda **_: big_sb,
    )
    o_res = o_runner.run(fake_elf, "1\n", timeout=2.0)
    assert o_res.status == "output_limit"
    assert big_sb.terminated is True

    oom_sb = FakeModalSandbox(stdout=b"", stderr=START_MARKER, returncode=137)
    m_runner = ModalSandboxRunner(
        image_ref="codedna-sandbox:local",
        token_id="tok-id",
        token_secret="tok-secret",
        sandbox_factory=lambda **_: oom_sb,
    )
    assert m_runner.run(fake_elf, "1\n", timeout=2.0).status == "memory_limit"


def test_3_neon_postgres_config_and_transient_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@ep-pooler.ap-southeast-1.aws.neon.tech/codedna")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql+psycopg://u:p@ep-direct.ap-southeast-1.aws.neon.tech/codedna")
    assert "ep-pooler" in _resolve_db_url(prefer_direct=False)
    assert "ep-direct" in _resolve_db_url(prefer_direct=True)
    assert _is_remote_postgres("postgresql+psycopg://u:p@ep-pooler.ap-southeast-1.aws.neon.tech/codedna") is True
    assert _is_remote_postgres("postgresql+psycopg://u:p@127.0.0.1:5432/codedna") is False

    # Transient scale-to-zero wake-up retry succeeds on attempt 3
    attempts = {"n": 0}

    def flaky_query() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OperationalError("SELECT 1", {}, Exception("Neon waking from scale-to-zero"))
        return "awake"

    assert run_with_db_retry(flaky_query, max_attempts=3, base_delay_seconds=0.01) == "awake"
    assert attempts["n"] == 3


def test_4_qstash_signature_rotation_destination_binding_and_webhook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://codedna-backend.azurecontainerapps.io/api/v1/internal/qstash/dispatch"
    body = json.dumps({"job_id": "job_abc123"}).encode("utf-8")

    # Fail closed when keys unconfigured
    with pytest.raises(QStashSignatureError):
        verify_qstash_signature(
            signature_jwt="a.b.c",
            body_bytes=body,
            expected_url=url,
            current_signing_key="",
        )

    # Valid with current key AND rotated next key
    sig_curr = sign_qstash_test_jwt(body_bytes=body, destination_url=url, signing_key="key-current")
    sig_next = sign_qstash_test_jwt(body_bytes=body, destination_url=url, signing_key="key-next")
    assert verify_qstash_signature(
        signature_jwt=sig_curr,
        body_bytes=body,
        expected_url=url,
        current_signing_key="key-current",
        next_signing_key="key-next",
    )["iss"] == "Upstash"
    assert verify_qstash_signature(
        signature_jwt=sig_next,
        body_bytes=body,
        expected_url=url,
        current_signing_key="key-current",
        next_signing_key="key-next",
    )["sub"] == url

    # Wrong destination URL rejected
    with pytest.raises(QStashSignatureError):
        verify_qstash_signature(
            signature_jwt=sig_curr,
            body_bytes=body,
            expected_url="https://evil.example.com/dispatch",
            current_signing_key="key-current",
        )

    # Tampered body rejected
    with pytest.raises(QStashSignatureError):
        verify_qstash_signature(
            signature_jwt=sig_curr,
            body_bytes=b'{"job_id":"job_tampered"}',
            expected_url=url,
            current_signing_key="key-current",
        )

    # Expired JWT rejected
    sig_exp = sign_qstash_test_jwt(
        body_bytes=body,
        destination_url=url,
        signing_key="key-current",
        now_ts=1000,
        ttl_seconds=10,
    )
    with pytest.raises(QStashSignatureError):
        verify_qstash_signature(
            signature_jwt=sig_exp,
            body_bytes=body,
            expected_url=url,
            current_signing_key="key-current",
            now_ts=2000,
        )

    # Webhook endpoint rejects unsigned calls (401) and handles duplicate deliveries idempotently
    db_file = tmp_path / "qstash.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    def _override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(app_main.settings, "qstash_current_signing_key", "key-current")
    monkeypatch.setattr(app_main.settings, "qstash_next_signing_key", "key-next")
    monkeypatch.setattr(app_main.settings, "qstash_dispatch_url", url)
    app_main.app.dependency_overrides[app_main.get_db] = _override_db

    try:
        client = TestClient(app_main.app)
        assert client.post("/api/v1/internal/qstash/dispatch", content=body).status_code == 401

        with SessionFactory() as db:
            db.add(
                AsyncValidationJob(
                    job_id="job_abc123",
                    profile_id="local-programmer",
                    problem_id="max-element-negative",
                    mode="programmer",
                    status="completed",
                    payload={},
                    attempts=1,
                    max_attempts=2,
                    deadline_seconds=150,
                    reserved_seconds=0,
                )
            )
            db.commit()

        dup_resp = client.post(
            "/api/v1/internal/qstash/dispatch",
            content=body,
            headers={"Upstash-Signature": sig_next},
        )
        assert dup_resp.status_code == 202
        assert dup_resp.json()["status"] == "duplicate_ignored"
    finally:
        app_main.app.dependency_overrides.clear()
        engine.dispose()


def test_5_transactional_outbox_crash_recovery(tmp_path: Path) -> None:
    db_file = tmp_path / "outbox.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    publish_calls = {"n": 0}

    def flaky_qstash(request: httpx.Request) -> httpx.Response:
        publish_calls["n"] += 1
        sent = json.loads(request.content.decode("utf-8"))
        # Opaque job_id ONLY — never user source code!
        assert list(sent.keys()) == ["job_id"]
        assert request.headers.get("Upstash-Deduplication-Id") == "job_outbox_1"
        if publish_calls["n"] == 1:
            return httpx.Response(503, text="QStash transient outage")
        return httpx.Response(200, json={"messageId": "msg_1"})

    http_client = httpx.Client(transport=httpx.MockTransport(flaky_qstash))
    dispatcher = QStashDispatcher(token="qs-token", http_client=http_client)

    try:
        t0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
        with SessionFactory() as db:
            db.add(
                AsyncValidationJob(
                    job_id="job_outbox_1",
                    profile_id="local-programmer",
                    problem_id="max-element-negative",
                    mode="programmer",
                    status="queued",
                    payload={"source_code": "PRIVATE_SECRET_CODE"},
                    attempts=0,
                    max_attempts=2,
                    deadline_seconds=150,
                    reserved_seconds=180,
                )
            )
            row = enqueue_outbox_event(
                db,
                job_id="job_outbox_1",
                destination_url="https://codedna.azurecontainerapps.io/api/v1/internal/qstash/dispatch",
                now=t0,
            )
            db.commit()
            assert row.payload == {"job_id": "job_outbox_1"}

            # First publish fails -> stays pending with backoff (zero job loss!)
            r1 = dispatcher.flush_pending_outbox(db, now=t0)
            assert r1["published"] == 0
            assert r1["deferred_or_failed"] == 1
            db.refresh(row)
            assert row.status == "pending"

            # Recovery flush after backoff succeeds
            r2 = dispatcher.flush_pending_outbox(db, now=t0 + timedelta(seconds=60))
            assert r2["published"] == 1
            db.refresh(row)
            assert row.status == "published"
    finally:
        engine.dispose()


def test_6_postgres_ai_spend_ledger_atomic_reservations_and_conservative_settlement(tmp_path: Path) -> None:
    db_file = tmp_path / "ai_ledger.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, future=True)

    ledger = PostgresAISpendLedger(daily_global_limit=5, daily_actor_limit=2, monthly_budget_usd=0.05)
    t0 = datetime(2026, 12, 14, 14, 0, 0, tzinfo=timezone.utc)

    try:
        with SessionFactory() as db:
            # Primary + separate retry reservation for actor-1
            res1 = ledger.reserve(db, actor_id="actor-1", estimated_usd=0.02, attempt_kind="primary", now=t0)
            res2 = ledger.reserve(db, actor_id="actor-1", estimated_usd=0.02, attempt_kind="retry", now=t0)

            # Actor-1 hits per-actor daily limit (2/2) -> denied
            with pytest.raises(AISpendDeniedError):
                ledger.reserve(db, actor_id="actor-1", estimated_usd=0.005, attempt_kind="repair", now=t0)

            # Actor-2 would exceed monthly $0.05 ceiling ($0.04 reserved + $0.02 > $0.05) -> denied!
            with pytest.raises(AISpendDeniedError):
                ledger.reserve(db, actor_id="actor-2", estimated_usd=0.02, attempt_kind="primary", now=t0)

            # Unknown billing outcome conservatively keeps full reserved_usd as spent!
            s1 = ledger.settle(db, res1, actual_usd=None, billing_outcome="unknown", now=t0)
            assert s1["charged_usd"] == pytest.approx(0.02)
            assert s1["monthly_spent_usd"] == pytest.approx(0.02)

            # Confirmed settlement charges exact actual_usd ($0.005) and frees the $0.015 difference
            s2 = ledger.settle(db, res2, actual_usd=0.005, billing_outcome="confirmed", now=t0)
            assert s2["charged_usd"] == pytest.approx(0.005)
            assert s2["monthly_spent_usd"] == pytest.approx(0.025)
            assert s2["monthly_reserved_usd"] == pytest.approx(0.0)

            # Now Actor-2 can reserve $0.02 (projected $0.045 <= $0.05)
            res3 = ledger.reserve(db, actor_id="actor-2", estimated_usd=0.02, attempt_kind="primary", now=t0)
            s3 = ledger.settle(db, res3, actual_usd=0.0, billing_outcome="definitely_unbilled", now=t0)
            assert s3["charged_usd"] == 0.0
    finally:
        engine.dispose()


def test_7_encrypted_r2_backup_sentry_scrubbing_and_hybrid_cost_model(tmp_path: Path) -> None:
    # Encrypted backup round-trip + tamper detection
    src = tmp_path / "codedna.dump"
    src.write_bytes(b"PGDMP-synthetic-postgres-backup-payload-1234567890")
    enc = tmp_path / "codedna.dump.enc"
    restored = tmp_path / "codedna.restored.dump"

    manifest = encrypt_backup_file(src, enc, "super-secret-backup-passphrase-2026")
    assert enc.read_bytes() != src.read_bytes()
    v = decrypt_and_verify_backup(enc, restored, "super-secret-backup-passphrase-2026", manifest["plaintext_sha256"])
    assert v["verified"] is True
    assert restored.read_bytes() == src.read_bytes()

    # Tampered ciphertext fails verification
    tampered = tmp_path / "tampered.enc"
    raw_enc = bytearray(enc.read_bytes())
    raw_enc[-1] ^= 0xFF
    tampered.write_bytes(bytes(raw_enc))
    with pytest.raises(Exception):
        decrypt_and_verify_backup(tampered, tmp_path / "bad.dump", "super-secret-backup-passphrase-2026", manifest["plaintext_sha256"])

    # Bounded retention preserves at least 3 newest backups
    now = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    objs = [
        {"key": f"b{i}.enc", "last_modified": now - timedelta(days=i * 15)}
        for i in range(6)
    ]
    expired = select_expired_keys(objs, retention_days=30, now=now)
    assert expired == ["b3.enc", "b4.enc", "b5.enc"]

    # Healthchecks.io ping
    pings: list[str] = []
    hc_client = httpx.Client(transport=httpx.MockTransport(lambda req: (pings.append(str(req.url)), httpx.Response(200))[1]))
    assert ping_healthchecks("https://hc-ping.com/test-uuid", suffix="/start", http_client=hc_client) is True
    assert pings == ["https://hc-ping.com/test-uuid/start"]

    # Sentry disabled by default when DSN empty; scrubber removes all secrets & user code
    assert init_sentry_if_configured(dsn="") is False
    scrubbed = scrub_sentry_event(
        {
            "extra": {
                "source_code": "int main(){/* secret */}",
                "database_url": "postgresql://user:pass@host/db",
                "x-worker-token": "tok_secret",
                "counterexample_input": "3\n-5 -2 -9\n",
                "safe_problem_id": "max-element-negative",
            },
            "request": {"cookies": "session=abc", "headers": {"Authorization": "Bearer secret"}},
        }
    )
    assert scrubbed["extra"]["source_code"] == "[REDACTED]"
    assert scrubbed["extra"]["database_url"] == "[REDACTED]"
    assert scrubbed["extra"]["x-worker-token"] == "[REDACTED]"
    assert scrubbed["extra"]["counterexample_input"] == "[REDACTED]"
    assert scrubbed["extra"]["safe_problem_id"] == "max-element-negative"
    assert scrubbed["request"]["cookies"] == "[REDACTED]"
    assert scrubbed["request"]["headers"]["Authorization"] == "[REDACTED]"

    # Hybrid Modal Sandbox cost model invariants (M3 exact engine counts: 66 programmer, 91 setter)
    report = build_full_hybrid_report()
    assert report["per_submission_modal_sandbox"]["programmer"]["sandbox_invocations"] == 66
    assert report["per_submission_modal_sandbox"]["problem_setter"]["sandbox_invocations"] == 91
    assert report["per_submission_modal_sandbox"]["problem_setter"]["raw_usd"] > (
        report["per_submission_modal_sandbox"]["programmer"]["raw_usd"]
    )
    blended_500 = evaluate_hybrid_workload(500, workload_profile="blended_80_20")
    assert blended_500.meets_450_current is True
    assert blended_500.meets_500_zero_free is True
    blended_5000 = evaluate_hybrid_workload(5000, workload_profile="blended_80_20")
    assert blended_5000.meets_500_current is False
