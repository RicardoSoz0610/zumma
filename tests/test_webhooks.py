"""The client always finds out the result, even if their server is down for hours."""

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import OperationalError

import app.webhooks.sender
import app.worker
from app.admin import create_company
from app.common.tables import companies, events, expenses
from app.webhooks.deliveries import RETRY_DELAYS, claim_due, exhaust_expired
from app.webhooks.sender import NotDelivered, WebhookSender
from app.worker import Worker


class Server:
    """The client's server. It can be down, or answer only when we say."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.blocked: dict[str, asyncio.Event] = {}
        self.open, self.most_open = Counter(), Counter()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(request)
        self.open[path] += 1
        self.most_open[path] = max(self.most_open[path], self.open[path])
        try:
            if path in self.blocked:
                await self.blocked[path].wait()
            await asyncio.sleep(0)
            return httpx.Response(self.status)
        finally:
            self.open[path] -= 1

    def received(self, path: str = "/acme") -> list[str]:
        return [
            re.search(rb"evt_[0-9a-f]+", request.content)[0].decode()
            for request in self.requests
            if request.url.path == path
        ]


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
async def worker(delivery_role, server):
    sender = WebhookSender(allow_local=True, transport=httpx.MockTransport(server))
    yield Worker(delivery_role, sender)
    await sender.close()


async def add_client(owner, path: str = "/acme", url: str | None = "") -> dict:
    url = f"http://localhost{path}" if url == "" else url
    async with owner.begin() as connection:
        return await connection.run_sync(create_company, path, url)


async def add_events(owner, client: dict, count: int = 1) -> list[str]:
    company_id = UUID(client["company_id"])
    rows = [{"id": uuid4(), "company_id": company_id} for _ in range(count)]
    async with owner.begin() as connection:
        for row in rows:
            await connection.execute(
                insert(expenses).values(
                    **row,
                    external_id=str(row["id"]),
                    merchant="OXXO",
                    amount=1,
                    currency="mxn",
                    date=date(2026, 12, 1),
                )
            )
            await connection.execute(
                insert(events).values(
                    **row,
                    expense_id=row["id"],
                    type="expense.invoiced",
                    delivery="pending",
                    next_attempt_at=func.now(),
                    expires_at=func.now() + timedelta(days=3),
                )
            )
    return [f"evt_{row['id'].hex}" for row in rows]


async def time_passes(owner, delta: timedelta) -> None:
    """Moves every saved time to the past, instead of waiting."""
    async with owner.begin() as connection:
        await connection.execute(
            update(events).values(
                next_attempt_at=events.c.next_attempt_at - delta,
                expires_at=events.c.expires_at - delta,
            )
        )
        await connection.execute(
            update(companies).values(webhook_paused_until=companies.c.webhook_paused_until - delta)
        )


async def read_events(owner) -> list:
    async with owner.connect() as connection:
        return (await connection.execute(select(events))).all()


async def send_once(worker: Worker) -> int:
    started = await worker.start_due()
    await worker.finish_open()
    return started


async def send_all(worker: Worker) -> None:
    while await send_once(worker):
        pass


async def until(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(3):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


def signature_check_from_the_docs():
    [code] = re.findall(r"```python\n(.*?)```", Path("API.md").read_text(), flags=re.S)
    namespace = {}
    exec(code, namespace)
    return namespace["is_valid"]


async def test_sends_a_signed_event_once(owner, worker, server, client):
    acme = await add_client(owner)
    [event_id] = await add_events(owner, acme)
    await send_all(worker)
    await time_passes(owner, timedelta(days=1))
    await send_all(worker)

    [request] = server.requests
    is_valid = signature_check_from_the_docs()
    signature = request.headers["Zumma-Signature"]
    assert is_valid(request.content, signature, acme["webhook_secret"])
    assert not is_valid(request.content + b" ", signature, acme["webhook_secret"])
    assert not is_valid(request.content, signature, "whsec_other")
    assert request.headers["Host"] == "localhost"

    headers = {"Authorization": f"Bearer {acme['api_key']}"}
    listed = (await client.get("/v1/events", headers=headers)).json()["data"]
    assert listed == [httpx.Response(200, content=request.content).json()]
    assert listed[0]["id"] == event_id
    [saved] = await read_events(owner)
    assert (saved.delivery, saved.attempts) == ("delivered", 1)


async def test_a_server_that_was_down_receives_its_event(owner, worker, server):
    [event_id] = await add_events(owner, await add_client(owner))
    server.status = 503
    await send_all(worker)
    assert (await read_events(owner))[0].delivery == "pending"

    server.status = 200
    assert await send_once(worker) == 0  # Not before its time.
    await time_passes(owner, timedelta(minutes=1))
    await send_all(worker)
    assert server.received() == [event_id, event_id]
    assert (await read_events(owner))[0].delivery == "delivered"


async def test_retries_follow_the_schedule_and_then_stop(owner, worker, server):
    await add_events(owner, await add_client(owner))
    server.status = 500
    for delay in RETRY_DELAYS:
        assert await send_once(worker) == 1
        await time_passes(owner, delay - timedelta(seconds=10))
        assert await send_once(worker) == 0
        await time_passes(owner, timedelta(seconds=10))
    assert await send_once(worker) == 1
    [event] = await read_events(owner)
    assert (event.delivery, event.attempts) == ("exhausted", 9)
    assert sum(RETRY_DELAYS, timedelta()) < timedelta(days=3)


async def test_a_worker_that_dies_does_not_lose_the_event(owner, delivery_role, worker, server):
    [event_id] = await add_events(owner, await add_client(owner))
    assert len(await claim_due(delivery_role, lambda company: 10)) == 1  # It dies here.
    assert await send_once(worker) == 0
    await time_passes(owner, timedelta(minutes=1))
    await send_all(worker)
    assert server.received() == [event_id]


async def test_a_dead_server_gets_paused_and_then_receives_everything(owner, worker, server):
    sent = await add_events(owner, await add_client(owner), 25)
    server.status = 500
    await send_all(worker)
    assert len(server.requests) == 10
    assert sorted(e.attempts for e in await read_events(owner)) == [0] * 15 + [1] * 10

    for _ in range(3):
        await time_passes(owner, timedelta(minutes=1))
        await send_all(worker)
    assert len(server.requests) == 13  # One probe per minute.

    server.status = 200
    server.requests.clear()
    await time_passes(owner, timedelta(minutes=1))
    assert await send_once(worker) == 1
    await send_all(worker)
    assert sorted(server.received()) == sorted(sent)
    assert {e.delivery for e in await read_events(owner)} == {"delivered"}


async def test_one_bad_event_does_not_pause_or_hurry(owner, worker, server):
    acme = await add_client(owner)
    await add_events(owner, acme)
    server.status = 500
    await send_all(worker)
    server.status = 200
    await add_events(owner, acme, 5)
    await send_all(worker)
    assert len(server.requests) == 6
    async with owner.connect() as connection:
        company = (await connection.execute(select(companies))).one()
    assert (company.webhook_failures, company.webhook_paused_until) == (0, None)


async def test_a_slow_client_does_not_delay_the_others(owner, worker, server):
    slow, fast = await add_client(owner, "/slow"), await add_client(owner, "/fast")
    await add_events(owner, slow, 15)
    expected = await add_events(owner, fast, 15)
    server.blocked["/slow"] = asyncio.Event()

    running = asyncio.create_task(worker.run())
    await until(lambda: len(server.received("/fast")) >= 15)
    assert sorted(server.received("/fast")) == sorted(expected)
    assert server.most_open["/slow"] == 10

    server.blocked["/slow"].set()
    worker.stop()
    await running


async def test_two_workers_never_send_the_same_event(owner, worker, server):
    sent = await add_events(owner, await add_client(owner), 60)
    other = Worker(worker.engine, worker.sender)
    await asyncio.gather(send_all(worker), send_all(other))
    await send_all(worker)
    assert sorted(server.received()) == sorted(sent)


async def test_stopping_waits_for_open_requests(owner, worker, server):
    await add_events(owner, await add_client(owner))
    server.blocked["/acme"] = asyncio.Event()
    running = asyncio.create_task(worker.run())
    await until(lambda: server.requests)
    worker.stop()
    await asyncio.sleep(0.05)
    assert not running.done()
    server.blocked["/acme"].set()
    await asyncio.wait_for(running, 3)
    assert (await read_events(owner))[0].delivery == "delivered"


async def test_the_worker_survives_a_database_error(owner, worker, server, monkeypatch):
    [event_id] = await add_events(owner, await add_client(owner))
    calls = 0

    async def fails_once(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("", {}, Exception())
        return await claim_due(*args)

    monkeypatch.setattr(app.worker, "claim_due", fails_once)
    monkeypatch.setattr(app.worker, "POLL_SECONDS", 0.01)
    running = asyncio.create_task(worker.run())
    await until(lambda: server.requests)
    worker.stop()
    await running
    assert server.received() == [event_id]


async def test_old_events_are_given_up_but_still_listed(owner, delivery_role, worker, client):
    acme = await add_client(owner)
    await add_events(owner, acme)
    await time_passes(owner, timedelta(days=3))
    assert await send_once(worker) == 0
    await exhaust_expired(delivery_role)
    assert (await read_events(owner))[0].delivery == "exhausted"
    headers = {"Authorization": f"Bearer {acme['api_key']}"}
    assert len((await client.get("/v1/events", headers=headers)).json()["data"]) == 1


async def test_a_client_without_a_webhook_gets_nothing(owner, delivery_role, worker, server):
    await add_events(owner, await add_client(owner, url=None))
    await send_all(worker)
    await time_passes(owner, timedelta(days=4))
    await exhaust_expired(delivery_role)
    assert server.requests == []
    assert (await read_events(owner))[0].delivery == "pending"


async def test_logs_have_no_urls_or_secrets(owner, worker, server, caplog):
    acme = await add_client(owner)
    await add_events(owner, acme)
    with caplog.at_level(logging.INFO, logger="app"):
        await send_all(worker)
    assert "result=delivered" in caplog.text
    for private in ("localhost", "whsec_", acme["api_key"]):
        assert private not in caplog.text


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "localhost",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "2130706433",
        "[::1]",
    ],
)
async def test_never_connects_to_our_own_network(host, server):
    sender = WebhookSender(allow_local=False, transport=httpx.MockTransport(server))
    with pytest.raises(NotDelivered):
        await sender.send(f"https://{host}/", "whsec_x", b"{}")
    assert server.requests == []


async def test_production_never_sends_over_http(server):
    sender = WebhookSender(allow_local=False, transport=httpx.MockTransport(server))
    with pytest.raises(NotDelivered, match="HTTPS"):
        await sender.send("http://93.184.216.34/", "whsec_x", b"{}")
    assert server.requests == []


async def answer(chunks: list[bytes], pause: float = 0):
    """A real server on a real port. Returns it and how many connections it got."""
    connections = []

    async def handle(reader, writer):
        connections.append(writer)
        await reader.readuntil(b"\r\n\r\n")
        try:
            for chunk in chunks:
                writer.write(chunk)
                await writer.drain()
                await asyncio.sleep(pause)
        except ConnectionError:
            pass
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, connections


async def test_does_not_follow_redirects():
    redirect = b"HTTP/1.1 302 Found\r\nLocation: /other\r\nContent-Length: 0\r\n\r\n"
    server, connections = await answer([redirect])
    port = server.sockets[0].getsockname()[1]
    sender = WebhookSender(allow_local=True)
    with pytest.raises(NotDelivered, match="HTTP 302"):
        await sender.send(f"http://localhost:{port}/", "whsec_x", b"{}")
    assert len(connections) == 1
    await sender.close()
    server.close()


async def test_a_server_that_answers_drop_by_drop_times_out(monkeypatch):
    monkeypatch.setattr(app.webhooks.sender, "TIMEOUT_SECONDS", 0.3)
    server, _ = await answer([b"H", b"T", b"T", b"P"] + [b"x"] * 20, pause=0.1)
    port = server.sockets[0].getsockname()[1]
    sender = WebhookSender(allow_local=True)
    start = time.monotonic()
    with pytest.raises(NotDelivered, match="TimeoutError"):
        await sender.send(f"http://localhost:{port}/", "whsec_x", b"{}")
    assert time.monotonic() - start < 1
    await sender.close()
    server.close()
