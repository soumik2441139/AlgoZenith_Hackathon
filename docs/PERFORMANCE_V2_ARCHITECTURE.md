# CodeDNA Performance V2 — Integrated Architecture

CodeDNA Performance V2 upgrades the validation pipeline across six integrated layers while preserving `schema_version = "1.0.0"`, zero cross-sandbox sharing, and existing Azure/Neon/QStash/Modal infrastructure.

```mermaid
flowchart LR
  UI["Frontend (FAST/THOROUGH Profile)"] --> API["Backend FastAPI + PostgreSQL"]
  API --> Outbox["Transactional Outbox + QStash"]
  Outbox --> Consumer["ACA Modal Consumer / Docker Engine"]
  Consumer --> Gen["Test Generation V2 (Dedup + Mistake Boost)"]
  Gen --> S1["Sandbox A: Reference (Compile Once + N Isolated Child Processes)"]
  Gen --> S2["Sandbox B: Candidate (Compile Once + N Isolated Child Processes)"]
  S1 --> Cmp["Trusted Host Comparator + Telemetry"]
  S2 --> Cmp
  Cmp --> Min["Async Minimization Job (mode=minimize, Fenced)"]
  Cmp --> AI["Evidence-Driven AI Diagnosis (Verdict-Immutable)"]
```

## Security Boundaries Preserved
- **Reference vs Candidate:** Always executed in two separate ephemeral sandboxes (`Sandbox A` and `Sandbox B`), never sharing filesystems, memory, or environment variables (`env={}`).
- **Per-Testcase Process Isolation:** Every testcase runs in a fresh `subprocess.Popen` of `/usr/local/lib/codedna-sandbox.py run` with independent address space, `RLIMIT`s, `SIGKILL` timeout, and `16 KiB` stdout/stderr caps.
- **Network & Privileges:** Modal uses gVisor + `block_network=True` + hard `(request, limit)` CPU/memory tuples + `@sha256` digest pinning; Docker uses `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`.
- **Fail-Closed Budget Accounting:** PostgreSQL durable spend reservations (`ModalSpendGuard`, `PostgresAISpendLedger`) and unconditional sandbox termination with `sandbox_cleanup_failures` persistence remain enforced.


## Production Observability & Transactional Email Extensions (Sentry + Resend)
- **Sentry (`SENTRY_DSN`):** Privacy-scrubbed optional instrumentation across React/Vite frontend (`ErrorBoundary` + global handlers, Replay disabled, hidden CI source maps), FastAPI backend, AI service, and Modal consumer (`capture_execution_infra_error` with non-PII tags only; never captures source code or testcase I/O). See `docs/SENTRY_INTEGRATION.md`.
- **Resend (`RESEND_API_KEY`):** Server-side account email verification (`0008_email_verification_outbox` migration preserving existing accounts), SHA-256 hashed single-use time-limited tokens, independent PostgreSQL `email_delivery_outbox`, mobile-friendly HTML/plain-text templates, and Svix HMAC-SHA256 verified webhook endpoint (`/api/v1/webhooks/resend`). See `docs/RESEND_EMAIL_VERIFICATION.md`.
