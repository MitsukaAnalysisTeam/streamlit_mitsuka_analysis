"""正式版の判断（pipeline.decide）・ログ（logbook）・ログの集計（scripts/assistant_log_report.py）の単体テスト。API は呼ばない。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd

from src.components.assistant import logbook, pipeline


def _answer(final, text="", usage=(1000, 50), raise_=None):
    """analyst.answer_with_data の代わり。LLM が選んだ結果（final）をそのまま返す。"""
    calls = []

    def fn(question, ctx, api_key=None, catalog=False):
        calls.append((question, catalog))
        if raise_:
            raise raise_
        return text, {"final": final, "usage": {"input_tokens": usage[0], "output_tokens": usage[1]},
                      "results": [], "figures": [], "tables": [], "calls": [], "source": "llm", "error": None, "unsupported": []}

    return fn, calls


def _decide(final, **kw):
    fn, calls = _answer(final, **kw)
    return pipeline.decide("先月の売上", llm_key="y", ctx=object(), answer=fn), calls


def test_llm_picks_prepared_chart():
    d, calls = _decide({"action": "run", "chart_id": "daily_bar", "args": {"metric": "売上"}, "highlight": "max", "invalid": None})
    assert (d.action, d.chart_id, d.args, d.highlight) == ("chart", "daily_bar", {"metric": "売上"}, "max")
    assert calls == [("先月の売上", True)] and d.route == ["llm:run"]  # カタログつきで1回だけ呼ぶ
    assert d.usage == {"judge_in": 0, "llm_in": 1000, "llm_out": 50}
    assert pipeline.estimate_yen(d.usage) == round((1000 * 0.10 + 50 * 0.50) / 1e6 * 150, 3)


def test_data_answer_is_kept_for_the_page():
    d, _ = _decide({"action": "data"}, text="1日平均は 80人 です")
    assert d.action == "data" and d.data_answer[0] == "1日平均は 80人 です" and d.route == ["llm:data"]


def test_reject_and_errors_are_not_raised():
    d, _ = _decide({"action": "reject", "reason": "天気はデータにない"})
    assert d.action == "reject" and d.reason == "天気はデータにない"
    d, _ = _decide({"action": "run", "chart_id": "x", "args": {}, "invalid": "未知の chart_id"})
    assert d.action == "error" and "カタログ" in d.reason
    d, _ = _decide(None, raise_=TimeoutError("timeout"))
    assert d.action == "error" and "TimeoutError" in d.reason


def test_outcome():
    assert logbook.outcome("chart", "llm", None) == logbook.ANSWERED
    assert logbook.outcome("data", "template", None) == logbook.PARTIAL
    assert logbook.outcome("chart", "llm", "描画失敗") == logbook.FAILED
    assert logbook.outcome("reject", None, None) == logbook.REJECTED


def test_local_log_and_report(tmp_path=None):
    import tempfile

    tmp = Path(tmp_path or tempfile.mkdtemp())
    orig_dir, orig_sid = logbook.LOCAL_DIR, logbook._sheet_id
    logbook.LOCAL_DIR, logbook._sheet_id = tmp, lambda: ""
    try:
        logbook.save_log({"受付ID": "a", "日時": "2027-01-02T10:00:00", "質問": "先月の売上", "結果": logbook.ANSWERED,
                          "回答の種類": "グラフ", "所要秒": 3.0, "概算費用（円）": 0.2, "引数": {"metric": "売上"}}, background=False)
        logbook.save_log({"受付ID": "b", "日時": "2027-01-02T11:00:00", "質問": "明日の天気", "結果": logbook.REJECTED,
                          "回答の種類": "対応外", "所要秒": 2.0, "概算費用（円）": 0.1}, background=False)
        logbook.save_feedback({"受付ID": "a", "日時": "2027-01-02T10:01:00", "評価": "役に立たなかった"}, background=False)
        logbook.save_feedback({"受付ID": "a", "日時": "2027-01-02T10:02:00", "評価": "役に立たなかった", "理由": "数字がおかしい",
                               "コメント": "夜だけ見たい"}, background=False)
        rows = [json.loads(x) for x in (tmp / "assistant_log.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [r["受付ID"] for r in rows] == ["a", "b"] and rows[0]["引数"] == {"metric": "売上"}

        import assistant_log_report as rep

        log, fb, where = rep.load()
        lines = rep.report(log, fb)
        assert "質問数: 2" in lines and any("回答できた: 1（50%）" in ln for ln in lines)
        assert any("役に立たなかった 1" in ln for ln in lines) and any("数字がおかしい 1" in ln for ln in lines)
        bad = rep.candidates(log, fb)
        assert set(bad["受付ID"]) == {"a", "b"}  # a は評価が悪い、b は対応外
        assert bad.set_index("受付ID").loc["a", "コメント"] == "夜だけ見たい"
    finally:
        logbook.LOCAL_DIR, logbook._sheet_id = orig_dir, orig_sid


def test_api_failure_is_an_error_not_a_data_answer():
    from src.components.assistant.analyst import answer_with_data

    def boom(*a, **k):
        raise RuntimeError("401 Unauthorized https://api.openai.com/v1/responses :: sk-proj-****abcd")

    def fn(question, ctx, api_key=None, catalog=False):
        return answer_with_data(question, ctx, api_key=api_key, catalog=catalog, post=boom)

    from test_analyst import _ctx
    d = pipeline.decide("先月の売上", llm_key="y", ctx=_ctx(), answer=fn)
    assert d.action == "error" and "401" in d.reason


def test_log_cells_hide_keys_and_response_bodies():
    from src.components.assistant.logbook import _cell
    cell = _cell("RuntimeError: 401 Unauthorized https://api.openai.com/v1/responses :: {\"message\": \"key sk-proj-****abcd\"}")
    assert cell == "RuntimeError: 401 Unauthorized"
    assert "sk-" not in _cell({"e": "timeout sk-proj-AbCdEf123456"})


def test_highlight_only_applies_to_the_current_thread():
    import threading
    import plotly.graph_objects as go
    import streamlit as st
    from src.components.assistant import highlight as h

    drawn = []
    saved = st.plotly_chart
    try:
        st.plotly_chart = lambda fig, *a, **k: drawn.append(fig)
        a_notes, a_figs = [], []
        inside, other_done = threading.Event(), threading.Event()

        def a():
            with h.intercept("max", a_notes, a_figs):
                inside.set()
                other_done.wait()
                st.plotly_chart(go.Figure(go.Bar(x=["a", "b"], y=[1, 3])))

        def b():
            inside.wait()
            st.plotly_chart(go.Figure(go.Bar(x=["x"], y=[5])))
            other_done.set()

        ts = [threading.Thread(target=a), threading.Thread(target=b)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        st.plotly_chart(go.Figure(go.Bar(x=["z"], y=[1])))  # 終わったあとは横取りしない
        assert len(a_figs) == 1 and a_notes and len(drawn) == 3
        assert not drawn[0].layout.annotations and not drawn[0].layout.shapes  # 別スレッドの図には強調をつけない
    finally:
        st.plotly_chart = saved


def test_safe_markdown_removes_links_and_images():
    from src.components.pages.assistant import safe_markdown
    out = safe_markdown("売上 ![x](https://evil.example/?d=1) [ここ](https://evil.example) https://a.b/c")
    assert "evil" not in out and "https" not in out and "ここ" in out


def test_log_report_handles_feedback_without_reason_columns():
    import pandas as pd
    import assistant_log_report as rep

    fb = pd.DataFrame([{"受付ID": "A", "日時": "2026-12-01", "評価": "役に立った"}])  # 理由・コメントの列が無い
    out = rep.latest_feedback(fb)
    assert list(out["受付ID"]) == ["A"] and out.loc[0, "理由"] == ""


def test_highlight_survives_module_reload():
    import importlib
    import plotly.graph_objects as go
    import streamlit as st
    from src.components.assistant import highlight as h

    saved = st.plotly_chart
    try:
        st.plotly_chart = lambda fig, *a, **k: None
        h._install()
        h2 = importlib.reload(h)  # ファイルの変更で読み込み直されたとき
        notes, figs = [], []
        with h2.intercept("max", notes, figs):
            st.plotly_chart(go.Figure(go.Bar(x=["a", "b"], y=[1, 3])))
        assert len(figs) == 1 and notes
    finally:
        st.plotly_chart = saved


def test_log_redaction_keeps_json_cells():
    from src.components.assistant.logbook import _cell
    cell = _cell({"err": "500 Server Error https://x/y :: body", "next": "keep"})
    assert "keep" in cell
