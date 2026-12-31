from collections.abc import Sequence
from uuid import UUID, uuid4

from sqlalchemy import Row, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import company_transaction
from app.common.errors import ApiError
from app.common.ids import parse_public_id
from app.common.pagination import fetch_page
from app.common.tables import expenses
from app.expenses.schemas import ExpenseCreate, ExpenseListParams

# What makes a repeated `external_id` the same expense. `metadata` is only a note of the client.
COMPARED = ("merchant", "amount", "currency", "date")


async def create_expense(
    engine: AsyncEngine, company_id: UUID, data: ExpenseCreate
) -> tuple[Row, bool]:
    """Returns the expense, and whether this call created it.

    The unique constraint decides. Checking first and inserting later has a race condition.
    """
    values = data.model_dump()
    async with company_transaction(engine, company_id) as connection:
        created = (
            await connection.execute(
                insert(expenses)
                .values(id=uuid4(), company_id=company_id, **values)
                .on_conflict_do_nothing(index_elements=["company_id", "external_id"])
                .returning(expenses)
            )
        ).one_or_none()
        if created:
            return created, True
        original = (
            await connection.execute(
                select(expenses).where(
                    expenses.c.company_id == company_id,
                    expenses.c.external_id == data.external_id,
                )
            )
        ).one()

    different = [name for name in COMPARED if original._mapping[name] != values[name]]
    if different:
        raise ApiError(
            409,
            "external_id_reused",
            f"You already sent this external_id with a different {', '.join(different)}.",
            param="external_id",
            type="idempotency_error",
        )
    return original, False


def expense_missing() -> ApiError:
    """The same answer for an expense of another company, so we don't reveal that it exists."""
    return ApiError(404, "resource_missing", "There is no expense with this id.")


async def get_expense(engine: AsyncEngine, company_id: UUID, public_id: str) -> Row:
    async with company_transaction(engine, company_id) as connection:
        expense = (
            await connection.execute(
                select(expenses).where(
                    expenses.c.company_id == company_id,
                    expenses.c.id == parse_public_id("exp", public_id),
                )
            )
        ).one_or_none()
    if expense is None:
        raise expense_missing()
    return expense


async def list_expenses(
    engine: AsyncEngine, company_id: UUID, params: ExpenseListParams
) -> tuple[Sequence[Row], bool]:
    filters = []
    if params.status is not None:
        filters.append(expenses.c.status == params.status)
    if params.external_id is not None:
        filters.append(expenses.c.external_id == params.external_id)
    after = parse_public_id("exp", params.starting_after or "")
    async with company_transaction(engine, company_id) as connection:
        return await fetch_page(connection, expenses, company_id, params, after, filters)
