"""Safe, content-addressed compilation artifact cache (immutable ELF binaries only).

Security & correctness invariants:
  - Disabled by default (`FF_COMPILE_CACHE=false`).
  - Caches ONLY immutable compiled ELF artifacts — NEVER caches validation verdicts!
  - Content-addressed key includes: tenant_scope, source SHA-256, language, compiler version,
    compiler flags, target arch, and immutable runtime image digest.
  - Never trusts user-supplied cache keys; enforces strict max artifact size, total entry cap,
    and TTL expiration; validates ELF magic + SHA-256 integrity on read to prevent cache poisoning.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class CacheKeySpec:
    tenant_scope: str  # user/profile ID or "trusted_reference" (prevents cross-user leakage)
    source_code: str
    language: str
    compiler_version: str
    compiler_flags: tuple[str, ...]
    target_arch: str
    runtime_image_digest: str


@dataclass(frozen=True)
class CachedArtifact:
    cache_key: str
    elf_bytes: bytes
    elf_sha256: str
    created_at_mono: float
    expires_at_mono: float


def compute_compile_cache_key(spec: CacheKeySpec) -> str:
    """Compute a deterministic, tamper-resistant content-addressed cache key."""
    payload = {
        "v": 1,
        "tenant": spec.tenant_scope.strip(),
        "source_sha256": hashlib.sha256(spec.source_code.encode("utf-8")).hexdigest(),
        "language": spec.language.strip().lower(),
        "compiler_version": spec.compiler_version.strip(),
        "compiler_flags": list(spec.compiler_flags),
        "target_arch": spec.target_arch.strip().lower(),
        "runtime_image_digest": spec.runtime_image_digest.strip(),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class SafeCompilationCache:
    """Bounded, tenant-scoped, TTL-enforced immutable ELF artifact cache."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        max_entries: int = 128,
        max_artifact_bytes: int = 1024 * 1024,
        ttl_seconds: float = 900.0,
    ) -> None:
        self.enabled = bool(enabled)
        self.max_entries = max(1, int(max_entries))
        self.max_artifact_bytes = max(1024, int(max_artifact_bytes))
        self.ttl_seconds = max(10.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._store: dict[str, CachedArtifact] = {}

    def get(self, spec: CacheKeySpec) -> bytes | None:
        if not self.enabled:
            return None
        key = compute_compile_cache_key(spec)
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            if now >= entry.expires_at_mono:
                self._store.pop(key, None)
                return None
            # Integrity & poisoning guard
            if not entry.elf_bytes.startswith(b"\x7fELF"):
                self._store.pop(key, None)
                return None
            if hashlib.sha256(entry.elf_bytes).hexdigest() != entry.elf_sha256:
                self._store.pop(key, None)
                return None
            return entry.elf_bytes

    def put(self, spec: CacheKeySpec, elf_bytes: bytes) -> bool:
        if not self.enabled:
            return False
        if not elf_bytes.startswith(b"\x7fELF") or len(elf_bytes) > self.max_artifact_bytes:
            return False
        key = compute_compile_cache_key(spec)
        now = time.monotonic()
        entry = CachedArtifact(
            cache_key=key,
            elf_bytes=bytes(elf_bytes),
            elf_sha256=hashlib.sha256(elf_bytes).hexdigest(),
            created_at_mono=now,
            expires_at_mono=now + self.ttl_seconds,
        )
        with self._lock:
            if len(self._store) >= self.max_entries and key not in self._store:
                oldest_key = min(self._store, key=lambda k: self._store[k].created_at_mono)
                self._store.pop(oldest_key, None)
            self._store[key] = entry
        return True
