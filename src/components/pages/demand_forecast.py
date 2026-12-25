"""
麺の需要予測ページ。この先 N 営業日で、3種の麺がそれぞれ何玉要るかを出す。
下の「発注」では、今の在庫と納品日から、180玉単位のおすすめ発注玉数を出す。
いちばん下の「予測の当たり具合」では、過去の予測と実際に使った玉数を並べる。
"""
import pandas as pd
import streamlit as st

from src.components.charts.demand_forecast.DemandForecastCharts import DemandForecastCharts, date_label
from src.components.utils.demand_forecast.DemandForecastUtils import (
    FORECAST_HORIZON_BD, NOODLES, ORDER_LOTS, TOTAL, accuracy, backtest, business_today, load_actuals,
    load_checks, load_forecast, load_history, period_total, recommend_order, stale_forecast_days, upcoming,
)

DEFAULT_DAYS = 3
DELIVERY_LEAD_DAYS = 3  # 製造の前日準備・製造と梱包・配送で1日ずつ
DEFAULT_BACKTEST_LEAD = 3  # 発注は納品の3日前に決めるので、3営業日前の予測の当たり具合を最初に見せる
NOTE = "※ あくまで予想です。限定メニューや賄いで、必要な麺の量は変わります。賄いの分は含みません。"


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

    stale = stale_forecast_days(df, today)
    if stale > 0:
        st.warning(f"予測が {updated} から更新されていません（{stale}日遅れ）。毎日の自動実行を確認してください。")

    checks = load_checks()
    if not checks.empty:
        with st.expander(f"⚠️ 入力データの確認事項（{len(checks)}件）"):
            st.markdown("\n".join(f"- **{r['種類']}**: {r.get('内容', '')}" for _, r in checks.iterrows()))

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
    cards += [("3種の合計", f"{total['合計']}", "玉")]
    st.html(_cards_html(cards))

    DemandForecastCharts().plot_daily_noodles(df, start_index, days)
    st.caption(NOTE)

    _order_section(df, today)
    _accuracy_section()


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


def _accuracy_section():
    st.write("#### 予測の当たり具合")
    history, actuals = load_history(), load_actuals()
    if history.empty or actuals.empty:
        st.info("過去の予測か販売実績がまだありません。")
        return

    col_lead, col_noodle = st.columns([1, 2])
    with col_lead:
        lead = st.selectbox("いつ出した予測か", range(1, FORECAST_HORIZON_BD + 1),
                            index=DEFAULT_BACKTEST_LEAD - 1, format_func=lambda k: f"{k}営業日前",
                            help="対象日の何営業日前に出した予測と比べるか。発注に使うのは3営業日前くらいの予測")
    with col_noodle:
        noodle = st.radio("麺", [TOTAL, *NOODLES], horizontal=True)

    bt = backtest(history, actuals, lead)
    if bt.empty:
        st.info("比べられる日がまだありません。")
        return
    st.caption(f"{date_label(bt['target_date'].min())} 〜 {date_label(bt['target_date'].max())}"
               f"({len(bt)}営業日)。販売実績は {date_label(actuals['target_date'].max())} までです。")

    acc = accuracy(bt)
    cards = [(f"{n}のずれ", f"{acc[n]['wape'] * 100:.0f}", "%", _bias_text(acc[n]["bias"]))
             for n in [*NOODLES, TOTAL]]
    st.html(_cards_html(cards))

    DemandForecastCharts().plot_backtest(bt, noodle)
    if noodle == TOTAL:
        st.caption("予測の線も棒と同じく、細麺 → 中太麺 → 平打ち麺 の順に積み上げた高さに引いています。"
                   "いちばん上の線が3種の合計の予測です。")
    st.caption(
        "※ ずれ = 1日ごとの「予測 − 実績」の大きさを足して、実績の合計で割ったもの。"
        "実績は商品別の販売数から出した玉数で、賄いは入っていません。臨時休業の日は除いています。"
        "2026/8/1〜10/29 の予測は後から作り直したもので、天気は実測を使っているため、実際より当たりやすく出ています。"
    )


def _bias_text(bias: float) -> str:
    """予測の合計と実績の合計の差を「予測が多め/少なめ」の言葉にする。"""
    if abs(bias) < 0.005:
        return "合計はほぼぴったり"
    return f"合計は予測が{abs(bias) * 100:.0f}%{'多め' if bias > 0 else '少なめ'}"


def _cards_html(cards) -> str:
    """
    期間の合計を数字のカードで並べる。st.columns はスマホの幅で1列に縦積みになり場所を取るので、
    幅が狭いときは2列、広いときは4列になるグリッドを自前で組む。
    """
    items = "".join(
        f'<div class="df-card"><div class="df-k">{label}</div>'
        f'<div class="df-v">{value}<span>{unit}</span></div>'
        + (f'<div class="df-s">{rest[0]}</div>' if rest else "")
        + '</div>'
        for label, value, unit, *rest in cards
    )
    return f"""
<style>
  .df-cards {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 4px 0 8px; }}
  .df-card {{ background: #F0F0F0; border-radius: 8px; padding: 10px 12px; }}
  .df-k {{ font-size: 0.85rem; color: #555; }}
  .df-v {{ font-size: 1.8rem; font-weight: 600; line-height: 1.2; }}
  .df-v span {{ font-size: 0.9rem; font-weight: 400; margin-left: 2px; }}
  .df-s {{ font-size: 0.75rem; color: #555; margin-top: 2px; }}
  @media (max-width: 640px) {{
    .df-cards {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .df-v {{ font-size: 1.5rem; }}
  }}
</style>
<div class="df-cards">{items}</div>
"""
