"""Reusable external ecosystem integrations for CodeDNA V2."""

from .azure_blob_storage import (
    AzureBlobStorageAdapter,
    EncryptedBackupManifest,
    ObjectMetadata,
    StorageProvider,
    StorageProviderError,
    StoredObjectRef,
    build_backup_blob_name,
    build_user_scoped_blob_name,
    verify_backup_integrity,
)
from .base import IntegrationConnector, IntegrationReadiness, IntegrationRegistry, IntegrationStatus
from .competitive_companion import (
    CompetitiveCompanionConnector,
    CompetitiveCompanionValidationError,
    NormalizedImportedProblem,
    NormalizedSampleCase,
    normalize_competitive_companion_payload,
)
from .github_connector import (
    DiscoveredCppFile,
    GitHubReadOnlyConnector,
    GitHubWriteBackRequest,
    PullRequestValidationHook,
    build_github_oauth_authorize_url,
    filter_cpp_tree_entries,
    validate_write_back_guard,
    verify_github_webhook_signature,
)
from .import_service import (
    ProblemImportOutcome,
    list_actor_imports,
    normalize_competitive_companion_to_external,
    normalize_platform_import_request,
    upsert_imported_problem,
)
from .platforms import (
    AtCoderPlatformAdapter,
    CodeChefPlatformAdapter,
    CodeforcesPlatformAdapter,
    LeetCodePlatformAdapter,
    NormalizedExternalProblem,
    NormalizedSampleTestCase,
    PlatformAdapter,
    PlatformAdapterRegistry,
    PlatformCapabilities,
    build_default_platform_registry,
)
from .resilience import (
    IntegrationAuthExpiredError,
    IntegrationError,
    IntegrationMalformedResponseError,
    IntegrationPermanentError,
    IntegrationProviderDownError,
    IntegrationRateLimitError,
    IntegrationTimeoutError,
    RetryPolicy,
    execute_with_retry,
)


def build_default_integration_registry() -> IntegrationRegistry:
    registry = IntegrationRegistry()
    registry.register(CompetitiveCompanionConnector())
    registry.register(GitHubReadOnlyConnector())
    registry.register(AzureBlobStorageAdapter())
    return registry


__all__ = [
    "AtCoderPlatformAdapter",
    "AzureBlobStorageAdapter",
    "CodeChefPlatformAdapter",
    "CodeforcesPlatformAdapter",
    "CompetitiveCompanionConnector",
    "CompetitiveCompanionValidationError",
    "DiscoveredCppFile",
    "EncryptedBackupManifest",
    "GitHubReadOnlyConnector",
    "GitHubWriteBackRequest",
    "IntegrationAuthExpiredError",
    "IntegrationConnector",
    "IntegrationError",
    "IntegrationMalformedResponseError",
    "IntegrationPermanentError",
    "IntegrationProviderDownError",
    "IntegrationRateLimitError",
    "IntegrationReadiness",
    "IntegrationRegistry",
    "IntegrationStatus",
    "IntegrationTimeoutError",
    "LeetCodePlatformAdapter",
    "NormalizedExternalProblem",
    "NormalizedImportedProblem",
    "NormalizedSampleCase",
    "NormalizedSampleTestCase",
    "ObjectMetadata",
    "PlatformAdapter",
    "PlatformAdapterRegistry",
    "PlatformCapabilities",
    "ProblemImportOutcome",
    "PullRequestValidationHook",
    "RetryPolicy",
    "StorageProvider",
    "StorageProviderError",
    "StoredObjectRef",
    "build_backup_blob_name",
    "build_default_integration_registry",
    "build_default_platform_registry",
    "build_github_oauth_authorize_url",
    "build_user_scoped_blob_name",
    "execute_with_retry",
    "filter_cpp_tree_entries",
    "list_actor_imports",
    "normalize_competitive_companion_payload",
    "normalize_competitive_companion_to_external",
    "normalize_platform_import_request",
    "upsert_imported_problem",
    "validate_write_back_guard",
    "verify_backup_integrity",
    "verify_github_webhook_signature",
]
