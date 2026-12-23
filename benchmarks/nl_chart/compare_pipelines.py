"""「今の構成（Jev → 振り分け → LLM）」と「LLM だけ」を、同じ質問で通しで比べる。

- current: デモ画面と同じ流れ。Jev が選び、しきい値で振り分け、自信がない・集計が必要なら GPT-6 Luna に回し、
           「データで答える」になれば analyst が集計して答える（しきい値はデモの既定値）
- llm_only: analyst に、用意されたグラフ（カタログ）と reject もツールとして渡し、LLM だけで決める
            （2026年12月から本番の「AIに質問する」はこの構成。pipeline.decide と同じ呼び方）

どちらも「グラフに添える文章（narrate）」は含めない（グラフを選んだ時点で止める。どちらの構成でも同じだけかかるため）。
実データ（日報・メニュー）を読み込むので、初回は 20 秒ほどかかる。API を呼ぶ（--dry-run なら呼ばない）。

例:
  python benchmarks/nl_chart/compare_pipelines.py --dry-run
  python benchmarks/nl_chart/compare_pipelines.py --limit 3                 # 少数で動作確認
  python benchmarks/nl_chart/compare_pipelines.py --split all               # 本番（チャート 100 問 + 集計 12 問）
  python benchmarks/nl_chart/compare_pipelines.py --report results/compare__*.jsonl   # 保存済みの結果を採点
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import common as c  # noqa: E402

CHART_DATASET = HERE / "dataset.jsonl"
DATA_DATASET = HERE / "dataset_data.jsonl"
RESULTS = HERE / "results"
PIPELINES = ("current", "llm_only")
# デモ画面（assistant_demo.py）の既定値
DEMO = dict(model="jev-latest", with_none=False, with_fit=True, t_reject=0.2, t_llm=0.5, t_run=0.8, t_fit=0.5, include_highlight=True)


def load_questions(split: str, kinds: List[str], limit: Optional[int]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if "chart" in kinds:
        chart = [json.loads(l) for l in CHART_DATASET.read_text(encoding="utf-8").splitlines() if l]
        rows += [r for r in chart if split == "all" or r["split"] == split][:limit] if limit else \
                [r for r in chart if split == "all" or r["split"] == split]
    if "data" in kinds:
        data = [json.loads(l) for l in DATA_DATASET.read_text(encoding="utf-8").splitlines() if l]
        rows += data[:limit] if limit else data
    return rows


# ---------------------------------------------------------------- 2つの構成


class Runner:
    def __init__(self) -> None:
        from adapters.http_judges import JevAdapter
        from src.components.assistant import data_tools as dt
        from src.components.pages import analytics as an

        self.jev = JevAdapter(DEMO["model"], with_fit=DEMO["with_fit"])
        self.df_dic = an.dailyReportAnalysisUtils.df_dic
        self.loader = dt.make_menu_loader()
        self.hourly = dt.make_hourly_loader()
        self.orders = dt.make_order_loader()
        for src, slot in (("ramen", "昼"), ("ramen", "夜"), ("ramen", "深夜"), ("lunch", "全体"), ("alcohol", "全体")):
            for mode in ("販売数", "売上"):
                self.loader(src, slot, mode)  # 先に読み込んで、時間の計測に入れない
        for metric in ("客数", "売上"):
            self.hourly(metric)
        self.orders()

    def _ctx(self):
        from src.components.assistant import data_tools as dt

        return dt.DataContext(self.df_dic, menu_loader=self.loader, hourly_loader=self.hourly, order_loader=self.orders)

    def _data(self, row, rec: Dict[str, Any], catalog: bool) -> None:
        from src.components.assistant.analyst import answer_with_data

        text, info = answer_with_data(row["question"], self._ctx(), catalog=catalog, previous_request=row["previous_request"])
        rec["openai_in"] += info["usage"]["input_tokens"]
        rec["openai_out"] += info["usage"]["output_tokens"]
        rec["openai_calls"] += info.get("steps", 0)
        rec["final"] = info["final"]
        rec["text"] = text
        rec["tools"] = [cl["tool"] for cl in info["calls"]]
        rec["answer_source"] = info["source"]
        rec["error"] = info["error"]

    def current(self, row, rec: Dict[str, Any]) -> None:
        from src.components.assistant.fallback import ask_llm
        from src.components.assistant.router import needs_data_route

        res = self.jev.call(row, DEMO["with_none"], None)
        rec["jev_in"] = res["usage"].get("input_tokens") or 0
        pred = c.assemble_judge_prediction(c.parse_jev_response(res["raw"]))
        action = c.route(pred, t_reject=DEMO["t_reject"], t_llm=DEMO["t_llm"], t_run=DEMO["t_run"],
                         include_highlight=DEMO["include_highlight"], t_fit=DEMO["t_fit"])
        if action in ("run", "ask_back") and needs_data_route(row["question"]):
            action = "fallback"
            rec["stages"].append("router")
        rec["stages"].append(f"jev:{action}")
        if action in ("run", "ask_back"):  # デモは聞き返さず、Jev の第一候補を描く
            rec["final"] = {"action": "run", "chart_id": pred.chart_id, "args": dict(pred.args), "highlight": pred.highlight}
            return
        if action == "reject":
            rec["final"] = {"action": "reject"}
            return
        llm_pred, usage = ask_llm(row["question"], row["previous_request"])
        rec["openai_in"] += usage.get("input_tokens") or 0
        rec["openai_out"] += usage.get("output_tokens") or 0
        rec["openai_calls"] += 1
        rec["stages"].append(f"llm:{llm_pred.action}")
        if llm_pred.action == "data":
            self._data(row, rec, catalog=False)
        else:
            rec["final"] = {"action": llm_pred.action, "chart_id": llm_pred.chart_id, "args": dict(llm_pred.args),
                            "highlight": llm_pred.highlight, "invalid": llm_pred.invalid}

    def llm_only(self, row, rec: Dict[str, Any]) -> None:
        self._data(row, rec, catalog=True)

    def run(self, pipeline: str, row) -> Dict[str, Any]:
        rec: Dict[str, Any] = {"id": row["id"], "pipeline": pipeline, "stages": [], "jev_in": 0, "openai_in": 0,
                               "openai_out": 0, "openai_calls": 0, "final": None, "error": None,
                               "ts": datetime.now().isoformat(timespec="seconds")}
        t0 = time.perf_counter()
        try:
            getattr(self, pipeline)(row, rec)
        except Exception as e:  # noqa: BLE001
            rec["error"] = f"{type(e).__name__}: {e}"[:400]
        rec["latency_s"] = round(time.perf_counter() - t0, 2)
        return rec


# ---------------------------------------------------------------- 採点


def grade(row: Dict[str, Any], rec: Dict[str, Any]) -> str:
    """結果を1語で分類する。"""
    if rec.get("error") and not rec.get("final"):
        return "error"
    exp, fin = row["expected"], rec.get("final") or {}
    act = fin.get("action")
    if exp["action"] == "data":
        if act != "data":
            return f"not_data({act})"
        called = set(rec.get("tools") or [])
        if not all(any(t in called for t in need.split("|")) for need in exp.get("must_call", [])):
            return "data_wrong_tools"
        if rec.get("answer_source") != "llm":
            return "data_template"  # 数値の照合に落ちて定型文になった
        text = rec.get("text") or ""
        if not all(s in text for s in exp.get("must_contain", [])):
            return "data_missing_fact"
        return "ok"
    if exp["action"] == "run":
        if act == "run":
            if fin.get("chart_id") != exp["chart_id"] or fin.get("args") != exp["args"]:
                return "wrong_chart"
            return "ok" if fin.get("highlight") == exp["highlight"] else "ok_but_highlight"
        return {"data": "answered_by_data", "reject": "rejected"}.get(act, f"other({act})")
    if exp["action"] == "reject":
        return "ok" if act == "reject" else "not_rejected"
    return f"ambiguous→{act}"  # ask_back: どちらの構成も聞き返さないので、何をしたかだけ記録


def report(recs: List[Dict[str, Any]], rows: Dict[str, Dict[str, Any]]) -> str:
    out = ["# 構成の比較（今の構成 vs LLM だけ）", "",
           "- チャート: 用意されたグラフで答える質問（dataset.jsonl）。正解 = グラフと引数が一致（強調の違いは別に数える）",
           "- 集計: 集計が必要な質問（dataset_data.jsonl）。正解 = データで答え、必要なツールを呼び、照合を通り、必須の語句がある",
           "- 曖昧: 聞き返すべき質問。どちらの構成も聞き返さないので、結果の内訳だけ見る", ""]
    by_p: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in recs:
        by_p[r["pipeline"]].append(r)
    head = ["構成", "チャート 正解", "（強調だけ違う）", "チャート→集計で回答", "チャート 誤り", "対応外 正解", "集計 正解",
            "応答時間 中央値", "OpenAI 入力/問", "OpenAI 出力/問", "Jev 入力/問", "エラー"]
    out += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    details = []
    for p in PIPELINES:
        rs = by_p.get(p)
        if not rs:
            continue
        g = [(rows[r["id"]], r, grade(rows[r["id"]], r)) for r in rs]
        run_ = [x for x in g if x[0]["expected"]["action"] == "run"]
        rej = [x for x in g if x[0]["expected"]["action"] == "reject"]
        dat = [x for x in g if x[0]["expected"]["action"] == "data"]
        amb = [x for x in g if x[0]["expected"]["action"] == "ask_back"]
        f = lambda xs, keys: f"{sum(1 for x in xs if x[2] in keys)}/{len(xs)}" if xs else "-"  # noqa: E731
        lat = [r["latency_s"] for r in rs]
        out.append("| " + " | ".join([
            p, f(run_, {"ok"}), f(run_, {"ok_but_highlight"}), f(run_, {"answered_by_data"}),
            f(run_, {"wrong_chart", "rejected"} | {x[2] for x in run_ if x[2].startswith("other")}),
            f(rej, {"ok"}), f(dat, {"ok"}),
            f"{statistics.median(lat):.1f}s", f"{statistics.mean(r['openai_in'] for r in rs):,.0f}",
            f"{statistics.mean(r['openai_out'] for r in rs):,.0f}", f"{statistics.mean(r['jev_in'] for r in rs):,.0f}",
            str(sum(1 for r in rs if r.get("error")))]) + " |")
        details.append((p, g, amb))
    for p, g, amb in details:
        out += ["", f"## {p}", "", "- 曖昧な質問の結果: " + ", ".join(f"{k} {v}" for k, v in Counter(x[2] for x in amb).items())]
        kinds = Counter(x[2] for x in g if x[2] != "ok")
        out.append("- 正解以外の内訳: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
        if any(x[0]["expected"]["action"] == "data" for x in g):
            out.append("- 集計の質問の時間: 中央値 " + f"{statistics.median([x[1]['latency_s'] for x in g if x[0]['expected']['action'] == 'data']):.1f}s")
        out += ["", "外れた質問:"]
        for row, r, kind in g:
            if kind not in ("ok", "ok_but_highlight") and not kind.startswith("ambiguous"):
                fin = r.get("final") or {}
                out.append(f"- {row['id']} 「{row['question']}」 → {kind} / {fin.get('action')} {fin.get('chart_id') or ''} "
                           f"{fin.get('args') or ''} {('tools=' + ','.join(r.get('tools') or [])) if r.get('tools') else ''}"
                           f"{(' err=' + r['error'][:80]) if r.get('error') else ''}")
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pipelines", nargs="+", choices=PIPELINES, default=list(PIPELINES))
    ap.add_argument("--kinds", nargs="+", choices=["chart", "data"], default=["chart", "data"])
    ap.add_argument("--split", choices=["dev", "eval", "all"], default="dev", help="チャートの質問の split（集計の質問は全部）")
    ap.add_argument("--limit", type=int, help="種類ごとに先頭 N 件だけ（動作確認用）")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", nargs="+", metavar="FILE", help="API を呼ばず、保存済みの結果を採点する")
    args = ap.parse_args(argv)

    all_rows = {r["id"]: r for r in load_questions("all", ["chart", "data"], None)}
    if args.report:
        recs = [json.loads(l) for f in args.report for l in Path(f).read_text(encoding="utf-8").splitlines() if l]
        print(report(recs, all_rows))
        return 0

    rows = load_questions(args.split, args.kinds, args.limit)
    jobs = [(p, r) for p in args.pipelines for r in rows]
    print(f"{len(rows)} 問 × {len(args.pipelines)} 構成 = {len(jobs)} 回（{', '.join(args.pipelines)}）")
    if args.dry_run:
        for r in rows[:5]:
            print(" ", r["id"], r["question"], "→", r["expected"]["action"])
        return 0

    c.require_key("OPENAI_API_KEY")
    if "current" in args.pipelines:
        c.require_key("TYPESAFE_API_KEY")
    print("データを読み込んでいます…", file=sys.stderr)
    runner = Runner()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"compare__{args.split}__{datetime.now().strftime('%Y%m%d-%H%M%S')}.jsonl"
    recs = []
    with path.open("w", encoding="utf-8") as out, ThreadPoolExecutor(args.workers) as pool:
        for i, rec in enumerate(pool.map(lambda j: runner.run(*j), jobs), 1):
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            recs.append(rec)
            if i % 10 == 0:
                print(f"  {i}/{len(jobs)}", file=sys.stderr)
    print(report(recs, all_rows))
    print(f"\n(保存先: {path})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
