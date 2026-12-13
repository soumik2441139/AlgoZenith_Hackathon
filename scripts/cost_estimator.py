"""Corrected Azure Central India monthly cost model for CodeDNA (INR, ex-GST and incl. 18% GST).

CRITICAL CORRECTIONS (per Microsoft Azure FinOps documentation):
  1. Standard Static Public IP addresses incur charges 24/7 (~₹307/mo ex-GST) REGARDLESS
     of VM association or deallocation. Billing stops ONLY when the Public IP resource is
     deleted or eliminated (e.g., outbound-only Cloudflare Tunnel / zero-PIP worker).
  2. Distinguishes 12-month Azure for Students free allowances (750 hrs/mo B1s/B2ats_v2/B2pts_v2,
     750 hrs/mo PostgreSQL Flexible Server B1ms + 32 GB) from sustainable post-12-month costs.
  3. Separates Fixed vs. Variable monthly costs and models Idle, Low-Traffic, and Max-Quota scenarios.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

GST_RATE = 0.18

# Central India PAYG unit prices (INR, approximate 2025/2026 spot rates, ex-GST)
PRICES_INR = {
    "vm_b2s_hr": 4.27,         # 2 vCPU, 4 GiB RAM (~₹3,117/mo @ 730h)
    "vm_b1ms_hr": 2.14,        # 1 vCPU, 2 GiB RAM (~₹1,562/mo @ 730h)
    "vm_b1s_hr": 0.79,         # 1 vCPU, 1 GiB RAM (~₹577/mo @ 730h; 750h free 12m)
    "vm_b2ats_v2_hr": 0.85,    # 2 vCPU AMD x64, 1 GiB RAM (~₹621/mo @ 730h; 750h free 12m)
    "disk_p4_32gb_mo": 490.0,  # Premium SSD 32 GB (billed 24/7 even when VM deallocated)
    "disk_e4_32gb_mo": 215.0,  # Standard SSD 32 GB (billed 24/7 even when VM deallocated)
    "disk_s4_32gb_mo": 130.0,  # Standard HDD 32 GB (billed 24/7 even when VM deallocated)
    "static_pip_mo": 306.60,   # Standard Static Public IP (billed 730h/mo EVEN WHEN DEALLOCATED!)
    "pg_b1ms_32gb_mo": 1220.0, # PostgreSQL Flexible Server B1ms + 32 GB (₹0 for 12m student grant)
    "azsql_free_mo": 0.0,      # Azure SQL Free Offer (100k vCore-s + 32 GB, lifetime, auto-pause at limit)
    "swa_free_mo": 0.0,        # Azure Static Web Apps Free (lifetime)
    "aca_free_grant_mo": 0.0,  # Container Apps Consumption (180k vCPU-s + 360k GiB-s + 2M req/mo free)
    "cf_tunnel_mo": 0.0,       # Outbound-only Cloudflare Tunnel (eliminates Static Public IP!)
}


@dataclass(frozen=True)
class CostBreakdown:
    option: str
    availability: str
    fixed_ex_gst_inr: float
    variable_ex_gst_inr: float
    student_12m_incl_gst_inr: float
    sustainable_ex_gst_inr: float
    sustainable_incl_gst_inr: float
    max_quota_incl_gst_inr: float
    meets_500_student_12m: bool
    meets_500_sustainable: bool


def build_corrected_cost_model() -> list[CostBreakdown]:
    def _incl(x: float) -> float:
        return round(x * (1.0 + GST_RATE), 2)

    # Current Live: B2s (730h) + P4 (32GB) + Static PIP (730h) + AI (₹20)
    cur_fixed = PRICES_INR["disk_p4_32gb_mo"] + PRICES_INR["static_pip_mo"]
    cur_var = round(PRICES_INR["vm_b2s_hr"] * 730 + 20.0, 2)

    # Option A: Cheapest Secure 24/7 using Student Benefits (B2ats_v2 worker-only OR B1s+swap;
    # here: SWA Free + ACA Free + Postgres B1ms Free 12m + B2ats_v2 24/7 worker w/ Cloudflare Tunnel -> NO Static PIP!)
    a_fixed_12m = PRICES_INR["disk_s4_32gb_mo"]  # S4 32GB (₹130); PIP eliminated via outbound tunnel
    a_fixed_sust = PRICES_INR["disk_s4_32gb_mo"]  # Migrate DB to AzSQL Free or SQLite before month 13
    a_var_12m = 20.0  # B2ats_v2 750h free for 12m + Postgres B1ms 750h free for 12m
    a_var_sust = round(PRICES_INR["vm_b2ats_v2_hr"] * 730 + 20.0, 2)

    # Option B: Cheapest Secure Scheduled Single VM (NO Static PIP: Cloudflare Tunnel on VM;
    # B1ms 2 GiB RAM @ 60h/mo = 2h/day, S4 32GB disk, SQLite WAL, AI ₹20)
    b_fixed = PRICES_INR["disk_s4_32gb_mo"]
    b_var_60h = round(PRICES_INR["vm_b1ms_hr"] * 60 + 20.0, 2)
    b_var_max_100h = round(PRICES_INR["vm_b1ms_hr"] * 100 + 25.0, 2)

    # Option B-with-Static-PIP (shows why keeping a Static Public IP breaks ₹500!)
    b_pip_fixed = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["static_pip_mo"]

    # Option C (RECOMMENDED SUSTAINABLE <= ₹500):
    # SWA Free (24/7 frontend) + ACA Consumption Free (24/7 backend+AI, scale-to-zero)
    # + PostgreSQL B1ms Free (months 1-12) / AzSQL Free (month 13+)
    # + On-Demand B2ats_v2 (x64, 1 GiB RAM — measured 530 MB peak worker+g++ RSS!) @ 60h/mo
    # + S4 32 GB disk + Outbound-only Tunnel (ZERO Static Public IP!)
    c_fixed = PRICES_INR["disk_s4_32gb_mo"]  # ₹130/mo
    c_var_12m = 20.0  # B2ats_v2 covered by 750h/mo student grant for 12 months
    c_var_sust_60h = round(PRICES_INR["vm_b2ats_v2_hr"] * 60 + 20.0, 2)  # ₹51 + ₹20 = ₹71
    c_var_sust_max_180h = round(PRICES_INR["vm_b2ats_v2_hr"] * 180 + 25.0, 2)  # ₹153 + ₹25 = ₹178

    return [
        CostBreakdown(
            option="Current Live: 24/7 B2s + P4 SSD + Static Public IP",
            availability="24/7 all services",
            fixed_ex_gst_inr=round(cur_fixed, 2),
            variable_ex_gst_inr=cur_var,
            student_12m_incl_gst_inr=_incl(cur_fixed + cur_var),
            sustainable_ex_gst_inr=round(cur_fixed + cur_var, 2),
            sustainable_incl_gst_inr=_incl(cur_fixed + cur_var),
            max_quota_incl_gst_inr=_incl(cur_fixed + cur_var),
            meets_500_student_12m=False,
            meets_500_sustainable=False,
        ),
        CostBreakdown(
            option="Option A: Cheapest Secure 24/7 (SWA + ACA + PG B1ms 12m + B2ats_v2 24/7 + S4 + Zero-PIP Tunnel)",
            availability="24/7 all services (cold start on ACA)",
            fixed_ex_gst_inr=a_fixed_sust,
            variable_ex_gst_inr=a_var_sust,
            student_12m_incl_gst_inr=_incl(a_fixed_12m + a_var_12m),
            sustainable_ex_gst_inr=round(a_fixed_sust + a_var_sust, 2),
            sustainable_incl_gst_inr=_incl(a_fixed_sust + a_var_sust),
            max_quota_incl_gst_inr=_incl(a_fixed_sust + a_var_sust + 25.0),
            meets_500_student_12m=True,
            meets_500_sustainable=False,
        ),
        CostBreakdown(
            option="Option B: Scheduled Single VM (B1ms 60h/mo + S4 + SQLite + Zero-PIP Tunnel)",
            availability="Scheduled 2h/day (ENTIRE app offline when VM deallocated)",
            fixed_ex_gst_inr=b_fixed,
            variable_ex_gst_inr=b_var_60h,
            student_12m_incl_gst_inr=_incl(b_fixed + b_var_60h),
            sustainable_ex_gst_inr=round(b_fixed + b_var_60h, 2),
            sustainable_incl_gst_inr=_incl(b_fixed + b_var_60h),
            max_quota_incl_gst_inr=_incl(b_fixed + b_var_max_100h),
            meets_500_student_12m=True,
            meets_500_sustainable=True,
        ),
        CostBreakdown(
            option="Option B-PIP (Comparison): Scheduled Single VM WITH Static Public IP (730h billed!)",
            availability="Scheduled 2h/day (ENTIRE app offline when deallocated)",
            fixed_ex_gst_inr=round(b_pip_fixed, 2),
            variable_ex_gst_inr=b_var_60h,
            student_12m_incl_gst_inr=_incl(b_pip_fixed + b_var_60h),
            sustainable_ex_gst_inr=round(b_pip_fixed + b_var_60h, 2),
            sustainable_incl_gst_inr=_incl(b_pip_fixed + b_var_60h),
            max_quota_incl_gst_inr=_incl(b_pip_fixed + b_var_max_100h),
            meets_500_student_12m=False,
            meets_500_sustainable=False,
        ),
        CostBreakdown(
            option="Option C (Recommended Sustainable <=500): SWA Free + ACA Free + PG(12m)/AzSQL(lifetime) + On-Demand B2ats_v2 (60h/mo) + S4 + Zero-PIP Tunnel",
            availability="Frontend/Auth/History/AI 24/7; C++17 Validation on-demand (~60h/mo, max 180h/mo)",
            fixed_ex_gst_inr=c_fixed,
            variable_ex_gst_inr=c_var_sust_60h,
            student_12m_incl_gst_inr=_incl(c_fixed + c_var_12m),
            sustainable_ex_gst_inr=round(c_fixed + c_var_sust_60h, 2),
            sustainable_incl_gst_inr=_incl(c_fixed + c_var_sust_60h),
            max_quota_incl_gst_inr=_incl(c_fixed + c_var_sust_max_180h),
            meets_500_student_12m=True,
            meets_500_sustainable=True,
        ),
    ]


if __name__ == "__main__":
    print(json.dumps([asdict(r) for r in build_corrected_cost_model()], indent=2))
