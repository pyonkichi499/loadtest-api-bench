from sqlalchemy import create_engine, func, select

from loadtest_api.models.user import User, UserSchema
from loadtest_api.repositories.sync_accessor import SyncDBAccessor


class BigQueryAccessor(SyncDBAccessor):
    def __init__(self, project: str, dataset: str) -> None:
        engine = create_engine(f"bigquery://{project}/{dataset}")
        super().__init__(engine)

    async def search_users(self, name: str) -> list[UserSchema]:
        """BigQuery は ILIKE / LIKE ESCAPE 句に非対応のため、LOWER + LIKE で代替する。

        BigQuery の LIKE はデフォルトでバックスラッシュをエスケープ文字として扱うため、
        ESCAPE 句を出力せずパラメータ側のみエスケープする。
        """
        escaped = self._escape_like(name.lower())
        stmt = select(User).where(func.lower(User.name).like(f"%{escaped}%"))
        rows = await self._scalars_all(stmt)
        return [UserSchema.model_validate(r) for r in rows]
