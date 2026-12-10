"""
StockMix Hunter - Standalone Python Laptop Web UI & Server
Run with: python3 app.py
Zero external dependencies required (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import socketserver
import threading
import urllib.parse
import uuid
import webbrowser
from typing import Any, Dict, List

from hunter_engine import (
    CURATED_NICHE_PACKS,
    DEFAULT_GOOGLE_DORK,
    HunterDatabase,
    generate_personalized_email_gemini,
    normalize_brevo_api_key,
    normalize_gemini_api_key,
    normalize_gemini_model_name,
    parse_bulk_brevo_accounts,
    run_continuous_google_hunt,
    run_hunt_batch,
    send_personalized_email_with_db,
    verify_brevo_account,
    verify_gemini_api_key,
)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(APP_DIR, "web")
DB_PATH = os.environ.get(
    "HUNTER_DB_PATH",
    os.path.join(APP_DIR, "shopify_hunter.db"),
)

JOBS: Dict[str, Dict[str, Any]] = {}
STOP_EVENTS: Dict[str, threading.Event] = {}
JOBS_LOCK = threading.Lock()
DB = HunterDatabase(DB_PATH)

# Static UI assets live in ./web and are served by HunterRequestHandler.


def _update_job(job_id: str, **patch: Any) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(patch)


def _launch_hunt_job(job_id: str, payload: Dict[str, Any], stop_event: threading.Event) -> None:
    mode = str(payload.get("mode") or "google-continuous")
    limit = max(1, min(int(payload.get("limit") or 8), 30))
    concurrency = max(1, min(int(payload.get("concurrency") or 3), 6))
    auto_send = payload.get("autoSend") is True

    try:
        if mode == "google-continuous":
            dork = str(payload.get("dork") or DEFAULT_GOOGLE_DORK).strip()
            extra = str(payload.get("query") or "").strip()
            allow_fallback = payload.get("allowFallback") is not False
            rescan = payload.get("rescan") is True

            def _on_evt(evt: Dict[str, Any]) -> None:
                etype = evt.get("event")
                if etype == "searching":
                    _update_job(job_id, message=evt.get("message", "Searching for Shopify stores…"))
                elif etype == "google_rate_limit":
                    _update_job(job_id, message=evt.get("message", "Search provider cooldown; continuing at a respectful pace…"))
                elif etype == "store_scanned":
                    store = evt.get("store") or {}
                    _update_job(
                        job_id,
                        completed=int(evt.get("scanned") or 0),
                        message=f"Scanned {store.get('name') or store.get('domain')} · {store.get('status')}",
                    )
                elif etype == "email_sent":
                    with JOBS_LOCK:
                        if job_id in JOBS:
                            JOBS[job_id]["emailsSent"] = int(JOBS[job_id].get("emailsSent") or 0) + 1
                            JOBS[job_id]["message"] = f"Message accepted by Brevo for {evt.get('recipient_email')}"
                elif etype == "email_limit_reached":
                    _update_job(job_id, message=evt.get("message", "Sender app-side cap reached."))
                elif etype == "email_error":
                    _update_job(job_id, message=evt.get("error", "Outreach could not be sent."))
                elif etype == "idle_wait":
                    _update_job(job_id, message=evt.get("message", "Waiting for the next discovery batch…"))
                elif etype == "stopped":
                    _update_job(job_id, message=evt.get("message", "Scan stopped."))

            run_continuous_google_hunt(
                db=DB,
                stop_event=stop_event,
                base_dork=dork,
                extra_filter=extra,
                concurrency=concurrency,
                allow_fallback=allow_fallback,
                rescan_existing=rescan,
                auto_send=auto_send,
                api_key=DB.get_gemini_api_key(),
                on_event=_on_evt,
            )
        else:
            _update_job(job_id, message="Preparing storefront targets…")
            targets: List[str] = []
            source_label = "Manual URL"
            if mode == "urls":
                raw = str(payload.get("targets") or "")
                targets = [line.strip() for line in raw.replace(",", "\n").splitlines() if line.strip()]
            elif mode == "curated":
                pack = str(payload.get("pack") or "")
                source_label = f"Curated ({pack or 'All'})"
                if pack in CURATED_NICHE_PACKS:
                    targets = list(CURATED_NICHE_PACKS[pack])[:limit]
                else:
                    for values in CURATED_NICHE_PACKS.values():
                        targets.extend(values)
                    targets = targets[:limit]

            _update_job(job_id, total=len(targets), message=f"Scanning {len(targets)} storefronts…" if targets else "No targets found.")
            if targets:
                quota_halted = {"value": False}

                def _on_progress(done: int, total: int, record: Dict[str, Any]) -> None:
                    _update_job(
                        job_id,
                        completed=done,
                        total=total,
                        message=f"Scanned {record.get('name') or record.get('domain')} ({done}/{total})",
                    )
                    if auto_send and not quota_halted["value"] and record.get("has_mixed_stock") and record.get("primary_email"):
                        result = send_personalized_email_with_db(DB, record)
                        if result.get("ok"):
                            with JOBS_LOCK:
                                if job_id in JOBS:
                                    JOBS[job_id]["emailsSent"] = int(JOBS[job_id].get("emailsSent") or 0) + 1
                                    JOBS[job_id]["message"] = f"Message accepted by Brevo for {result.get('recipient_email')}"
                        elif result.get("stopped_due_to_limit"):
                            quota_halted["value"] = True
                            _update_job(job_id, message=result.get("error", "Sender app-side cap reached."))
                            if DB.get_outreach_settings().get("stop_hunt_on_quota", True):
                                stop_event.set()
                        elif result.get("status") == "suppressed":
                            _update_job(job_id, message=f"Skipped suppressed address for {record.get('domain')}")
                        elif result.get("status") in ("failed", "ai_error"):
                            _update_job(job_id, message=result.get("error", "Outreach could not be sent."))

                run_hunt_batch(
                    targets,
                    DB,
                    concurrency=concurrency,
                    max_products=1000,
                    discovery_source=source_label,
                    stop_event=stop_event,
                    on_progress=_on_progress,
                )
            if stop_event.is_set():
                _update_job(job_id, message="Scan stopped. Completed results are saved.")
            else:
                _update_job(job_id, message=f"Scan complete · {len(targets)} target(s) checked")
    except Exception as exc:
        _update_job(job_id, message=f"Scan stopped: {exc}", error=str(exc))
    finally:
        _update_job(job_id, done=True)

class HunterRequestHandler(http.server.BaseHTTPRequestHandler):
    server_version = "StockMixHunter/2.0"
    sys_version = ""
    max_request_bytes = 1_000_000

    def log_message(self, format: str, *args: Any) -> None:
        # Requests can contain sensitive provider configuration; keep the local log quiet.
        return

    def _send_bytes(self, code: int, raw: bytes, content_type: str, extra_headers: Dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'",
        )
        for header, value in (extra_headers or {}).items():
            self.send_header(header, value)
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, code: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(code, raw, "application/json; charset=utf-8")

    def _send_error_json(self, code: int, message: str) -> None:
        self._send_json(code, {"error": message})

    def _read_json(self) -> Dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_error_json(400, "Invalid Content-Length")
            return None
        if length < 0:
            self._send_error_json(400, "Invalid request body length")
            return None
        if length > self.max_request_bytes:
            self._send_error_json(413, "Request body is too large")
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_error_json(400, "Invalid JSON body")
            return None
        if not isinstance(payload, dict):
            self._send_error_json(400, "A JSON object is required")
            return None
        return payload

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/" or path in ("/app.css", "/app.js"):
            asset_name = "index.html" if path == "/" else path.lstrip("/")
            content_types = {
                "index.html": "text/html; charset=utf-8",
                "app.css": "text/css; charset=utf-8",
                "app.js": "text/javascript; charset=utf-8",
            }
            try:
                with open(os.path.join(WEB_DIR, asset_name), "rb") as asset:
                    raw = asset.read()
            except OSError:
                self._send_error_json(500, "The StockMix web assets could not be loaded")
                return
            self._send_bytes(200, raw, content_types[asset_name])
            return

        if path == "/api/stores":
            self._send_json(200, {
                "stores": DB.list_stores(),
                "packs": list(CURATED_NICHE_PACKS.keys()),
                "default_dork": DEFAULT_GOOGLE_DORK,
            })
            return

        if path == "/api/outreach/state":
            gemini_status = DB.get_gemini_status()
            gemini_status["environment_fallback"] = bool(
                os.environ.get("GEMINI_API_KEY", "").strip() and gemini_status.get("source") == "app settings"
            )
            safe_outbox = [
                {key: value for key, value in item.items() if key != "body"}
                for item in DB.list_outbox(limit=50)
            ]
            self._send_json(200, {
                "settings": DB.get_outreach_settings(),
                "accounts": DB.list_brevo_accounts(),
                "outbox": safe_outbox,
                "suppressed": DB.list_suppressed_emails(),
                "gemini": gemini_status,
                "geminiConfigured": bool(gemini_status.get("configured")),
            })
            return

        if path == "/api/suppression":
            self._send_json(200, {"suppressed": DB.list_suppressed_emails()})
            return

        if path.startswith("/api/hunt/"):
            job_id = path[len("/api/hunt/"):]
            with JOBS_LOCK:
                job = dict(JOBS.get(job_id) or {})
            if not job:
                self._send_error_json(404, "Job not found")
                return
            self._send_json(200, job)
            return

        if path == "/api/export/csv":
            csv_bytes = DB.export_csv_text().encode("utf-8-sig")
            self._send_bytes(200, csv_bytes, "text/csv; charset=utf-8", {
                "Content-Disposition": 'attachment; filename="shopify_stockmix_leads.csv"',
            })
            return

        if path == "/api/export/json":
            json_bytes = json.dumps(DB.list_stores(), ensure_ascii=False, indent=2).encode("utf-8")
            self._send_bytes(200, json_bytes, "application/json; charset=utf-8", {
                "Content-Disposition": 'attachment; filename="shopify_stockmix_leads.json"',
            })
            return

        self._send_error_json(404, "Not found")

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        payload = self._read_json()
        if payload is None:
            return

        if path == "/api/stores/clear":
            self._send_json(200, {"cleared": DB.clear_stores()})
            return

        if path == "/api/outreach/settings":
            try:
                updated = DB.update_outreach_settings(payload)
            except (TypeError, ValueError) as exc:
                self._send_error_json(400, str(exc))
                return
            self._send_json(200, {"settings": updated})
            return

        if path == "/api/outreach/clear":
            self._send_json(200, {"cleared": DB.clear_outbox()})
            return

        if path == "/api/gemini/test":
            raw_key = str(payload.get("api_key") or payload.get("apiKey") or "")
            api_key = normalize_gemini_api_key(raw_key) if raw_key.strip() else DB.get_gemini_api_key()
            try:
                model = normalize_gemini_model_name(str(payload.get("model") or DB.get_gemini_status()["model"]))
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            check = verify_gemini_api_key(api_key, model_name=model)
            self._send_json(200 if check.get("ok") else 400, check)
            return

        if path == "/api/gemini/config":
            clear_key = payload.get("clear") is True
            raw_key = str(payload.get("api_key") or payload.get("apiKey") or "")
            try:
                model = normalize_gemini_model_name(str(payload.get("model") or DB.get_gemini_status()["model"]))
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            if clear_key:
                try:
                    status = DB.save_gemini_config(model=model, clear=True)
                except (TypeError, ValueError) as exc:
                    self._send_error_json(400, str(exc))
                    return
            else:
                candidate_key = normalize_gemini_api_key(raw_key) if raw_key.strip() else DB.get_gemini_api_key()
                if not candidate_key:
                    self._send_error_json(400, "Add a Gemini API key or configure GEMINI_API_KEY before saving.")
                    return
                check = verify_gemini_api_key(candidate_key, model_name=model)
                if not check.get("ok"):
                    self._send_json(400, check)
                    return
                try:
                    status = DB.save_gemini_config(api_key=raw_key if raw_key.strip() else None, model=model)
                except (TypeError, ValueError) as exc:
                    self._send_error_json(400, str(exc))
                    return
            status["environment_fallback"] = bool(
                os.environ.get("GEMINI_API_KEY", "").strip() and status.get("source") == "app settings"
            )
            self._send_json(200, {"gemini": status})
            return

        if path == "/api/suppression":
            try:
                entry = DB.suppress_email(str(payload.get("email") or ""), str(payload.get("reason") or ""))
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            self._send_json(200, {"entry": entry, "suppressed": DB.list_suppressed_emails()})
            return

        if path == "/api/brevo/verify":
            raw_id = payload.get("id")
            api_key = normalize_brevo_api_key(str(payload.get("api_key") or payload.get("apiKey") or ""))
            sender_email = str(payload.get("sender_email") or payload.get("senderEmail") or "").strip()
            if raw_id is not None and not api_key:
                try:
                    existing = DB.get_brevo_account(int(raw_id), include_secret=True)
                except (ValueError, TypeError):
                    existing = None
                if not existing:
                    self._send_error_json(404, "Brevo account not found")
                    return
                api_key = normalize_brevo_api_key(str(existing.get("api_key") or ""))
                sender_email = sender_email or str(existing.get("sender_email") or "")
            check = verify_brevo_account(api_key, sender_email=sender_email)
            self._send_json(200 if check.get("ok") else 400, check)
            return

        if path == "/api/brevo/accounts":
            settings = DB.get_outreach_settings()
            default_limit = int(settings.get("per_account_limit") or 250)
            to_add: List[Dict[str, Any]] = []
            warning_msg = ""
            activate_first = False
            if isinstance(payload.get("accounts"), list):
                to_add.extend(payload["accounts"])
            if isinstance(payload.get("bulkText"), str) and payload["bulkText"].strip():
                to_add.extend(parse_bulk_brevo_accounts(payload["bulkText"], default_limit=default_limit))
            single_key = normalize_brevo_api_key(str(payload.get("api_key") or payload.get("apiKey") or ""))
            single_email = str(payload.get("sender_email") or payload.get("senderEmail") or "").strip()
            if single_key and single_email:
                if not to_add and payload.get("skipVerify") is not True:
                    check = verify_brevo_account(single_key, sender_email=single_email)
                    if not check.get("ok"):
                        self._send_json(400, {"error": check.get("error") or "Invalid Brevo API key.", "code": check.get("code")})
                        return
                    warning_msg = str(check.get("warning") or "")
                    activate_first = True
                to_add.append({
                    "label": payload.get("label") or f"Brevo ({single_email})",
                    "sender_name": payload.get("sender_name") or payload.get("senderName") or settings.get("signoff_name") or "",
                    "sender_email": single_email,
                    "api_key": single_key,
                    "daily_limit": payload.get("daily_limit") or payload.get("dailyLimit") or default_limit,
                })
            added = DB.add_brevo_accounts(to_add, activate_first=activate_first)
            if not added:
                self._send_error_json(400, "No valid Brevo credentials found. Check the sender email and API key.")
                return
            self._send_json(200, {"added": added, "accounts": DB.list_brevo_accounts(), "warning": warning_msg})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/update"):
            raw_id = path[len("/api/brevo/accounts/"):-len("/update")]
            try:
                account_id = int(raw_id)
            except ValueError:
                self._send_error_json(400, "Invalid Brevo account ID")
                return
            existing = DB.get_brevo_account(account_id, include_secret=True)
            if not existing:
                self._send_error_json(404, "Brevo account not found")
                return
            raw_key = str(payload.get("api_key") or payload.get("apiKey") or "")
            new_key = normalize_brevo_api_key(raw_key) if raw_key.strip() else str(existing.get("api_key") or "")
            new_email = str(payload.get("sender_email") or payload.get("senderEmail") or existing.get("sender_email") or "").strip()
            new_name = payload.get("sender_name") if payload.get("sender_name") is not None else payload.get("senderName")
            check = verify_brevo_account(new_key, sender_email=new_email)
            if not check.get("ok"):
                self._send_json(400, {"error": check.get("error") or "Invalid Brevo API key.", "code": check.get("code")})
                return
            try:
                updated = DB.update_brevo_account(
                    account_id,
                    label=payload.get("label"),
                    sender_name=new_name,
                    sender_email=new_email,
                    api_key=new_key if raw_key.strip() else None,
                )
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            DB.set_active_brevo_account(account_id)
            self._send_json(200, {"ok": True, "account": updated, "accounts": DB.list_brevo_accounts(), "verification": check})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/activate"):
            raw_id = path[len("/api/brevo/accounts/"):-len("/activate")]
            try:
                ok = DB.set_active_brevo_account(int(raw_id))
            except ValueError:
                ok = False
            self._send_json(200 if ok else 404, {"ok": ok, "accounts": DB.list_brevo_accounts()})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/reset"):
            raw_id = path[len("/api/brevo/accounts/"):-len("/reset")]
            try:
                ok = DB.reset_brevo_account_count(int(raw_id))
            except ValueError:
                ok = False
            self._send_json(200 if ok else 404, {"ok": ok, "accounts": DB.list_brevo_accounts()})
            return

        if path == "/api/outreach/preview":
            try:
                store_id = int(payload.get("storeId") or 0)
            except (TypeError, ValueError):
                self._send_error_json(400, "Invalid store ID")
                return
            store = DB.get_store(store_id)
            if not store:
                self._send_error_json(404, "Store not found")
                return
            api_key = DB.get_gemini_api_key()
            if not api_key:
                self._send_error_json(400, "Gemini is not configured. Add a key in Settings → AI writing or set GEMINI_API_KEY.")
                return
            try:
                result = generate_personalized_email_gemini(
                    store,
                    DB.get_outreach_settings(),
                    api_key=api_key,
                    model_name=DB.get_gemini_status()["model"],
                )
                self._send_json(200, result)
            except Exception as exc:
                self._send_error_json(502, str(exc))
            return

        if path == "/api/outreach/send":
            if payload.get("reviewed") is not True:
                self._send_json(400, {"ok": False, "error": "Review the recipient and message before sending."})
                return
            try:
                store_id = int(payload.get("storeId") or 0)
            except (TypeError, ValueError):
                self._send_json(400, {"ok": False, "error": "Invalid store ID"})
                return
            store = DB.get_store(store_id)
            if not store:
                self._send_json(404, {"ok": False, "error": "Store not found"})
                return
            result = send_personalized_email_with_db(
                DB,
                store,
                recipient_email=payload.get("recipientEmail"),
                subject=payload.get("subject"),
                body=payload.get("body"),
            )
            code = 200 if result.get("ok") else (429 if result.get("stopped_due_to_limit") else 400)
            self._send_json(code, result)
            return

        if path.startswith("/api/hunt/") and path.endswith("/stop"):
            job_id = path[len("/api/hunt/"):-len("/stop")]
            with JOBS_LOCK:
                stop_event = STOP_EVENTS.get(job_id)
                job = JOBS.get(job_id)
                if stop_event and job and not job.get("done"):
                    stop_event.set()
                    job["message"] = "Stopping scan cleanly…"
            self._send_json(200, {"stopping": bool(stop_event), "job_id": job_id})
            return

        if path == "/api/hunt":
            mode = str(payload.get("mode") or "google-continuous")
            if mode not in ("google-continuous", "urls", "curated"):
                self._send_error_json(400, "Choose a supported discovery mode.")
                return
            if "autoSend" in payload and not isinstance(payload.get("autoSend"), bool):
                self._send_error_json(400, "autoSend must be a boolean")
                return
            auto_send = payload.get("autoSend") is True
            if mode == "urls":
                targets_text = str(payload.get("targets") or "").strip()
                if not targets_text:
                    self._send_error_json(400, "Enter at least one store domain or URL.")
                    return
                targets = [line.strip() for line in targets_text.replace(",", "\n").splitlines() if line.strip()]
                if len(targets) > 200:
                    self._send_error_json(400, "Scan up to 200 storefronts per batch.")
                    return
            if mode == "google-continuous" and not str(payload.get("dork") or "").strip():
                self._send_error_json(400, "Enter a search query before starting.")
                return
            if mode == "google-continuous" and len(str(payload.get("dork") or "")) > 500:
                self._send_error_json(400, "Search query must be 500 characters or fewer.")
                return
            if auto_send:
                if not DB.get_gemini_api_key():
                    self._send_error_json(400, "Configure Gemini in Settings before enabling automatic outreach.")
                    return
                if not DB.list_brevo_accounts():
                    self._send_error_json(400, "Add a verified Brevo sender in Settings before enabling automatic outreach.")
                    return
            try:
                concurrency = max(1, min(int(payload.get("concurrency") or 3), 6))
                limit = max(1, min(int(payload.get("limit") or 8), 30))
            except (TypeError, ValueError):
                self._send_error_json(400, "Workers and store limits must be whole numbers.")
                return
            payload["mode"] = mode
            payload["concurrency"] = concurrency
            payload["limit"] = limit
            payload["autoSend"] = auto_send

            job_id = str(uuid.uuid4())
            stop_event = threading.Event()
            with JOBS_LOCK:
                for old_id, old_event in STOP_EVENTS.items():
                    if not JOBS.get(old_id, {}).get("done", True):
                        old_event.set()
                        JOBS[old_id]["message"] = "Superseded by a new scan…"
                JOBS[job_id] = {
                    "id": job_id,
                    "done": False,
                    "completed": 0,
                    "total": 0,
                    "emailsSent": 0,
                    "message": "Starting scan…",
                }
                STOP_EVENTS[job_id] = stop_event
            threading.Thread(target=_launch_hunt_job, args=(job_id, payload, stop_event), daemon=True).start()
            self._send_json(202, {"job_id": job_id})
            return

        self._send_error_json(404, "Not found")

    def do_DELETE(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/stores/"):
            raw_id = path.split("/api/stores/", 1)[1]
            try:
                store_id = int(raw_id)
            except ValueError:
                self._send_error_json(400, "Invalid store ID")
                return
            deleted = DB.delete_store(store_id)
            self._send_json(200, {"deleted": deleted})
            return
        if path.startswith("/api/brevo/accounts/"):
            raw_id = path.split("/api/brevo/accounts/", 1)[1]
            try:
                account_id = int(raw_id)
            except ValueError:
                self._send_error_json(400, "Invalid Brevo account ID")
                return
            self._send_json(200, {"ok": DB.delete_brevo_account(account_id), "accounts": DB.list_brevo_accounts()})
            return
        if path.startswith("/api/suppression/"):
            email = urllib.parse.unquote(path.split("/api/suppression/", 1)[1])
            self._send_json(200, {"removed": DB.unsuppress_email(email)})
            return
        self._send_error_json(404, "Not found")

class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser(description="StockMix Hunter local web app")
    parser.add_argument("--host", default="127.0.0.1", help="Use 127.0.0.1 for a private desktop session")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    server = ReusableTCPServer((args.host, args.port), HunterRequestHandler)
    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{display_host}:{args.port}"
    print(f"StockMix Hunter running at {url}")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down StockMix Hunter...")
        server.shutdown()
    finally:
        server.server_close()

if __name__ == "__main__":
    main()
