"""Provider-independent Object Storage interface and Azure Blob Storage adapter.

Design contract:
- Uses Microsoft Azure Blob Storage exclusively (zero Cloudflare R2).
- Independent of the C++17 validation execution pipeline.
- Enforces private containers, Managed Identity preferred, TLS-only endpoints,
  per-user object namespaces, file-type & size limits, path-traversal prevention,
  and encrypted PostgreSQL backup integrity verification.
- Fails closed when unconfigured or when the optional azure-storage-blob SDK
  is not installed.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Protocol, runtime_checkable

from .base import IntegrationReadiness, IntegrationStatus

MAX_ARTIFACT_BYTES = 25 * 1024 * 1024  # 25 MiB default safety cap
DEFAULT_RETENTION_DAYS = 30
ALLOWED_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/json",
        "application/gzip",
        "application/x-gzip",
        "text/plain",
        "text/markdown",
        "application/pdf",
    }
)


class StorageProviderError(RuntimeError):
    """Raised when storage configuration, authorization, bounds, or I/O fails."""


@dataclass(frozen=True)
class StoredObjectRef:
    """Reference to an object stored in a private container."""

    provider: str
    container: str
    blob_name: str
    size_bytes: int
    sha256: str
    retention_days: int
    content_type: str = "application/octet-stream"
    metadata: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ObjectMetadata:
    """Normalized metadata for an existing object."""

    blob_name: str
    size_bytes: int
    content_type: str
    sha256: Optional[str]
    metadata: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class EncryptedBackupManifest:
    """Metadata record for an encrypted PostgreSQL backup archived in Azure Blob Storage."""

    backup_id: str
    blob_name: str
    database_engine: str
    encryption_algorithm: str
    ciphertext_sha256: str
    size_bytes: int
    retention_days: int
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def build_user_scoped_blob_name(profile_id: str, category: str, filename: str) -> str:
    """Enforce strict per-user namespace isolation (`users/<profile_id>/<category>/<filename>`)."""
    clean_profile = profile_id.strip()
    clean_cat = category.strip().strip("/")
    clean_file = filename.strip().lstrip("/")
    if not clean_profile or "/" in clean_profile or ".." in clean_profile:
        raise StorageProviderError("Invalid profile_id for storage namespace.")
    if clean_cat not in {"artifacts", "exports", "uploads"}:
        raise StorageProviderError(f"Unsupported user storage category: {category!r}")
    if not clean_file or ".." in clean_file.split("/") or clean_file.startswith("/"):
        raise StorageProviderError(f"Invalid filename for storage namespace: {filename!r}")
    return f"users/{clean_profile}/{clean_cat}/{clean_file}"


def build_backup_blob_name(environment: str, backup_id: str) -> str:
    """Construct a structured private blob path for encrypted PostgreSQL backups."""
    env_clean = environment.strip().lower()
    if env_clean not in {"staging", "production", "development"}:
        raise StorageProviderError(f"Invalid backup environment: {environment!r}")
    clean_id = backup_id.strip()
    if not clean_id or "/" in clean_id or ".." in clean_id:
        raise StorageProviderError(f"Invalid backup_id: {backup_id!r}")
    return f"backups/postgresql/{env_clean}/{clean_id}.sql.gz.enc"


def verify_backup_integrity(ciphertext: bytes, expected_sha256: str) -> bool:
    """Verify encrypted backup integrity against its recorded SHA-256 digest."""
    actual = hashlib.sha256(ciphertext).hexdigest()
    return actual == expected_sha256.strip().lower()


@runtime_checkable
class StorageProvider(Protocol):
    """Provider-independent contract for private artifact & backup object storage."""

    provider_id: str

    def put_object(
        self,
        blob_name: str,
        payload: bytes,
        *,
        content_type: str = "application/octet-stream",
        retention_days: int = DEFAULT_RETENTION_DAYS,
        metadata: Optional[Dict[str, str]] = None,
    ) -> StoredObjectRef: ...

    def get_object(self, blob_name: str) -> bytes: ...

    def delete_object(self, blob_name: str) -> bool: ...

    def exists(self, blob_name: str) -> bool: ...

    def get_metadata(self, blob_name: str) -> ObjectMetadata: ...

    def list_objects(self, authorized_prefix: str, *, limit: int = 100) -> List[str]: ...


class AzureBlobStorageAdapter:
    """Azure Blob Storage adapter (Managed Identity preferred, private containers, fail-closed)."""

    provider_id = "azure_blob"
    integration_id = "azure_blob_storage"
    display_name = "Azure Blob Storage"
    category = "object_storage"

    def __init__(
        self,
        *,
        account_url: Optional[str] = None,
        container_name: Optional[str] = None,
        connection_string: Optional[str] = None,
        max_artifact_bytes: int = MAX_ARTIFACT_BYTES,
    ) -> None:
        self.account_url = (
            account_url
            if account_url is not None
            else os.getenv("AZURE_STORAGE_ACCOUNT_URL", "").strip()
        )
        self.container_name = (
            container_name
            if container_name is not None
            else os.getenv("AZURE_STORAGE_CONTAINER", "codedna-artifacts").strip()
        )
        self._connection_string = (
            connection_string
            if connection_string is not None
            else os.getenv("AZURE_STORAGE_CONNECTION_STRING", "").strip()
        )
        self.max_artifact_bytes = max_artifact_bytes

    def _validate_blob_name(self, blob_name: str) -> str:
        clean = blob_name.strip().lstrip("/")
        if not clean or ".." in clean.split("/") or "\\" in clean or len(clean) > 512:
            raise StorageProviderError(f"Invalid blob name: {blob_name!r}")
        return clean

    def _validate_prefix(self, prefix: str) -> str:
        clean = prefix.strip().lstrip("/")
        if not clean or ".." in clean.split("/") or "\\" in clean:
            raise StorageProviderError(f"Invalid authorized namespace prefix: {prefix!r}")
        return clean

    def _validate_configuration(self) -> None:
        if self.account_url and not self.account_url.startswith("https://"):
            raise StorageProviderError("AZURE_STORAGE_ACCOUNT_URL must use https://")
        if not self.account_url and not self._connection_string:
            raise StorageProviderError(
                "Azure Blob Storage is not configured "
                "(set AZURE_STORAGE_ACCOUNT_URL with Managed Identity or AZURE_STORAGE_CONNECTION_STRING)"
            )
        if not self.container_name:
            raise StorageProviderError("AZURE_STORAGE_CONTAINER must not be empty")

    def _build_container_client(self):
        self._validate_configuration()
        try:
            from azure.storage.blob import BlobServiceClient  # type: ignore
        except ImportError as exc:
            raise StorageProviderError(
                "azure-storage-blob package is not installed; fail-closed"
            ) from exc

        if self.account_url and not self._connection_string:
            try:
                from azure.identity import DefaultAzureCredential  # type: ignore
            except ImportError as exc:
                raise StorageProviderError(
                    "azure-identity package is required for Managed Identity auth"
                ) from exc
            service_client = BlobServiceClient(
                account_url=self.account_url,
                credential=DefaultAzureCredential(),
            )
        else:
            service_client = BlobServiceClient.from_connection_string(self._connection_string)
        return service_client.get_container_client(self.container_name)

    def put_object(
        self,
        blob_name: str,
        payload: bytes,
        *,
        content_type: str = "application/octet-stream",
        retention_days: int = DEFAULT_RETENTION_DAYS,
        metadata: Optional[Dict[str, str]] = None,
    ) -> StoredObjectRef:
        clean_name = self._validate_blob_name(blob_name)
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise StorageProviderError(f"Disallowed content_type: {content_type!r}")
        if len(payload) > self.max_artifact_bytes:
            raise StorageProviderError(
                f"Payload size {len(payload)} exceeds max_artifact_bytes ({self.max_artifact_bytes})"
            )
        if retention_days < 1 or retention_days > 3650:
            raise StorageProviderError("retention_days must be between 1 and 3650")

        digest = hashlib.sha256(payload).hexdigest()
        merged_meta = {str(k): str(v) for k, v in (metadata or {}).items()}
        merged_meta["sha256"] = digest
        merged_meta["retention_days"] = str(retention_days)

        container_client = self._build_container_client()
        blob_client = container_client.get_blob_client(clean_name)
        blob_client.upload_blob(
            payload,
            overwrite=True,
            content_type=content_type,
            metadata=merged_meta,
        )
        return StoredObjectRef(
            provider=self.provider_id,
            container=self.container_name,
            blob_name=clean_name,
            size_bytes=len(payload),
            sha256=digest,
            retention_days=retention_days,
            content_type=content_type,
            metadata=merged_meta,
        )

    def get_object(self, blob_name: str) -> bytes:
        clean_name = self._validate_blob_name(blob_name)
        container_client = self._build_container_client()
        blob_client = container_client.get_blob_client(clean_name)
        return blob_client.download_blob().readall()

    def delete_object(self, blob_name: str) -> bool:
        clean_name = self._validate_blob_name(blob_name)
        container_client = self._build_container_client()
        blob_client = container_client.get_blob_client(clean_name)
        blob_client.delete_blob()
        return True

    def exists(self, blob_name: str) -> bool:
        clean_name = self._validate_blob_name(blob_name)
        container_client = self._build_container_client()
        blob_client = container_client.get_blob_client(clean_name)
        return bool(blob_client.exists())

    def get_metadata(self, blob_name: str) -> ObjectMetadata:
        clean_name = self._validate_blob_name(blob_name)
        container_client = self._build_container_client()
        blob_client = container_client.get_blob_client(clean_name)
        props = blob_client.get_blob_properties()
        meta = dict(getattr(props, "metadata", None) or {})
        return ObjectMetadata(
            blob_name=clean_name,
            size_bytes=int(getattr(props, "size", 0) or 0),
            content_type=str(getattr(getattr(props, "content_settings", None), "content_type", "application/octet-stream")),
            sha256=meta.get("sha256"),
            metadata=meta,
        )

    def list_objects(self, authorized_prefix: str, *, limit: int = 100) -> List[str]:
        clean_prefix = self._validate_prefix(authorized_prefix)
        container_client = self._build_container_client()
        names: List[str] = []
        for blob in container_client.list_blobs(name_starts_with=clean_prefix):
            names.append(str(blob.name))
            if len(names) >= max(1, min(limit, 500)):
                break
        return names

    def get_status(self) -> IntegrationStatus:
        enabled = os.getenv("AZURE_STORAGE_ENABLED", "false").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        missing: List[str] = []
        if not self.account_url and not self._connection_string:
            missing.append("AZURE_STORAGE_ACCOUNT_URL (Managed Identity preferred)")
        if not self.container_name:
            missing.append("AZURE_STORAGE_CONTAINER")

        if not enabled:
            readiness = IntegrationReadiness.FOUNDATION_ONLY
            summary = "Azure Blob Storage adapter installed (private containers, TLS-only, Managed Identity preferred); disabled by default."
        elif missing:
            readiness = IntegrationReadiness.CONFIGURED_AWAITING_CREDENTIALS
            summary = "Azure Blob Storage enabled but missing storage account URL/container configuration."
        else:
            readiness = IntegrationReadiness.CONFIGURED_AWAITING_CREDENTIALS
            summary = "Azure Blob Storage configured; awaiting live container & RBAC verification."

        return IntegrationStatus(
            integration_id=self.integration_id,
            display_name=self.display_name,
            category=self.category,
            readiness=readiness,
            enabled=enabled,
            summary=summary,
            capabilities=[
                "private_container_storage",
                "managed_identity_preferred",
                "per_user_namespace_isolation",
                "encrypted_postgresql_backup_contract",
                "sha256_integrity_verification",
                "retention_policy_tagging",
            ],
            missing_configuration=missing,
        )
