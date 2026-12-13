# CodeDNA — Known Limitations & Scope Boundaries

## Implemented & Verified vs. Remaining Limitations
1. **In-Memory Rate Limiter:** `SlidingWindowRateLimiter` in [`backend/app/auth/security.py`](../backend/app/auth/security.py) is process-local. Multi-replica backend deployments will require a shared Redis store.
2. **Synchronous Execution Budget:** Validation requests run synchronously within `SERVICE_TIMEOUT_SECONDS` (150s in prod). A persistent async job queue is deferred to Phase 2.
3. **Validation Engine Sampling Cap:** Product array generation samples at most **2,048 elements** and **32 cases** per request even when formal constraints allow `N <= 100,000`.
4. **Finite Testing Boundary:** `No failure found` increases confidence but never proves mathematical correctness.
5. **Single-VM Demo Topology:** The current Azure demo VM hosts both the Compose app stack (without Docker socket) and the host-side validation worker. Separating them onto 2 VMs per [`docs/DEPLOYMENT.md`](DEPLOYMENT.md) is recommended before scaling to broader public traffic.
6. **Legacy Shared Data:** Pre-authentication submissions stored under `local-programmer` remain isolated and are not reassigned to newly registered user accounts.
7. **Out of Scope for Phase 1:** External judge imports (Codeforces/LeetCode/AtCoder), problem recommendation engines, full frontend redesign, and Kubernetes remain deferred.
8. **Mistake aggregation and resolution:** Fingerprints include the problem ID. Cross-problem category summaries do not consolidate individual pattern records. Manual resolution is self-reported, not proof of a verified correction.
9. **History pagination:** The backend supports pagination, but the current History page requests only its default first 50 records. Older records require API pagination.
10. **Custom reference trust:** A supplied custom reference is an unverified oracle; successful differential comparison cannot certify its correctness. Sample certification is not implemented.
11. **Curated fixture history:** Startup refreshes curated fixture content while preserving custom problems and records. The fixture-version constant is not a persisted version or immutable historical problem snapshot; historical replay across fixture revisions is not fully guaranteed.
12. **AI spending estimates:** Pricing is a configured application estimate, not provider billing. The JSON budget ledger and its lock support a single AI service process; do not scale to multiple workers against one ledger. Live LLM quality and prompt-injection robustness require separately authorized paid evaluation.
