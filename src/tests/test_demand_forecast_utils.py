"""
DemandForecastUtils のテスト。シートは使わず、get_all_values と同じ形の値で確かめる。

    python -m unittest src.tests.test_demand_forecast_utils
"""
import unittest

import pandas as pd

from src.components.utils.demand_forecast.DemandForecastUtils import period_total, to_frame, upcoming

HEADER = ["target_date", "forecast_date", "actual_last_date", "細麺", "中太麺", "平打ち麺", "白味噌", "赤味噌"]
VALUES = [
    HEADER,
    ["2026-12-05", "2026-12-02", "2026-10-31", "53.4", "31.2", "8.5", "30.0", "20.5"],
    ["2026-12-03", "2026-12-02", "2026-10-31", "35.5", "22.3", "6.3", "20.0", "15.2"],
    ["2026-12-04", "2026-12-02", "2026-10-31", "41.4", "26.2", "6.9", "25.0", "", ],
    ["2026-12-02", "2026-12-01", "2026-10-31", "40.0", "25.0", "7.0", "22.0", "16.0"],
]


class TestToFrame(unittest.TestCase):

    def test_types_and_order(self):
        df = to_frame(VALUES)
        self.assertEqual(df.columns.tolist(), ["target_date", "細麺", "中太麺", "平打ち麺", "杯数"])
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(df["target_date"]))
        self.assertTrue(df["target_date"].is_monotonic_increasing)

    def test_cups_sum_categories_only(self):
        # 杯数はカテゴリの列(白味噌・赤味噌)の合計。麺種の玉数は足さない。空のセルは0
        df = to_frame(VALUES).set_index("target_date")
        self.assertAlmostEqual(df.loc["2026-12-03", "杯数"], 35.2)
        self.assertAlmostEqual(df.loc["2026-12-04", "杯数"], 25.0)

    def test_empty_sheet(self):
        self.assertTrue(to_frame([]).empty)
        self.assertTrue(to_frame([HEADER]).empty)


class TestUpcoming(unittest.TestCase):

    def test_drops_today_and_before(self):
        df = upcoming(to_frame(VALUES), "2026-12-02 21:30")
        self.assertEqual(df["target_date"].dt.strftime("%m-%d").tolist(), ["12-03", "12-04", "12-05"])


class TestPeriodTotal(unittest.TestCase):

    def setUp(self):
        self.df = upcoming(to_frame(VALUES), "2026-12-02")

    def test_sum_then_ceil(self):
        # 細麺 35.5 + 41.4 = 76.9 → 77。日ごとに切り上げると 36 + 42 = 78 になってしまう
        total = period_total(self.df, 0, 2)
        self.assertEqual(total, {"細麺": 77, "中太麺": 49, "平打ち麺": 14, "合計": 140, "杯数": 61})

    def test_exact_integer_is_not_rounded_up(self):
        df = pd.DataFrame({"target_date": pd.to_datetime(["2026-12-03", "2026-12-04"]),
                           "細麺": [0.1, 0.2], "中太麺": [1.0, 2.0], "平打ち麺": [0.0, 0.0], "杯数": [1.0, 2.0]})
        # 0.1 + 0.2 は浮動小数で 0.30000000000000004 になるが、1 に切り上げるのは正しい。
        # 1.0 + 2.0 = 3.0 は 3 のまま
        self.assertEqual(period_total(df, 0, 2)["中太麺"], 3)

    def test_range_past_the_end_is_clipped(self):
        total = period_total(self.df, 2, 10)
        self.assertEqual(total["細麺"], 54)


if __name__ == "__main__":
    unittest.main()
