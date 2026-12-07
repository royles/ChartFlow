"""Dates and period labels are drawn and listed in time order, never alphabetically."""

import unittest

from backend import charts, judge
from backend.datashape import period_order, profile


def cols(*pairs):
    return [{"name": name, "dtype": dtype} for name, dtype in pairs]


def axis_sort(spec, channel="x"):
    for node in [spec] + spec.get("layer", []):
        if channel in (node.get("encoding") or {}):
            return node["encoding"][channel]["sort"]
    raise KeyError(channel)


class PeriodLabelTests(unittest.TestCase):
    def test_period_labels_sort_by_time(self):
        cases = {
            ("2024-Q3", "2023-Q4", "2024-Q1"): ["2023-Q4", "2024-Q1", "2024-Q3"],
            ("Q1 2025", "Q3 2024", "Q4 2024"): ["Q3 2024", "Q4 2024", "Q1 2025"],
            ("2024-W10", "2024-W2", "2023-W52"): ["2023-W52", "2024-W2", "2024-W10"],
            ("Mar", "Jan", "Dec", "Feb"): ["Jan", "Feb", "Mar", "Dec"],
            ("Jan 2025", "March 2024", "December 2024"): ["March 2024", "December 2024", "Jan 2025"],
            ("Wed", "Mon", "Sun"): ["Mon", "Wed", "Sun"],
            ("H1 2025", "H2 2024"): ["H2 2024", "H1 2025"],
        }
        for values, expected in cases.items():
            self.assertEqual(period_order(values), expected, values)

    def test_ordinary_labels_are_not_periods(self):
        for values in (("North", "South"), ("May", "Mon"), ("Q1", "North")):
            self.assertIsNone(period_order(values), values)

    def test_period_labels_are_time(self):
        prof = profile(cols(("quarter_label", "string"), ("revenue", "float")), [["2024-Q3", 1.0], ["2024-Q1", 2.0]])
        self.assertEqual(prof[0]["role"], "ordinal_time")


class ChartOrderTests(unittest.TestCase):
    def plan(self, columns, rows, question="", hint=None):
        plan = charts.plan_chart(columns, rows, question, hint)
        self.assertTrue(all(item["status"] != "fail" for item in judge.accessibility_checks(plan)), plan["type"])
        return plan

    def test_quarter_bars_run_in_time_order_not_by_value(self):
        rows = [["2024-Q3", 9.0], ["2023-Q4", 1.0], ["2024-Q1", 5.0], ["2024-Q2", 2.0]]
        plan = self.plan(cols(("quarter", "string"), ("revenue", "float")), rows)
        self.assertEqual(plan["type"], "bar")
        self.assertEqual(axis_sort(plan["spec"]), ["2023-Q4", "2024-Q1", "2024-Q2", "2024-Q3"])

    def test_month_name_lines_run_in_calendar_order(self):
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        rows = [[m, float(i)] for i, m in sorted(enumerate(months), key=lambda pair: pair[1])]
        plan = self.plan(cols(("month_name", "string"), ("revenue", "float")), rows)
        self.assertEqual(plan["type"], "line")
        self.assertEqual(axis_sort(plan["spec"]), months)

    def test_heatmap_axes_and_series_follow_time(self):
        rows = [[d, q, 1.0] for d in ("Wed", "Mon", "Tue") for q in ("2024-Q2", "2024-Q1")]
        plan = self.plan(cols(("weekday", "string"), ("quarter", "string"), ("orders", "float")), rows, "heatmap", {"type": "heatmap"})
        self.assertEqual(plan["type"], "heatmap")
        self.assertEqual(axis_sort(plan["spec"]), ["Mon", "Tue", "Wed"])
        self.assertEqual(axis_sort(plan["spec"], "y"), ["2024-Q1", "2024-Q2"])

    def test_too_many_periods_keeps_the_latest(self):
        rows = [[f"{2000 + i // 4}-Q{i % 4 + 1}", float(100 - i)] for i in range(30)]
        plan = self.plan(cols(("quarter", "string"), ("revenue", "float")), rows, "", {"type": "bar"})
        kept = axis_sort(plan["spec"])
        self.assertEqual(len(kept), charts.MAX_CATEGORIES)
        self.assertEqual((kept[0], kept[-1]), ("2002-Q3", "2007-Q2"))
        self.assertIn("latest", plan["notes"][0])

    def test_rows_for_the_table_are_in_time_order(self):
        columns = cols(("quarter", "string"), ("revenue", "float"))
        rows = [["2024-Q3", 9.0], ["2023-Q4", 1.0], ["2024-Q1", 5.0]]
        plan = self.plan(columns, rows)
        self.assertEqual([r[0] for r in charts.sort_rows(plan, columns, rows)], ["2023-Q4", "2024-Q1", "2024-Q3"])

    def test_non_time_rows_keep_their_order(self):
        columns = cols(("region", "string"), ("revenue", "float"))
        rows = [["S", 1.0], ["N", 2.0]]
        self.assertEqual(charts.sort_rows(self.plan(columns, rows), columns, rows), rows)


if __name__ == "__main__":
    unittest.main()


class DateCategoryLabelTests(unittest.TestCase):
    ROWS = [[f"2025-{m:02d}-01 00:00:00", region, 10 * m] for m in (3, 1, 2) for region in ("EU", "US")]
    COLUMNS = cols(("month_date", "datetime"), ("region", "string"), ("units", "integer"))

    def plan(self, kind):
        return charts.plan_chart(self.COLUMNS, self.ROWS, "units by month and region", {"type": kind, "x": "month_date", "color": "region", "y": ["units"]})

    def test_stacked_bar_shows_month_names_not_timestamps(self):
        spec = self.plan("stacked_bar")["spec"]
        self.assertEqual({row["month_date"] for row in spec["data"]["values"]}, {"Jan 2025", "Feb 2025", "Mar 2025"})
        self.assertEqual(spec["encoding"]["x"]["sort"], ["Jan 2025", "Feb 2025", "Mar 2025"])
        self.assertNotIn("temporal", str(spec))

    def test_line_chart_keeps_a_real_time_axis(self):
        spec = self.plan("line")["spec"]
        self.assertEqual(spec["encoding"]["x"]["type"], "temporal")
        self.assertIn("2025-01-01 00:00:00", {row["month_date"] for row in spec["data"]["values"]})
