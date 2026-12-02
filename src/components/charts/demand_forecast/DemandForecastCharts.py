import pandas as pd
import plotly.graph_objects as go
import streamlit as st

NOODLE_COLORS = {"細麺": "#46bdc6", "中太麺": "#ff6d01", "平打ち麺": "#7b61ff"}
WEEKDAYS = "月火水木金土日"
DIMMED = 0.25


def date_label(d) -> str:
    """2026-12-05 → 12/5(土)"""
    d = pd.Timestamp(d)
    return f"{d.month}/{d.day}({WEEKDAYS[d.dayofweek]})"


def axis_label(d) -> str:
    """グラフの X 軸用。スマホの幅でも斜めにならないよう、曜日を2行目に回す。"""
    d = pd.Timestamp(d)
    return f"{d.month}/{d.day}<br>{WEEKDAYS[d.dayofweek]}"


class DemandForecastCharts:
    def plot_daily_noodles(self, df: pd.DataFrame, start_index: int, days: int):
        """
        日ごとの麺種別の玉数を積み上げ棒グラフで出す。
        start_index 行目から days 行分を濃く、それ以外を薄く塗る。
        """
        x = [axis_label(d) for d in df["target_date"]]
        end_index = min(start_index + days, len(df)) - 1
        in_range = [start_index <= i <= end_index for i in range(len(df))]
        total = df[list(NOODLE_COLORS)].sum(axis=1)

        fig = go.Figure()
        for noodle, color in NOODLE_COLORS.items():
            fig.add_trace(go.Bar(
                name=noodle, x=x, y=df[noodle],
                marker=dict(color=color, opacity=[1 if r else DIMMED for r in in_range]),
                hovertemplate=f"{noodle} %{{y:.0f}}玉<extra></extra>",
            ))
        # 棒の上に、その日の合計玉数を出す
        fig.add_trace(go.Scatter(
            x=x, y=total, mode="text", text=[f"{v:.0f}" for v in total],
            textposition="top center", hoverinfo="skip", showlegend=False,
        ))
        # カーソルを当てたときに予想杯数も出すための、見えない点
        fig.add_trace(go.Scatter(
            x=x, y=[0] * len(df), mode="markers", marker=dict(opacity=0), showlegend=False,
            customdata=df["杯数"], hovertemplate="予想 %{customdata:.0f}杯<extra></extra>",
        ))
        fig.add_vrect(x0=start_index - 0.5, x1=end_index + 0.5, fillcolor="#46bdc6",
                      opacity=0.08, line_width=0)
        fig.update_layout(
            barmode="stack",
            hovermode="x unified",
            height=380,
            margin=dict(l=10, r=10, t=40, b=10),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, traceorder="normal"),
            yaxis=dict(ticksuffix="玉", rangemode="tozero"),
            xaxis=dict(type="category", tickangle=0),
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
