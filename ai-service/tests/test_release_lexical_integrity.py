"""Regression checks for C++ lexical normalization and conservative complexity claims."""
import unittest

from app.intelligence.source_reasoning import analyze_cpp_source, strip_cpp_comments
from evaluation.cpp_strip import strip_cpp_comments as strip_for_evaluation


class ReleaseLexicalIntegrityTests(unittest.TestCase):
    def test_numeric_separators_do_not_hide_following_comments(self):
        for strip in (strip_cpp_comments, strip_for_evaluation):
            for number in ("1'000", "0xA'B", "0b10'01"):
                cleaned = strip(f'auto n={number}; // private hint\nint answer=0;')
                self.assertNotIn('private hint', cleaned)
                self.assertIn(number, cleaned)
            cleaned = strip("char c='x'; // private hint\nint answer=0;")
            self.assertIn("char c='x'", cleaned)
            self.assertIn('int answer=0;', cleaned)

    def test_line_splicing_is_applied_before_comments(self):
        source = '// hidden ' + chr(92) + '\nsecret hint\nint n=0; /' + chr(92) + '\r\n/ hidden too\nint x=1;'
        for strip in (strip_cpp_comments, strip_for_evaluation):
            cleaned = strip(source)
            self.assertNotIn('secret hint', cleaned)
            self.assertNotIn('hidden too', cleaned)
            self.assertIn('int n=0;', cleaned)
            self.assertIn('int x=1;', cleaned)

    def test_raw_string_splices_remain_literal_and_source_is_unchanged(self):
        raw = 'R"tag(a' + chr(92) + '\n// still a literal)tag"'
        source = 'const char* s=' + raw + '; // remove\n'
        before = source
        for strip in (strip_cpp_comments, strip_for_evaluation):
            self.assertIn(raw, strip(source))
            self.assertNotIn('remove', strip(source))
        self.assertEqual(source, before)

    def test_unbraced_nesting_is_not_claimed_linear(self):
        result = analyze_cpp_source('int main(){for(int i=0;i<n;i++) while(j<n) ++j;}')
        self.assertIn('nested loops', result.potential_complexity_hint.lower())
        self.assertNotIn('Single-pass', result.likely_algorithmic_approach)

    def test_multiple_unproven_loops_have_conservative_complexity_label(self):
        result = analyze_cpp_source('int main(){for(int i=0;i<n;i++) ++x; while(j<n) ++j;}')
        self.assertNotIn('likely O(n)', result.potential_complexity_hint)


if __name__ == '__main__':
    unittest.main()
