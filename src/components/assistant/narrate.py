"""描画したグラフの内容を、自然言語（日本語）で説明する。

- 数値はコードが図から取り出して「事実リスト」にする。LLM は事実リストだけから文章を書く
- 文中の数値が事実リストにあるものだけかを検査し、外れたら LLM の文章は使わず、事実リストから作る定型文にする
- LLM への入力は質問文と事実リストだけ（売上データそのものは送らない）
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.components.assistant.fallback import DEFAULT_MODEL, get_openai_key

from adapters.http_judges import http_post  # noqa: E402  (fallback が benchmarks を sys.path に足す)

RESPONSES_URL = "https://api.openai.com/v1/responses"
MAX_POINTS = 400  # これを超える点の系列は、要約が重くなるので間引かず先頭からこの数までを見る

SYSTEM_PROMPT = (
    "あなたは飲食店の売上分析アプリのアシスタントです。ユーザーの質問に、グラフから読み取れることを"
    "日本語で2〜3文で答えてください。\n"
    "- 使ってよい数値は「事実リスト」にあるものだけ。数値を足し算・引き算・割り算して新しい数値を作らない\n"
    "- 事実リストにないこと（天気・イベント・理由の推測など）は書かない\n"
    "- 質問に直接答える一文から始める。箇条書き・見出し・記号の装飾は使わない"
)


# ---------------------------------------------------------------- 図 → 事実リスト


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.1f}"


def _trace_facts(trace: Any, title: str) -> List[str]:
    if trace.type == "pie":
        vals = [v for v in (trace.values or []) if v is not None]
        total = sum(vals) or 1
        ranked = sorted(zip(trace.labels, vals), key=lambda kv: kv[1], reverse=True)[:5]
        head = f"{title}の割合（上位）" if title else "割合（上位）"
        return [head + ": " + "、".join(f"{lab} {v / total:.0%}" for lab, v in ranked)]

    if trace.type not in ("bar", "scatter") or trace.y is None or trace.x is None:
        return []
    pairs = [(str(x), float(y)) for x, y in list(zip(trace.x, trace.y))[:MAX_POINTS] if y is not None]
    if not pairs:
        return []
    name = trace.name or title or "値"
    hi = max(pairs, key=lambda p: p[1])
    lo = min(pairs, key=lambda p: p[1])
    facts = [f"{name}: 最大は {hi[0]} の {_fmt(hi[1])}", f"{name}: 最小は {lo[0]} の {_fmt(lo[1])}"]
    mean = sum(v for _, v in pairs) / len(pairs)
    facts.append(f"{name}: 平均 {_fmt(mean)}（{len(pairs)}点）")
    if trace.type == "bar":
        facts.append(f"{name}: 合計 {_fmt(sum(v for _, v in pairs))}")
    if len(pairs) >= 2:
        first, last = pairs[0], pairs[-1]
        facts.append(f"{name}: 最初の {first[0]} は {_fmt(first[1])}、最後の {last[0]} は {_fmt(last[1])}")
    return facts


def figure_facts(figs: Iterable[Any]) -> List[str]:
    """描画した図から、数値の事実リストを作る。取り出せなければ空。"""
    facts: List[str] = []
    for fig in figs:
        title = ""
        try:
            title = (fig.layout.title.text or "") if fig.layout.title else ""
        except Exception:  # noqa: BLE001
            pass
        for trace in fig.data:
            facts.extend(_trace_facts(trace, title))
    return facts


# ---------------------------------------------------------------- 数値の照合

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_NUM_UNIT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(万|千|億|割|倍)?")
_MAN_SEN = re.compile(r"(\d+)万(\d)千")  # 「1万2千円」は 12000 として扱う
_SMALL_OK = {str(i) for i in range(0, 11)}  # 「2つの月」「3位」などは許す（「8万円」「3割」「5倍」は許さない）
_SCALE = {"万": 10_000, "千": 1_000, "億": 100_000_000, "倍": 1}


def _canon(num: str) -> str:
    """「1,700」「1700.0」「1700」を同じ「1700」にそろえる。"""
    n = num.replace(",", "").rstrip(".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n or "0"


def _numbers(text: str) -> set:
    text = unicodedata.normalize("NFKC", text)
    return {_canon(m.group()) for m in _NUM.finditer(text)}


def _values(allowed: set) -> List[float]:
    out = []
    for a in allowed:
        try:
            out.append(float(a))
        except ValueError:
            pass
    return out


def _rounds_to(values: List[float], n: str, scale: float) -> bool:
    """もとの値のどれかを scale で割り、n と同じ桁で四捨五入すると n になるか（「約123万円」「約2倍」）。"""
    digits = len(n.split(".")[1]) if "." in n else 0
    half = 0.5 * 10 ** -digits + 1e-9
    return any(abs(v / scale - float(n)) <= half for v in values)


def unsupported_numbers(text: str, allowed_sources: Iterable[str]) -> List[str]:
    """text の数値のうち、事実リスト（や質問文）にないものを返す。空なら照合に通った。
    万・千・億・倍の数は、もとの値を丸めたものと照合する。割は、もとの値（%）を 10 で割って丸めたものと照合する。
    単位が付いた数は、小さくても自動では許さない。"""
    allowed: set = set()
    for s in allowed_sources:
        allowed |= _numbers(s)
    values = _values(allowed)
    bad = set()
    text = unicodedata.normalize("NFKC", text)
    for m in _MAN_SEN.finditer(text):
        n = str(int(m[1]) * 10_000 + int(m[2]) * 1_000)
        if not _rounds_to(values, str(int(n) // 1000), 1_000):
            bad.add(n)
    text = _MAN_SEN.sub(" ", text)
    for m in _NUM_UNIT.finditer(text):
        n, unit = _canon(m.group(1)), m.group(2)
        if n in allowed or (not unit and n in _SMALL_OK):
            continue
        if unit in _SCALE and _rounds_to(values, n, _SCALE[unit]):
            continue
        if unit == "割" and _rounds_to(values, n, 10):
            continue
        bad.add(n)
    return sorted(bad)


# ---------------------------------------------------------------- 文章生成


def template_answer(facts: List[str]) -> str:
    """LLM を使わない（または照合に落ちた）ときの定型文。"""
    if not facts:
        return "グラフを表示しました。数値の要約は作れませんでした。"
    return "グラフから読み取れた数値です。\n" + "\n".join(f"・{f}" for f in facts[:6])


def build_input(question: str, facts: List[str], notes: Optional[List[str]] = None) -> str:
    lines = [f"質問: {question}", "事実リスト:"]
    lines += [f"- {f}" for f in (notes or []) + facts]
    return "\n".join(lines)


def narrate(
    question: str,
    facts: List[str],
    notes: Optional[List[str]] = None,
    api_key: Optional[str] = None,
    model: str = DEFAULT_MODEL,
    post=None,
) -> Tuple[str, Dict[str, Any]]:
    """質問と事実リストから文章を作る。(文章, 情報) を返す。

    情報: source（"llm" か "template"）、unsupported（照合に落ちた数値）、usage、error。
    LLM が失敗したときも、画面は止めずに定型文を返す。
    """
    info: Dict[str, Any] = {"source": "template", "unsupported": [], "usage": {}, "error": None}
    if not facts:
        return template_answer(facts), info
    key = api_key or get_openai_key()
    if not key:
        info["error"] = "OPENAI_API_KEY がありません"
        return template_answer(facts), info

    body = {
        "model": model,
        "instructions": SYSTEM_PROMPT,
        "input": build_input(question, facts, notes),
        "reasoning": {"effort": "low"},
        "max_output_tokens": 600,
    }
    try:
        send = post or (lambda url, h, b: http_post(url, h, b, retries=1, timeout=40))  # 画面を長く固めない
        resp = send(RESPONSES_URL, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, body)
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)[:300]
        return template_answer(facts), info

    u = resp.get("usage") or {}
    info["usage"] = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}
    text = "".join(
        p.get("text", "")
        for item in resp.get("output", []) if item.get("type") == "message"
        for p in item.get("content", []) if p.get("type") == "output_text"
    ).strip()
    if not text:
        info["error"] = "LLM の応答に文章がありませんでした"
        return template_answer(facts), info

    bad = unsupported_numbers(text, [question, *(notes or []), *facts])
    if bad:
        info["unsupported"] = bad
        return template_answer(facts), info
    info["source"] = "llm"
    return text, info
