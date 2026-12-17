# Execution Security Contract

Every execution provider adapter must uphold these non-negotiable security invariants for untrusted C++17 submissions:

1. **Zero Outbound Network Access**
   - Docker: `--network=none`
   - Modal: `block_network=True`
   - All adapters must declare `network_isolation=True` and enforce it at the sandbox boundary.
2. **Zero Credential Injection**
   - Sandbox environments must NEVER receive database URLs, OpenAI keys, Modal tokens, Resend keys, Sentry DSNs, Azure credentials, or JWT secrets.
3. **Strict Resource & Process Ceilings**
   - Bounded CPU, memory, PIDs (`--pids-limit` / gVisor), wall-clock compilation timeout (30s), internal C++ execution timeout (4s), and overall workflow deadline (120s).
4. **Bounded Output & Binary Isolation**
   - Stdout/stderr streams are strictly bounded in bytes before returning to the host to prevent OOM DoS.
   - Reference, candidate, and mutant binaries never share mutable working directories; `/sandbox/submission` is unlinked before each fresh child execution.
5. **Immutable Runtime Images**
   - Production execution requires digest-pinned container images (`sha256:...`), never mutable `latest` tags.
6. **Compilation Cache Isolation (`compile_cache.py`)**
   - Disabled by default (`FF_COMPILE_CACHE=false`).
   - Keys include `tenant_scope`, source SHA-256, compiler version/flags, target arch, and immutable image digest.
   - Only immutable ELF binaries (`\x7fELF` + SHA-256 verified on read) may be cached; validation verdicts are **never** cached.
7. **Guaranteed Teardown**
   - Every sandbox creation is paired with deterministic termination in `finally:` blocks, with cleanup failures tracked in `ProviderHealth.cleanup_failures`.
