"""質問1つを受け取り、「どう答えるか」を決める（画面には依存しない）。

LLM（GPT-6 Luna）1つに、用意されたグラフ（カタログ）・データの集計ツール・対応外（reject）をまとめて渡し、選ばせる
（analyst.answer_with_data の catalog=True）。
- 用意されたグラフを選んだ → action="chart"。描画と文章づけは画面側（renderers / narrate）
- データを集計して答えた → action="data"。文章・グラフ・表はこの時点でできているので、data_answer にそのまま入れる
- 対応外 → action="reject"

以前は判断役（Jev）が先に選び、自信がないときだけ LLM に回していた。全114問の比較で、指示を直した LLM だけの構成のほうが
用意されたグラフを正しく選べた（69/82 対 62/82）ため、2026年12月に LLM だけに切り替えた（docs/nl_chart_assistant/operations.md）。
利用者にはどのモデルが答えたかを見せない。中の経路（route）はログにだけ残す。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.components.assistant.catalog import CATALOG
from src.components.assistant.fallback import get_openai_key

# 概算費用（円）の計算に使う単価（1ドル = 150円、100万トークンあたりのドル）。料金が変わったらここを直す
YEN_PER_USD = 150
PRICE_PER_MTOK = {"judge_in": 0.042, "llm_in": 0.10, "llm_out": 0.50}  # judge_in は以前の判断役（Jev）。今は使わない


@dataclass
class Decision:
    """どう答えるか。action: chart（グラフを描く）/ data（データを集計して答えた）/ reject（対応外）/ error"""
    action: str
    chart_id: Optional[str] = None
    args: Dict[str, str] = field(default_factory=dict)
    highlight: Optional[str] = None
    reason: str = ""  # 対応外・エラーの理由（ログ用。利用者にはそのまま見せない）
    route: List[str] = field(default_factory=list)  # 中の経路（例: llm:data）。ログ用
    usage: Dict[str, int] = field(default_factory=lambda: {"judge_in": 0, "llm_in": 0, "llm_out": 0})
    seconds: float = 0.0
    data_answer: Optional[Tuple[str, Dict[str, Any]]] = None  # action="data" のときの (文章, analyst の情報)


def estimate_yen(usage: Dict[str, int]) -> float:
    usd = sum(usage.get(k, 0) * PRICE_PER_MTOK[k] for k in PRICE_PER_MTOK) / 1_000_000
    return round(usd * YEN_PER_USD, 3)


LOADER_TTL_SEC = 3600
_LOADERS: Dict[str, Any] = {}


def default_context():
    """本番のデータ（日報・メニュー・時間別・注文）を使う DataContext。"""
    from src.components.assistant.data_tools import DataContext, make_hourly_loader, make_menu_loader, make_order_loader
    from src.components.assistant.renderers import _analytics

    # 時間別・注文のデータは作るのが重いので、1時間は使い回す（質問ごとに作り直さない）
    now = time.time()
    if _LOADERS.get("at", 0) < now - LOADER_TTL_SEC:
        _LOADERS.update(at=now, hourly=make_hourly_loader(), order=make_order_loader())
    return DataContext(_analytics().dailyReportAnalysisUtils.df_dic, menu_loader=make_menu_loader(),
                       hourly_loader=_LOADERS["hourly"], order_loader=_LOADERS["order"])


def decide(question: str, llm_key: Optional[str] = None, ctx=None,
           answer: Optional[Callable[..., Tuple[str, Dict[str, Any]]]] = None) -> Decision:
    """質問への答え方を決める。例外は投げず、失敗は action="error" で返す。ctx / answer はテスト用に差し替えられる。"""
    t0 = time.time()
    d = Decision(action="error")
    try:
        llm_key = llm_key or get_openai_key()
        if not llm_key:
            raise RuntimeError("OPENAI_API_KEY がありません")
        if answer is None:
            from src.components.assistant.analyst import answer_with_data as answer
        text, info = answer(question, ctx if ctx is not None else default_context(), api_key=llm_key, catalog=True)
        d.usage["llm_in"] += info["usage"].get("input_tokens") or 0
        d.usage["llm_out"] += info["usage"].get("output_tokens") or 0
        final = info.get("final") or {"action": "data"}
        if final.get("action") == "data" and info.get("error") and not info.get("calls"):
            # 1回もツールを呼べずに失敗した（通信エラー・キーの誤りなど）。集計の答えではなく、エラーとして扱う
            raise RuntimeError(info["error"])
        d.route.append(f"llm:{final.get('action')}")
        if final.get("action") == "run":
            if final.get("invalid") or final.get("chart_id") not in CATALOG:
                d.action, d.reason = "error", f"LLM の出力がカタログに収まらない: {final.get('invalid') or final.get('chart_id')}"
            else:
                d.action, d.chart_id, d.args, d.highlight = "chart", final["chart_id"], dict(final["args"] or {}), final.get("highlight")
        elif final.get("action") == "reject":
            d.action, d.reason = "reject", final.get("reason") or "LLM が対応外と判断"
        else:
            d.action, d.data_answer = "data", (text, info)
    except Exception as e:  # noqa: BLE001
        d.action, d.reason = "error", f"{type(e).__name__}: {e}"[:300]
    d.seconds = round(time.time() - t0, 2)
    return d
