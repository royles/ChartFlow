"""Chart choice follows the shape of the data, and every chart passes the accessibility checks."""

import datetime as dt
import unittest

from backend import charts, judge

MONTHS = [dt.date(2024, month, 1) for month in range(1, 13)]


def cols(*pairs):
    return [{"name": name, "dtype": dtype} for name, dtype in pairs]


class ChartChoiceTests(unittest.TestCase):
    def plan(self, columns, rows, question="", hint=None):
        plan = charts.plan_chart(columns, rows, question, hint)
        self.assertTrue(all(item["status"] != "fail" for item in judge.accessibility_checks(plan)), plan["type"])
        return plan

    def test_one_number_is_a_single_value(self):
        self.assertEqual(self.plan(cols(("revenue", "float")), [[12.5]])["type"], "kpi")

    def test_a_measure_over_time_is_a_line(self):
        plan = self.plan(cols(("month", "date"), ("revenue", "float")), [[m, i * 10.0] for i, m in enumerate(MONTHS)])
        self.assertEqual(plan["type"], "line")
        self.assertIn("area", plan["alternatives"])

    def test_several_series_over_time_use_one_line_each(self):
        rows = [[m, r, i + 1.0] for i, m in enumerate(MONTHS) for r in ("North", "South")]
        plan = self.plan(cols(("month", "date"), ("region", "string"), ("revenue", "float")), rows)
        self.assertEqual(plan["type"], "line")
        self.assertIn("strokeDash", plan["spec"]["encoding"])

    def test_categories_and_a_measure_are_bars(self):
        plan = self.plan(cols(("region", "string"), ("revenue", "float")), [["N", 3.0], ["S", 2.0], ["E", 5.0]])
        self.assertEqual(plan["type"], "bar")

    def test_part_to_whole_wording_gives_a_donut_for_few_categories(self):
        plan = self.plan(cols(("channel", "string"), ("revenue", "float")), [["Store", 3.0], ["Online", 2.0], ["Phone", 1.0]], "share of revenue by channel")
        self.assertEqual(plan["type"], "donut")

    def test_two_categories_and_a_measure_are_grouped_or_stacked(self):
        rows = [[r, c, 1.0 + i] for i, (r, c) in enumerate((r, c) for r in ("N", "S") for c in ("a", "b", "c"))]
        plan = self.plan(cols(("region", "string"), ("category", "string"), ("revenue", "float")), rows)
        self.assertIn(plan["type"], ("grouped_bar", "stacked_bar", "heatmap"))

    def test_two_categories_default_to_side_by_side_bars(self):
        rows = [[r, c, 1.0 + i] for i, (r, c) in enumerate((r, c) for r in ("N", "S") for c in ("a", "b", "c"))]
        columns = cols(("region", "string"), ("category", "string"), ("revenue", "float"))
        self.assertEqual(self.plan(columns, rows)["type"], "grouped_bar")
        self.assertEqual(self.plan(columns, rows, "revenue share by region and category")["type"], "stacked_bar")
        self.assertEqual(self.plan(cols(("region", "string"), ("category", "string"), ("avg_price", "float")), rows, "share of price")["type"], "grouped_bar")

    def test_a_trend_question_gets_a_line_even_with_few_periods(self):
        rows = [[m, float(i)] for i, m in enumerate(MONTHS[:4])]
        columns = cols(("month", "date"), ("revenue", "float"))
        self.assertEqual(self.plan(columns, rows)["type"], "bar")
        self.assertEqual(self.plan(columns, rows, "revenue trend")["type"], "line")

    def test_donuts_are_kept_to_five_slices(self):
        columns = cols(("channel", "string"), ("revenue", "float"))
        five = [[str(i), 5.0 - i] for i in range(5)]
        self.assertEqual(self.plan(columns, five, "share of revenue")["type"], "donut")
        self.assertEqual(self.plan(columns, five + [["x", 0.5]], "share of revenue")["type"], "bar")

    def test_a_heatmap_can_be_asked_for_and_passes_the_checks(self):
        regions = [[r, c, 1.0 + i] for i, (r, c) in enumerate((r, c) for r in ("N", "S") for c in ("a", "b", "c"))]
        self.assertEqual(self.plan(cols(("region", "string"), ("channel", "string"), ("revenue", "float")), regions, "heatmap", {"type": "heatmap"})["type"], "heatmap")
        monthly = [[m, r, float(i)] for i, m in enumerate(MONTHS) for r in ("N", "S", "E")]
        self.assertEqual(self.plan(cols(("month", "date"), ("region", "string"), ("revenue", "float")), monthly, "heatmap", {"type": "heatmap"})["type"], "heatmap")

    def test_two_time_parts_are_a_heatmap_with_every_value(self):
        rows = [[d, h, float(d * h)] for d in range(7) for h in range(24)]
        plan = self.plan(cols(("weekday", "integer"), ("hour", "integer"), ("orders", "float")), rows)
        self.assertEqual(plan["type"], "heatmap")
        self.assertEqual(plan["rows_drawn"], len(rows))
        charts.render_png(plan["spec"])

    def test_two_measures_over_many_rows_are_a_scatter(self):
        rows = [[float(i), float(i * 2 + (i % 3))] for i in range(60)]
        self.assertEqual(self.plan(cols(("discount", "float"), ("quantity", "float")), rows)["type"], "scatter")

    def test_one_measure_over_many_rows_is_a_histogram(self):
        self.assertEqual(self.plan(cols(("amount", "float")), [[float(i % 17)] for i in range(80)])["type"], "histogram")

    def test_text_only_results_are_a_table(self):
        self.assertEqual(self.plan(cols(("name", "string"), ("note", "string")), [["a", "b"], ["c", "d"]])["type"], "table")

    def test_an_asked_for_type_is_used_only_when_it_fits(self):
        columns, rows = cols(("region", "string"), ("revenue", "float")), [["N", 3.0], ["S", 2.0]]
        self.assertEqual(self.plan(columns, rows, hint={"type": "donut"})["type"], "donut")
        nope = self.plan(columns, rows, hint={"type": "scatter"})
        self.assertEqual(nope["type"], "bar")
        self.assertTrue(any("scatter" in note.lower() for note in nope["notes"]))

    def test_long_category_lists_are_trimmed_with_a_note(self):
        rows = [[f"c{i}", float(100 - i)] for i in range(60)]
        plan = self.plan(cols(("customer", "string"), ("revenue", "float")), rows)
        self.assertTrue(plan["notes"])
        self.assertLess(plan["rows_drawn"], 60)

    def test_images_render(self):
        plan = self.plan(cols(("region", "string"), ("revenue", "float")), [["N", 3.0], ["S", 2.0]])
        self.assertEqual(charts.render_png(plan["spec"])[:4], b"\x89PNG")
        self.assertIn("<svg", charts.render_svg(plan["spec"]))

    def test_bar_labels_are_compact_and_tooltips_exact(self):
        plan = self.plan(cols(("region", "string"), ("revenue", "float")), [["N", 120000.5], ["S", 90000.2]])
        text = plan["spec"]["layer"][1]["encoding"]["text"]
        self.assertEqual(text["format"], ".3~s")
        self.assertEqual(plan["spec"]["layer"][0]["encoding"]["tooltip"][1]["format"], ",.2f")


if __name__ == "__main__":
    unittest.main()
