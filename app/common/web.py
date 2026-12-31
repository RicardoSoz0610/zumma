"""What the two HTTP services, `api` and `internal`, have in common."""

import logging
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.middleware.base import RequestResponseEndpoint

from app.common.db import create_engine, ping
from app.common.errors import add_error_handlers, error_response, from_exception

logger = logging.getLogger(__name__)


def get_engine(request: Request) -> AsyncEngine:
    return request.app.state.engine


Engine = Annotated[AsyncEngine, Depends(get_engine)]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app.state.engine = create_engine()
    yield
    await app.state.engine.dispose()


async def health(engine: Engine) -> JSONResponse:
    try:
        await ping(engine)
    except SQLAlchemyError:
        logger.exception("database is not reachable")
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


async def handle_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Gives every request an ID and logs it.

    This replaces the server's access log, which includes the full URL: `external_id` can be a
    filter there.
    """
    request_id = request.state.request_id = f"req_{secrets.token_hex(12)}"
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as error:
        response = error_response(request, from_exception(error))
    response.headers["Request-Id"] = request_id

    route = request.scope.get("route")
    logger.info(
        "%s %s %s %s %.0fms",
        request_id,
        request.method,
        getattr(route, "path", "(no route)"),
        response.status_code,
        (time.perf_counter() - start) * 1000,
    )
    return response


def create_service(title: str) -> FastAPI:
    app = FastAPI(title=title, lifespan=lifespan)
    app.middleware("http")(handle_request)
    add_error_handlers(app)
    app.add_api_route("/health", health, include_in_schema=False)
    return app
