"""CodeDNA-branded mobile-friendly HTML & plain-text transactional email templates."""

from __future__ import annotations

import html
from dataclasses import dataclass


@dataclass(frozen=True)
class RenderedEmail:
    template_name: str
    subject: str
    html_body: str
    text_body: str


def _wrap_html(title: str, body_html: str) -> str:
    safe_title = html.escape(title)
    return (
        "<!DOCTYPE html>"
        "<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{safe_title}</title></head>"
        "<body style=\"margin:0;padding:24px;background:#0b1020;color:#e5e7eb;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;\">"
        "<div style=\"max-width:560px;margin:0 auto;background:#111827;border:1px solid #1f2937;"
        "border-radius:10px;padding:28px;\">"
        "<div style=\"font-size:13px;letter-spacing:0.08em;text-transform:uppercase;color:#38bdf8;"
        "font-weight:700;margin-bottom:14px;\">CodeDNA &middot; Adversarial Coding Intelligence</div>"
        f"{body_html}"
        "<hr style=\"border:none;border-top:1px solid #1f2937;margin:24px 0 16px;\">"
        "<p style=\"font-size:12px;color:#9ca3af;margin:0;line-height:1.5;\">"
        "Security notice: CodeDNA will never ask for your password by email. "
        "If you did not request this email, you can safely ignore it."
        "</p></div></body></html>"
    )


def render_account_verification_email(*, display_name: str, verify_url: str, ttl_minutes: int) -> RenderedEmail:
    safe_name = html.escape(display_name or "Developer")
    safe_url = html.escape(verify_url, quote=True)
    subject = "Verify your CodeDNA email address"
    body_html = (
        f"<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Verify your email address</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "Thanks for creating a CodeDNA account. Confirm your email address to activate full "
        "access to your Programmer Workspace, Problem Setter suite, Validation History, and Mistake Memory."
        "</p>"
        f"<p style=\"margin:22px 0;\"><a href=\"{safe_url}\" style=\"display:inline-block;"
        "background:#0284c7;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;"
        "padding:12px 22px;border-radius:6px;\">Verify Email Address</a></p>"
        f"<p style=\"font-size:13px;color:#9ca3af;line-height:1.5;\">"
        f"This single-use link expires in {ttl_minutes} minutes. If the button does not work, copy and paste this link:<br>"
        f"<span style=\"word-break:break-all;color:#38bdf8;\">{safe_url}</span></p>"
    )
    text_body = (
        f"CodeDNA — Verify your email address\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        f"Confirm your email address to activate your CodeDNA account:\n{verify_url}\n\n"
        f"This single-use verification link expires in {ttl_minutes} minutes.\n"
        "If you did not create a CodeDNA account, you can safely ignore this email."
    )
    return RenderedEmail("account_verification", subject, _wrap_html(subject, body_html), text_body)


def render_verification_reminder_email(*, display_name: str, verify_url: str, ttl_minutes: int) -> RenderedEmail:
    safe_name = html.escape(display_name or "Developer")
    safe_url = html.escape(verify_url, quote=True)
    subject = "Reminder: Verify your CodeDNA email address"
    body_html = (
        "<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Complete your CodeDNA verification</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "You requested a fresh verification link for your CodeDNA account. Any previous unused link has been invalidated."
        "</p>"
        f"<p style=\"margin:22px 0;\"><a href=\"{safe_url}\" style=\"display:inline-block;"
        "background:#0284c7;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;"
        "padding:12px 22px;border-radius:6px;\">Verify Email Address</a></p>"
        f"<p style=\"font-size:13px;color:#9ca3af;line-height:1.5;\">"
        f"This single-use link expires in {ttl_minutes} minutes.<br>"
        f"<span style=\"word-break:break-all;color:#38bdf8;\">{safe_url}</span></p>"
    )
    text_body = (
        f"CodeDNA — Fresh Email Verification Link\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        f"Use this new single-use link (previous unused links are now invalid):\n{verify_url}\n\n"
        f"Expires in {ttl_minutes} minutes.\n"
        "If you did not request this email, you can safely ignore it."
    )
    return RenderedEmail("verification_reminder", subject, _wrap_html(subject, body_html), text_body)


def render_verification_confirmed_email(*, display_name: str, app_url: str) -> RenderedEmail:
    safe_name = html.escape(display_name or "Developer")
    safe_url = html.escape(app_url, quote=True)
    subject = "Your CodeDNA email is verified"
    body_html = (
        "<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Email verified successfully</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "Your email address is now verified. You can sign in and start testing C++17 solutions on CodeDNA."
        "</p>"
        f"<p style=\"margin:22px 0;\"><a href=\"{safe_url}\" style=\"display:inline-block;"
        "background:#059669;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;"
        "padding:12px 22px;border-radius:6px;\">Open CodeDNA</a></p>"
    )
    text_body = (
        f"CodeDNA — Email Verified\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        f"Your email address is now verified. Sign in at:\n{app_url}\n"
    )
    return RenderedEmail("verification_confirmed", subject, _wrap_html(subject, body_html), text_body)
