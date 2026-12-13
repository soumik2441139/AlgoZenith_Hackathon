"""C++17-aware comment stripper and blind-evaluation metadata sanitizer.

Strips `//` and `/* ... */` comments while strictly preserving:
  - Double-quoted string literals with backslash escapes
  - C++11+ raw string literals: R"delim(...)delim"
  - Character literals: 'a', '\\'', '\\\\'
  - Line structure (replaces block comments with spaces/newlines to avoid token pasting)

Never mutates the original source used for compilation/execution.
"""

from __future__ import annotations

from app.schemas import ProblemSpec, Submission


def strip_cpp_comments(source: str) -> str:
    """Remove C++ line and block comments without altering string, raw-string, or char literals."""
    out: list[str] = []
    n = len(source)
    i = 0

    while i < n:
        ch = source[i]

        # 1. C++11 raw string literal: R"delim(...)delim" (also u8R", uR", UR", LR")
        if ch == "R" and i + 1 < n and source[i + 1] == '"':
            j = i + 2
            while j < n and source[j] != "(" and source[j] not in " \t\r\n()\\":
                j += 1
            if j < n and source[j] == "(":
                delim = source[i + 2 : j]
                end_seq = f"){delim}\""
                end_pos = source.find(end_seq, j + 1)
                if end_pos != -1:
                    out.append(source[i : end_pos + len(end_seq)])
                    i = end_pos + len(end_seq)
                    continue

        # 2. Normal double-quoted string literal
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            out.append(source[start:i])
            continue

        # 3. Character literal
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == "'":
                    i += 1
                    break
                i += 1
            out.append(source[start:i])
            continue

        # 4. Single-line comment // ... (respecting trailing backslash line continuation)
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            i += 2
            while i < n:
                if source[i] == "\n":
                    # Check for line-spliced comment (trailing backslash before newline)
                    prev = i - 1
                    if prev >= 0 and source[prev] == "\r":
                        prev -= 1
                    if prev >= 0 and source[prev] == "\\":
                        out.append("\n")
                        i += 1
                        continue
                    break
                i += 1
            continue

        # 5. Block comment /* ... */
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            i += 2
            newlines = 0
            while i < n:
                if source[i] == "\n":
                    newlines += 1
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    i += 2
                    break
                i += 1
            # Emit space (or preserved newlines) so adjacent tokens never merge (e.g. int/*c*/x -> int x)
            out.append("\n" * newlines if newlines else " ")
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def sanitize_blind_problem(problem: ProblemSpec, opaque_id: str) -> ProblemSpec:
    """Strip answer-leaking identifiers, tags, and reference IDs for blind evaluation."""
    return problem.model_copy(
        update={
            "problem_id": opaque_id,
            "title": f"Task {opaque_id}",
            "tags": [],
            "reference_id": None,
            "validator_id": f"{opaque_id}.v1",
        }
    )


def sanitize_blind_submission(
    submission: Submission,
    *,
    opaque_problem_id: str,
    opaque_submission_id: str,
    strip_comments: bool = True,
) -> Submission:
    """Return a copy of the submission with opaque IDs and optional comment stripping."""
    cleaned_source = strip_cpp_comments(submission.source) if strip_comments else submission.source
    return submission.model_copy(
        update={
            "submission_id": opaque_submission_id,
            "problem_id": opaque_problem_id,
            "source": cleaned_source,
        }
    )
