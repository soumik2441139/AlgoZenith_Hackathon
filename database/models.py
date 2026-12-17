"""SQLAlchemy relational models for CodeDNA local-first SQLite database."""

from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Profile(Base):
    __tablename__ = "profiles"

    profile_id = Column(String(64), primary_key=True)
    display_name = Column(String(120), nullable=False)
    preferences = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    submissions = relationship("SubmissionRecord", back_populates="profile")
    mistakes = relationship("MistakeEntity", back_populates="profile")


class UserAccount(Base):
    __tablename__ = "user_accounts"

    user_id = Column(String(64), primary_key=True)
    email = Column(String(255), nullable=False, unique=True, index=True)
    display_name = Column(String(120), nullable=False)
    password_hash = Column(String(255), nullable=False)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, unique=True)
    is_active = Column(Boolean, nullable=False, default=True)
    email_verified = Column(Boolean, nullable=False, default=False)
    email_verified_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_user_sessions_profile_expires", "profile_id", "expires_at"),
    )

    session_id = Column(String(64), primary_key=True)
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    user_id = Column(String(64), ForeignKey("user_accounts.user_id"), nullable=True, index=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    is_anonymous = Column(Boolean, nullable=False, default=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class Problem(Base):
    __tablename__ = "problems"

    problem_id = Column(String(80), primary_key=True)
    title = Column(String(200), nullable=False)
    difficulty = Column(String(32), nullable=False, default="Medium")
    category = Column(String(64), nullable=False, default="unclassified_failure")
    statement = Column(Text, nullable=False)
    input_format = Column(Text, nullable=False)
    output_format = Column(Text, nullable=False)
    constraints = Column(JSON, nullable=False, default=list)
    formal_schema = Column(JSON, nullable=False, default=dict)
    sample_cases = Column(JSON, nullable=False, default=list)
    default_strategies = Column(JSON, nullable=False, default=list)
    hints = Column(JSON, nullable=False, default=list)
    reference_solution = Column(Text, nullable=False)
    flawed_candidate = Column(Text, nullable=False, default="")
    known_counterexamples = Column(JSON, nullable=False, default=list)
    extra_mutants = Column(JSON, nullable=False, default=list)
    supported_languages = Column(JSON, nullable=False, default=lambda: ["cpp17"])
    is_curated = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    submissions = relationship("SubmissionRecord", back_populates="problem")


class SubmissionRecord(Base):
    __tablename__ = "submissions"

    submission_id = Column(String(64), primary_key=True)
    problem_id = Column(String(80), ForeignKey("problems.problem_id"), nullable=False, index=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    parent_submission_id = Column(String(64), ForeignKey("submissions.submission_id"), nullable=True)
    revision_number = Column(Integer, nullable=False, default=1)
    language = Column(String(32), nullable=False, default="cpp17")
    source_code = Column(Text, nullable=False)
    label = Column(String(120), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    problem = relationship("Problem", back_populates="submissions")
    profile = relationship("Profile", back_populates="submissions")
    sessions = relationship("ValidationSession", back_populates="submission")


class ValidationSession(Base):
    __tablename__ = "validation_sessions"
    __table_args__ = (
        Index("ix_session_profile_started", "profile_id", "started_at"),
    )

    session_id = Column(String(64), primary_key=True)
    submission_id = Column(String(64), ForeignKey("submissions.submission_id"), nullable=True, index=True)
    problem_id = Column(String(80), ForeignKey("problems.problem_id"), nullable=False, index=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    mode = Column(String(32), nullable=False, default="programmer")  # programmer | problem_setter
    workflow_status = Column(String(32), nullable=False, default="created", index=True)
    verdict = Column(String(40), nullable=True, index=True)
    config = Column(JSON, nullable=False, default=dict)
    stages = Column(JSON, nullable=False, default=list)
    service_status = Column(JSON, nullable=False, default=dict)
    summary_metrics = Column(JSON, nullable=False, default=dict)
    explanation = Column(JSON, nullable=True)
    error = Column(JSON, nullable=True)
    is_simulated = Column(Boolean, nullable=False, default=False)
    data_source = Column(String(32), nullable=False, default="mock")
    started_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    submission = relationship("SubmissionRecord", back_populates="sessions")
    test_results = relationship("TestResultRecord", back_populates="session", cascade="all, delete-orphan")
    ai_analyses = relationship("AIAnalysisRecord", back_populates="session", cascade="all, delete-orphan")
    mutation_report = relationship("MutationReportRecord", back_populates="session", uselist=False, cascade="all, delete-orphan")


class TestResultRecord(Base):
    __tablename__ = "test_results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), ForeignKey("validation_sessions.session_id"), nullable=False, index=True)
    test_id = Column(String(64), nullable=False)
    strategy_id = Column(String(80), nullable=False)
    input_data = Column(Text, nullable=False)
    expected_output = Column(Text, nullable=True)
    actual_output = Column(Text, nullable=True)
    verdict = Column(String(40), nullable=False)
    execution_status = Column(String(40), nullable=False)
    runtime_ms = Column(Float, nullable=True)
    memory_kb = Column(Integer, nullable=True)
    diagnostics = Column(Text, nullable=True)
    counterexample = Column(JSON, nullable=True)


    session = relationship("ValidationSession", back_populates="test_results")


class AIAnalysisRecord(Base):
    __tablename__ = "ai_analyses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), ForeignKey("validation_sessions.session_id"), nullable=False, index=True)
    analysis_type = Column(String(40), nullable=False)  # assumption_analysis | explanation
    provider = Column(String(64), nullable=True)
    model = Column(String(80), nullable=True)
    verification_status = Column(String(40), nullable=False)
    is_simulated = Column(Boolean, nullable=False, default=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    session = relationship("ValidationSession", back_populates="ai_analyses")


class MistakeEntity(Base):
    __tablename__ = "mistake_records"
    __table_args__ = (
        UniqueConstraint("profile_id", "fingerprint", name="uq_profile_fingerprint"),
        Index("ix_mistake_profile_category", "profile_id", "category"),
        Index("ix_mistake_profile_last_obs", "profile_id", "last_observed_at"),
    )

    mistake_id = Column(String(64), primary_key=True)
    fingerprint = Column(String(128), nullable=False)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False)
    category = Column(String(64), nullable=False)
    problem_id = Column(String(80), ForeignKey("problems.problem_id"), nullable=False)
    submission_id = Column(String(64), ForeignKey("submissions.submission_id"), nullable=False)
    session_id = Column(String(64), ForeignKey("validation_sessions.session_id"), nullable=False)
    last_session_id = Column(String(64), nullable=False)
    affected_problems = Column(JSON, nullable=False, default=list)
    counterexample_input = Column(Text, nullable=True)
    verified_behavior = Column(Text, nullable=True)
    inferred_explanation = Column(Text, nullable=True)
    hints = Column(JSON, nullable=False, default=list)
    classification_status = Column(String(32), nullable=False, default="inferred")
    correction_status = Column(String(32), nullable=False, default="unresolved")
    recurrence_count = Column(Integer, nullable=False, default=1)
    is_simulated = Column(Boolean, nullable=False, default=False)
    first_observed_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_observed_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    profile = relationship("Profile", back_populates="mistakes")


class MutationReportRecord(Base):
    __tablename__ = "mutation_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(64), ForeignKey("validation_sessions.session_id"), nullable=False, unique=True)
    total_mutants = Column(Integer, nullable=False, default=0)
    executable_mutants = Column(Integer, nullable=False, default=0)
    compilation_invalid_mutants = Column(Integer, nullable=False, default=0)
    detected_mutants = Column(Integer, nullable=False, default=0)
    surviving_mutants = Column(Integer, nullable=False, default=0)
    inconclusive_mutants = Column(Integer, nullable=False, default=0)
    complete = Column(Boolean, nullable=False, default=True)
    mutation_detection_rate_available = Column(Boolean, nullable=False, default=True)
    mutation_detection_rate = Column(Float, nullable=True)
    tests_generated = Column(Integer, nullable=False, default=0)
    tests_executed = Column(Integer, nullable=False, default=0)
    mutants = Column(JSON, nullable=False, default=list)
    matrix = Column(JSON, nullable=False, default=list)
    diagnostics = Column(Text, nullable=True)
    is_simulated = Column(Boolean, nullable=False, default=False)
    data_source = Column(String(32), nullable=False, default="mock")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    session = relationship("ValidationSession", back_populates="mutation_report")


class UsageQuotaRecord(Base):
    """Persistent daily usage counters for atomic quota enforcement across restarts."""

    __tablename__ = "usage_quotas"

    day_utc = Column(String(16), primary_key=True)
    bucket = Column(String(64), primary_key=True)
    scope_key = Column(String(128), primary_key=True)
    count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class AsyncValidationJob(Base):
    """Durable database-backed asynchronous validation job queue (FCFS, leased, idempotent)."""

    __tablename__ = "async_jobs"

    job_id = Column(String(64), primary_key=True)
    idempotency_key = Column(String(128), nullable=True, index=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    problem_id = Column(String(64), ForeignKey("problems.problem_id"), nullable=False, index=True)
    mode = Column(String(32), nullable=False, default="programmer")  # programmer | problem_setter
    status = Column(String(32), nullable=False, default="queued", index=True)
    payload = Column(JSON, nullable=False, default=dict)
    session_id = Column(String(64), nullable=True)
    worker_id = Column(String(128), nullable=True, index=True)
    lease_token = Column(String(64), nullable=True, index=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=2)
    deadline_seconds = Column(Integer, nullable=False, default=150)
    reserved_seconds = Column(Integer, nullable=False, default=0)
    result_summary = Column(JSON, nullable=True)
    error = Column(JSON, nullable=True)
    finalization_status = Column(String(32), nullable=False, default="pending", index=True)
    finalization_attempts = Column(Integer, nullable=False, default=0)
    finalization_error = Column(Text, nullable=True)
    raw_engine_report = Column(JSON, nullable=True)
    raw_target_status = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class WorkerRuntimeLedger(Base):
    """Durable daily/monthly worker VM runtime accounting & lifecycle state (single-row per worker pool)."""

    __tablename__ = "worker_runtime_ledger"

    pool_id = Column(String(64), primary_key=True, default="default")
    day_utc = Column(String(16), nullable=False)
    month_utc = Column(String(16), nullable=False)
    daily_runtime_seconds = Column(Integer, nullable=False, default=0)
    monthly_runtime_seconds = Column(Integer, nullable=False, default=0)
    reserved_runtime_seconds = Column(Integer, nullable=False, default=0)
    vm_state = Column(String(32), nullable=False, default="deallocated")
    active_boot_id = Column(String(64), nullable=True)
    last_started_at = Column(DateTime(timezone=True), nullable=True)
    last_billed_at = Column(DateTime(timezone=True), nullable=True)
    last_activity_at = Column(DateTime(timezone=True), nullable=True)
    emergency_stop = Column(Boolean, nullable=False, default=False)
    last_error = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class JobDispatchOutbox(Base):
    """Transactional outbox for crash-safe external event dispatch (e.g. Upstash QStash).

    Written in the same DB transaction as AsyncValidationJob so publication failures
    after DB commit are durably recovered without losing jobs or continuous polling.
    """

    __tablename__ = "job_dispatch_outbox"

    outbox_id = Column(String(64), primary_key=True)
    job_id = Column(String(64), ForeignKey("async_jobs.job_id"), nullable=False, index=True)
    provider = Column(String(32), nullable=False, default="qstash")
    destination_url = Column(Text, nullable=False)
    payload = Column(JSON, nullable=False, default=dict)  # opaque job_id only, never user source code
    status = Column(String(32), nullable=False, default="pending", index=True)  # pending | publishing | published | failed
    attempts = Column(Integer, nullable=False, default=0)
    lease_token = Column(String(64), nullable=True, index=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class AISpendLedger(Base):
    """PostgreSQL-backed transactional AI spending & per-actor quota ledger.

    Replaces mutable JSON file / object-storage ledgers for multi-replica or scale-to-zero
    deployments with ACID row-locked reservations, separate retry/repair reservations,
    conservative unknown-billing settlement, and fail-closed storage behavior.
    """

    __tablename__ = "ai_spend_ledger"

    scope_key = Column(String(128), primary_key=True)  # 'global' or 'actor:<profile_id>'
    window_key = Column(String(32), primary_key=True)  # 'day:YYYY-MM-DD' or 'month:YYYY-MM'
    request_count = Column(Integer, nullable=False, default=0)
    reserved_usd = Column(Float, nullable=False, default=0.0)
    spent_usd = Column(Float, nullable=False, default=0.0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class AISpendReservationRecord(Base):
    """Unique per-attempt AI spending reservation record for idempotent settlement."""

    __tablename__ = "ai_spend_reservations"

    reservation_id = Column(String(64), primary_key=True)
    actor_id = Column(String(128), nullable=False, index=True)
    day_window = Column(String(32), nullable=False)
    month_window = Column(String(32), nullable=False)
    attempt_kind = Column(String(32), nullable=False, default="primary")
    reserved_usd = Column(Float, nullable=False)
    actual_usd = Column(Float, nullable=True)
    status = Column(String(32), nullable=False, default="reserved", index=True)  # reserved | settled
    billing_outcome = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    settled_at = Column(DateTime(timezone=True), nullable=True)


class ExecutionSpendLedger(Base):
    """Shared transactional execution-provider spending ledger (replaces process-local JSON)."""

    __tablename__ = "execution_spend_ledger"

    provider = Column(String(32), primary_key=True)
    day_utc = Column(String(16), nullable=False)
    month_utc = Column(String(16), nullable=False)
    daily_usd = Column(Float, nullable=False, default=0.0)
    monthly_usd = Column(Float, nullable=False, default=0.0)
    daily_invocations = Column(Integer, nullable=False, default=0)
    monthly_invocations = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class ExecutionSpendReservation(Base):
    """Per-invocation execution spending reservation for atomic multi-process settlement."""

    __tablename__ = "execution_spend_reservations"

    reservation_id = Column(String(64), primary_key=True)
    provider = Column(String(32), nullable=False, index=True)
    day_utc = Column(String(16), nullable=False)
    month_utc = Column(String(16), nullable=False)
    reserved_usd = Column(Float, nullable=False)
    settled_usd = Column(Float, nullable=True)
    status = Column(String(32), nullable=False, default="reserved", index=True)  # reserved | settled | released
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class SandboxCleanupFailure(Base):
    """Durable record of failed sandbox terminations for auditing and cleanup retry."""

    __tablename__ = "sandbox_cleanup_failures"

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider = Column(String(32), nullable=False, default="modal")
    sandbox_id = Column(String(128), nullable=False, index=True)
    error_message = Column(Text, nullable=False)
    attempts = Column(Integer, nullable=False, default=1)
    resolved = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class EmailVerificationToken(Base):
    """Single-use, time-limited, SHA-256-hashed account email verification tokens."""

    __tablename__ = "email_verification_tokens"

    token_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("user_accounts.user_id"), nullable=False, index=True)
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    invalidated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class EmailDeliveryOutbox(Base):
    """Durable transactional email outbox (independent of C++ sandbox execution workers).

    Sensitive authentication emails (OTPs, verification links, password resets) encrypt
    their rendered payloads with AES-256-GCM before persistence (`encrypted_payload`) and
    store empty placeholders in `html_body`/`text_body`. Sensitive payloads are purged
    once Resend accepts the message or the associated challenge expires/is invalidated.
    """

    __tablename__ = "email_delivery_outbox"
    __table_args__ = (
        Index("ix_email_outbox_status_retry", "status", "next_retry_at"),
        Index("ix_email_outbox_claim", "status", "claim_expires_at"),
    )

    delivery_id = Column(String(64), primary_key=True)
    idempotency_key = Column(String(128), nullable=False, unique=True)
    user_id = Column(String(64), ForeignKey("user_accounts.user_id"), nullable=True, index=True)
    recipient_email = Column(String(255), nullable=False)
    template_name = Column(String(64), nullable=False)
    subject = Column(String(255), nullable=False)
    html_body = Column(Text, nullable=False, default="")
    text_body = Column(Text, nullable=False, default="")
    is_sensitive = Column(Boolean, nullable=False, default=False)
    encrypted_payload = Column(Text, nullable=True)
    encryption_key_version = Column(String(16), nullable=True)
    payload_purged_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    claimed_by = Column(String(128), nullable=True)
    claim_expires_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), nullable=False, default="pending")  # pending|sent|delivered|bounced|complained|failed|expired
    provider = Column(String(32), nullable=False, default="resend")
    provider_message_id = Column(String(128), nullable=True, index=True)
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    delivered_at = Column(DateTime(timezone=True), nullable=True)


class EmailOTPChallenge(Base):
    """Purpose-bound, single-use, HMAC-SHA256-protected 6-digit email OTP challenges."""

    __tablename__ = "email_otp_challenges"
    __table_args__ = (
        Index("ix_email_otp_user_purpose_created", "user_id", "purpose", "created_at"),
        Index("ix_email_otp_expires_at", "expires_at"),
        Index("ix_email_otp_delivery_id", "delivery_id"),
        Index(
            "uq_email_otp_active_user_purpose",
            "user_id",
            "purpose",
            unique=True,
            postgresql_where=text("used_at IS NULL AND invalidated_at IS NULL"),
            sqlite_where=text("used_at IS NULL AND invalidated_at IS NULL"),
        ),
    )

    challenge_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("user_accounts.user_id"), nullable=False, index=True)
    purpose = Column(String(32), nullable=False, index=True)  # signup_verification | password_reset
    otp_hash = Column(String(128), nullable=False)
    key_version = Column(String(16), nullable=False, default="v1")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    used_at = Column(DateTime(timezone=True), nullable=True)
    invalidated_at = Column(DateTime(timezone=True), nullable=True)
    invalidation_reason = Column(String(64), nullable=True)
    delivery_id = Column(String(64), ForeignKey("email_delivery_outbox.delivery_id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class PasswordResetAuthorization(Base):
    """Short-lived, single-use authorization issued only after verified password_reset OTP."""

    __tablename__ = "password_reset_authorizations"

    reset_token_id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("user_accounts.user_id"), nullable=False, index=True)
    challenge_id = Column(String(64), ForeignKey("email_otp_challenges.challenge_id"), nullable=False, unique=True)
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)


class ExternalProblemImport(Base):
    """Tracks external platform attribution and idempotent re-import state for Problems.

    Never stores external credentials; enforces per-actor uniqueness on
    (profile_id, platform, external_problem_id) so duplicate imports update safely.
    """

    __tablename__ = "external_problem_imports"
    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "platform",
            "external_problem_id",
            name="uq_ext_import_profile_platform_id",
        ),
        Index("ix_ext_import_profile_updated", "profile_id", "updated_at"),
    )

    import_id = Column(String(64), primary_key=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    problem_id = Column(String(80), ForeignKey("problems.problem_id"), nullable=False, index=True)
    platform = Column(String(40), nullable=False, index=True)  # codeforces|leetcode|codechef|atcoder|competitive_companion
    external_problem_id = Column(String(160), nullable=False)
    original_url = Column(String(512), nullable=True)
    source_attribution = Column(String(255), nullable=False)
    contest_metadata = Column(JSON, nullable=False, default=dict)
    tags = Column(JSON, nullable=False, default=list)
    difficulty = Column(String(64), nullable=True)
    import_fingerprint = Column(String(64), nullable=False, index=True)
    user_modified = Column(Boolean, nullable=False, default=False)
    imported_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class ExternalIntegrationConnection(Base):
    """Actor-scoped external OAuth/App connection metadata (e.g., GitHub).

    Access tokens are stored server-side only (encrypted at rest when key configured)
    and must never be exposed in API responses or problem records.
    """

    __tablename__ = "external_integration_connections"
    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "provider",
            name="uq_ext_conn_profile_provider",
        ),
    )

    connection_id = Column(String(64), primary_key=True)
    profile_id = Column(String(64), ForeignKey("profiles.profile_id"), nullable=False, index=True)
    provider = Column(String(40), nullable=False, index=True)  # github
    status = Column(String(32), nullable=False, default="disconnected")  # connected|disconnected|revoked|expired
    external_account_id = Column(String(128), nullable=True)
    external_username = Column(String(128), nullable=True)
    scopes = Column(JSON, nullable=False, default=list)
    encrypted_access_token = Column(Text, nullable=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
