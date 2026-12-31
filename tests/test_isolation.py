"""No company can see another company's data, even if a query forgets to filter."""

from datetime import date
from uuid import UUID, uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.common import tables
from app.common.db import company_transaction
from app.common.tables import api_keys, companies, events, expenses
from tests.conftest import role_url


def expense(company_id: UUID, **changes) -> dict:
    values = {
        "id": uuid4(),
        "company_id": company_id,
        "external_id": "EXP-1",
        "merchant": "Office Depot",
        "amount": 124990,
        "currency": "mxn",
        "date": date(2026, 12, 30),
    }
    return values | changes


async def add_expense_with_event(owner: AsyncEngine, company_id: UUID) -> UUID:
    row = expense(company_id)
    async with owner.begin() as connection:
        await connection.execute(insert(expenses).values(row))
        await connection.execute(
            insert(events).values(
                id=uuid4(),
                company_id=company_id,
                expense_id=row["id"],
                type="expense.processing",
                delivery="none",
            )
        )
    return row["id"]


@pytest.fixture
async def acme_expense(owner, acme) -> UUID:
    return await add_expense_with_event(owner, acme)


@pytest.fixture
async def globex_expense(owner, globex) -> UUID:
    return await add_expense_with_event(owner, globex)


@pytest.mark.parametrize("role", ["app", "invoicing"])
@pytest.mark.parametrize("table", [expenses, events], ids=["expenses", "events"])
async def test_query_without_filter_sees_only_its_company(
    engines, role, table, acme, acme_expense, globex_expense
):
    async with company_transaction(engines[role], acme) as connection:
        found = (await connection.execute(select(table.c.company_id))).scalars().all()
    assert found == [acme]


@pytest.mark.parametrize("role", ["app", "invoicing"])
@pytest.mark.parametrize("table", [expenses, events], ids=["expenses", "events"])
async def test_no_company_set_sees_nothing(engines, role, table, acme_expense):
    async with engines[role].connect() as connection:
        assert (await connection.execute(select(table))).all() == []


async def test_company_does_not_stay_in_a_pooled_connection(owner, acme, acme_expense):
    engine = create_async_engine(role_url("app"), pool_size=1, max_overflow=0)
    backend = text("SELECT pg_backend_pid()")
    async with company_transaction(engine, acme) as connection:
        first = await connection.scalar(backend)
        assert len((await connection.execute(select(expenses))).all()) == 1
    async with engine.connect() as connection:
        assert await connection.scalar(backend) == first
        assert (await connection.execute(select(expenses))).all() == []
    await engine.dispose()


async def test_app_cannot_insert_for_another_company(app_role, acme, globex):
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with company_transaction(app_role, acme) as connection:
            await connection.execute(insert(expenses).values(expense(globex)))


async def test_invoicing_cannot_change_another_company(owner, invoicing_role, acme, globex_expense):
    async with company_transaction(invoicing_role, acme) as connection:
        result = await connection.execute(update(expenses).values(status="processing"))
        assert result.rowcount == 0
    async with owner.connect() as connection:
        assert await connection.scalar(select(expenses.c.status)) == "received"


async def test_delivery_reads_all_events_but_no_expenses(
    delivery_role, acme, globex, acme_expense, globex_expense
):
    async with delivery_role.connect() as connection:
        found = (await connection.execute(select(events.c.company_id))).scalars().all()
        assert set(found) == {acme, globex}
        with pytest.raises(ProgrammingError, match="permission denied"):
            await connection.execute(select(expenses.c.id))


@pytest.mark.parametrize(
    "role, statement",
    [
        ("app", select(api_keys.c.id)),
        ("app", select(companies.c.id)),
        ("app", update(expenses).values(status="processing")),
        ("app", update(events).values(attempts=1)),
        ("invoicing", update(expenses).values(amount=1)),
        ("invoicing", select(companies.c.id)),
        ("delivery", update(events).values(type="expense.failed")),
        ("delivery", select(api_keys.c.id)),
        ("delivery", text("SELECT company_for_api_key('x')")),
    ],
)
async def test_roles_cannot_do_more_than_their_job(engines, role, statement):
    async with engines[role].connect() as connection:
        with pytest.raises(ProgrammingError, match="permission denied"):
            await connection.execute(statement)


async def test_roles_do_not_skip_policies(owner):
    query = text("""
        SELECT rolname FROM pg_roles
        WHERE rolname IN ('app', 'invoicing', 'delivery')
          AND NOT rolsuper AND NOT rolbypassrls
          AND NOT EXISTS (SELECT FROM pg_class WHERE relowner = pg_roles.oid)
    """)
    async with owner.connect() as connection:
        found = (await connection.execute(query)).scalars().all()
    assert set(found) == {"app", "invoicing", "delivery"}


async def test_app_finds_a_company_only_with_an_active_key(owner, app_role, acme):
    async with owner.begin() as connection:
        await connection.execute(
            insert(api_keys).values(id=uuid4(), company_id=acme, key_hash=b"active")
        )
        await connection.execute(
            insert(api_keys).values(
                id=uuid4(), company_id=acme, key_hash=b"revoked", revoked_at=text("now()")
            )
        )
    lookup = text("SELECT company_for_api_key(:hash)")
    async with app_role.connect() as connection:
        assert await connection.scalar(lookup, {"hash": b"active"}) == acme
        assert await connection.scalar(lookup, {"hash": b"revoked"}) is None
        assert await connection.scalar(lookup, {"hash": b"unknown"}) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"external_id": "EXP-1"},
        {"external_id": "EXP-2", "amount": 0},
        {"external_id": "EXP-2", "status": "lost"},
        {"external_id": "EXP-2", "status": "invoiced"},
        {"external_id": "EXP-2", "status": "failed", "failure_code": "x"},
    ],
    ids=["duplicate", "zero amount", "unknown status", "no invoice", "no failure message"],
)
async def test_database_rejects_invalid_expenses(owner, acme, acme_expense, changes):
    with pytest.raises(IntegrityError):
        async with owner.begin() as connection:
            await connection.execute(insert(expenses).values(expense(acme, **changes)))


async def test_two_companies_can_use_the_same_external_id(acme_expense, globex_expense):
    assert acme_expense != globex_expense


async def test_an_event_cannot_mix_companies(owner, acme, globex_expense):
    with pytest.raises(IntegrityError):
        async with owner.begin() as connection:
            await connection.execute(
                insert(events).values(
                    id=uuid4(),
                    company_id=acme,
                    expense_id=globex_expense,
                    type="expense.failed",
                    delivery="none",
                )
            )


async def test_code_and_migrations_describe_the_same_tables(owner):
    def differences(connection):
        return compare_metadata(MigrationContext.configure(connection), tables.metadata)

    async with owner.connect() as connection:
        assert await connection.run_sync(differences) == []
