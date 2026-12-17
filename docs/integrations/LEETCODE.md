# LeetCode Integration

## Supported Mechanisms

- **Canonical URL Parsing:** `https://leetcode.com/problems/<slug>/`
- **Competitive Companion Import:** User-initiated push from the browser extension.
- **User-Driven Structured Import:** Users supply title, constraints, official sample cases, and C++17 solution directly.

## API Limitations & Compliance

- LeetCode does **not** publish an official, documented public REST API for bulk problem statements or hidden judge testcases.
- CodeDNA intentionally **does not** query undocumented private GraphQL endpoints, scrape HTML, or access premium/paywalled content.
- Automated problem search and statement fetching are explicitly declared `False` in `LeetCodePlatformAdapter.get_capabilities()`.
