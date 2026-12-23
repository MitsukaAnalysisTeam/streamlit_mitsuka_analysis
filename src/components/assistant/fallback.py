"""判断役（Jev）が自信を持てない質問を、LLM（既定は GPT-6 Luna）に回す。

LLM にはチャートカタログをツール定義として渡し、1つ選ばせる（グラフ / データを取得して答える / 対応外。会話型ではないので聞き返しはしない）。
出力はそのまま実行せず、カタログで検証する（存在しない ID や範囲外の引数は invalid になる）。
モデルを差し替えるときは、アダプタ（benchmarks/nl_chart/adapters/）を変えるだけでよい。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_BENCH = Path(__file__).resolve().parents[3] / "benchmarks" / "nl_chart"
if str(_BENCH) not in sys.path:
    sys.path.insert(0, str(_BENCH))

import common as c  # noqa: E402
from src.components.assistant.glossary import glossary_block  # noqa: E402
from adapters.openai_llm import OpenAILLMAdapter  # noqa: E402

DEFAULT_MODEL = "gpt-6-luna"

# グラフ1つでは答えられないが、集計した数値なら答えられる質問を、データ取得つきの回答（analyst.py）に回すためのツール
DATA_TOOL = "answer_with_data"
_DATA_TOOL_DEF = {
    "type": "function",
    "name": DATA_TOOL,
    "description": "グラフ1つでは答えられないが、売上・客数・客単価の集計値で答えられる質問（期間と期間の比較、差、増減率、"
                   "合計、「いくら」「何%」の問いなど）や、時間帯ごとの混み方・隙間時間、客数・注文の予測や見込み（シフト・仕入れの基準）を聞く質問のとき、データを集計して答える",
    "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
}
_DATA_INSTRUCTIONS = (
    f"\n- 2つ以上の期間を比べる質問や、差・増減率・合計の数値そのものを聞く質問は、グラフではなく {DATA_TOOL} を呼ぶ"
    "（グラフ1つで見せたほうが分かりやすい質問は、これまでどおりグラフを選ぶ）\n"
    "- 期間の比較・メニューやアルコールの順位や推移など、用意されたグラフでは描けない質問も、reject にせず "
    f"{DATA_TOOL} を呼ぶ（そちらで集計してグラフも描く）。本当にデータにない質問（天気・イベントの影響・従業員など）だけ reject\n"
    f"- 混む・空く時間帯、隙間時間・空き時間（仕込みや休憩に使える時間）を聞く質問も {DATA_TOOL} を呼ぶ（時間別のデータを曜日ごとに集計して答える）。"
    "「今週」「来週」のようにまだデータのない期間でも、直近の実績の傾向で答えられるので reject にしない\n"
    f"- 客数や注文（麺・一品・ドリンク）の予測・見込み・目安、シフトや仕入れの基準を聞く質問も {DATA_TOOL} を呼ぶ"
    "（直近3カ月と過去12カ月の実績の平均を、基準値として出す）"
)


def get_openai_key() -> str:
    """OPENAI_API_KEY を、環境変数（.env を含む）、なければ st.secrets から読む。無ければ空文字。"""
    c.load_env()
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        try:
            import streamlit as st

            key = st.secrets.get("OPENAI_API_KEY")
        except Exception:  # noqa: BLE001
            key = None
    return key or ""


def ask_llm(
    question: str,
    previous_request: Optional[Dict[str, Any]] = None,
    api_key: Optional[str] = None,
    model: str = DEFAULT_MODEL,
    adapter: Optional[Any] = None,
) -> Tuple[c.Prediction, Dict[str, Any]]:
    """LLM に質問を渡し、(Prediction, 使用量) を返す。

    Prediction.action は "run"（グラフを描く）/ "data"（データを取得して答える）/ "reject"。聞き返しはしない。
    拒否の応答、ツールが呼ばれなかった場合は、対応外（reject）として扱う。
    """
    key = api_key or get_openai_key()
    if not key:
        raise RuntimeError("OPENAI_API_KEY がありません（.env か st.secrets に設定してください）")
    adapter = adapter or OpenAILLMAdapter(model=model, api_key=key, extra_tools=[_DATA_TOOL_DEF],
                                          extra_instructions=_DATA_INSTRUCTIONS + glossary_block(),
                                          allow_ask_back=False)  # 会話型ではないので、聞き返しはさせない
    res = adapter.call({"question": question, "previous_request": previous_request})
    if res["raw"].get("tool") == DATA_TOOL:
        return c.Prediction(action="data"), res["usage"]
    pred = c.prediction_from_raw("openai", res["raw"])
    if pred.refused or (pred.action is None and not pred.chart_id):
        pred = c.Prediction(action="reject", reason=pred.invalid or "この質問には答えられませんでした")
    return pred, res["usage"]
