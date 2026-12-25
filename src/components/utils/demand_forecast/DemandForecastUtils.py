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
HISTORY_WORKSHEET_NAME = "予測履歴"   # 予測を出すたびの全行(予測日 × 対象日)
ACTUALS_WORKSHEET_NAME = "販売実績"   # 商品別の販売数から出した、実際に使った玉数
CHECKS_WORKSHEET_NAME = "入力チェック"  # 未登録メニュー・販売数の遅れ等の検知結果
CHECKS_COLUMNS = ["run_date", "種類", "内容"]

NOODLES = ["細麺", "中太麺", "平打ち麺"]
TOTAL = "3種の合計"

# 予測は、予測した日の翌営業日から何営業日先まで出ているか(Mitsuka_ML_Model の --horizon)
FORECAST_HORIZON_BD = 10
# 営業日の切り替わり。閉店後の0時台に開いても、前日の営業日として扱う。
# 時刻の設計(JST):
#   04:00     Mitsuka_ML_Model が予測を更新し、シート「需要予測」を書き換える
#   〜05:00   load_forecast のキャッシュ(ttl=1時間)が切れ、新しい予測が読み込まれる
#   05:00     営業日が切り替わる(この値)。この時点で必ず新しい予測が表示されている
# 予測の更新時刻を変えるときは、この値を「更新時刻 + 1時間」以降に合わせる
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
    target_date と forecast_date を日付に、麺種の列を数値に直す。カテゴリ別の杯数の列は使わない。
    """
    if len(values) < 2:
        return pd.DataFrame(columns=["target_date", "forecast_date", *NOODLES])
    df = pd.DataFrame(values[1:], columns=values[0])
    df["target_date"] = pd.to_datetime(df["target_date"], errors="coerce")
    df["forecast_date"] = pd.to_datetime(df["forecast_date"], errors="coerce")
    df = df.dropna(subset=["target_date"])
    df[NOODLES] = df[NOODLES].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    return df[["target_date", "forecast_date", *NOODLES]].sort_values("target_date").reset_index(drop=True)


def _read_values(worksheet_name: str) -> list[list[str]]:
    """スプレッドシート「麺量予測AI」のシートの全セルを読む。読めなければ空のリスト。"""
    ss = SpreadSheets()
    spreadsheet = ss.get_spreadsheet_by_id(SPREADSHEET_ID)
    if spreadsheet is None:
        return []
    worksheet = ss.get_worksheet_by_name(spreadsheet, worksheet_name)
    if worksheet is None:
        return []
    return worksheet.get_all_values()


@st.cache_data(ttl=3600, show_spinner="予測を読み込んでいます...")
def load_forecast() -> pd.DataFrame:
    """シート「需要予測」を読む。1時間キャッシュするので、シートの更新は1時間以内に反映される。"""
    return to_frame(_read_values(WORKSHEET_NAME))


@st.cache_data(ttl=3600, show_spinner="過去の予測を読み込んでいます...")
def load_history() -> pd.DataFrame:
    """シート「予測履歴」を読む。列は load_forecast と同じ(1行 = 予測日 × 対象日)。"""
    return to_frame(_read_values(HISTORY_WORKSHEET_NAME))


@st.cache_data(ttl=3600, show_spinner="販売実績を読み込んでいます...")
def load_actuals() -> pd.DataFrame:
    """シート「販売実績」を読む。Mitsuka_ML_Model が商品別の販売数から玉数に直して書き出している。"""
    return actuals_frame(_read_values(ACTUALS_WORKSHEET_NAME))


def checks_frame(values: list[list[str]]) -> pd.DataFrame:
    """シート「入力チェック」の全セルを DataFrame にする。「問題なし」だけの行は除く。"""
    if len(values) < 2 or "種類" not in values[0]:
        return pd.DataFrame(columns=CHECKS_COLUMNS)
    df = pd.DataFrame(values[1:], columns=values[0])
    for c in df.columns:
        df[c] = df[c].astype(str).str.strip()
    df = df[(df["種類"] != "") & (df["種類"] != "問題なし")]
    cols = [c for c in CHECKS_COLUMNS if c in df.columns]
    return df[cols].reset_index(drop=True)


@st.cache_data(ttl=3600, show_spinner=False)
def load_checks() -> pd.DataFrame:
    """シート「入力チェック」を読む。問題が無ければ空の DataFrame を返す。"""
    return checks_frame(_read_values(CHECKS_WORKSHEET_NAME))


def stale_forecast_days(df: pd.DataFrame, today) -> int:
    """最新の forecast_date が営業日 today より何日古いかを返す(当日以降・不明なら 0)。"""
    if df.empty or "forecast_date" not in df.columns or df["forecast_date"].isna().all():
        return 0
    days = (pd.Timestamp(today).normalize() - df["forecast_date"].max().normalize()).days
    return max(0, int(days))


def actuals_frame(values: list[list[str]]) -> pd.DataFrame:
    """シート「販売実績」の全セルを DataFrame にする。3種とも0の日(臨時休業)は外す。"""
    if len(values) < 2:
        return pd.DataFrame(columns=["target_date", *NOODLES])
    df = pd.DataFrame(values[1:], columns=values[0])
    df["target_date"] = pd.to_datetime(df["target_date"], errors="coerce")
    df = df.dropna(subset=["target_date"])
    df[NOODLES] = df[NOODLES].apply(pd.to_numeric, errors="coerce").fillna(0.0)
    df = df[df[NOODLES].sum(axis=1) > 0]
    return df[["target_date", *NOODLES]].sort_values("target_date").reset_index(drop=True)


def with_lead(history: pd.DataFrame) -> pd.DataFrame:
    """
    予測履歴に lead(何営業日先の予測か)の列を足す。予測日ごとに対象日を早い順に 1, 2, ... と数える。
    シートには営業日の行しか無いので、これがそのまま営業日の数になる。
    """
    out = history.copy()
    out["lead"] = out.groupby("forecast_date")["target_date"].rank(method="first").astype(int)
    return out


def backtest(history: pd.DataFrame, actuals: pd.DataFrame, lead: int) -> pd.DataFrame:
    """
    対象日の lead 営業日前に出した予測と、その日の実績を並べる。実績がある日だけを残す。
    列は target_date、forecast_date、"<麺種>_予測"、"<麺種>_実績"(麺種には TOTAL も入る)。
    """
    pred = with_lead(history)
    pred = pred[pred["lead"] == lead][["target_date", "forecast_date", *NOODLES]]
    df = pred.merge(actuals[["target_date", *NOODLES]], on="target_date", suffixes=("_予測", "_実績"))
    for kind in ("予測", "実績"):
        df[f"{TOTAL}_{kind}"] = df[[f"{n}_{kind}" for n in NOODLES]].sum(axis=1)
    return df.sort_values("target_date").reset_index(drop=True)


def accuracy(bt: pd.DataFrame) -> dict:
    """
    麺種ごと(と3種の合計)に、予測のずれを返す。
    - wape: 日ごとのずれ(絶対値)の合計 ÷ 実績の合計。「1日あたり、実績の何%ぶんずれたか」
    - bias: 予測の合計 ÷ 実績の合計 − 1。プラスなら予測が多め、マイナスなら少なめ
    """
    out = {}
    for n in [*NOODLES, TOTAL]:
        pred, act = bt[f"{n}_予測"], bt[f"{n}_実績"]
        total = act.sum()
        out[n] = {
            "wape": (pred - act).abs().sum() / total if total else float("nan"),
            "bias": pred.sum() / total - 1 if total else float("nan"),
        }
    return out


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
    玉数は合計してから切り上げる(日ごとに丸めてから足すとずれるため)。
    麺は種類ごとに1玉単位で頼むので、切り上げは麺種ごとに行い、"合計" は切り上げた3種の和にする。
    例: 細麺 12.4、中太麺 14.6 → 13 + 15 = 28(27 ではない)。カードの数字を足すと合計に一致する。
    """
    rows = df.iloc[start_index:start_index + days]
    total = {n: math.ceil(round(rows[n].sum(), 6)) for n in NOODLES}
    total["合計"] = sum(total[n] for n in NOODLES)
    return total
