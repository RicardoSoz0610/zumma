"""Every result is saved with its event, exactly once."""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

import app.expenses.statuses
from app.common.tables import companies, events, expenses

INVOICED = {"status": "invoiced", "invoice_id": "inv_1"}
FAILED = {
    "status": "failed",
    "failure_code": "merchant_not_found",
    "failure_message": "Check the merchant's name.",
}
PROCESSING = {"status": "processing"}


class Invoicing:
    def __init__(self, http_client, company_id: UUID):
        self.http_client = http_client
        self.company_id = company_id

    async def report(self, expense_id: str, change: dict, company_id: UUID | None = None):
        return await self.http_client.post(
            f"/internal/v1/expenses/{expense_id}/status",
            json={"company_id": str(company_id or self.company_id)} | change,
        )


@pytest.fixture
async def invoicing(owner, internal_api, acme_key) -> Invoicing:
    async with owner.connect() as connection:
        company_id = await connection.scalar(
            select(companies.c.id).where(companies.c.name == "Acme")
        )
    return Invoicing(internal_api, company_id)


async def send(api, external_id: str = "EXP-1") -> str:
    body = {"external_id": external_id, "merchant": "OXXO", "amount": 100, "date": "2026-12-30"}
    return (await api.post("/v1/expenses", json=body)).json()["id"]


async def saved_events(owner) -> list:
    async with owner.connect() as connection:
        return (await connection.execute(select(events).order_by(events.c.created_at))).all()


@pytest.mark.parametrize("result", [INVOICED, FAILED], ids=["invoiced", "failed"])
async def test_an_expense_reaches_its_result(owner, acme_api, invoicing, result):
    expense_id = await send(acme_api)
    assert (await invoicing.report(expense_id, PROCESSING)).status_code == 200
    assert (await invoicing.report(expense_id, result)).status_code == 200

    expense = (await acme_api.get(f"/v1/expenses/{expense_id}")).json()
    empty = {"invoice_id": None, "failure_code": None, "failure_message": None}
    assert expense == expense | empty | result
    processing, final = await saved_events(owner)
    assert (processing.type, processing.delivery) == ("expense.processing", "none")
    assert (final.type, final.delivery) == (f"expense.{result['status']}", "pending")
    assert (final.expires_at - final.next_attempt_at).days == 3


@pytest.mark.parametrize("before, change", [([], PROCESSING), ([PROCESSING], INVOICED)])
async def test_the_same_change_20_times_at_once_creates_one_event(
    owner, acme_api, invoicing, before, change
):
    expense_id = await send(acme_api)
    for step in before:
        await invoicing.report(expense_id, step)
    responses = await asyncio.gather(*(invoicing.report(expense_id, change) for _ in range(20)))

    assert {r.status_code for r in responses} == {200}
    assert len(await saved_events(owner)) == len(before) + 1


async def test_two_different_results_at_once_save_only_one(owner, acme_api, invoicing):
    for n in range(10):
        expense_id = await send(acme_api, f"EXP-{n}")
        await invoicing.report(expense_id, PROCESSING)
        responses = await asyncio.gather(
            invoicing.report(expense_id, INVOICED), invoicing.report(expense_id, FAILED)
        )
        assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(await saved_events(owner)) == 20


@pytest.mark.parametrize(
    "before, change",
    [
        ([], INVOICED),
        ([], FAILED),
        ([PROCESSING, INVOICED], FAILED),
        ([PROCESSING, INVOICED], PROCESSING),
        ([PROCESSING, FAILED], PROCESSING),
        ([PROCESSING, FAILED], INVOICED),
        ([PROCESSING, INVOICED], INVOICED | {"invoice_id": "inv_2"}),
    ],
)
async def test_an_impossible_change_changes_nothing(owner, acme_api, invoicing, before, change):
    expense_id = await send(acme_api)
    for step in before:
        await invoicing.report(expense_id, step)
    expense = (await acme_api.get(f"/v1/expenses/{expense_id}")).json()

    response = await invoicing.report(expense_id, change)

    assert response.status_code == 409
    assert (await acme_api.get(f"/v1/expenses/{expense_id}")).json() == expense
    assert len(await saved_events(owner)) == len(before)


async def test_the_wrong_company_finds_nothing(owner, acme_api, invoicing, globex):
    expense_id = await send(acme_api)
    assert (await invoicing.report(expense_id, PROCESSING, globex)).status_code == 404
    assert (await invoicing.report(f"exp_{uuid4().hex}", PROCESSING)).status_code == 404
    assert (await invoicing.report("x", PROCESSING)).status_code == 404
    assert await saved_events(owner) == []


async def test_if_the_event_fails_the_status_does_not_change(
    owner, acme_api, invoicing, monkeypatch
):
    expense_id = await send(acme_api)
    monkeypatch.setattr(app.expenses.statuses, "new_event", lambda expense: {"id": text("1/0")})
    assert (await invoicing.report(expense_id, PROCESSING)).status_code == 500
    async with owner.connect() as connection:
        assert await connection.scalar(select(expenses.c.status)) == "received"


@pytest.mark.parametrize(
    "change",
    [
        {"status": "received"},
        {"status": "invoiced"},
        {"status": "processing", "invoice_id": "inv_1"},
        {"status": "failed", "failure_code": "x"},
        {"status": "failed", "failure_message": "x"},
        FAILED | {"failure_code": "Not A Code"},
        FAILED | {"invoice_id": "inv_1"},
    ],
)
async def test_rejects_incomplete_changes(owner, acme_api, invoicing, change):
    expense_id = await send(acme_api)
    assert (await invoicing.report(expense_id, change)).status_code == 400
    assert await saved_events(owner) == []


async def test_clients_list_their_results(client, acme_api, invoicing, globex_key):
    ids = [await send(acme_api, f"EXP-{n}") for n in range(3)]
    for expense_id, result in zip(ids, [INVOICED, FAILED, INVOICED], strict=True):
        await invoicing.report(expense_id, PROCESSING)
        await invoicing.report(expense_id, result)

    page = (await acme_api.get("/v1/events", params={"limit": 2})).json()
    assert (page["url"], page["has_more"]) == ("/v1/events", True)
    newest = page["data"][0]
    assert newest.pop("id").startswith("evt_")
    assert newest.pop("created")
    assert newest == {
        "object": "event",
        "type": "expense.invoiced",
        "related_object": {"id": ids[2], "type": "expense", "url": f"/v1/expenses/{ids[2]}"},
    }
    params = {"starting_after": page["data"][1]["id"]}
    rest = (await acme_api.get("/v1/events", params=params)).json()
    assert [event["related_object"]["id"] for event in rest["data"]] == [ids[0]]

    failed = (await acme_api.get("/v1/events", params={"type": "expense.failed"})).json()
    assert [event["related_object"]["id"] for event in failed["data"]] == [ids[1]]

    headers = {"Authorization": f"Bearer {globex_key}"}
    assert (await client.get("/v1/events", headers=headers)).json()["data"] == []


async def test_clients_cannot_ask_for_internal_events(acme_api):
    response = await acme_api.get("/v1/events", params={"type": "expense.processing"})
    assert response.status_code == 400


async def test_the_public_api_cannot_change_a_status(acme_api, invoicing):
    expense_id = await send(acme_api)
    body = {"company_id": str(invoicing.company_id)} | PROCESSING
    path = f"/internal/v1/expenses/{expense_id}/status"
    assert (await acme_api.post(path, json=body)).status_code == 404
