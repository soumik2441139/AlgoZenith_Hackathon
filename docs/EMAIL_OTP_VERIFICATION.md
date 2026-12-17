# CodeDNA — Production-Grade Email OTP Verification & Password Recovery

## 1. Architecture Overview

CodeDNA supports **6-digit transactional Email OTP verification** (P0) and **purpose-bound Email OTP password recovery** (P1) on top of the existing FastAPI + Neon PostgreSQL + Resend + Azure Container Apps stack with **₹0 additional fixed infrastructure cost**.

### Core Design Invariants
- **CSPRNG Generation:** 6-digit numeric OTPs via `secrets.randbelow(1_000_000)` formatted `f"{n:06d}"` (preserves leading zeros like `004291`).
- **HMAC-SHA256 Storage:** Raw OTPs are **never** persisted, returned in API responses, logged, or sent to Sentry. Only `HMAC-SHA256(EMAIL_OTP_HMAC_SECRET, "{key_version}:{challenge_id}:{user_id}:{purpose}:{otp}")` is stored, verified in constant time via `hmac.compare_digest()`.
- **AES-256-GCM Encrypted Outbox:** Sensitive email bodies (OTP signup, OTP password reset, and verification links when `EMAIL_OUTBOX_ENCRYPTION_KEY` is configured) are encrypted in `email_delivery_outbox.encrypted_payload` with a unique 12-byte random nonce and AAD bound to `delivery_id|idempotency_key|template_name|recipient_email`. Plaintext `html_body`/`text_body` remain empty (`""`). Payloads are decrypted strictly in memory immediately before the Resend HTTP call and **purged (`encrypted_payload = NULL`, `payload_purged_at = NOW()`)** upon Resend HTTP 2xx, expiration, or challenge invalidation.
- **Multi-Replica Concurrency Safety:**
  - PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) serializes per-user issuance, resends, attempt counting, and single-use consumption.
  - Partial unique index `uq_email_otp_active_user_purpose` guarantees at most one active challenge per `(user_id, purpose)` in PostgreSQL.
  - Conditional single-use `UPDATE ... WHERE used_at IS NULL AND invalidated_at IS NULL` enforces single-winner consumption on both PostgreSQL and SQLite.
  - Outbox reconciler claims rows with `FOR UPDATE SKIP LOCKED` and a 45-second worker lease (`claimed_by`, `claim_expires_at`) so concurrent reconcilers never double-send.
- **Backward Compatibility:** Pre-existing verified users (`email_verified = TRUE`) and legacy verification-link mode (`EMAIL_VERIFICATION_METHOD=link`) remain 100% functional; completing verification via either method cross-invalidates active challenges/tokens from the other.

---

## 2. End-to-End Sequence Diagrams

### 2.1 Signup OTP Verification Flow (P0)

```mermaid
sequenceDiagram
    autonumber
    actor User as Developer Browser
    participant FE as React Frontend (app.codedna.in)
    participant API as FastAPI Backend (Private ACA)
    participant DB as Neon PostgreSQL
    participant Resend as Resend API (mail.codedna.in)

    User->>FE: Submit Register (name, email, password)
    FE->>API: POST /api/v1/auth/register
    API->>DB: Lock/create UserAccount (email_verified=false)
    API->>API: CSPRNG 6-digit OTP + HMAC-SHA256 + AES-256-GCM outbox
    API->>DB: Commit EmailOTPChallenge + encrypted EmailDeliveryOutbox
    API->>Resend: POST /emails (Idempotency-Key, decrypted in memory)
    Resend-->>API: 200 OK (provider_message_id)
    API->>DB: Mark outbox sent & PURGE encrypted_payload
    API-->>FE: 201 {verification_method: "email_otp", challenge_id, email_masked, expires_in, resend_available_in}
    FE->>User: Redirect to /verify-email (no auth cookie yet)

    User->>FE: Enter 6-digit OTP & click Verify Email
    FE->>API: POST /api/v1/auth/verify-otp {challenge_id, otp}
    API->>DB: SELECT ... FOR UPDATE EmailOTPChallenge
    API->>API: Check expiry, attempts, cumulative cap, hmac.compare_digest()
    API->>DB: Atomic UPDATE used_at=NOW(), UserAccount.email_verified=true
    API->>DB: Create UserSession (HttpOnly, Secure, SameSite=Lax)
    API-->>FE: 200 {verified: true, authenticated: true} + Set-Cookie: codedna_session
    FE->>User: Redirect to authenticated workspace
```

### 2.2 Encrypted Outbox & Reconciler Retry Flow

```mermaid
flowchart LR
    A["Issue OTP Challenge"] --> B["Encrypt HTML/Text (AES-256-GCM + AAD)"]
    B --> C["Commit Challenge + Outbox in 1 TX"]
    C --> D["Immediate Resend Dispatch (outside DB lock)"]
    D -->|HTTP 2xx| E["status=sent + Purge encrypted_payload"]
    D -->|HTTP 5xx / Timeout| F["status=pending + exponential backoff"]
    F --> G["Reconciler: FOR UPDATE SKIP LOCKED + 45s lease"]
    G -->|Expired| H["status=expired + Purge encrypted_payload"]
    G -->|Active & Due| I["Decrypt in Memory -> Resend"]
    I -->|HTTP 2xx| E
    I -->|Max Attempts| J["status=failed + Purge encrypted_payload"]
```

---

## 3. Database Schema (Alembic Migration `0010_email_otp_encrypted_outbox`)

Additive migration revising `0009_external_integrations`:

1. **`email_delivery_outbox` (extended):**
   - `is_sensitive` (`BOOLEAN NOT NULL DEFAULT FALSE`)
   - `encrypted_payload` (`TEXT NULL`) — format `"{key_version}:{b64_nonce}:{b64_ciphertext_and_tag}"`
   - `encryption_key_version` (`VARCHAR(16) NULL`)
   - `payload_purged_at` (`TIMESTAMP WITH TIME ZONE NULL`)
   - `expires_at` (`TIMESTAMP WITH TIME ZONE NULL`)
   - `claimed_by` (`VARCHAR(64) NULL`), `claim_expires_at` (`TIMESTAMP WITH TIME ZONE NULL`)
   - Index `ix_email_outbox_claim (status, next_retry_at, claim_expires_at)`
2. **`email_otp_challenges` (new):**
   - `challenge_id` (PK), `user_id` (FK -> `user_accounts`), `purpose` (`signup_verification` | `password_reset`), `otp_hash` (`VARCHAR(128)`), `hmac_key_version`, `attempts`, `max_attempts`, `expires_at`, `used_at`, `invalidated_at`, `invalidation_reason`, `delivery_id`, `created_at`, `updated_at`.
   - PostgreSQL partial unique index: `uq_email_otp_active_user_purpose ON (user_id, purpose) WHERE used_at IS NULL AND invalidated_at IS NULL`.
3. **`password_reset_authorizations` (new, P1):**
   - `reset_token_id` (PK), `user_id` (FK), `challenge_id` (FK), `token_hash` (SHA-256 unique), `expires_at`, `used_at`, `created_at`.

---

## 4. API Contracts

All mutating endpoints enforce `verify_csrf_origin(request)` and IP/endpoint rate limiting.

| Endpoint | Method | Purpose | Key Responses |
|---|---|---|---|
| `/api/v1/auth/register` | `POST` | Creates unverified account & issues signup OTP when `EMAIL_VERIFICATION_REQUIRED=true` and `EMAIL_VERIFICATION_METHOD=otp` | `201` with `challenge_id`, `email_masked`, `expires_in`, `resend_available_in` (no auth cookie) |
| `/api/v1/auth/verify-otp` | `POST` | Verifies `{challenge_id, otp}`, marks `email_verified=true`, issues `codedna_session` cookie | `200`, `400` (`OTP_INVALID_CODE`), `410` (`OTP_EXPIRED`/`OTP_ALREADY_USED`/`OTP_INVALIDATED`), `429` (`OTP_MAX_ATTEMPTS`/`OTP_CUMULATIVE_LIMIT`) |
| `/api/v1/auth/resend-otp` | `POST` | Invalidates previous active challenge, purges its pending outbox, issues fresh OTP | `200` with new `challenge_id`, or `429` with `Retry-After` header |
| `/api/v1/auth/forgot-password` | `POST` | Non-enumerating password-reset OTP request (`{email}`) | Always `200` with identical message and opaque `challenge_id` |
| `/api/v1/auth/verify-reset-otp` | `POST` | Verifies `{challenge_id, otp}` for `password_reset` purpose only | `200` with short-lived single-use `reset_token` |
| `/api/v1/auth/reset-password` | `POST` | Consumes `{reset_token, new_password}`, updates bcrypt hash, revokes **all** active `UserSession` rows | `200` (`status: password_reset`) |
| `/api/v1/internal/worker/reconcile` | `POST` | Existing internal reconciler now also flushes pending `email_delivery_outbox` rows | `200` with `email_outbox` summary counts |

---

## 5. Configuration & Required Secrets

| Variable | Default | Description |
|---|---|---|
| `EMAIL_VERIFICATION_REQUIRED` | `false` | Master gate for mandatory email verification |
| `EMAIL_VERIFICATION_METHOD` | `otp` | `otp` (6-digit code) or `link` (legacy URL token) |
| `EMAIL_OTP_HMAC_SECRET` | `""` (required when OTP enabled) | >= 32-byte random hex/base64/UTF-8 secret for HMAC-SHA256 |
| `EMAIL_OTP_HMAC_KEY_VERSION` | `v1` | Key version label for zero-downtime secret rotation |
| `EMAIL_OUTBOX_ENCRYPTION_KEY` | `""` (required when OTP enabled) | >= 32-byte random secret (**must differ** from `EMAIL_OTP_HMAC_SECRET`) |
| `EMAIL_OUTBOX_ENCRYPTION_KEY_VERSION` | `v1` | Envelope encryption key version |
| `EMAIL_OTP_TTL_SECONDS` | `300` | 5-minute OTP expiry |
| `EMAIL_OTP_MAX_ATTEMPTS` | `5` | Max failed attempts per challenge |
| `EMAIL_OTP_CUMULATIVE_MAX_ATTEMPTS_WINDOW` | `12` | Max cumulative failed attempts across resends in window |
| `EMAIL_OTP_RESEND_COOLDOWN_SECONDS` | `60` | Minimum cooldown between resends |
| `EMAIL_OTP_RESEND_LIMIT` | `3` | Max resends per rolling window |
| `EMAIL_OTP_RESEND_WINDOW_SECONDS` | `900` | 15-minute rolling resend window |
| `EMAIL_OTP_DAILY_USER_LIMIT` | `10` | Max OTP emails per user per UTC day |
| `EMAIL_GLOBAL_DAILY_LIMIT` | `90` | Global daily outbox cap (protects Resend Free Tier 100/day) |
| `PASSWORD_RESET_TOKEN_TTL_SECONDS` | `600` | 10-minute single-use password-reset authorization TTL |

> **Fail-Closed Policy:** If `EMAIL_VERIFICATION_REQUIRED=true` and `EMAIL_VERIFICATION_METHOD=otp` without valid, distinct >= 32-byte `EMAIL_OTP_HMAC_SECRET` and `EMAIL_OUTBOX_ENCRYPTION_KEY`, OTP issuance fails closed with HTTP 503 (`EMAIL_OTP_NOT_CONFIGURED`).

---

## 6. Safe Rollout & Instant Rollback

### Rollout Sequence (After Owner Merge Authorization)
1. Generate two distinct 32-byte secrets (`python -c "import secrets; print(secrets.token_hex(32))"` twice) and store them in Azure Container Apps secrets (`email-otp-hmac-secret`, `email-outbox-encryption-key`).
2. Rehearse & apply Alembic migration `0010_email_otp_encrypted_outbox` against Neon PostgreSQL (`alembic upgrade head`).
3. Deploy the immutable GHCR backend & frontend images with `EMAIL_VERIFICATION_REQUIRED=false` initially to confirm zero regression.
4. Enable `EMAIL_VERIFICATION_METHOD=otp` + `EMAIL_VERIFICATION_REQUIRED=true` on `codedna-staging-backend`, then run one controlled live signup + OTP verification test.

### Instant Rollback (Zero Data Loss)
- **Switch back to link mode:** Set `EMAIL_VERIFICATION_METHOD=link` (no schema downgrade needed).
- **Disable mandatory verification temporarily:** Set `EMAIL_VERIFICATION_REQUIRED=false`.
- **Full schema rollback (if ever required):** `alembic downgrade 0009_external_integrations` cleanly drops `email_otp_challenges`, `password_reset_authorizations`, and the additive outbox columns without touching `user_accounts`.

---

## 7. Cost Impact & Known Limitations

- **Infrastructure Cost Impact:** **₹0/month additional fixed cost.** Uses existing Neon PostgreSQL, Azure Container Apps, Resend Free Tier (`mail.codedna.in`, protected by `EMAIL_GLOBAL_DAILY_LIMIT=90`), and existing `cryptography` package.
- **Known Limitations:**
  - Single-key decryption during rotation: rotating `EMAIL_OUTBOX_ENCRYPTION_KEY` should happen when pending sensitive outbox rows are drained (OTP TTL is 5 minutes, so draining takes <= 5 minutes).
  - Real PostgreSQL `FOR UPDATE SKIP LOCKED` / partial unique index enforcement is validated via Alembic migration DDL and SQLite multi-threaded concurrency tests locally; live Neon PostgreSQL rehearsal runs during authorized deployment.


---

## 6. Production Hardening Baseline (`abbd3e105489` / PR #27)

### Additional Hardening Controls
- **Zero-DB-Hold Non-Blocking Resend Dispatch:** Every email path (OTP signup/resend, forgot-password, password-reset confirmation, legacy link signup/verify/resend, and outbox reconciliation) executes off the FastAPI event loop via bounded `anyio.CapacityLimiter(EMAIL_DISPATCH_MAX_CONCURRENCY=4)` and commits/releases its DB connection **before** external Resend HTTP I/O.
- **Event-Driven Sub-Minute OTP Retry (Zero Extra Watchdog Cost):**
  - Up to 1 bounded fast retry (1.5s) on transient Resend 5xx/429/transport errors when >15s of OTP TTL remains.
  - Optional delayed QStash retry (`Upstash-Delay: 25s`, opaque `{"delivery_id": ...}` only) to `POST /api/v1/internal/qstash/email-retry` (fail-closed JWT signature + destination `sub` binding) when >30s of OTP TTL remains.
  - Existing Azure watchdog (`*/5 * * * *`) provides durable fallback reconciliation plus FK-safe 30-day retention pruning (`cleanup_expired_auth_records`).
- **Atomic Monthly + Daily Email Quotas:**
  - Daily UTC caps: `EMAIL_GLOBAL_DAILY_LIMIT=90` (`75` non-reset + `15` reserved for password reset).
  - Monthly UTC caps: `EMAIL_GLOBAL_MONTHLY_LIMIT=2500` (`2200` non-reset + `300` reserved for password reset) via `usage_quotas` (`YYYY-MM` period key), keeping monthly spend safely under Resend's 3,000/month free tier.
- **Monotonic Webhook State Machine & Purged-Payload Guard:** Out-of-order Resend webhooks never regress terminal states (`delivered`, `bounced`, `complained`, `failed`, `expired`, `canceled`; only `delivered -> complained` is allowed), and purged rows (`payload_purged_at IS NOT NULL`) can never be re-dispatched.

### Security-Preserving Rollback Procedure (Mandatory)
- **NEVER** set `EMAIL_VERIFICATION_REQUIRED=false` as a normal rollback (that would allow unverified accounts to authenticate).
- **NEVER** revert to pre-`0010` backend images (e.g. `97cfd7a`) while migration `0010` encrypted outbox rows exist — pre-`0010` code lacks `is_sensitive`/`encrypted_payload` awareness and could attempt to dispatch empty bodies.
- **Safe Configuration Rollback (on `0010`-compatible image):**
  ```bash
  az containerapp update -g codedna-staging-rg -n codedna-staging-backend \
    --set-env-vars EMAIL_VERIFICATION_REQUIRED=true EMAIL_VERIFICATION_METHOD=link
  ```
  Verified properties: pre-existing verified accounts retain access, unverified accounts remain blocked (HTTP 403), `/verify-email?token=...` verifies legacy links and cross-invalidates pending signup OTP challenges, and migration `0010` remains untouched.
