# Batch Execution Protocol v2.0 (`CDB2`)

Implemented in `validation-engine/app/batch_protocol.py` and `validation-engine/app/modal_wire.py`, shared identically by both `DockerRunner` (`execution.py`) and `ModalSandboxRunner` (`modal_sandbox.py`).

## Binary Request Framing (`stdin`)
```
[4 bytes]  Magic: b"CDB2"
[4 bytes]  source_len (!I, <= 64 KiB)
[N bytes]  UTF-8 C++17 source code
[4 bytes]  case_count (!I, 1..64)
Repeated case_count times:
  [4 bytes]  case_id_len (!I, <= 128)
  [M bytes]  UTF-8 case_id
  [8 bytes]  per_case_timeout_seconds (!d, 0.05..60.0)
  [4 bytes]  stdin_len (!I, <= 128 KiB)
  [K bytes]  UTF-8 testcase stdin
```

## In-Sandbox Execution Lifecycle (`WIRE_COMPILE_AND_RUN_BATCH_WRAPPER`)
1. Reads bounded `CDB2` payload within `io_timeout`.
2. **Compile Once:** Spawns `/usr/local/lib/codedna-sandbox.py compile` with `compile_timeout` (`SIGKILL` process group on timeout) and verifies valid ELF output (`<= 1 MiB`). If compilation fails, returns immediately with `cases: []`.
3. **Isolated Per-Testcase Execution:** For each testcase, spawns a brand-new child process `/usr/local/lib/codedna-sandbox.py run` with fresh `RLIMIT`s, fresh process state, independent `per_case_timeout_seconds` (`SIGKILL`), and `16 KiB` stdout/stderr caps. A timeout, crash, or output flood on case `i` terminates only case `i`'s process group and continues cleanly to case `i+1`.
4. **Structured Response (`stdout`):** JSON v2.0 envelope (base64-encoded for Modal's text-only stream via `--wire-b64`, raw UTF-8 JSON for Docker):
   - `protocol_version`: `"2.0"`
   - `compile`: `{stderr, returncode, timed_out, overflow, elf_valid, duration_ms}`
   - `cases`: `[{case_id, stdout, stderr, returncode, timed_out, overflow, duration_ms}, ...]`
   - `timings`: `{stdin_read_s, compile_s, execution_s}`

## Error Classification
Host decoder (`decode_compile_and_run_envelope`) strictly separates `ok`, `compile_error`, `runtime_error`, `timeout`, `memory_limit`, `output_limit`, and `infrastructure_error` (including malformed/protocol errors, which are NEVER reported as candidate failures). Legacy single `compile()` and `run()` remain intact as fallback.
