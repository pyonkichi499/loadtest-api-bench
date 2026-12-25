"""負荷試験ツール（loadtest/）の単体テスト。負荷はかけない。"""

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from loadtest import bq, compare, plan, run


def _step(rate: int = 10, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "elapsed": 999, "requests": rate * 100, "failed": 0,
        "p50": 400.0, "p95": 500.0, "p99": 600.0, "statuses": {"200": rate * 100},
    }
    return plan.make_step_result({"rate": rate, "start": 0, "hold_start": 20, "end": 120}, **{**args, **kw})


# --- プラン ---
@pytest.mark.parametrize("profile", ["smoke", "baseline", "ramp", "coldstart"])
def test_既定のプロファイルは段が途切れず並ぶ(profile: str) -> None:
    steps = plan.build_steps(profile)
    assert steps[0]["start"] == 0
    assert all(a["end"] == b["start"] for a, b in zip(steps, steps[1:]))


def test_段と時間を上書きできる() -> None:
    steps = plan.build_steps("ramp", rates=[5, 15], hold=30, ramp=10)
    assert steps == [
        {"rate": 5, "start": 0, "hold_start": 10, "end": 40},
        {"rate": 15, "start": 40, "hold_start": 50, "end": 80},
    ]
    # 上げる区間は平均、保持区間はそのままの RPS で数える: 25 + 150 + 100 + 450
    assert plan.planned_requests(steps) == 725


@pytest.mark.parametrize("rates", [[20, 10], [10, 10], [0]])
def test_小さい順でない段は拒否する(rates: list[int]) -> None:
    with pytest.raises(ValueError):
        plan.build_steps("ramp", rates=rates)


def test_soakはRPSの指定が必須() -> None:
    with pytest.raises(ValueError):
        plan.build_steps("soak")


def test_10万クエリの費用は約6ドル() -> None:
    assert plan.estimated_usd(100_000, 10) == pytest.approx(5.96, abs=0.01)


# --- 判定 ---
def test_全段が条件内なら上限は未確定() -> None:
    assert plan.judge([_step(10), _step(20)]) == {"sustained_rps": 20, "limit_step": None, "reasons": []}


@pytest.mark.parametrize(
    "bad",
    [
        {"failed": 100},
        {"p95": 1001.0},
        {"requests": 1800},
        {"elapsed": 60},
        {"requests": 0},
    ],
    ids=["エラー率", "p95", "送信不足", "途中停止", "リクエストなし"],
)
def test_条件を外れた段の手前が捌けたRPSになる(bad: dict[str, Any]) -> None:
    result = plan.judge([_step(10), _step(20, **bad), _step(30)])
    assert (result["sustained_rps"], result["limit_step"]) == (10, 20)
    assert result["reasons"]


def test_数ミリ秒の揺れは悪化とみなさない() -> None:
    assert plan.judge([_step(10, p95=4.0), _step(20, p95=12.0)])["sustained_rps"] == 20


# --- 結果の読み取り ---
def test_k6の結果を段ごとに読み取れる() -> None:
    steps = plan.build_steps("ramp", rates=[10], hold=100, ramp=0)
    tag = "{phase:hold,step:10}"
    raw = {
        "state": {"testRunDurationMs": 100_000},
        "metrics": {
            f"lt_failed{tag}": {
                "values": {"rate": 0.01, "passes": 10, "fails": 990},
                "thresholds": {"rate<=0.05": {"ok": True}},
            },
            f"lt_latency{tag}": {
                "values": {"p(50)": 400, "p(95)": 6000, "p(99)": 7000},
                "thresholds": {"p(95)<=5000": {"ok": False}},
            },
            f"lt_app_time{tag}": {"values": {"p(95)": 450, "count": 990}},
            "lt_statuses{phase:hold,step:10,status:200}": {"values": {"count": 990}},
            "lt_statuses{phase:hold,step:10,status:429}": {"values": {"count": 10}},
            "lt_statuses{phase:hold,step:10,status:500}": {"values": {"count": 0}},
            "http_reqs": {"values": {"count": 1000}},
            "dropped_iterations": {"values": {"count": 3}},
        },
    }
    parsed = run.parse_k6(raw, steps)
    step = parsed["steps"][0]
    assert (step["requests"], step["failed"], step["sent_rps"], step["ok_rps"]) == (1000, 10, 10.0, 9.9)
    assert step["statuses"] == {"200": 990, "429": 10}
    assert parsed["dropped"] == 3
    assert "10 RPS" in parsed["abort_reason"]


def test_Locustの結果を段ごとに読み取れる() -> None:
    steps = plan.build_steps("ramp", rates=[10, 20], hold=100, ramp=0)
    stats = [
        {"Name": "hold:10", "Request Count": "1000", "Failure Count": "10", "50%": "400", "95%": "500", "99%": "600"},
        {"Name": "Aggregated", "Request Count": "1000", "Failure Count": "10"},
    ]
    failures = [{"Name": "hold:10", "Error": "CatchResponseError('status=429')", "Occurrences": "10"}]
    parsed = run.parse_locust(stats, failures, {"elapsed_s": 100, "abort_reason": None}, steps)
    assert parsed["steps"][0]["statuses"] == {"200": 990, "429": 10}
    # 到達しなかった段もエラーにせず「リクエストなし」として扱う
    assert parsed["steps"][1]["requests"] == 0
    assert plan.judge(parsed["steps"])["sustained_rps"] == 10


# --- ID・トークン・設定 ---
def test_UUID以外を含むIDファイルは拒否する(tmp_path: Path) -> None:
    path = tmp_path / "ids.txt"
    path.write_text("id\n00000000-0000-4000-8000-000000000000\n")
    with pytest.raises(SystemExit):
        run.load_ids(path)


def test_IDトークンの残り時間を読める() -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": 1600}).encode()).decode().rstrip("=")
    assert run.token_seconds_left(f"h.{payload}.s", 1000) == 600


def test_CloudRunの設定からキャッシュ設定以外の環境変数を記録しない() -> None:
    service = {
        "metadata": {"annotations": {}, "labels": {"git-commit": "abc1234"}},
        "status": {"latestReadyRevisionName": "api-00002", "url": "https://api.example.com"},
        "spec": {"template": {
            "metadata": {"annotations": {"autoscaling.knative.dev/maxScale": "10"}},
            "spec": {
                "containerConcurrency": 80, "timeoutSeconds": 60, "serviceAccountName": "sa@example.com",
                "containers": [{
                    "image": "img", "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
                    "env": [
                        {"name": "SECRET", "value": "hidden"},
                        {"name": "APP_BIGQUERY_USE_QUERY_CACHE", "value": "false"},
                    ],
                }],
            },
        }},
    }
    config = run.extract_service_config(service)
    assert (config["revision"], config["max_instances"], config["min_instances"]) == ("api-00002", "10", "0")
    assert config["bigquery_query_cache"] == "false"
    assert (config["git_commit"], config["url"]) == ("abc1234", "https://api.example.com")
    assert "hidden" not in json.dumps(config)


@pytest.mark.parametrize(("value", "warned"), [("false", False), ("true", True), (None, True)])
def test_BigQueryのキャッシュが切れていなければ警告する(value: str | None, warned: bool) -> None:
    assert bool(run.cache_warning("bigquery", {"bigquery_query_cache": value})) is warned


def test_BigQuery以外や設定を記録しない実行ではキャッシュを警告しない() -> None:
    assert run.cache_warning("cloud-sql", {"bigquery_query_cache": None}) is None
    assert run.cache_warning("bigquery", None) is None


def test_BASE_URLがなくてもサービス名があれば実行できる(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BASE_URL", raising=False)
    monkeypatch.delenv("LT_SERVICE", raising=False)
    args = run.parse_args(["k6", "smoke"])
    assert (args.base_url, args.service) == (None, "loadtest-api-bigquery")
    with pytest.raises(SystemExit):
        run.parse_args(["k6", "smoke", "--service", ""])


# --- BigQuery・比較 ---
def test_途中停止した段は実際に流した秒数でジョブ数を割る(tmp_path: Path) -> None:
    meta = {"steps": plan.build_steps("ramp", [10, 20], hold=100, ramp=0)}
    assert bq.measured_seconds(meta, tmp_path) == {"10": 100, "20": 100}
    summary = {"steps": [{"target_rps": 10, "measured_s": 100.0}, {"target_rps": 20, "measured_s": 40.0}]}
    (tmp_path / "summary.json").write_text(json.dumps(summary))
    assert bq.measured_seconds(meta, tmp_path) == {"10": 100.0, "20": 40.0}


def test_BigQueryの集計SQLは保持区間と対象テーブルとサービスアカウントで絞る() -> None:
    meta = {"started_at": "2026-01-01T00:00:00+00:00", "steps": plan.build_steps("ramp", [10], hold=100, ramp=20)}
    sql = bq.report_sql(meta, "p", "ds", "asia-northeast1", "users", "sa@example.com")
    assert "TIMESTAMP '2026-01-01T00:00:20+00:00' AS t0" in sql
    assert "TIMESTAMP '2026-01-01T00:02:00+00:00' AS t1" in sql
    assert "`region-asia-northeast1`" in sql
    assert "user_email = 'sa@example.com'" in sql
    # 別のデータセットにある同名テーブルのジョブを混ぜない
    assert "(t.project_id, t.dataset_id, t.table_id) = ('p', 'ds', 'users')" in sql


def test_比較表はCloudRunの設定差を知らせる() -> None:
    def make(label: str, concurrency: int, deployed: str | None = "def5678") -> dict[str, Any]:
        steps = [_step(10)]
        return {
            "meta": {
                "label": label, "backend": "bigquery", "started_at": "2026-01-01T00:00:00+00:00", "tool": "k6",
                "profile": "ramp", "git_commit": "abc", "git_dirty": False,
                "service": {"revision": "r1", "concurrency": concurrency, "git_commit": deployed},
            },
            "summary": {"steps": steps, "judgement": plan.judge(steps)},
        }

    assert "concurrency が揃っていません: 80 / 20" in compare.render([make("前", 80), make("後", 20)])
    assert "揃っていません" not in compare.render([make("前", 80), make("後", 80)])
    assert "def5678" in compare.render([make("前", 80)])
    # ラベルを付ける前にデプロイしたサービスは、手元のコミットだと分かるように出す
    assert "手元: abc" in compare.render([make("前", 80, deployed=None)])
