"""Explanations quote readable numbers, not floating-point noise."""

import unittest
from decimal import Decimal

from backend import numfmt, planner


class NumberFormatTests(unittest.TestCase):
    def test_amounts_have_two_decimals_and_separators(self):
        self.assertEqual(numfmt.number(194091.65000000029), "194,091.65")
        self.assertEqual(numfmt.number(55474.74999999998), "55,474.75")
        self.assertEqual(numfmt.number(Decimal("1234.5")), "1,234.50")
        self.assertEqual(numfmt.number(-1500.3333), "-1,500.33")

    def test_whole_and_small_values(self):
        self.assertEqual(numfmt.number(1234567.0), "1,234,567")
        self.assertEqual(numfmt.number(0.123456), "0.1235")
        self.assertEqual(numfmt.number(0), "0")

    def test_a_sentence_is_tidied(self):
        text = "Highest 194091.65000000029 in December 2024 (Above Avg), lowest 55474.74999999998; January 2024 (79835.40000000007)."
        self.assertEqual(
            numfmt.tidy(text),
            "Highest 194,091.65 in December 2024 (Above Avg), lowest 55,474.75; January 2024 (79,835.40).",
        )

    def test_years_short_decimals_and_versions_are_left_alone(self):
        text = "In 2024 growth was 12.5% (v1.2.3), 1,200.50 in total, 3 of 10."
        self.assertEqual(numfmt.tidy(text), text)

    def test_the_model_is_shown_rounded_values(self):
        columns = [{"name": "month"}, {"name": "revenue"}]
        rows = [["2024-12", 194091.65000000029]]
        self.assertIn("194,091.65", planner._rows_text(columns, rows, 5, readable=True))
        self.assertIn("194091.65000000029", planner._rows_text(columns, rows, 5))


if __name__ == "__main__":
    unittest.main()
