import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from lemkb.api import app


CREDS = {"LEMKB_PORTAL_USER": "admin", "LEMKB_PORTAL_PASSWORD": "test-password-long-enough"}
AUTH = (CREDS["LEMKB_PORTAL_USER"], CREDS["LEMKB_PORTAL_PASSWORD"])
ORIGIN = "https://portal.example.test"


class PortalAuthTest(unittest.TestCase):
    def setUp(self):
        app.middleware_stack = None
        self.addCleanup(setattr, app, "middleware_stack", None)

    def test_missing_configuration_fails_closed(self):
        with patch.dict(os.environ, {key: "" for key in CREDS}):
            with TestClient(app, base_url=ORIGIN) as client:
                self.assertEqual(client.get("/").status_code, 503)
                self.assertEqual(client.get("/api/access/users").status_code, 503)

    def test_protects_portal_docs_assets_and_api(self):
        with patch.dict(os.environ, CREDS):
            with TestClient(app, base_url=ORIGIN) as client:
                for path in ["/", "/docs", "/openapi.json", "/static/app.js", "/api/access/users"]:
                    with self.subTest(path=path):
                        response = client.get(path)
                        self.assertEqual(response.status_code, 401)
                        self.assertTrue(response.headers["www-authenticate"].startswith("Basic "))
                self.assertEqual(client.get("/", auth=("admin", "wrong")).status_code, 401)
                response = client.get("/", auth=AUTH)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_access_write_requires_credentials_and_rejects_cross_origin(self):
        with patch.dict(os.environ, CREDS), patch("lemkb.mcp_http.add_user", return_value="test-token") as add:
            with TestClient(app, base_url=ORIGIN) as client:
                path = "/api/access/users?name=Example"
                self.assertEqual(client.post(path).status_code, 401)
                self.assertEqual(client.post(path, auth=AUTH, headers={"Origin": "https://other.example.test"}).status_code, 403)
                add.assert_not_called()
                response = client.post(path, auth=AUTH, headers={"Origin": ORIGIN})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                add.assert_called_once_with("Example")

    def test_plain_http_only_on_loopback(self):
        with patch.dict(os.environ, CREDS):
            with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 54321)) as client:
                self.assertEqual(client.get("/", auth=AUTH).status_code, 200)
                self.assertEqual(client.get("http://portal.example.test/", auth=AUTH).status_code, 403)
            with TestClient(app, base_url="http://127.0.0.1:8000", client=("192.0.2.1", 54321)) as client:
                self.assertEqual(client.get("/", auth=AUTH).status_code, 403)
