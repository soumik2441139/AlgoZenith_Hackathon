"""Event-Driven Pay-As-You-Go Workload & Runtime Cost Model (Central India, INR, 2026-12-14).

Models:
  1. 5 submission workload scenarios: 0 (Idle), 100 (Dev), 500 (Early), 1,000 (Growing), 5,000 (Heavy)
  2. 5 explicit worker VM runtime tiers: 10h, 30h, 55h, 70h, 100h/month
  3. Idle warm-window sensitivity: 2 min, 5 min, 10 min
  4. Both Promotional (Months 1-12 Azure for Students) and Post-Promotional (Month 13+) costs
     for PostgreSQL Flexible Server B1ms vs Azure SQL Database Free Offer.

Pricing Source: https://prices.azure.com/api/retail/prices?currencyCode=INR (Central India, 2026-12-14).
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.cost_estimator import GST_RATE, PLANNED_CEILING_INR, PRICES_INR, TOTAL_CEILING_INR

# Conservative timing assumptions per submission & burst session
VM_BOOT_SECONDS = 50.0          # Azure VM boot + Docker + sandbox_ready check
EXEC_SECONDS_PER_SUB = 25.0     # Compile + differential validation + reduction average
SUBS_PER_USER_SESSION = 4.0     # Typical user submits ~4 times per active session
ACA_FREE_VCPU_SEC = 180_000.0   # Shared across backend + ai-service + watchdog job per month
ACA_FREE_GIB_SEC = 360_000.0
ACA_OVERAGE_VCPU_INR = 0.0020   # Approximate INR per vCPU-second above free grant
ACA_OVERAGE_GIB_INR = 0.0003    # Verified INR per GiB-second (prices.azure.com)
# Newly required controller / storage / networking line items (Central India, INR ex-GST)
WATCHDOG_RUNS_PER_MONTH = 8640  # */5 * * * * (12 runs/hr * 24 * 30)
WATCHDOG_VCPU_SEC_MO = WATCHDOG_RUNS_PER_MONTH * 2.0 * 0.25   # 4,320 vCPU-s/mo
WATCHDOG_GIB_SEC_MO = WATCHDOG_RUNS_PER_MONTH * 2.0 * 0.50    # 8,640 GiB-s/mo
AZURE_FILES_STATE_MO_INR = 12.00   # Standard_LRS 2x 1 GiB Azure Files shares (ai-budget + watchdog-state)
NAT_GATEWAY_MO_INR = 3285.00       # Azure NAT Gateway (730h * ~₹4.50/hr) if new VNet disables default outbound
EPHEMERAL_PIP_HR_INR = 0.4645      # Standard PIP billed ONLY while worker VM is running if ephemeral attach used


@dataclass(frozen=True)
class WorkloadEstimate:
    scenario: str
    monthly_submissions: int
    idle_window_minutes: int
    estimated_billable_vm_hours: float
    worker_sku: str
    worker_compute_ex_gst_inr: float
    worker_disk_ex_gst_inr: float
    state_storage_ex_gst_inr: float
    aca_overage_ex_gst_inr: float
    db_post_promo_pg_ex_gst_inr: float
    db_post_promo_azsql_ex_gst_inr: float
    ai_ex_gst_inr: float
    student_12m_incl_gst_inr: float
    post_promo_pg_incl_gst_inr: float
    post_promo_azsql_incl_gst_inr: float
    post_promo_azsql_with_ephemeral_pip_incl_gst_inr: float
    post_promo_azsql_with_nat_gw_incl_gst_inr: float
    meets_450_student_12m: bool
    meets_450_post_promo_azsql: bool
    meets_500_post_promo_azsql: bool


def estimate_billable_vm_hours(monthly_submissions: int, idle_window_minutes: int = 5) -> float:
    """Estimate total billable VM runtime including boot overhead, active execution, and warm idle tail."""
    if monthly_submissions <= 0:
        return 0.0
    sessions = max(1.0, monthly_submissions / SUBS_PER_USER_SESSION)
    boot_sec = sessions * VM_BOOT_SECONDS
    active_sec = monthly_submissions * EXEC_SECONDS_PER_SUB
    idle_sec = sessions * (idle_window_minutes * 60.0)
    return round((boot_sec + active_sec + idle_sec) / 3600.0, 2)


def _aca_overage_ex_gst(monthly_submissions: int) -> float:
    """Estimate ACA overage beyond shared free grant (180k vCPU-s, 360k GiB-s) for backend + AI + 5-min watchdog job."""
    active_sec = monthly_submissions * 180.0
    vcpu_sec = active_sec * 0.5 + WATCHDOG_VCPU_SEC_MO
    gib_sec = active_sec * 1.0 + WATCHDOG_GIB_SEC_MO
    over_vcpu = max(0.0, vcpu_sec - ACA_FREE_VCPU_SEC) * ACA_OVERAGE_VCPU_INR
    over_gib = max(0.0, gib_sec - ACA_FREE_GIB_SEC) * ACA_OVERAGE_GIB_INR
    return round(over_vcpu + over_gib, 2)


def build_workload_scenarios(
    *,
    worker_sku: str = "Standard_B2ats_v2",
    idle_window_minutes: int = 5,
) -> list[WorkloadEstimate]:
    vm_rate = PRICES_INR["vm_b2ats_v2_hr"] if worker_sku == "Standard_B2ats_v2" else PRICES_INR["vm_b1ms_hr"]
    disk_mo = round(PRICES_INR["disk_s4_32gb_mo"], 2)
    pg_mo = round(PRICES_INR["pg_b1ms_hr"] * 730 + PRICES_INR["pg_32gb_storage_mo"], 2)
    state_mo = AZURE_FILES_STATE_MO_INR

    scenarios = [
        ("Idle", 0, 0.0),
        ("Development", 100, 5.0),
        ("Early users", 500, 15.0),
        ("Growing usage", 1000, 21.0),
        ("Heavy usage", 5000, 21.0),  # App-capped at $0.25/mo; excess uses deterministic fallback
    ]
    results: list[WorkloadEstimate] = []
    for name, subs, ai_inr in scenarios:
        hrs = estimate_billable_vm_hours(subs, idle_window_minutes=idle_window_minutes)
        comp_post = round(hrs * vm_rate, 2)
        comp_12m = 0.0 if (worker_sku == "Standard_B2ats_v2" and hrs <= 750.0) else comp_post
        aca_over = _aca_overage_ex_gst(subs)
        ephemeral_pip_ex = round(hrs * EPHEMERAL_PIP_HR_INR, 2)

        s12m_inc = round((comp_12m + disk_mo + state_mo + aca_over + ai_inr) * (1.0 + GST_RATE), 2)
        pg_inc = round((comp_post + disk_mo + state_mo + aca_over + pg_mo + ai_inr) * (1.0 + GST_RATE), 2)
        azsql_inc = round((comp_post + disk_mo + state_mo + aca_over + ai_inr) * (1.0 + GST_RATE), 2)
        azsql_epip_inc = round((comp_post + disk_mo + state_mo + aca_over + ai_inr + ephemeral_pip_ex) * (1.0 + GST_RATE), 2)
        azsql_nat_inc = round((comp_post + disk_mo + state_mo + aca_over + ai_inr + NAT_GATEWAY_MO_INR) * (1.0 + GST_RATE), 2)

        results.append(
            WorkloadEstimate(
                scenario=name,
                monthly_submissions=subs,
                idle_window_minutes=idle_window_minutes,
                estimated_billable_vm_hours=hrs,
                worker_sku=worker_sku,
                worker_compute_ex_gst_inr=comp_post,
                worker_disk_ex_gst_inr=disk_mo,
                state_storage_ex_gst_inr=state_mo,
                aca_overage_ex_gst_inr=aca_over,
                db_post_promo_pg_ex_gst_inr=pg_mo,
                db_post_promo_azsql_ex_gst_inr=0.0,
                ai_ex_gst_inr=ai_inr,
                student_12m_incl_gst_inr=s12m_inc,
                post_promo_pg_incl_gst_inr=pg_inc,
                post_promo_azsql_incl_gst_inr=azsql_inc,
                post_promo_azsql_with_ephemeral_pip_incl_gst_inr=azsql_epip_inc,
                post_promo_azsql_with_nat_gw_incl_gst_inr=azsql_nat_inc,
                meets_450_student_12m=s12m_inc <= PLANNED_CEILING_INR,
                meets_450_post_promo_azsql=azsql_inc <= PLANNED_CEILING_INR,
                meets_500_post_promo_azsql=azsql_inc <= TOTAL_CEILING_INR,
            )
        )
    return results


def build_runtime_tier_table() -> list[dict[str, float | int | bool]]:
    disk_mo = round(PRICES_INR["disk_s4_32gb_mo"], 2)
    ai_mo = PRICES_INR["ai_api_cap_mo"]
    state_mo = AZURE_FILES_STATE_MO_INR
    rows = []
    for hrs in (10, 30, 55, 70, 100):
        b2ats_post = round((hrs * PRICES_INR["vm_b2ats_v2_hr"] + disk_mo + state_mo + ai_mo) * (1.0 + GST_RATE), 2)
        b1ms_post = round((hrs * PRICES_INR["vm_b1ms_hr"] + disk_mo + state_mo + ai_mo) * (1.0 + GST_RATE), 2)
        rows.append(
            {
                "worker_hours_mo": hrs,
                "b2ats_v2_post_promo_azsql_incl_gst_inr": b2ats_post,
                "b2ats_v2_meets_450": b2ats_post <= PLANNED_CEILING_INR,
                "b1ms_post_promo_azsql_incl_gst_inr": b1ms_post,
                "b1ms_meets_450": b1ms_post <= PLANNED_CEILING_INR,
                "b1ms_meets_500": b1ms_post <= TOTAL_CEILING_INR,
            }
        )
    return rows


def build_idle_window_sensitivity(monthly_submissions: int = 500) -> list[dict[str, float | int]]:
    rows = []
    for idle_min in (2, 5, 10):
        hrs = estimate_billable_vm_hours(monthly_submissions, idle_window_minutes=idle_min)
        b2ats_inr = round(hrs * PRICES_INR["vm_b2ats_v2_hr"] * (1.0 + GST_RATE), 2)
        b1ms_inr = round(hrs * PRICES_INR["vm_b1ms_hr"] * (1.0 + GST_RATE), 2)
        rows.append(
            {
                "idle_window_minutes": idle_min,
                "monthly_submissions": monthly_submissions,
                "billable_vm_hours": hrs,
                "b2ats_v2_compute_incl_gst_inr": b2ats_inr,
                "b1ms_compute_incl_gst_inr": b1ms_inr,
            }
        )
    return rows


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "workloads_b2ats_v2_5m": [asdict(w) for w in build_workload_scenarios(worker_sku="Standard_B2ats_v2", idle_window_minutes=5)],
                "workloads_b1ms_5m": [asdict(w) for w in build_workload_scenarios(worker_sku="Standard_B1ms", idle_window_minutes=5)],
                "runtime_tiers": build_runtime_tier_table(),
                "idle_window_sensitivity_500_subs": build_idle_window_sensitivity(500),
            },
            indent=2,
        )
    )
