"""Plays the part of the client's server: it checks each webhook, and it can be turned off."""

import hashlib
import hmac
import json
import time

from fastapi import FastAPI, Request, Response

app = FastAPI()
state = {"secret": "", "up": True, "received": [], "rejected": 0, "down_after": None}


def is_valid(raw_body: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    """The example of API.md."""
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    timestamp = next((v for k, v in parts if k == "t"), "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > tolerance:
        return False
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return any(k == "v1" and hmac.compare_digest(v.encode(), expected.encode()) for k, v in parts)


@app.post("/webhooks")
async def webhook(request: Request) -> Response:
    body = await request.body()
    if not state["up"]:
        state["rejected"] += 1
        return Response(status_code=503)
    if not is_valid(body, request.headers.get("Zumma-Signature", ""), state["secret"]):
        return Response(status_code=401)
    state["received"].append(json.loads(body))
    if len(state["received"]) == state["down_after"]:
        state["up"] = False
    return Response(status_code=204)


@app.post("/control")
async def control(request: Request) -> Response:
    """Starts again with `secret`, changes `up`, or goes down after a number of webhooks."""
    changes = await request.json()
    if "secret" in changes:
        state.update(received=[], rejected=0, down_after=None)
    state.update(changes)
    return Response(status_code=204)


@app.get("/received")
async def received() -> dict:
    return {"events": state["received"], "rejected": state["rejected"]}
