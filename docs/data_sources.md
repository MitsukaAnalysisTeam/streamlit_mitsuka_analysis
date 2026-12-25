# データ取得元・利用箇所ドキュメント

この分析サイト（`streamlit_mitsuka_analysis`）が**どこからデータを取得し、各ページでどう加工・表示しているか**をまとめた資料です。

## 1. 全体方針

- **ローカルに CSV データは置かない。** 売上・日報・販売数・需要予測は、すべて Google スプレッドシートから直接読み込む（分類定義のみ `data/json/*.json` を使用）。
- **需要予測モデルは Streamlit 側では動かさない。** 別リポジトリ `MitsukaAnalysisTeam/Mitsuka_ML_Model` が GCP（Cloud Run Jobs `mitsuka-forecast` + Cloud Scheduler）で毎日 **04:00 JST** に実行し、スプレッドシート「麺量予測AI」へ結果を書き出す。このアプリはそのシートを読むだけにする。
- 認証情報は `src/components/utils/common/SpreadSheets.py` が一元的に解決する（§3）。

---

## 2. データ取得元・書き込み先の一覧

| 論理名 / スプレッドシート名 | Google Drive フォルダ ID / Spreadsheet ID | ワークシート | 読み/書き | 更新元 | 主に使うページ |
| --- | --- | --- | --- | --- | --- |
| **麺量予測AI** | Spreadsheet ID: `15rZWG1yYTFZ0bob-4IZVsAZJHtC-Qebgy7sNGPQmd2U` | `需要予測` | 読 | `Mitsuka_ML_Model`（毎日 04:00 JST 自動更新） | 麺の需要予測（必要玉数カード・日別グラフ・おすすめ発注玉数） |
| **麺量予測AI** | 同上 | `予測履歴` | 読 | 同上 | 麺の需要予測（予測の当たり具合） |
| **麺量予測AI** | 同上 | `販売実績` | 読 | 同上 | 麺の需要予測（予測の当たり具合） |
| **麺量予測AI** | 同上 | `入力チェック` | 読 | 同上 | 麺の需要予測（入力データの確認事項表示） |
| **日報_all** | Folder ID: `1zPbemG8PafxBNUAmsIkqTNM_4RSBh3lZ` | `シート1` | 読 | 店舗日報の集計 | 日報分析、月別分析、曜日別分析、年間分析 |
| **客数_sum** | Folder ID: `1Kbu-rDXUcROQgkH-_xcsz3ItjxfCWz2y` | `シート1` | 読 | 時間帯別の集計 | 時間別分析 |
| **売上_sum** | Folder ID: `1Kbu-rDXUcROQgkH-_xcsz3ItjxfCWz2y` | `シート1` | 読 | 時間帯別の集計 | 時間別分析 |
| **バリエーション別販売数_all** | Folder ID: `1PcE7B214T7bm-BaRqOlmH2WjI2PjyA88` | `シート1` | 読 | 旧POS（〜2026-05-31）の日次集計 | ラーメン、ランチ分析、アルコール |
| **バリエーション別売上_all** | Folder ID: `1PcE7B214T7bm-BaRqOlmH2WjI2PjyA88` | `シート1` | 読 | 旧POS（〜2026-05-31）の日次集計 | ラーメン、ランチ分析、アルコール |
| **会計別_全期間まとめ** | Folder ID: `1Mo_iHgAY_hywn2liUfZ07N636EMpcPC8` | `シート1` | 読 | 新POS（Airレジ、2026-06-01〜）の生明細まとめ | ラーメン、ランチ分析、アルコール |
| **フィードバック保存用シート** | Spreadsheet ID: `1fD72LURrehID1rGWbDn2bzD0Okt0LMORMM2dHJQlXbs` | `シート1` | 読/書 | このアプリのホーム画面フォーム | ホーム |
| **ローカル分類 JSON** | `data/json/menu.json`, `lunch.json`, `diner.json`, `midnight.json` | — | 読 | スプレッドシートから書き出した定義ファイル | ラーメン、ランチ分析、アルコール |

> `麺量予測AI` の各列仕様や更新ルールは、ML 側の仕様書 [Mitsuka_ML_Model/docs/streamlit_demand_forecast.md](https://github.com/MitsukaAnalysisTeam/Mitsuka_ML_Model/blob/main/docs/streamlit_demand_forecast.md) も参照。

---

## 3. 認証とキャッシュの仕組み

### 認証（`src/components/utils/common/SpreadSheets.py`）
1. **本番（Streamlit Community Cloud 等）**: `st.secrets["GOOGLE_CLOUD_KEY"]` のサービスアカウント JSON を読む。
2. **ローカル開発**: `st.secrets` が無い場合は `data/config/` 配下のサービスアカウント鍵 JSON（Git 管理外）を読む。
3. 必要なスコープは Google Sheets と Google Drive の読み書き（フォルダID＋シート名での検索に Drive API を利用）。

### キャッシュ
| 対象 | 仕組み | 更新タイミング |
| --- | --- | --- |
| **麺の需要予測**（`DemandForecastUtils.py`） | `@st.cache_data(ttl=3600)`（1時間キャッシュ） | 04:00 JST に ML ジョブがシートを更新 → 05:00 JST までにキャッシュが切れて新しい予測が反映される。営業日の切り替わり（`BUSINESS_DAY_CUTOFF_HOUR = 5`）も 05:00 JST に合わせてあり、0時台に開いても前日の営業日として扱う |
| **日報系・メニュー分析系**（`src/components/pages/analytics.py`） | `@st.cache_resource` | アプリプロセス起動時に1回だけ取得し、メモリ上の辞書（年 → 月 → DataFrame）に保持する |

---

## 4. 各ページのデータ取得と使い方

### 4.1 麺の需要予測（`src/components/pages/demand_forecast.py`）
- **コード**: `src/components/utils/demand_forecast/DemandForecastUtils.py`、`src/components/charts/demand_forecast/DemandForecastCharts.py`
- **データ**: `麺量予測AI` の `需要予測`・`予測履歴`・`販売実績`・`入力チェック`
- **加工と表示**:
  - **必要玉数と日別グラフ**: `需要予測` から `target_date > business_today()` の営業日だけを取り出す（カテゴリ別の杯数列は使わず、`細麺`・`中太麺`・`平打ち麺` の玉数列のみ利用）。期間合計は「足してから麺種ごとに切り上げ、切り上げた3種の和を合計にする」。賄いは含めない。
  - **おすすめ発注玉数**: 入力された在庫と納品日から、納品日以降の需要を積み上げ、180玉 / 360玉ロットで3麺種がなるべく同じ時点で切れるように二分探索で割り振る。麺種ごとの内訳は10玉単位に丸める（合計はロットのまま）。
  - **予測の当たり具合**: `予測履歴` について予測日ごとに対象日を昇順にランク付けして「何営業日前（`lead`）」を算出し、`販売実績`（3種合計0の臨時休業日は除外）と `target_date` で突き合わせる。日次 WAPE（`|予測 − 実績| の合計 ÷ 実績の合計`）と偏り（`予測の合計 ÷ 実績の合計 − 1`）を表示する。
  - **異常・更新遅れの確認**: `需要予測` の最新 `forecast_date` が営業日より古い場合は更新遅れの警告を出す。`入力チェック` に「問題なし」以外の行がある場合は確認事項として表示する。

### 4.2 日報分析・月別分析・曜日別分析・年間分析
- **コード**: `src/components/utils/daily_report/DailyReportAnalysisUtils.py`、`YearlyReportAnalysisUtils.py`、`src/components/charts/daily_report/`
- **データ**: `日報_all`（`シート1`）
- **加工と表示**:
  - 取得後に `日付` 列を DatetimeIndex に変換し、通貨記号（`¥`）・`人`・カンマ・`#DIV/0!` を除いて数値化する。`jpholiday` で法定祝日を「祝日」に書き換え、年 → 月の辞書へ分割する。
  - **日報分析**: 選択した月の日別（昼・夜積み上げ）の売上・客数・客単価。
  - **月別分析**: 全期間の月ごとの合計・平均（売上・客数・客単価）。
  - **曜日別分析**: 2つの月を選び、水〜日・祝日ごとの平均値と増減率を比較。
  - **年間分析**: 2022年以降〜最新年の合計客数・合計売上・日次平均（客数・売上・客単価）を集計して表示。

### 4.3 時間別分析
- **コード**: `src/components/utils/daily_report/HourlyReportAnalysisUtils.py`、`src/components/charts/daily_report/HourlyReportAnalysisCharts.py`
- **データ**: `客数_sum`・`売上_sum`（`シート1`）
- **加工と表示**:
  - `11時`〜`23時` の列を取り出し、全時間帯が0の行を除いて数値化する。曜日列（水〜日）を付けて月別辞書へ分割し、選択した月・曜日（または全体）の平均推移および2条件比較の棒グラフを表示する。

### 4.4 ラーメン・ランチ分析・アルコール
- **コード**: `src/components/utils/menu_analysis/`（5段階パイプライン）、`src/components/charts/menu_analysis/`
- **データ**: `バリエーション別販売数_all`・`バリエーション別売上_all`（〜2026-05-31）、`会計別_全期間まとめ`（2026-06-01〜）、`data/json/menu.json`・`lunch.json`・`diner.json`・`midnight.json`
- **加工と表示**:
  - 2026-06-01 の POS 切り替えをまたいで新旧データを同じカテゴリに統合する。`menu.json` の `flag`（`1`=ラーメン、`2`=セット、`3`=その他フード、`4`=アルコール、`4.1`=ビール、`4.2`=秋鹿、`4.3`=ワイン）と `item`（表記揺れを含む商品名）を対応表として使う。
  - `会計別_全期間まとめ` は `RamenTransactionUtils` と `AlcoholTransactionUtils` で共有の `LoaderAfter202606` を使い回し、重複取得を避けている。
  - 詳しい5段階の構造は [`src/components/utils/menu_analysis/README.md`](../src/components/utils/menu_analysis/README.md) を参照。

### 4.5 ホーム（フィードバック送信）
- **コード**: `src/components/pages/home.py`、`src/components/utils/common/SpreadSheets.py`（`write_feedback`）
- **データ**: フィードバック保存用スプレッドシート（`1fD72LURrehID1rGWbDn2bzD0Okt0LMORMM2dHJQlXbs` の `シート1`）
- **加工と表示**: フォームに入力された意見を、送信日時（`date`）と本文（`text`）の2列で追記保存する。

---

## 5. トラブル確認の目安

- **「麺の需要予測」の更新日が古い**: GCP の `mitsuka-forecast` ジョブ（毎日 04:00 JST）が止まっていないか確認する（`Mitsuka_ML_Model/deploy/README.md`）。
- **新しいメニューがグラフに出ない**: `data/json/menu.json` の `item` に商品名が登録されているか確認する。
- **データが読み込めない・空になる**: 対象スプレッドシートの共有先にサービスアカウントが入っているか、フォルダID・シート名が変わっていないか確認する。
