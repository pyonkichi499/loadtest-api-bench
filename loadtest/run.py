"""負荷試験の実行スクリプト（標準ライブラリのみ）。

Usage:
    uv run python -m loadtest.run k6 smoke --base-url https://... --dry-run
    uv run python -m loadtest.run k6 ramp --label "修正前"
    uv run python -m loadtest.run locust ramp --steps 40,60,80

詳しい手順は loadtest/README.md を参照。
"""

import argparse
import base64
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loadtest import plan

RESULTS_DIR = plan.ROOT / "results"
DEFAULT_IDS = plan.ROOT / "data" / "ids.txt"
METADATA_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"


# ---------------------------------------------------------------- 認証
def token_seconds_left(token: str, now: float) -> float:
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return claims["exp"] - now


def fetch_token(auth: str, base_url: str, impersonate: str | None) -> str | None:
    if auth == "none":
        return None
    if auth == "metadata":
        query = urllib.parse.urlencode({"audience": base_url})
        req = urllib.request.Request(f"{METADATA_URL}?{query}", headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.read().decode().strip()
    cmd = ["gcloud", "auth", "print-identity-token"]
    if impersonate:
        cmd += [f"--impersonate-service-account={impersonate}", f"--audiences={base_url}"]
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def check_health(base_url: str, token: str | None) -> None:
    req = urllib.request.Request(f"{base_url}/health")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60):
            return
    except urllib.error.HTTPError as e:
        hint = "（--auth gcloud か --auth metadata と、roles/run.invoker を確認）" if e.code in (401, 403) else ""
        raise SystemExit(f"/health が {e.code} を返しました{hint}") from e
    except urllib.error.URLError as e:
        raise SystemExit(f"/health に接続できません: {e.reason}") from e


# ---------------------------------------------------------------- 試験条件の記録
def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=plan.ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def extract_service_config(service: dict[str, Any]) -> dict[str, Any]:
    """gcloud run services describe の JSON から、比較に効く設定だけを抜き出す。"""
    template = service["spec"]["template"]
    ann = {**service["metadata"].get("annotations", {}), **template["metadata"].get("annotations", {})}
    container = template["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    limits = container.get("resources", {}).get("limits", {})
    return {
        "url": service["status"].get("url"),
        # deploy.sh が付けるラベル。どのコードがデプロイされているかを表す
        "git_commit": service["metadata"].get("labels", {}).get("git-commit"),
        "revision": service["status"].get("latestReadyRevisionName"),
        "image": container.get("image"),
        "concurrency": template["spec"].get("containerConcurrency"),
        "timeout_s": template["spec"].get("timeoutSeconds"),
        "cpu": limits.get("cpu"),
        "memory": limits.get("memory"),
        "min_instances": ann.get("autoscaling.knative.dev/minScale", ann.get("run.googleapis.com/minScale", "0")),
        "max_instances": ann.get("autoscaling.knative.dev/maxScale", ann.get("run.googleapis.com/maxScale")),
        "cpu_throttling": ann.get("run.googleapis.com/cpu-throttling", "true"),
        # 環境変数には秘密の値もあり得るので、結果に効くこの 1 つだけを記録する
        "bigquery_query_cache": env.get("APP_BIGQUERY_USE_QUERY_CACHE"),
        "service_account": template["spec"].get("serviceAccountName"),
    }


def describe_service(name: str, region: str, project: str | None) -> dict[str, Any]:
    cmd = ["gcloud", "run", "services", "describe", name, f"--region={region}", "--format=json"]
    if project:
        cmd.append(f"--project={project}")
    try:
        out = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise SystemExit(
            f"Cloud Run サービス {name} の設定を取得できません。"
            "gcloud の認証を確認するか、記録せずに進めるなら --service '' を付けてください"
        ) from e
    return extract_service_config(json.loads(out))


# ---------------------------------------------------------------- 実行前の確認
def cache_warning(backend: str, service: dict[str, Any] | None) -> str | None:
    """ID は重複ありで選ぶので、BigQuery の結果キャッシュが有効だと実際より速く見える。"""
    if backend != "bigquery" or service is None or service["bigquery_query_cache"] == "false":
        return None
    return (
        "デプロイ済みの API で BigQuery のクエリキャッシュが切れていないか、確認できません。"
        "APP_BIGQUERY_USE_QUERY_CACHE=false で再デプロイしてください"
    )


def load_ids(path: Path) -> list[str]:
    if not path.exists():
        raise SystemExit(f"ID ファイルがありません: {path}（uv run python -m loadtest.bq ids で作成）")
    ids = path.read_text(encoding="utf-8").split()
    uuid_re = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
    if not ids or not all(uuid_re.fullmatch(i) for i in ids):
        raise SystemExit(f"ID ファイルに小文字の UUID 以外の行があるか、空です: {path}")
    return ids


# ---------------------------------------------------------------- 結果の読み取り
def parse_k6(raw: dict[str, Any], steps: list[dict[str, int]]) -> dict[str, Any]:
    metrics = raw["metrics"]
    elapsed = raw["state"]["testRunDurationMs"] / 1000
    prefix = "lt_statuses{phase:hold,step:%d,status:"
    results = []
    abort_reason = None
    for s in steps:
        tag = f"{{phase:hold,step:{s['rate']}}}"
        rate = metrics.get(f"lt_failed{tag}", {})
        lat = metrics.get(f"lt_latency{tag}", {}).get("values", {})
        app = metrics.get(f"lt_app_time{tag}", {}).get("values", {})
        # k6 の Rate は「true だった数」を passes と呼ぶ（lt_failed では失敗数）
        failed = rate.get("values", {}).get("passes", 0)
        total = failed + rate.get("values", {}).get("fails", 0)
        head = prefix % s["rate"]
        statuses = {
            k[len(head):-1]: int(v["values"].get("count", 0))
            for k, v in metrics.items() if k.startswith(head)
        }
        results.append(plan.make_step_result(
            s, elapsed, total, failed,
            lat.get("p(50)") if total else None,
            lat.get("p(95)") if total else None,
            lat.get("p(99)") if total else None,
            statuses,
            app.get("p(95)") if app.get("count") else None,
        ))
        for name in (f"lt_failed{tag}", f"lt_latency{tag}"):
            checks = metrics.get(name, {}).get("thresholds", {})
            if total and any(not t["ok"] for t in checks.values()):
                abort_reason = f"{s['rate']} RPS の段で {', '.join(checks)} を超えた"
    return {
        "steps": results,
        "total_requests": int(metrics.get("http_reqs", {}).get("values", {}).get("count", 0)),
        "dropped": int(metrics.get("dropped_iterations", {}).get("values", {}).get("count", 0)),
        "abort_reason": abort_reason,
    }


def parse_locust(
    stats: list[dict[str, str]],
    failures: list[dict[str, str]],
    timing: dict[str, Any],
    steps: list[dict[str, int]],
) -> dict[str, Any]:
    by_name = {r["Name"]: r for r in stats}

    def num(row: dict[str, str], key: str) -> float | None:
        return None if row.get(key, "N/A") in ("N/A", "") else float(row[key])

    results = []
    for s in steps:
        name = f"hold:{s['rate']}"
        row = by_name.get(name, {})
        total = int(row.get("Request Count", 0))
        failed = int(row.get("Failure Count", 0))
        statuses = {"200": total - failed}
        for f in failures:
            if f["Name"] == name:
                m = re.search(r"status=(\w+)", f["Error"])
                key = m.group(1) if m else "other"
                statuses[key] = statuses.get(key, 0) + int(f["Occurrences"])
        results.append(plan.make_step_result(
            s, timing["elapsed_s"], total, failed,
            num(row, "50%"), num(row, "95%"), num(row, "99%"), statuses,
        ))
    return {
        "steps": results,
        "total_requests": int(by_name.get("Aggregated", {}).get("Request Count", 0)),
        "dropped": 0,
        "abort_reason": timing["abort_reason"],
    }


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- 実行
def build_command(tool: str, out: Path, web: bool) -> list[str]:
    if tool == "k6":
        return ["k6", "run", "--no-usage-report", str(plan.ROOT / "k6" / "get_user.js")]
    cmd = [
        "uv", "run", "--group", "loadtest", "locust",
        "-f", str(plan.ROOT / "locust" / "locustfile.py"),
        "--csv", str(out / "locust"), "--html", str(out / "locust.html"),
        "--stop-timeout", "70", "--exit-code-on-error", "0",
    ]
    return cmd + (["--autostart", "--autoquit", "5"] if web else ["--headless", "--only-summary"])


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="uv run python -m loadtest.run", description="GET /users/{id} の負荷試験")
    p.add_argument("tool", choices=["k6", "locust"])
    p.add_argument("profile", choices=list(plan.load_profiles()))
    p.add_argument("--base-url", default=env("BASE_URL"), help="API の URL（環境変数 BASE_URL）。省略すると --service から調べる")
    p.add_argument("--auth", choices=["none", "gcloud", "metadata"], default=env("LT_AUTH", "none"),
                   help="ID トークンの取り方（環境変数 LT_AUTH）。metadata は GCE 上で使う")
    p.add_argument("--impersonate", default=env("LT_IMPERSONATE_SA"),
                   help="--auth gcloud で借用するサービスアカウント（環境変数 LT_IMPERSONATE_SA）")
    p.add_argument("--backend", choices=["bigquery", "cloud-sql", "spanner"],
                   default=env("LT_BACKEND", "bigquery"), help="API がつないでいる DB（環境変数 LT_BACKEND）")
    p.add_argument("--service", default=env("LT_SERVICE"),
                   help="設定を記録する Cloud Run サービス名（既定: loadtest-api-<backend>）。空文字で記録しない")
    p.add_argument("--region", default=env("GCP_REGION", "asia-northeast1"))
    p.add_argument("--project", default=env("GCP_PROJECT_ID"))
    p.add_argument("--ids", type=Path, default=DEFAULT_IDS)
    p.add_argument("--label", default="", help="結果につけるメモ（例: 修正前）")
    p.add_argument("--steps", help="段の RPS をカンマ区切りで上書き（例: 20,40,60）")
    p.add_argument("--hold", type=int, help="各段の保持秒数を上書き")
    p.add_argument("--ramp", type=int, help="各段の上げる秒数を上書き")
    p.add_argument("--abort-error-rate", type=float, default=0.05, help="段のエラー率がこれを超えたら止める")
    p.add_argument("--abort-p95-ms", type=float, default=5000, help="段の p95 がこれを超えたら止める")
    p.add_argument("--max-vus", type=int, help="k6 の最大 VU 数（既定: 最大 RPS × 10）")
    p.add_argument("--mb-per-query", type=float, default=10, help="費用見積もり用の 1 クエリの課金 MB")
    p.add_argument("--web", action="store_true", help="Locust のブラウザ画面 (http://localhost:8089) を出す")
    p.add_argument("--dry-run", action="store_true", help="計画と費用の見積もりだけを表示する")
    p.add_argument("--yes", action="store_true", help="実行前の確認を省く")
    args = p.parse_args(argv)
    if args.service is None:
        args.service = f"loadtest-api-{args.backend}"
    if not args.base_url and not args.service:
        p.error("--base-url（環境変数 BASE_URL）か --service のどちらかを指定してください")
    args.base_url = args.base_url.rstrip("/") if args.base_url else None
    try:
        rates = [int(r) for r in args.steps.split(",")] if args.steps else None
        args.plan = plan.build_steps(args.profile, rates, args.hold, args.ramp)
    except ValueError as e:
        p.error(str(e))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    steps = args.plan
    duration = steps[-1]["end"]
    planned = plan.planned_requests(steps)

    print(f"{args.tool} / {args.profile}: {plan.load_profiles()[args.profile]['description']}")
    print(f"  対象: {args.base_url or f'Cloud Run の {args.service}'} の /users/{{id}}")
    print(f"  段: {' → '.join(str(s['rate']) for s in steps)} RPS、最長 {duration / 60:.1f} 分")
    print(f"  リクエスト: 最大 約 {planned:,} 件")
    if args.backend == "bigquery":
        print(f"  BigQuery の費用: 最大 約 ${plan.estimated_usd(planned, args.mb_per_query):.2f}"
              f"（1 クエリ {args.mb_per_query:g} MB、無料枠を使わない場合）")
    if args.dry_run:
        return 0

    binary = "k6" if args.tool == "k6" else "uv"
    if not shutil.which(binary):
        raise SystemExit(f"{binary} が見つかりません（loadtest/README.md の準備を参照）")
    load_ids(args.ids)
    service = describe_service(args.service, args.region, args.project) if args.service else None
    if service:
        args.base_url = args.base_url or service["url"]
        print(f"  URL: {args.base_url}")
        print(f"  API: コミット {service['git_commit'] or '不明'}、リビジョン {service['revision']}、"
              f"インスタンス {service['min_instances']}〜{service['max_instances']}、"
              f"concurrency {service['concurrency']}")
    if warning := cache_warning(args.backend, service):
        print(f"  注意: {warning}")
    if not args.yes and input("実行しますか？ [y/N] ").strip().lower() != "y":
        print("中止しました")
        return 1

    token = fetch_token(args.auth, args.base_url, args.impersonate)
    if token and token_seconds_left(token, time.time()) < duration + 120:
        raise SystemExit("ID トークンの残り時間が試験時間より短いです。取り直すか、試験を短く分けてください")
    if args.profile != "coldstart":  # coldstart では事前アクセスで起こさない
        check_health(args.base_url, token)

    started = datetime.now(timezone.utc)
    out = RESULTS_DIR / f"{started:%Y%m%dT%H%M%SZ}-{args.tool}-{args.profile}"
    out.mkdir(parents=True)
    raw_summary = out / f"{args.tool}_raw.json"
    env = {
        **os.environ,
        "LT_BASE_URL": args.base_url,
        "LT_PLAN": json.dumps(steps),
        "LT_IDS_FILE": str(args.ids.resolve()),
        "LT_ABORT_ERROR_RATE": str(args.abort_error_rate),
        "LT_ABORT_P95_MS": str(args.abort_p95_ms),
        "LT_MAX_VUS": str(args.max_vus or max(50, steps[-1]["rate"] * 10)),
        "LT_RAW_SUMMARY": str(raw_summary),
        "LT_TOKEN": token or "",
    }
    meta: dict[str, Any] = {
        "label": args.label,
        "tool": args.tool,
        "profile": args.profile,
        "backend": args.backend,
        "base_url": args.base_url,
        "started_at": started.isoformat(),
        "steps": steps,
        "abort": {"error_rate": args.abort_error_rate, "p95_ms": args.abort_p95_ms},
        # 手元（シナリオ側）のコミット。API のコミットは service.git_commit
        "git_commit": _git("rev-parse", "--short", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain")),
        "service": service,
    }

    def save_meta() -> None:
        (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    save_meta()
    cwd = plan.ROOT.parent
    proc = subprocess.Popen(build_command(args.tool, out, args.web), cwd=cwd, env=env)
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:
            # 端末の Ctrl+C は子プロセスにも届くので、集計が終わるのを待つ
            print("停止中です。結果をまとめるまで待ってください", file=sys.stderr)
    meta["finished_at"] = datetime.now(timezone.utc).isoformat()
    meta["exit_code"] = code
    save_meta()

    summary = None
    if raw_summary.exists():
        raw = json.loads(raw_summary.read_text(encoding="utf-8"))
        if args.tool == "k6":
            summary = parse_k6(raw, steps)
        else:
            summary = parse_locust(
                _read_csv(out / "locust_stats.csv"), _read_csv(out / "locust_failures.csv"), raw, steps
            )

    if summary is None:
        print(f"結果を取得できませんでした（終了コード {code}）: {out}", file=sys.stderr)
        return 1
    summary["judgement"] = plan.judge(summary["steps"])
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    text = plan.format_summary(summary)
    (out / "summary.md").write_text(text + "\n", encoding="utf-8")
    print(f"\n{text}\n\n保存先: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
