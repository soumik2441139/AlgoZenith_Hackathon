"""Round 2 regression tests for deterministic C++17 intelligence, lexical equivalence, and negation."""

from __future__ import annotations

import unittest

from app.intelligence.assumption_detector import detect_assumptions
from app.intelligence.problem_understanding import understand_problem
from app.intelligence.source_reasoning import analyze_cpp_source, strip_cpp_comments
from app.schemas import MistakeCategory, ProblemSpec, ResourceLimits


def _make_array_problem(
    *,
    problem_id: str = "array-sum-overflow",
    title: str = "Array Sum",
    statement: str = "Given an array of N integers, compute the sum.",
    max_n: int = 100_000,
    min_val: int = -1_000_000_000,
    max_val: int = 1_000_000_000,
    x_sorted: bool | None = None,
) -> ProblemSpec:
    values_prop: dict = {
        "type": "array",
        "minItems": 1,
        "maxItems": max_n,
        "items": {"type": "integer", "minimum": min_val, "maximum": max_val},
    }
    if x_sorted is not None:
        values_prop["x-sorted"] = x_sorted
    return ProblemSpec(
        problem_id=problem_id,
        revision="1",
        title=title,
        statement=statement,
        input_format="N then N integers",
        output_format="single integer",
        parser_id="array.v1",
        validator_id="array.v1",
        input_schema={
            "type": "object",
            "required": ["n", "values"],
            "properties": {
                "n": {"type": "integer", "minimum": 1, "maximum": max_n},
                "values": values_prop,
            },
        },
        limits=ResourceLimits(time_ms=1000, memory_mb=256, output_bytes=65536),
    )


class Round2DeterministicIntelligenceTests(unittest.TestCase):
    def test_curated_binary_search_with_m_variable_detected(self) -> None:
        """Curated binary search candidate uses `m`, not `mid`."""
        code = """
        #include <iostream>
        #include <vector>
        using namespace std;
        int main() {
            int n, target;
            cin >> n >> target;
            vector<int> a(n);
            for (int i = 0; i < n; i++) cin >> a[i];
            int l = 0, r = n - 1, ans = -1;
            while (l < r) {
                int m = l + (r - l) / 2;
                if (a[m] == target) { ans = m; break; }
                else if (a[m] < target) l = m + 1;
                else r = m - 1;
            }
            cout << ans << "\\n";
        }
        """
        sa = analyze_cpp_source(code)
        self.assertTrue(sa.uses_binary_search)
        prob = _make_array_problem(
            problem_id="binary-search-boundary",
            title="Binary Search First Occurrence",
            statement="Given a sorted array, find the first index of target.",
            x_sorted=True,
        )
        u = understand_problem(prob)
        assumptions = detect_assumptions(prob, code, u, sa)
        cats = {a.mistake_category for a in assumptions}
        self.assertIn(MistakeCategory.BINARY_SEARCH_BOUNDARY, cats)

    def test_comment_stripping_preserves_string_literals_and_separates_tokens(self) -> None:
        """Comment stripping must not corrupt strings or merge adjacent tokens."""
        code = 'int/*comment*/x = 0;\nconst char* url = "https://example.com/*keep*/";\n// trailing\n'
        stripped = strip_cpp_comments(code)
        self.assertIn("int x = 0;", stripped)
        self.assertNotIn("intx", stripped)
        self.assertIn('"https://example.com/*keep*/"', stripped)
        self.assertNotIn("trailing", stripped)

    def test_overflow_detected_after_identifier_renaming_to_answer(self) -> None:
        """Renaming `sum` to `answer` must NOT defeat 32-bit overflow recognition."""
        code = """
        #include <iostream>
        using namespace std;
        int main() {
            int n, val;
            int answer = 0;
            cin >> n;
            for (int i = 0; i < n; i++) {
                cin >> val;
                answer += val;
            }
            cout << answer << "\\n";
        }
        """
        prob = _make_array_problem()
        u = understand_problem(prob)
        sa = analyze_cpp_source(code)
        assumptions = detect_assumptions(prob, code, u, sa)
        cats = {a.mistake_category for a in assumptions}
        self.assertIn(MistakeCategory.INTEGER_OVERFLOW, cats)

    def test_unrelated_64bit_variable_does_not_suppress_32bit_overflow(self) -> None:
        """An unrelated `long long` variable must NOT suppress a real 32-bit accumulator overflow."""
        code = """
        #include <iostream>
        using namespace std;
        int main() {
            long long res = 0;
            int n, x, total = 0;
            cin >> n;
            for (int i = 0; i < n; i++) {
                cin >> x;
                total += x;
            }
            cout << total + (res ? 0 : 0) << "\\n";
        }
        """
        prob = _make_array_problem()
        u = understand_problem(prob)
        sa = analyze_cpp_source(code)
        assumptions = detect_assumptions(prob, code, u, sa)
        cats = {a.mistake_category for a in assumptions}
        self.assertIn(MistakeCategory.INTEGER_OVERFLOW, cats)

    def test_nested_while_and_mixed_loops_detected_for_complexity(self) -> None:
        """Nested while loops and mixed for/while loops must be flagged as nested loops."""
        nested_while = """
        int main() {
            int i = 0;
            while (i < n) {
                int j = i + 1;
                while (j < n) {
                    j++;
                }
                i++;
            }
        }
        """
        mixed_for_while = """
        int main() {
            for (int i = 0; i < n; i++) {
                int j = 0;
                while (j < n) { j++; }
            }
        }
        """
        for code in (nested_while, mixed_for_while):
            sa = analyze_cpp_source(code)
            self.assertIn("nested loops", sa.potential_complexity_hint.lower())

    def test_sortedness_negation_phrases_not_misinterpreted_as_sorted(self) -> None:
        """Negated sortedness prose must yield guaranteed_sorted=False, never True."""
        for phrase in (
            "The input array is not necessarily sorted.",
            "The array is not guaranteed to be sorted in ascending order.",
            "Elements may not be sorted.",
            "Given an unsorted array of integers.",
        ):
            prob = _make_array_problem(statement=phrase, x_sorted=None)
            u = understand_problem(prob)
            self.assertIs(u.guaranteed_sorted, False, f"Failed for phrase: {phrase!r}")


if __name__ == "__main__":
    unittest.main()
