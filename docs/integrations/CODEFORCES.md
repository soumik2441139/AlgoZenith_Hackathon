# Codeforces Integration

## Supported Mechanisms

- **Official Codeforces API:** `https://codeforces.com/api/problemset.problems` (metadata, contest ID, problem index, title, rating, tags) and `contest.list`.
- **Canonical URL Parsing:** Supports `/problemset/problem/{cid}/{idx}`, `/contest/{cid}/problem/{idx}`, and `/gym/{cid}/problem/{idx}`.
- **Competitive Companion:** Recommended path for importing official sample inputs/outputs alongside metadata.

## Rate Limits & Restrictions

- Official Codeforces API enforces **<= 1 request per 2 seconds** per IP. CodeDNA wraps future live API calls in `execute_with_retry()` with bounded exponential backoff.
- **Honest Limitations:**
  - The official Codeforces API does **not** return full problem statements or hidden judge testcases.
  - CodeDNA performs **zero HTML scraping** of `codeforces.com`.
  - Live API calls have **not** been executed yet during this offline development phase; offline normalization tests cover the official API JSON contract.
