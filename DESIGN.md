# Expense Intake API

**Author:** Ricardo Solís · **Status:** For review · **Date:** 2026-12-31

## Summary

Companies send us employee expenses from their own systems. We get the invoice for each one and tell them the result.

I propose a small FastAPI service on Cloud Run, with PostgreSQL as the only source of truth. It makes three promises:

1. **An expense we accepted is never lost or duplicated**, even if the client sends it many times.
2. **The client always finds out the result**, even if their server is down for hours.
3. **No company can see another company's data**, even if we ship a bug in a query.

The load is small, so the hard part is correctness, not scale. The design has few pieces on purpose: a small team must ship it in 4 weeks and then operate it.

## Scope

**In:** receive expenses, query them and their status, notify when an expense is invoiced or fails.

**Out:** getting the invoice (a separate process does this and changes the status), a UI, a test mode with simulated results (clients integrate against staging), and downloading the invoice files. An invoiced expense returns an `invoice_id`, and the XML and PDF download is the next step after launch.

## Assumptions

| # | Assumption | If it is wrong |
|---|---|---|
| 1 | The client's system has a unique, stable ID for each expense and sends the same ID when it retries. | We cannot tell a retry from a second, identical purchase. We would need to agree on another key before launch. |
| 2 | We plan for up to **50 clients** of 100,000 expenses per month this year. | See [Scale](#scale) for what changes first. |
| 3 | The client can receive HTTPS requests. | They use the `GET` endpoints until they can. |
| 4 | The invoicing process changes the status through our internal endpoint, not directly in the database, and it knows the company of each expense. | We would write the event with a database trigger. |

## Architecture

```mermaid
flowchart LR
  C[Client system] -->|API key| API[api<br/>Cloud Run, public]
  API --> DB[(PostgreSQL<br/>Cloud SQL)]
  INV[Invoicing process] -->|IAM| INT[internal<br/>Cloud Run, private]
  INT --> DB
  DB -->|due events| WK[worker<br/>Cloud Run, always on]
  WK -->|signed webhook| W[Client webhook]
```

One repository and one Docker image, deployed as three processes. `api` receives and reads expenses. `internal` changes statuses. `worker` sends webhooks. They are separate so that slow webhooks never take capacity from intake, and so that `internal` is never public.

**Stack:** FastAPI, Pydantic, SQLAlchemy, Alembic, PostgreSQL, Docker, OpenTofu, GitHub Actions, Grafana and Cloud Monitoring.

**Locally:** Docker Compose runs PostgreSQL and the same three processes, so what we test is what we deploy.

## API

The full client reference is in [API.md](API.md). It follows Stripe's conventions, because integrators already know them: prefixed IDs, one error format, cursor pagination and signed webhooks.

| Endpoint | Purpose |
|---|---|
| `POST /v1/expenses` | Send one expense |
| `GET /v1/expenses/{id}` | Read one expense |
| `GET /v1/expenses?status=&external_id=&starting_after=` | List expenses, newest first |
| `GET /v1/events?type=&created[gte]=` | List results, to catch up after a long outage |

```json
POST /v1/expenses
{
  "external_id": "EXP-8841",
  "merchant": "Office Depot",
  "amount": 124990,
  "currency": "mxn",
  "date": "2026-12-30"
}
```

| Response | Meaning | What the client does |
|---|---|---|
| `201` | Saved | Nothing |
| `200` | Already had it, same data. Returns the original | Nothing |
| `409` | Same `external_id`, different data | Fix it. We never overwrite silently |
| `400` | Invalid field. The response names it | Fix it |
| `429`, `5xx` or timeout | Not confirmed | Send it again. It is always safe |

Amounts are integers in cents, from the API to the database. There are no floats anywhere. We answer `201` only after the database commits.

Within `/v1` we only add optional fields. Anything that could break an integration goes to `/v2`.

We differ from Stripe in two places:

- **No `Idempotency-Key` header.** `external_id` does that job better here. The client's system may retry days later or after a restart, and a random key would be lost by then.
- **No version per date.** With a few clients, `/v1` and additive changes are enough. We can add a version header when the first breaking change arrives.

### Status

```
received → processing → invoiced
                      ↘ failed
```

`invoiced` and `failed` are both final, so each expense has exactly one result and one notification. Temporary problems, such as a merchant's site being down, stay in `processing` while the invoicing process retries.

A `failed` expense includes an error code and a message the client can act on. To correct it, the client sends a new expense with a new `external_id`. This is safe because we never process the failed one again, so the same purchase cannot be invoiced twice by our retries.

### Internal: change a status

The invoicing process calls this endpoint on the private `internal` service:

```json
POST /internal/v1/expenses/{id}/status
{ "company_id": "0b9f...", "status": "invoiced", "invoice_id": "inv_..." }
```

A `failed` status carries `failure_code` and `failure_message` instead of `invoice_id`.

| Case | Response |
|---|---|
| Valid change: `received → processing`, `processing → invoiced` or `failed` | `200`. Status and event saved |
| Same status and same data again | `200`. Nothing changes, no second event |
| Any other change, such as `invoiced → failed` | `409`. Nothing changes |
| The expense does not belong to `company_id` | `404` |

So the invoicing process can also retry safely.

## Data model

| Table | Purpose | Key detail |
|---|---|---|
| `companies` | Clients, their webhook URL and signing secret | The secret is encrypted. Also stores if their webhooks are paused |
| `api_keys` | Access | Stores only the hash. Two active keys allow rotation |
| `expenses` | Expenses and current status | `UNIQUE (company_id, external_id)` |
| `events` | One row per status change | Audit history **and** the list of pending webhooks. `UNIQUE (expense_id, type)`. `processing` is history only and is never sent |

`company_id` is in every client table and comes first in the main expense indexes.

## Key decisions

### 1. The database removes duplicates

```sql
INSERT INTO expenses (...) VALUES (...)
ON CONFLICT (company_id, external_id) DO NOTHING
RETURNING id;
```

If no row comes back, the expense already exists. We read it, compare the data and answer `200` or `409`. Two identical requests at the same moment still create one row. "Check first, then insert" has a race condition, so we don't do it.

We do **not** compare merchant, amount and date to find duplicates. Two equal coffees on the same day are two valid expenses.

`external_id` should be the expense's ID in the client's system. A ticket number alone is not enough, because two merchants can print the same one. If it is all the client has, they send merchant and ticket number together, for example `OXXO-004512`.

### 2. Status and event are saved in one transaction

```sql
UPDATE expenses SET status = :new, ...
WHERE id = :id AND status = :expected
RETURNING id;
```

`:expected` is the only status that can come before the new one. If two calls arrive together, only one updates the row. The other finds the new status and gets `200` or `409`, as in the table above.

If we saved the status and then crashed before sending the webhook, the client would never know. So the status change and its `events` row are committed together (transactional outbox). The worker looks for due events every second.

The `events` table is the queue. There is no second system to keep in sync with it.

### 3. Webhooks expect the client to fail

```json
{
  "id": "evt_7c9e6679742540de944be07fc1f90ae7",
  "object": "event",
  "type": "expense.invoiced",
  "created": "2026-12-31T18:20:00Z",
  "related_object": {
    "id": "exp_3f2b8c1e5d4a4e6f9b7a2c1d0e8f6a5b",
    "type": "expense",
    "url": "/v1/expenses/exp_3f2b8c1e5d4a4e6f9b7a2c1d0e8f6a5b"
  }
}
```

- **Success** is any `2xx` within 5 seconds.
- **Retries** wait 1 min, 5 min, 30 min, 2 h, 6 h, 12 h, 24 h and 24 h: almost 3 days. After the last retry, or 3 days in total, we mark the event `exhausted` and alert our team. The client catches up with `GET /v1/events`.
- **Isolation:** the worker sends at most 10 webhooks at the same time per client. One slow client cannot delay the others.
- **Pause:** after 10 failures in a row we pause that client. While paused, we send one event per minute as a probe, and the rest wait without using their retries. The first `2xx` ends the pause, and everything that was waiting for a retry becomes due at once. Without this, one round of 50,000 events against a dead server takes 7 hours of timeouts (10 at a time, 5 seconds each). With the server back at 200 ms per webhook, we measured 44 per second in local: the same events take about 20 minutes.
- **No open transaction** while we wait for the client's server.

For each client with free slots, the worker claims due events by moving their next attempt one minute forward:

```sql
UPDATE events
SET attempts = attempts + 1, next_attempt_at = now() + interval '1 minute'
WHERE id IN (
  SELECT id FROM events
  WHERE company_id = :company_id AND delivery = 'pending'
    AND next_attempt_at <= now() AND expires_at > now()
  ORDER BY next_attempt_at
  LIMIT :free_slots
  FOR UPDATE SKIP LOCKED
)
RETURNING id, attempts;
```

After the response, it marks the event as delivered or sets the real time of the next retry. If it crashes in between, the event becomes due again after a minute without any cleanup.

We run **one** async worker. At ~43/s and 200 ms per webhook it has about 9 requests open, and it can count the slots of each client in memory. During a deploy two workers can overlap for a moment. `SKIP LOCKED` stops them from claiming the same event, and only the limit of 10 can be exceeded briefly.

**Trade-off:** delivery is *at least once* and order is not guaranteed. Clients ignore repeated event `id`s and use `GET` for the current status.

### 4. Two independent locks between companies

First, the company always comes from the API key, never from the request. Second, PostgreSQL Row-Level Security filters every query on `expenses` and `events`:

```sql
CREATE POLICY tenant ON expenses TO app, invoicing
USING (company_id = NULLIF(current_setting('app.company_id', true), '')::uuid);
```

The company is set per transaction, so a pooled connection cannot carry it to the next request. With no company set, queries return zero rows.

Each job has its own database role with only what it needs. None of them owns the tables, because owners skip these policies by default:

| Role | Used by | Can do | Company filter |
|---|---|---|---|
| `app` | `api` | Read and insert expenses. Read events | Yes, from the API key |
| `invoicing` | Status endpoint | Read expenses and update their status. Read and insert events | Yes, from `company_id` in the request |
| `delivery` | Webhook sender | Read events and update their delivery. Read webhook URLs and encrypted secrets, and update pauses. **No access to expenses** | No, it works for all companies |

- **Finding the company from an API key** happens before we know the company, so a policy cannot protect it. `app` has no access to `api_keys` or `companies`. It can only call one database function that receives a key's hash and returns its company ID, or nothing.
- **The status endpoint** sets the company the same way as `api`. If the invoicing process sends the wrong company, the expense is not found and nothing changes.

Asking for another company's expense returns `404`, so we don't reveal that it exists.

## Security

- **API keys:** 256 random bits, shown once, stored as a hash, revoked immediately.
- **Webhooks we send:** signed with HMAC-SHA256 over timestamp and body. They carry only our own IDs and the event type, no fiscal data. `external_id` is not included, because it can contain a merchant and ticket number.
- **Webhook signing secrets:** we need the original value to sign, so a hash is not enough. They are encrypted in `companies`, and the encryption key lives in Secret Manager. A new client needs no deploy.
- **Our own secrets:** the encryption key and database passwords live in Secret Manager, and Cloud Run passes them as environment variables. In local they come from a `.env` file that is not in git, so the code is the same.
- **Webhook URLs:** the client chooses them, so they could point to our own network. We accept only HTTPS, block private IPs, and don't follow redirects. We connect to the same IP we checked, so the name cannot change to a private one in between. Only IPv4 for now. A setting that is off by default allows the local test receiver.
- **Logs:** our own IDs only. No `external_id`, merchants, amounts or keys. Cloud Run's automatic request logs include the full URL, and `external_id` can be a filter there, so we exclude them for `api` and write our own.
- **Infrastructure:** private IP for Cloud SQL, encrypted connections, Secret Manager, one service account per service with minimum permissions.

**Remaining risk:** a stolen API key exposes that one company until we revoke it. IP allowlists reduce this, and we can offer them per client.

## When things fail

| Failure | Result |
|---|---|
| Client loses connection after sending | It retries and gets `200` with the original |
| Client's server is down | We pause and probe every minute for up to 3 days. After that, they catch up with `GET /v1/events` |
| The invoicing process repeats a call | `200`, and no second event |
| We crash after changing a status | The event is already saved. The worker picks it up |
| We crash while sending a webhook | It is sent again. The client may see it twice |
| The worker is down | Events wait in PostgreSQL. Cloud Run restarts it. Notifications are late, not lost |
| PostgreSQL is down | We answer `503` and accept nothing. The client retries. Point-in-time recovery is on |
| The invoicing process stops | Expenses stay in `processing`. We alert on their age |

## Scale

Peak assumes half of the month arrives in two 8-hour days.

| Clients | Expenses per month | Peak |
|---|---|---|
| 1 | 100,000 | ~1/s |
| 20 | 2,000,000 | ~17/s |
| 50 | 5,000,000 | ~43/s |

One PostgreSQL instance handles this. The first limit is database connections: 10 `api` instances, 5 `internal` instances and 1 `worker` with 5 connections each use at most 80, so we cap all three. A new client is configuration, not code: a script creates the company, key and secret.

We add these only when a metric asks for them:

| Signal | Change |
|---|---|
| One client's traffic affects others | Rate limit per client in Redis |
| Connections above 70% of the limit | Larger instance, then connection pooling |
| Reads slow down intake | Read replica |
| Queries or maintenance on `events` get slow | Partition by month |
| One worker cannot keep up: events of clients that are not paused go out late | Move delivery to Cloud Tasks and Scheduler |

**Moving to Cloud Tasks and Scheduler** changes only who starts a delivery. Each client gets a queue, which enforces its limit of 10 across many instances. We create a task after each commit, and Scheduler looks for events without one every minute. The `events` table, the claim, the retries and the client's contract stay the same.

## Later, if clients ask for it

- **Redeliver one webhook on demand** (`POST /v1/expenses/{id}/redeliver`). `GET /v1/events` already lets clients recover every result.
- **Webhook secret rotation without downtime**, signing with the old and new secret for 24 hours. The signature header already allows several `v1` values, so it breaks nobody. Until then, a leaked secret is replaced at once, and webhooks rejected during the change are retried.

## Monitoring

| Target | Alert |
|---|---|
| 99.9% of `POST` requests succeed, p95 under 300 ms | Error rate or latency over target |
| 99% of webhooks have a first attempt within 1 minute, without counting paused clients | Oldest pending event of a client that is not paused is over 5 minutes late |
| No expense gets stuck | An expense is in `processing` for over 24 hours |
| No client is silently disconnected | A client is paused for over 30 minutes, or has any `exhausted` event |

## Alternatives considered

| Option | Why not |
|---|---|
| Cloud Tasks and Scheduler from day one | Limits each client across many instances, but adds a queue per client, a second path to recover lost tasks, and code that runs differently in local. One worker is enough for this load. It is our next step, see [Scale](#scale) |
| Pub/Sub for webhooks | Already in our stack, but its retry delay stops at 10 minutes and we need hours |
| Client polls for changes | It is what they asked us to avoid. `GET` stays as a backup |
| Queue in front of the database | At ~43/s PostgreSQL can write directly, and the client gets validation errors and `409` immediately |
| One database per client | Strongest isolation, but migrations and cost grow with each client. We can still do it for one client that requires it |
| Cloud Run functions for the API | Same platform underneath, but authentication and connection pools would be repeated per function |

## Launch plan

Four weeks from today is January 28, right before the month-end peak. So the client must be live with all its traffic **before** that week.

| Week | Result |
|---|---|
| 1 (Jan 4) | Intake, queries and company isolation in staging |
| 2 (Jan 11) | Webhooks. The client integrates against staging. Load test at 10 times the first client's peak, restore test, alerts |
| 3 (Jan 18) | Monday: pilot in production with a small share of expenses. Thursday, Jan 21: all traffic, if the pilot had no lost, duplicated or stuck expenses |
| 4 (Jan 25) | No releases. We watch the first month-end peak |

If the pilot fails, we keep it small through month end and open fully in February. A late launch is better than wrong fiscal data.

## Tests that matter

1. 20 identical requests at the same time create one expense.
2. A query **without** a company filter returns nothing from another company.
3. A client that is down, then recovers, receives its event.
4. A crash right after a status change does not lose the event.
5. The same status change sent twice at the same time creates one event.
6. A client that is down gets paused, and the others still receive their webhooks on time.

## Build order

Each part works on its own and has at least one commit:

1. Intake with API keys, duplicates and company isolation
2. Queries with filters and pagination
3. Status changes and events, with `GET /v1/events`
4. Webhook delivery with retries, pause and signature

Intake goes first because losing or mixing expenses is the only failure we cannot repair later.

## Open questions

1. Confirm with the first client that assumption 1 is true: one ID per expense, the same on every retry. **This one blocks the launch.**
2. How long must we keep this fiscal data? To confirm with legal.
