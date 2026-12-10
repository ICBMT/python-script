import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

# Import app.py against an isolated database instead of a caller's configured data path.
_previous_db_path = os.environ.get("HUNTER_DB_PATH")
_import_db_dir = tempfile.TemporaryDirectory()
os.environ["HUNTER_DB_PATH"] = os.path.join(_import_db_dir.name, "import-workspace.db")
import app
if _previous_db_path is None:
    os.environ.pop("HUNTER_DB_PATH", None)
else:
    os.environ["HUNTER_DB_PATH"] = _previous_db_path

from hunter_engine import HunterDatabase


class LocalAppApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db = app.DB
        app.DB = HunterDatabase(os.path.join(self.temp_dir.name, "test-workspace.db"))
        self.server = app.ReusableTCPServer(("127.0.0.1", 0), app.HunterRequestHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        app.DB = self.previous_db
        self.temp_dir.cleanup()

    def request(self, path, method="GET", payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            response = urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        return response, response.read()

    def test_static_ui_and_state_keep_provider_secrets_private(self):
        secret = "AIzaSy-do-not-serialize-this-key-123456"
        app.DB.save_gemini_config(api_key=secret, model="gemini-2.5-flash")
        response, page = self.request("/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Find the stores where", page)
        self.assertIn("default-src 'self'".encode(), response.headers["Content-Security-Policy"].encode())

        response, script = self.request("/app.js")
        self.assertEqual(response.status, 200)
        self.assertIn(b"/api/gemini/config", script)

        _response, raw_state = self.request("/api/outreach/state")
        state = json.loads(raw_state.decode("utf-8"))
        self.assertTrue(state["gemini"]["configured"])
        self.assertEqual(state["settings"]["per_account_limit"], 250)
        self.assertFalse(state["settings"]["multi_account_auto_switch"])
        self.assertNotIn(secret, raw_state.decode("utf-8"))
        self.assertNotIn("api_key", state["gemini"])

    def test_gemini_ui_configuration_is_verified_then_saved_without_echoing_key(self):
        key = "AIzaSy-ui-configured-key-123456789"
        with mock.patch.object(app, "verify_gemini_api_key", return_value={"ok": True, "model": "gemini-2.0-flash"}) as verify:
            response, raw = self.request("/api/gemini/config", method="POST", payload={
                "api_key": key,
                "model": "gemini-2.0-flash",
            })
        self.assertEqual(response.status, 200)
        result = json.loads(raw.decode("utf-8"))
        self.assertEqual(app.DB.get_gemini_api_key(), key)
        self.assertTrue(result["gemini"]["configured"])
        self.assertNotIn(key, raw.decode("utf-8"))
        verify.assert_called_once_with(key, model_name="gemini-2.0-flash")

        with mock.patch.object(app, "verify_gemini_api_key", return_value={"ok": False, "error": "invalid"}):
            bad_response, bad_raw = self.request("/api/gemini/config", method="POST", payload={
                "api_key": "AIzaSy-invalid-key-123456789",
                "model": "gemini-2.0-flash",
            })
        self.assertEqual(bad_response.status, 400)
        self.assertEqual(app.DB.get_gemini_api_key(), key, "A rejected replacement must not overwrite the working key")
        self.assertIn(b"invalid", bad_raw)

    def test_outreach_endpoint_requires_an_explicit_review_confirmation(self):
        response, raw = self.request("/api/outreach/send", method="POST", payload={
            "storeId": 1,
            "recipientEmail": "person@example.com",
            "subject": "A note",
            "body": "Hello",
        })
        self.assertEqual(response.status, 400)
        self.assertIn(b"Review the recipient", raw)

    def test_suppression_api_validates_and_persists_contact_blocks(self):
        bad_response, _bad_body = self.request("/api/suppression", method="POST", payload={"email": "not-an-email"})
        self.assertEqual(bad_response.status, 400)

        response, raw = self.request("/api/suppression", method="POST", payload={
            "email": "NO-THANKS@example.com",
            "reason": "Opted out",
        })
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["entry"]["email"], "no-thanks@example.com")
        self.assertTrue(app.DB.is_email_suppressed("no-thanks@example.com"))

        delete_response, deleted = self.request("/api/suppression/no-thanks%40example.com", method="DELETE")
        self.assertEqual(delete_response.status, 200)
        self.assertTrue(json.loads(deleted.decode("utf-8"))["removed"])
        self.assertFalse(app.DB.is_email_suppressed("no-thanks@example.com"))


if __name__ == "__main__":
    unittest.main()
