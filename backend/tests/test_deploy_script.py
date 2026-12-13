"""Failure-injection tests for scripts/deploy_release.sh (deployment & rollback integrity)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy_release.sh"


def _find_bash() -> str | None:
    candidates = (
        (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe", shutil.which("bash"))
        if os.name == "nt"
        else (shutil.which("bash"), "/bin/bash", "/usr/bin/bash")
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _write_shim(bin_dir: Path, name: str, body: str) -> None:
    p = bin_dir / name
    p.write_text("#!/usr/bin/env bash\n" + body.lstrip("\n"), encoding="utf-8", newline="\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def _run_deploy(
    tmp_path: Path,
    *,
    fail_pull_ref: str = "",
    fail_compose_tag: str = "",
    fail_problems_check: bool = False,
    fail_rollback_health: bool = False,
    rollback_tag: str = "sha-000000000001",
    use_local_snapshot_only: bool = False,
) -> subprocess.CompletedProcess[str]:
    bash = _find_bash()
    if not bash:
        pytest.skip("bash not available on host")

    bin_dir = tmp_path / "shims"
    bin_dir.mkdir()
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    releases_dir = tmp_path / "releases"
    # Pre-create release dirs so script doesn't need real python venv creation
    for tag in ("sha-aaaaaaaaaaaa", "sha-000000000001"):
        (releases_dir / tag / "validation-engine").mkdir(parents=True)
    log_file = tmp_path / "shim.log"
    state_file = tmp_path / "deployed_tag.txt"
    state_file.write_text("initial", encoding="utf-8")

    _write_shim(
        bin_dir,
        "docker",
        f"""
echo "docker $*" >> "{log_file.as_posix()}"
case "$1" in
  ps) echo "abc123" ;;
  exec) cat >/dev/null || true ;;
  cp) touch "$3" ;;
  inspect) echo "sha256:previmage123" ;;
  image) echo "sha256:sandboxid123" ;;
  login) cat >/dev/null ;;
  pull)
    if [ -n "{fail_pull_ref}" ] && [ "$2" = "{fail_pull_ref}" ]; then
      echo "Simulated pull failure for $2" >&2
      exit 1
    fi
    ;;
  compose)
    echo "${{CODEDNA_IMAGE_TAG}}" > "{state_file.as_posix()}"
    if [ -n "{fail_compose_tag}" ] && [ "${{CODEDNA_IMAGE_TAG}}" = "{fail_compose_tag}" ]; then
      echo "Simulated compose up failure for ${{CODEDNA_IMAGE_TAG}}" >&2
      exit 1
    fi
    ;;
esac
exit 0
""",
    )

    _write_shim(
        bin_dir,
        "systemctl",
        f"""
echo "systemctl $*" >> "{log_file.as_posix()}"
exit 0
""",
    )

    _write_shim(
        bin_dir,
        "git",
        f"""
echo "git $*" >> "{log_file.as_posix()}"
if echo "$*" | grep -q "rev-parse HEAD"; then
  echo "prevsha123456"
fi
exit 0
""",
    )

    _write_shim(
        bin_dir,
        "curl",
        f"""
URL="${{@: -1}}"
CUR_TAG=$(cat "{state_file.as_posix()}")
if echo "$URL" | grep -q "/api/v1/services/status"; then
  if [ "{str(fail_rollback_health).lower()}" = "true" ] && [ "$CUR_TAG" != "sha-aaaaaaaaaaaa" ]; then
    echo '{{"database":{{"status":"down"}}}}'
  else
    echo '{{"database":{{"status":"ok"}},"ai_service":{{"status":"ok"}},"validation_engine":{{"sandbox_ready":true}}}}'
  fi
elif echo "$URL" | grep -q "/api/v1/problems"; then
  if [ "{str(fail_problems_check).lower()}" = "true" ] && [ "$CUR_TAG" = "sha-aaaaaaaaaaaa" ]; then
    echo '{{"problems":[]}}'
  else
    echo '{{"problems":[{{"problem_id":"max-element-negative"}}]}}'
  fi
else
  echo "OK"
fi
exit 0
""",
    )

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir.as_posix()}:{env.get('PATH', '')}" if os.name != "nt" else f"{bin_dir};{env.get('PATH', '')}",
            "REPO_DIR": repo_dir.as_posix(),
            "RELEASES_DIR": releases_dir.as_posix(),
            "CURRENT_WORKER": (tmp_path / "current-worker").as_posix(),
            "WORKER_ENV": (tmp_path / "worker.env").as_posix(),
            "BACKUP_DIR": (tmp_path / "backups").as_posix(),
            "SNAPSHOT_FILE": (tmp_path / "snapshot.env").as_posix(),
            "HEALTH_POLL_ATTEMPTS": "2",
            "HEALTH_POLL_INTERVAL": "0",
            "PYTHON_BIN": Path(sys.executable).as_posix(),
            "IMAGE_TAG": "sha-aaaaaaaaaaaa",
            "TARGET_SHA": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "TARGET_FE_REF": "ghcr.io/o/fe@sha256:targetfe",
            "TARGET_BE_REF": "ghcr.io/o/be@sha256:targetbe",
            "TARGET_AI_REF": "ghcr.io/o/ai@sha256:targetai",
            "TARGET_SB_REF": "ghcr.io/o/sb@sha256:targetsb",
            "GHCR_OWNER": "soumik2441139",
            "GHCR_TOKEN": "dummy-token",
            "ROLLBACK_TAG": "" if use_local_snapshot_only else rollback_tag,
            "RB_SHA": "" if use_local_snapshot_only else "0000000000010000000000000000000000000001",
            "RB_FE_REF": "" if use_local_snapshot_only else "ghcr.io/o/fe@sha256:rbfe",
            "RB_BE_REF": "" if use_local_snapshot_only else "ghcr.io/o/be@sha256:rbbe",
            "RB_AI_REF": "" if use_local_snapshot_only else "ghcr.io/o/ai@sha256:rbai",
            "RB_SB_REF": "" if use_local_snapshot_only else "ghcr.io/o/sb@sha256:rbsb",
        }
    )

    shim_posix = bin_dir.as_posix()
    if os.name == "nt" and len(shim_posix) >= 2 and shim_posix[1] == ":":
        shim_posix = f"/{shim_posix[0].lower()}{shim_posix[2:]}"
    cmd = [bash, "-c", f'export PATH="{shim_posix}:$PATH"; exec bash "{DEPLOY_SCRIPT.as_posix()}"']
    return subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_deploy_happy_path_succeeds(tmp_path: Path):
    res = _run_deploy(tmp_path)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "Deployment succeeded and verified" in res.stdout


def test_deploy_pull_failure_inside_function_triggers_err_trap_and_rollback(tmp_path: Path):
    """ERR trap must be inherited inside deploy_manifest (set -E) and recover to rollback tag."""
    res = _run_deploy(tmp_path, fail_pull_ref="ghcr.io/o/be@sha256:targetbe")
    assert res.returncode == 1, res.stderr + res.stdout
    assert "RECOVERY_SUCCEEDED" in res.stderr
    assert (tmp_path / "deployed_tag.txt").read_text(encoding="utf-8").strip() == "sha-000000000001"


def test_verify_health_problems_check_failure_cannot_produce_false_success(tmp_path: Path):
    """Failing /api/v1/problems inside `if ! verify_health` must NOT fall through to return 0."""
    res = _run_deploy(tmp_path, fail_problems_check=True)
    assert res.returncode == 1, res.stderr + res.stdout
    assert "Deployment succeeded" not in res.stdout
    assert "RECOVERY_SUCCEEDED" in res.stderr


def test_rollback_failure_is_not_suppressed_and_exits_critical_2(tmp_path: Path):
    """Rollback failure must NEVER be swallowed by `|| true`; must exit with critical code 2."""
    res = _run_deploy(
        tmp_path,
        fail_compose_tag="sha-aaaaaaaaaaaa",
        fail_rollback_health=True,
    )
    assert res.returncode == 2, res.stderr + res.stdout
    assert "CRITICAL: Rollback failed" in res.stderr


def test_first_release_local_snapshot_rollback_when_no_ghcr_rollback_tag(tmp_path: Path):
    """When ROLLBACK_TAG is empty, compose failure must restore local snapshot images and exit 1."""
    res = _run_deploy(
        tmp_path,
        fail_compose_tag="sha-aaaaaaaaaaaa",
        use_local_snapshot_only=True,
    )
    assert res.returncode == 1, res.stderr + res.stdout
    assert "First-release rollback" in res.stdout
    assert "RECOVERY_SUCCEEDED" in res.stderr
    assert (tmp_path / "deployed_tag.txt").read_text(encoding="utf-8").strip() == "rollback"
