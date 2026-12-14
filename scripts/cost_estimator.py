"""Verified Azure Central India monthly cost model for CodeDNA (INR, ex-GST and incl. 18% GST).

Pricing source: Microsoft Azure Retail Prices API
  https://prices.azure.com/api/retail/prices?currencyCode=INR
Region: centralindia | Pricing verified: 2026-12-14

Budget policy:
  - Planned monthly expenditure ceiling: ₹450.00 INR (incl. 18% GST)
  - Contingency reserve:               ₹50.00 INR
  - Strict total monthly ceiling:      ₹500.00 INR (incl. 18% GST)

NOTE: Azure Consumption Budgets send alert notifications only; they are NOT hard spending caps.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

GST_RATE = 0.18
PLANNED_CEILING_INR = 450.0
CONTINGENCY_INR = 50.0
TOTAL_CEILING_INR = 500.0

# Exact Central India PAYG retail prices in INR (ex-GST), queried 2026-12-14 from prices.azure.com
PRICES_INR = {
    "vm_b2s_hr": 4.1623,          # 2 vCPU, 4 GiB RAM (₹3,038.48/mo @ 730h)
    "vm_b1ms_hr": 2.0812,         # 1 vCPU, 2 GiB RAM (₹1,519.28/mo @ 730h)
    "vm_b1s_hr": 1.0406,          # 1 vCPU, 1 GiB RAM (₹759.64/mo @ 730h; 750h/mo free 12m student)
    "vm_b2ats_v2_hr": 0.5714,     # 2 vCPU AMD x64, 1 GiB RAM (₹417.12/mo @ 730h; 750h/mo free 12m student)
    "vm_b2pts_v2_hr": 0.5203,     # 2 vCPU ARM64, 1 GiB RAM (₹379.82/mo @ 730h; 750h/mo free 12m student)
    "disk_p4_32gb_mo": 490.5117,  # P4 LRS 32 GB Premium SSD (billed 24/7 even when VM deallocated)
    "disk_e4_32gb_mo": 245.2791,  # E4 LRS 32 GB Standard SSD (billed 24/7 even when VM deallocated)
    "disk_s4_32gb_mo": 156.9786,  # S4 LRS 32 GB Standard HDD (billed 24/7 even when VM deallocated)
    "static_pip_hr": 0.4645,      # Standard IPv4 Static Public IP (₹339.09/mo @ 730h EVEN WHEN DEALLOCATED)
    "pg_b1ms_hr": 2.2763,         # PostgreSQL Flexible Server B1MS compute (₹1,661.70/mo @ 730h)
    "pg_32gb_storage_mo": 358.40, # PostgreSQL Flexible Server 32 GiB storage (~₹11.20/GiB/mo)
    "cf_domain_mo": 80.0,         # Custom domain amortized (~₹960/yr) for named Cloudflare Tunnel
    "ai_api_cap_mo": 21.0,        # Application-enforced $0.25/mo AI estimate cap
}


@dataclass(frozen=True)
class ArchitectureCost:
    architecture: str
    availability: str
    compute_ex_gst_inr: float
    database_ex_gst_inr: float
    storage_ex_gst_inr: float
    network_dns_ex_gst_inr: float
    ai_ex_gst_inr: float
    student_12m_incl_gst_inr: float
    post_promo_ex_gst_inr: float
    post_promo_incl_gst_inr: float
    contingency_headroom_inr: float
    meets_450_planned: bool
    meets_500_total: bool
    operational_caveats: str


def build_architecture_comparison() -> list[ArchitectureCost]:
    def _incl(x: float) -> float:
        return round(x * (1.0 + GST_RATE), 2)

    static_pip_mo = round(PRICES_INR["static_pip_hr"] * 730, 2)
    pg_full_mo = round(PRICES_INR["pg_b1ms_hr"] * 730 + PRICES_INR["pg_32gb_storage_mo"], 2)

    # Current Live Baseline: 24/7 Standard_B2s + P4 SSD + Static Public IP + SQLite + AI cap
    cur_comp = round(PRICES_INR["vm_b2s_hr"] * 730, 2)
    cur_stor = round(PRICES_INR["disk_p4_32gb_mo"], 2)
    cur_ex = round(cur_comp + cur_stor + static_pip_mo + PRICES_INR["ai_api_cap_mo"], 2)
    cur_inc = _incl(cur_ex)

    # Architecture A (RECOMMENDED): Scheduled Single VM (Standard_B1ms 2 GiB @ 55h/mo)
    # + S4 LRS 32 GB HDD + SQLite WAL + Outbound-only Cloudflare Tunnel (ZERO Static Public IP)
    a_comp = round(PRICES_INR["vm_b1ms_hr"] * 55, 2)
    a_stor = round(PRICES_INR["disk_s4_32gb_mo"], 2)
    a_net = PRICES_INR["cf_domain_mo"]
    a_ai = PRICES_INR["ai_api_cap_mo"]
    a_ex = round(a_comp + a_stor + a_net + a_ai, 2)
    a_inc = _incl(a_ex)

    # Architecture A-PIP (Comparison): Same Scheduled VM WITH Static Public IP retained
    ap_net = static_pip_mo
    ap_ex = round(a_comp + a_stor + ap_net + a_ai, 2)
    ap_inc = _incl(ap_ex)

    # Architecture B1: Hybrid Serverless (SWA Free + ACA Shared Free + PG Flexible Server B1ms
    # + On-Demand B2ats_v2 worker @ 60h/mo + S4 + Tunnel) — PostgreSQL retained post-12m
    b1_comp_12m = 0.0
    b1_comp_post = round(PRICES_INR["vm_b2ats_v2_hr"] * 60, 2)
    b1_stor = round(PRICES_INR["disk_s4_32gb_mo"], 2)
    b1_net = PRICES_INR["cf_domain_mo"]
    b1_ai = PRICES_INR["ai_api_cap_mo"]
    b1_12m_inc = _incl(b1_comp_12m + b1_stor + b1_net + b1_ai)
    b1_post_ex = round(b1_comp_post + pg_full_mo + b1_stor + b1_net + b1_ai, 2)
    b1_post_inc = _incl(b1_post_ex)

    # Architecture B2: Hybrid Serverless with Azure SQL Free Offer (100k vCore-s/mo lifetime)
    # + On-Demand B2ats_v2 worker @ 60h/mo + S4 + Tunnel
    b2_post_ex = round(b1_comp_post + 0.0 + b1_stor + b1_net + b1_ai, 2)
    b2_post_inc = _incl(b2_post_ex)

    # Architecture C: 24/7 Single VM on Standard_B2ats_v2 (1 GiB RAM) + S4 + Tunnel (REJECTED for RAM & post-12m cost)
    c_comp_post = round(PRICES_INR["vm_b2ats_v2_hr"] * 730, 2)
    c_stor = round(PRICES_INR["disk_s4_32gb_mo"], 2)
    c_net = PRICES_INR["cf_domain_mo"]
    c_ai = PRICES_INR["ai_api_cap_mo"]
    c_12m_inc = _incl(c_stor + c_net + c_ai)
    c_post_ex = round(c_comp_post + c_stor + c_net + c_ai, 2)
    c_post_inc = _incl(c_post_ex)

    return [
        ArchitectureCost(
            architecture="Current Live: 24/7 Standard_B2s (4 GiB) + P4 SSD + Static Public IP",
            availability="24/7 all services",
            compute_ex_gst_inr=cur_comp,
            database_ex_gst_inr=0.0,
            storage_ex_gst_inr=cur_stor,
            network_dns_ex_gst_inr=static_pip_mo,
            ai_ex_gst_inr=PRICES_INR["ai_api_cap_mo"],
            student_12m_incl_gst_inr=cur_inc,
            post_promo_ex_gst_inr=cur_ex,
            post_promo_incl_gst_inr=cur_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - cur_inc, 2),
            meets_450_planned=False,
            meets_500_total=False,
            operational_caveats="9.2x over budget; exhausts $100 student credit in ~1.8 months. Measured CPU is 2.37% avg (97.6% idle).",
        ),
        ArchitectureCost(
            architecture="Architecture A (Recommended): Scheduled Single VM (Standard_B1ms 2 GiB @ 55h/mo) + S4 HDD + SQLite WAL + Outbound Tunnel",
            availability="Scheduled / on-demand (~55h/mo = ~1.8h/day); entire app offline when deallocated",
            compute_ex_gst_inr=a_comp,
            database_ex_gst_inr=0.0,
            storage_ex_gst_inr=a_stor,
            network_dns_ex_gst_inr=a_net,
            ai_ex_gst_inr=a_ai,
            student_12m_incl_gst_inr=a_inc,
            post_promo_ex_gst_inr=a_ex,
            post_promo_incl_gst_inr=a_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - a_inc, 2),
            meets_450_planned=a_inc <= PLANNED_CEILING_INR,
            meets_500_total=a_inc <= TOTAL_CEILING_INR,
            operational_caveats=(
                "Zero promotional cliff, zero ACA overrun risk, zero MSSQL rewrite, fits 1.3-1.45 GiB active RAM peak with swap. "
                "Requires deleting Static Public IP and verifying outbound connectivity on codedna-vmSubnet for cloudflared."
            ),
        ),
        ArchitectureCost(
            architecture="Architecture A-PIP (Comparison): Scheduled Standard_B1ms @ 55h/mo + S4 + Static Public IP Retained",
            availability="Scheduled / on-demand (~55h/mo); entire app offline when deallocated",
            compute_ex_gst_inr=a_comp,
            database_ex_gst_inr=0.0,
            storage_ex_gst_inr=a_stor,
            network_dns_ex_gst_inr=ap_net,
            ai_ex_gst_inr=a_ai,
            student_12m_incl_gst_inr=ap_inc,
            post_promo_ex_gst_inr=ap_ex,
            post_promo_incl_gst_inr=ap_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - ap_inc, 2),
            meets_450_planned=False,
            meets_500_total=False,
            operational_caveats="Static Public IP alone bills ₹339.09 ex-GST (₹400.13 incl. GST) 24/7 even when VM is deallocated, breaking ₹500.",
        ),
        ArchitectureCost(
            architecture="Architecture B1 (Hybrid + PostgreSQL): SWA Free + ACA Shared Free + PG Flexible B1ms + On-Demand B2ats_v2 (60h/mo) + S4 + Tunnel",
            availability="UI/Auth/History/AI 24/7 (ACA cold starts); C++17 worker on-demand",
            compute_ex_gst_inr=b1_comp_post,
            database_ex_gst_inr=pg_full_mo,
            storage_ex_gst_inr=b1_stor,
            network_dns_ex_gst_inr=b1_net,
            ai_ex_gst_inr=b1_ai,
            student_12m_incl_gst_inr=b1_12m_inc,
            post_promo_ex_gst_inr=b1_post_ex,
            post_promo_incl_gst_inr=b1_post_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - b1_post_inc, 2),
            meets_450_planned=False,
            meets_500_total=False,
            operational_caveats="Meets ₹500 only during 12-month student promo (₹304.42/mo); jumps to ₹2,740/mo incl. GST in month 13 when PG B1ms bills.",
        ),
        ArchitectureCost(
            architecture="Architecture B2 (Hybrid + Azure SQL Free): SWA Free + ACA Shared Free + AzSQL Free + On-Demand B2ats_v2 (60h/mo) + S4 + Tunnel",
            availability="UI/Auth/History/AI 24/7 until AzSQL 100k vCore-s auto-pause; C++17 worker on-demand",
            compute_ex_gst_inr=b1_comp_post,
            database_ex_gst_inr=0.0,
            storage_ex_gst_inr=b1_stor,
            network_dns_ex_gst_inr=b1_net,
            ai_ex_gst_inr=b1_ai,
            student_12m_incl_gst_inr=b1_12m_inc,
            post_promo_ex_gst_inr=b2_post_ex,
            post_promo_incl_gst_inr=b2_post_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - b2_post_inc, 2),
            meets_450_planned=b2_post_inc <= PLANNED_CEILING_INR,
            meets_500_total=b2_post_inc <= TOTAL_CEILING_INR,
            operational_caveats=(
                "High operational risk: (1) MSSQL/pyodbc dialect is NOT implemented or tested in repo, "
                "(2) AzSQL Free pauses until next month at 100k vCore-s (hard downtime) + 30-60s cold starts, "
                "(3) ACA shared free grant has no hard cap (active load can overrun ₹900-₹1,600/mo), "
                "(4) B2ats_v2 (1 GiB) worker requires swap + strict single-compile concurrency."
            ),
        ),
        ArchitectureCost(
            architecture="Architecture C (Rejected): 24/7 Single VM Standard_B2ats_v2 (1 GiB RAM) + S4 HDD + SQLite + Tunnel",
            availability="24/7 nominal (high OOM/thrashing risk during C++17 mutation suites)",
            compute_ex_gst_inr=c_comp_post,
            database_ex_gst_inr=0.0,
            storage_ex_gst_inr=c_stor,
            network_dns_ex_gst_inr=c_net,
            ai_ex_gst_inr=c_ai,
            student_12m_incl_gst_inr=c_12m_inc,
            post_promo_ex_gst_inr=c_post_ex,
            post_promo_incl_gst_inr=c_post_inc,
            contingency_headroom_inr=round(TOTAL_CEILING_INR - c_post_inc, 2),
            meets_450_planned=False,
            meets_500_total=False,
            operational_caveats=(
                "REJECTED: (1) Full 4-service stack uses 1.09 GiB idle and ~1.3-1.45 GiB active peak — 1 GiB RAM causes OOM/swapping, "
                "(2) Post-12m cost is ₹796.62/mo incl. GST (exceeds ₹500 ceiling)."
            ),
        ),
    ]


if __name__ == "__main__":
    print(json.dumps([asdict(r) for r in build_architecture_comparison()], indent=2))
