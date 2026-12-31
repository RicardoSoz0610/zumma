"""Sends one webhook. The client chooses the URL, so we treat it as hostile."""

import asyncio
import hashlib
import hmac
import ipaddress
import socket
import time

import httpx

TIMEOUT_SECONDS = 5


class NotDelivered(Exception):
    """The message is safe to log: it never includes the URL or an answer of the client."""


def sign(secret: str, body: bytes, timestamp: int) -> str:
    signature = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={signature.hexdigest()}"


async def resolve(host: str, port: int, allow_local: bool) -> str:
    """Returns the address to connect to, after checking that it is public.

    We connect to this exact address. If the name were resolved again, it could change to a
    private one after the check. Only IPv4, which is what Cloud Run uses to reach the internet.
    """
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    addresses = [ipaddress.IPv4Address(info[4][0]) for info in found]
    if not allow_local and any(not a.is_global or a.is_multicast for a in addresses):
        raise NotDelivered("the address is not public")
    return str(addresses[0])


class WebhookSender:
    def __init__(self, allow_local: bool, transport: httpx.AsyncBaseTransport | None = None):
        self.allow_local = allow_local
        self.http = httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=TIMEOUT_SECONDS,
            # We connect by address, and clients can share one. Reusing a connection could send
            # an event of one client to the server of another.
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=0),
        )

    async def send(self, url: str, secret: str, body: bytes) -> None:
        """Returns if the client answered 2xx in time. If not, raises NotDelivered."""
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):  # For everything, including DNS.
                status = await self._post(httpx.URL(url), secret, body)
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, OSError) as error:
            raise NotDelivered(type(error).__name__) from None
        if not 200 <= status < 300:
            raise NotDelivered(f"HTTP {status}")

    async def _post(self, url: httpx.URL, secret: str, body: bytes) -> int:
        if url.scheme != "https" and not self.allow_local:
            raise NotDelivered("the URL is not HTTPS")
        port = url.port or (443 if url.scheme == "https" else 80)
        address = await resolve(url.host, port, self.allow_local)
        request = self.http.build_request(
            "POST",
            url.copy_with(host=address),
            content=body,
            headers={
                "Host": url.netloc.decode(),
                "Content-Type": "application/json",
                "User-Agent": "Zumma-Webhooks/1",
                "Zumma-Signature": sign(secret, body, int(time.time())),
            },
            extensions={"sni_hostname": url.host},  # The certificate must match the name.
        )
        response = await self.http.send(request, stream=True)  # We never read the body.
        await response.aclose()
        return response.status_code

    async def close(self) -> None:
        await self.http.aclose()
