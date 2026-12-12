# CodeDNA Adversarial Validation Engine

Generate constraint-valid competitive programming tests, compare C++17 submissions with a trusted reference, and shrink observed failures. The engine runs offline once dependencies and the sandbox image are installed. The API and CLI share the same workflow and require only the engine and its sandbox.

## Install and run

Use Python 3.10 or newer and a local Docker Engine running Linux containers with seccomp and CPU, memory, swap, and PID limits. Docker Desktop must be in Linux-container mode. Run these commands from `validation-engine/` in your activated Python virtual environment.

```text
python -m pip install -r requirements-dev.txt
docker build -t codedna-sandbox:local .
python -m app serve
```

The service listens on `127.0.0.1:8002`. Open [OpenAPI docs](http://127.0.0.1:8002/docs) or check `GET /health` for sandbox readiness. Set `CODEDNA_VALIDATION_PORT` or pass `--port` to change the port. Set `CODEDNA_SANDBOX_IMAGE` to select an operator-built image with the CodeDNA launcher, using a local tag or immutable image ID. The runner resolves the reference to a local image ID and disables pulling during validation.

## Standalone demo

```text
python -m app demo maximum-element
python -m app demo all
python -m app generate examples/generate.request.json
python -m app validate examples/validate.request.json
python -m app mutate examples/mutation.request.json
```

The maximum-element demo runs an ordinary sample, generates adversarial cases, attempts to reduce a larger known counterexample, and evaluates the faulty submission as a mutant. Each demo prints observed evidence and marks execution failure via its exit code. The five benchmark fixtures include references, faulty solutions, ordinary samples, and expected counterexample outputs. Generation and input validation are usable with Docker stopped.

## Proposed v1 integration

The application backend can read the service's `/openapi.json` and use the JSON examples in [examples](examples/). Files named `*.simulated-response.json` illustrate the response shape using a test double. These engine-local interfaces are ready for team review. Keep the application backend as the engine's caller and forward execution evidence to the AI service by case ID.

Sagnik's backend uses the product adapter at `POST /api/v1/validate` and `POST /api/v1/evaluate-suite`. See the [compatibility matrix, catalog benchmark, and timeout setup](PRODUCT_COMPATIBILITY.md). For AI integration, see the [strategy registry](STRATEGIES.md) and the alias map in `GET /capabilities`.

| Route | Result |
| --- | --- |
| `GET /health` | Service status and sandbox readiness |
| `GET /capabilities` | Language, comparator and supported adversarial strategy IDs |
| `POST /v1/validate-input` | Checks and canonicalizes stdin for a declarative problem |
| `POST /v1/generate-tests` | Returns seeded, valid, deduplicated cases and strategy warnings |
| `POST /v1/validate-solution` | Compiles a reference and candidate, compares outputs, and reduces the first verified failure |
| `POST /v1/minimize-counterexample` | Replays supplied `stdin` and reduces it if the failure is verified |
| `POST /v1/evaluate-test-suite` | Reuses reference results across multiple curated faulty submissions |

Send `application/json`. Malformed requests return a structured `error` with a 4xx status. An overlapping execution workflow returns 503. Completed and partial workflow reports return 200 with `verdict`, `complete`, and any structured `error`. Inspect `verdict` before showing execution evidence. A failed reference leaves that case inconclusive. `no_failure_found` means the completed finite suite found no discrepancy.

Specify fields in stdin order. Scalars use inclusive integer bounds. Arrays use an earlier integer as their length, with optional sortedness and distinctness. Strings use an explicit alphabet and length range, and can use an earlier integer as their length. Set `counted` to prefix the number of test cases. The generator emits ASCII canonical stdin and the comparator checks exact UTF-8 output tokens separated by ASCII whitespace.

Provide optional strategy IDs with numeric priorities and a seed. The engine warns on unsupported IDs and uses defaults when no supplied strategy is supported. Replay metadata includes request strategy order, requested count, seed, source hashes, ordered case IDs, limits, and runner image ID. Store original source with the request if it must be replayed later.

A detected mutant has at least one verified failure. An executable mutant compiled and produced an artifact. A survivor matched every case. Detection rate is detected divided by detected plus surviving, excluding compile-invalid and unresolved mutants. Test effectiveness is the share of generated cases that exposed at least one mutant. Treat partial-run metrics as provisional.

## Tests

See the [release-gate runbook](RELEASE_GATE.md) for a reproducible Docker and Azure Linux verification procedure, real evidence requirements, and the shared fixture correction.

```text
python -m pytest -q
```

Set `CODEDNA_DOCKER_TESTS=1` before rerunning pytest to enable live sandbox tests. In PowerShell use `$env:CODEDNA_DOCKER_TESTS = '1'`. These tests cover actual compilation, execution, timeout, output limits, local isolation checks, and the five competitive programming fixtures. They skip with a reason if Docker or the built image is unavailable. Other workflow tests inject a simulated runner to check report semantics.

## Isolation and limits

The Docker runner starts a fresh container for compilation and each run. Source, artifacts, and stdin travel over bounded streams. Containers run with networking disabled, a read-only root, bounded temporary filesystems, a non-root UID, dropped capabilities, no-new-privileges, and the daemon's built-in seccomp profile. They receive no host mounts, and the runner uses fixed arguments. Linux cgroups and bounded output and wall time limit resource use. Control-plane cleanup has its own short deadline. [Docker container options](https://docs.docker.com/reference/cli/docker/container/run/)

Each execution has 128 MiB memory, each compilation has 512 MiB, and both are limited to one CPU and 32 processes. Stdout and stderr are each capped at 16 KiB. The per-call wall budget includes container setup. The runner checks that the submitted process launched before attributing a timeout to it. The service processes one execution workflow at a time. The runner reports memory-limit failures when Docker confirms an OOM kill, and fails closed when required sandbox controls are unavailable.

Use a trusted local Docker daemon and a trusted sandbox image. Containers share the Linux kernel, and the service does not provide a multi-tenant authentication or isolation boundary. Keep it on loopback and leave Docker daemon access restricted to trusted operators. Counterexamples are reductions within a bounded search. Their size can depend on the runtime image and time budget.
