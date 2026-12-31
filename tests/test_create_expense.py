"""An expense we accepted is never lost or duplicated."""

import asyncio
import logging
import re
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.admin import create_company, create_key, revoke_key
from app.api import app as api
from app.common.config import get_settings
from app.common.credentials import decrypt
from app.common.tables import api_keys, companies, expenses
from app.expenses.schemas import EARLIEST_MEXICO

EXPENSE = {
    "external_id": "EXP-8841",
    "merchant": "Office Depot",
    "amount": 124990,
    "currency": "mxn",
    "date": "2026-12-30",
}


async def count_expenses(owner) -> int:
    async with owner.connect() as connection:
        return await connection.scalar(select(func.count()).select_from(expenses))


async def test_creates_an_expense(acme_api):
    response = await acme_api.post("/v1/expenses", json=EXPENSE)

    assert response.status_code == 201
    body = response.json()
    assert re.fullmatch(r"exp_[0-9a-f]{32}", body.pop("id"))
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body.pop("created"))
    assert body == EXPENSE | {
        "object": "expense",
        "status": "received",
        "failure_code": None,
        "failure_message": None,
        "invoice_id": None,
        "metadata": {},
    }


async def test_20_identical_requests_at_once_create_one_expense(owner, acme_api):
    responses = await asyncio.gather(
        *(acme_api.post("/v1/expenses", json=EXPENSE) for _ in range(20))
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 200: 19}
    assert len({r.json()["id"] for r in responses}) == 1
    assert await count_expenses(owner) == 1


async def test_a_retry_returns_the_original(acme_api):
    first = await acme_api.post("/v1/expenses", json=EXPENSE | {"metadata": {"area": "sales"}})
    retry = await acme_api.post("/v1/expenses", json=EXPENSE | {"metadata": {"area": "other"}})

    assert retry.status_code == 200
    assert retry.json() == first.json()


@pytest.mark.parametrize(
    "change", [{"merchant": "OXXO"}, {"amount": 1}, {"date": "2026-12-29"}], ids=lambda c: [*c][0]
)
async def test_same_external_id_with_other_data_changes_nothing(owner, acme_api, change):
    first = await acme_api.post("/v1/expenses", json=EXPENSE)
    conflict = await acme_api.post("/v1/expenses", json=EXPENSE | change)
    again = await acme_api.post("/v1/expenses", json=EXPENSE)

    assert conflict.status_code == 409
    assert conflict.json()["error"]["type"] == "idempotency_error"
    assert conflict.json()["error"]["param"] == "external_id"
    assert again.json() == first.json()


async def test_equal_purchases_with_different_ids_are_two_expenses(owner, acme_api):
    for external_id in ("COFFEE-1", "COFFEE-2"):
        response = await acme_api.post("/v1/expenses", json=EXPENSE | {"external_id": external_id})
        assert response.status_code == 201
    assert await count_expenses(owner) == 2


async def test_two_companies_never_share_an_expense(client, acme_key, globex_key):
    ids = set()
    for key in (acme_key, globex_key):
        response = await client.post(
            "/v1/expenses", json=EXPENSE, headers={"Authorization": f"Bearer {key}"}
        )
        assert response.status_code == 201
        ids.add(response.json()["id"])
    assert len(ids) == 2


def tomorrow() -> str:
    return (datetime.now(EARLIEST_MEXICO) + timedelta(days=1)).date().isoformat()


@pytest.mark.parametrize(
    "change, code",
    [
        ({"amount": 1249.90}, "parameter_invalid_integer"),
        ({"amount": 1249.0}, "parameter_invalid_integer"),
        ({"amount": "124990"}, "parameter_invalid_integer"),
        ({"amount": True}, "parameter_invalid_integer"),
        ({"amount": 0}, "parameter_invalid"),
        ({"amount": 10**30}, "parameter_invalid"),
        ({"date": tomorrow()}, "parameter_invalid"),
        ({"date": "2026-02-30"}, "parameter_invalid"),
        ({"date": "30/12/2026"}, "parameter_invalid"),
        ({"date": 1798588800}, "parameter_invalid"),
        ({"currency": "usd"}, "parameter_invalid"),
        ({"merchant": ""}, "parameter_invalid"),
        ({"merchant": "   "}, "parameter_invalid"),
        ({"merchant": "a\x00b"}, "parameter_invalid"),
        ({"external_id": "x" * 256}, "parameter_invalid"),
        ({"metadata": {"k": 1}}, "parameter_invalid"),
        ({"metadata": {str(n): "" for n in range(51)}}, "parameter_invalid"),
        ({"ammount": 1}, "parameter_unknown"),
    ],
    ids=lambda value: str(value)[:30].replace("\x00", "NUL"),
)
async def test_rejects_invalid_parameters(owner, acme_api, change, code):
    response = await acme_api.post("/v1/expenses", json=EXPENSE | change)

    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["code"], error["param"]) == (code, [*change][0])
    assert error["request_id"] == response.headers["Request-Id"]
    assert await count_expenses(owner) == 0


@pytest.mark.parametrize("name", ["external_id", "merchant", "amount", "date"])
async def test_names_the_missing_parameter(acme_api, name):
    body = {key: value for key, value in EXPENSE.items() if key != name}
    error = (await acme_api.post("/v1/expenses", json=body)).json()["error"]
    assert (error["code"], error["param"]) == ("parameter_missing", name)


@pytest.mark.parametrize("content", [b"{", b"[]", b"\xff", b""])
async def test_rejects_a_body_that_is_not_an_object(acme_api, content):
    response = await acme_api.post(
        "/v1/expenses", content=content, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


async def test_accepts_today(acme_api):
    today = datetime.now(EARLIEST_MEXICO).date().isoformat()
    assert (await acme_api.post("/v1/expenses", json=EXPENSE | {"date": today})).status_code == 201


@pytest.mark.parametrize("header", [None, "Bearer zk_wrong", "Basic abc", "Bearer "])
async def test_rejects_a_wrong_key(client, header):
    headers = {"Authorization": header} if header else {}
    response = await client.post("/v1/expenses", json=EXPENSE, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "api_key_invalid"


async def test_a_revoked_key_stops_at_once_and_the_new_one_works(owner, client):
    async with owner.begin() as connection:
        old = await connection.run_sync(create_company, "Acme", None)
        new = await connection.run_sync(create_key, old["company_id"])

    async def send(key: str) -> int:
        headers = {"Authorization": f"Bearer {key}"}
        return (await client.post("/v1/expenses", json=EXPENSE, headers=headers)).status_code

    assert [await send(old["api_key"]), await send(new["api_key"])] == [201, 200]
    async with owner.begin() as connection:
        await connection.run_sync(revoke_key, old["key_id"])
    assert [await send(old["api_key"]), await send(new["api_key"])] == [401, 200]


async def test_keys_and_secrets_are_not_stored_in_plain_text(owner):
    async with owner.begin() as connection:
        created = await connection.run_sync(create_company, "Acme", "https://acme.example/hooks")
        key_hash = await connection.scalar(select(api_keys.c.key_hash))
        encrypted = await connection.scalar(select(companies.c.webhook_secret_encrypted))
    assert created["api_key"].encode() not in key_hash
    assert created["webhook_secret"].encode() not in encrypted
    assert decrypt(encrypted) == created["webhook_secret"]


@pytest.mark.parametrize("url", ["http://acme.example", "ftp://acme.example", "https://", "x"])
async def test_production_accepts_only_https_webhooks(owner, monkeypatch, url):
    monkeypatch.setattr(get_settings(), "allow_local_webhooks", False)
    with pytest.raises(ValueError, match="HTTPS"):
        async with owner.begin() as connection:
            await connection.run_sync(create_company, "Acme", url)


async def test_answers_503_without_a_database(acme_api):
    working = api.state.engine
    api.state.engine = create_async_engine("postgresql+psycopg://x:x@127.0.0.1:1/x")
    try:
        response = await acme_api.post("/v1/expenses", json=EXPENSE)
    finally:
        api.state.engine = working
    assert response.status_code == 503
    assert response.json()["error"]["type"] == "api_error"
    assert response.headers["Request-Id"]


async def test_logs_have_no_fiscal_data(acme_api, acme_key, caplog):
    with caplog.at_level(logging.INFO, logger="app"):
        await acme_api.post("/v1/expenses", json=EXPENSE)
        await acme_api.post("/v1/expenses", json=EXPENSE | {"amount": 5})
        await acme_api.get("/v1/unknown?external_id=EXP-8841")
    assert "POST /v1/expenses 201" in caplog.text
    for private in ("EXP-8841", "Office Depot", "124990", acme_key):
        assert private not in caplog.text


async def test_unknown_routes_use_the_same_error_format(acme_api):
    response = await acme_api.get("/v1/unknown")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "resource_missing"
