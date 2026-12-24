# BigQuery 版 Cloud Run デプロイ手順書

BigQuery に接続する FastAPI バックエンドを、ローカル動作確認から Cloud Run へのデプロイ・疎通確認まで進めるための手順書です。

> **方針**: 最初に `.env` で環境変数を設定・反映し、以降のコマンドはすべて環境変数を参照して **そのままコピペ実行** できるようにしています。  
> また、Step 3 の GCP リソース作成手順は暫定の CLI 手順であり、将来的に Terraform へ移行予定です（[ROADMAP.md](ROADMAP.md) Phase 4）。

---

## Step 1: `.env` の設定と環境変数の反映

プロジェクト ID やデータセット名の指定は **このステップだけ** で行います。

リポジトリ直下の `.env`（未作成なら `cp .env.example .env`）を開き、以下の項目を設定します。

```dotenv
GCP_PROJECT_ID={your-gcp-project-id}
GCP_REGION=asia-northeast1
GCP_AR_REPOSITORY=loadtest-api

APP_BIGQUERY_PROJECT={your-gcp-project-id}
APP_BIGQUERY_DATASET={your-dataset-name}
```

編集後、シェルへ環境変数を反映します。

```bash
# direnv を使用している場合
direnv reload

# direnv を使用していない場合
set -a && source .env && set +a
```

値が反映されていることを確認します（bash / zsh 共通）。

```bash
env | grep -E '^(GCP_|APP_BIGQUERY_)' | sort
```

---

## Step 2: BigQuery テーブルの存在確認

対象プロジェクト・データセットに `users` テーブル（スキーマ: `schemas/bigquery/users.sql`）とシードデータが存在することを確認します。

```bash
# データセット一覧
bq ls --project_id="${APP_BIGQUERY_PROJECT}"

# 対象データセット内のテーブル一覧
bq ls --project_id="${APP_BIGQUERY_PROJECT}" "${APP_BIGQUERY_DATASET}"

# users テーブルのスキーマ・件数確認
bq show "${APP_BIGQUERY_PROJECT}:${APP_BIGQUERY_DATASET}.users"
```

> **補足**: テーブルを別名で作成していた場合は、`users` テーブルへコピーできます（クエリ課金なし・元テーブル保持）。
>
> ```bash
> SOURCE_TABLE="{既存テーブル名}"
> bq cp \
>   "${APP_BIGQUERY_PROJECT}:${APP_BIGQUERY_DATASET}.${SOURCE_TABLE}" \
>   "${APP_BIGQUERY_PROJECT}:${APP_BIGQUERY_DATASET}.users"
> ```

---

## Step 3: GCP 側の前提リソースを用意（初回のみ・将来 Terraform 化対象）

このステップで作成するリソースは、将来 Terraform 管理へ移行する対象です。

- 有効化する API: `run`, `cloudbuild`, `artifactregistry`, `bigquery`, `iam`
- Artifact Registry リポジトリ: `${GCP_AR_REPOSITORY}`（`${GCP_REGION}`）
- Cloud Run 実行用専用 SA: `loadtest-api-bigquery@${GCP_PROJECT_ID}.iam.gserviceaccount.com`
  - 付与する最小権限: `roles/bigquery.jobUser`, `roles/bigquery.dataViewer`

### 3.1 必要な API を有効化

```bash
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  bigquery.googleapis.com \
  iam.googleapis.com \
  --project "${GCP_PROJECT_ID}"
```

### 3.2 Artifact Registry リポジトリを作成

```bash
gcloud artifacts repositories create "${GCP_AR_REPOSITORY}" \
  --project "${GCP_PROJECT_ID}" \
  --repository-format=docker \
  --location="${GCP_REGION}"
```

### 3.3 Cloud Run 実行用の専用サービスアカウントを作成し、最小権限を付与

デフォルトの Compute Engine SA は使用せず、BigQuery 版 Cloud Run 専用のサービスアカウントを作成します（`deploy.sh bigquery` は既定でこの SA を `--service-account` に指定します）。

```bash
SA_NAME="loadtest-api-bigquery"
SA_EMAIL="${SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts create "${SA_NAME}" \
  --project "${GCP_PROJECT_ID}" \
  --display-name "loadtest-api-bigquery Cloud Run 実行用" \
  --description "BigQuery 版 loadtest-api を Cloud Run 上で実行するための最小権限サービスアカウント"

gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/bigquery.jobUser"

gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/bigquery.dataViewer"
```

---

## Step 4: （任意）デプロイ前のローカル動作確認

Cloud Run へデプロイする前に、手元から実 BigQuery へ接続して動作を確認できます（事前に `gcloud auth application-default login` 済みであること）。

### 方法 A: Docker コンテナで起動（Cloud Run に最も近い構成）

```bash
docker build -t loadtest-api-bench:local .

docker run --rm -p 8080:8080 \
  --user "$(id -u):$(id -g)" \
  -v "$HOME/.config/gcloud/application_default_credentials.json:/tmp/adc.json:ro" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/tmp/adc.json \
  -e APP_DB_TYPE=bigquery \
  -e APP_BIGQUERY_PROJECT="${APP_BIGQUERY_PROJECT}" \
  -e APP_BIGQUERY_DATASET="${APP_BIGQUERY_DATASET}" \
  -e APP_LOG_FORMAT=json \
  loadtest-api-bench:local
```

ブラウザで `http://127.0.0.1:8080/docs` を開いて確認します。

### 方法 B: `uvicorn` で直接起動

```bash
APP_DB_TYPE=bigquery \
APP_LOG_FORMAT=text \
uv run --extra bigquery uvicorn loadtest_api.main:app --reload
```

ブラウザで `http://127.0.0.1:8000/docs` を開いて確認します。

---

## Step 5: Cloud Run へデプロイ実行

```bash
./deploy.sh bigquery
```

`deploy.sh` は以下を自動で実行します（初回ビルドは数分かかります）。

1. Cloud Build で `Dockerfile` をビルドし、Artifact Registry へ push
2. Cloud Run サービス `loadtest-api-bigquery`（リージョン: `${GCP_REGION}`）をデプロイ

主な Cloud Run 設定値:

| 項目 | 設定値 |
|---|---|
| サービス名 | `loadtest-api-bigquery` |
| 実行 SA | `loadtest-api-bigquery@${GCP_PROJECT_ID}.iam.gserviceaccount.com` |
| リージョン | `${GCP_REGION}`（既定: `asia-northeast1`） |
| CPU / メモリ | 1 vCPU / 512Mi |
| インスタンス数 | min: `0` / max: `10` |
| Concurrency | `80` |
| Timeout | `60s` |
| ログ形式 | `APP_LOG_FORMAT=json` |

---

## Step 6: デプロイ後の疎通確認

### 方法 A: Swagger UI（`/docs`）で確認

デプロイ完了時に表示された `API docs` の URL をブラウザで開き、各エンドポイントを **Try it out → Execute** で確認します。

1. **`GET /health`**: HTTP `200` / `{"status": "ok"}`、レスポンスヘッダーに `x-process-time` があること
2. **`GET /users`**（`limit=5`）: 5 件返ること（先頭ユーザーの `id` を控える）
3. **`GET /users/{user_id}`**: 控えた `id` を入力して 1 件取得できること
4. **`GET /users/stats`**: `count` が投入件数（例: `100000`）、`avg_age` が `18`〜`80` の範囲であること

### 方法 B: `curl` で確認

`Service URL` もコマンドで自動取得できます。

```bash
BASE_URL=$(gcloud run services describe loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" \
  --region "${GCP_REGION}" \
  --format='value(status.url)')

curl -i "${BASE_URL}/health"
USER_ID=$(curl -sS "${BASE_URL}/users?limit=5" | jq -r '.[0].id')
curl -sS "${BASE_URL}/users/${USER_ID}" | jq
curl -sS "${BASE_URL}/users/stats" | jq
```

あわせて Cloud Logging に JSON 構造化ログ（`method`, `path`, `status_code`, `duration_ms`）が出力されていることを確認します。

---

## トラブルシューティング

### `Not found: Table ... was not found`
- API はテーブル名 **`users`** を固定で参照します。
- `bq ls --project_id="${APP_BIGQUERY_PROJECT}" "${APP_BIGQUERY_DATASET}"` でテーブル名を確認し、別名の場合は Step 2 の `bq cp` で `users` を作成するか、`.env` の `APP_BIGQUERY_DATASET` を見直してください。

### `Error: APP_BIGQUERY_PROJECT is required but not set`（`deploy.sh` 実行時）
- `.env` に値が設定されていないか、シェルへ反映されていません。
- Step 1 の `.env` 編集後に `direnv reload`（または `set -a && source .env && set +a`）を実行してください。

### Cloud Run 上で BigQuery へのアクセスが `403 Access Denied` になる
- Cloud Run 実行サービスアカウントに `roles/bigquery.jobUser` と `roles/bigquery.dataViewer` が付与されているか（Step 3.3）を確認してください。

### ローカル Docker で ADC 認証ファイルの読み取り権限エラーになる
- コンテナは非 root ユーザー（`appuser`）で起動するため、`docker run` に `--user "$(id -u):$(id -g)"` を付けて実行してください。

---

## 検証後の片付け（セキュリティ・課金対策）

`deploy.sh` は `--allow-unauthenticated` で公開されるため、検証が終わってしばらく利用しない場合はサービスを削除しておくと安全です。

```bash
gcloud run services delete loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" \
  --region "${GCP_REGION}"
```
