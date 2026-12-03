# Firm Payments Service

## Overview

A single synchronous bulk-payment endpoint: one paying firm transfers funds to
multiple receiving firms in one database transaction. Built with FastAPI,
async SQLAlchemy 2.x, asyncpg, PostgreSQL, and Alembic. Concurrency safety comes
from PostgreSQL row-level locks, not in-process state.

## Quick start with Docker

```bash
docker compose up -d --build --wait
make migrate   # apply Alembic migrations
curl -fsS http://localhost:8000/health        # {"status":"ok"}
```

The API container reads `DATABASE_URL` from Compose (host `postgres`). The
database is not migrated automatically; run `make migrate` after the stack
starts. `make seed` inserts the three sample firms used by the
[example request](#example-request), and `make clear` removes them. Automated
tests use isolated fixtures; see [Sample data](#sample-data).

## Run on the host

Requires Python >= 3.12, `uv 0.13.8` (pinned by `[tool.uv] required-version` in
`pyproject.toml`), and PostgreSQL reachable from the host (for example
`docker compose up -d postgres`, default port 5432).

```bash
uv sync
cp .env.example .env              # .env is gitignored and not loaded automatically
set -a && source .env && set +a
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

## API contract

`GET /health` returns `200 {"status":"ok"}` (liveness only).

`POST /v1/firm-payments`:

| Status | `detail.code` | `detail.message` | Additional `detail` fields |
| --- | --- | --- | --- |
| 201 | — | — | Body: `{"status":"created","total_amount_cents":<int>,"payments_created":<int>}` |
| 404 | `payer_not_found` | "Payer firm not found" | `payer_firm_uuid` |
| 422 | `payee_not_found` | "One or more payee firms were not found" | `missing_payee_uuids` (deduplicated, request order) |
| 422 | `insufficient_funds` | "Insufficient balance" | `required_cents`, `available_cents` |
| 422 | `validation_error` | "Invalid request payload" | `errors`: sanitized list of `{loc, msg, type}` |
| 500 | `internal_error` | "Internal server error" | Constant safe message; no SQL/stack traces |

All application errors use `{"detail": {"code", "message", ...}}`; framework
404/405 responses keep Starlette's default `{"detail": "..."}` shape. A missing
payer (404) takes precedence over missing payees and insufficient funds.

## Example request

Insert the sample firms first (the database must already be migrated):

```bash
make seed
```

Then send the challenge sample request (amounts are strings, USD with up to two
decimals):

```bash
curl -fsS -X POST http://localhost:8000/v1/firm-payments \
  -H 'Content-Type: application/json' \
  -d '{
    "payer_firm_uuid": "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41",
    "payments": [
      {
        "amount": "6250",
        "payee_firm_uuid": "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25",
        "description": "Overflow returns, August 2026"
      },
      {
        "amount": "5800.5",
        "payee_firm_uuid": "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25",
        "description": "Amended returns, August 2026"
      },
      {
        "amount": "1200.75",
        "payee_firm_uuid": "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10",
        "description": "Bookkeeping cleanup, 3 clients"
      }
    ]
  }'
```

Expected response:

```json
{"status":"created","total_amount_cents":1325125,"payments_created":3}
```

Expected balances after the request (cents):

| Firm | Balance |
| --- | --- |
| Pinecrest CPA Group | 3_674_875 |
| Lopez Bookkeeping | 170_075 |
| Nair Tax Services | 1_405_050 |

There are three `payments` rows, one per request entry. The two Nair entries
are aggregated for the balance update but remain separate payment records.

Run `make clear` to remove the three sample firms and any payment rows that
reference them.

## Tests

```bash
uv run pytest                      # unit + integration
uv run pytest -m "not integration" # unit only; no PostgreSQL needed
```

Integration tests require PostgreSQL reachable at `localhost:5432` (for example
`docker compose up -d postgres`). They need no extra environment variables.
Fixtures derive `firm_payments_test` from `DATABASE_URL` (falling back to
`postgresql+asyncpg://postgres:postgres@localhost:5432/firm_payments`), create
it if missing, and run `alembic upgrade head` every session; tables are
truncated between tests. No `TEST_DATABASE_URL` is used. Because the test
database is shared, integration runs must be sequential (do not run two suites
concurrently against the same database).

## Sample data

There is no automatic runtime, test, or CI seed path. The manual dev targets
are:

- `make migrate` — apply Alembic migrations.
- `make seed` — insert the three canonical firms; requires `make migrate`, is
  idempotent via `ON CONFLICT (uuid) DO NOTHING`, never resets existing
  balances, and is not included in the image.
- `make clear` — delete those three firms and every payment row that references
  them (for example, payments created by the example request).

Automated tests create the same firms through pytest fixtures in
`tests/integration/conftest.py` against the isolated test database.

## Architecture and assumptions

- **Layering:** API routes/schemas → `BulkPaymentService` → repositories →
  `AsyncSession` → PostgreSQL. Repositories never commit.
- **Transaction ownership:** the service owns exactly one transaction, locks all
  participating firms first, validates, mutates balances, inserts payment rows,
  and returns only after commit. A fresh session is used per request.
- **Locking:** PostgreSQL's default `READ COMMITTED` isolation (not set
  explicitly by the app) plus
  `SELECT ... WHERE uuid IN (...) ORDER BY firms.id ASC FOR UPDATE` with
  `populate_existing`. Every balance-mutating path must follow the same
  ascending-ID lock protocol; deterministic ordering reduces, but does not
  eliminate, residual deadlock risk.
- **Money:** integer cents in `BIGINT`; strict string parsing with a full-match
  regex `(?:0|[1-9][0-9]*)(?:\.[0-9]{1,2})?`, max 64 characters, `Decimal`
  with traps; no binary floating point.
- **Payments:** self-payments are allowed and the funds check uses the gross
  request total; duplicate payees are aggregated for balance updates but each
  request entry still creates one payment row.
- **Limits:** 1–500 payments per request; optional description defaults to `""`
  and is limited to 500 characters; NUL/lone-surrogate descriptions rejected;
  unknown fields rejected.
- **Out of scope:** authentication, authorization, idempotency.

## Known limitations

- No idempotency: a retry after a post-commit timeout can duplicate transfers.
- No authentication or authorization.
- No request-body-size or rate limiting.
- Response cent fields (`total_amount_cents`, `required_cents`,
  `available_cents`) are JSON integers up to 2^63−1; JavaScript clients lose
  precision above 2^53. Request amounts must already be strings.
- Integration tests share one test database and must run sequentially.
- No explicit retry policy for transient database errors.
- `/health` is a liveness check only; it does not probe the database.

## AI usage
### Initial task analysis: ChatGPT. 
Why: used it before as a personal mentor for system design training, so it has a good understanding of my tech stack and skills. Dialog: https://chatgpt.com/share/6b0efdc2-3a20-83eb-b5b4-dff38cd23866  
### Project creation: OpenCode with 4 agents (configured in .opencode/ directory):
  - Orchestrator: accept task and coordinated development workflow. Model: Deepseek V4.1 Flash
  - Architect: prepares the feature implementation plan, then waits for my approval. Model: Gemini 4 Neon
  - Developer: Implements the approved plan. Model: Deepseek V4.1 Flash
  - Reviewer: independently reviews code changes for correctness, bugs and architecture plan match. Model: Claude Opus 5.5
  - After review another session with Developer can be started to fix the issues found, with the following review.
  - OpenCode dialog stored in the docs/ folder (both source json-formatted export file and its convertion to human-readable .md format)
  - After the work was done performed separate single agent verification session with Deepseek V4.1 Flash (in russian), where cleaned the redundant code and fixed some minor issues found.

Why this approach: built this multi-agent solution for a pet project to test the agentic development capabilities and experiment with different agents, found it useful. 

Why these models: Deepseek is good in code building and rather cheap to handle main agentic work. Gemini and Claude Opus were used for independent quality control to prevent single model biases.

### What challenges met and discoveries made:
- Didn't understand the part related to sample request at first: do I need to populate it to database, or it is just an example. Used it as a fixture for integration tests + created a 'make seed' command to insert for manual test, if required.
- Gemini 4 Neon was not the best choice for the Architect role: tend to overengineering. Had to clean some unnecessary changes made (mainly redundant tests).
- DeepSeek V4.1 Flash, on the other hand, performed well both in coding and analysis.

## How much time did you spend on this task?
3h to 6h

## How proud are you of your work?
Fairly proud