"""「AIに聞く」の画面。判断役（Jev）が振り分け、自信がないときは LLM（GPT-6 Luna）に回す。
描画したグラフは、数値を照合したうえで自然言語の回答も添える。

ベンチマークのコードを流用しているため、本実装で src/components/assistant/ に移す。
"""
import os
import sys
import time
from pathlib import Path

import pandas as pd
import streamlit as st

_BENCH = Path(__file__).resolve().parents[3] / "benchmarks" / "nl_chart"
if str(_BENCH) not in sys.path:
    sys.path.insert(0, str(_BENCH))

import common as c  # noqa: E402
from adapters.http_judges import JevAdapter  # noqa: E402
from src.components.assistant.catalog import CATALOG, NONE_OF_THESE  # noqa: E402
from src.components.assistant.analyst import answer_with_data  # noqa: E402
from src.components.assistant.data_tools import DataContext, make_hourly_loader, make_menu_loader, make_order_loader  # noqa: E402
from src.components.assistant.fallback import ask_llm, get_openai_key  # noqa: E402
from src.components.assistant.router import needs_data_route  # noqa: E402
from src.components.assistant.narrate import figure_facts, narrate  # noqa: E402
from src.components.assistant.period import parse_compare_shift, parse_period  # noqa: E402

EXAMPLES = [
    "先月のランチの売上を円グラフで",
    "深夜のラーメンで何が一番売れてる？",
    "売上見せて",
    "明日の天気は？",
    "ビールの平均杯数の月別推移",
    "今年って去年よりお客さん来てる？",
]

ACTION_LABEL = {
    "run": ("✅ そのまま実行", "success"),
    "ask_back": ("🤔 自信は中程度ですが、最も可能性の高い解釈で実行します（聞き返しはしません）", "warning"),
    "reject": ("🚫 対応外", "error"),
    "fallback": ("🤖 Jev に自信がないので LLM に回します", "info"),
}


def _api_key() -> str:
    c.load_env()
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        try:
            key = st.secrets.get("TYPESAFE_API_KEY")
        except Exception:
            key = None
    return key or ""


def _chart_name(chart_id: str) -> str:
    return f"{chart_id}（{CATALOG[chart_id].description}）" if chart_id in CATALOG else str(chart_id)


@st.cache_data(show_spinner="Jev に聞いています…", ttl=3600)
def _ask_jev(question: str, model: str, with_none: bool, with_fit: bool, key: str):
    """同じ質問は 1 時間キャッシュする（スライダーを動かすたびに API を呼ばないため）。"""
    t0 = time.time()
    res = JevAdapter(model, api_key=key, with_fit=with_fit).call({"question": question, "previous_request": None}, with_none=with_none, seed=None)
    return res, time.time() - t0


@st.cache_data(show_spinner="LLM に聞いています…", ttl=3600)
def _ask_llm(question: str, key: str):
    t0 = time.time()
    pred, usage = ask_llm(question, None, api_key=key)
    return pred, usage, time.time() - t0


@st.cache_data(show_spinner="データを集計して答えを作っています…", ttl=3600)
def _answer_with_data(question: str, key: str, _df_dic: dict):  # _ 付きの引数はキャッシュのキーに使わない
    ctx = DataContext(_df_dic, menu_loader=make_menu_loader(), hourly_loader=make_hourly_loader(),
                      order_loader=make_order_loader())
    return answer_with_data(question, ctx, api_key=key)


def _show_data_answer(question: str, key: str):
    """用意されたグラフでは描けない質問に、データを取得しながら答える（必要ならグラフも描く）。"""
    from src.components.assistant.renderers import _analytics

    an = _analytics()

    with st.spinner("データを読み込んでいます（初回は 20 秒ほどかかります）…"):
        df_dic = an.dailyReportAnalysisUtils.df_dic
    text, info = _answer_with_data(question, key, df_dic)
    st.markdown("#### 💬 回答")
    st.write(text)
    if info["source"] == "template":
        why = info["error"] or (f"文中の数値が集計結果と一致しなかったため（{', '.join(info['unsupported'])}）" if info["unsupported"] else "")
        st.caption("集計結果をそのまま表示しています" + (f"：{why}" if why else ""))
    for i, fig in enumerate(info["figures"]):
        st.plotly_chart(fig, width="stretch", key=f"data_fig_{i}")
    for i, (title, table) in enumerate(info.get("tables", [])):
        st.markdown(f"##### {title}")
        st.dataframe(table, hide_index=True, width="stretch")
        st.download_button("CSV をダウンロード", table.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{title}.csv", mime="text/csv", key=f"data_table_{i}")
    with st.expander("取得したデータ（LLM が呼んだ集計）"):
        for call, result in zip(info["calls"], info["results"]):
            st.write(f"**{call['tool']}** `{call['args']}`")
            st.write("\n".join(f"- {ln}" for ln in result.get("lines", [])) or result.get("error", ""))
        st.caption(f"入力 {info['usage']['input_tokens']} / 出力 {info['usage']['output_tokens']} トークン（合計）")


@st.cache_data(show_spinner=False, ttl=3600)
def _narrate(question: str, facts: tuple, notes: tuple, key: str):
    return narrate(question, list(facts), list(notes), api_key=key)


def _draw(chart_id, args, highlight, question, with_text, key):
    """グラフを描き、自然言語の回答を（グラフの上に）添える。"""
    st.write(f"**{_chart_name(chart_id)}**")
    st.json({"args": args, "highlight": highlight})
    period = _manual_period(None) or parse_period(question)
    answer_box = st.container()
    figs: list = []
    with st.spinner("グラフを作っています（初回はデータの読み込みで 20 秒ほどかかります）…"):
        from src.components.assistant.renderers import render

        notes = render(chart_id, args, period, highlight, parse_compare_shift(question), figs)
    for n in notes:
        st.caption("・" + n)
    if with_text and key:
        facts = figure_facts(figs)
        text, info = _narrate(question, tuple(facts), tuple(notes), key)
        with answer_box:
            st.markdown("#### 💬 回答")
            st.write(text)
            if info["source"] == "template":
                why = info["error"] or (f"文中の数値が事実と一致しなかったため（{', '.join(info['unsupported'])}）" if info["unsupported"] else "")
                st.caption("定型文で表示しています" + (f"：{why}" if why else ""))
            with st.expander("回答の元にした数値"):
                st.write("\n".join(f"- {f}" for f in facts) or "（取り出せませんでした）")


def _manual_period(month_list):
    """手動で期間を指定したときの Period。指定しなければ None。"""
    from src.components.assistant.period import Period

    if not st.session_state.get("assistant_manual_period"):
        return None
    ms, me = st.session_state.get("assistant_ms"), st.session_state.get("assistant_me")
    if not ms or not me:
        return None
    a = tuple(int(x) for x in ms.split("_"))
    b = tuple(int(x) for x in me.split("_"))
    if a > b:
        a, b = b, a
    return Period(a, b, "手動で指定")


def show():
    st.caption("質問を入れると、Jev がどのグラフ・どの設定だと判断したか、その自信（confidence）と、振り分け結果を表示します。")

    key = _api_key()
    openai_key = get_openai_key()
    if not key:
        st.error("`.env` に `TYPESAFE_API_KEY` がありません（`.env.example` を参照）。")
        return

    with st.sidebar.expander("デモの設定", expanded=False):
        model = st.selectbox("Jev のバージョン", ["jev-latest", "jev-preview"])
        with_none = st.checkbox("「どれも当てはまらない」の選択肢を足す", value=False)
        include_hl = st.checkbox("強調の自信も判定に含める", value=True)
        t_reject = st.slider("対応外にする（答えられる確率がこれ未満）", 0.0, 1.0, 0.2, 0.05)
        t_llm = st.slider("LLM に回す（最も低い自信がこれ未満）", 0.0, 1.0, 0.5, 0.05)
        t_run = st.slider("そのまま実行する（最も低い自信がこれ以上）", 0.0, 1.0, 0.8, 0.05)
        with_fit = st.checkbox("選んだグラフが質問に使えるかも Jev に確認する", value=True)
        t_fit = st.slider("LLM に回す（使えるかの確率がこれ未満）", 0.0, 1.0, 0.5, 0.05, disabled=not with_fit)
        use_llm = st.checkbox("自信がないときは LLM に回す", value=True)
        with_text = st.checkbox("グラフに自然言語の回答を添える", value=True)
        show_reference = st.checkbox("LLM を使わないとき、Jev の第一候補を参考に描画してみる", value=True, disabled=use_llm)
        st.checkbox("期間を手動で指定する（質問からの読み取りを使わない）", key="assistant_manual_period")
        if st.session_state.get("assistant_manual_period"):
            from src.components.assistant.renderers import _analytics

            _an = _analytics()

            months = _an.dailyReportAnalysisUtils.get_month_list()[::-1]
            st.selectbox("開始月", months, key="assistant_ms")
            st.selectbox("終了月", months, key="assistant_me")

    st.write("例:")
    cols = st.columns(3)
    for i, ex in enumerate(EXAMPLES):
        if cols[i % 3].button(ex, key=f"ex{i}", width="stretch"):
            st.session_state["assistant_q"] = ex
    question = st.text_input("質問", key="assistant_q", placeholder="例: 先月のランチの売上を円グラフで")

    if not question.strip():
        return

    try:
        res, latency = _ask_jev(question.strip(), model, with_none, with_fit, key)
    except Exception as e:  # noqa: BLE001
        st.error(f"Jev の呼び出しに失敗しました: {e}")
        return

    pred = c.assemble_judge_prediction(c.parse_jev_response(res["raw"]))
    action = c.route(pred, t_reject=t_reject, t_llm=t_llm, t_run=t_run, include_highlight=include_hl,
                     t_fit=t_fit if with_fit else None)
    forced = False
    if use_llm and action in ("run", "ask_back") and needs_data_route(question):
        action, forced = "fallback", True  # 差・比較・1日平均を聞く質問は、グラフ1つでは答えられないので LLM に回す
    label, kind = ACTION_LABEL[action]
    if forced:
        label = "🤖 集計が必要な質問なので LLM に回します"
    llm_pred = None
    if action == "fallback" and use_llm:
        if not openai_key:
            st.warning("`.env` に `OPENAI_API_KEY` がないので、LLM は呼べません。")
        else:
            try:
                llm_pred, llm_usage, llm_latency = _ask_llm(question.strip(), openai_key)
            except Exception as e:  # noqa: BLE001
                st.error(f"LLM の呼び出しに失敗しました: {e}")
    if llm_pred is None:
        getattr(st, kind)(f"**{label}**")
    else:
        st.info(f"**{label}** → GPT-6 Luna が答えました（{llm_latency:.2f} 秒 / 入力 {llm_usage.get('input_tokens', '?')} トークン）")

    if forced:
        st.caption("理由: 期間どうしの比較や1日平均を聞く質問なので、データを集計して答えます。")
    if action == "fallback" and with_fit and not forced and pred.fit is not None and pred.fit < t_fit:
        st.caption(f"理由: 選んだグラフ（{pred.chart_id}）がこの質問に使えるかの確率が {pred.fit:.2f} で、{t_fit:.2f} 未満です。")
    st.caption(f"応答 {latency:.2f} 秒 / 入力 {res['usage'].get('input_tokens', '?')} トークン")

    if llm_pred is not None:
        # LLM の答えを最終結果にする。出力はカタログで検証済み（invalid なら描かない）
        if llm_pred.invalid:
            st.warning(f"LLM の出力がカタログに収まりませんでした: {llm_pred.invalid}")
        elif llm_pred.action == "data":
            st.subheader("データを集計して回答（LLM の判断）")
            _show_data_answer(question.strip(), openai_key)
        elif llm_pred.action == "reject":
            st.subheader("対応外")
            st.write(llm_pred.reason or "この質問には、グラフでは答えられないと判断しました。")
        else:
            st.subheader("実行するグラフ（LLM の判断）")
            _draw(llm_pred.chart_id, llm_pred.args, llm_pred.highlight, question, with_text, openai_key)
    else:
        if action == "reject":
            st.write("この質問には、グラフでは答えられないと判断しました。")

        drawable = pred.chart_id in CATALOG and not pred.invalid
        if drawable and (action in ("run", "ask_back") or (show_reference and action == "fallback")):
            st.subheader("実行するグラフ" if action in ("run", "ask_back") else "参考: Jev の第一候補を描画してみた（本番では描画しない）")
            _draw(pred.chart_id, pred.args, pred.highlight, question, with_text and action != "fallback", openai_key)
        elif action == "fallback" and pred.invalid:
            st.warning(f"カタログに収まらない出力: {pred.invalid}")

    st.subheader("Jev の判断の中身")
    rows = [{"項目": "答えられる確率", "答え": "", "自信": pred.answerable}]
    rows.append({"項目": "グラフ", "答え": pred.chart_id, "自信": pred.chart_conf})
    if pred.fit is not None:
        rows.append({"項目": "選んだグラフが質問に使えるか", "答え": "", "自信": pred.fit})
    for name, conf in pred.arg_confs.items():
        rows.append({"項目": f"引数: {name}", "答え": pred.args.get(name), "自信": conf})
    rows.append({"項目": "強調", "答え": pred.highlight, "自信": pred.highlight_conf})
    df = pd.DataFrame(rows)
    st.dataframe(df, hide_index=True, width="stretch",
                 column_config={"自信": st.column_config.ProgressColumn("自信", min_value=0.0, max_value=1.0, format="%.2f")})

    if pred.chart_probs:
        top = sorted(pred.chart_probs.items(), key=lambda kv: kv[1], reverse=True)[:5]
        st.write("グラフ候補の確率（上位 5 件）")
        st.bar_chart(pd.DataFrame({"確率": [v for _, v in top]}, index=[k for k, _ in top]))

    with st.expander("Jev の生の応答"):
        st.json(res["raw"])
