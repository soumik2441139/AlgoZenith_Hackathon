"""Versioned Language / Toolchain Abstraction (decoupled from execution providers).

Modal, Daytona, and Docker are execution providers.
C++17 (and future languages) are versioned runtime/toolchain specifications.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LanguageToolchain:
    language_id: str
    display_name: str
    language_version: str
    compiler_name: str
    compiler_version: str
    compiler_flags: tuple[str, ...]
    source_filename: str
    entrypoint_path: str
    compile_memory_mib: int
    run_memory_mib: int
    default_compile_timeout_s: float
    default_run_timeout_s: float
    max_output_bytes: int


CPP17_TOOLCHAIN = LanguageToolchain(
    language_id="cpp17",
    display_name="C++17 (GCC)",
    language_version="ISO C++17",
    compiler_name="g++",
    compiler_version="g++ (Debian/GCC 12+ pinned in sandbox digest)",
    compiler_flags=("-std=c++17", "-O2", "-pipe"),
    source_filename="submission.cpp",
    entrypoint_path="/usr/local/lib/codedna-sandbox.py",
    compile_memory_mib=512,
    run_memory_mib=128,
    default_compile_timeout_s=30.0,
    default_run_timeout_s=4.0,
    max_output_bytes=16384,
)

TOOLCHAIN_REGISTRY: dict[str, LanguageToolchain] = {
    "cpp17": CPP17_TOOLCHAIN,
}


def get_toolchain(language_id: str) -> LanguageToolchain:
    key = (language_id or "").strip().lower()
    if key not in TOOLCHAIN_REGISTRY:
        raise ValueError(f"Unsupported language toolchain '{language_id}'. Supported: {sorted(TOOLCHAIN_REGISTRY)}")
    return TOOLCHAIN_REGISTRY[key]
