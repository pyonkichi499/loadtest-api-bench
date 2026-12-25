import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL;
if (!BASE_URL) {
  throw new Error("BASE_URL environment variable is required");
}

export const options = {
  scenarios: {
    health_ramp: {
      executor: "ramping-arrival-rate",
      startRate: 5,
      timeUnit: "1s",
      preAllocatedVUs: 20,
      maxVUs: 100,
      stages: [
        { duration: "15s", target: 5 },  // ウォームアップ（コールドスタート除外）
        { duration: "30s", target: 20 }, // 低負荷: 20 RPS
        { duration: "30s", target: 50 }, // 中負荷: 50 RPS
        { duration: "10s", target: 0 },  // クールダウン
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],   // エラー率 1% 未満
    http_req_duration: ["p(95)<200"], // p95 レイテンシ 200ms 未満
  },
};

export default function () {
  const res = http.get(`${BASE_URL}/health`);
  check(res, {
    "status is 200": (r) => r.status === 200,
    "body is ok": (r) => r.json("status") === "ok",
  });
}
