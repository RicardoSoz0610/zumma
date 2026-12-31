"""The whole system from zero, in its own containers, while we break it.

It takes about 80 seconds, because it waits for the real retry times.
"""

import random
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx

COMPOSE = "docker compose -p zumma-e2e -f compose.yaml -f e2e/compose.yaml --profile tools".split()
SERVICES = ["api", "internal", "worker", "receiver"]
API, RECEIVER = "http://localhost:18000", "http://localhost:19000"
MERCHANTS = ["Office Depot", "OXXO", "Unknown Store"]  # The simulator fails the last one.


def compose(*arguments: str) -> str:
    result = subprocess.run([*COMPOSE, *arguments], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"docker compose {' '.join(arguments)} failed:\n{result.stderr[-2000:]}")
    return result.stdout


def step(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")
    print(f"         ok: {message}", flush=True)


def until(condition: Callable[[], bool], seconds: int, message: str) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.3)
    raise SystemExit(f"FAILED: {message} in {seconds} seconds")


class Client:
    def __init__(self, name: str, webhook_url: str) -> None:
        output = compose(
            *"run --rm admin python -m app.admin create-company".split(),
            *("--name", name, "--webhook-url", webhook_url),
        )
        created = dict(line.strip().split("=", 1) for line in output.splitlines() if "=" in line)
        self.name, self.key = name, created["api_key"]
        self.webhook_secret = created["webhook_secret"]
        self.http = httpx.Client(
            base_url=API, headers={"Authorization": f"Bearer {self.key}"}, timeout=5
        )

    def expense(self, n: int) -> dict:
        return {
            "external_id": f"{self.name}-{n}",
            "merchant": MERCHANTS[n % 3],
            "amount": 100 + n,
            "date": "2026-12-30",
        }

    def send(self, n: int) -> str:
        """As API.md asks: the same request again until we confirm it."""
        for _ in range(60):
            try:
                response = self.http.post("/v1/expenses", json=self.expense(n))
                if response.status_code < 500:
                    response.raise_for_status()
                    return response.json()["id"]
            except httpx.TransportError:
                pass
            time.sleep(0.5)
        raise SystemExit("FAILED: the API did not come back")

    def read_all(self, path: str) -> list[dict]:
        items, params = [], {"limit": 100}
        while True:
            page = self.http.get(path, params=params).raise_for_status().json()
            items += page["data"]
            if not page["has_more"]:
                return items
            params["starting_after"] = items[-1]["id"]


def received() -> list[dict]:
    return httpx.get(f"{RECEIVER}/received").json()["events"]


def main() -> None:
    step("Starting everything from zero")
    compose("build", "api")
    compose("up", "--detach", "--wait", "db")
    compose("run", "--rm", "admin", "alembic", "upgrade", "head")
    compose("up", "--detach", "--wait", *SERVICES)
    acme = Client("Acme", "http://receiver:9000/webhooks")
    globex = Client("Globex", "http://receiver:9999/nobody-listens-here")
    control = {"secret": acme.webhook_secret, "up": True}
    httpx.post(f"{RECEIVER}/control", json=control).raise_for_status()

    step("Acme sends 100 expenses 3 times each, 20 at once, and we kill the API in the middle")
    numbers = [n for n in range(100) for _ in range(3)]
    random.shuffle(numbers)
    with ThreadPoolExecutor(20) as pool:
        sending = [pool.submit(lambda n=n: (n, acme.send(n))) for n in numbers]
        until(lambda: sum(s.done() for s in sending) >= 50, 20, "the first expenses were sent")
        compose("kill", "api")
        check(not all(s.done() for s in sending), "the API died with requests waiting")
        compose("up", "--detach", "--wait", "api")
        confirmed = {result.result() for result in sending}
    saved = acme.read_all("/v1/expenses")
    check(len(confirmed) == 100, "every retry got the same expense")
    check({e["id"] for e in saved} == {i for _, i in confirmed}, "all 100 are saved")
    check(len(saved) == 100, "none is duplicated")

    with ThreadPoolExecutor(10) as pool:
        list(pool.map(globex.send, range(30)))

    step("We invoice them, kill the worker, turn off Acme's server and restart the database")
    invoicing = subprocess.Popen(
        [*COMPOSE, "run", "--rm", "invoicing"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    until(lambda: len(received()) >= 10, 30, "the first webhooks arrived")
    compose("kill", "worker")
    httpx.post(f"{RECEIVER}/control", json={"up": False}).raise_for_status()
    check(len(received()) < 100, "the worker died with webhooks waiting")
    check(invoicing.wait(60) == 0, "the invoicing process finished without the worker")
    compose("up", "--detach", "worker")
    compose("restart", "db")

    def rejected() -> int:
        return httpx.get(f"{RECEIVER}/received").json()["rejected"]

    until(lambda: rejected() >= 10, 30, "the worker came back and tried")
    step("Acme's server is back. The pause and the first retry last 1 minute")
    httpx.post(f"{RECEIVER}/control", json={"up": True}).raise_for_status()
    until(lambda: len({e["id"] for e in received()}) == 100, 150, "Acme received every webhook")

    step("Checking the result")
    webhooks = {e["related_object"]["id"]: e["type"] for e in received()}
    saved = acme.read_all("/v1/expenses")
    check(len(webhooks) == 100, "Acme received the result of its 100 expenses")
    check(
        webhooks == {e["id"]: f"expense.{e['status']}" for e in saved},
        "every webhook says the same as the API",
    )
    count = Counter(e["status"] for e in saved)
    check(count == {"invoiced": 67, "failed": 33}, "67 were invoiced and 33 failed")
    check(len(acme.read_all("/v1/events")) == 100, "there is one event per expense")
    check(len(globex.read_all("/v1/events")) == 30, "Globex, always down, can read its 30 results")

    theirs = globex.read_all("/v1/expenses")
    check(len(theirs) == 30, "Globex sees only its own expenses")
    statuses = {acme.http.get(f"/v1/expenses/{e['id']}").status_code for e in theirs}
    check(statuses == {404}, "Acme cannot read any of them")

    logs = compose("logs", *SERVICES)
    private = [*MERCHANTS, "Acme-", "Globex-", "whsec_", "zk_", "nobody-listens-here"]
    check(not any(value in logs for value in private), "the logs have no fiscal data or secrets")
    print(f"\nAll good. {len(received()) - 100} webhooks arrived twice, which is allowed")


if __name__ == "__main__":
    compose("down", "--volumes")
    try:
        main()
    except SystemExit as error:
        print(error, file=sys.stderr)
        print(compose("logs", "--tail", "15", *SERVICES), file=sys.stderr)
        sys.exit(1)
    finally:
        compose("down", "--volumes")
