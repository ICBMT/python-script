import datetime
import os
import sqlite3
import tempfile
import threading
import unittest

from hunter_engine import (
    ALL_TYPE_FALLBACK_POOL,
    DISCOVERY_NICHE_MATCH_TERMS,
    DISCOVERY_NICHE_MODIFIERS,
    GoogleRateLimitController,
    HunterDatabase,
    StoreScanResult,
    _alternate_store_urls,
    _search_via_gemini_grounding,
    build_discovery_modifiers,
    _fetch_via_curl,
    analyze_collections_html,
    analyze_products_catalog,
    classify_store_scale,
    detect_shopify_markers,
    discover_commoncrawl_shopify_hosts,
    extract_addresses_from_html,
    extract_emails_from_text,
    extract_phones_from_text,
    extract_socials_from_html,
    extract_title_from_html,
    generate_personalized_email_gemini,
    generate_personalized_email_gemini_with_db,
    google_search_dork,
    is_safe_public_url,
    normalize_brevo_api_key,
    normalize_store_url,
    normalize_gemini_api_key,
    verify_gemini_api_key,
    send_brevo_email,
    parse_bulk_brevo_accounts,
    parse_google_search_html,
    refresh_brevo_account_quotas,
    parse_retry_after,
    run_continuous_google_hunt,
    scan_shopify_store,
    send_personalized_email_with_db,
    store_matches_discovery_niche,
    verify_brevo_account,
)


class HunterEngineTests(unittest.TestCase):
    def test_url_normalization_and_ssrf_protection(self):
        self.assertEqual(normalize_store_url("kotn.com"), "https://kotn.com")
        self.assertEqual(normalize_store_url("http://shop.example.org/products"), "http://shop.example.org")
        self.assertIsNone(normalize_store_url("javascript:alert(1)"))
        self.assertIsNone(normalize_store_url("http://localhost:3000"))

        safe_local, _ = is_safe_public_url("http://127.0.0.1/admin", resolve_dns=False)
        self.assertFalse(safe_local)

        safe_meta, _ = is_safe_public_url("http://169.254.169.254/latest/meta-data", resolve_dns=False)
        self.assertFalse(safe_meta)

        safe_priv, _ = is_safe_public_url("http://192.168.1.50", resolve_dns=False)
        self.assertFalse(safe_priv)

        safe_pub, _ = is_safe_public_url("https://8.8.8.8", resolve_dns=False)
        self.assertTrue(safe_pub)

        self.assertEqual(
            _alternate_store_urls("https://indieshop.com"),
            ["https://www.indieshop.com", "http://indieshop.com", "http://www.indieshop.com"],
        )
        self.assertEqual(
            _alternate_store_urls("https://www.indieshop.com"),
            ["https://indieshop.com", "http://www.indieshop.com"],
        )
        self.assertEqual(
            _alternate_store_urls("https://indieshop.myshopify.com"),
            ["http://indieshop.myshopify.com"],
        )

        with self.assertRaises(ValueError):
            _fetch_via_curl("http://127.0.0.1/admin", timeout=2)

    def test_discovery_niche_rotates_thrift_vintage_and_combines_extra_terms(self):
        modifiers = build_discovery_modifiers(niche="Thrift & Vintage")
        self.assertGreaterEqual(len(modifiers), 8)
        self.assertTrue(any("thrift store" in term for term in modifiers))
        self.assertTrue(any("vintage clothing" in term for term in modifiers))
        self.assertTrue(any("consignment clothing" in term for term in modifiers))
        focused = build_discovery_modifiers("Lahore", "Thrift & Vintage")
        self.assertTrue(all("Lahore" in term for term in focused))
        self.assertEqual(build_discovery_modifiers("coffee"), ["coffee"])

    def test_each_discovery_category_has_an_explicit_final_relevance_gate(self):
        self.assertEqual(set(DISCOVERY_NICHE_MATCH_TERMS), set(DISCOVERY_NICHE_MODIFIERS))
        neutral_store = {
            "name": "Everyday Essentials",
            "domain": "everyday.example",
            "url": "https://everyday.example",
            "_niche_text": "A collection of simple favorites for daily living.",
        }
        for niche, terms in DISCOVERY_NICHE_MATCH_TERMS.items():
            with self.subTest(niche=niche):
                self.assertTrue(store_matches_discovery_niche({
                    **neutral_store,
                    "_niche_text": f"Curated products for {terms[0]} customers.",
                }, niche))
                self.assertFalse(store_matches_discovery_niche(neutral_store, niche))
        self.assertTrue(store_matches_discovery_niche(neutral_store, ""))

    def test_selected_niche_rejects_unrelated_shop_before_inventory_and_contact_scan(self):
        import json
        from unittest import mock

        calls = []

        def fake_fetch(url, **_kwargs):
            calls.append(url)
            if url.endswith("/meta.json"):
                return 200, url, json.dumps({"name": "Everyday Apparel", "description": "Modern outerwear and denim"})
            if url == "https://everyday.example":
                return 200, url, '<script src="https://cdn.shopify.com/theme.js"></script><h1>Everyday Apparel</h1>'
            if url.startswith("https://everyday.example/collections/all/products.json") or url.startswith("https://everyday.example/products.json"):
                return 200, url, json.dumps({"products": [{"title": "Leather Jacket", "product_type": "Outerwear", "tags": ["clothing"]}]})
            raise RuntimeError("No relevance evidence available")

        with (
            mock.patch("hunter_engine.is_safe_public_url", return_value=(True, "")),
            mock.patch("hunter_engine.fetch_url", side_effect=fake_fetch),
        ):
            result = scan_shopify_store(
                "https://everyday.example",
                discovery_source="CommonCrawl Index",
                niche="Coffee & Specialty Food",
            )

        self.assertEqual(result.status, "Skipped · outside selected niche")
        self.assertIn("Coffee & Specialty Food", result.error_message)
        self.assertTrue(any("/collections/all/products.json?" in url for url in calls))
        self.assertFalse(any("/contact" in url or "/policies/" in url or "/products/" in url for url in calls))

    def test_continuous_hunt_filters_google_results_to_the_selected_niche(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "google-niche.db"))
            stop_event = threading.Event()
            events = []
            scan_args = []

            def fake_scan(target, max_products=1000, timeout=12, discovery_source="", niche=""):
                scan_args.append((target, niche))
                is_coffee = "coffee" in target
                return StoreScanResult(
                    domain=target.replace("https://", ""),
                    name="Coffee Roasters" if is_coffee else "Everyday Apparel",
                    url=target,
                    is_shopify=True,
                    status="Mixed Stock Match",
                    discovery_source=discovery_source,
                )

            def on_event(event):
                events.append(event)
                processed = sum(item.get("event") in ("store_scanned", "store_skipped") for item in events)
                if processed >= 2:
                    stop_event.set()

            with (
                mock.patch("hunter_engine.google_search_dork", return_value={
                    "urls": ["https://coffee.example", "https://apparel.example"],
                    "source": "Google Search",
                    "rate_limited": False,
                    "cooldown_remaining": 0,
                    "error": "",
                }),
                mock.patch("hunter_engine.scan_shopify_store", side_effect=fake_scan),
            ):
                scanned = run_continuous_google_hunt(
                    db=db,
                    stop_event=stop_event,
                    concurrency=1,
                    allow_fallback=False,
                    niche="Coffee & Specialty Food",
                    on_event=on_event,
                )

            self.assertEqual(scanned, 2)
            self.assertEqual(len(scan_args), 2)
            self.assertTrue(all(item[1] == "Coffee & Specialty Food" for item in scan_args))
            saved = db.list_stores()
            self.assertEqual([item["domain"] for item in saved], ["coffee.example"])
            skipped = next(event for event in events if event.get("event") == "store_skipped")
            self.assertIn("Coffee & Specialty Food", skipped["message"])

    def test_trailing_slash_product_anchors_and_http_429_reachability(self):
        import urllib.error
        from unittest import mock

        slash_html = """
        <ul class="grid">
          <li class="grid__item"><a href="/products/sheet-one/">Sheet One</a><span>$99</span></li>
          <li class="grid__item"><span class="badge">Sold out</span><a href="/products/sheet-two/">Sheet Two</a></li>
          <li class="grid__item"><a href="/products/sheet-three/?variant=1">Sheet Three</a><span>Add to cart</span></li>
        </ul>
        """
        res = analyze_collections_html(slash_html, "https://www.bollandbranch.com")
        self.assertTrue(res["detected"])
        self.assertTrue(res["has_mixed_stock"])
        self.assertEqual(res["orderable_count"], 2)
        self.assertEqual(res["zero_stock_count"], 1)

        with mock.patch("hunter_engine.is_safe_public_url", return_value=(True, "")), mock.patch(
            "hunter_engine.fetch_url",
            side_effect=urllib.error.HTTPError("https://ratelimited.example", 429, "Too Many Requests", {}, None),
        ):
            r429 = scan_shopify_store("https://ratelimited.example", timeout=3)
            self.assertEqual(r429.status, "Rate-Limited (HTTP 429)")

        with mock.patch("hunter_engine.is_safe_public_url", return_value=(True, "")), mock.patch(
            "hunter_engine.fetch_url",
            side_effect=Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
        ):
            rss = scan_shopify_store("https://badcert.example", timeout=3)
            self.assertEqual(rss.status, "SSL Certificate Error")

    def test_parse_google_search_html_and_captcha_detection(self):
        serp_html = """
        <html><body>
          <a href="/url?q=https://indieceramic.myshopify.com/collections/all&sa=U">Indie Ceramic</a>
          <a href="https://smallroastery.com/collections/all">Small Roastery</a>
          <a href="/url?q=https://support.google.com/websearch">Google Help</a>
        </body></html>
        """
        urls, blocked = parse_google_search_html(serp_html)
        self.assertFalse(blocked)
        self.assertIn("https://indieceramic.myshopify.com", urls)
        self.assertIn("https://smallroastery.com", urls)
        self.assertNotIn("https://support.google.com", urls)

        captcha_html = "<html><body>Our systems have detected unusual traffic from your computer network. /sorry/index</body></html>"
        urls_c, blocked_c = parse_google_search_html(captcha_html)
        self.assertTrue(blocked_c)
        self.assertEqual(urls_c, [])

    def test_analyze_products_catalog_and_collections_fallback(self):
        products = [
            {
                "title": "Ceramic Dripper",
                "handle": "ceramic-dripper",
                "variants": [{"available": True, "price": "35.00"}],
            },
            {
                "title": "Limited Brass Kettle",
                "handle": "limited-brass-kettle",
                "variants": [
                    {"available": False, "price": "195.00"},
                    {"available": False, "price": "205.00"},
                ],
            },
            {
                "title": "Pour Over Carafe",
                "handle": "pour-over-carafe",
                "variants": [
                    {"available": True, "price": "45.00"},
                    {"available": False, "price": "50.00"},
                ],
            },
        ]
        metrics = analyze_products_catalog(products, "https://samplecoffee.com")
        self.assertTrue(metrics["has_mixed_stock"])
        self.assertEqual(metrics["total_products"], 3)
        self.assertEqual(metrics["orderable_count"], 2)
        self.assertEqual(metrics["zero_stock_count"], 1)
        self.assertEqual(classify_store_scale(3), "Small / Indie")
        self.assertEqual(classify_store_scale(90), "Mid-Size")
        self.assertEqual(classify_store_scale(220), "Large Catalog")

        coll_html = """
        <div class="grid">
          <a href="/products/mug-one">Mug One</a><span>Add to cart</span>
          <a href="/products/mug-two">Mug Two</a><span>Sold out</span>
          <a href="/products/mug-three">Mug Three</a><span>Add to cart</span>
        </div>
        """
        coll_res = analyze_collections_html(coll_html, "https://indieshop.com")
        self.assertTrue(coll_res["detected"])
        self.assertTrue(coll_res["has_mixed_stock"])
        self.assertEqual(coll_res["zero_stock_count"], 1)
        self.assertEqual(coll_res["orderable_count"], 2)
        self.assertEqual(coll_res["in_between_zero_count"], 1)
        self.assertEqual(coll_res["interleaved_transitions"], 2)

        # Ensure localization JSON inside <script> tags does not trigger false OOS
        noisy_script_html = """
        <html>
          <script>window.themeStrings = {"soldOut": "Sold out", "unavailable": "Out of stock"};</script>
          <div class="grid">
            <a href="/products/item-a">Item A</a><span>Add to cart</span>
            <a href="/products/item-b">Item B</a><span>Add to cart</span>
          </div>
        </html>
        """
        noisy_res = analyze_collections_html(noisy_script_html, "https://cleanshop.com")
        self.assertTrue(noisy_res["detected"])
        self.assertFalse(noisy_res["has_mixed_stock"])
        self.assertEqual(noisy_res["zero_stock_count"], 0)
        self.assertEqual(noisy_res["orderable_count"], 2)

        card_wrapped_html = """
        <ul class="product-grid">
          <li class="grid__item">
            <div class="card-wrapper">
              <a href="/products/item-one"><img></a>
              <a href="/products/item-one">Item One</a><span>$20</span>
            </div>
          </li>
          <li class="grid__item">
            <div class="card-wrapper">
              <span class="badge">Sold out</span>
              <a href="/products/item-two">Item Two</a><span>$35</span>
            </div>
          </li>
          <li class="grid__item">
            <div class="card-wrapper">
              <a href="/products/item-three">Item Three</a><span>Add to cart</span>
            </div>
          </li>
        </ul>
        """
        card_res = analyze_collections_html(card_wrapped_html, "https://dawnshop.com")
        self.assertTrue(card_res["has_mixed_stock"])
        self.assertEqual(card_res["orderable_count"], 2)
        self.assertEqual(card_res["zero_stock_count"], 1)
        self.assertEqual(card_res["in_between_zero_count"], 1)
        self.assertEqual(card_res["interleaved_transitions"], 2)

        # Distinguish strictly grouped-at-end vs in-between 0-stock + .js cents + inventory fallback
        grouped_products = [
            {"title": "Alpha", "handle": "alpha", "variants": [{"available": True, "price": 2500}]},
            {"title": "Beta", "handle": "beta", "variants": [{"available": True, "price": "30.00"}]},
            {
                "title": "Gamma",
                "handle": "gamma",
                "price_min": 4250,
                "variants": [
                    {"inventory_management": "shopify", "inventory_policy": "deny", "inventory_quantity": 0, "price": 4250}
                ],
            },
        ]
        grouped_metrics = analyze_products_catalog(grouped_products, "https://groupedshop.com")
        self.assertTrue(grouped_metrics["has_mixed_stock"])
        self.assertEqual(grouped_metrics["in_between_zero_count"], 0)
        self.assertEqual(grouped_metrics["interleaved_transitions"], 1)
        self.assertEqual(grouped_metrics["zero_stock_samples"][0]["price"], "42.50")

        interleaved_products = [
            {"title": "First", "handle": "first", "variants": [{"available": True, "price": "20.00"}]},
            {"title": "Middle OOS", "handle": "middle-oos", "variants": [{"available": False, "price": 1995}]},
            {"title": "Last", "handle": "last", "variants": [{"available": True, "price": "25.00"}]},
        ]
        interleaved_metrics = analyze_products_catalog(interleaved_products, "https://interleavedshop.com")
        self.assertTrue(interleaved_metrics["has_mixed_stock"])
        self.assertEqual(interleaved_metrics["in_between_zero_count"], 1)
        self.assertEqual(interleaved_metrics["interleaved_transitions"], 2)

    def test_contact_extraction_and_filtering(self):
        sample_html = """
        <html>
          <head>
            <title>Northwind Roasters | Specialty Coffee</title>
            <script type="application/ld+json">
              {"@type": "PostalAddress", "streetAddress": "742 Evergreen Way", "addressLocality": "Portland", "addressRegion": "OR", "postalCode": "97205"}
            </script>
          </head>
          <body>
            <script src="https://cdn.shopify.com/s/files/theme.js"></script>
            <img src="hero@2x.png" />
            <a href="mailto:hello@northwindroasters.com">Email us</a>
            <p>Privacy inquiries: privacy@northwindroasters.com, noreply@northwindroasters.com, error@sentry.io, sales@northwindroasters.com.If</p>
            <a href="tel:+1 (503) 555-0192">Call</a>
            <a href="https://www.instagram.com/northwindroasters">IG</a>
            <a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ">Video</a>
            <a href="https://www.facebook.com/sharer/sharer.php?u=test">Share</a>
          </body>
        </html>
        """
        self.assertTrue(detect_shopify_markers(sample_html))
        self.assertEqual(extract_title_from_html(sample_html), "Northwind Roasters")

        emails = extract_emails_from_text(sample_html, "northwindroasters.com")
        self.assertEqual(emails[0], "hello@northwindroasters.com")
        self.assertIn("privacy@northwindroasters.com", emails)
        self.assertIn("sales@northwindroasters.com", emails)
        self.assertNotIn("sales@northwindroasters.com.if", emails)
        self.assertNotIn("error@sentry.io", emails)
        self.assertNotIn("noreply@northwindroasters.com", emails)

        phones = extract_phones_from_text(sample_html)
        self.assertEqual(phones, ["+1 (503) 555-0192"])

        socials = extract_socials_from_html(sample_html)
        self.assertEqual(socials.get("instagram"), "https://instagram.com/northwindroasters")
        self.assertNotIn("facebook", socials)
        self.assertNotIn("youtube", socials)

        addrs = extract_addresses_from_html(sample_html)
        self.assertEqual(addrs, ["742 Evergreen Way, Portland, OR, 97205"])

    def test_sqlite_database_roundtrip_and_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "test.db"))
            rec = StoreScanResult(
                domain="northwindroasters.com",
                name="Northwind Roasters",
                url="https://northwindroasters.com",
                is_shopify=True,
                status="Mixed Stock Match",
                has_mixed_stock=True,
                store_scale="Small / Indie",
                discovery_source="Google Search",
                detection_method="Collections JSON (12 SKUs)",
                total_products=12,
                orderable_count=9,
                zero_stock_count=3,
                in_between_zero_count=2,
                interleaved_transitions=4,
                mix_ratio=25.0,
                primary_email="hello@northwindroasters.com",
                all_emails=["hello@northwindroasters.com", "wholesale@northwindroasters.com"],
                phones=["+1 503-555-0192"],
                socials={"instagram": "https://instagram.com/northwindroasters"},
                addresses=["742 Evergreen Way, Portland, OR, 97205"],
            )
            store_id = db.upsert_store(rec)
            self.assertGreater(store_id, 0)

            rows = db.list_stores()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["primary_email"], "hello@northwindroasters.com")
            self.assertEqual(rows[0]["store_scale"], "Small / Indie")
            self.assertEqual(rows[0]["discovery_source"], "Google Search")
            self.assertEqual(rows[0]["detection_method"], "Collections JSON (12 SKUs)")
            self.assertEqual(rows[0]["in_between_zero_count"], 2)
            self.assertTrue(rows[0]["has_mixed_stock"])

            csv_out = db.export_csv_text()
            self.assertIn("Northwind Roasters", csv_out)
            self.assertIn("Collections JSON (12 SKUs)", csv_out)

            self.assertTrue(db.delete_store(store_id))
            self.assertEqual(len(db.list_stores()), 0)

    def test_google_429_rate_limiter_and_retry_after(self):
        self.assertEqual(parse_retry_after("120"), 120.0)
        self.assertEqual(parse_retry_after("2000"), 900.0)
        self.assertEqual(parse_retry_after("invalid"), 0.0)
        self.assertEqual(parse_retry_after(None), 0.0)

        now = [1000.0]
        limiter = GoogleRateLimitController(min_interval_sec=0.0, jitter_sec=0.0, clock=lambda: now[0])
        self.assertEqual(limiter.in_cooldown(), (False, 0))

        wait_1 = limiter.record_429()
        self.assertGreaterEqual(wait_1, 38.0)
        self.assertEqual(limiter.consecutive_429, 1)
        in_cd, rem = limiter.in_cooldown()
        self.assertTrue(in_cd)
        self.assertGreater(rem, 0)

        # google_search_dork must short-circuit without network call while in cooldown
        dork_res = google_search_dork(rate_limiter=limiter)
        self.assertTrue(dork_res["rate_limited"])
        self.assertEqual(dork_res["urls"], [])
        self.assertGreater(dork_res["cooldown_remaining"], 0)

        # Retry-After larger than backoff overrides ladder
        wait_2 = limiter.record_429("360")
        self.assertGreaterEqual(wait_2, 360.0)

        # Cooldown expires cleanly once clock advances, and success resets streak
        now[0] += wait_2 + 5.0
        self.assertEqual(limiter.in_cooldown(), (False, 0))
        limiter.record_success()
        self.assertEqual(limiter.consecutive_429, 0)

    def test_daily_schedule_defaults_off_and_validates_local_time(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "schedule.db"))
            settings = db.get_outreach_settings()
            self.assertFalse(settings["daily_schedule_enabled"])
            self.assertEqual(settings["daily_schedule_time"], "12:00")
            saved = db.update_outreach_settings({"daily_schedule_enabled": True, "daily_schedule_time": "13:45"})
            self.assertTrue(saved["daily_schedule_enabled"])
            self.assertEqual(saved["daily_schedule_time"], "13:45")
            with self.assertRaises(ValueError):
                db.update_outreach_settings({"daily_schedule_time": "25:10"})

    def test_legacy_outreach_settings_disable_auto_switch_on_upgrade(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "legacy.db")
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE outreach_settings (
                        id INTEGER PRIMARY KEY,
                        auto_send_enabled INTEGER NOT NULL DEFAULT 0,
                        multi_account_auto_switch INTEGER NOT NULL DEFAULT 1,
                        stop_hunt_on_quota INTEGER NOT NULL DEFAULT 1,
                        per_account_limit INTEGER NOT NULL DEFAULT 250,
                        signoff_name TEXT NOT NULL DEFAULT 'Nadeem',
                        app_name TEXT NOT NULL DEFAULT 'Stockly',
                        app_url TEXT NOT NULL DEFAULT 'https://apps.shopify.com/oos-sorter'
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO outreach_settings (id, multi_account_auto_switch) VALUES (1, 1)"
                )

            db = HunterDatabase(db_path)
            self.assertFalse(db.get_outreach_settings()["multi_account_auto_switch"])

    def test_brevo_bulk_parser_key_masking_and_250_auto_switch(self):
        bulk_raw = """
        # Comment ignored
        Primary | Nadeem | nadeem1@example.com | xkeysib-secretkey-one-9999
        Nadeem Two | nadeem2@example.com | xkeysib-secretkey-two-8888
        nadeem3@example.com | xkeysib-secretkey-one-9999
        """
        parsed = parse_bulk_brevo_accounts(bulk_raw, default_limit=250)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["label"], "Primary")
        self.assertEqual(parsed[0]["daily_limit"], 250)
        self.assertEqual(parsed[1]["sender_email"], "nadeem2@example.com")

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "brevo.db"))
            self.assertFalse(db.get_outreach_settings()["multi_account_auto_switch"])
            added = db.add_brevo_accounts([
                {
                    "label": "Acct A",
                    "sender_name": "Nadeem",
                    "sender_email": "a@example.com",
                    "api_key": "xkeysib-supersecret-1111",
                    "daily_limit": 2,
                },
                {
                    "label": "Acct B",
                    "sender_name": "Nadeem",
                    "sender_email": "b@example.com",
                    "api_key": "xkeysib-supersecret-2222",
                    "daily_limit": 250,
                },
            ])
            self.assertEqual(len(added), 2)
            # Secrets must never appear in list_brevo_accounts
            listed = db.list_brevo_accounts()
            for item in listed:
                self.assertNotIn("api_key", item)
                self.assertIn("••••", item["api_key_masked"])

            store = {
                "id": 1,
                "domain": "artatfrench.com",
                "name": "Art at French",
                "url": "https://artatfrench.com",
                "primary_email": "team@artatfrench.com",
                "orderable_count": 10,
                "zero_stock_count": 2,
                "in_between_zero_count": 1,
                "orderable_samples": [{"title": "Oil Painting Workshop"}],
                "zero_stock_samples": [{"title": "Metalsmithing Spring"}],
            }

            sent_log = []

            def fake_gen(st, cfg):
                return {"subject": f"Quick fix for {st['name']}", "body": "Hi team,\n\nBest,\nNadeem"}

            def fake_send(acc, to_email, to_name, subj, body):
                sent_log.append((acc["label"], to_email, subj))
                return {"ok": True, "message_id": f"msg-{len(sent_log)}"}

            # Send 1 & 2 exhaust Acct A (daily_limit=2)
            r1 = send_personalized_email_with_db(
                db, {**store, "primary_email": "one@shop.com"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            r2 = send_personalized_email_with_db(
                db, {**store, "primary_email": "two@shop.com"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertTrue(r1["ok"])
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["account_label"], "Acct A")
            self.assertEqual(r2["sent_count"], 2)

            # Duplicate email check
            dup = send_personalized_email_with_db(
                db, {**store, "primary_email": "two@shop.com"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["status"], "duplicate_skipped")

            # Single account mode must stop when Acct A hits limit
            db.update_outreach_settings({"multi_account_auto_switch": False})
            stopped = send_personalized_email_with_db(
                db, {**store, "primary_email": "three@shop.com"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertFalse(stopped["ok"])
            self.assertTrue(stopped["stopped_due_to_limit"])

            # Enabling auto-switch automatically rolls over to Acct B
            db.update_outreach_settings({"multi_account_auto_switch": True})
            r3 = send_personalized_email_with_db(
                db, {**store, "primary_email": "three@shop.com"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["account_label"], "Acct B")
            self.assertIn("Acct B", r3["switched_notice"])

            db.update_outreach_settings({"per_account_limit": 180})
            self.assertEqual([account["daily_limit"] for account in db.list_brevo_accounts()], [180, 180])

    def test_brevo_api_quota_refresh_and_cross_account_daily_send_caps(self):
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "api-quota.db"))
            accounts = db.add_brevo_accounts([
                {"label": "Credit A", "sender_name": "A", "sender_email": "a@example.com", "api_key": "xkeysib-credit-a-1111", "daily_limit": 250},
                {"label": "Credit B", "sender_name": "B", "sender_email": "b@example.com", "api_key": "xkeysib-credit-b-2222", "daily_limit": 250},
            ])
            self.assertEqual(len(accounts), 2)

            class FakeResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def read(self):
                    return json.dumps({"email": "owner@example.com", "plan": [{"credits": 2, "creditsType": "email", "dailyLimit": 3}]}).encode()

            with mock.patch("urllib.request.urlopen", side_effect=lambda *_args, **_kwargs: FakeResponse()):
                refreshed = refresh_brevo_account_quotas(db)
            self.assertTrue(refreshed["ok"])
            self.assertEqual(len(refreshed["results"]), 2)
            for account in refreshed["accounts"]:
                self.assertEqual(account["api_credits_remaining"], 2)
                self.assertEqual(account["api_credits_type"], "email")
                self.assertEqual(account["api_daily_limit"], 3)
                self.assertTrue(account["api_quota_checked_at"])

            db.update_outreach_settings({"multi_account_auto_switch": True})
            store = {"id": 1, "domain": "sample.example", "name": "Sample", "url": "https://sample.example"}

            def fake_gen(_store, _settings):
                return {"subject": "A note", "body": "Hello"}

            def fake_send(account, *_args):
                return {"ok": True, "message_id": f"msg-{account['id']}"}

            first = send_personalized_email_with_db(
                db, {**store, "primary_email": "one@shop.example"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            second = send_personalized_email_with_db(
                db, {**store, "primary_email": "two@shop.example"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            third = send_personalized_email_with_db(
                db, {**store, "primary_email": "three@shop.example"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertEqual(first["account_label"], "Credit A")
            self.assertEqual(second["account_label"], "Credit A")
            self.assertEqual(third["account_label"], "Credit B")
            listed = db.list_brevo_accounts()
            self.assertEqual(listed[0]["api_credits_remaining"], 0)
            self.assertEqual(listed[0]["sent_count"], 2)
            self.assertEqual(listed[1]["api_credits_remaining"], 1)
            self.assertEqual(listed[1]["sent_count"], 1)

    def test_sender_rows_with_the_same_brevo_key_share_one_api_credit_balance(self):
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "shared-account-quota.db"))
            accounts = db.add_brevo_accounts([
                {"label": "Shared A", "sender_name": "A", "sender_email": "a@example.com", "api_key": "xkeysib-shared-account-1234", "daily_limit": 250},
                {"label": "Shared B", "sender_name": "B", "sender_email": "b@example.com", "api_key": "xkeysib-shared-account-1234", "daily_limit": 250},
            ])
            self.assertEqual(len(accounts), 2)

            class FakeResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def read(self):
                    return json.dumps({"plan": [{"credits": 1, "creditsType": "email"}]}).encode()

            with mock.patch("urllib.request.urlopen", return_value=FakeResponse()):
                refresh_brevo_account_quotas(db)
            self.assertEqual([row["api_credits_remaining"] for row in db.list_brevo_accounts()], [1, 1])
            db.update_outreach_settings({"multi_account_auto_switch": True})

            def fake_gen(_store, _settings):
                return {"subject": "A note", "body": "Hello"}

            def fake_send(_account, *_args):
                return {"ok": True, "message_id": "msg-shared"}

            store = {"id": 1, "domain": "shared.example", "name": "Shared", "url": "https://shared.example"}
            sent = send_personalized_email_with_db(
                db, {**store, "primary_email": "first@shared.example"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            blocked = send_personalized_email_with_db(
                db, {**store, "primary_email": "second@shared.example"}, generator_fn=fake_gen, sender_fn=fake_send
            )
            self.assertTrue(sent["ok"])
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["stopped_due_to_limit"])
            self.assertEqual([row["api_credits_remaining"] for row in db.list_brevo_accounts()], [0, 0])

    def test_brevo_daily_counter_rolls_over_in_local_time(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "daily-count.db")
            db = HunterDatabase(db_path)
            account = db.add_brevo_accounts([
                {"label": "Daily", "sender_name": "Daily", "sender_email": "daily@example.com", "api_key": "xkeysib-daily-1111", "daily_limit": 5},
            ])[0]
            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE brevo_accounts SET sent_count = 4, sent_count_date = '2000-01-01' WHERE id = ?", (account["id"],))
            refreshed = db.list_brevo_accounts()[0]
            self.assertEqual(refreshed["sent_count"], 0)
            self.assertEqual(refreshed["sent_count_date"], datetime.date.today().isoformat())

    def test_brevo_key_normalization_verify_update_and_auth_failover(self):
        import io
        import urllib.error
        from unittest import mock

        self.assertEqual(
            normalize_brevo_api_key('  "api-key: xkeysib-test123 456"\n'),
            "xkeysib-test123456",
        )
        self.assertEqual(normalize_brevo_api_key("Bearer xkeysib-abc"), "xkeysib-abc")

        smtp_check = verify_brevo_account("xsmtpsib-badsmtpkey")
        self.assertFalse(smtp_check["ok"])
        self.assertEqual(smtp_check["code"], "smtp_key_not_api_key")
        self.assertIn("API Keys", smtp_check["error"])

        http_401 = urllib.error.HTTPError(
            "https://api.brevo.com/v3/account",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"message":"Key not found","code":"unauthorized"}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=http_401):
            bad_check = verify_brevo_account("xkeysib-invalidtestkey1234567890")
            self.assertFalse(bad_check["ok"])
            self.assertEqual(bad_check["code"], "key_not_found")
            self.assertIn("Key not found", bad_check["error"])

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "brevo_auth.db"))
            added = db.add_brevo_accounts([
                {
                    "label": "Broken Acct 1",
                    "sender_name": "Nadeem",
                    "sender_email": "broken@example.com",
                    "api_key": "xkeysib-broken-1111",
                    "daily_limit": 250,
                },
                {
                    "label": "Working Acct 2",
                    "sender_name": "Nadeem",
                    "sender_email": "working@example.com",
                    "api_key": "xkeysib-working-2222",
                    "daily_limit": 250,
                },
            ])
            self.assertEqual(len(added), 2)

            store = {
                "id": 10,
                "domain": "samplebrand.com",
                "name": "Sample Brand",
                "url": "https://samplebrand.com",
                "primary_email": "team@samplebrand.com",
            }

            def fake_gen(st, cfg):
                return {"subject": "Quick fix", "body": "Hi team,\n\nBest,\nNadeem"}

            db.update_outreach_settings({"multi_account_auto_switch": True})

            def fake_sender_with_401(acc, to_email, to_name, subj, body):
                if acc["label"] == "Broken Acct 1":
                    return {"ok": False, "error": "Brevo HTTP 401: Key not found", "quota_exhausted": False, "auth_error": True}
                return {"ok": True, "message_id": "msg-ok-2", "error": "", "quota_exhausted": False, "auth_error": False}

            res = send_personalized_email_with_db(db, store, generator_fn=fake_gen, sender_fn=fake_sender_with_401)
            self.assertTrue(res["ok"])
            self.assertEqual(res["account_label"], "Working Acct 2")

            updated = db.update_brevo_account(
                added[0]["id"],
                label="Fixed\r\nAcct 1",
                sender_name="Verified\tSender\r\nInjected",
                sender_email=" New@Example.com ",
                api_key=' "api-key: xkeysib-fixed-1111" ',
            )
            self.assertIsNotNone(updated)
            self.assertEqual(updated["label"], "Fixed Acct 1")
            self.assertEqual(updated["sender_name"], "Verified Sender Injected")
            self.assertEqual(updated["sender_email"], "new@example.com")
            full_acct = db.get_brevo_account(added[0]["id"], include_secret=True)
            self.assertEqual(full_acct["api_key"], "xkeysib-fixed-1111")
            with self.assertRaises(ValueError):
                db.update_brevo_account(added[0]["id"], sender_email="not-an-email")

    def test_gemini_key_storage_verification_and_single_model_generation(self):
        import io
        import json
        import urllib.error
        from unittest import mock

        secret = "AIzaSy-example-Gemini-key-1234567890"
        self.assertEqual(normalize_gemini_api_key(f' x-goog-api-key: "{secret}" '), secret)

        with tempfile.TemporaryDirectory() as tmpdir, mock.patch.dict(os.environ, {}, clear=True):
            db = HunterDatabase(os.path.join(tmpdir, "gemini.db"))
            self.assertFalse(db.get_gemini_status()["configured"])
            saved = db.save_gemini_config(api_key=secret, model="gemini-2.0-flash")
            self.assertTrue(saved["configured"])
            self.assertEqual(saved["source"], "app settings")
            self.assertEqual(saved["model"], "gemini-2.0-flash")
            self.assertNotIn(secret, str(saved))
            self.assertEqual(db.get_gemini_api_key(), secret)

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSy-environment-key-123456789"}):
                self.assertEqual(db.get_gemini_api_key(), secret, "A saved UI key should take precedence over the environment key")
                db.save_gemini_config(clear=True)
                env_status = db.get_gemini_status()
                self.assertTrue(env_status["configured"])
                self.assertEqual(env_status["source"], "environment")
                self.assertNotIn("api_key", env_status)

        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        key = "AIzaSy-verification-key-123456789"
        ok_response = FakeResponse(b'{"candidates":[{"content":{"parts":[{"text":"OK"}]}}]}')
        with mock.patch("hunter_engine.urllib.request.urlopen", return_value=ok_response) as mocked:
            check = verify_gemini_api_key(key, model_name="gemini-2.5-flash")
            self.assertTrue(check["ok"])
            request = mocked.call_args.args[0]
            self.assertIn("/models/gemini-2.5-flash:generateContent", request.full_url)
            self.assertNotIn(key, request.full_url)
            headers = {name.lower(): value for name, value in request.header_items()}
            self.assertEqual(headers["x-goog-api-key"], key)

        generated_response = FakeResponse(
            b'{"candidates":[{"content":{"parts":[{"text":"{\\"subject\\":\\"A thoughtful stock note\\",\\"body\\":\\"Hello team,\\\\n\\\\nI noticed a sold-out item.\\\\n\\\\nBest,\\\\nAlex\\"}"}]}}]}'
        )
        with mock.patch("hunter_engine.urllib.request.urlopen", return_value=generated_response) as mocked:
            draft = generate_personalized_email_gemini(
                {"name": "Sample Store", "domain": "sample.test", "url": "https://sample.test", "zero_stock_count": 1},
                {"gemini_model": "gemini-2.0-flash"},
                api_key=key,
            )
            self.assertEqual(draft["subject"], "A thoughtful stock note")
            self.assertIn("sold-out item", draft["body"])
            request = mocked.call_args.args[0]
            self.assertIn("/models/gemini-2.0-flash:generateContent", request.full_url)
            self.assertEqual(mocked.call_count, 1, "Drafting should make one request to the selected model")

        bad_response = urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            403,
            "Forbidden",
            {},
            io.BytesIO(json.dumps({"error": {"message": f"Invalid API key {key}"}}).encode()),
        )
        with mock.patch("hunter_engine.urllib.request.urlopen", side_effect=bad_response):
            failed = verify_gemini_api_key(key)
            self.assertFalse(failed["ok"])
            self.assertNotIn(key, failed["error"])
            self.assertIn("[redacted]", failed["error"])

    def test_gemini_key_pool_fails_over_rotates_and_masks_saved_secrets(self):
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "gemini-key-pool.db"))
            first_key = "AIzaSy-invalid-quota-key-111111"
            second_key = "AIzaSy-working-backup-key-222222"
            keys = db.add_gemini_api_keys([
                {"label": "Primary Gemini", "api_key": first_key},
                {"label": "Backup Gemini", "api_key": second_key},
            ])
            self.assertEqual(len(keys), 2)
            raw_draft = json.dumps({
                "candidates": [{
                    "content": {"parts": [{"text": json.dumps({
                        "subject": "A thoughtful note",
                        "body": "I noticed your public collection has a mix of available and sold-out products.\n\nBest,\nNadeem",
                    })}]},
                }],
            })
            attempts = []

            def fake_generate(_model, api_key, _payload, timeout):
                attempts.append(api_key)
                if api_key == first_key:
                    raise RuntimeError("Gemini API HTTP 429: resource exhausted")
                return raw_draft

            store = {
                "name": "Vintage Shop",
                "domain": "vintage.example",
                "url": "https://vintage.example",
                "primary_email": "team@vintage.example",
            }
            with mock.patch("hunter_engine._gemini_generate_request", side_effect=fake_generate):
                first = generate_personalized_email_gemini_with_db(db, store, {"gemini_model": "gemini-2.5-flash"})
                second = generate_personalized_email_gemini_with_db(db, store, {"gemini_model": "gemini-2.5-flash"})

                db.add_brevo_accounts([{
                    "label": "Gemini rotation test sender",
                    "sender_name": "StockMix",
                    "sender_email": "sender@example.com",
                    "api_key": "xkeysib-gemini-rotation-test-123456",
                    "daily_limit": 250,
                }])
                sent_bodies = []
                sent = send_personalized_email_with_db(
                    db,
                    store,
                    sender_fn=lambda _account, _email, _name, _subject, body: (
                        sent_bodies.append(body) or {"ok": True, "message_id": "test-message"}
                    ),
                )

            self.assertEqual(attempts, [first_key, second_key, second_key, second_key])
            self.assertTrue(sent["ok"])
            self.assertIn("The extension is completely free, and setup takes less than 60 seconds.", first["body"])
            self.assertIn("The extension is completely free, and setup takes less than 60 seconds.", second["body"])
            self.assertIn("The extension is completely free, and setup takes less than 60 seconds.", sent_bodies[0])
            self.assertLess(first["body"].index("The extension is completely free"), first["body"].index("Best,"))
            listed = db.list_gemini_api_keys()
            self.assertEqual(listed[0]["last_status"], "cooldown")
            self.assertTrue(listed[0]["cooldown_until"])
            self.assertEqual(listed[1]["last_status"], "ready")
            serialized = json.dumps(db.get_gemini_status())
            self.assertNotIn(first_key, serialized)
            self.assertNotIn(second_key, serialized)

    def test_gemini_grounding_429_does_not_cool_down_text_generation_keys(self):
        import json
        import hunter_engine
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "grounding-quota.db"))
            keys = db.add_gemini_api_keys([
                {"label": "Grounding key one", "api_key": "AIzaSy-grounding-one-123456"},
                {"label": "Grounding key two", "api_key": "AIzaSy-grounding-two-654321"},
            ])
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}),
                mock.patch.object(hunter_engine, "_GEMINI_COOLDOWN_UNTIL", 0),
                mock.patch(
                    "hunter_engine._gemini_generate_request",
                    side_effect=RuntimeError("Gemini API HTTP 429: grounding quota exhausted"),
                ) as generate,
            ):
                urls, status = _search_via_gemini_grounding(
                    "Shopify stores",
                    db=db,
                    model_name="gemini-2.5-flash",
                )

            self.assertEqual(urls, [])
            self.assertEqual(status, "rate_limited")
            self.assertEqual(generate.call_count, 2)
            key_status = {item["id"]: item for item in db.list_gemini_api_keys()}
            self.assertEqual(set(key_status), {item["id"] for item in keys})
            self.assertTrue(all(item["last_status"] == "ready" for item in key_status.values()))
            self.assertTrue(all(not item["cooldown_until"] for item in key_status.values()))
            self.assertEqual(db.get_gemini_status()["available_key_count"], 2)

            raw_draft = json.dumps({
                "candidates": [{"content": {"parts": [{"text": json.dumps({
                    "subject": "A relevant note",
                    "body": "A concise observation about the public storefront.",
                })}]}}],
            })
            saved_secrets = {
                item["api_key"] for item in db.list_gemini_api_keys(include_secret=True)
            }
            with mock.patch("hunter_engine._gemini_generate_request", return_value=raw_draft) as generate_text:
                draft = generate_personalized_email_gemini_with_db(
                    db,
                    {"name": "Coffee Roasters", "domain": "coffee.example"},
                    {"gemini_model": "gemini-2.5-flash"},
                )
            self.assertEqual(draft["subject"], "A relevant note")
            self.assertIn(generate_text.call_args.args[1], saved_secrets)

    def test_gemini_generation_429_cools_the_pool_and_keeps_the_provider_detail(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "generation-quota.db"))
            keys = db.add_gemini_api_keys([
                {"label": "Generation key one", "api_key": "AIzaSy-generation-one-123456"},
                {"label": "Generation key two", "api_key": "AIzaSy-generation-two-654321"},
            ])
            provider_error = "Gemini API HTTP 429: You exceeded your current quota, please check your plan and billing details."
            with mock.patch("hunter_engine._gemini_generate_request", side_effect=RuntimeError(provider_error)) as generate:
                with self.assertRaisesRegex(RuntimeError, "Last error: Gemini API HTTP 429") as raised:
                    generate_personalized_email_gemini_with_db(
                        db,
                        {"name": "Example Store", "domain": "example-store.test"},
                        {"gemini_model": "gemini-2.5-flash"},
                    )
            self.assertEqual(generate.call_count, 2)
            self.assertIn("plan and billing details", str(raised.exception))
            status = db.get_gemini_status()
            self.assertEqual(status["available_key_count"], 0)
            self.assertEqual(status["cooling_down_count"], len(keys))
            self.assertTrue(all(item["last_status"] == "cooldown" for item in status["keys"]))

    def test_gemini_key_pool_cycles_through_each_usable_key(self):
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "gemini-key-cycle.db"))
            keys = [
                "AIzaSy-cycle-one-key-111111",
                "AIzaSy-cycle-two-key-222222",
                "AIzaSy-cycle-three-key-333333",
            ]
            db.add_gemini_api_keys([
                {"label": f"Cycle {index}", "api_key": key}
                for index, key in enumerate(keys, start=1)
            ])
            raw = json.dumps({
                "candidates": [{"content": {"parts": [{"text": json.dumps({
                    "subject": "A useful note",
                    "body": "A short observation about your public store.",
                })}]}}],
            })
            attempts = []

            def fake_generate(_model, api_key, _payload, _timeout):
                attempts.append(api_key)
                return raw

            with mock.patch("hunter_engine._gemini_generate_request", side_effect=fake_generate):
                for _ in range(4):
                    generate_personalized_email_gemini_with_db(
                        db,
                        {"name": "Cycle Store", "domain": "cycle.example"},
                        {"gemini_model": "gemini-2.5-flash"},
                    )

            self.assertEqual(attempts, keys + [keys[0]])
            self.assertEqual(db.get_gemini_status()["available_key_count"], 3)

    def test_gemini_environment_fallback_does_not_bypass_saved_key_cooldown(self):
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "gemini-env-fallback.db"))
            saved_key = "AIzaSy-saved-cooling-key-123456"
            environment_key = "AIzaSy-environment-fallback-654321"
            key = db.add_gemini_api_keys([{"label": "Saved", "api_key": saved_key}])[0]
            db.record_gemini_api_key_result(key["id"], ok=False, error="quota exhausted", cooldown_seconds=600)

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": environment_key}):
                candidates = db.get_gemini_api_key_candidates()
                status = db.get_gemini_status()
                self.assertEqual([item["id"] for item in candidates], [0])
                self.assertEqual(status["available_key_count"], 1)
                self.assertEqual(status["cooling_down_count"], 1)
                self.assertTrue(status["environment_available"])
                self.assertNotIn(environment_key, json.dumps(status))

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": saved_key}):
                with self.assertRaisesRegex(RuntimeError, "provider cooldown.*quota exhausted"):
                    db.get_gemini_api_key_candidates()
                retriable = db.get_gemini_api_key_candidates(include_cooldown=True)
                self.assertEqual([item["id"] for item in retriable], [key["id"]])
                status = db.get_gemini_status()
                self.assertEqual(status["available_key_count"], 0)
                self.assertFalse(status["environment_available"])

    def test_legacy_gemini_key_migrates_into_masked_rotation_pool(self):
        import json

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "legacy-gemini.db")
            legacy_key = "AIzaSy-legacy-migrate-key-123456"
            HunterDatabase(path)
            with sqlite3.connect(path) as conn:
                conn.execute("UPDATE outreach_settings SET gemini_api_key = ?, gemini_model = 'gemini-2.0-flash' WHERE id = 1", (legacy_key,))
                conn.execute("DELETE FROM gemini_api_keys")
            db = HunterDatabase(path)
            self.assertEqual(db.get_gemini_api_key(), legacy_key)
            self.assertEqual(db.get_gemini_status()["key_count"], 1)
            self.assertNotIn(legacy_key, json.dumps(db.get_gemini_status()))
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT gemini_api_key FROM outreach_settings WHERE id = 1").fetchone()[0], "")

    def test_suppression_blocks_manual_and_automatic_sends(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "suppression.db"))
            store = StoreScanResult(
                domain="samplebrand.com",
                name="Sample Brand",
                url="https://samplebrand.com",
                primary_email="hello@samplebrand.com",
                all_emails=["hello@samplebrand.com"],
                has_mixed_stock=True,
                status="Mixed Stock Match",
            )
            store_id = db.upsert_store(store)
            db.suppress_email("HELLO@SAMPLEBRAND.COM", "Recipient opted out")
            listed = db.list_stores()[0]
            self.assertEqual(listed["id"], store_id)
            self.assertTrue(listed["is_suppressed"])
            self.assertTrue(db.is_email_suppressed("hello@samplebrand.com"))

            sender_calls = []
            result = send_personalized_email_with_db(
                db,
                {**store.to_dict(), "id": store_id},
                sender_fn=lambda *_args: sender_calls.append(_args) or {"ok": True},
                generator_fn=lambda *_args: {"subject": "Test", "body": "Test body"},
            )
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "suppressed")
            self.assertEqual(sender_calls, [])
            self.assertTrue(db.unsuppress_email("hello@samplebrand.com"))
            self.assertFalse(db.is_email_suppressed("hello@samplebrand.com"))

    def test_brevo_send_uses_reply_to_without_custom_delivery_headers(self):
        import json
        from unittest import mock

        class FakeResponse:
            def read(self):
                return b'{"messageId":"provider-message-1"}'

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        account = {
            "api_key": "xkeysib-example-api-key-123456789",
            "sender_email": "hello@mydomain.com",
            "sender_name": "Example Sender",
            "reply_to_email": "replies@mydomain.com",
        }
        with mock.patch("hunter_engine.urllib.request.urlopen", return_value=FakeResponse()) as mocked:
            result = send_brevo_email(account, "team@shop.example", "Shop", "A useful note", "Hello there")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message_id"], "provider-message-1")
        request = mocked.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["replyTo"]["email"], "replies@mydomain.com")
        self.assertIn("textContent", payload)
        self.assertNotIn("headers", payload)

    def test_commoncrawl_discovery_index_failover_and_noise_filter(self):
        import urllib.error
        from unittest import mock

        seen_urls = []
        cdx_payload = "\n".join([
            '{"url": "https://myshopify.com/admin/oauth"}',
            '{"url": "https://demo-sandbox.myshopify.com/collections/all"}',
            '{"url": "https://oak-and-loom.myshopify.com/robots.txt"}',
            '{"url": "https://cedar-goods.myshopify.com/collections/all"}',
        ])

        def fake_fetch(url, **kwargs):
            seen_urls.append(url)
            if "showNumPages=true" in url:
                return 200, url, '{"pages": 25}'
            if "CC-MAIN-2026-47-index" in url:
                raise urllib.error.HTTPError(url, 504, "Gateway Timeout", {}, None)
            return 200, url, cdx_payload

        with (
            mock.patch("hunter_engine._get_commoncrawl_indexes", return_value=[
                "https://index.commoncrawl.org/CC-MAIN-2026-47-index",
                "https://index.commoncrawl.org/CC-MAIN-2026-43-index",
            ]),
            mock.patch("hunter_engine._COMMONCRAWL_PAGES_CACHE", {}),
            mock.patch("hunter_engine.fetch_url", side_effect=fake_fetch),
        ):
            hosts = discover_commoncrawl_shopify_hosts(index_idx=0, block_page=40, limit=30)

        self.assertEqual(hosts, ["https://oak-and-loom.myshopify.com", "https://cedar-goods.myshopify.com"])
        self.assertTrue(any("CC-MAIN-2026-43-index" in u for u in seen_urls))
        self.assertFalse(any("filter=status:200" in u for u in seen_urls))

    def test_continuous_auto_send_stops_immediately_after_the_last_available_quota_is_used(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "quota_stop.db"))
            stop_event = threading.Event()
            events = []

            def fake_scan(target, max_products=1000, timeout=12, discovery_source=""):
                return StoreScanResult(
                    domain="mix.example",
                    name="Mix Example",
                    url="https://mix.example",
                    is_shopify=True,
                    orderable_count=8,
                    zero_stock_count=2,
                    has_mixed_stock=True,
                    status="Mixed Stock Match",
                    discovery_source=discovery_source,
                    primary_email="hello@mix.example",
                    all_emails=["hello@mix.example"],
                )

            with (
                mock.patch("hunter_engine.google_search_dork", return_value={
                    "urls": ["https://mix.example"],
                    "source": "Google Search",
                    "rate_limited": False,
                    "cooldown_remaining": 0,
                    "error": "",
                }),
                mock.patch("hunter_engine.scan_shopify_store", side_effect=fake_scan),
                mock.patch("hunter_engine.send_personalized_email_with_db", return_value={
                    "ok": True,
                    "recipient_email": "hello@mix.example",
                    "account_label": "Primary",
                    "sent_count": 1,
                    "daily_limit": 1,
                }) as send,
                mock.patch.object(db, "select_available_brevo_account", return_value=(None, "All sender limits exhausted.")) as select,
            ):
                scanned = run_continuous_google_hunt(
                    db=db,
                    stop_event=stop_event,
                    concurrency=1,
                    allow_fallback=False,
                    rescan_existing=True,
                    auto_send=True,
                    on_event=events.append,
                    require_fresh_quota=True,
                    stop_on_quota=True,
                )

            self.assertEqual(scanned, 1)
            self.assertTrue(stop_event.is_set())
            self.assertEqual(events[-1]["event"], "stopped")
            limit_event = next(event for event in events if event.get("event") == "email_limit_reached")
            self.assertEqual(limit_event["message"], "All sender limits exhausted.")
            self.assertIsNone(send.call_args.kwargs.get("api_key"))
            select.assert_called_once_with(auto_switch=False, require_fresh_quota=True)

    def test_continuous_hunt_filters_directory_fallback_to_selected_niche(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "directory-niche.db"))
            stop_event = threading.Event()
            events = []
            fallback_domains = [
                "coffee-roasters.example",
                "everyday-apparel.example",
                "modern-beauty.example",
                "home-furniture.example",
            ]

            def fake_scan(target, max_products=1000, timeout=12, discovery_source="", niche=""):
                host = target.replace("https://", "")
                return StoreScanResult(
                    domain=host,
                    name="Coffee Roasters" if host.startswith("coffee") else "Everyday Store",
                    url=f"https://{host}",
                    is_shopify=True,
                    discovery_source=discovery_source,
                )

            def on_event(event):
                events.append(event)
                processed = sum(item.get("event") in ("store_scanned", "store_skipped") for item in events)
                if processed >= len(fallback_domains):
                    stop_event.set()

            with (
                mock.patch("hunter_engine.ALL_TYPE_FALLBACK_POOL", fallback_domains),
                mock.patch("hunter_engine.google_search_dork", return_value={
                    "urls": [],
                    "source": "Google Search",
                    "rate_limited": True,
                    "cooldown_remaining": 30,
                    "error": "Google HTTP 429 cooldown",
                }),
                mock.patch("hunter_engine.scan_shopify_store", side_effect=fake_scan),
            ):
                scanned = run_continuous_google_hunt(
                    db=db,
                    stop_event=stop_event,
                    concurrency=1,
                    allow_fallback=True,
                    niche="Coffee & Specialty Food",
                    on_event=on_event,
                )

            self.assertEqual(scanned, len(fallback_domains))
            self.assertEqual([item["domain"] for item in db.list_stores()], ["coffee-roasters.example"])
            self.assertTrue(all(
                event.get("source") == "Store Directory (Google 429 Cooldown)"
                for event in events if event.get("event") == "store_scanned"
            ))
            self.assertEqual(sum(event.get("event") == "store_skipped" for event in events), len(fallback_domains) - 1)

    def test_continuous_hunt_stop_and_restart_with_exhausted_directory_recovers_via_commoncrawl(self):
        from unittest import mock
        from hunter_engine import ALL_TYPE_FALLBACK_POOL, StoreScanResult, run_continuous_google_hunt

        with tempfile.TemporaryDirectory() as tmpdir:
            db = HunterDatabase(os.path.join(tmpdir, "restart_hunt.db"))
            # Simulate Run 1 already having scanned every store in ALL_TYPE_FALLBACK_POOL
            for dom in ALL_TYPE_FALLBACK_POOL:
                db.upsert_store(StoreScanResult(
                    domain=dom,
                    name=dom,
                    url=f"https://{dom}",
                    is_shopify=True,
                    status="No Sold-Out Items",
                ))

            cc_calls = {"count": 0}

            def fake_cc(index_idx=0, block_page=0, limit=45, stop_event=None):
                cc_calls["count"] += 1
                if cc_calls["count"] == 1:
                    return []
                return [
                    "https://indie-ceramics-1.myshopify.com",
                    "https://indie-roasters-2.myshopify.com",
                ]

            def fake_scan(target, max_products=1000, timeout=12, discovery_source="", niche=""):
                dom = target.replace("https://", "").split("/")[0]
                return StoreScanResult(
                    domain=dom,
                    name=dom,
                    url=f"https://{dom}",
                    is_shopify=True,
                    orderable_count=8,
                    zero_stock_count=2,
                    has_mixed_stock=True,
                    status="Mixed Stock Match",
                    discovery_source=discovery_source,
                    primary_email=f"hi@{dom}",
                    all_emails=[f"hi@{dom}"],
                )

            stop_ev = threading.Event()
            events = []

            def on_evt(evt):
                events.append(evt)
                processed = sum(1 for e in events if e.get("event") in ("store_scanned", "store_skipped"))
                if processed >= 2:
                    stop_ev.set()

            with (
                mock.patch("hunter_engine.google_search_dork", return_value={
                    "urls": [],
                    "source": "Google Search",
                    "rate_limited": True,
                    "cooldown_remaining": 45,
                    "error": "Google HTTP 429 cooldown",
                }),
                mock.patch("hunter_engine.discover_commoncrawl_shopify_hosts", side_effect=fake_cc),
                mock.patch("hunter_engine.scan_shopify_store", side_effect=fake_scan),
            ):
                scanned = run_continuous_google_hunt(
                    db=db,
                    stop_event=stop_ev,
                    concurrency=2,
                    allow_fallback=True,
                    rescan_existing=False,
                    niche="Coffee & Specialty Food",
                    on_event=on_evt,
                )

            self.assertEqual(scanned, 2)
            newly_saved = [
                item["domain"] for item in db.list_stores()
                if item["domain"] not in ALL_TYPE_FALLBACK_POOL
            ]
            self.assertEqual(newly_saved, ["indie-roasters-2.myshopify.com"])
            self.assertGreaterEqual(cc_calls["count"], 2)
            self.assertEqual(sum(1 for e in events if e.get("event") == "idle_wait"), 0)
            self.assertEqual(events[-1]["event"], "stopped")

    def test_google_enablejs_challenge_detected_as_blocked(self):
        challenge_html = (
            '<!DOCTYPE html><html><body><noscript>'
            '<meta content="0;url=/httpservice/retry/enablejs?sei=abc" http-equiv="refresh">'
            '<div>Please click <a href="/httpservice/retry/enablejs?sei=abc">here</a> '
            'if you are not redirected within a few seconds.</div></noscript></body></html>'
        )
        urls, blocked = parse_google_search_html(challenge_html)
        self.assertTrue(blocked)
        self.assertEqual(urls, [])


if __name__ == "__main__":
    unittest.main()

