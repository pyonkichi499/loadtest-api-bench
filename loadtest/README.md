# 負荷試験

`GET /users/{id}`（ID を指定して 1 行取る）を大量に投げ、API が何リクエスト/秒まで捌けるかを測るツールです。API を直すたびに同じ条件で回し、結果を並べて比べられます。

- **k6**: 到着レート（RPS）を固定して段階的に上げ、上限を探す本命
- **Locust**: 同じ段を別の実装で流し、k6 と同じ結論になるかを確かめる
- **oha / Vegeta**: 手早い確認用（スクリプトなし。[手早い確認](#手早い確認oha--vegeta)）

どちらのツールも `run.py` から起動します。段の設定は [`profiles.json`](profiles.json) に 1 か所だけあり、k6 と Locust で共通です。

> **費用に注意**: BigQuery は 1 リクエストごとに最低 10 MB 課金されます（10 万リクエストで約 $6。毎月 1 TiB の無料枠は約 10 万リクエスト分）。`run.py` は実行前に最大の件数と費用を表示し、確認を求めます。

## 先に知っておくこと: 今の API の上限の見当

コードとローカルの偽 BigQuery で確かめた結果、**BigQuery より先に API の中で詰まる可能性が高い**です。

| 候補 | 上限の見当 | 根拠 |
|---|---|---|
| API のスレッド数 | 1 インスタンス約 **5 本**の同時クエリ。1 クエリ 0.5 秒なら約 10 RPS、10 インスタンスで約 100 RPS | `asyncio.to_thread` の既定は「CPU 数 + 4」スレッド（最大 32）。1 CPU で測ると同時クエリは 5 本で止まった |
| BigQuery API | **100 RPS** 前後 | 1 ユーザー・1 メソッドあたり毎秒 100 リクエスト。1 リクエスト = `jobs.query` 1 回で、サービスアカウントが 1 ユーザーに数えられる |
| Cloud Run の同時実行 | 80 × 10 インスタンス = 800 リクエスト | `deploy.sh` の設定。超えると 429 |

- 最初の 2 つはどちらも 100 RPS 付近に出得るので、RPS の値だけでは区別できません。[どこで詰まったかの見分け方](#どこで詰まったかの見分け方)で切り分けます。
- スレッド数は Cloud Run 上でコンテナから見える CPU 数で決まるため、実際の値は 5 と違うことがあります。
- 1 インスタンスが 5 本で詰まっても、同時実行数の設定は 80 なので、Cloud Run から見ると余裕があり、インスタンスが増えにくい構成です。
- BigQuery のクライアントは `rateLimitExceeded` を自動で再試行します。毎秒 100 リクエストの制限に当たっても、エラーではなく**応答の遅れ**や 60 秒のタイムアウト（504）として見えることがあります。

## 準備

### 1. 負荷をかける場所

**BigQuery を測る間は、手元の PC で十分です。** 上限が 100 RPS 程度で、1 リクエストの応答も小さいため、PC も回線も詰まりません。応答時間にはネットワークの往復が乗りますが、クエリの時間に比べて小さく、`アプリ内p95` には含まれません。

| 測る対象 | 場所 |
|---|---|
| BigQuery | 手元の PC |
| Cloud SQL / Spanner（応答が数 ms、1,000 RPS 以上） | API と同じリージョンの GCE |

#### 手元の PC の場合

[k6](https://grafana.com/docs/k6/latest/set-up/install-k6/)、uv、gcloud CLI（`bq` を含む）を入れ、`gcloud auth login` を済ませます。WSL2（Ubuntu）では、すべて WSL 側に入れます。k6 は次で入ります（Mac は `brew install k6`）。

```bash
curl -fsSL https://dl.k6.io/key.gpg | sudo gpg --dearmor -o /usr/share/keyrings/k6-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/k6-archive-keyring.gpg] https://dl.k6.io/deb stable main" \
  | sudo tee /etc/apt/sources.list.d/k6.list
sudo apt-get update && sudo apt-get install -y k6
```

- 修正前後を比べるときは、同じ PC・同じ回線から流してください。
- 試験中に PC をスリープさせないでください（WSL2 では Windows 側の電源設定で止める）。
- WSL2 は、スリープからの復帰後に時計がずれることがあります。`loadtest.bq report` は手元の時刻でジョブを探すので、ずれていたら試験の前に `sudo hwclock -s` か `wsl --shutdown` で直してください。

#### GCE の場合

```bash
# 負荷をかける VM 用のサービスアカウント
gcloud iam service-accounts create loadgen --project "${GCP_PROJECT_ID}"
LOADGEN_SA="loadgen@${GCP_PROJECT_ID}.iam.gserviceaccount.com"

# Cloud Run の設定を結果に記録するため（閲覧のみ）
gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${LOADGEN_SA}" --role=roles/run.viewer

gcloud compute instances create loadgen \
  --project "${GCP_PROJECT_ID}" --zone "${GCP_REGION}-a" \
  --machine-type e2-standard-4 \
  --image-family debian-12 --image-project debian-cloud \
  --service-account "${LOADGEN_SA}" --scopes cloud-platform

gcloud compute ssh loadgen --project "${GCP_PROJECT_ID}" --zone "${GCP_REGION}-a"
```

VM の中で:

```bash
sudo apt-get update && sudo apt-get install -y git tmux
git clone https://github.com/pyonkichi499/loadtest-api-bench.git && cd loadtest-api-bench

# k6
K6=v1.8.3
curl -sSL "https://github.com/grafana/k6/releases/download/${K6}/k6-${K6}-linux-amd64.tar.gz" | tar xz
sudo mv "k6-${K6}-linux-amd64/k6" /usr/local/bin/

# uv（Locust 用。Locust 本体は uv.lock の版が自動で入る）
curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env
```

- 接続が切れても試験が続くよう、`tmux` の中で実行してください。
- 使い終わったら VM を消します: `gcloud compute instances delete loadgen --zone "${GCP_REGION}-a"`

### 2. 環境変数

| 変数 | 用途 | 例 |
|---|---|---|
| `BASE_URL` | 対象の URL。省略すると `LT_SERVICE` のサービスから自動で調べる | `http://localhost:8000` |
| `LT_AUTH` | ID トークンの取り方。`none`（既定） / `gcloud` / `metadata` | `metadata` |
| `LT_BACKEND` | API がつないでいる DB。`bigquery`（既定） / `cloud-sql` / `spanner` | `bigquery` |
| `LT_SERVICE` | Cloud Run サービス名（既定: `loadtest-api-<LT_BACKEND>`） | |
| `GCP_PROJECT_ID`, `GCP_REGION` | Cloud Run の設定を結果に記録するときに使う | `.env` と同じ |
| `APP_BIGQUERY_PROJECT`, `APP_BIGQUERY_DATASET` | `loadtest.bq` で使う | `.env` と同じ |

`.env` に設定済みなら、ターミナルを開くたびに読み込むだけです（direnv を使っていれば不要）。

```bash
set -a && source .env && set +a
```

### 3. 認証（ID トークン）

今の `deploy.sh` は `--allow-unauthenticated` なので、`LT_AUTH` は不要です。ただし、公開のままだと URL を知る誰でも BigQuery の課金を発生させられます。認証必須にするなら:

```bash
# 公開をやめる（deploy.sh で再デプロイすると公開に戻る点に注意）
gcloud run services remove-iam-policy-binding loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" --region "${GCP_REGION}" \
  --member=allUsers --role=roles/run.invoker

# 負荷をかける側に呼び出しを許可（手元から試すなら user:<メールアドレス> も）
gcloud run services add-iam-policy-binding loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" --region "${GCP_REGION}" \
  --member="serviceAccount:loadgen@${GCP_PROJECT_ID}.iam.gserviceaccount.com" --role=roles/run.invoker
```

| 実行場所 | 設定 |
|---|---|
| GCE | `export LT_AUTH=metadata`（VM のサービスアカウント） |
| 手元 | `export LT_AUTH=gcloud`（`gcloud auth login` した自分） |
| 手元でサービスアカウントを借りる | `LT_AUTH=gcloud` と `LT_IMPERSONATE_SA=<メール>` |

トークンは約 1 時間で切れます。`run.py` は実行のたびに取り直し、試験時間より残りが短ければ始めません。トークンは結果に保存しません。

### 4. BigQuery の確認と ID の書き出し

`bq` を使える人の権限で実行します（手元で実行し、`loadtest/data/ids.txt` を VM に `gcloud compute scp` で送っても構いません）。

```bash
uv run python -m loadtest.bq check   # クラスタリングと 1 クエリのスキャン量（ドライラン。課金なし）
uv run python -m loadtest.bq ids     # 実在する ID を loadtest/data/ids.txt に書き出す（課金 10 MB 程度）
```

- `schemas/bigquery/users.sql` にはクラスタリングの指定がなく、1 クエリごとに表全体を読みます。10 万行なら約 10 MB なので、クラスタリングしても費用は最低課金の 10 MB からほぼ変わりません。行数を増やすときは `CLUSTER BY id` が必要です。
- `check` が 10 MB より大きい値を出したら、`run.py` に `--mb-per-query` で渡すと見積もりが合います。

**ID の選び方**: `ids.txt` から毎回ランダムに 1 件選びます。表全体から均等に選ぶことが大事で、同じ ID が重複しても構いません（Locust のワーカーや k6 を複数にしても、調整は不要です）。

**クエリキャッシュ**: 重複してよいのは、API が BigQuery の結果キャッシュを使わない設定（`APP_BIGQUERY_USE_QUERY_CACHE=false`、既定）だからです。`deploy.sh` がこの値を設定し、`run.py` はデプロイ済みの設定を確認して、切れていなければ警告します。この設定が入る前にデプロイしたサービスは、**一度再デプロイが必要**です。実際に当たった数は `loadtest.bq report` で分かります。

### 5. 費用の上限を決める（初回のみ）

`run.py` の自動停止は、このツールからの負荷にしか効きません。BigQuery の [1 日あたりの上限](https://docs.cloud.google.com/bigquery/docs/custom-quotas)は既定で 200 TiB（約 $1,250 分）なので、下げておくと安心です。

- 設定場所: Google Cloud コンソールの「IAM と管理」→「割り当てとシステム上限」で BigQuery API の **Query usage per day** を選び、値を変更
- 目安: 1 TiB（約 10 万リクエスト ≒ $6）。上限探しを 1 回流しても最大約 0.5 TiB
- 同じプロジェクトの他のクエリも止まるので、共用のプロジェクトでは注意してください。厳密な上限ではなく、少し超えることがあります

### 6. Cloud Run の設定をそろえる

比べる試験の間は設定を固定します。本計測の前に最小インスタンスを 1 以上にします（その間は課金が続くので、終わったら 0 に戻す）。

```bash
gcloud run services update loadtest-api-bigquery \
  --project "${GCP_PROJECT_ID}" --region "${GCP_REGION}" --min-instances 1
```

`deploy.sh` で再デプロイすると 0 に戻ります。設定は実行のたびに `meta.json` に記録され、比較時に違いがあれば警告が出ます。

## 実行

リポジトリ直下で、上から順に進めます。`--dry-run` を付けると、計画と費用だけを表示します。

```bash
# 1. 動作確認: 1 RPS × 1 分（60 件）
uv run python -m loadtest.run k6 smoke

# 2. 基準値: 5 RPS × 5 分（約 1,650 件）
uv run python -m loadtest.run k6 baseline --label "修正前"

# 3. 上限探し: 10→20→30→40→60→80→100→120 RPS（最長 17 分、最大 約 5.4 万件 ≒ $3.2）
uv run python -m loadtest.run k6 ramp --label "修正前"

# 4. Locust で確かめる: k6 で見えた上限の前後だけ流す（例: 上限が 40 だった場合）
uv run python -m loadtest.run locust ramp --steps 30,40,60 --label "修正前"
```

`smoke` のあと、[BigQuery 側の集計](#bigquery-側の集計)でキャッシュヒットが 0 か、1 リクエストの課金量が想定どおりかを確かめてから先へ進んでください。

大きな変更のときだけ回すもの:

```bash
# 持続: 上限の 7〜8 割で 10 分（上限 40 なら 30 RPS で約 1.9 万件 ≒ $1.1）
uv run python -m loadtest.run k6 soak --steps 30

# コールドスタート: 最小インスタンスを 0 にし、15 分以上アクセスを止めてインスタンスが 0 になってから
uv run python -m loadtest.run k6 coldstart
```

### レートの上げ方

- 一度に大きく上げると、Cloud Run のインスタンス増加（1 分平均で判断）が追いつかず、低く出ます。1 段は 2 分ほど保ちます。
- 上限の見当がついたら、その前後を細かくします: `--steps 40,45,50,55,60`
- 120 RPS まで条件内だったら上へ伸ばします: `--steps 100,150,200,300`
- 時間を変えるときは `--hold 120 --ramp 30`（秒）。Locust では `--hold` を 5 の倍数にしてください（1 ユーザーが 5 秒に 1 回投げるため）。
- 修正前後の比較では、段・時間・Cloud Run の設定を変えないでください。

### 自動で止まる条件

段の保持に入って 30 秒たってから、その段の**エラー率が 5%** または **p95 が 5 秒**を超えると止まります（`--abort-error-rate`、`--abort-p95-ms` で変更）。手で止めるときは Ctrl+C を 1 回だけ押すと、そこまでの結果が保存されます。

### 途中経過をブラウザで見る

**k6**: 環境変数を付けると、実行中だけ http://localhost:5665 にグラフが出ます。

```bash
K6_WEB_DASHBOARD=true uv run python -m loadtest.run k6 ramp --steps 3,5,10
```

**Locust**: `--web` を付けると http://localhost:8089 で経過を見られます。VM で動かすときは、手元から `gcloud compute ssh loadgen --zone "${GCP_REGION}-a" -- -L 8089:localhost:8089` でつなぎます。

## 結果の見方

実行ごとに `loadtest/results/<日時>-<ツール>-<種類>/` ができます（URL などを含むので Git には入れません。残したいものは別に保存してください）。

| ファイル | 内容 |
|---|---|
| `summary.md` / `summary.json` | 段ごとの結果と判定 |
| `meta.json` | ラベル、段、コミット、Cloud Run のリビジョンと設定 |
| `bq.json` | `loadtest.bq report` の結果 |
| `k6_raw.json` / `locust*` | ツールの生の出力 |

値は、レートを上げている間を除いた**保持区間だけ**の集計です。

| 列 | 見方 |
|---|---|
| 送信RPS | 目標を下回ったら、負荷側が予定どおり送れていない |
| 成功RPS | 200 かつ本文の ID が一致したもの |
| アプリ内p95 | `X-Process-Time`（API の中でかかった時間。k6 のみ） |
| ステータス | `0` は接続失敗かタイムアウト、`bad_body` は 200 だが本文が違う |

**捌けた RPS** は、次をすべて満たし続けた最後の段です: エラー率 1% 以下、送信が目標の 95% 以上、p95 が最初の段の 2 倍以内（増えた幅が 50 ms 以内なら 2 倍を超えても可）。合格ラインではなく、応答が急に悪くなる点を機械的に拾うための仮の基準です（`plan.py` の `judge`）。実際の上限は、この段と次の段の間にあります。

### 修正前後を比べる

```bash
uv run python -m loadtest.compare loadtest/results/<修正前> loadtest/results/<修正後>
```

「APIのコミット」は、`deploy.sh` がデプロイ時に付けたラベルの値です（`-dirty` は未コミットの変更を含むデプロイ）。ラベルが付く前のデプロイでは「不明」になります。

### BigQuery 側の集計

```bash
uv run python -m loadtest.bq report loadtest/results/<結果>
```

試験時間帯のジョブを段ごとに集計します（最低 10 MB の課金）。`roles/bigquery.resourceViewer` と `roles/bigquery.user` が要ります。`--print-sql` で SQL だけ表示できます。

### どこで詰まったかの見分け方

| 見えたこと | 疑う場所 | 次に試すこと |
|---|---|---|
| アプリ内 p95 は伸びたのに、BigQuery の「待ち + 実行」は伸びていない | API のスレッド待ち、または BigQuery API の制限による再試行。下の 2 行で区別 | |
| ↑ で、ジョブ/秒が 100 よりかなり低い | API のスレッド数 | スレッド数を増やす、`--concurrency` を下げる、`--max-instances` を増やす |
| ↑ で、ジョブ/秒が 100 付近で頭打ち | BigQuery API の毎秒 100 リクエスト | コンソールの「API とサービス」→ BigQuery API でエラーを確認。キャッシュや別の DB を検討 |
| BigQuery の「待ち」が伸びた | 同時実行枠・スロット | 同じプロジェクトの他のクエリを確認 |
| BigQuery の「実行」が伸びた | クエリそのもの | スキャン量と slot を確認 |
| クライアントの p95 だけ伸び、アプリ内は変わらない | Cloud Run の入口での待ち、ネットワーク | インスタンス数を確認 |
| 429 が出た | Cloud Run の最大インスタンス数 | Cloud Monitoring でインスタンス数が上限に達したか確認 |
| 404 が出た | ID 一覧とデプロイ先のデータの不一致 | 表を作り直したら `loadtest.bq ids` をやり直す |
| 500 が出た | API の例外 | Cloud Logging でエラーを見る（権限、表の名前、BigQuery の 1 日の上限など） |
| 504 が出た | 60 秒のタイムアウト | 手前の段で応答が伸び始めた点を見る |
| 「送れなかったリクエスト」が出た | k6 の VU 不足 | API が遅いだけなら上の行へ。そうでなければ `--max-vus` か VM を増やす |

インスタンス数と CPU 使用率は、Cloud Run コンソールの「指標」で試験時間帯を見ます。

**k6 と Locust で結果が違うとき**: Locust はユーザーが応答を待つ方式なので、応答が 5 秒を超えると送信 RPS が落ちます。また、送るタイミングが k6 ほど均等でないため、上限付近では p95 が高めに出ます。「捌けた RPS」が 1 段以内なら一致とみて構いません。

## 手早い確認（oha / Vegeta）

結果の保存・自動停止・費用の確認がないので、低いレートと短い時間で使ってください。下の例は 5 RPS × 30 秒 = 150 件です。

```bash
shuf -n 1000 loadtest/data/ids.txt | sed "s|^|${BASE_URL}/users/|" > /tmp/urls.txt
TOKEN=$(gcloud auth print-identity-token)   # 認証が不要なら省き、下の -H / -header も外す

oha --urls-from-file -q 5 -z 30s --latency-correction -H "Authorization: Bearer ${TOKEN}" /tmp/urls.txt

sed 's/^/GET /' /tmp/urls.txt \
  | vegeta attack -rate 5 -duration 30s -header "Authorization: Bearer ${TOKEN}" | vegeta report
```

## ローカルで試す（課金なし）

シナリオを直したときは、SQLite 版の API に向けて動作を確かめられます。

```bash
uv run python scripts/seed.py --db-type sqlite --sqlite-path seed.db --count 1000 --seed 42
APP_DB_TYPE=sqlite APP_SQLITE_PATH=seed.db uv run uvicorn loadtest_api.main:app --port 8000

# 別の端末で
python3 -c "import sqlite3; print(*[r[0] for r in sqlite3.connect('seed.db').execute('SELECT id FROM users')], sep='\n')" > /tmp/ids.txt
uv run python -m loadtest.run k6 ramp --base-url http://localhost:8000 --service '' \
  --ids /tmp/ids.txt --steps 5,10 --ramp 5 --hold 10
```
