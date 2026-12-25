"""GET /health に対する Locust 負荷試験シナリオ（Web UI / headless 両対応）。

Docker での起動例:
    docker run --rm -p 8089:8089 \
      -v "$(pwd)/loadtest/locust:/mnt/locust:ro" \
      locustio/locust -f /mnt/locust/health.py --host "${BASE_URL}"

uv での起動例:
    uv run --group loadtest locust -f loadtest/locust/health.py --host "${BASE_URL}"
"""

from locust import FastHttpUser, between, task


class HealthCheckUser(FastHttpUser):
    # 1 ユーザーあたり 0.5〜1.0 秒間隔でリクエスト（例: 20 ユーザーで約 25〜30 RPS）
    wait_time = between(0.5, 1.0)
    connection_timeout = 10
    network_timeout = 10

    @task
    def health(self) -> None:
        with self.client.get("/health", catch_response=True) as res:
            if res.status_code != 200:
                res.failure(f"status={res.status_code}")
                return
            try:
                ok = res.json().get("status") == "ok"
            except (ValueError, AttributeError):
                ok = False
            if not ok:
                res.failure("unexpected body")
