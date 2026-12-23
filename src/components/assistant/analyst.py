"""グラフ1つでは答えられない質問（期間の比較・差・合計など）に、データを取得しながら答える。

LLM が data_tools のツールを呼んで日報の集計値を取得し、それをもとに文章で答える（最大 MAX_STEPS 回まで）。
文中の数値は、ツールが返した数値にあるものだけを許す。外れたら、集計結果をそのまま見せる定型文にする。
"""
from __future__ import annotations

import json
import time
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from src.components.assistant import data_tools
from src.components.assistant.glossary import glossary_block
from src.components.assistant.fallback import DEFAULT_MODEL, get_openai_key
from src.components.assistant.narrate import unsupported_numbers

import common as c  # noqa: E402  (fallback が benchmarks を sys.path に足す)
from adapters.http_judges import http_post  # noqa: E402
from adapters.openai_llm import to_responses_tools  # noqa: E402

RESPONSES_URL = "https://api.openai.com/v1/responses"
MAX_STEPS = 8
# 1問あたりの入力トークンの上限。ふつうの集計の質問は 2〜5万。超えたら、それまでの集計で打ち切る（費用を膨らませない）
MAX_INPUT_TOKENS = 200_000
# 本番の API 呼び出し: 再試行は1回、1回の待ちは40秒まで（1問が長く画面を固めないように）
SEND_RETRIES, SEND_TIMEOUT = 1, 40
DEADLINE_SEC = 90  # 1問全体の締め切り。過ぎたら、それまでの集計で打ち切る

# 「LLM だけ」の構成で、用意されたグラフ（カタログ）も LLM に選ばせるときの、追加のツールと指示
CATALOG_TOOLS = to_responses_tools(c.build_tools(allow_ask_back=False))  # グラフごとのツール + reject
_FINAL_TOOLS = {t["name"] for t in CATALOG_TOOLS}
CATALOG_INSTRUCTIONS = (
    "\n# 用意されたグラフ（最優先。上の「答え方の手順」より先に判断する）\n"
    "- グラフ名のツール（daily_bar など）は、分析ページに用意されたグラフを表示する。"
    "まず、用意されたグラフのどれか1つを見れば質問に答えられるかを判断する。答えられるなら、データのツールは呼ばず、"
    "そのグラフのツールを1回だけ呼んで終える（文章も不要）。分析ページと同じ見慣れたグラフで、速く出せるので、"
    "集計して draw_chart で描くより必ず優先する\n"
    "- 「何が一番売れてる？」「どれが人気？」「〜の推移」「〜どうだった？」「〜どうなってる？」「何時・何曜日が多い？」"
    "「〜の割合・内訳」のような聞き方は、グラフを見れば分かるので、当てはまるグラフを選ぶ"
    "（例: メニューの売れ筋・割合 → ramen_pie / lunch_pie、時間帯 → hourly_bar、日ごと → daily_bar、"
    "月ごとの推移 → monthly_sum / monthly_mean / alcohol_trend）\n"
    "- 期間は別の処理が質問から読み取るので、引数には入れない。「ここ3か月」「春」のような複数月の期間でも、グラフで答えられる。"
    "質問で指定のない引数は既定値を使う\n"
    "- データのツールで集計するのは、どのグラフ1つを見ても答えにならないときだけ: 2つの期間・条件の差や増減率の数値、"
    "1日平均・〜あたり・比率、グラフに無い指標、並べ替えたランキング、データに印の無い属性（限定・季節など）、空き時間、"
    "予測・見込み（基準値）\n"
    "- 質問が数値そのものを答えとして求めているとき（「何人違う？」「どれくらい違う？」「何%？」「1人あたり」「1日平均」など）は、"
    "グラフを見せても答えにならないので、データのツールで集計して数値で答える\n"
    "- データのツールを呼び始めたら、途中で reject は呼ばない。一部の月や期間のデータが無くても、ある分で答え、無い分を回答に書く\n"
    "- このデータで答えられない質問（天気・イベントの影響・従業員・原価・競合店・データが無い時期など）は reject を呼ぶ。"
    "「今週の空いている時間」や、客数・注文の予測・見込み（シフトや仕入れの基準）のように、実績の平均で答えられる質問は reject にしない\n"
    "- 直前の指定がある場合、「じゃあ夜は？」のような省略は直前のグラフと引数を引き継ぐ"
)


def system_prompt(today: date, available: str) -> str:
    return (
        "あなたは飲食店（ラーメン店）の売上分析アプリのアシスタントです。ツールでデータを取得し、質問に日本語で答えてください。\n"
        f"- 今日は {today.year}年{today.month}月{today.day}日。日報のデータがあるのは {available}\n"
        "- 季節は 春=3〜5月、夏=6〜8月、秋=9〜11月、冬=12月〜翌年2月。冬は12月が前の年になる"
        "（例: 「2025年の冬」は 2025年12月〜2026年2月）\n"
        "- 「今年の冬」「去年の冬」のような言い方は、今日の時点で自然な読み方を選ぶ。どの月を使ったかを回答に書く\n"
        "- 「今週」「来週」「次の営業日」など、まだデータがない期間の混み方・空き方を聞かれたら、断らずに直近の実績（同じ曜日の傾向）で答える。"
        "予測ではなく、どの期間の実績にもとづく傾向かを回答に書く\n"
        "- 客数や注文（麺・一品・ドリンクなど）の予測・見込み・目安を聞かれたら、demand_baseline で直近3カ月と過去12カ月の実績の平均（基準値）を出して答える。"
        "予測モデルではなく実績の平均であること、2本の差が大きい項目（最近の変化や季節の影響の目安）を回答に書く。"
        "表は画面にそのまま出るので、文章に書く数値は代表的な2〜4個まで（例: 1か月・1週間あたりの客数、2本の差が大きい項目）。"
        "曜日ごと・時間ごと・項目ごとの値を並べない\n"
        "- 取得できるのは、日報（店全体の売上・客数・客単価・営業日数。昼・夜別あり）と、ラーメン・ランチ・アルコールのカテゴリ別の販売数・売上・売れた期間、時間別（11〜23時台の1時間ごとの客数・売上。曜日別）、注文の大分類（麺・一品・アルコール・ソフトドリンク・その他）の基準値。"
        "質問に合うツールを選び、必要なら複数回呼ぶ。メニューのカテゴリ名が分からないときは menu_totals で一覧を見てから絞る\n"
        "# 答え方の手順\n"
        "1. 質問の指標が、どのツールにもそのまま無いときは、「できない」と答える前に、取れる値の組み合わせで作れないか考える。"
        "「〜あたり」「〜に占める割合」「〜率」は 分子 ÷ 分母 に分け、それぞれを同じ単位（月・年・期間）で取得してから calc で計算する"
        "（例: 秋鹿の1人あたり杯数 = menu_monthly の秋鹿の販売数 ÷ monthly_summary の客数合計）。"
        "分母を選んだ理由（例: 購入者数は無いので来店客数で割った）を回答に書く\n"
        "2. 質問の言葉がデータの印にない属性（限定・季節・新メニュー・定番・販売終了など）のときは、menu_activity の売れ方から判断する。"
        "判断した基準と、どれが当てはまったかを回答に書く\n"
        "3. ランキングや「上位」「一部だけ」は select_rows で並べ替え・絞り込みした表を作り、その順位どおりに書く。グラフもその表で描く\n"
        "4. 長さの違う期間や、売れた期間が違うものを比べるときは、合計ではなく1日平均や「売れた月あたり」でそろえて比べる"
        "（カテゴリの期間比較・1日平均は compare_menu_periods）\n"
        "5. 数値を比べる・推移を見る・内訳を見る質問では、最後に draw_chart でグラフも描く。"
        "グラフの値は表から自動で入るので、自分で数値を入力しない。比較は bar、推移は line、割合は pie\n"
        "# 数値の決まり\n"
        "- 回答に書く数値は、ツールの結果にあるものだけ。差・比率・合計など新しい数値が必要なら、暗算せず calc で作る\n"
        "- 数値は、ツールの結果にある表記のまま書く（例: 1,234,567円。万円や概数に直さない）\n"
        "- データがない月・カテゴリがある場合は、その分が含まれていないことを書く。推測で補わない。ツールがエラーを返したら、"
        "メッセージに従って引数を直して呼び直す\n"
        "- 会話ではないので、ユーザーに質問や確認を返さない。曖昧な質問でも、最も自然な解釈で答え、どう解釈したかを回答に書く\n"
        "- 天気・イベントなど、データにない理由は書かない\n"
        "- 質問に直接答える一文から始め、全体で3〜5文にする。箇条書き・見出し・記号の装飾は使わない\n"
        "- demand_baseline の表は画面にそのまま表示される。そのときの文章は表の読み方の要約にとどめ、曜日ごと・時間ごと・項目ごとの数値の列挙は、利用者が曜日ごとや時間ごとを聞いていても書かない（悪い例: 水曜73.1人、木曜64.4人、金曜83.7人…。よい例: 客数がいちばん多いのは土曜の119.2人で、直近は一品が増えている）"
        + glossary_block()
    )


def _text_of(resp: Dict[str, Any]) -> str:
    return "".join(
        p.get("text", "")
        for item in resp.get("output", []) if item.get("type") == "message"
        for p in item.get("content", []) if p.get("type") == "output_text"
    ).strip()


def template_answer(results: List[Dict[str, Any]]) -> str:
    lines = [ln for r in results for ln in r.get("lines", [])]
    if not lines:
        return "必要なデータを集計できませんでした。"
    return "集計結果です。\n" + "\n".join(f"・{ln}" for ln in lines)


def answer_with_data(
    question: str,
    ctx: data_tools.DataContext,
    api_key: Optional[str] = None,
    model: str = DEFAULT_MODEL,
    today: Optional[date] = None,
    post=None,
    catalog: bool = False,
    previous_request: Optional[dict] = None,
) -> Tuple[str, Dict[str, Any]]:
    """質問に、データを取得しながら答える。(文章, 情報) を返す。

    情報: source（"llm" / "template"）、calls（呼んだツールと引数）、results（ツールの結果）、
    figures（描いたグラフ）、tables（画面に見せる表）、unsupported（照合に落ちた数値）、usage、error。失敗しても例外にせず、集計結果の定型文を返す。

    catalog=True のときは、用意されたグラフ（カタログ）と reject もツールに入れる（「LLM だけ」の構成）。
    LLM がそれを呼んだら、そこで終えて info["final"] に {action: run/reject, chart_id, args, highlight, ...} を入れ、文章は "" を返す。
    データで答えたときの info["final"] は {action: "data"}。
    """
    info: Dict[str, Any] = {"source": "template", "calls": [], "results": [], "figures": [], "unsupported": [],
                            "usage": {"input_tokens": 0, "output_tokens": 0}, "error": None, "final": {"action": "data"},
                            "steps": 0}
    info["figures"] = ctx.figures  # 描いたグラフ（途中で失敗しても、それまでの分は見せる）
    info["tables"] = ctx.tables  # 画面にそのまま見せる表（基準値など）
    key = api_key or get_openai_key()
    if not key:
        info["error"] = "OPENAI_API_KEY がありません"
        return template_answer([]), info

    today = today or date.today()
    months = sorted(((int(y), int(m)) for y, ms in ctx.df_dic.items() for m in ms), key=lambda t: t)
    available = f"{months[0][0]}年{months[0][1]}月〜{months[-1][0]}年{months[-1][1]}月（営業した日のみ）" if months else "（なし）"
    if ctx.today is None:
        ctx.today = today
    facts = f"今日は {today.year}年{today.month}月{today.day}日。データは {available}"  # 数値の照合に使う（指示文の例の数値は使わない）
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body: Dict[str, Any] = {
        "model": model,
        "instructions": system_prompt(today, available) + (CATALOG_INSTRUCTIONS if catalog else ""),
        "input": c.build_user_message(question, previous_request),
        "tools": data_tools.TOOLS + (CATALOG_TOOLS if catalog else []),
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "reasoning": {"effort": "low"},
        "max_output_tokens": 1500,
    }

    text = ""
    retried = False
    try:
        t_start = time.monotonic()
        for _ in range(MAX_STEPS):
            left = DEADLINE_SEC - (time.monotonic() - t_start)
            if left < 5:
                info["error"] = f"{DEADLINE_SEC}秒を過ぎたため打ち切りました"
                break
            if post is not None:
                resp = post(RESPONSES_URL, headers, body)
            else:
                # 待ちは残り時間まで。再試行しても締め切りに収まるときだけ再試行する（1問が締め切りを大きく超えないように）
                wait = min(SEND_TIMEOUT, left)
                resp = http_post(RESPONSES_URL, headers, body, retries=SEND_RETRIES if left > 2 * wait + 2 else 0, timeout=wait)
            info["steps"] += 1
            u = resp.get("usage") or {}
            info["usage"]["input_tokens"] += u.get("input_tokens") or 0
            info["usage"]["output_tokens"] += u.get("output_tokens") or 0
            calls = [i for i in resp.get("output", []) if i.get("type") == "function_call"]
            if not calls and resp.get("status") == "incomplete":
                info["error"] = "LLM の応答が途中で切れました"  # 途中で切れた文は出さず、集計結果の定型文にする
                break
            if calls and info["usage"]["input_tokens"] > MAX_INPUT_TOKENS:
                info["error"] = f"入力トークンが上限（{MAX_INPUT_TOKENS:,}）を超えたため打ち切りました"
                break
            if not calls:
                text = _text_of(resp)
                bad = unsupported_numbers(text, [question, facts, json.dumps(info["results"], ensure_ascii=False)])
                if bad and not retried and text:
                    # 照合に落ちたら、何が違うかを伝えて、1回だけ書き直させる
                    retried = True
                    info["retry"] = bad
                    msg = (f"回答の次の数値は、ツールの結果にありません: {', '.join(bad)}。"
                           "ツールの結果にある数値だけを使って、書き直してください。計算し直した数値や、日数の数え直しは使わない。")
                    body = {**body, "previous_response_id": resp["id"], "input": [{"role": "user", "content": msg}]}
                    text = ""
                    continue
                break
            final = next((cl for cl in calls if cl["name"] in _FINAL_TOOLS), None) if catalog else None
            if final is not None:
                # 用意されたグラフか reject を選んだ。描画（と文章）は画面側の既存の処理に任せる
                pred = c.parse_tool_call(final["name"], json.loads(final["arguments"]))
                info["final"] = {"action": pred.action, "chart_id": pred.chart_id, "args": pred.args,
                                 "highlight": pred.highlight, "reason": pred.reason, "invalid": pred.invalid}
                info["calls"].append({"tool": final["name"], "args": json.loads(final["arguments"])})
                info["source"] = "llm"
                return "", info
            outputs = []
            for call in calls:
                args = json.loads(call["arguments"])
                result = data_tools.run_tool(ctx, call["name"], args)
                info["calls"].append({"tool": call["name"], "args": args})
                info["results"].append(result)
                outputs.append({"type": "function_call_output", "call_id": call["call_id"],
                                "output": json.dumps(result, ensure_ascii=False)})
            # 前の応答に続けて、ツールの結果だけを送る
            body = {**body, "previous_response_id": resp["id"], "input": outputs}
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)[:300]
        return template_answer(info["results"]), info

    if not text:
        info["error"] = info["error"] or "LLM が文章を返しませんでした"
        return template_answer(info["results"]), info

    sources = [question, facts, json.dumps(info["results"], ensure_ascii=False)]
    bad = unsupported_numbers(text, sources)
    if bad:
        info["unsupported"] = bad
        return template_answer(info["results"]), info
    info["source"] = "llm"
    return text, info
