import datetime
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
        self.assertIn(b"geminiKeysInput", page)
        self.assertIn(b"discoveryNiche", page)

        _response, raw_state = self.request("/api/outreach/state")
        state = json.loads(raw_state.decode("utf-8"))
        self.assertTrue(state["gemini"]["configured"])
        self.assertEqual(state["settings"]["per_account_limit"], 250)
        self.assertFalse(state["settings"]["multi_account_auto_switch"])
        self.assertFalse(state["settings"]["daily_schedule_enabled"])
        self.assertEqual(state["settings"]["daily_schedule_time"], "12:00")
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

    def test_gemini_key_pool_api_verifies_rotates_masks_tests_and_removes_keys(self):
        primary = "AIzaSy-primary-pool-key-123456789"
        backup = "AIzaSy-backup-pool-key-987654321"
        rejected = "AIzaSy-rejected-pool-key-456789123"

        def verify(key, model_name):
            if key == rejected:
                return {"ok": False, "code": "verification_failed", "error": f"Invalid key {key}"}
            return {"ok": True, "code": "verified", "model": model_name, "error": ""}

        with mock.patch.object(app, "verify_gemini_api_key", side_effect=verify):
            response, raw = self.request("/api/gemini/keys", method="POST", payload={
                "keys": f"Primary | {primary}\nBackup | {backup}\nRejected | {rejected}",
                "model": "gemini-2.0-flash",
            })
        self.assertEqual(response.status, 200)
        result = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(result["added"]), 2)
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(result["failed"][0]["error"], "Invalid key [redacted]")
        self.assertEqual([item["label"] for item in result["gemini"]["keys"]], ["Primary", "Backup"])
        self.assertTrue(all("api_key" not in item for item in result["gemini"]["keys"]))
        serialized = raw.decode("utf-8")
        for secret in (primary, backup, rejected):
            self.assertNotIn(secret, serialized)

        first_id = result["gemini"]["keys"][0]["id"]
        with mock.patch.object(app, "verify_gemini_api_key", return_value={
            "ok": False, "code": "verification_failed", "error": f"Gemini API HTTP 429 for {primary}: quota exhausted",
        }):
            test_response, test_raw = self.request(
                f"/api/gemini/keys/{first_id}/test", method="POST", payload={"model": "gemini-2.0-flash"},
            )
        self.assertEqual(test_response.status, 400)
        test_result = json.loads(test_raw.decode("utf-8"))
        self.assertNotIn(primary, test_raw.decode("utf-8"))
        self.assertEqual(test_result["gemini"]["keys"][0]["last_status"], "cooldown")
        self.assertTrue(test_result["gemini"]["keys"][0]["cooldown_until"])

        delete_response, delete_raw = self.request(f"/api/gemini/keys/{first_id}", method="DELETE")
        self.assertEqual(delete_response.status, 200)
        self.assertTrue(json.loads(delete_raw.decode("utf-8"))["removed"])
        self.assertEqual(app.DB.get_gemini_status()["key_count"], 1)

    def test_preview_routes_draft_generation_through_the_database_key_pool(self):
        key = "AIzaSy-preview-key-pool-123456"
        store = {"id": 21, "name": "Vintage Shop", "domain": "vintage.example"}
        app.DB.save_gemini_config(api_key=key, model="gemini-2.5-flash")
        drafted = {
            "subject": "A small idea for your store",
            "body": "The extension is completely free, and setup takes less than 60 seconds.",
        }
        with (
            mock.patch.object(app.DB, "get_store", return_value=store),
            mock.patch.object(app, "generate_personalized_email_gemini_with_db", return_value=drafted) as generate,
        ):
            response, raw = self.request("/api/outreach/preview", method="POST", payload={"storeId": 21})
        self.assertEqual(response.status, 200)
        self.assertIn("The extension is completely free, and setup takes less than 60 seconds.", raw.decode("utf-8"))
        generate.assert_called_once_with(
            app.DB,
            store,
            app.DB.get_outreach_settings(),
            model_name="gemini-2.5-flash",
        )

    def test_global_gemini_test_rechecks_keys_in_cooldown_and_restores_valid_ones(self):
        first = "AIzaSy-cooldown-valid-key-123456"
        second = "AIzaSy-cooldown-limited-key-654321"
        keys = app.DB.add_gemini_api_keys([
            {"label": "Recovered key", "api_key": first},
            {"label": "Still limited key", "api_key": second},
        ])
        for item in keys:
            app.DB.record_gemini_api_key_result(
                item["id"], ok=False, error="Gemini API HTTP 429: resource exhausted", cooldown_seconds=300,
            )

        def verify(api_key, model_name):
            if api_key == second:
                return {"ok": False, "code": "verification_failed", "error": "Gemini API HTTP 429: resource exhausted"}
            return {"ok": True, "code": "verified", "model": model_name, "error": ""}

        with mock.patch.object(app, "verify_gemini_api_key", side_effect=verify) as verify_mock:
            response, raw = self.request("/api/gemini/test", method="POST", payload={"model": "gemini-2.5-flash"})
        self.assertEqual(response.status, 200)
        self.assertEqual(verify_mock.call_count, 2)
        result = json.loads(raw.decode("utf-8"))
        self.assertEqual(sum(1 for item in result["checks"] if item["check"]["ok"]), 1)
        self.assertEqual(result["gemini"]["available_key_count"], 1)
        self.assertEqual(result["gemini"]["cooling_down_count"], 1)
        self.assertEqual(result["gemini"]["keys"][0]["last_status"], "ready")
        self.assertNotIn(first, raw.decode("utf-8"))
        self.assertNotIn(second, raw.decode("utf-8"))

    def test_gemini_test_endpoint_redacts_a_provider_error_that_contains_the_key(self):
        secret = "AIzaSy-test-endpoint-secret-123456"
        with (
            mock.patch.object(app.DB, "get_gemini_api_key", return_value=""),
            mock.patch.object(app, "verify_gemini_api_key", return_value={
                "ok": False, "error": f"Invalid key: {secret}", "code": "verification_failed",
            }),
        ):
            response, raw = self.request("/api/gemini/test", method="POST", payload={"api_key": secret})
        self.assertEqual(response.status, 400)
        self.assertNotIn(secret, raw.decode("utf-8"))
        self.assertIn("[redacted]", raw.decode("utf-8"))

    def test_auto_send_reports_gemini_cooldown_reason_before_starting_a_scan(self):
        key = "AIzaSy-auto-send-cooldown-key-123456"
        saved = app.DB.add_gemini_api_keys([{"label": "Primary", "api_key": key}])[0]
        app.DB.record_gemini_api_key_result(
            saved["id"],
            ok=False,
            error="Gemini API HTTP 429: quota is not available for this model",
            cooldown_seconds=300,
        )
        response, raw = self.request("/api/hunt", method="POST", payload={
            "mode": "google-continuous",
            "dork": app.DEFAULT_GOOGLE_DORK,
            "autoSend": True,
        })
        self.assertEqual(response.status, 400)
        message = json.loads(raw.decode("utf-8"))["error"]
        self.assertIn("provider cooldown", message)
        self.assertIn("quota is not available for this model", message)
        self.assertIn("generateContent quota", message)
        self.assertNotIn("Test connection", message)

    def test_discovery_niche_is_exposed_validated_and_passed_into_scan_job(self):
        _response, raw = self.request("/api/stores")
        stores = json.loads(raw.decode("utf-8"))
        self.assertIn("Thrift & Vintage", stores["discovery_niches"])

        jobs = {}
        stop_events = {}
        launch_captured = threading.Event()
        launched = []

        def capture_launch(*args):
            launched.append(args)
            launch_captured.set()

        with (
            mock.patch.object(app, "JOBS", jobs),
            mock.patch.object(app, "STOP_EVENTS", stop_events),
            mock.patch.object(app, "_launch_hunt_job", side_effect=capture_launch),
        ):
            response, job_raw = self.request("/api/hunt", method="POST", payload={
                "mode": "google-continuous",
                "dork": app.DEFAULT_GOOGLE_DORK,
                "niche": "Thrift & Vintage",
                "query": "Lahore",
            })
            self.assertTrue(launch_captured.wait(timeout=1))
        self.assertEqual(response.status, 202)
        self.assertIn("Thrift & Vintage", launched[0][1]["niche"])
        self.assertEqual(len(jobs), 1)

        invalid_response, invalid_raw = self.request("/api/hunt", method="POST", payload={
            "mode": "google-continuous",
            "dork": app.DEFAULT_GOOGLE_DORK,
            "niche": "Unknown niche",
        })
        self.assertEqual(invalid_response.status, 400)
        self.assertIn(b"supported store niche", invalid_raw)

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

    def test_daily_schedule_requires_providers_and_accepts_a_valid_noon_time(self):
        response, raw = self.request("/api/outreach/settings", method="POST", payload={
            "daily_schedule_enabled": True,
            "daily_schedule_time": "12:00",
        })
        self.assertEqual(response.status, 400)
        self.assertIn(b"Configure Gemini", raw)

        app.DB.save_gemini_config(api_key="AIzaSy-scheduler-test-key-123456789", model="gemini-2.5-flash")
        app.DB.add_brevo_accounts([{
            "label": "Schedule sender",
            "sender_name": "Sender",
            "sender_email": "sender@example.com",
            "api_key": "xkeysib-scheduler-test-123456",
            "daily_limit": 250,
        }])
        invalid_response, _invalid_raw = self.request("/api/outreach/settings", method="POST", payload={
            "daily_schedule_enabled": True,
            "daily_schedule_time": "25:00",
        })
        self.assertEqual(invalid_response.status, 400)

        valid_response, valid_raw = self.request("/api/outreach/settings", method="POST", payload={
            "daily_schedule_enabled": True,
            "daily_schedule_time": "12:00",
        })
        self.assertEqual(valid_response.status, 200)
        self.assertTrue(json.loads(valid_raw.decode("utf-8"))["settings"]["daily_schedule_enabled"])

    def test_scheduled_run_blocks_before_discovery_if_any_enabled_sender_has_zero_credits(self):
        app.DB.save_gemini_config(api_key="AIzaSy-schedule-zero-credit-key-123456", model="gemini-2.5-flash")
        accounts = app.DB.add_brevo_accounts([
            {"label": "Funded sender", "sender_name": "A", "sender_email": "a@example.com", "api_key": "xkeysib-funded-sender-123456", "daily_limit": 250},
            {"label": "Empty sender", "sender_name": "B", "sender_email": "b@example.com", "api_key": "xkeysib-empty-sender-123456", "daily_limit": 250},
        ])
        app.DB.update_outreach_settings({"daily_schedule_enabled": True, "multi_account_auto_switch": True})

        def refresh_with_one_empty_sender(db):
            db.update_brevo_api_quota(accounts[0]["id"], credits_remaining=7, credits_type="email")
            db.update_brevo_api_quota(accounts[1]["id"], credits_remaining=0, credits_type="email")
            return {"ok": True, "results": [{"id": item["id"], "ok": True} for item in accounts]}

        jobs = {}
        stop_events = {}
        app.DAILY_SCHEDULER_STOP.clear()
        with (
            mock.patch.object(app, "JOBS", jobs),
            mock.patch.object(app, "STOP_EVENTS", stop_events),
            mock.patch.object(app, "refresh_brevo_account_quotas", side_effect=refresh_with_one_empty_sender) as refresh,
            mock.patch.object(app.threading, "Thread") as thread_type,
        ):
            app._start_daily_scheduled_hunt()

        refresh.assert_called_once_with(app.DB)
        thread_type.assert_not_called()
        self.assertEqual(jobs, {})
        settings = app.DB.get_outreach_settings()
        self.assertEqual(settings["daily_schedule_last_status"], "limit_reached")
        self.assertIn("zero API credits", settings["daily_schedule_last_message"])
        self.assertIn("not started", settings["daily_schedule_last_message"])

    def test_scheduled_run_starts_discovery_with_auto_send_after_positive_credit_preflight(self):
        app.DB.save_gemini_config(api_key="AIzaSy-schedule-positive-credit-key-123456", model="gemini-2.5-flash")
        account = app.DB.add_brevo_accounts([{
            "label": "Funded sender",
            "sender_name": "A",
            "sender_email": "a@example.com",
            "api_key": "xkeysib-funded-schedule-123456",
            "daily_limit": 250,
        }])[0]
        app.DB.update_outreach_settings({"daily_schedule_enabled": True})

        def refresh_with_credits(db):
            db.update_brevo_api_quota(account["id"], credits_remaining=7, credits_type="email")
            return {"ok": True, "results": [{"id": account["id"], "ok": True}]}

        jobs = {}
        stop_events = {}
        original_job_id = app.SCHEDULED_JOB_ID
        app.DAILY_SCHEDULER_STOP.clear()
        try:
            with (
                mock.patch.object(app, "JOBS", jobs),
                mock.patch.object(app, "STOP_EVENTS", stop_events),
                mock.patch.object(app, "refresh_brevo_account_quotas", side_effect=refresh_with_credits),
                mock.patch.object(app.threading, "Thread") as thread_type,
            ):
                app._start_daily_scheduled_hunt()
                thread_type.assert_called_once()
                thread_type.return_value.start.assert_called_once_with()
                thread_args = thread_type.call_args.kwargs["args"]
                payload = thread_args[1]
                self.assertIs(thread_type.call_args.kwargs["target"], app._launch_hunt_job)
                self.assertEqual(payload["mode"], "google-continuous")
                self.assertTrue(payload["autoSend"])
                self.assertTrue(payload["scheduled"])
                self.assertTrue(payload["requireFreshQuota"])
                self.assertEqual(len(jobs), 1)
        finally:
            app.SCHEDULED_JOB_ID = original_job_id
            app.DAILY_SCHEDULER_STOP.clear()

    def test_scheduled_job_uses_saved_leads_before_discovery_and_stops_at_quota(self):
        job_id = "scheduled-lead-test"
        lead_one = {"id": 1, "has_mixed_stock": True, "primary_email": "one@example.com", "outreach_status": ""}
        lead_two = {"id": 2, "has_mixed_stock": True, "primary_email": "two@example.com", "outreach_status": ""}
        already_sent = {"id": 3, "has_mixed_stock": True, "primary_email": "sent@example.com", "outreach_status": "sent"}
        not_mixed = {"id": 4, "has_mixed_stock": False, "primary_email": "other@example.com", "outreach_status": ""}
        stop_event = threading.Event()
        with app.JOBS_LOCK:
            app.JOBS[job_id] = {"id": job_id, "done": False, "emailsSent": 0}
        try:
            with (
                mock.patch.object(app.DB, "list_stores", return_value=[lead_one, lead_two, already_sent, not_mixed]),
                mock.patch.object(app.DB, "select_available_brevo_account", return_value=({"id": 1, "label": "Primary"}, "")),
                mock.patch.object(
                    app, "send_personalized_email_with_db",
                    side_effect=[
                        {"ok": True, "account_label": "Primary"},
                        {"ok": False, "stopped_due_to_limit": True, "status": "limit_reached", "error": "API credits exhausted"},
                    ],
                ) as send,
            ):
                should_continue = app._send_saved_scheduled_leads(job_id, stop_event)
            self.assertFalse(should_continue)
            self.assertTrue(stop_event.is_set())
            self.assertEqual(send.call_count, 2)
            for call in send.call_args_list:
                self.assertTrue(call.kwargs["require_fresh_quota"])
            with app.JOBS_LOCK:
                self.assertEqual(app.JOBS[job_id]["emailsSent"], 1)
                self.assertEqual(app.JOBS[job_id]["schedule_status"], "limit_reached")
        finally:
            with app.JOBS_LOCK:
                app.JOBS.pop(job_id, None)

    def test_scheduled_job_stops_when_the_last_successful_send_uses_the_remaining_quota(self):
        job_id = "scheduled-quota-finish-test"
        lead = {"id": 7, "has_mixed_stock": True, "primary_email": "last@example.com", "outreach_status": ""}
        stop_event = threading.Event()
        with app.JOBS_LOCK:
            app.JOBS[job_id] = {"id": job_id, "done": False, "emailsSent": 0}
        try:
            with (
                mock.patch.object(app.DB, "list_stores", return_value=[lead]),
                mock.patch.object(app.DB, "select_available_brevo_account", return_value=(None, "All sender limits exhausted.")) as select,
                mock.patch.object(app, "send_personalized_email_with_db", return_value={"ok": True, "account_label": "Primary"}) as send,
            ):
                should_continue = app._send_saved_scheduled_leads(job_id, stop_event)
            self.assertFalse(should_continue)
            self.assertTrue(stop_event.is_set())
            self.assertEqual(send.call_count, 1)
            select.assert_called_once_with(
                auto_switch=bool(app.DB.get_outreach_settings().get("multi_account_auto_switch")),
                require_fresh_quota=True,
            )
            with app.JOBS_LOCK:
                self.assertEqual(app.JOBS[job_id]["emailsSent"], 1)
                self.assertEqual(app.JOBS[job_id]["schedule_status"], "limit_reached")
                self.assertEqual(app.JOBS[job_id]["message"], "All sender limits exhausted.")
        finally:
            with app.JOBS_LOCK:
                app.JOBS.pop(job_id, None)

    def test_daily_scheduler_uses_local_wall_clock_and_skips_past_slots(self):
        now = datetime.datetime(2026, 12, 10, 11, 59, 30)
        self.assertEqual(app.next_daily_run(now, "12:00"), datetime.datetime(2026, 12, 10, 12, 0))
        after_noon = datetime.datetime(2026, 12, 10, 12, 0, 1)
        self.assertEqual(app.next_daily_run(after_noon, "12:00"), datetime.datetime(2026, 12, 11, 12, 0))


if __name__ == "__main__":
    unittest.main()
