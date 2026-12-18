"""Real Full-Stack Cross-Service Integration & Downstream Strategy Effectiveness Runner.

Runs ZERO mocks:
  - Real AI Service (deterministic mode, $0 API cost)
  - Real Validation Engine (real Linux Docker C++17 sandbox)
  - Real Application Backend + real SQLite DB
Verifies:
  1. End-to-end Programmer Mode (max-element-negative & binary-search-boundary)
  2. End-to-end Problem Setter Mode (including fixed non-equivalent `m_miss_last` mutant + 10-mutant cap)
  3. Real downstream comparative evaluation: random-only vs AI-targeted strategies under identical budget/seed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]


def _wait_ready(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Service at {url} did not become ready within {timeout}s")


def main() -> int:
    sandbox_image = os.environ.get("CODEDNA_SANDBOX_IMAGE", "codedna-sandbox:local")
    procs: list[subprocess.Popen[str]] = []

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "fullstack.db"
        env_base = os.environ.copy()

        # 1. Start real AI Service (deterministic mode — $0 cost)
        ai_env = {
            **env_base,
            "AI_ENABLED": "false",
            "USE_MOCK_AI": "false",
            "AI_BUDGET_STATE_PATH": str(Path(tmp) / "ai_budget.json"),
        }
        procs.append(
            subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "18001"],
                cwd=str(REPO_ROOT / "ai-service"),
                env=ai_env,
            )
        )

        # 2. Start real Validation Engine (real Docker C++17 sandbox)
        ve_env = {
            **env_base,
            # Match the existing production worker configuration. The 12-second
            # development default exhausts reference execution before mutation.
            "CODEDNA_PRODUCT_WALL_SECONDS": "120",
            "CODEDNA_SANDBOX_IMAGE": sandbox_image,
            "CODEDNA_PRODUCT_ROOT": str(REPO_ROOT),
            "CODEDNA_SHARED_FIXTURES": str(REPO_ROOT / "fixtures" / "problems.json"),
        }
        procs.append(
            subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "18002"],
                cwd=str(REPO_ROOT / "validation-engine"),
                env=ve_env,
            )
        )

        # 3. Start real Backend pointing at both real services + isolated SQLite DB
        be_env = {
            **env_base,
            "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
            "USE_MOCK_AI": "false",
            "USE_MOCK_VALIDATION": "false",
            "AI_SERVICE_URL": "http://127.0.0.1:18001",
            "VALIDATION_ENGINE_URL": "http://127.0.0.1:18002",
            "SERVICE_TIMEOUT_SECONDS": "150",
            "COOKIE_SECURE": "false",
            "ALLOW_ANONYMOUS_DEMO": "true",  # isolated legacy local fixture only
            "RATE_LIMIT_ENABLED": "false",
            "PYTHONPATH": str(REPO_ROOT),
        }
        procs.append(
            subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", "18000"],
                cwd=str(REPO_ROOT),
                env=be_env,
            )
        )

        try:
            _wait_ready("http://127.0.0.1:18001/health")
            _wait_ready("http://127.0.0.1:18002/health")
            _wait_ready("http://127.0.0.1:18000/api/v1/capabilities")

            with httpx.Client(base_url="http://127.0.0.1:18000", timeout=180.0) as client:
                # Verify real service connectivity & sandbox readiness
                st = client.get("/api/v1/services/status").json()
                assert st["ai_service"]["status"] in {"ok", "disabled"}, st
                assert st["ai_service"]["service_available"] is True, st
                assert st["ai_service"]["is_simulated"] is False, st
                assert st["validation_engine"]["sandbox_ready"] is True, st
                assert st["validation_engine"]["is_simulated"] is False, st

                # Register real user
                r_reg = client.post(
                    "/api/v1/auth/register",
                    json={"email": "fullstack@example.com", "display_name": "Full Stack", "password": "StrongPass!123"},
                )
                assert r_reg.status_code == 201, r_reg.text

                problems = {p["problem_id"]: p for p in client.get("/api/v1/problems").json()}

                # 1. Real Programmer Mode on max-element-negative & binary-search-boundary
                for pid in ("max-element-negative", "binary-search-boundary"):
                    r_val = client.post(
                        "/api/v1/validation/sessions",
                        json={
                            "problem_id": pid,
                            "source_code": problems[pid]["flawed_candidate"],
                            "test_count": 12,
                            "seed": 42,
                            "ai_analysis_enabled": True,
                            "minimization_enabled": True,
                            "mistake_prioritization_enabled": False,
                        },
                    )
                    assert r_val.status_code == 201, r_val.text
                    body = r_val.json()
                    assert body["is_simulated"] is False, body
                    assert body["verdict"] == "verified_failure_found", body
                    assert body["explanation"] is not None, body
                    assert "not proof of root cause" in (body["explanation"].get("inferred_assumption") or "").lower(), body

                # 2. Real Problem Setter Mode on binary-search-boundary: BOTH m_any_occurrence AND fixed m_miss_last MUST be killed!
                bs_mutants = problems["binary-search-boundary"]["extra_mutants"]
                r_ps = client.post(
                    "/api/v1/test-suites/evaluate",
                    json={
                        "problem_id": "binary-search-boundary",
                        "mutants": bs_mutants,
                        "test_count": 12,
                        "seed": 42,
                        "ai_analysis_enabled": True,
                    },
                )
                assert r_ps.status_code == 201, r_ps.text
                ps_body = r_ps.json()
                mrep = ps_body["mutation_report"]
                assert mrep["is_simulated"] is False, mrep
                assert mrep["complete"] is True, mrep
                assert mrep["inconclusive_mutants"] == 0, mrep
                assert mrep["detected_mutants"] == 2, f"Expected both mutants killed (incl. fixed m_miss_last): {mrep}"
                assert mrep["surviving_mutants"] == 0, mrep

                # Verify authoritative 10-mutant cap enforced by backend (11 mutants -> 422)
                r_cap = client.post(
                    "/api/v1/test-suites/evaluate",
                    json={
                        "problem_id": "max-element-negative",
                        "mutants": [
                            {
                                "mutant_id": f"m_{i}",
                                "name": f"M{i}",
                                "category": "unclassified_failure",
                                "source_code": "int main(){return 0;}",
                            }
                            for i in range(11)
                        ],
                        "test_count": 5,
                        "seed": 42,
                    },
                )
                assert r_cap.status_code == 422, r_cap.text

                # 3. Downstream Strategy Effectiveness Comparison (Random-only vs AI-targeted, budget=10, seed=42)
                comparison = []
                for pid, prob in problems.items():
                    r_rand = client.post(
                        "/api/v1/validation/sessions",
                        json={
                            "problem_id": pid,
                            "source_code": prob["flawed_candidate"],
                            "test_count": 10,
                            "seed": 42,
                            "selected_strategies": ["random-valid"],
                            "ai_analysis_enabled": False,
                            "minimization_enabled": False,
                            "mistake_prioritization_enabled": False,
                        },
                    )
                    r_ai = client.post(
                        "/api/v1/validation/sessions",
                        json={
                            "problem_id": pid,
                            "source_code": prob["flawed_candidate"],
                            "test_count": 10,
                            "seed": 42,
                            "ai_analysis_enabled": True,
                            "minimization_enabled": False,
                            "mistake_prioritization_enabled": False,
                        },
                    )
                    assert r_rand.status_code == 201 and r_ai.status_code == 201
                    comparison.append(
                        {
                            "problem_id": pid,
                            "random_only_verdict": r_rand.json()["verdict"],
                            "deterministic_ai_verdict": r_ai.json()["verdict"],
                            "llm_assisted_verdict": "unavailable_no_live_key",
                            "hybrid_verdict": "unavailable_no_live_key",
                        }
                    )

                print("=== FULL-STACK REAL INTEGRATION PASSED ===")
                print(json.dumps({"four_mode_downstream_comparison_budget_10_seed_42": comparison}, indent=2))
            return 0
        finally:
            for p in procs:
                p.terminate()
            for p in procs:
                try:
                    p.wait(timeout=5)
                except Exception:
                    p.kill()
                    p.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
