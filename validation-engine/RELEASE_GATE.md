# Validation engine release gate

**Status: live C++ execution is pending.** The verified baseline at engine commit `853c22a` was 66 passed, 17 Docker skips, zero unexpected failures, and one expected shared-fixture failure. Sagnik’s actual backend reached the engine at `127.0.0.1:8002` with mock validation disabled. Programmer Mode recorded `infrastructure_failure` and zero executions. Problem Setter Mode returned HTTP 503. Those results verify routing and fail-closed behavior. Positive workflow tests used controlled runners.

## Shared fixture correction

Sagnik owns the authoritative [product catalog](https://github.com/soumik2441139/AlgoZenith_Hackathon/blob/sagnik/fixtures/problems.json). For `binary-search-boundary`, the reduced input `2 5\n5 5` puts the flawed search’s initial midpoint at `(0 + 1) / 2 = 0`. It immediately returns index 0, which agrees with the first-occurrence reference. With `3 5\n5 5 5`, its initial midpoint is `(0 + 2) / 2 = 1`. The candidate should return 1 and the reference should return 0. The new input is sorted, permits duplicates, and preserves the original discrepancy. These outputs are derived from the implementations and still need sandboxed confirmation.

Sagnik should update that one canonical fixture and share the catalog commit with Soumik. Keep the existing conditional expected-failure test for the legacy pair until the corrected catalog is verified. The test already asserts the normal mismatch when given the corrected input. The catalog’s `m_miss_last` algorithm behaves as a surviving control in the audit. Its signed-overflow mutant uses undefined C++ arithmetic, so measure its actual stdout with the built image. Treat old fixture complexity metadata as illustrative. See [`docs/API_CONTRACTS.md`](../docs/API_CONTRACTS.md).

## Prepare a local Linux worker

Use a supported Ubuntu installation or Azure Linux VM with Python 3.10+, `python3-venv`, Git, Bash, `tar`, `curl`, and a local Linux Docker Engine with its CLI and build support. The daemon must support memory, swap, CFS CPU quota, PID limits, and built-in seccomp. Windows operators can run the Linux commands from an appropriately configured WSL environment with Docker Desktop in Linux mode. Allow build-time access to the image and package registries. Compilation and execution use network-disabled containers after the image is built. [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/) · [Docker Desktop with WSL](https://docs.docker.com/desktop/features/wsl/) · [Docker seccomp](https://docs.docker.com/engine/security/seccomp/)

On an Azure Linux VM, run this engine as a host-side Python service and use the VM’s local Unix-socket Docker daemon. Bind to the worker's private IP for a backend across the private network, or to `127.0.0.1` for a host-side backend on the same VM. Allow TCP 8002 only from the backend's private source, and deny other ingress to that port ahead of broader VNet rules. Keep Docker daemon ports private and use restricted operator access. Container loopback points to that container. The product Compose sandbox build is a placeholder. The engine Dockerfile builds the C++ sandbox image rather than the Python API service. [Azure virtual network and NSG rules](https://learn.microsoft.com/en-us/azure/virtual-network/network-overview) · [Sagnik’s deployment handoff](https://github.com/soumik2441139/AlgoZenith_Hackathon/blob/sagnik/docs/DEPLOYMENT_HANDOFF.md)

The worker trusts its host kernel, Docker daemon, operator, and sandbox image. Limit daemon access to the engine service account and authorized administrators. Keep the Docker socket out of the backend, AI service, and submission containers. Each compile or run uses a fresh non-root container with a read-only root, bounded temporary storage, no network, no host mounts, dropped capabilities, no-new-privileges, built-in seccomp, one CPU, 32 PIDs, and bounded wall time and output. Memory limits are 512 MiB for compilation and 128 MiB for execution, with matching memory-plus-swap limits. Containers share the worker’s kernel. This service has no public authentication boundary and is intended for trusted callers. [Docker resource constraints](https://docs.docker.com/engine/containers/resource_constraints/)

For a persistent installation, make a venv outside the checkout and install `requirements.txt` in it. Start from `validation-engine/` under the engine service account. Set `CODEDNA_WORKER_HOST` to the VM's actual private address or loopback and set `CODEDNA_VALIDATION_PORT` if using a different port.

```bash
python3 -m venv /opt/codedna/venv  # use a path writable by the authorized installer
/opt/codedna/venv/bin/python -m pip install -r requirements.txt
export CODEDNA_SANDBOX_IMAGE=$(docker image inspect --format '{{.Id}}' codedna-sandbox:local)
export CODEDNA_PRODUCT_WALL_SECONDS=120
/opt/codedna/venv/bin/python -m uvicorn app.main:app --host "${CODEDNA_WORKER_HOST:-127.0.0.1}" --port "${CODEDNA_VALIDATION_PORT:-8002}" --workers 1 --limit-concurrency 16
```

Use a single API worker to preserve admission limits of one execution workflow and two generation workflows at a time. For service restarts, give the systemd unit the same working directory, account, environment, and Uvicorn arguments, order it after the local Docker service, and set `Restart=on-failure`. After a failure, inspect `systemctl status codedna-validation` and `journalctl -u codedna-validation -n 100 --no-pager` if that is the installed unit name. Restore Docker readiness and the trusted image, then restart the service and check `/health` again. The sandbox's temporary files live in per-container tmpfs. The runner removes its container at the end of each invocation. If daemon loss interrupted cleanup, use `docker ps -a --filter label=io.codedna.sandbox=1` to identify candidates. Stop admitting work before investigating. Remove only individually verified stale CodeDNA containers. [Uvicorn settings](https://www.uvicorn.org/settings/)

## Build and verify

Run from a clean `raunak` checkout in Bash. If the product owner gave you a specific corrected SHA, use it for `catalog_ref` instead of `origin/sagnik`.

```bash
set -euo pipefail
git fetch origin
catalog_ref=$(git rev-parse origin/sagnik)
verification_dir=$(mktemp -d)
git rev-parse HEAD | tee "$verification_dir/engine-commit.txt"
uname -a > "$verification_dir/worker.txt"
printf '%s\n' "$catalog_ref" > "$verification_dir/catalog-commit.txt"
git archive "$catalog_ref" backend/app/schemas/contracts.py fixtures/problems.json |
  tar -x -C "$verification_dir"
python3 -m venv "$verification_dir/venv"
source "$verification_dir/venv/bin/activate"
cd validation-engine
python -m pip install -r requirements-dev.txt

docker version | tee "$verification_dir/docker-version.txt"
docker context show
docker context inspect --format '{{.Endpoints.docker.Host}}'
docker info --format 'OS={{.OSType}} cgroup={{.CgroupDriver}} memory={{.MemoryLimit}} swap={{.SwapLimit}} cpu_quota={{.CpuCfsQuota}} pids={{.PidsLimit}} security={{json .SecurityOptions}}'
docker build -t codedna-sandbox:local .
export CODEDNA_SANDBOX_IMAGE=$(docker image inspect --format '{{.Id}}' codedna-sandbox:local)
docker image inspect --format '{{.Id}} {{.Os}} {{.Architecture}} {{json .Config.Labels}}' "$CODEDNA_SANDBOX_IMAGE" |
  tee "$verification_dir/sandbox-image.txt"

export CODEDNA_DOCKER_TESTS=1
export CODEDNA_PRODUCT_ROOT="$verification_dir"
export CODEDNA_SHARED_FIXTURES="$verification_dir/fixtures/problems.json"
python -m pytest -q -rsx --junitxml="$verification_dir/pytest.xml" |
  tee "$verification_dir/pytest.log"
python -m app demo maximum-element > "$verification_dir/standalone-max.json"
python -m app benchmark "$CODEDNA_SHARED_FIXTURES" --seed 42 --count 8 --wall-seconds 120 > "$verification_dir/shared-benchmark.json"
printf 'Verification evidence directory: %s\n' "$verification_dir"
```

Check that the daemon reports `OS=linux`, all four resource flags are `true`, and security options contain `name=seccomp,profile=builtin`. The selected endpoint must be local and accessible to the engine process. The image must have the `io.codedna.sandbox.protocol=1` label. On Linux, check a daemon or permission failure with `docker version`, `docker info`, and, for a systemd-managed daemon, `systemctl status docker` and `journalctl -u docker -n 100 --no-pager` when authorized. If `DOCKER_HOST` overrides the context, confirm it names the intended local Unix socket. After starting the API, `curl -fsS http://127.0.0.1:8002/health` should include `"sandbox_ready":true`. If a live test skips, resolve its reported prerequisite and rerun it. The release gate requires the live tests themselves to run and pass.

To verify the authoritative binary-search correction on the same worker, run the following after Sagnik’s catalog change. This compiles and replays both shared inputs through the real sandbox. The command exits if the checked-out catalog still has the legacy reduction.

```bash
python - <<'PY' | tee "$verification_dir/binary-search-replay.json"
import json
import os
from pathlib import Path

from app.engine import Engine
from app.execution import DockerRunner
from app.models import Limits
from app.product_contract import ProductValidationRequest, to_validation_request

catalog = json.loads(Path(os.environ["CODEDNA_SHARED_FIXTURES"]).read_text(encoding="utf-8"))
problem = next(item for item in catalog if item["problem_id"] == "binary-search-boundary")
example = problem["known_counterexamples"][0]
assert example["reduced_input"].split() == ["3", "5", "5", "5", "5"], "Use Sagnik's corrected catalog."
request = ProductValidationRequest(
    problem_id=problem["problem_id"], formal_schema=problem["formal_schema"],
    reference_solution=problem["reference_solution"], candidate_solution=problem["flawed_candidate"],
    minimization_enabled=False, test_count=1,
)
native = to_validation_request(request).model_copy(
    update={"limits": Limits(wall_seconds=60, reduction_seconds=0, reduction_attempts=0)},
)
engine = Engine(DockerRunner())
reports = {label: engine.validate(native, stdin=example[f"{label}_input"])
           for label in ("original", "reduced")}
print(json.dumps({label: report.model_dump(mode="json") for label, report in reports.items()}, indent=2))
for report in reports.values():
    assert report.complete and report.verdict == "verified_failure"
    assert report.cases[0].outcome == "wrong_answer"
reduced = reports["reduced"].cases[0]
assert reduced.reference.stdout.split() == ["0"]
assert reduced.candidate and reduced.candidate.stdout.split() == ["1"]
PY
```

Record the engine and catalog commits, worker OS and architecture, Docker version and image ID, test counts and skip reasons. The JUnit XML uses `failure` or `error` for failing tests, `skipped type="pytest.xfail"` for expected failures, `skipped` for other skips, and neither for passes. Preserve the log and report JSON even if a command fails. Record compared stdout, time to first verified failure, reduction attempts and stop reason, mutant dispositions, and actual timeout, output limit, filesystem, credential, network, and resource control results. The demo and benchmark exit nonzero on incomplete runs. Keep the reports separate from simulated examples.

## Live product compatibility smoke test

For a same-host verification, start the validation service from `validation-engine/` in a separate terminal after the build. Keep it bound to loopback for this smoke test.

```bash
CODEDNA_PRODUCT_WALL_SECONDS=120 python -m app serve --port 8002
```

In another terminal, run from the product checkout with its dependencies installed in an activated venv. Use a temporary SQLite database and disable the validation mock.

```bash
smoke_dir=$(mktemp -d)
DATABASE_URL="sqlite:///$smoke_dir/smoke.db" VALIDATION_ENGINE_URL=http://127.0.0.1:8002 \
  USE_MOCK_VALIDATION=false USE_MOCK_AI=true SERVICE_TIMEOUT_SECONDS=200 \
  python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Back in the verification terminal with `CODEDNA_SHARED_FIXTURES` set, capture the two actual HTTP results:

```bash
python - <<'PY' | tee "$verification_dir/product-smoke.json"
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

def read(url, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    with urlopen(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=210) as response:
        return json.load(response)

engine = "http://127.0.0.1:8002"
backend = "http://127.0.0.1:8000/api/v1"
health = read(f"{engine}/health")
assert health["sandbox_ready"] is True
catalog = json.loads(Path(os.environ["CODEDNA_SHARED_FIXTURES"]).read_text(encoding="utf-8"))
problem = next(item for item in catalog if item["problem_id"] == "max-element-negative")
base = {"problem_id": problem["problem_id"], "test_count": 5, "seed": 42, "ai_analysis_enabled": False}
validation = read(f"{backend}/validation/sessions", {**base, "source_code": problem["flawed_candidate"]})
mutation = read(f"{backend}/test-suites/evaluate", {**base, "mutants": [
    {"mutant_id": "zero-init", "name": "Zero initialization", "source_code": problem["flawed_candidate"]},
]})
print(json.dumps({"health": health, "validation": validation, "mutation": mutation}, indent=2))
for report in (validation, mutation):
    assert report["data_source"] == "real" and report["is_simulated"] is False
assert validation["verdict"] == "verified_failure_found"
assert any(row["verdict"] == "fail" for row in validation["results"])
assert mutation["summary_metrics"]["detected_mutants"] == 1
PY
```

## Soumik’s integration handoff

- Use the [machine-readable AI strategy registry](strategy-compatibility.v1.json), the [human-readable reference](STRATEGIES.md), and the alias map from `GET /capabilities`. Product strategies use empty `parameters` and priority 1 first. Forward case IDs alongside observed outputs for explanations.
- The product API is `POST /api/v1/validate` and `POST /api/v1/evaluate-suite`. The adapter samples at most 2,048 array elements and 32 cases per request. Keep the original catalog constraints visible and report benchmark coverage as sampled.
- For a real product smoke test, start the engine with `CODEDNA_PRODUCT_WALL_SECONDS=120 python -m app serve`. For a backend on the same host, set `VALIDATION_ENGINE_URL=http://127.0.0.1:8002`, `USE_MOCK_VALIDATION=false`, and `SERVICE_TIMEOUT_SECONDS=200`. Submit a curated flawed solution and its mutant set through both product modes. Confirm positive evidence has `data_source=real` and `is_simulated=false`, and that the observed input matches the displayed outputs.
- Mark the gate complete only when actual sandboxed tests, standalone evidence, and the real product smoke test have passed. Record and review the corrected catalog mismatch before retiring the legacy expected failure.
- See the [benchmark protocol](BENCHMARK_PROTOCOL.md) for the four-arm evaluation and [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) for the consolidated system overview.
