"""Comprehensive offline regression & integration test suite for CodeDNA V2 External Ecosystem:
- Codeforces, LeetCode, CodeChef, AtCoder & Competitive Companion adapters
- Unified idempotent problem import with duplicate prevention & user-edit preservation
- Actor isolation for imported problems & GitHub connections
- Bounded retry / exponential backoff resilience (retryable vs permanent errors)
- GitHub OAuth URL builder, write-back confirmation guard, token redaction
- Azure Blob Storage namespaces, content-type allowlist & encrypted backup integrity

100% offline: zero live network calls, zero paid APIs, zero Git or Docker operations.
"""

from __future__ import annotations

import hashlib
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.integrations import (
    AtCoderPlatformAdapter,
    AzureBlobStorageAdapter,
    CodeChefPlatformAdapter,
    CodeforcesPlatformAdapter,
    GitHubReadOnlyConnector,
    GitHubWriteBackRequest,
    IntegrationAuthExpiredError,
    IntegrationPermanentError,
    IntegrationRateLimitError,
    LeetCodePlatformAdapter,
    RetryPolicy,
    StorageProviderError,
    build_backup_blob_name,
    build_default_platform_registry,
    build_github_oauth_authorize_url,
    build_user_scoped_blob_name,
    execute_with_retry,
    list_actor_imports,
    normalize_competitive_companion_to_external,
    normalize_platform_import_request,
    upsert_imported_problem,
    validate_write_back_guard,
    verify_backup_integrity,
)
from database.models import (
    Base,
    ExternalIntegrationConnection,
    ExternalProblemImport,
    Problem,
    Profile,
)


@pytest.fixture()
def in_memory_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    db.add_all(
        [
            Profile(profile_id="prof_alice", display_name="Alice"),
            Profile(profile_id="prof_bob", display_name="Bob"),
        ]
    )
    db.commit()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 1. Competitive Programming Platform Adapters (Zero Scraping)
# ---------------------------------------------------------------------------


def test_codeforces_url_parsing_and_official_api_normalization():
    adapter = CodeforcesPlatformAdapter()
    parsed = adapter.parse_url("https://codeforces.com/contest/1950/problem/C")
    assert parsed is not None
    assert parsed["external_problem_id"] == "1950C"

    api_payload = {
        "status": "OK",
        "result": {
            "problems": [
                {"contestId": 4, "index": "A", "name": "Watermelon", "rating": 800, "tags": ["brute force", "math"]},
                {"contestId": 71, "index": "A", "name": "Way Too Long Words", "rating": 800, "tags": ["strings"]},
            ]
        },
    }
    matches = adapter.normalize_api_problemset_response(api_payload, query="water", tag="math")
    assert len(matches) == 1
    assert matches[0]["external_problem_id"] == "4A"
    assert matches[0]["difficulty"] == "800"


def test_leetcode_codechef_atcoder_url_parsing_and_honest_capabilities():
    lc = LeetCodePlatformAdapter()
    assert lc.parse_url("https://leetcode.com/problems/two-sum/description/")["external_problem_id"] == "two-sum"
    assert lc.get_capabilities().supports_direct_statement_fetch is False

    cc = CodeChefPlatformAdapter()
    assert cc.parse_url("https://www.codechef.com/START100/problems/CHEF1")["external_problem_id"] == "START100:CHEF1"
    assert cc.get_capabilities().supports_direct_sample_fetch is False

    ac = AtCoderPlatformAdapter()
    assert ac.parse_url("https://atcoder.jp/contests/abc350/tasks/abc350_c")["external_problem_id"] == "abc350_c"
    assert ac.get_capabilities().supports_competitive_companion_import is True


def test_platform_registry_resolves_all_four_platforms_by_url():
    reg = build_default_platform_registry()
    assert reg.resolve_by_url("https://codeforces.com/problemset/problem/4/A")[0].platform_id == "codeforces"
    assert reg.resolve_by_url("https://leetcode.com/problems/valid-parentheses/")[0].platform_id == "leetcode"
    assert reg.resolve_by_url("https://www.codechef.com/problems/FLOW001")[0].platform_id == "codechef"
    assert reg.resolve_by_url("https://atcoder.jp/contests/abc300/tasks/abc300_a")[0].platform_id == "atcoder"


# ---------------------------------------------------------------------------
# 2. Unified Idempotent Import, Duplicate Prevention & User-Edit Preservation
# ---------------------------------------------------------------------------


def test_idempotent_import_prevents_duplicates_and_preserves_user_edits(in_memory_db):
    cc_payload = {
        "name": "A. Watermelon",
        "group": "Codeforces - Codeforces Beta Round 4",
        "url": "https://codeforces.com/problemset/problem/4/A",
        "timeLimit": 1000,
        "memoryLimit": 64,
        "tests": [{"input": "8\n", "output": "YES\n"}],
    }
    ext = normalize_competitive_companion_to_external(cc_payload)
    assert ext.platform == "codeforces"
    assert ext.external_problem_id == "4A"

    first = upsert_imported_problem(in_memory_db, profile_id="prof_alice", normalized=ext)
    assert first.action == "created"
    assert first.sample_count == 1

    # Exact duplicate import returns unchanged and does NOT create a second row
    dup = upsert_imported_problem(in_memory_db, profile_id="prof_alice", normalized=ext)
    assert dup.action == "unchanged"
    assert dup.problem_id == first.problem_id
    assert in_memory_db.query(ExternalProblemImport).count() == 1

    # Verify official sample attribution
    prob = in_memory_db.get(Problem, first.problem_id)
    assert prob.sample_cases[0]["source"] == "official_sample"

    # Simulate user modifying the imported problem
    imp_row = in_memory_db.query(ExternalProblemImport).filter_by(import_id=first.import_id).one()
    imp_row.user_modified = True
    prob.statement = "User customized notes for Watermelon"
    in_memory_db.commit()

    # Re-importing updated metadata must preserve user-customized statement
    updated_ext = normalize_platform_import_request(
        platform="codeforces",
        payload={
            "url": "https://codeforces.com/problemset/problem/4/A",
            "title": "Watermelon (Updated)",
            "statement": "Overwritten statement that must NOT replace user edit",
            "tags": ["math", "brute force"],
        },
    )
    res = upsert_imported_problem(in_memory_db, profile_id="prof_alice", normalized=updated_ext)
    assert res.action == "updated"
    assert res.user_modified_preserved is True
    in_memory_db.refresh(prob)
    assert prob.statement == "User customized notes for Watermelon"


def test_actor_isolation_between_alice_and_bob_imports(in_memory_db):
    ext = normalize_platform_import_request(
        url="https://atcoder.jp/contests/abc350/tasks/abc350_a",
        payload={"title": "Past ABCs"},
    )
    a_res = upsert_imported_problem(in_memory_db, profile_id="prof_alice", normalized=ext)
    b_res = upsert_imported_problem(in_memory_db, profile_id="prof_bob", normalized=ext)
    assert a_res.problem_id != b_res.problem_id
    assert len(list_actor_imports(in_memory_db, profile_id="prof_alice")) == 1
    assert len(list_actor_imports(in_memory_db, profile_id="prof_bob")) == 1


# ---------------------------------------------------------------------------
# 3. Resilience: Bounded Retries & Non-Retryable Permanent Failures
# ---------------------------------------------------------------------------


def test_execute_with_retry_retries_rate_limit_and_stops_on_permanent():
    slept: list[float] = []
    attempts = {"count": 0}

    def flaky():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise IntegrationRateLimitError("429 Too Many Requests", retry_after_seconds=0.1)
        return "ok"

    result = execute_with_retry(
        flaky,
        policy=RetryPolicy(max_attempts=3, base_delay_seconds=0.05, max_delay_seconds=1.0),
        sleep_fn=slept.append,
    )
    assert result == "ok"
    assert len(slept) == 2

    perm_attempts = {"count": 0}

    def permanent_fail():
        perm_attempts["count"] += 1
        raise IntegrationAuthExpiredError("Token revoked")

    with pytest.raises(IntegrationAuthExpiredError):
        execute_with_retry(permanent_fail, sleep_fn=slept.append)
    assert perm_attempts["count"] == 1  # Must NEVER retry non-retryable auth error


# ---------------------------------------------------------------------------
# 4. GitHub OAuth, Write-Back Confirmation Guard & Token Redaction
# ---------------------------------------------------------------------------


def test_github_oauth_url_and_writeback_guard():
    url = build_github_oauth_authorize_url(
        client_id="Iv1.testclient",
        redirect_uri="https://codedna.example.com/api/v1/integrations/github/callback",
        state="a" * 24,
    )
    assert "github.com/login/oauth/authorize" in url
    assert "scope=read%3Auser+public_repo" in url

    # Write-back without explicit user confirmation must fail closed
    unconfirmed = GitHubWriteBackRequest(
        owner="alice",
        repo="cp-solutions",
        branch="main",
        file_path="cf/4A.cpp",
        content="int main() {}",
        commit_message="fix overflow",
        user_confirmed=False,
    )
    with pytest.raises(IntegrationPermanentError):
        validate_write_back_guard(unconfirmed, granted_scopes=["public_repo"])

    confirmed = GitHubWriteBackRequest(
        owner="alice",
        repo="cp-solutions",
        branch="main",
        file_path="cf/4A.cpp",
        content="int main() {}",
        commit_message="fix overflow",
        user_confirmed=True,
    )
    validate_write_back_guard(confirmed, granted_scopes=["public_repo"])


def test_github_connection_serialization_never_exposes_token():
    conn = ExternalIntegrationConnection(
        connection_id="conn_1",
        profile_id="prof_alice",
        provider="github",
        status="connected",
        external_username="alice-dev",
        scopes=["read:user", "public_repo"],
        encrypted_access_token="enc_super_secret_token_value",
    )
    sanitized = GitHubReadOnlyConnector().sanitize_connection_record(conn)
    assert sanitized["external_username"] == "alice-dev"
    assert sanitized["has_token_stored"] is True
    assert "encrypted_access_token" not in sanitized
    assert "enc_super_secret_token_value" not in str(sanitized)


# ---------------------------------------------------------------------------
# 5. Azure Blob Storage Namespaces, Content-Type & Encrypted Backup Integrity
# ---------------------------------------------------------------------------


def test_azure_blob_namespaces_backup_integrity_and_content_type():
    assert (
        build_user_scoped_blob_name("prof_alice", "exports", "session_1.json")
        == "users/prof_alice/exports/session_1.json"
    )
    with pytest.raises(StorageProviderError):
        build_user_scoped_blob_name("prof_alice", "exports", "../../other_user/secret.json")

    blob = build_backup_blob_name("staging", "pg_20261217_001")
    assert blob == "backups/postgresql/staging/pg_20261217_001.sql.gz.enc"

    ciphertext = b"encrypted-postgres-dump-bytes"
    digest = hashlib.sha256(ciphertext).hexdigest()
    assert verify_backup_integrity(ciphertext, digest) is True
    assert verify_backup_integrity(b"tampered", digest) is False

    adapter = AzureBlobStorageAdapter(account_url="https://codedna.blob.core.windows.net")
    with pytest.raises(StorageProviderError):
        adapter.put_object("users/prof_alice/uploads/evil.html", b"<script>", content_type="text/html")
