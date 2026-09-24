# ローカル起動・API疎通確認

BigQuery / Cloud SQL / Spannerを用意せず、SQLiteファイルを使ってAPIを起動し、
全エンドポイントの基本動作を確認する手順です。

## 確認できる範囲

- FastAPIアプリケーションの起動
- APIルーティングとクエリパラメータのバリデーション
- SQLiteを使ったユーザー取得、一覧、検索、集計
- Swagger UI
- `X-Process-Time`レスポンスヘッダー

以下はこの手順の対象外です。

- BigQuery / Cloud SQL / Spannerへの接続
- Cloud Runへのデプロイ
- Locustによる負荷試験

## 1. 前提条件

- Python 3.12以上
- uv
- `curl`
- `jq`

```bash
python --version
uv --version
curl --version
jq --version
```

## 2. 依存関係のインストール

リポジトリのルートディレクトリで実行します。

```bash
uv sync
```

## 3. SQLiteテストデータの作成

`seed.db`にテーブルを作成し、確認用データを1000件投入します。
このコマンドは既存の`seed.db`内の`users`テーブルを削除して再作成します。

```bash
uv run python scripts/seed.py \
  --db-type sqlite \
  --sqlite-path seed.db \
  --count 1000 \
  --seed 42
```

成功時は最後に次のメッセージが表示されます。

```text
完了: 1000 件のユーザーデータを投入しました。
```

> `APP_SQLITE_PATH`を指定せずに起動すると、デフォルトのインメモリSQLiteが
> 使用されます。インメモリDBにはテーブルが作成されていないため、
> `/health`以外の確認には必ず`seed.db`を指定してください。

## 4. APIの起動

```bash
APP_DB_TYPE=sqlite \
APP_SQLITE_PATH=seed.db \
APP_LOG_FORMAT=text \
uv run uvicorn loadtest_api.main:app --reload
```

次のような起動ログが表示され、プロセスが終了せず待機すれば起動成功です。

```text
Uvicorn running on http://127.0.0.1:8000
```

このターミナルは起動したままにし、以降のコマンドは別のターミナルで実行します。

## 5. API疎通確認

### ヘルスチェック

```bash
curl -i http://127.0.0.1:8000/health
```

期待値:

- HTTPステータス: `200`
- JSON: `{"status":"ok"}`
- レスポンスヘッダーに`x-process-time`が含まれる

### ユーザー一覧

```bash
curl -sS "http://127.0.0.1:8000/users?limit=3" | jq
```

期待値:

- HTTPステータス: `200`
- 3件のユーザーが返る
- 各ユーザーに`id`、`name`、`age`、`email`が含まれる

### UUIDによる1件取得

一覧から先頭ユーザーのUUIDを取得してリクエストします。

```bash
USER_ID="$(
  curl -sS "http://127.0.0.1:8000/users?limit=1" |
    jq -r '.[0].id'
)"

curl -sS "http://127.0.0.1:8000/users/${USER_ID}" | jq
```

期待値:

- HTTPステータス: `200`
- レスポンスの`id`が`USER_ID`と一致する

### 名前検索

シードデータから実在する名前の一部を取得して検索します。

```bash
SEARCH_NAME="$(
  curl -sS "http://127.0.0.1:8000/users?limit=1" |
    jq -r '.[0].name | split(" ")[0]' |
    jq -sRr @uri
)"

curl -sS \
  "http://127.0.0.1:8000/users/search?name=${SEARCH_NAME}" |
  jq
```

期待値:

- HTTPステータス: `200`
- 1件以上のユーザーが返る

### 統計情報

```bash
curl -sS http://127.0.0.1:8000/users/stats | jq
```

期待値:

- `count`が`1000`
- `avg_age`が`18`から`80`の範囲内

`avg_age`の具体的な値は生成データにより異なります。

### バリデーションエラー

```bash
curl -i "http://127.0.0.1:8000/users?limit=0"
curl -i "http://127.0.0.1:8000/users/search"
curl -i "http://127.0.0.1:8000/users/not-a-uuid"
```

いずれもHTTPステータス`422`が返れば正常です。

### 存在しないユーザー

```bash
curl -i "http://127.0.0.1:8000/users/00000000-0000-4000-8000-000000000000"
```

HTTPステータス`404`と`{"detail":"User not found"}`が返れば正常です。

## 6. Swagger UI

ブラウザで次を開きます。

```text
http://127.0.0.1:8000/docs
```

各エンドポイントの`Try it out`から同じ確認を実行できます。

## 7. 自動テスト

API疎通確認とは別に、リポジトリの自動テストも実行します。

```bash
uv run pytest tests/ -v
```

すべて`PASSED`となれば正常です。

手順3〜5（シード投入・起動・全エンドポイント確認・SIGTERMでの停止）は
`tests/test_smoke.py`で自動化されており、上記コマンドに含まれます。
スモークテストを除いて実行する場合は`-m "not smoke"`を指定してください。

## 8. 終了・後片付け

APIを起動したターミナルで`Ctrl+C`を押します。

確認用DBが不要になった場合は削除します。

```bash
rm seed.db
```

## トラブルシューティング

### `/users`で`no such table: users`が返る

`APP_SQLITE_PATH=seed.db`を指定せずに起動した可能性があります。
APIを停止し、手順3からやり直してください。

### ポート8000が使用中

別のポートで起動します。

```bash
APP_DB_TYPE=sqlite \
APP_SQLITE_PATH=seed.db \
APP_LOG_FORMAT=text \
uv run uvicorn loadtest_api.main:app --reload --port 8001
```

この場合、確認URLのポートも`8001`に変更してください。

### `uv: command not found`

[uv](https://docs.astral.sh/uv/getting-started/installation/)をインストールし、
シェルを再起動してから`uv sync`を実行してください。
