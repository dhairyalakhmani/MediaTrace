"""Protect the web portal, not the separate hosted MCP server."""

import base64
import binascii
import os
import secrets

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class PortalAuth:
    def __init__(self, app: ASGIApp):
        self.app = app
        user = os.getenv("LEMKB_PORTAL_USER", "")
        password = os.getenv("LEMKB_PORTAL_PASSWORD", "")
        self.credential = (
            f"{user}:{password}".encode("utf-8")
            if user.strip() and ":" not in user and len(password.strip()) >= 16
            else None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)

        async def protected_send(message: Message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Frame-Options"] = "DENY"
            await send(message)

        local = {"127.0.0.1", "::1"}
        if self.credential is None:
            response = PlainTextResponse("Portal sign-in is not configured.", status_code=503)
        elif request.url.scheme != "https" and not (
            request.client and request.client.host in local and request.url.hostname in local | {"localhost"}
        ):
            response = PlainTextResponse("Portal sign-in requires HTTPS.", status_code=403)
        elif not self._authorized(request.headers.get("authorization", "")):
            response = PlainTextResponse("Sign in to continue.", status_code=401, headers={
                "WWW-Authenticate": 'Basic realm="Lemnisca Media KB Admin", charset="UTF-8"',
            })
        elif request.method not in {"GET", "HEAD", "OPTIONS"} and self._cross_origin(request):
            response = PlainTextResponse("Cross-origin portal writes are not allowed.", status_code=403)
        else:
            await self.app(scope, receive, protected_send)
            return
        await response(scope, receive, protected_send)

    def _authorized(self, header: str) -> bool:
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "basic" or self.credential is None:
            return False
        try:
            return secrets.compare_digest(base64.b64decode(value, validate=True), self.credential)
        except (binascii.Error, ValueError):
            return False

    @staticmethod
    def _cross_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        fetch_site = request.headers.get("sec-fetch-site")
        return (origin is not None and origin != expected) or fetch_site in {"cross-site", "same-site"}
