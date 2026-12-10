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
    parse_bulk_brevo_accounts,
    run_continuous_google_hunt,
    run_hunt_batch,
    send_personalized_email_with_db,
    verify_brevo_account,
)

DB_PATH = os.environ.get(
    "HUNTER_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "shopify_hunter.db"),
)

JOBS: Dict[str, Dict[str, Any]] = {}
STOP_EVENTS: Dict[str, threading.Event] = {}
JOBS_LOCK = threading.Lock()
DB = HunterDatabase(DB_PATH)


HTML_UI = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>StockMix Hunter — Python Laptop App</title>
  <style>
    :root {
      --bg: #f6f7f5;
      --surface: #ffffff;
      --border: #e7e5e4;
      --ink: #0c1412;
      --muted: #57534e;
      --accent: #047857;
      --accent-hover: #065f46;
      --green: #047857;
      --amber: #b45309;
      --red: #b91c1c;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--ink);
      font-size: 14px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }
    header {
      background: rgba(255, 255, 255, 0.94);
      backdrop-filter: blur(8px);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 24px;
      position: sticky;
      top: 0;
      z-index: 30;
    }
    .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 17px; letter-spacing: -0.02em; white-space: nowrap; }
    .brand-mark {
      width: 28px; height: 28px; border-radius: 7px; background: var(--ink); color: #fff;
      display: inline-flex; align-items: center; justify-content: center; font-size: 13px; font-weight: 700;
    }
    .actions { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    main { max-width: 1360px; margin: 0 auto; padding: 24px; display: grid; gap: 20px; }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      box-shadow: 0 1px 2px rgba(12, 20, 18, 0.03);
    }
    h1 { margin: 0 0 4px 0; font-size: 20px; font-weight: 700; letter-spacing: -0.015em; }
    h2 { margin: 0 0 8px 0; font-size: 15px; font-weight: 700; }
    p.sub { margin: 0 0 16px 0; color: var(--muted); font-size: 13px; }
    .tabs { display: inline-flex; background: #f1f0ee; padding: 4px; border-radius: 8px; gap: 4px; margin-bottom: 14px; }
    .tab {
      border: 0; background: transparent; padding: 7px 14px; border-radius: 6px;
      font-size: 13px; font-weight: 600; color: var(--muted); cursor: pointer;
    }
    .tab.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,0.06); }
    .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: flex-end; }
    label { display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 5px; }
    input[type="text"], input[type="email"], input[type="password"], input[type="number"], select, textarea {
      width: 100%; padding: 9px 12px; border: 1px solid #d6d3d1; border-radius: 8px;
      font-family: inherit; font-size: 13px; color: var(--ink); background: #fff;
    }
    input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(4, 120, 87, 0.12); }
    textarea, .mono-input { font-family: ui-monospace, SFMono-Regular, monospace; }
    textarea { min-height: 92px; }
    .btn {
      border: 1px solid #d6d3d1; background: var(--surface); color: var(--ink);
      padding: 8px 14px; border-radius: 8px; font-weight: 600; font-size: 13px; cursor: pointer;
      white-space: nowrap; text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    }
    .btn:hover { background: #fafaf9; }
    .btn-primary { background: var(--accent); color: #fff; border-color: var(--accent); }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-stop { background: var(--red); color: #fff; border-color: var(--red); }
    .btn-stop:hover { background: #991b1b; }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .kpi-strip {
      background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
      overflow: hidden; box-shadow: 0 1px 2px rgba(12, 20, 18, 0.03);
    }
    .stat { padding: 16px 20px; border-right: 1px solid var(--border); }
    .stat:last-child { border-right: 0; }
    .stat-label { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
    .stat-val { font-size: 24px; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 4px; letter-spacing: -0.02em; }
    .toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th {
      text-align: left; padding: 10px 10px; font-size: 11px; font-weight: 600; text-transform: uppercase;
      letter-spacing: 0.04em; color: var(--muted); border-bottom: 1px solid var(--border); background: #fafaf9; white-space: nowrap;
    }
    th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; font-family: ui-monospace, monospace; }
    td { padding: 11px 10px; border-bottom: 1px solid #f5f5f4; vertical-align: top; }
    tr:hover td { background: #fafaf9; }
    .mono { font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12px; }
    .muted { color: var(--muted); font-size: 12px; }
    .match-text { color: var(--green); font-weight: 600; }
    .warn-text { color: var(--amber); font-weight: 600; }
    .err-text { color: var(--red); font-weight: 600; }
    .hidden { display: none !important; }
    a { color: var(--ink); text-decoration: underline; text-underline-offset: 2px; }
    .live-bar {
      margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border);
      display: flex; justify-content: space-between; align-items: center; gap: 12px; font-size: 12px;
    }
    .outreach-strip {
      margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--border);
      display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; font-size: 12px;
    }
    .section-divider {
      padding-top: 16px; margin-top: 16px; border-top: 1px solid var(--border);
    }
    .banner {
      padding: 10px 14px; border-radius: 8px; font-size: 12px; margin-bottom: 14px;
      border: 1px solid var(--border); background: #fafaf9; color: var(--ink);
    }
    .banner-err { background: #fef2f2; border-color: #fecaca; color: #991b1b; }
    .banner-ok { background: #ecfdf5; border-color: #a7f3d0; color: #065f46; }
    .banner-warn { background: #fffbeb; border-color: #fde68a; color: #92400e; }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(12, 20, 18, 0.5);
      display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 50;
    }
    .modal {
      width: 100%; max-width: 860px; max-height: 90vh; overflow-y: auto;
      background: #fff; border: 1px solid var(--border); border-radius: 14px; padding: 24px;
      box-shadow: 0 20px 40px rgba(12, 20, 18, 0.16);
    }
    @media (max-width: 820px) {
      .kpi-strip { grid-template-columns: repeat(2, 1fr); }
      .stat:nth-child(2n) { border-right: 0; }
      .stat { border-bottom: 1px solid var(--border); }
    }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span class="brand-mark">S</span>
      <span>StockMix Hunter</span>
    </div>
    <div class="actions">
      <button class="btn" id="brevoBtn" type="button">Brevo Outreach (<span id="brevoQuotaBadge">Setup</span>)</button>
      <a class="btn" href="/api/export/csv">Export CSV</a>
      <button class="btn" id="clearBtn" type="button">Clear Table</button>
    </div>
  </header>

  <main>
    <section class="panel">
      <h1>Google Continuous Shopify Mixed-Stock &amp; Contact Hunter</h1>
      <p class="sub">Continuously runs Google dork search across small and large Shopify stores, updating the table live and optionally sending Gemini AI personalized pitches via Brevo (250/account cap) until stopped.</p>

      <div class="tabs" role="tablist">
        <button class="tab active" data-mode="google-continuous" type="button">Google Continuous Hunt</button>
        <button class="tab" data-mode="urls" type="button">Paste URLs / Domains</button>
        <button class="tab" data-mode="curated" type="button">Curated Store Packs</button>
      </div>

      <div id="modeGoogle" class="row">
        <div style="flex: 2 1 360px;">
          <label for="dorkInput">Google Search Query</label>
          <input id="dorkInput" class="mono-input" type="text" value='inurl:"/collections/all" "Sold out" "Powered by Shopify"' />
        </div>
        <div style="flex: 1 1 200px;">
          <label for="extraInput">Optional Niche / Keyword (blank = all store types)</label>
          <input id="extraInput" type="text" placeholder="e.g. jewelry, coffee, apparel..." />
        </div>
        <div style="width: 100px;">
          <label for="googleThreads">Threads</label>
          <input id="googleThreads" type="number" min="1" max="6" value="4" />
        </div>
        <button id="huntGoogleBtn" class="btn btn-primary" type="button">Start Continuous Hunt</button>
        <button id="stopHuntBtn" class="btn btn-stop hidden" type="button">Stop Scanning</button>
        <div style="flex-basis: 100%; display: flex; gap: 18px; flex-wrap: wrap; align-items: center; margin-top: 2px;">
          <label style="display: inline-flex; align-items: center; gap: 6px; margin: 0; font-weight: 500; cursor: pointer;">
            <input id="fallbackCheck" type="checkbox" checked />
            Auto-continue via CommonCrawl &amp; directory during Google HTTP 429 cooldown
          </label>
          <label style="display: inline-flex; align-items: center; gap: 6px; margin: 0; font-weight: 500; cursor: pointer;">
            <input id="rescanCheck" type="checkbox" />
            Rescan domains already in table
          </label>
        </div>
      </div>

      <div id="modeUrls" class="hidden">
        <label for="urlsInput">Storefront Domains or URLs (one per line or comma-separated)</label>
        <textarea id="urlsInput" placeholder="fellowproducts.com&#10;kotn.com&#10;brightland.co"></textarea>
        <div class="row" style="margin-top: 10px;">
          <button id="huntUrlsBtn" class="btn btn-primary" type="button">Scan Entered Stores</button>
        </div>
      </div>

      <div id="modeCurated" class="hidden row">
        <div style="flex: 1 1 280px;">
          <label for="packSelect">Storefront Pack</label>
          <select id="packSelect"></select>
        </div>
        <div style="width: 120px;">
          <label for="curatedLimit">Max Stores</label>
          <input id="curatedLimit" type="number" min="1" max="30" value="8" />
        </div>
        <button id="huntCuratedBtn" class="btn btn-primary" type="button">Start Pack Scan</button>
      </div>

      <div class="outreach-strip">
        <label style="display: inline-flex; align-items: center; gap: 8px; margin: 0; cursor: pointer; color: var(--ink);">
          <input id="autoSendCheck" type="checkbox" />
          Auto-send Gemini AI personalized pitches via Brevo while scanning (250/account limit)
        </label>
        <div style="display: flex; align-items: center; gap: 12px;">
          <span id="outreachQuotaLabel" class="muted mono">No Brevo accounts configured</span>
          <button id="openBrevoInlineBtn" class="btn" type="button" style="padding: 5px 10px;">Brevo Setup</button>
        </div>
      </div>

      <div id="errorBanner" class="err-text hidden" style="margin-top: 10px;"></div>
      <div id="liveBar" class="live-bar hidden">
        <span id="progressLabel">Scanning...</span>
        <span id="progressCounts" class="mono">0 scanned</span>
      </div>
    </section>

    <section class="kpi-strip">
      <div class="stat"><div class="stat-label">Scanned Stores</div><div id="statTotal" class="stat-val">0</div></div>
      <div class="stat"><div class="stat-label">Mixed Stock Matches</div><div id="statMixed" class="stat-val" style="color:var(--green);">0</div></div>
      <div class="stat"><div class="stat-label">Stores With Email</div><div id="statEmails" class="stat-val">0</div></div>
      <div class="stat"><div class="stat-label">Zero-Stock Products Found</div><div id="statZero" class="stat-val">0</div></div>
    </section>

    <section class="panel">
      <div class="toolbar">
        <div class="tabs" style="margin: 0;">
          <button class="tab active" data-filter="all" type="button">All Stores</button>
          <button class="tab" data-filter="mixed" type="button">Mixed Stock Matches</button>
          <button class="tab" data-filter="small" type="button">Small / Indie</button>
          <button class="tab" data-filter="email" type="button">Has Email</button>
        </div>
        <div style="width: 280px;">
          <input id="searchBox" type="text" placeholder="Filter by store, URL, or email..." />
        </div>
      </div>

      <div style="overflow-x: auto;">
        <table>
          <thead>
            <tr>
              <th>Store Name</th>
              <th>URL</th>
              <th>Primary Email</th>
              <th>All Contact Info</th>
              <th class="num">Orderable</th>
              <th class="num">0-Stock</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody id="tableBody"></tbody>
        </table>
      </div>
    </section>
  </main>

  <div id="brevoModal" class="modal-backdrop hidden">
    <div class="modal">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px;">
        <div>
          <h2 style="margin-bottom:2px;">Brevo Accounts &amp; 250-Email Auto-Switch</h2>
          <div id="geminiNote" class="muted"></div>
        </div>
        <button id="closeBrevoBtn" class="btn" type="button">Close</button>
      </div>

      <div id="brevoFeedback" class="banner hidden" role="status"></div>

      <div class="banner">
        <strong>Avoiding Brevo HTTP 401 ("Key not found"):</strong> Open Brevo Dashboard &rarr; <strong>SMTP &amp; API</strong> &rarr; switch to the <strong>API Keys</strong> tab (<em>not SMTP</em>) &rarr; click <strong>Generate a new API key</strong>. API v3 keys start with <code class="mono">xkeysib-</code> (SMTP passwords start with <code class="mono">xsmtpsib-</code> and will be rejected).
      </div>

      <div class="section-divider" style="margin-top:8px; padding-top:12px;">
        <div class="row">
          <div style="flex:1 1 200px;">
            <label>Account Switching</label>
            <select id="autoSwitchSelect">
              <option value="1">Auto-Switch Multiple Accounts (250 each)</option>
              <option value="0">Single Active Account Only (stop at 250)</option>
            </select>
          </div>
          <div style="width:120px;">
            <label>Limit / Account</label>
            <input id="perLimitInput" type="number" min="1" max="300" value="250" />
          </div>
          <div style="flex:1 1 160px;">
            <label>Sign-Off Name</label>
            <input id="signoffInput" type="text" value="Nadeem" />
          </div>
          <button id="saveSettingsBtn" class="btn btn-primary" type="button">Save Rules</button>
        </div>
        <label style="display:inline-flex; align-items:center; gap:6px; margin-top:10px; font-weight:500;">
          <input id="stopOnQuotaCheck" type="checkbox" checked />
          Stop crawler automatically once all Brevo accounts reach their limit
        </label>
      </div>

      <div class="section-divider">
        <h2>Configured Brevo Accounts</h2>
        <table>
          <thead>
            <tr><th>Label</th><th>Sender</th><th>API Key</th><th>Sent / Limit</th><th>Actions</th></tr>
          </thead>
          <tbody id="brevoAccountsBody"></tbody>
        </table>
      </div>

      <div class="section-divider">
        <h2>Add &amp; Verify Brevo Account</h2>
        <div class="row" style="margin-bottom:8px;">
          <div style="flex:1 1 140px;"><label>Label</label><input id="bLabel" type="text" placeholder="Brevo #1" /></div>
          <div style="flex:1 1 130px;"><label>Sender Name</label><input id="bName" type="text" value="Nadeem" /></div>
          <div style="flex:1 1 180px;"><label>Verified Email</label><input id="bEmail" type="email" placeholder="you@domain.com" /></div>
          <div style="flex:1 1 200px;"><label>API v3 Key (xkeysib-...)</label><input id="bKey" class="mono-input" type="password" placeholder="xkeysib-..." /></div>
          <button id="testSingleBrevoBtn" class="btn" type="button">Test Key</button>
          <button id="addSingleBrevoBtn" class="btn btn-primary" type="button">Verify &amp; Add</button>
        </div>
        <div id="bKeyIssueHint" class="err-text hidden" style="font-size:12px; margin-bottom:10px;"></div>
        <label>Or Bulk Paste Multiple Accounts (label | sender_name | sender_email | xkeysib-... per line)</label>
        <textarea id="bulkBrevoText" placeholder="Account 1 | Nadeem | nadeem1@domain.com | xkeysib-..."></textarea>
        <div style="margin-top:8px; text-align:right;">
          <button id="addBulkBrevoBtn" class="btn" type="button">Import Multiple Accounts</button>
        </div>
      </div>

      <div class="section-divider">
        <h2>Recent Sent Outbox</h2>
        <table>
          <thead><tr><th>Store</th><th>Recipient</th><th>Account</th><th>Subject</th><th>Status</th></tr></thead>
          <tbody id="outboxBody"></tbody>
        </table>
      </div>
    </div>
  </div>

  <div id="composerModal" class="modal-backdrop hidden">
    <div class="modal" style="max-width:640px;">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px;">
        <h2 id="composerTitle">Compose AI Email</h2>
        <button id="closeComposerBtn" class="btn" type="button">Close</button>
      </div>
      <div class="row" style="margin-bottom:10px;">
        <div style="flex:1 1 260px;"><label>Recipient Email</label><input id="compTo" type="email" /></div>
        <button id="regenAiBtn" class="btn" type="button">Regenerate AI Copy</button>
      </div>
      <div style="margin-bottom:10px;"><label>Subject</label><input id="compSubject" type="text" /></div>
      <div style="margin-bottom:10px;"><label>Body</label><textarea id="compBody" rows="10"></textarea></div>
      <div id="compFeedback" class="muted" style="margin-bottom:10px;"></div>
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <button id="fixBrevoFromCompBtn" class="btn hidden" type="button">Fix Brevo API Key</button>
        <button id="sendCompBtn" class="btn btn-primary" type="button" style="margin-left:auto;">Send via Brevo</button>
      </div>
    </div>
  </div>

  <script>
    let allStores = [];
    let outreachState = { settings: {}, accounts: [], outbox: [], geminiConfigured: false };
    let currentFilter = 'all';
    let currentMode = 'google-continuous';
    let currentJobId = null;
    let pollTimer = null;
    let activeStoreForCompose = null;

    function safeHref(url, prefix) {
      if (!url) return null;
      if (prefix === 'mailto:' && !url.includes('://')) return 'mailto:' + url;
      try {
        const u = new URL(url);
        if (u.protocol === 'http:' || u.protocol === 'https:') return u.href;
      } catch (e) {}
      return null;
    }

    function el(tag, text, cls) {
      const node = document.createElement(tag);
      if (text !== undefined && text !== null) node.textContent = String(text);
      if (cls) node.className = cls;
      return node;
    }

    async function loadOutreachState() {
      const res = await fetch('/api/outreach/state');
      if (!res.ok) return;
      outreachState = await res.json();
      const accounts = outreachState.accounts || [];
      const active = accounts.find(a => a.is_active && a.sent_count < a.daily_limit) || accounts.find(a => a.sent_count < a.daily_limit) || accounts[0];
      const remaining = accounts.reduce((s, a) => s + Math.max(0, (a.daily_limit || 250) - (a.sent_count || 0)), 0);
      const badge = active ? `${active.sent_count}/${active.daily_limit}` : 'Setup';
      document.getElementById('brevoQuotaBadge').textContent = badge;
      document.getElementById('outreachQuotaLabel').textContent = active
        ? `${active.label}: ${active.sent_count}/${active.daily_limit} (${remaining} left)`
        : 'No Brevo accounts configured';
      renderBrevoModal();
    }

    let editingAccountId = null;

    function detectBrevoKeyIssueJS(rawKey) {
      let s = (rawKey || '').replace(/[\u200B\uFEFF]/g, '').replace(/^["'`\s]+|["'`\s]+$/g, '');
      for (const prefix of ['api-key:', 'x-api-key:', 'authorization:', 'bearer ']) {
        if (s.toLowerCase().startsWith(prefix)) s = s.slice(prefix.length).trim();
      }
      s = s.replace(/^["'`\s]+|["'`\s]+$/g, '').replace(/\s+/g, '');
      if (!s) return null;
      if (s.startsWith('xsmtpsib-')) {
        return 'This looks like a Brevo SMTP key (xsmtpsib-...). Switch to Brevo → SMTP & API → API Keys tab and generate an xkeysib-... key.';
      }
      if (s.includes('••••') || s.includes('***') || (s.startsWith('xkeysib-') && s.length < 28)) {
        return 'This looks like a masked or truncated Brevo key. Copy the full xkeysib-... key immediately when generated.';
      }
      return null;
    }

    function setBrevoFeedback(type, msg) {
      const box = document.getElementById('brevoFeedback');
      if (!msg) {
        box.className = 'banner hidden';
        box.textContent = '';
        return;
      }
      const cls = type === 'err' ? 'banner banner-err' : (type === 'warn' ? 'banner banner-warn' : 'banner banner-ok');
      box.className = cls;
      box.textContent = msg;
    }

    function renderBrevoModal() {
      const st = outreachState.settings || {};
      document.getElementById('autoSwitchSelect').value = st.multi_account_auto_switch === false ? '0' : '1';
      document.getElementById('perLimitInput').value = st.per_account_limit || 250;
      document.getElementById('signoffInput').value = st.signoff_name || 'Nadeem';
      document.getElementById('stopOnQuotaCheck').checked = st.stop_hunt_on_quota !== false;
      document.getElementById('geminiNote').textContent = outreachState.geminiConfigured
        ? 'Gemini AI personalization ready via GEMINI_API_KEY environment variable.'
        : 'Set GEMINI_API_KEY in your shell environment before running app.py to enable Gemini AI personalization.';

      const abody = document.getElementById('brevoAccountsBody');
      abody.innerHTML = '';
      const accounts = outreachState.accounts || [];
      if (accounts.length === 0) {
        const tr = document.createElement('tr');
        const td = el('td', 'No Brevo accounts saved yet. Add and verify your xkeysib-... API v3 key below.', 'muted');
        td.colSpan = 5;
        tr.appendChild(td);
        abody.appendChild(tr);
      } else {
        accounts.forEach(acc => {
          const tr = document.createElement('tr');
          tr.appendChild(el('td', acc.label + (acc.is_active ? ' (Active)' : '')));
          tr.appendChild(el('td', `${acc.sender_name} <${acc.sender_email}>`, 'mono'));
          tr.appendChild(el('td', acc.api_key_masked, 'mono'));
          tr.appendChild(el('td', `${acc.sent_count} / ${acc.daily_limit}`, 'mono'));
          const td = document.createElement('td');

          const testBtn = el('button', 'Test', 'btn');
          testBtn.style.padding = '3px 8px';
          testBtn.onclick = async () => {
            setBrevoFeedback('warn', `Testing ${acc.label}...`);
            const res = await fetch('/api/brevo/verify', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ id: acc.id }),
            });
            const data = await res.json();
            if (!res.ok || !data.ok) {
              setBrevoFeedback('err', data.error || 'Key verification failed.');
            } else if (data.warning) {
              setBrevoFeedback('warn', `${acc.label}: ${data.warning}`);
            } else {
              setBrevoFeedback('ok', `Verified "${acc.label}" (${data.brevo_email || acc.sender_email})${data.credits !== null && data.credits !== undefined ? ` — ${data.credits} credits left` : ''}.`);
            }
          };

          const editBtn = el('button', 'Edit', 'btn');
          editBtn.style.padding = '3px 8px';
          editBtn.style.marginLeft = '4px';
          editBtn.onclick = () => {
            editingAccountId = editingAccountId === acc.id ? null : acc.id;
            renderBrevoModal();
          };

          const useBtn = el('button', 'Use', 'btn');
          useBtn.style.padding = '3px 8px';
          useBtn.style.marginLeft = '4px';
          useBtn.onclick = async () => { await fetch(`/api/brevo/accounts/${acc.id}/activate`, { method: 'POST' }); await loadOutreachState(); };

          const rstBtn = el('button', 'Reset', 'btn');
          rstBtn.style.padding = '3px 8px';
          rstBtn.style.marginLeft = '4px';
          rstBtn.onclick = async () => { await fetch(`/api/brevo/accounts/${acc.id}/reset`, { method: 'POST' }); await loadOutreachState(); };

          const delBtn = el('button', 'Del', 'btn');
          delBtn.style.padding = '3px 8px';
          delBtn.style.marginLeft = '4px';
          delBtn.onclick = async () => { await fetch(`/api/brevo/accounts/${acc.id}`, { method: 'DELETE' }); await loadOutreachState(); };

          td.append(testBtn, editBtn, useBtn, rstBtn, delBtn);
          tr.appendChild(td);
          abody.appendChild(tr);

          if (editingAccountId === acc.id) {
            const editTr = document.createElement('tr');
            const editTd = document.createElement('td');
            editTd.colSpan = 5;
            editTd.style.background = '#fafaf9';
            const wrap = document.createElement('div');
            wrap.className = 'row';
            const lblIn = el('input', '', ''); lblIn.type = 'text'; lblIn.value = acc.label; lblIn.style.flex = '1 1 140px'; lblIn.placeholder = 'Label';
            const emIn = el('input', '', 'mono-input'); emIn.type = 'email'; emIn.value = acc.sender_email; emIn.style.flex = '1 1 180px'; emIn.placeholder = 'Verified Sender Email';
            const keyIn = el('input', '', 'mono-input'); keyIn.type = 'password'; keyIn.style.flex = '1 1 210px'; keyIn.placeholder = 'Paste new xkeysib-... key';
            const saveBtn = el('button', 'Verify & Save', 'btn btn-primary');
            saveBtn.style.padding = '6px 10px';
            saveBtn.onclick = async () => {
              const issue = detectBrevoKeyIssueJS(keyIn.value);
              if (issue) { setBrevoFeedback('err', issue); return; }
              setBrevoFeedback('warn', `Verifying updated credentials for ${acc.label}...`);
              const res = await fetch(`/api/brevo/accounts/${acc.id}/update`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ label: lblIn.value, sender_email: emIn.value, api_key: keyIn.value }),
              });
              const data = await res.json();
              if (!res.ok || data.error) {
                setBrevoFeedback('err', data.error || 'Failed to verify updated key.');
                return;
              }
              editingAccountId = null;
              setBrevoFeedback('ok', `Updated and verified "${lblIn.value}".`);
              await loadOutreachState();
            };
            const cancelBtn = el('button', 'Cancel', 'btn');
            cancelBtn.style.padding = '6px 10px';
            cancelBtn.onclick = () => { editingAccountId = null; renderBrevoModal(); };
            wrap.append(lblIn, emIn, keyIn, saveBtn, cancelBtn);
            editTd.appendChild(wrap);
            editTr.appendChild(editTd);
            abody.appendChild(editTr);
          }
        });
      }

      const obody = document.getElementById('outboxBody');
      obody.innerHTML = '';
      (outreachState.outbox || []).slice(0, 50).forEach(o => {
        const tr = document.createElement('tr');
        tr.appendChild(el('td', o.store_name || o.domain));
        tr.appendChild(el('td', o.recipient_email, 'mono'));
        tr.appendChild(el('td', o.account_label));
        tr.appendChild(el('td', o.subject));
        const stTd = document.createElement('td');
        stTd.appendChild(el('div', o.status === 'sent' ? 'Sent' : 'Failed', o.status === 'sent' ? 'match-text' : 'err-text'));
        if (o.status !== 'sent' && o.error_message) {
          stTd.appendChild(el('div', o.error_message, 'err-text muted'));
        }
        tr.appendChild(stTd);
        obody.appendChild(tr);
      });
    }

    async function loadStores() {
      const res = await fetch('/api/stores');
      const data = await res.json();
      allStores = data.stores || [];
      const packSelect = document.getElementById('packSelect');
      if (packSelect.options.length === 0 && Array.isArray(data.packs)) {
        data.packs.forEach(p => {
          const opt = document.createElement('option');
          opt.value = p;
          opt.textContent = p;
          packSelect.appendChild(opt);
        });
      }
      renderTable();
    }

    async function openComposer(store) {
      activeStoreForCompose = store;
      document.getElementById('composerTitle').textContent = 'AI Outreach — ' + (store.name || store.domain);
      document.getElementById('compTo').value = store.primary_email || (store.all_emails || [])[0] || '';
      document.getElementById('compSubject').value = '';
      document.getElementById('compBody').value = '';
      document.getElementById('compFeedback').textContent = 'Generating personalized email with Gemini AI...';
      document.getElementById('composerModal').classList.remove('hidden');
      const res = await fetch('/api/outreach/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ storeId: store.id }),
      });
      const data = await res.json();
      if (!res.ok) {
        document.getElementById('compFeedback').textContent = data.error || 'Gemini generation failed';
        return;
      }
      document.getElementById('compSubject').value = data.subject || '';
      document.getElementById('compBody').value = data.body || '';
      document.getElementById('compFeedback').textContent = 'Ready to send via Brevo.';
    }

    function renderTable() {
      const q = (document.getElementById('searchBox').value || '').toLowerCase().trim();
      const filtered = allStores.filter(s => {
        if (currentFilter === 'mixed' && !s.has_mixed_stock) return false;
        if (currentFilter === 'small' && s.store_scale !== 'Small / Indie') return false;
        if (currentFilter === 'email' && !s.primary_email) return false;
        if (q) {
          const hay = [s.name, s.url, s.primary_email, ...(s.all_emails || []), ...(s.phones || []), s.store_scale || ''].join(' ').toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      document.getElementById('statTotal').textContent = String(allStores.length);
      document.getElementById('statMixed').textContent = String(allStores.filter(s => s.has_mixed_stock).length);
      document.getElementById('statEmails').textContent = String(allStores.filter(s => s.primary_email).length);
      document.getElementById('statZero').textContent = String(allStores.reduce((acc, s) => acc + (s.zero_stock_count || 0), 0));

      const tbody = document.getElementById('tableBody');
      tbody.innerHTML = '';

      if (filtered.length === 0) {
        const tr = document.createElement('tr');
        const td = el('td', 'No stores match the current view. Start Continuous Hunt above to populate live results.', 'muted');
        td.colSpan = 8;
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      filtered.forEach(s => {
        const tr = document.createElement('tr');

        const nameTd = document.createElement('td');
        nameTd.appendChild(el('div', s.name || s.domain, ''));
        nameTd.appendChild(el('div', [s.store_scale, s.discovery_source].filter(Boolean).join(' · '), 'muted'));
        tr.appendChild(nameTd);

        const urlTd = document.createElement('td');
        const href = safeHref(s.url);
        if (href) {
          const a = el('a', s.url, 'mono');
          a.href = href;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          urlTd.appendChild(a);
        } else {
          urlTd.appendChild(el('span', s.url, 'mono'));
        }
        tr.appendChild(urlTd);

        const emailTd = document.createElement('td');
        if (s.primary_email) {
          const a = el('a', s.primary_email, 'mono');
          a.href = 'mailto:' + s.primary_email;
          emailTd.appendChild(a);
        } else {
          emailTd.appendChild(el('span', 'Not found', 'muted'));
        }
        tr.appendChild(emailTd);

        const contactTd = document.createElement('td');
        const lines = [];
        if (s.all_emails && s.all_emails.length > 1) lines.push('Emails: ' + s.all_emails.join(', '));
        if (s.phones && s.phones.length > 0) lines.push('Phone: ' + s.phones.join(', '));
        if (s.socials && Object.keys(s.socials).length > 0) {
          lines.push('Social: ' + Object.entries(s.socials).map(([k, v]) => k + ' (' + v + ')').join(' · '));
        }
        if (s.addresses && s.addresses.length > 0) lines.push('Addr: ' + s.addresses[0]);
        if (lines.length === 0) {
          contactTd.appendChild(el('span', '—', 'muted'));
        } else {
          lines.forEach(l => contactTd.appendChild(el('div', l, 'muted')));
        }
        tr.appendChild(contactTd);

        tr.appendChild(el('td', s.orderable_count ?? 0, 'num'));
        tr.appendChild(el('td', s.zero_stock_count ?? 0, 'num'));

        const statusTd = document.createElement('td');
        const isWarn = s.is_shopify || (s.status || '').startsWith('Bot Protected') || (s.status || '').startsWith('Rate-Limited');
        const cls = s.has_mixed_stock ? 'match-text' : (isWarn ? 'warn-text' : 'err-text');
        statusTd.appendChild(el('div', s.status, cls));
        if (s.has_mixed_stock) {
          statusTd.appendChild(el('div', `${s.interleaved_transitions ?? 0} switches · ${s.in_between_zero_count ?? 0} in-between`, 'muted'));
        }
        if (s.outreach_status === 'sent') {
          statusTd.appendChild(el('div', 'Emailed via ' + (s.outreach_account || 'Brevo'), 'match-text'));
        } else if (s.outreach_status === 'failed' && s.outreach_error) {
          statusTd.appendChild(el('div', s.outreach_error, 'err-text muted'));
        }
        tr.appendChild(statusTd);

        const actTd = document.createElement('td');
        if (s.primary_email || (s.all_emails && s.all_emails.length > 0)) {
          const emailBtn = el('button', 'Email', 'btn');
          emailBtn.style.padding = '4px 10px';
          emailBtn.style.marginRight = '4px';
          emailBtn.onclick = () => openComposer(s);
          actTd.appendChild(emailBtn);
        }
        const delBtn = el('button', 'Remove', 'btn');
        delBtn.style.padding = '4px 10px';
        delBtn.onclick = async () => {
          await fetch('/api/stores/' + s.id, { method: 'DELETE' });
          await loadStores();
        };
        actTd.appendChild(delBtn);
        tr.appendChild(actTd);

        tbody.appendChild(tr);
      });
    }

    function setRunningUI(running) {
      document.getElementById('huntGoogleBtn').classList.toggle('hidden', running);
      const stopBtn = document.getElementById('stopHuntBtn');
      stopBtn.classList.toggle('hidden', !running);
      if (!running) {
        stopBtn.disabled = false;
        stopBtn.textContent = 'Stop Scanning';
      }
      document.getElementById('huntUrlsBtn').disabled = running;
      document.getElementById('huntCuratedBtn').disabled = running;
    }

    async function startHunt(payload) {
      const errBox = document.getElementById('errorBanner');
      errBox.classList.add('hidden');
      const res = await fetch('/api/hunt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, autoSend: document.getElementById('autoSendCheck').checked }),
      });
      const data = await res.json();
      if (!res.ok) {
        errBox.textContent = data.error || 'Hunt failed to start';
        errBox.classList.remove('hidden');
        return;
      }
      currentJobId = data.job_id;
      setRunningUI(true);
      document.getElementById('stopHuntBtn').disabled = false;
      document.getElementById('stopHuntBtn').textContent = 'Stop Scanning';
      document.getElementById('liveBar').classList.remove('hidden');
      document.getElementById('progressLabel').textContent = 'Starting continuous hunt...';
      pollJob(data.job_id);
    }

    function pollJob(jobId) {
      if (pollTimer) clearInterval(pollTimer);
      const check = async () => {
        if (currentJobId !== jobId) return;
        try {
          const res = await fetch('/api/hunt/' + jobId);
          if (currentJobId !== jobId) return;
          if (!res.ok) {
            if (res.status === 404 && pollTimer) {
              clearInterval(pollTimer);
              pollTimer = null;
              setRunningUI(false);
            }
            return;
          }
          const job = await res.json();
          if (currentJobId !== jobId) return;
          await loadStores();
          await loadOutreachState();
          if (currentJobId !== jobId) return;
          document.getElementById('progressLabel').textContent = job.message || 'Scanning stores...';
          document.getElementById('progressCounts').textContent =
            (job.total > 0 ? `${job.completed} / ${job.total}` : `${job.completed} scanned`) +
            (job.emailsSent ? ` · ${job.emailsSent} emailed` : '');
          if (job.done) {
            clearInterval(pollTimer);
            pollTimer = null;
            setRunningUI(false);
          }
        } catch (e) {}
      };
      check();
      pollTimer = setInterval(check, 800);
    }

    document.querySelectorAll('[data-mode]').forEach(btn => {
      btn.addEventListener('click', () => {
        currentMode = btn.getAttribute('data-mode');
        document.querySelectorAll('[data-mode]').forEach(b => b.classList.toggle('active', b === btn));
        document.getElementById('modeGoogle').classList.toggle('hidden', currentMode !== 'google-continuous');
        document.getElementById('modeUrls').classList.toggle('hidden', currentMode !== 'urls');
        document.getElementById('modeCurated').classList.toggle('hidden', currentMode !== 'curated');
      });
    });

    document.querySelectorAll('[data-filter]').forEach(btn => {
      btn.addEventListener('click', () => {
        currentFilter = btn.getAttribute('data-filter');
        document.querySelectorAll('[data-filter]').forEach(b => b.classList.toggle('active', b === btn));
        renderTable();
      });
    });

    document.getElementById('searchBox').addEventListener('input', renderTable);

    document.getElementById('huntGoogleBtn').addEventListener('click', () => {
      startHunt({
        mode: 'google-continuous',
        dork: document.getElementById('dorkInput').value,
        query: document.getElementById('extraInput').value,
        concurrency: Number(document.getElementById('googleThreads').value || 4),
        allowFallback: document.getElementById('fallbackCheck').checked,
        rescan: document.getElementById('rescanCheck').checked,
      });
    });

    document.getElementById('stopHuntBtn').addEventListener('click', async () => {
      if (!currentJobId) return;
      const stopBtn = document.getElementById('stopHuntBtn');
      stopBtn.disabled = true;
      stopBtn.textContent = 'Stopping...';
      document.getElementById('progressLabel').textContent = 'Stopping continuous hunt cleanly...';
      await fetch('/api/hunt/' + currentJobId + '/stop', { method: 'POST' });
    });

    document.getElementById('huntUrlsBtn').addEventListener('click', () => {
      startHunt({ mode: 'urls', targets: document.getElementById('urlsInput').value });
    });

    document.getElementById('huntCuratedBtn').addEventListener('click', () => {
      startHunt({
        mode: 'curated',
        pack: document.getElementById('packSelect').value,
        limit: Number(document.getElementById('curatedLimit').value || 8),
      });
    });

    document.getElementById('clearBtn').addEventListener('click', async () => {
      await fetch('/api/stores/clear', { method: 'POST' });
      await loadStores();
    });

    const openBrevo = () => { loadOutreachState(); document.getElementById('brevoModal').classList.remove('hidden'); };
    document.getElementById('brevoBtn').addEventListener('click', openBrevo);
    document.getElementById('openBrevoInlineBtn').addEventListener('click', openBrevo);
    document.getElementById('closeBrevoBtn').addEventListener('click', () => document.getElementById('brevoModal').classList.add('hidden'));
    document.getElementById('closeComposerBtn').addEventListener('click', () => document.getElementById('composerModal').classList.add('hidden'));

    document.getElementById('saveSettingsBtn').addEventListener('click', async () => {
      await fetch('/api/outreach/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          multi_account_auto_switch: document.getElementById('autoSwitchSelect').value === '1',
          per_account_limit: Number(document.getElementById('perLimitInput').value || 250),
          signoff_name: document.getElementById('signoffInput').value || 'Nadeem',
          stop_hunt_on_quota: document.getElementById('stopOnQuotaCheck').checked,
        }),
      });
      await loadOutreachState();
    });

    document.getElementById('bKey').addEventListener('input', () => {
      const hint = detectBrevoKeyIssueJS(document.getElementById('bKey').value);
      const elHint = document.getElementById('bKeyIssueHint');
      if (hint) {
        elHint.textContent = hint;
        elHint.classList.remove('hidden');
      } else {
        elHint.textContent = '';
        elHint.classList.add('hidden');
      }
    });

    document.getElementById('testSingleBrevoBtn').addEventListener('click', async () => {
      const key = document.getElementById('bKey').value;
      const email = document.getElementById('bEmail').value;
      const issue = detectBrevoKeyIssueJS(key);
      if (issue) { setBrevoFeedback('err', issue); return; }
      if (!key.trim()) { setBrevoFeedback('err', 'Paste your Brevo API v3 key (xkeysib-...) first.'); return; }
      setBrevoFeedback('warn', 'Testing API key with Brevo...');
      const res = await fetch('/api/brevo/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: key, sender_email: email }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setBrevoFeedback('err', data.error || 'Key verification failed.');
      } else if (data.warning) {
        setBrevoFeedback('warn', data.warning);
      } else {
        setBrevoFeedback('ok', `Verified! Connected to Brevo (${data.brevo_email || email})${data.credits !== null && data.credits !== undefined ? ` — ${data.credits} credits left` : ''}.`);
      }
    });

    document.getElementById('addSingleBrevoBtn').addEventListener('click', async () => {
      const key = document.getElementById('bKey').value;
      const issue = detectBrevoKeyIssueJS(key);
      if (issue) { setBrevoFeedback('err', issue); return; }
      setBrevoFeedback('warn', 'Verifying Brevo key before saving...');
      const res = await fetch('/api/brevo/accounts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          label: document.getElementById('bLabel').value,
          sender_name: document.getElementById('bName').value,
          sender_email: document.getElementById('bEmail').value,
          api_key: key,
        }),
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        setBrevoFeedback('err', data.error || 'Could not add Brevo account.');
        return;
      }
      document.getElementById('bKey').value = '';
      document.getElementById('bKeyIssueHint').classList.add('hidden');
      setBrevoFeedback(data.warning ? 'warn' : 'ok', data.warning || 'Brevo account verified and activated!');
      await loadOutreachState();
    });

    document.getElementById('addBulkBrevoBtn').addEventListener('click', async () => {
      const bulkText = document.getElementById('bulkBrevoText').value;
      if (!bulkText.trim()) return;
      const res = await fetch('/api/brevo/accounts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bulkText }),
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        setBrevoFeedback('err', data.error || 'Failed to import bulk accounts.');
        return;
      }
      document.getElementById('bulkBrevoText').value = '';
      setBrevoFeedback('ok', `Imported ${(data.added || []).length} Brevo account(s). Use Test on any row to verify live.`);
      await loadOutreachState();
    });

    document.getElementById('regenAiBtn').addEventListener('click', () => {
      if (activeStoreForCompose) openComposer(activeStoreForCompose);
    });

    document.getElementById('fixBrevoFromCompBtn').addEventListener('click', () => {
      document.getElementById('composerModal').classList.add('hidden');
      openBrevo();
    });

    document.getElementById('sendCompBtn').addEventListener('click', async () => {
      if (!activeStoreForCompose) return;
      document.getElementById('fixBrevoFromCompBtn').classList.add('hidden');
      document.getElementById('compFeedback').textContent = 'Sending via Brevo...';
      const res = await fetch('/api/outreach/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          storeId: activeStoreForCompose.id,
          recipientEmail: document.getElementById('compTo').value,
          subject: document.getElementById('compSubject').value,
          body: document.getElementById('compBody').value,
        }),
      });
      const data = await res.json();
      document.getElementById('compFeedback').textContent = data.ok
        ? `Sent via ${data.account_label} (${data.sent_count}/${data.daily_limit})`
        : (data.error || 'Failed to send');
      if (!data.ok && String(data.error || '').toLowerCase().match(/401|key not found|smtp|api key/)) {
        document.getElementById('fixBrevoFromCompBtn').classList.remove('hidden');
      }
      await loadOutreachState();
      await loadStores();
    });

    loadStores();
    loadOutreachState();
  </script>
</body>
</html>
"""


def _launch_hunt_job(job_id: str, payload: Dict[str, Any], stop_event: threading.Event) -> None:
    mode = payload.get("mode", "google-continuous")
    limit = max(1, min(int(payload.get("limit") or 10), 30))
    concurrency = max(1, min(int(payload.get("concurrency") or 4), 6))
    auto_send = bool(payload.get("autoSend", False))

    if mode == "google-continuous":
        dork = str(payload.get("dork") or DEFAULT_GOOGLE_DORK).strip()
        extra = str(payload.get("query") or "").strip()
        allow_fallback = bool(payload.get("allowFallback", True))
        rescan = bool(payload.get("rescan", False))

        def _on_evt(evt: Dict[str, Any]) -> None:
            etype = evt.get("event")
            with JOBS_LOCK:
                if etype == "searching":
                    JOBS[job_id]["message"] = evt.get("message", "Searching Google...")
                elif etype == "google_rate_limit":
                    cd = evt.get("cooldown_remaining") or 0
                    JOBS[job_id]["message"] = evt.get("message", f"Google 429 cooldown ({cd}s); continuing discovery...")
                elif etype == "store_scanned":
                    st = evt.get("store") or {}
                    JOBS[job_id]["completed"] = int(evt.get("scanned") or 0)
                    JOBS[job_id]["message"] = (
                        f"Scanned {st.get('name') or st.get('domain')} "
                        f"({st.get('status')}) via {evt.get('source')}"
                    )
                elif etype == "email_sent":
                    JOBS[job_id]["emailsSent"] = int(JOBS[job_id].get("emailsSent") or 0) + 1
                    JOBS[job_id]["message"] = f"Sent AI pitch to {evt.get('recipient_email')} ({evt.get('sent_count')}/{evt.get('daily_limit')})"
                elif etype == "email_limit_reached":
                    JOBS[job_id]["message"] = evt.get("message", "Brevo limit reached.")
                elif etype == "email_error":
                    JOBS[job_id]["message"] = evt.get("error", "Email error")
                elif etype == "idle_wait":
                    JOBS[job_id]["message"] = evt.get("message", "Waiting for next discovery batch...")
                elif etype == "stopped":
                    JOBS[job_id]["done"] = True
                    JOBS[job_id]["message"] = evt.get("message", "Stopped by user.")

        try:
            run_continuous_google_hunt(
                db=DB,
                stop_event=stop_event,
                base_dork=dork,
                extra_filter=extra,
                concurrency=concurrency,
                allow_fallback=allow_fallback,
                rescan_existing=rescan,
                auto_send=auto_send,
                on_event=_on_evt,
            )
        except Exception as exc:
            with JOBS_LOCK:
                JOBS[job_id]["message"] = f"Hunt stopped: {exc}"
        finally:
            with JOBS_LOCK:
                JOBS[job_id]["done"] = True
        return

    with JOBS_LOCK:
        JOBS[job_id]["message"] = "Resolving storefront targets..."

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
            for vals in CURATED_NICHE_PACKS.values():
                targets.extend(vals)
            targets = targets[:limit]

    with JOBS_LOCK:
        JOBS[job_id]["total"] = len(targets)
        JOBS[job_id]["message"] = f"Scanning {len(targets)} storefronts..." if targets else "No targets found"

    if targets:
        quota_halted = {"val": False}

        def _on_progress(done: int, total: int, rec: Dict[str, Any]) -> None:
            with JOBS_LOCK:
                JOBS[job_id]["completed"] = done
                JOBS[job_id]["total"] = total
                JOBS[job_id]["message"] = f"Scanned {rec.get('name') or rec.get('domain')} ({done}/{total})"
            if auto_send and not quota_halted["val"] and rec.get("has_mixed_stock") and rec.get("primary_email"):
                res = send_personalized_email_with_db(DB, rec)
                if res.get("ok"):
                    with JOBS_LOCK:
                        JOBS[job_id]["emailsSent"] = int(JOBS[job_id].get("emailsSent") or 0) + 1
                elif res.get("stopped_due_to_limit"):
                    quota_halted["val"] = True
                    if DB.get_outreach_settings().get("stop_hunt_on_quota", True):
                        stop_event.set()

        run_hunt_batch(
            targets,
            DB,
            concurrency=concurrency,
            max_products=1000,
            discovery_source=source_label,
            stop_event=stop_event,
            on_progress=_on_progress,
        )

    with JOBS_LOCK:
        JOBS[job_id]["done"] = True
        JOBS[job_id]["message"] = f"Completed scan of {len(targets)} storefronts"


class HunterRequestHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, data: Any) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/":
            raw = HTML_UI.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/stores":
            self._send_json(200, {
                "stores": DB.list_stores(),
                "packs": list(CURATED_NICHE_PACKS.keys()),
                "default_dork": DEFAULT_GOOGLE_DORK,
            })
            return

        if path == "/api/outreach/state":
            self._send_json(200, {
                "settings": DB.get_outreach_settings(),
                "accounts": DB.list_brevo_accounts(),
                "outbox": DB.list_outbox(limit=200),
                "geminiConfigured": bool((os.environ.get("GEMINI_API_KEY") or "").strip()),
            })
            return

        if path.startswith("/api/hunt/"):
            job_id = path.split("/api/hunt/", 1)[1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
            if not job:
                self._send_json(404, {"error": "Job not found"})
                return
            self._send_json(200, job)
            return

        if path == "/api/export/csv":
            csv_bytes = DB.export_csv_text().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="shopify_stockmix_leads.csv"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, 1_000_000)) if length > 0 else b"{}"

        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON body"})
            return

        if path == "/api/stores/clear":
            cleared = DB.clear_stores()
            self._send_json(200, {"cleared": cleared})
            return

        if path == "/api/outreach/settings":
            updated = DB.update_outreach_settings(payload if isinstance(payload, dict) else {})
            self._send_json(200, {"settings": updated})
            return

        if path == "/api/outreach/clear":
            self._send_json(200, {"cleared": DB.clear_outbox()})
            return

        if path == "/api/brevo/verify":
            raw_id = payload.get("id")
            api_key = normalize_brevo_api_key(str(payload.get("api_key") or payload.get("apiKey") or ""))
            sender_email = str(payload.get("sender_email") or payload.get("senderEmail") or "").strip()
            if raw_id is not None and not api_key:
                try:
                    existing = DB.get_brevo_account(int(raw_id), include_secret=True)
                except ValueError:
                    existing = None
                if not existing:
                    self._send_json(404, {"ok": False, "error": "Brevo account not found"})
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
                if not to_add and not payload.get("skipVerify"):
                    check = verify_brevo_account(single_key, sender_email=single_email)
                    if not check.get("ok"):
                        self._send_json(400, {"error": check.get("error") or "Invalid Brevo API key.", "code": check.get("code")})
                        return
                    warning_msg = str(check.get("warning") or "")
                    activate_first = True
                to_add.append({
                    "label": payload.get("label") or f"Brevo ({single_email})",
                    "sender_name": payload.get("sender_name") or payload.get("senderName") or settings.get("signoff_name") or "Nadeem",
                    "sender_email": single_email,
                    "api_key": single_key,
                    "daily_limit": payload.get("daily_limit") or payload.get("dailyLimit") or default_limit,
                })
            added = DB.add_brevo_accounts(to_add, activate_first=activate_first)
            if not added:
                self._send_json(400, {"error": "No valid Brevo credentials found."})
                return
            self._send_json(200, {"added": added, "accounts": DB.list_brevo_accounts(), "warning": warning_msg})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/update"):
            raw_id = path[len("/api/brevo/accounts/") : -len("/update")]
            try:
                acc_id = int(raw_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid Brevo account ID"})
                return
            existing = DB.get_brevo_account(acc_id, include_secret=True)
            if not existing:
                self._send_json(404, {"error": "Brevo account not found"})
                return
            raw_new_key = str(payload.get("api_key") or payload.get("apiKey") or "")
            new_key = normalize_brevo_api_key(raw_new_key) if raw_new_key.strip() else str(existing.get("api_key") or "")
            new_email = str(payload.get("sender_email") or payload.get("senderEmail") or existing.get("sender_email") or "").strip()
            new_name = payload.get("sender_name") if payload.get("sender_name") is not None else payload.get("senderName")
            check: Dict[str, Any] = {"ok": True}
            if not payload.get("skipVerify"):
                check = verify_brevo_account(new_key, sender_email=new_email)
                if not check.get("ok"):
                    self._send_json(400, {"error": check.get("error") or "Invalid Brevo API key.", "code": check.get("code")})
                    return
            updated = DB.update_brevo_account(
                acc_id,
                label=payload.get("label"),
                sender_name=new_name,
                sender_email=new_email,
                api_key=new_key if raw_new_key.strip() else None,
            )
            if check.get("ok"):
                DB.set_active_brevo_account(acc_id)
            self._send_json(200, {"ok": True, "account": updated, "accounts": DB.list_brevo_accounts(), "verification": check})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/activate"):
            raw_id = path[len("/api/brevo/accounts/") : -len("/activate")]
            try:
                ok = DB.set_active_brevo_account(int(raw_id))
            except ValueError:
                ok = False
            self._send_json(200, {"ok": ok, "accounts": DB.list_brevo_accounts()})
            return

        if path.startswith("/api/brevo/accounts/") and path.endswith("/reset"):
            raw_id = path[len("/api/brevo/accounts/") : -len("/reset")]
            try:
                ok = DB.reset_brevo_account_count(int(raw_id))
            except ValueError:
                ok = False
            self._send_json(200, {"ok": ok, "accounts": DB.list_brevo_accounts()})
            return

        if path == "/api/outreach/preview":
            store_id = int(payload.get("storeId") or 0)
            store = DB.get_store(store_id)
            if not store:
                self._send_json(404, {"error": "Store not found"})
                return
            try:
                res = generate_personalized_email_gemini(store, DB.get_outreach_settings())
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
            return

        if path == "/api/outreach/send":
            store_id = int(payload.get("storeId") or 0)
            store = DB.get_store(store_id)
            if not store:
                self._send_json(404, {"ok": False, "error": "Store not found"})
                return
            res = send_personalized_email_with_db(
                DB,
                store,
                recipient_email=payload.get("recipientEmail"),
                subject=payload.get("subject"),
                body=payload.get("body"),
            )
            self._send_json(200 if res.get("ok") else (429 if res.get("stopped_due_to_limit") else 400), res)
            return

        if path.startswith("/api/hunt/") and path.endswith("/stop"):
            job_id = path[len("/api/hunt/") : -len("/stop")]
            with JOBS_LOCK:
                ev = STOP_EVENTS.get(job_id)
                if ev:
                    ev.set()
                    if job_id in JOBS:
                        JOBS[job_id]["message"] = "Stopping hunt cleanly..."
            self._send_json(200, {"stopping": True, "job_id": job_id})
            return

        if path == "/api/hunt":
            mode = payload.get("mode", "google-continuous")
            if mode == "urls" and not str(payload.get("targets") or "").strip():
                self._send_json(400, {"error": "Please enter at least one store domain or URL."})
                return
            if mode == "google-continuous" and not str(payload.get("dork") or "").strip():
                self._send_json(400, {"error": "Please enter a Google search dork query."})
                return

            job_id = str(uuid.uuid4())
            stop_ev = threading.Event()
            with JOBS_LOCK:
                for prev_id, prev_ev in STOP_EVENTS.items():
                    if not JOBS.get(prev_id, {}).get("done", True):
                        prev_ev.set()
                        JOBS[prev_id]["message"] = "Superseded by new hunt..."
                JOBS[job_id] = {
                    "id": job_id,
                    "done": False,
                    "completed": 0,
                    "total": 0,
                    "emailsSent": 0,
                    "message": "Starting Google hunt...",
                }
                STOP_EVENTS[job_id] = stop_ev
            threading.Thread(target=_launch_hunt_job, args=(job_id, payload, stop_ev), daemon=True).start()
            self._send_json(202, {"job_id": job_id})
            return

        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/stores/"):
            raw_id = parsed.path.split("/api/stores/", 1)[1]
            try:
                store_id = int(raw_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid store ID"})
                return
            deleted = DB.delete_store(store_id)
            self._send_json(200, {"deleted": deleted})
            return
        if parsed.path.startswith("/api/brevo/accounts/"):
            raw_id = parsed.path.split("/api/brevo/accounts/", 1)[1]
            try:
                acc_id = int(raw_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid Brevo account ID"})
                return
            self._send_json(200, {"ok": DB.delete_brevo_account(acc_id), "accounts": DB.list_brevo_accounts()})
            return
        self._send_json(404, {"error": "Not found"})


class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser(description="StockMix Hunter Desktop Web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    server = ReusableTCPServer((args.host, args.port), HunterRequestHandler)
    print(f"StockMix Hunter running at {url}")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down StockMix Hunter...")
        server.shutdown()


if __name__ == "__main__":
    main()
