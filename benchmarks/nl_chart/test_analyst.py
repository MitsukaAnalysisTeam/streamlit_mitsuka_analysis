"""データ取得つきの回答（data_tools / analyst）の単体テスト。API は呼ばない。"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd

from src.components.assistant import data_tools as dt
from src.components.assistant.data_tools import DataContext
from src.components.assistant.analyst import answer_with_data


def _df(days, sales_per_day, guests_per_day):
    return pd.DataFrame({
        "売上(昼)": [sales_per_day // 2] * days, "売上(夜)": [sales_per_day - sales_per_day // 2] * days,
        "1日総売上": [sales_per_day] * days, "1日総客数": [guests_per_day] * days,
    })


# 2025年12月: 10日×10万円、2026年12月: データなし、2026年1月: 5日×20万円
DF = {"2025": {"12": _df(10, 100_000, 50)}, "2026": {"1": _df(5, 200_000, 80), "2": pd.DataFrame()}}


def _menu(source, slot, mode):
    idx = pd.to_datetime(["2025-12-01", "2025-12-02", "2026-01-05"])
    return {"秋鹿": pd.DataFrame({"秋鹿": [1, 2, 3], "秋鹿(限定)": [1, 0, 0]}, index=idx),
            "ドラフト": pd.DataFrame({"ドラフト": [10, 10, 10]}, index=idx)}


def _ctx():
    return DataContext(DF, menu_loader=_menu)


def test_parse_month():
    assert dt.parse_month("2025_12") == (2025, 12) and dt.parse_month("2025年1月") == (2025, 1)
    try:
        dt.parse_month("来月")
        assert False
    except ValueError:
        pass


def test_compare_periods_computes_diff_and_reports_missing():
    r = dt.compare_periods(_ctx(), "2025_12", "2025_12", "2026_01", "2026_02", "前", "後")
    assert r["a"]["stats"]["売上合計"] == 1_000_000 and r["b"]["stats"]["売上合計"] == 1_000_000
    assert r["b"]["months_missing"] == ["2026年2月"]
    assert r["diff"]["売上合計の差"] == 0 and r["diff"]["1日平均売上の差"] == 100_000
    assert r["diff"]["1日平均売上の増減率(%)"] == 100.0


def test_compare_with_no_data_has_no_diff():
    r = dt.compare_periods(_ctx(), "2025_12", "2025_12", "2030_01", "2030_02")
    assert r["diff"] is None and "データがありません" in " ".join(r["lines"])


def test_run_tool_returns_error_instead_of_raising():
    assert "error" in dt.run_tool(_ctx(), "monthly_summary", {"start": "x", "end": "y"})
    assert "error" in dt.run_tool(_ctx(), "nope", {})


def test_menu_totals_and_monthly():
    r = dt.menu_totals(_ctx(), "alcohol", "全体", "販売数", "2025_12", "2026_01", 5)
    assert r["rows"][0]["カテゴリ"] == "ドラフト" and r["rows"][0]["合計（販売数）"] == 30
    assert r["rows"][1]["合計（販売数）"] == 7  # 秋鹿: 1+2+3+1
    m = dt.menu_monthly(_ctx(), "alcohol", "全体", "販売数", "秋鹿", "2025_12", "2026_01")
    assert [row["秋鹿"] for row in m["rows"]] == [4, 3]
    assert "error" in dt.run_tool(_ctx(), "menu_monthly", dict(source="alcohol", slot="全体", mode="販売数", keyword="焼酎", start="2025_12", end="2026_01"))


def test_compare_menu_periods_uses_business_days():
    # 秋鹿(+限定): 2025-12 は 1+1+2+0=4杯（営業10日）、2026-01 は 3杯（営業5日）
    r = dt.compare_menu_periods(_ctx(), "alcohol", "全体", "販売数", "秋鹿", "2025_12", "2025_12", "冬前", "2026_01", "2026_01", "冬後")
    a, b = r["rows"]
    assert (a["合計"], a["営業日数"], a["1日平均"]) == (4, 10, 0.4) and (b["合計"], b["営業日数"], b["1日平均"]) == (3, 5, 0.6)
    assert r["diff"]["1日平均の差"] == 0.2 and r["diff"]["1日平均の増減率(%)"] == 50.0


def test_unit_groups_by_year_and_period():
    m = dt.menu_monthly(_ctx(), "alcohol", "全体", "販売数", "秋鹿", "2025_12", "2026_02", "年")
    assert [(r["年"], r["秋鹿"]) for r in m["rows"]] == [("2025年", 4), ("2026年", 3)]
    d = dt.monthly_summary(_ctx(), "2025_12", "2026_02", "期間")
    assert len(d["rows"]) == 1 and d["rows"][0]["客数合計"] == 900 and d["rows"][0]["期間"] == "2025年12月〜2026年2月"
    assert d["missing_months"] == ["2026年2月"]
    assert "error" in dt.run_tool(_ctx(), "monthly_summary", {"start": "2025_12", "end": "2026_01", "unit": "週"})


def test_calc_divides_two_tables_by_key():
    # 秋鹿の1人あたり杯数 = 販売数 ÷ 客数（2025年: 4 ÷ 500、2026年: 3 ÷ 400）
    ctx = _ctx()
    m = dt.menu_monthly(ctx, "alcohol", "全体", "販売数", "秋鹿", "2025_12", "2026_02", "年")
    d = dt.monthly_summary(ctx, "2025_12", "2026_02", "年")
    r = dt.run_tool(ctx, "calc", dict(left_id=m["dataset_id"], left_col="秋鹿", right_id=d["dataset_id"], right_col="客数合計",
                                      key="年", op="割り算", name="1人あたり杯数"))
    assert [row["1人あたり杯数"] for row in r["rows"]] == [0.008, round(3 / 400, 3)]
    pct = dt.calc(ctx, m["dataset_id"], "秋鹿", d["dataset_id"], "客数合計", "年", "割り算（%）", "割合")
    assert pct["rows"][0]["割合"] == 0.8
    # 単位が合わないとエラーで直させる
    mm = dt.menu_monthly(ctx, "alcohol", "全体", "販売数", "秋鹿", "2025_12", "2026_01", "月")
    assert "error" in dt.run_tool(ctx, "calc", dict(left_id=mm["dataset_id"], left_col="秋鹿", right_id=d["dataset_id"],
                                                    right_col="客数合計", key="年", op="割り算", name="x"))


def test_router():
    from src.components.assistant.router import needs_data_route

    assert needs_data_route("夏と冬の秋鹿の1日平均杯数の差を見せて") and needs_data_route("去年と比べて客数はどう？")
    assert not needs_data_route("ビールの平均杯数の月別推移") and not needs_data_route("先月のランチの売上を円グラフで")


def test_weekday_summary():
    df = _df(2, 100_000, 50)
    df["曜日"] = ["土", "日"]
    r = dt.weekday_summary(DataContext({"2025": {"12": df}}), "2025_12", "2025_12")
    assert [x["曜日"] for x in r["rows"]] == ["土", "日"]


def test_draw_chart_uses_dataset_and_validates():
    ctx = _ctx()
    r = dt.run_tool(ctx, "monthly_summary", {"start": "2025_12", "end": "2026_01"})
    ok = dt.run_tool(ctx, "draw_chart", dict(dataset_id=r["dataset_id"], chart_type="bar", x="月", ys=["売上合計"], title="売上", highlight="max"))
    assert ok.get("ok") and len(ctx.figures) == 1 and list(ctx.figures[0].data[0].y) == [1_000_000, 1_000_000]
    for bad in (dict(dataset_id="d99", chart_type="bar", x="月", ys=["売上合計"]),
                dict(dataset_id=r["dataset_id"], chart_type="bar", x="月", ys=["ない列"]),
                dict(dataset_id=r["dataset_id"], chart_type="radar", x="月", ys=["売上合計"])):
        assert "error" in dt.run_tool(ctx, "draw_chart", {**bad, "title": "t", "highlight": "none"})
    assert len(ctx.figures) == 1


def test_menu_activity_select_rows_and_draw():
    ctx = _ctx()
    r = dt.menu_activity(ctx, "alcohol", "全体", "2025_12", "2026_01", 10)
    akishika = next(row for row in r["rows"] if row["カテゴリ"] == "秋鹿")
    assert (akishika["販売数"], akishika["売れた月数"], akishika["今も販売中"]) == (7, 2, True)
    assert akishika["初めて売れた月"] == "2025年12月" and akishika["売れた月あたり販売数"] == 3.5
    # ドラフト(15/月) と 秋鹿(3.5/月) を、売れた月あたりで小さい順に
    sel = dt.run_tool(ctx, "select_rows", dict(dataset_id=r["dataset_id"], sort_by="売れた月あたり販売数", descending=False,
                                                filter_column="カテゴリ", keep_values=[], top_n=0))
    assert [(row["順位"], row["カテゴリ"]) for row in sel["rows"]] == [(1, "秋鹿"), (2, "ドラフト")]
    only = dt.select_rows(ctx, r["dataset_id"], "", True, "カテゴリ", ["秋鹿"], 0)
    assert [row["カテゴリ"] for row in only["rows"]] == ["秋鹿"]
    ok = dt.run_tool(ctx, "draw_chart", dict(dataset_id=only["dataset_id"], chart_type="bar", x="カテゴリ", ys=["販売数"], title="t", highlight="none"))
    assert ok.get("ok") and list(ctx.figures[-1].data[0].x) == ["秋鹿"]
    assert "error" in dt.run_tool(ctx, "select_rows", dict(dataset_id=r["dataset_id"], sort_by="", descending=True,
                                                           filter_column="カテゴリ", keep_values=["焼酎"], top_n=0))


def test_glossary_is_in_prompt():
    from datetime import date as _d
    from src.components.assistant.analyst import system_prompt

    assert "秋鹿" in system_prompt(_d(2026, 12, 4), "x") and "日本酒" in system_prompt(_d(2026, 12, 4), "x")


def _scripted(final_text):
    """1回目はツール呼び出し、2回目は文章、を返す偽の API。"""
    sent = []

    def post(url, headers, body):
        sent.append(body)
        if len(sent) == 1:
            args = {"a_start": "2025_12", "a_end": "2025_12", "a_label": "前", "b_start": "2026_01", "b_end": "2026_01", "b_label": "後"}
            return {"id": "r1", "usage": {"input_tokens": 10, "output_tokens": 5},
                    "output": [{"type": "function_call", "name": "compare_periods", "call_id": "c1", "arguments": json.dumps(args)}]}
        return {"id": "r2", "usage": {"input_tokens": 20, "output_tokens": 8},
                "output": [{"type": "message", "content": [{"type": "output_text", "text": final_text}]}]}

    return post, sent


def test_answer_with_data_passes_tool_result_back_and_accepts_matching_numbers():
    post, sent = _scripted("後の売上は1,000,000円で、前と同じです。")
    text, info = answer_with_data("売上の差は？", _ctx(), api_key="k", today=date(2026, 12, 3), post=post)
    assert info["source"] == "llm" and info["calls"][0]["tool"] == "compare_periods"
    assert sent[1]["previous_response_id"] == "r1" and sent[1]["input"][0]["call_id"] == "c1"
    assert info["usage"] == {"input_tokens": 30, "output_tokens": 13}


def test_answer_with_data_rejects_made_up_numbers():
    post, _ = _scripted("後の売上は9,999,999円です。")
    text, info = answer_with_data("売上の差は？", _ctx(), api_key="k", today=date(2026, 12, 3), post=post)
    assert info["source"] == "template" and info["unsupported"] == ["9999999"] and "集計結果" in text


def test_answer_with_data_retries_once_when_numbers_do_not_match():
    sent = []
    texts = iter(["後の売上は9,999,999円です。", "後の売上は1,000,000円です。"])

    def post(url, headers, body):
        sent.append(body)
        if len(sent) == 1:
            args = {"a_start": "2025_12", "a_end": "2025_12", "a_label": "前", "b_start": "2026_01", "b_end": "2026_01", "b_label": "後"}
            return {"id": "r1", "output": [{"type": "function_call", "name": "compare_periods", "call_id": "c1", "arguments": json.dumps(args)}]}
        return {"id": f"r{len(sent)}", "output": [{"type": "message", "content": [{"type": "output_text", "text": next(texts)}]}]}

    text, info = answer_with_data("売上は？", _ctx(), api_key="k", today=date(2026, 12, 3), post=post)
    assert info["source"] == "llm" and info["retry"] == ["9999999"] and "9999999" in sent[2]["input"][0]["content"].replace(",", "")
    assert "1,000,000" in text


def test_answer_with_data_survives_api_error():
    def boom(*a, **k):
        raise RuntimeError("down")

    text, info = answer_with_data("q", _ctx(), api_key="k", post=boom)
    assert info["source"] == "template" and "down" in info["error"]


def test_select_rows_on_empty_table_is_an_error_not_a_crash():
    ctx = _ctx()
    ctx.datasets["empty"] = pd.DataFrame()
    r = dt.run_tool(ctx, "select_rows", {"dataset_id": "empty", "sort_by": "", "descending": True,
                                         "filter_column": "", "keep_values": [], "top_n": 5})
    assert "error" in r and "空" in r["error"]


def test_run_tool_catches_unexpected_errors():
    def boom(*a, **k):
        raise IndexError("boom")
    ctx = DataContext(DF, menu_loader=boom)
    r = dt.run_tool(ctx, "menu_totals", {"source": "ramen", "slot": "昼", "mode": "販売数", "start": "2025_12", "end": "2025_12", "top_n": 5})
    assert "error" in r


def test_closed_month_counts_as_missing():
    df = _df(3, 0, 0)
    ctx = DataContext({"2025": {"12": df}, "2026": {"1": _df(20, 50_000, 60)}})
    r = dt.compare_periods(ctx, a_start="2025_12", a_end="2025_12", a_label="前", b_start="2026_01", b_end="2026_01", b_label="後")
    assert r["diff"] is None and "データがありません" in r["lines"][0]  # 落ちずに「データなし」と伝える


def test_draw_chart_strips_html_from_title():
    ctx = _ctx()
    ctx.datasets["t"] = pd.DataFrame({"月": ["1月", "2月"], "売上": [1, 2]})
    dt.draw_chart(ctx, "t", "bar", "月", ["売上"], '<a href="https://evil.example">見て</a>' + "あ" * 100, "none")
    title = ctx.figures[-1].layout.title.text
    assert "<" not in title and "evil" not in title and len(title) <= 60


def test_number_check_does_not_trust_numbers_in_the_prompt():
    post, _ = _scripted("後の売上は73.1万円です。")  # 73.1 は指示文の例にだけある数値
    text, info = answer_with_data("売上の差は？", _ctx(), api_key="k", today=date(2026, 12, 3), post=post)
    assert info["source"] == "template" and "73.1" in info["unsupported"]


def test_incomplete_response_is_not_shown():
    def post(url, headers, body):
        return {"id": "r1", "status": "incomplete", "output": [{"type": "message", "content": [{"type": "output_text", "text": "売上は"}]}]}
    text, info = answer_with_data("q", _ctx(), api_key="k", post=post)
    assert info["source"] == "template" and "途中" in info["error"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} tests passed")


def test_keyword_can_list_several_categories():
    m = dt.menu_monthly(_ctx(), "alcohol", "全体", "販売数", "秋鹿、ドラフト", "2025_12", "2026_01", "期間")
    assert m["matched_categories"] == ["秋鹿", "ドラフト"] and m["rows"][0]["合計"] == 37
    assert "error" in dt.run_tool(_ctx(), "menu_monthly", dict(source="alcohol", slot="全体", mode="販売数", keyword="焼酎、梅酒",
                                                               start="2025_12", end="2026_01", unit="月"))


def _hourly(metric):
    # 水曜2日・土曜1日。昼のピーク 12時、夜のピーク 19時、その間の 15〜16時 が少ない
    base = {"11時": 2, "12時": 10, "13時": 8, "14時": 4, "15時": 1, "16時": 0, "17時": 5, "18時": 6, "19時": 12,
            "20時": 9, "21時": 7, "22時": 4, "23時": 1}
    idx = ["2026-11-18", "2026-11-25", "2026-11-28"]
    df = pd.DataFrame([base, base, {**base, "15時": 6}], index=idx)
    df["曜日"] = ["水", "水", "土"]
    return df


def test_hourly_pattern_finds_quiet_hours_between_peaks():
    ctx = DataContext(DF, hourly_loader=_hourly)
    r = dt.run_tool(ctx, "hourly_pattern", dict(metric="客数", start="", end="", recent_weeks=4))
    assert r["columns"] == ["時間", "水曜", "土曜", "全体"]
    q = r["quiet_hours"]
    assert q["水曜"]["昼のピーク"] == "12時" and q["水曜"]["夜のピーク"] == "19時"
    assert q["水曜"]["少ない時間帯"] == ["15時", "16時"] and q["土曜"]["少ない時間帯"] == ["16時"]
    assert any("15時台〜16時台" in ln for ln in r["lines"]) and "2026年11月18日" in r["lines"][0]
    # recent_weeks=1 は最後の日から7日以内（11/25・11/28）だけ
    assert dt.hourly_pattern(ctx, "客数", "", "", 1)["quiet_hours"]["全体"]["日数"] == 2
    # 月で指定。データのない月や、時間別データが無い文脈はエラーで返す
    assert dt.hourly_pattern(ctx, "客数", "2026_11", "2026_11", 0)["quiet_hours"]["全体"]["日数"] == 3
    assert "error" in dt.run_tool(ctx, "hourly_pattern", dict(metric="客数", start="2025_01", end="2025_01", recent_weeks=0))
    assert "error" in dt.run_tool(_ctx(), "hourly_pattern", dict(metric="客数", start="", end="", recent_weeks=4))


def test_router_sends_idle_time_questions_to_data():
    from src.components.assistant.router import needs_data_route

    assert needs_data_route("今週の営業中の隙間時間を知りたい。仕込みや営業外の仕事の割り振りや準備したい。")
    assert needs_data_route("暇な時間帯はいつ？")


def test_hourly_pattern_draws_chart_with_quiet_band():
    ctx = DataContext(DF, hourly_loader=_hourly)
    dt.hourly_pattern(ctx, "客数", "", "", 4)
    fig = ctx.figures[0]
    assert len(ctx.figures) == 1 and [t.name for t in fig.data] == ["水曜", "土曜", "全体（平均）"]
    band = fig.layout.shapes[0]
    assert (band.x0, band.x1) == (3.5, 5.5)  # 全体の少ない時間帯 15〜16時（11時が 0 番目）
