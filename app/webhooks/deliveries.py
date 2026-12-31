"""Which webhooks are due, and what happens after each attempt. PostgreSQL is the queue.

Every transaction locks the company before its events, so two of them never block each other.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Row, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.common.tables import companies, events

logger = logging.getLogger(__name__)

RETRY_DELAYS = [
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=12),
    timedelta(hours=24),
    timedelta(hours=24),
]
CLAIM = timedelta(minutes=1)  # Far longer than an attempt. After it, a crash is assumed.
FAILURES_BEFORE_PAUSE = 10
PAUSE = timedelta(minutes=1)

DUE = (
    events.c.delivery == "pending",
    events.c.next_attempt_at <= func.now(),
    events.c.expires_at > func.now(),
)


@dataclass(frozen=True)
class Delivery:
    event: Row
    url: str
    secret_encrypted: bytes


async def claim_due(engine: AsyncEngine, free_slots: Callable[[UUID], int]) -> list[Delivery]:
    """Takes due events. No other worker can take them until the claim ends."""
    claimed = []
    async with engine.begin() as connection:
        for company in await _companies_with_due_events(connection):
            slots = free_slots(company.id)
            if slots <= 0:
                continue
            if company.webhook_paused_until is not None:
                if not await _start_probe(connection, company.id):
                    continue
                slots = 1
            due = (
                select(events.c.id)
                .where(events.c.company_id == company.id, *DUE)
                .order_by(events.c.next_attempt_at)
                .limit(slots)
                .with_for_update(skip_locked=True)
            )
            rows = await connection.execute(
                update(events)
                .where(events.c.id.in_(due))
                .values(attempts=events.c.attempts + 1, next_attempt_at=func.now() + CLAIM)
                .returning(events)
            )
            claimed += [
                Delivery(row, company.webhook_url, company.webhook_secret_encrypted) for row in rows
            ]
    return claimed


async def _companies_with_due_events(connection: AsyncConnection) -> list[Row]:
    query = select(
        companies.c.id,
        companies.c.webhook_url,
        companies.c.webhook_secret_encrypted,
        companies.c.webhook_paused_until,
    ).where(
        companies.c.webhook_url.is_not(None),
        or_(
            companies.c.webhook_paused_until.is_(None),
            companies.c.webhook_paused_until <= func.now(),
        ),
        select(events.c.id).where(events.c.company_id == companies.c.id, *DUE).exists(),
    )
    return list(await connection.execute(query))


async def _start_probe(connection: AsyncConnection, company_id: UUID) -> bool:
    """One event per minute goes to a paused company. False if another worker sent it."""
    result = await connection.execute(
        update(companies)
        .where(companies.c.id == company_id, companies.c.webhook_paused_until <= func.now())
        .values(webhook_paused_until=func.now() + PAUSE)
    )
    return result.rowcount == 1


async def record_success(engine: AsyncEngine, event: Row) -> None:
    this_company = companies.c.id == event.company_id
    async with engine.begin() as connection:
        resumed = await connection.execute(
            update(companies)
            .where(this_company, companies.c.webhook_paused_until.is_not(None))
            .values(webhook_failures=0, webhook_paused_until=None)
        )
        if not resumed.rowcount:
            await connection.execute(
                update(companies)
                .where(this_company, companies.c.webhook_failures > 0)
                .values(webhook_failures=0)
            )
        await connection.execute(
            update(events)
            .where(events.c.id == event.id, events.c.delivery == "pending")
            .values(delivery="delivered", delivered_at=func.now())
        )
        if resumed.rowcount:
            # The server is back. Without this, some events would still wait up to 24 hours.
            await connection.execute(
                update(events)
                .where(
                    events.c.company_id == event.company_id,
                    events.c.delivery == "pending",
                    events.c.next_attempt_at > func.now(),
                )
                .values(next_attempt_at=func.now())
            )
    if resumed.rowcount:
        logger.info("webhooks resumed company=%s", event.company_id)


async def record_failure(engine: AsyncEngine, event: Row) -> None:
    failures = companies.c.webhook_failures + 1
    if event.attempts <= len(RETRY_DELAYS):
        outcome = {"next_attempt_at": func.now() + RETRY_DELAYS[event.attempts - 1]}
    else:
        outcome = {"delivery": "exhausted"}
    async with engine.begin() as connection:
        in_a_row = await connection.scalar(
            update(companies)
            .where(companies.c.id == event.company_id)
            .values(
                webhook_failures=failures,
                webhook_paused_until=case(
                    (failures >= FAILURES_BEFORE_PAUSE, func.now() + PAUSE),
                    else_=companies.c.webhook_paused_until,
                ),
            )
            .returning(companies.c.webhook_failures)
        )
        await connection.execute(
            update(events)
            .where(
                events.c.id == event.id,
                events.c.delivery == "pending",
                events.c.attempts == event.attempts,  # Nobody claimed it again meanwhile.
            )
            .values(outcome)
        )
    if in_a_row == FAILURES_BEFORE_PAUSE:
        logger.warning("webhooks paused company=%s", event.company_id)
    if "delivery" in outcome:
        logger.warning("webhook exhausted company=%s event=%s", event.company_id, event.id)


async def exhaust_expired(engine: AsyncEngine) -> None:
    """Gives up on events that are too old. Clients still find them in GET /v1/events."""
    with_webhooks = select(companies.c.id).where(companies.c.webhook_url.is_not(None))
    async with engine.begin() as connection:
        expired = await connection.execute(
            update(events)
            .where(
                events.c.delivery == "pending",
                events.c.expires_at <= func.now(),
                events.c.company_id.in_(with_webhooks),
            )
            .values(delivery="exhausted")
        )
    if expired.rowcount:
        logger.warning("webhooks exhausted by age count=%s", expired.rowcount)
