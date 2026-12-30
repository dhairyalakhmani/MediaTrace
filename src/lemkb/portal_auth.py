"""Protect the web portal, not the separate hosted MCP server."""

import os
import secrets
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE = "lemkb_portal_session"
SESSION_SECONDS = 8 * 60 * 60
MAX_SESSIONS = 128
LOGIN = Path(__file__).parent / "ui" / "login.html"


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
        self.sessions: dict[str, float] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)

        async def protected_send(message: Message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Frame-Options"] = "DENY"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        local = {"127.0.0.1", "::1"}
        secure = request.url.scheme == "https"
        safe_method = request.method in {"GET", "HEAD", "OPTIONS"}
        path = scope["path"]
        session = request.cookies.get(COOKIE, "")
        signed_in = self.sessions.get(session, 0) > monotonic()
        if self.credential is None:
            response = PlainTextResponse("Portal sign-in is not configured.", status_code=503)
        elif not secure and not (
            request.client and request.client.host in local and request.url.hostname in local | {"localhost"}
        ):
            response = PlainTextResponse("Portal sign-in requires HTTPS.", status_code=403)
        elif not safe_method and self._cross_origin(request):
            response = PlainTextResponse("Cross-origin portal writes are not allowed.", status_code=403)
        elif path == "/login" and request.method == "POST":
            response = await self._login(request, session, secure)
        elif path == "/login" and request.method in {"GET", "HEAD"}:
            response = RedirectResponse("/", 303) if signed_in else self._login_page()
        elif path == "/logout" and request.method == "POST":
            self.sessions.pop(session, None)
            response = RedirectResponse("/login", 303)
            response.delete_cookie(COOKIE, secure=secure, httponly=True, samesite="strict")
        elif signed_in or (path == "/static/style.css" and request.method in {"GET", "HEAD"}):
            await self.app(scope, receive, protected_send)
            return
        elif path == "/" and request.method in {"GET", "HEAD"}:
            response = RedirectResponse("/login", 303)
        else:
            response = JSONResponse({"detail": "Sign in to continue."}, status_code=401)
        await response(scope, receive, protected_send)

    async def _login(self, request: Request, old_session: str, secure: bool):
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            return PlainTextResponse("Unsupported sign-in format.", status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return PlainTextResponse("Sign-in request is too large.", status_code=413)
            body.extend(chunk)
        try:
            form = parse_qs(body.decode("ascii"), max_num_fields=8, errors="strict")
        except ValueError:
            return self._login_page(error=True)
        user = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if ":" in user or not secrets.compare_digest(f"{user}:{password}".encode("utf-8"), self.credential):
            return self._login_page(error=True)

        now = monotonic()
        self.sessions.pop(old_session, None)
        self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
        if len(self.sessions) >= MAX_SESSIONS:
            del self.sessions[next(iter(self.sessions))]
        session = secrets.token_urlsafe(32)
        self.sessions[session] = now + SESSION_SECONDS
        response = RedirectResponse("/", 303)
        response.set_cookie(COOKIE, session, max_age=SESSION_SECONDS, secure=secure, httponly=True, samesite="strict")
        return response

    @staticmethod
    def _login_page(error: bool = False):
        message = '<p class="signin-error" role="alert">Username or password is incorrect.</p>' if error else ""
        return HTMLResponse(LOGIN.read_text(encoding="utf-8").replace("<!-- sign-in error -->", message),
                            status_code=401 if error else 200, headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        })

    @staticmethod
    def _cross_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        fetch_site = request.headers.get("sec-fetch-site")
        return (origin is not None and origin != expected) or fetch_site in {"cross-site", "same-site"}
