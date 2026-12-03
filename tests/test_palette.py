"""The chart colours must stay readable: 3:1 against the page (WCAG 1.4.11) and apart for colour-blind readers."""
import itertools
import json
import math
import re
import unittest

from backend import charts

WHITE, NIGHT = "#FFFFFF", "#18181B"
# Machado et al. (2009), full severity, applied to linear RGB.
CVD = {
    "deuteranopia": [[.367322, .860646, -.227968], [.280085, .672501, .047413], [-.011820, .042940, .968881]],
    "protanopia": [[.152286, 1.052583, -.204868], [.114503, .786281, .099216], [-.003882, -.048116, 1.051998]],
    "tritanopia": [[1.255528, -.076749, -.178779], [-.078411, .930809, .147602], [.004733, .691367, .303900]],
}


def _linear(hex_colour):
    out = []
    for i in (1, 3, 5):
        c = int(hex_colour[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return out


def _luminance(hex_colour):
    r, g, b = _linear(hex_colour)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _lab(rgb):
    r, g, b = rgb
    x, y, z = (.4124 * r + .3576 * g + .1805 * b) / .95047, .2126 * r + .7152 * g + .0722 * b, (.0193 * r + .1192 * g + .9505 * b) / 1.08883
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def distance(a, b):
    """Smallest colour difference (CIE76) between two colours, as seen normally and with each kind of colour blindness."""
    va, vb = _linear(a), _linear(b)
    seen = [(va, vb)] + [
        tuple([max(0.0, min(1.0, sum(m[i][j] * v[j] for j in range(3)))) for i in range(3)] for v in (va, vb))
        for m in CVD.values()
    ]
    return min(math.dist(_lab(x), _lab(y)) for x, y in seen)


class PaletteTests(unittest.TestCase):
    def test_every_colour_reaches_3_to_1_on_white(self):
        for colour in charts.PALETTE:
            self.assertGreaterEqual(contrast(colour, WHITE), 3.0, colour)

    def test_dark_palette_reaches_4_5_to_1_on_a_dark_page(self):
        for colour in charts.DARK_PALETTE:
            self.assertGreaterEqual(contrast(colour, NIGHT), 4.5, colour)

    def test_palettes_pair_up_and_cover_the_series_limit(self):
        self.assertEqual(len(charts.PALETTE), len(charts.DARK_PALETTE))
        self.assertGreaterEqual(len(charts.PALETTE), charts.MAX_SERIES)
        self.assertLessEqual(charts.MAX_SERIES, len(charts.SHAPES))
        self.assertLessEqual(charts.MAX_SERIES, len(charts.DASHES))

    def test_first_four_colours_stay_distinct_for_colour_blind_readers(self):
        for palette in (charts.PALETTE, charts.DARK_PALETTE):
            for a, b in itertools.combinations(palette[:4], 2):
                self.assertGreaterEqual(distance(a, b), 12, (a, b))

    def test_all_colours_stay_apart(self):
        for palette in (charts.PALETTE, charts.DARK_PALETTE):
            for a, b in itertools.combinations(palette, 2):
                self.assertGreaterEqual(distance(a, b), 7, (a, b))

    def test_the_first_two_colours_are_complementary(self):
        import colorsys

        def hue(colour):
            return colorsys.rgb_to_hsv(*[int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)])[0] * 360

        gap = abs(hue(charts.PALETTE[0]) - hue(charts.PALETTE[1]))
        self.assertGreaterEqual(min(gap, 360 - gap), 150)

    def test_specs_use_only_palette_colours(self):
        import datetime as dt

        def cols(*pairs):
            return [{"name": n, "dtype": t} for n, t in pairs]

        months = [dt.date(2024, m, 1) for m in range(1, 7)]
        cases = [
            (cols(("month", "date"), ("region", "string"), ("sales", "float")), [[m, r, i + 1.0] for i, m in enumerate(months) for r in "ABCDEFG"], {"type": "line"}),
            (cols(("region", "string"), ("kind", "string"), ("sales", "float")), [[r, k, 1.0 + i] for i, (r, k) in enumerate((r, k) for r in "NS" for k in "abc")], {"type": "stacked_bar"}),
            (cols(("channel", "string"), ("sales", "float")), [["a", 3.0], ["b", 2.0], ["c", 1.0]], {"type": "donut"}),
            (cols(("sales", "float")), [[12.5]], {}),
        ]
        allowed = {c.upper() for c in charts.PALETTE}
        for columns, rows, hint in cases:
            plan = charts.plan_chart(columns, rows, "", hint)
            used = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{6}", json.dumps(plan["spec"], default=str)) } - {c.upper() for c in charts.DARK_PALETTE}
            self.assertLessEqual(used, allowed, plan["type"])

    def test_specs_carry_both_palettes_for_the_browser(self):
        plan = charts.plan_chart([{"name": "sales", "dtype": "float"}], [[1.0]], "", None)
        self.assertEqual(plan["spec"]["usermeta"]["palette"], charts.PALETTE)
        self.assertEqual(plan["spec"]["usermeta"]["darkPalette"], charts.DARK_PALETTE)


if __name__ == "__main__":
    unittest.main()
