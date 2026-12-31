from uuid import UUID, uuid4

from sqlalchemy import Row, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import company_transaction
from app.errors import ApiError
from app.schemas import ExpenseCreate
from app.tables import expenses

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
