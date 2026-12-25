"""
DemandForecastUtils のテスト。シートは使わず、get_all_values と同じ形の値で確かめる。

    python -m unittest src.tests.test_demand_forecast_utils
"""
import unittest

import pandas as pd

from src.components.utils.demand_forecast.DemandForecastUtils import (
    TOTAL, accuracy, actuals_frame, backtest, business_today, checks_frame, period_total, recommend_order,
    round_to_step, stale_forecast_days, to_frame, upcoming, with_lead,
)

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
        self.assertEqual(df.columns.tolist(), ["target_date", "forecast_date", "細麺", "中太麺", "平打ち麺"])
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(df["target_date"]))
        self.assertTrue(df["target_date"].is_monotonic_increasing)

    def test_noodles_are_numeric(self):
        df = to_frame(VALUES).set_index("target_date")
        self.assertAlmostEqual(df.loc["2026-12-03", "細麺"], 35.5)

    def test_empty_sheet(self):
        self.assertTrue(to_frame([]).empty)
        self.assertTrue(to_frame([HEADER]).empty)


class TestUpcoming(unittest.TestCase):

    def test_drops_today_and_before(self):
        df = upcoming(to_frame(VALUES), "2026-12-02 21:30")
        self.assertEqual(df["target_date"].dt.strftime("%m-%d").tolist(), ["12-03", "12-04", "12-05"])


class TestBusinessToday(unittest.TestCase):

    def test_after_midnight_is_previous_day(self):
        # 閉店後の0時台は、まだ前日の営業日
        self.assertEqual(business_today(pd.Timestamp("2026-12-05 00:30")), pd.Timestamp("2026-12-04"))
        self.assertEqual(business_today(pd.Timestamp("2026-12-05 04:59")), pd.Timestamp("2026-12-04"))

    def test_switches_at_cutoff(self):
        self.assertEqual(business_today(pd.Timestamp("2026-12-05 05:00")), pd.Timestamp("2026-12-05"))
        self.assertEqual(business_today(pd.Timestamp("2026-12-04 23:50")), pd.Timestamp("2026-12-04"))

    def test_same_range_before_and_after_midnight(self):
        df = to_frame(VALUES)
        before = upcoming(df, business_today(pd.Timestamp("2026-12-02 23:50")))
        after = upcoming(df, business_today(pd.Timestamp("2026-12-03 00:10")))
        self.assertEqual(before["target_date"].tolist(), after["target_date"].tolist())


class TestPeriodTotal(unittest.TestCase):

    def setUp(self):
        self.df = upcoming(to_frame(VALUES), "2026-12-02")

    def test_sum_then_ceil(self):
        # 細麺 35.5 + 41.4 = 76.9 → 77。日ごとに切り上げると 36 + 42 = 78 になってしまう
        total = period_total(self.df, 0, 2)
        self.assertEqual(total, {"細麺": 77, "中太麺": 49, "平打ち麺": 14, "合計": 140})

    def test_exact_integer_is_not_rounded_up(self):
        df = pd.DataFrame({"target_date": pd.to_datetime(["2026-12-03", "2026-12-04"]),
                           "細麺": [0.1, 0.2], "中太麺": [1.0, 2.0], "平打ち麺": [0.0, 0.0]})
        # 0.1 + 0.2 は浮動小数で 0.30000000000000004 になるが、1 に切り上げるのは正しい。
        # 1.0 + 2.0 = 3.0 は 3 のまま
        self.assertEqual(period_total(df, 0, 2)["中太麺"], 3)

    def test_total_is_sum_of_ceiled_noodles(self):
        # 麺種ごとに切り上げてから足す: 12.4 → 13、14.6 → 15 で、合計は 27 ではなく 28
        df = pd.DataFrame({"target_date": pd.to_datetime(["2026-12-03"]),
                           "細麺": [12.4], "中太麺": [14.6], "平打ち麺": [0.0]})
        total = period_total(df, 0, 1)
        self.assertEqual((total["細麺"], total["中太麺"], total["合計"]), (13, 15, 28))

    def test_range_past_the_end_is_clipped(self):
        total = period_total(self.df, 2, 10)
        self.assertEqual(total["細麺"], 54)


def _daily(rows):
    """[(日付, 細麺, 中太麺, 平打ち麺), ...] から upcoming と同じ形の表を作る。"""
    return pd.DataFrame({
        "target_date": pd.to_datetime([r[0] for r in rows]),
        "細麺": [r[1] for r in rows], "中太麺": [r[2] for r in rows], "平打ち麺": [r[3] for r in rows],
    })


class TestRecommendOrder(unittest.TestCase):

    # 毎日 細麺50・中太麺30・平打ち麺10 を使う(合計90玉)
    DF = _daily([(d, 50.0, 30.0, 10.0) for d in
                 ["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", "2026-12-09", "2026-12-10"]])

    def test_total_is_lot_and_step_is_10(self):
        for lot in (180, 360):
            order = recommend_order(self.DF, {"細麺": 60, "中太麺": 40, "平打ち麺": 20}, "2026-12-05", lot)
            self.assertEqual(sum(order.values()), lot)
            self.assertTrue(all(v % 10 == 0 for v in order.values()))

    def test_no_stock_follows_demand_ratio(self):
        # 在庫0なら、需要の比率 50:30:10 のとおり
        order = recommend_order(self.DF, {"細麺": 0, "中太麺": 0, "平打ち麺": 0}, "2026-12-03", 180)
        self.assertEqual(order, {"細麺": 100, "中太麺": 60, "平打ち麺": 20})

    def test_stock_left_at_delivery_reduces_that_noodle(self):
        # 納品日(12/5)の前に2日分使い、納品時の在庫は 細麺100・中太麺0・平打ち麺0。
        # 3種が同時に切れるのは納品から 280/90 ≒ 3.11日後で、そのとき要るのは
        # 細麺 50×3.11−100 ≒ 56、中太麺 30×3.11 ≒ 93、平打ち麺 10×3.11 ≒ 31 → 10玉単位で 60/90/30
        order = recommend_order(self.DF, {"細麺": 200, "中太麺": 60, "平打ち麺": 20}, "2026-12-05", 180)
        self.assertEqual(order, {"細麺": 60, "中太麺": 90, "平打ち麺": 30})

    def test_shortage_before_delivery_is_not_carried_over(self):
        # 納品前に切れた分(マイナスの在庫)は取り戻せないので、0から数える
        short = recommend_order(self.DF, {"細麺": 0, "中太麺": 0, "平打ち麺": 0}, "2026-12-05", 180)
        zero = recommend_order(self.DF, {"細麺": 0, "中太麺": 0, "平打ち麺": 0}, "2026-12-03", 180)
        self.assertEqual(short, zero)

    def test_lot_beyond_forecast_range(self):
        # 予測の最後まで持っても余る分は、需要の比率で割り振る
        order = recommend_order(self.DF.iloc[:1], {"細麺": 0, "中太麺": 0, "平打ち麺": 0}, "2026-12-03", 360)
        self.assertEqual(sum(order.values()), 360)
        self.assertEqual(order, {"細麺": 200, "中太麺": 120, "平打ち麺": 40})


class TestRoundToStep(unittest.TestCase):

    def test_keeps_total(self):
        self.assertEqual(round_to_step({"a": 33.4, "b": 33.3, "c": 33.3}, 100, 10), {"a": 40, "b": 30, "c": 30})
        self.assertEqual(round_to_step({"a": 0.0, "b": 180.0, "c": 0.0}, 180, 10), {"a": 0, "b": 180, "c": 0})




ACTUALS = [
    ["target_date", "細麺", "中太麺", "平打ち麺", "白味噌"],
    ["2026-12-02", "44.0", "25.0", "7.0", "22"],
    ["2026-12-03", "30.0", "20.0", "10.0", "20"],
    ["2026-12-04", "0", "0", "0", "0"],  # 臨時休業
]


class TestBacktest(unittest.TestCase):

    def test_actuals_drop_closed_days(self):
        df = actuals_frame(ACTUALS)
        self.assertEqual(df["target_date"].dt.day.tolist(), [2, 3])

    def test_lead_counts_business_days_per_forecast_date(self):
        df = with_lead(to_frame(VALUES))
        lead = dict(zip(zip(df["forecast_date"].dt.day, df["target_date"].dt.day), df["lead"]))
        self.assertEqual(lead, {(1, 2): 1, (2, 3): 1, (2, 4): 2, (2, 5): 3})

    def test_backtest_keeps_days_with_actuals(self):
        bt = backtest(to_frame(VALUES), actuals_frame(ACTUALS), lead=1)
        self.assertEqual(bt["target_date"].dt.day.tolist(), [2, 3])
        self.assertAlmostEqual(bt.loc[0, "細麺_予測"], 40.0)
        self.assertAlmostEqual(bt.loc[0, "細麺_実績"], 44.0)
        self.assertAlmostEqual(bt.loc[1, f"{TOTAL}_予測"], 35.5 + 22.3 + 6.3)

    def test_accuracy(self):
        bt = backtest(to_frame(VALUES), actuals_frame(ACTUALS), lead=1)
        acc = accuracy(bt)
        # 細麺: 予測 40, 35.5 / 実績 44, 30 → ずれ 4 + 5.5、合計 75.5 vs 74
        self.assertAlmostEqual(acc["細麺"]["wape"], 9.5 / 74)
        self.assertAlmostEqual(acc["細麺"]["bias"], 75.5 / 74 - 1)




class TestChecksFrame(unittest.TestCase):

    def test_empty_or_missing_header_returns_empty(self):
        self.assertTrue(checks_frame([]).empty)
        self.assertTrue(checks_frame([["run_date", "種類", "内容"]]).empty)
        self.assertTrue(checks_frame([["run_date", "内容"], ["2026-12-25", "foo"]]).empty)

    def test_ok_only_is_filtered_out(self):
        values = [
            ["run_date", "種類", "内容"],
            ["2026-12-25", "問題なし", ""],
        ]
        self.assertTrue(checks_frame(values).empty)

    def test_anomalies_are_kept(self):
        values = [
            ["run_date", "種類", "内容"],
            ["2026-12-25", "問題なし", ""],
            ["2026-12-25", "未登録のメニュー", "新作味噌(5杯)"],
            ["2026-12-25", "販売数の遅れ", "実績が41日前"],
        ]
        got = checks_frame(values)
        self.assertEqual(len(got), 2)
        self.assertEqual(got["種類"].tolist(), ["未登録のメニュー", "販売数の遅れ"])
        self.assertEqual(got["内容"].tolist(), ["新作味噌(5杯)", "実績が41日前"])


class TestStaleForecastDays(unittest.TestCase):

    def test_same_or_future_date_is_zero(self):
        df = pd.DataFrame({"forecast_date": pd.to_datetime(["2026-12-25"])})
        self.assertEqual(stale_forecast_days(df, "2026-12-25"), 0)
        self.assertEqual(stale_forecast_days(df, "2026-12-24"), 0)

    def test_behind_date_returns_day_count(self):
        df = pd.DataFrame({"forecast_date": pd.to_datetime(["2026-12-23", "2026-12-22"])})
        self.assertEqual(stale_forecast_days(df, "2026-12-25"), 2)

    def test_empty_or_nat_is_zero(self):
        self.assertEqual(stale_forecast_days(pd.DataFrame(), "2026-12-25"), 0)
        df = pd.DataFrame({"forecast_date": pd.to_datetime([None])})
        self.assertEqual(stale_forecast_days(df, "2026-12-25"), 0)


if __name__ == "__main__":
    unittest.main()
