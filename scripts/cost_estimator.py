"""Corrected Azure Central India monthly cost model for CodeDNA (INR, ex-GST and incl. 18% GST).

CRITICAL INFRASTRUCTURE & FINOPS CORRECTIONS:
  1. Standard Static Public IP addresses incur charges 24/7 (~₹307/mo ex-GST) REGARDLESS
     of VM association or deallocation. Billing stops ONLY when the Public IP resource is
     deleted. Removing it relies on outbound internet access for Cloudflare Tunnel; existing
     subnet `codedna-vmSubnet` currently has legacy default outbound access (`defaultOutboundAccess=None`),
     which Azure is retiring for newly created subnets (a NAT Gateway ~₹2,800/mo would break ₹500).
  2. Named Cloudflare Tunnels require a custom domain (~₹85/mo amortized at ~₹1,020/yr).
  3. Option A post-12-month cost MUST include PostgreSQL Flexible Server B1ms (~₹1,220/mo ex-GST)
     if PostgreSQL is retained after the 12-month Azure for Students allowance expires.
  4. Azure Container Apps (ACA) Consumption free grant (180k vCPU-s + 360k GiB-s + 2M req/mo)
     is SHARED across ALL apps in the subscription (backend + ai-service combined, NOT per app).
     Setting `maxReplicas=1` is NOT a spending cap: continuous 24/7 traffic on 2 apps (0.25 vCPU /
     0.5 GiB each) exceeds the free grant (~₹900–₹1,600/mo overrun).
  5. Azure SQL Free Offer (100k vCore-s/mo = ~55.5h @ 0.5 vCore) pauses the DB until next month
     when exhausted (hard downtime) + 30–60s cold starts, and MSSQL/pyodbc is NOT yet tested in repo
     (only SQLite and PostgreSQL 16 are verified).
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
    "azsql_free_mo": 0.0,      # Azure SQL Free Offer (100k vCore-s + 32 GB; pauses at limit; MSSQL untested)
    "swa_free_mo": 0.0,        # Azure Static Web Apps Free (lifetime)
    "aca_free_grant_mo": 0.0,  # Container Apps Consumption (SHARED 180k vCPU-s + 360k GiB-s across ALL apps)
    "cf_domain_mo": 85.0,      # Custom domain amortized (~₹1,020/yr) required for named Cloudflare Tunnel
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
    operational_caveats: str


def build_corrected_cost_model() -> list[CostBreakdown]:
    def _incl(x: float) -> float:
        return round(x * (1.0 + GST_RATE), 2)

    # Current Live: B2s (730h) + P4 (32GB) + Static PIP (730h) + AI (₹20)
    cur_fixed = PRICES_INR["disk_p4_32gb_mo"] + PRICES_INR["static_pip_mo"]
    cur_var = round(PRICES_INR["vm_b2s_hr"] * 730 + 20.0, 2)

    # Option A: 24/7 Split (SWA Free + ACA Shared Free + PG B1ms + B2ats_v2 24/7 + S4 + CF Tunnel + Domain)
    # Post-12-month sustainable cost HONESTLY includes PostgreSQL B1ms (₹1,220/mo) + B2ats_v2 (₹621/mo)!
    a_fixed_12m = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["cf_domain_mo"]
    a_fixed_sust = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["cf_domain_mo"] + PRICES_INR["pg_b1ms_32gb_mo"]
    a_var_12m = 20.0
    a_var_sust = round(PRICES_INR["vm_b2ats_v2_hr"] * 730 + 20.0, 2)

    # Option B: Scheduled Single VM (B1ms 2 GiB RAM @ 60h/mo + S4 32GB + SQLite WAL + CF Tunnel + Domain)
    # Zero ACA overrun risk, zero managed DB billing cliff, zero MSSQL dialect risk, stays <= ₹500 sustainably!
    b_fixed = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["cf_domain_mo"]
    b_var_60h = round(PRICES_INR["vm_b1ms_hr"] * 60 + 20.0, 2)
    b_var_max_100h = round(PRICES_INR["vm_b1ms_hr"] * 100 + 25.0, 2)

    # Option B-PIP (Comparison): Scheduled Single VM WITH Static Public IP (730h billed even when stopped!)
    b_pip_fixed = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["static_pip_mo"]

    # Option C (Conditional <= ₹500 Split): SWA Free + ACA Shared Free + PG(12m)/AzSQL(month 13+)
    # + On-Demand B2ats_v2 (60h/mo) + S4 + CF Tunnel + Domain
    c_fixed = PRICES_INR["disk_s4_32gb_mo"] + PRICES_INR["cf_domain_mo"]
    c_var_12m = 20.0
    c_var_sust_60h = round(PRICES_INR["vm_b2ats_v2_hr"] * 60 + 20.0, 2)
    c_var_sust_max_150h = round(PRICES_INR["vm_b2ats_v2_hr"] * 150 + 25.0, 2)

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
            operational_caveats="Consumes ~₹4,642/mo incl. GST; exhausts $100 student credit in ~2 months.",
        ),
        CostBreakdown(
            option="Option A: 24/7 Split (SWA + ACA + PG B1ms + B2ats_v2 24/7 + S4 + CF Tunnel/Domain)",
            availability="24/7 all services (ACA cold starts)",
            fixed_ex_gst_inr=round(a_fixed_sust, 2),
            variable_ex_gst_inr=a_var_sust,
            student_12m_incl_gst_inr=_incl(a_fixed_12m + a_var_12m),
            sustainable_ex_gst_inr=round(a_fixed_sust + a_var_sust, 2),
            sustainable_incl_gst_inr=_incl(a_fixed_sust + a_var_sust),
            max_quota_incl_gst_inr=_incl(a_fixed_sust + a_var_sust + 25.0),
            meets_500_student_12m=True,
            meets_500_sustainable=False,
            operational_caveats=(
                "Post-12m jumps to ₹2,449/mo incl. GST when PG B1ms (₹1,220/mo) and B2ats_v2 (₹621/mo) "
                "exit student allowance; ACA free grant is shared across backend + ai-service."
            ),
        ),
        CostBreakdown(
            option="Option B (Lowest-Risk Sustainable <=500): Scheduled Single VM (B1ms 60h/mo + S4 + SQLite + CF Tunnel/Domain)",
            availability="Scheduled ~2h/day (ENTIRE app offline when VM deallocated)",
            fixed_ex_gst_inr=round(b_fixed, 2),
            variable_ex_gst_inr=b_var_60h,
            student_12m_incl_gst_inr=_incl(b_fixed + b_var_60h),
            sustainable_ex_gst_inr=round(b_fixed + b_var_60h, 2),
            sustainable_incl_gst_inr=_incl(b_fixed + b_var_60h),
            max_quota_incl_gst_inr=_incl(b_fixed + b_var_max_100h),
            meets_500_student_12m=True,
            meets_500_sustainable=True,
            operational_caveats=(
                "₹428.81/mo incl. GST @ 60h/mo (₹535.72 @ 100h/mo). Zero ACA overrun risk, zero managed DB cliff, "
                "verified SQLite WAL. Requires existing subnet default outbound access for cloudflared."
            ),
        ),
        CostBreakdown(
            option="Option B-PIP (Comparison): Scheduled Single VM WITH Static Public IP (730h billed!)",
            availability="Scheduled ~2h/day (ENTIRE app offline when deallocated)",
            fixed_ex_gst_inr=round(b_pip_fixed, 2),
            variable_ex_gst_inr=b_var_60h,
            student_12m_incl_gst_inr=_incl(b_pip_fixed + b_var_60h),
            sustainable_ex_gst_inr=round(b_pip_fixed + b_var_60h, 2),
            sustainable_incl_gst_inr=_incl(b_pip_fixed + b_var_60h),
            max_quota_incl_gst_inr=_incl(b_pip_fixed + b_var_max_100h),
            meets_500_student_12m=False,
            meets_500_sustainable=False,
            operational_caveats="Static Public IP alone adds ₹361.79/mo incl. GST even when VM is stopped, breaking ₹500.",
        ),
        CostBreakdown(
            option="Option C (Conditional 24/7 UI <=500): SWA Free + ACA Shared Free + PG(12m)/AzSQL(month 13+) + On-Demand B2ats_v2 (60h/mo) + S4 + CF Tunnel/Domain",
            availability="Frontend/Auth/History/AI 24/7 (until AzSQL 100k vCore-s exhausted); C++17 Validation on-demand (~60h/mo)",
            fixed_ex_gst_inr=round(c_fixed, 2),
            variable_ex_gst_inr=c_var_sust_60h,
            student_12m_incl_gst_inr=_incl(c_fixed + c_var_12m),
            sustainable_ex_gst_inr=round(c_fixed + c_var_sust_60h, 2),
            sustainable_incl_gst_inr=_incl(c_fixed + c_var_sust_60h),
            max_quota_incl_gst_inr=_incl(c_fixed + c_var_sust_max_150h),
            meets_500_student_12m=True,
            meets_500_sustainable=True,
            operational_caveats=(
                "₹337.48/mo incl. GST @ 60h/mo ONLY IF: (1) backend+ai-service stay within shared ACA free grant "
                "(maxReplicas=1 is NOT a spending cap; 24/7 active load can overrun by ₹900-₹1,600/mo), "
                "(2) MSSQL/pyodbc driver is implemented & tested before month 13 (AzSQL pauses at 100k vCore-s = hard downtime), "
                "(3) subnet outbound access remains available for cloudflared without NAT Gateway, "
                "(4) B2ats_v2 (1 GiB RAM) uses swap + strict single-compile concurrency."
            ),
        ),
    ]


if __name__ == "__main__":
    print(json.dumps([asdict(r) for r in build_corrected_cost_model()], indent=2))
