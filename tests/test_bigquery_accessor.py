"""BigQueryAccessor の接続設定のテスト（BigQuery には接続しない）。"""

from typing import Any

import pytest
from sqlalchemy.engine import make_url

from loadtest_api.config import Settings
from loadtest_api.dependencies import _create_accessor, get_db_accessor


@pytest.fixture
def 接続URL(monkeypatch: pytest.MonkeyPatch) -> Any:
    """create_engine に渡された URL を記録する。"""
    urls: list[Any] = []
    monkeypatch.setattr(
        "loadtest_api.repositories.bigquery.create_engine", lambda url: urls.append(make_url(url))
    )
    _create_accessor.cache_clear()
    yield urls
    _create_accessor.cache_clear()


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, db_type="bigquery", bigquery_project="p", bigquery_dataset="d", **values)


def test_既定ではクエリキャッシュを使わない(接続URL: list[Any]) -> None:
    get_db_accessor(_settings())
    assert (接続URL[0].host, 接続URL[0].database) == ("p", "d")
    assert 接続URL[0].query["use_query_cache"] == "false"


def test_設定でクエリキャッシュを使える(接続URL: list[Any]) -> None:
    get_db_accessor(_settings(bigquery_use_query_cache=True))
    assert 接続URL[0].query["use_query_cache"] == "true"
