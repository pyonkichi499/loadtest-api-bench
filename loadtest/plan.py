"""負荷プランの組み立てと結果の判定（標準ライブラリのみ）。

k6 と Locust は同じプラン（段ごとの RPS・上げる時間・保持時間）を受け取るので、
条件を変えるときは profiles.json か run.py の引数だけを変えればよい。
"""

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROFILES_PATH = ROOT / "profiles.json"

# BigQuery オンデマンドの単価。無料枠（毎月 1 TiB）は考慮しない
USD_PER_TIB = 6.25


def load_profiles() -> dict[str, Any]:
    return json.loads(PROFILES_PATH.read_text(encoding="utf-8"))


def build_steps(
    profile: str,
    rates: list[int] | None = None,
    hold: int | None = None,
    ramp: int | None = None,
) -> list[dict[str, int]]:
    """プロファイルを読み、上書き指定を反映して各段の開始・終了秒を付ける。"""
    base = load_profiles()[profile]["steps"]
    if rates:
        # 段数が変わる場合、超えた分は最後の段の設定を引き継ぐ
        base = [{**base[min(i, len(base) - 1)], "rate": r} for i, r in enumerate(rates)]
    if any(s["rate"] is None for s in base):
        raise ValueError(f"{profile} は --steps で RPS を指定してください（例: --steps 40）")

    values = [s["rate"] for s in base]
    if values[0] < 1 or any(b <= a for a, b in zip(values, values[1:])):
        raise ValueError("--steps は 1 以上の整数を小さい順に、重複なしで指定してください")

    steps = []
    t = 0
    for s in base:
        ramp_s = s["ramp"] if ramp is None else ramp
        hold_s = s["hold"] if hold is None else hold
        if ramp_s < 0 or hold_s < 1:
            raise ValueError("--ramp は 0 以上、--hold は 1 以上にしてください")
        steps.append(
            {"rate": s["rate"], "start": t, "hold_start": t + ramp_s, "end": t + ramp_s + hold_s}
        )
        t += ramp_s + hold_s
    return steps


def planned_requests(steps: list[dict[str, int]]) -> int:
    total = 0.0
    prev = 0
    for s in steps:
        total += (prev + s["rate"]) / 2 * (s["hold_start"] - s["start"])
        total += s["rate"] * (s["end"] - s["hold_start"])
        prev = s["rate"]
    return round(total)


def estimated_usd(requests: int, mb_per_query: float) -> float:
    return requests * mb_per_query / 1024 / 1024 * USD_PER_TIB


def make_step_result(
    step: dict[str, int],
    elapsed: float,
    requests: int,
    failed: int,
    p50: float | None,
    p95: float | None,
    p99: float | None,
    statuses: dict[str, int],
    app_p95: float | None = None,
) -> dict[str, Any]:
    """ツールごとの集計値を共通の形にそろえる。対象は保持区間に送ったリクエストだけ。"""
    full = step["end"] - step["hold_start"]
    measured = max(0.0, min(elapsed, step["end"]) - step["hold_start"])
    return {
        "target_rps": step["rate"],
        "measured_s": round(measured, 1),
        # 途中停止した段は判定に使わない（終了処理の誤差で 1 秒は許容）
        "complete": measured >= full - 1,
        "requests": requests,
        "failed": failed,
        "sent_rps": round(requests / measured, 2) if measured else 0.0,
        "ok_rps": round((requests - failed) / measured, 2) if measured else 0.0,
        "error_rate": failed / requests if requests else 0.0,
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
        "app_p95_ms": app_p95,
        "statuses": {k: v for k, v in statuses.items() if v},
    }


def judge(
    steps: list[dict[str, Any]],
    max_error_rate: float = 0.01,
    p95_factor: float = 2.0,
    p95_min_increase_ms: float = 50,
) -> dict[str, Any]:
    """下の段から順に見て、条件を満たし続けた最後の段を「捌けた RPS」とする。

    p95 は最初の段との比で見る。目標値がまだないため、絶対値では判定しない。
    ただし数ミリ秒で返る DB では揺れだけで 2 倍になるので、増えた幅も条件に入れる。
    """
    sustained = None
    base_p95 = steps[0]["p95_ms"] if steps else None
    for s in steps:
        reasons = []
        if not s["complete"]:
            reasons.append("途中で停止した段")
        if s["requests"] == 0:
            reasons.append("リクエストなし")
        if s["error_rate"] > max_error_rate:
            reasons.append(f"エラー率 {s['error_rate']:.1%} > {max_error_rate:.0%}")
        if s["complete"] and s["sent_rps"] < s["target_rps"] * 0.95:
            reasons.append(f"送信 {s['sent_rps']} RPS が目標の 95% 未満")
        if base_p95 and s["p95_ms"] and s["p95_ms"] > max(
            base_p95 * p95_factor, base_p95 + p95_min_increase_ms
        ):
            reasons.append(f"p95 が最初の段の {s['p95_ms'] / base_p95:.1f} 倍")
        if reasons:
            return {"sustained_rps": sustained, "limit_step": s["target_rps"], "reasons": reasons}
        sustained = s["target_rps"]
    return {"sustained_rps": sustained, "limit_step": None, "reasons": []}


def format_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def format_summary(summary: dict[str, Any]) -> str:
    lines = [
        "| 目標RPS | 送信RPS | 成功RPS | エラー率 | p50 ms | p95 ms | p99 ms | アプリ内p95 ms | ステータス |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in summary["steps"]:
        mark = "" if s["complete"] else "（途中停止）"
        statuses = ", ".join(f"{k}:{v}" for k, v in s["statuses"].items())
        lines.append(
            f"| {s['target_rps']}{mark} | {s['sent_rps']} | {s['ok_rps']} | {s['error_rate']:.2%} "
            f"| {format_ms(s['p50_ms'])} | {format_ms(s['p95_ms'])} | {format_ms(s['p99_ms'])} "
            f"| {format_ms(s['app_p95_ms'])} | {statuses} |"
        )
    j = summary["judgement"]
    lines.append("")
    if j["sustained_rps"] is None:
        lines.append("捌けた RPS: 判定できる段なし（最初の段で条件を外れた）")
    elif j["limit_step"] is None:
        lines.append(f"捌けた RPS: {j['sustained_rps']} 以上（最後の段まで条件内。上限はまだ見えていない）")
    else:
        lines.append(f"捌けた RPS: {j['sustained_rps']}（{j['limit_step']} RPS の段で条件を外れた）")
    lines += [f"- {r}" for r in j["reasons"]]
    if summary.get("dropped"):
        lines.append(
            f"- 注意: 送れなかったリクエストが {summary['dropped']} 件ある。"
            "応答待ちの VU が足りなかったので、API の応答時間と --max-vus を確認する"
        )
    if summary.get("abort_reason"):
        lines.append(f"- 自動停止: {summary['abort_reason']}")
    return "\n".join(lines)
