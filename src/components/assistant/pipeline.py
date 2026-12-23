"""質問1つを受け取り、「どう答えるか」を決める（画面には依存しない）。

流れ（デモ画面と同じ）:
  判断役（Jev）がグラフと引数を選ぶ → しきい値で振り分け → 集計が必要な言い方なら LLM に回す
  → 自信がないときも LLM（GPT-6 Luna）に回す → LLM は「グラフ / データを集計して答える / 対応外」を選ぶ

利用者にはどのモデルが答えたかを見せない。中の経路（route）はログにだけ残す。
グラフの描画・文章づけは画面側（renderers / narrate / analyst）が行う。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.components.assistant.catalog import CATALOG
from src.components.assistant.fallback import ask_llm, get_openai_key
from src.components.assistant.router import needs_data_route

import common as c  # noqa: E402  (fallback が benchmarks を sys.path に足す)
from adapters.http_judges import JevAdapter  # noqa: E402

# デモ画面の既定値（ベンチマークで選んだ値）
SETTINGS = dict(model="jev-latest", with_none=False, with_fit=True, t_reject=0.2, t_llm=0.5, t_run=0.8, t_fit=0.5,
                include_highlight=True)

# 概算費用（円）の計算に使う単価（1ドル = 150円、100万トークンあたりのドル）。料金が変わったらここを直す
YEN_PER_USD = 150
PRICE_PER_MTOK = {"judge_in": 0.042, "llm_in": 0.10, "llm_out": 0.50}


@dataclass
class Decision:
    """どう答えるか。action: chart（グラフを描く）/ data（データを集計して答える）/ reject（対応外）/ error"""
    action: str
    chart_id: Optional[str] = None
    args: Dict[str, str] = field(default_factory=dict)
    highlight: Optional[str] = None
    reason: str = ""  # 対応外・エラーの理由（ログ用。利用者にはそのまま見せない）
    route: List[str] = field(default_factory=list)  # 中の経路（例: judge:fallback → llm:data）。ログ用
    usage: Dict[str, int] = field(default_factory=lambda: {"judge_in": 0, "llm_in": 0, "llm_out": 0})
    seconds: float = 0.0


def get_judge_key() -> str:
    c.load_env()
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        try:
            import streamlit as st

            key = st.secrets.get("TYPESAFE_API_KEY")
        except Exception:  # noqa: BLE001
            key = None
    return key or ""


def estimate_yen(usage: Dict[str, int]) -> float:
    usd = sum(usage.get(k, 0) * PRICE_PER_MTOK[k] for k in PRICE_PER_MTOK) / 1_000_000
    return round(usd * YEN_PER_USD, 3)


def decide(question: str, judge_key: Optional[str] = None, llm_key: Optional[str] = None, judge=None, llm=ask_llm) -> Decision:
    """質問への答え方を決める。例外は投げず、失敗は action="error" で返す。judge / llm はテスト用に差し替えられる。"""
    t0 = time.time()
    d = Decision(action="error")
    s = SETTINGS
    try:
        judge_key = judge_key or get_judge_key()
        llm_key = llm_key or get_openai_key()
        if judge is None:
            if not judge_key:
                raise RuntimeError("TYPESAFE_API_KEY がありません")
            judge = JevAdapter(s["model"], api_key=judge_key, with_fit=s["with_fit"])
        res = judge.call({"question": question, "previous_request": None}, with_none=s["with_none"], seed=None)
        d.usage["judge_in"] += res["usage"].get("input_tokens") or 0
        pred = c.assemble_judge_prediction(c.parse_jev_response(res["raw"]))
        action = c.route(pred, t_reject=s["t_reject"], t_llm=s["t_llm"], t_run=s["t_run"],
                         include_highlight=s["include_highlight"], t_fit=s["t_fit"])
        if action in ("run", "ask_back") and needs_data_route(question):
            action = "fallback"
            d.route.append("router:data")
        d.route.append(f"judge:{action}")

        if action in ("run", "ask_back"):  # 聞き返しはせず、第一候補で描く
            if pred.chart_id in CATALOG and not pred.invalid:
                d.action, d.chart_id, d.args, d.highlight = "chart", pred.chart_id, dict(pred.args), pred.highlight
            else:
                action = "fallback"  # カタログに収まらない出力は LLM に任せる
                d.route.append("judge:invalid")
        if action == "reject":
            d.action, d.reason = "reject", "判断役が対応外と判断"
        if action == "fallback":
            if not llm_key:
                raise RuntimeError("OPENAI_API_KEY がありません")
            lp, usage = llm(question, None, api_key=llm_key)
            d.usage["llm_in"] += usage.get("input_tokens") or 0
            d.usage["llm_out"] += usage.get("output_tokens") or 0
            d.route.append(f"llm:{lp.action}")
            if lp.invalid:
                d.action, d.reason = "error", f"LLM の出力がカタログに収まらない: {lp.invalid}"
            elif lp.action == "data":
                d.action = "data"
            elif lp.action == "reject":
                d.action, d.reason = "reject", lp.reason or "LLM が対応外と判断"
            else:
                d.action, d.chart_id, d.args, d.highlight = "chart", lp.chart_id, dict(lp.args), lp.highlight
    except Exception as e:  # noqa: BLE001
        d.action, d.reason = "error", f"{type(e).__name__}: {e}"[:300]
    d.seconds = round(time.time() - t0, 2)
    return d
