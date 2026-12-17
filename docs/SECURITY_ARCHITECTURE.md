# CodeDNA — Security Architecture

## 1. Authentication & Session Management
Implemented in [`backend/app/auth/security.py`](../backend/app/auth/security.py) and [`database/models.py`](../database/models.py):
- **Password hashing:** `bcrypt` (12 rounds, constant-time verification). Zero custom cryptography.
- **Server-side sessions:** High-entropy 256-bit opaque tokens (`secrets.token_urlsafe(32)`). Only the `SHA-256` digest is persisted in `user_sessions`.
- **Cookie attributes:** `HttpOnly`, `SameSite=Lax`, `Secure` (controlled via `COOKIE_SECURE=true` in HTTPS production), server-enforced `expires_at` and `revoked_at` on logout.
- **Zero trust in client headers:** `X-Profile-ID` is ignored for authorization. Authenticated users resolve strictly to `user_accounts.profile_id`. Product APIs require an active, email-verified server session. Historical anonymous submissions are never assigned to new accounts. Anonymous demo cookies are accepted only when explicitly enabled in isolated insecure local development; secure deployments reject them.

## 2. Authorization, CSRF & Rate Limiting
- **Account-scoped data access:** Every read, write, revalidation, history query, dashboard summary, Mistake Memory mutation, and test-suite export filters strictly by `actor.profile_id` and returns `404` for cross-account lookups.
- **CSRF defense:** State-changing requests (`POST`, `PATCH`, `PUT`, `DELETE`) verify `Origin`/`Referer` against `CORS_ORIGINS` and the request host. Secure authenticated cookie requests without either header are rejected.
- **Rate limiting:** In-memory sliding-window limiter (`SlidingWindowRateLimiter`) caps auth routes at `20 req/min/IP` and execution routes at `30 req/min/IP` (HTTP `429`).

## 3. Execution Sandbox & AI Safeguards
- **C++17 Sandbox (`validation-engine/`):** Fresh non-root, network-disabled (`--network=none`) Docker containers with `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit=32`, and bounded CPU/memory/wall time. Docker socket is never mounted in `frontend`, `backend`, or `ai-service`.
- **AI Service (`ai-service/`):** Untrusted data isolation delimiters with delimiter-smuggling neutralization, allowlisted strategy registry, allowlisted provider hosts, secret redaction, and code-leak guards on progressive hints.
