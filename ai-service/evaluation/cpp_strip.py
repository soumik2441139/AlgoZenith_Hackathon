"""C++17-aware comment stripper and blind-evaluation metadata sanitizer.

Uses the production lexical helper, including C++ line-splice normalization,
numeric digit separators, and preserved raw-string spelling. Comments are
replaced with spaces/newlines so adjacent tokens do not merge.

Never mutates the original source used for compilation/execution.
"""

from __future__ import annotations

from app.intelligence.source_reasoning import strip_cpp_comments
from app.schemas import ProblemSpec, Submission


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
