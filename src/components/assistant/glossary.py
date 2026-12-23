"""店の前提知識（用語集）。glossary.md を読んで、LLM のプロンプトに入れる。

用語を足したいときは glossary.md に1行ずつ書き足す（コードの変更は不要）。
"""
from __future__ import annotations

from pathlib import Path

_PATH = Path(__file__).with_name("glossary.md")


def load_glossary() -> str:
    """glossary.md の中身。ファイルが無ければ空文字。"""
    try:
        return _PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def glossary_block() -> str:
    """プロンプトに足す文章。用語集が空なら空文字。"""
    g = load_glossary()
    return f"\n\n# この店の前提知識\n{g}" if g else ""
