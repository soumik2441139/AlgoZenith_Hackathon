# Mandatory product authentication

All product access requires an active, server-managed session belonging to an active account with verified email. The backend derives identity from the opaque `codedna_session` cookie and checks the authoritative database session on every protected request. `ALLOW_ANONYMOUS_DEMO` defaults to `false`; the isolated local demo requires both an explicit opt-in and `COOKIE_SECURE=false`.

## Routes

| Class | Routes | Access |
| --- | --- | --- |
| Public | `/landing`, apex landing, `status.codedna.in/`, `/api/v1/health` | Anonymous; health contains only service/schema status |
| Authentication | `/login`, `/register`, `/forgot-password`, `/verify-email`, `/api/v1/auth/*` | Anonymous or in-progress verification as required by each endpoint |
| Product | `/`, `/workspace`, `/validation`, `/problem-setter`, `/mistakes`, `/history`, `/settings` on the app host | Verified session; no product layout mounts while auth is pending |
| Product API | `/api/v1/*` excluding the public/auth/internal/webhook classes | `require_verified_user` runs before handler reads or writes; ownership checks remain in handlers |
| Service callbacks | `/api/v1/internal/*`, `/api/v1/webhooks/*` | Existing worker secrets or provider signatures; never made public by product authentication |

The browser sends a requested product destination through `/login?next=...`. `next` accepts only known same-origin product paths. Signup OTP preserves it through `/verify-email`. Logout revokes the session, clears protected React Query entries, and redirects to login. Sensitive API responses use `Cache-Control: no-store`. Browser assets remain inspectable; authorization is enforced by the backend.

## Secure deployment requirements

For staging and production, set `CODEDNA_ENVIRONMENT=staging` or `production`, `COOKIE_SECURE=true`, `EMAIL_VERIFICATION_REQUIRED=true`, and `ALLOW_ANONYMOUS_DEMO=false`. Backend startup fails if these are downgraded when the deployment environment is staging/production or the public app URL is `https://app.codedna.in`. The Azure and Compose templates set these values; isolated CI demo fixtures explicitly use development mode. Preserve the existing OTP HMAC and encrypted email outbox secrets and migration `0010_email_otp_encrypted_outbox`.

Deploy the backend and frontend from one verified release. Check anonymous `/api/v1/problems`, `/api/v1/jobs/validation`, and `/api/v1/services/status` return 401, while `/api/v1/health` remains 200. Check the app's direct `/workspace` URL renders only the dedicated sign-in screen. Verify an existing authorized test account can enter after OTP and loses access after logout. No database migration is required for this policy change.

## Rollback

Do not restore a backend revision that permits anonymous product access. If the frontend fails, keep the protected backend revision and serve a safe sign-in or maintenance page while correcting the frontend. If the backend fails, deploy a corrected secure revision and retain email verification, session revocation, existing accounts, DNS and certificates. Never set `ALLOW_ANONYMOUS_DEMO=true` or `EMAIL_VERIFICATION_REQUIRED=false` to recover service.
