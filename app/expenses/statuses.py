"""The invoicing process reports a status here. The status and its event are saved together."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import Row, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import company_transaction
from app.common.errors import ApiError
from app.common.ids import parse_public_id
from app.common.tables import events, expenses
from app.expenses.schemas import StatusChange
from app.expenses.service import expense_missing

# Each status can only come after one other, so a status happens at most once per expense.
PREVIOUS = {"processing": "received", "invoiced": "processing", "failed": "processing"}

WEBHOOK_LIFETIME = timedelta(days=3)


async def change_status(engine: AsyncEngine, public_id: str, change: StatusChange) -> Row:
    expense_id = parse_public_id("exp", public_id)
    this_expense = (expenses.c.company_id == change.company_id, expenses.c.id == expense_id)
    result = change.model_dump(exclude={"company_id"})

    async with company_transaction(engine, change.company_id) as connection:
        changed = (
            await connection.execute(
                update(expenses)
                .where(*this_expense, expenses.c.status == PREVIOUS[change.status])
                .values(result)
                .returning(expenses)
            )
        ).one_or_none()
        if changed:
            await connection.execute(insert(events).values(new_event(changed)))
            return changed
        current = (await connection.execute(select(expenses).where(*this_expense))).one_or_none()

    if current is None:
        raise expense_missing()
    if all(current._mapping[name] == value for name, value in result.items()):
        return current  # The process repeated its call. There is nothing new to tell the client.
    raise ApiError(
        409,
        "status_conflict",
        f"The expense is {current.status}, so this change is not possible.",
        param="status",
    )


def new_event(expense: Row) -> dict:
    event = {
        "id": uuid4(),
        "company_id": expense.company_id,
        "expense_id": expense.id,
        "type": f"expense.{expense.status}",
        "delivery": "none",
    }
    if expense.status == "processing":  # History only. Clients asked for results.
        return event
    return event | {
        "delivery": "pending",
        "next_attempt_at": func.now(),
        "expires_at": func.now() + WEBHOOK_LIFETIME,
    }
