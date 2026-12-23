"""正式版の判断（pipeline.decide）・ログ（logbook）・ログの集計（scripts/assistant_log_report.py）の単体テスト。API は呼ばない。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd

import common as c
from src.components.assistant import logbook, pipeline


class _Judge:
    """判断役の代わり。route() の結果を直接決められるよう、Prediction を差し替える。"""

    def __init__(self, pred):
        self.pred = pred

    def call(self, row, with_none, seed):
        return {"raw": {"answers": {}}, "usage": {"input_tokens": 100}}


def _decide(monkeypatch_pred, action, question="先月の売上", llm_pred=None):
    orig_assemble, orig_route = c.assemble_judge_prediction, c.route
    c.assemble_judge_prediction = lambda answers: monkeypatch_pred
    c.route = lambda pred, **kw: action
    calls = []

    def llm(q, prev, api_key=None):
        calls.append(q)
        return llm_pred, {"input_tokens": 1000, "output_tokens": 50}

    try:
        d = pipeline.decide(question, judge_key="x", llm_key="y", judge=_Judge(monkeypatch_pred), llm=llm)
    finally:
        c.assemble_judge_prediction, c.route = orig_assemble, orig_route
    return d, calls


def test_confident_judge_draws_chart_without_llm():
    pred = c.Prediction(chart_id="daily_bar", args={"metric": "売上"}, highlight="max")
    d, calls = _decide(pred, "run")
    assert (d.action, d.chart_id, d.args, d.highlight) == ("chart", "daily_bar", {"metric": "売上"}, "max")
    assert not calls and d.route == ["judge:run"] and d.usage == {"judge_in": 100, "llm_in": 0, "llm_out": 0}


def test_data_question_goes_to_llm_even_if_judge_is_confident():
    pred = c.Prediction(chart_id="daily_bar", args={"metric": "売上"})
    d, calls = _decide(pred, "run", question="今年と去年の差は？", llm_pred=c.Prediction(action="data"))
    assert d.action == "data" and calls and d.route == ["router:data", "judge:fallback", "llm:data"]
    assert d.usage["llm_in"] == 1000 and pipeline.estimate_yen(d.usage) == round((100 * 0.042 + 1000 * 0.10 + 50 * 0.50) / 1e6 * 150, 3)


def test_reject_and_errors_are_not_raised():
    d, _ = _decide(c.Prediction(), "fallback", llm_pred=c.Prediction(action="reject", reason="天気はデータにない"))
    assert d.action == "reject" and d.reason == "天気はデータにない"
    d, _ = _decide(c.Prediction(), "fallback", llm_pred=c.Prediction(action="run", chart_id="x", invalid="未知の chart_id"))
    assert d.action == "error" and "カタログ" in d.reason

    class Broken:
        def call(self, *a, **k):
            raise TimeoutError("timeout")

    d = pipeline.decide("先月の売上", judge_key="x", llm_key="y", judge=Broken())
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
