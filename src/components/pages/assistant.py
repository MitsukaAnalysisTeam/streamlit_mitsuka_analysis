"""「AIに質問する」の画面（正式版）。

- 質問1つに、グラフか集計で答える一問一答。会話ではないので、前の質問や回答は引き継がない（画面でもそう伝える）
- 利用者には、どのモデルが答えたかを見せない（中の経路はログにだけ残す）
- 質問ごとに利用ログを、評価（役に立ったか）は別の行で残す（logbook.py）

答え方の判断（と集計の回答）は pipeline.decide、用意されたグラフは renderers.render と narrate。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List

import pandas as pd
import streamlit as st

from src.components.assistant import logbook
from src.components.assistant.pipeline import decide, estimate_yen

EXAMPLES: Dict[str, List[str]] = {
    "売上・客数": ["先月の売上を日ごとに見たい", "今年と去年で1日平均の客数は何人違う？", "客単価の月ごとの推移"],
    "時間・曜日": ["何曜日が一番売れてる？", "先月は何時台が混んでいた？", "今週の営業中の隙間時間を知りたい"],
    "メニュー": ["深夜のラーメンで何が一番売れてる？", "先月のランチの内訳を円グラフで", "ビールの平均杯数の月別推移"],
    "シフト・仕入れ": ["来月の客数と、麺・一品・ドリンクの注文の見込みを知りたい", "曜日ごとの客数と注文の目安を出して"],
}

TIPS = """
**うまく答えてもらうコツ**
- 期間を入れる（例: 先月、2025年の夏、去年の12月）。入れないときは、いちばん新しい月で答えます
- 見たいものをはっきり書く（例: 売上 / 客数 / 客単価、ラーメン / ランチ / アルコール、昼 / 夜 / 深夜）
- 比べたいときは、比べる2つを書く（例: 今年と去年、夏と冬）

**答えられないこと**
- お店のデータに無いこと（天気、イベントの影響、原価・利益、従業員、他のお店）
- 将来の値の予測。「見込み」「目安」は、直近3カ月と過去12カ月の実績の平均（基準値）で答えます
- 前の回答を受けた続きの質問（「じゃあ夜は？」など）。条件をすべて入れて質問し直してください
"""

REJECT_HELP = "お店のデータ（売上・客数・客単価、時間別・曜日別、ラーメン・ランチ・アルコールのメニュー）で答えられる質問にしてみてください。"

_TEXT = "assistant_question"
_RESULT = "assistant_result"
_HISTORY = "assistant_asked_at"

MAX_CHARS = 300  # 質問の長さの上限（長い文で1問の費用が膨らまないように）
# 質問の回数の上限（費用を膨らませないため）。1人（ブラウザのセッション）ごとと、アプリ全体の両方で見る
PER_SESSION, PER_APP, WINDOW_SEC = 5, 30, 60
_app_asked: Deque[float] = deque()
_app_lock = threading.Lock()


def _too_many_requests() -> bool:
    """直近 WINDOW_SEC 秒の質問が上限に達していれば True。達していなければ、今回の分を数えて False。"""
    now = time.time()
    mine = [t for t in st.session_state.get(_HISTORY, []) if now - t < WINDOW_SEC]
    with _app_lock:
        while _app_asked and now - _app_asked[0] >= WINDOW_SEC:
            _app_asked.popleft()
        if len(mine) >= PER_SESSION or len(_app_asked) >= PER_APP:
            st.session_state[_HISTORY] = mine
            return True
        _app_asked.append(now)
    st.session_state[_HISTORY] = mine + [now]
    return False


_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


def safe_markdown(text: str) -> str:
    """回答文・質問文から、画像・リンク・URL を外す（外部への読み込みやリンクを出さない。答えにリンクは要らない）。"""
    text = _MD_IMAGE.sub("", text or "")
    text = _MD_LINK.sub(r"\1", text)
    return _URL.sub("（リンクは省略）", text)


# ---------------------------------------------------------------- 入力


def _use_example(key: str) -> None:
    picked = st.session_state.get(key)
    if picked:
        st.session_state[_TEXT] = picked
        st.session_state[key] = None  # 同じ例をもう一度選べるように


def _reset(keep_question: bool) -> None:
    result = st.session_state.pop(_RESULT, None)
    st.session_state[_TEXT] = result["question"] if (keep_question and result) else ""


def _input_area() -> None:
    with st.expander("質問の例（押すと質問欄に入ります）", expanded=_RESULT not in st.session_state):
        for i, (group, examples) in enumerate(EXAMPLES.items()):
            st.pills(group, examples, key=f"assistant_ex_{i}", on_change=_use_example, args=(f"assistant_ex_{i}",))
    with st.form("assistant_form", border=False):
        st.text_area("質問", key=_TEXT, height=90, max_chars=MAX_CHARS, placeholder="例: 先月のランチの売上を円グラフで",
                     help="1回の質問で、1つのことを聞いてください。前の質問は引き継ぎません。")
        cols = st.columns([1, 3])
        submitted = cols[0].form_submit_button("質問する", type="primary", width="stretch")
        cols[1].caption("答えが出るまで10秒ほどかかります（その日の最初の質問は、データの読み込みで30秒ほど）")
    with st.expander("うまく答えてもらうコツ・答えられないこと"):
        st.markdown(TIPS)
    if submitted:
        question = (st.session_state.get(_TEXT) or "").strip()[:MAX_CHARS]
        if not question:
            st.warning("質問を入力してください。")
            return
        if _too_many_requests():
            st.warning(f"短い時間に質問が集中しています。{WINDOW_SEC}秒ほど待ってから、もう一度質問してください。")
            return
        t0 = time.time()
        with st.spinner("質問を読み取って、答えを考えています…"):
            d = decide(question)
        st.session_state[_RESULT] = {"id": logbook.new_request_id(), "at": logbook.now(), "question": question, "t0": t0,
                                     "decision": d, "logged": False, "feedback_sent": set()}


# ---------------------------------------------------------------- 回答


def _show_chart(r: Dict[str, Any]) -> Dict[str, Any]:
    """用意されたグラフを描き、その上に文章を添える。ログに入れる情報を返す。"""
    from src.components.assistant.narrate import figure_facts, narrate
    from src.components.assistant.period import parse_compare_shift, parse_period
    from src.components.assistant.renderers import render

    d = r["decision"]
    text_box = st.container()
    figs: list = []
    errors: list = []
    with st.spinner("グラフを作っています…"):
        notes = render(d.chart_id, d.args, parse_period(r["question"]), d.highlight, parse_compare_shift(r["question"]), figs, errors)
    if notes:
        st.caption("　".join("・" + n for n in notes))
    facts = figure_facts(figs)
    if "text" not in r:  # 文章は最初の1回だけ作る（評価ボタンなどで画面が描き直されても作り直さない）
        with text_box, st.spinner("答えをまとめています…"):
            r["text"], r["text_info"] = narrate(r["question"], facts, notes)
        r["notes"], r["errors"] = notes, errors
    with text_box:
        st.markdown(safe_markdown(r["text"]))
        if r["text_info"]["source"] == "template" and facts:
            st.caption("文章をうまくまとめられなかったため、グラフから読み取った数値をそのまま表示しています。")
    if facts:
        with st.expander("この回答のもとにした数値"):
            st.markdown("\n".join(f"- {f}" for f in facts))
    info = r["text_info"]
    return {"text": r["text"], "source": info["source"], "usage": info.get("usage") or {}, "unsupported": info["unsupported"],
            "notes": r["notes"], "error": "; ".join(r["errors"]) or None, "tools": []}


def _blank_missing(table: pd.DataFrame) -> pd.DataFrame:
    """値の無いセル（構成比を出さない「客数」の行など）を、None ではなく空欄に見せる。"""
    return table.astype(object).where(table.notna(), "")


def _show_data(r: Dict[str, Any]) -> Dict[str, Any]:
    """データを集計した答え（文章・グラフ・表）を出す。ログに入れる情報を返す。"""
    if "text" not in r:  # 答え方を決めたときに、集計と文章はできている
        r["text"], r["text_info"] = r["decision"].data_answer
    info = r["text_info"]
    st.markdown(safe_markdown(r["text"]))
    if info["source"] == "template" and info["results"]:
        st.caption("文章をうまくまとめられなかったため、集計した数値をそのまま表示しています。")
    for i, fig in enumerate(info["figures"]):
        st.plotly_chart(fig, width="stretch", key=f"assistant_fig_{i}")
    for i, (title, table) in enumerate(info.get("tables", [])):
        st.markdown(f"**{title}**")
        # 値の無いセル（構成比を出さない「客数」の行など）は、None ではなく空欄に見せる
        st.dataframe(_blank_missing(table), hide_index=True, width="stretch")
        st.download_button("この表を CSV でダウンロード", table.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{title}.csv", mime="text/csv", key=f"assistant_csv_{i}")
    lines = [ln for res in info["results"] for ln in res.get("lines", [])]
    if lines:
        with st.expander("この回答のもとにした集計"):
            st.markdown("\n".join(f"- {ln}" for ln in lines))
    fatal = info["error"] if not info["results"] else None  # 集計できていれば、文章が定型文でも「一部」とする
    return {"text": r["text"], "source": info["source"], "usage": {}, "unsupported": info["unsupported"],
            "notes": [], "error": fatal, "tools": [{"tool": cl["tool"], "args": cl["args"]} for cl in info["calls"]]}


def _log(r: Dict[str, Any], shown: Dict[str, Any]) -> None:
    d = r["decision"]
    usage = dict(d.usage)
    usage["llm_in"] += shown["usage"].get("input_tokens") or 0
    usage["llm_out"] += shown["usage"].get("output_tokens") or 0
    r["outcome"] = logbook.outcome(d.action, shown["source"], shown["error"])
    logbook.save_log({
        "受付ID": r["id"], "日時": r["at"], "質問": r["question"], "結果": r["outcome"],
        "回答の種類": {"chart": "グラフ", "data": "集計", "reject": "対応外", "error": "エラー"}[d.action],
        "回答文": shown["text"], "文章の出どころ": shown["source"], "グラフ": d.chart_id, "引数": d.args or None,
        "強調": d.highlight, "呼んだ集計": shown["tools"] or None, "期間の解釈": shown["notes"] or None,
        "対応外・エラーの理由": shown["error"] or d.reason, "照合に落ちた数値": shown["unsupported"] or None,
        "中の経路": " → ".join(d.route), "所要秒": round(time.time() - r["t0"], 1), "判断の秒": d.seconds, "判断役の入力トークン": usage["judge_in"],
        "LLMの入力トークン": usage["llm_in"], "LLMの出力トークン": usage["llm_out"], "概算費用（円）": estimate_yen(usage),
    })


def _feedback(r: Dict[str, Any]) -> None:
    st.markdown("**この回答は役に立ちましたか？**")
    rating = st.feedback("thumbs", key=f"assistant_fb_{r['id']}")
    if rating is None:
        st.caption("評価は、答え方の改善に使います。")
        return
    base = {"受付ID": r["id"], "質問": r["question"], "結果": r.get("outcome", "")}
    label = "役に立った" if rating == 1 else "役に立たなかった"
    if label not in r["feedback_sent"]:  # 押した時点で1行残す（理由を書かずに離れても評価は残る）
        logbook.save_feedback({**base, "日時": logbook.now(), "評価": label})
        r["feedback_sent"].add(label)
    if rating == 1:
        st.success("ありがとうございます。")
        return
    if "reason" in r["feedback_sent"]:
        st.success("理由も受け付けました。ありがとうございます。改善に使います。")
        return
    with st.form(f"assistant_reason_{r['id']}", border=True):
        reasons = st.pills("どこがよくなかったですか？（いくつでも）",
                           ["質問とずれている", "数字がおかしい", "グラフや表が見にくい", "答えが分かりにくい", "答えてほしかった", "その他"],
                           selection_mode="multi")
        comment = st.text_input("ひとこと（任意）", placeholder="例: 夜だけの数字が見たかった")
        if st.form_submit_button("送る"):
            logbook.save_feedback({**base, "日時": logbook.now(), "評価": label, "理由": "、".join(reasons or []), "コメント": comment})
            r["feedback_sent"].add("reason")
            st.rerun()


def _result_area() -> None:
    r = st.session_state.get(_RESULT)
    if not r:
        return
    d = r["decision"]
    st.divider()
    with st.container(border=True):
        st.caption("質問")
        st.markdown("> " + safe_markdown(r["question"]).replace("\n", "\n> "))
        if d.action == "chart":
            shown = _show_chart(r)
        elif d.action == "data":
            shown = _show_data(r)
        elif d.action == "reject":
            st.warning("この質問には、お店のデータでは答えられませんでした。")
            st.caption(REJECT_HELP)
            shown = {"text": "", "source": None, "usage": {}, "unsupported": [], "notes": [], "error": None, "tools": []}
        else:
            st.error("うまく答えられませんでした。少し時間をおいてもう一度試すか、質問の言い方を変えてみてください。")
            shown = {"text": "", "source": None, "usage": {}, "unsupported": [], "notes": [], "error": d.reason, "tools": []}
        if not r["logged"]:
            _log(r, shown)
            r["logged"] = True

    st.info("**この回答への追加の質問はできません。** 1回ずつ答える仕組みで、前の質問や回答は覚えていません。"
            "続けて聞きたいときは、期間や条件も含めて質問し直してください。", icon="🔁")
    cols = st.columns(2)
    cols[0].button("✏️ この質問を直して聞き直す", on_click=_reset, args=(True,), width="stretch")
    cols[1].button("🆕 新しい質問をする", on_click=_reset, args=(False,), width="stretch")
    st.write("")
    _feedback(r)


def show() -> None:
    st.caption("売上・客数・メニューについての質問に、グラフや集計で答えます。")
    st.info("**一問一答の機能です。** 質問ごとに新しく答えます。前の質問や回答は引き継がないので、"
            "「じゃあ夜は？」のような続きの質問はできません。", icon="💡")
    _input_area()
    _result_area()
