"""menu.json の各カテゴリを「麺・一品・アルコール・ソフトドリンク…」の大分類に振り分ける案を作る（確認用の CSV）。

決め方:
1. 新しいレジ（2026年6月〜）で売れたカテゴリは、その商品についているレジのカテゴリー名の販売数で多いほうに従う
   （ラーメン→麺、一品→一品、ビール・秋鹿・ワイン→アルコール、ソフトドリンク→ソフトドリンク。ほかはレジの名前のまま）
2. 6月以降に売れていないカテゴリは、menu.json の flag（1=ラーメン→麺、4=アルコール）に従う。flag もなければ「要確認」
3. レジのカテゴリー名が割れている（多いほうが9割未満）か、flag と食い違うものも「要確認」にする

menu.json は書き換えない。出力の CSV を確認してから、印をつける。
実データ（スプレッドシート）を読むので、初回は 20 秒ほどかかる。

例:
  .venv/bin/python scripts/propose_menu_groups.py            # docs/menu_groups/menu_group_proposal.csv に書く
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from src.components.utils.menu_analysis.s1_data_sources.LoaderAfter202606 import LoaderAfter202606  # noqa: E402
from src.components.utils.menu_analysis.s1_data_sources.LoaderBefore202606 import LoaderBefore202606  # noqa: E402
from src.components.utils.menu_analysis.s2_classification.TransactionAggregator import variety  # noqa: E402
from src.components.utils.menu_analysis.s2_classification.TransactionCategoryMap import TransactionCategoryMap  # noqa: E402

MENU_JSON = ROOT / "data" / "json" / "menu.json"
OUT = ROOT / "docs" / "menu_groups" / "menu_group_proposal.csv"

# レジのカテゴリー名 → 大分類。ここに無い名前（ご飯物・セット・トッピングなど）は、未決なのでレジの名前のまま大分類にする
POS_TO_GROUP = {"ラーメン": "麺", "一品": "一品", "ビール": "アルコール", "秋鹿": "アルコール", "ワイン": "アルコール",
                "ソフトドリンク": "ソフトドリンク"}
FLAG_TO_GROUP = {"1": "麺", "4": "アルコール"}
AGREE = 0.9  # レジのカテゴリー名の多いほうが、この割合以上なら確定

# 6月以降に売れておらず flag もないカテゴリの、名前からの推測（すべて「要確認」のまま出す）。
# 「?」つきは、名前だけでは決めにくいもの
_GUESS_LISTS = {
    "一品": "ピクルス 蒸し鶏 温奴 燻製鮭 鶏焼肉 ハム横山盛り合わせ 厚揚げと醤油麹 ひらたんの発酵唐揚げ 厚揚げ味噌田楽 春野菜といっぽん酢 "
            "スタウト角煮 フィッシュ&チップス 冷奴たまり食べ比べ 本日の粕漬け焼き 水餃子 ラー油ダレの冷奴 シュクメルリチキン 酒母粕のどて煮 "
            "ソーセージ THE粕汁 トマトと塩麹のマリネ 鹿テリーヌ コーンバター 奥鹿レーズンと酒母粕バター 鍋? 味噌鍋? 厚切りチャーシュー? "
            "焼豚? チャーシュー? ひらたん?",
    "ご飯物": "シビ辛丼 チャーハン 限定丼 明太子ご飯 TKGたまり食べ比べ",
    "セット": "ラーメンセット",
    "トッピング": "ネギ味噌? 花椒ソース? 鮎うるかソース?",
    "デザート": "18パフェ 本日のデザート 胡麻団子 いちごの白和えクリーム",
    "ソフトドリンク": "爽醒茶 ミニドリンク 八朔ビネガーソーダ 檸檬ソーダ ラッシー風\u3000八朔ビネガードリンク アンパンマンジュース",
    "アルコール": "ミニアルコール 生ハムと秋鹿のペアリング?",
    "コース": "コーヒーペアリング?",
    "物販": "酒母粕 りんご? 米麹 マルサン味噌 関東屋味噌 味噌玉 秋鹿グッズ しろたまり かあちゃん味噌\u30002年熟成 Tシャツ たまり醤油 "
            "敷島アクセサリー 父の日グラス 山椒醤油 いっぽん酢 山口納豆麹 四味一会 パーカー 心の酢 もめん豆腐 幻蔵 傳右衛門\u3000溜 "
            "お味噌容器 母の日お花 ハチミツ 季節のジャム わら納豆 飲みに行きたいグッズ エコバッグ 山椒オイル らーめん鉢 麻辣たまり "
            "傳右衛門みそ 大豆 糀 母の日セット お味噌作りキット 野良グッズ みりん粕 コーヒードリップパック",
    "その他": "カスタム商品? 17周年祭チケット 定期券 学生さん一品スタンプカード 包装代 味噌ワークショップ",
}
NAME_GUESS = {name.rstrip("?"): (group, name.endswith("?"))
              for group, names in _GUESS_LISTS.items() for name in names.split(" ")}


def main() -> None:
    menu = json.loads(MENU_JSON.read_text(encoding="utf-8"))
    item2cat = {it: k for k, v in menu.items() for it in v.get("item", [])}

    # 新しいレジ: カテゴリごとに、レジのカテゴリー名の販売数を数える
    tx = LoaderAfter202606().get_transactions()
    cmap = TransactionCategoryMap(str(MENU_JSON))
    tx["カテゴリ"] = [cmap.get_category(n, variety(r)) for n, (_, r) in zip(tx["メニュー名"], tx.iterrows())]
    pos = defaultdict(Counter)
    for cat, p, q in zip(tx["カテゴリ"], tx["カテゴリー名"], tx["注文数量"].fillna(0)):
        pos[cat][p] += int(q)

    # 日ごとのメニュー別の表（全期間）: カテゴリごとの販売数の合計と、最後に売れた日
    old = LoaderBefore202606().df_all_num
    num = old.drop(columns=["曜日"], errors="ignore").apply(pd.to_numeric, errors="coerce").fillna(0)
    total, last = Counter(), {}
    for col in num.columns:
        cat = item2cat.get(col)
        if cat is None:
            continue
        s = num[col]
        total[cat] += int(s.sum())
        sold = s[s > 0]
        if len(sold):
            last[cat] = max(last.get(cat, sold.index.max()), sold.index.max())

    rows = []
    for cat, cfg in menu.items():
        flags = cfg.get("flag", [])
        by_flag = next((FLAG_TO_GROUP[f] for f in flags if f in FLAG_TO_GROUP), None)
        counts = pos.get(cat, Counter())
        n = sum(counts.values())
        if n:
            top, top_n = counts.most_common(1)[0]
            group = POS_TO_GROUP.get(top, top)
            share = top_n / n
            basis = f"レジのカテゴリー名「{top}」（{share:.0%}）"
            check = share < AGREE or (by_flag is not None and by_flag != group)
            if by_flag is not None and by_flag != group:
                basis += f"。menu.json の flag では{by_flag}"
        elif by_flag:
            group, basis, check = by_flag, f"menu.json の flag {','.join(flags)}（6月以降の販売なし）", False
        elif cat in NAME_GUESS:
            group, unsure = NAME_GUESS[cat]
            basis, check = "名前からの推測" + ("（決めにくい）" if unsure else "") + "。6月以降の販売がなく、flag もない", True
        else:
            group, basis, check = "", "6月以降の販売がなく、flag もない", True
        rows.append({
            "カテゴリ": cat,
            "大分類の案": group,
            "要確認": "要確認" if check else "",
            "根拠": basis,
            "flag": ",".join(flags),
            "全期間の販売数": total.get(cat, 0),
            "6月以降の販売数": n,
            "最後に売れた日": last[cat].date().isoformat() if cat in last else "",
            "レジのカテゴリー名の内訳": "、".join(f"{k} {v}" for k, v in counts.most_common()),
            "商品名の例": "、".join(cfg.get("item", [])[:4]),
        })

    df = pd.DataFrame(rows).sort_values(["要確認", "大分類の案", "全期間の販売数"], ascending=[False, True, False])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT, index=False, encoding="utf-8-sig")  # Excel・スプレッドシートで文字化けしないよう BOM つき
    print(f"{OUT.relative_to(ROOT)} に {len(df)} 件を書きました")
    print(df.groupby("大分類の案", dropna=False).agg(件数=("カテゴリ", "size"), 全期間の販売数=("全期間の販売数", "sum")).to_string())
    print("要確認:", (df["要確認"] == "要確認").sum(), "件")


if __name__ == "__main__":
    main()
