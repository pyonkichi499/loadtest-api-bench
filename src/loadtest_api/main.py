from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from loadtest_api.api.users import router
from loadtest_api.config import get_settings
from loadtest_api.dependencies import dispose_db_accessor, get_db_accessor
from loadtest_api.logging import setup_logging
from loadtest_api.middleware import TimingMiddleware

settings = get_settings()
setup_logging(settings.log_format)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # 起動時に DB アクセサを生成し、ドライバ未導入などの構成ミスを早期に検出する
    get_db_accessor(settings)
    yield
    await dispose_db_accessor(settings)


app = FastAPI(
    title="Load Test API",
    description="Load testing API backend for comparing Cloud SQL / Spanner / BigQuery response characteristics",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(TimingMiddleware)
app.include_router(router)
