# CodeDNA V2 — Observability & Email Azure Deployment Guide

## 1. Azure Container Apps Secrets (`infra/azure/hybrid-staging.bicep`)
No new Azure resource groups, VMs, or billable infrastructure were added. Optional `@secure()` parameters wire secrets exclusively as ACA secrets (never inside Docker images, frontend bundles, or Git):

- **Backend (`codedna-staging-backend`):**
  - Secrets: `sentry-dsn`, `resend-api-key`, `resend-webhook-secret`
  - Env vars: `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` (Git commit SHA), `SENTRY_TRACES_SAMPLE_RATE`, `RESEND_FROM_EMAIL`, `APP_PUBLIC_URL`, `EMAIL_VERIFICATION_REQUIRED`, `EMAIL_VERIFICATION_TOKEN_TTL_SECONDS`
- **AI Service (`codedna-staging-ai`):**
  - Secrets: `sentry-dsn`
  - Env vars: `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE`, `SENTRY_TRACES_SAMPLE_RATE`
- **Modal Consumer Job (`codedna-modal-consumer`):**
  - Secrets: `sentry-dsn`
  - Env vars: `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE`, `SENTRY_TRACES_SAMPLE_RATE`
- **Frontend Build Args (Public Only — Zero Secrets):**
  - `VITE_SENTRY_DSN`, `VITE_SENTRY_ENVIRONMENT`, `VITE_SENTRY_RELEASE`, `VITE_SENTRY_TRACES_SAMPLE_RATE`
  - CI-only: `SENTRY_AUTH_TOKEN` (triggers `sourcemap: 'hidden'` in Vite for secure CI upload).

## 2. Honest Service Status (`/api/v1/services/status` & Settings UI)
- `email_delivery`: reports `CONFIGURED`, `NOT CONFIGURED`, `DEGRADED` (retry backlog / failed deliveries), or `UNAVAILABLE` without exposing credentials.
- `observability`: reports `configured` / `not_configured` with an explicit note that DSN presence alone does not assert live Sentry ingest reachability.

## 3. Rollback Procedure
- **Disable Email Verification Instantly:** Set `EMAIL_VERIFICATION_REQUIRED=false` on the backend ACA revision (zero data loss; existing verified users remain verified).
- **Disable Sentry Instantly:** Clear `SENTRY_DSN` (and `VITE_SENTRY_DSN` on next frontend build); all services cleanly skip SDK initialization.
- **Database Rollback:** Run `alembic downgrade 0007_hybrid_hardening` against `DIRECT_DATABASE_URL` if reverting `0008_email_verification_outbox`.
