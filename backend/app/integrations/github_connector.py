"""GitHub App / OAuth connector for C++ solution import and future PR/CI workflows.

Security & scope invariants:
- Initial scope is strictly read-only (`read:user`, `public_repo` or repo read-only App installation).
- Access tokens are kept strictly server-side (never returned to the frontend).
- Any optional write-back (saving a corrected solution) requires explicit `user_confirmed=True`
  AND explicit write scope; unrestricted automatic commits are strictly prohibited.
- Webhook payloads are verified via constant-time HMAC-SHA256 (`X-Hub-Signature-256`).
- Private repository source code is never sent to external AI providers without explicit user consent.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .base import IntegrationReadiness, IntegrationStatus
from .resilience import IntegrationPermanentError

ALLOWED_CPP_EXTENSIONS = (".cpp", ".cc", ".cxx", ".hpp", ".h")
MAX_DISCOVERED_FILES = 100
DEFAULT_READONLY_SCOPES = ("read:user", "public_repo")


@dataclass(frozen=True)
class DiscoveredCppFile:
    """Read-only repository file descriptor for C++ solution import."""

    path: str
    sha: str
    size_bytes: int


@dataclass(frozen=True)
class GitHubWriteBackRequest:
    """Explicitly user-confirmed write-back request (never auto-committed)."""

    owner: str
    repo: str
    branch: str
    file_path: str
    content: str
    commit_message: str
    user_confirmed: bool = False


@dataclass(frozen=True)
class PullRequestValidationHook:
    """Extension contract for future GitHub PR / Actions automated validation checks."""

    owner: str
    repo: str
    pr_number: int
    head_sha: str
    changed_cpp_files: List[str] = field(default_factory=list)


def verify_github_webhook_signature(
    payload_body: bytes,
    signature_header: str | None,
    webhook_secret: str | None,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 header using constant-time HMAC comparison."""
    if not signature_header or not webhook_secret:
        return False
    if not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        webhook_secret.encode("utf-8"),
        payload_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def filter_cpp_tree_entries(
    entries: Sequence[dict],
    max_file_bytes: int = 128 * 1024,
) -> List[DiscoveredCppFile]:
    """Filter GitHub tree entries to safe, bounded read-only C++ source files."""
    discovered: List[DiscoveredCppFile] = []
    for entry in entries:
        if entry.get("type") != "blob":
            continue
        path = str(entry.get("path") or "")
        if not path or path.startswith("/") or ".." in path.split("/"):
            continue
        if not path.lower().endswith(ALLOWED_CPP_EXTENSIONS):
            continue
        size = int(entry.get("size") or 0)
        if size <= 0 or size > max_file_bytes:
            continue
        discovered.append(
            DiscoveredCppFile(
                path=path,
                sha=str(entry.get("sha") or ""),
                size_bytes=size,
            )
        )
        if len(discovered) >= MAX_DISCOVERED_FILES:
            break
    return discovered


def build_github_oauth_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    scopes: Sequence[str] = DEFAULT_READONLY_SCOPES,
) -> str:
    """Construct a least-privilege GitHub OAuth authorization URL."""
    if not client_id.strip():
        raise IntegrationPermanentError("GITHUB_APP_CLIENT_ID is required to start OAuth.")
    if not redirect_uri.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise IntegrationPermanentError("Invalid OAuth redirect_uri.")
    if not state.strip() or len(state.strip()) < 16:
        raise IntegrationPermanentError("OAuth state parameter must be at least 16 characters.")
    params = urllib.parse.urlencode(
        {
            "client_id": client_id.strip(),
            "redirect_uri": redirect_uri.strip(),
            "scope": " ".join(scopes),
            "state": state.strip(),
        }
    )
    return f"https://github.com/login/oauth/authorize?{params}"


def validate_write_back_guard(req: GitHubWriteBackRequest, granted_scopes: Sequence[str]) -> None:
    """Enforce explicit user confirmation and write-scope authorization before any repo write."""
    if not req.user_confirmed:
        raise IntegrationPermanentError(
            "Explicit user confirmation is required before saving changes back to GitHub."
        )
    if ".." in req.file_path.split("/") or req.file_path.startswith("/"):
        raise IntegrationPermanentError("Invalid repository file path.")
    if not req.file_path.lower().endswith(ALLOWED_CPP_EXTENSIONS):
        raise IntegrationPermanentError("Write-back is restricted to C++ source files.")
    if not any(s in {"repo", "public_repo", "contents:write"} for s in granted_scopes):
        raise IntegrationPermanentError("Connected GitHub account does not have write permission.")


class GitHubReadOnlyConnector:
    """GitHub connector reporting honest configuration and OAuth readiness."""

    integration_id = "github_readonly"
    display_name = "GitHub Repository Connector (Read-Only)"
    category = "source_control"

    def get_status(self) -> IntegrationStatus:
        client_id = os.getenv("GITHUB_APP_CLIENT_ID", "").strip()
        client_secret = os.getenv("GITHUB_APP_CLIENT_SECRET", "").strip()
        webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
        enabled = os.getenv("GITHUB_INTEGRATION_ENABLED", "false").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        missing: List[str] = []
        if not client_id:
            missing.append("GITHUB_APP_CLIENT_ID")
        if not client_secret:
            missing.append("GITHUB_APP_CLIENT_SECRET")
        if not webhook_secret:
            missing.append("GITHUB_WEBHOOK_SECRET")

        if not enabled:
            readiness = IntegrationReadiness.FOUNDATION_ONLY
            summary = "Read-only GitHub connector installed; disabled by default (GITHUB_INTEGRATION_ENABLED=false)."
        elif missing:
            readiness = IntegrationReadiness.CONFIGURED_AWAITING_CREDENTIALS
            summary = "GitHub connector enabled but missing OAuth App / webhook credentials."
        else:
            readiness = IntegrationReadiness.CONFIGURED_AWAITING_CREDENTIALS
            summary = "GitHub OAuth credentials present; awaiting user OAuth authorization and live verification."

        return IntegrationStatus(
            integration_id=self.integration_id,
            display_name=self.display_name,
            category=self.category,
            readiness=readiness,
            enabled=enabled,
            summary=summary,
            capabilities=[
                "oauth_least_privilege_readonly",
                "readonly_cpp_file_discovery",
                "explicit_confirmation_writeback_guard",
                "hmac_sha256_webhook_verification",
                "pr_and_actions_extension_contract",
            ],
            missing_configuration=missing,
        )

    def sanitize_connection_record(self, conn: Any) -> Dict[str, Any]:
        """Serialize ExternalIntegrationConnection safely (NEVER exposes access tokens)."""
        return {
            "provider": conn.provider,
            "status": conn.status,
            "external_username": conn.external_username,
            "scopes": list(conn.scopes or []),
            "last_synced_at": conn.last_synced_at.isoformat() if conn.last_synced_at else None,
            "revoked_at": conn.revoked_at.isoformat() if conn.revoked_at else None,
            "has_token_stored": bool(conn.encrypted_access_token),
        }
