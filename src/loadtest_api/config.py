from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DB_TYPE = Literal["sqlite", "cloud_sql", "spanner", "bigquery"]
LOG_FORMAT = Literal["text", "json"]

# db_type ごとに空文字を許さない接続設定
_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "sqlite": (),
    "cloud_sql": ("cloud_sql_dsn",),
    "spanner": ("spanner_project", "spanner_instance", "spanner_database"),
    "bigquery": ("bigquery_project", "bigquery_dataset"),
}


class Settings(BaseSettings):
    db_type: DB_TYPE = "sqlite"
    sqlite_path: str = ":memory:"
    cloud_sql_dsn: str = ""
    spanner_project: str = ""
    spanner_instance: str = ""
    spanner_database: str = ""
    bigquery_project: str = ""
    bigquery_dataset: str = ""
    # 負荷試験では毎回クエリを実行させたいので、既定で結果キャッシュを使わない
    bigquery_use_query_cache: bool = False
    log_format: LOG_FORMAT = "text"

    # コネクションプール設定 (Cloud SQL 用)
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=10, ge=0)
    pool_timeout: int = Field(default=30, ge=1)

    model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def _check_required_connection_settings(self) -> Self:
        missing = [f for f in _REQUIRED_FIELDS[self.db_type] if not getattr(self, f)]
        if missing:
            raise ValueError(f"db_type={self.db_type} requires: {', '.join(missing)}")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
