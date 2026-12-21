"""
StockMix Hunter - CLI & Streaming NDJSON Bridge
Supports continuous Google dork hunting until SIGTERM/SIGINT, batch URLs, and curated packs.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from typing import List

from hunter_engine import (
    CURATED_NICHE_PACKS,
    DEFAULT_GOOGLE_DORK,
    DISCOVERY_NICHE_MODIFIERS,
    HunterDatabase,
    normalize_brevo_api_key,
    parse_bulk_brevo_accounts,
    run_continuous_google_hunt,
    run_hunt_batch,
    send_personalized_email_with_db,
    verify_brevo_account,
)

DEFAULT_DB_PATH = os.environ.get(
    "HUNTER_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "shopify_hunter.db"),
)


def _read_stdin_json() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockMix Hunter CLI")
    parser.add_argument(
        "--action",
        required=True,
        choices=[
            "list",
            "get-store",
            "packs",
            "hunt",
            "delete",
            "clear",
            "export-csv",
            "outreach-state",
            "outreach-settings",
            "brevo-add",
            "brevo-verify",
            "brevo-update",
            "brevo-activate",
            "brevo-reset",
            "brevo-delete",
            "send-email",
            "outbox-clear",
        ],
    )
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument(
        "--mode",
        default="google-continuous",
        choices=["google-continuous", "urls", "curated"],
    )
    parser.add_argument("--dork", default=DEFAULT_GOOGLE_DORK)
    parser.add_argument("--query", default="", help="Extra discovery terms, e.g. a location or product type")
    parser.add_argument("--niche", choices=tuple(DISCOVERY_NICHE_MODIFIERS.keys()), default="", help="Focused store category for continuous search")
    parser.add_argument("--pack", default="")
    parser.add_argument("--targets", default="", help="JSON array or newline/comma separated URLs")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-products", type=int, default=1000)
    parser.add_argument("--allow-fallback", action="store_true")
    parser.add_argument("--rescan", action="store_true")
    parser.add_argument("--id", type=int, default=0)
    parser.add_argument("--stream", action="store_true", help="Emit NDJSON progress lines")

    args = parser.parse_args(argv)
    db = HunterDatabase(args.db)

    if args.action == "list":
        stores = db.list_stores()
        print(json.dumps({
            "stores": stores,
            "packs": list(CURATED_NICHE_PACKS.keys()),
            "default_dork": DEFAULT_GOOGLE_DORK,
        }))
        return 0

    if args.action == "get-store":
        store = db.get_store(args.id)
        print(json.dumps({"store": store, "settings": db.get_outreach_settings()}))
        return 0

    if args.action == "packs":
        print(json.dumps({"packs": CURATED_NICHE_PACKS}))
        return 0

    if args.action == "delete":
        deleted = db.delete_store(args.id)
        print(json.dumps({"deleted": deleted, "id": args.id}))
        return 0

    if args.action == "clear":
        count = db.clear_stores()
        print(json.dumps({"cleared": count}))
        return 0

    if args.action == "export-csv":
        sys.stdout.write(db.export_csv_text())
        return 0

    if args.action == "outreach-state":
        print(json.dumps({
            "settings": db.get_outreach_settings(),
            "accounts": db.list_brevo_accounts(),
            "outbox": db.list_outbox(limit=200),
        }))
        return 0

    if args.action == "outreach-settings":
        patch = _read_stdin_json()
        updated = db.update_outreach_settings(patch)
        print(json.dumps({"settings": updated}))
        return 0

    if args.action == "brevo-verify":
        payload = _read_stdin_json()
        acc_id = int(payload.get("id") or args.id or 0)
        api_key = str(payload.get("api_key") or payload.get("apiKey") or "")
        sender_email = str(payload.get("sender_email") or payload.get("senderEmail") or "")
        if acc_id > 0 and not api_key.strip():
            acct = db.get_brevo_account(acc_id, include_secret=True)
            if not acct:
                print(json.dumps({"ok": False, "error": "Brevo account not found."}))
                return 0
            api_key = str(acct.get("api_key") or "")
            sender_email = sender_email or str(acct.get("sender_email") or "")
        res = verify_brevo_account(api_key, sender_email=sender_email)
        print(json.dumps(res))
        return 0

    if args.action == "brevo-add":
        payload = _read_stdin_json()
        settings = db.get_outreach_settings()
        default_limit = int(settings.get("per_account_limit") or 250)
        to_add: list = []
        if isinstance(payload.get("accounts"), list):
            to_add.extend(payload["accounts"])
        if isinstance(payload.get("bulkText"), str) and payload["bulkText"].strip():
            to_add.extend(parse_bulk_brevo_accounts(payload["bulkText"], default_limit=default_limit))
        single_key = payload.get("api_key") or payload.get("apiKey")
        single_email = payload.get("sender_email") or payload.get("senderEmail")
        if single_key and single_email:
            to_add.append({
                "label": payload.get("label") or f"Brevo ({single_email})",
                "sender_name": payload.get("sender_name") or payload.get("senderName") or settings.get("signoff_name") or "Nadeem",
                "sender_email": single_email,
                "api_key": normalize_brevo_api_key(str(single_key)),
                "daily_limit": payload.get("daily_limit") or payload.get("dailyLimit") or default_limit,
            })
        activate_first = bool(payload.get("activateFirst", False))
        added = db.add_brevo_accounts(to_add, activate_first=activate_first)
        print(json.dumps({"added": added, "accounts": db.list_brevo_accounts()}))
        return 0

    if args.action == "brevo-update":
        payload = _read_stdin_json()
        acc_id = int(payload.get("id") or args.id or 0)
        if acc_id <= 0:
            print(json.dumps({"ok": False, "error": "Invalid Brevo account ID"}))
            return 0
        raw_key = payload.get("api_key") if "api_key" in payload else payload.get("apiKey")
        if raw_key and str(raw_key).strip() and payload.get("verify", True):
            check = verify_brevo_account(
                str(raw_key),
                sender_email=str(payload.get("sender_email") or payload.get("senderEmail") or ""),
            )
            if not check.get("ok"):
                print(json.dumps({"ok": False, "verify": check, "error": check.get("error") or "Brevo verification failed"}))
                return 0
        updated = db.update_brevo_account(
            acc_id,
            label=payload.get("label"),
            sender_name=payload.get("sender_name") if "sender_name" in payload else payload.get("senderName"),
            sender_email=payload.get("sender_email") if "sender_email" in payload else payload.get("senderEmail"),
            api_key=raw_key,
        )
        print(json.dumps({"ok": bool(updated), "account": updated, "accounts": db.list_brevo_accounts()}))
        return 0

    if args.action == "brevo-activate":
        ok = db.set_active_brevo_account(args.id)
        print(json.dumps({"ok": ok, "accounts": db.list_brevo_accounts()}))
        return 0

    if args.action == "brevo-reset":
        ok = db.reset_brevo_account_count(args.id)
        print(json.dumps({"ok": ok, "accounts": db.list_brevo_accounts()}))
        return 0

    if args.action == "brevo-delete":
        ok = db.delete_brevo_account(args.id)
        print(json.dumps({"ok": ok, "accounts": db.list_brevo_accounts()}))
        return 0

    if args.action == "outbox-clear":
        cleared = db.clear_outbox()
        print(json.dumps({"cleared": cleared}))
        return 0

    if args.action == "send-email":
        payload = _read_stdin_json()
        store = payload.get("store")
        if not isinstance(store, dict):
            store_id = int(payload.get("storeId") or args.id or 0)
            store = db.get_store(store_id)
        if not store:
            print(json.dumps({"ok": False, "error": "Store not found", "status": "not_found"}))
            return 0
        res = send_personalized_email_with_db(
            db=db,
            store=store,
            recipient_email=payload.get("recipientEmail") or payload.get("recipient_email"),
            subject=payload.get("subject"),
            body=payload.get("body"),
        )
        print(json.dumps(res))
        return 0

    stop_event = threading.Event()

    def _handle_stop(signum, frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    if args.action == "hunt":
        if args.mode == "google-continuous":
            def _emit_evt(evt: dict) -> None:
                print(json.dumps(evt), flush=True)

            run_continuous_google_hunt(
                db=db,
                stop_event=stop_event,
                base_dork=args.dork,
                extra_filter=args.query,
                niche=args.niche,
                concurrency=args.concurrency,
                max_products=args.max_products,
                allow_fallback=args.allow_fallback,
                rescan_existing=args.rescan,
                on_event=_emit_evt,
            )
            if stop_event.is_set():
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(0)
            return 0

        targets: List[str] = []
        source_label = "Manual URL"
        if args.mode == "urls":
            source_label = "Manual URL"
            raw = args.targets.strip()
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        targets = [str(x).strip() for x in parsed if str(x).strip()]
                except Exception:
                    targets = []
            else:
                targets = [line.strip() for line in raw.replace(",", "\n").splitlines() if line.strip()]
        elif args.mode == "curated":
            source_label = f"Curated ({args.pack or 'All'})"
            if args.pack and args.pack in CURATED_NICHE_PACKS:
                targets = list(CURATED_NICHE_PACKS[args.pack])[: max(1, args.limit)]
            else:
                for vals in CURATED_NICHE_PACKS.values():
                    targets.extend(vals)
                targets = targets[: max(1, args.limit)]

        if args.stream:
            print(json.dumps({"event": "discovered", "total": len(targets), "targets": targets}), flush=True)

            def _emit(done: int, total: int, rec: dict) -> None:
                print(
                    json.dumps({"event": "progress", "completed": done, "total": total, "store": rec}),
                    flush=True,
                )

            results = run_hunt_batch(
                targets,
                db,
                concurrency=args.concurrency,
                max_products=args.max_products,
                discovery_source=source_label,
                stop_event=stop_event,
                on_progress=_emit,
            )
            print(json.dumps({"event": "complete", "count": len(results)}), flush=True)
        else:
            results = run_hunt_batch(
                targets,
                db,
                concurrency=args.concurrency,
                max_products=args.max_products,
                discovery_source=source_label,
                stop_event=stop_event,
            )
            print(json.dumps({"targets": targets, "results": results}))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
