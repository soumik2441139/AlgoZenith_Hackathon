"""Regression tests for Phase 4 Azure ₹500/month budget model, Bicep IaC, and tunnel overlay."""

from __future__ import annotations

from pathlib import Path

from scripts.cost_estimator import (
    PLANNED_CEILING_INR,
    TOTAL_CEILING_INR,
    build_architecture_comparison,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_architecture_a_meets_450_planned_and_500_total_during_and_after_promo():
    rows = {r.architecture.split(":")[0]: r for r in build_architecture_comparison()}
    arch_a = rows["Architecture A (Recommended)"]
    assert arch_a.meets_450_planned is True
    assert arch_a.meets_500_total is True
    assert arch_a.student_12m_incl_gst_inr <= PLANNED_CEILING_INR
    assert arch_a.post_promo_incl_gst_inr <= PLANNED_CEILING_INR
    assert arch_a.post_promo_incl_gst_inr <= TOTAL_CEILING_INR
    assert arch_a.contingency_headroom_inr >= 50.0
    # Zero promotional cliff: cost during and after 12-month student period must be identical
    assert arch_a.student_12m_incl_gst_inr == arch_a.post_promo_incl_gst_inr


def test_static_public_ip_breaks_500_budget_even_when_vm_scheduled():
    rows = {r.architecture.split(":")[0]: r for r in build_architecture_comparison()}
    arch_a_pip = rows["Architecture A-PIP (Comparison)"]
    assert arch_a_pip.meets_500_total is False
    assert arch_a_pip.post_promo_incl_gst_inr > TOTAL_CEILING_INR


def test_hybrid_postgresql_exceeds_500_post_promo_and_1gb_single_vm_rejected():
    rows = {r.architecture.split(":")[0]: r for r in build_architecture_comparison()}
    arch_b1 = rows["Architecture B1 (Hybrid + PostgreSQL)"]
    arch_c = rows["Architecture C (Rejected)"]
    assert arch_b1.student_12m_incl_gst_inr <= TOTAL_CEILING_INR
    assert arch_b1.post_promo_incl_gst_inr > 2000.0
    assert arch_b1.meets_500_total is False
    assert arch_c.meets_500_total is False


def test_bicep_template_enforces_zero_public_ip_and_budget_guardrails():
    bicep = (REPO_ROOT / "infra" / "azure" / "main.bicep").read_text(encoding="utf-8")
    assert "Microsoft.Network/publicIPAddresses" not in bicep
    assert "publicIpProvisioned bool = false" in bicep
    assert "DenyAllInboundInternet" in bicep
    assert "Standard_B1ms" in bicep
    assert "Standard_LRS" in bicep
    assert "Microsoft.Consumption/budgets" in bicep
    assert "NOT a hard spending cap" in bicep


def test_tunnel_compose_overlay_hardened_and_secret_free():
    compose = (REPO_ROOT / "docker-compose.tunnel.yml").read_text(encoding="utf-8")
    assert "CLOUDFLARE_TUNNEL_TOKEN:?" in compose
    assert "no-new-privileges:true" in compose
    assert "read_only: true" in compose
