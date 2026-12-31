# Expenses API

Send us your employees' expenses. We get the invoice for each one and tell your system the result.

- **Base URL:** `http://localhost:8000` in local. We give you the staging and production URLs, each with its own keys.
- **Format:** JSON over HTTPS, UTF-8.
- **Dates and times:** `YYYY-MM-DD` for expense dates, ISO 8601 in UTC for everything else.

## Quickstart

**1. Send an expense**

```bash
curl "$BASE_URL/v1/expenses" \
  -H "Authorization: Bearer zk_..." \
  -H "Content-Type: application/json" \
  -d '{
    "external_id": "EXP-8841",
    "merchant": "Office Depot",
    "amount": 124990,
    "currency": "mxn",
    "date": "2026-12-30"
  }'
```

**2. Wait for our webhook.** We call your server when the expense is invoiced or fails.

**3. Read the final result**

```bash
curl "$BASE_URL/v1/expenses/exp_3f2b8c1e5d4a4e6f9b7a2c1d0e8f6a5b" \
  -H "Authorization: Bearer zk_..."
```

## Authentication

Send your secret key in every request: `Authorization: Bearer <key>`.

The key identifies your company, so you never send a company ID. Use keys only from your server. You can have two active keys at once, so you can change them without downtime. If a key leaks, tell us and we revoke it immediately.

## The expense object

```json
{
  "id": "exp_3f2b8c1e5d4a4e6f9b7a2c1d0e8f6a5b",
  "object": "expense",
  "external_id": "EXP-8841",
  "merchant": "Office Depot",
  "amount": 124990,
  "currency": "mxn",
  "date": "2026-12-30",
  "status": "received",
  "failure_code": null,
  "failure_message": null,
  "invoice_id": null,
  "metadata": {},
  "created": "2026-12-31T15:04:00Z"
}
```

| Field | Description |
|---|---|
| `id` | Our ID for the expense |
| `external_id` | Your ID for the expense. Unique in your company |
| `amount` | Integer **in cents**. `124990` is $1,249.90 |
| `currency` | Three-letter code in lowercase. Only `mxn` for now |
| `date` | Day of the purchase. It cannot be in the future |
| `status` | See [Status](#status) |
| `failure_code`, `failure_message` | Why it failed. `null` unless `status` is `failed` |
| `invoice_id` | ID of the invoice. `null` until `status` is `invoiced` |
| `metadata` | Your own key-value pairs, such as a cost center. We never use them |

Every field is always present. If it has no value, it is `null`.

### Status

| Status | Meaning | Final? |
|---|---|---|
| `received` | We saved it | No |
| `processing` | We are getting the invoice. If the merchant has a temporary problem, we keep trying | No |
| `invoiced` | The invoice is ready | Yes |
| `failed` | We could not get it. See `failure_code` | Yes |

| `failure_code` | What to do |
|---|---|
| `merchant_not_found` | Check the merchant's name and [send a correction](#correct-an-expense) |
| `purchase_not_found` | Check the amount and date with the ticket and [send a correction](#correct-an-expense) |
| `invoicing_period_closed` | The merchant no longer invoices this purchase |
| `merchant_unavailable` | We tried for a long time and the merchant did not answer. You can send it again later with a new `external_id` |

New codes can appear. Treat an unknown code as a general failure and show `failure_message`.

## Endpoints

### Create an expense

`POST /v1/expenses`

| Parameter | Required | Rules |
|---|---|---|
| `external_id` | Yes | 1 to 255 characters |
| `merchant` | Yes | 1 to 255 characters |
| `amount` | Yes | Integer in cents, from 1 to 99999999999. `1249.90` is rejected |
| `currency` | No | Default `mxn` |
| `date` | Yes | `YYYY-MM-DD`, not in the future |
| `metadata` | No | Up to 50 keys. Keys up to 40 characters, values up to 500. No personal or fiscal data |

Returns `201` with the expense, or `200` with the original if you already sent it. A different `metadata` does not count as different data, and the original keeps its own. Unknown parameters are rejected, so a typo never goes unnoticed.

### Correct an expense

Expenses cannot be edited. If one is `failed`, send it again with the correct data and a new `external_id`, for example `EXP-8841-2`. `failed` is final: we never process the first one again, so you don't get two invoices.

**Wait for `failed` before you send a correction.** If the first expense is still `received` or `processing`, it can still be invoiced.

### Retrieve an expense

`GET /v1/expenses/{id}`

### List expenses

`GET /v1/expenses`

| Parameter | Description |
|---|---|
| `status` | Only expenses in this status |
| `external_id` | Find an expense by your own ID |
| `created[gte]`, `created[lt]` | Only expenses received in this range. For example `created[gte]=2026-12-31T00:00:00Z` |
| `limit` | 1 to 100. Default 10 |
| `starting_after` | Last `id` of the previous page |

```json
{
  "object": "list",
  "url": "/v1/expenses",
  "has_more": true,
  "data": [{ "id": "exp_...", "object": "expense" }]
}
```

Newest first. An unknown parameter is rejected, so a typo never returns the wrong expenses. To get the next page, send the last `id` as `starting_after`. Stop when `has_more` is `false`.

### List events

`GET /v1/events`

Every result we have for you, newest first, even if the webhook never arrived. Use it to catch up after your server was down.

| Parameter | Description |
|---|---|
| `type` | `expense.invoiced` or `expense.failed` |
| `created[gte]`, `created[lt]` | Only events created in this range |
| `limit`, `starting_after` | Same as in [List expenses](#list-expenses) |

Returns a list of the same [event objects](#webhooks) we send to your server.

## Safe retries

If your connection fails, **send the same request again with the same `external_id`**. We never create a second expense, no matter how many times or how many days later.

| You send | We answer |
|---|---|
| New `external_id` | `201`. Expense created |
| Same `external_id`, same data | `200`. The original expense |
| Same `external_id`, different merchant, amount, currency or date | `409`. We change nothing |

Use your system's ID for the expense. A ticket number alone is not enough, because two merchants can print the same one. If it is all you have, add the merchant: `OXXO-004512`.

## Errors

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "parameter_invalid_integer",
    "message": "amount must be an integer in cents. For $1,249.90 send 124990.",
    "param": "amount",
    "request_id": "req_8c1e5d4a4e6f"
  }
}
```

Use `type` and `code` in your logic. `message` is for people and can change.

| HTTP | `type` | `code` | When | Retry? |
|---|---|---|---|---|
| `400` | `invalid_request_error` | `parameter_missing`, `parameter_unknown`, `parameter_invalid`, `parameter_invalid_integer`, `json_invalid`, `body_invalid` | A parameter is missing or wrong. See `param` | No. Fix it |
| `401` | `invalid_request_error` | `api_key_invalid` | The key is missing, wrong or revoked | No |
| `404` | `invalid_request_error` | `resource_missing` | It does not exist, or it is not yours | No |
| `409` | `idempotency_error` | `external_id_reused` | Same `external_id`, different data | No. Fix it |
| `429` | `invalid_request_error` | `rate_limited` | Too many requests | Yes, after `Retry-After` seconds |
| `5xx` | `api_error` | `internal_error`, `service_unavailable` | Our problem | Yes |

For `429`, `5xx` and timeouts, wait 1 s, 2 s, 4 s and so on, up to 1 minute, plus a small random time.

Every response has a `Request-Id` header. Save it: with it we can find your request.

## Webhooks

We send a `POST` to your URL when an expense reaches a result. You give us the URL when we create your account.

| Event | When |
|---|---|
| `expense.invoiced` | The invoice is ready |
| `expense.failed` | We could not get it |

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

The event has no fiscal data, not even your `external_id`. Read the expense with `related_object.id` to get the details.

### What your server must do

1. **Check the signature** before you trust the event.
2. **Answer `2xx` within 5 seconds.** Save the event first and process it later.
3. **Ignore repeated events.** The same `id` can arrive more than once.
4. **Don't depend on the order.** Read the expense to know its current status.
5. **Ignore event types you don't know.**

### Check the signature

Each request has this header:

```
Zumma-Signature: t=1798741200,v1=5257a869e7ec...
```

`v1` is the HMAC-SHA256 of `{t}.{raw body}` with your webhook secret (`whsec_...`). Use the raw body, before you parse the JSON.

```python
import hashlib, hmac, time

def is_valid(raw_body: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    timestamp = next((v for k, v in parts if k == "t"), "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > tolerance:
        return False
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return any(k == "v1" and hmac.compare_digest(v.encode(), expected.encode()) for k, v in parts)
```

The 5-minute limit stops someone from sending an old event again. The header can have more than one `v1`. Accept the event if any of them matches, as the example does.

### If your server is down

We try again after 1 min, 5 min, 30 min, 2 h, 6 h, 12 h, 24 h and 24 h: almost 3 days.

If many webhooks in a row fail, we pause and send only one per minute until your server answers `2xx`. Then we send everything that was waiting.

If you were down for longer, use [`GET /v1/events`](#list-events) with `created[gte]` set to when the problem started.

## Versions

These changes can happen in `/v1` at any time, so your code must accept them:

- New endpoints, optional parameters and response fields
- New event types and `failure_code` values
- Different length or format of our IDs. Store them as text, up to 255 characters

Anything else that could break your integration goes to a new version, and `/v1` keeps working while you move.

## Before you go live

- [ ] Every expense has its own `external_id`, and it is the same when you retry
- [ ] Amounts are in cents
- [ ] You retry `429`, `5xx` and timeouts, and never other `4xx`
- [ ] You check the webhook signature and ignore repeated events
- [ ] You received an `expense.invoiced` and an `expense.failed` in staging
- [ ] Your production key is in a secret manager, not in your code
