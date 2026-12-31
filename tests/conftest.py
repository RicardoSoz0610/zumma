"""Tests run against a real PostgreSQL, in their own database, with the real roles."""

import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import create_engine, insert, make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.admin import create_company
from app.api import app as api
from app.common import tables
from app.common.config import get_settings
from app.internal import app as internal

ENV = {**dotenv_values(".env"), **os.environ}
MAIN_URL = make_url(ENV["DATABASE_URL"])
OWNER_URL = MAIN_URL.set(database="zumma_test")


def role_url(role: str) -> str:
    url = OWNER_URL.set(username=role, password=ENV[f"{role.upper()}_DB_PASSWORD"])
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    admin = create_engine(MAIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text("DROP DATABASE IF EXISTS zumma_test WITH (FORCE)"))
        connection.execute(text("CREATE DATABASE zumma_test"))
    admin.dispose()

    os.environ["DATABASE_URL"] = OWNER_URL.render_as_string(hide_password=False)
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")

    os.environ["DATABASE_URL"] = role_url("app")
    get_settings.cache_clear()
    yield


async def engine_for(url) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def owner() -> AsyncIterator[AsyncEngine]:
    """Skips every policy. Use it only to prepare data and to check results."""
    async for engine in engine_for(OWNER_URL):
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE companies CASCADE"))
        yield engine


@pytest.fixture
async def app_role(owner) -> AsyncIterator[AsyncEngine]:
    async for engine in engine_for(role_url("app")):
        yield engine


@pytest.fixture
async def invoicing_role(owner) -> AsyncIterator[AsyncEngine]:
    async for engine in engine_for(role_url("invoicing")):
        yield engine


@pytest.fixture
async def delivery_role(owner) -> AsyncIterator[AsyncEngine]:
    async for engine in engine_for(role_url("delivery")):
        yield engine


@pytest.fixture
def engines(app_role, invoicing_role, delivery_role) -> dict[str, AsyncEngine]:
    return {"app": app_role, "invoicing": invoicing_role, "delivery": delivery_role}


async def add_company(owner: AsyncEngine, name: str) -> UUID:
    company_id = uuid4()
    async with owner.begin() as connection:
        await connection.execute(insert(tables.companies).values(id=company_id, name=name))
    return company_id


@pytest.fixture
async def acme(owner) -> UUID:
    return await add_company(owner, "Acme")


@pytest.fixture
async def globex(owner) -> UUID:
    return await add_company(owner, "Globex")


@pytest.fixture
async def acme_key(owner) -> str:
    async with owner.begin() as connection:
        return (await connection.run_sync(create_company, "Acme", None))["api_key"]


@pytest.fixture
async def globex_key(owner) -> str:
    async with owner.begin() as connection:
        return (await connection.run_sync(create_company, "Globex", None))["api_key"]


@pytest.fixture
async def client(owner) -> AsyncIterator[httpx.AsyncClient]:
    """The public API, connected with the `app` role."""
    async with (
        api.router.lifespan_context(api),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as http_client,
    ):
        yield http_client


@pytest.fixture
def acme_api(client, acme_key) -> httpx.AsyncClient:
    client.headers["Authorization"] = f"Bearer {acme_key}"
    return client


@pytest.fixture
async def internal_api(invoicing_role) -> AsyncIterator[httpx.AsyncClient]:
    """The private service, connected with the `invoicing` role."""
    internal.state.engine = invoicing_role
    transport = httpx.ASGITransport(app=internal)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
