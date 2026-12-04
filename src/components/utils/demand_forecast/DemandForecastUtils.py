"""
麺の需要予測ページ用のデータ処理。

予測は Mitsuka_ML_Model が、スプレッドシート「麺量予測AI」のシート「需要予測」に書き出している。
このアプリはモデルを動かさず、そのシートを読むだけにする。シートの仕様は次を参照:
https://github.com/MitsukaAnalysisTeam/Mitsuka_ML_Model/blob/main/docs/streamlit_demand_forecast.md
"""
import math

import pandas as pd
import streamlit as st

from src.components.utils.common.SpreadSheets import SpreadSheets

SPREADSHEET_ID = "15rZWG1yYTFZ0bob-4IZVsAZJHtC-Qebgy7sNGPQmd2U"
WORKSHEET_NAME = "需要予測"

NOODLES = ["細麺", "中太麺", "平打ち麺"]
# 杯数の列ではない列。これ以外の数値の列をカテゴリ別の杯数として扱う
NON_CUP_COLUMNS = ["target_date", "forecast_date", "actual_last_date", *NOODLES]

# 予測は、予測した日の翌営業日から何営業日先まで出ているか(Mitsuka_ML_Model の --horizon)
FORECAST_HORIZON_BD = 10
# 営業日の切り替わり。閉店後の0時台に開いても、前日の営業日として扱う。
# 予測は毎日4時に更新され、読み込みのキャッシュは1時間なので、5時には新しい予測に替わっている
BUSINESS_DAY_CUTOFF_HOUR = 5


def business_today(now=None) -> pd.Timestamp:
    """
    今の営業日の日付を返す。BUSINESS_DAY_CUTOFF_HOUR 時より前は前日とみなす。
    0時をまたいで画面を開いていても、表示する期間や発注の納品日がずれないようにするため。
    """
    if now is None:
        now = pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None)
    return (pd.Timestamp(now) - pd.Timedelta(hours=BUSINESS_DAY_CUTOFF_HOUR)).normalize()


def to_frame(values: list[list[str]]) -> pd.DataFrame:
    """
    シートの全セル(get_all_values の戻り値。1行目がヘッダ)を DataFrame にする。
    target_date と forecast_date を日付に、麺種と杯数の列を数値に直し、予想杯数の合計を列 "杯数" に入れる。
    """
    if len(values) < 2:
        return pd.DataFrame(columns=["target_date", "forecast_date", *NOODLES, "杯数"])
    df = pd.DataFrame(values[1:], columns=values[0])
    df["target_date"] = pd.to_datetime(df["target_date"], errors="coerce")
    df["forecast_date"] = pd.to_datetime(df["forecast_date"], errors="coerce")
    df = df.dropna(subset=["target_date"])
    cup_cols = [c for c in df.columns if c not in NON_CUP_COLUMNS]
    num_cols = NOODLES + cup_cols
    df[num_cols] = df[num_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    df["杯数"] = df[cup_cols].sum(axis=1)
    return df[["target_date", "forecast_date", *NOODLES, "杯数"]].sort_values("target_date").reset_index(drop=True)


@st.cache_data(ttl=3600, show_spinner="予測を読み込んでいます...")
def load_forecast() -> pd.DataFrame:
    """シート「需要予測」を読む。1時間キャッシュするので、シートの更新は1時間以内に反映される。"""
    ss = SpreadSheets()
    spreadsheet = ss.get_spreadsheet_by_id(SPREADSHEET_ID)
    if spreadsheet is None:
        return to_frame([])
    worksheet = ss.get_worksheet_by_name(spreadsheet, WORKSHEET_NAME)
    if worksheet is None:
        return to_frame([])
    return to_frame(worksheet.get_all_values())


def upcoming(df: pd.DataFrame, today) -> pd.DataFrame:
    """today より後の対象日の行だけを返す(今日以前の予測は使わない)。"""
    return df[df["target_date"] > pd.Timestamp(today).normalize()].reset_index(drop=True)


ORDER_LOTS = [180, 360]  # 製麺所への注文は3種合計で180玉単位
ORDER_STEP = 10          # 麺種ごとの内訳は10玉単位にそろえる(過去の請求書もすべて10玉単位)


def recommend_order(df: pd.DataFrame, stock: dict, delivery_date, lot: int) -> dict:
    """
    lot 玉(3種合計)を注文するとき、麺種ごとに何玉ずつ頼むかを返す。

    - df は今日より後の予測(upcoming の戻り値)。stock は今日の営業が終わったあとの在庫
    - 納品日の前日までは在庫から使い、納品日の朝に届くとみなす
    - 内訳は、3種がなるべく同じ時点で切れるように割り振る。納品日から先の需要を積み上げていき、
      3種の不足の合計がちょうど lot になる時点(1日の途中も含む)の不足量を内訳にする
    - 予測の範囲の最後まで持ってもまだ余る分は、予測期間の需要の比率で割り振る
    - 最後に10玉単位にそろえる(合計は lot のまま)
    """
    delivery_date = pd.Timestamp(delivery_date).normalize()
    before = df[df["target_date"] < delivery_date]
    after = df[df["target_date"] >= delivery_date]
    # 納品日の時点の在庫。納品前に切れる分は取り戻せないので0で止める
    left = {n: max(0.0, stock.get(n, 0) - before[n].sum()) for n in NOODLES}
    demand = {n: after[n].tolist() for n in NOODLES}
    days = len(after)

    def need_at(t: float) -> dict:
        """納品日から t 日分(小数も可)を賄うのに、在庫に加えて要る玉数。"""
        whole, frac = int(t), t - int(t)
        out = {}
        for n in NOODLES:
            used = sum(demand[n][:whole]) + (demand[n][whole] * frac if whole < days else 0.0)
            out[n] = max(0.0, used - left[n])
        return out

    if days == 0 or sum(need_at(days).values()) <= lot:
        alloc = need_at(days)
        spare = lot - sum(alloc.values())
        weights = {n: sum(demand[n]) for n in NOODLES}
        if sum(weights.values()) == 0:
            weights = {n: 1.0 for n in NOODLES}
        alloc = {n: alloc[n] + spare * weights[n] / sum(weights.values()) for n in NOODLES}
    else:
        lo, hi = 0.0, float(days)
        for _ in range(50):
            mid = (lo + hi) / 2
            if sum(need_at(mid).values()) <= lot:
                lo = mid
            else:
                hi = mid
        alloc = need_at(lo)
        spare = lot - sum(alloc.values())
        # 二分探索の誤差の分は、その時点の需要の比率で足す
        i = min(int(lo), days - 1)
        weights = {n: demand[n][i] for n in NOODLES}
        total_w = sum(weights.values()) or 1.0
        alloc = {n: alloc[n] + spare * weights[n] / total_w for n in NOODLES}
    return round_to_step(alloc, lot, ORDER_STEP)


def round_to_step(alloc: dict, total: int, step: int) -> dict:
    """alloc を step 単位に丸める。合計が total になるよう、端数の大きい順に step を足す。"""
    units = {n: alloc[n] / step for n in alloc}
    out = {n: int(units[n]) for n in alloc}
    rest = total // step - sum(out.values())
    for n in sorted(alloc, key=lambda n: units[n] - int(units[n]), reverse=True)[:rest]:
        out[n] += 1
    return {n: out[n] * step for n in alloc}


def period_total(df: pd.DataFrame, start_index: int, days: int) -> dict:
    """
    start_index 行目から days 行分(= days 営業日分。シートに定休日の行は無い)の合計を返す。
    玉数と杯数は合計してから切り上げる(日ごとに丸めてから足すとずれるため)。
    麺は種類ごとに1玉単位で頼むので、切り上げは麺種ごとに行い、"合計" は切り上げた3種の和にする。
    例: 細麺 12.4、中太麺 14.6 → 13 + 15 = 28(27 ではない)。カードの数字を足すと合計に一致する。
    """
    rows = df.iloc[start_index:start_index + days]
    total = {n: math.ceil(round(rows[n].sum(), 6)) for n in NOODLES}
    total["合計"] = sum(total[n] for n in NOODLES)
    total["杯数"] = math.ceil(round(rows["杯数"].sum(), 6))
    return total
