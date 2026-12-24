# ---- Build stage ----
FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# 依存関係ファイルを先にコピーし、依存パッケージのみインストール（キャッシュ活用）
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra all --no-install-project

# ソースコードをコピーしてプロジェクト本体をインストール
COPY src/ src/
RUN uv sync --locked --no-dev --extra all --no-editable

# ---- Runtime stage ----
FROM python:3.13-slim

WORKDIR /app

# ビルドステージから仮想環境をコピー
COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# 非 root ユーザーを作成して切り替え
RUN groupadd --system appuser && \
    useradd --system --gid appuser --no-create-home appuser
USER appuser

EXPOSE 8080

# Cloud Run は PORT 環境変数でポートを指定する
ENV PORT=8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request, os; urllib.request.urlopen(f'http://localhost:{os.environ.get(\"PORT\", \"8080\")}/health')"

CMD ["sh", "-c", "exec uvicorn loadtest_api.main:app --host 0.0.0.0 --port ${PORT}"]
