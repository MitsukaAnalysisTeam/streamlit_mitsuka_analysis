"""「AIに質問する」の利用ログを集計し、改善の候補（うまく答えられなかった質問）を書き出す。

- 集計: 質問数、結果の区分ごとの件数（回答できた / 一部（定型文） / 対応外 / エラー）、評価、所要秒、概算費用
- 改善の候補: 結果が「回答できた」以外か、評価が「役に立たなかった」の質問を、ベンチマークの質問セット
  （benchmarks/nl_chart/dataset_data.jsonl）と同じ形で benchmarks/nl_chart/candidates_from_log.jsonl に書く。
  expected は空なので、見直して正解（action・呼ぶべき集計など）を入れてから、質問セットに移す

ログは ASSISTANT_LOG_SPREADSHEET_ID のスプレッドシートから、設定が無ければ data/logs/ の JSONL から読む。
進め方は docs/nl_chart_assistant/operations.md。

例:
  .venv/bin/python scripts/assistant_log_report.py
  .venv/bin/python scripts/assistant_log_report.py --since 2027-01-01
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from src.components.assistant import logbook  # noqa: E402

OUT = ROOT / "benchmarks" / "nl_chart" / "candidates_from_log.jsonl"


def _read_local(name: str) -> pd.DataFrame:
    path = logbook.LOCAL_DIR / f"{name}.jsonl"
    if not path.exists():
        return pd.DataFrame()
    return pd.DataFrame([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()])


def load() -> Tuple[pd.DataFrame, pd.DataFrame, str]:
    sid = logbook._sheet_id()
    if sid:
        from src.components.utils.common.SpreadSheets import SpreadSheets

        book = SpreadSheets().gs.open_by_key(sid)
        frames = []
        for title in (logbook.LOG_SHEET, logbook.FEEDBACK_SHEET):
            try:
                rows = book.worksheet(title).get_all_values()
                frames.append(pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame())
            except Exception:  # noqa: BLE001  (シートがまだ無い)
                frames.append(pd.DataFrame())
        return frames[0], frames[1], "スプレッドシート"
    return _read_local("assistant_log"), _read_local("assistant_feedback"), str(logbook.LOCAL_DIR)


def latest_feedback(fb: pd.DataFrame) -> pd.DataFrame:
    """受付IDごとに、最後の評価（理由つきの行があればそれ）を1行にまとめる。"""
    if fb.empty:
        return pd.DataFrame(columns=["受付ID", "評価", "理由", "コメント"])
    fb = fb.reindex(columns=list(dict.fromkeys([*logbook.FEEDBACK_COLUMNS, *fb.columns]))).astype(object).fillna("").sort_values("日時")
    return fb.groupby("受付ID").agg(評価=("評価", "last"), 理由=("理由", lambda s: "、".join(x for x in s if x)),
                                   コメント=("コメント", lambda s: " / ".join(x for x in s if x))).reset_index()


def report(log: pd.DataFrame, fb: pd.DataFrame) -> List[str]:
    n = len(log)
    out = [f"質問数: {n}"]
    if not n:
        return out
    counts = log["結果"].value_counts()
    for k in (logbook.ANSWERED, logbook.PARTIAL, logbook.REJECTED, logbook.FAILED):
        out.append(f"  {k}: {counts.get(k, 0)}（{counts.get(k, 0) / n:.0%}）")
    out.append("回答の種類: " + "、".join(f"{k} {v}" for k, v in log["回答の種類"].value_counts().items()))
    for col, unit in (("所要秒", "秒"), ("概算費用（円）", "円")):
        v = pd.to_numeric(log[col], errors="coerce")
        out.append(f"{col}: 平均 {v.mean():.2f}{unit}、合計 {v.sum():.2f}{unit}" if col.startswith("概算") else f"{col}: 平均 {v.mean():.1f}{unit}")
    f = latest_feedback(fb)
    if len(f):
        good, bad = (f["評価"] == "役に立った").sum(), (f["評価"] == "役に立たなかった").sum()
        out.append(f"評価: {len(f)}件（質問の{len(f) / n:.0%}）。役に立った {good}、役に立たなかった {bad}")
        reasons = pd.Series([r for rs in f["理由"] for r in rs.split("、") if r]).value_counts()
        if len(reasons):
            out.append("  よくなかった理由: " + "、".join(f"{k} {v}" for k, v in reasons.items()))
    return out


def candidates(log: pd.DataFrame, fb: pd.DataFrame) -> pd.DataFrame:
    f = latest_feedback(fb)
    merged = log.merge(f, on="受付ID", how="left").astype(object).fillna("")
    bad = merged[(merged["結果"] != logbook.ANSWERED) | (merged["評価"] == "役に立たなかった")]
    return bad.drop_duplicates("質問", keep="last")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="この日以降のログだけ（例: 2027-01-01）")
    args = ap.parse_args()
    log, fb, where = load()
    if not log.empty and args.since:
        log = log[log["日時"] >= args.since]
    print(f"ログの読み込み元: {where}")
    print("\n".join(report(log, fb)))
    if log.empty:
        return
    bad = candidates(log, fb)
    with open(OUT, "w", encoding="utf-8") as fh:
        for _, r in bad.iterrows():
            fh.write(json.dumps({
                "id": f"log-{r['受付ID']}", "category": "from_log", "question": r["質問"], "previous_request": None,
                "expected": None,  # 見直して正解を入れる（例: {"action": "data", "must_call": ["demand_baseline"], "must_contain": []}）
                "log": {k: r[k] for k in ("結果", "回答の種類", "グラフ", "呼んだ集計", "対応外・エラーの理由", "中の経路", "評価", "理由", "コメント")
                        if k in r and r[k] != ""},
            }, ensure_ascii=False) + "\n")
    print(f"\n改善の候補 {len(bad)} 件を {OUT.relative_to(ROOT)} に書きました")
    for _, r in bad.head(20).iterrows():
        tag = r["結果"] + (f" / {r['評価']}" if r.get("評価") else "")
        print(f"  [{tag}] {r['質問']}")


if __name__ == "__main__":
    main()
