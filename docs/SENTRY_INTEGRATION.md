# CodeDNA V2 — Sentry Production Observability Integration

## 1. Instrumented Services
- **Frontend (`frontend/src/services/sentry.ts`, `frontend/src/components/ErrorBoundary.tsx`, `frontend/src/main.tsx`):**
  - Captures React render errors via `ErrorBoundary`, unhandled `window.error`, and `unhandledrejection` with route-level context and release tags.
  - Session Replay is **disabled** (`replayEnabled: false`) because CodeDNA handles potentially private C++ source code.
  - `frontend/vite.config.ts` emits `sourcemap: 'hidden'` only when `SENTRY_AUTH_TOKEN` is set in CI so source maps can be uploaded securely without exposing `.map` references in production assets.
- **Main FastAPI Backend (`backend/app/security/monitoring.py`, `backend/app/main.py`):**
  - Initializes idempotently when `SENTRY_DSN` is configured (`send_default_pii=False`, configurable `SENTRY_TRACES_SAMPLE_RATE`, Git SHA `SENTRY_RELEASE`, `service="codedna-backend"`).
  - Provides `get_trace_propagation_headers()` for cross-service trace propagation (`Frontend → Backend → QStash → Modal Consumer`).
- **AI Intelligence Service (`ai-service/app/security/monitoring.py`, `ai-service/app/main.py`):**
  - Privacy-scrubbed optional Sentry init (`service="codedna-ai-service"`).
- **Modal Execution Consumer (`scripts/modal_job_consumer.py`):**
  - Initializes optional Sentry (`service="codedna-modal-consumer"`) and reports genuine infrastructure/orchestration exceptions via `capture_execution_infra_error()` with safe tags (`codedna.job_id`, `codedna.session_id`, `codedna.execution_provider`, `codedna.operation`, `codedna.attempt`, `codedna.release`, `codedna.environment`).
  - Individual untrusted C++ sandbox processes are intentionally NOT instrumented. Ordinary candidate validation results (`compile_error`, `wrong_answer`, `runtime_error`, `time_limit_exceeded`) are NOT reported as application crashes.

## 2. Privacy & Scrubbing Guarantees
Both `before_send` (`scrub_sentry_event`) and `before_breadcrumb` (`scrub_sentry_breadcrumb`) redact:
- User C++ source code (`source_code`, `source`, `candidate_solution`, `reference_solution`)
- Private testcase I/O (`stdin`, `stdout`, `stderr`, `input_data`, `counterexample_input`, `expected_output`, `actual_output`)
- Credentials & tokens (`password`, `password_hash`, `cookie`, `authorization`, `csrf_token`, `x-worker-token`, `resend_api_key`, `resend_webhook_secret`, `verification_token`, `database_url`, `ai_api_key`, `modal_token_secret`, `qstash_token`, `sentry_auth_token`)
- Request bodies (`[REDACTED_BODY]`) and query strings containing `token=`.
- Sentry SDK failures are caught and never disrupt application execution.

## 3. Environment Variables
- Runtime (Backend, AI, Modal Consumer): `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` (Git SHA), `SENTRY_TRACES_SAMPLE_RATE` (default `0.05`).
- Frontend Build: `VITE_SENTRY_DSN`, `VITE_SENTRY_ENVIRONMENT`, `VITE_SENTRY_RELEASE`, `VITE_SENTRY_TRACES_SAMPLE_RATE`.
- CI Only: `SENTRY_AUTH_TOKEN` (for release & hidden source-map upload).

## 4. Deferred Live Verification
Do not treat Sentry as live-verified until: (1) DSNs are configured in Azure Container Apps secrets, (2) one controlled staging test error is triggered and confirmed scrubbed in Sentry, and (3) release commit association and hidden source-map stack-trace de-minification are verified.
