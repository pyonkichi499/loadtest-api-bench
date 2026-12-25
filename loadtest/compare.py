"""複数回の結果を段ごとに並べる。

Usage: uv run python -m loadtest.compare <結果ディレクトリ> <結果ディレクトリ> ...
"""

import json
import sys
from pathlib import Path
from typing import Any

from loadtest.plan import format_ms

_CONFIG_KEYS = ("concurrency", "min_instances", "max_instances", "cpu", "memory", "cpu_throttling", "timeout_s",
                "bigquery_query_cache")


def load(path: Path) -> dict[str, Any]:
    run = {k: json.loads((path / f"{k}.json").read_text(encoding="utf-8")) for k in ("meta", "summary")}
    bq = path / "bq.json"
    run["bq"] = json.loads(bq.read_text(encoding="utf-8")) if bq.exists() else None
    return run


def render(runs: list[dict[str, Any]]) -> str:
    lines = [
        "| # | ラベル | DB | 開始 (UTC) | ツール / 種類 | APIのコミット | リビジョン | 捌けた RPS |",
        "|---:|---|---|---|---|---|---|---:|",
    ]
    for i, r in enumerate(runs, 1):
        m, j = r["meta"], r["summary"]["judgement"]
        sustained = "-" if j["sustained_rps"] is None else str(j["sustained_rps"])
        if j["limit_step"] is None:
            sustained += " 以上"
        local = m["git_commit"] + ("+変更あり" if m["git_dirty"] else "")
        commit = (m["service"] or {}).get("git_commit") or f"不明（手元: {local}）"
        lines.append(
            f"| {i} | {m['label'] or '-'} | {m['backend']} | {m['started_at'][:16]} | {m['tool']} / {m['profile']} "
            f"| {commit} | {(m['service'] or {}).get('revision') or '-'} | {sustained} |"
        )

    # 設定が違うと API の修正の効果と区別できないので、差があれば必ず知らせる
    for key in _CONFIG_KEYS:
        values = [str((r["meta"]["service"] or {}).get(key, "記録なし")) for r in runs]
        if len(set(values)) > 1:
            lines.append(f"\n注意: Cloud Run の {key} が揃っていません: {' / '.join(values)}")

    rates = sorted({s["target_rps"] for r in runs for s in r["summary"]["steps"]})
    metrics = [
        ("成功 RPS", lambda s: f"{s['ok_rps']}"),
        ("p50 ms", lambda s: format_ms(s["p50_ms"])),
        ("p95 ms", lambda s: format_ms(s["p95_ms"])),
        ("エラー率", lambda s: f"{s['error_rate']:.2%}"),
    ]
    for title, fmt in metrics:
        lines += ["", f"**{title}**（* は途中で停止した段）", ""]
        lines.append("| 目標 RPS | " + " | ".join(f"#{i}" for i in range(1, len(runs) + 1)) + " |")
        lines.append("|---:|" + "---:|" * len(runs))
        for rate in rates:
            cells = []
            for r in runs:
                s = next((x for x in r["summary"]["steps"] if x["target_rps"] == rate and x["requests"]), None)
                cells.append("-" if s is None else fmt(s) + ("" if s["complete"] else "*"))
            lines.append(f"| {rate} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(render([load(Path(p)) for p in sys.argv[1:]]))
