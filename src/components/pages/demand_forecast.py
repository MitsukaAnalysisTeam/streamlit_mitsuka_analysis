"""
麺の需要予測ページ。この先 N 営業日で、3種の麺がそれぞれ何玉要るかを出す。
"""
import pandas as pd
import streamlit as st

from src.components.charts.demand_forecast.DemandForecastCharts import DemandForecastCharts, date_label
from src.components.utils.demand_forecast.DemandForecastUtils import (
    NOODLES, load_forecast, period_total, upcoming,
)

DEFAULT_DAYS = 3
NOTE = "※ あくまで予想です。限定メニューや賄いで、必要な麺の量は変わります。賄いの分は含みません。"


def show():
    df = upcoming(load_forecast(), pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None))
    if df.empty:
        st.info("予測がまだありません。")
        return

    labels = [date_label(d) for d in df["target_date"]]
    col_start, col_days = st.columns([1, 2])
    with col_start:
        start_index = st.selectbox("いつから", range(len(df)), format_func=lambda i: labels[i])
    max_days = len(df) - start_index
    with col_days:
        if max_days > 1:
            days = st.slider("何営業日分", 1, max_days, min(DEFAULT_DAYS, max_days))
        else:
            days = 1
    end_index = start_index + days - 1
    st.caption(f"{labels[start_index]} 〜 {labels[end_index]}({days}営業日)")

    total = period_total(df, start_index, days)
    cards = [(n, f"{total[n]}", "玉") for n in NOODLES]
    cards += [("合計", f"{total['合計']}", "玉"), ("予想杯数", f"{total['杯数']}", "杯")]
    st.html(_cards_html(cards))

    DemandForecastCharts().plot_daily_noodles(df, start_index, days)
    st.caption(NOTE)


def _cards_html(cards) -> str:
    """
    期間の合計を数字のカードで並べる。st.columns はスマホの幅で1列に縦積みになり場所を取るので、
    幅が狭いときは2列、広いときは5列になるグリッドを自前で組む。
    """
    items = "".join(
        f'<div class="df-card"><div class="df-k">{label}</div>'
        f'<div class="df-v">{value}<span>{unit}</span></div></div>'
        for label, value, unit in cards
    )
    return f"""
<style>
  .df-cards {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; margin: 4px 0 8px; }}
  .df-card {{ background: #F0F0F0; border-radius: 8px; padding: 10px 12px; }}
  .df-k {{ font-size: 0.85rem; color: #555; }}
  .df-v {{ font-size: 1.8rem; font-weight: 600; line-height: 1.2; }}
  .df-v span {{ font-size: 0.9rem; font-weight: 400; margin-left: 2px; }}
  @media (max-width: 640px) {{
    .df-cards {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .df-v {{ font-size: 1.5rem; }}
  }}
</style>
<div class="df-cards">{items}</div>
"""
