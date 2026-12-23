"""フォールバック LLM と文章回答の単体テスト（API は呼ばない）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import plotly.graph_objects as go

from src.components.assistant.fallback import ask_llm
from src.components.assistant.narrate import figure_facts, narrate, unsupported_numbers


class FakeAdapter:
    def __init__(self, raw):
        self.raw = raw

    def call(self, row):
        return {"raw": self.raw, "usage": {}}


def test_ask_llm_chart():
    raw = {"tool": "ramen_pie", "input": {"slot": "深夜", "mode": "販売数", "highlight": "max"}, "stop_reason": "completed"}
    pred, _ = ask_llm("深夜のラーメン", api_key="x", adapter=FakeAdapter(raw))
    assert pred.action == "run" and pred.chart_id == "ramen_pie" and not pred.invalid


def test_ask_llm_invalid_arg_is_flagged():
    raw = {"tool": "ramen_pie", "input": {"slot": "朝", "mode": "販売数", "highlight": "none"}, "stop_reason": "completed"}
    pred, _ = ask_llm("q", api_key="x", adapter=FakeAdapter(raw))
    assert pred.invalid


def test_ask_llm_reject_keeps_reason_and_refusal_is_reject():
    pred, _ = ask_llm("天気", api_key="x", adapter=FakeAdapter(
        {"tool": "reject", "input": {"reason": "天気のデータはありません"}, "stop_reason": "completed"}))
    assert pred.action == "reject" and pred.reason == "天気のデータはありません"
    pred, _ = ask_llm("q", api_key="x", adapter=FakeAdapter({"tool": None, "input": None, "stop_reason": "refusal"}))
    assert pred.action == "reject"


def _fig():
    return go.Figure(go.Bar(x=["1日", "2日", "3日"], y=[1000, 5000, 3000], name="売上"))


def test_figure_facts_has_max_and_total():
    facts = " ".join(figure_facts([_fig()]))
    assert "5,000" in facts and "9,000" in facts


def test_unsupported_numbers():
    assert unsupported_numbers("最大は5,000円です", ["売上: 最大は 2日 の 5,000"]) == []
    assert unsupported_numbers("約6000円です", ["売上: 最大は 2日 の 5,000"]) == ["6000"]


def _post(text):
    return lambda url, headers, body: {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}], "usage": {}}


def test_narrate_accepts_matching_numbers_and_rejects_made_up_ones():
    facts = figure_facts([_fig()])
    text, info = narrate("売上は？", facts, api_key="x", post=_post("2日が最大で5,000円でした。"))
    assert info["source"] == "llm" and "5,000" in text
    text, info = narrate("売上は？", facts, api_key="x", post=_post("2日が最大で7,777円でした。"))
    assert info["source"] == "template" and info["unsupported"] == ["7777"]


def test_narrate_falls_back_on_error():
    def boom(*a, **k):
        raise RuntimeError("down")

    text, info = narrate("q", figure_facts([_fig()]), api_key="x", post=boom)
    assert info["source"] == "template" and "down" in info["error"]


def test_number_check_normalizes_formats_and_units():
    import json
    from src.components.assistant.narrate import unsupported_numbers as u
    src = [json.dumps({"客数": 1700.0, "売上": 1234567}, ensure_ascii=False)]
    assert u("1か月あたり1,700人", src) == []      # 1700.0 と 1,700 は同じ
    assert u("１，７００人", src) == []             # 全角
    assert u("売上は123.5万円", src) == []          # 万で丸めた値
    assert u("8万円増えた", src) == ["8"]           # 「8万」は小さい数として許さない
    assert u("5倍になった", src) == ["5"]
    assert u("2つの期間で3位", src) == []


def test_number_check_accepts_rounded_ratios_and_compound_yen():
    import json
    from src.components.assistant.narrate import unsupported_numbers as u
    src = [json.dumps({"比": 1.95, "率": 30.2, "額": 12000, "売上": 1225000}, ensure_ascii=False)]
    assert u("約2倍で、3割にあたる1万2千円", src) == []
    assert u("約123万円", src) == []        # 122.5 は四捨五入で 123
    assert u("7割", src) == ["7"] and u("3万4千円", src) == ["34000"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} tests passed")
