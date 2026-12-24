"""GET /users/{id} を k6 と同じプランで投げ、結果を突き合わせるためのシナリオ。

通常は run.py から起動する。段の設定は LT_PLAN（JSON）で受け取る。
Locust は closed model なので、1 ユーザーを低いレートに固定してユーザー数を多めにとる。
応答が 1 / PER_USER_RPS 秒を超えると送信 RPS が落ちる（結果の「送信RPS」で分かる）。
"""

import itertools
import json
import math
import os
import random
import time
from pathlib import Path

from locust import FastHttpUser, LoadTestShape, constant_throughput, events, task

STEPS = json.loads(os.environ["LT_PLAN"])
IDS = Path(os.environ["LT_IDS_FILE"]).read_text(encoding="utf-8").split()
ABORT_ERROR_RATE = float(os.environ["LT_ABORT_ERROR_RATE"])
ABORT_P95_MS = float(os.environ["LT_ABORT_P95_MS"])
PER_USER_RPS = 0.2

_positions = itertools.count(int(os.environ.get("LT_ID_OFFSET", "0")))
_state = {"start": 0.0, "abort_reason": None}


def _step_at(t: float) -> dict[str, int]:
    return next((s for s in STEPS if t < s["end"]), STEPS[-1])


def _stat_name(t: float) -> str:
    """段ごとに名前を分け、Locust 標準の CSV で段別の値が出るようにする。"""
    s = _step_at(t)
    phase = "hold" if s["hold_start"] <= t < s["end"] else "ramp"
    return f"{phase}:{s['rate']}"


@events.test_start.add_listener
def _on_start(**_: object) -> None:
    _state["start"] = time.monotonic()


@events.test_stopping.add_listener
def _on_stopping(**_: object) -> None:
    out = {
        "elapsed_s": time.monotonic() - _state["start"],
        "abort_reason": _state["abort_reason"],
    }
    Path(os.environ["LT_RAW_SUMMARY"]).write_text(json.dumps(out), encoding="utf-8")


class GetUser(FastHttpUser):
    host = os.environ["LT_BASE_URL"]
    wait_time = constant_throughput(PER_USER_RPS)
    connection_timeout = 70
    network_timeout = 70

    def on_start(self) -> None:
        token = os.environ.get("LT_TOKEN")
        # Locust はユーザーを 1 秒ごとにまとめて増やすため、そのままだと毎秒同時に送ってしまう。
        # 1 周期の中で開始をずらし、送信タイミングを散らす
        time.sleep(random.uniform(0, 1 / PER_USER_RPS))
        self.auth = {"Authorization": f"Bearer {token}"} if token else {}

    @task
    def get_user(self) -> None:
        user_id = IDS[next(_positions) % len(IDS)]
        name = _stat_name(time.monotonic() - _state["start"])
        with self.client.get(
            f"/users/{user_id}", name=name, headers=self.auth, catch_response=True
        ) as res:
            if res.status_code != 200:
                res.failure(f"status={res.status_code}")
                return
            try:
                ok = res.json()["id"] == user_id
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                res.failure("status=bad_body")


class PlanShape(LoadTestShape):
    def tick(self) -> tuple[int, float] | None:
        t = self.get_run_time()
        if t >= STEPS[-1]["end"] or self._should_abort(t):
            return None
        i = STEPS.index(_step_at(t))
        s = STEPS[i]
        prev = STEPS[i - 1]["rate"] if i else 0
        users = math.ceil(s["rate"] / PER_USER_RPS)
        # on_start で最大 1 周期待つので、その分だけ早く増やし終える
        ramp = max(s["hold_start"] - s["start"] - 1 / PER_USER_RPS, 1)
        return users, max((s["rate"] - prev) / PER_USER_RPS / ramp, 1)

    def _should_abort(self, t: float) -> bool:
        s = _step_at(t)
        if t < s["hold_start"] + min(30, (s["end"] - s["hold_start"]) / 2):
            return False
        entry = self.runner.stats.get(f"hold:{s['rate']}", "GET")
        if not entry.num_requests:
            return False
        p95 = entry.get_response_time_percentile(0.95)
        if entry.fail_ratio > ABORT_ERROR_RATE:
            _state["abort_reason"] = f"{s['rate']} RPS の段でエラー率 {entry.fail_ratio:.1%}"
        elif p95 > ABORT_P95_MS:
            _state["abort_reason"] = f"{s['rate']} RPS の段で p95 {p95:.0f} ms"
        return _state["abort_reason"] is not None
