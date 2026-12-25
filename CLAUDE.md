# CLAUDE.md - Project Instructions for loadtest-api-bench

## Project Overview

Load testing API backend built with FastAPI. Compares Cloud SQL / Spanner / BigQuery response characteristics on Cloud Run using k6 and Locust.

## Key Decisions (Already Finalized)

These decisions have been made and MUST be followed:

1. **Framework**: FastAPI
2. **ORM**: SQLAlchemy 2.0
3. **PK**: UUID (all DBs unified, for Spanner compatibility)
4. **Class Design**: Template Method pattern (案C) — see `docs/ARCHITECTURE.md`
5. **async/sync**: async interface unified. Cloud SQL/SQLite use native async, Spanner/BigQuery wrap sync via `asyncio.to_thread()`
6. **API spec**: api.yaml is maintained as a specification reference. Server code generation (openapi-generator) is not used; all implementation is hand-written in `src/loadtest_api/`. Conformance to api.yaml is verified via schemathesis contract tests.
7. **Testing**: TDD (t-wada style Red-Green-Refactor). Unit tests only for now (SQLite in-memory). Integration tests added later.
8. **DI**:
   - Logging: structured JSON on Cloud Run, human-readable locally
   - DB: SQLite for tests, real DBs for production
9. **DB operations**: Read-only (no writes)
10. **Seed data**: ~100,000 records
11. **Repository**: `loadtest-api-bench` (public on GitHub)

## Do Not Run Without Explicit Instruction

The user runs these themselves. Do not run them unless the user explicitly asks for that specific run in the current conversation. Preparing code, showing the command, and `--dry-run` are fine.

- **Load generation** against any deployed service or real DB: `loadtest.run`, `k6`, `locust`, `oha`, `vegeta`, or loops of requests
- **Deploys and cloud changes**: `./deploy.sh`, and any `gcloud` / `bq` command that creates, updates, or deletes resources, IAM, or data (including `scripts/seed.py` against a real DB)
- **Billed BigQuery queries**: `loadtest.bq ids`, `loadtest.bq report`, `bq query` without `--dry_run`

Read-only commands (`gcloud ... describe` / `list`, `bq show`, `loadtest.bq check`) and load against a local server (SQLite) are allowed.

## Project Structure

```
loadtest-api-bench/
├── api.yaml                    # OpenAPI spec (Single Source of Truth)
├── pyproject.toml              # uv project config
├── uv.lock                     # Locked dependencies (committed)
├── Dockerfile
├── deploy.sh                   # Cloud Run deployment script
├── .env.example                # Environment variable template
├── .github/
│   └── workflows/
│       └── ci.yml              # CI pipeline
├── scripts/
│   └── seed.py                 # Seed data generator
├── devlog/                     # Development diary
├── src/
│   └── loadtest_api/
│       ├── __init__.py
│       ├── main.py             # FastAPI app
│       ├── config.py           # pydantic-settings
│       ├── dependencies.py     # DI providers
│       ├── logging.py          # Log format factory
│       ├── middleware.py        # Request/Response middleware
│       ├── models/
│       │   └── user.py         # SQLAlchemy ORM + Pydantic schemas
│       ├── api/
│       │   └── users.py        # Route handlers
│       └── repositories/
│           ├── base.py         # DBAccessor (ABC)
│           ├── async_accessor.py  # AsyncDBAccessor
│           ├── sync_accessor.py   # SyncDBAccessor
│           ├── sqlite.py       # SQLiteAccessor
│           ├── cloud_sql.py    # CloudSQLAccessor
│           ├── spanner.py      # SpannerAccessor
│           └── bigquery.py     # BigQueryAccessor
├── tests/
│   ├── conftest.py             # SQLite in-memory fixture
│   ├── test_repositories.py    # Repository unit tests
│   ├── test_api_users.py       # API endpoint tests
│   ├── test_middleware.py      # Middleware unit tests
│   ├── test_logging.py         # Logging unit tests
│   ├── test_seed.py            # Seed script unit tests
│   ├── test_api_contract.py    # schemathesis contract tests
│   ├── test_openapi_spec.py    # api.yaml vs implementation OpenAPI diff
│   ├── test_config.py          # Settings validation tests
│   ├── test_bigquery_accessor.py  # BigQuery connection settings tests
│   ├── test_lifespan.py        # Engine disposal tests
│   ├── test_loadtest.py        # Load test tooling unit tests (no load is generated)
│   └── test_smoke.py           # Real uvicorn smoke tests (marker: smoke)
└── loadtest/                   # Load test tooling (k6 / Locust), see loadtest/README.md
```

## Development Commands

```bash
uv run pytest tests/ -v        # Run tests
uv run python scripts/seed.py --db-type sqlite --sqlite-path seed.db --count 100000  # Seed data
uv run uvicorn loadtest_api.main:app --reload  # Local dev server
```

## Implementation Status & Roadmap

Initial implementation (project setup, `api.yaml`, FastAPI app, DI, repositories, Dockerfile, Cloud Run deploy script, and Phase 1 local stabilization) is complete.
See `docs/ROADMAP.md` for the upcoming phases (Phase 2+: real DB setup & seeding, DB integration tests, Cloud Run reproducibility, and load testing with `loadtest/`).

## Test Naming Convention

Use Japanese for test method names:
```python
def test_ユーザーIDで1件取得できる():
    ...
```

## Architecture Reference

See `docs/ARCHITECTURE.md` for full class design details, code examples, and rationale.
