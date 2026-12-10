# StockMix Hunter (Python Desktop / Local Web UI)

A standalone Python 3.9+ application that hunts Shopify stores with **0-stock products mixed in between stocked orderable products**, extracts all public **emails, phone numbers, social links, and business addresses**, and displays everything in an interactive table with CSV/JSON export and local SQLite persistence.

## Quick Start (No `pip install` Required)

1. Make sure Python 3.9 or newer is installed (`python3 --version` or `python --version`).
2. Run the app from this folder:

```bash
python3 app.py
```

3. Your browser will open automatically to `http://127.0.0.1:8765`.
   - Pass `--no-browser` if you don't want it to open a tab automatically.
   - Pass `--port 9000` to change the port.

## Terminal CLI Usage

```bash
# Run continuous Google dork hunt until Ctrl+C
python3 hunter_cli.py --action hunt --mode google-continuous --dork 'inurl:"/collections/all" "Sold out" "Powered by Shopify"' --allow-fallback --stream

# Scan a list of Shopify domains
python3 hunter_cli.py --action hunt --mode urls --targets "fellowproducts.com,kotn.com,taylorstitch.com"

# Export all collected records to CSV
python3 hunter_cli.py --action export-csv > shopify_leads.csv
```

## Google HTTP 429 Optimization

- Uses persistent browser cookies, realistic User-Agent rotation, 30 results per page, and randomized 4.5s–6.0s request pacing.
- On HTTP 429 or CAPTCHA, respects `Retry-After` and triggers an exponential circuit-breaker cooldown (`45s -> 120s -> 300s -> 600s`) so it stops hammering Google while continuing discovery seamlessly through CommonCrawl's live Shopify index and the multi-size storefront directory.
- Optional environment variables for zero-429 Google queries: `GOOGLE_CSE_API_KEY` + `GOOGLE_CSE_CX`, or `GEMINI_API_KEY`.

## Running Tests

```bash
python3 -m unittest test_hunter_engine.py -v
```
