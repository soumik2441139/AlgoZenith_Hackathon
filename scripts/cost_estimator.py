"""Reproducible Azure Central India monthly cost model for CodeDNA (INR, ex-GST and incl. 18% GST).

Distinguishes:
  - Gross PAYG infrastructure consumption
  - Cost after verified Azure for Students 12-month benefits
  - Sustainable post-credit monthly cost (used against the ₹500/month hard budget)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

GST_RATE = 0.18

# Verified Central India PAYG unit prices (INR, approximate 2025/2026 spot rates, ex-GST)
PRICES_INR = {
    "vm_b2s_hr": 4.27,       # ~₹3,117/mo @ 730 hrs
    "vm_b1ms_hr": 2.14,      # ~₹1,562/mo @ 730 hrs
    "vm_b1s_hr": 0.79,       # ~₹577/mo @ 730 hrs (750 hrs free for 12 mo on Azure for Students)
    "disk_p4_32gb_mo": 490.0,
    "disk_e4_32gb_mo": 215.0,
    "disk_s4_32gb_mo": 130.0,
    "static_pip_hr": 0.42,   # ~₹307/mo @ 730 hrs (billed even when VM is deallocated!)
    "swa_free_mo": 0.0,
    "aca_free_grant_mo": 0.0,  # 180k vCPU-sec + 360k GiB-sec + 2M req/mo
    "azsql_free_mo": 0.0,      # 100k vCore-sec + 32 GB data + 32 GB backup (auto-pause at limit)
    "sqlite_mo": 0.0,
}


@dataclass(frozen=True)
class ArchitectureCost:
    name: str
    vm_sku: str
    vm_hours_per_month: float
    disk_sku: str
    static_ip_hours: float
    ai_api_inr: float
    gross_ex_gst_inr: float
    student_12m_ex_gst_inr: float
    sustainable_ex_gst_inr: float
    sustainable_incl_gst_inr: float
    meets_500_budget_sustainable: bool


def evaluate_architecture(
    *,
    name: str,
    vm_sku: str,
    vm_hr_price: float,
    vm_hours: float,
    disk_sku: str,
    disk_mo_price: float,
    static_ip_hours: float,
    ai_api_inr: float,
    student_free_vm_hours: float = 0.0,
) -> ArchitectureCost:
    vm_gross = vm_hr_price * vm_hours
    vm_student = vm_hr_price * max(0.0, vm_hours - student_free_vm_hours)
    pip_cost = PRICES_INR["static_pip_hr"] * static_ip_hours

    gross = round(vm_gross + disk_mo_price + pip_cost + ai_api_inr, 2)
    student = round(vm_student + disk_mo_price + pip_cost + ai_api_inr, 2)
    sustainable_ex = gross
    sustainable_incl = round(sustainable_ex * (1.0 + GST_RATE), 2)
    return ArchitectureCost(
        name=name,
        vm_sku=vm_sku,
        vm_hours_per_month=vm_hours,
        disk_sku=disk_sku,
        static_ip_hours=static_ip_hours,
        ai_api_inr=ai_api_inr,
        gross_ex_gst_inr=gross,
        student_12m_ex_gst_inr=student,
        sustainable_ex_gst_inr=sustainable_ex,
        sustainable_incl_gst_inr=sustainable_incl,
        meets_500_budget_sustainable=sustainable_incl <= 500.0,
    )


def build_cost_report() -> list[ArchitectureCost]:
    return [
        evaluate_architecture(
            name="Current Live (24/7 B2s + P4 + Static IP)",
            vm_sku="Standard_B2s",
            vm_hr_price=PRICES_INR["vm_b2s_hr"],
            vm_hours=730,
            disk_sku="Premium_LRS P4 (32 GB)",
            disk_mo_price=PRICES_INR["disk_p4_32gb_mo"],
            static_ip_hours=730,
            ai_api_inr=20.0,
        ),
        evaluate_architecture(
            name="Alt A: Cheapest Secure 24/7 (B1s + S4 + Static IP)",
            vm_sku="Standard_B1s (w/ 2GB swap)",
            vm_hr_price=PRICES_INR["vm_b1s_hr"],
            vm_hours=730,
            disk_sku="Standard_LRS S4 (32 GB)",
            disk_mo_price=PRICES_INR["disk_s4_32gb_mo"],
            static_ip_hours=730,
            ai_api_inr=20.0,
            student_free_vm_hours=750,
        ),
        evaluate_architecture(
            name="Alt B (Recommended <=500): SWA Free + Scheduled B1ms (60h/mo) + S4 + On-Demand IP",
            vm_sku="Standard_B1ms (scheduled 2h/day)",
            vm_hr_price=PRICES_INR["vm_b1ms_hr"],
            vm_hours=60,
            disk_sku="Standard_LRS S4 (32 GB)",
            disk_mo_price=PRICES_INR["disk_s4_32gb_mo"],
            static_ip_hours=60,
            ai_api_inr=20.0,
        ),
        evaluate_architecture(
            name="Alt B-SSD (<=500): SWA Free + Scheduled B1ms (60h/mo) + E4 SSD + On-Demand IP",
            vm_sku="Standard_B1ms (scheduled 2h/day)",
            vm_hr_price=PRICES_INR["vm_b1ms_hr"],
            vm_hours=60,
            disk_sku="StandardSSD_LRS E4 (32 GB)",
            disk_mo_price=PRICES_INR["disk_e4_32gb_mo"],
            static_ip_hours=60,
            ai_api_inr=20.0,
        ),
        evaluate_architecture(
            name="Alt C (Max Free Tier): SWA Free + ACA Free + AzSQL Free + On-Demand B1ms Worker (30h/mo)",
            vm_sku="Standard_B1ms (on-demand 1h/day)",
            vm_hr_price=PRICES_INR["vm_b1ms_hr"],
            vm_hours=30,
            disk_sku="Standard_LRS S4 (32 GB)",
            disk_mo_price=PRICES_INR["disk_s4_32gb_mo"],
            static_ip_hours=30,
            ai_api_inr=10.0,
        ),
    ]


if __name__ == "__main__":
    print(json.dumps([asdict(r) for r in build_cost_report()], indent=2))
