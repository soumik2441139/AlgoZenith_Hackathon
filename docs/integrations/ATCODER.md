# AtCoder Integration

## Supported Mechanisms

- **Canonical URL Parsing:** `https://atcoder.jp/contests/{contest_id}/tasks/{task_id}` (preserves official contest ID and task ID such as `abc350_a`).
- **Competitive Companion Import:** Recommended path for capturing official sample cases, time limits, and memory limits.
- **User-Driven Structured Import:** Preserves contest association, original URL, and attribution.

## API Limitations & Compliance

- CodeDNA performs **zero HTML scraping** of `atcoder.jp` and never accesses hidden judge testcases.
- Imported samples are tagged `source: "official_sample"` so they are never confused with comprehensive adversarial test coverage.
