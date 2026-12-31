# Expense Intake API

Companies send us their employees' expenses, and we tell them when each one is invoiced or fails.

- [DESIGN.md](DESIGN.md): the problem, the decisions and their trade-offs
- [API.md](API.md): the reference for clients

## Run it

You need:

- Docker with Compose 2.24 or newer, and Make. On Windows, use WSL 2.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), only for the tests. It installs the right Python by itself.

```bash
make up      # Starts everything
make demo    # Shows the whole flow, with a client that retries and goes down (about 1 minute)
```

The first command also creates `.env` from `.env.example`, which has values only for local use. If a port is already in use, change it in `.env`.

| Command | What it does |
|---|---|
| `make up`, `make down` | Start and stop. The data stays |
| `make clean` | Stop and delete the data |
| `make company NAME=Acme WEBHOOK_URL=https://...` | Create a client. It shows its API key once |
| `make invoice` | Play the part of the invoicing process on every waiting expense |
| `make test` | Run the tests against a real PostgreSQL (seconds) |
| `make e2e` | Test everything from zero, in its own containers, while we kill parts of it (about 80 seconds) |
| `make logs`, `make smoke`, `make lint` | Logs, quick check and style |

### Try it by hand

```bash
make up
make company NAME=Acme     # Copy the api_key

curl localhost:8000/v1/expenses \
  -H "Authorization: Bearer <api_key>" -H "Content-Type: application/json" \
  -d '{"external_id": "EXP-1", "merchant": "OXXO", "amount": 8900, "date": "2026-12-30"}'

make invoice               # The merchant "Unknown Store" fails. Any other is invoiced
curl localhost:8000/v1/expenses -H "Authorization: Bearer <api_key>"
curl localhost:8000/v1/events -H "Authorization: Bearer <api_key>"
```

### Try it with Postman

1. Run `make up` and `make company NAME=Acme`.
2. In Postman, import the two files of [`postman/`](postman).
3. Choose the environment **Zumma local** and paste `api_key` and `company_id`.
4. Send the requests in order, or run the whole collection. Each one checks its own answer.

### Addresses

| Address | Service |
|---|---|
| `localhost:8000` | `api`, the public one. Interactive docs in `/docs` |
| `localhost:8001` | `internal`, for the invoicing process |
| `localhost:5440` | PostgreSQL |
| `localhost:9000` | The client's fake server, only during `make demo` |

## Where things are

| Path | What it has |
|---|---|
| `app/api.py`, `app/internal.py`, `app/worker.py` | The three processes |
| `app/admin.py` | Create clients, and create or revoke keys |
| `app/expenses/` | Intake without duplicates, queries, and status changes saved with their event |
| `app/webhooks/` | Events, which webhook is due, and how it is signed and sent |
| `app/common/` | What both share: settings, database, API keys, errors and pagination |
| `migrations/` | Tables, permissions of each role and Row-Level Security |
| `local/` | The invoicing process, the client's server and the demo |
| `tests/`, `e2e/` | Tests of each part, and of the whole system |
| `postman/` | Collection and environment to try the API |

## Build order

Each part works on its own and has its own commit and tests:

1. **Base:** services, Docker Compose and health checks
2. **Schema:** tables, one role per process and Row-Level Security
3. **Intake:** API keys and `POST /v1/expenses` without duplicates
4. **Queries:** filters and pagination
5. **Statuses:** the internal endpoint, events and `GET /v1/events`
6. **Webhooks:** signature, retries and pause
7. **End to end:** everything from zero, with failures

Isolation and intake went first, because losing or mixing expenses is the only failure we cannot repair later.

## What is missing, and how I would continue

Everything the client needs works in local. Before production, in this order:

1. **Confirm with the client** that `external_id` is the same on every retry. It blocks the launch.
2. **CI:** `make lint`, `make test` and `make e2e` on every pull request, with GitHub Actions.
3. **Infrastructure with OpenTofu:** Cloud Run, Cloud SQL and Secret Manager. IAM protects `internal`; in local, only the port does.
4. **Metrics and alerts** from [DESIGN.md](DESIGN.md#monitoring). Today there are only logs.
5. **Load and restore tests** in staging. I measured parts in local, not the whole system under load.
6. **Rate limit per client.** API.md already describes the `429`, so clients are ready, but we don't send it yet.

Later, if needed: Cloud Tasks for more than one worker, redelivery on demand and rotation of the webhook secret without downtime.
