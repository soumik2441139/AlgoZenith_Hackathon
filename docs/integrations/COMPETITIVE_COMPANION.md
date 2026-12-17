# Competitive Companion Integration

## Why Competitive Companion Is High Priority

Competitive Companion is a widely used, user-initiated browser extension that parses supported competitive programming problem pages locally in the user's browser and sends a clean JSON payload — avoiding server-side scraping while supporting Codeforces, AtCoder, CodeChef, LeetCode, and many other judges.

## Endpoint & Workflow

- **Endpoint:** `POST /api/v1/integrations/competitive-companion/import` (or `POST /api/v1/integrations/problems/import` with `platform: "competitive_companion"`)
- **Authentication & Safety:**
  - CSRF-origin verified, rate-limited (60 req/min), actor-scoped via session cookie.
  - Strict payload bounds: `<= 128 KiB` payload, `<= 20` sample tests, `<= 16,384` chars per sample I/O, `http://` or `https://` URLs only (rejects `javascript:` / `data:`).
  - Automatic platform resolution from `url` (e.g., `codeforces.com` URLs map to `platform="codeforces"` and `external_problem_id="4A"`).
  - Idempotent persistence (`created` | `updated` | `unchanged`) with duplicate prevention.
  - **Zero code execution** occurs during ingestion.

## Setup Instructions (Browser / Manual Paste)

1. Open **Settings & Service Status → External Ecosystem Integrations → Import External Problem**.
2. Choose **Competitive Companion JSON** and paste the payload (or configure a local bridge forwarding to `/api/v1/integrations/competitive-companion/import` with your authenticated session).
3. Click **Import Problem**, then open the imported problem in **Programmer Workspace**.

> **Honest Note:** Competitive Companion's parser quality varies across third-party judges; CodeDNA validates every field strictly and rejects malformed payloads with HTTP `422`.
