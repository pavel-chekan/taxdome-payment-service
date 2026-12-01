# Firm Payments Service --- Architecture & Implementation Plan

**Project:** TaxDome Technical Challenge --- Firm Payments\
**Document purpose:** Implementation specification for an AI coding
agent\
**Status:** Proposed architecture\
**Primary language:** Python

------------------------------------------------------------------------

## 1. Mission and scope

Build an HTTP service that accepts a bulk payment request from one firm
and transfers funds to multiple receiving firms.

The service must:

1.  Identify the paying firm using `payer_firm_uuid`.
2.  Validate every payment entry.
3.  Calculate the total amount in US cents.
4.  Verify that the payer has enough funds for the entire request.
5.  If funds are insufficient, reject the complete request with HTTP
    `422` and make no database changes.
6.  If funds are sufficient, create all payment records, debit the
    payer, credit all payees, and return HTTP `201`.

The service must be safe when deployed as multiple load-balanced
application instances. A relational database (PostgreSQL is the
implementation target) must coordinate concurrent requests.

### Out of scope

Do not introduce microservices, message brokers, background workers,
Redis locks, or distributed transactions. The challenge is a single
synchronous transactional operation.

Do not implement authentication, authorization, a user interface, or
payment-provider integration unless explicitly requested later.

------------------------------------------------------------------------

## 2. Functional contract

### 2.1 Endpoint

`POST /v1/firm-payments`

Content type: `application/json`

### 2.2 Request format

``` json
{
  "payer_firm_uuid": "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41",
  "payments": [
    {
      "amount": "1200.75",
      "payee_firm_uuid": "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10",
      "description": "Bookkeeping cleanup, 3 clients"
    },
    {
      "amount": "300",
      "payee_firm_uuid": "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25",
      "description": "Referral fee, 2 clients"
    }
  ]
}
```

The `amount` is a string containing a positive USD amount with at most
two decimal places. JSON comments are not part of the actual request.

### 2.3 Success response

Return HTTP `201 Created` only after the database transaction has
committed.

A useful response body is:

``` json
{
  "status": "created",
  "total_amount_cents": 150075,
  "payments_created": 2
}
```

The exact success response body is not prescribed by the challenge. Keep
it small and document it in the README.

### 2.4 Insufficient-funds response

Return HTTP `422 Unprocessable Entity`. No payment rows or balance
changes may remain committed.

Example:

``` json
{
  "detail": {
    "code": "insufficient_funds",
    "message": "Insufficient balance",
    "required_cents": 150075,
    "available_cents": 100000
  }
}
```

### 2.5 Other errors

The challenge explicitly specifies `201` for success and `422` for
insufficient funds. It does not prescribe all other error statuses. Use
and document a consistent policy:

  Condition                              Suggested status Suggested code
  ------------------------------------ ------------------ ----------------------
  Invalid JSON or schema                              422 `validation_error`
  Payer UUID does not exist                           404 `payer_not_found`
  Payee UUID does not exist                           422 `payee_not_found`
  Insufficient payer balance                          422 `insufficient_funds`
  Unexpected internal/database error                  500 `internal_error`

Do not expose SQL, stack traces, or internal exception details in HTTP
responses.

------------------------------------------------------------------------

## 3. Technology choices

Use commonly adopted libraries and keep the dependency set small.

  Concern              Choice
  -------------------- ------------------------------------------------------
  Runtime              Python 3.13 or a compatible supported Python version
  HTTP API             FastAPI
  Request validation   Pydantic v2
  ORM / SQL            SQLAlchemy 2.x
  Database             PostgreSQL
  PostgreSQL driver    asyncpg
  Migrations           Alembic
  Tests                pytest, pytest-asyncio, HTTPX
  Lint / format        Ruff
  Local environment    Docker and Docker Compose

Use SQLAlchemy's async engine and `AsyncSession`. Do not assume that
async execution itself prevents race conditions; concurrency correctness
must come from database transactions and row-level locks.

------------------------------------------------------------------------

## 4. Architecture

Use a lightweight layered architecture. Avoid creating abstractions that
do not serve this challenge.

``` text
HTTP request
    |
    v
FastAPI route / Pydantic schema
    |
    v
BulkPaymentService (application / business logic)
    |
    +---- FirmsRepository
    |
    +---- PaymentsRepository
    |
    v
SQLAlchemy AsyncSession
    |
    v
PostgreSQL transaction
    |
    +---- firms
    |
    +---- payments
```

### 4.1 Layers and responsibilities

**API layer** - Defines the endpoint. - Validates the request shape. -
Calls the application service. - Maps domain/application errors to HTTP
responses. - Contains no balance mutation logic.

**Application service** - Owns the use-case orchestration and
transaction boundary. - Resolves all participating firms. - Locks the
relevant rows. - Checks business rules and available funds. - Applies
balance changes and inserts payment records. - Returns a result DTO.

**Repositories** - Encapsulate database queries. - Do not independently
commit or roll back. - Receive the session/transaction context from the
service. - Provide operations such as locking firms, updating balances,
and inserting payments.

**Database layer** - Creates the async engine and session factory. -
Provides request/service-scoped sessions. - Does not hide transaction
boundaries.

### 4.2 Suggested project layout

``` text
firm-payments/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/
│   │   ├── routes/
│   │   │   └── payments.py
│   │   ├── schemas/
│   │   │   └── payments.py
│   │   └── dependencies.py
│   ├── services/
│   │   └── bulk_payment.py
│   ├── repositories/
│   │   ├── firms.py
│   │   └── payments.py
│   ├── models/
│   │   ├── firm.py
│   │   └── payment.py
│   ├── db/
│   │   ├── session.py
│   │   └── base.py
│   └── exceptions.py
├── migrations/
├── tests/
│   ├── unit/
│   │   ├── test_amounts.py
│   │   └── test_schemas.py
│   └── integration/
│       ├── conftest.py
│       ├── test_bulk_payment.py
│       └── test_concurrency.py
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── .env.example
├── .gitignore
└── README.md
```

Keep the implementation smaller if some files would otherwise contain
only trivial wrappers. The layout is a guide, not a requirement to
create empty abstractions.

------------------------------------------------------------------------

## 5. Data model

The challenge defines two tables.

### 5.1 `firms`

  Column            Suggested type   Constraints / meaning
  ----------------- ---------------- ----------------------------------------
  `id`              BIGINT           Primary key
  `name`            TEXT             Firm name, not null
  `balance_cents`   BIGINT           Current balance in USD cents, not null
  `uuid`            TEXT or UUID     Public identifier, unique and not null

The supplied challenge schema shows integer identifiers and integer cent
balances. `BIGINT` is recommended for headroom; if strict schema
fidelity is preferred, explain the choice in the README.

Add a database check constraint:

``` sql
CHECK (balance_cents >= 0)
```

Add a unique index/constraint on `uuid`.

### 5.2 `payments`

  Column            Suggested type   Constraints / meaning
  ----------------- ---------------- ---------------------------
  `id`              BIGINT           Primary key
  `payer_firm_id`   BIGINT           Foreign key to `firms.id`
  `payee_firm_id`   BIGINT           Foreign key to `firms.id`
  `amount_cents`    BIGINT           Positive amount in cents
  `description`     TEXT             Payment description

Add a check constraint:

``` sql
CHECK (amount_cents > 0)
```

Add indexes on `payer_firm_id` and `payee_firm_id` if useful for
expected access patterns. Do not add speculative tables or fields
unrelated to the challenge.

### 5.3 Challenge test data (test fixtures only)

The challenge supplies three firms and starting balances:

-   Pinecrest CPA Group: `5_000_000` cents, uuid
    `3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41`.
-   Lopez Bookkeeping: `50_000` cents, uuid
    `8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10`.
-   Nair Tax Services: `200_000` cents, uuid
    `e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25`.

**Intentional deviation from the challenge PDF.** No runtime or CLI
seed script, seed command, seed migration, or image-bundled sample data
exists. The sample firms are used for automated testing only and are
created exclusively by pytest fixtures in
`tests/integration/conftest.py`, against an isolated test database.
Rationale: test and demo records must not leak into non-test
environments, and runtime artifacts stay schema/app-only.

------------------------------------------------------------------------

## 6. Money handling and input validation

Never use binary floating-point (`float`) for money.

Parse the amount string using `Decimal`, validate its textual format,
and convert it to an integer number of cents before entering the
business operation.

Recommended accepted format:

``` regex
^\d+(?:\.\d{1,2})?$
```

This accepts values such as `"300"`, `"300.5"`, and `"300.50"`. It
rejects signs, exponent notation, commas, and more than two fractional
digits.

Example conversion:

``` python
from decimal import Decimal

def to_cents(amount: str) -> int:
    value = Decimal(amount)
    if not value.is_finite() or value <= 0:
        raise ValueError("Amount must be positive and finite")
    if value != value.quantize(Decimal("0.01")):
        raise ValueError("Amount must have at most two decimal places")
    return int(value * 100)
```

Validate the regex before or alongside `Decimal` parsing so the accepted
API format is explicit.

Also validate: - `payer_firm_uuid` and every `payee_firm_uuid` as UUIDs
(or use the exact representation chosen for the database). - `payments`
is non-empty. - Each amount is positive. - Description has a documented
maximum length. - Request size / number of payment entries has a
reasonable documented limit. - The total amount does not overflow the
chosen database integer range.

Avoid undocumented business restrictions. In particular, the challenge
does not state whether self-payments are permitted. Do not silently
reject a payer paying itself; either support it consistently or document
an explicit assumption and test it. If supported, the net balance effect
for that firm is zero, while the payment record can still be created.

------------------------------------------------------------------------

## 7. Transaction and concurrency design

This is the most important part of the challenge.

### 7.1 Required invariant

For every committed request:

-   The payer is debited by the sum of all payment amounts.
-   Each payee is credited by the sum of payments addressed to that
    payee.
-   One payment row exists for every payment entry in the request.
-   No firm balance becomes negative.
-   A failed request leaves all balances and payment rows unchanged.

All of these changes must commit or roll back as one database
transaction.

### 7.2 Why a simple read-then-write is unsafe

With multiple application instances, two requests can read the same
payer balance concurrently. Both may decide that sufficient funds are
available and overspend the account.

An in-process mutex is not sufficient because different application
instances do not share process memory.

Use PostgreSQL row-level locks.

### 7.3 Lock all participating firms in a deterministic order

Within one transaction:

1.  Collect the payer UUID and all payee UUIDs.
2.  Resolve and lock all matching firm rows.
3.  Acquire locks in ascending `firms.id` order.
4.  Verify that every requested UUID resolved to a firm.
5.  Perform balance validation and updates while locks remain held.

Representative SQL:

``` sql
SELECT id, uuid, balance_cents
FROM firms
WHERE uuid = ANY(:firm_uuids)
ORDER BY id
FOR UPDATE;
```

The exact SQLAlchemy expression may differ. Ensure the generated SQL
includes `ORDER BY firms.id` before `FOR UPDATE`.

Deterministic lock ordering reduces deadlock risk, including when two
requests transfer funds in opposite directions (A to B and B to A). It
does not mean deadlocks are impossible in every possible future
extension; handle database errors safely and consider retry policy only
if justified.

### 7.4 Transaction sequence

The application service should follow this sequence:

``` text
Validate request syntax and convert all amounts to cents
    |
Begin database transaction
    |
Lock payer and all payee firm rows in ascending firm ID order
    |
Verify payer exists and every payee exists
    |
Calculate total debit and per-payee credit totals
    |
Check payer balance >= total debit
    |
If insufficient: raise domain error -> transaction rolls back
    |
Debit payer
    |
Credit each payee by its aggregated total
    |
Insert one payment row per request payment entry
    |
Commit transaction
    |
Return HTTP 201
```

The service must not send the success response before commit succeeds.

### 7.5 Aggregate credits

Multiple entries can target the same payee. Preserve one `payments` row
per request entry, but aggregate balance updates per payee.

Example:

``` python
credits_by_payee_id: dict[int, int] = {}

for payment in payments:
    credits_by_payee_id[payment.payee_id] = (
        credits_by_payee_id.get(payment.payee_id, 0)
        + payment.amount_cents
    )
```

Then update each payee balance once.

For a self-payment, ensure the net effect is correct. One safe approach
is to calculate net balance deltas by firm ID (payer debit plus all
payee credits) and apply one delta per locked firm. This avoids
order-dependent in-memory mutations when the payer is also a payee.

### 7.6 Transaction ownership

The application service owns the transaction:

``` python
async with session.begin():
    # lock rows
    # validate business rules
    # mutate balances
    # insert payment rows
# commit has completed here
```

Repositories must not call `commit()` or open independent sessions.
Raising an exception inside the transaction context must cause rollback.

Use a fresh session per request/use-case execution. Never share an
`AsyncSession` across concurrent requests or asyncio tasks.

### 7.7 Isolation level

PostgreSQL's default `READ COMMITTED` isolation level is sufficient for
this design when all balance-changing operations follow the same
row-locking protocol. The row locks serialize operations that touch the
same firms.

Document this assumption: every code path that changes firm balances
must acquire compatible locks or use an equally safe atomic update
strategy. If other writers bypass this protocol, the invariant may no
longer hold.

------------------------------------------------------------------------

## 8. Application service pseudocode

Use this as the behavioral reference, not as code to copy without
adapting types and error handling.

``` python
async def execute_bulk_payment(request):
    normalized_payments = normalize_and_validate_amounts(request.payments)

    requested_uuids = {
        request.payer_firm_uuid,
        *(item.payee_firm_uuid for item in request.payments),
    }

    async with session.begin():
        firms = await firms_repository.lock_by_uuids(
            requested_uuids,
            order_by_id=True,
        )

        payer = require_payer(firms, request.payer_firm_uuid)
        payees = resolve_all_payees(firms, request.payments)

        # Build net deltas so self-payments are handled correctly.
        deltas = {payer.id: -sum(p.amount_cents for p in normalized_payments)}

        for payment, payee in zip(normalized_payments, payees):
            deltas[payee.id] = (
                deltas.get(payee.id, 0) + payment.amount_cents
            )

        if payer.balance_cents < sum(
            p.amount_cents for p in normalized_payments
        ):
            raise InsufficientFundsError(...)

        for firm_id, delta in deltas.items():
            firms[firm_id].balance_cents += delta

        await payments_repository.create_many(
            payer_firm_id=payer.id,
            payments=normalized_payments,
            resolved_payees=payees,
        )

    # The transaction has committed successfully.
    return BulkPaymentResult(...)
```

Implementation notes: - Ensure the payer check is performed against the
locked, current balance. - The payer's available-funds check uses the
gross sum of requested payments, as required by the challenge. Do not
count incoming payments within the same request as funds available to
finance outgoing payments. - Resolve every payee before mutating any
balance. - Validate total and per-firm arithmetic against integer
limits. - Do not commit in repository methods. - Ensure one payment
record is created per input item, even if several items share a payee. -
If any insert or update fails, the whole transaction must roll back.

------------------------------------------------------------------------

## 9. Testing strategy

Use PostgreSQL for integration and concurrency tests. SQLite is not an
adequate substitute for verifying PostgreSQL row-lock behavior.

### 9.1 Unit tests

Test amount parsing and request validation:

  Input        Expected
  ------------ ---------------
  `"100"`      `10000` cents
  `"100.5"`    `10050` cents
  `"100.55"`   `10055` cents
  `"0"`        Rejected
  `"-10"`      Rejected
  `"10.999"`   Rejected
  `"1e3"`      Rejected
  `"abc"`      Rejected

Also test empty payment lists, invalid UUIDs, description length, and
request size limits.

### 9.2 Integration tests

At minimum, test:

1.  Successful payment to multiple payees.
2.  Multiple payment entries to the same payee.
3.  Insufficient funds returns 422 and changes nothing.
4.  Unknown payer behavior.
5.  Unknown payee behavior.
6.  Empty payments are rejected.
7.  A payment insert failure rolls back every balance update and
    inserted row.
8.  A database constraint violation does not leave partial changes.
9.  Self-payment behavior, according to the documented decision.
10. The challenge's sample request and exact expected final balances.

For the sample request, expected balances are:

  Firm                         Before         After
  --------------------- ------------- -------------
  Pinecrest CPA Group     \$50,000.00   \$36,748.75
  Lopez Bookkeeping          \$500.00    \$1,700.75
  Nair Tax Services        \$2,000.00   \$14,050.50

There should be three payment rows.

Integration tests provision firm rows exclusively through the
`make_firm` and `challenge_firms` fixtures defined in
`tests/integration/conftest.py`; they never rely on pre-loaded data.

### 9.3 Concurrency test

This is a required high-value test.

Initial state: - Payer A balance: `$1,000.00`. - Request 1: A pays B
`$700.00`. - Request 2: A pays C `$600.00`.

Run both requests concurrently using separate HTTP requests and separate
database sessions.

Expected: - Exactly one request succeeds with `201`. - Exactly one
request fails with `422`. - Payer A ends with either `$300.00` (if the
\$700 request wins) or `$400.00` (if the \$600 request wins). - Only the
winning request's payment row exists. - The losing payee receives no
credit. - No balance is negative.

Do not assert which request wins; scheduling is nondeterministic.

Use synchronization barriers if necessary to make the test exercise
overlapping requests. Do not use a single shared `AsyncSession` for both
tasks.

### 9.4 Test quality

-   Tests must run against an isolated test database. Integration
    fixtures require an explicitly set `TEST_DATABASE_URL` and fail fast
    if it is unset, does not pass `validate_database_url`, matches
    `DATABASE_URL`, or its database name does not end with `_test`.
    Never fall back to `DATABASE_URL`, because the suite truncates
    tables. Unit tests must stay runnable without PostgreSQL.
-   The async test engine is function-scoped (because
    `asyncio_default_fixture_loop_scope = "function"` would attach a
    session-scoped asyncpg pool to a different loop and fail with
    "attached to a different loop") and is disposed in teardown.
-   Isolation uses `TRUNCATE TABLE payments, firms RESTART IDENTITY` in
    a single statement before yield and again in `finally`; both tables
    are listed explicitly and `CASCADE` is deliberately omitted so the
    cleanup cannot widen damage.
-   Avoid depending on test execution order.
-   Verify persisted database state, not only HTTP response bodies.
-   Include a test that forces an exception after at least one
    in-transaction mutation and verifies complete rollback.

------------------------------------------------------------------------

## 10. Idempotency and other production considerations

The challenge does not require idempotency. Do not let optional features
delay the core implementation.

However, document the retry risk: if a client times out after the server
commits but before the client receives the response, retrying the same
request can create duplicate transfers.

A production extension would add an `Idempotency-Key` header and a
database-backed record with a unique constraint scoped to the payer (or
another appropriate client identity). The key, request fingerprint,
processing state, and final response would need to be persisted
transactionally. Do not implement a partial in-memory idempotency
mechanism.

Other possible future improvements: - Authentication and authorization
for the paying firm. - Audit metadata and correlation IDs. - Request
size and rate limits. - Structured logs and metrics. - A ledger-based
accounting model instead of mutable balances. - Explicit transaction
retry policy for selected transient database errors.

Keep these as documented future work unless the core requirements are
already complete.

------------------------------------------------------------------------

## 11. Implementation plan for the coding agent

Execute the work in small, verifiable steps. Do not generate the entire
project in one pass.

### Phase 0 --- Inspect and plan

1.  Inspect the repository and existing files before modifying anything.
2.  Preserve existing conventions where reasonable.
3.  Confirm Python version and available tooling.
4.  Create a concise implementation checklist.
5.  Do not overwrite user work or unrelated files.

**Exit criteria:** repository structure and implementation plan are
understood.

### Phase 1 --- Bootstrap

1.  Create or update `pyproject.toml`.
2.  Add FastAPI, Pydantic, SQLAlchemy, asyncpg, Alembic, pytest,
    pytest-asyncio, HTTPX, and Ruff as needed.
3.  Create the FastAPI application and health endpoint (optional but
    useful).
4.  Add Dockerfile and Docker Compose with PostgreSQL.
5.  Add `.env.example`; do not commit secrets.
6.  Verify the app starts and PostgreSQL is reachable.

**Exit criteria:** clean environment can start the API and database
using documented commands.

### Phase 2 --- Persistence

1.  Configure SQLAlchemy async engine and session factory.
2.  Define `Firm` and `Payment` models.
3.  Add foreign keys, unique constraints, check constraints, and useful
    indexes.
4.  Configure Alembic.
5.  Create and apply the initial migration.

**Exit criteria:** migrations apply cleanly from an empty database
(upgrade, `alembic check`, downgrade/upgrade round-trip) and match the
ORM models.

### Phase 3 --- Schemas and validation

1.  Define Pydantic request and response schemas.
2.  Validate UUID fields.
3.  Validate the amount string format and maximum decimal places.
4.  Convert amounts to integer cents in a well-tested utility/domain
    function.
5.  Reject empty payment lists and invalid values.
6.  Set documented limits for description length and request size.

**Exit criteria:** unit tests cover valid and invalid amount and request
inputs.

### Phase 4 --- Repositories

1.  Implement firm lookup and `SELECT ... FOR UPDATE` with
    `.execution_options(populate_existing=True)`; with
    `expire_on_commit=False`, an already-loaded `Firm` in the identity
    map would otherwise keep a stale balance before the funds check.
2.  Ensure all participating firms are locked in ascending database ID
    order.
3.  Detect missing payer and payee UUIDs.
4.  Implement balance persistence without committing inside
    repositories.
5.  Implement bulk payment-row insertion without committing inside
    repositories.
6.  Create `tests/integration/conftest.py` with PostgreSQL test-database
    fixtures (`TEST_DATABASE_URL`, migration setup, truncation cleanup,
    `make_firm`, `challenge_firms`). Migration setup is recommended as a
    session-scoped synchronous fixture that runs `alembic upgrade head`
    in a subprocess, passing `TEST_DATABASE_URL` as `DATABASE_URL` in
    the child environment. If a sync fixture instead overrides the
    variable in-process, it must use `pytest.MonkeyPatch.context()` and
    restore it afterwards (session-scoped fixtures cannot use the
    `monkeypatch` fixture). It must never be called from inside the
    asyncio event loop (`asyncio.run()` inside a running loop raises
    `RuntimeError`) and must never target the development database.
    `make_firm` inserts and commits on its own session so rows are
    visible to every connection; test code must not reuse the fixture's
    session as the session under test.

**Exit criteria:** repository integration tests pass against PostgreSQL
using those fixtures and assert the schema contracts `alembic check`
cannot see: constraint names and CHECK expressions, FK
`confdeltype = 'r'` (RESTRICT), `firms.uuid` as a native `uuid` column
with no defaults, and no column server defaults other than the `id`
sequence defaults (`nextval`). `alembic check` must also report no
drift.

### Phase 5 --- Transactional use case

1.  Implement `BulkPaymentService`.
2.  Ensure it owns one transaction for the complete operation.
3.  Lock all participating firms before checking balances.
4.  Resolve all payees before changing any balance.
5.  Calculate gross payer debit and aggregated per-firm net balance
    deltas.
6.  Check the payer's locked balance against the gross total.
7.  Apply all balance deltas.
8.  Insert one payment row per input payment.
9.  Allow exceptions to escape the transaction context so it rolls back.
10. Return a result only after the transaction context exits
    successfully.

**Exit criteria:** success and insufficient-funds integration tests
pass; no partial state is possible on tested failure paths.

### Phase 6 --- HTTP API

1.  Add `POST /v1/firm-payments`.
2.  Call the application service.
3.  Map domain exceptions to documented HTTP responses.
4.  Return 201 only after commit.
5.  Ensure unexpected exceptions are logged safely and do not leak
    internals.

**Exit criteria:** API tests verify status codes and response payloads.

### Phase 7 --- Concurrency and rollback verification

1.  Add the concurrent `$700` and `$600` transfer test.
2.  Use separate sessions/connections for concurrent requests.
3.  Verify exactly one succeeds.
4.  Verify balances and payment rows after both requests finish.
5.  Add forced-failure rollback test.
6.  Run the tests repeatedly to detect flaky synchronization
    assumptions.

**Exit criteria:** concurrency and rollback tests pass against
PostgreSQL.

### Phase 8 --- Documentation and delivery

1.  Write README with architecture, assumptions, trade-offs, setup,
    migrations, run, and test commands.
2.  Include sample curl request and expected result. Document that
    challenge data is fixture-only, with the rationale, and include an
    optional one-off `psql` INSERT snippet for manual smoke testing that
    is explicitly not wired into runtime.
3.  Explain transaction ownership, row locking, deterministic lock
    order, and money representation.
4.  Document unimplemented production concerns, especially idempotency.
5.  Add a meaningful commit history with small logical commits.
6.  Run formatter, linter, and all tests.
7.  Confirm a fresh clone can be started and tested using README
    instructions.
8.  Report any known limitations honestly.

**Exit criteria:** repository is reproducible and ready for review.

------------------------------------------------------------------------

## 12. Suggested commit sequence

Use small commits that reflect completed work. Adapt names to the actual
repository state.

1.  `chore: bootstrap FastAPI project and tooling`
2.  `chore: add PostgreSQL development environment`
3.  `feat: add firm and payment persistence models`
4.  `feat: add initial Alembic database migration`
5.  `feat: validate bulk payment requests and money amounts`
6.  `feat: add firm locking and payment repositories`
7.  `feat: implement atomic bulk payment service`
8.  `feat: expose bulk payment API endpoint`
9.  `test: cover payment validation and business scenarios`
10. `test: verify concurrent payments and transaction rollback`
11. `docs: document architecture and local development`

Do not create empty commits or claim work that has not been implemented.

------------------------------------------------------------------------

## 13. Definition of done

The task is complete when all of the following are true:

-   [ ] The service starts from a clean clone using documented
    instructions.
-   [ ] PostgreSQL schema can be created through migrations.
-   [ ] Challenge firms are created exclusively by pytest fixtures in
    the integration test suite (no production/CLI seed script).
-   [ ] The sample request returns HTTP 201 when run against
    fixture-created challenge firms.
-   [ ] Sample final balances match the challenge exactly.
-   [ ] One payment row is stored per input payment.
-   [ ] Insufficient funds returns HTTP 422.
-   [ ] Insufficient funds leaves all balances and payment rows
    unchanged.
-   [ ] Invalid amounts and malformed requests are rejected.
-   [ ] Missing firms are handled consistently and documented.
-   [ ] Concurrent requests cannot overspend a payer's balance.
-   [ ] A failure during the transaction rolls back all changes.
-   [ ] Tests run against PostgreSQL and pass.
-   [ ] README explains architecture, assumptions, execution, and
    verification.
-   [ ] Commit history reflects the actual development process.
-   [ ] AI usage is disclosed and raw conversation logs are retained for
    submission, as requested by the challenge.

------------------------------------------------------------------------

## 14. Instructions to the AI coding agent

Treat this document and the original challenge PDF as the source of
truth.

Work incrementally: 1. Inspect before editing. 2. Implement one phase at
a time. 3. Run relevant tests after each phase. 4. Review the diff
before committing. 5. Do not silently change the API contract or
business rules. 6. If the challenge leaves a behavior unspecified, make
the smallest reasonable decision, record it in README, and add a test.
7. Do not add dependencies or infrastructure without a concrete
requirement. 8. Do not claim a test, migration, or command succeeded
unless you actually ran it and observed the result. 9. Preserve unedited
AI conversation logs required by the challenge. 10. At the end, provide
a concise report listing implemented phases, test commands and results,
commit IDs, and known limitations.

**Priority order:** transactional correctness first, then validation and
API behavior, then tests and reproducibility, then optional polish.
