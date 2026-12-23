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

    def plot_backtest(self, bt: pd.DataFrame, noodle: str):
        """
        過去の予測と実績を日ごとに並べる。実績を棒、予測を線で出す。
        noodle は NOODLE_COLORS の麺種か "3種の合計"。
        - 麺種ひとつ: 実績は灰色の棒、予測は麺種の色の線
        - 3種の合計: 実績は麺種の色で積み上げた棒。予測も同じ順に積み上げ、各麺種の線を
          「その麺種までの予測を足した高さ」に引く(いちばん上の線が3種の合計の予測)。
          線と棒の段の境目が近いほど、その麺種の予測が当たっている
        """
        fig = go.Figure()
        x = bt["target_date"]
        if noodle in NOODLE_COLORS:
            self._backtest_pair(fig, x, bt, noodle, NOODLE_COLORS[noodle], "#C8C8C8", 0)
        else:
            base = pd.Series(0.0, index=bt.index)
            for n, color in NOODLE_COLORS.items():
                self._backtest_pair(fig, x, bt, n, color, color, base, f"{n} ")
                base = base + bt[f"{n}_予測"]
        fig.update_layout(
            barmode="stack",
            hovermode="x unified",
            height=360,
            margin=dict(l=10, r=10, t=60, b=10),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, traceorder="normal"),
            yaxis=dict(ticksuffix="玉", rangemode="tozero"),
            xaxis=dict(tickformat="%-m/%-d", hoverformat="%-m/%-d"),
            bargap=0.3,
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    @staticmethod
    def _backtest_pair(fig, x, bt, noodle, line_color, bar_color, base, prefix=""):
        """noodle の実績の棒と予測の線を足す。線は base の上に予測を積んだ高さに引く。"""
        pred, act = bt[f"{noodle}_予測"], bt[f"{noodle}_実績"]
        fig.add_trace(go.Bar(
            name=f"{prefix}実績", x=x, y=act, legendgroup=noodle,
            marker=dict(color=bar_color, opacity=0.45 if prefix else 1),
            hovertemplate=f"{prefix}実績 %{{y:.0f}}玉<extra></extra>",
        ))
        fig.add_trace(go.Scatter(
            name=f"{prefix}予測", x=x, y=base + pred, mode="lines+markers", legendgroup=noodle,
            line=dict(color=line_color, width=2), marker=dict(size=4),
            customdata=list(zip(pred, pred - act)),
            hovertemplate=f"{prefix}予測 %{{customdata[0]:.0f}}玉(%{{customdata[1]:+.0f}})<extra></extra>",
        ))
