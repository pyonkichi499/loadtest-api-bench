"""BigQuery 側の準備と確認（bq コマンドを呼ぶだけ。標準ライブラリのみ）。

Usage:
    uv run python -m loadtest.bq check           # クラスタリングと 1 クエリのスキャン量（ドライラン。課金なし）
    uv run python -m loadtest.bq ids             # 実在する ID をファイルに書き出す（課金 10 MB 程度）
    uv run python -m loadtest.bq report <結果>   # 試験時間帯のジョブを段ごとに集計する（課金 10 MB〜）
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from loadtest.plan import ROOT

_UUID_LINE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.MULTILINE)
# API が発行する SQL（SELECT 全列 + id の一致条件）と同じ形
_LOOKUP_SQL = "SELECT id, name, age, email FROM `{table}` WHERE id = '00000000-0000-4000-8000-000000000000'"


def bq(project: str, location: str | None, *args: str) -> str:
    cmd = ["bq", f"--project_id={project}", "--quiet", "--headless"]
    if location:
        cmd.append(f"--location={location}")
    res = subprocess.run([*cmd, *args], stdout=subprocess.PIPE, text=True)
    if res.returncode:
        raise SystemExit(f"bq コマンドが失敗しました:\n{res.stdout}")
    return res.stdout


def check(a: argparse.Namespace) -> None:
    info = json.loads(bq(a.project, None, "show", "--format=json", f"{a.project}:{a.dataset}.{a.table}"))
    fields = info.get("clustering", {}).get("fields", [])
    dry = json.loads(bq(
        a.project, info["location"], "query", "--use_legacy_sql=false", "--dry_run", "--format=json",
        _LOOKUP_SQL.format(table=f"{a.project}.{a.dataset}.{a.table}"),
    ))
    scanned = int(dry["statistics"]["query"]["totalBytesProcessed"]) / 1024 / 1024
    billed = max(10, scanned)
    print(f"ロケーション: {info['location']}")
    print(f"行数: {int(info['numRows']):,} / サイズ: {int(info['numBytes']) / 1024 / 1024:.1f} MB")
    print(f"クラスタリング: {', '.join(fields) or 'なし'}{'' if fields[:1] == ['id'] else '（id ではない）'}")
    print(f"1 クエリのスキャン量: {scanned:.1f} MB（課金は最低 10 MB なので {billed:.0f} MB）")
    if fields:
        print("  クラスタリング済みの表では、ドライランの値は上限で、実際はこれより少ないことがある")
    if billed > 10:
        print(f"  費用の見積もりに使うには run.py に --mb-per-query {billed:.0f} を付ける")


def ids(a: argparse.Namespace) -> None:
    table = f"{a.project}.{a.dataset}.{a.table}"
    # 件数が表より少ないときに偏らないよう、ハッシュ順で選ぶ（毎回同じ ID になる）
    out = bq(
        a.project, a.location, "query", "--use_legacy_sql=false", "--format=csv", f"--max_rows={a.count}",
        f"SELECT id FROM `{table}` ORDER BY FARM_FINGERPRINT(id) LIMIT {a.count}",
    )
    found = _UUID_LINE.findall(out.replace("\r", ""))
    if not found:
        raise SystemExit("ID を取得できませんでした")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text("\n".join(found) + "\n", encoding="utf-8")
    print(f"{len(found):,} 件を書き出しました: {a.out}")


def report_sql(
    meta: dict[str, Any], project: str, dataset: str, location: str, table: str, user: str | None
) -> str:
    start = datetime.fromisoformat(meta["started_at"])

    def ts(seconds: float) -> str:
        return f"TIMESTAMP '{(start + timedelta(seconds=seconds)).isoformat()}'"

    windows = ",\n    ".join(
        f"STRUCT({s['rate']} AS rate, {ts(s['hold_start'])} AS t0, {ts(s['end'])} AS t1)" for s in meta["steps"]
    )
    user_filter = f"\n    AND user_email = '{user}'" if user else ""
    return f"""WITH steps AS (
  SELECT * FROM UNNEST([
    {windows}
  ])
),
jobs AS (
  SELECT *,
    TIMESTAMP_DIFF(start_time, creation_time, MILLISECOND) AS wait_ms,
    TIMESTAMP_DIFF(end_time, start_time, MILLISECOND) AS run_ms
  FROM `{project}`.`region-{location.lower()}`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
  WHERE creation_time BETWEEN {ts(0)} AND {ts(meta['steps'][-1]['end'] + 120)}
    AND job_type = 'QUERY'
    AND EXISTS (
      SELECT 1 FROM UNNEST(referenced_tables) AS t
      WHERE (t.project_id, t.dataset_id, t.table_id) = ('{project}', '{dataset}', '{table}')
    ){user_filter}
)
SELECT
  rate,
  COUNT(jobs.job_id) AS jobs,
  COUNTIF(cache_hit) AS cache_hits,
  COUNTIF(error_result.reason IS NOT NULL) AS errors,
  STRING_AGG(DISTINCT error_result.reason) AS error_reasons,
  APPROX_QUANTILES(wait_ms, 100)[SAFE_OFFSET(50)] AS wait_p50_ms,
  APPROX_QUANTILES(wait_ms, 100)[SAFE_OFFSET(95)] AS wait_p95_ms,
  APPROX_QUANTILES(run_ms, 100)[SAFE_OFFSET(50)] AS run_p50_ms,
  APPROX_QUANTILES(run_ms, 100)[SAFE_OFFSET(95)] AS run_p95_ms,
  ROUND(AVG(total_slot_ms), 1) AS avg_slot_ms,
  ROUND(SUM(total_bytes_billed) / POW(1024, 3), 2) AS billed_gib
FROM steps
LEFT JOIN jobs ON jobs.creation_time >= steps.t0 AND jobs.creation_time < steps.t1
GROUP BY rate
ORDER BY rate"""


def measured_seconds(meta: dict[str, Any], result: Path) -> dict[str, float]:
    """段ごとの計測秒数。自動停止した段は、予定ではなく実際に流した秒数にする。"""
    path = result / "summary.json"
    if path.exists():
        steps = json.loads(path.read_text(encoding="utf-8"))["steps"]
        return {str(s["target_rps"]): s["measured_s"] for s in steps}
    return {str(s["rate"]): s["end"] - s["hold_start"] for s in meta["steps"]}


def report(a: argparse.Namespace) -> None:
    meta = json.loads((a.result / "meta.json").read_text(encoding="utf-8"))
    user = a.user or (meta.get("service") or {}).get("service_account")
    location = a.location or json.loads(
        bq(a.project, None, "show", "--format=json", f"{a.project}:{a.dataset}.{a.table}")
    )["location"]
    sql = report_sql(meta, a.project, a.dataset, location, a.table, user)
    if a.print_sql:
        print(sql)
        return
    rows = json.loads(bq(
        a.project, location, "query", "--use_legacy_sql=false", "--format=json", "--max_rows=1000", sql
    ))
    (a.result / "bq.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    seconds = measured_seconds(meta, a.result)
    print("| 目標RPS | ジョブ/秒 | キャッシュヒット | エラー | 待ち p50/p95 ms | 実行 p50/p95 ms | 平均slot ms | 課金GiB |")
    print("|---:|---:|---:|---|---:|---:|---:|---:|")
    for r in rows:
        measured = seconds[str(r["rate"])]
        rate_per_s = int(r["jobs"]) / measured if measured else 0
        print(
            f"| {r['rate']} | {rate_per_s:.1f} | {r['cache_hits']} "
            f"| {r['errors']} {r['error_reasons'] or ''} | {r['wait_p50_ms']}/{r['wait_p95_ms']} "
            f"| {r['run_p50_ms']}/{r['run_p95_ms']} | {r['avg_slot_ms']} | {r['billed_gib']} |"
        )


def main() -> None:
    p = argparse.ArgumentParser(prog="uv run python -m loadtest.bq")
    p.add_argument("--project", default=os.environ.get("APP_BIGQUERY_PROJECT"))
    p.add_argument("--dataset", default=os.environ.get("APP_BIGQUERY_DATASET"))
    p.add_argument("--table", default="users")
    p.add_argument("--location", help="データセットのロケーション（例: asia-northeast1）")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check").set_defaults(func=check)
    q = sub.add_parser("ids")
    q.add_argument("--count", type=int, default=100_000)
    q.add_argument("--out", type=Path, default=ROOT / "data" / "ids.txt")
    q.set_defaults(func=ids)
    q = sub.add_parser("report")
    q.add_argument("result", type=Path, help="loadtest/results/ の下のディレクトリ")
    q.add_argument("--user", help="API のサービスアカウント（既定: meta.json に記録された値）")
    q.add_argument("--print-sql", action="store_true", help="実行せずに SQL だけ表示する")
    q.set_defaults(func=report)
    a = p.parse_args()
    if not a.project or not a.dataset:
        p.error("APP_BIGQUERY_PROJECT / APP_BIGQUERY_DATASET か --project / --dataset を指定してください")
    a.func(a)


if __name__ == "__main__":
    sys.exit(main())
