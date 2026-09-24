"""ローカル起動手順（docs/LOCAL_TESTING.md）のスモークテスト.

seed.py で SQLite ファイルを作成し、uvicorn を別プロセスで起動して
全エンドポイントへ実際に HTTP リクエストを送る。
"""

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.smoke

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEED_COUNT = 1000
STARTUP_TIMEOUT_SECONDS = 15.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until_healthy(base_url: str, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"uvicorn が起動中に終了しました:\n{process.stdout.read()}")  # type: ignore[union-attr]
        try:
            if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise TimeoutError("uvicorn が時間内に起動しませんでした")


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, subprocess.Popen[str]]]:
    db_path = tmp_path_factory.mktemp("smoke") / "seed.db"
    subprocess.run(
        [
            sys.executable, "scripts/seed.py",
            "--db-type", "sqlite",
            "--sqlite-path", str(db_path),
            "--count", str(SEED_COUNT),
            "--seed", "42",
        ],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
    )

    port = _free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("APP_")},
        "APP_DB_TYPE": "sqlite",
        "APP_SQLITE_PATH": str(db_path),
        "APP_LOG_FORMAT": "text",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "loadtest_api.main:app", "--port", str(port)],
        cwd=db_path.parent,  # リポジトリ直下の .env を読み込ませない
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_healthy(base_url, process)
        yield base_url, process
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_healthが200とX_Process_Timeを返す(server: tuple[str, subprocess.Popen[str]]) -> None:
    base_url, _ = server
    response = httpx.get(f"{base_url}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "x-process-time" in response.headers


def test_ユーザー一覧をlimit件数だけ取得できる(server: tuple[str, subprocess.Popen[str]]) -> None:
    base_url, _ = server
    response = httpx.get(f"{base_url}/users", params={"limit": 3})
    assert response.status_code == 200
    users = response.json()
    assert len(users) == 3
    assert all(set(u) == {"id", "name", "age", "email"} for u in users)


def test_一覧で得たUUIDでユーザーを1件取得できる(server: tuple[str, subprocess.Popen[str]]) -> None:
    base_url, _ = server
    user_id = httpx.get(f"{base_url}/users", params={"limit": 1}).json()[0]["id"]
    response = httpx.get(f"{base_url}/users/{user_id}")
    assert response.status_code == 200
    assert response.json()["id"] == user_id


def test_実在する名前の一部で検索できる(server: tuple[str, subprocess.Popen[str]]) -> None:
    base_url, _ = server
    name = httpx.get(f"{base_url}/users", params={"limit": 1}).json()[0]["name"]
    response = httpx.get(f"{base_url}/users/search", params={"name": name.split(" ")[0]})
    assert response.status_code == 200
    assert len(response.json()) >= 1


def test_統計情報が投入件数と妥当な平均年齢を返す(server: tuple[str, subprocess.Popen[str]]) -> None:
    base_url, _ = server
    response = httpx.get(f"{base_url}/users/stats")
    assert response.status_code == 200
    stats = response.json()
    assert stats["count"] == SEED_COUNT
    assert 18 <= stats["avg_age"] <= 80


@pytest.mark.parametrize(
    ("path", "expected_status"),
    [
        ("/users?limit=0", 422),
        ("/users/search", 422),
        ("/users/not-a-uuid", 422),
        ("/users/00000000-0000-4000-8000-000000000000", 404),
    ],
)
def test_不正なリクエストにエラーステータスを返す(
    server: tuple[str, subprocess.Popen[str]], path: str, expected_status: int
) -> None:
    base_url, _ = server
    assert httpx.get(f"{base_url}{path}").status_code == expected_status


def test_SIGTERMで正常終了しlifespanの終了処理が実行される(
    server: tuple[str, subprocess.Popen[str]],
) -> None:
    """Cloud Run はインスタンス停止時に SIGTERM を送るため、その経路を確認する。

    サーバーを停止するため、このモジュールの最後に置くこと。
    """
    _, process = server
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=10)
    # uvicorn は graceful shutdown 完了後に受け取ったシグナルを再送出するため -SIGTERM で終了する
    assert process.returncode in (0, -signal.SIGTERM)
    assert "Application shutdown complete" in output
    assert "Finished server process" in output
