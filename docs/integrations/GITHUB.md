# GitHub Integration

## Architecture & Scope

`backend/app/integrations/github_connector.py` + `external_integration_connections` table (migration `0009_external_ecosystem_integrations`):

- **Default Permissions:** Least-privilege read-only OAuth (`read:user`, `public_repo`) for listing authorized repositories and importing `.cpp`/`.cc`/`.cxx`/`.hpp`/`.h` source files into Programmer Mode.
- **Explicit Confirmation Write-Back Guard:** `validate_write_back_guard()` blocks any repository write unless `user_confirmed=True`, path is a safe C++ file (no `..` traversal), and the connection holds explicit write scope. Unrestricted automatic commits are prohibited.
- **Webhook Verification:** Constant-time HMAC-SHA256 verification (`X-Hub-Signature-256`) via `verify_github_webhook_signature()`.
- **Future Extension Points:** `PullRequestValidationHook` dataclass prepares PR / GitHub Actions validation checks without coupling to the core engine.

## Security Controls

- Access tokens are stored server-side only (`encrypted_access_token`) and **never** serialized in API responses (`sanitize_connection_record()` returns `has_token_stored` boolean only).
- Actor isolation: each `profile_id` can only view or disconnect its own GitHub connection (`POST /api/v1/integrations/github/disconnect`).
- Private repository source code must never be sent to external AI providers without explicit user consent.

## Required Credentials (Not Yet Provisioned)

- `GITHUB_INTEGRATION_ENABLED=true`
- `GITHUB_APP_CLIENT_ID`
- `GITHUB_APP_CLIENT_SECRET`
- `GITHUB_WEBHOOK_SECRET`
- Live OAuth callback exchange and repo-read verification remain pending until credentials are configured.
