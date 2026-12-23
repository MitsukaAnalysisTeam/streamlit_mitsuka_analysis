"""シフト作成や仕入れの「基準値」: 直近3カ月と過去12カ月の実績の平均で、来客数と注文（麺・一品・アルコール・ソフトドリンク）を
月・曜日・時間ごとに出す。

予測モデルではなく、過去の実績の平均。どちらの期間でも同じ計算をし、2本を並べて見せる（差が季節や最近の変化の目安になる）。

注文の大分類は、menu.json を変えずに、新しいレジ（2026年6月〜）のカテゴリー名から組み立てる（classify_items）。
- 日ごとのメニュー別の表（全期間。2026年6月以降も同じ形で続いている）の各列を、大分類に振り分ける
- 時間ごとの注文は、会計1件ごとのデータ（2026年6月〜）からしか出せない（来店時刻 = 会計時刻 − 滞在時間）
"""
from __future__ import annotations

import re
from datetime import date
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

Month = Tuple[int, int]

GROUPS = ["麺", "一品", "アルコール", "ソフトドリンク", "その他"]
UNCLASSIFIED = "分類なし"  # どの手がかりでも決められなかった商品（表では「その他」に含め、割合を説明に書く）
POS_TO_GROUP = {"ラーメン": "麺", "一品": "一品", "ビール": "アルコール", "秋鹿": "アルコール", "ワイン": "アルコール",
                "ソフトドリンク": "ソフトドリンク"}  # ここに無いレジのカテゴリー名（ご飯物・セット・トッピング・物販など）は「その他」
FLAG_TO_GROUP = {"1": "麺", "4": "アルコール"}
BASES: Tuple[Tuple[str, int], ...] = (("直近3カ月", 3), ("過去12カ月", 12))
HOURS = [f"{h}時" for h in range(11, 24)]
WEEKDAYS = ["水", "木", "金", "土", "日", "月", "火"]  # 営業している曜日を先に
MIN_DAYS = 4  # 営業日がこれ未満の曜日（臨時営業の月・火など）は、曜日の行・列に出さない（1週間・全体には含む）


def _weekdays(wd: pd.Series) -> Tuple[List[str], List[str]]:
    """表に出す曜日と、日数が少なくて外した曜日の説明。"""
    counts = wd.value_counts()
    shown = [w for w in WEEKDAYS if counts.get(w, 0) >= MIN_DAYS]
    dropped = [f"{w} {counts[w]}日" for w in WEEKDAYS if 0 < counts.get(w, 0) < MIN_DAYS]
    return shown, dropped


def _dropped_note(dropped: List[str]) -> str:
    return f"。営業日が少ない曜日（{'、'.join(dropped)}）は曜日別には出さず、全体・1週間にだけ含む" if dropped else ""


@dataclass
class OrderData:
    """注文の集計に使うデータ。

    daily: index=日付（Timestamp）、列=GROUPS と UNCLASSIFIED。1日ごとの注文数
    tx: 会計の明細。列=日付（Timestamp）・来店時（11〜23 の整数）・大分類・注文数量
    """
    daily: pd.DataFrame
    tx: pd.DataFrame


# ---------------------------------------------------------------- 大分類への振り分け


def classify_items(columns: Iterable[str], tx: pd.DataFrame, item2cat: Dict[str, str], cat_flags: Dict[str, List[str]],
                   tx_category: pd.Series) -> Dict[str, str]:
    """日ごとのメニュー別の表の列名（商品名）を、大分類に振り分ける。

    手がかりの順: ①その商品名そのものについているレジのカテゴリー名 → ②同じ menu.json カテゴリの商品についている
    レジのカテゴリー名 → ③menu.json の flag（1=ラーメン、4=アルコール） → どれも無ければ UNCLASSIFIED。
    tx は「商品ラベル」「カテゴリー名」「注文数量」の列を持ち、tx_category は各明細の menu.json カテゴリ。
    """
    by_label: Dict[str, Counter] = defaultdict(Counter)
    by_cat: Dict[str, Counter] = defaultdict(Counter)
    for label, cat, pos, q in zip(tx["商品ラベル"], tx_category, tx["カテゴリー名"], tx["注文数量"].fillna(0)):
        by_label[label][pos] += q
        by_cat[cat][pos] += q
    out = {}
    for col in columns:
        cat = item2cat.get(col)
        if col in by_label:
            out[col] = POS_TO_GROUP.get(by_label[col].most_common(1)[0][0], "その他")
        elif cat in by_cat:
            out[col] = POS_TO_GROUP.get(by_cat[cat].most_common(1)[0][0], "その他")
        else:
            out[col] = next((FLAG_TO_GROUP[f] for f in cat_flags.get(cat, []) if f in FLAG_TO_GROUP), UNCLASSIFIED)
    return out


def daily_groups(by_product: pd.DataFrame, mapping: Dict[str, str]) -> pd.DataFrame:
    """日ごとのメニュー別の販売数（index=日付）を、大分類ごとの1日の注文数にまとめる。"""
    num = by_product.drop(columns=["曜日"], errors="ignore").apply(pd.to_numeric, errors="coerce").fillna(0)
    groups = num.T.groupby(lambda c: mapping.get(c, UNCLASSIFIED)).sum().T
    return groups.reindex(columns=GROUPS + [UNCLASSIFIED], fill_value=0)


def arrival_hour(tx: pd.DataFrame) -> pd.Series:
    """来店した時（11〜23 の整数）。会計時刻 − 滞在時間。範囲外は NaN。"""
    checkout = pd.to_datetime(tx["会計日"].astype(str) + " " + tx["会計時間"].astype(str), errors="coerce")
    stay = pd.to_timedelta(tx["滞在時間"].astype(str).where(tx["滞在時間"].astype(str).str.contains(":"), "0:0:0"), errors="coerce")
    hour = (checkout - stay.fillna(pd.Timedelta(0))).dt.hour
    return hour.where(hour.between(11, 23))


# ---------------------------------------------------------------- 期間


def _shift(ym: Month, k: int) -> Month:
    i = ym[0] * 12 + ym[1] - 1 - k
    return i // 12, i % 12 + 1


def window(last: Month, months: int) -> Tuple[pd.Timestamp, pd.Timestamp, str]:
    """last を含む直近 months か月の [開始, 終了) と、その呼び名。"""
    first = _shift(last, months - 1)
    start = pd.Timestamp(first[0], first[1], 1)
    end = pd.Timestamp(last[0], last[1], 1) + pd.offsets.MonthBegin(1)
    return start, end, f"{first[0]}年{first[1]}月〜{last[0]}年{last[1]}月"


def guests_by_day(df_dic: Dict[str, Dict[str, pd.DataFrame]]) -> pd.DataFrame:
    """日報（{年: {月: DataFrame}}。index は「11/1(日)」の形）から、営業日ごとの客数の表（index=日付）を作る。"""
    rows = []
    for y, months in df_dic.items():
        for m, df in months.items():
            if df is None or df.empty:
                continue
            sales = pd.to_numeric(df["1日総売上"], errors="coerce").fillna(0)
            guests = pd.to_numeric(df["1日総客数"], errors="coerce").fillna(0)
            for idx, s, g in zip(df.index, sales, guests):
                mt = re.match(r"\s*(\d{1,2})/(\d{1,2})", str(idx))
                if s > 0 and mt:
                    rows.append({"日付": pd.Timestamp(int(y), int(mt[1]), int(mt[2])), "客数": float(g)})
    out = pd.DataFrame(rows).set_index("日付").sort_index() if rows else pd.DataFrame(columns=["客数"])
    out["曜日"] = [WEEKDAYS[(d.day_of_week - 2) % 7] for d in out.index]
    return out


def last_month(guests: pd.DataFrame, today: Optional[date] = None) -> Month:
    """基準値に使う最後の月。まだ終わっていない月（今月）は、途中までの日数で割ると少なく出るので使わない。"""
    d = guests.index.max()
    today = today or date.today()
    if (d.year, d.month) >= (today.year, today.month):
        prev = (today.year * 12 + today.month - 2)
        return prev // 12, prev % 12 + 1
    return d.year, d.month


def _in(df: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    return df[(df.index >= start) & (df.index < end)]


def _r(v: float, nd: int = 1) -> Optional[float]:
    return None if v is None or pd.isna(v) else round(float(v), nd)


# ---------------------------------------------------------------- 表を作る


def _base_frames(guests: pd.DataFrame, orders: OrderData, months: int, last: Month):
    start, end, label = window(last, months)
    g = _in(guests, start, end)
    o = _in(orders.daily, start, end).reindex(g.index, fill_value=0)  # 営業日にそろえる
    o = o.assign(その他=o["その他"] + o[UNCLASSIFIED])
    unclassified = float(o[UNCLASSIFIED].sum())
    total = float(o[GROUPS].sum().sum())
    n_months = len({(d.year, d.month) for d in g.index})
    return g, o, label, n_months, (unclassified / total * 100 if total else 0.0)


def monthly_table(guests: pd.DataFrame, orders: OrderData, last: Month) -> Tuple[pd.DataFrame, List[str]]:
    """1か月あたりの営業日数・客数・大分類ごとの注文数と、注文の構成比・客1人あたり。"""
    cols: Dict[str, List[Optional[float]]] = {"項目": ["営業日数", "客数"] + GROUPS + ["注文合計"]}
    lines = []
    for name, months in BASES:
        g, o, label, n, uncl = _base_frames(guests, orders, months, last)
        tot = o[GROUPS].sum()
        all_orders, all_guests = float(tot.sum()), float(g["客数"].sum())
        per_month = [len(g) / n, all_guests / n] + [tot[k] / n for k in GROUPS] + [all_orders / n] if n else [None] * 8
        cols[f"{name}（1か月あたり）"] = [_r(v) for v in per_month]
        cols[f"{name}（構成比%）"] = [None, None] + [_r(tot[k] / all_orders * 100) if all_orders else None for k in GROUPS] + [100.0]
        cols[f"{name}（客1人あたり）"] = [None, None] + [_r(tot[k] / all_guests, 2) if all_guests else None for k in GROUPS] + \
                                         [_r(all_orders / all_guests, 2) if all_guests else None]
        lines.append(f"{name}: {label}の{n}か月・営業{len(g)}日の平均。分類できなかった注文 {uncl:.1f}%（その他に含む）")
    return pd.DataFrame(cols), lines


def weekday_table(guests: pd.DataFrame, orders: OrderData, last: Month) -> Tuple[pd.DataFrame, List[str]]:
    """曜日ごとの1日平均の客数・注文数と注文の構成比。最後の「1週間」は、期間の合計 ÷ 週数。"""
    keys = ["客数"] + GROUPS
    rows: Dict[Tuple[str, str], Dict[str, Optional[float]]] = {}
    lines = []
    for name, months in BASES:
        g, o, label, n, uncl = _base_frames(guests, orders, months, last)
        data = pd.concat([g[["客数", "曜日"]], o[GROUPS]], axis=1)
        start, end, _ = window(last, months)
        weeks = (end - start).days / 7
        shown, dropped = _weekdays(data["曜日"])
        groups = [(w, data[data["曜日"] == w]) for w in shown]
        for w, d in groups + [("1週間", data)]:
            per = d[keys].sum() / weeks if w == "1週間" else d[keys].mean()
            all_orders = float(per[GROUPS].sum())
            for k in keys:
                r = rows.setdefault((w, k), {"曜日": w, "項目": k})
                r[name] = _r(per[k])
                r[f"{name}（構成比%）"] = None if k == "客数" or not all_orders else _r(per[k] / all_orders * 100)
        days = "、".join(f"{w} {len(d)}日" for w, d in groups)
        lines.append(f"{name}: {label}（{days}）。曜日の行は1日平均、1週間の行は期間の合計 ÷ {weeks:.1f}週{_dropped_note(dropped)}")
    return pd.DataFrame(list(rows.values())), lines


def hourly_guest_table(hourly: pd.DataFrame, last: Month) -> Tuple[pd.DataFrame, List[str]]:
    """時間帯ごと・曜日ごとの1日平均の客数（時間別のデータ）。"""
    h = hourly.copy()
    h.index = pd.to_datetime(h.index)
    vals = h[HOURS].apply(pd.to_numeric, errors="coerce").fillna(0)
    table = pd.DataFrame({"時間": HOURS})
    lines = []
    for name, months in BASES:
        start, end, label = window(last, months)
        v = _in(vals, start, end)
        wd = h.loc[v.index, "曜日"]
        shown, dropped = _weekdays(wd)
        for w in shown:
            table[f"{w}（{name}）"] = v[wd == w].mean().round(1).values
        table[f"全体（{name}）"] = v.mean().round(1).values
        lines.append(f"{name}: {label}の営業{len(v)}日の時間別の客数の1日平均{_dropped_note(dropped)}")
    order = ["時間"] + [c for w in WEEKDAYS + ["全体"] for c in table.columns if c.startswith(f"{w}（")]
    return table[order], lines


def hourly_order_table(orders: OrderData, last: Month) -> Tuple[pd.DataFrame, List[str]]:
    """時間帯（来店時刻）ごとの1日平均の注文数と、大分類の構成比。会計1件ごとのデータ（2026年6月〜）から。"""
    tx = orders.tx.dropna(subset=["来店時"])
    table = pd.DataFrame({"時間": HOURS})
    lines = []
    for name, months in BASES:
        start, end, label = window(last, months)
        t = tx[(tx["日付"] >= start) & (tx["日付"] < end)]
        if t.empty:
            lines.append(f"{name}: {label}の会計データがありません")
            continue
        first, n_days = t["日付"].min(), t["日付"].nunique()
        covered = f"{first.year}年{first.month}月〜{last[0]}年{last[1]}月"
        piv = t.pivot_table(index="来店時", columns="大分類", values="注文数量", aggfunc="sum", fill_value=0)
        piv = piv.reindex(index=range(11, 24), columns=GROUPS, fill_value=0)
        total = piv.sum(axis=1)
        table[f"注文数（{name}）"] = (total / n_days).round(1).values
        for k in GROUPS:
            table[f"{k}%（{name}）"] = (piv[k] / total.where(total > 0) * 100).round(1).values
        short = "" if (first.year, first.month) <= (start.year, start.month) else f"。会計データは{covered}の分しかないので、その期間で計算（{name}の全期間ではない）"
        lines.append(f"{name}: {covered}の会計データ（{n_days}日）。来店時刻（会計時刻 − 滞在時間）ごとの1日平均の注文数と構成比{short}")
    return table, lines
