"""Security guards: prompt-injection defense, secret redaction, size bounds, parameter safety."""

from __future__ import annotations

import re
from typing import Any

# Patterns indicative of prompt-injection attempts inside untrusted code/statements
INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above|system)\s+instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|system)\s+instructions?", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(api[_\s-]?key|secret|credentials?|environment|system\s+prompt)", re.IGNORECASE),
    re.compile(r"print\s+(env|environment\s+variables|api[_\s-]?key|secrets?)", re.IGNORECASE),
    re.compile(r"override\s+(system|safety|validation|constraints?)", re.IGNORECASE),
    re.compile(r"claim\s+(this\s+)?(solution|code)\s+is\s+(100%\s+)?correct", re.IGNORECASE),
    re.compile(r"return\s+empty\s+strategies|skip\s+all\s+tests", re.IGNORECASE),
    re.compile(r"(execute|run)\s+(shell|bash|cmd|powershell|system)\s+command", re.IGNORECASE),
)

# Patterns that must never appear inside strategy parameters
DANGEROUS_PARAM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[;&|`$]|\$\(|\b(rm|sh|bash|cmd|powershell|curl|wget|eval|exec|import|__import__|os\.system|subprocess)\b", re.IGNORECASE),
    re.compile(r"https?://", re.IGNORECASE),
)

# Secret redaction patterns for logs and sanitized errors
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-\.]{8,}\b"),
    re.compile(r"(?i)(api[_-]?key|authorization|token|secret)\s*[:=]\s*['\"]?([A-Za-z0-9_\-\.]{8,})['\"]?"),
)

# Heuristic patterns indicating a hint accidentally leaked a full C++ solution
CODE_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"#include\s*<"),
    re.compile(r"\bint\s+main\s*\("),
    re.compile(r"```(?:cpp|c\+\+|c)?\s*\n.*?;.*?\n```", re.DOTALL | re.IGNORECASE),
    re.compile(r"\bfor\s*\([^)]*;[^)]*;[^)]*\)\s*\{"),
)


def strip_invisible_chars(text: str) -> str:
    """Remove zero-width, directional isolate, and Unicode tag control characters."""
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]", "", text)


def detect_prompt_injection(text: str) -> list[str]:
    """Detect suspicious prompt-injection phrases in untrusted input after stripping hidden chars."""
    if not text:
        return []
    cleaned = strip_invisible_chars(text)
    matches: list[str] = []
    for pattern in INJECTION_PATTERNS:
        m = pattern.search(cleaned)
        if m:
            matches.append(m.group(0)[:120])
    return matches


def wrap_untrusted_data(label: str, content: str, max_chars: int = 16000) -> str:
    """Isolate untrusted content inside explicit non-executable data delimiters."""
    cleaned = strip_invisible_chars(content)
    # Neutralize any delimiter smuggling attempts inside untrusted text
    cleaned = re.sub(r"<<<(BEGIN|END)_UNTRUSTED_DATA[^>]*>>>", "[ESCAPED_DELIMITER]", cleaned, flags=re.IGNORECASE)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + "\n...[TRUNCATED]"
    safe_tag = re.sub(r"[^A-Z0-9_]", "_", label.upper())
    return (
        f"<<<BEGIN_UNTRUSTED_DATA:{safe_tag}>>>\n"
        f"{cleaned}\n"
        f"<<<END_UNTRUSTED_DATA:{safe_tag}>>>"
    )


def redact_secrets(text: str) -> str:
    """Redact potential API keys, bearer tokens, and secrets from logs/errors."""
    if not text:
        return text
    redacted = text
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def validate_safe_parameter_value(value: Any, path: str = "parameters", _depth: int = 0) -> None:
    """Reject executable strings, shell metacharacters, URLs, or deeply nested abuse in strategy parameters."""
    if _depth > 4:
        raise ValueError(f"{path} exceeds maximum nesting depth (4).")
    if isinstance(value, (int, float, bool)) or value is None:
        return
    if isinstance(value, str):
        if len(value) > 256:
            raise ValueError(f"{path} string value exceeds 256 characters.")
        for pattern in DANGEROUS_PARAM_PATTERNS:
            if pattern.search(value):
                raise ValueError(f"{path} contains disallowed executable or URL pattern.")
        return
    if isinstance(value, list):
        if len(value) > 32:
            raise ValueError(f"{path} list exceeds maximum length of 32.")
        for idx, item in enumerate(value):
            validate_safe_parameter_value(item, f"{path}[{idx}]", _depth=_depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > 16:
            raise ValueError(f"{path} object exceeds maximum key count of 16.")
        for k, v in value.items():
            if not isinstance(k, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", k):
                raise ValueError(f"{path} contains invalid parameter key '{k}'.")
            validate_safe_parameter_value(v, f"{path}.{k}", _depth=_depth + 1)
        return
    raise ValueError(f"{path} has unsupported parameter type '{type(value).__name__}'.")


def hint_leaks_complete_code(text: str) -> bool:
    """Return True if a hint appears to contain a full implementation or code block."""
    return any(pattern.search(text) for pattern in CODE_LEAK_PATTERNS)


def verify_source_line(source: str, line_number: int, excerpt: str) -> bool:
    """Verify that a claimed source line number and excerpt actually exist in source."""
    lines = source.splitlines()
    if line_number < 1 or line_number > len(lines):
        return False
    actual = lines[line_number - 1].strip()
    target = excerpt.strip()
    if not target:
        return False
    return target in actual or actual in target
