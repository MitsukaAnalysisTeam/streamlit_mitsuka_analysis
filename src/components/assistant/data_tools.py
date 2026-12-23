"""LLM が「データを取得して、必要ならグラフも描きながら答える」ために呼べるツール。

- 集計（合計・差・増減率・ランキング）はすべてここで行い、LLM は結果を読んで文章にするだけ
- 取得した表は DataContext に dataset_id つきで保存する。グラフは LLM が dataset_id・種類・列を選び、
  描画（chart_builder）はコードが行う。LLM は値を入力しない
- データ本体（日報や注文の行）は送らず、月・期間・カテゴリごとの集計値だけを LLM に返す
`df_dic` は DailyReportAnalysisUtils.df_dic（{年: {月: DataFrame}}）と同じ形。
メニュー系は `menu_loader(source, slot, mode)` が {カテゴリ: 日付つきの DataFrame} を返す。
時間別は `hourly_loader(metric)` が、1行1営業日の時間帯ごとの客数・売上を返す。
"""
from __future__ import annotations

import re
from datetime import date
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from src.components.assistant import baseline as bl
from src.components.assistant.chart_builder import CHART_TYPES, build_figure, build_hourly_figure
from src.components.assistant.highlight import apply_highlight

Month = Tuple[int, int]
MenuLoader = Callable[[str, str, str], Dict[str, pd.DataFrame]]
# 指標（客数 / 売上）を受け取り、1行1営業日・列が 11時〜23時 と 曜日 の表（index は日付）を返す
HourlyLoader = Callable[[str], pd.DataFrame]

_COLS = {"売上": "1日総売上", "客数": "1日総客数", "昼売上": "売上(昼)", "夜売上": "売上(夜)"}
_WEEKDAYS = ["月", "火", "水", "木", "金", "土", "日"]
MAX_ROWS_TO_LLM = 60
SOURCES = {"ramen": "ラーメン（slot で昼・夜・深夜・全体を選ぶ）", "lunch": "ランチメニュー", "alcohol": "アルコール"}


@dataclass
class DataContext:
    df_dic: Dict[str, Dict[str, pd.DataFrame]]
    menu_loader: Optional[MenuLoader] = None
    hourly_loader: Optional[HourlyLoader] = None
    order_loader: Optional[Callable[[], "bl.OrderData"]] = None  # 注文の大分類（基準値で使う）
    datasets: Dict[str, pd.DataFrame] = field(default_factory=dict)
    figures: List[Any] = field(default_factory=list)
    tables: List[Tuple[str, pd.DataFrame]] = field(default_factory=list)  # 画面にそのまま見せる表（題名, 表）
    today: Optional[date] = None  # 基準値で「まだ終わっていない月」を決める日。None なら今日（テストやベンチマークで固定する）

    def add(self, df: pd.DataFrame, lines: List[str], **extra: Any) -> Dict[str, Any]:
        """表を保存し、LLM に返す結果（dataset_id・列・行・説明）を作る。"""
        ds_id = f"d{len(self.datasets) + 1}"
        self.datasets[ds_id] = df
        shown = df.head(MAX_ROWS_TO_LLM).astype(object).where(df.head(MAX_ROWS_TO_LLM).notna(), None)
        return {"dataset_id": ds_id, "columns": list(df.columns), "rows": shown.to_dict("records"),
                "truncated": len(df) > MAX_ROWS_TO_LLM, "lines": lines, **extra}


# ---------------------------------------------------------------- 期間


def parse_month(text: str) -> Month:
    """「2025_12」「2025-12」「2025/12」「2025年12月」を (年, 月) にする。"""
    m = re.fullmatch(r"\s*(\d{4})\s*[_\-/年]\s*(\d{1,2})\s*月?\s*", str(text))
    if not m or not 1 <= int(m[2]) <= 12:
        raise ValueError(f"月の形式が読み取れません: {text!r}（例: 2025_12）")
    return int(m[1]), int(m[2])


def _months(start: Month, end: Month) -> List[Month]:
    if start > end:
        start, end = end, start
    out, (y, m) = [], start
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if len(out) > 72:
        raise ValueError("期間が長すぎます（最大72か月）")
    return out


def _label(ym: Month) -> str:
    return f"{ym[0]}年{ym[1]}月"


UNITS = ("月", "年", "期間")


def _buckets(months: List[Month], unit: str) -> Dict[str, List[Month]]:
    """月の並びを、まとめる単位（月・年・期間全体）ごとに分ける。キーは表の1列目に入る名前（例: 2025年12月 / 2025年）。"""
    if unit not in UNITS:
        raise ValueError(f"unit は {list(UNITS)} のどれか: {unit!r}")
    out: Dict[str, List[Month]] = {}
    for ym in months:
        k = _label(ym) if unit == "月" else f"{ym[0]}年" if unit == "年" else f"{_label(months[0])}〜{_label(months[-1])}"
        out.setdefault(k, []).append(ym)
    return out


# ---------------------------------------------------------------- 日報の集計


def _month_df(df_dic, ym: Month) -> Optional[pd.DataFrame]:
    df = (df_dic.get(str(ym[0])) or {}).get(str(ym[1]))
    if df is None or df.empty:
        return None
    sales = pd.to_numeric(df["1日総売上"], errors="coerce")
    open_days = df[sales.fillna(0) > 0]  # 営業した日だけ
    return None if open_days.empty else open_days  # 全休の月は「データなし」と同じに扱う


def month_stats(df: pd.DataFrame) -> Dict[str, Any]:
    num = lambda col: pd.to_numeric(df[col], errors="coerce")  # noqa: E731
    sales, guests, days = float(num(_COLS["売上"]).sum()), float(num(_COLS["客数"]).sum()), len(df)
    slot_guests = {f"{s}の客数合計": round(float(num(f"客数({s})").sum())) for s in ("昼", "夜") if f"客数({s})" in df}
    return {
        "営業日数": days,
        "売上合計": round(sales),
        "昼の売上合計": round(float(num(_COLS["昼売上"]).sum())),
        "夜の売上合計": round(float(num(_COLS["夜売上"]).sum())),
        "客数合計": round(guests),
        "客単価": round(sales / guests, 1) if guests else None,
        "1日平均売上": round(sales / days) if days else None,
        "1日平均客数": round(guests / days, 1) if days else None,
        **slot_guests,
    }


def _yen(v: Any) -> str:
    return "データなし" if v is None else f"{v:,.0f}円"


def monthly_summary(ctx: DataContext, start: str, end: str, unit: str = "月") -> Dict[str, Any]:
    """期間の売上・客数・客単価を、月ごと・年ごと・期間全体のどれかでまとめる。
    年・期間でまとめるときは、日ごとの行を合わせてから集計する（客単価は 合計売上 ÷ 合計客数）。"""
    rows, missing = [], []
    for name, yms in _buckets(_months(parse_month(start), parse_month(end)), unit).items():
        frames = []
        for ym in yms:
            df = _month_df(ctx.df_dic, ym)
            (missing.append(_label(ym)) if df is None else frames.append(df))
        if frames:
            rows.append({unit: name, **month_stats(pd.concat(frames))})
    lines = [f"{r[unit]}: 売上 {_yen(r['売上合計'])}、客数 {r['客数合計']}人、客単価 {_yen(r['客単価'])}、営業{r['営業日数']}日" for r in rows]
    if missing:
        lines.append("データがない月: " + "、".join(missing))
    return ctx.add(pd.DataFrame(rows), lines, missing_months=missing)


def _period(df_dic, start: str, end: str, label: str) -> Dict[str, Any]:
    used, missing, frames = [], [], []
    for ym in _months(parse_month(start), parse_month(end)):
        df = _month_df(df_dic, ym)
        if df is None:
            missing.append(_label(ym))
        else:
            used.append(_label(ym))
            frames.append(df)
    return {"label": label, "months_used": used, "months_missing": missing,
            "stats": month_stats(pd.concat(frames)) if frames else None}


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return round((b / a - 1) * 100, 1) if a and b is not None else None


def compare_periods(ctx: DataContext, a_start: str, a_end: str, b_start: str, b_end: str,
                    a_label: str = "期間A", b_label: str = "期間B") -> Dict[str, Any]:
    """2つの期間の売上・客数・客単価を集計して比べる。差は「期間B − 期間A」。"""
    a, b = _period(ctx.df_dic, a_start, a_end, a_label), _period(ctx.df_dic, b_start, b_end, b_label)
    lines: List[str] = []
    for p in (a, b):
        total = len(p["months_used"]) + len(p["months_missing"])
        if p["stats"] is None:
            lines.append(f"{p['label']}: 対象の {total} か月にデータがありません")
            continue
        s = p["stats"]
        lines.append(f"{p['label']}（{p['months_used'][0]}〜{p['months_used'][-1]}、{len(p['months_used'])}か月、営業{s['営業日数']}日）: "
                     f"売上 {_yen(s['売上合計'])}、客数 {s['客数合計']}人、客単価 {_yen(s['客単価'])}、1日平均売上 {_yen(s['1日平均売上'])}")
        if p["months_missing"]:
            lines.append(f"{p['label']} のデータがない月: " + "、".join(p["months_missing"]) + "（合計は、ある月だけの値）")
    diff: Optional[Dict[str, Any]] = None
    if a["stats"] and b["stats"]:
        sa, sb = a["stats"], b["stats"]
        diff = {
            "売上合計の差": sb["売上合計"] - sa["売上合計"],
            "売上合計の増減率(%)": _pct(sa["売上合計"], sb["売上合計"]),
            "客数合計の差": sb["客数合計"] - sa["客数合計"],
            "客単価の差": None if sa["客単価"] is None or sb["客単価"] is None else round(sb["客単価"] - sa["客単価"], 1),
            "1日平均売上の差": None if sa["1日平均売上"] is None or sb["1日平均売上"] is None else sb["1日平均売上"] - sa["1日平均売上"],
            "1日平均売上の増減率(%)": _pct(sa["1日平均売上"], sb["1日平均売上"]),
        }
        lines.append(f"差（{b_label} − {a_label}）: 売上 {diff['売上合計の差']:+,}円（{diff['売上合計の増減率(%)']}%）、"
                     f"客数 {diff['客数合計の差']:+,}人、1日平均売上 {diff['1日平均売上の差']:+,}円")
    table = pd.DataFrame([{"期間": p["label"], **p["stats"]} for p in (a, b) if p["stats"]])
    return ctx.add(table, lines, a=a, b=b, diff=diff)


def weekday_summary(ctx: DataContext, start: str, end: str) -> Dict[str, Any]:
    """期間の曜日ごとの1日平均売上・客数・営業日数。"""
    frames, missing = [], []
    for ym in _months(parse_month(start), parse_month(end)):
        df = _month_df(ctx.df_dic, ym)
        (missing if df is None else frames).append(_label(ym) if df is None else df)
    rows = []
    if frames:
        all_days = pd.concat(frames)
        for wd in _WEEKDAYS:
            d = all_days[all_days["曜日"] == wd]
            if len(d):
                s = month_stats(d)
                rows.append({"曜日": wd, "営業日数": s["営業日数"], "1日平均売上": s["1日平均売上"], "1日平均客数": s["1日平均客数"], "客単価": s["客単価"]})
    lines = [f"{r['曜日']}曜: 1日平均売上 {_yen(r['1日平均売上'])}、1日平均客数 {r['1日平均客数']}人（{r['営業日数']}日）" for r in rows]
    if missing:
        lines.append("データがない月: " + "、".join(missing))
    return ctx.add(pd.DataFrame(rows), lines, missing_months=missing)


# ---------------------------------------------------------------- 時間別（曜日 × 時間帯）

HOURS = [f"{h}時" for h in range(11, 24)]
_LUNCH_HOURS = HOURS[:5]    # 11〜15時台: 昼のピークを探す範囲
_DINNER_HOURS = HOURS[6:]   # 17〜23時台: 夜のピークを探す範囲
QUIET_RATIO = 0.3           # 昼と夜のピークの、低いほうの3割以下を「客が少ない」とする
_HOURLY_WEEKDAYS = ["水", "木", "金", "土", "日"]  # 営業している曜日の並び（ほかの曜日はデータがあれば後ろに足す）


def _hourly_days(ctx: DataContext, metric: str, start: str, end: str, recent_weeks: int) -> Tuple[pd.DataFrame, str]:
    if ctx.hourly_loader is None:
        raise ValueError("時間別のデータは使えません")
    if metric not in ("客数", "売上"):
        raise ValueError(f"metric は 客数 か 売上: {metric!r}")
    df = ctx.hourly_loader(metric)
    if df is None or df.empty:
        raise ValueError("時間別のデータがありません")
    df = df.copy()
    df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    if recent_weeks and recent_weeks > 0:
        if recent_weeks > 26:
            raise ValueError("recent_weeks は 1〜26")
        last = df.index.max()
        df = df[df.index > last - pd.Timedelta(days=7 * recent_weeks)]
    else:
        s, e = parse_month(start), parse_month(end)
        if s > e:
            s, e = e, s
        ym = df.index.year * 100 + df.index.month
        df = df[(ym >= s[0] * 100 + s[1]) & (ym <= e[0] * 100 + e[1])]
        if df.empty:
            raise ValueError(f"{_label(s)}〜{_label(e)} の時間別データがありません（recent_weeks で直近の週を指定することもできます）")
    first, last = df.index.min(), df.index.max()
    span = f"{first.year}年{first.month}月{first.day}日〜{last.year}年{last.month}月{last.day}日の営業日（{len(df)}日）"
    return df, span


def _quiet_hours(means: pd.Series) -> Optional[Dict[str, Any]]:
    """昼のピークと夜のピークの間で、客が少ない時間帯（最も少ない時間を含む、ひと続きの時間帯）を返す。"""
    lunch_peak, dinner_peak = means[_LUNCH_HOURS].idxmax(), means[_DINNER_HOURS].idxmax()
    i, j = HOURS.index(lunch_peak), HOURS.index(dinner_peak)
    between = HOURS[i + 1:j]
    if not between:
        return None
    low_hour = means[between].idxmin()
    limit = max(QUIET_RATIO * min(means[lunch_peak], means[dinner_peak]), means[low_hour])
    k = between.index(low_hour)
    lo = hi = k
    while lo > 0 and means[between[lo - 1]] <= limit:
        lo -= 1
    while hi < len(between) - 1 and means[between[hi + 1]] <= limit:
        hi += 1
    quiet = between[lo:hi + 1]
    return {"昼のピーク": lunch_peak, "昼のピークの平均": float(means[lunch_peak]),
            "夜のピーク": dinner_peak, "夜のピークの平均": float(means[dinner_peak]),
            "少ない時間帯": quiet, "少ない時間帯の平均": [float(means[h]) for h in quiet]}


def hourly_pattern(ctx: DataContext, metric: str, start: str, end: str, recent_weeks: int) -> Dict[str, Any]:
    """時間帯（11〜23時台）ごとの1日平均の客数・売上を、曜日別と全体で取得し、昼と夜の間の客が少ない時間帯を曜日ごとに求める。"""
    df, span = _hourly_days(ctx, metric, start, end, recent_weeks)
    unit = "人" if metric == "客数" else "円"
    vals = df[HOURS].apply(pd.to_numeric, errors="coerce").fillna(0)
    wd = df["曜日"] if "曜日" in df.columns else pd.Series(df.index.day_of_week.map(dict(enumerate(_WEEKDAYS))), index=df.index)
    order = [w for w in _HOURLY_WEEKDAYS if (wd == w).any()] + [w for w in _WEEKDAYS if w not in _HOURLY_WEEKDAYS and (wd == w).any()]
    groups = [(f"{w}曜", vals[wd == w]) for w in order] + [("全体", vals)]
    table = pd.DataFrame({"時間": HOURS})
    lines = [f"対象: {span}。値は時間帯ごとの1日平均の{metric}"]
    quiet: Dict[str, Any] = {}
    for name, g in groups:
        means = g.mean().round(1 if metric == "客数" else 0)
        table[name] = means.values
        q = _quiet_hours(means)
        if q is None:
            continue
        quiet[name] = {**q, "日数": len(g)}
        hrs = q["少ない時間帯"]
        rng = hrs[0] + "台" if len(hrs) == 1 else f"{hrs[0]}台〜{hrs[-1]}台"
        detail = "、".join(f"{h} {v:g}{unit}" for h, v in zip(hrs, q["少ない時間帯の平均"]))
        lines.append(f"{name}（{len(g)}日）: 昼のピーク {q['昼のピーク']}台（{q['昼のピークの平均']:g}{unit}）、"
                     f"夜のピーク {q['夜のピーク']}台（{q['夜のピークの平均']:g}{unit}）、"
                     f"その間で{metric}が少ない時間帯 {rng}（{detail}）")
    # グラフは LLM に任せず、ここで必ず描く（全体の「少ない時間帯」に帯をかける）
    overall = quiet.get("全体", {}).get("少ない時間帯", [])
    rng = "" if not overall else overall[0] + "台" if len(overall) == 1 else f"{overall[0]}台〜{overall[-1]}台"
    ctx.figures.append(build_hourly_figure(
        table, f"{metric}（{unit}）", f"時間帯ごとの1日平均の{metric}（{span}）", overall,
        f"空きやすい時間（全体）{rng}" if rng else ""))
    return ctx.add(table, lines, quiet_hours=quiet, span=span, figure_drawn=True)


# ---------------------------------------------------------------- 基準値（シフト・仕入れ用）

BASELINE_UNITS = ("月", "曜日", "時間")


def demand_baseline(ctx: DataContext, unit: str) -> Dict[str, Any]:
    """直近3カ月と過去12カ月の実績の平均（基準値）で、来客数と注文（麺・一品・アルコール・ソフトドリンク・その他）を出す。"""
    if unit not in BASELINE_UNITS:
        raise ValueError(f"unit は {list(BASELINE_UNITS)} のどれか: {unit!r}")
    guests = bl.guests_by_day(ctx.df_dic)
    if guests.empty:
        raise ValueError("日報のデータがありません")
    last = bl.last_month(guests, ctx.today)
    head = f"基準値（予測モデルではなく、実績の平均）。データは{last[0]}年{last[1]}月まで"
    if unit == "時間":
        if ctx.hourly_loader is None or ctx.order_loader is None:
            raise ValueError("時間別・会計のデータは使えません")
        gt, glines = bl.hourly_guest_table(ctx.hourly_loader("客数"), last)
        ot, olines = bl.hourly_order_table(ctx.order_loader(), last)
        r1 = ctx.add(gt, [head, "時間帯ごとの1日平均の客数:"] + glines)
        r2 = ctx.add(ot, ["時間帯ごとの1日平均の注文数と構成比:"] + olines)
        ctx.tables += [("時間帯ごとの1日平均の客数（基準値）", gt), ("時間帯ごとの注文数と構成比（基準値）", ot)]
        return {"guests": r1, "orders": r2, "lines": r1["lines"] + r2["lines"]}
    if ctx.order_loader is None:
        raise ValueError("注文のデータは使えません")
    make = bl.monthly_table if unit == "月" else bl.weekday_table
    table, lines = make(guests, ctx.order_loader(), last)
    title = "1か月あたりの客数・注文（基準値）" if unit == "月" else "曜日ごとの1日平均の客数・注文（基準値）"
    ctx.tables.append((title, table))
    note = "その他 = ご飯物・セット・トッピング・デザート・物販など（セットのラーメンは麺に別で数えている）"
    return ctx.add(table, [head] + lines + [note])


# ---------------------------------------------------------------- メニュー・アルコールの集計


def _load_menu(ctx: DataContext, source: str, slot: str, mode: str) -> Dict[str, pd.DataFrame]:
    if ctx.menu_loader is None:
        raise ValueError("メニューのデータは使えません")
    if source not in SOURCES:
        raise ValueError(f"source は {list(SOURCES)} のどれか: {source!r}")
    if mode not in ("販売数", "売上"):
        raise ValueError(f"mode は 販売数 か 売上: {mode!r}")
    if source == "ramen" and slot == "全体":
        merged: Dict[str, pd.DataFrame] = {}
        for sl in ("昼", "夜", "深夜"):
            for name, df in ctx.menu_loader(source, sl, mode).items():
                merged[name] = df if name not in merged else pd.concat([merged[name], df])  # 合計や月別にするだけなので、行を重ねてよい
        return merged
    if source == "ramen" and slot not in ("昼", "夜", "深夜"):
        raise ValueError(f"slot は 昼・夜・深夜・全体 のどれか: {slot!r}")
    return ctx.menu_loader(source, slot, mode)


def _between(df: pd.DataFrame, start: Month, end: Month) -> pd.DataFrame:
    lo = pd.Timestamp(year=start[0], month=start[1], day=1)
    hi = pd.Timestamp(year=end[0], month=end[1], day=1) + pd.offsets.MonthEnd(0)
    return df[(df.index >= lo) & (df.index <= hi)]


def _total(df: pd.DataFrame) -> float:
    return float(df.apply(pd.to_numeric, errors="coerce").fillna(0).to_numpy().sum())


def _monthly_sum(df: pd.DataFrame, s: Month, e: Month) -> pd.Series:
    df = _between(df, s, e).apply(pd.to_numeric, errors="coerce").fillna(0)
    return df.sum(axis=1).groupby(df.index.to_period("M")).sum() if len(df) else pd.Series(dtype=float)


ALL = "すべて"  # keyword にこれを渡すと、そのデータの全カテゴリの合計（例: ラーメン全体の杯数）


def _match(groups: Dict[str, pd.DataFrame], keyword: str) -> List[str]:
    """keyword（「、」区切りで複数可。「すべて」なら全カテゴリ）に合うカテゴリ名。完全一致を優先し、なければ名前の一部で探す。"""
    if keyword.strip() == ALL:
        return list(groups)
    words = [w.strip() for w in re.split(r"[、,，]", keyword) if w.strip()]
    names: List[str] = []
    for w in words:
        hit = [w] if w in groups else [n for n in groups if w in n or n in w]
        names += [n for n in hit if n not in names]
    if not names:
        raise ValueError(f"{keyword!r} に合うカテゴリがありません。使えるカテゴリ: {list(groups)[:60]}")
    if len(names) > 12:
        raise ValueError(f"{keyword!r} に合うカテゴリが多すぎます（{len(names)}件: {names[:20]}）。名前を絞ってください")
    return names


def menu_totals(ctx: DataContext, source: str, slot: str, mode: str, start: str, end: str, top_n: int) -> Dict[str, Any]:
    """期間のカテゴリ別の合計と割合（多い順）。"""
    s, e = parse_month(start), parse_month(end)
    if s > e:
        s, e = e, s
    groups = _load_menu(ctx, source, slot, mode)
    totals = {name: _total(_between(df, s, e)) for name, df in groups.items()}
    grand = sum(totals.values())
    ranked = sorted(((n, v) for n, v in totals.items() if v > 0), key=lambda kv: kv[1], reverse=True)
    top_n = max(1, min(int(top_n), 20))
    unit = "個・杯" if mode == "販売数" else "円"
    rows = [{"カテゴリ": n, f"合計（{mode}）": round(v), "割合(%)": round(v / grand * 100, 1) if grand else None} for n, v in ranked[:top_n]]
    lines = [f"{r['カテゴリ']}: {r[f'合計（{mode}）']:,}{unit}（{r['割合(%)']}%）" for r in rows]
    lines.append(f"全カテゴリの合計: {round(grand):,}{unit}（{_label(s)}〜{_label(e)}）")
    if not ranked:
        lines = [f"{_label(s)}〜{_label(e)} にデータがありません"]
    return ctx.add(pd.DataFrame(rows), lines)


def menu_monthly(ctx: DataContext, source: str, slot: str, mode: str, keyword: str, start: str, end: str,
                 unit: str = "月") -> Dict[str, Any]:
    """キーワードに合うカテゴリの合計を、月ごと・年ごと・期間全体のどれかでまとめる。"""
    s, e = parse_month(start), parse_month(end)
    if s > e:
        s, e = e, s
    groups = _load_menu(ctx, source, slot, mode)
    names = _match(groups, keyword)
    buckets = _buckets(_months(s, e), unit)
    table = pd.DataFrame({unit: list(buckets)})
    for n in names:
        monthly = _monthly_sum(groups[n], s, e)
        table[n] = [round(sum(float(monthly.get(pd.Period(year=y, month=m, freq="M"), 0)) for y, m in yms))
                    for yms in buckets.values()]
    if len(names) > 1:
        table["合計"] = table[names].sum(axis=1)
    if keyword.strip() == ALL:
        table = table[[unit, "合計"]] if len(names) > 1 else table.rename(columns={names[0]: "合計"})[[unit, "合計"]]
    u = "個・杯" if mode == "販売数" else "円"
    cols = ["合計"] if keyword.strip() == ALL else names + (["合計"] if len(names) > 1 else [])
    lines = [f"{r[unit]}: " + "、".join(f"{n} {r[n]:,}{u}" for n in cols) for r in table.to_dict("records")]
    return ctx.add(table, lines, matched_categories=names)


def _business_days(ctx: DataContext, start: Month, end: Month) -> int:
    """期間の営業日数（日報で売上があった日）。「1日平均」の分母に使う。"""
    return sum(len(df) for ym in _months(start, end) if (df := _month_df(ctx.df_dic, ym)) is not None)


def _menu_period(ctx: DataContext, groups: Dict[str, pd.DataFrame], names: List[str], start: str, end: str, label: str) -> Dict[str, Any]:
    s, e = parse_month(start), parse_month(end)
    if s > e:
        s, e = e, s
    total = sum(_total(_between(groups[n], s, e)) for n in names)
    days = _business_days(ctx, s, e)
    return {"期間": label, "対象月": f"{_label(s)}〜{_label(e)}", "合計": round(total), "営業日数": days,
            "1日平均": round(total / days, 2) if days else None}


def compare_menu_periods(ctx: DataContext, source: str, slot: str, mode: str, keyword: str,
                         a_start: str, a_end: str, a_label: str, b_start: str, b_end: str, b_label: str) -> Dict[str, Any]:
    """カテゴリ（keyword に合うもの）の、2つの期間の合計・1日平均を比べる。差は「期間B − 期間A」。
    1日平均 = 期間の合計 ÷ 営業日数（日報で売上があった日の数）。"""
    groups = _load_menu(ctx, source, slot, mode)
    names = _match(groups, keyword)
    a = _menu_period(ctx, groups, names, a_start, a_end, a_label)
    b = _menu_period(ctx, groups, names, b_start, b_end, b_label)
    unit = "個・杯" if mode == "販売数" else "円"
    lines = [f"対象のカテゴリ: {'、'.join(names)}"]
    for p in (a, b):
        lines.append(f"{p['期間']}（{p['対象月']}）: 合計 {p['合計']:,}{unit}、営業{p['営業日数']}日、1日平均 {p['1日平均']}{unit}")
    diff = None
    if a["1日平均"] is not None and b["1日平均"] is not None:
        diff = {"1日平均の差": round(b["1日平均"] - a["1日平均"], 2), "1日平均の増減率(%)": _pct(a["1日平均"], b["1日平均"]),
                "合計の差": b["合計"] - a["合計"]}
        lines.append(f"差（{b_label} − {a_label}）: 1日平均 {diff['1日平均の差']:+}{unit}（{diff['1日平均の増減率(%)']}%）、合計 {diff['合計の差']:+,}{unit}")
    return ctx.add(pd.DataFrame([a, b]), lines, matched_categories=names, diff=diff)


def menu_activity(ctx: DataContext, source: str, slot: str, start: str, end: str, top_n: int) -> Dict[str, Any]:
    """期間のカテゴリ別の、販売数・売れた期間（初めて／最後に売れた月、売れた月数）・売れた月あたりの販売数。
    限定メニューかどうかを見分ける材料にする（短い期間だけ売れて、今は売っていないものは限定の可能性が高い）。"""
    s, e = parse_month(start), parse_month(end)
    if s > e:
        s, e = e, s
    groups = _load_menu(ctx, source, slot, "販売数")
    monthly = {n: _monthly_sum(df, s, e) for n, df in groups.items()}
    monthly = {n: m[m > 0] for n, m in monthly.items() if (m > 0).any()}
    if not monthly:
        return ctx.add(pd.DataFrame(), [f"{_label(s)}〜{_label(e)} にデータがありません"])
    latest = max(m.index.max() for m in monthly.values())  # データがある最後の月
    rows = []
    for n, m in monthly.items():
        first, last, total = m.index.min(), m.index.max(), round(float(m.sum()))
        rows.append({"カテゴリ": n, "販売数": total, "初めて売れた月": _label((first.year, first.month)),
                     "最後に売れた月": _label((last.year, last.month)), "売れた月数": len(m),
                     "売れた月あたり販売数": round(total / len(m), 1), "今も販売中": bool(last == latest),
                     "名前に限定": "限定" in n})
    rows.sort(key=lambda r: r["販売数"], reverse=True)
    rows = rows[:max(1, min(int(top_n), 60))]
    lines = [f"{r['カテゴリ']}: {r['販売数']:,}杯・個、{r['初めて売れた月']}〜{r['最後に売れた月']}の{r['売れた月数']}か月、"
             f"売れた月あたり {r['売れた月あたり販売数']}" + ("、今も販売中" if r["今も販売中"] else "") for r in rows]
    lines.append(f"データがある最後の月: {_label((latest.year, latest.month))}")
    return ctx.add(pd.DataFrame(rows), lines)


# ---------------------------------------------------------------- 取得済みの表どうしの計算・並べ替え


def _num_col(df: pd.DataFrame, key: str, col: str, ds_id: str) -> pd.Series:
    for c in (key, col):
        if c not in df:
            raise ValueError(f"{ds_id} に列 {c!r} がありません（列: {list(df.columns)}）")
    return pd.to_numeric(df.set_index(df[key].astype(str))[col], errors="coerce")


def _round(v: float) -> float:
    return round(v, 3) if abs(v) < 10 else round(v, 1)


_OPS = {"割り算": "÷", "割り算（%）": "÷", "引き算": "−"}


def calc(ctx: DataContext, left_id: str, left_col: str, right_id: str, right_col: str, key: str, op: str, name: str) -> Dict[str, Any]:
    """取得済みの2つの表（同じ表でもよい）の列どうしを、key 列（月・年・期間・カテゴリなど）で行を合わせて計算する。
    例: 秋鹿の年ごとの販売数 ÷ 年ごとの客数 = 1人あたり杯数。結果は新しい表として保存する。"""
    if op not in _OPS:
        raise ValueError(f"op は {list(_OPS)} のどれか: {op!r}")
    dfs = []
    for ds_id in (left_id, right_id):
        if ds_id not in ctx.datasets:
            raise ValueError(f"dataset_id がありません: {ds_id!r}（取得済み: {list(ctx.datasets)}）")
        dfs.append(ctx.datasets[ds_id])
    a, b = _num_col(dfs[0], key, left_col, left_id), _num_col(dfs[1], key, right_col, right_id)
    keys = [k for k in a.index if k in b.index]
    unmatched = [k for k in a.index if k not in b.index] + [k for k in b.index if k not in a.index]
    if not keys:
        raise ValueError(f"{key!r} の値が2つの表で1つも一致しません。同じ単位（月・年・期間）で取得し直してください")
    ca, cb = (left_col, right_col) if left_col != right_col else (f"{left_col}（{left_id}）", f"{right_col}（{right_id}）")
    rows = []
    for k in keys:
        x, y = float(a[k]), float(b[k])
        if op == "引き算":
            v: Optional[float] = _round(x - y)
        else:
            v = None if not y or pd.isna(y) else (round(x / y * 100, 1) if op == "割り算（%）" else _round(x / y))
        rows.append({key: k, ca: a[k], cb: b[k], name: v})
    sym, pct = _OPS[op], "%" if op == "割り算（%）" else ""
    lines = [f"{r[key]}: {name} = {r[ca]:,} {sym} {r[cb]:,} = {r[name]}{pct}" for r in rows]
    if unmatched:
        lines.append("片方の表にしかない行（計算していない）: " + "、".join(unmatched))
    return ctx.add(pd.DataFrame(rows), lines)


def select_rows(ctx: DataContext, dataset_id: str, sort_by: str, descending: bool, filter_column: str,
                keep_values: List[str], top_n: int) -> Dict[str, Any]:
    """取得済みの表から、行を選んで（keep_values）並べ替え（sort_by）、上位 top_n 行を新しい表にする。順位の列をつける。"""
    df = ctx.datasets.get(dataset_id)
    if df is None:
        raise ValueError(f"dataset_id がありません: {dataset_id!r}（取得済み: {list(ctx.datasets)}）")
    if df.empty or len(df.columns) == 0:
        raise ValueError(f"{dataset_id} は空の表なので、選べる行がありません")
    if keep_values:
        if filter_column not in df:
            raise ValueError(f"列がありません: {filter_column!r}（列: {list(df.columns)}）")
        unknown = [v for v in keep_values if v not in set(df[filter_column].astype(str))]
        if unknown:
            raise ValueError(f"keep_values の値が {filter_column} 列にありません: {unknown}")
        df = df[df[filter_column].astype(str).isin(keep_values)]
    if sort_by:
        if sort_by not in df:
            raise ValueError(f"列がありません: {sort_by!r}（列: {list(df.columns)}）")
        df = df.sort_values(sort_by, ascending=not descending, kind="stable")
    if top_n > 0:
        df = df.head(top_n)
    df = df.reset_index(drop=True)
    if sort_by:
        df.insert(0, "順位", range(1, len(df) + 1))
    label = df.columns[1] if sort_by else df.columns[0]
    lines = [f"{r['順位']}位 {r[label]}: {sort_by} {r[sort_by]}" if sort_by else f"{r[label]}" for r in df.to_dict("records")]
    return ctx.add(df, lines)


# ---------------------------------------------------------------- グラフ描画


def draw_chart(ctx: DataContext, dataset_id: str, chart_type: str, x: str, ys: List[str], title: str, highlight: str) -> Dict[str, Any]:
    """取得済みの表（dataset_id）から、グラフを描く。値は表のものをそのまま使う。行の選び出し・並べ替えは select_rows で先に行う。"""
    df = ctx.datasets.get(dataset_id)
    if df is None:
        raise ValueError(f"dataset_id がありません: {dataset_id!r}（取得済み: {list(ctx.datasets)}）")
    title = re.sub(r"<[^>]*>", "", str(title))[:60]  # Plotly はタイトルの一部の HTML（リンクなど）を解釈するので、タグを外す
    fig = build_figure(df, chart_type, x, ys, title)
    note = apply_highlight(fig, highlight) if chart_type in ("bar", "pie") else None
    ctx.figures.append(fig)
    return {"ok": True, "highlight": note, "lines": []}


# ---------------------------------------------------------------- ツール定義（Responses API 形式）

_MONTH = {"type": "string", "description": "年月。例: 2025_12"}
_SOURCE = {"type": "string", "enum": list(SOURCES), "description": "どのデータか。" + " / ".join(f"{k}={v}" for k, v in SOURCES.items())}
_SLOT = {"type": "string", "enum": ["昼", "夜", "深夜", "全体"], "description": "ラーメンの営業時間帯。ラーメン以外では「全体」"}
_MODE = {"type": "string", "enum": ["販売数", "売上"], "description": "販売数（杯数・個数）か、売上（金額）か"}


def _tool(name: str, description: str, props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


_UNIT = {"type": "string", "enum": list(UNITS),
         "description": "まとめる単位。月=月ごと、年=年ごと、期間=期間全体で1行。1列目の名前がこの単位（月・年・期間）になる"}
_KEYWORD = {"type": "string", "description": "カテゴリ名（の一部）。複数をまとめるときは「、」で区切る（合計の列がつく）。全カテゴリの合計は「すべて」。例: 秋鹿 / ドラフト、リアル、ボトル / すべて"}

TOOLS: List[Dict[str, Any]] = [
    # --- 日報（店全体）
    _tool("monthly_summary", "日報の売上・客数（全体・昼・夜）・客単価・営業日数・1日平均を、月ごと・年ごと・期間全体でまとめて取得する。推移や、計算の分母（客数・営業日数・店の売上）を取るとき。",
          {"start": _MONTH, "end": _MONTH, "unit": _UNIT}),
    _tool("compare_periods", "2つの期間の売上・客数・客単価を集計して比べ、差（期間B − 期間A）と増減率を返す（日報）。",
          {"a_start": _MONTH, "a_end": _MONTH, "a_label": {"type": "string", "description": "期間Aの呼び名。例: 去年の冬"},
           "b_start": _MONTH, "b_end": _MONTH, "b_label": {"type": "string", "description": "期間Bの呼び名。例: 今年の冬"}}),
    _tool("weekday_summary", "期間の曜日ごとの1日平均売上・客数を取得する（日報）。どの曜日が強いかを見るとき。",
          {"start": _MONTH, "end": _MONTH}),
    _tool("hourly_pattern", "時間帯（11〜23時台）ごとの1日平均の客数か売上を、曜日別と全体で取得する（時間別のデータ）。"
          "昼と夜のピークと、その間の客が少ない時間帯（空き時間・隙間時間・暇な時間）も曜日ごとに返す。"
          "何時台が混む・空くか、仕込みや休憩に使える時間を聞かれたとき。"
          "「今週」「来週」のようにまだデータがない期間は、recent_weeks で直近の実績を取り、その傾向で答える。"
          "曜日別の推移と空き時間の帯のグラフはこのツールが描くので、この表で draw_chart は呼ばない",
          {"metric": {"type": "string", "enum": ["客数", "売上"], "description": "見る指標"},
           "start": _MONTH, "end": _MONTH,
           "recent_weeks": {"type": "integer", "description": "データの最後の日から数えて直近何週か（1〜26）。0 なら start〜end の月を使う。"
                                                             "期間の指定がない・今週や来週を聞かれたときは 4"}}),
    _tool("demand_baseline", "シフト作成・仕入れの基準値を出す。直近3カ月と過去12カ月の実績の平均で、来客数と、注文"
          "（麺・一品・アルコール・ソフトドリンク・その他）の数・構成比・客1人あたりを、2本並べて返す。"
          "「予測」「見込み」「目安」「来月・来週の客数」「仕込み量・発注量・シフトの基準」を聞かれたときに使う。"
          "月・曜日・時間のどれか1つの単位で返すので、複数の単位を聞かれたらそれぞれ呼ぶ。表は画面にそのまま表示される",
          {"unit": {"type": "string", "enum": list(BASELINE_UNITS),
                    "description": "月=1か月あたり、曜日=曜日ごとの1日平均と1週間あたり、時間=時間帯ごと（客数は曜日別、注文は全曜日）"}}),
    # --- メニュー・アルコール（カテゴリ別）
    _tool("menu_totals", "期間の、メニュー（ラーメン・ランチ）やアルコールのカテゴリ別の合計と割合を、多い順に取得する。"
          "何が売れたか、人気ランキング、割合を見るとき。",
          {"source": _SOURCE, "slot": _SLOT, "mode": _MODE, "start": _MONTH, "end": _MONTH,
           "top_n": {"type": "integer", "description": "上位何件か（1〜20）"}}),
    _tool("menu_monthly", "特定のカテゴリ（例: 秋鹿、白味噌）の販売数か売上を、月ごと・年ごと・期間全体でまとめて取得する。カテゴリは keyword を含む名前で探す。",
          {"source": _SOURCE, "slot": _SLOT, "mode": _MODE, "keyword": _KEYWORD, "start": _MONTH, "end": _MONTH, "unit": _UNIT}),
    _tool("compare_menu_periods", "特定のカテゴリ（例: 秋鹿）の、2つの期間の合計と1日平均（営業日あたり）を比べ、差（期間B − 期間A）と増減率を返す。"
          "夏と冬の比較、去年と今年の比較、「1日平均」「1日あたり」の質問に使う。",
          {"source": _SOURCE, "slot": _SLOT, "mode": _MODE, "keyword": _KEYWORD,
           "a_start": _MONTH, "a_end": _MONTH, "a_label": {"type": "string", "description": "期間Aの呼び名。例: 夏"},
           "b_start": _MONTH, "b_end": _MONTH, "b_label": {"type": "string", "description": "期間Bの呼び名。例: 冬"}}),
    _tool("menu_activity", "期間の、カテゴリ別の販売数と、売れた期間（初めて・最後に売れた月、売れた月数、売れた月あたり販売数、今も販売中か）を取得する。"
          "データに印のない属性（限定・期間限定・季節・新メニュー・販売終了・定番）を、売れ方から見分けるときに使う。",
          {"source": _SOURCE, "slot": _SLOT, "start": _MONTH, "end": _MONTH,
           "top_n": {"type": "integer", "description": "上位何件か（1〜60）。属性で絞り込むときは多め（60）にする"}}),
    # --- 取得済みの表の加工（新しい数値はここで作る）
    _tool("calc", "取得済みの表の列どうしを計算して、新しい表を作る。2つの表は key 列（月・年・期間・カテゴリなど）の値で行を合わせる。"
          "ツールにそのまま無い指標（例: 秋鹿の販売数 ÷ 客数 = 1人あたり杯数、カテゴリの売上 ÷ 店の売上 = 売上に占める割合、"
          "販売数 ÷ 営業日数）を作るときに使う。2つの表は同じ単位（unit）で取得しておく。",
          {"left_id": {"type": "string", "description": "割られる側・引かれる側の表の dataset_id"},
           "left_col": {"type": "string", "description": "その表の列名"},
           "right_id": {"type": "string", "description": "割る側・引く側の表の dataset_id（同じ表でもよい）"},
           "right_col": {"type": "string", "description": "その表の列名"},
           "key": {"type": "string", "description": "行を合わせる列名（両方の表にある列）。例: 年"},
           "op": {"type": "string", "enum": list(_OPS), "description": "割り算（%）は ×100 した値"},
           "name": {"type": "string", "description": "結果の列名。例: 1人あたり杯数"}}),
    _tool("select_rows", "取得済みの表から行を選び（keep_values）、列で並べ替え（sort_by）、上位 top_n 行を新しい表にして順位をつける。"
          "ランキング、条件に合う行だけを見せる・描くときに使う。回答の順位はこの表の順位どおりに書く。",
          {"dataset_id": {"type": "string", "description": "元の表の dataset_id"},
           "sort_by": {"type": "string", "description": "並べ替えに使う数値の列名。並べ替えないときは空文字"},
           "descending": {"type": "boolean", "description": "大きい順なら true"},
           "filter_column": {"type": "string", "description": "行を選ぶのに使う列名（例: カテゴリ）。選ばないときは空文字"},
           "keep_values": {"type": "array", "items": {"type": "string"}, "description": "残す行の値。全部残すときは空の配列"},
           "top_n": {"type": "integer", "description": "残す行数。全部なら 0"}}),
    _tool("draw_chart", "取得した表（dataset_id）をグラフにして画面に表示する。数値は表のものがそのまま使われる。"
          "推移は line、比較は bar、割合は pie、内訳を積む場合は stacked_bar。一部の行だけ描くときは、先に select_rows で表を作る。",
          {"dataset_id": {"type": "string", "description": "取得結果の dataset_id。例: d1"},
           "chart_type": {"type": "string", "enum": list(CHART_TYPES)},
           "x": {"type": "string", "description": "横軸（pie では項目名）にする列名"},
           "ys": {"type": "array", "items": {"type": "string"}, "description": "縦軸（値）にする数値の列名。pie は1つ"},
           "title": {"type": "string", "description": "グラフのタイトル（単位を含める）"},
           "highlight": {"type": "string", "enum": ["none", "max", "min", "biggest_change"], "description": "目立たせる点。特になければ none"}}),
]


def run_tool(ctx: DataContext, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """ツールを実行する。入力が不正なときは例外にせず、LLM が直せるよう error を返す。"""
    fns: Dict[str, Callable[..., Dict[str, Any]]] = {
        "monthly_summary": monthly_summary, "compare_periods": compare_periods, "weekday_summary": weekday_summary,
        "hourly_pattern": hourly_pattern, "demand_baseline": demand_baseline, "menu_totals": menu_totals, "menu_monthly": menu_monthly, "compare_menu_periods": compare_menu_periods,
        "menu_activity": menu_activity, "calc": calc, "select_rows": select_rows, "draw_chart": draw_chart,
    }
    if name not in fns:
        return {"error": f"未知のツール: {name}"}
    try:
        return fns[name](ctx, **args)
    except (ValueError, TypeError, KeyError) as e:
        return {"error": str(e)}
    except Exception as e:  # noqa: BLE001  想定外の失敗でも、それまでの集計を捨てずに LLM に伝える
        return {"error": f"{type(e).__name__}: {e}"[:300]}


def make_menu_loader() -> MenuLoader:
    """既存の分析ページのファサードから、メニュー系データを取る関数。（読み込みが重いので呼ばれたときに初めて import する）"""
    def load(source: str, slot: str, mode: str) -> Dict[str, pd.DataFrame]:
        from src.components.assistant.renderers import _analytics

        a = _analytics()
        if source == "ramen":
            # 昼・夜・深夜のデータにはドリンクや一品も入っているので、既存のラーメンのグラフと同じ判定でラーメンだけにする
            is_ramen = a.lunchAnalysisUtils._category_unify_map.is_ramen
            return {k: v for k, v in a.ramenAnalysisFacade.get_slot_dict(slot, mode).items() if is_ramen(k)}
        if source == "lunch":
            return a.lunchAnalysisFacade.get_lunch_dict(mode)
        return a.alcoholAnalysisFacade.get_alcohol_dict("平均杯数" if mode == "販売数" else "合計売上")

    return load


def make_hourly_loader() -> HourlyLoader:
    """既存の時間別分析のデータ（{年: {月: DataFrame}}）を、全期間の1つの表にして返す関数。"""
    cache: Dict[str, pd.DataFrame] = {}

    def load(metric: str) -> pd.DataFrame:
        if metric not in cache:
            from src.components.assistant.renderers import _analytics

            h = _analytics().hourlyReportAnalysisUtils
            dic = h.df_cus_dic if metric == "客数" else h.df_sale_dic
            frames = [df for months in dic.values() for df in months.values() if df is not None and not df.empty]
            cache[metric] = pd.concat(frames) if frames else pd.DataFrame()
        return cache[metric]

    return load


def make_order_loader() -> Callable[[], "bl.OrderData"]:
    """注文の大分類のデータを作る関数。menu.json は変えず、新しいレジのカテゴリー名から大分類を組み立てる。"""
    cache: Dict[str, "bl.OrderData"] = {}

    def load() -> "bl.OrderData":
        if "d" not in cache:
            import json

            from src.components.assistant.renderers import _analytics
            from src.components.utils.menu_analysis.s2_classification.TransactionAggregator import item_label, variety
            from src.components.utils.menu_analysis.s2_classification.TransactionCategoryMap import TransactionCategoryMap

            a = _analytics()
            menu = json.loads(open("data/json/menu.json", encoding="utf-8").read())
            item2cat = {it: k for k, v in menu.items() for it in v.get("item", [])}
            flags = {k: v.get("flag", []) for k, v in menu.items()}
            by_product = a.get_by_product_df().df_all_num
            tx = a.get_loader_after_202606().get_transactions().copy()
            tx["商品ラベル"] = tx.apply(item_label, axis=1)
            cmap = TransactionCategoryMap()
            tx_cat = pd.Series([cmap.get_category(n, variety(r)) for n, (_, r) in zip(tx["メニュー名"], tx.iterrows())], index=tx.index)
            mapping = bl.classify_items(by_product.columns, tx, item2cat, flags, tx_cat)
            daily = bl.daily_groups(by_product, mapping)
            daily.index = pd.to_datetime(daily.index)
            detail = pd.DataFrame({
                "日付": pd.to_datetime(tx["会計日"]),
                "来店時": bl.arrival_hour(tx),
                "大分類": tx["カテゴリー名"].map(bl.POS_TO_GROUP).fillna("その他"),
                "注文数量": pd.to_numeric(tx["注文数量"], errors="coerce").fillna(0),
            })
            cache["d"] = bl.OrderData(daily=daily, tx=detail)
        return cache["d"]

    return load
