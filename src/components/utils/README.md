# utils/ ディレクトリについて

このディレクトリには、Streamlitアプリの各ページが使うデータ取得・加工ロジック（グラフを描く「前」の処理）が入っています。UI表示そのものは`../charts/`が担当し、`utils/`はその材料となるDataFrameを作る役割です。

各スプレッドシートのID・フォルダID・認証・キャッシュ・詳しい加工仕様は [`../../../docs/data_sources.md`](../../../docs/data_sources.md) にまとめています。

## このアプリのページ構成

`src/components/pages/analytics.py`・`demand_forecast.py`・`home.py` のページは、大きく3つのデータ処理グループに分かれます。

| グループ | ページ | 使うデータ |
|---|---|---|
| **需要予測**（`demand_forecast/`） | 麺の需要予測 | スプレッドシート「麺量予測AI」（`需要予測` / `予測履歴` / `販売実績` / `入力チェック`）。`Mitsuka_ML_Model` が毎日04:00 JSTに更新 |
| **日報系**（`daily_report/`） | 日報分析／時間別分析／月別分析／曜日別分析／年間分析 | `日報_all`、`客数_sum`、`売上_sum` |
| **メニュー分析系**（`menu_analysis/`） | ラーメン／ランチ分析／アルコール | `バリエーション別販売数_all`、`バリエーション別売上_all`（〜2026-05-31）、`会計別_全期間まとめ`（2026-06-01〜）、`data/json/*.json` |

需要予測はモデルを動かさず、ML側が書き出したシートを読んで必要玉数・おすすめ発注玉数・当たり具合を計算します（`@st.cache_data(ttl=3600)`）。

日報系は比較的シンプルな構造なので、対応する3クラス（`DailyReportAnalysisUtils`/`HourlyReportAnalysisUtils`/`YearlyReportAnalysisUtils`）がそのまま`daily_report/`に並んでいます。

メニュー分析系は「途中でPOSシステムが切り替わった」という事情があり、新旧2つのデータソースを1つの分類体系にまとめる処理が必要です。そのため`menu_analysis/`の中だけ、処理の段階ごとに5つのサブフォルダに分かれています。詳しくは[`menu_analysis/README.md`](menu_analysis/README.md)を見てください。

## フォルダ一覧

```
utils/
├── common/            # 全ページから使う共通処理
│   ├── SpreadSheets.py   Google Sheets / Drive APIへの低レベルアクセス・フィードバック書き込み
│   └── Json.py           ただのJSONファイル読み込みヘルパー
│
├── demand_forecast/   # 麺の需要予測ページ用
│   └── DemandForecastUtils.py
│
├── daily_report/      # 日報／時間別／月別／曜日別／年間分析ページ用
│   ├── DailyReportAnalysisUtils.py
│   ├── HourlyReportAnalysisUtils.py
│   └── YearlyReportAnalysisUtils.py
│
└── menu_analysis/      # ラーメン／ランチ分析／アルコールページ用（詳細は中のREADME参照）
    ├── s1_data_sources/       生データの読み込み
    ├── s2_classification/     商品名→カテゴリ名の分類ルール
    ├── s3_transaction/        新データ（会計別CSV）だけの集計
    ├── s4_facades/            新旧データの合体
    └── s5_formatting/         グラフ用に1つのDataFrameへ整形
```
