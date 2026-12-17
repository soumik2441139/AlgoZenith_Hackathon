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


def render_signup_otp_email(*, display_name: str, otp_code: str, ttl_minutes: int) -> RenderedEmail:
    """Render high-contrast, mobile-friendly HTML & plain-text signup verification OTP email."""
    safe_name = html.escape(display_name or "Developer")
    safe_otp = html.escape(otp_code)
    subject = "Your CodeDNA verification code"
    body_html = (
        "<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Verify your email address</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "Welcome to CodeDNA. Use the verification code below to complete your registration:"
        "</p>"
        "<div style=\"margin:24px 0;padding:18px 20px;background:#0c0c0d;border:1px solid #f97316;"
        "border-radius:8px;text-align:center;\">"
        f"<div style=\"font-family:'JetBrains Mono',SFMono-Regular,Consolas,monospace;font-size:32px;"
        f"font-weight:700;letter-spacing:0.28em;color:#f9fafb;\">{safe_otp}</div>"
        "</div>"
        f"<p style=\"font-size:13px;color:#d1d5db;line-height:1.6;\">"
        f"This code expires in <strong>{ttl_minutes} minutes</strong> and can only be used once."
        "</p>"
        "<p style=\"font-size:13px;color:#9ca3af;line-height:1.5;\">"
        "For your security, never share this code with anyone. "
        "CodeDNA &mdash; Build better. Understand deeper."
        "</p>"
    )
    text_body = (
        "Welcome to CodeDNA.\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        "Use the following verification code to complete your registration:\n\n"
        f"{otp_code}\n\n"
        f"This code expires in {ttl_minutes} minutes.\n"
        "For your security, do not share this code with anyone.\n"
        "If you did not request this verification, you can ignore this email.\n\n"
        "CodeDNA — Build better. Understand deeper.\n"
    )
    return RenderedEmail("signup_otp", subject, _wrap_html(subject, body_html), text_body)


def render_password_reset_otp_email(*, display_name: str, otp_code: str, ttl_minutes: int) -> RenderedEmail:
    """Render distinct purpose-bound password recovery OTP email."""
    safe_name = html.escape(display_name or "Developer")
    safe_otp = html.escape(otp_code)
    subject = "Your CodeDNA password reset code"
    body_html = (
        "<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Password reset requested</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "We received a request to reset your CodeDNA password. Enter the code below to continue:"
        "</p>"
        "<div style=\"margin:24px 0;padding:18px 20px;background:#0c0c0d;border:1px solid #f97316;"
        "border-radius:8px;text-align:center;\">"
        f"<div style=\"font-family:'JetBrains Mono',SFMono-Regular,Consolas,monospace;font-size:32px;"
        f"font-weight:700;letter-spacing:0.28em;color:#f9fafb;\">{safe_otp}</div>"
        "</div>"
        f"<p style=\"font-size:13px;color:#d1d5db;line-height:1.6;\">"
        f"This password-reset code expires in <strong>{ttl_minutes} minutes</strong> and can only be used once."
        "</p>"
        "<p style=\"font-size:13px;color:#9ca3af;line-height:1.5;\">"
        "If you did not request a password reset, you can safely ignore this email — your password will not change."
        "</p>"
    )
    text_body = (
        "CodeDNA — Password Reset Code\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        "Use the following code to reset your CodeDNA password:\n\n"
        f"{otp_code}\n\n"
        f"This code expires in {ttl_minutes} minutes and can only be used once.\n"
        "If you did not request a password reset, ignore this email.\n"
    )
    return RenderedEmail("password_reset_otp", subject, _wrap_html(subject, body_html), text_body)


def render_password_reset_confirmed_email(*, display_name: str, app_url: str) -> RenderedEmail:
    """Render confirmation email sent after a password reset completes."""
    safe_name = html.escape(display_name or "Developer")
    safe_url = html.escape(app_url, quote=True)
    subject = "Your CodeDNA password was changed"
    body_html = (
        "<h1 style=\"font-size:20px;margin:0 0 12px;color:#f9fafb;\">Password updated</h1>"
        f"<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">Hi {safe_name},</p>"
        "<p style=\"font-size:14px;line-height:1.6;color:#d1d5db;\">"
        "Your CodeDNA password has been reset and all prior sessions have been signed out for your security."
        "</p>"
        f"<p style=\"margin:22px 0;\"><a href=\"{safe_url}\" style=\"display:inline-block;"
        "background:#f97316;color:#0c0c0d;text-decoration:none;font-weight:700;font-size:14px;"
        "padding:12px 22px;border-radius:6px;\">Sign In to CodeDNA</a></p>"
    )
    text_body = (
        "CodeDNA — Password Updated\n\n"
        f"Hi {display_name or 'Developer'},\n\n"
        f"Your password has been reset and existing sessions were signed out. Sign in at:\n{app_url}\n"
    )
    return RenderedEmail("password_reset_confirmed", subject, _wrap_html(subject, body_html), text_body)
