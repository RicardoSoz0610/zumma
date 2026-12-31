"""What the two HTTP services, `api` and `internal`, have in common."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.db import create_engine, ping

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.engine = create_engine()
    yield
    await app.state.engine.dispose()


async def health(request: Request) -> JSONResponse:
    try:
        await ping(request.app.state.engine)
    except SQLAlchemyError:
        logger.exception("database is not reachable")
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


def create_service(title: str) -> FastAPI:
    app = FastAPI(title=title, lifespan=lifespan)
    app.add_api_route("/health", health, include_in_schema=False)
    return app
