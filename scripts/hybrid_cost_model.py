"""Hybrid Azure-Primary PAYG Cost Model using Verified Engine Invocation Counts & Pricing (M3).

Derives exact sandbox invocation counts directly from `validation-engine/app/engine.py`:
  - Programmer Mode (no early-stop assumed):
      2 compiles (ref + cand) + 2*N validation runs + 2*R reduction runs
      At default N=20, R=12: 42 invocations before reduction, 66 with reduction.
  - Problem Setter Mode (M mutants, N tests, no early-stop):
      (1 + M) compiles + N reference runs + (M * N) mutant runs
      At default M=6, N=12: 7 compiles + 12 ref + 72 mutant = 91 invocations.
  - Startup/cleanup billed at full hard `1.0` vCPU ceiling (matching Modal hard `(1.0, 1.0)` tuple),
    plus 10% retry/timeout/cleanup overhead.

Separates distinct provider allowance regimes cleanly:
  - Modal Starter ($30/mo recurring credit; $0.00003942/core-s, $0.00000667/GiB-s)
  - Neon Free (100 CU-h, 1 GB storage, 5 GB egress) vs Neon Launch ($0.106/CU-h, $0.35/GB-mo)
  - Upstash QStash (1,000 msg/day daily cap — NOT freely interchangeable 30,000/month!)
  - Cloudflare R2 (storage + Class A/B operations for upload, verify-download, list, delete)
  - Azure Container Apps Consumption + 18% GST + contingency

IMPORTANT: This model is an engineering estimate, NOT a guaranteed ₹500/month ceiling.
External provider pricing, free-credit sharing, FX rates, taxes, and bursty traffic can
exceed estimates unless external provider-side hard spending caps are enforced.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.cost_estimator import GST_RATE, PLANNED_CEILING_INR, TOTAL_CEILING_INR

USD_TO_INR = 85.0

# Verified Modal Sandbox rates (modal.com/pricing, non-preemptible 3x)
MODAL_SB_CPU_USD_PER_SEC = 0.00003942
MODAL_SB_MEM_USD_PER_GIB_SEC = 0.00000667
MODAL_RECURRING_FREE_USD = 30.00

# Azure Container Apps Consumption (Central India)
ACA_FREE_VCPU_SEC = 180_000.0
ACA_FREE_GIB_SEC = 360_000.0
ACA_OVERAGE_VCPU_INR = 0.0020
ACA_OVERAGE_GIB_INR = 0.0003

# Neon Postgres: Free plan vs Launch paid plan (neon.com/pricing)
NEON_FREE_CU_HOURS = 100.0
NEON_FREE_STORAGE_GB = 1.0
NEON_FREE_EGRESS_GB = 5.0
NEON_LAUNCH_CU_HOUR_USD = 0.106
NEON_LAUNCH_STORAGE_GB_USD = 0.35

# Upstash QStash (upstash.com/pricing/qstash): 1,000/day free cap (daily, NOT monthly pool)
QSTASH_FREE_MSG_PER_DAY = 1_000
QSTASH_PAID_USD_PER_100K = 1.00

# Cloudflare R2 (developers.cloudflare.com/r2/pricing/): storage + Class A/B operations
R2_BACKUP_GB = 0.50
R2_PAID_GB_USD = 0.0185
R2_CLASS_A_USD_PER_1M = 4.50
R2_CLASS_B_USD_PER_1M = 0.36


def _modal_sandbox_cost_usd_per_submission(
    mode: str,
    *,
    test_count: int | None = None,
    reduction_steps: int = 12,
    mutant_count: int = 6,
    startup_cleanup_sec: float = 0.5,
    retry_overhead_factor: float = 1.10,
) -> dict[str, float]:
    """Parameterized per-submission Modal Sandbox compute derived from `engine.py`."""
    if mode == "programmer":
        n_tests = 20 if test_count is None else max(1, int(test_count))
        n_red = max(0, int(reduction_steps))
        compiles = 2
        val_runs = 2 * n_tests
        red_runs = 2 * n_red
        runs = val_runs + red_runs
        invocations = compiles + runs  # 42 before reduction, 66 with R=12
        # Hard (1.0, 1.0) vCPU for every second including startup/cleanup
        compile_sec = compiles * (5.0 + startup_cleanup_sec)
        run_sec = val_runs * (1.0 + startup_cleanup_sec) + red_runs * (0.8 + startup_cleanup_sec)
        core_sec = (compile_sec + run_sec) * 1.0
        gib_sec = compile_sec * 0.5 + run_sec * 0.125
    elif mode == "problem_setter":
        n_tests = 12 if test_count is None else max(1, int(test_count))
        m_mutants = max(1, int(mutant_count))
        compiles = 1 + m_mutants  # 7 for M=6
        ref_runs = n_tests  # 12
        mut_runs = m_mutants * n_tests  # 72 (no early stop)
        runs = ref_runs + mut_runs
        invocations = compiles + runs  # 91 for M=6, N=12
        compile_sec = compiles * (5.0 + startup_cleanup_sec)
        run_sec = runs * (1.0 + startup_cleanup_sec)
        core_sec = (compile_sec + run_sec) * 1.0
        gib_sec = compile_sec * 0.5 + run_sec * 0.125
    else:
        raise ValueError(f"Unknown mode: {mode}")

    core_sec *= retry_overhead_factor
    gib_sec *= retry_overhead_factor
    raw_usd = core_sec * MODAL_SB_CPU_USD_PER_SEC + gib_sec * MODAL_SB_MEM_USD_PER_GIB_SEC
    return {
        "sandbox_invocations": invocations,
        "compiles": compiles,
        "runs": runs,
        "core_sec": round(core_sec, 2),
        "gib_sec": round(gib_sec, 2),
        "raw_usd": round(raw_usd, 6),
    }


@dataclass(frozen=True)
class HybridCostRow:
    submissions_mo: int
    workload_profile: str  # programmer_only | problem_setter_only | blended_80_20
    modal_invocations_mo: int
    modal_raw_usd: float
    neon_cu_hours: float
    neon_fits_free_plan: bool
    qstash_messages_mo: int
    qstash_peak_day_messages: int
    qstash_daily_free_limit_exceeded: bool
    r2_monthly_ops_cost_usd: float
    aca_overage_ex_gst_inr: float
    current_free_tier_incl_gst_inr: float
    half_allowance_incl_gst_inr: float
    zero_free_allowance_incl_gst_inr: float
    meets_450_current: bool
    meets_500_current: bool
    meets_500_zero_free: bool
    guaranteed_under_500_inr: bool


def evaluate_hybrid_workload(
    submissions_mo: int,
    *,
    workload_profile: str = "blended_80_20",
    include_ai_cap: bool = False,
    peak_day_share: float = 0.15,
    test_count_programmer: int = 20,
    reduction_steps: int = 12,
    test_count_setter: int = 12,
    mutant_count: int = 6,
) -> HybridCostRow:
    prog = _modal_sandbox_cost_usd_per_submission(
        "programmer", test_count=test_count_programmer, reduction_steps=reduction_steps
    )
    ps = _modal_sandbox_cost_usd_per_submission(
        "problem_setter", test_count=test_count_setter, mutant_count=mutant_count
    )

    if workload_profile == "programmer_only":
        prog_n, ps_n = submissions_mo, 0
    elif workload_profile == "problem_setter_only":
        prog_n, ps_n = 0, submissions_mo
    else:
        ps_n = int(round(submissions_mo * 0.20))
        prog_n = submissions_mo - ps_n

    modal_invocations_mo = int(prog_n * prog["sandbox_invocations"] + ps_n * ps["sandbox_invocations"])
    modal_raw_usd = round(prog_n * prog["raw_usd"] + ps_n * ps["raw_usd"], 4)

    # Neon CU-hours (event-driven, no idle DB polling; nightly pg_dump ~0.3 CU-hr/mo)
    neon_cu_hours = round(0.30 + (submissions_mo * (4.0 / 60.0) * 0.25 * 0.7), 2) if submissions_mo > 0 else 0.30
    neon_fits_free = neon_cu_hours <= NEON_FREE_CU_HOURS

    # QStash messages: 1 dispatch + 0.15 retry per submission + 30/mo housekeeping; check DAILY burst limit
    qstash_messages = int(round(submissions_mo * 1.15)) + 30
    qstash_peak_day = int(round(submissions_mo * peak_day_share * 1.15)) + 1 if submissions_mo > 0 else 1
    qstash_daily_exceeded = qstash_peak_day > QSTASH_FREE_MSG_PER_DAY

    # Cloudflare R2 operations: 30 backups/mo * (2 Put + 1 List + 2 Delete = 5 Class A; 2 Get verify = 2 Class B)
    r2_class_a_ops = 30 * 5
    r2_class_b_ops = 30 * 2
    r2_ops_usd = round(
        (r2_class_a_ops / 1_000_000.0) * R2_CLASS_A_USD_PER_1M
        + (r2_class_b_ops / 1_000_000.0) * R2_CLASS_B_USD_PER_1M,
        6,
    )

    # ACA Consumption (backend + internal AI + Modal ACA Job consumer, 0.5 vCPU + 1 GiB, ~150s active/sub)
    aca_vcpu_sec = submissions_mo * 150.0 * 0.5
    aca_gib_sec = submissions_mo * 150.0 * 1.0
    aca_over_inr = round(
        max(0.0, aca_vcpu_sec - ACA_FREE_VCPU_SEC) * ACA_OVERAGE_VCPU_INR
        + max(0.0, aca_gib_sec - ACA_FREE_GIB_SEC) * ACA_OVERAGE_GIB_INR,
        2,
    )
    aca_zero_free_inr = round(
        aca_vcpu_sec * ACA_OVERAGE_VCPU_INR + aca_gib_sec * ACA_OVERAGE_GIB_INR,
        2,
    )

    ai_ex_gst_inr = 21.0 if include_ai_cap else 0.0

    # Regime 1: Current recurring free allowances (Neon Free vs Launch separated cleanly)
    modal_cur_usd = max(0.0, modal_raw_usd - MODAL_RECURRING_FREE_USD)
    neon_cur_usd = 0.0 if neon_fits_free else (neon_cu_hours * NEON_LAUNCH_CU_HOUR_USD + 0.2 * NEON_LAUNCH_STORAGE_GB_USD)
    # If peak day exceeds 1,000/day free cap, model paid QStash tier for monthly messages
    qstash_cur_usd = ((qstash_messages / 100_000.0) * QSTASH_PAID_USD_PER_100K) if qstash_daily_exceeded else 0.0
    cur_ex_gst_inr = (modal_cur_usd + neon_cur_usd + qstash_cur_usd) * USD_TO_INR + aca_over_inr + ai_ex_gst_inr
    cur_incl_gst = round(cur_ex_gst_inr * (1.0 + GST_RATE), 2)

    # Regime 2: 50% allowance reduction ($15 Modal, 50 CU-h Neon, 90k ACA vCPU-s, 500/day QStash)
    modal_half_usd = max(0.0, modal_raw_usd - (MODAL_RECURRING_FREE_USD * 0.5))
    neon_half_usd = 0.0 if neon_cu_hours <= (NEON_FREE_CU_HOURS * 0.5) else (neon_cu_hours * NEON_LAUNCH_CU_HOUR_USD)
    qstash_half_usd = (
        ((qstash_messages / 100_000.0) * QSTASH_PAID_USD_PER_100K)
        if qstash_peak_day > (QSTASH_FREE_MSG_PER_DAY * 0.5)
        else 0.0
    )
    aca_half_inr = round(
        max(0.0, aca_vcpu_sec - (ACA_FREE_VCPU_SEC * 0.5)) * ACA_OVERAGE_VCPU_INR
        + max(0.0, aca_gib_sec - (ACA_FREE_GIB_SEC * 0.5)) * ACA_OVERAGE_GIB_INR,
        2,
    )
    half_ex_gst_inr = (modal_half_usd + neon_half_usd + qstash_half_usd) * USD_TO_INR + aca_half_inr + ai_ex_gst_inr
    half_incl_gst = round(half_ex_gst_inr * (1.0 + GST_RATE), 2)

    # Regime 3: Zero free allowances (full pay-as-you-go for every component, Neon Launch + R2 storage & ops)
    neon_full_usd = neon_cu_hours * NEON_LAUNCH_CU_HOUR_USD + (0.2 * NEON_LAUNCH_STORAGE_GB_USD)
    qstash_full_usd = (qstash_messages / 100_000.0) * QSTASH_PAID_USD_PER_100K
    r2_full_usd = R2_BACKUP_GB * R2_PAID_GB_USD + r2_ops_usd
    zero_ex_gst_inr = (
        (modal_raw_usd + neon_full_usd + qstash_full_usd + r2_full_usd) * USD_TO_INR
        + aca_zero_free_inr
        + ai_ex_gst_inr
    )
    zero_incl_gst = round(zero_ex_gst_inr * (1.0 + GST_RATE), 2)

    return HybridCostRow(
        submissions_mo=submissions_mo,
        workload_profile=workload_profile,
        modal_invocations_mo=modal_invocations_mo,
        modal_raw_usd=modal_raw_usd,
        neon_cu_hours=neon_cu_hours,
        neon_fits_free_plan=neon_fits_free,
        qstash_messages_mo=qstash_messages,
        qstash_peak_day_messages=qstash_peak_day,
        qstash_daily_free_limit_exceeded=qstash_daily_exceeded,
        r2_monthly_ops_cost_usd=r2_ops_usd,
        aca_overage_ex_gst_inr=aca_over_inr,
        current_free_tier_incl_gst_inr=cur_incl_gst,
        half_allowance_incl_gst_inr=half_incl_gst,
        zero_free_allowance_incl_gst_inr=zero_incl_gst,
        meets_450_current=cur_incl_gst <= PLANNED_CEILING_INR,
        meets_500_current=cur_incl_gst <= TOTAL_CEILING_INR,
        meets_500_zero_free=zero_incl_gst <= TOTAL_CEILING_INR,
        guaranteed_under_500_inr=False,  # External pricing, FX, taxes & bursts prevent an absolute guarantee
    )


def build_full_hybrid_report() -> dict:
    tiers = (0, 100, 500, 1000, 5000)
    return {
        "disclaimer": (
            "Estimates derived from validation-engine invocation counts (66 Programmer @ N=20/R=12; "
            "91 Problem Setter @ M=6/N=12). Not a guaranteed ₹500/month ceiling without provider-side hard caps."
        ),
        "per_submission_modal_sandbox": {
            "programmer": _modal_sandbox_cost_usd_per_submission("programmer"),
            "problem_setter": _modal_sandbox_cost_usd_per_submission("problem_setter"),
        },
        "programmer_only": [asdict(evaluate_hybrid_workload(n, workload_profile="programmer_only")) for n in tiers],
        "problem_setter_only": [asdict(evaluate_hybrid_workload(n, workload_profile="problem_setter_only")) for n in tiers],
        "blended_80_20": [asdict(evaluate_hybrid_workload(n, workload_profile="blended_80_20")) for n in tiers],
    }


if __name__ == "__main__":
    print(json.dumps(build_full_hybrid_report(), indent=2))
