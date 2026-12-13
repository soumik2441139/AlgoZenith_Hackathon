# CodeDNA — Known Limitations & Scope Boundaries

## Implemented & Verified vs. Remaining Limitations
1. **In-Memory Rate Limiter:** `SlidingWindowRateLimiter` in [`backend/app/auth/security.py`](../backend/app/auth/security.py) is process-local. Multi-replica backend deployments will require a shared Redis store.
2. **Synchronous Execution Budget:** Validation requests run synchronously within `SERVICE_TIMEOUT_SECONDS` (150s in prod). A persistent async job queue is deferred to Phase 2.
3. **Validation Engine Sampling Cap:** Product array generation samples at most **2,048 elements** and **32 cases** per request even when formal constraints allow `N <= 100,000`.
4. **Finite Testing Boundary:** `No failure found` increases confidence but never proves mathematical correctness.
5. **Single-VM Demo Topology:** The current Azure demo VM hosts both the Compose app stack (without Docker socket) and the host-side validation worker. Separating them onto 2 VMs per [`AZURE_DEPLOYMENT.md`](../AZURE_DEPLOYMENT.md) is recommended before scaling to broader public traffic.
6. **Legacy Shared Data:** Pre-authentication submissions stored under `local-programmer` remain isolated and are not reassigned to newly registered user accounts.
7. **Out of Scope for Phase 1:** External judge imports (Codeforces/LeetCode/AtCoder), problem recommendation engines, full frontend redesign, and Kubernetes remain deferred.
