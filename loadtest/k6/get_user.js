// GET /users/{id} を到着レート固定（open model）で投げる。
// 通常は run.py から起動する。段の設定は LT_PLAN（JSON）で受け取る。
import http from 'k6/http';
import exec from 'k6/execution';
import { SharedArray } from 'k6/data';
import { Counter, Rate, Trend } from 'k6/metrics';

const BASE_URL = __ENV.LT_BASE_URL;
const STEPS = JSON.parse(__ENV.LT_PLAN);
const OFFSET = Number(__ENV.LT_ID_OFFSET || 0);
const ABORT_ERROR_RATE = Number(__ENV.LT_ABORT_ERROR_RATE);
const ABORT_P95_MS = Number(__ENV.LT_ABORT_P95_MS);
const MAX_VUS = Number(__ENV.LT_MAX_VUS);
const STATUSES = ['200', '401', '403', '404', '429', '500', '502', '503', '504', '0', 'other', 'bad_body'];

const ids = new SharedArray('ids', () =>
  open(__ENV.LT_IDS_FILE).split('\n').map((l) => l.trim()).filter((l) => l));

const latency = new Trend('lt_latency', true); // クライアントから見た応答時間
const appTime = new Trend('lt_app_time', true); // X-Process-Time（アプリ内の処理時間）
const failed = new Rate('lt_failed');
const statuses = new Counter('lt_statuses');

// 段ごとの値をサマリーに出すには、タグ付きメトリクスに閾値を置く必要がある
const thresholds = {};
for (const s of STEPS) {
  const tag = `phase:hold,step:${s.rate}`;
  // 段の先頭は件数が少なく 1 件の失敗で止まってしまうので、少し待ってから判定する
  const delayAbortEval = `${s.hold_start + Math.min(30, Math.ceil((s.end - s.hold_start) / 2))}s`;
  thresholds[`lt_failed{${tag}}`] = [
    { threshold: `rate<=${ABORT_ERROR_RATE}`, abortOnFail: true, delayAbortEval }];
  thresholds[`lt_latency{${tag}}`] = [
    { threshold: `p(95)<=${ABORT_P95_MS}`, abortOnFail: true, delayAbortEval }];
  thresholds[`lt_app_time{${tag}}`] = ['max>=0'];
  for (const st of STATUSES) thresholds[`lt_statuses{${tag},status:${st}}`] = ['count>=0'];
}

const stages = [];
for (const s of STEPS) {
  stages.push({ target: s.rate, duration: `${s.hold_start - s.start}s` });
  stages.push({ target: s.rate, duration: `${s.end - s.hold_start}s` });
}

export const options = {
  scenarios: {
    get_user: {
      executor: 'ramping-arrival-rate',
      startRate: 0,
      timeUnit: '1s',
      preAllocatedVUs: Math.min(MAX_VUS, Math.max(10, STEPS[STEPS.length - 1].rate * 5)),
      maxVUs: MAX_VUS,
      stages,
      gracefulStop: '70s',
    },
  },
  thresholds,
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max', 'count'],
  // URL に ID が入るので、時系列が増えないよう url タグは持たない
  systemTags: ['status', 'name', 'scenario', 'error_code'],
  discardResponseBodies: false,
};

const headers = {};
if (__ENV.LT_TOKEN) headers.Authorization = `Bearer ${__ENV.LT_TOKEN}`;

function currentTags() {
  const t = (Date.now() - exec.scenario.startTime) / 1000;
  const s = STEPS.find((x) => t < x.end) || STEPS[STEPS.length - 1];
  const phase = t >= s.hold_start && t < s.end ? 'hold' : 'ramp';
  return { step: String(s.rate), phase };
}

export default function () {
  const id = ids[(OFFSET + exec.scenario.iterationInTest) % ids.length];
  const tags = currentTags();
  const res = http.get(`${BASE_URL}/users/${id}`, {
    headers,
    // Cloud Run のタイムアウト（60 秒）より長くし、504 を受け取れるようにする
    timeout: '70s',
    redirects: 0,
    tags: { name: 'GET /users/{id}' },
  });

  let status = STATUSES.includes(String(res.status)) ? String(res.status) : 'other';
  if (res.status === 200) {
    let body = null;
    try { body = res.json(); } catch (_) { /* JSON でない 200 は失敗扱い */ }
    if (!body || body.id !== id) status = 'bad_body';
  }
  latency.add(res.timings.duration, tags);
  failed.add(status !== '200', tags);
  statuses.add(1, { ...tags, status });
  const app = Number(res.headers['X-Process-Time']);
  if (app > 0) appTime.add(app * 1000, tags);
}

export function handleSummary(data) {
  return { [__ENV.LT_RAW_SUMMARY]: JSON.stringify(data, null, 2) };
}
