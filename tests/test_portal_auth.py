import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from lemkb.api import app
from lemkb.portal_auth import COOKIE


CREDS = {"LEMKB_PORTAL_USER": "admin", "LEMKB_PORTAL_PASSWORD": "test-password-long-enough"}
FORM = {"username": CREDS["LEMKB_PORTAL_USER"], "password": CREDS["LEMKB_PORTAL_PASSWORD"]}
ORIGIN = "https://portal.example.test"


class PortalAuthTest(unittest.TestCase):
    def setUp(self):
        app.middleware_stack = None
        self.addCleanup(setattr, app, "middleware_stack", None)

    def test_missing_configuration_fails_closed(self):
        with patch.dict(os.environ, {key: "" for key in CREDS}):
            with TestClient(app, base_url=ORIGIN) as client:
                for path in ["/", "/login", "/api/access/users"]:
                    self.assertEqual(client.get(path).status_code, 503)

    def test_signin_page_and_protected_routes(self):
        with patch.dict(os.environ, CREDS):
            with TestClient(app, base_url=ORIGIN) as client:
                response = client.get("/", follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], "/login")
                self.assertIn('autocomplete="current-password"', client.get("/").text)
                self.assertEqual(client.get("/static/style.css").status_code, 200)
                for path in ["/docs", "/openapi.json", "/static/app.js", "/api/access/users"]:
                    with self.subTest(path=path):
                        response = client.get(path)
                        self.assertEqual(response.status_code, 401)
                        self.assertNotIn("www-authenticate", response.headers)
                response = client.post("/login", data={**FORM, "password": "wrong"})
                self.assertEqual(response.status_code, 401)
                self.assertIn("Username or password is incorrect.", response.text)
                self.assertNotIn(COOKIE, client.cookies)

    def test_session_cookie_and_logout(self):
        with patch.dict(os.environ, CREDS):
            with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
                response = client.post("/login", data=FORM)
                self.assertEqual(response.status_code, 303)
                cookie = response.headers["set-cookie"].lower()
                for attribute in ["httponly", "secure", "samesite=strict", "max-age=28800"]:
                    self.assertIn(attribute, cookie)
                session = client.cookies[COOKIE]
                response = client.get("/")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                response = client.post("/logout", headers={"Origin": ORIGIN})
                self.assertEqual(response.headers["location"], "/login")
                self.assertNotIn(COOKIE, client.cookies)
                self.assertEqual(client.get("/api/access/users", headers={"Cookie": f"{COOKIE}={session}"}).status_code, 401)

    def test_access_write_requires_session_and_rejects_cross_origin(self):
        with patch.dict(os.environ, CREDS), patch("lemkb.mcp_http.add_user", return_value="test-token") as add:
            with TestClient(app, base_url=ORIGIN) as client:
                path = "/api/access/users?name=Example"
                cross_origin = {"Origin": "https://other.example.test"}
                self.assertEqual(client.post(path).status_code, 401)
                self.assertEqual(client.post("/login", data=FORM, headers=cross_origin).status_code, 403)
                self.assertEqual(client.post("/login", data=FORM, headers={"Origin": ORIGIN}).status_code, 200)
                self.assertEqual(client.post(path, headers=cross_origin).status_code, 403)
                self.assertEqual(client.post("/logout", headers=cross_origin).status_code, 403)
                add.assert_not_called()
                response = client.post(path, headers={"Origin": ORIGIN})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                add.assert_called_once_with("Example")

    def test_plain_http_only_on_loopback(self):
        with patch.dict(os.environ, CREDS):
            with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 54321)) as client:
                self.assertEqual(client.post("/login", data=FORM).status_code, 200)
                self.assertEqual(client.get("http://portal.example.test/", follow_redirects=False).status_code, 403)
            with TestClient(app, base_url="http://127.0.0.1:8000", client=("192.0.2.1", 54321)) as client:
                self.assertEqual(client.get("/login").status_code, 403)
