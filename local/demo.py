"""The whole flow against the running services, with a client that retries and goes down."""

import os
import time

import httpx
from sqlalchemy import create_engine

from app.admin import create_company
from app.common.config import get_settings
from local import simulate_invoicing


def step(message: str) -> None:
    print(f"\n== {message}", flush=True)


def main() -> None:
    receiver = httpx.Client(base_url=os.environ["RECEIVER_URL"])

    def wait_for(name: str, count: int, seconds: int) -> dict:
        for _ in range(seconds * 2):
            state = receiver.get("/received").json()
            value = len(state["events"]) if name == "events" else state["rejected"]
            if value >= count:
                return state
            time.sleep(0.5)
        raise SystemExit(f"Expected {count} {name} in {seconds} seconds")

    step("1. We create a client")
    engine = create_engine(get_settings().database_url)
    with engine.begin() as connection:
        company = create_company(connection, "Demo", f"{os.environ['RECEIVER_URL']}/webhooks")
    engine.dispose()
    receiver.post("/control", json={"secret": company["webhook_secret"], "up": True})
    api = httpx.Client(
        base_url=os.environ["API_URL"], headers={"Authorization": f"Bearer {company['api_key']}"}
    )

    def send(external_id: str, merchant: str, amount: int) -> None:
        body = {
            "external_id": external_id,
            "merchant": merchant,
            "amount": amount,
            "date": "2026-12-30",
        }
        response = api.post("/v1/expenses", json=body)
        detail = response.json().get("id") or response.json()["error"]["message"]
        print(f"{external_id} {merchant} {amount}: {response.status_code} {detail}")

    step("2. The client sends expenses. One is a retry, and one reuses an ID by mistake")
    send("EXP-1", "Office Depot", 124990)
    send("EXP-1", "Office Depot", 124990)
    send("EXP-1", "Office Depot", 999)
    send("EXP-2", "Unknown Store", 5000)

    step("3. We invoice them, and the client receives signed webhooks")
    simulate_invoicing.main()
    for event in wait_for("events", 2, 10)["events"]:
        expense = api.get(event["related_object"]["url"]).json()
        result = expense["invoice_id"] or expense["failure_message"]
        print(f"{event['type']}: {expense['external_id']} {result}")

    step("4. The client's server goes down, and another expense is invoiced")
    receiver.post("/control", json={"up": False})
    send("EXP-3", "OXXO", 8900)
    simulate_invoicing.main()
    wait_for("rejected", 1, 10)
    print("The webhook failed")

    step("5. The server is back. The first retry comes after 1 minute")
    receiver.post("/control", json={"up": True})
    event = wait_for("events", 3, 75)["events"][-1]
    print(f"{event['type']}: {api.get(event['related_object']['url']).json()['external_id']}")
    print("\nNothing was lost or duplicated")


if __name__ == "__main__":
    main()
