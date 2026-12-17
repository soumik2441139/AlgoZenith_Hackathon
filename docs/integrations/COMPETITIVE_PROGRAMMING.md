# Unified Competitive Programming Import Architecture

## Normalized Problem Contract

All platform adapters normalize external data into `NormalizedExternalProblem` (`backend/app/integrations/platforms/base.py`) before persisting into `problems` and `external_problem_imports` (migration `0009_external_ecosystem_integrations`):

- Internal `problem_id` (deterministic per `profile_id + platform + external_problem_id`)
- `platform`, `external_problem_id`, `original_url`, `source_attribution`
- `title`, `statement`, `input_format`, `output_format`, `constraints`
- `sample_cases` (explicitly tagged `source: "official_sample"`, never treated as hidden judge coverage)
- `tags`, `difficulty`, `contest_metadata`, `import_fingerprint`, `user_modified`

## Idempotency & User-Edit Preservation

- **Duplicate prevention:** `UNIQUE (profile_id, platform, external_problem_id)` prevents duplicate rows on repeated imports.
- **Safe re-imports:** When `import_fingerprint` matches, the import returns `action: "unchanged"`.
- **User edits preserved:** If `user_modified = True`, re-importing refreshes safe metadata (`tags`, `difficulty`, `contest_metadata`) without overwriting the user's customized statement or sample cases.

## Platform Comparison Matrix

| Platform | Direct Official API Metadata | Direct Statement/Sample Fetch | Competitive Companion | Manual URL/Structured Import |
|---|---|---|---|---|
| **Codeforces** | Yes (`problemset.problems`) | No (use Competitive Companion) | Yes | Yes |
| **LeetCode** | No (no official public API) | No (ToS / no scraping) | Yes | Yes |
| **CodeChef** | No (no unauthenticated public API) | No (no scraping) | Yes | Yes |
| **AtCoder** | No (no scraping of HTML pages) | No (use Competitive Companion) | Yes | Yes |
| **Competitive Companion** | N/A (browser extension push) | Parses page locally in user's browser | Native | Yes |

## Adding a New Platform

Implement `PlatformAdapter` in `backend/app/integrations/platforms/<platform>.py`, register it in `build_default_platform_registry()`, and add offline unit tests. Zero changes are needed in `validation-engine/` or the frontend.
