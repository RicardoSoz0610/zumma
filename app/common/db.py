from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.common.config import get_settings


def create_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=0,  # A hard cap, so all instances together stay under the database limit.
        pool_timeout=5,
        pool_pre_ping=True,
        hide_parameters=True,  # Errors never show merchants or amounts.
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=10000"},
    )


async def ping(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


@asynccontextmanager
async def company_transaction(
    engine: AsyncEngine, company_id: UUID
) -> AsyncIterator[AsyncConnection]:
    """A transaction where Row-Level Security only shows the rows of one company.

    The setting ends with the transaction, so a pooled connection never carries it further.
    """
    async with engine.begin() as connection:
        await connection.execute(
            text("SELECT set_config('app.company_id', :company_id, true)"),
            {"company_id": str(company_id)},
        )
        yield connection
