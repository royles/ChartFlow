"""Sorting each axis, error bars and forecasts."""

import math
import random
import unittest

from backend import chart_options, charts, forecast


def monthly(n=36, regions=("EU",)):
    random.seed(3)
    return [[f"{2023 + i // 12}-{i % 12 + 1:02d}-01", region, round(100 + 3 * i + 20 * math.sin(i / 6 * math.pi) + random.gauss(0, 4), 1)]
            for i in range(n) for region in regions]


COLS = [{"name": "month", "dtype": "date"}, {"name": "region", "dtype": "string"}, {"name": "units", "dtype": "float"}]


def layer_marks(spec):
    return [layer["mark"]["type"] for layer in spec.get("layer", [])]


class ForecastTests(unittest.TestCase):
    def test_a_monthly_series_is_forecast_with_bands_and_a_dashed_line(self):
        plan = charts.plan_chart(COLS, monthly(), "Forecast units for the next 6 months", {"forecast": 6})
        self.assertEqual(plan["type"], "line")
        self.assertEqual(plan["forecast"]["horizon"], 6)
        self.assertEqual(layer_marks(plan["spec"]), ["area", "area", "line", "point", "rule", "text"])
        future = [row for row in plan["spec"]["data"]["values"] if row["_part"] == "Forecast"]
        self.assertEqual(len(future), 7)  # the last actual point joins the two lines
        self.assertEqual(future[-1]["month"], "2026-06-01")
        self.assertTrue(all(row["_lo95"] <= row["_lo80"] <= row["units"] <= row["_hi80"] <= row["_hi95"] for row in future))
        self.assertIn("80% and 95% prediction intervals", " ".join(plan["notes"]))
        charts.render_svg(plan["spec"])

    def test_the_question_turns_it_on_and_bars_become_a_line(self):
        plan = charts.plan_chart(COLS, monthly(regions=("EU", "US")), "predict units by month and region", {"type": "bar"})
        self.assertEqual(plan["type"], "line")
        self.assertEqual(len(plan["forecast"]["summary"]), 2)

    def test_uneven_or_short_history_is_not_forecast(self):
        short = charts.plan_chart(COLS, monthly(4), "", {"forecast": "auto"})
        self.assertIsNone(short["forecast"])
        self.assertTrue(any("No forecast" in note for note in short["notes"]))

    def test_seasonality_is_followed(self):
        values = [100 + 30 * math.sin(i / 6 * math.pi) for i in range(48)]
        ahead = forecast.forecast(values, forecast.GRAINS[2], 12)["points"]
        expected = [100 + 30 * math.sin(i / 6 * math.pi) for i in range(48, 60)]
        self.assertLess(max(abs(a["value"] - b) for a, b in zip(ahead, expected)), 8)


class ErrorBarTests(unittest.TestCase):
    def test_a_spread_column_draws_bars_and_is_not_plotted_as_a_measure(self):
        cols = [{"name": "group", "dtype": "string"}, {"name": "mean_score", "dtype": "float"}, {"name": "score_sd", "dtype": "float"}]
        plan = charts.plan_chart(cols, [["A", 10, 1.2], ["B", 12, 0.8], ["C", 9, 1.5]], "", {"error_bars": "on"})
        self.assertEqual(layer_marks(plan["spec"]), ["bar", "errorbar"])
        row = plan["spec"]["data"]["values"][0]
        self.assertEqual((row["_err_lo"], row["_err_hi"]), (8.8, 11.2))

    def test_raw_observations_show_means_and_confidence_intervals(self):
        random.seed(1)
        rows = [[group, random.gauss(10, 2)] for group in "ABC" for _ in range(10)]
        plan = charts.plan_chart([{"name": "group", "dtype": "string"}, {"name": "score", "dtype": "float"}], rows, "score by group with error bars")
        error = plan["spec"]["layer"][1]
        self.assertEqual(error["mark"]["extent"], "ci")
        self.assertEqual(plan["spec"]["layer"][0]["encoding"]["y"]["aggregate"], "mean")
        charts.render_svg(plan["spec"])

    def test_without_a_spread_it_says_why_and_draws_the_plain_chart(self):
        cols = [{"name": "group", "dtype": "string"}, {"name": "total", "dtype": "float"}]
        plan = charts.plan_chart(cols, [["A", 1], ["B", 2]], "", {"error_bars": "on"})
        self.assertTrue(any("No error bars" in note for note in plan["notes"]))
        charts.render_svg(plan["spec"])


class SortTests(unittest.TestCase):
    def test_each_axis_can_be_resorted(self):
        cols = [{"name": "group", "dtype": "string"}, {"name": "total", "dtype": "float"}]
        rows = [["B", 2], ["A", 3], ["C", 1]]
        plan = charts.plan_chart(cols, rows, "", {"sort_x": "asc", "sort_y": "desc"})
        encoding = plan["spec"]["encoding"]
        self.assertEqual(encoding["x"]["sort"], "ascending")
        self.assertTrue(encoding["y"]["scale"]["reverse"])
        self.assertEqual(plan["axes"], {"x": {"kind": "category", "title": "Group"}, "y": {"kind": "value", "title": "Total"}})
        value = charts.plan_chart(cols, rows, "", {"sort_x": "value_asc"})
        self.assertEqual(value["spec"]["encoding"]["x"]["sort"], ["C", "B", "A"])

    def test_bars_with_error_bars_sort_by_their_means(self):
        random.seed(1)
        rows = [[group, random.gauss(10 + index, 0.5)] for index, group in enumerate("ABCD") for _ in range(12)]
        cols = [{"name": "group", "dtype": "string"}, {"name": "score", "dtype": "float"}]
        plan = charts.plan_chart(cols, rows, "score by group with error bars", {"sort_x": "value_desc"})
        self.assertEqual([layer["encoding"]["x"]["sort"] for layer in plan["spec"]["layer"]], [["D", "C", "B", "A"]] * 2)

    def test_dates_as_categories_can_run_newest_first(self):
        plan = charts.plan_chart(COLS, monthly(6, ("EU", "US")), "", {"type": "stacked_bar", "sort_x": "desc"})
        order = plan["spec"]["encoding"]["x"]["sort"]
        self.assertEqual(order[0], "Jun 2023")
        self.assertEqual(order[-1], "Jan 2023")

    def test_unknown_values_fall_back(self):
        self.assertEqual(chart_options.clean({"sort_x": "sideways", "error_bars": "maybe", "forecast": "lots"}),
                         {"sort_x": "auto", "sort_y": "auto", "error_bars": "off", "forecast": 0})


if __name__ == "__main__":
    unittest.main()
