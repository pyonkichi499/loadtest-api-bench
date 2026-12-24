from sqlalchemy import create_engine

from loadtest_api.repositories.sync_accessor import SyncDBAccessor


class SpannerAccessor(SyncDBAccessor):
    def __init__(self, project: str, instance: str, database: str) -> None:
        url = f"spanner:///projects/{project}/instances/{instance}/databases/{database}"
        engine = create_engine(url)
        super().__init__(engine)
