from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.db import company_transaction
from app.common.ids import parse_public_id
from app.common.pagination import fetch_page
from app.common.tables import events
from app.webhooks.schemas import EventListParams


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
