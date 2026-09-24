from unittest.mock import AsyncMock, MagicMock

import pytest

from loadtest_api.dependencies import _create_accessor
from loadtest_api.main import app
from loadtest_api.repositories.async_accessor import AsyncDBAccessor
from loadtest_api.repositories.sync_accessor import SyncDBAccessor


async def test_AsyncDBAccessorのdisposeでEngineが破棄される() -> None:
    engine = MagicMock()
    engine.dispose = AsyncMock()
    accessor = AsyncDBAccessor(engine)

    await accessor.dispose()

    engine.dispose.assert_awaited_once()


async def test_SyncDBAccessorのdisposeでEngineが破棄される() -> None:
    engine = MagicMock()
    accessor = SyncDBAccessor(engine)

    await accessor.dispose()

    engine.dispose.assert_called_once()


async def test_アプリ終了時にDBアクセサのEngineが破棄される(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispose = AsyncMock()
    monkeypatch.setattr(AsyncDBAccessor, "dispose", dispose)
    _create_accessor.cache_clear()

    async with app.router.lifespan_context(app):
        dispose.assert_not_awaited()

    dispose.assert_awaited_once()
    assert _create_accessor.cache_info().currsize == 0
