"""
麺の需要予測ページ。この先 N 営業日で、3種の麺がそれぞれ何玉要るかを出す。
下の「発注」では、今の在庫と納品日から、180玉単位のおすすめ発注玉数を出す。
"""
import pandas as pd
import streamlit as st

from src.components.charts.demand_forecast.DemandForecastCharts import DemandForecastCharts, date_label
from src.components.utils.demand_forecast.DemandForecastUtils import (
    FORECAST_HORIZON_BD, NOODLES, ORDER_LOTS, business_today, load_forecast, period_total, recommend_order,
    upcoming,
)

DEFAULT_DAYS = 3
DELIVERY_LEAD_DAYS = 3  # 製造の前日準備・製造と梱包・配送で1日ずつ
NOTE = "※ あくまで予想です。限定メニューや賄いで、必要な麺の量は変わります。賄いの分は含みません。"
CARDS_NOTE = (
    "玉数は、麺種ごとに期間の合計を出してから1玉単位に切り上げています。"
    "「3種の合計」はその3つを足した数です(例: 12.4玉と14.6玉 → 13 + 15 = 28玉)。"
    "「予想杯数」はラーメンの杯数です。麺の量は杯ごとに違う(小・大盛りなど)ので、玉数とは一致しません。"
)


def show():
    # 0時をまたいでも表示がずれないよう、5時までは前日の営業日として扱う
    today = business_today()
    df = upcoming(load_forecast(), today)
    if df.empty:
        st.info("予測がまだありません。")
        return

    updated = date_label(df["forecast_date"].max()) if df["forecast_date"].notna().any() else "不明"
    st.caption(
        f"予測は、予測を出した日の翌営業日から{FORECAST_HORIZON_BD}営業日先(約2週間)までです。"
        f"「いつから」を遅くすると、そのぶん選べる日数が減ります。最終更新: {updated}"
    )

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
    cards += [("3種の合計", f"{total['合計']}", "玉"), ("予想杯数", f"{total['杯数']}", "杯")]
    st.html(_cards_html(cards))
    st.caption(CARDS_NOTE)

    DemandForecastCharts().plot_daily_noodles(df, start_index, days)
    st.caption(NOTE)

    _order_section(df, today)


def _order_section(df: pd.DataFrame, today: pd.Timestamp):
    st.write("#### 発注")
    st.write("今の在庫")
    stock_cols = st.columns(3)
    stock = {
        n: col.number_input(n, min_value=0, value=0, step=1, key=f"stock_{n}",
                            help="今日の営業が終わったあとの残り玉数")
        for col, n in zip(stock_cols, NOODLES)
    }
    first, last = df["target_date"].min().date(), df["target_date"].max().date()
    default = min(max((today + pd.Timedelta(days=DELIVERY_LEAD_DAYS)).date(), first), last)
    delivery = st.date_input("納品日", value=default, min_value=first, max_value=last,
                             format="YYYY/MM/DD", help="注文から納品まで、ふつうは3日かかる")
    st.caption(f"納品日: {date_label(delivery)}")

    st.write("おすすめ発注玉数")
    lines = []
    for lot in ORDER_LOTS:
        order = recommend_order(df, stock, delivery, lot)
        lines.append(f"**{lot}玉**　" + " / ".join(f"{n} {order[n]}" for n in NOODLES))
    st.markdown("  \n".join(lines))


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
