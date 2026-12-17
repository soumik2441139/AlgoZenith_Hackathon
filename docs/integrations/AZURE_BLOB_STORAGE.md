# Azure Blob Storage Integration & Encrypted Backup Architecture

## Architecture

- **Provider-Independent Contract:** `StorageProvider` Protocol in `backend/app/integrations/azure_blob_storage.py` (`put_object`, `get_object`, `delete_object`, `exists`, `get_metadata`, `list_objects`).
- **First Adapter:** `AzureBlobStorageAdapter` (Azure Managed Identity preferred via `DefaultAzureCredential`; falls back to connection string only if explicitly provided; **zero Cloudflare R2**).
- **Pipeline Independence:** Blob Storage is strictly decoupled from C++17 validation execution.

## Security Controls

- **Private Containers Only:** Never exposes container URLs as public anonymous resources.
- **TLS-Only:** Rejects any `AZURE_STORAGE_ACCOUNT_URL` not starting with `https://`.
- **Per-User Namespace Isolation:** `build_user_scoped_blob_name(profile_id, category, filename)` restricts user objects to `users/<profile_id>/{artifacts|exports|uploads}/<filename>` and blocks path traversal (`..`, `\`, leading `/`).
- **Allowlisted Content Types & Size Cap:** Rejects disallowed MIME types (e.g. `text/html`) and payloads exceeding `25 MiB`.
- **Fail-Closed:** Raises `StorageProviderError` when unconfigured or when `azure-storage-blob` / `azure-identity` packages are absent.

## Encrypted PostgreSQL Backup & Recovery Workflow

1. Export Neon PostgreSQL dump (`pg_dump --format=plain | gzip`).
2. Encrypt locally with AES-256-GCM / age key stored outside the database.
3. Compute `ciphertext_sha256` and upload to `backups/postgresql/<env>/<backup_id>.sql.gz.enc` with `retention_days` metadata (`EncryptedBackupManifest`).
4. Verify integrity with `verify_backup_integrity(ciphertext, expected_sha256)`.
5. Periodically rehearse restore into a disposable PostgreSQL database and alert on failures via Sentry.

## Estimated Monthly Cost (Central India, LRS Hot/Cool Tier)

| Resource | Estimated Usage | Estimated Cost (INR/month) |
|---|---|---:|
| Storage (LRS Hot/Cool, encrypted PG dumps + reports) | 1–5 GB | ₹2 – ₹12 / month |
| Write/Read/List Operations | < 50,000 ops/month | ₹1 – ₹5 / month |
| Intra-region Azure egress (Central India) | < 5 GB | ₹0 (free intra-region) |
| **Total Estimated Incremental Cost** | | **~₹3 – ₹17 / month** (well within ₹500/month budget) |

> **Status:** Code and contracts are implemented; no Azure Storage Account has been provisioned yet, and live upload/download/restore verification remains pending owner approval.
