from sqlalchemy import create_engine

from loadtest_api.repositories.sync_accessor import SyncDBAccessor


class BigQueryAccessor(SyncDBAccessor):
    def __init__(self, project: str, dataset: str, use_query_cache: bool = False) -> None:
        cache = "true" if use_query_cache else "false"
        engine = create_engine(f"bigquery://{project}/{dataset}?use_query_cache={cache}")
        super().__init__(engine)
