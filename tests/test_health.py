import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import app as api
from app.internal import app as internal


async def get_health(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/health")


@pytest.mark.parametrize("app", [api, internal], ids=["api", "internal"])
async def test_is_healthy_with_a_database(app: FastAPI):
    async with app.router.lifespan_context(app):
        response = await get_health(app)
    assert response.status_code == 200


@pytest.mark.parametrize("app", [api, internal], ids=["api", "internal"])
async def test_is_unavailable_without_a_database(app: FastAPI):
    async with app.router.lifespan_context(app):
        working = app.state.engine
        app.state.engine = create_async_engine("postgresql+psycopg://x:x@127.0.0.1:1/x")
        response = await get_health(app)
        await working.dispose()
    assert response.status_code == 503
