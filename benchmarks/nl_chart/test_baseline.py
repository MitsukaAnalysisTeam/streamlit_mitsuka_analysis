"""基準値（baseline / data_tools.demand_baseline）の単体テスト。API もスプレッドシートも使わない。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd

from src.components.assistant import baseline as bl
from src.components.assistant import data_tools as dt


def test_classify_items_uses_pos_label_then_category_then_flag():
    tx = pd.DataFrame({"商品ラベル": ["白味噌", "おでん", "唐揚げ(大)", "唐揚げ(大)", "烏龍茶"],
                       "カテゴリー名": ["ラーメン", "一品", "一品", "一品", "ソフトドリンク"], "注文数量": [3, 2, 1, 1, 1]})
    tx_cat = pd.Series(["白味噌", "未分類", "唐揚げ", "唐揚げ", "烏龍茶"])
    item2cat = {"白味噌": "白味噌", "唐揚げ(小)": "唐揚げ", "赤(ノーマル)": "赤味噌", "ドラフト": "ドラフト"}
    flags = {"赤味噌": ["1"], "ドラフト": ["4", "4.1"]}
    m = bl.classify_items(["白味噌", "おでん", "唐揚げ(小)", "赤(ノーマル)", "ドラフト", "謎"], tx, item2cat, flags, tx_cat)
    assert m == {"白味噌": "麺", "おでん": "一品",  # ①商品名そのもの
                 "唐揚げ(小)": "一品",  # ②同じカテゴリの別の商品から
                 "赤(ノーマル)": "麺", "ドラフト": "アルコール",  # ③flag
                 "謎": bl.UNCLASSIFIED}


# 2026年9月〜11月の水曜と土曜（営業日）。水: 客40・麺30・一品10、土: 客80・麺60・一品20。分類なしが1日1個
def _data():
    days = pd.date_range("2025-12-01", "2026-11-30")
    days = [d for d in days if d.dayofweek in (2, 5)]  # 水・土
    wed = [d.dayofweek == 2 for d in days]
    daily = pd.DataFrame({"麺": [30 if w else 60 for w in wed], "一品": [10 if w else 20 for w in wed],
                          "アルコール": 0, "ソフトドリンク": 0, "その他": 0, bl.UNCLASSIFIED: 1}, index=pd.DatetimeIndex(days))
    df_dic = {}
    for d, w in zip(days, wed):
        df_dic.setdefault(str(d.year), {}).setdefault(str(d.month), []).append(
            {"idx": f"{d.month}/{d.day}(x)", "1日総売上": 1000, "1日総客数": 40 if w else 80})
    df_dic = {y: {m: pd.DataFrame(rows).set_index("idx") for m, rows in ms.items()} for y, ms in df_dic.items()}
    tx = pd.DataFrame({"日付": pd.to_datetime(["2026-09-02", "2026-09-02", "2026-11-04"]), "来店時": [12, 12, 19],
                       "大分類": ["麺", "一品", "アルコール"], "注文数量": [3, 1, 2]})
    return df_dic, bl.OrderData(daily=daily, tx=tx)


def test_guests_by_day_reads_date_from_month_key():
    df_dic, _ = _data()
    g = bl.guests_by_day(df_dic)
    assert g.index.min() == pd.Timestamp("2025-12-03") and g.loc["2026-11-04", "曜日"] == "水"
    assert bl.last_month(g) == (2026, 11)


def test_monthly_and_weekday_tables():
    df_dic, orders = _data()
    g = bl.guests_by_day(df_dic)
    t, lines = bl.monthly_table(g, orders, (2026, 11))
    row = t.set_index("項目")
    # 構成比: 麺 : 一品 : 分類なし(その他) は 水 30:10:1、土 60:20:1。両方の日数がほぼ同じなら麺 ≈ 72%
    assert 70 < row.loc["麺", "直近3カ月（構成比%）"] < 75
    assert row.loc["注文合計", "直近3カ月（構成比%）"] == 100.0
    assert row.loc["麺", "直近3カ月（客1人あたり）"] == 0.75  # 30/40 = 60/80
    assert "2026年9月〜2026年11月" in lines[0] and "2025年12月〜2026年11月" in lines[1] and "分類できなかった注文" in lines[0]
    w, wl = bl.weekday_table(g, orders, (2026, 11))
    wd = w.set_index(["曜日", "項目"])
    assert wd.loc[("水", "客数"), "直近3カ月"] == 40 and wd.loc[("土", "麺"), "過去12カ月"] == 60
    assert wd.loc[("水", "その他"), "直近3カ月"] == 1  # 分類なしは「その他」に含む
    assert list(dict.fromkeys(w["曜日"])) == ["水", "土", "1週間"]


def test_rare_weekdays_are_left_out_of_weekday_rows():
    df_dic, orders = _data()
    df_dic["2026"]["11"].loc["11/2(月)"] = {"1日総売上": 1000, "1日総客数": 200}  # 臨時営業の月曜1日
    g = bl.guests_by_day(df_dic)
    w, lines = bl.weekday_table(g, orders, (2026, 11))
    assert "月" not in set(w["曜日"]) and "月 1日" in lines[0]


def test_hourly_order_table_notes_short_coverage():
    _, orders = _data()
    t, lines = bl.hourly_order_table(orders, (2026, 11))
    row12 = t.set_index("時間").loc["12時"]
    assert row12["麺%（直近3カ月）"] == 75.0 and row12["注文数（直近3カ月）"] == 2.0  # 4個 ÷ 2日
    assert "しかないので" not in lines[0]  # 直近3カ月は9月からそろっている
    assert "2026年9月〜2026年11月の分しかない" in lines[1]  # 過去12カ月は会計データが足りない


def test_demand_baseline_tool_registers_tables_and_validates():
    df_dic, orders = _data()
    ctx = dt.DataContext(df_dic, order_loader=lambda: orders)
    r = dt.run_tool(ctx, "demand_baseline", {"unit": "月"})
    assert r["dataset_id"] == "d1" and "予測モデルではなく" in r["lines"][0]
    assert ctx.tables[0][0].startswith("1か月あたり")
    assert "error" in dt.run_tool(ctx, "demand_baseline", {"unit": "年"})
    assert "error" in dt.run_tool(ctx, "demand_baseline", {"unit": "時間"})  # 時間別のデータがない
    assert "error" in dt.run_tool(dt.DataContext(df_dic), "demand_baseline", {"unit": "曜日"})


def test_router_sends_forecast_questions_to_data():
    from src.components.assistant.router import needs_data_route

    assert needs_data_route("来月の客数の予測を出して") and needs_data_route("仕入れの目安を知りたい")


def test_last_month_skips_the_month_in_progress():
    import pandas as pd
    from datetime import date
    from src.components.assistant import baseline as bl
    g = pd.DataFrame({"客数": [1, 1]}, index=pd.to_datetime(["2026-11-29", "2026-12-10"]))
    assert bl.last_month(g, today=date(2026, 12, 23)) == (2026, 11)   # 12月はまだ終わっていない
    assert bl.last_month(g, today=date(2027, 1, 5)) == (2026, 12)
