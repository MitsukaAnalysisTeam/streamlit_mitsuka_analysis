"""データセット（DataFrame）と、LLM が選んだグラフの種類・列から Plotly の図を作る。

既存のグラフ部品では描けない集計結果（期間の比較、メニューのランキング、曜日別の平均など）を描くための汎用の描画。
LLM は列名と種類を選ぶだけで、値そのものは触らない。
"""
from __future__ import annotations

from typing import List

import pandas as pd
import plotly.graph_objects as go

CHART_TYPES = ("bar", "stacked_bar", "line", "pie")
_COLORS = ["#46bdc6", "#ff6d01", "#4285f4", "#34a853", "#fbbc04", "#a142f4", "#ea4335", "#a0a0a0"]


def build_figure(df: pd.DataFrame, chart_type: str, x: str, ys: List[str], title: str) -> go.Figure:
    """図を作る。列名や種類が不正なら ValueError（理由は LLM に返して直させる）。"""
    if chart_type not in CHART_TYPES:
        raise ValueError(f"chart_type は {list(CHART_TYPES)} のどれか: {chart_type!r}")
    if x not in df.columns:
        raise ValueError(f"x の列がありません: {x!r}（使える列: {list(df.columns)}）")
    if not ys:
        raise ValueError("ys に1つ以上の列を指定してください")
    for y in ys:
        if y not in df.columns:
            raise ValueError(f"ys の列がありません: {y!r}（使える列: {list(df.columns)}）")
        if not pd.api.types.is_numeric_dtype(df[y]):
            raise ValueError(f"ys は数値の列だけ指定できます: {y!r}")
    if len(df) > 120:
        raise ValueError("行が多すぎます（120 行まで）")

    xs = [str(v) for v in df[x]]
    fig = go.Figure()
    if chart_type == "pie":
        if len(ys) != 1:
            raise ValueError("pie は ys に1列だけ指定できます")
        fig.add_trace(go.Pie(labels=xs, values=df[ys[0]].tolist(), textinfo="label+percent", sort=False,
                             marker=dict(colors=_COLORS)))
    else:
        for i, y in enumerate(ys):
            color = _COLORS[i % len(_COLORS)]
            if chart_type == "line":
                fig.add_trace(go.Scatter(x=xs, y=df[y].tolist(), name=y, mode="lines+markers", line=dict(color=color)))
            else:
                fig.add_trace(go.Bar(x=xs, y=df[y].tolist(), name=y, marker_color=color))
        if chart_type == "stacked_bar":
            fig.update_layout(barmode="stack")
        elif chart_type == "bar":
            fig.update_layout(barmode="group")
        fig.update_xaxes(type="category")
        fig.update_layout(showlegend=len(ys) > 1)
    fig.update_layout(title=title, margin=dict(t=60, b=40, l=40, r=20), height=420)
    return fig


# 時間別分析のページと同じ、曜日ごとの色
WEEKDAY_COLORS = {"水": "royalblue", "木": "lime", "金": "gold", "土": "brown", "日": "orangered"}


def build_hourly_figure(table: pd.DataFrame, unit: str, title: str, quiet: List[str], quiet_label: str) -> go.Figure:
    """時間帯ごとの推移を、曜日ごとの細い線と「全体」の太い線で描き、客が少ない時間帯（quiet）に帯をかける。

    table は「時間」列と、曜日（例: 水曜）・全体の列を持つ表（data_tools.hourly_pattern の結果）。
    """
    hours = [str(h) for h in table["時間"]]
    fig = go.Figure()
    if quiet:
        i, j = hours.index(quiet[0]), hours.index(quiet[-1])
        fig.add_vrect(x0=i - 0.5, x1=j + 0.5, fillcolor="#46bdc6", opacity=0.15, line_width=0,
                      annotation_text=quiet_label, annotation_position="top left")
    for col in [c for c in table.columns if c not in ("時間", "全体")]:
        fig.add_trace(go.Scatter(x=hours, y=table[col].tolist(), name=col, mode="lines+markers",
                                 line=dict(color=WEEKDAY_COLORS.get(col.rstrip("曜"), "#a0a0a0"), width=1.5),
                                 marker=dict(size=5), opacity=0.8))
    if "全体" in table.columns:
        fig.add_trace(go.Scatter(x=hours, y=table["全体"].tolist(), name="全体（平均）", mode="lines+markers",
                                 line=dict(color="#333333", width=4), marker=dict(size=8)))
    fig.update_xaxes(type="category", title="時間帯")
    fig.update_yaxes(title=unit, gridcolor="#e0e0e0", rangemode="tozero")
    fig.update_layout(title=title, plot_bgcolor="white", hovermode="x unified",
                      margin=dict(t=60, b=40, l=50, r=20), height=440)
    return fig
