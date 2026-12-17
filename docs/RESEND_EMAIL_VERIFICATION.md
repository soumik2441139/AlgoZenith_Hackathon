# CodeDNA V2 — Resend Transactional Email & Account Verification

## 1. Architecture
- Implemented server-side inside the existing FastAPI backend (`backend/app/email/resend_service.py`, `backend/app/email/templates.py`) using Resend's official REST API (`https://api.resend.com/emails`) with `Idempotency-Key` headers.
- Completely independent of C++ sandbox execution (never routed through `codedna-modal-consumer`).
- Persists delivery intent in PostgreSQL `email_delivery_outbox` so registration never fails due to transient Resend outages.

## 2. Database Schema & Existing-Account Migration Policy
Migration `0008_email_verification_outbox` (`revises = "0007_hybrid_hardening"`):
- Adds `email_verified` (default `FALSE`) and `email_verified_at` to `user_accounts`.
- **Existing Account Policy:** Backfills all pre-existing `user_accounts` rows to `email_verified = TRUE` (`email_verified_at = created_at`) during upgrade so existing users are NEVER accidentally locked out.
- Adds `email_verification_tokens` (storing ONLY SHA-256 `token_hash`, `expires_at`, `used_at`, `invalidated_at` — raw tokens are never stored or logged).
- Adds `email_delivery_outbox` (`delivery_id`, `idempotency_key`, `recipient_email`, `template_name`, `status`, `provider_message_id`, `attempts`, `next_retry_at`, `delivered_at`).

## 3. Endpoints & Verification Lifecycle
1. `POST /api/v1/auth/register`:
   - When `EMAIL_VERIFICATION_REQUIRED=true`: creates account with `email_verified=false`, generates single-use `secrets.token_urlsafe(32)` token (hashed in DB), enqueues `account_verification` email, attempts non-blocking dispatch, and returns `authenticated: false, verification_required: true` without issuing an unrestricted session cookie.
   - When `EMAIL_VERIFICATION_REQUIRED=false`: preserves existing immediate login for local development.
2. `POST /api/v1/auth/verify-email`: validates token hash, expiry (`EMAIL_VERIFICATION_TOKEN_TTL_SECONDS`, default `3600s`), single-use & non-invalidated state, sets `email_verified=true`, invalidates remaining tokens, and enqueues `verification_confirmed` email.
3. `POST /api/v1/auth/resend-verification`: CSRF-protected, rate-limited (`3 / 300s`), supersedes previous unused tokens, and returns a generic non-enumerating response regardless of whether the email exists.
4. `POST /api/v1/auth/login`: rejects unverified accounts with `403 EMAIL_NOT_VERIFIED` when `EMAIL_VERIFICATION_REQUIRED=true`.
5. `POST /api/v1/webhooks/resend`: strictly verifies Svix HMAC-SHA256 signatures (`svix-id`, `svix-timestamp`, `svix-signature`, 5-minute replay tolerance) and idempotently records `delivered`, `bounced`, `complained`, and `failed` events.

## 4. Sender Domain & OTP Verification Mode
`RESEND_FROM_EMAIL` MUST use a DNS-verified domain in Resend (SPF + DKIM configured; production uses `CodeDNA <verify@mail.codedna.in>`).

CodeDNA now also supports **6-digit Email OTP Verification (P0)** and **Email OTP Password Recovery (P1)** with HMAC-SHA256 challenge storage and AES-256-GCM encrypted outbox payloads. See [EMAIL_OTP_VERIFICATION.md](./EMAIL_OTP_VERIFICATION.md) for full architecture, schema (`0010_email_otp_encrypted_outbox`), API contracts, and rollout instructions.
