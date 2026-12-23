"""「AIに質問する」の利用ログ。質問1回ごとに1行、利用者の評価（役に立った / 立たなかった）を別の1行で残す。

保存先:
- スプレッドシート: 環境変数（.env）か st.secrets の ASSISTANT_LOG_SPREADSHEET_ID があれば、そのスプレッドシートの
  「ログ」「評価」シートに1行ずつ追記する（シートが無ければ見出しつきで作る）。サービスアカウントに編集権限が必要
- ローカル: 設定が無いとき、またはスプレッドシートへの書き込みに失敗したときは data/logs/ の JSONL に書く

書き込みは画面を待たせないよう、別スレッドで行う。失敗しても画面には影響させない（print するだけ）。
ログの使い方は docs/nl_chart_assistant/operations.md。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[3]
LOCAL_DIR = ROOT / "data" / "logs"
SHEET_ID_KEY = "ASSISTANT_LOG_SPREADSHEET_ID"

LOG_SHEET = "ログ"
LOG_COLUMNS = [
    "受付ID", "日時", "質問", "結果", "回答の種類", "回答文", "文章の出どころ", "グラフ", "引数", "強調", "呼んだ集計",
    "期間の解釈", "対応外・エラーの理由", "照合に落ちた数値", "中の経路", "所要秒", "判断の秒", "判断役の入力トークン",
    "LLMの入力トークン", "LLMの出力トークン", "概算費用（円）",
]
FEEDBACK_SHEET = "評価"
FEEDBACK_COLUMNS = ["受付ID", "日時", "評価", "理由", "コメント", "質問", "結果"]

# 結果の区分（「対応できたか」）
ANSWERED, PARTIAL, REJECTED, FAILED = "回答できた", "一部（定型文）", "対応外", "エラー"


def new_request_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sheet_id() -> str:
    from src.components.assistant.fallback import c  # .env の読み込み

    c.load_env()
    sid = os.environ.get(SHEET_ID_KEY, "")
    if not sid:
        try:
            import streamlit as st

            sid = st.secrets.get(SHEET_ID_KEY, "")
        except Exception:  # noqa: BLE001
            sid = ""
    return sid


_KEY_LIKE = re.compile(r"\b(?:sk|ts)-[A-Za-z0-9_\-*.…]{6,}")
_HTTP_BODY = re.compile(r"(\b\d{3}\b[^:\n]*?)\s+https?://\S+\s*::.*", re.S)  # HttpError の「状態 URL :: 本文」


def redact(text: str) -> str:
    """ログに残す文から、API の応答本文と鍵らしき文字列を除く（エラー文に、一部を伏せた鍵などが入ることがある）。"""
    if not text.lstrip().startswith(("{", "[")):  # JSON にしたセル（引数・経路など）は、後ろの項目まで消さないよう本文の除去をしない
        text = _HTTP_BODY.sub(r"\1", text)
    return _KEY_LIKE.sub("[鍵は省略]", text)


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list, tuple)):
        v = json.dumps(v, ensure_ascii=False)
    return redact(v) if isinstance(v, str) else v


def _write_local(name: str, record: Dict[str, Any]) -> None:
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    record = {k: redact(v) if isinstance(v, str) else v for k, v in record.items()}
    with open(LOCAL_DIR / f"{name}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _append_to_sheet(sheet_id: str, title: str, columns: List[str], record: Dict[str, Any]) -> None:
    from src.components.utils.common.SpreadSheets import SpreadSheets

    book = SpreadSheets().gs.open_by_key(sheet_id)
    try:
        ws = book.worksheet(title)
    except Exception:  # noqa: BLE001  (シートが無い)
        ws = book.add_worksheet(title=title, rows=1000, cols=len(columns))
        ws.append_row(columns, value_input_option="RAW")
    ws.append_row([_cell(record.get(col)) for col in columns], value_input_option="RAW")


def _save(local_name: str, title: str, columns: List[str], record: Dict[str, Any], background: bool) -> None:
    def run() -> None:
        sid = _sheet_id()
        if sid:
            try:
                _append_to_sheet(sid, title, columns, record)
                return
            except Exception as e:  # noqa: BLE001
                print(f"[assistant log] スプレッドシートに書けませんでした（ローカルに保存します）: {e}")
        try:
            _write_local(local_name, record)
        except Exception as e:  # noqa: BLE001
            print(f"[assistant log] ログを保存できませんでした: {e}")

    if background:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()


def save_log(record: Dict[str, Any], background: bool = True) -> None:
    _save("assistant_log", LOG_SHEET, LOG_COLUMNS, record, background)


def save_feedback(record: Dict[str, Any], background: bool = True) -> None:
    _save("assistant_feedback", FEEDBACK_SHEET, FEEDBACK_COLUMNS, record, background)


def outcome(kind: str, text_source: Optional[str], error: Optional[str]) -> str:
    """結果の区分。kind: chart / data / reject / error。text_source: 文章の出どころ（llm / template）"""
    if kind == "reject":
        return REJECTED
    if kind == "error" or error:
        return FAILED
    return ANSWERED if text_source == "llm" else PARTIAL
