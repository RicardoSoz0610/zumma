"""Clients can read their expenses, all of them and only theirs."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select

from app.common.tables import companies, expenses

START = datetime(2026, 12, 1, tzinfo=UTC)


async def add_expenses(owner, company: str, count: int, **changes) -> list[str]:
    """One per minute, so the last one is the newest. Returns the IDs from newest to oldest."""
    async with owner.begin() as connection:
        company_id = await connection.scalar(
            select(companies.c.id).where(companies.c.name == company)
        )
        rows = [
            {
                "id": uuid4(),
                "company_id": company_id,
                "external_id": f"EXP-{uuid4()}",
                "merchant": "OXXO",
                "amount": 100,
                "currency": "mxn",
                "date": date(2026, 12, 1),
                "created_at": START + timedelta(minutes=n),
            }
            | changes
            for n in range(count)
        ]
        await connection.execute(insert(expenses), rows)
    return [f"exp_{row['id'].hex}" for row in reversed(rows)]


async def read_all(api, **params) -> list[str]:
    ids = []
    while True:
        page = (await api.get("/v1/expenses", params=params)).json()
        ids += [item["id"] for item in page["data"]]
        if not page["has_more"]:
            return ids
        params["starting_after"] = ids[-1]


async def test_reads_one_expense(acme_api):
    body = {"external_id": "EXP-1", "merchant": "OXXO", "amount": 1, "date": "2026-12-30"}
    created = (await acme_api.post("/v1/expenses", json=body)).json()
    response = await acme_api.get(f"/v1/expenses/{created['id']}")
    assert response.status_code == 200
    assert response.json() == created


async def test_an_expense_of_another_company_looks_like_it_does_not_exist(
    owner, acme_api, globex_key
):
    [theirs] = await add_expenses(owner, "Globex", 1)
    answers = [
        await acme_api.get(f"/v1/expenses/{public_id}") for public_id in (theirs, f"exp_{'0' * 32}")
    ]
    assert [answer.status_code for answer in answers] == [404, 404]
    errors = [answer.json()["error"] for answer in answers]
    assert errors[0] | {"request_id": ""} == errors[1] | {"request_id": ""}


@pytest.mark.parametrize("public_id", ["x", "exp_", "exp_xyz", "evt_" + "0" * 32, str(UUID(int=0))])
async def test_a_malformed_id_does_not_exist(acme_api, public_id):
    assert (await acme_api.get(f"/v1/expenses/{public_id}")).status_code == 404


@pytest.mark.parametrize("limit", [1, 7, 25, 100])
async def test_pages_neither_repeat_nor_skip(owner, acme_api, globex_key, limit):
    mine = await add_expenses(owner, "Acme", 25)
    await add_expenses(owner, "Globex", 5)
    assert await read_all(acme_api, limit=limit) == mine


async def test_pages_are_correct_when_expenses_share_the_same_instant(owner, acme_api):
    mine = await add_expenses(owner, "Acme", 25, created_at=START)
    found = await read_all(acme_api, limit=4)
    assert len(found) == 25
    assert set(found) == set(mine)


async def test_new_expenses_do_not_move_the_next_page(owner, acme_api):
    mine = await add_expenses(owner, "Acme", 6)
    first = (await acme_api.get("/v1/expenses", params={"limit": 3})).json()
    await add_expenses(owner, "Acme", 4, created_at=START + timedelta(days=1))
    second = (
        await acme_api.get("/v1/expenses", params={"limit": 3, "starting_after": mine[2]})
    ).json()
    assert [item["id"] for item in first["data"] + second["data"]] == mine


async def test_an_empty_list(acme_api):
    response = await acme_api.get("/v1/expenses")
    assert response.json() == {
        "object": "list",
        "url": "/v1/expenses",
        "has_more": False,
        "data": [],
    }


async def test_returns_10_by_default(owner, acme_api):
    await add_expenses(owner, "Acme", 11)
    page = (await acme_api.get("/v1/expenses")).json()
    assert (len(page["data"]), page["has_more"]) == (10, True)


async def test_filters(owner, acme_api, globex_key):
    received = await add_expenses(owner, "Acme", 3)
    processing = await add_expenses(owner, "Acme", 2, status="processing")
    [special] = await add_expenses(owner, "Acme", 1, external_id="A&B 1")
    await add_expenses(owner, "Globex", 1, external_id="A&B 1")

    assert await read_all(acme_api, status="processing", limit=1) == processing
    assert set(await read_all(acme_api, status="received")) == {*received, special}
    assert await read_all(acme_api, external_id="A&B 1") == [special]
    assert await read_all(acme_api, external_id="A&B 1", status="failed") == []


async def test_filters_by_date_include_the_start_and_exclude_the_end(owner, acme_api):
    mine = await add_expenses(owner, "Acme", 5)
    params = {"created[gte]": "2026-12-01T00:01:00Z", "created[lt]": "2026-12-01T00:03:00Z"}
    assert await read_all(acme_api, **params, limit=1) == mine[2:4]


@pytest.mark.parametrize(
    "param, value",
    [
        ("limit", "0"),
        ("limit", "101"),
        ("limit", "x"),
        ("status", "paid"),
        ("starting_after", "x"),
        ("starting_after", ""),
        ("starting_after", "exp_" + "0" * 32),
        ("created[gte]", "yesterday"),
        ("created[lt]", "2026-12-01T00:00:00"),
        ("external_id", "a\x00"),
        ("statsu", "failed"),
    ],
)
async def test_rejects_invalid_filters(acme_api, param, value):
    response = await acme_api.get("/v1/expenses", params={param: value})
    assert response.status_code == 400
    assert response.json()["error"]["param"] == param


async def test_the_cursor_cannot_be_an_expense_of_another_company(owner, acme_api, globex_key):
    [theirs] = await add_expenses(owner, "Globex", 1)
    response = await acme_api.get("/v1/expenses", params={"starting_after": theirs})
    assert response.status_code == 400


@pytest.mark.parametrize("path", ["/v1/expenses", "/v1/expenses/exp_" + "0" * 32])
async def test_reading_needs_a_key(client, path):
    assert (await client.get(path)).status_code == 401
