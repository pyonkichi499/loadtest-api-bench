# CLAUDE-JP.md - loadtest-api-bench プロジェクト指示書

## プロジェクト概要

FastAPI で構築した負荷テスト用 API バックエンド。k6 と Locust を使い、Cloud Run 上で Cloud SQL / Spanner / BigQuery のレスポンス特性を比較する。

## 決定済み事項 (変更不可)

以下は検討済みで確定した方針。必ず従うこと:

1. **フレームワーク**: FastAPI
2. **ORM**: SQLAlchemy 2.0
3. **PK**: UUID (Spanner 互換のため全 DB で統一)
4. **クラス設計**: Template Method パターン (案C) — 詳細は `docs/ARCHITECTURE.md`
5. **async/sync**: async インターフェースで統一。Cloud SQL/SQLite は native async、Spanner/BigQuery は `asyncio.to_thread()` でラップ
6. **API 仕様**: api.yaml は仕様参照ドキュメントとして維持。サーバーコード生成 (openapi-generator) は使用せず、手書き実装を `src/loadtest_api/` に配置。api.yaml との整合性は schemathesis 契約テストで検証
7. **テスト**: TDD (t-wada 式 Red-Green-Refactor)。現時点は単体テストのみ (SQLite in-memory)。結合テストは後日追加
8. **DI**:
   - ログ: Cloud Run では構造化 JSON、ローカルでは人間向けフォーマット
   - DB: テスト時は SQLite、本番は実 DB
9. **DB 操作**: Read のみ (Write なし)
10. **シードデータ**: 約 10 万件
11. **リポジトリ**: `loadtest-api-bench` (GitHub public)

## 指示なしに実行しないこと

以下はユーザーが自分で実行する。現在の会話で、その実行をユーザーが明示的に頼んだ場合を除き、実行しないこと。コードの準備、コマンドの提示、`--dry-run` は構わない。

- デプロイ済みのサービスや実 DB への**負荷の実行**: `loadtest.run`、`k6`、`locust`、`oha`、`vegeta`、リクエストの繰り返し
- **デプロイとクラウドの変更**: `./deploy.sh`、リソース・IAM・データを作成・変更・削除する `gcloud` / `bq` コマンド（実 DB への `scripts/seed.py` を含む）
- **課金される BigQuery のクエリ**: `loadtest.bq ids`、`loadtest.bq report`、`--dry_run` なしの `bq query`

読み取りだけのコマンド（`gcloud ... describe` / `list`、`bq show`、`loadtest.bq check`）と、ローカルサーバー（SQLite）への負荷は構わない。

## プロジェクト構成

```
loadtest-api-bench/
├── api.yaml                    # OpenAPI 仕様 (Single Source of Truth)
├── pyproject.toml              # uv プロジェクト設定
├── uv.lock                     # 依存関係ロックファイル (コミット対象)
├── Dockerfile
├── deploy.sh                   # Cloud Run デプロイスクリプト
├── .env.example                # 環境変数テンプレート
├── .github/
│   └── workflows/
│       └── ci.yml              # CI パイプライン
├── scripts/
│   └── seed.py                 # シードデータ生成スクリプト
├── devlog/                     # 開発日誌
├── src/
│   └── loadtest_api/
│       ├── __init__.py
│       ├── main.py             # FastAPI アプリ
│       ├── config.py           # pydantic-settings
│       ├── dependencies.py     # DI プロバイダー
│       ├── logging.py          # ログ形式ファクトリ
│       ├── middleware.py        # リクエスト/レスポンス ミドルウェア
│       ├── models/
│       │   └── user.py         # SQLAlchemy ORM + Pydantic スキーマ
│       ├── api/
│       │   └── users.py        # ルートハンドラ
│       └── repositories/
│           ├── base.py         # DBAccessor (ABC)
│           ├── async_accessor.py  # AsyncDBAccessor
│           ├── sync_accessor.py   # SyncDBAccessor
│           ├── sqlite.py       # SQLiteAccessor
│           ├── cloud_sql.py    # CloudSQLAccessor
│           ├── spanner.py      # SpannerAccessor
│           └── bigquery.py     # BigQueryAccessor
├── tests/
│   ├── conftest.py             # SQLite in-memory fixture
│   ├── test_repositories.py    # Repository 単体テスト
│   ├── test_api_users.py       # API エンドポイントテスト
│   ├── test_middleware.py      # ミドルウェア単体テスト
│   ├── test_logging.py         # ログ単体テスト
│   ├── test_seed.py            # シードスクリプト単体テスト
│   ├── test_api_contract.py    # schemathesis 契約テスト
│   ├── test_openapi_spec.py    # api.yaml と実装 OpenAPI の差分テスト
│   ├── test_config.py          # 設定バリデーションのテスト
│   ├── test_bigquery_accessor.py  # BigQuery 接続設定のテスト
│   ├── test_lifespan.py        # Engine 破棄のテスト
│   ├── test_loadtest.py        # 負荷試験ツールの単体テスト（負荷はかけない）
│   └── test_smoke.py           # uvicorn 実起動のスモークテスト (marker: smoke)
└── loadtest/                   # 負荷試験ツール（k6 / Locust）。loadtest/README.md を参照
```

## 開発コマンド

```bash
uv run pytest tests/ -v        # テスト実行
uv run python scripts/seed.py --db-type sqlite --sqlite-path seed.db --count 100000  # シードデータ生成
uv run uvicorn loadtest_api.main:app --reload  # ローカル開発サーバー起動
```

## 実装状況とロードマップ

初期実装（プロジェクト初期化、`api.yaml`、FastAPI 本体、DI、各 DB Repository、Dockerfile、Cloud Run デプロイスクリプト、および Phase 1 ローカル実行の安定化）は完了済み。
以降のフェーズ（Phase 2 以降: 実 DB 構築・シード投入、DB 別結合テスト、Cloud Run デプロイ再現性確保、`loadtest/` による負荷試験）は `docs/ROADMAP.md` を参照。

## テストメソッド命名規約

日本語でシナリオ名を書く:
```python
def test_ユーザーIDで1件取得できる():
    ...
```

## アーキテクチャ詳細

クラス設計の詳細・コード例・採用理由は `docs/ARCHITECTURE.md` を参照。
