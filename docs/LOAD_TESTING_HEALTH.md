# `/health` 負荷試験手順書（Docker 版：k6 / Locust / oha / Vegeta）

`GET /health` を対象に、ホストへ負荷試験ツールをインストールせず **Docker だけで** 複数ツール（k6 / Locust / oha / Vegeta）を試すための手順書です。

> **位置づけ**: 本格的な `GET /users/{id}` の比較計測・自動判定・BigQuery 集計は [loadtest/README.md](../loadtest/README.md) を参照してください。  
> こちらは **DB 課金ゼロの `/health`** でツールごとの操作感（GUI / CLI）や Cloud Run 単体のベースライン性能を手軽に確認するための手順です。

---

## 前提条件

- Docker が起動していること（`docker version` で確認）
- Cloud Run を対象にする場合は、`gcloud` 認証済みかつ `.env` の環境変数がシェルへ反映済みであること

環境変数の確認（bash / zsh 共通）:

```bash
env | grep -E '^(GCP_|APP_BIGQUERY_)' | sort
```

未反映の場合は以下で読み込みます。

```bash
# direnv を使用している場合
direnv reload

# direnv を使用していない場合
set -a && source .env && set +a
```

---

## Step 1: 対象 URL（`BASE_URL`）をセット

### パターン A: Cloud Run（BigQuery 版）を対象にする場合

```bash
BASE_URL=$(gcloud run services describe loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" \
  --region "${GCP_REGION}" \
  --format='value(status.url)')
echo "${BASE_URL}"
```

### パターン B: ローカル起動中の API を対象にする場合

```bash
# ローカル Docker の場合は 8080、uvicorn 直接起動の場合は 8000
BASE_URL="http://127.0.0.1:8080"
```

> **補足**: ローカルの `127.0.0.1` を Docker 上の負荷試験ツールから叩く場合は、各 `docker run` コマンドの `-p ...` の代わりに **`--network host`** を付けてください。

---

## Step 2: ツール別の実行手順

### 1. Locust（ブラウザ GUI で対話操作・リアルタイムグラフ）

ブラウザ上からユーザー数・増加ペースを自由に操作でき、リアルタイムのグラフ表示と HTML/CSV レポート出力ができます。

#### Docker で起動

```bash
docker run --rm \
  -p 8089:8089 \
  -v "$(pwd)/loadtest/locust:/mnt/locust:ro" \
  locustio/locust \
  -f /mnt/locust/health.py \
  --host "${BASE_URL}"
```

（ローカルの `uv` を使う場合: `uv run --group loadtest locust -f loadtest/locust/health.py --host "${BASE_URL}"`）

#### Web UI の使い方

1. ブラウザで **`http://127.0.0.1:8089`** を開く
2. 以下を入力して **Start** を押す（目安）:
   - **Number of users**: `20`（1 ユーザーあたり 0.5〜1.0 秒間隔なので約 25〜30 RPS）
   - **Ramp up**: `5`（1 秒あたり 5 ユーザーずつ増加）
   - **Host**: 自動入力済み（`${BASE_URL}`）
3. **Charts** タブで RPS・p50/p95 レイテンシ・ユーザー数推移をリアルタイム観察する
4. 実行中でも右上の **Edit** からユーザー数を動的に増減可能、**Stop** で終了
5. 終了後、**Download Data** タブから HTML レポートや CSV を保存可能

---

### 2. k6（RPS 固定の段階負荷 ＋ ブラウザ Web ダッシュボード ＋ HTML レポート）

シナリオ: `loadtest/k6/health.js`（計 85 秒：5 RPS → 20 RPS → 50 RPS → 0 RPS、合否基準: エラー率 < 1% / p95 < 200ms）

#### Docker で実行（Cloud Run 向け）

```bash
mkdir -p tmp

docker run --rm \
  --user "$(id -u):$(id -g)" \
  -p 5665:5665 \
  -v "$(pwd)/loadtest/k6:/scripts:ro" \
  -v "$(pwd)/tmp:/out" \
  -e BASE_URL="${BASE_URL}" \
  -e K6_WEB_DASHBOARD=true \
  -e K6_WEB_DASHBOARD_HOST=0.0.0.0 \
  -e K6_WEB_DASHBOARD_EXPORT=/out/k6-health-report.html \
  grafana/k6 run /scripts/health.js
```

- **実行中**: ブラウザで **`http://127.0.0.1:5665`** を開くとリアルタイムグラフを表示
- **実行後**: `tmp/k6-health-report.html` にレポートを保存（`tmp/` は `.gitignore` 済み）

---

### 3. oha（スクリプト不要・ターミナル TUI ヒストグラム）

20 RPS × 30 秒をワンライナーで流し、ターミナル上にリアルタイムのグラフとレイテンシ分布を表示します。

```bash
docker run --rm -it ghcr.io/hatoo/oha -z 30s -q 20 "${BASE_URL}/health"
```

---

### 4. Vegeta（スクリプト不要・定常 RPS レポート）

20 RPS × 30 秒の定常負荷を流し、パーセンタイルとステータス内訳をレポート出力します。

```bash
echo "GET ${BASE_URL}/health" | \
  docker run --rm -i peterevans/vegeta \
  sh -c "vegeta attack -rate=20/s -duration=30s | vegeta report"
```

---

## Step 3: 結果で見るべき 4 指標

| 指標 | 見るポイント |
|---|---|
| 実効 RPS（`http_reqs` / `RPS`） | 目標どおりの秒間リクエスト数が出ているか |
| レイテンシ（`p50` / `p95` / `p99`） | コールドスタート除外後の応答時間と、負荷増加時の悪化具合 |
| エラー率（`http_req_failed` / `Failures`） | `0%` であること（`429` / `503` / `504` が出始めたら上限の兆候） |
| レスポンス検証（`checks` / `Failures`） | `status=200` かつ `{"status":"ok"}` が `100%` 通っていること |

あわせて Cloud Run コンソールの「指標」タブで、試験時間帯の **コンテナ インスタンス数 / CPU 使用率 / メモリ使用率** を確認します。

---

## トラブルシューティング

### k6 の `http://127.0.0.1:5665` が開けない
- Docker 内では `-e K6_WEB_DASHBOARD_HOST=0.0.0.0` が必須です。
- 試験完了と同時にコンテナが終了するため、終了後は `tmp/k6-health-report.html` をブラウザで開いて確認します。

### `tmp/k6-health-report.html` 書き出しで `permission denied` になる
- `--user "$(id -u):$(id -g)"` を付けて実行してください。

### k6 の終了コードが `99` になる
- 実行自体は完了していますが、`thresholds`（エラー率 < 1%、p95 < 200ms）のいずれかを満たさなかったことを示します。
