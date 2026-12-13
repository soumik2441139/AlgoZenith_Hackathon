"""Independently authored held-out evaluation dataset (unseen C++17 implementations).

IMPORTANT: Deterministic rules in `app/intelligence/assumption_detector.py` must NOT be
tuned against this held-out set. It exists to measure honest generalization, false negatives,
and false positives on comment-free unseen code.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas import (
    ComparatorKind,
    MistakeCategory,
    ProblemSpec,
    ResourceLimits,
    SampleCase,
    Submission,
    SubmissionLanguage,
    SubmissionRole,
)


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    split: str  # "curated" | "held_out"
    problem: ProblemSpec
    submission: Submission
    expected_category: MistakeCategory | None


def _prob(pid: str, statement: str, schema: dict, sample_in: str, sample_out: str) -> ProblemSpec:
    return ProblemSpec(
        problem_id=pid,
        revision="1",
        title=f"Problem {pid}",
        statement=statement,
        input_format="Standard whitespace-separated integers",
        output_format="Single answer line",
        parser_id="array.integer.v1",
        validator_id=f"{pid}.v1",
        input_schema=schema,
        comparator=ComparatorKind.TOKENS,
        limits=ResourceLimits(time_ms=1000, memory_mb=128, output_bytes=1024),
        samples=[SampleCase(stdin=sample_in, stdout=sample_out)],
    )


def _sub(sid: str, pid: str, code: str) -> Submission:
    return Submission(
        submission_id=sid,
        problem_id=pid,
        source=code,
        language=SubmissionLanguage.CPP17,
        role=SubmissionRole.CANDIDATE,
    )


def held_out_cases() -> list[EvalCase]:
    """Six unseen C++17 programs (4 flawed + 2 correct controls) with zero bug-hint comments."""
    arr_schema = {
        "type": "object",
        "required": ["n", "values"],
        "properties": {
            "n": {"type": "integer", "minimum": 1, "maximum": 100000},
            "values": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100000,
                "items": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
            },
        },
    }
    target_schema = {
        "type": "object",
        "required": ["n", "target", "values"],
        "properties": {
            "n": {"type": "integer", "minimum": 1, "maximum": 100000},
            "target": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
            "values": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100000,
                "items": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
            },
        },
    }

    # 1. Flawed: uses accumulate(v.begin(), v.end(), 0) -> 32-bit int overflow hidden in STL
    p1 = _prob(
        "ho-01",
        "Given an array of n integers, output the total sum of its elements.",
        arr_schema,
        "3\n10 20 30\n",
        "60\n",
    )
    c1 = _sub(
        "ho-sub-01",
        "ho-01",
        "#include <iostream>\n#include <numeric>\n#include <vector>\n"
        "int main() {\n"
        "  int k; std::cin >> k;\n"
        "  std::vector<long long> vals(k);\n"
        "  for (int i = 0; i < k; ++i) std::cin >> vals[i];\n"
        "  long long res = std::accumulate(vals.begin(), vals.end(), 0);\n"
        "  std::cout << res << '\\n';\n"
        "}\n",
    )

    # 2. Flawed: initializes running maximum to -100000 (too small for -10^9)
    p2 = _prob(
        "ho-02",
        "Find the maximum integer in a nonempty array where values can be as low as -10^9.",
        arr_schema,
        "3\n-5 2 9\n",
        "9\n",
    )
    c2 = _sub(
        "ho-sub-02",
        "ho-02",
        "#include <iostream>\n"
        "int main() {\n"
        "  int count; std::cin >> count;\n"
        "  int hi = -100000;\n"
        "  for (int i = 0; i < count; ++i) {\n"
        "    int cur; std::cin >> cur;\n"
        "    if (cur > hi) hi = cur;\n"
        "  }\n"
        "  std::cout << hi << '\\n';\n"
        "}\n",
    )

    # 3. Flawed: off-by-one loop bound (misses last element)
    p3 = _prob(
        "ho-03",
        "Given n integers, print the minimum value present in the array.",
        arr_schema,
        "3\n4 1 7\n",
        "1\n",
    )
    c3 = _sub(
        "ho-sub-03",
        "ho-03",
        "#include <iostream>\n#include <vector>\n"
        "int main() {\n"
        "  int n; std::cin >> n;\n"
        "  std::vector<int> v(n);\n"
        "  for (int i = 0; i < n; ++i) std::cin >> v[i];\n"
        "  int lo = v[0];\n"
        "  for (int i = 1; i < n - 1; ++i) if (v[i] < lo) lo = v[i];\n"
        "  std::cout << lo << '\\n';\n"
        "}\n",
    )

    # 4. Flawed: uses unordered_set for prefix-sum subarray count with duplicates
    p4 = _prob(
        "ho-04",
        "Count the number of contiguous subarrays whose sum equals target. Elements may repeat and be zero or negative.",
        target_schema,
        "3 2\n1 1 1\n",
        "2\n",
    )
    c4 = _sub(
        "ho-sub-04",
        "ho-04",
        "#include <iostream>\n#include <unordered_set>\n"
        "int main() {\n"
        "  int n; long long k; std::cin >> n >> k;\n"
        "  std::unordered_set<long long> seen; seen.insert(0);\n"
        "  long long pref = 0, ans = 0;\n"
        "  for (int i = 0; i < n; ++i) {\n"
        "    long long x; std::cin >> x; pref += x;\n"
        "    if (seen.count(pref - k)) ans++;\n"
        "    seen.insert(pref);\n"
        "  }\n"
        "  std::cout << ans << '\\n';\n"
        "}\n",
    )

    # 5. Correct control: proper 64-bit summation
    p5 = _prob(
        "ho-05",
        "Compute the exact sum of n integers.",
        arr_schema,
        "3\n1 2 3\n",
        "6\n",
    )
    c5 = _sub(
        "ho-sub-05",
        "ho-05",
        "#include <iostream>\n"
        "int main() {\n"
        "  int n; std::cin >> n;\n"
        "  long long total = 0;\n"
        "  for (int i = 0; i < n; ++i) { long long x; std::cin >> x; total += x; }\n"
        "  std::cout << total << '\\n';\n"
        "}\n",
    )

    # 6. Correct control: proper std::max_element on nonempty vector
    p6 = _prob(
        "ho-06",
        "Return the largest integer in a nonempty array.",
        arr_schema,
        "3\n-9 -2 -5\n",
        "-2\n",
    )
    c6 = _sub(
        "ho-sub-06",
        "ho-06",
        "#include <algorithm>\n#include <iostream>\n#include <vector>\n"
        "int main() {\n"
        "  int n; std::cin >> n;\n"
        "  std::vector<int> a(n);\n"
        "  for (int i = 0; i < n; ++i) std::cin >> a[i];\n"
        "  std::cout << *std::max_element(a.begin(), a.end()) << '\\n';\n"
        "}\n",
    )

    # 7. Flawed: quadratic nested while loop on n <= 10^5
    p7 = _prob(
        "ho-07",
        "Count pairs (i, j) with i < j such that a[i] == a[j] in an array of up to 10^5 integers.",
        arr_schema,
        "4\n1 2 1 2\n",
        "2\n",
    )
    c7 = _sub(
        "ho-sub-07",
        "ho-07",
        "#include <iostream>\n#include <vector>\n"
        "int main() {\n"
        "  int n; std::cin >> n;\n"
        "  std::vector<int> a(n);\n"
        "  for (int i = 0; i < n; ++i) std::cin >> a[i];\n"
        "  long long pairs = 0;\n"
        "  int i = 0;\n"
        "  while (i < n) {\n"
        "    int j = i + 1;\n"
        "    while (j < n) {\n"
        "      if (a[i] == a[j]) pairs++;\n"
        "      j++;\n"
        "    }\n"
        "    i++;\n"
        "  }\n"
        "  std::cout << pairs << '\\n';\n"
        "}\n",
    )

    # 8. Flawed: greedy two-pointer on unsorted array with renamed variables
    p8 = _prob(
        "ho-08",
        "Determine if two distinct indices in an array that is not necessarily sorted sum to target.",
        target_schema,
        "4 9\n2 7 11 15\n",
        "YES\n",
    )
    c8 = _sub(
        "ho-sub-08",
        "ho-08",
        "#include <iostream>\n#include <vector>\n"
        "int main() {\n"
        "  int n; long long want; std::cin >> n >> want;\n"
        "  std::vector<long long> nums(n);\n"
        "  for (int idx = 0; idx < n; ++idx) std::cin >> nums[idx];\n"
        "  int lo = 0, hi = n - 1;\n"
        "  while (lo < hi) {\n"
        "    long long cur = nums[lo] + nums[hi];\n"
        "    if (cur == want) { std::cout << \"YES\\n\"; return 0; }\n"
        "    if (cur < want) lo++; else hi--;\n"
        "  }\n"
        "  std::cout << \"NO\\n\";\n"
        "}\n",
    )

    # 9. Correct control: std::lower_bound on sorted array
    sorted_target_schema = {
        "type": "object",
        "required": ["n", "target", "values"],
        "properties": {
            "n": {"type": "integer", "minimum": 1, "maximum": 100000},
            "target": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
            "values": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100000,
                "x-sorted": True,
                "items": {"type": "integer", "minimum": -1000000000, "maximum": 1000000000},
            },
        },
    }
    p9 = _prob(
        "ho-09",
        "Given a sorted non-decreasing array and a target, output the first 0-based index of target or -1.",
        sorted_target_schema,
        "4 5\n1 5 5 9\n",
        "1\n",
    )
    c9 = _sub(
        "ho-sub-09",
        "ho-09",
        "#include <algorithm>\n#include <iostream>\n#include <vector>\n"
        "int main() {\n"
        "  int n; long long k; std::cin >> n >> k;\n"
        "  std::vector<long long> a(n);\n"
        "  for (int i = 0; i < n; ++i) std::cin >> a[i];\n"
        "  auto it = std::lower_bound(a.begin(), a.end(), k);\n"
        "  std::cout << (it != a.end() && *it == k ? (it - a.begin()) : -1) << '\\n';\n"
        "}\n",
    )

    # 10. Correct control: unordered_map frequency count for subarray sum
    p10 = _prob(
        "ho-10",
        "Count contiguous subarrays whose sum equals target. Elements may repeat.",
        target_schema,
        "3 2\n1 1 1\n",
        "2\n",
    )
    c10 = _sub(
        "ho-sub-10",
        "ho-10",
        "#include <iostream>\n#include <unordered_map>\n"
        "int main() {\n"
        "  int n; long long k; std::cin >> n >> k;\n"
        "  std::unordered_map<long long, long long> freq;\n"
        "  freq[0] = 1;\n"
        "  long long pref = 0, ans = 0;\n"
        "  for (int i = 0; i < n; ++i) {\n"
        "    long long x; std::cin >> x; pref += x;\n"
        "    auto it = freq.find(pref - k);\n"
        "    if (it != freq.end()) ans += it->second;\n"
        "    freq[pref]++;\n"
        "  }\n"
        "  std::cout << ans << '\\n';\n"
        "}\n",
    )

    return [
        EvalCase("ho_accumulate_overflow", "held_out", p1, c1, MistakeCategory.INTEGER_OVERFLOW),
        EvalCase("ho_magic_sentinel_max", "held_out", p2, c2, MistakeCategory.INCORRECT_INITIALIZATION),
        EvalCase("ho_off_by_one_min", "held_out", p3, c3, MistakeCategory.OFF_BY_ONE),
        EvalCase("ho_prefix_set_duplicates", "held_out", p4, c4, MistakeCategory.DUPLICATE_HANDLING),
        EvalCase("ho_correct_sum_64", "held_out", p5, c5, None),
        EvalCase("ho_correct_max_stl", "held_out", p6, c6, None),
        EvalCase("ho_nested_while_pairs", "held_out", p7, c7, MistakeCategory.TIME_COMPLEXITY),
        EvalCase("ho_unsorted_two_ptr_renamed", "held_out", p8, c8, MistakeCategory.MISSING_SORTING_PREREQUISITE),
        EvalCase("ho_correct_lower_bound", "held_out", p9, c9, None),
        EvalCase("ho_correct_prefix_map", "held_out", p10, c10, None),
    ]
