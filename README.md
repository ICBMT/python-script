# StockMix Hunter

StockMix Hunter is a local Python app for researching Shopify storefronts that have sold-out items mixed in with available products. It scans storefronts, saves inventory signals and public contact details to SQLite, and provides a browser-based workspace for reviewing leads and drafting outreach.

## Start the app

Python 3.9+ is required. The app uses only the Python standard library.

```bash
python3 app.py
```

The local UI opens at `http://127.0.0.1:8765`. Use `--no-browser` to keep it from opening a tab, or `--port 9000` to choose another port:

```bash
python3 app.py --no-browser --port 9000
```

The database is created as `shopify_hunter.db` beside the app by default. Set `HUNTER_DB_PATH` to store it somewhere else. The database contains provider credentials, sent-message records, and the do-not-contact list; on POSIX systems the app attempts to restrict the file to its owner. Keep it private and backed up. The normal server binding is loopback-only; do not expose the local app or its database to the public internet.

## Configure AI writing and email

1. In the app, open **Settings → AI writing**.
2. Paste one or more Google AI Studio API keys, one per line. Optionally prefix each with `Label | `, then choose an available Gemini model and use **Verify & add keys**. Every supplied key is checked before it is saved; only its label, a masked value and status are shown afterward. There is no fixed pool size, and each import can contain up to 500 keys. At generation time, StockMix rotates through the saved pool, skips keys in cooldown, and tries another key after quota, authorization or transient provider failures. 429s from optional Google Search grounding are tracked separately and do not cool down keys for text generation; actual `generateContent` quota failures retain their cooldown and provider error. If all saved keys are cooling down, **Test connection** with the key field blank rechecks the entire saved pool—including cooldown keys—and clears cooldown for keys that pass. Review per-key provider errors if a test still fails. An existing `GEMINI_API_KEY` environment variable is also supported as a fallback when there is no usable saved key.
3. Open **Settings → Email delivery**. Add a verified Brevo sender using its API v3 key (`xkeysib-…`), not an SMTP password (`xsmtpsib-…`). Verify the connection before using it.
4. Drafts are editable and sending is manual by default. The optional auto-send switch is off unless you explicitly enable it for a scan. Use it only when you have confirmed that you may contact the recipients.

The local SQLite file is not encrypted. Treat it like a secrets file, use dedicated API keys with the minimum needed access, and rotate any key if you suspect it was exposed. Raw Gemini keys are stored locally and never returned to the browser.

### Daily scheduled run

In **Settings → Email delivery**, you can enable a daily unattended store hunt and outreach run. It defaults to **off** and requires a confirmation because individual messages will not receive manual review. Each run tries eligible saved mixed-stock leads first, then discovers new stores. The default run time is **12:00 (noon) in the app server's local time**; choose another time if needed. Keep the app running at that time—missed runs are skipped rather than caught up later.

Before a scheduled run, StockMix refreshes every configured Brevo account through `/v3/account`. It displays the API-reported credit balance and check time, decrements a known balance when Brevo accepts a message, and uses the app-side per-sender daily cap as an additional guardrail. Sender rows using the same API key share one provider credit balance. The scheduled run will not start discovery unless every enabled sender has a fresh, positive API credit balance; a zero balance, missing credit data, or failed refresh blocks the run. Brevo's reported `plan[].credits` value may be a credit balance rather than a daily allowance, so verify its meaning in your Brevo account. The app-side counters roll over at local midnight. Once started, the scheduled run stops when the active sender (or eligible senders, if multi-account failover is enabled) runs out of app/API quota, when a send error occurs, or when you stop it. The app must remain open; the schedule is not a system service and will not run if the computer is asleep or StockMix is closed.

## Research workflow

- **Search discovery** searches for mixed-stock Shopify storefronts and can continue through CommonCrawl and public directories during search cooldowns. Choose a store niche such as thrift & vintage, secondhand & resale, antiques & collectibles, or sustainable & upcycled; StockMix cycles niche-specific search terms, with optional extra terms such as a location or product type. A relevance gate checks public storefront and product signals and drops unrelated candidates from Google, directory and CommonCrawl results before saving or outreach.
- **Paste stores** scans domains or URLs you provide. Private, loopback, and non-HTTP(S) targets are blocked.
- **Niche packs** scans a curated group of storefronts.
- Filter, search and page through saved results; export them as CSV or JSON.
- Review a store, generate an optional Gemini draft, edit it, and confirm the recipient/content before sending through Brevo.
- Add an address to **Settings → Deliverability & opt-outs** to block both manual and automatic sends. Successful sends are deduplicated by recipient address.

## Email deliverability and compliance

There is no HTTP request flag or custom mail header that can guarantee inbox placement. StockMix uses Python's normal HTTPS certificate verification for provider API calls and sends plain-text email through Brevo. Inbox placement depends on sender reputation, authentication, relevance, recipient choice, and provider policies.

Before sending, use a real sender on a domain you control, verify it in Brevo, publish the SPF and DKIM records Brevo provides, and configure DMARC with aligned domains. Use a monitored Reply-To, keep volume modest and relevant, honor opt-outs promptly, and follow the laws and provider terms that apply to you and your recipients. Do not spoof authentication or add a fake unsubscribe header—the URL behind a one-click unsubscribe header must actually work. The app's local suppression list is a safeguard, not a replacement for a public unsubscribe mechanism where one is required.

## CLI

The CLI shares the same SQLite database and supports batch scans and exports:

```bash
# Scan specific storefronts
python3 hunter_cli.py --action hunt --mode urls --targets "fellowproducts.com,kotn.com,taylorstitch.com"

# Export stored results to CSV
python3 hunter_cli.py --action export-csv > shopify_leads.csv
```

For a continuous search run, use `--action hunt --mode google-continuous`; press Ctrl+C to stop it. Add `--niche 'Thrift & Vintage' --query Lahore` to focus on a seller category and location. Optional search integrations include `GOOGLE_CSE_API_KEY` + `GOOGLE_CSE_CX`. Gemini can be configured in Settings or with `GEMINI_API_KEY`.

## Run tests

```bash
python3 -m unittest discover -v
```
