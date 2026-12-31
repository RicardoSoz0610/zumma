"""Sends webhooks. Delivery is added in phase 5."""

import asyncio
import logging
import signal

from app.db import create_engine, ping

logger = logging.getLogger(__name__)


async def run(stop: asyncio.Event) -> None:
    engine = create_engine()
    try:
        await ping(engine)
        logger.info("worker started")
        await stop.wait()
        logger.info("worker stopped")
    finally:
        await engine.dispose()


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop.set)
    await run(stop)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
