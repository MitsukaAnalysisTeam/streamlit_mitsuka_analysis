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


def to_frame(values: list[list[str]]) -> pd.DataFrame:
    """
    シートの全セル(get_all_values の戻り値。1行目がヘッダ)を DataFrame にする。
    target_date を日付に、麺種と杯数の列を数値に直し、予想杯数の合計を列 "杯数" に入れる。
    """
    if len(values) < 2:
        return pd.DataFrame(columns=["target_date", *NOODLES, "杯数"])
    df = pd.DataFrame(values[1:], columns=values[0])
    df["target_date"] = pd.to_datetime(df["target_date"], errors="coerce")
    df = df.dropna(subset=["target_date"])
    cup_cols = [c for c in df.columns if c not in NON_CUP_COLUMNS]
    num_cols = NOODLES + cup_cols
    df[num_cols] = df[num_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    df["杯数"] = df[cup_cols].sum(axis=1)
    return df[["target_date", *NOODLES, "杯数"]].sort_values("target_date").reset_index(drop=True)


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


def period_total(df: pd.DataFrame, start_index: int, days: int) -> dict:
    """
    start_index 行目から days 行分(= days 営業日分。シートに定休日の行は無い)の合計を返す。
    玉数と杯数は合計してから切り上げる(日ごとに丸めてから足すとずれるため)。
    """
    rows = df.iloc[start_index:start_index + days]
    total = {n: math.ceil(round(rows[n].sum(), 6)) for n in NOODLES}
    total["合計"] = sum(total[n] for n in NOODLES)
    total["杯数"] = math.ceil(round(rows["杯数"].sum(), 6))
    return total
