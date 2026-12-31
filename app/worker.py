"""Sends webhooks. We run one: it counts the open requests of each client in memory."""

import asyncio
import logging
import signal
import time
from collections import Counter

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.config import get_settings
from app.common.credentials import decrypt
from app.common.db import create_engine
from app.webhooks.deliveries import (
    Delivery,
    claim_due,
    exhaust_expired,
    record_failure,
    record_success,
)
from app.webhooks.schemas import Event
from app.webhooks.sender import NotDelivered, WebhookSender

logger = logging.getLogger(__name__)

MAX_OPEN_PER_COMPANY = 10
POLL_SECONDS = 1
EXPIRY_CHECK_SECONDS = 60


class Worker:
    def __init__(self, engine: AsyncEngine, sender: WebhookSender) -> None:
        self.engine = engine
        self.sender = sender
        self.open: Counter = Counter()
        self.tasks: set[asyncio.Task] = set()
        self.stopping = False
        self.wake = asyncio.Event()

    async def run(self) -> None:
        logger.info("worker started")
        next_expiry_check = 0.0
        while not self.stopping:
            self.wake.clear()
            try:
                if time.monotonic() >= next_expiry_check:
                    await exhaust_expired(self.engine)
                    next_expiry_check = time.monotonic() + EXPIRY_CHECK_SECONDS
                await self.start_due()
            except SQLAlchemyError as error:
                logger.error("database error, trying again: %s", type(error).__name__)
                await asyncio.sleep(POLL_SECONDS)
                continue
            # A finished delivery frees a slot, so a long list does not wait for the next poll.
            try:
                await asyncio.wait_for(self.wake.wait(), POLL_SECONDS)
            except TimeoutError:
                pass
        await self.finish_open()
        logger.info("worker stopped")

    def stop(self) -> None:
        self.stopping = True
        self.wake.set()

    async def start_due(self) -> int:
        due = await claim_due(
            self.engine, lambda company: MAX_OPEN_PER_COMPANY - self.open[company]
        )
        for delivery in due:
            self.open[delivery.event.company_id] += 1
            task = asyncio.create_task(self.deliver(delivery))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return len(due)

    async def finish_open(self) -> None:
        await asyncio.gather(*self.tasks)

    async def deliver(self, delivery: Delivery) -> None:
        """No transaction is open while we wait for the client's server."""
        event = delivery.event
        try:
            result = await self.attempt(delivery)
            if result is None:
                await record_success(self.engine, event)
            else:
                await record_failure(self.engine, event)
            logger.info(
                "webhook event=%s company=%s attempt=%s result=%s",
                event.id,
                event.company_id,
                event.attempts,
                result or "delivered",
            )
        except Exception as error:
            # We could not save the result. The claim ends in a minute and the event is due again.
            logger.error("webhook event=%s not saved: %s", event.id, type(error).__name__)
        finally:
            self.open[event.company_id] -= 1
            self.wake.set()

    async def attempt(self, delivery: Delivery) -> str | None:
        """Returns why it failed, or None if it was delivered."""
        try:
            body = Event.from_row(delivery.event).model_dump_json().encode()
            await self.sender.send(delivery.url, decrypt(delivery.secret_encrypted), body)
        except NotDelivered as error:
            return str(error)
        except Exception as error:
            return f"unexpected {type(error).__name__}"
        return None


async def main() -> None:
    engine = create_engine()
    sender = WebhookSender(allow_local=get_settings().allow_local_webhooks)
    worker = Worker(engine, sender)
    loop = asyncio.get_running_loop()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, worker.stop)
    try:
        await worker.run()
    finally:
        await sender.close()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # It logs the URL of every request.
    asyncio.run(main())
