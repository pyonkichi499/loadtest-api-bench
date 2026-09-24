from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from loadtest_api.config import Settings


@pytest.fixture(autouse=True)
def _clear_app_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """開発者のシェルに設定された APP_ 環境変数の影響を受けないようにする。"""
    import os

    for key in list(os.environ):
        if key.startswith("APP_"):
            monkeypatch.delenv(key)
    yield


def _settings(**kwargs: Any) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]


# --- DB 接続情報の必須チェック ---


def test_sqliteは追加の接続情報なしで設定できる() -> None:
    settings = _settings(db_type="sqlite")
    assert settings.db_type == "sqlite"


def test_cloud_sqlでDSN未設定なら設定エラーになる() -> None:
    with pytest.raises(ValidationError, match="cloud_sql_dsn"):
        _settings(db_type="cloud_sql")


def test_cloud_sqlでDSNを設定すれば設定できる() -> None:
    settings = _settings(db_type="cloud_sql", cloud_sql_dsn="postgresql+asyncpg://u:p@h/db")
    assert settings.cloud_sql_dsn == "postgresql+asyncpg://u:p@h/db"


@pytest.mark.parametrize("missing", ["spanner_project", "spanner_instance", "spanner_database"])
def test_spannerで接続情報が不足していれば設定エラーになる(missing: str) -> None:
    values = {
        "spanner_project": "p",
        "spanner_instance": "i",
        "spanner_database": "d",
    }
    values.pop(missing)
    with pytest.raises(ValidationError, match=missing):
        _settings(db_type="spanner", **values)


@pytest.mark.parametrize("missing", ["bigquery_project", "bigquery_dataset"])
def test_bigqueryで接続情報が不足していれば設定エラーになる(missing: str) -> None:
    values = {"bigquery_project": "p", "bigquery_dataset": "d"}
    values.pop(missing)
    with pytest.raises(ValidationError, match=missing):
        _settings(db_type="bigquery", **values)


def test_未対応のdb_typeは設定エラーになる() -> None:
    with pytest.raises(ValidationError):
        _settings(db_type="mysql")


# --- ログ形式 ---


@pytest.mark.parametrize("log_format", ["text", "json"])
def test_log_formatにtextとjsonを指定できる(log_format: str) -> None:
    assert _settings(log_format=log_format).log_format == log_format


def test_log_formatにtextとjson以外を指定すると設定エラーになる() -> None:
    with pytest.raises(ValidationError):
        _settings(log_format="yaml")


# --- コネクションプール ---


@pytest.mark.parametrize(
    ("field", "value"),
    [("pool_size", 0), ("max_overflow", -1), ("pool_timeout", 0)],
)
def test_コネクションプール設定に範囲外の値を指定すると設定エラーになる(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


# --- .env ファイル ---


def test_envファイルから設定を読み込める(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("APP_LOG_FORMAT=json\n")
    monkeypatch.chdir(tmp_path)
    assert Settings().log_format == "json"
