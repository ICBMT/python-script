const $ = (id) => document.getElementById(id);
const PAGE_SIZE = 25;

let allStores = [];
let outreachState = { settings: {}, accounts: [], outbox: [], suppressed: [], gemini: { configured: false, key_count: 0, keys: [] } };
let currentFilter = 'all';
let currentMode = 'google-continuous';
let currentPage = 1;
let currentJobId = null;
let pollTimer = null;
let activeStoreForCompose = null;
let editingAccountId = null;
let settingsDirty = false;
let searchDebounce = null;
let isSending = false;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function button(text, className, onClick, type = 'button') {
  const node = el('button', text, className);
  node.type = type;
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

function validEmail(value) {
  return /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/.test(String(value || '').trim());
}

function safeHref(value) {
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch (_) {
    return null;
  }
}

function setFeedback(node, message, kind = 'warning') {
  if (!node) return;
  if (!message) {
    node.textContent = '';
    node.className = 'feedback hidden';
    return;
  }
  node.textContent = String(message);
  node.className = `feedback feedback-${kind}`;
}

async function requestJson(path, options = {}) {
  const response = await fetch(path, { cache: 'no-store', ...options });
  let data = {};
  try { data = await response.json(); } catch (_) { data = {}; }
  if (!response.ok) {
    const error = new Error(data.error || `Request failed (${response.status})`);
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

function jsonOptions(payload) {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  };
}

function isSuppressed(email) {
  const target = String(email || '').trim().toLowerCase();
  return Boolean(target && (outreachState.suppressed || []).some((item) => String(item.email || '').toLowerCase() === target));
}

function formatDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}

function selectedSettingsTab(name) {
  document.querySelectorAll('[data-settings-tab]').forEach((tab) => {
    const active = tab.dataset.settingsTab === name;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
  });
  $('settingsAi').classList.toggle('hidden', name !== 'ai');
  $('settingsEmail').classList.toggle('hidden', name !== 'email');
  $('settingsSafety').classList.toggle('hidden', name !== 'safety');
}

function openSettings(section = 'ai') {
  selectedSettingsTab(section);
  $('settingsModal').classList.remove('hidden');
  loadOutreachState().catch((error) => setFeedback($('settingsFeedback'), error.message, 'error'));
}

function closeSettings() { $('settingsModal').classList.add('hidden'); }
function openComposerModal() { $('composerModal').classList.remove('hidden'); }
function closeComposerModal() { $('composerModal').classList.add('hidden'); }

function hydrateSettingsForm() {
  if (settingsDirty) return;
  const settings = outreachState.settings || {};
  $('autoSwitchSelect').value = settings.multi_account_auto_switch ? '1' : '0';
  $('perLimitInput').value = settings.per_account_limit || 250;
  $('signoffInput').value = settings.signoff_name || '';
  $('replyToInput').value = settings.reply_to_email || '';
  $('appNameInput').value = settings.app_name || '';
  $('appUrlInput').value = settings.app_url || '';
  $('businessAddressInput').value = settings.business_address || '';
  $('stopOnQuotaCheck').checked = settings.stop_hunt_on_quota !== false;
  $('dailyScheduleEnabled').checked = settings.daily_schedule_enabled === true;
  $('dailyScheduleTime').value = settings.daily_schedule_time || '12:00';
  $('geminiModelInput').value = (outreachState.gemini || {}).model || settings.gemini_model || 'gemini-2.5-flash';
}

function renderGeminiKeys() {
  const list = $('geminiKeysList');
  if (!list) return;
  list.replaceChildren();
  const keys = (outreachState.gemini || {}).keys || [];
  if (!keys.length) {
    if ((outreachState.gemini || {}).source === 'environment') {
      list.appendChild(el('div', 'Using the GEMINI_API_KEY environment variable. No saved Gemini keys yet.', 'row-note'));
    }
    return;
  }
  keys.forEach((key) => {
    const row = document.createElement('div');
    row.className = 'gemini-key-row';
    const meta = document.createElement('div');
    meta.className = 'gemini-key-meta';
    meta.appendChild(el('strong', key.label || `Gemini key ${key.id}`));
    meta.appendChild(el('span', `${key.api_key_masked || '••••'} · ${key.last_status === 'cooldown' ? 'Cooling down' : key.last_status === 'ready' ? 'Ready' : 'Needs attention'}`, 'row-note mono'));
    if (key.last_error) meta.appendChild(el('span', key.last_error, 'row-note gemini-key-error'));
    if (key.cooldown_until) meta.appendChild(el('span', `Retry after ${formatDate(key.cooldown_until)}`, 'row-note'));
    row.appendChild(meta);
    const actions = document.createElement('div');
    actions.className = 'gemini-key-actions';
    actions.appendChild(button('Test', 'button button-outline button-small', async () => {
      try {
        const result = await requestJson(`/api/gemini/keys/${encodeURIComponent(key.id)}/test`, jsonOptions({ model: $('geminiModelInput').value.trim() }));
        outreachState.gemini = result.gemini || outreachState.gemini;
        renderGeminiKeys();
        renderProviderReadiness();
        setFeedback($('settingsFeedback'), `Gemini key “${key.label}” verified.`, 'success');
      } catch (error) {
        if (error.data?.gemini) outreachState.gemini = error.data.gemini;
        renderGeminiKeys();
        setFeedback($('settingsFeedback'), error.data?.check?.error || error.message, 'error');
      }
    }));
    actions.appendChild(button('Remove', 'button button-quiet button-small text-danger', async () => {
      if (!window.confirm(`Remove ${key.label || 'this Gemini key'} from the local workspace?`)) return;
      try {
        await requestJson(`/api/gemini/keys/${encodeURIComponent(key.id)}`, { method: 'DELETE' });
        setFeedback($('settingsFeedback'), 'Gemini key removed.', 'success');
        await loadOutreachState();
      } catch (error) { setFeedback($('settingsFeedback'), error.message, 'error'); }
    }));
    row.appendChild(actions);
    list.appendChild(row);
  });
}

function renderProviderReadiness() {
  const gemini = outreachState.gemini || { configured: false };
  const accounts = outreachState.accounts || [];
  const readyGemini = Boolean(gemini.configured);
  const readyBrevo = accounts.length > 0;
  const keyCount = Number(gemini.key_count || 0);
  const availableKeyCount = Number(gemini.available_key_count ?? (readyGemini ? (keyCount || 1) : 0));
  const coolingDownCount = Number(gemini.cooling_down_count || 0);
  const geminiAvailable = readyGemini && availableKeyCount > 0;
  const gIcon = $('geminiReadinessIcon');
  const bIcon = $('brevoReadinessIcon');
  gIcon.textContent = geminiAvailable ? '✓' : (readyGemini ? '…' : '○');
  bIcon.textContent = readyBrevo ? '✓' : '○';
  gIcon.classList.toggle('ready', geminiAvailable);
  bIcon.classList.toggle('ready', readyBrevo);
  $('geminiReadiness').textContent = geminiAvailable
    ? `${availableKeyCount} key${availableKeyCount === 1 ? '' : 's'} available${gemini.environment_available ? ' · environment fallback' : ''}${coolingDownCount ? ` · ${coolingDownCount} cooling down` : ''} · ${(gemini.model || 'Gemini model')}`
    : (readyGemini ? `No Gemini keys available${coolingDownCount ? ` · ${coolingDownCount} cooling down` : ''}` : 'Add a key to generate editable drafts');
  $('brevoReadiness').textContent = readyBrevo
    ? `${accounts.length} sender${accounts.length === 1 ? '' : 's'} configured`
    : 'Add a verified Brevo sender';
  $('providerSummary').textContent = `${Number(geminiAvailable) + Number(readyBrevo)} of 2 services ready`;
  $('geminiConfigBadge').textContent = geminiAvailable
    ? `Ready · ${availableKeyCount} usable key${availableKeyCount === 1 ? '' : 's'}`
    : (readyGemini ? 'Cooling down' : 'Not configured');
  $('geminiConfigBadge').className = `status-badge ${geminiAvailable ? 'status-good' : (readyGemini ? 'status-warn' : 'status-neutral')}`;
  $('brevoConfigBadge').textContent = readyBrevo ? `${accounts.length} sender${accounts.length === 1 ? '' : 's'} connected` : 'Not configured';
  $('brevoConfigBadge').className = `status-badge ${readyBrevo ? 'status-good' : 'status-neutral'}`;
  $('clearGeminiBtn').classList.toggle('hidden', !keyCount);

  const autoSendReady = geminiAvailable && readyBrevo;
  if (!autoSendReady) $('autoSendCheck').checked = false;
  $('autoSendCheck').disabled = !autoSendReady;
  $('autoSendHelp').textContent = autoSendReady
    ? 'Auto-send is off. If enabled, eligible mixed-stock matches may be sent as soon as a scan finishes; individual drafts will not be reviewed first.'
    : (readyGemini && !geminiAvailable
      ? 'Manual review is on. All Gemini keys are temporarily unavailable; retry a key in Settings or wait for cooldowns to expire.'
      : 'Manual review is on. Configure Gemini and add a Brevo sender in Settings to enable auto-send.');
}

function renderDailyScheduleStatus() {
  const settings = outreachState.settings || {};
  const enabled = settings.daily_schedule_enabled === true;
  $('scheduleBadge').textContent = enabled ? 'Enabled' : 'Off';
  $('scheduleBadge').className = `status-badge ${enabled ? 'status-good' : 'status-neutral'}`;
  if (!enabled) {
    $('dailyScheduleStatus').textContent = 'Daily schedule is disabled.';
    return;
  }
  const lastStatus = settings.daily_schedule_last_status || 'No run yet';
  const lastMessage = settings.daily_schedule_last_message || 'Waiting for the next scheduled time.';
  const lastRun = settings.daily_schedule_last_run_at ? ` · ${formatDate(settings.daily_schedule_last_run_at)}` : '';
  $('dailyScheduleStatus').textContent = `Enabled · daily at ${settings.daily_schedule_time || '12:00'} server local time. Last run: ${lastStatus}${lastRun}. ${lastMessage}`;
}

async function loadOutreachState() {
  const data = await requestJson('/api/outreach/state');
  outreachState = {
    settings: data.settings || {},
    accounts: data.accounts || [],
    outbox: data.outbox || [],
    suppressed: data.suppressed || [],
    scheduledJob: data.scheduled_job || null,
    gemini: data.gemini || { configured: Boolean(data.geminiConfigured), model: (data.settings || {}).gemini_model, keys: [], key_count: 0 },
  };
  hydrateSettingsForm();
  renderDailyScheduleStatus();
  renderGeminiKeys();
  renderProviderReadiness();
  renderBrevoAccounts();
  renderOutbox();
  renderSuppressionList();
  if (activeStoreForCompose) updateComposerSendState();
  if (outreachState.scheduledJob && !outreachState.scheduledJob.done && currentJobId !== outreachState.scheduledJob.id) {
    currentJobId = outreachState.scheduledJob.id;
    setRunningUI(true);
    pollJob(currentJobId);
  }
  return outreachState;
}

async function loadStores() {
  const data = await requestJson('/api/stores');
  allStores = Array.isArray(data.stores) ? data.stores : [];
  const packSelect = $('packSelect');
  if (packSelect.options.length === 0 && Array.isArray(data.packs)) {
    data.packs.forEach((pack) => {
      const option = document.createElement('option');
      option.value = pack;
      option.textContent = pack;
      packSelect.appendChild(option);
    });
  }
  if (data.default_dork && !$('dorkInput').value.trim()) $('dorkInput').value = data.default_dork;
  renderTable();
}

function currentFilteredStores() {
  const query = $('searchBox').value.toLowerCase().trim();
  return allStores.filter((store) => {
    const emails = [store.primary_email, ...(store.all_emails || [])].filter(Boolean);
    if (currentFilter === 'mixed' && !store.has_mixed_stock) return false;
    if (currentFilter === 'small' && store.store_scale !== 'Small / Indie') return false;
    if (currentFilter === 'email' && emails.length === 0) return false;
    if (currentFilter === 'uncontacted' && (store.outreach_status === 'sent' || store.is_suppressed)) return false;
    if (query) {
      const socials = Object.values(store.socials || {});
      const haystack = [store.name, store.domain, store.url, store.primary_email, ...(store.all_emails || []), ...(store.phones || []), ...(store.addresses || []), ...socials, store.store_scale, store.discovery_source].join(' ').toLowerCase();
      if (!haystack.includes(query)) return false;
    }
    return true;
  });
}

function appendStoreContact(cell, store) {
  const primary = String(store.primary_email || '').trim();
  if (validEmail(primary)) {
    const anchor = el('a', primary, 'contact-link');
    anchor.href = `mailto:${primary}`;
    cell.appendChild(anchor);
  } else {
    cell.appendChild(el('span', 'No public email found', 'contact-empty'));
  }
  const extraEmails = (store.all_emails || []).filter((email) => email !== primary && validEmail(email));
  if (extraEmails.length || (store.phones || []).length) {
    const details = document.createElement('details');
    details.className = 'contact-extra';
    details.appendChild(el('summary', 'Other contact details'));
    const content = document.createElement('div');
    if (extraEmails.length) content.appendChild(el('div', `Emails: ${extraEmails.join(', ')}`));
    if ((store.phones || []).length) content.appendChild(el('div', `Phone: ${store.phones.join(', ')}`));
    const socialText = Object.entries(store.socials || {}).map(([name, url]) => `${name}: ${url}`).join(' · ');
    if (socialText) content.appendChild(el('div', `Social: ${socialText}`));
    details.appendChild(content);
    cell.appendChild(details);
  }
}

function makeStoreRow(store) {
  const row = document.createElement('tr');
  const nameCell = document.createElement('td');
  nameCell.appendChild(el('strong', store.name || store.domain || 'Unknown store', 'store-name'));
  const subline = document.createElement('div');
  subline.className = 'store-subline';
  if (store.store_scale) subline.appendChild(el('span', store.store_scale));
  if (store.discovery_source) {
    if (subline.childNodes.length) subline.appendChild(el('span', '·'));
    subline.appendChild(el('span', store.discovery_source));
  }
  const href = safeHref(store.url);
  if (href) {
    const site = el('a', 'Open store ↗');
    site.href = href;
    site.target = '_blank';
    site.rel = 'noopener noreferrer';
    subline.appendChild(site);
  }
  nameCell.appendChild(subline);
  row.appendChild(nameCell);

  const stockCell = document.createElement('td');
  const stockStats = document.createElement('div');
  stockStats.className = 'stock-stats';
  stockStats.appendChild(el('span', `${Number(store.orderable_count || 0)} available`, 'stock-count'));
  stockStats.appendChild(el('span', `${Number(store.zero_stock_count || 0)} out`, 'stock-count out'));
  stockCell.appendChild(stockStats);
  stockCell.appendChild(el('div', store.has_mixed_stock ? `${Number(store.in_between_zero_count || 0)} sold-out item${Number(store.in_between_zero_count || 0) === 1 ? '' : 's'} between available products` : (store.status || 'Scanned'), 'stock-detail'));
  row.appendChild(stockCell);

  const contactCell = document.createElement('td');
  appendStoreContact(contactCell, store);
  row.appendChild(contactCell);

  const statusCell = document.createElement('td');
  let statusText = store.has_mixed_stock ? 'Mixed-stock match' : (store.status || 'Scanned');
  let statusClass = store.has_mixed_stock ? 'status-good' : 'status-neutral';
  if (String(store.status || '').startsWith('Rate-Limited') || String(store.status || '').startsWith('Bot Protected')) statusClass = 'status-warn';
  if (store.outreach_status === 'sent') { statusText = 'Email sent'; statusClass = 'status-good'; }
  if (store.outreach_status === 'failed') { statusText = 'Send failed'; statusClass = 'status-error'; }
  if (store.is_suppressed) { statusText = 'Do not contact'; statusClass = 'status-warn'; }
  statusCell.appendChild(el('span', statusText, `status-badge ${statusClass}`));
  if (store.outreach_status === 'sent' && store.outreach_account) statusCell.appendChild(el('div', `via ${store.outreach_account}`, 'row-note'));
  else if (store.outreach_error) statusCell.appendChild(el('div', store.outreach_error, 'row-note'));
  row.appendChild(statusCell);

  const actionCell = document.createElement('td');
  const actions = document.createElement('div');
  actions.className = 'row-actions';
  const recipient = store.primary_email || (store.all_emails || [])[0] || '';
  if (validEmail(recipient)) actions.appendChild(button('Draft', 'button button-outline', () => openComposer(store)));
  if (validEmail(recipient) && !isSuppressed(recipient)) {
    actions.appendChild(button('Suppress', 'button button-quiet', () => suppressAddress(recipient, 'Added from store list')));
  }
  const remove = button('×', 'button button-quiet remove-button', async () => {
    if (!window.confirm(`Remove ${store.name || store.domain} from this local list?`)) return;
    try {
      await requestJson(`/api/stores/${encodeURIComponent(store.id)}`, { method: 'DELETE' });
      await loadStores();
    } catch (error) { setFeedback($('errorBanner'), error.message, 'error'); }
  });
  remove.setAttribute('aria-label', `Remove ${store.name || store.domain}`);
  actions.appendChild(remove);
  actionCell.appendChild(actions);
  row.appendChild(actionCell);
  return row;
}

function renderTable() {
  const filtered = currentFilteredStores();
  $('statTotal').textContent = String(allStores.length);
  $('statMixed').textContent = String(allStores.filter((store) => store.has_mixed_stock).length);
  $('statEmails').textContent = String(allStores.filter((store) => store.primary_email || (store.all_emails || []).length).length);
  $('statZero').textContent = String(allStores.reduce((total, store) => total + Number(store.zero_stock_count || 0), 0));
  $('leadCount').textContent = String(filtered.length);
  $('countAll').textContent = String(allStores.length);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  currentPage = Math.min(currentPage, pageCount);
  const start = filtered.length ? (currentPage - 1) * PAGE_SIZE : 0;
  const pageRows = filtered.slice(start, start + PAGE_SIZE);
  const tbody = $('tableBody');
  tbody.replaceChildren();
  if (!pageRows.length) {
    const row = document.createElement('tr');
    const cell = document.createElement('td');
    cell.colSpan = 5;
    cell.className = 'empty-row';
    const state = document.createElement('div');
    state.className = 'empty-state';
    state.appendChild(el('strong', allStores.length ? 'No stores match this view' : 'Your research list is ready'));
    state.appendChild(el('span', allStores.length ? 'Try another filter or search term.' : 'Start a discovery scan above, or paste a few Shopify domains to get started.'));
    cell.appendChild(state);
    row.appendChild(cell);
    tbody.appendChild(row);
  } else {
    pageRows.forEach((store) => tbody.appendChild(makeStoreRow(store)));
  }
  $('tableSummary').textContent = filtered.length ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, filtered.length)} of ${filtered.length} stores` : 'Showing 0 stores';
  $('pageLabel').textContent = `${currentPage} / ${pageCount}`;
  $('prevPage').disabled = currentPage <= 1;
  $('nextPage').disabled = currentPage >= pageCount;
}

function setRunningUI(running) {
  document.querySelectorAll('.hunt-start').forEach((node) => { node.disabled = running; });
  document.querySelectorAll('[data-mode]').forEach((node) => { node.disabled = running; });
  $('stopHuntBtn').classList.toggle('hidden', !running);
  $('liveBar').classList.toggle('hidden', !running);
  if (!running) {
    $('stopHuntBtn').disabled = false;
    $('stopHuntBtn').textContent = 'Stop scan';
  }
}

async function startHunt(payload) {
  setFeedback($('errorBanner'), '');
  const autoSend = $('autoSendCheck').checked;
  if (autoSend && !window.confirm('This scan may send messages automatically to eligible mixed-stock matches without an individual draft review. Continue only if you have checked the recipients and applicable email rules.')) {
    return;
  }
  try {
    const data = await requestJson('/api/hunt', jsonOptions({ ...payload, autoSend }));
    currentJobId = data.job_id;
    setRunningUI(true);
    $('progressLabel').textContent = 'Starting scan…';
    $('progressCounts').textContent = '0 scanned';
    $('progressFill').style.width = '18%';
    $('progressFill').parentElement.classList.add('indeterminate');
    pollJob(data.job_id);
  } catch (error) {
    setFeedback($('errorBanner'), error.message, 'error');
  }
}

function pollJob(jobId) {
  if (pollTimer) clearInterval(pollTimer);
  let lastCompleted = -1;
  let lastStoreRefresh = 0;
  let busy = false;
  const check = async () => {
    if (busy || currentJobId !== jobId) return;
    busy = true;
    try {
      const job = await requestJson(`/api/hunt/${encodeURIComponent(jobId)}`);
      $('progressLabel').textContent = job.message || 'Scanning stores…';
      $('progressCounts').textContent = (job.total > 0 ? `${job.completed} / ${job.total}` : `${job.completed || 0} scanned`) + (job.emailsSent ? ` · ${job.emailsSent} sent` : '');
      const progress = job.total > 0 ? Math.max(3, Math.min(100, (Number(job.completed || 0) / Number(job.total)) * 100)) : 0;
      $('progressFill').parentElement.classList.toggle('indeterminate', !(job.total > 0));
      if (job.total > 0) $('progressFill').style.width = `${progress}%`;

      const completed = Number(job.completed || 0);
      const now = Date.now();
      if (completed !== lastCompleted || now - lastStoreRefresh > 7000) {
        lastCompleted = completed;
        lastStoreRefresh = now;
        await loadStores();
      }
      if (job.done) {
        clearInterval(pollTimer);
        pollTimer = null;
        currentJobId = null;
        setRunningUI(false);
        $('progressFill').parentElement.classList.remove('indeterminate');
        $('progressFill').style.width = '100%';
        await Promise.all([loadStores(), loadOutreachState()]);
      }
    } catch (error) {
      if (error.status === 404) {
        clearInterval(pollTimer);
        pollTimer = null;
        currentJobId = null;
        setRunningUI(false);
        setFeedback($('errorBanner'), 'The scan status is no longer available. Your saved results are still in the workspace.', 'warning');
      }
    } finally {
      busy = false;
    }
  };
  check();
  pollTimer = setInterval(check, 1600);
}

function setAccountFeedback(message, kind = 'warning') {
  setFeedback($('settingsFeedback'), message, kind);
}

function renderBrevoAccounts() {
  const tbody = $('brevoAccountsBody');
  if (!tbody) return;
  tbody.replaceChildren();
  const accounts = outreachState.accounts || [];
  if (!accounts.length) {
    const row = document.createElement('tr');
    const cell = el('td', 'No sender accounts yet. Add and verify a Brevo API v3 key below.', 'empty-row');
    cell.colSpan = 5;
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }
  accounts.forEach((account) => {
    const row = document.createElement('tr');
    const nameCell = document.createElement('td');
    nameCell.appendChild(el('strong', `${account.label}${account.is_active ? ' · active' : ''}`));
    nameCell.appendChild(el('div', `${account.sender_name} · ${account.sender_email}`, 'row-note'));
    row.appendChild(nameCell);
    row.appendChild(el('td', account.api_key_masked || '••••', 'mono'));
    row.appendChild(el('td', `${account.sent_count} / ${account.daily_limit}`, 'mono'));
    const quotaCell = document.createElement('td');
    if (account.api_quota_error) {
      quotaCell.appendChild(el('span', 'Refresh failed', 'status-badge status-error'));
      quotaCell.appendChild(el('div', account.api_quota_error, 'row-note'));
    } else {
      const hasCredits = account.api_credits_remaining !== null && account.api_credits_remaining !== undefined;
      const hasApiDailyLimit = account.api_daily_limit !== null && account.api_daily_limit !== undefined;
      if (hasCredits) {
        const creditType = account.api_credits_type ? ` · ${account.api_credits_type}` : '';
        quotaCell.appendChild(el('strong', `${account.api_credits_remaining} API credit${account.api_credits_remaining === 1 ? '' : 's'}${creditType}`));
      }
      if (hasApiDailyLimit) quotaCell.appendChild(el('div', `API daily limit: ${account.api_daily_limit}`, 'row-note'));
      if (!hasCredits && !hasApiDailyLimit) quotaCell.appendChild(el('span', 'Not reported', 'row-note'));
    }
    quotaCell.appendChild(el('div', account.api_quota_checked_at ? `Checked ${formatDate(account.api_quota_checked_at)}` : 'Not checked yet', 'row-note'));
    row.appendChild(quotaCell);
    const actionCell = document.createElement('td');
    const actions = document.createElement('div');
    actions.className = 'account-actions';
    actions.appendChild(button('Test', 'button button-outline', () => verifyAccount(account)));
    actions.appendChild(button('Use', 'button button-quiet', () => activateAccount(account)));
    actions.appendChild(button('Edit', 'button button-quiet', () => {
      editingAccountId = editingAccountId === account.id ? null : account.id;
      renderBrevoAccounts();
    }));
    actions.appendChild(button('Reset', 'button button-quiet', () => resetAccount(account)));
    actions.appendChild(button('Remove', 'button button-quiet text-danger', () => deleteAccount(account)));
    actionCell.appendChild(actions);
    row.appendChild(actionCell);
    tbody.appendChild(row);
    if (editingAccountId === account.id) tbody.appendChild(makeAccountEditRow(account));
  });
}

function makeAccountEditRow(account) {
  const row = document.createElement('tr');
  const cell = document.createElement('td');
  cell.colSpan = 5;
  const form = document.createElement('div');
  form.className = 'edit-account-row';
  const makeEditField = (labelText, inputType, value, placeholder) => {
    const wrapper = document.createElement('div');
    wrapper.className = 'field';
    wrapper.appendChild(el('label', labelText));
    const input = document.createElement('input');
    input.type = inputType;
    input.value = value || '';
    input.placeholder = placeholder;
    wrapper.appendChild(input);
    return { wrapper, input };
  };
  const labelField = makeEditField('Label', 'text', account.label, 'Sender label');
  const emailField = makeEditField('Verified email', 'email', account.sender_email, 'name@domain.com');
  const keyField = makeEditField('Replace key (optional)', 'password', '', 'Leave blank to keep current');
  const save = button('Verify & save', 'button button-primary button-small', async () => {
    try {
      setAccountFeedback(`Verifying ${account.label}…`);
      await requestJson(`/api/brevo/accounts/${account.id}/update`, jsonOptions({
        label: labelField.input.value,
        sender_email: emailField.input.value,
        api_key: keyField.input.value,
      }));
      editingAccountId = null;
      settingsDirty = false;
      setAccountFeedback('Sender updated and verified.', 'success');
      await loadOutreachState();
    } catch (error) { setAccountFeedback(error.message, 'error'); }
  });
  const cancel = button('Cancel', 'button button-quiet button-small', () => { editingAccountId = null; renderBrevoAccounts(); });
  form.append(labelField.wrapper, emailField.wrapper, keyField.wrapper, save, cancel);
  cell.appendChild(form);
  row.appendChild(cell);
  return row;
}

async function refreshBrevoQuotas() {
  const refreshButton = $('refreshBrevoQuotasBtn');
  refreshButton.disabled = true;
  refreshButton.textContent = 'Refreshing…';
  setAccountFeedback('Checking each configured Brevo account for API-reported credits and quota data…');
  try {
    const data = await requestJson('/api/brevo/refresh-quotas', jsonOptions({}));
    await loadOutreachState();
    const results = data.results || [];
    const successful = results.filter((result) => result.ok).length;
    setAccountFeedback(
      successful === results.length
        ? `Refreshed Brevo quota data for ${successful} account(s).`
        : `Refreshed ${successful} of ${results.length} account(s). Check the quota status column for errors.`,
      successful === results.length ? 'success' : 'warning',
    );
  } catch (error) { setAccountFeedback(error.message, 'error'); }
  finally {
    refreshButton.disabled = false;
    refreshButton.textContent = 'Refresh API limits';
  }
}

async function verifyAccount(account) {
  try {
    setAccountFeedback(`Testing ${account.label}…`);
    const data = await requestJson('/api/brevo/verify', jsonOptions({ id: account.id }));
    await loadOutreachState();
    setAccountFeedback(data.warning || `Brevo connection verified for ${data.brevo_email || account.sender_email}.`, data.warning ? 'warning' : 'success');
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

async function activateAccount(account) {
  try {
    await requestJson(`/api/brevo/accounts/${account.id}/activate`, { method: 'POST' });
    setAccountFeedback(`${account.label} is now the active sender.`, 'success');
    await loadOutreachState();
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

async function resetAccount(account) {
  if (!window.confirm(`Reset this app-side send counter for ${account.label}? Do this only when your sending window has actually reset.`)) return;
  try {
    await requestJson(`/api/brevo/accounts/${account.id}/reset`, { method: 'POST' });
    setAccountFeedback(`App-side counter reset for ${account.label}.`, 'success');
    await loadOutreachState();
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

async function deleteAccount(account) {
  if (!window.confirm(`Remove ${account.label} from this workspace?`)) return;
  try {
    await requestJson(`/api/brevo/accounts/${account.id}`, { method: 'DELETE' });
    if (editingAccountId === account.id) editingAccountId = null;
    setAccountFeedback(`${account.label} removed.`, 'success');
    await loadOutreachState();
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

function renderOutbox() {
  const tbody = $('outboxBody');
  if (!tbody) return;
  tbody.replaceChildren();
  const items = (outreachState.outbox || []).slice(0, 50);
  if (!items.length) {
    const row = document.createElement('tr');
    const cell = el('td', 'No messages recorded yet.', 'empty-row');
    cell.colSpan = 4;
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }
  items.forEach((item) => {
    const row = document.createElement('tr');
    const target = document.createElement('td');
    target.appendChild(el('strong', item.store_name || item.domain || 'Store'));
    target.appendChild(el('div', item.recipient_email, 'row-note'));
    row.appendChild(target);
    row.appendChild(el('td', item.subject || '—'));
    const result = document.createElement('td');
    result.appendChild(el('span', item.status === 'sent' ? 'Accepted by Brevo' : (item.status || 'Failed'), `status-badge ${item.status === 'sent' ? 'status-good' : 'status-error'}`));
    if (item.error_message) result.appendChild(el('div', item.error_message, 'row-note'));
    row.appendChild(result);
    row.appendChild(el('td', formatDate(item.created_at), 'row-note'));
    tbody.appendChild(row);
  });
}

function renderSuppressionList() {
  const tbody = $('suppressionBody');
  if (!tbody) return;
  tbody.replaceChildren();
  const items = outreachState.suppressed || [];
  $('suppressionCount').textContent = String(items.length);
  if (!items.length) {
    const row = document.createElement('tr');
    const cell = el('td', 'No suppressed addresses.', 'empty-row');
    cell.colSpan = 4;
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }
  items.forEach((item) => {
    const row = document.createElement('tr');
    row.appendChild(el('td', item.email, 'mono'));
    row.appendChild(el('td', item.reason || '—'));
    row.appendChild(el('td', formatDate(item.created_at), 'row-note'));
    const action = document.createElement('td');
    action.appendChild(button('Remove', 'button button-quiet text-danger button-small', async () => {
      if (!window.confirm(`Remove ${item.email} from the do-not-contact list?`)) return;
      try {
        await requestJson(`/api/suppression/${encodeURIComponent(item.email)}`, { method: 'DELETE' });
        await Promise.all([loadOutreachState(), loadStores()]);
        setAccountFeedback(`${item.email} removed from the suppression list.`, 'warning');
      } catch (error) { setAccountFeedback(error.message, 'error'); }
    }));
    row.appendChild(action);
    tbody.appendChild(row);
  });
}

async function suppressAddress(email, reason = '') {
  if (!validEmail(email)) {
    setFeedback($('compFeedback'), 'Enter a valid email address before adding it to the do-not-contact list.', 'error');
    return;
  }
  if (isSuppressed(email)) {
    setFeedback($('compFeedback'), 'This address is already on the do-not-contact list.', 'warning');
    return;
  }
  const accepted = window.confirm(`Add ${email} to the local do-not-contact list? Manual and automatic sends will be blocked.`);
  if (!accepted) return;
  try {
    await requestJson('/api/suppression', jsonOptions({ email, reason }));
    await Promise.all([loadOutreachState(), loadStores()]);
    setFeedback($('compFeedback'), `${email} is now suppressed. The app will block future sends to this address.`, 'success');
    updateComposerSendState();
  } catch (error) {
    setFeedback($('compFeedback'), error.message, 'error');
  }
}

async function addSuppressionFromSettings() {
  const email = $('suppressionEmail').value.trim();
  try {
    await requestJson('/api/suppression', jsonOptions({ email, reason: $('suppressionReason').value.trim() }));
    $('suppressionEmail').value = '';
    $('suppressionReason').value = '';
    setAccountFeedback(`${email} added to the do-not-contact list.`, 'success');
    await Promise.all([loadOutreachState(), loadStores()]);
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

async function saveOutreachSettings() {
  const payload = {
    multi_account_auto_switch: $('autoSwitchSelect').value === '1',
    per_account_limit: Number($('perLimitInput').value || 250),
    signoff_name: $('signoffInput').value,
    reply_to_email: $('replyToInput').value,
    app_name: $('appNameInput').value,
    app_url: $('appUrlInput').value,
    business_address: $('businessAddressInput').value,
    stop_hunt_on_quota: $('stopOnQuotaCheck').checked,
    daily_schedule_enabled: $('dailyScheduleEnabled').checked,
    daily_schedule_time: $('dailyScheduleTime').value || '12:00',
  };
  if (payload.daily_schedule_enabled && !outreachState.settings.daily_schedule_enabled) {
    const confirmed = window.confirm(
      `Enable unattended daily hunting and email sending at ${payload.daily_schedule_time} server local time? Eligible emails will be sent without individual draft review. Only enable this if you are authorized to contact these recipients and have reviewed your sending limits and opt-outs.`,
    );
    if (!confirmed) return;
  }
  try {
    await requestJson('/api/outreach/settings', jsonOptions(payload));
    settingsDirty = false;
    setAccountFeedback('Email preferences and daily schedule saved.', 'success');
    await loadOutreachState();
  } catch (error) { setAccountFeedback(error.message, 'error'); }
}

async function testGemini() {
  const model = $('geminiModelInput').value.trim() || 'gemini-2.5-flash';
  const firstLine = $('geminiKeysInput').value.split(/\r?\n/).map((line) => line.trim()).find((line) => line && !line.startsWith('#')) || '';
  const apiKey = firstLine.includes('|') ? firstLine.split('|').slice(1).join('|').trim() : firstLine;
  const testButton = $('testGeminiBtn');
  testButton.disabled = true;
  setFeedback($('settingsFeedback'), apiKey
    ? 'Testing the first pasted key and selected model…'
    : 'Rechecking every saved Gemini key, including keys in cooldown…');
  try {
    const data = await requestJson('/api/gemini/test', jsonOptions({ api_key: apiKey, model }));
    if (data.checks) {
      outreachState.gemini = data.gemini || outreachState.gemini;
      renderGeminiKeys();
      renderProviderReadiness();
      const passed = data.checks.filter((item) => item.check?.ok).length;
      const failed = data.checks.filter((item) => !item.check?.ok);
      const details = failed.map((item) => `${item.label}: ${item.check?.error || 'connection failed'}`).join(' · ');
      setFeedback(
        $('settingsFeedback'),
        `Rechecked ${data.checks.length} key${data.checks.length === 1 ? '' : 's'} · ${passed} available${details ? ` · ${details}` : ''}`,
        failed.length ? 'warning' : 'success',
      );
    } else {
      setFeedback($('settingsFeedback'), `Gemini connection verified · ${data.model}.`, 'success');
    }
  } catch (error) {
    if (error.data?.gemini) {
      outreachState.gemini = error.data.gemini;
      renderGeminiKeys();
      renderProviderReadiness();
    }
    const checks = error.data?.checks || [];
    const details = checks.map((item) => `${item.label}: ${item.check?.error || 'connection failed'}`).join(' · ');
    const message = details ? `${error.data?.error || error.message} ${details}` : (error.data?.error || error.message);
    setFeedback($('settingsFeedback'), message, 'error');
  } finally { testButton.disabled = false; }
}

async function saveGemini() {
  const keys = $('geminiKeysInput').value.trim();
  const model = $('geminiModelInput').value.trim() || 'gemini-2.5-flash';
  const saveButton = $('saveGeminiBtn');
  saveButton.disabled = true;
  setFeedback($('settingsFeedback'), keys ? 'Verifying each Gemini key before adding it…' : 'Saving the selected model…');
  try {
    let data;
    if (keys) data = await requestJson('/api/gemini/keys', jsonOptions({ keys, model }));
    else data = await requestJson('/api/gemini/config', jsonOptions({ model }));
    $('geminiKeysInput').value = '';
    await loadOutreachState();
    const addedCount = data.added?.length || 0;
    const failures = data.failed || [];
    const summary = addedCount
      ? `Verified and saved ${addedCount} Gemini key${addedCount === 1 ? '' : 's'}. They will rotate automatically.`
      : 'Gemini model setting saved.';
    const failureSummary = failures.length
      ? ` ${failures.length} key${failures.length === 1 ? '' : 's'} failed verification: ${failures.map((item) => `${item.label}: ${item.error}`).join(' · ')}`
      : '';
    setFeedback($('settingsFeedback'), `${summary}${failureSummary}`, failures.length ? 'warning' : 'success');
  } catch (error) {
    const failures = error.data?.failed || [];
    const detail = failures.map((item) => `${item.label}: ${item.error}`).join(' · ');
    setFeedback($('settingsFeedback'), detail ? `${error.message} ${detail}` : error.message, 'error');
    if (error.data?.gemini) {
      outreachState.gemini = error.data.gemini;
      renderGeminiKeys();
      renderProviderReadiness();
    }
  } finally { saveButton.disabled = false; }
}

async function clearGemini() {
  const envConfigured = Boolean(outreachState.gemini?.environment_fallback);
  if (!window.confirm('Remove all saved Gemini API keys from this local workspace?')) return;
  try {
    await requestJson('/api/gemini/config', jsonOptions({ clear: true, model: $('geminiModelInput').value.trim() }));
    $('geminiKeysInput').value = '';
    setFeedback($('settingsFeedback'), envConfigured ? 'Saved keys removed. The environment key remains active.' : 'All saved Gemini keys removed.', 'success');
    await loadOutreachState();
  } catch (error) { setFeedback($('settingsFeedback'), error.message, 'error'); }
}

function invalidateComposerReview() {
  if ($('reviewedCheck').checked) $('reviewedCheck').checked = false;
  updateComposerSendState();
}

function updateComposerSendState() {
  if (!activeStoreForCompose) return;
  const recipient = $('compTo').value.trim();
  const valid = validEmail(recipient);
  const suppressed = isSuppressed(recipient);
  const reviewed = $('reviewedCheck').checked;
  const contentReady = Boolean($('compSubject').value.trim() && $('compBody').value.trim());
  const senderReady = (outreachState.accounts || []).length > 0;
  $('sendCompBtn').disabled = isSending || !valid || !contentReady || !reviewed || suppressed || !senderReady;
  $('suppressCompBtn').disabled = !valid || suppressed;
  $('suppressCompBtn').textContent = suppressed ? 'Already suppressed' : 'Do not contact';
  $('sendCompBtn').textContent = isSending ? 'Sending…' : 'Send this email →';
  $('composerFootnote').textContent = senderReady
    ? 'Only one send per address is allowed. Suppressed addresses are blocked.'
    : 'Add a verified Brevo sender in Settings → Email delivery to send this draft.';
}

async function generateDraft({ overwrite = false } = {}) {
  if (!activeStoreForCompose) return;
  if (!outreachState.gemini || !outreachState.gemini.configured) {
    setFeedback($('compFeedback'), 'Gemini is not configured. Open Settings → AI writing, or write the draft manually.', 'warning');
    return;
  }
  if (!overwrite && ($('compSubject').value.trim() || $('compBody').value.trim()) && !window.confirm('Replace the current draft with a newly generated version?')) return;
  $('regenAiBtn').disabled = true;
  $('reviewedCheck').checked = false;
  $('draftStatus').textContent = 'Generating…';
  setFeedback($('compFeedback'), 'Gemini is drafting a short, editable note from the store signals.');
  try {
    const data = await requestJson('/api/outreach/preview', jsonOptions({ storeId: activeStoreForCompose.id }));
    $('compSubject').value = data.subject || '';
    $('compBody').value = data.body || '';
    $('draftStatus').textContent = `Drafted with ${(outreachState.gemini || {}).model || 'Gemini'} · editable`;
    setFeedback($('compFeedback'), 'Draft ready. Review the recipient, wording and claims before you send.', 'success');
    updateComposerSendState();
  } catch (error) {
    $('draftStatus').textContent = 'Editable plain text';
    setFeedback($('compFeedback'), error.message, 'error');
  } finally {
    $('regenAiBtn').disabled = false;
  }
}

async function openComposer(store) {
  activeStoreForCompose = store;
  $('composerTitle').textContent = `Draft for ${store.name || store.domain || 'this store'}`;
  $('composerStoreMeta').textContent = [store.domain, store.store_scale, store.has_mixed_stock ? 'Mixed-stock match' : 'Store research'].filter(Boolean).join(' · ');
  $('compTo').value = store.primary_email || (store.all_emails || [])[0] || '';
  $('compSubject').value = '';
  $('compBody').value = '';
  $('reviewedCheck').checked = false;
  $('draftStatus').textContent = 'Editable plain text';
  $('regenAiBtn').disabled = !(outreachState.gemini || {}).configured;
  $('copyDraftBtn').disabled = false;
  setFeedback($('compFeedback'), 'Generating an editable draft…');
  openComposerModal();
  updateComposerSendState();
  await generateDraft({ overwrite: true });
}

async function sendComposerEmail() {
  if (!activeStoreForCompose || isSending) return;
  const recipient = $('compTo').value.trim();
  if (!validEmail(recipient)) {
    setFeedback($('compFeedback'), 'Enter a valid recipient email address.', 'error');
    return;
  }
  if (isSuppressed(recipient)) {
    setFeedback($('compFeedback'), 'This address is on the do-not-contact list and cannot be sent to.', 'error');
    updateComposerSendState();
    return;
  }
  if (!$('reviewedCheck').checked) {
    setFeedback($('compFeedback'), 'Review the recipient and draft, then confirm the review checkbox before sending.', 'warning');
    return;
  }
  if (!window.confirm(`Send this message to ${recipient}?`)) return;
  isSending = true;
  updateComposerSendState();
  setFeedback($('compFeedback'), 'Sending through Brevo…');
  try {
    const data = await requestJson('/api/outreach/send', jsonOptions({
      storeId: activeStoreForCompose.id,
      recipientEmail: recipient,
      reviewed: true,
      subject: $('compSubject').value,
      body: $('compBody').value,
    }));
    setFeedback($('compFeedback'), `Accepted by Brevo via ${data.account_label} · app cap ${data.sent_count}/${data.daily_limit}. Provider acceptance is not an inbox-placement guarantee.`, 'success');
    $('reviewedCheck').checked = false;
    await Promise.all([loadOutreachState(), loadStores()]);
  } catch (error) {
    const result = error.data || {};
    setFeedback($('compFeedback'), result.error || error.message, result.status === 'suppressed' ? 'warning' : 'error');
    await Promise.all([loadOutreachState(), loadStores()]);
  } finally {
    isSending = false;
    updateComposerSendState();
  }
}

async function copyDraft() {
  const text = `${$('compSubject').value.trim()}\n\n${$('compBody').value.trim()}`;
  try {
    await navigator.clipboard.writeText(text);
    setFeedback($('compFeedback'), 'Subject and message copied.', 'success');
  } catch (_) {
    setFeedback($('compFeedback'), 'Clipboard access was blocked by the browser. Select and copy the text manually.', 'warning');
  }
}

function markSettingsDirty() { settingsDirty = true; }

function bindEvents() {
  document.querySelectorAll('[data-mode]').forEach((tab) => tab.addEventListener('click', () => {
    currentMode = tab.dataset.mode;
    document.querySelectorAll('[data-mode]').forEach((item) => {
      const active = item === tab;
      item.classList.toggle('active', active);
      item.setAttribute('aria-selected', String(active));
    });
    $('modeGoogle').classList.toggle('hidden', currentMode !== 'google-continuous');
    $('modeUrls').classList.toggle('hidden', currentMode !== 'urls');
    $('modeCurated').classList.toggle('hidden', currentMode !== 'curated');
  }));

  document.querySelectorAll('[data-filter]').forEach((tab) => tab.addEventListener('click', () => {
    currentFilter = tab.dataset.filter;
    currentPage = 1;
    document.querySelectorAll('[data-filter]').forEach((item) => item.classList.toggle('active', item === tab));
    renderTable();
  }));

  document.querySelectorAll('[data-settings-tab]').forEach((tab) => tab.addEventListener('click', () => selectedSettingsTab(tab.dataset.settingsTab)));
  document.querySelectorAll('[data-open-settings]').forEach((node) => node.addEventListener('click', () => openSettings('ai')));
  $('settingsBtn').addEventListener('click', () => openSettings('ai'));
  $('readinessSettingsBtn').addEventListener('click', () => openSettings('safety'));
  $('closeSettingsBtn').addEventListener('click', closeSettings);
  $('closeComposerBtn').addEventListener('click', closeComposerModal);
  $('settingsModal').addEventListener('click', (event) => { if (event.target === $('settingsModal')) closeSettings(); });
  $('composerModal').addEventListener('click', (event) => { if (event.target === $('composerModal')) closeComposerModal(); });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { closeSettings(); closeComposerModal(); }
    if (event.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
      event.preventDefault(); $('searchBox').focus();
    }
  });

  $('huntGoogleBtn').addEventListener('click', () => startHunt({
    mode: 'google-continuous',
    dork: $('dorkInput').value.trim(),
    niche: $('discoveryNiche').value,
    query: $('extraInput').value.trim(),
    concurrency: Number($('googleThreads').value || 3),
    allowFallback: $('fallbackCheck').checked,
    rescan: $('rescanCheck').checked,
  }));
  $('huntUrlsBtn').addEventListener('click', () => startHunt({ mode: 'urls', targets: $('urlsInput').value }));
  $('huntCuratedBtn').addEventListener('click', () => startHunt({
    mode: 'curated', pack: $('packSelect').value, limit: Number($('curatedLimit').value || 8),
  }));
  $('stopHuntBtn').addEventListener('click', async () => {
    if (!currentJobId) return;
    $('stopHuntBtn').disabled = true;
    $('stopHuntBtn').textContent = 'Stopping…';
    $('progressLabel').textContent = 'Stopping scan cleanly…';
    try { await requestJson(`/api/hunt/${encodeURIComponent(currentJobId)}/stop`, { method: 'POST' }); }
    catch (error) { setFeedback($('errorBanner'), error.message, 'error'); }
  });
  $('autoSendCheck').addEventListener('change', () => {
    if ($('autoSendCheck').checked && (!(outreachState.gemini || {}).configured || !(outreachState.accounts || []).length)) {
      $('autoSendCheck').checked = false;
      setFeedback($('errorBanner'), 'Configure Gemini and add a verified Brevo sender before enabling automatic outreach.', 'warning');
    }
  });

  $('clearBtn').addEventListener('click', async () => {
    if (!allStores.length || !window.confirm(`Clear all ${allStores.length} saved store records? This does not clear the outbox or suppression list.`)) return;
    try {
      await requestJson('/api/stores/clear', { method: 'POST' });
      await loadStores();
    } catch (error) { setFeedback($('errorBanner'), error.message, 'error'); }
  });

  $('searchBox').addEventListener('input', () => {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => { currentPage = 1; renderTable(); }, 120);
  });
  $('prevPage').addEventListener('click', () => { currentPage = Math.max(1, currentPage - 1); renderTable(); });
  $('nextPage').addEventListener('click', () => { currentPage += 1; renderTable(); });

  $('saveSettingsBtn').addEventListener('click', saveOutreachSettings);
  $('refreshBrevoQuotasBtn').addEventListener('click', refreshBrevoQuotas);
  ['autoSwitchSelect', 'perLimitInput', 'signoffInput', 'replyToInput', 'appNameInput', 'appUrlInput', 'businessAddressInput', 'stopOnQuotaCheck', 'dailyScheduleEnabled', 'dailyScheduleTime'].forEach((id) => {
    $(id).addEventListener('input', markSettingsDirty);
    $(id).addEventListener('change', markSettingsDirty);
  });
  $('testGeminiBtn').addEventListener('click', testGemini);
  $('saveGeminiBtn').addEventListener('click', saveGemini);
  $('clearGeminiBtn').addEventListener('click', clearGemini);

  $('testSingleBrevoBtn').addEventListener('click', async () => {
    const key = $('bKey').value.trim();
    const email = $('bEmail').value.trim();
    if (!key) { setAccountFeedback('Paste a Brevo API v3 key first.', 'error'); return; }
    try {
      const data = await requestJson('/api/brevo/verify', jsonOptions({ api_key: key, sender_email: email }));
      setAccountFeedback(data.warning || `Brevo key verified${data.brevo_email ? ` for ${data.brevo_email}` : ''}.`, data.warning ? 'warning' : 'success');
    } catch (error) { setAccountFeedback(error.message, 'error'); }
  });

  $('addSingleBrevoBtn').addEventListener('click', async () => {
    const payload = {
      label: $('bLabel').value.trim(), sender_name: $('bName').value.trim(),
      sender_email: $('bEmail').value.trim(), api_key: $('bKey').value.trim(),
    };
    try {
      const data = await requestJson('/api/brevo/accounts', jsonOptions(payload));
      $('bKey').value = '';
      setAccountFeedback(data.warning || 'Brevo sender verified and saved.', data.warning ? 'warning' : 'success');
      await loadOutreachState();
    } catch (error) { setAccountFeedback(error.message, 'error'); }
  });

  $('addBulkBrevoBtn').addEventListener('click', async () => {
    const bulkText = $('bulkBrevoText').value;
    if (!bulkText.trim()) { setAccountFeedback('Paste at least one sender row first.', 'warning'); return; }
    try {
      const data = await requestJson('/api/brevo/accounts', jsonOptions({ bulkText }));
      $('bulkBrevoText').value = '';
      setAccountFeedback(`Imported ${data.added?.length || 0} sender(s). Test each sender before use.`, 'success');
      await loadOutreachState();
    } catch (error) { setAccountFeedback(error.message, 'error'); }
  });

  $('addSuppressionBtn').addEventListener('click', addSuppressionFromSettings);
  $('suppressionEmail').addEventListener('keydown', (event) => { if (event.key === 'Enter') addSuppressionFromSettings(); });
  $('suppressCompBtn').addEventListener('click', () => suppressAddress($('compTo').value.trim(), 'Opt-out or do not contact'));
  $('compTo').addEventListener('input', invalidateComposerReview);
  $('compSubject').addEventListener('input', invalidateComposerReview);
  $('compBody').addEventListener('input', invalidateComposerReview);
  $('reviewedCheck').addEventListener('change', updateComposerSendState);
  $('sendCompBtn').addEventListener('click', sendComposerEmail);
  $('regenAiBtn').addEventListener('click', () => generateDraft({ overwrite: false }));
  $('copyDraftBtn').addEventListener('click', copyDraft);
}

async function init() {
  bindEvents();
  selectedSettingsTab('ai');
  try {
    await Promise.all([loadStores(), loadOutreachState()]);
    window.setInterval(() => {
      loadOutreachState().catch(() => {});
    }, 30000);
  } catch (error) {
    setFeedback($('errorBanner'), `Could not load the local workspace: ${error.message}`, 'error');
  }
}

init();
