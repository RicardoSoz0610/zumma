# Expense Intake API

Companies send us their employees' expenses, and we tell them when each one is invoiced or fails.

- [DESIGN.md](DESIGN.md): the problem, the decisions and their trade-offs
- [API.md](API.md): the reference for clients

**Contents:** [Quick start](#quick-start) · [Step by step](#step-by-step) · [Postman](#use-it-with-postman) · [Tests](#run-the-tests) · [Commands](#all-the-commands) · [Problems](#if-something-fails) · [Code](#where-things-are) · [Build order](#build-order) · [What is missing](#what-is-missing-and-how-i-would-continue)

## Quick start

With Docker running:

```bash
git clone https://github.com/RicardoSoz0610/zumma.git
cd zumma
make up      # Starts everything
make demo    # Shows the whole flow by itself, in about 1 minute
```

The demo creates a client, sends expenses (one repeated, one with a mistake), invoices them, turns off the client's server and shows that the webhook still arrives.

## Step by step

### 1. Install what you need

| Tool | For what | Check it |
|---|---|---|
| Docker, with Compose 2.24 or newer | Everything runs in containers | `docker compose version` |
| Make | Short commands | `make --version` |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | Only the tests. It installs the right Python by itself | `uv --version` |

On Windows, use WSL 2 and clone the repository inside it.

### 2. Start the system

```bash
make up
```

The first time takes longer, because it downloads and builds the image. This command:

1. Copies `.env.example` to `.env`, if you don't have one. The values are only for local use.
2. Starts PostgreSQL and creates the tables, roles and security policies.
3. Starts `api`, `internal` and `worker`, and waits until they are ready.

Check that all three answer:

```bash
make smoke
```

| Address | What it is |
|---|---|
| `http://localhost:8000` | `api`, the public service. Interactive docs in [`/docs`](http://localhost:8000/docs) |
| `http://localhost:8001` | `internal`, where the invoicing process reports results |
| `localhost:5440` | PostgreSQL |
| `http://localhost:9000` | The client's fake server. It only runs if you start it (step 7) |

### 3. Create a client

```bash
make company NAME=Acme WEBHOOK_URL=http://receiver:9000/webhooks
```

`receiver` is the client's fake server that comes with this repository. The answer has four values, and **the key and the secret are shown only once**:

```
company_id=...         Our ID for the company
webhook_secret=...     The client checks our webhooks with it
key_id=...             To revoke the key later
api_key=...            The client sends it in every request
```

Save the ones we use next, with your own values:

```bash
export API_KEY=zk_...
export WEBHOOK_SECRET=whsec_...
```

### 4. Send an expense

```bash
curl -i localhost:8000/v1/expenses \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"external_id": "EXP-1", "merchant": "Office Depot", "amount": 124990, "date": "2026-12-30"}'
```

The amount is in cents: `124990` is $1,249.90. The answer is `201`, with the status `received`.

Now try what happens in real life:

| Do this | Answer | Why |
|---|---|---|
| Send exactly the same again | `200`, same `id` | It is a retry. There is still one expense |
| Change `amount` to `999` | `409` | Same `external_id`, different data. We change nothing |
| Change `amount` to `1249.90` | `400` | It must be an integer in cents |
| Change one letter of the key | `401` | The key does not exist |

Send one more, which will fail in step 6. The simulator never finds this merchant:

```bash
curl localhost:8000/v1/expenses \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"external_id": "EXP-2", "merchant": "Unknown Store", "amount": 5000, "date": "2026-12-30"}'
```

### 5. Read your expenses

```bash
curl localhost:8000/v1/expenses -H "Authorization: Bearer $API_KEY"
curl "localhost:8000/v1/expenses?status=received&limit=1" -H "Authorization: Bearer $API_KEY"
curl "localhost:8000/v1/expenses?external_id=EXP-1" -H "Authorization: Bearer $API_KEY"
```

For the next page, add `starting_after=` with the last `id` you received. [API.md](API.md#list-expenses) has all the filters.

### 6. Invoice them

Getting the invoice is out of scope, so a script plays the part of that process:

```bash
make invoice
```

It takes every waiting expense to `processing` and then to a result: `Unknown Store` fails, and any other merchant is invoiced. Read the results:

```bash
curl localhost:8000/v1/expenses -H "Authorization: Bearer $API_KEY"
curl localhost:8000/v1/events -H "Authorization: Bearer $API_KEY"
```

### 7. Receive the webhooks

The worker is already trying to notify Acme, but its server is off. Start it, and give it the secret so that it can check our signature:

```bash
docker compose up --detach --wait receiver
curl localhost:9000/control -d "{\"secret\": \"$WEBHOOK_SECRET\"}"
```

The first retry comes 1 minute after the failure. Wait, and see what the client received:

```bash
curl localhost:9000/received
```

To see the worker's side, with each attempt and its result:

```bash
docker compose logs worker
```

You can turn the client's server off and on while you send and invoice more expenses:

```bash
curl localhost:9000/control -d '{"up": false}'
curl localhost:9000/control -d '{"up": true}'
```

### 8. Manage API keys

A client can have two active keys, to change them without downtime:

```bash
docker compose run --rm admin python -m app.admin create-key --company-id <company_id>
docker compose run --rm admin python -m app.admin revoke-key --key-id <key_id>
```

A revoked key stops working at once.

### 9. Stop

```bash
make down     # Stops everything and keeps the data
make clean    # Stops everything and deletes the data
```

## Use it with Postman

1. Run `make up` and `make company NAME=Postman`.
2. In Postman, choose **Import** and select the two files of [`postman/`](postman).
3. Choose the environment **Zumma local**, at the top right.
4. In that environment, paste `api_key` and `company_id` from step 1.
5. Send the requests in order, or run the whole collection. Each request checks its own answer.

Folder 4 of the collection plays the part of the invoicing process, so you don't need `make invoice`. If you changed the ports, change `api_url` and `internal_url` too.

## Run the tests

```bash
make test    # 165 tests against a real PostgreSQL, in seconds
make e2e     # The whole system from zero, in about 80 seconds
```

- **`make test`** uses its own database, `zumma_test`. It does not touch your data.
- **`make e2e`** starts a separate copy of the system on other ports. It sends 100 expenses 3 times each, and meanwhile it kills the API and the worker, restarts PostgreSQL and turns off the client's server. Then it checks that nothing was lost or duplicated, and deletes the copy.

## All the commands

`make` alone shows this list.

| Command | What it does |
|---|---|
| `make up` | Build and start everything |
| `make smoke` | Check that the services answer |
| `make demo` | Show the whole flow (about 1 minute) |
| `make company NAME=Acme WEBHOOK_URL=...` | Create a client. The URL is optional |
| `make invoice` | Invoice every waiting expense |
| `make logs` | Follow the logs |
| `make test`, `make e2e`, `make lint` | Tests and style |
| `make down`, `make clean` | Stop, and keep or delete the data |

## If something fails

| Problem | Solution |
|---|---|
| `Cannot connect to the Docker daemon` | Start Docker |
| `port is already allocated` or `address already in use` | Change that port in `.env` and run `make up` again |
| PostgreSQL does not start, with exit code 126 | Docker cannot see this folder. On a Mac, clone it inside your home folder, not in `/tmp` |
| `password authentication failed` | You changed a password in `.env` after creating the database. `make clean` deletes the data and starts again |
| `401` in every request | Check `echo $API_KEY`. If you ran `make clean`, create the client again |
| The webhook does not arrive | Retries wait 1, 5 and 30 minutes, and then hours. `docker compose logs worker` shows each attempt. `HTTP 401` means that the receiver has another secret |
| Anything else | `make logs`. Every answer of the API has a `Request-Id` header that you can find there |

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
