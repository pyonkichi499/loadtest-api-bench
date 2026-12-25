# Cloud Run デプロイ・負荷試験方針（BigQuery 版）

> **これは初期の検討メモです。** 今の試験は `GET /users/{id}` だけを対象にしており、実行手順は [loadtest/README.md](../loadtest/README.md)、DB の比較方針は [BACKEND_COMPARISON.md](BACKEND_COMPARISON.md) が最新です。食い違う場合はそちらを優先します。

BigQuery に 10 万件のシードデータを投入した状態から、Cloud Run へのデプロイ・疎通確認・負荷試験ツール（Locust + 別ツール）による検証までを進めるための作業方針ドキュメントです。

---

## 目次

1. [全体フロー](#1-全体フロー)
2. [Step 1: デプロイ前チェック](#2-step-1-デプロイ前チェック)
3. [Step 2: Cloud Run デプロイ ＆ 疎通確認](#3-step-2-cloud-run-デプロイ--疎通確認)
4. [Step 3: 負荷試験ツールの比較・選定](#4-step-3-負荷試験ツールの比較選定)
5. [Step 4: 負荷試験シナリオと段階設計](#5-step-4-負荷試験シナリオと段階設計)
6. [BigQuery × Cloud Run 検証時の注意点](#6-bigquery--cloud-run-検証時の注意点)
7. [計測・記録するメトリクス](#7-計測記録するメトリクス)
8. [着手前に決めておくこと](#8-着手前に決めておくこと)

---

## 1. 全体フロー

```text
[完了] BigQuery テーブル作成 & 10万件シード投入
  ↓
[Step 1] デプロイ前チェック（テスト / .env / GCP API・IAM）
  ↓
[Step 2] Cloud Run デプロイ（./deploy.sh bigquery）& 4 エンドポイント疎通確認
  ↓
[Step 3] 負荷試験ツール準備（Locust + k6）
  ↓
[Step 4] 段階的負荷試験（ウォームアップ → 低負荷 → 中負荷 → 崩壊点の観察）
  ↓
[Step 5] 結果の記録・振り返り（Cloud SQL / Spanner 比較の基準値にする）
```

---

## 2. Step 1: デプロイ前チェック

### 2.1 コード・テストの確認

```bash
uv run pytest tests/ -v
```

### 2.2 `.env` の設定確認

`./deploy.sh bigquery` は以下の環境変数を必須チェックします。リポジトリ直下の `.env` に実プロジェクトの値を設定し、`direnv`（または `source .env`）で反映します。

```dotenv
GCP_PROJECT_ID=<実際のGCPプロジェクトID>
GCP_REGION=asia-northeast1
GCP_AR_REPOSITORY=loadtest-api

APP_BIGQUERY_PROJECT=<実際のGCPプロジェクトID>
APP_BIGQUERY_DATASET=<作成したデータセット名>
```

### 2.3 GCP 側の前提リソース確認

- [ ] 必要な API が有効化されていること
  ```bash
  gcloud services enable \
    run.googleapis.com \
    cloudbuild.googleapis.com \
    artifactregistry.googleapis.com \
    bigquery.googleapis.com
  ```
- [ ] Artifact Registry リポジトリ（`loadtest-api`）が存在すること
  ```bash
  gcloud artifacts repositories create loadtest-api \
    --repository-format=docker \
    --location=asia-northeast1
  ```
- [ ] Cloud Run 実行サービスアカウントに BigQuery 権限があること
  - `roles/bigquery.jobUser`（クエリジョブ実行用）
  - `roles/bigquery.dataViewer`（テーブル読み取り用）

---

## 3. Step 2: Cloud Run デプロイ ＆ 疎通確認

### 3.1 デプロイ実行

`deploy.sh` は Cloud Build 上で `Dockerfile` をビルドし、Artifact Registry へ push 後、Cloud Run サービス `loadtest-api-bigquery` をデプロイします。

```bash
./deploy.sh bigquery
```

主な Cloud Run 設定（`deploy.sh` のデフォルト）:

| 項目 | 設定値 |
|---|---|
| サービス名 | `loadtest-api-bigquery` |
| リージョン | `asia-northeast1` |
| CPU / メモリ | 1 vCPU / 512Mi |
| インスタンス数 | min: `0` / max: `10` |
| Concurrency | `80` |
| Timeout | `60s` |
| ログ形式 | `APP_LOG_FORMAT=json` |

### 3.2 全 4 エンドポイントの疎通確認

デプロイ完了時に表示される `Service URL` を `BASE_URL` にセットして確認します。

```bash
export BASE_URL="https://loadtest-api-bigquery-xxxxxxxxxx-an.a.run.app"

# 1. ヘルスチェック
curl -i "${BASE_URL}/health"

# 2. 一覧取得（返ってきた id を 1 件取得して変数へ）
USER_ID=$(curl -s "${BASE_URL}/users?limit=5" | jq -r '.[0].id')
echo "USER_ID=${USER_ID}"

# 3. PK 指定 1 件取得
curl -i "${BASE_URL}/users/${USER_ID}"

# 4. 集計（count: 100000 になることを確認）
curl -i "${BASE_URL}/users/stats"
```

### 3.3 確認ポイント

- [ ] 全エンドポイントが HTTP `200` を返すこと
- [ ] レスポンスヘッダーに `X-Process-Time` が付いていること
- [ ] Cloud Logging に JSON 構造化ログ（`method`, `path`, `status_code`, `duration_ms`）が出力されていること
- [ ] `GET /users/stats` の `count` が `100000` であること

---

## 4. Step 3: 負荷試験ツールの比較・選定

本プロジェクトの目的（Locust の習熟 + Cloud Run / DB 特性の比較）に対して、**Locust** と比較・併用するツール候補を整理します。

### 4.1 ツール比較表

| ツール | 実装 / シナリオ言語 | 負荷モデル | 長所 | 短所 |
|---|---|---|---|---|
| **Locust** | Python (gevent) / Python | **Closed Model**（仮想ユーザー数ベース） | ・本リポジトリと同じ Python で書ける<br>・Web UI で負荷をリアルタイム操作・可視化しやすい<br>・状態付きシナリオ（UUID プール取得→ランダム参照）が書きやすい | ・レイテンシ悪化時に RPS が自動で下がるため、一定 RPS の限界計測には工夫が必要<br>・高 RPS 時はマルチワーカーが必要 |
| **k6**（Grafana） | Go / JavaScript (TypeScript) | **Closed / Open 両対応**（`ramping-vus` / `ramping-arrival-rate`） | ・**最有力候補**。Go 製で軽量・高 RPS をローカル 1 台から出せる<br>・**Arrival Rate（指定 RPS 固定）** で叩き続けられ、システムの崩壊点を綺麗に観測できる<br>・`thresholds` で合否判定をコード化でき CI 向き<br>・シングルバイナリで導入が簡単 | ・シナリオは JS/TS<br>・標準 Web UI は Locust ほど対話的ではない（`K6_WEB_DASHBOARD=true` で簡易表示は可能） |
| **oha** / **hey** | Rust / Go / CLI 引数のみ | 定常 RPS / 同時接続数 | ・スクリプト不要でワンライナー実行できる<br>・`oha` はターミナル TUI が見やすい | ・単一 URL 向け。複数エンドポイント比率や動的 UUID 参照には不向き |
| **JMeter** / **Gatling** | Java / Scala | 各種対応 | ・機能豊富、エンタープライズ実績多数 | ・JVM 必須で重く、今回の比較検証にはオーバースペック |

### 4.2 おすすめ構成：**Locust + k6**（＋ 簡易確認に `oha`）

性質の異なる 2 つのツールを使うことで、ツール特性とシステム特性の両方を深く理解できます。

1. **Locust（VU ベース / Closed Model）**
   - 「同時ユーザー数を 10 → 50 → 100 人と増やしたとき、レスポンス時間と実効 RPS がどう推移するか」を Web UI で観察する。
2. **k6（Arrival Rate ベース / Open Model）**
   - 「レイテンシが伸びても 5 → 10 → 20 → 50 RPS を送り続けたとき、どの RPS でタイムアウトやエラーが崩壊するか」を厳密に計測する。
3. **oha（任意・デプロイ直後の 30 秒チェック）**
   - 例: `oha -z 15s -q 2 "${BASE_URL}/health"` でベースラインレイテンシを即確認する。

---

## 5. Step 4: 負荷試験シナリオと段階設計

### 5.1 エンドポイント実行比率（案）

API の特性ごとに差が見えるよう、以下の比率を基本シナリオとします（今後の Cloud SQL / Spanner でも同じ比率で比較）。

| エンドポイント | 比率 | 狙い・パラメータ工夫 |
|---|---:|---|
| `GET /health` | 10% | Cloud Run 単体のベースライン比較用 |
| `GET /users/{id}` | 50% | 起動時に `/users?limit=1000` で UUID プールを取得しランダム参照 |
| `GET /users?limit=100` | 25% | 一覧取得・レスポンスサイズの影響 |
| `GET /users/stats` | 15% | 集計クエリ（`COUNT`, `AVG`）による全件スキャン負荷 |

### 5.2 段階的負荷プラン（BigQuery 向け）

最初から 100 RPS を当てず、段階ごとに区切って挙動とコストを確認します。

| フェーズ | 目的 | 目安負荷 | 時間 |
|---|---|---|---|
| **0. ウォームアップ** | コールドスタート除外・接続初期化 | 1〜2 RPS（VU: 2） | 30 秒 |
| **1. 低負荷ベースライン** | 正常時のレイテンシ計測 | 2〜5 RPS（VU: 5） | 1 分 |
| **2. 中負荷** | Cloud Run スケール・レイテンシ悪化の兆候確認 | 10〜20 RPS（VU: 20） | 1〜2 分 |
| **3. 限界・崩壊点観察** | BigQuery 同時クエリ上限 / タイムアウト発生の確認 | 50〜100 RPS（VU: 50〜100） | 1 分 |

---

## 6. BigQuery × Cloud Run 検証時の注意点

### 6.1 BigQuery クエリキャッシュの影響
- BigQuery はデフォルトで**同一 SQL の結果を 24 時間キャッシュ**します。
- `GET /users/stats` や固定パラメータの `/users?limit=100` を連打するとキャッシュヒットして実スキャンより大幅に速く（0 バイトスキャンで）返ります。
- **方針**:
  - 負荷試験ではキャッシュを使わない。`APP_BIGQUERY_USE_QUERY_CACHE=false`（API の既定）で切る。
  - キャッシュありの挙動を見たいときだけ `true` にして再デプロイする。

### 6.2 コストと無料枠の安全ライン
- 10 万件テーブルの実データは約 10MB で、BigQuery オンデマンド課金の最小単位も **1 クエリ 10MB** です。
- 月間無料枠 1TB ≒ **約 10 万クエリ**まで無料ですが、高 RPS で長時間回し続けると無料枠を超過します。
- **安全対策**:
  - 1 回の試験は **30 秒〜2 分** に区切る。
  - 試験後に BigQuery コンソール（または `INFORMATION_SCHEMA.JOBS`）で処理バイト数を確認する。

### 6.3 同時クエリ上限とコールドスタート
- BigQuery のインタラクティブクエリ同時実行上限はデフォルト **100 並列**（プロジェクト単位）です。これを超えるとキュー待ち・レイテンシ急増・タイムアウトが発生します（OLAP の崩壊パターンとして観察対象）。
- Cloud Run は `min-instances=0` のため、初回リクエストにコールドスタートが混ざります。必ずウォームアップと本計測を分けます。

### 6.4 検証後の片付け（セキュリティ・課金）
- `deploy.sh` は `--allow-unauthenticated` で公開されるため、検証が終わってしばらく使わない場合は Cloud Run サービスを削除するか認証必須へ変更しておくと安全です。

---

## 7. 計測・記録するメトリクス

`docs/ROADMAP.md` に沿って、試験ごとに以下を記録します。

| カテゴリ | 記録項目 | 取得元 |
|---|---|---|
| 試験条件 | ツール名、VU / 目標 RPS、実行時間、キャッシュ有無 | 負荷試験スクリプト設定 |
| クライアント結果 | 実効 RPS、p50 / p95 / p99 レイテンシ、エラー率、ステータス内訳 | Locust / k6 レポート |
| Cloud Run | インスタンス数推移、CPU / メモリ使用率、コンテナ同時実行数 | Cloud Monitoring / Cloud Run コンソール |
| BigQuery | 処理バイト数、クエリ実行時間、同時実行数 / キュー待ち | BigQuery ジョブ履歴 / `INFORMATION_SCHEMA.JOBS` |

---

## 8. 着手前に決めておくこと

- [x] **もう 1 つのツール**: **k6** を採用（上限探しは k6、確かめは Locust）。実行手順は [loadtest/README.md](../loadtest/README.md)
- [x] **負荷試験スクリプトの配置場所**: 案 A（`loadtest/`）を採用
  - 案 A: まずこのリポジトリ内（`loadtest/locust/`, `loadtest/k6/`）に置いて素早く試す
  - 案 B: `docs/ROADMAP.md` どおり最初から別リポジトリを作成する
- [x] **BigQuery クエリキャッシュ**: 使わない（`APP_BIGQUERY_USE_QUERY_CACHE=false`）
