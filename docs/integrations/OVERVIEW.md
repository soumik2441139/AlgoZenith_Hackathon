# CodeDNA V2 External Ecosystem Integrations — Overview

## Architecture

CodeDNA separates external ecosystem integrations into three distinct, non-overlapping categories:

1. **Competitive Programming Platforms** (`backend/app/integrations/platforms/` + `competitive_companion.py`)
   - Flow: `Platform Adapter → Validation & Normalization → Unified Import Service → PostgreSQL (problems + external_problem_imports) → Programmer / Problem Setter Workspace`
2. **Source Control — GitHub** (`backend/app/integrations/github_connector.py`)
   - Flow: `GitHub OAuth (Read-Only Default) → Authorized Repo/File Import → Programmer Workspace → Existing C++17 Validation Engine`
3. **Private Object Storage — Azure Blob Storage** (`backend/app/integrations/azure_blob_storage.py`)
   - Flow: `StorageProvider Protocol → AzureBlobStorageAdapter (Managed Identity, Private Container) → Encrypted PG Backups & Archived Reports`

## Core Design Invariants

- **Validation Engine Isolation:** Zero platform-specific code touches `validation-engine/`. External downtime never affects Programmer Mode or Problem Setter Mode.
- **No Unauthorized Scraping:** Every platform adapter uses official APIs, Competitive Companion JSON ingestion, or user-driven structured import.
- **Actor Isolation:** Every imported problem and external connection is strictly scoped to `profile_id` with unique constraints preventing duplicates.
- **Honest Status Reporting:** Integrations are never shown as "connected" merely because environment variables are set.

## API Endpoints Added

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/v1/integrations/status` | `GET` | Secret-free readiness status for all integrations and CP platforms |
| `/api/v1/integrations/platforms` | `GET` | Honest capability matrix for Codeforces, LeetCode, CodeChef, AtCoder |
| `/api/v1/integrations/problems/import` | `POST` | Unified idempotent external problem import (URL, platform payload, or Competitive Companion) |
| `/api/v1/integrations/problems/imports` | `GET` | Actor-scoped import history |
| `/api/v1/integrations/competitive-companion/import` | `POST` | Competitive Companion JSON ingestion + persistence |
| `/api/v1/integrations/github/status` | `GET` | Actor-scoped GitHub connection state (tokens never exposed) |
| `/api/v1/integrations/github/disconnect` | `POST` | Revoke/clear stored server-side GitHub token |
