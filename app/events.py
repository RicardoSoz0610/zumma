from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import company_transaction
from app.pagination import fetch_page
from app.schemas import EventListParams, parse_public_id
from app.tables import events


async def list_events(
    engine: AsyncEngine, company_id: UUID, params: EventListParams
) -> tuple[Sequence[Row], bool]:
    """Only results. `expense.processing` is history for our team."""
    types = [params.type] if params.type else ["expense.invoiced", "expense.failed"]
    after = parse_public_id("evt", params.starting_after or "")
    async with company_transaction(engine, company_id) as connection:
        return await fetch_page(
            connection, events, company_id, params, after, [events.c.type.in_(types)]
        )
