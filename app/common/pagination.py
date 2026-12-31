"""Lists go from newest to oldest. A page starts after the last item of the previous one.

An offset would repeat or skip items when new ones arrive between two pages.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Table, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.errors import ApiError
from app.common.schemas import ListParams


async def fetch_page(
    connection: AsyncConnection,
    table: Table,
    company_id: UUID,
    params: ListParams,
    after: UUID | None,
    filters: Sequence[ColumnElement[bool]],
) -> tuple[Sequence[Row], bool]:
    """Returns one page, and whether there are more items after it."""
    position = tuple_(table.c.created_at, table.c.id)  # `id` breaks ties of the same instant.
    query = (
        select(table)
        .where(table.c.company_id == company_id, *filters)
        .order_by(table.c.created_at.desc(), table.c.id.desc())
        .limit(params.limit + 1)
    )
    if params.created_gte:
        query = query.where(table.c.created_at >= params.created_gte)
    if params.created_lt:
        query = query.where(table.c.created_at < params.created_lt)
    if params.starting_after is not None:
        last = (
            await connection.execute(
                select(table.c.created_at, table.c.id).where(
                    table.c.company_id == company_id, table.c.id == after
                )
            )
        ).one_or_none()
        if last is None:
            message = "starting_after must be the id of the last item of the previous page."
            raise ApiError(400, "parameter_invalid", message, param="starting_after")
        query = query.where(position < tuple_(last.created_at, last.id))

    rows = (await connection.execute(query)).all()
    return rows[: params.limit], len(rows) > params.limit
