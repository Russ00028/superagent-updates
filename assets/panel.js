/* ═══════════════════════════════════════════════════════════
   SHARED PANEL SCRIPT — MPOPLAY / MARKISA / SEPUHPLAY
   Each page defines window.PANEL before loading this file:
     apiPrefix, storagePrefix, defaultDark, hideMarkSent,
     deviceNames, maintenance, settingsApiPrefix, userApiMode,
     agentR, agentLinks, linkFields
   ═══════════════════════════════════════════════════════════ */
const CFG = Object.assign({
  apiPrefix: '',
  storagePrefix: 'mpoplay',
  defaultDark: false,
  hideMarkSent: false,
  deviceNames: true,
  maintenance: false,
  settingsApiPrefix: '',
  userApiMode: 'api',
  agentR: true,
  agentLinks: true,
  linkFields: null
}, window.PANEL || {});
const LS_PREFIX = CFG.storagePrefix + '-';
const SETTINGS_API = CFG.settingsApiPrefix || '';
const LINK_FIELDS = Object.assign({
  url:   { id: 'set-mystic-url',      key: 'mystic_url' },
  list:  { id: 'set-mystic-list-url', key: 'mystic_list_url' },
  teams: { id: 'set-teams-url',       key: 'teams_url' }
}, CFG.linkFields || {});

function applyAgentVisibility() {
  if (CFG.agentR === false) {
    document.querySelectorAll('[data-tab="wd"], #tab-wd').forEach(function (el) {
      el.style.display = 'none';
    });
  }
  if (CFG.agentR === false || CFG.agentLinks === false) {
    var scrape = document.getElementById('agent-scrape-card');
    if (scrape) scrape.style.display = 'none';
  }
  if (CFG.agentLinks === false) {
    var links = document.getElementById('agent-links-card');
    if (links) links.style.display = 'none';
    var gcCard = document.getElementById('agent-gc-card');
    if (gcCard) gcCard.style.display = 'none';
    var mtCard = document.getElementById('agent-mt-card');
    if (mtCard) mtCard.style.display = 'none';
    var wlCard = document.getElementById('agent-wl-card');
    if (wlCard) wlCard.style.display = 'none';
  }
}
document.addEventListener('DOMContentLoaded', applyAgentVisibility);

if (CFG.maintenance) {
  const _panelRealFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = typeof input === 'string' ? input : ((input && input.url) || '');
    if (url && url.indexOf('/api/wd/') !== -1) {
      return _panelRealFetch(input, init);
    }
    if (url && url.indexOf('/api/') !== -1) {
      return Promise.resolve(new Response(
        JSON.stringify({ success: false, maintenance: true,
                         error: 'SEPUHPLAY is under maintenance — please check back later' }),
        { status: 503, headers: { 'Content-Type': 'application/json' } }));
    }
    return _panelRealFetch(input, init);
  };
  try {
    if (navigator.sendBeacon) {
      const _panelBeacon = navigator.sendBeacon.bind(navigator);
      navigator.sendBeacon = function (url, data) {
        if (typeof url === 'string' && url.indexOf('/api/wd/') !== -1) return _panelBeacon(url, data);
        if (typeof url === 'string' && url.indexOf('/api/') !== -1) return true;
        return _panelBeacon(url, data);
      };
    }
  } catch (e) {}
}

// ═══════════════════════════════════════════════════════════
// SPREADSHEET RANGE SELECTION (SIMPLE WD ONLY)
// ═══════════════════════════════════════════════════════════
document.addEventListener('DOMContentLoaded', () => {
  const table = document.getElementById('simpleWDTable');
  if (!table) return;
  let isSelecting = false;
  let startCell = null;
  let endCell = null;

  function getCellCoords(td) {
    const tr = td.closest('tr');
    const tbody = table.querySelector('tbody');
    const rowIndex = Array.from(tbody.children).indexOf(tr);
    const colIndex = Array.from(tr.children).indexOf(td);
    return { row: rowIndex, col: colIndex };
  }

  function clearSelection() {
    table.querySelectorAll('td.col-selected').forEach(td => td.classList.remove('col-selected'));
  }

  function applySelection(a, b) {
    clearSelection();
    if (!a || !b) return;
    const rMin = Math.min(a.row, b.row), rMax = Math.max(a.row, b.row);
    const cMin = Math.min(a.col, b.col), cMax = Math.max(a.col, b.col);
    const tbody = table.querySelector('tbody');
    const rows = Array.from(tbody.children);
    for (let r = rMin; r <= rMax; r++) {
      const tr = rows[r];
      if (!tr) continue;
      for (let c = cMin; c <= cMax; c++) {
        const td = tr.children[c];
        if (td) td.classList.add('col-selected');
      }
    }
  }

  let lastClickedCell = null;

  table.querySelector('tbody').addEventListener('mousedown', (e) => {
    const td = e.target.closest('td');
    if (!td) return;

    if (e.ctrlKey || e.metaKey) {
      td.classList.toggle('col-selected');
      lastClickedCell = getCellCoords(td);
      isSelecting = false;
      const count = table.querySelectorAll('td.col-selected').length;
      if (typeof toast === 'function') {
        toast(count > 0 ? '📋 Selected ' + count + ' cell(s). Press Ctrl+C to copy!' : '📋 Selection cleared', 'success');
      }
      e.preventDefault();
      return;
    }

    if (e.shiftKey && lastClickedCell) {
      endCell = getCellCoords(td);
      startCell = lastClickedCell;
      applySelection(startCell, endCell);
      const count = table.querySelectorAll('td.col-selected').length;
      if (count > 0 && typeof toast === 'function') {
        toast('📋 Selected ' + count + ' cell(s). Press Ctrl+C to copy!', 'success');
      }
      e.preventDefault();
      return;
    }

    isSelecting = true;
    startCell = getCellCoords(td);
    endCell = startCell;
    lastClickedCell = startCell;
    applySelection(startCell, endCell);
    e.preventDefault();
  });

  table.querySelector('tbody').addEventListener('mouseover', (e) => {
    if (!isSelecting) return;
    const td = e.target.closest('td');
    if (!td) return;
    endCell = getCellCoords(td);
    applySelection(startCell, endCell);
  });

  document.addEventListener('mouseup', () => {
    if (!isSelecting) return;
    isSelecting = false;
    const count = table.querySelectorAll('td.col-selected').length;
    if (count > 0 && typeof toast === 'function') {
      toast('📋 Selected ' + count + ' cell(s). Press Ctrl+C to copy!', 'success');
    }
  });

  table.addEventListener('click', (e) => {
    const th = e.target.closest('th');
    if (!th) return;
    clearSelection();
    const row = th.parentElement;
    let colIndex = 0;
    let sibling = th;
    while (sibling = sibling.previousElementSibling) colIndex += sibling.colSpan || 1;
    const rows = table.querySelectorAll('tbody tr');
    rows.forEach(tr => {
      const td = tr.children[colIndex];
      if (td) td.classList.add('col-selected');
    });
    const count = table.querySelectorAll('td.col-selected').length;
    if (count > 0 && typeof toast === 'function') {
      toast('📋 Column selected (' + count + ' cells). Press Ctrl+C to copy!', 'success');
    }
  });

  document.addEventListener('copy', (e) => {
    const selected = table.querySelectorAll('td.col-selected');
    if (!selected.length) return;
    e.preventDefault();
    const tbody = table.querySelector('tbody');
    const rows = Array.from(tbody.children);
    const rMin = Math.min(...[...selected].map(td => rows.indexOf(td.closest('tr'))));
    const rMax = Math.max(...[...selected].map(td => rows.indexOf(td.closest('tr'))));
    const cMin = Math.min(...[...selected].map(td => Array.from(td.closest('tr').children).indexOf(td)));
    const cMax = Math.max(...[...selected].map(td => Array.from(td.closest('tr').children).indexOf(td)));

    const selectedCount = selected.length;
    const rectCellCount = (rMax - rMin + 1) * (cMax - cMin + 1);
    const isSolidRect = selectedCount === rectCellCount;
    let lines = [];

    if (isSolidRect) {
      for (let r = rMin; r <= rMax; r++) {
        const tr = rows[r];
        let cells = [];
        for (let c = cMin; c <= cMax; c++) {
          cells.push(tr.children[c] ? tr.children[c].innerText.trim() : '');
        }
        lines.push(cells.join('\t'));
      }
    } else {
      for (let r = rMin; r <= rMax; r++) {
        const tr = rows[r];
        if (!tr) continue;
        let cells = [];
        for (let c = cMin; c <= cMax; c++) {
          const td = tr.children[c];
          cells.push(td && td.classList.contains('col-selected') ? td.innerText.trim() : '');
        }
        if (cells.some(v => v !== '')) lines.push(cells.join('\t'));
      }
    }

    const text = lines.join('\n');
    e.clipboardData.setData('text/plain', text);
    if (typeof toast === 'function') {
      toast('📋 Copied ' + selected.length + ' cell(s)!', 'success');
    }
  });
});

function showToast(msg, type = 'info') {
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  el.innerHTML = `<span>${msg}</span>`;
  container.appendChild(el);
  setTimeout(() => el.remove(), 2000);
}

let isTabVisible = true;
document.addEventListener('visibilitychange', () => {
  isTabVisible = !document.hidden;
  if (isTabVisible) {
    loadTransactions();
    scheduleRefresh();
    scheduleLogPoll();
    scheduleTaskPoll();
    scheduleWDPoll();
  }
});

// ═══════════════════════════════════════════════════════════
// CORE CONFIG
// ═══════════════════════════════════════════════════════════
const getApiUrl = () => {
  if (window.location.protocol === 'file:') return 'http://127.0.0.1:9090' + CFG.apiPrefix;
  return window.location.origin + CFG.apiPrefix;
};
const API = getApiUrl();
const USER_API = CFG.userApiMode === 'absolute' ? '' : API;
// Master-embed support: the Master dashboard can open this page with
// ?token=<master sync token>. The node already treats that token as an
// admin on every request; here the SPA (a) reads it once, (b) removes it
// from the visible URL, (c) sends it as X-Master-Token on every API call
// and appends it to same-origin /api/ media links.
const MASTER_TOKEN = (() => {
  try {
    const u = new URL(window.location.href);
    const t = u.searchParams.get('token') || u.searchParams.get('master_token') || '';
    if (t) {
      u.searchParams.delete('token');
      u.searchParams.delete('master_token');
      window.history.replaceState(null, '', u.pathname + (u.search || '') + (u.hash || ''));
    }
    return t;
  } catch (e) { return ''; }
})();
function _mtAppend(u) {
  if (!MASTER_TOKEN || typeof u !== 'string') return u;
  if (u.indexOf('token=') !== -1) return u;
  const isLocal = u.startsWith(API + '/api/') || u.startsWith('/api/');
  if (!isLocal) return u;
  return u + (u.indexOf('?') !== -1 ? '&' : '?') + 'token=' + encodeURIComponent(MASTER_TOKEN);
}
if (MASTER_TOKEN) {
  const _mtFetch = window.fetch.bind(window);
  window.fetch = function(input, init) {
    init = init || {};
    let url = '';
    if (typeof input === 'string') url = input;
    else if (input && input.url) url = input.url;
    const headers = new Headers(init.headers || (input && input.headers) || {});
    const isLocal = url.startsWith(API + '/api/') || url.startsWith('/api/') || url.startsWith('/');
    if (isLocal && !headers.has('X-Master-Token')) headers.set('X-Master-Token', MASTER_TOKEN);
    init.headers = headers;
    return _mtFetch(input, init);
  };
  const _mtWrapSrc = (proto, prop) => {
    const desc = Object.getOwnPropertyDescriptor(proto, prop);
    if (!desc || !desc.set) return;
    Object.defineProperty(proto, prop, {
      configurable: true,
      get: desc.get,
      set(v) { desc.set.call(this, _mtAppend(v)); }
    });
  };
  _mtWrapSrc(HTMLImageElement.prototype, 'src');
  _mtWrapSrc(HTMLAnchorElement.prototype, 'href');
}

// ═══ Shared UI state — server-synced so every browser matches ═══
let _uiStateSaveTimer = null;
let _uiStateSavePending = false;
function collectUIState() {
    return {
        stableOrder: stableOrder,
        simpleWDOrder: simpleWDStableOrder,
        simpleWDCleared: [...simpleWDClearedTickets],
        simpleWDMissCounts: simpleWDMissCounts,
        liveTimes: window.wdTaskFirstTimeByTicket || {}
    };
}
async function flushUIStateToServer() {
    _uiStateSavePending = false;
    try {
        const res = await fetch(API + '/api/ui-state', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ state: collectUIState() })
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
    } catch (e) {
        console.warn('UI state save failed, retrying in 1.5s:', e);
        setTimeout(() => flushUIStateToServer(), 1500);
    }
}
// immediate=true bypasses the debounce — use this for deliberate one-off
// actions like Clear, where losing the save to a page reload is unacceptable.
function saveUIStateToServer(immediate = false) {
    if (_uiStateSaveTimer) clearTimeout(_uiStateSaveTimer);
    if (immediate) { flushUIStateToServer(); return; }
    _uiStateSavePending = true;
    _uiStateSaveTimer = setTimeout(() => flushUIStateToServer(), 600);
}
window.addEventListener('beforeunload', () => {
    if (_uiStateSavePending) {
        try { navigator.sendBeacon(API + '/api/ui-state', JSON.stringify({ state: collectUIState() })); } catch (e) {}
    }
});
async function loadUIStateFromServer() {
    try {
        const res = await fetch(API + '/api/ui-state', { cache: 'no-store' });
        const j = await res.json().catch(() => ({}));
        if (j.success && j.state) {
            if (Array.isArray(j.state.stableOrder)) stableOrder = j.state.stableOrder;
            if (Array.isArray(j.state.simpleWDOrder)) simpleWDStableOrder = j.state.simpleWDOrder;
            if (Array.isArray(j.state.simpleWDCleared)) simpleWDClearedTickets = new Set(j.state.simpleWDCleared);
            if (j.state.simpleWDMissCounts && typeof j.state.simpleWDMissCounts === 'object') {
                simpleWDMissCounts = j.state.simpleWDMissCounts;
            }
            if (j.state.liveTimes && typeof j.state.liveTimes === 'object') {
                window.wdTaskFirstTimeByTicket = j.state.liveTimes;
            }
        }
    } catch (e) {}
}

function escHtml(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function safeAttr(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

let allTxData = [], parsedBulkRows = [], selectedBank = 'bca', selectedType = 'regular';
let queuePaused = false, manualHistory = [], activeStatusTicket = null, logEntries = [], latestLogId = 0;
let stableOrder = JSON.parse(localStorage.getItem(LS_PREFIX + 'stable-order') || '[]');

// 🔧 Set to false to temporarily disable the Simple WD View tab (kept intact, just locked)
let SIMPLE_WD_VIEW_ENABLED = localStorage.getItem(LS_PREFIX + 'simplewd-enabled') === '1';
// Order = time the ticket entered Live Tasks. Newest on top, oldest at the bottom.
// No status tiers, no frozen positions. Tickets with no live time yet sit on top (next in sequence).
function updateStableOrder(data) {
  const ts = {}, idx = {};
  data.forEach((r, i) => { ts[r.ticket_id] = getSortDate(r).getTime(); idx[r.ticket_id] = i; });
  stableOrder = data.map(r => r.ticket_id).sort((x, y) => (ts[y] - ts[x]) || (idx[y] - idx[x]));
  const newOrderStr = stableOrder.join(',');
  if (newOrderStr !== window.__lastStableOrderStr) {
    window.__lastStableOrderStr = newOrderStr;
    localStorage.setItem(LS_PREFIX + 'stable-order', JSON.stringify(stableOrder));
    saveUIStateToServer();
  }
  return stableOrder;
}

let deviceConfig = {}, monitoringActive = false, configLoaded = false, isRemoteAccess = false;

const DEVICE_LABELS = [
  { name: 'Primary Device', subtitle: 'ONLINE TRANSFER', icon: '⚡', primary: true },
  { name: 'Device 2', subtitle: 'Secondary Unit', icon: '📱', primary: false },
  { name: 'Device 3', subtitle: 'Secondary Unit', icon: '📱', primary: false },
  { name: 'Device 4', subtitle: 'Secondary Unit', icon: '📱', primary: false },
  { name: 'Device 5', subtitle: 'Secondary Unit', icon: '📱', primary: false },
  { name: 'Device 6', subtitle: 'Secondary Unit', icon: '📱', primary: false }
];

const BANKS = [['BCA', 'bca'], ['BNI', 'bni'], ['BRI', 'bri'], ['Mandiri', 'mandiri'], ['OVO', 'ovo'], ['DANA', 'dana'], ['GoPay', 'gopay'], ['LinkAja', 'linkaja'], ['ShopeePay', 'shopeepay'], ['Sakuku', 'sakuku'], ['CIMB', 'cimb'], ['Danamon', 'danamon'], ['Permata', 'permata'], ['Maybank', 'maybank'], ['Panin', 'panin'], ['OCBC', 'ocbc'], ['BSI', 'bsi'], ['SeaBank', 'seabank'], ['Sumut', 'sumut'], ['BTN', 'btn'], ['BTPN', 'btpn'], ['Jago', 'jago'], ['Allo', 'allo'], ['Superbank', 'spb'], ['KEB Hana', 'line'], ['BCA Digital', 'bcadigi'], ['NEO', 'bnc'], ['NOBU', 'nobu'], ['SMBC', 'jenius'], ['UOB', 'uob'], ['Kaltimtara', 'kaltimtara']];

const INTERBANK_BANKS = { bca: 'BCA', bni: 'BNI', bri: 'BRI', mandiri: 'Bank Mandiri', cimb: 'CIMB Niaga', danamon: 'Bank Danamon', permata: 'Bank Permata', maybank: 'Maybank', panin: 'Bank Panin', ocbc: 'OCBC NISP', bsi: 'BSI', seabank: 'SeaBank', Sumut: 'Bank Sumut', btn: 'BTN', btpn: 'BTPN', jago: 'Bank Jago', allo: 'Allo Bank', spb: 'Superbank', line: 'KEB Hana', bcadigi: 'BCA Digital', bnc: 'NEO', nobu: 'NOBU', jenius: 'SMBC', uob: 'UOB', kaltimtara: 'Kaltimtara' };

// ═══════════════════════════════════════════════════════════
// THEME
// ═══════════════════════════════════════════════════════════
function initTheme() {
  const s = localStorage.getItem(LS_PREFIX + 'theme');
  const d = CFG.defaultDark
    ? (s ? s === 'dark' : true)
    : (s === 'dark' || (!s && window.matchMedia('(prefers-color-scheme: dark)').matches));
  document.documentElement.setAttribute('data-theme', d ? 'dark' : 'light');
  updateThemeToggle(d ? 'dark' : 'light');
  applySimpleWDLock();
}

function applySimpleWDLock() {
  const on = SIMPLE_WD_VIEW_ENABLED;
  const btn = document.getElementById('simplewd-tab-btn');
  if (btn) { btn.style.opacity = on ? '' : '0.4'; btn.style.cursor = on ? '' : 'not-allowed'; btn.title = on ? '' : 'Turned off — use the WD View button'; }
  const t = document.getElementById('simplewd-toggle');
  if (t) { t.classList.toggle('on', on); t.setAttribute('aria-pressed', on); t.textContent = '😀 ' + (on ? 'On' : 'Off'); }
}

function toggleSimpleWD() {
  SIMPLE_WD_VIEW_ENABLED = !SIMPLE_WD_VIEW_ENABLED;
  localStorage.setItem(LS_PREFIX + 'simplewd-enabled', SIMPLE_WD_VIEW_ENABLED ? '1' : '0');
  applySimpleWDLock();
  if (SIMPLE_WD_VIEW_ENABLED) {
    switchTab('simplewd');
    toast('📊 Simple WD View enabled', 'success');
  } else {
    const t = document.getElementById('tab-simplewd');
    if (t && t.classList.contains('active')) switchTab('all-tx');
    toast('📊 Simple WD View turned off', 'warning');
  }
}

function toggleTheme() {
  const c = document.documentElement.getAttribute('data-theme');
  const n = c === 'dark' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', n);
  localStorage.setItem(LS_PREFIX + 'theme', n);
  updateThemeToggle(n);
  toast('🎨 ' + n + ' mode', 'info');
}

function updateThemeToggle(t) {
  document.getElementById('theme-icon').textContent = t === 'dark' ? '🌙' : '☀️';
  document.getElementById('theme-label').textContent = t === 'dark' ? 'Dark' : 'Light';
}

// ═══════════════════════════════════════════════════════════
// SS ERRORS TAB  (NO MATCH / SS ERROR / INVALID — moved out of Pending by the agent)
// ═══════════════════════════════════════════════════════════
window.wdSSErrors = [];
function loadSSErrors() { if (typeof loadWDBotStatus === 'function') loadWDBotStatus(); }
function ssErrBadge(v) {
  if (v === 'NO MATCH') return '<span class="wd-ss-nomatch">NO MATCH</span>';
  if (v === 'INVALID')  return '<span class="wd-ss-nomatch">INVALID</span>';
  return '<span class="wd-ss-error">SS ERROR</span>';
}
function renderSSErrors(items) {
  if (Array.isArray(items)) window.wdSSErrors = items;
  const body = document.getElementById('sserr-body');
  if (!body) return;
  const all = window.wdSSErrors || [];
  const badge = document.getElementById('badge-sserrors');
  if (badge) badge.textContent = all.length;
  const f = document.getElementById('sserr-filter').value;
  const q = (document.getElementById('sserr-search').value || '').toLowerCase().trim();
  const rows = all.filter(r => {
    const res = r.ss_result || '';
    if (f !== 'ALL' && res !== f) return false;
    if (q && !((r.ticket_id + ' ' + r.username + ' ' + (r.bank_holder_name || '') + ' ' + (r.extracted_name || '')).toLowerCase().includes(q))) return false;
    return true;
  });
  document.getElementById('sserr-count').textContent = rows.length + ' ticket(s)';
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text-tertiary);padding:50px">No SS errors 🎉</td></tr>';
    return;
  }
  body.innerHTML = rows.map(r => {
    const res = r.ss_result || 'SS ERROR';
    const url = r.screenshot_file ? wdScreenshotUrl(r.screenshot_file) : '';
    const uname = wdUsernameCell(r.username, r.ticket_id, window.wdScreenshotChecks, r.screenshot_file);
    return '<tr><td style="font-family:var(--font-mono);font-size:var(--text-xs)">' + escHtml(fmtTime(r.timestamp)) + '</td>'
      + '<td style="color:var(--danger);font-family:var(--font-mono);font-size:var(--text-xs);font-weight:600">' + escHtml(r.ticket_id || '') + '</td>'
      + '<td style="font-weight:600">' + uname + '</td>'
      + '<td>' + ssErrBadge(res) + '</td>'
      + '<td>' + escHtml(r.bank_holder_name || '—') + '</td>'
      + '<td style="color:var(--danger)">' + escHtml(r.extracted_name || 'NOT FOUND') + '</td>'
      + '<td>' + escHtml(r.gc_name || '') + '</td>'
      + '<td>' + fmtAmt(r.amount) + '</td></tr>';
  }).join('');
}

// ═══════════════════════════════════════════════════════════
// TABS
// ═══════════════════════════════════════════════════════════
function switchTab(id) {
  if (CFG.hideMarkSent && id === 'marksent') return;
  if (id === 'wd' && CFG.agentR === false) return;
  if (id === 'simplewd' && !SIMPLE_WD_VIEW_ENABLED) {
    toast('🚫 Simple WD View is temporarily disabled', 'warning');
    return;
  }
  localStorage.setItem(LS_PREFIX + 'active-tab', id);
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
  const btn = document.querySelector('[data-tab="' + id + '"]');
  if (btn) btn.classList.add('active');
  const content = document.getElementById('tab-' + id);
  if (content) content.classList.add('active');
  if (id === 'devices' && !configLoaded) loadDeviceConfig();
  if (id === 'sheet') loadSheetConfig();
  if (id === 'monitoring') loadActiveTasks();
  if (id === 'log') renderLog();
  if (id === 'admin') { loadAuthorizedIPs(); rcLoadStatus(); }
  if (id === 'settings' || id === 'help') { if (typeof updLoadStatus === 'function') updLoadStatus(); }
  if (id === 'wd') loadWDBotStatus();
  if (id === 'screenshots') { smCheckPermissions(); smLoad(); }
  if (id === 'simplewd') { loadSimpleWDView(); applySimpleWDZoom(); }
}

function loadActiveTab() {
  const s = localStorage.getItem(LS_PREFIX + 'active-tab');
  if (CFG.hideMarkSent && s === 'marksent') { switchTab('all-tx'); return 'all-tx'; }
  if (s === 'wd' && CFG.agentR === false) { switchTab('all-tx'); return 'all-tx'; }
  if (s === 'simplewd' && !SIMPLE_WD_VIEW_ENABLED) { switchTab('all-tx'); return 'all-tx'; }
  if (s && document.getElementById('tab-' + s)) { switchTab(s); return s; }
  return 'all-tx';
}

// WD Subtabs
function switchWDTab(id, el) {
  localStorage.setItem(LS_PREFIX + 'wd-subtab', id);
  document.querySelectorAll('.wd-subtab-content').forEach(c => {
    c.style.display = 'none';
    c.classList.remove('active');
  });
  document.querySelectorAll('.wd-subtab').forEach(b => b.classList.remove('active'));
  const c = document.getElementById(id);
  if (c) { c.style.display = 'block'; c.classList.add('active'); }
  if (el) el.classList.add('active');
  if (id === 'wd-sserrors') loadSSErrors();
}

const savedWdTab = localStorage.getItem(LS_PREFIX + 'wd-subtab');
if (savedWdTab) {
  const el = document.querySelector(`[data-wdtab="${savedWdTab}"]`);
  if (el) switchWDTab(savedWdTab, el);
}

// ═══════════════════════════════════════════════════════════
// WD RENDER HELPERS
// ═══════════════════════════════════════════════════════════
function wdTagBadges(tags) {
  if (!tags || !tags.length) return '<span style="color:var(--text-muted);font-size:12px">—</span>';
  return tags.map(t => {
    if (t === 'NEW') return '<span class="wd-tag wd-tag-new">NEW</span>';
    if (t === 'OPTIONAL BANK') return '<span class="wd-tag wd-tag-opt">OPT BANK</span>';
    if (t === 'MANUAL PROCESS') return '<span class="wd-tag wd-tag-manual">MANUAL</span>';
    if (t.startsWith('BIG')) return '<span class="wd-tag wd-tag-big">BIG-A</span>';
    if (t === 'ALWAYS SEND') return '<span class="wd-tag wd-tag-opt">ALWAYS</span>';
    if (t === 'OTHERS') return '<span class="wd-tag wd-tag-manual">TEAMS ONLY</span>';
    return '<span class="wd-tag" style="background:var(--bg-elevated);color:var(--text-muted);border:1px solid var(--border-secondary)">' + escHtml(t) + '</span>';
  }).join('');
}

function wdReasonBadge(r) {
  const key = String(r || '').replace(/^py_/, '');
  const isRej = key.endsWith('_rejection');
  const base = key.replace(/_rejection$/, '');
  const labels = {
    auto_approve: ['wd-reason-auto', 'AUTO'],
    dual_gate_auto_approve: ['wd-reason-auto', 'DUAL-GATE'],
    manual_ui: ['wd-reason-manual', 'MANUAL'],
    bulk: ['wd-reason-bulk', 'BULK'],
    single: ['wd-reason-target', 'SINGLE'],
    targeted: ['wd-reason-target', 'TARGETED'],
    reply_quoted: ['wd-reason-quoted', 'QUOTED'],
    reply_specific: ['wd-reason-target', 'TARGETED']
  };
  const [cls, label] = labels[base] || ['', escHtml(base || 'approved').toUpperCase()];
  if (isRej) return '<span class="wd-reason wd-reason-rej">REJ · ' + label + '</span>';
  return '<span class="wd-reason ' + cls + '">' + label + '</span>';
}


function wdSSBadge(result) {
  if (!result) return '<span class="wd-ss-waiting">WAITING</span>';
  if (result === 'VALID') return '<span class="wd-ss-valid">VALID</span>';
  if (result === 'NO MATCH') return '<span class="wd-ss-nomatch">NO MATCH</span>';
  if (result === 'INVALID') return '<span class="wd-ss-invalid">INVALID</span>';
  if (result === 'SS ERROR') return '<span class="wd-ss-error">SS ERROR</span>';
  return '<span class="wd-ss-waiting">WAITING</span>';
}

function wdScreenshotUrl(rawPath) {
  if (!rawPath) return '';
  const norm = rawPath.replace(/\\/g, '/');
  return API + '/api/screenshots/' + norm.split('/').map(encodeURIComponent).join('/');
}

function wdUsernameCell(uname, ticketId, ssChecks, ownPath) {
  const safeUname = escHtml(uname || '');
  const ssCheck = (ssChecks || []).find(ss => ss.ticket_id === ticketId);
  let path = ssCheck ? (ssCheck.screenshot_file || ssCheck.screenshot || ssCheck.screenshot_path || ssCheck.ss_path || ssCheck.image_path || ssCheck.file || '') : '';
  if (!path) path = ownPath || '';
  if (!path) return safeUname;
  const url = wdScreenshotUrl(path);
  const urlAttr = url.replace(/'/g, "\\'");
  const label = safeAttr('SS Check • ' + (ticketId || ''));
  return '<span style="cursor:pointer;color:var(--primary);display:inline-flex;align-items:center;gap:5px;border-bottom:1px dashed rgba(var(--brand-primary-rgb),.5)" '
    + 'onmouseenter="smShowPreview(event,\'' + urlAttr + '\',\'' + label + '\',\'Screenshot Check\',0)" '
    + 'onmouseleave="smHidePreview()" '
    + 'onclick="window.open(\'' + urlAttr + '\',\'_blank\')">'
    + safeUname + ' <span style="font-size:12px">📸</span></span>';
}

function fmtAmt(v) { return v ? Number(v).toLocaleString('id-ID') : '—'; }
function fmtTime(ts) { return ts ? ts.slice(0, 16).replace('T', ' ') : '—'; }

function fmtDateShort(d) {
  const months = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];
  return d.getDate() + ' ' + months[d.getMonth()] + ' ' + d.getFullYear();
}

const MONTH_MAP = { JAN: 0, FEB: 1, MAR: 2, APR: 3, MAY: 4, JUN: 5, JUL: 6, AUG: 7, SEP: 8, OCT: 9, NOV: 10, DEC: 11 };

function parseLiveDateTime(dateStr, timeStr) {
  const parts = (dateStr || '').split(' ');
  if (parts.length < 3) return null;
  const day = parseInt(parts[0], 10);
  const month = MONTH_MAP[parts[1]];
  const year = parseInt(parts[2], 10);
  if (isNaN(day) || month === undefined || isNaN(year)) return null;
  const [h, m, s] = (timeStr || '00:00:00').split(':').map(Number);
  return new Date(year, month, day, h || 0, m || 0, s || 0);
}

function getSortDate(r) {
  // Time = FINISH time only (server process_time, stamped when a ticket completes).
  if (r.process_time) {
    const parsed = new Date(r.process_time.replace(' ', 'T'));
    if (!isNaN(parsed)) return parsed;
  }
  // Not finished yet (queued / processing): no time, stay above all finished rows,
  // newest-first by the site's created time.
  const c = r.created_time ? new Date(String(r.created_time).replace(' ', 'T')) : null;
  return new Date(4102444800000 + (c && !isNaN(c) ? c.getTime() : 0));
}

function renderWDPending(items) {
  const tbody = document.getElementById('wd-pending-tbody');
  const ovWrap = document.getElementById('wd-overview-pending-wrap');
  const badge = document.getElementById('wd-pending-badge');
  if (badge) badge.textContent = items ? items.length : 0;

  const empty = '<tr><td colspan="8" style="text-align:center;padding:50px"><div class="empty-state" style="padding:12px"><div class="icon" style="font-size:40px">📭</div><div class="title" style="font-size:var(--text-sm)">No pending approvals</div></div></td></tr>';

  if (!items || !items.length) {
    if (tbody) tbody.innerHTML = empty;
    if (ovWrap) ovWrap.innerHTML = '<div class="empty-state" style="padding:30px"><div class="icon" style="font-size:40px">📭</div><div class="title" style="font-size:var(--text-sm)">No pending approvals</div></div>';
    return;
  }

  const ssChecks = window.wdScreenshotChecks || [];

  const rows = items.map(p => {
    const tid = safeAttr(p.ticket_id || '');
    const uname = safeAttr(p.username || '');
    const gc = safeAttr(p.gc_name || '');
    const ssCheck = ssChecks.find(ss => ss.ticket_id === p.ticket_id);
    const result = ssCheck ? (ssCheck.remark_result || ssCheck.result || '') : (p.result || p.remark_result || '');

    return '<tr>' +
      '<td style="color:var(--info);font-family:var(--font-mono);font-size:var(--text-xs);font-weight:600">' + escHtml(p.ticket_id || '') + '</td>' +
      '<td style="font-weight:600">' + wdUsernameCell(p.username, p.ticket_id, ssChecks) + '</td>' +
      '<td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(p.gc_name || '') + '</td>' +
      '<td>' + wdTagBadges(p.tags) + '</td>' +
      '<td>' + wdSSBadge(result) + '</td>' +
      '<td style="font-family:var(--font-mono);color:var(--success);font-weight:600">' + fmtAmt(p.amount) + '</td>' +
      '<td style="color:var(--text-tertiary);font-size:var(--text-xs);font-family:var(--font-mono)">' + fmtTime(p.timestamp) + '</td>' +
      '<td style="text-align:center;white-space:nowrap"><button class="wd-act-approve" onclick="wdApproveTicket(\'' + uname + '\',\'' + tid + '\',\'' + gc + '\')">✓ Approve</button><button class="wd-act-remove" onclick="wdRemovePending(\'' + tid + '\')">✕</button></td>' +
      '</tr>';
  }).join('');

  if (tbody) tbody.innerHTML = rows;

  if (ovWrap) {
    const preview = items.slice(0, 5).map(p => {
      const tid = safeAttr(p.ticket_id || '');
      const uname = safeAttr(p.username || '');
      const gc = safeAttr(p.gc_name || '');
      return '<div style="display:flex;align-items:center;justify-content:space-between;padding:12px 0;border-bottom:1px solid var(--border-secondary)">' +
        '<div style="flex:1;min-width:0">' +
        '<div style="font-family:var(--font-mono);font-size:var(--text-xs);color:var(--info);font-weight:600">' + escHtml(p.ticket_id || '') + '</div>' +
        '<div style="font-size:var(--text-sm);font-weight:600;color:var(--text-primary);margin-top:3px">' + wdUsernameCell(p.username, p.ticket_id, ssChecks) + ' <span style="color:var(--text-tertiary);font-weight:400;font-size:11px">· ' + escHtml(p.gc_name || '') + '</span></div>' +
        '<div style="margin-top:5px">' + wdTagBadges(p.tags) + '</div>' +
        '</div>' +
        '<div style="text-align:right;flex-shrink:0;margin-left:14px">' +
        '<div style="font-family:var(--font-mono);font-size:var(--text-xs);color:var(--success);font-weight:600;margin-bottom:6px">' + fmtAmt(p.amount) + '</div>' +
        '<button class="wd-act-approve" onclick="wdApproveTicket(\'' + uname + '\',\'' + tid + '\',\'' + gc + '\')">✓</button>' +
        '<button class="wd-act-remove" onclick="wdRemovePending(\'' + tid + '\')">✕</button>' +
        '</div>' +
        '</div>';
    }).join('');
    ovWrap.innerHTML = preview + (items.length > 5 ? '<div style="text-align:center;padding:12px 0;font-size:var(--text-xs);color:var(--text-tertiary)">+' + (items.length - 5) + ' more</div>' : '');
  }
}

function renderWDScreenshots(items) {
  const tbody = document.getElementById('wd-screenshots-tbody');
  const badge = document.getElementById('wd-ss-badge');
  const activeCount = items ? items.filter(x => !x.remark_filled).length : 0;
  if (badge) badge.textContent = activeCount;
  if (!tbody) return;
  if (!items || !items.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:50px"><div class="empty-state" style="padding:12px"><div class="icon" style="font-size:40px">📷</div><div class="title" style="font-size:var(--text-sm)">No screenshot checks</div></div></td></tr>';
    return;
  }
  tbody.innerHTML = items.map(s => {
    const dismissedTag = (s.dismissed && !s.remark_filled) ? ' <span class="wd-tag" style="background:var(--danger-soft);color:var(--danger);border:1px solid rgba(248,113,113,.3)" title="Removed from Pending — screenshot check still running">DISMISSED</span>' : '';
    return '<tr style="' + (s.remark_filled ? 'opacity:0.55' : '') + '"><td style="color:var(--info);font-family:var(--font-mono);font-size:var(--text-xs);font-weight:600">' + escHtml(s.ticket_id || '') + '</td><td style="font-weight:600">' + wdUsernameCell(s.username, s.ticket_id, window.wdScreenshotChecks, s.screenshot_file) + dismissedTag + '</td><td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(s.bank_holder_name || '') + '</td><td>' + wdTagBadges(s.tags) + '</td><td>' + wdSSBadge(s.remark_result) + '</td><td style="text-align:center;font-family:var(--font-mono);font-size:var(--text-xs)">' + (s.retries || 0) + '/5</td><td style="color:var(--text-tertiary);font-size:11px;font-family:var(--font-mono)">' + (s.next_check_time ? s.next_check_time.slice(11, 16) : '—') + '</td></tr>';
  }).join('');
}

function renderWDApproved(items) {
  const tbody = document.getElementById('wd-approved-tbody');
  if (!tbody) return;
  if (!items || !items.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:50px"><div class="empty-state" style="padding:12px"><div class="icon" style="font-size:40px">✅</div><div class="title" style="font-size:var(--text-sm)">No approved tickets yet</div></div></td></tr>';
    return;
  }
  tbody.innerHTML = items.map(a => '<tr><td style="color:var(--info);font-family:var(--font-mono);font-size:var(--text-xs);font-weight:600">' + escHtml(a.ticket_id || '') + '</td><td style="font-weight:600">' + wdUsernameCell(a.username, a.ticket_id, window.wdScreenshotChecks, a.screenshot_file) + '</td><td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(a.gc_name || '') + '</td><td style="color:var(--text-secondary);font-size:var(--text-xs);max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + escHtml((a.reply_text || '').slice(0, 40)) + ((a.reply_text || '').length > 40 ? '…' : '') + '</td><td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(a.replied_by || '') + '</td><td>' + wdReasonBadge(a.reason) + '</td><td style="color:var(--text-tertiary);font-size:11px;font-family:var(--font-mono)">' + fmtTime(a.timestamp) + '</td></tr>').join('');
}

function renderWDNoReply(items, total) {
  const tbody = document.getElementById('wd-noreply-tbody');
  if (!tbody) return;   // this page has no No Reply tab
  document.getElementById('badge-noreply').textContent = total || 0;
  tbody.innerHTML = items.length
    ? items.map(r => '<tr><td>' + escHtml(r.ticket_id || '') + '</td><td>' + escHtml(r.username || '') + '</td><td>' + escHtml(r.gc_name || '') + '</td><td>' + fmtAmt(r.amount) + '</td><td>' + fmtTime(r.timestamp) + '</td></tr>').join('')
    : '<tr><td colspan="5" style="text-align:center;padding:50px;color:var(--text-tertiary)">No unanswered tickets</td></tr>';
}

function renderWDRejected(items) {
  const tbody = document.getElementById('wd-rejected-tbody');
  if (!tbody) return;
  if (!items || !items.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:50px"><div class="empty-state" style="padding:12px"><div class="icon" style="font-size:40px">❌</div><div class="title" style="font-size:var(--text-sm)">No rejected tickets yet</div></div></td></tr>';
    return;
  }
  tbody.innerHTML = items.map(r => '<tr><td style="color:var(--danger);font-family:var(--font-mono);font-size:var(--text-xs);font-weight:600">' + escHtml(r.ticket_id || '') + '</td><td style="font-weight:600">' + wdUsernameCell(r.username, r.ticket_id, window.wdScreenshotChecks, r.screenshot_file) + '</td><td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(r.gc_name || '') + '</td><td style="color:var(--text-secondary);font-size:var(--text-xs);max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + escHtml((r.reply_text || '').slice(0, 35)) + ((r.reply_text || '').length > 35 ? '…' : '') + '</td><td style="color:var(--text-tertiary);font-size:var(--text-xs)">' + escHtml(r.replied_by || '') + '</td><td>' + wdReasonBadge(r.reason) + '</td><td style="font-family:var(--font-mono);color:var(--text-secondary);font-size:var(--text-xs)">' + fmtAmt(r.amount) + '</td></tr>').join('');
}

// ═══════════════════════════════════════════════════════════
// AGENT R ACTIONS
// ═══════════════════════════════════════════════════════════
async function wdApproveTicket(username, ticketId, gcName) {
  if (!confirm('Approve ' + username + ' (' + ticketId + ')?')) return;
  try {
    const res = await fetch(API + '/api/wd/approve', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, ticket_id: ticketId, gc_name: gcName }) });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '✅ Approved: ' + username : '❌ ' + (j.error || 'Failed'), j.success ? 'success' : 'error');
    if (j.success) loadWDBotStatus();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function wdRemovePending(ticketId) {
  if (!confirm('Remove ticket ' + ticketId + ' from Pending?\nNote: if a screenshot check is still in progress for this ticket, it will keep running in the background and resolve to VALID/NO MATCH/SS ERROR in the Screenshots tab.')) return;
  try {
    const res = await fetch(API + '/api/wd/remove-pending', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ticket_id: ticketId }) });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? (j.still_checking ? '🗑 Removed from pending — SS check still running for ' + ticketId : '🗑 Removed: ' + ticketId) : '❌ ' + (j.error || 'Failed'), j.success ? 'warning' : 'error');
    if (j.success) loadWDBotStatus();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

const WD_CLEAR_ENDPOINTS = {
  pending: { url: '/api/wd/clear-pending', label: 'Pending' },
  screenshots: { url: '/api/wd/clear-screenshots', label: 'Screenshot checks' },
  approved: { url: '/api/wd/clear-approved', label: 'Approved' },
  rejected: { url: '/api/wd/clear-rejected', label: 'Rejected' },
  sserrors: { url: '/api/wd/clear-ss-errors', label: 'SS Errors' },
  noreply: { url: '/api/wd/clear-no-reply', label: 'No Reply' }
};

async function wdClearAll(kind) {
  const cfg = WD_CLEAR_ENDPOINTS[kind];
  if (!cfg) return;
  if (!confirm('Clear ALL ' + cfg.label + ' entries? This cannot be undone.')) return;
  try {
    const res = await fetch(API + cfg.url, { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '🗑 Cleared ' + (j.cleared || 0) + ' ' + cfg.label + ' entries' : '❌ ' + (j.error || 'Failed'), j.success ? 'warning' : 'error');
    if (j.success) loadWDBotStatus();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

// ═══════════════════════════════════════════════════════════
// POLLING
// ═══════════════════════════════════════════════════════════
let refreshTimeout = null, logTimeout = null, taskTimeout = null, wdTimeout = null;
let userIsSelectingText = false, selectionPauseSince = 0;
const SELECTION_PAUSE_MAX_MS = 20000;

document.addEventListener('selectionchange', () => {
  const sel = window.getSelection();
  const hasSelection = !!(sel && sel.toString().length > 0);
  if (hasSelection) {
    if (!userIsSelectingText) selectionPauseSince = Date.now();
    userIsSelectingText = true;
  } else {
    userIsSelectingText = false;
  }
});

function shouldPauseForSelection() {
  if (!userIsSelectingText) return false;
  if (Date.now() - selectionPauseSince > SELECTION_PAUSE_MAX_MS) { userIsSelectingText = false; return false; }
  return true;
}

function scheduleRefresh() {
  if (refreshTimeout) clearTimeout(refreshTimeout);
  refreshTimeout = setTimeout(async () => {
    if (!isTabVisible || shouldPauseForSelection()) { scheduleRefresh(); return; }
    await loadTransactions();
    scheduleRefresh();
  }, 3000);
}

function scheduleLogPoll() {
  if (logTimeout) clearTimeout(logTimeout);
  logTimeout = setTimeout(async () => {
    if (!shouldPauseForSelection()) await pollLog();
    scheduleLogPoll();
  }, 2000);
}

function scheduleTaskPoll() {
  if (taskTimeout) clearTimeout(taskTimeout);
  taskTimeout = setTimeout(async () => {
    if (!shouldPauseForSelection()) await loadActiveTasks();
    scheduleTaskPoll();
  }, 3000);
}

function scheduleWDPoll() {
  if (wdTimeout) clearTimeout(wdTimeout);
  wdTimeout = setTimeout(async () => {
    const w = document.getElementById('tab-wd');
    if (w && w.classList.contains('active') && !shouldPauseForSelection()) {
      await loadWDBotStatus();
      pollCheckerStatus();
    }
    scheduleWDPoll();
  }, 5000);
}

// ═══════════════════════════════════════════════════════════
// SIMPLE WD VIEW FUNCTIONS
// ═══════════════════════════════════════════════════════════
let simpleWDData = [];
let simpleWDZoomLevel = parseFloat(localStorage.getItem(LS_PREFIX + 'simplewd-zoom') || '1');
let simpleWDClearedTickets = new Set(JSON.parse(localStorage.getItem(LS_PREFIX + 'simplewd-cleared') || '[]'));
// Tracks how many consecutive polls a cleared ticket has been missing from
// the API before we forget it was cleared. Stops a single flaky/partial
// API response from silently un-clearing tickets (which made them "come back").
let simpleWDMissCounts = JSON.parse(localStorage.getItem(LS_PREFIX + 'simplewd-misscounts') || '{}');
const SIMPLEWD_PRUNE_AFTER_MISSES = 5;

// ✅ Server-confirmed pruning: after a ticket has been "missing" from
// /api/transactions for a few consecutive polls, ask the backend directly
// whether it still exists in self.all_data before ever forgetting it was
// cleared. This is the authoritative check — the local miss-counter above
// is just a gate to avoid spamming this endpoint on every single poll.
let _lastClearedPruneCheck = 0;
async function confirmAndPruneClearedTickets(candidateTickets) {
  if (!candidateTickets.length) return;
  const now = Date.now();
  if (now - _lastClearedPruneCheck < 30000) return; // at most once per 30s
  _lastClearedPruneCheck = now;
  try {
    const res = await fetch(API + '/api/tickets/exists', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tickets: candidateTickets })
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success || !Array.isArray(j.missing) || !j.missing.length) return;
    let changed = false;
    j.missing.forEach(t => {
      if (simpleWDClearedTickets.delete(t)) changed = true;
      delete simpleWDMissCounts[t];
    });
    if (changed) {
      localStorage.setItem(LS_PREFIX + 'simplewd-cleared', JSON.stringify([...simpleWDClearedTickets]));
      localStorage.setItem(LS_PREFIX + 'simplewd-misscounts', JSON.stringify(simpleWDMissCounts));
      saveUIStateToServer();
    }
  } catch (e) {
    // network hiccup — leave everything as-is, try again next time candidates exist
  }
}

function applySimpleWDZoom() {
  const scroll = document.querySelector('#tab-simplewd .wd-table-scroll');
  if (scroll) scroll.style.zoom = simpleWDZoomLevel;
  const label = document.getElementById('simpleWDZoomLabel');
  if (label) label.textContent = Math.round(simpleWDZoomLevel * 100) + '%';
  localStorage.setItem(LS_PREFIX + 'simplewd-zoom', String(simpleWDZoomLevel));
}

function simpleWDZoomIn() {
  simpleWDZoomLevel = Math.min(2, Math.round((simpleWDZoomLevel + 0.1) * 10) / 10);
  applySimpleWDZoom();
}

function simpleWDZoomOut() {
  simpleWDZoomLevel = Math.max(0.5, Math.round((simpleWDZoomLevel - 0.1) * 10) / 10);
  applySimpleWDZoom();
}

function simpleWDZoomReset() {
  simpleWDZoomLevel = 1;
  applySimpleWDZoom();
}

let smWDLoadToken = 0;
let __lastSimpleWDSig = '';
let simpleWDPollTimeout = null;

function computeSimpleWDSignature(rows) {
  let sig = rows.length + '|';
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    sig += r.ticket + ':' + r.status + ':' + r.total + ':' + r.device + ':' + r.deviceBank + ';';
  }
  return sig;
}

// silent=true is used by the background poller: no "Loading..." flash, and
// it skips the re-render entirely if nothing actually changed.
function loadSimpleWDView(silent = false) {
  const filter = document.getElementById('simpleWDFilter').value;
  const deviceFilter = document.getElementById('simpleWDDeviceFilter').value;
  const tbody = document.getElementById('simpleWDTbody');
  if (!silent) {
    tbody.innerHTML = '<tr><td colspan="36" style="text-align:center;padding:60px;color:var(--text-tertiary)">Loading...</td></tr>';
  }
  const myToken = ++smWDLoadToken;

  fetch(API + '/api/transactions', { cache: 'no-store' })
    .then(res => res.json())
    .then(data => {
      if (myToken !== smWDLoadToken) return;
      if (!data.success) {
        if (!silent) tbody.innerHTML = '<tr><td colspan="36" style="text-align:center;padding:60px;color:var(--danger)">Failed to load data</td></tr>';
        return;
      }
      const organized = organizeSimpleWDData(data.data, filter, deviceFilter);
      const sig = computeSimpleWDSignature(organized);
      if (silent && sig === __lastSimpleWDSig) return; // nothing changed — skip redundant re-render
      __lastSimpleWDSig = sig;
      simpleWDData = organized;
      renderSimpleWDTable();
    })
    .catch(err => {
      if (myToken !== smWDLoadToken) return;
      console.error('Error:', err);
      if (!silent) tbody.innerHTML = '<tr><td colspan="36" style="text-align:center;padding:60px;color:var(--danger)">Error loading data</td></tr>';
    });
}

// Keeps the Simple WD View live while it's the active tab, so new/changed
// transactions show up automatically without a manual refresh.
function scheduleSimpleWDPoll() {
  if (simpleWDPollTimeout) clearTimeout(simpleWDPollTimeout);
  simpleWDPollTimeout = setTimeout(async () => {
    const tab = document.getElementById('tab-simplewd');
    if (SIMPLE_WD_VIEW_ENABLED && isTabVisible && tab && tab.classList.contains('active') && !shouldPauseForSelection()) {
      loadSimpleWDView(true);
    }
    scheduleSimpleWDPoll();
  }, 4000);
}

function organizeSimpleWDData(transactions, filter, deviceFilter) {
  const now = new Date();
  const today = now.toISOString().split('T')[0];
  let filtered = transactions;

  if (filter === 'today') {
    filtered = transactions.filter(t => t.created_time && t.created_time.startsWith(today));
  } else if (filter === 'success') {
    filtered = transactions.filter(t => t.status === 'SUCCESS' || t.bot_status === 'success');
  }
  

  filtered = filtered.sort((a, b) => getSortDate(a) - getSortDate(b));

  const organized = [];
  filtered.forEach(tx => {
    // ✅ Only show a real time/date once we actually have one — process_time
    // (authoritative, server-recorded) or a live task time. No created_time
    // fallback, matching the main Transactions tab behavior.
    const liveRecForDisplay = window.wdTaskFirstTimeByTicket && window.wdTaskFirstTimeByTicket[tx.ticket_id];
    const displayRaw = (tx.process_time || '').trim(); // finish time only
    const timeMatch = displayRaw.match(/(\d{1,2}:\d{2}(:\d{2})?)/);
    const time = timeMatch ? timeMatch[1].substring(0, 5) : '—';
    const date = timeMatch ? (displayRaw.slice(0, timeMatch.index).trim() || '—') : (displayRaw || '—');
    const amount = parseInt(String(tx.amount).replace(/[^\d]/g, '')) || 0;
    const bankRaw = (tx.bank || '').toUpperCase();
    const status = (tx.bot_status || tx.status || 'PENDING').toUpperCase();

    let deviceNum = 1;
    let deviceBank = (bankRaw === 'MDR' || bankRaw.includes('MANDIRI')) ? 'MANDIRI' : ((bankRaw.includes('DANAMON') || bankRaw.includes('DNM')) ? 'DNM' : bankRaw);
    const remark = (tx.remark || '').toUpperCase();
    const deviceMatch = remark.match(/DEVICE\s*(\d+)/i);
    if (deviceMatch) {
      deviceNum = parseInt(deviceMatch[1]);
      if (deviceNum < 1 || deviceNum > 6) deviceNum = 1;
    }

    let fee = 0;
    const bankLower = (tx.bank || '').toLowerCase();

    if (bankLower.includes('dana') || bankLower.includes('ovo') || bankLower.includes('shopeepay')) {
      fee = 0;
    } else if (bankLower.includes('gopay') || bankLower.includes('linkaja')) {
      fee = 1000;
    } else {
      const mainBanks = ['BCA', 'BNI', 'BRI', 'MANDIRI', 'MDR', 'DNM', 'DANAMON'];
      const isMainBank = mainBanks.some(b => bankRaw.includes(b));
      if (!isMainBank && bankRaw) {
        fee = (deviceNum === 1) ? 6500 : 2500;
      }
    }

    const bankMatch = remark.match(/\((BCA|BNI|BRI|MDR|MANDIRI|DNM|DANAMON)\)/i);
    if (bankMatch) {
      const remarkBank = bankMatch[1].toUpperCase();
      deviceBank = (remarkBank === 'MDR') ? 'MANDIRI' : ((remarkBank === 'DANAMON') ? 'DNM' : remarkBank);
    }

    organized.push({
      time, date,
      userId: tx.username || '-',
      total: amount,
      fee,
      status,
      bank: bankRaw,
      device: `Device ${deviceNum}`,
      deviceBank,
      ticket: tx.ticket_id,
      _sortDate: getSortDate(tx)   // <-- add this
    });
  });

  // ✅ Prune cleared-tickets set against live server data — but only after a
  // ticket has been missing for several consecutive polls in a row. A single
  // flaky/partial API response should never be enough to un-clear a ticket
  // (that's what made cleared tickets "come back").
  const liveTicketSet = new Set(transactions.map(t => t.ticket_id));
  let clearedPruned = false;
  let missCountsChanged = false;

  // Guard: an empty/near-empty response while we have cleared tickets on
  // record is almost certainly a bad/partial response, not real archival —
  // don't count any ticket as "missing" this round.
  const responseLooksValid = transactions.length > 0 || simpleWDClearedTickets.size === 0;

  const pruneCandidates = [];
  if (responseLooksValid) {
    simpleWDClearedTickets.forEach(t => {
      if (!liveTicketSet.has(t)) {
        simpleWDMissCounts[t] = (simpleWDMissCounts[t] || 0) + 1;
        missCountsChanged = true;
        // ✅ Once it's been missing for several polls in a row, don't just
        // assume it's gone — ask the server to confirm before forgetting it.
        if (simpleWDMissCounts[t] >= SIMPLEWD_PRUNE_AFTER_MISSES) {
          pruneCandidates.push(t);
        }
      } else if (simpleWDMissCounts[t]) {
        delete simpleWDMissCounts[t]; // ticket is back — reset its miss streak
        missCountsChanged = true;
      }
    });
  }
  if (pruneCandidates.length) {
    confirmAndPruneClearedTickets(pruneCandidates); // async, fire-and-forget
  }

  if (clearedPruned) {
    localStorage.setItem(LS_PREFIX + 'simplewd-cleared', JSON.stringify([...simpleWDClearedTickets]));
  }
  if (clearedPruned || missCountsChanged) {
    localStorage.setItem(LS_PREFIX + 'simplewd-misscounts', JSON.stringify(simpleWDMissCounts));
    saveUIStateToServer();
  }

  const clearedFiltered = organized.filter(tx => !simpleWDClearedTickets.has(tx.ticket));

  // ✅ FIX: clearedFiltered is already in correct chronological order — it
  // was built by iterating `filtered`, which was sorted by getSortDate()
  // a few lines up. The old code then re-sorted it AGAIN using a frozen
  // "stable order" that locks each ticket's row position the moment it's
  // first inserted and never moves it again — even once a more accurate
  // timestamp becomes available. That's what caused rows to show out of
  // order (e.g. a 90,000 withdrawal appearing above a 175,000 one that
  // actually happened earlier). Unlike the Transactions tab, Simple WD
  // View has no row-position animation to protect, so it should always
  // just reflect the freshly computed chronological order.
  let finalFiltered = clearedFiltered;
  if (deviceFilter && deviceFilter !== 'all') {
    finalFiltered = finalFiltered.filter(tx => tx.device === deviceFilter);
  }

  return finalFiltered;
}

function renderSimpleWDTable() {
  const tbody = document.getElementById('simpleWDTbody');
  const stats = document.getElementById('simpleWDStats');

  if (simpleWDData.length === 0) {
    tbody.innerHTML = '<tr><td colspan="36" style="text-align:center;padding:60px;color:var(--text-tertiary)">No transactions found</td></tr>';
    stats.innerHTML = '';
    return;
  }

  let html = '';
  let totalAmount = 0;
  let totalFee = 0;
  let rowNumber = 1;
  const summary = {};
  for (let i = 1; i <= 6; i++) {
    summary[`Device ${i}`] = { BCA: 0, BNI: 0, BRI: 0, MANDIRI: 0, DNM: 0, OTHER: 0 };
  }

  simpleWDData.forEach(tx => {
    const isFailure = tx.status === 'FAILURE' || tx.status === 'FAILED';
    totalAmount += tx.total;
    totalFee += tx.fee;

    if (summary[tx.device] && summary[tx.device][tx.deviceBank] !== undefined) {
      summary[tx.device][tx.deviceBank] += tx.total;
    }

    const statusClass = 'wd-status-' + (tx.status || 'pending').toLowerCase();
    html += `<tr class="wd-row">
      <td class="wd-rownum-cell">${rowNumber}</td>
      <td>${tx.time}</td>
      <td>${tx.date}</td>
      <td><span class="wd-status-pill ${statusClass}">${tx.status}</span></td>
      <td>${tx.bank}</td>
      <td class="wd-userid-cell">${escHtml(tx.userId)}</td>`;

    for (let dev = 1; dev <= 6; dev++) {
      ['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM', 'OTHER'].forEach(bank => {
        // ✅ OTHER catches any bank that isn't one of the 4 named columns
        // (SeaBank, Dana, OVO, Gopay, CIMB, etc.) so the amount is never lost.
        const isMatch = bank === 'OTHER'
          ? (tx.device === `Device ${dev}` && !['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM'].includes(tx.deviceBank))
          : (tx.device === `Device ${dev}` && tx.deviceBank === bank);
        if (isMatch && tx.status === 'SUCCESS') {
          html += `<td class="wd-amount-cell">-${tx.total.toLocaleString()}</td>`;
        } else if (isMatch && isFailure) {
          html += `<td class="wd-amount-neutral">-${tx.total.toLocaleString()}-</td>`;
        } else {
          html += `<td></td>`;
        }
      });
    }
    html += `</tr>`;

    if (tx.fee > 0) {
      html += `<tr class="wd-row wd-fee-row">
        <td class="wd-rownum-cell">${rowNumber}</td>
        <td>${tx.time}</td>
        <td></td>
        <td><span class="wd-fee-pill">BIAYA</span></td>
        <td>-</td>
        <td class="wd-userid-cell">-</td>`;
      for (let dev = 1; dev <= 6; dev++) {
        ['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM', 'OTHER'].forEach(bank => {
          const isMatch = bank === 'OTHER'
            ? (tx.device === `Device ${dev}` && !['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM'].includes(tx.deviceBank))
            : (tx.device === `Device ${dev}` && tx.deviceBank === bank);
          if (isMatch && tx.status === 'SUCCESS') {
            html += `<td class="wd-amount-cell">-${tx.fee.toLocaleString()}</td>`;
          } else if (isMatch && isFailure) {
            html += `<td class="wd-amount-neutral">-${tx.fee.toLocaleString()}-</td>`;
          } else {
            html += `<td></td>`;
          }
        });
      }
      html += `</tr>`;
    }
    rowNumber++;
  });

  tbody.innerHTML = html;

  let summaryHtml = '<div class="wd-summary-bar">';
  summaryHtml += `<div class="wd-summary-pill"><span class="label">Transactions</span><span class="value">${simpleWDData.length}</span></div>`;
  summaryHtml += `<div class="wd-summary-pill"><span class="label">Amount</span><span class="value" style="color:var(--danger)">Rp ${totalAmount.toLocaleString()}</span></div>`;
  summaryHtml += `<div class="wd-summary-pill"><span class="label">Fees</span><span class="value" style="color:var(--warning)">Rp ${totalFee.toLocaleString()}</span></div>`;
  summaryHtml += `<button class="wd-summary-toggle" onclick="toggleWDDeviceSummary(this)">📋 Device Breakdown ▾</button>`;
  summaryHtml += `</div>`;
  summaryHtml += '<div class="wd-device-summary" id="wdDeviceSummaryBody"><table><tr><th style="text-align:left">Device</th><th>BCA</th><th>BNI</th><th>BRI</th><th>MANDIRI</th><th>DNM</th><th>OTHER</th></tr>';

  for (let i = 1; i <= 6; i++) {
    const dev = `Device ${i}`;
    const devLabel = (deviceConfig['Device' + i] && deviceConfig['Device' + i].name) ? deviceConfig['Device' + i].name : dev;
    summaryHtml += `<tr><td>${escHtml(devLabel)}</td>`;
    ['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM', 'OTHER'].forEach(bank => {
      const amount = summary[dev][bank];
      summaryHtml += `<td>${amount > 0 ? amount.toLocaleString() : '—'}</td>`;
    });
    summaryHtml += `</tr>`;
  }
  summaryHtml += `</table></div>`;
  stats.innerHTML = summaryHtml;
}

function clearSimpleWDView() {
  if (!confirm('Clear the Simple WD View? Only NEW transactions (not currently shown) will appear after this, even after refresh. Your actual transaction data is untouched.')) return;
  simpleWDData.forEach(tx => {
    if (tx.ticket) {
      simpleWDClearedTickets.add(tx.ticket);
      delete simpleWDMissCounts[tx.ticket]; // fresh miss-streak for anything just cleared
    }
  });
  localStorage.setItem(LS_PREFIX + 'simplewd-cleared', JSON.stringify([...simpleWDClearedTickets]));
  localStorage.setItem(LS_PREFIX + 'simplewd-misscounts', JSON.stringify(simpleWDMissCounts));
  simpleWDData = [];
  __lastSimpleWDSig = ''; // force the next poll to re-render, not skip it
  renderSimpleWDTable();
  saveUIStateToServer(true); // flush now — don't risk losing this to a quick refresh
  toast('🗑 Cleared ' + simpleWDClearedTickets.size + ' ticket(s) — only new ones will show now', 'info');
}

function resetSimpleWDClear() {
  if (!confirm('Un-clear everything? Previously cleared transactions will show again on next refresh.')) return;
  simpleWDClearedTickets = new Set();
  simpleWDMissCounts = {};
  localStorage.setItem(LS_PREFIX + 'simplewd-cleared', JSON.stringify([]));
  localStorage.setItem(LS_PREFIX + 'simplewd-misscounts', JSON.stringify({}));
  __lastSimpleWDSig = '';
  saveUIStateToServer(true);
  loadSimpleWDView();
  toast('♻️ Simple WD View clear reset', 'info');
}

function toggleWDDeviceSummary(btn) {
  const el = document.getElementById('wdDeviceSummaryBody');
  if (!el) return;
  el.classList.toggle('open');
  btn.innerHTML = el.classList.contains('open') ? '📋 Device Breakdown ▴' : '📋 Device Breakdown ▾';
}

function downloadSimpleWDCSV() {
  if (simpleWDData.length === 0) {
    alert('No data to download. Click Refresh first!');
    return;
  }

  let csv = 'No.,TIME,DATE,STATUS,bank,USER ID,';
  for (let i = 1; i <= 6; i++) {
    csv += `Device ${i} BCA,Device ${i} BNI,Device ${i} BRI,Device ${i} MANDIRI,Device ${i} DNM,Device ${i} OTHER,`;
  }
  csv = csv.slice(0, -1) + '\n';

  let rowNumber = 1;
  simpleWDData.forEach(tx => {
    csv += `${rowNumber},${tx.time},${tx.date},${tx.status},${tx.bank},${tx.userId},`;
    for (let dev = 1; dev <= 6; dev++) {
      ['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM', 'OTHER'].forEach(bank => {
        const isMatch = bank === 'OTHER'
          ? (tx.device === `Device ${dev}` && !['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM'].includes(tx.deviceBank))
          : (tx.device === `Device ${dev}` && tx.deviceBank === bank);
        if (isMatch) {
          csv += `-${tx.total},`;
        } else {
          csv += ',';
        }
      });
    }
    csv = csv.slice(0, -1) + '\n';

    if (tx.fee > 0) {
      csv += `${rowNumber},${tx.time},,BIAYA,-,-,`;
      for (let dev = 1; dev <= 6; dev++) {
        ['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM', 'OTHER'].forEach(bank => {
          const isMatch = bank === 'OTHER'
            ? (tx.device === `Device ${dev}` && !['BCA', 'BNI', 'BRI', 'MANDIRI', 'DNM'].includes(tx.deviceBank))
            : (tx.device === `Device ${dev}` && tx.deviceBank === bank);
          if (isMatch) {
            csv += `-${tx.fee},`;
          } else {
            csv += ',';
          }
        });
      }
      csv = csv.slice(0, -1) + '\n';
    }
    rowNumber++;
  });

  const blob = new Blob([csv], { type: 'text/csv' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `WITHDRAW_${new Date().toISOString().split('T')[0]}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

// ═══════════════════════════════════════════════════════════
// CONNECTION & MONITORING
// ═══════════════════════════════════════════════════════════
async function checkConnection() {
  const b = document.getElementById('conn-badge'), t = document.getElementById('conn-text'), s = document.getElementById('conn-spinner');
  try {
    const c = new AbortController();
    const tm = setTimeout(() => c.abort(), 3000);
    const res = await fetch(API + '/api/health', { signal: c.signal, cache: 'no-store' });
    clearTimeout(tm);
    if (res.ok) {
      b.className = 'conn-badge conn-ok';
      t.textContent = '● CONNECTED';
      s.style.display = 'none';
      document.getElementById('footer-status').textContent = '● Server connected';
      return true;
    }
  } catch (e) {}
  try {
    const res = await fetch(API + '/api/stats', { cache: 'no-store' });
    if (res.ok) {
      b.className = 'conn-badge conn-ok';
      t.textContent = '● CONNECTED';
      s.style.display = 'none';
      document.getElementById('footer-status').textContent = '● Server connected';
      return true;
    }
  } catch (e) {}
  b.className = 'conn-badge conn-err';
  t.textContent = '○ OFFLINE';
  s.style.display = 'inline-block';
  document.getElementById('footer-status').textContent = '● Disconnected';
  return false;
}

async function syncMonitoringState() {
  try {
    const res = await fetch(API + '/api/monitoring/status', { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (j.success && j.is_monitoring !== undefined) {
      // right after pressing Start the bot needs a few seconds to connect to Chrome
      if (!j.is_monitoring && Date.now() < (window.__monStartGraceUntil || 0)) return;
      if (j.is_monitoring !== monitoringActive) {
        if (monitoringActive && !j.is_monitoring) toast('⏹ Monitoring stopped by the bot — check the log', 'warning');
        setMonitoringUI(j.is_monitoring);
      }
      if (j.paused !== undefined) {
        queuePaused = j.paused;
        ['pause-btn', 'pause-btn2'].forEach(id => {
          const btn = document.getElementById(id);
          if (btn) {
            btn.textContent = queuePaused ? '▶ RESUME' : '⏸ PAUSE';
            btn.className = 'btn-sm btn-pause' + (queuePaused ? ' paused' : '');
          }
        });
      }
    }
  } catch (e) { setMonitoringUI(false); }
}

document.addEventListener('DOMContentLoaded', async () => {
  initTheme();
  buildBankPills();
  generateTicketId();
  buildDeviceGrid();
  buildInterbankList();
  updateClock();
  setInterval(updateClock, 1000);
  document.getElementById('search-input').addEventListener('input', debounce(filterTable, 250));
  document.getElementById('log-search').addEventListener('input', debounce(filterLog, 250));
  await syncMonitoringState();
  await checkConnection();
  await loadDeviceConfig();
  await loadWDConfig();
  await loadCheckerConfig();
  initAmountInputs();
  loadActiveTab();
  await loadUIStateFromServer();
  await loadTransactions();
  scheduleRefresh();
  scheduleLogPoll();
  scheduleTaskPoll();
  scheduleWDPoll();
  scheduleSimpleWDPoll();
  setInterval(checkConnection, 15000);
  setInterval(syncMonitoringState, 4000);
  const uiPing = () => {
    if (document.visibilityState === 'visible') {
      fetch(API + '/api/ui-ping', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
    }
  };
  uiPing();
  setInterval(uiPing, 30000);
  await detectAccessMode();
});

function updateClock() {
  const el = document.getElementById('footer-time');
  if (el) el.textContent = new Date().toLocaleString('id-ID');
}

function forceResort() {
  stableOrder = [];
  localStorage.removeItem(LS_PREFIX + 'stable-order');
  loadTransactions();
  toast('⟳ Refreshed & re-sorted', 'info');
}

// ═══════════════════════════════════════════════════════════
// TRANSACTIONS
// ═══════════════════════════════════════════════════════════
function computeTxSignature(data) {
  let sig = data.length + '|';
  for (let i = 0; i < data.length; i++) {
    const r = data[i];
    sig += r.ticket_id + ':' + r.bot_status + ':' + r.remark + ':' + r.balance + ':' + r.amount + ';';
  }
  return sig;
}
let __lastTxSig = '';

async function loadTransactions() {
  try {
    let txData = [], statJson = {};
    try {
      const r = await fetch(API + '/api/transactions', { cache: 'no-store' });
      if (r.ok) {
        const j = await r.json().catch(() => ({}));
        txData = j.data || [];
      }
    } catch (e) {}
    try {
      const r = await fetch(API + '/api/stats', { cache: 'no-store' });
      if (r.ok) statJson = await r.json().catch(() => ({}));
    } catch (e) {}
    allTxData = txData;
    const sig = computeTxSignature(txData);
    if (sig !== __lastTxSig) {
      __lastTxSig = sig;
      renderTable(allTxData);
    }
    updateStats(allTxData, statJson);
    document.getElementById('footer-status').textContent = '● ' + allTxData.length + ' records';
    setConnected(true);
  } catch (e) {
    console.error(e);
    renderTable([]);
    setConnected(false);
  }
}

function setConnected(ok) {
  const b = document.getElementById('conn-badge'), t = document.getElementById('conn-text'), s = document.getElementById('conn-spinner');
  if (ok) {
    b.className = 'conn-badge conn-ok';
    t.textContent = '● CONNECTED';
    s.style.display = 'none';
  } else {
    b.className = 'conn-badge conn-err';
    t.textContent = '○ OFFLINE';
    s.style.display = 'inline-block';
  }
}

function updateStats(data, stats) {
  const c = { success: 0, failure: 0, queued: 0, pending: 0, processing: 0, baseline: 0 };
  data.forEach(r => { if (r.bot_status) c[r.bot_status] = (c[r.bot_status] || 0) + 1; });
  document.getElementById('stat-total').textContent = data.length;
  document.getElementById('stat-success').textContent = c.success || 0;
  document.getElementById('stat-queued').textContent = c.queued || 0;
  document.getElementById('stat-pending').textContent = c.pending || 0;
  document.getElementById('stat-failed').textContent = c.failure || 0;
  const baselineEl = document.getElementById('stat-baseline');
  if (baselineEl) baselineEl.textContent = c.baseline || 0;
  document.getElementById('badge-all').textContent = data.length;

  if (stats && stats.queue_size !== undefined) {
    document.getElementById('stat-qsize').textContent = stats.queue_size || 0;
    document.getElementById('stat-tasks').textContent = stats.active_tasks || 0;
    queuePaused = stats.paused || false;
    ['pause-btn', 'pause-btn2'].forEach(id => {
      const btn = document.getElementById(id);
      if (!btn) return;
      btn.textContent = queuePaused ? '▶ RESUME' : '⏸ PAUSE';
      btn.className = 'btn-sm btn-pause' + (queuePaused ? ' paused' : '');
    });
    document.getElementById('queue-status-text').textContent = queuePaused ? 'Queue: ⏸ Paused' : 'Queue: Running';
  }
  updateMonitorStats(stats);
}

function updateMonitorStats(stats) {
  if (!stats) return;
  const g = document.getElementById('monitor-stats-grid');
  if (!g) return;
  g.innerHTML = [
    ['Queue Size', stats.queue_size || 0, 'var(--warning)'],
    ['Active Tasks', stats.active_tasks || 0, 'var(--primary)'],
    ['Processed', stats.processed_count || 0, 'var(--success)'],
    ['Queued', stats.queued_count || 0, 'var(--warning)'],
    ['Removed', stats.removed_count || 0, 'var(--text-muted)'],
    ['Processing', stats.processing_now || 0, 'var(--info)'],
    ['Total Records', stats.total_records || 0, 'var(--info)'],
    ['Paused', stats.paused ? 'YES' : 'NO', stats.paused ? 'var(--danger)' : 'var(--success)']
  ].map(([l, v, c]) => '<div><div class="label">' + l + '</div><div class="value" style="color:' + c + '">' + v + '</div></div>').join('');
}

// ═══════════════════════════════════════════════════════════
// TABLE RENDER
// ═══════════════════════════════════════════════════════════
let smPrevTicketOrder = new Set();

function renderTable(data) {
  const search = (document.getElementById('search-input').value || '').toLowerCase();
  const statusF = document.getElementById('status-filter').value;
  const bankF = document.getElementById('bank-filter').value.toLowerCase();

  const filtered = data.filter(r => {
    if (statusF && r.bot_status !== statusF) return false;
    if (bankF && !(r.bank || '').toLowerCase().includes(bankF)) return false;
    if (search && !`${r.ticket_id}${r.username}${r.account_name}${r.account_number}${r.remark}${r.balance || ''}`.toLowerCase().includes(search)) return false;
    return true;
  });

  updateStableOrder(data);
  const orderIndex = {};
  stableOrder.forEach((t, i) => orderIndex[t] = i);
  filtered.sort((a, b) => (orderIndex[a.ticket_id] ?? 999999) - (orderIndex[b.ticket_id] ?? 999999));

  const tbody = document.getElementById('tx-tbody');
  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="13" style="text-align:center;padding:60px"><div class="empty-state"><div class="icon">🔍</div><div class="title">No transactions found</div><div class="desc">Try adjusting your search or filters</div></div></td></tr>';
    smPrevTicketOrder = new Set();
    return;
  }

  const SKIP_ANIM_THRESHOLD = 150; // rows above this: skip FLIP position animation (too expensive)
  const skipAnim = filtered.length > SKIP_ANIM_THRESHOLD;

  const firstRects = {};
  const prevStatus = {};
  if (!skipAnim) {
    tbody.querySelectorAll('tr[data-ticket]').forEach(tr => {
      firstRects[tr.dataset.ticket] = tr.getBoundingClientRect();
      const badge = tr.querySelector('.badge');
      prevStatus[tr.dataset.ticket] = badge ? badge.className : '';
    });
  }

  tbody.innerHTML = filtered.map((r, i) => {
    const status = r.bot_status || 'pending';
    const remark = r.remark || '';
    const remarkClass = remark.includes('✅') || remark.includes('SUCCESS') ? 'remark-ok' : remark.includes('❌') || remark.includes('FAIL') ? 'remark-fail' : 'remark-pending';
    const amt = r.amount ? formatAmountDisplay(r.amount) : '0';
    const liveRec = window.wdTaskFirstTimeByTicket && window.wdTaskFirstTimeByTicket[r.ticket_id];
    const liveTime = liveRec ? liveRec.date + ' ' + liveRec.time : null;
    // ✅ Only show a real time once we actually have one — no created_time
    // fallback. Pending/queued tickets just show "—" until they're claimed.
    const time = (r.process_time || '').trim() || '—'; // finish time only
    const uname = escHtml(r.username || '—');
    const tid = safeAttr(r.ticket_id || '');
    const tidDisp = escHtml(r.ticket_id || '');
    const hasSS = !!(r.screenshot && r.screenshot.trim());

    let rawPath = '';
    if (hasSS) {
      const norm = r.screenshot.replace(/\\/g, '/');
      rawPath = norm.startsWith('screenshots/') ? norm.substring('screenshots/'.length) : norm;
    }
    const ssUrl = hasSS ? API + '/api/screenshots/' + rawPath.split('/').map(encodeURIComponent).join('/') : '';
    const ssAttr = ssUrl.replace(/'/g, "\\'");
    const safeName = safeAttr(r.account_name || '');
    const safeBank = safeAttr(r.bank || '');

    const nameHtml = hasSS
      ? '<span style="cursor:pointer;color:var(--primary);display:inline-flex;align-items:center;gap:5px;border-bottom:1px dashed rgba(var(--brand-primary-rgb),.5)" '
      + 'onmouseenter="smShowPreview(event,\'' + ssAttr + '\',\'' + safeName + '\',\'' + safeBank + '\',0)" '
      + 'onmouseleave="smHidePreview()" '
      + 'onclick="window.open(\'' + ssAttr + '\',\'_blank\')">'
      + escHtml((r.account_name || '').substring(0, 16)) + ((r.account_name || '').length > 16 ? '…' : '')
      + ' <span style="font-size:12px">📸</span></span>'
      : escHtml((r.account_name || '').substring(0, 16)) + ((r.account_name || '').length > 16 ? '…' : '');

    const hasBalSS = !!(r.balance_screenshot && r.balance_screenshot.trim());
    let balRawPath = '';
    if (hasBalSS) {
      const balNorm = r.balance_screenshot.replace(/\\/g, '/');
      balRawPath = balNorm.startsWith('screenshots/') ? balNorm.substring('screenshots/'.length) : balNorm;
    }
    const balSsUrl = hasBalSS ? API + '/api/screenshots/' + balRawPath.split('/').map(encodeURIComponent).join('/') : '';
    const balSsAttr = balSsUrl.replace(/'/g, "\\'");
    const balanceVal = (r.balance !== undefined && r.balance !== null && String(r.balance).trim() !== '') ? String(r.balance) : '—';
    const balanceLabel = safeAttr('Balance • ' + (r.ticket_id || ''));

    const balanceHtml = hasBalSS
      ? '<span style="cursor:pointer;color:var(--warning);display:inline-flex;align-items:center;gap:5px;border-bottom:1px dashed rgba(251,191,36,.5)" '
      + 'onmouseenter="smShowPreview(event,\'' + balSsAttr + '\',\'' + balanceLabel + '\',\'Balance\',0)" '
      + 'onmouseleave="smHidePreview()" '
      + 'onclick="window.open(\'' + balSsAttr + '\',\'_blank\')">'
      + escHtml(balanceVal)
      + ' <span style="font-size:12px">📸</span></span>'
      : escHtml(balanceVal);

    let actionsHtml = '';
    if (!isRemoteAccess) {
      if (status !== 'removed' && status !== 'success' && status !== 'baseline') {
        actionsHtml += '<button class="act-btn act-remove" onclick="removeOneTicket(\'' + tid + '\')">✕</button>';
      }
    }

    return '<tr class="status-' + status + '" data-ticket="' + escHtml(r.ticket_id || '') + '">'
      + '<td class="check-col"><input type="checkbox" class="row-chk" value="' + escHtml(r.ticket_id || '') + '" onchange="updateSelCount()"></td>'
      + '<td style="color:var(--text-tertiary);font-weight:600">' + (i + 1) + '</td>'
      + '<td data-copy onclick="copyText(\'' + tid + '\')" style="font-weight:600">' + tidDisp + '</td>'
      + '<td class="username-cell" title="' + uname + '">' + uname + '</td>'
      + '<td><span style="color:var(--primary);font-weight:700">' + escHtml(r.bank || '') + '</span></td>'
      + '<td data-copy onclick="copyText(\'' + safeAttr(r.account_number || '') + '\')">' + escHtml(r.account_number || '') + '</td>'
      + '<td title="' + escHtml(r.account_name || '') + '">' + nameHtml + '</td>'
      + '<td title="Balance" style="color:var(--warning);font-weight:600">' + balanceHtml + '</td>'
      + '<td style="color:var(--success);font-weight:700">' + (status === 'failure' ? '<span style="color:var(--danger);font-weight:800;letter-spacing:.5px;cursor:help" title="Amount hidden for failed tickets — verify the real amount on the bank/e-wallet site before resending">🔒 CHECK WEB</span>' : escHtml(String(amt || ''))) + '</td>'
      + '<td class="status-cell"><span class="badge badge-' + status + '" onclick="openStatusPopup(event,\'' + tid + '\')">' + status.toUpperCase() + '</span><span class="edit-hint">✏️ Edit</span>' + (status === 'failure' ? '<div class="balance-check-notice" title="Verify the actual account balance before resending this withdrawal">⚠️ Check balance first</div>' : '') + '</td>'
      + '<td class="' + remarkClass + '" title="' + escHtml(remark) + '">' + escHtml(remark.substring(0, 26)) + (remark.length > 26 ? '…' : '') + '</td>'
      + '<td class="time-cell" style="color:var(--text-tertiary);font-weight:600;white-space:nowrap;overflow:visible;text-overflow:clip;max-width:none;min-width:220px;">' + time + '</td>'
      + '<td>' + actionsHtml + '</td></tr>';
  }).join('');

  const rows = tbody.querySelectorAll('tr[data-ticket]');
  const currentTicketSet = new Set();

  rows.forEach(tr => {
    const ticket = tr.dataset.ticket;
    currentTicketSet.add(ticket);
    if (skipAnim) return; // large table: no per-row reflow/animation cost
    const first = firstRects[ticket];
    if (!first) {
      tr.classList.add('row-entering');
      tr.addEventListener('animationend', () => tr.classList.remove('row-entering'), { once: true });
      return;
    }
    const last = tr.getBoundingClientRect();
    const deltaY = first.top - last.top;
    if (Math.abs(deltaY) > 1) {
      tr.style.transition = 'none';
      tr.style.transform = 'translateY(' + deltaY + 'px)';
      requestAnimationFrame(() => {
        tr.style.transition = 'transform .45s cubic-bezier(0.22,1,0.36,1)';
        tr.style.transform = 'translateY(0)';
      });
    }
    const badge = tr.querySelector('.badge');
    const newStatusClass = badge ? badge.className : '';
    if (prevStatus[ticket] !== undefined && prevStatus[ticket] !== newStatusClass) {
      tr.classList.remove('row-flash');
      void tr.offsetWidth;
      tr.classList.add('row-flash');
    }
  });

  smPrevTicketOrder = currentTicketSet;
}

function filterTable() { __lastTxSig = ''; renderTable(allTxData); }

function formatAmountDisplay(amount) {
  if (!amount) return '0';
  const digits = String(amount).replace(/[^\d]/g, '');
  if (!digits) return '0';
  return parseInt(digits, 10).toLocaleString('en-US');
}

function toggleAllCheck(m) {
  document.querySelectorAll('.row-chk').forEach(c => c.checked = m.checked);
  updateSelCount();
}

function updateSelCount() {
  document.getElementById('sel-count').textContent = document.querySelectorAll('.row-chk:checked').length + ' selected';
}

function getSelectedTickets() {
  return [...document.querySelectorAll('.row-chk:checked')].map(c => c.value);
}

// ═══════════════════════════════════════════════════════════
// STATUS POPUP
// ═══════════════════════════════════════════════════════════
function openStatusPopup(event, ticket) {
  event.stopPropagation();
  activeStatusTicket = ticket;
  const popup = document.getElementById('status-popup');
  const overlay = document.getElementById('status-overlay');
  const rect = event.currentTarget.getBoundingClientRect();
  let top = rect.bottom + 6, left = rect.left;
  if (left + 190 > window.innerWidth) left = window.innerWidth - 195;
  if (top + 260 > window.innerHeight) top = rect.top - 265;
  popup.style.top = top + 'px';
  popup.style.left = left + 'px';
  popup.classList.add('open');
  overlay.classList.add('open');
}

function closeStatusPopup() {
  document.getElementById('status-popup').classList.remove('open');
  document.getElementById('status-overlay').classList.remove('open');
  activeStatusTicket = null;
}

async function applyStatus(newStatus) {
  const ticket = activeStatusTicket;
  closeStatusPopup();
  if (!ticket) return;
  try {
    const res = await fetch(API + '/api/ticket/status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket, status: newStatus })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      const row = allTxData.find(r => r.ticket_id === ticket);
      if (row) row.bot_status = newStatus;
      renderTable(allTxData);
      toast('✏️ ' + ticket + ' → ' + newStatus.toUpperCase(), 'success');
    } else {
      toast('❌ ' + (j.error || 'Update failed'), 'error');
    }
  } catch (e) {
    const row = allTxData.find(r => r.ticket_id === ticket);
    if (row) row.bot_status = newStatus;
    renderTable(allTxData);
    toast('⚠️ ' + ticket + ' → ' + newStatus.toUpperCase() + ' (local)', 'warning');
  }
}

// ═══════════════════════════════════════════════════════════
// QUEUE ACTIONS
// ═══════════════════════════════════════════════════════════
const _inFlightRetries = new Set();

async function addOneToQueue(ticket) {
  if (_inFlightRetries.has(ticket)) { toast('⏳ Already processing that retry…', 'info'); return; }
  if (!confirm('➕ Add ticket "' + ticket + '" to queue?')) return;
  _inFlightRetries.add(ticket);
  try {
    const res = await fetch(API + '/api/queue/retry-add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tickets: [ticket] })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success && j.added > 0) toast('🔄 Retry created for ' + ticket, 'success');
    else toast('❌ ' + (j.results && j.results[0] && j.results[0].error ? j.results[0].error : (j.error || 'Failed')), 'error');
    loadTransactions();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
  finally { _inFlightRetries.delete(ticket); }
}

async function removeSelected() {
  const tickets = getSelectedTickets();
  if (!tickets.length) return toast('Select rows to remove', 'info');
  if (!confirm('Permanently delete ' + tickets.length + ' ticket(s)?')) return;
  try {
    const c = new AbortController();
    const tm = setTimeout(() => c.abort(), 12000);
    const res = await fetch(API + '/api/tickets/remove-bulk', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tickets }),
      signal: c.signal
    });
    clearTimeout(tm);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('🗑 Deleted ' + j.deleted + '/' + tickets.length + ' ticket(s)', 'success');
      await loadTransactions();
      document.getElementById('chk-all').checked = false;
      updateSelCount();
    } else toast('❌ ' + (j.error || 'Delete failed'), 'error');
  } catch (e) {
    if (e.name === 'AbortError') toast('⏳ Request timed out', 'warning');
    else toast('❌ ' + (e.message || 'Failed'), 'error');
  }
}

async function removeOneTicket(ticket) {
  try {
    const res = await fetch(API + '/api/ticket/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success && j.deleted) {
      toast('🗑 Removed ' + ticket, 'success');
      await loadTransactions();
    } else toast('❌ Remove failed', 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function toggleQueuePause() {
  try {
    const res = await fetch(API + '/api/queue/pause', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    queuePaused = j.paused;
    toast(queuePaused ? '⏸ Queue paused' : '▶ Queue resumed', queuePaused ? 'warning' : 'success');
    loadTransactions();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function clearQueue() {
  if (!confirm('Clear all pending transactions from queue?')) return;
  try {
    await fetch(API + '/api/queue/clear', { method: 'POST' });
    toast('🗑 Queue cleared', 'success');
    loadTransactions();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

function copyText(text) {
  navigator.clipboard.writeText(text).then(() => toast('📋 Copied: ' + text, 'info'));
}

// ═══════════════════════════════════════════════════════════
// SS SEARCH
// ═══════════════════════════════════════════════════════════
function openSSSearch(prefill) {
  switchTab('sssearch');
  const inp = document.getElementById('ss-search-input');
  if (inp) inp.value = prefill || '';
  setTimeout(() => { if (inp) inp.focus(); if (prefill) runSSSearch(); }, 50);
}

function closeSSSearch() {}

function clearSSSearch() {
  const inp = document.getElementById('ss-search-input');
  if (inp) inp.value = '';
  const box = document.getElementById('ss-search-results');
  if (box) box.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--text-tertiary);padding:90px 0;font-size:var(--text-sm);"><div style="font-size:52px;opacity:.35;margin-bottom:16px;">📸</div>Enter a ticket ID and hit Search</div>';
  const c = document.getElementById('ss-search-count');
  if (c) c.textContent = '0 screenshot(s)';
}

async function runSSSearch() {
  const q = (document.getElementById('ss-search-input').value || '').trim();
  const box = document.getElementById('ss-search-results');
  const countEl = document.getElementById('ss-search-count');
  if (!q) { toast('⚠️ Enter a ticket ID first', 'info'); return; }

  box.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--text-tertiary);padding:60px 0;"><div class="loading-spinner" style="width:28px;height:28px;margin:0 auto 12px;display:block;"></div>Searching screenshots…</div>';

  try {
    const res = await fetch(API + '/api/screenshots/search?q=' + encodeURIComponent(q), { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (!j.success) {
      box.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--danger);padding:60px 0;">❌ ' + escHtml(j.error || 'Search failed') + '</div>';
      countEl.textContent = '0 screenshot(s)';
      return;
    }
    const items = j.results || [];
    countEl.textContent = items.length + ' screenshot(s) found for "' + q + '"';
    if (!items.length) {
      box.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--text-tertiary);padding:60px 0;"><div style="font-size:38px;opacity:.4;margin-bottom:12px;">📭</div>No screenshots found for "' + escHtml(q) + '"</div>';
      return;
    }
    box.innerHTML = items.map(it => {
      const full = it.url.startsWith('http') ? it.url : API + it.url;
      const urlAttr = safeAttr(full);
      return '<div style="background:var(--bg-elevated);border:1px solid var(--border-secondary);border-radius:12px;overflow:hidden;cursor:pointer;" onmouseenter="smShowPreview(event,\'' + urlAttr + '\',\'' + safeAttr(it.name) + '\',\'' + safeAttr(it.folder_label || it.folder) + '\',' + (it.size || 0) + ')" onmouseleave="smHidePreview()" onclick="window.open(\'' + urlAttr + '\',\'_blank\')">'
        + '<img src="' + urlAttr + '" loading="lazy" style="width:100%;height:140px;object-fit:cover;display:block;background:#111;">'
        + '<div style="padding:10px 12px;">'
        + '<div style="font-size:11px;font-family:var(--font-mono);color:var(--text-primary);word-break:break-all;line-height:1.5;">' + escHtml(it.name) + '</div>'
        + '<div style="margin-top:5px;display:flex;justify-content:space-between;gap:7px;font-size:10px;font-family:var(--font-mono);color:var(--text-tertiary);"><span style="color:var(--primary);font-weight:700;">📁 ' + escHtml(it.folder_label || it.folder) + '</span><span>' + (it.size ? smFormatFileSize(it.size) : '') + '</span></div>'
        + '</div></div>';
    }).join('');
  } catch (e) {
    box.innerHTML = '<div style="grid-column:1/-1;text-align:center;color:var(--danger);padding:60px 0;">❌ ' + escHtml(e.message) + '</div>';
    countEl.textContent = '0 screenshot(s)';
  }
}

function exportCSV() {
  const headers = ['Ticket ID', 'Username', 'Bank', 'Account Number', 'Account Name', 'Balance', 'Amount', 'Status', 'Remark', 'Created Time'];
  const rows = allTxData.map(r => [r.ticket_id, r.username, r.bank, r.account_number, r.account_name, r.balance, r.amount, r.bot_status, r.remark, r.created_time]);
  const csv = [headers, ...rows].map(r => r.map(v => '"' + String(v || '').replace(/"/g, '""') + '"').join(',')).join('\n');
  const blob = new Blob([csv], { type: 'text/csv' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = CFG.storagePrefix + '_' + Date.now() + '.csv';
  a.click();
  URL.revokeObjectURL(url);
  toast('⬇ CSV exported', 'success');
}

// ═══════════════════════════════════════════════════════════
// MANUAL ENTRY
// ═══════════════════════════════════════════════════════════
function buildBankPills() {
  document.getElementById('bank-pills').innerHTML = BANKS.map(([l, v]) => '<div class="bank-pill' + (v === 'bca' ? ' selected' : '') + '" data-bank="' + v + '" onclick="selectBank(this)">' + l + '</div>').join('');
}

function selectBank(el) {
  document.querySelectorAll('.bank-pill').forEach(p => p.classList.remove('selected'));
  el.classList.add('selected');
  selectedBank = el.dataset.bank;
}

function selectType(el) {
  document.querySelectorAll('.type-pill').forEach(p => p.classList.remove('selected'));
  el.classList.add('selected');
  selectedType = el.dataset.type;
}

function generateTicketId() {
  const n = new Date(), pad = s => String(s).padStart(2, '0');
  document.getElementById('m-ticket').value = 'MANUAL-' + n.getFullYear() + pad(n.getMonth() + 1) + pad(n.getDate()) + pad(n.getHours()) + pad(n.getMinutes()) + pad(n.getSeconds());
}

function clearManualForm() {
  generateTicketId();
  ['m-username', 'm-amount', 'm-account', 'm-name'].forEach(id => document.getElementById(id).value = '');
  selectBank(document.querySelector('[data-bank="bca"]'));
  selectType(document.querySelector('[data-type="regular"]'));
}

function getManualPayload() {
  const ticket = document.getElementById('m-ticket').value.trim();
  const username = document.getElementById('m-username').value.trim();
  const amount = document.getElementById('m-amount').value.trim();
  const account = document.getElementById('m-account').value.trim();
  const name = document.getElementById('m-name').value.trim();
  if (!ticket) { toast('⚠️ Ticket required', 'info'); return null; }
  if (!amount) { toast('⚠️ Amount required', 'info'); return null; }
  if (!account) { toast('⚠️ Account required', 'info'); return null; }
  if (!name) { toast('⚠️ Name required', 'info'); return null; }
  return { ticket, username: username || 'MANUAL', amount, account, name, bank: selectedBank, type: selectedType };
}

async function addManualToQueue() {
  const payload = getManualPayload();
  if (!payload) return;
  try {
    const res = await fetch(API + '/api/manual/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('✅ ' + payload.ticket + ' added', 'success');
      addToManualHistory(payload, 'Queued');
      clearManualForm();
      loadTransactions();
    } else toast('❌ ' + (j.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function processManualNow() {
  await addManualToQueue();
  if (queuePaused && confirm('Queue paused. Resume?')) await toggleQueuePause();
}

function addToManualHistory(payload, status) {
  manualHistory.unshift({ ...payload, status, time: new Date().toLocaleTimeString('id-ID') });
  if (manualHistory.length > 200) manualHistory.length = 200;
  renderManualHistory();
}

function renderManualHistory() {
  const tbody = document.getElementById('manual-history-body');
  if (!manualHistory.length) {
    tbody.innerHTML = '<tr><td colspan="10" style="text-align:center;padding:28px;color:var(--text-tertiary)">No entries yet</td></tr>';
    return;
  }
  tbody.innerHTML = manualHistory.slice(0, 20).map((r, i) => '<tr><td style="color:var(--text-tertiary);font-weight:600">' + (i + 1) + '</td><td style="font-size:var(--text-xs)">' + escHtml(r.ticket) + '</td><td class="username-cell">' + escHtml(r.username || '—') + '</td><td>' + escHtml(r.account) + '</td><td>' + escHtml(r.name) + '</td><td style="color:var(--primary);font-weight:700">' + escHtml((r.bank || '').toUpperCase()) + '</td><td style="color:var(--success);font-weight:700">' + escHtml(r.amount) + '</td><td><span class="badge badge-' + (r.type || '').toLowerCase() + '">' + escHtml(r.type) + '</span></td><td><span class="badge badge-' + (r.status || '').toLowerCase() + '">' + escHtml(r.status) + '</span></td><td style="color:var(--text-tertiary)">' + r.time + '</td></tr>').join('');
}

// ═══════════════════════════════════════════════════════════
// MARK TICKET REMARK (editable text, default "DONE MANUAL")
// ═══════════════════════════════════════════════════════════
let markSentBusy = false;
const MARK_DEFAULT_REMARK = 'DONE MANUAL';

function getMarkRemark() {
  const v = (document.getElementById('ms-remark-text').value || '').replace(/\s+/g, ' ').trim();
  return v || MARK_DEFAULT_REMARK;
}
function updateMarkSentLabels() {
  const t = getMarkRemark();
  const d = new Date().toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
  document.getElementById('ms-title-text').textContent = t;
  document.getElementById('ms-run-btn').textContent = '✅ Mark as ' + t + ' and AUTO SEND';
  document.getElementById('ms-preview').textContent = 'Will be written as: ' + d + ' ' + t;
}
async function saveMarkRemark() {
  try {
    const res = await fetch(API + '/api/ticket/mark-config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ remark_text: getMarkRemark() })
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Save failed');
    document.getElementById('ms-remark-text').value = j.remark_text;
    updateMarkSentLabels();
    toast('✅ Remark text saved: ' + j.remark_text, 'success');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}
function resetMarkRemark() {
  document.getElementById('ms-remark-text').value = MARK_DEFAULT_REMARK;
  updateMarkSentLabels();
  saveMarkRemark();
}
(async function loadMarkRemark() {
  try {
    const r = await fetch(API + '/api/ticket/mark-config');
    const j = await r.json();
    if (j.success && j.remark_text) document.getElementById('ms-remark-text').value = j.remark_text;
  } catch (e) {}
  updateMarkSentLabels();
})();

function renderMarkSent(results) {
  const tbody = document.getElementById('ms-results-body');
  if (!results.length) {
    tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;padding:28px;color:var(--text-tertiary)">No results yet</td></tr>';
    return;
  }
  const cls = { done: 'success', unverified: 'warning', not_found: 'warning', error: 'danger' };
  const label = { done: 'DONE', unverified: 'UNVERIFIED', not_found: 'NOT FOUND', error: 'ERROR' };
  tbody.innerHTML = results.map((r, i) =>
    '<tr><td style="color:var(--text-tertiary);font-weight:600">' + (i + 1) + '</td>' +
    '<td style="font-size:var(--text-xs)">' + escHtml(r.ticket) + '</td>' +
    '<td><span class="badge badge-' + (cls[r.status] || 'info') + '">' + (label[r.status] || escHtml(r.status)) + '</span></td>' +
    '<td>' + escHtml(r.remark || r.message || '') + (r.remark && r.message ? ' <span style="color:var(--text-tertiary)">— ' + escHtml(r.message) + '</span>' : '') + '</td></tr>'
  ).join('');
}

async function runMarkSent() {
  if (markSentBusy) return;
  const raw = document.getElementById('ms-tickets').value;
  const tickets = [...new Set(raw.split(/[\s,;]+/).map(s => s.trim()).filter(Boolean))];
  if (!tickets.length) { toast('⚠️ Paste at least one Ticket ID', 'info'); return; }
  if (tickets.length > 200) { toast('⚠️ Max 200 tickets at a time', 'info'); return; }
  const btn = document.getElementById('ms-run-btn');
  const prog = document.getElementById('ms-progress');
  markSentBusy = true; btn.disabled = true;
  renderMarkSent([]);
  prog.textContent = 'Starting…';
  try {
    const res = await fetch(API + '/api/ticket/mark-sent', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tickets, remark_text: getMarkRemark() })
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Failed to start');
    while (true) {
      await new Promise(r => setTimeout(r, 1500));
      const sr = await fetch(API + '/api/ticket/mark-sent/' + j.job_id);
      const s = await sr.json().catch(() => ({}));
      if (!s.success) throw new Error(s.error || 'Lost job status');
      renderMarkSent(s.results || []);
      prog.textContent = (s.done || 0) + ' / ' + s.total + ' processed…';
      if (s.status === 'finished' || s.status === 'failed') {
        if (s.status === 'failed') throw new Error(s.error || 'Job failed');
        const ok = (s.results || []).filter(r => r.status === 'done').length;
        prog.textContent = 'Finished — ' + ok + ' / ' + s.total + ' updated';
        toast('✅ ' + ok + ' / ' + s.total + ' ticket(s) marked ' + getMarkRemark(), ok === s.total ? 'success' : 'info');
        break;
      }
    }
  } catch (e) {
    prog.textContent = '';
    toast('❌ ' + e.message, 'error');
  } finally {
    markSentBusy = false; btn.disabled = false;
  }
}

// ═══════════════════════════════════════════════════════════
// BULK IMPORT
// ═══════════════════════════════════════════════════════════

/**
 * Extract bank name from ticket ID string
 * Example: "MYBCA WD" → "BCA", "BNI TRANSFER" → "BNI", "DANA TOPUP" → "DANA"
 */
function extractBankFromTicket(ticketId) {
  if (!ticketId) return null;
  const tid = ticketId.toUpperCase();
  
  // E-wallets (check first as they're more specific)
  if (tid.includes('SHOPEEPAY') || tid.includes('SHOPEE')) return 'SHOPEEPAY';
  if (tid.includes('LINKAJA')) return 'LINKAJA';
  if (tid.includes('GOPAY')) return 'GOPAY';
  if (tid.includes('SAKUKU')) return 'SAKUKU';
  if (tid.includes('DANA')) return 'DANA';
  if (tid.includes('OVO')) return 'OVO';
  
  // Banks (check for digital variants first)
  if (tid.includes('BCADIGI') || tid.includes('BCA DIGI')) return 'BCADIGI';
  if (tid.includes('BCA')) return 'BCA';
  if (tid.includes('MANDIRI') || tid.includes('MDR')) return 'MANDIRI';
  if (tid.includes('BNI')) return 'BNI';
  if (tid.includes('BRI')) return 'BRI';
  if (tid.includes('DANAMON') || tid.includes('DNM')) return 'DANAMON';
  
  // Generic digital/interbank
  if (tid.includes('DIGITAL') || tid.includes('DIGI')) return 'DIGITAL';
  
  return null; // Bank not found
}

function parseBulk() {
  const text = document.getElementById('bulk-textarea').value.trim();
  if (!text) { toast('⚠️ Paste data first', 'info'); return; }
  
  parsedBulkRows = [];
  const errors = [];
  let skippedHeaders = 0;

  // Auto-detect format: tabs = old 9-column format, no tabs = new simple 4-line format
  const hasTabSeparator = text.includes('\t');
  console.log('🔍 Bulk import format detected:', hasTabSeparator ? 'tab-separated (9-column)' : 'simple 4-line');

  if (hasTabSeparator) {
    // === EXISTING 9-COLUMN TAB-SEPARATED FORMAT ===
    const lines = text.split(/\r?\n/).filter(l => l.trim() && !l.trim().startsWith('#'));

    lines.forEach((line, idx) => {
      const parts = line.split('\t');
      const col0 = (parts[0] || '').trim().toLowerCase(), col1 = (parts[1] || '').trim().toLowerCase();
      if (col0 === 'no' || col0 === '#' || col1 === 'ticketid' || col1 === 'ticket id' || col1 === 'ticket') { skippedHeaders++; return; }
      if (parts.length < 9) { errors.push('Line ' + (idx + 1) + ': expected 9+ columns, got ' + parts.length); return; }

      const ticket = (parts[1] || '').trim(), username = (parts[3] || '').trim(), bankInfo = (parts[5] || '').trim(), amtRaw = (parts[8] || '').trim();
      if (!ticket) { errors.push('Line ' + (idx + 1) + ': missing Ticket ID'); return; }

      const bparts = bankInfo.split(' - ');
      const bank = (bparts[0] || '').trim(), acct = (bparts[1] || '').trim(), acctName = (bparts[2] || username || '').trim();
      if (!bank) { errors.push('Line ' + (idx + 1) + ' [' + ticket + ']: cannot parse bank'); return; }
      if (!acct) { errors.push('Line ' + (idx + 1) + ' [' + ticket + ']: cannot parse account'); return; }

      const cleanAmt = amtRaw.replace(/,/g, '');
      const amt = Math.floor(parseFloat(cleanAmt)) || 0;
      if (!amt) { errors.push('Line ' + (idx + 1) + ' [' + ticket + ']: invalid amount'); return; }

      const bl = bank.toLowerCase();
      const ewallets = ['ovo', 'dana', 'gopay', 'linkaja', 'shopeepay', 'sakuku'];
      const mainBanks = ['bca', 'bni', 'bri', 'mandiri', 'mdr', 'danamon', 'dnm'];
      const transType = ewallets.some(e => bl.includes(e)) ? 'ewallet' : (bl.includes('bcadigi') || bl.includes('digital')) ? 'interbank' : mainBanks.some(b => bl.includes(b)) ? 'regular' : 'interbank';

      parsedBulkRows.push({ ticket, username, name: acctName, bank, account: acct, account_name: acctName, amount: amt.toString(), type: transType });
    });

  } else {
    // === NEW SIMPLE 4-LINE FORMAT ===
    // Format: Ticket ID / Name / Account / Amount (separated by blank lines)
    const entries = text.split(/\r?\n\s*\r?\n/).filter(e => e.trim()); // Split by blank lines

    entries.forEach((entry, entryIdx) => {
      const lines = entry.split(/\r?\n/).map(l => l.trim()).filter(l => l);
      const entryNum = entryIdx + 1;

      // Validate 4 lines per entry
      if (lines.length !== 4) {
        errors.push('Entry ' + entryNum + ': expected 4 lines (Ticket/Name/Account/Amount), got ' + lines.length);
        return;
      }

      const ticket = lines[0].trim();
      const name = lines[1].trim();
      const account = lines[2].trim();
      const amtRaw = lines[3].trim();

      // Validate required fields
      if (!ticket) { errors.push('Entry ' + entryNum + ': missing Ticket ID'); return; }
      if (!name) { errors.push('Entry ' + entryNum + ' [' + ticket + ']: missing name'); return; }
      if (!account) { errors.push('Entry ' + entryNum + ' [' + ticket + ']: missing account number'); return; }

      // Extract bank from ticket ID
      const bank = extractBankFromTicket(ticket);
      if (!bank) { errors.push('Entry ' + entryNum + ' [' + ticket + ']: cannot detect bank from ticket ID'); return; }

      // Parse amount (remove commas, dots used as thousand separators)
      const cleanAmt = amtRaw.replace(/[,\.]/g, '');
      const amt = Math.floor(parseFloat(cleanAmt)) || 0;
      if (!amt) { errors.push('Entry ' + entryNum + ' [' + ticket + ']: invalid amount "' + amtRaw + '"'); return; }

      // Determine transaction type
      const bl = bank.toLowerCase();
      const ewallets = ['ovo', 'dana', 'gopay', 'linkaja', 'shopeepay', 'sakuku'];
      const mainBanks = ['bca', 'bni', 'bri', 'mandiri', 'mdr', 'danamon', 'dnm'];
      const transType = ewallets.some(e => bl.includes(e)) ? 'ewallet' : (bl.includes('bcadigi') || bl.includes('digital')) ? 'interbank' : mainBanks.some(b => bl.includes(b)) ? 'regular' : 'interbank';

      parsedBulkRows.push({ 
        ticket, 
        username: name, 
        name: name, 
        bank, 
        account, 
        account_name: name, 
        amount: amt.toString(), 
        type: transType 
      });
    });
  }

  renderBulkPreview();
  const errLog = document.getElementById('bulk-error-log');
  if (errors.length) {
    errLog.textContent = errors.join('\n');
    errLog.classList.add('visible');
  } else {
    errLog.textContent = '';
    errLog.classList.remove('visible');
  }

  document.getElementById('preview-count').textContent = parsedBulkRows.length;
  document.getElementById('bulk-add-btn').disabled = parsedBulkRows.length === 0;
  document.getElementById('bulk-status').textContent = 'Parsed ' + parsedBulkRows.length + ' rows' + (skippedHeaders ? ' (' + skippedHeaders + ' headers skipped)' : '') + (errors.length ? ' · ⚠️ ' + errors.length + ' errors' : '');

  if (errors.length && parsedBulkRows.length === 0) toast('❌ All ' + errors.length + ' rows failed', 'error');
  else if (errors.length) toast('⚠️ ' + parsedBulkRows.length + ' OK · ' + errors.length + ' errors', 'warning');
  else toast('✅ Parsed ' + parsedBulkRows.length + ' rows', 'success');
}

function renderBulkPreview() {
  const tbody = document.getElementById('bulk-preview-body');
  if (!parsedBulkRows.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:44px;color:var(--text-tertiary)">No parsed rows</td></tr>';
    return;
  }
  tbody.innerHTML = parsedBulkRows.map((r, i) => {
    const bt = r.type === 'ewallet' ? 'ewallet' : r.type === 'interbank' ? 'interbank' : 'regular';
    const uname = escHtml(r.username || r.account_name || '—');
    return '<tr><td style="color:var(--text-tertiary);font-weight:600">' + (i + 1) + '</td><td style="font-size:var(--text-xs)">' + escHtml(r.ticket) + '</td><td class="username-cell" title="' + uname + '">' + (uname.length > 14 ? uname.substring(0, 13) + '…' : uname) + '</td><td style="color:var(--primary);font-weight:700">' + escHtml(r.bank) + '</td><td>' + escHtml(r.account) + '</td><td style="color:var(--success);font-weight:700">' + formatAmountDisplay(r.amount) + '</td><td><span class="badge badge-' + bt + '">' + r.type.toUpperCase() + '</span></td></tr>';
  }).join('');
}

async function addBulkToQueue() {
  if (!parsedBulkRows.length) return;
  const btn = document.getElementById('bulk-add-btn');
  btn.disabled = true;
  btn.textContent = '⏳ Adding…';
  try {
    const res = await fetch(API + '/api/bulk/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rows: parsedBulkRows })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('✅ Added ' + j.added + '/' + j.total + ' · ' + j.skipped + ' skipped', 'success');
      clearBulk();
      loadTransactions();
    } else {
      toast('❌ ' + j.error, 'error');
      btn.disabled = false;
      btn.textContent = '📥 Add All to Queue';
    }
  } catch (e) {
    toast('❌ ' + e.message, 'error');
    btn.disabled = false;
    btn.textContent = '📥 Add All to Queue';
  }
}

function clearBulk() {
  document.getElementById('bulk-textarea').value = '';
  parsedBulkRows = [];
  document.getElementById('bulk-preview-body').innerHTML = '<tr><td colspan="7" style="text-align:center;padding:44px;color:var(--text-tertiary)">Parse data to preview</td></tr>';
  document.getElementById('preview-count').textContent = '0';
  document.getElementById('bulk-add-btn').disabled = true;
  document.getElementById('bulk-add-btn').textContent = '📥 Add All to Queue';
  document.getElementById('bulk-status').textContent = 'Awaiting input…';
  const el = document.getElementById('bulk-error-log');
  el.textContent = '';
  el.classList.remove('visible');
}

// ═══════════════════════════════════════════════════════════
// MONITORING
// ═══════════════════════════════════════════════════════════
async function startMonitoring() {
  try {
    const res = await fetch(API + '/api/monitoring/start', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) { toast('▶ Monitoring started', 'success'); window.__monStartGraceUntil = Date.now() + 12000; setMonitoringUI(true); }
    else toast('❌ ' + (j.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function stopMonitoring() {
  try {
    const res = await fetch(API + '/api/monitoring/stop', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) { toast('⏹ Monitoring stopped', 'warning'); setMonitoringUI(false); }
    else toast('❌ ' + (j.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function singleScan() {
  try {
    const res = await fetch(API + '/api/monitoring/scan', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) toast('🔍 Scan started', 'info');
    else toast('❌ ' + (j.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

function setMonitoringUI(active) {
  monitoringActive = active;
  const dot = document.getElementById('mon-dot');
  const text = document.getElementById('mon-status-text');
  const startBtn = document.getElementById('mon-start-btn');
  const stopBtn = document.getElementById('mon-stop-btn');
  if (dot) dot.classList.toggle('active', active);
  if (text) text.textContent = active ? 'Monitoring active…' : 'Not monitoring';
  if (startBtn) { startBtn.disabled = active; startBtn.textContent = '▶ Start Monitoring'; startBtn.style.opacity = active ? '0.6' : '1'; }
  if (stopBtn) { stopBtn.disabled = !active; stopBtn.style.opacity = !active ? '0.6' : '1'; }
}

async function loadActiveTasks() {
  try {
    const res = await fetch(API + '/api/popups');
    const j = await res.json().catch(() => ({}));
    if (!j.success) return;

    if (!window.wdTaskFirstTimeByTicket) {
      try { window.wdTaskFirstTimeByTicket = JSON.parse(localStorage.getItem(LS_PREFIX + 'live-times') || '{}'); }
      catch (e) { window.wdTaskFirstTimeByTicket = {}; }
    }

    let liveTimesChanged = false;
    (j.tasks || []).forEach(t => {
      if (window.wdTaskFirstTimeByTicket[t.ticket]) return;
      const ft = (t.log && t.log.length && t.log[0].time) ? t.log[0].time : null;
      if (ft) {
        window.wdTaskFirstTimeByTicket[t.ticket] = { date: fmtDateShort(new Date()), time: ft };
        liveTimesChanged = true;
      }
    });

    if (liveTimesChanged) {
      __lastTxSig = '';
      try { localStorage.setItem(LS_PREFIX + 'live-times', JSON.stringify(window.wdTaskFirstTimeByTicket)); } catch (e) {}
      saveUIStateToServer();
    }

    // Prune stale entries every ~20 polls so this map doesn't grow forever over weeks of uptime
    window.__liveTimesPruneCounter = (window.__liveTimesPruneCounter || 0) + 1;
    if (window.__liveTimesPruneCounter % 20 === 0 && allTxData.length) {
      const liveTickets = new Set(allTxData.map(r => r.ticket_id));
      let pruned = false;
      for (const tid in window.wdTaskFirstTimeByTicket) {
        if (!liveTickets.has(tid)) { delete window.wdTaskFirstTimeByTicket[tid]; pruned = true; }
      }
      if (pruned) {
        try { localStorage.setItem(LS_PREFIX + 'live-times', JSON.stringify(window.wdTaskFirstTimeByTicket)); } catch (e) {}
      }
    }

    const area = document.getElementById('tasks-area');
    const badge = document.getElementById('task-count-badge');
    const navBadge = document.getElementById('badge-tasks');
    const statTasks = document.getElementById('stat-tasks');
    if (badge) badge.textContent = j.tasks.length;
    if (navBadge) navBadge.textContent = j.tasks.length;
    if (statTasks) statTasks.textContent = j.tasks.length;
    if (!area) return;

    if (!j.tasks.length) {
      area.innerHTML = '<div class="empty-tasks"><span class="icon">🤖</span><div class="title">No active tasks</div></div>';
      return;
    }

    area.innerHTML = j.tasks.map(t => {
      const lastLog = t.log.slice(-3);
      const logHtml = lastLog.map(l => '<div class="tl-' + l.type + '">[' + l.time + '] ' + escHtml(l.msg) + '</div>').join('');
      const rec = window.wdTaskFirstTimeByTicket && window.wdTaskFirstTimeByTicket[t.ticket];
      const firstTime = rec ? rec.date + ' ' + rec.time : '—';
      return '<div class="task-card"><div class="task-card-header"><span class="task-ticket">' + escHtml(t.ticket) + '</span><span class="task-bank">' + escHtml(t.bank) + '</span></div><div class="task-info"><span>👤 ' + escHtml(t.player) + '</span><span>💰 ' + formatAmountDisplay(t.amount) + '</span><span>🕐 ' + escHtml(firstTime) + '</span></div><div class="task-log-mini">' + logHtml + '</div><div class="task-actions"><button class="btn btn-danger" style="font-size:11px;padding:6px 14px" onclick="stopTask(\'' + safeAttr(t.ticket) + '\')">⏹ Stop Task</button><span style="font-size:11px;color:' + (t.completed ? 'var(--success)' : t.is_running ? 'var(--warning)' : 'var(--text-tertiary)') + ';font-family:var(--font-mono);font-weight:600;margin-left:8px">' + (t.completed ? '✅ Completed' : t.is_running ? '⚡ Running' : '○ Stopped') + '</span></div></div>';
    }).join('');
  } catch (e) {}
}

async function stopTask(ticket) {
  try {
    const res = await fetch(API + '/api/popups/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success) { toast('⏹ Task ' + ticket + ' stopped', 'warning'); loadActiveTasks(); }
    else toast('❌ ' + (j.error || 'Not found'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

function toggleTaskSidebar() {
  const s = document.getElementById('fixed-task-sidebar');
  s.classList.toggle('open');
}

// ═══════════════════════════════════════════════════════════
// DEVICES
// ═══════════════════════════════════════════════════════════
function buildDeviceGrid() {
  document.getElementById('devices-grid').innerHTML = [1, 2, 3, 4, 5, 6].map(d => {
    const dev = DEVICE_LABELS[d - 1];
    return '<div class="device-card ' + (dev.primary ? 'primary-device ' : '') + ' offline" id="device-card-' + d + '"><div class="device-card-header"><div class="device-card-header-left"><div class="device-icon">' + dev.icon + '</div><div class="device-name-wrapper"><div class="device-name">' + dev.name + ' <span id="device-customname-' + d + '" style="font-size:12px;color:var(--primary);font-weight:600"></span></div><div class="device-subtitle">' + dev.subtitle + '</div></div></div><div class="device-status offline" id="dev-status-' + d + '"><span class="status-dot"></span><span>Offline</span></div></div><div class="device-body"><div class="device-section"><div class="device-section-title">Network Configuration</div><div class="device-ip-wrapper"><span class="device-ip-label">IP</span><input type="text" id="dev-ip-' + d + '" placeholder="e.g. 192.168.1.10" oninput="deviceIpChanged(' + d + ')"></div></div><div class="device-section"><div class="device-section-title">Bank Configuration</div><div class="device-banks"><div class="device-banks-header"><div>Bank</div><div>Name</div><div>Enabled</div><div>E-Wallet</div><div>Interbank</div>' + (d > 1 ? '<div>Dev1 IB</div>' : '') + '<div>Password / PIN</div></div>' + ['BCA', 'BNI', 'BRI', 'MDR', 'DNM'].map(b => '<div class="device-banks-row"><div class="bank-name"><span class="bk-badge bk-' + b + '">' + b + '</span></div><div class="bank-name-stack"><div class="bank-name-input"><span class="bn-ico">&#128100;</span><input type="text" id="dev' + d + '-' + b.toLowerCase() + '-name" maxlength="40" placeholder="Name e.g. Yusuf" autocomplete="off"></div><input type="text" class="bank-source-input" id="dev' + d + '-' + b.toLowerCase() + '-source" maxlength="120" placeholder="Payout source" autocomplete="off" list="device-source-list" title="Website payout account for this device/bank: BANK - ACCOUNT (NAME)"></div><div style="display:flex;justify-content:center"><label class="toggle-switch"><input type="checkbox" id="dev' + d + '-' + b.toLowerCase() + '-en"><span class="toggle-slider"></span></label></div><div style="display:flex;justify-content:center"><label class="toggle-switch"><input type="checkbox" id="dev' + d + '-' + b.toLowerCase() + '-ew"><span class="toggle-slider"></span></label></div><div style="display:flex;justify-content:center"><label class="toggle-switch"><input type="checkbox" id="dev' + d + '-' + b.toLowerCase() + '-ib"><span class="toggle-slider"></span></label></div>' + (d > 1 && b === 'BCA' ? '<div style="display:flex;justify-content:center" title="Use Device1 interbank flow (BCABank.py) instead of BCABank2.py"><label class="toggle-switch"><input type="checkbox" id="dev' + d + '-bca-d1ib"><span class="toggle-slider"></span></label></div>' : (d > 1 ? '<div></div>' : '')) + '<div class="device-creds"><div class="password-wrapper cred-field"><input type="password" id="dev' + d + '-' + b.toLowerCase() + '-pass" class="bank-password" placeholder="Password" autocomplete="off"><button class="password-toggle" type="button" onclick="togglePasswordVisibility(\'dev' + d + '-' + b.toLowerCase() + '-pass\',this)" title="Toggle"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg></button></div><div class="password-wrapper cred-field"><input type="password" id="dev' + d + '-' + b.toLowerCase() + '-pin" class="bank-password" placeholder="PIN" autocomplete="off" inputmode="numeric" maxlength="6" style="letter-spacing:.12em"><button class="password-toggle" type="button" onclick="togglePasswordVisibility(\'dev' + d + '-' + b.toLowerCase() + '-pin\',this)" title="Toggle"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg></button></div><div class="cred-set" id="dev' + d + '-' + b.toLowerCase() + '-set"></div></div></div>').join('') + '</div></div></div></div>';
  }).join('') + '<datalist id="device-source-list"></datalist>';
  renderDeviceSourceList();
}

function deviceSourceLabel(h) {
  const bank = (h && h.bank || '').trim();
  const name = (h && h.name || '').trim();
  const acct = (h && h.account || '').trim();
  if (!bank && !acct && !name) return '';
  return bank + (acct ? ' - ' + acct : '') + (name ? ' (' + name + ')' : '');
}

function renderDeviceSourceList() {
  const dl = document.getElementById('device-source-list');
  if (!dl) return;
  const seen = new Set(), opts = [];
  const push = (label) => {
    label = String(label || '').trim();
    if (!label || seen.has(label)) return;
    seen.add(label);
    opts.push('<option value="' + escHtml(label) + '">');
  };
  (sheetHeaders || []).forEach(h => push(deviceSourceLabel(h)));
  for (let d = 1; d <= 6; d++) {
    for (const bank of ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']) {
      const el = document.getElementById('dev' + d + '-' + bank.toLowerCase() + '-source');
      if (el) push(el.value);
    }
  }
  dl.innerHTML = opts.join('');
}

function togglePasswordVisibility(inputId, btn) {
  const inp = document.getElementById(inputId);
  const svg = btn.querySelector('svg');
  if (inp.type === 'password') {
    inp.type = 'text';
    svg.innerHTML = '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>';
  } else {
    inp.type = 'password';
    svg.innerHTML = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
  }
}

function applyDeviceConfigToUI(cfg) {
  for (let d = 1; d <= 6; d++) {
    const dn = 'Device' + d, info = cfg[dn];
    if (!info) continue;
    const ipEl = document.getElementById('dev-ip-' + d);
    if (ipEl) ipEl.value = info.ip || '';
    const bankNames = [...new Set(['BCA', 'BNI', 'BRI', 'MDR', 'DNM'].map(b => info.banks && info.banks[b] && info.banks[b].enabled ? (info.banks[b].name || '').trim() : '').filter(Boolean))];
    const dispName = (info.name || '').trim() || bankNames.join(' / ');
    const nameBadge = document.getElementById('device-customname-' + d);
    if (nameBadge) nameBadge.textContent = dispName ? ('· ' + dispName) : '';
    const wdHasBanks = info.banks && Object.values(info.banks).some(b => b.enabled);
    const wdIsOnline = !!(info.ip && wdHasBanks);
    const wdHeader = document.getElementById('wdDevHeader' + d);
    if (wdHeader) {
      wdHeader.textContent = dispName ? dispName : ('Device ' + d);
      // ✅ Use background-image (layered on top of the CSS class's opaque
      // background-color) instead of replacing background entirely — this
      // keeps the sticky header cell fully opaque so scrolled rows underneath
      // can't show through it.
      wdHeader.style.backgroundImage = wdIsOnline
        ? 'linear-gradient(var(--success-soft), var(--success-soft))'
        : '';
      wdHeader.style.color = wdIsOnline ? 'var(--success)' : '';
    }
    const wdOption = document.getElementById('wdDevOption' + d);
    if (wdOption) {
      wdOption.textContent = (wdIsOnline ? '🟢 ' : '') + (dispName ? dispName : ('Device ' + d));
    }
    const hasBanks = info.banks && Object.values(info.banks).some(b => b.enabled);
    const badge = document.getElementById('dev-status-' + d);
    if (badge) {
      const isOnline = info.ip && hasBanks;
      badge.className = 'device-status ' + (isOnline ? 'online' : 'offline');
      badge.innerHTML = '<span class="status-dot"></span><span>' + (isOnline ? 'Online' : 'Offline') + '</span>';
      const card = document.getElementById('device-card-' + d);
      if (card) {
        const dev = DEVICE_LABELS[d - 1];
        card.className = 'device-card ' + (dev.primary ? 'primary-device ' : '') + ' ' + (isOnline ? 'online' : 'offline');
      }
    }
    for (const bank of ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']) {
      const bk = bank.toLowerCase(), bc = info.banks && info.banks[bank];
      if (!bc) continue;
      const nmEl = document.getElementById('dev' + d + '-' + bk + '-name');
      if (nmEl) nmEl.value = bc.name || '';
      const srcEl = document.getElementById('dev' + d + '-' + bk + '-source');
      if (srcEl) srcEl.value = bc.source || '';
      const enEl = document.getElementById('dev' + d + '-' + bk + '-en');
      const ewEl = document.getElementById('dev' + d + '-' + bk + '-ew');
      const ibEl = document.getElementById('dev' + d + '-' + bk + '-ib');
      if (enEl) enEl.checked = bc.enabled || false;
      if (ewEl) ewEl.checked = bc.ewallet || false;
      if (ibEl) ibEl.checked = bc.interbank || false;
      // ✅ Load use_device1_interbank for BCA on Device 2-6
      if (bank === 'BCA' && d > 1) {
        const d1ibEl = document.getElementById('dev' + d + '-bca-d1ib');
        if (d1ibEl) d1ibEl.checked = bc.use_device1_interbank || false;
      }
      const setEl = document.getElementById('dev' + d + '-' + bk + '-set');
      if (setEl) {
        const parts = [];
        if (bc.has_password) parts.push('P');
        if (bc.has_pin) parts.push('PIN');
        setEl.innerHTML = parts.length ? '<span class="cred-ok">&#x2713; ' + parts.join(' + ') + ' SET</span>' : '';
      }
      const pwEl = document.getElementById('dev' + d + '-' + bk + '-pass');
      const pinEl = document.getElementById('dev' + d + '-' + bk + '-pin');
      if (pwEl) pwEl.value = '';
      if (pinEl) pinEl.value = '';
    }
  }
  renderDeviceSourceList();
}

// ═══════════════════════════════════════════════════════════
// GOOGLE SHEET TAB
// ═══════════════════════════════════════════════════════════
let sheetHeaders = [];      // bank columns found by "Test connection"
let sheetDevices = [];      // banks from the Devices tab
let sheetWarnings = [];     // duplicate-name warnings

function sheetSetStatus(html, kind) {
  const el = document.getElementById('sheet-status');
  if (!el) return;
  const icon = kind === 'ok' ? '✅' : kind === 'err' ? '⚠️' : kind === 'busy' ? '⏳' : 'ℹ️';
  el.className = 'sx-status ' + (kind || '');
  el.innerHTML = '<span class="ic">' + icon + '</span><div>' + html + '</div>';
}

function sheetPreviewNotes() {
  const neg = document.getElementById('sheet-succ-neg').value === '1';
  const f = t => String(t || '').replace(/\{amount\}/g, '60,000').replace(/\{k\}/g, '60');
  const ok = document.getElementById('sx-prev-ok'), bad = document.getElementById('sx-prev-fail');
  if (ok) ok.textContent = (neg ? '-' : '') + '60,000';
  if (bad) bad.textContent = f(document.getElementById('sheet-note-fail').value) || '-60,000-';
}

function sheetMasterChanged() {
  const on = document.getElementById('sheet-enabled').checked;
  const l = document.getElementById('sheet-master-label');
  l.textContent = on ? 'ON' : 'OFF';
  l.className = on ? 'on' : 'off';
}

function sheetToggleToken(btn) {
  const i = document.getElementById('sheet-token');
  i.type = i.type === 'password' ? 'text' : 'password';
  btn.style.opacity = i.type === 'text' ? '1' : '.7';
}

function sheetBody() {
  return {
    enabled: document.getElementById('sheet-enabled').checked,
    web_app_url: document.getElementById('sheet-url').value.trim(),
    token: document.getElementById('sheet-token').value.trim(),
    sheet_name: document.getElementById('sheet-name').value.trim(),
    start_row: document.getElementById('sheet-start').value,
    default_staff: document.getElementById('sheet-staff').value.trim(),
    success_negative: document.getElementById('sheet-succ-neg').value === '1',
    failed_note: document.getElementById('sheet-note-fail').value.trim(),
    fee_interbank: document.getElementById('sheet-fee-inter').value,
    fee_device1: document.getElementById('sheet-fee-device1').value
  };
}

function sheetColumnMap() {
  const map = {};
  document.querySelectorAll('#sheet-map-body [data-key]').forEach(el => {
    const v = el.value.trim().toUpperCase();
    if (v) map[el.dataset.key] = v;
  });
  return map;
}

// keep what is picked on screen when the list is redrawn
function sheetSyncFromDom() {
  const cur = sheetColumnMap();
  sheetDevices.forEach(d => { if (d.key in cur || document.querySelector('#sheet-map-body [data-key="' + CSS.escape(d.key) + '"]')) d.column = cur[d.key] || ''; });
}

function sheetColLabel(h) { return [h.bank, h.name].filter(Boolean).join(' · '); }

function sheetColChanged(el) {
  const row = el.closest('.sx-row');
  if (el.tagName === 'INPUT') { const clean = el.value.replace(/[^A-Za-z]/g, '').toUpperCase(); if (clean !== el.value) el.value = clean; }
  const v = el.value.trim().toUpperCase();
  const info = row.querySelector('.sx-info');
  if (v) {
    const h = sheetHeaders.find(x => x.col === v);
    info.className = 'sx-info ok';
    info.textContent = '✓ Amount goes to column ' + v + (h && h.name ? ' (' + h.name + ')' : (sheetHeaders.length ? ' (not a bank column in the sheet header)' : ''));
  } else {
    info.className = 'sx-info no';
    info.textContent = 'Not set — this bank will not be written';
  }
  const used = {};
  document.querySelectorAll('#sheet-map-body [data-key]').forEach(i => {
    const c = i.value.trim().toUpperCase();
    i.closest('.sx-row').classList.remove('dup');
    if (c) (used[c] = used[c] || []).push(i);
  });
  Object.values(used).forEach(list => { if (list.length > 1) list.forEach(i => i.closest('.sx-row').classList.add('dup')); });
}

function sheetPicker(d) {
  // Always a plain text box so you can TYPE the column letter yourself.
  // After "Test connection", the sheet's columns are also offered as suggestions (click the box or the arrow).
  const key = escHtml(d.key), cur = (d.column || '').toUpperCase();
  const listId = 'sheet-cols-list';
  const hasList = sheetHeaders.length > 0;
  return '<input type="text" maxlength="3" data-key="' + key + '" value="' + escHtml(cur) + '" placeholder="Type column, e.g. J"' +
    (hasList ? ' list="' + listId + '"' : '') +
    ' autocomplete="off" oninput="sheetColChanged(this)" title="' + (hasList ? 'Type a column letter, or pick one from the list' : 'Type the column letter (click Test connection to also get a list)') + '">';
}

function sheetColsDatalist() {
  return '<datalist id="sheet-cols-list">' + sheetHeaders.map(h =>
    '<option value="' + escHtml(h.col) + '">' + escHtml(h.col + '  ·  ' + sheetColLabel(h)) + '</option>').join('') + '</datalist>';
}

async function sheetRemoveDevice(key) {
  if (!confirm('Remove this old bank from the list?\nIt is not in the Devices tab anymore, so nothing will be lost.')) return;
  sheetSyncFromDom();
  sheetDevices = sheetDevices.filter(d => d.key !== key);
  renderSheetDevices();
  await saveSheetConfig();
}

function renderSheetDevices() {
  const body = document.getElementById('sheet-map-body');
  if (!sheetDevices.length) {
    body.innerHTML = '<div class="sx-empty">No bank is switched on yet.<br>Go to the <b>Devices</b> tab, turn on the banks and give each one a name, then come back.</div>';
    return;
  }
  body.innerHTML = sheetDevices.map(d => {
    const sub = d.known ? escHtml(d.device || '') : '<span style="color:var(--warning)">no longer in Devices tab</span>';
    return '<div class="sx-row"><div class="sx-who"><span class="bk-badge bk-' + escHtml(d.bank) + '">' + escHtml(d.bank) + '</span>' +
      '<div style="min-width:0"><div class="sx-who-name">' + escHtml(d.label) + '</div><div class="sx-who-sub">' + sub + '</div></div>' +
      (d.known ? '' : '<button type="button" class="sx-remove" title="Remove this old bank from the list" data-rkey="' + escHtml(d.key) + '" onclick="sheetRemoveDevice(this.dataset.rkey)">✕ Remove</button>') + '</div>' +
      '<div class="sx-arrow">→</div><div class="sx-pick">' + sheetPicker(d) + '</div><div class="sx-info"></div></div>';
  }).join('');
  if (sheetHeaders.length) body.insertAdjacentHTML('beforeend', sheetColsDatalist());
  body.querySelectorAll('[data-key]').forEach(sheetColChanged);
}

async function loadSheetConfig() {
  try {
    const res = await fetch(API + '/api/sheet/config', { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (!j.success) { sheetSetStatus(escHtml(j.error || 'Could not load settings'), 'err'); return; }
    const c = j.config;
    document.getElementById('sheet-enabled').checked = !!c.enabled;
    sheetMasterChanged();
    document.getElementById('sheet-url').value = c.web_app_url || '';
    document.getElementById('sheet-token').value = '';
    document.getElementById('sheet-token-hint').textContent = c.has_token ? '🔒 A code is already saved — leave empty to keep it.' : 'No code saved yet.';
    document.getElementById('sheet-name').value = c.sheet_name || 'WD';
    document.getElementById('sheet-start').value = c.start_row || 21;
    document.getElementById('sheet-staff').value = c.default_staff || 'BOT';
    document.getElementById('sheet-succ-neg').value = c.success_negative === false ? '0' : '1';
    document.getElementById('sheet-note-fail').value = c.failed_note || '-{amount}-';
    document.getElementById('sheet-fee-inter').value = (c.fee_interbank === undefined || c.fee_interbank === null) ? 2500 : c.fee_interbank;
    document.getElementById('sheet-fee-device1').value = (c.fee_device1 === undefined || c.fee_device1 === null) ? 6500 : c.fee_device1;
    sheetPreviewNotes();
    sheetDevices = j.devices || [];
    sheetWarnings = j.warnings || [];
    renderSheetDevices();
    const warn = sheetWarnings.length ? '<br>' + sheetWarnings.map(escHtml).join('<br>') : '';
    if (sheetWarnings.length) sheetSetStatus('<b>Check your names.</b>' + warn, 'err');
    else if (c.enabled) sheetSetStatus('<b>Sheet writing is ON.</b> Click <b>Test connection</b> any time to check it.', 'ok');
    else sheetSetStatus('<b>Sheet writing is OFF.</b> Fill steps 1–3, click <b>Test connection</b>, switch it ON (top right), then <b>Save</b>.', '');
  } catch (e) { sheetSetStatus(escHtml(e.message), 'err'); }
}

async function testSheet() {
  sheetSetStatus('Testing the connection… this can take a few seconds.', 'busy');
  try {
    const res = await fetch(API + '/api/sheet/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sheetBody()) });
    const j = await res.json().catch(() => ({}));
    if (!j.success) { sheetSetStatus('<b>Test failed.</b> ' + escHtml(j.error || ''), 'err'); return; }
    const r = j.result || {};
    sheetSyncFromDom();
    sheetHeaders = r.headers || [];
    renderSheetDevices();
    renderDeviceSourceList();
    sheetSetStatus('<b>Connected to tab “' + escHtml(r.sheet) + '”.</b> Next empty row: <b>' + escHtml(r.next_row) + '</b> · ' + sheetHeaders.length + ' bank columns found. Now choose a column for each bank in step 3, then click <b>Save</b>.', 'ok');
  } catch (e) { sheetSetStatus('<b>Test failed.</b> ' + escHtml(e.message), 'err'); }
}

async function saveSheetConfig() {
  const body = sheetBody();
  body.column_map = sheetColumnMap();
  try {
    const res = await fetch(API + '/api/sheet/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await res.json().catch(() => ({}));
    if (!j.success) { toast('❌ ' + (j.error || 'Save failed'), 'error'); sheetSetStatus('<b>Not saved.</b> ' + escHtml(j.error || ''), 'err'); return; }
    toast('✅ Google Sheet settings saved', 'success');
    const missing = (j.devices || []).filter(d => d.known && !d.column).length;
    sheetHeaders = sheetHeaders;            // keep the loaded column list
    await loadSheetConfig();
    if (missing) sheetSetStatus('<b>Saved.</b> ' + missing + ' bank(s) still have no column — their withdrawals will NOT be written until you choose one in step 3.', 'err');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function loadDeviceConfig() {
  if (configLoaded) return;
  try {
    const res = await fetch(API + '/api/devices/config', { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (!j.success) return;
    deviceConfig = j.config || {};
    applyDeviceConfigToUI(deviceConfig);
    configLoaded = true;
  } catch (e) { toast('❌ Load config failed: ' + e.message, 'error'); }
}

function deviceIpChanged(d) {
  const val = document.getElementById('dev-ip-' + d).value.trim();
  const badge = document.getElementById('dev-status-' + d);
  const card = document.getElementById('device-card-' + d);
  if (!badge) return;
  badge.className = 'device-status ' + (val ? 'online' : 'offline');
  badge.innerHTML = '<span class="status-dot"></span><span>' + (val ? 'Online' : 'Offline') + '</span>';
  if (card) {
    const dev = DEVICE_LABELS[d - 1];
    card.className = 'device-card ' + (dev.primary ? 'primary-device ' : '') + ' ' + (val ? 'online' : 'offline');
  }
}

async function saveDeviceConfig() {
  const config = {};
  for (let d = 1; d <= 6; d++) {
    const dn = 'Device' + d;
    config[dn] = { ip: (document.getElementById('dev-ip-' + d) || {}).value || '', banks: {} };
    for (const bank of ['BCA', 'BNI', 'BRI', 'MDR', 'DNM']) {
      const bk = bank.toLowerCase();
      config[dn].banks[bank] = {
        name: ((document.getElementById('dev' + d + '-' + bk + '-name') || {}).value || '').trim(),
        enabled: (document.getElementById('dev' + d + '-' + bk + '-en') || {}).checked || false,
        ewallet: (document.getElementById('dev' + d + '-' + bk + '-ew') || {}).checked || false,
        interbank: (document.getElementById('dev' + d + '-' + bk + '-ib') || {}).checked || false,
        source: ((document.getElementById('dev' + d + '-' + bk + '-source') || {}).value || '').trim()
      };
      // ✅ Save use_device1_interbank for BCA on Device 2-6
      if (bank === 'BCA' && d > 1) {
        const d1ibEl = document.getElementById('dev' + d + '-bca-d1ib');
        if (d1ibEl) {
          config[dn].banks[bank].use_device1_interbank = d1ibEl.checked || false;
        }
      }
      const pw = document.getElementById('dev' + d + '-' + bk + '-pass');
      if (pw && pw.value.trim()) config[dn].banks[bank].password = pw.value;
      const pn = document.getElementById('dev' + d + '-' + bk + '-pin');
      if (pn && pn.value.trim()) config[dn].banks[bank].pin = pn.value.trim();
    }
  }
  try {
    const res = await fetch(API + '/api/devices/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ config })
    });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('💾 Config saved', 'success');
      if (j.config) {
        // ✅ Apply the server's confirmed state directly — no second round
        // trip, no window where the UI shows stale data.
        deviceConfig = j.config;
        applyDeviceConfigToUI(deviceConfig);
        configLoaded = true;
      } else {
        // Fallback for older server builds that don't echo config back
        configLoaded = false;
        loadDeviceConfig();
      }
    } else toast('❌ ' + (j.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

let _adbScanList = [];
function adbDeviceLabel(d) {
  const nm = (d.name || '').trim();
  if (nm) return nm;
  const slot = (d.slot || '').trim();
  if (slot) return slot;
  return 'Unnamed phone';
}
/* The scanned devices: the id on the left, an editable name beside it. */
function renderAdbDeviceList(container, devices, ids) {
  const list = (devices && devices.length)
    ? devices
    : (ids || []).map(id => ({ id: id, name: '', slot: '', matched: false }));
  _adbScanList = list;
  if (!list.length) return '';
  return list.map((d, i) => {
    const id = d.id || '';
    const nm = (d.name || '').trim();
    const slot = (d.slot || '').trim();
    return '<div class="adb-dev-row' + (d.matched ? ' matched' : '') + (nm ? ' named' : '') + '"'
      + ' data-idx="' + i + '" data-id="' + safeAttr(id) + '" data-slot="' + safeAttr(slot) + '">'
      + '<span class="adb-dev-id" title="Click to copy the device id" onclick="copyAdbId(this,\'' + safeAttr(id) + '\')">' + escHtml(id) + '</span>'
      + '<input type="text" class="adb-dev-name" maxlength="40" value="' + escHtml(nm) + '" placeholder="type a name\u2026" oninput="adbNameChanged(' + i + ', this.value)">'
      + '<span class="adb-dev-slot">' + escHtml(slot || 'not assigned') + '</span>'
      + '<button type="button" class="adb-dev-use" onclick="useAdbDevice(' + i + ')">Use</button>'
      + '</div>';
  }).join('');
}
function adbNameChanged(i, value) {
  const d = _adbScanList[i];
  if (d) d.name = value;
  const row = document.querySelector('#adb-device-ids .adb-dev-row[data-idx="' + i + '"]');
  if (row) row.classList.toggle('named', !!((value || '').trim()));
}
function copyAdbId(el, id) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(id).then(() => toast('\ud83d\udccb Copied ' + id, 'success')).catch(() => {});
  }
}
/* Put this phone into its slot (the one it already has, or the first free one). */
function useAdbDevice(i) {
  const d = _adbScanList[i];
  if (!d) return;
  const slots = [];
  for (let n = 1; n <= 6; n++) {
    const el = document.getElementById('dev-ip-' + n);
    if (el) slots.push({ n: n, el: el, val: (el.value || '').trim() });
  }
  if (!slots.length) return;
  let target = slots.find(s => s.val === d.id);
  if (!target) target = slots.find(s => !s.val);
  if (!target) target = slots[0];
  target.el.value = d.id;
  try { target.el.dispatchEvent(new Event('input')); } catch (e) {}
  d.slot = 'Device' + target.n;
  const row = document.querySelector('#adb-device-ids .adb-dev-row[data-idx="' + i + '"]');
  if (row) {
    row.dataset.slot = d.slot;
    const sl = row.querySelector('.adb-dev-slot');
    if (sl) sl.textContent = d.slot;
  }
  const card = document.getElementById('device-card-' + target.n);
  if (card) {
    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    card.style.outline = '2px solid var(--success)';
    setTimeout(() => { card.style.outline = ''; }, 1400);
  }
  toast('📱 ' + (d.name || d.id) + ' \u2192 Device' + target.n + ' — type the name and press Save names', 'info');
}
/* Save the names typed next to the device ids (shared by every flow). */
async function saveAdbDeviceNames() {
  const payload = {};
  document.querySelectorAll('#adb-device-ids .adb-dev-row').forEach(row => {
    const slot = row.dataset.slot || '';
    const nm = ((row.querySelector('.adb-dev-name') || {}).value || '').trim();
    if (!slot || !nm) return;
    payload[slot] = { name: nm };
  });
  const msg = document.getElementById('adb-names-msg');
  if (!Object.keys(payload).length) {
    if (msg) msg.textContent = 'Type a name next to a device id first';
    toast('Type a name next to a device id first', 'info');
    return;
  }
  if (msg) msg.textContent = 'Saving\u2026';
  try {
    const res = await fetch('/api/device_names', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Save failed');
    toast('💾 Names saved — they now show on every site', 'success');
    if (msg) msg.textContent = 'Saved \u2713';
  } catch (e) {
    if (msg) msg.textContent = 'Failed: ' + e.message;
    toast('\u274c ' + e.message, 'error');
  }
}


async function findDeviceIPs() {
  toast('📱 Scanning ADB devices…', 'info');
  const listContainer = document.getElementById('adb-devices-list');
  const idsContainer = document.getElementById('adb-device-ids');
  listContainer.style.display = 'block';
  idsContainer.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary);font-family:var(--font-mono)">🔄 Scanning…</span>';
  try {
    const res = await fetch(API + '/api/devices/find', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      const deviceIds = parseDeviceIdsFromAdbOutput(j.output || '');
      if (deviceIds.length > 0) {
        idsContainer.innerHTML = CFG.deviceNames
          ? renderAdbDeviceList(idsContainer, j.devices, deviceIds)
          : deviceIds.map(id => '<span class="adb-device-id" onclick="copyDeviceId(this,\'' + safeAttr(id) + '\')" title="Click to copy">' + escHtml(id) + '</span>').join('');
        toast('✅ Found ' + deviceIds.length + ' device(s)', 'success');
      } else {
        idsContainer.innerHTML = '<span style="font-size:var(--text-xs);color:var(--warning);font-family:var(--font-mono)">⚠️ No devices detected</span>';
        toast('⚠️ No ADB devices found', 'warning');
      }
    } else {
      idsContainer.innerHTML = '<span style="font-size:var(--text-xs);color:var(--danger)">❌ ' + escHtml(j.error) + '</span>';
      toast('❌ ' + (j.error || 'Failed'), 'error');
    }
  } catch (e) {
    idsContainer.innerHTML = '<span style="font-size:var(--text-xs);color:var(--danger)">❌ ' + escHtml(e.message) + '</span>';
    toast('❌ ' + e.message, 'error');
  }
}

function parseDeviceIdsFromAdbOutput(output) {
  if (!output) return [];
  const lines = output.split(/\r?\n/).filter(l => l.trim());
  const ids = [];
  for (const line of lines) {
    if (line.toLowerCase().includes('list of devices')) continue;
    const parts = line.trim().split(/\s+/);
    if (parts.length >= 2 && parts[1] === 'device') {
      const deviceId = parts[0].trim();
      if (deviceId && !deviceId.startsWith('*') && deviceId !== 'device') ids.push(deviceId);
    }
  }
  return ids;
}

function copyDeviceId(el, deviceId) {
  navigator.clipboard.writeText(deviceId).then(() => {
    el.classList.add('copied');
    toast('📋 Copied: ' + deviceId, 'info');
    setTimeout(() => el.classList.remove('copied'), 1500);
  });
}

function buildInterbankList() {
  const el = document.getElementById('interbank-list');
  if (!el) return;
  el.innerHTML = Object.entries(INTERBANK_BANKS).map(([code, name]) => '<span class="interbank-tag">' + name + ' <span class="bank-code">(' + code.toUpperCase() + ')</span></span>').join('');
}

// ═══════════════════════════════════════════════════════════
// LOG
// ═══════════════════════════════════════════════════════════
async function pollLog() {
  try {
    const res = await fetch(API + '/api/log?since=' + latestLogId, { cache: 'no-store' });
    if (!res.ok) return;
    const j = await res.json().catch(() => ({}));
    if (!j.success) return;
    if (j.latest_id !== undefined) latestLogId = j.latest_id;
    if (j.entries && j.entries.length) {
      j.entries.forEach(e => addLogEntry(e));
      const area = document.getElementById('log-area');
      const autoScroll = document.getElementById('log-autoscroll');
      if (autoScroll && autoScroll.checked && area) area.scrollTop = area.scrollHeight;
    }
  } catch (e) {}
}

function addLogEntry(entry) {
  logEntries.push(entry);
  if (logEntries.length > 1000) logEntries.shift();
  const logTab = document.getElementById('tab-log');
  if (logTab && logTab.classList.contains('active')) renderLog();
  const countEl = document.getElementById('log-count');
  if (countEl) countEl.textContent = logEntries.length + ' entries';
}

function renderLog() {
  const search = (document.getElementById('log-search').value || '').toLowerCase();
  const level = document.getElementById('log-level-filter').value;
  const filtered = logEntries.filter(e => {
    if (level && e.level !== level) return false;
    if (search && !(e.msg || '').toLowerCase().includes(search)) return false;
    return true;
  });
  const area = document.getElementById('log-area');
  if (!filtered.length) {
    area.innerHTML = '<div style="text-align:center;padding:60px;color:var(--text-tertiary)"><div style="font-size:44px;opacity:0.35;margin-bottom:16px">🔍</div><div style="font-size:var(--text-lg);font-weight:700;color:var(--text-primary);margin-bottom:8px">No log entries</div></div>';
    return;
  }
  area.innerHTML = filtered.map(e => '<div class="log-entry ' + (e.level || 'info') + '"><span class="log-time">' + (e.time || '') + '</span><span class="log-msg">' + escHtml(e.msg || '') + '</span></div>').join('');
  const autoScroll = document.getElementById('log-autoscroll');
  if (autoScroll && autoScroll.checked) area.scrollTop = area.scrollHeight;
  const countEl = document.getElementById('log-count');
  if (countEl) countEl.textContent = filtered.length + ' / ' + logEntries.length + ' entries';
}

function filterLog() { renderLog(); }

function clearLog() {
  logEntries = [];
  latestLogId = 0;
  renderLog();
  toast('🗑 Log cleared', 'info');
}

// ═══════════════════════════════════════════════════════════
// TOAST
// ═══════════════════════════════════════════════════════════
function toast(msg, type = 'info') {
  const c = document.getElementById('toast-container');
  if (c.children.length >= 5) c.removeChild(c.firstChild);
  const el = document.createElement('div');
  el.className = 'toast toast-' + type;
  el.innerHTML = '<span>' + escHtml(msg) + '</span>';
  c.appendChild(el);
  setTimeout(() => {
    el.style.animation = 'slideOut .28s ease forwards';
    setTimeout(() => el.remove(), 290);
  }, 4000);
}

// ═══════════════════════════════════════════════════════════
// AUTO-UPDATER UI
// ═══════════════════════════════════════════════════════════
let _updStatus = null;

function updShowResult(text, color) {
  const el = document.getElementById('upd-result');
  if (!el) return;
  if (!text) { el.style.display = 'none'; return; }
  el.style.display = 'block';
  el.style.borderColor = color || 'var(--border-secondary)';
  el.textContent = text;
}

function updSetNote(text, ok) {
  const el = document.getElementById('upd-up-to-date-note');
  if (!el) return;
  if (!text) { el.style.display = 'none'; return; }
  el.style.display = 'block';
  el.style.background = ok ? 'var(--success-soft)' : 'var(--info-soft)';
  el.style.border = '1px solid ' + (ok ? 'rgba(34,197,94,.25)' : 'rgba(var(--brand-info-rgb),.25)');
  el.style.color = ok ? 'var(--success)' : 'var(--info)';
  el.textContent = text;
}

function updSetFullAvailable(available) {
  const btn = document.getElementById('upd-full-btn');
  if (!btn || available === undefined || available === null) return;
  btn.style.display = available ? '' : 'none';
  btn.disabled = !available;
}

async function updLoadStatus() {
  const st = document.getElementById('upd-status-text');
  try {
    const r = await fetch(API + '/api/update/status');
    const j = await r.json();
    if (!j.success) throw new Error(j.error || 'Updater unavailable');
    _updStatus = j.status || {};
    const local = (_updStatus.local && _updStatus.local.version) || '—';
    const badge = document.getElementById('upd-version-badge');
    if (badge) badge.textContent = 'v' + local;
    const lc = _updStatus.last_check || {};
    if (lc.success) updSetFullAvailable(!!lc.full_available);
    if (st) {
      if (lc.checked_at) {
        st.textContent = lc.update_available
          ? ('New version ' + lc.remote_version + ' available (checked ' + lc.checked_at + ')')
          : ('✓ Already up to date — v' + local + ' (checked ' + lc.checked_at + ')');
      } else {
        st.textContent = 'Ready — not checked yet';
      }
    }
    if (lc.checked_at && lc.update_available) {
      updSetNote('⬆ New version v' + (lc.remote_version || '?') + ' is available. Press Update Now to install it.', false);
    } else if (lc.checked_at) {
      updSetNote('✓ Already up to date — this PC is running v' + local + '.', true);
    } else {
      updSetNote('');
    }
  } catch (e) {
    if (st) st.textContent = 'Updater unavailable: ' + e.message;
    updSetNote('');
  }
}

async function updCheck(showMsg) {
  const msg = document.getElementById('upd-msg');
  if (msg) msg.textContent = 'Checking…';
  updShowResult('⏳ Contacting the update server…');
  try {
    const r = await fetch(API + '/api/update/check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const j = await r.json();
    const res = j.result || {};
    if (res.success) updSetFullAvailable(!!res.full_available);
    const lines = [];
    lines.push('🕐 Checked: ' + (res.checked_at || new Date().toLocaleString()));
    lines.push('💻 This PC: v' + (res.local_version || '?'));
    if (res.remote_version) lines.push('🌐 Latest: v' + res.remote_version);
    if (res.update_available) {
      lines.push('🆕 A newer version is available!' + (res.notes ? ('\n\n' + res.notes) : ''));
    } else if (res.success) {
      lines.push('✅ You already have the newest version.');
    }
    if (res.error) lines.push('⚠️ ' + res.error);
    updShowResult(lines.join('\n'), res.update_available ? 'var(--info)' : (res.success ? 'var(--success)' : 'var(--danger)'));
    if (msg) msg.textContent = res.update_available ? 'Update available' : (res.success ? 'Up to date' : 'Check failed');
    await updLoadStatus();
    if (showMsg) toast(res.update_available ? '🆕 Update available' : (res.success ? '✅ Up to date' : '⚠️ Check failed'), res.success ? 'success' : 'warning');
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    if (msg) msg.textContent = 'Error: ' + e.message;
  }
}

async function updUpdateNow() {
  const msg = document.getElementById('upd-msg');
  if (msg) msg.textContent = 'Checking…';
  updShowResult('⏳ Looking for the newest version…');
  try {
    const r = await fetch(API + '/api/update/check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const j = await r.json();
    const res = j.result || {};
    if (!res.success) throw new Error(res.error || j.error || 'Update check failed');
    const local = res.local_version || '?';
    const remote = res.remote_version || local;
    if (!res.update_available) {
      updShowResult('✅ You already have the newest version (v' + local + ').', 'var(--success)');
      if (msg) msg.textContent = 'Up to date';
      return;
    }
    if (!confirm('Install the code update v' + local + ' → v' + remote + '?')) {
      updShowResult('Update cancelled.');
      if (msg) msg.textContent = 'Cancelled';
      return;
    }
    updShowResult('🆕 v' + local + ' → v' + remote + '\n⏳ Downloading and installing the code update…');
    if (msg) msg.textContent = 'Installing code update…';
    const r2 = await fetch(API + '/api/update/apply', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: 'code' })
    });
    const j2 = await r2.json();
    if (!j2.success) throw new Error(j2.error || 'Update failed');
    const lines = ['✅ ' + (j2.message || 'Update installed.')];
    if (j2.applied && j2.applied.length) lines.push('\nUpdated files:\n  ' + j2.applied.join('\n  '));
    if (j2.restarting) {
      lines.push('\n♻️ Restarting… the page will reconnect automatically.');
      updShowResult(lines.join('\n'), 'var(--info)');
      if (msg) msg.textContent = 'Restarting…';
      toast('✅ Update installed — restarting', 'success');
      let tries = 0;
      const poll = setInterval(async () => {
        tries += 1;
        try {
          const rr = await fetch(API + '/api/update/status');
          if (rr.ok) { clearInterval(poll); location.reload(); return; }
        } catch (e) { /* still restarting */ }
        if (tries > 72) clearInterval(poll);
      }, 2500);
      return;
    }
    if (j2.restart_recommended) lines.push('\n⚠️ Restart the app (or press Restart) to finish applying the changes.');
    updShowResult(lines.join('\n'), 'var(--success)');
    if (msg) msg.textContent = 'Done';
    toast('✅ Update installed', 'success');
    await updLoadStatus();
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    if (msg) msg.textContent = 'Error: ' + e.message;
    toast('❌ ' + e.message, 'error');
  }
}

async function updApply(kind) {
  const msg = document.getElementById('upd-msg');
  const label = kind === 'full' ? 'full update (the app will restart)' : 'code update';
  if (kind === 'full' && !confirm('This will replace the program and restart the app. Continue?')) return;
  if (msg) msg.textContent = 'Installing…';
  updShowResult('⏳ Downloading and installing the ' + label + '…\nPlease wait, do not close this page.');
  try {
    const r = await fetch(API + '/api/update/apply', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: kind })
    });
    const j = await r.json();
    if (!j.success) throw new Error(j.error || 'Update failed');
    const lines = ['✅ ' + (j.message || 'Update complete.')];
    if (j.applied && j.applied.length) lines.push('\nUpdated files:\n  ' + j.applied.join('\n  '));
    if (j.reload_messages && j.reload_messages.length) lines.push('\n♻️ Reload:\n  ' + j.reload_messages.join('\n  '));
    if (j.restart_recommended) lines.push('\n⚠️ Please restart the app to finish applying Agent R changes.');
    updShowResult(lines.join('\n'), 'var(--success)');
    if (msg) msg.textContent = 'Done';
    toast('✅ Update installed', 'success');
    if (kind === 'full') {
      updShowResult('♻️ Restarting… this page will reconnect in a few seconds.', 'var(--info)');
      await updLoadStatus();
      setTimeout(() => {
        let tries = 0;
        const poll = setInterval(async () => {
          tries += 1;
          try {
            const rr = await fetch(API + '/api/update/status');
            if (rr.ok) {
              clearInterval(poll);
              location.reload();
              return;
            }
          } catch (e) { /* still restarting */ }
          if (tries > 72) clearInterval(poll);
        }, 2500);
      }, 7000);
      return;
    }
    await updLoadStatus();
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    if (msg) msg.textContent = 'Error: ' + e.message;
    toast('❌ ' + e.message, 'error');
  }
}

document.addEventListener('DOMContentLoaded', function () {
  const tips = {
    'all-tx': 'See and manage every withdrawal ticket',
    'manual': 'Add a ticket by hand',
    'marksent': 'Mark tickets as already paid',
    'bulk': 'Paste many tickets at once',
    'monitoring': 'Jobs the bot is working on now',
    'devices': 'Connect and test phones',
    'sheet': 'Copy results to Google Sheets',
    'wd': 'Start/stop the automation (Agent R)',
    'admin': 'Allowed IPs and config sync',
    'log': 'Everything the bot did',
    'screenshots': 'Proof pictures from the phones',
    'sssearch': 'Find a screenshot by ticket',
    'simplewd': 'Simple view of withdrawals',
    'settings': 'Links, passwords, banks and updates',
    'help': 'Step-by-step help for beginners'
  };
  document.querySelectorAll('.tab-btn[data-tab]').forEach(function (b) {
    const t = tips[b.getAttribute('data-tab')];
    if (t && !b.title) b.title = t;
  });
});

// ═══════════════════════════════════════════════════════════
// BROWSER
// ═══════════════════════════════════════════════════════════
async function launchChromeViaAPI() {
  try {
    toast('🚀 Launching Chrome…', 'info');
    const res = await fetch(API + '/api/browser/open', { method: 'POST', headers: { 'Content-Type': 'application/json' } });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '✅ Chrome launched' : '❌ ' + (j.error || 'Failed'), j.success ? 'success' : 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

// ═══════════════════════════════════════════════════════════
// ACCESS MODE
// ═══════════════════════════════════════════════════════════
async function detectAccessMode() {
  try {
    const host = window.location.hostname;
    isRemoteAccess = !['127.0.0.1', 'localhost'].includes(host);
    if (isRemoteAccess) {
      // Ask the server if THIS pc's IP is in Admin > Authorized IPs (full access)
      let authorized = false;
      try {
        const r = await fetch(API + '/api/access-mode');
        const j = await r.json().catch(() => ({}));
        authorized = !!(j && j.success && j.authorized);
      } catch (e) {}
      if (authorized) {
        isRemoteAccess = false;
        const fs = document.getElementById('footer-status');
        if (fs) fs.textContent = '● Authorized remote access';
        toast('✅ Authorized PC — full access', 'success');
      } else {
        applyReadOnlyUI();
        toast('👁 Read-only mode', 'info');
      }
    }
  } catch (e) {}
}

function applyReadOnlyUI() {
  document.querySelector('[data-tab="manual"]')?.style.setProperty('display', 'none', 'important');
  document.querySelector('[data-tab="bulk"]')?.style.setProperty('display', 'none', 'important');
  document.querySelector('[data-tab="marksent"]')?.style.setProperty('display', 'none', 'important');
  ['addSelectedToQueue', 'processAllQueue', 'removeSelected', 'toggleQueuePause', 'clearQueue'].forEach(fn => {
    window[fn] = () => toast('🚫 Action blocked in read-only mode', 'warning');
  });
  document.getElementById('footer-status').textContent = '● Read-only access (remote)';
}

// ═══════════════════════════════════════════════════════════
// AGENT R
// ═══════════════════════════════════════════════════════════
async function loadWDBotStatus() {
  if (CFG.agentR === false) return;
  try {
    const res = await fetch(API + '/api/wd/stats');
    const j = await res.json().catch(() => ({}));
    if (!j.success) return;

    window.wdScreenshotChecks = j.screenshot_checks || [];

    document.getElementById('wd-stat-sent').textContent = j.tickets_sent || 0;
    document.getElementById('wd-stat-approved').textContent = j.tickets_approved || 0;
    document.getElementById('wd-stat-rejected').textContent = j.tickets_rejected || 0;
    document.getElementById('wd-stat-pending').textContent = j.pending_count || 0;
    document.getElementById('wd-stat-ss').textContent = j.screenshot_pending_count || 0;
    document.getElementById('wd-loop-count').textContent = j.loop_count || 0;
    document.getElementById('wd-ss-count').textContent = j.screenshot_pending_count || 0;
    document.getElementById('wd-ov-sent').textContent = j.tickets_sent || 0;
    document.getElementById('wd-ov-approved').textContent = j.tickets_approved || 0;
    document.getElementById('wd-ov-rejected').textContent = j.tickets_rejected || 0;
    document.getElementById('wd-ov-pending').textContent = j.pending_count || 0;

    const navBadge = document.getElementById('badge-wd');
    if (navBadge) navBadge.textContent = j.pending_count || 0;

    const startBtn = document.getElementById('wd-start-btn');
    const stopBtn = document.getElementById('wd-stop-btn');
    const statusTxt = document.getElementById('wd-status-text');

    if (j.running === true) {
      startBtn.disabled = true;
      stopBtn.disabled = false;
      statusTxt.textContent = '● Running';
      statusTxt.style.color = 'var(--success)';
    } else {
      startBtn.disabled = false;
      stopBtn.disabled = true;
      statusTxt.textContent = '○ Stopped';
      statusTxt.style.color = 'var(--danger)';
    }

    const aaStatus = document.getElementById('wd-aa-status');
    if (aaStatus) {
      aaStatus.className = j.auto_approve_enabled ? 'badge badge-regular' : 'badge badge-failure';
      aaStatus.textContent = j.auto_approve_enabled ? 'ACTIVE' : 'INACTIVE';
    }

    renderWDPending(j.pending || []);
    renderWDScreenshots(j.screenshot_checks || []);
    renderWDApproved(j.approved || []);
    renderWDRejected(j.rejected || []);
    renderWDNoReply(j.no_reply || [], j.tickets_no_reply);
    renderSSErrors(j.ss_errors || []);
  } catch (e) {
    console.error('AGENT R status error:', e);
  }
}

async function wdStart() {
  const startBtn = document.getElementById('wd-start-btn');
  const statusTxt = document.getElementById('wd-status-text');
  startBtn.disabled = true;
  startBtn.textContent = '⏳ Starting…';
  statusTxt.textContent = '● Starting…';
  statusTxt.style.color = 'var(--warning)';
  try {
    const res = await fetch(API + '/api/wd/start', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('▶ WD Bot starting…', 'success');
      await pollUntilBotState(true, 10000);
    } else {
      toast('❌ ' + (j.error || 'Failed'), 'error');
      startBtn.disabled = false;
      startBtn.textContent = '▶ Start Bot';
      statusTxt.textContent = '○ Stopped';
      statusTxt.style.color = 'var(--danger)';
    }
  } catch (e) {
    toast('❌ ' + e.message, 'error');
    startBtn.disabled = false;
    startBtn.textContent = '▶ Start Bot';
    statusTxt.textContent = '○ Error';
    statusTxt.style.color = 'var(--danger)';
  }
}

async function wdStop() {
  const stopBtn = document.getElementById('wd-stop-btn');
  const statusTxt = document.getElementById('wd-status-text');
  stopBtn.disabled = true;
  stopBtn.textContent = '⏳ Stopping…';
  statusTxt.textContent = '● Stopping…';
  statusTxt.style.color = 'var(--warning)';
  try {
    const res = await fetch(API + '/api/wd/stop', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      toast('⏹ WD Bot stopping…', 'warning');
      await pollUntilBotState(false, 15000);
    } else {
      toast('❌ ' + (j.error || 'Failed'), 'error');
      stopBtn.disabled = false;
      stopBtn.textContent = '⏹ Stop Bot';
      statusTxt.textContent = '● Running';
      statusTxt.style.color = 'var(--success)';
    }
  } catch (e) {
    toast('❌ ' + e.message, 'error');
    stopBtn.disabled = false;
    stopBtn.textContent = '⏹ Stop Bot';
  }
}

async function pollUntilBotState(expectedRunning, timeoutMs = 10000) {
  const startBtn = document.getElementById('wd-start-btn');
  const stopBtn = document.getElementById('wd-stop-btn');
  const statusTxt = document.getElementById('wd-status-text');
  const deadline = Date.now() + timeoutMs;

  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 1000));
    try {
      const res = await fetch(API + '/api/wd/stats', { cache: 'no-store' });
      const j = await res.json().catch(() => ({}));
      if (j.success && j.running === expectedRunning) {
        await loadWDBotStatus();
        return;
      }
    } catch (e) {}
  }

  toast('⚠️ Bot state check timed out — refreshing', 'warning');
  await loadWDBotStatus();
}

let simpleWDStableOrder = JSON.parse(localStorage.getItem(LS_PREFIX + 'simplewd-order') || '[]');

function updateSimpleWDStableOrder(organized) {
  const dataMap = {};
  organized.forEach(r => dataMap[r.ticket] = r);

  // drop tickets that no longer exist (cleared/filtered out)
  simpleWDStableOrder = simpleWDStableOrder.filter(t => dataMap[t]);

  const existing = new Set(simpleWDStableOrder);
  const newTickets = organized.filter(r => !existing.has(r.ticket));
  newTickets.sort((a, b) => a._sortDate - b._sortDate);

  newTickets.forEach(nt => {
    let insertIdx = simpleWDStableOrder.length;
    for (let i = 0; i < simpleWDStableOrder.length; i++) {
      const r = dataMap[simpleWDStableOrder[i]];
      if (r && nt._sortDate < r._sortDate) { insertIdx = i; break; }
    }
    simpleWDStableOrder.splice(insertIdx, 0, nt.ticket);
  });

    localStorage.setItem(LS_PREFIX + 'simplewd-order', JSON.stringify(simpleWDStableOrder));
    saveUIStateToServer();
    return simpleWDStableOrder;
}


async function loadWDConfig() {
  if (CFG.agentR === false) return;
  try {
    const res = await fetch(API + '/api/wd/config');
    const j = await res.json().catch(() => ({}));
    if (j.success && j.config) {
      document.getElementById('wd-min-amount').value = formatCommaNumber(j.config.min_amount || 2000000);
      document.getElementById('wd-big-amount').value = formatCommaNumber(j.config.big_amount || 1000000);
      document.getElementById('wd-aa-enabled').checked = j.config.auto_approve_enabled !== false;
      const toKwArr = v => Array.isArray(v) ? v.map(x => String(x).trim().toLowerCase()).filter(Boolean)
        : String(v || '').split(/[,\n]/).map(x => x.trim().toLowerCase()).filter(Boolean);
      wdNoteKw.manual = toKwArr(j.config.manual_note_keywords);
      wdNoteKw.hold = toKwArr(j.config.hold_note_keywords);
      wdNoteKw.ask = toKwArr(j.config.ask_note_keywords);
      const hu = j.config.hold_user_reasons;
      wdHoldUsers = (hu && typeof hu === 'object' && !Array.isArray(hu)) ? hu : {};
      const hd = j.config.hold_user_dates;
      wdHoldUserDates = {};
      if (hd && typeof hd === 'object' && !Array.isArray(hd)) {
        Object.keys(hd).forEach(u => {
          const iso = wdParseHoldDate(hd[u]);
          if (iso) wdHoldUserDates[u] = iso;
        });
      }
      renderWDNoteKw();
      renderWDHoldUsers();
      const holdModeEl = document.getElementById('wd-hold-note-mode');
      if (holdModeEl) holdModeEl.value = j.config.hold_note_mode || 'manual';
      const holdRemarkEl = document.getElementById('wd-hold-remark');
      if (holdRemarkEl) holdRemarkEl.value = j.config.hold_remark || '';
      document.getElementById('wd-aa-min').value = formatCommaNumber(j.config.auto_approve_min_amount || 0);
      document.getElementById('wd-aa-max').value = formatCommaNumber(j.config.auto_approve_max_amount || 999999999);
      document.getElementById('auto_send_enabled').checked = j.config.auto_send_enabled !== false;
      document.getElementById('auto_check_reply_enabled').checked = j.config.auto_check_reply_enabled !== false;
      document.getElementById('auto_screenshot_enabled').checked = j.config.auto_screenshot_enabled !== false;
      wdBankMap = j.config.bank_method_map || {};
      wdAlwaysSendBanks = j.config.always_send_banks || [];
      renderWDBankMap();
    }
  } catch (e) { console.warn('WD config load error:', e); }
}

function parseCommaNumber(val) { return parseInt(String(val).replace(/,/g, '')) || 0; }
function formatCommaNumber(val) { return Number(val).toLocaleString('en-US'); }

function initAmountInputs() {
  ['wd-min-amount', 'wd-big-amount', 'wd-aa-min', 'wd-aa-max'].forEach(id => {
    const input = document.getElementById(id);
    const display = document.getElementById(id + '-display');
    if (!input) return;
    input.addEventListener('input', () => {
      const raw = parseCommaNumber(input.value);
      if (display) display.textContent = raw > 0 ? '= Rp ' + raw.toLocaleString('id-ID') : '';
    });
    input.addEventListener('blur', () => {
      const raw = parseCommaNumber(input.value);
      if (raw > 0) input.value = formatCommaNumber(raw);
    });
  });
}

async function wdSaveConfig() {
  try {
    const minAmt = parseCommaNumber(document.getElementById('wd-min-amount').value) || 2000000;
    const aaEnabled = document.getElementById('wd-aa-enabled').checked;
    const aaMin = parseCommaNumber(document.getElementById('wd-aa-min').value) || 0;
    const aaMax = parseCommaNumber(document.getElementById('wd-aa-max').value) || 999999999;
    const autoSend = document.getElementById('auto_send_enabled').checked;
    const autoReply = document.getElementById('auto_check_reply_enabled').checked;
    const autoSS = document.getElementById('auto_screenshot_enabled').checked;
    const keywordList = id => (document.getElementById(id)?.value || '')
      .split(',')
      .map(v => v.trim().toLowerCase())
      .filter(Boolean);

    const _hr = ((document.getElementById('wd-hold-remark') || {}).value || '').replace(/\s+/g, ' ').trim().toUpperCase();
    if (_hr === 'MANUAL BOT') { toast('❌ Hold remark cannot be MANUAL BOT (Mpobot would pay it). Use another text.', 'error'); return; }

    const res = await fetch(API + '/api/wd/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        min_amount: minAmt,
        big_amount: parseCommaNumber(document.getElementById('wd-big-amount').value) || 1000000,
        big_for_new: true,
        big_for_optional: true,
        big_for_manual: true,
        auto_approve_enabled: aaEnabled,
        auto_approve_min_amount: aaMin,
        auto_approve_max_amount: aaMax,
        bank_method_map: wdBankMap,
        always_send_banks: wdAlwaysSendBanks,
        auto_send_enabled: autoSend,
        auto_check_reply_enabled: autoReply,
        auto_screenshot_enabled: autoSS,
        manual_note_keywords: wdNoteKw.manual,
        hold_note_keywords: wdNoteKw.hold,
        ask_note_keywords: wdNoteKw.ask,
        hold_user_reasons: wdHoldUsers,
        hold_user_dates: wdHoldUserDates,
        hold_remark: ((document.getElementById('wd-hold-remark') || {}).value || '').replace(/\s+/g, ' ').trim(),
        hold_note_mode: (document.getElementById('wd-hold-note-mode') || {}).value || 'manual'
      })
    });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '💾 Config saved' : '❌ ' + (j.error || 'Failed'), j.success ? 'success' : 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

let wdBankMap = {};
let wdAlwaysSendBanks = [];

// ── Notes rules: add one word at a time (same style as bank payment methods) ──
let wdNoteKw = { manual: [], hold: [], ask: [] };

function renderWDNoteKw() {
  [['manual', 'wd-manual-note-list'], ['hold', 'wd-hold-note-list'], ['ask', 'wd-ask-note-list']].forEach(([kind, listId]) => {
    const list = document.getElementById(listId);
    if (!list) return;
    list.innerHTML = '';
    wdNoteKw[kind].forEach(word => {
      const pill = document.createElement('div');
      pill.style.cssText = 'display:inline-flex;align-items:center;gap:7px;padding:5px 12px;border-radius:99px;font-size:var(--text-xs);font-weight:600;border:1px solid var(--border-secondary);background:var(--bg-tertiary);color:var(--text-primary)';
      const removeBtn = document.createElement('span');
      removeBtn.textContent = '✕';
      removeBtn.style.cssText = 'cursor:pointer;color:var(--danger);font-weight:700;margin-left:5px;font-size:11px';
      removeBtn.onclick = () => wdRemoveNoteKw(kind, word);
      pill.textContent = word.toUpperCase();
      pill.appendChild(removeBtn);
      list.appendChild(pill);
    });
    if (!wdNoteKw[kind].length) list.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary)">No note words</span>';
  });
}

function wdAddNoteKw(kind) {
  const input = document.getElementById({ manual: 'wd-add-manual-note', hold: 'wd-add-hold-note', ask: 'wd-add-ask-note' }[kind]);
  const word = (input.value || '').trim().toLowerCase();
  if (!word) return;
  if (wdNoteKw[kind].includes(word)) { toast('⚠️ "' + word + '" already added', 'warning'); return; }
  wdNoteKw[kind].push(word);
  input.value = '';
  renderWDNoteKw();
  wdSaveConfig();   // save right away
}

function wdRemoveNoteKw(kind, word) {
  wdNoteKw[kind] = wdNoteKw[kind].filter(w => w !== word);
  renderWDNoteKw();
  wdSaveConfig();   // save right away
}

// ── Hold users: hold a ticket by USERNAME. The reason is editable and is the word shown in the Teams message ──
let wdHoldUsers = {};
let wdHoldUserDates = {};
const WD_HOLD_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function wdParseHoldDate(value) {
  const s = String(value || '').replace(/\s+/g, ' ').trim();
  if (!s) return '';
  let y, m, d;
  let mt = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (mt) { y = +mt[1]; m = +mt[2]; d = +mt[3]; }
  else if ((mt = s.match(/^(\d{1,2})[-\/](\d{1,2})[-\/](\d{4})$/))) { d = +mt[1]; m = +mt[2]; y = +mt[3]; }
  else if ((mt = s.match(/^(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})$/))) {
    d = +mt[1]; y = +mt[3];
    const mi = WD_HOLD_MONTHS.findIndex(x => x.toLowerCase() === mt[2].slice(0, 3).toLowerCase());
    if (mi < 0) return '';
    m = mi + 1;
  } else return '';
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return '';
  return String(y).padStart(4, '0') + '-' + String(m).padStart(2, '0') + '-' + String(d).padStart(2, '0');
}

function wdFormatHoldDate(value) {
  const iso = wdParseHoldDate(value);
  if (!iso) return '';
  const [y, m, d] = iso.split('-');
  return d + ' ' + WD_HOLD_MONTHS[+m - 1] + ' ' + y;
}

function renderWDHoldUsers() {
  const list = document.getElementById('wd-hold-user-list');
  if (!list) return;
  list.innerHTML = '';
  const names = Object.keys(wdHoldUsers);
  if (!names.length) {
    list.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary)">No hold users</span>';
    return;
  }
  names.forEach(user => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;width:100%;flex-wrap:wrap';
    const pill = document.createElement('div');
    pill.style.cssText = 'padding:5px 12px;border-radius:99px;font-size:var(--text-xs);font-weight:600;border:1px solid var(--border-secondary);background:var(--bg-tertiary);color:var(--text-primary);min-width:110px';
    pill.textContent = user;
    const reason = document.createElement('input');
    reason.type = 'text';
    reason.maxLength = 120;
    reason.value = wdHoldUsers[user] || '';
    reason.placeholder = 'reason (up to 120 chars)';
    reason.title = 'Reason shown in the Teams message (up to 120 chars; press Enter or click away to save)';
    reason.style.cssText = 'flex:2;min-width:220px;background:var(--bg-elevated);border:1px solid var(--border-secondary);color:var(--text-primary);border-radius:8px;padding:6px 10px;font-family:var(--font-mono);font-size:var(--text-xs);outline:none';
    reason.onkeypress = e => { if (e.key === 'Enter') reason.blur(); };
    const dateEl = document.createElement('input');
    dateEl.type = 'text';
    dateEl.maxLength = 11;
    dateEl.value = wdFormatHoldDate(wdHoldUserDates[user] || '');
    dateEl.placeholder = 'Date (e.g. 02 Jan 2027)';
    dateEl.title = 'Required date shown in Teams (DD MMM YYYY; press Enter or click away to save)';
    dateEl.style.cssText = 'flex:1;min-width:140px;background:var(--bg-elevated);border:1px solid var(--border-secondary);color:var(--text-primary);border-radius:8px;padding:6px 10px;font-family:var(--font-mono);font-size:var(--text-xs);outline:none';
    dateEl.onkeypress = e => { if (e.key === 'Enter') dateEl.blur(); };
    reason.onchange = () => wdEditHoldUserReason(user, reason.value, dateEl.value);
    dateEl.onchange = () => wdEditHoldUserReason(user, reason.value, dateEl.value);
    const removeBtn = document.createElement('span');
    removeBtn.textContent = '✕';
    removeBtn.style.cssText = 'cursor:pointer;color:var(--danger);font-weight:700;font-size:12px;padding:0 4px';
    removeBtn.onclick = () => wdRemoveHoldUser(user);
    row.appendChild(pill); row.appendChild(reason); row.appendChild(dateEl); row.appendChild(removeBtn);
    list.appendChild(row);
  });
}

function wdAddHoldUser() {
  const uEl = document.getElementById('wd-add-hold-user');
  const rEl = document.getElementById('wd-add-hold-user-reason');
  const dEl = document.getElementById('wd-add-hold-user-date');
  const isoDate = wdParseHoldDate((dEl && dEl.value) || '');
  const user = (uEl.value || '').trim();   // exactly as typed
  const reason = (rEl.value || '').replace(/\s+/g, ' ').trim();
  if (!user) { toast('⚠️ Enter a username', 'warning'); return; }
  if (!reason) { toast('⚠️ Enter the reason that Teams will show', 'warning'); return; }
  if (wdHoldUsers[user] !== undefined) { toast('⚠️ "' + user + '" already added - edit its reason in the list', 'warning'); return; }
  if (!isoDate) { toast('Enter a valid date (DD MMM YYYY, e.g. 02 Jan 2027)', 'warning'); return; }
  wdHoldUsers[user] = reason;
  wdHoldUserDates[user] = isoDate;
  uEl.value = ''; rEl.value = ''; if (dEl) dEl.value = '';
  renderWDHoldUsers();
  wdSaveConfig();   // save right away
}

function wdEditHoldUserReason(user, value, dateValue) {
  const reason = String(value || '').replace(/\s+/g, ' ').trim();
  if (!reason) { toast('⚠️ Reason cannot be empty', 'warning'); renderWDHoldUsers(); return; }
  const isoDate = wdParseHoldDate(dateValue);
  if (!isoDate) { toast('Enter a valid date (DD MMM YYYY, e.g. 02 Jan 2027)', 'warning'); renderWDHoldUsers(); return; }
  wdHoldUsers[user] = reason;
  wdHoldUserDates[user] = isoDate;
  renderWDHoldUsers();
  wdSaveConfig();   // save right away
}

function wdRemoveHoldUser(user) {
  delete wdHoldUsers[user];
  delete wdHoldUserDates[user];
  renderWDHoldUsers();
  wdSaveConfig();   // save right away
}

function renderWDBankMap() {
  const mpayList = document.getElementById('wd-mpay-list');
  const manualList = document.getElementById('wd-manual-list');
  const alwaysSendList = document.getElementById('wd-always-send-list');
  if (!mpayList || !manualList) return;

  mpayList.innerHTML = '';
  manualList.innerHTML = '';
  if (alwaysSendList) alwaysSendList.innerHTML = '';

  let hasMpay = false;
  let hasManual = false;

  for (const [bank, method] of Object.entries(wdBankMap)) {
    const pill = document.createElement('div');
    pill.style.cssText = 'display:inline-flex;align-items:center;gap:7px;padding:5px 12px;border-radius:99px;font-size:var(--text-xs);font-weight:600;border:1px solid var(--border-secondary);background:var(--bg-tertiary);color:var(--text-primary)';
    const removeBtn = document.createElement('span');
    removeBtn.textContent = '✕';
    removeBtn.style.cssText = 'cursor:pointer;color:var(--danger);font-weight:700;margin-left:5px;font-size:11px';
    pill.textContent = bank.toUpperCase();
    pill.appendChild(removeBtn);
    if (method === 'mpay') {
      removeBtn.onclick = () => wdRemoveBank('mpay', bank);
      mpayList.appendChild(pill);
      hasMpay = true;
    } else {
      removeBtn.onclick = () => wdRemoveBank('manual', bank);
      manualList.appendChild(pill);
      hasManual = true;
    }
  }

  if (alwaysSendList) {
    let hasAlwaysSend = false;
    for (const bank of wdAlwaysSendBanks) {
      const pill = document.createElement('div');
      pill.style.cssText = 'display:inline-flex;align-items:center;gap:7px;padding:5px 12px;border-radius:99px;font-size:var(--text-xs);font-weight:600;border:1px solid var(--border-secondary);background:var(--bg-tertiary);color:var(--text-primary)';
      const removeBtn = document.createElement('span');
      removeBtn.textContent = '✕';
      removeBtn.style.cssText = 'cursor:pointer;color:var(--danger);font-weight:700;margin-left:5px;font-size:11px';
      removeBtn.onclick = () => wdRemoveAlwaysSend(bank);
      pill.textContent = bank.toUpperCase();
      pill.appendChild(removeBtn);
      alwaysSendList.appendChild(pill);
      hasAlwaysSend = true;
    }
    if (!hasAlwaysSend) alwaysSendList.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary)">No banks assigned</span>';
  }

  if (!hasMpay) mpayList.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary)">No banks assigned</span>';
  if (!hasManual) manualList.innerHTML = '<span style="font-size:var(--text-xs);color:var(--text-tertiary)">No banks assigned</span>';
}

function wdAddBank(method) {
  let inputId = 'wd-add-manual';
  if (method === 'mpay') inputId = 'wd-add-mpay';
  else if (method === 'always_send') inputId = 'wd-add-always-send';

  const input = document.getElementById(inputId);
  const bank = input.value.trim().toLowerCase();
  if (!bank) return;

  if (method === 'always_send') {
    if (!wdAlwaysSendBanks.includes(bank)) {
      wdAlwaysSendBanks.push(bank);
    } else {
      toast('⚠️ ' + bank + ' already in Always Send', 'warning');
      return;
    }
  } else {
    const existing = wdBankMap[bank];
    if (existing && existing !== method) {
      toast('⚠️ ' + bank + ' already assigned to ' + existing + '. Remove it first.', 'warning');
      return;
    }
    wdBankMap[bank] = method;
  }

  input.value = '';
  renderWDBankMap();
}

function wdRemoveBank(method, bank) {
  if (method === 'always_send') {
    wdAlwaysSendBanks = wdAlwaysSendBanks.filter(b => b !== bank);
  } else {
    delete wdBankMap[bank];
  }
  renderWDBankMap();
}

function wdRemoveAlwaysSend(bank) {
  wdAlwaysSendBanks = wdAlwaysSendBanks.filter(b => b !== bank);
  renderWDBankMap();
}

// ═══════════════════════════════════════════════════════════
// SCREENSHOT MANAGER
// ═══════════════════════════════════════════════════════════
let smAllData = [], smCurrentFolder = null, smCurrentSource = 'screenshots', smHoverTimeout = null;
let smBackupAllowed = false, smPermChecked = false;

function smExtractName(filename) {
  if (!filename) return '';
  const base = filename.replace(/\.[^/.]+$/, '');
  const parts = base.split('_');
  if (parts.length >= 3) return parts.slice(2).join(' ');
  return '';
}

function smFormatFileSize(bytes) {
  if (!bytes || bytes === 0) return '0 B';
  const k = 1024, sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

async function smCheckPermissions() {
  if (smPermChecked) return;
  const backupBtn = document.getElementById('smBackupAllBtn');
  const emptyBtn = document.getElementById('smEmptyBackupBtn');
  const notice = document.getElementById('smRestrictedNotice');
  try {
    const res = await fetch(API + '/api/get-client-ip');
    const data = await res.json();
    smBackupAllowed = data.backup_allowed !== false;
    smPermChecked = true;
    if (smBackupAllowed) {
      backupBtn.disabled = false;
      backupBtn.classList.remove('restricted');
      emptyBtn.disabled = false;
      emptyBtn.classList.remove('restricted');
      notice.style.display = 'none';
    } else {
      backupBtn.disabled = true;
      backupBtn.classList.add('restricted');
      emptyBtn.disabled = true;
      emptyBtn.classList.add('restricted');
      notice.style.display = 'inline-flex';
    }
  } catch (e) { smBackupAllowed = true; }
}

document.querySelectorAll('.sm-source-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.sm-source-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    smCurrentSource = btn.dataset.source;
    smCurrentFolder = null;
    smLoad();
  });
});

async function smLoad() {
  const container = document.getElementById('smContainer');
  container.innerHTML = '<div class="sm-loading-gallery"><div class="sm-spinner-large"></div><div>Loading...</div></div>';
  try {
    const url = smCurrentSource === 'screenshots' ? API + '/api/screenshots/list' : API + '/api/backup/list';
    const res = await fetch(url);
    const data = await res.json();
    if (data.error) {
      container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">❌</div><div class="msg">Error: ' + escHtml(data.error) + '</div></div>';
      return;
    }
    smAllData = data || [];
    if (smCurrentFolder !== null && !smAllData.some(s => s.site === smCurrentFolder)) smCurrentFolder = null;
    smRender();
  } catch (e) {
    container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">❌</div><div class="msg">Failed to load</div></div>';
  }
}

function smUpdateStats() {
  const folderCount = document.getElementById('smFolderCount');
  const imageCount = document.getElementById('smImageCount');
  if (smCurrentFolder === null) {
    const totalFolders = smAllData.length;
    const totalImages = smAllData.reduce((s, site) => s + (site.images?.length || 0), 0);
    folderCount.textContent = totalFolders + ' folder' + (totalFolders !== 1 ? 's' : '');
    imageCount.textContent = totalImages + ' image' + (totalImages !== 1 ? 's' : '');
  } else {
    const siteData = smAllData.find(s => s.site === smCurrentFolder);
    folderCount.textContent = smCurrentFolder;
    const count = siteData?.images?.length || 0;
    imageCount.textContent = count + ' image' + (count !== 1 ? 's' : '');
  }
}

function smRender() {
  const container = document.getElementById('smContainer');
  const backBtn = document.getElementById('smBackBtn');
  const folderPath = document.getElementById('smFolderPath');
  const sourceLabel = document.getElementById('smSourceLabel');
  sourceLabel.textContent = smCurrentSource === 'screenshots' ? 'Screenshots' : 'Backup';
  const searchTerm = (document.getElementById('smSearchInput').value || '').toLowerCase().trim();

  if (smCurrentFolder === null) {
    backBtn.style.display = 'none';
    folderPath.textContent = '';
    if (searchTerm) {
      let matches = [];
      smAllData.forEach(site => {
        (site.images || []).forEach(img => {
          if (img.name.toLowerCase().includes(searchTerm)) matches.push({ site: site.site, img });
        });
      });
      if (!matches.length) {
        container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">🔍</div><div class="msg">No matches</div></div>';
        smUpdateStats();
        return;
      }
      container.innerHTML = matches.map(m => smRenderItem(m.img, m.site)).join('');
    } else {
      if (!smAllData.length) {
        container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">📁</div><div class="msg">No folders found</div></div>';
        smUpdateStats();
        return;
      }
      container.innerHTML = smAllData.map(site => (
        '<div class="sm-filename-folder" data-folder="' + safeAttr(site.site) + '">'
        + '<span class="folder-icon">📁</span><span class="folder-name">' + escHtml(site.site) + '</span>'
        + '<span class="folder-meta"><span>🖼️ ' + (site.images?.length || 0) + '</span></span>'
        + '<span class="folder-arrow">→</span></div>'
      )).join('');
      container.querySelectorAll('.sm-filename-folder').forEach(el => {
        el.onclick = () => { smCurrentFolder = el.dataset.folder; smRender(); };
      });
    }
  } else {
    const siteData = smAllData.find(s => s.site === smCurrentFolder);
    backBtn.style.display = 'inline-flex';
    folderPath.textContent = ' > ' + smCurrentFolder;
    if (!siteData || !siteData.images || !siteData.images.length) {
      container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">📁</div><div class="msg">Empty folder</div></div>';
    } else {
      let imgs = searchTerm ? siteData.images.filter(i => i.name.toLowerCase().includes(searchTerm)) : siteData.images;
      let html = '<div class="sm-folder-actions-bar">';
      if (smCurrentSource === 'screenshots') html += '<button class="btn btn-success" onclick="smBackupFolder(\'' + safeAttr(smCurrentFolder) + '\')">📦 Backup Folder</button>';
      else html += '<button class="btn btn-danger" onclick="smClearBackupFolder(\'' + safeAttr(smCurrentFolder) + '\')">🗑 Delete from Backup</button>';
      html += '</div>';
      html += imgs.map(img => smRenderItem(img, smCurrentFolder)).join('');
      container.innerHTML = html;
    }
  }
  smUpdateStats();
}

function smRenderItem(img, siteName) {
  const fullUrl = img.url.startsWith('http') ? img.url : API + img.url;
  const extracted = smExtractName(img.name);
  return '<div class="sm-filename-item" onmouseenter="smShowPreview(event,\'' + safeAttr(fullUrl) + '\',\'' + safeAttr(img.name) + '\',\'' + safeAttr(siteName) + '\',' + (img.size || 0) + ')" onmouseleave="smHidePreview()" onclick="window.open(\'' + safeAttr(fullUrl) + '\',\'_blank\')">'
    + '<span class="sm-filename-icon">🖼️</span>'
    + '<span class="sm-filename-name">' + escHtml(img.name) + '</span>'
    + '<div class="sm-filename-meta">'
    + (extracted ? '<span class="sm-extracted-name">👤 ' + escHtml(extracted) + '</span>' : '')
    + '<span>📁 ' + escHtml(siteName) + '</span>'
    + (img.size ? '<span>📦 ' + smFormatFileSize(img.size) + '</span>' : '')
    + '</div></div>';
}

function smShowPreview(event, imgUrl, fileName, folderName, fileSize) {
  if (smHoverTimeout) clearTimeout(smHoverTimeout);
  smHoverTimeout = setTimeout(() => {
    const preview = document.getElementById('smHoverPreview');
    if (!preview) return;

    preview.className = 'sm-hover-preview loading';
    preview.style.display = 'block';
    preview.innerHTML = '';

    const tempImg = new Image();
    tempImg.onload = function () {
      const extracted = smExtractName(fileName);
      preview.innerHTML = '<div class="ph"><span class="folder-badge">📁 ' + escHtml(folderName) + '</span><span class="file-name" title="' + escHtml(fileName) + '">' + escHtml(fileName) + '</span></div>' +
        '<div class="pimg" onclick="this.classList.toggle(\'zoomed\')"><img src="' + imgUrl + '" alt="' + escHtml(fileName) + '" onerror="this.style.display=\'none\'"></div>' +
        '<div class="pf"><div class="dims">' + (extracted ? '<span>👤 ' + escHtml(extracted) + '</span>' : '') + '<span>📐 ' + this.width + ' × ' + this.height + '</span></div><div class="sz">📦 ' + smFormatFileSize(fileSize) + '</div></div>';
      preview.className = 'sm-hover-preview';
      preview.style.display = 'block';
      smCenterPreview(preview);
    };
    tempImg.onerror = function () {
      preview.innerHTML = '<div class="ph"><span class="folder-badge">📁 ' + escHtml(folderName) + '</span><span class="file-name">' + escHtml(fileName) + '</span></div><div class="pimg"><div style="color:white;text-align:center;padding:44px;">❌ Failed to load image</div></div>';
      preview.className = 'sm-hover-preview';
      preview.style.display = 'block';
      smCenterPreview(preview);
    };
    tempImg.src = imgUrl;
  }, 300);
}

function smCenterPreview(preview) {
  const vw = window.innerWidth, vh = window.innerHeight;
  const pw = preview.offsetWidth || 400, ph = preview.offsetHeight || 300;
  preview.style.left = Math.max(10, (vw - pw) / 2) + 'px';
  preview.style.top = Math.max(10, (vh - ph) / 2) + 'px';
}

function smHidePreview() {
  if (smHoverTimeout) {
    clearTimeout(smHoverTimeout);
    smHoverTimeout = null;
  }
  const preview = document.getElementById('smHoverPreview');
  if (preview) {
    preview.style.display = 'none';
    preview.innerHTML = '';
    preview.className = 'sm-hover-preview';
  }
}

document.addEventListener('keydown', e => { if (e.key === 'Escape') smHidePreview(); });
window.addEventListener('scroll', smHidePreview);

document.getElementById('smBackBtn').addEventListener('click', () => { smCurrentFolder = null; smRender(); });

function debounce(func, wait) {
  let timeout;
  return function executedFunction(...args) {
    const later = () => {
      clearTimeout(timeout);
      func(...args);
    };
    clearTimeout(timeout);
    timeout = setTimeout(later, wait);
  };
}

let smSearchIndex = [];
let smLastSearchTerm = '';
let smLastSearchResults = null;

const debouncedSearch = debounce((searchTerm) => {
  searchTerm = searchTerm.toLowerCase().trim();
  if (!searchTerm) {
    smLastSearchResults = null;
    smRender();
    return;
  }
  if (searchTerm === smLastSearchTerm && smLastSearchResults) {
    renderSearchResults(smLastSearchResults, searchTerm);
    return;
  }
  if (smSearchIndex.length === 0) {
    smAllData.forEach(site => {
      (site.images || []).forEach(img => {
        smSearchIndex.push({
          site: site.site,
          img: img,
          searchKey: (img.name + ' ' + smExtractName(img.name) + ' ' + site.site).toLowerCase()
        });
      });
    });
  }
  const results = smSearchIndex.filter(item => item.searchKey.includes(searchTerm));
  smLastSearchTerm = searchTerm;
  smLastSearchResults = results;
  renderSearchResults(results, searchTerm);
}, 150);

function renderSearchResults(results, searchTerm) {
  const container = document.getElementById('smContainer');
  if (!results.length) {
    container.innerHTML = '<div class="sm-empty-gallery"><div class="icon">🔍</div><div class="msg">No matches found for "' + escHtml(searchTerm) + '"</div></div>';
    smUpdateStats();
    return;
  }
  const grouped = {};
  results.forEach(item => {
    if (!grouped[item.site]) grouped[item.site] = [];
    grouped[item.site].push(item.img);
  });
  let html = '';
  Object.keys(grouped).forEach(siteName => {
    html += '<div style="margin-bottom:22px"><div style="font-size:var(--text-sm);color:var(--text-tertiary);margin-bottom:12px;padding:10px 14px;background:var(--bg-tertiary);border-radius:8px">📁 ' + escHtml(siteName) + ' (' + grouped[siteName].length + ' matches)</div>';
    html += grouped[siteName].map(img => smRenderItem(img, siteName)).join('');
    html += '</div>';
  });
  container.innerHTML = html;
  smUpdateStats();
}

document.getElementById('smSearchInput').addEventListener('input', (e) => {
  debouncedSearch(e.target.value);
});

const originalSmLoad = smLoad;
smLoad = async function () {
  smSearchIndex = [];
  smLastSearchTerm = '';
  smLastSearchResults = null;
  return originalSmLoad.call(this);
};

document.getElementById('smSearchClear').addEventListener('click', () => {
  document.getElementById('smSearchInput').value = '';
  smRender();
});

async function smBackupFolder(folderName) {
  if (!confirm('Backup all images from "' + folderName + '"?')) return;
  try {
    const res = await fetch(API + '/api/backup_folder/' + encodeURIComponent(folderName), { method: 'POST' });
    const data = await res.json();
    if (data.success) { toast(data.message, 'success'); if (smCurrentSource === 'screenshots') smLoad(); }
    else toast('Backup failed: ' + (data.error || 'Unknown'), 'error');
  } catch (e) { toast('Network error: ' + e.message, 'error'); }
}

async function smClearBackupFolder(folderName) {
  if (!confirm('Delete "' + folderName + '" from backup?')) return;
  try {
    const res = await fetch(API + '/api/clear_backup_folder/' + encodeURIComponent(folderName), { method: 'POST' });
    const data = await res.json();
    if (data.success) { toast(data.message, 'success'); if (smCurrentSource === 'backup') smLoad(); }
    else toast('Clear failed: ' + (data.error || 'Unknown'), 'error');
  } catch (e) { toast('Network error: ' + e.message, 'error'); }
}

async function testCreateScreenshotTab() {
  try {
    const res = await fetch(API + '/api/test/create_screenshot', { method: 'POST' });
    const data = await res.json();
    if (data.success) { toast('📸 Test screenshots created!', 'success'); smLoad(); }
    else toast('❌ ' + (data.error || 'Failed'), 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function backupAllScreenshotsTab() {
  if (!smBackupAllowed) { toast('🔒 Access Denied', 'error'); return; }
  try {
    const res = await fetch(API + '/api/backup_screenshots', { method: 'POST' });
    const data = await res.json();
    toast(data.success ? '📦 Backup started in background.' : '❌ ' + (data.error || 'Failed'), data.success ? 'info' : 'error');
    setTimeout(smLoad, 2000);
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function clearAllBackupTab() {
  if (!smBackupAllowed || !confirm('Delete ALL backups permanently?')) return;
  try {
    const res = await fetch(API + '/api/clear_backup', { method: 'POST' });
    const data = await res.json();
    toast(data.success ? '🗑 Backup cleared' : '❌ ' + (data.error || 'Failed'), data.success ? 'success' : 'error');
    smLoad();
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

// ═══════════════════════════════════════════════════════════
// CHECKER CONFIG
// ═══════════════════════════════════════════════════════════
async function loadCheckerConfig() {
  if (CFG.agentR === false) return;
  try {
    const res = await fetch(API + '/api/wd/checker/config');
    const j = await res.json().catch(() => ({}));
    if (j.success && j.config) {
      document.getElementById('checker-device-ip').value = j.config.device_ip || '';
      const targetsEl = document.getElementById('checker-interbank-targets');
      if (targetsEl) targetsEl.value = Array.isArray(j.config.interbank_targets)
        ? j.config.interbank_targets.join(', ')
        : (j.config.interbank_targets ?? 'dana');
      document.getElementById('checker-bank-bca').checked = j.config.banks?.bca || false;
      document.getElementById('checker-bank-bni').checked = j.config.banks?.bni || false;
    }
  } catch (e) { console.warn('Checker config load error:', e); }
}

async function saveCheckerConfig() {
  const deviceIp = document.getElementById('checker-device-ip').value.trim();
  const targetsEl = document.getElementById('checker-interbank-targets');
  const bca = document.getElementById('checker-bank-bca').checked;
  const bni = document.getElementById('checker-bank-bni').checked;
  try {
    const res = await fetch(API + '/api/wd/checker/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        device_ip: deviceIp,
        banks: { bca: bca, bni: bni },
        interbank_targets: targetsEl ? targetsEl.value : undefined
      })
    });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '💾 Checker config saved' : '❌ ' + (j.error || 'Failed'), j.success ? 'success' : 'error');
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

async function loadAuthorizedIPs() {
  try {
    const res = await fetch(API + '/api/admin/authorized-ips');
    const j = await res.json().catch(() => ({}));
    if (j.success && j.ips) {
      document.getElementById('authorized-ips-textarea').value = j.ips.join('\n');
    }
  } catch (e) {
    console.warn('Failed to load authorized IPs:', e);
  }
}

async function saveAuthorizedIPs() {
  const text = document.getElementById('authorized-ips-textarea').value;
  const ips = text.split('\n').map(ip => ip.trim()).filter(ip => ip);
  try {
    const res = await fetch(API + '/api/admin/authorized-ips', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ips: ips })
    });
    const j = await res.json().catch(() => ({}));
    toast(j.success ? '💾 Authorized IPs saved' : '❌ ' + (j.error || 'Failed'), j.success ? 'success' : 'error');
  } catch (e) {
    toast('❌ ' + e.message, 'error');
  }
}

async function pollCheckerStatus() {
  try {
    const res = await fetch(API + '/api/wd/checker/status', { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (j.success) {
      document.getElementById('checker-queue-count').textContent = j.queue_count || 0;
      const statusEl = document.getElementById('checker-device-status');
      const badgeEl = document.getElementById('checker-status-badge');
      if (j.busy) {
        statusEl.innerHTML = '● Busy (Transaction)';
        statusEl.style.color = 'var(--warning)';
        badgeEl.className = 'badge badge-queued';
        badgeEl.textContent = 'BUSY';
      } else {
        statusEl.innerHTML = '● Ready';
        statusEl.style.color = 'var(--success)';
        badgeEl.className = 'badge badge-regular';
        badgeEl.textContent = 'IDLE';
      }
    }
  } catch (e) {}
}

// ═══════════════════════════════════════════════════════════
// MANUAL CHECKER TEST
// ═══════════════════════════════════════════════════════════
let _ctestRunning = false;

async function runCheckerTest() {
  if (_ctestRunning) return;
  const name    = document.getElementById('ctest-name').value.trim();
  const account = document.getElementById('ctest-account').value.trim();
  const bank    = document.getElementById('ctest-bank').value.trim();
  const website = document.getElementById('ctest-website').value.trim();
  const out     = document.getElementById('ctest-result');
  const btn     = document.getElementById('ctest-btn');
  if (!name || !account || !bank) { toast('⚠️ Name, account number and bank are required', 'error'); return; }

  _ctestRunning = true;
  btn.disabled = true;
  out.style.display = 'block';
  out.innerHTML = '<span style="color:var(--text-tertiary);font-size:var(--text-xs)">⏳ Sending to checker… waiting for the device</span>';

  try {
    const res = await fetch(API + '/api/wd/checker/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, account_number: account, bank, website })
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Failed to queue test');

    // Poll up to ~5 minutes (device may be busy with a transaction)
    const started = Date.now();
    let result = null;
    while (Date.now() - started < 300000) {
      await new Promise(r => setTimeout(r, 1500));
      const pr = await fetch(API + '/api/wd/checker/test/' + encodeURIComponent(j.manual_id), { cache: 'no-store' });
      const pj = await pr.json().catch(() => ({}));
      if (pj.success && pj.result && pj.result.done) { result = pj.result; break; }
      const secs = Math.round((Date.now() - started) / 1000);
      out.innerHTML = '<span style="color:var(--text-tertiary);font-size:var(--text-xs)">⏳ Checking… ' + secs + 's (waits if the device is busy)</span>';
    }
    if (!result) throw new Error('Timed out waiting for the checker (is the bot running?)');
    renderCheckerTestResult(result);
  } catch (e) {
    out.innerHTML = '<span style="color:var(--danger,#ef4444);font-size:var(--text-xs)">❌ ' + escHtml(e.message) + '</span>';
  } finally {
    _ctestRunning = false;
    btn.disabled = false;
  }
}

function renderCheckerTestResult(r) {
  const out = document.getElementById('ctest-result');
  const icons  = { 'VALID': '✅', 'NO MATCH': '❌', 'INVALID': '⛔', 'SS ERROR': '⚠️' };
  const colors = { 'VALID': 'var(--success)', 'NO MATCH': 'var(--danger,#ef4444)', 'INVALID': 'var(--danger,#ef4444)', 'SS ERROR': 'var(--warning)' };
  const st = r.status || '?';
  const row = (k, v) => v ? '<div><span style="color:var(--text-tertiary)">' + k + ':</span> ' + escHtml(String(v)) + '</div>' : '';
  const img = r.screenshot_file
    ? '<div style="margin-top:10px"><a href="' + API + '/api/screenshots/' + encodeURI(r.screenshot_file) + '" target="_blank">' +
      '<img src="' + API + '/api/screenshots/' + encodeURI(r.screenshot_file) + '" style="max-width:260px;max-height:340px;border-radius:8px;border:1px solid var(--border-secondary)"></a></div>'
    : '';
  out.innerHTML =
    '<div style="background:var(--bg-elevated);border:1px solid var(--border-secondary);border-radius:10px;padding:14px;font-family:var(--font-mono);font-size:var(--text-xs);line-height:1.7">' +
      '<div style="font-size:var(--text-sm);font-weight:700;color:' + (colors[st] || 'var(--text-primary)') + '">' + (icons[st] || 'ℹ️') + ' ' + escHtml(st) + '</div>' +
      row('Expected name', r.expected_name) +
      row('Extracted name', r.extracted_name) +
      row('Bank / Acct', (r.bank || '') + ' / ' + (r.account_number || '')) +
      row('Engine', r.engine ? r.engine + (r.match_type ? ' (' + r.match_type + ')' : '') : '') +
      row('Error detail', r.error) +
      img +
    '</div>';
}

// ═══════════════════════════════════════════════════════════
// NAME VERIFICATION (WEB PANEL POPUP)
// ═══════════════════════════════════════════════════════════
let pendingNameVerify = null;

async function checkNameVerification() {
    try {
        const res = await fetch(API + '/api/wd/verification-pending', { cache: 'no-store' });
        const j = await res.json().catch(() => ({}));
        if (j.success && j.pending && !pendingNameVerify) {
            pendingNameVerify = j.pending;
            showNameVerifyModal(j.pending);
        }
    } catch (e) {}
}

function showNameVerifyModal(data) {
    document.getElementById('nvTransferType').textContent = (data.transfer_type || 'Unknown') + (data.verdict ? '  —  ' + data.verdict : '');
    document.getElementById('nvExpectedName').textContent = data.expected || 'N/A';
    document.getElementById('nvExtractedName').textContent = data.extracted || 'NOT FOUND';
    document.getElementById('nameVerifyModal').style.display = 'flex';
}

async function respondToNameVerify(proceed) {
    if (!pendingNameVerify) return;
    try {
        const res = await fetch(API + '/api/popups/verification/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ticket: pendingNameVerify.ticket,
                proceed: proceed
            })
        });
        const j = await res.json().catch(() => ({}));
        if (j.success) {
            toast(proceed ? '✅ Proceeding with transfer...' : '❌ Transfer cancelled', proceed ? 'success' : 'warning');
        }
    } catch (e) {
        toast('❌ Failed to send response', 'error');
    }
    document.getElementById('nameVerifyModal').style.display = 'none';
    pendingNameVerify = null;
}

function closeHoverPreview() {
  const modal = document.getElementById('hover-preview-modal');
  if (modal) modal.classList.remove('open');
}

function togglePreviewZoom(container) {
  const img = container.querySelector('img');
  if (img) img.classList.toggle('zoomed');
}


// ==========================================
// NAME VERIFICATION WEB POPUP BRIDGE
// ==========================================
let currentVerificationTicket = null;

async function pollNameVerification() {
    try {
        const res = await fetch(SETTINGS_API + '/api/popups/verification');
        const data = await res.json();
        
        if (data.success && data.pending) {
            const p = data.pending;
            if (currentVerificationTicket !== p.ticket) {
                currentVerificationTicket = p.ticket;
                showWebVerificationPopup(p);
            }
        } else {
            currentVerificationTicket = null;
        }
    } catch (e) {
        console.error('Verification poll error', e);
    }
}

function showWebVerificationPopup(pending) {
    Swal.fire({
        title: '⚠️ Name Verification Required',
        html: `
            <p><b>Result:</b> ${pending.verdict || 'NO MATCH'}</p>
            <p><b>Transfer Type:</b> ${pending.transfer_type}</p>
            <p><b>Expected Name:</b> ${pending.expected}</p>
            <p><b>Extracted Name:</b> ${pending.extracted || 'NOT FOUND'}</p>
        `,
        icon: 'warning',
        showCancelButton: true,
        confirmButtonText: '✓ Proceed Anyway',
        cancelButtonText: '✕ Cancel Transfer',
        allowOutsideClick: false
    }).then(async (result) => {
        await fetch(SETTINGS_API + '/api/popups/verification/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ticket: pending.ticket,
                proceed: result.isConfirmed
            })
        });
        currentVerificationTicket = null;
    });
}

// Start polling every 2 seconds
async function pollNameVerifyModal() {
  try {
    const r = await fetch(API + '/api/popups/verification', { cache: 'no-store' });
    const j = await r.json();
    if (j.success && j.pending && !pendingNameVerify) {
      pendingNameVerify = j.pending;
      showNameVerifyModal(j.pending);
    }
  } catch (e) {}
}
setInterval(pollNameVerifyModal, 2000);

// ════════════════════════════════════════════════════════════
// REMOTE CONFIG SYNC — GitHub
// ════════════════════════════════════════════════════════════
async function rcLoadStatus() {
  try {
    const r = await fetch(API + '/api/remote-config/status', { cache: 'no-store' });
    const j = await r.json();
    if (!j.success) return;
    const s = j.status;
    const dot = document.getElementById('rc-status-dot');
    const txt = document.getElementById('rc-status-text');
    if (s.configured) {
      dot.style.background = 'var(--success)';
      dot.style.animation = 'pulse 2s infinite';
      txt.style.color = 'var(--success)';
      txt.textContent = '✅ Configured — ready to sync';
    } else {
      dot.style.background = 'var(--warning)';
      txt.style.color = 'var(--warning)';
      txt.textContent = '⚠️ Not configured — add GitHub URLs below and click Save Settings';
    }
    // Populate fields
    const urls = s.urls || {};
    const tField = document.getElementById('rc-token');
    if (s.has_token && tField && !tField.value) tField.placeholder = `Token saved (${s.token_hint || 'set'})`;
    const setUrl = (id, key) => {
      const el = document.getElementById(id);
      if (el && urls[key]) el.value = urls[key];
    };
    setUrl('rc-url-bot-config',   'bot_config.json');
    setUrl('rc-url-bank-methods', 'bank_methods.txt');
    setUrl('rc-url-bank-aliases', 'bank_aliases.txt');
  } catch (e) {
    console.warn('rcLoadStatus error:', e);
  }
}

async function rcSaveSettings() {
  const btn = document.getElementById('rc-save-btn');
  const token = document.getElementById('rc-token').value.trim();
  const urls = {
    'bot_config.json':   document.getElementById('rc-url-bot-config').value.trim(),
    'bank_methods.txt':  document.getElementById('rc-url-bank-methods').value.trim(),
    'bank_aliases.txt':  document.getElementById('rc-url-bank-aliases').value.trim(),
  };
  const payload = { urls };
  if (token) payload.github_token = token;

  btn.textContent = '⏳ Saving…';
  btn.disabled = true;
  try {
    const r = await fetch(API + '/api/remote-config/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const j = await r.json();
    if (j.success) {
      btn.textContent = '✅ Saved!';
      setTimeout(() => { btn.textContent = '💾 Save Settings'; btn.disabled = false; }, 2000);
      rcLoadStatus();
    } else {
      btn.textContent = '❌ Error: ' + (j.error || 'Unknown');
      setTimeout(() => { btn.textContent = '💾 Save Settings'; btn.disabled = false; }, 3000);
    }
  } catch (e) {
    btn.textContent = '❌ Network error';
    setTimeout(() => { btn.textContent = '💾 Save Settings'; btn.disabled = false; }, 3000);
  }
}

async function rcSync() {
  const btn = document.getElementById('rc-sync-btn');
  const resultEl = document.getElementById('rc-result');
  btn.textContent = '⏳ Syncing from GitHub…';
  btn.disabled = true;
  resultEl.style.display = 'block';
  resultEl.style.borderColor = 'var(--border-secondary)';
  resultEl.textContent = '⏳ Connecting to GitHub…\n';
  try {
    const r = await fetch(API + '/api/remote-config/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const j = await r.json();
    const res = j.result || {};
    let lines = [];
    lines.push(`🕐 Time: ${res.timestamp || new Date().toLocaleString()}`);
    if (res.updated && res.updated.length > 0)
      lines.push(`✅ Updated & Hot-reloaded:\n   ${res.updated.join('\n   ')}`);
    if (res.skipped && res.skipped.length > 0)
      lines.push(`⏭️  Skipped (URL not set):\n   ${res.skipped.join('\n   ')}`);
    if (res.errors && Object.keys(res.errors).length > 0) {
      lines.push('❌ Errors:');
      for (const [file, err] of Object.entries(res.errors))
        lines.push(`   ${file}: ${err}`);
    }
    if (res.reload_messages && res.reload_messages.length > 0)
      lines.push(`\n♻️ Reload:\n   ${res.reload_messages.join('\n   ')}`);

    resultEl.textContent = lines.join('\n');
    if (j.success) {
      resultEl.style.borderColor = 'var(--success)';
      btn.textContent = '✅ Sync Complete!';
    } else {
      resultEl.style.borderColor = 'var(--danger)';
      btn.textContent = '⚠️ Sync had issues';
    }
    setTimeout(() => { btn.textContent = '🔄 Sync Config from GitHub'; btn.disabled = false; }, 3000);
  } catch (e) {
    resultEl.textContent = '❌ Network error: ' + e.message;
    resultEl.style.borderColor = 'var(--danger)';
    btn.textContent = '❌ Error';
    setTimeout(() => { btn.textContent = '🔄 Sync Config from GitHub'; btn.disabled = false; }, 3000);
  }
}


// ═══════════════════════════════════════════════════════════════════════
// ⚙️ SETTINGS TAB — URLs, Bank Methods, Bank Aliases
// ═══════════════════════════════════════════════════════════════════════

// ── tiny helpers ──────────────────────────────────────────────────────
function _setVal(id, val) { const el = document.getElementById(id); if (el) el.value = val || ''; }
function _getVal(id) { const el = document.getElementById(id); return el ? el.value.trim() : ''; }
function _showMsg(id, text, color, ms) {
  const el = document.getElementById(id);
  if (!el) return;
  el.style.color = color || 'var(--text-tertiary)';
  el.textContent = text;
  if (ms) setTimeout(() => { el.textContent = ''; }, ms);
}
// ── Load agent settings (URLs) ───────────────────────────────────────
async function loadAgentSettings() {
  if (CFG.agentLinks === false) return;
  try {
    const res = await fetch(SETTINGS_API + '/api/agent-settings');
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Failed to load');
    const s = data.settings || {};
    _setVal(LINK_FIELDS.url.id,   s[LINK_FIELDS.url.key]);
    _setVal(LINK_FIELDS.list.id,  s[LINK_FIELDS.list.key]);
    _setVal(LINK_FIELDS.teams.id, s[LINK_FIELDS.teams.key]);
    renderGcNames(s.teams_gc_names || []);
    renderMysticTable(s.mystic_table || {});
    renderWdlistTable(s.wdlist_table || {});
  } catch (e) {
    _showMsg('settings-links-msg', '&#x274C; ' + e.message, 'var(--danger)', 4000);
  }
}

// ── Mystic table columns ──────────────────────────────────────────────
const MT_KEYS = ['table_id', 'ticket', 'website', 'bank', 'amount', 'status', 'notes'];
function renderMysticTable(mt) {
  const card = document.getElementById('agent-mt-card');
  const cur = mt.current;
  if (!cur) { if (card) card.style.display = 'none'; return; }
  const def = mt.defaults || {};
  MT_KEYS.forEach(function (k) {
    const el = document.getElementById('mt-' + k);
    if (!el) return;
    el.value = cur[k] != null ? cur[k] : '';
    el.placeholder = def[k] != null ? String(def[k]) : '';
  });
}

async function _postMysticTable(payload, okMsg) {
  _showMsg('mt-msg', '&#x23F3; Saving...', 'var(--text-tertiary)');
  try {
    const res = await fetch(SETTINGS_API + '/api/agent-settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mystic_table: payload })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Save failed');
    toast('&#x2705; ' + okMsg, 'success');
    _showMsg('mt-msg', '&#x2705; Saved - used on the next scrape', 'var(--success)', 4000);
    await loadAgentSettings();
  } catch (e) {
    toast('&#x274C; ' + e.message, 'error');
    _showMsg('mt-msg', '&#x274C; ' + e.message, 'var(--danger)', 5000);
  }
}

function saveMysticTable() {
  const payload = {};
  for (const k of MT_KEYS) {
    const el = document.getElementById('mt-' + k);
    const v = ((el && el.value) || '').trim().replace(/^#/, '');
    if (!v) continue;                                   // blank = default
    if (k !== 'table_id' && !(/^\d+$/.test(v) && +v >= 1 && +v <= 60)) {
      toast('&#x274C; ' + k + ' must be a column number from 1 to 60', 'error'); return;
    }
    payload[k] = v;
  }
  _postMysticTable(payload, 'Mystic table columns saved');
}

function resetMysticTable() {
  if (!confirm('Reset the Mystic table columns to the original defaults?')) return;
  _postMysticTable({}, 'Mystic table columns reset');
}

// ── WD list table (table id, button ids, column numbers) ──────────────
const WL_TEXT_KEYS = ['table_id', 'search_button_id', 'filter_id'];
const WL_COL_KEYS = ['no', 'ticket', 'website', 'username', 'bank', 'currency', 'wallet',
                     'amount', 'created', 'status', 'processed', 'admin', 'notes', 'remark'];
function renderWdlistTable(wl) {
  const card = document.getElementById('agent-wl-card');
  const cur = wl.current;
  if (!cur) { if (card) card.style.display = 'none'; return; }
  const def = wl.defaults || {};
  const put = function (id, v, d) {
    const el = document.getElementById(id);
    if (!el) return;
    el.value = v != null ? v : '';
    el.placeholder = d != null ? String(d) : '';
  };
  WL_TEXT_KEYS.forEach(function (k) { put('wl-' + k, cur[k], def[k]); });
  put('wl-min_cells', cur.min_cells, def.min_cells);
  WL_COL_KEYS.forEach(function (k) {
    put('wl-col-' + k, (cur.columns || {})[k], (def.columns || {})[k]);
  });
}

async function _postWdlistTable(payload, okMsg) {
  _showMsg('wl-msg', '&#x23F3; Saving...', 'var(--text-tertiary)');
  try {
    const res = await fetch(SETTINGS_API + '/api/agent-settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ wdlist_table: payload })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Save failed');
    toast('&#x2705; ' + okMsg, 'success');
    _showMsg('wl-msg', '&#x2705; Saved - used on the next scrape', 'var(--success)', 4000);
    await loadAgentSettings();
  } catch (e) {
    toast('&#x274C; ' + e.message, 'error');
    _showMsg('wl-msg', '&#x274C; ' + e.message, 'var(--danger)', 5000);
  }
}

function saveWdlistTable() {
  const payload = { columns: {} };
  const num = function (label, v) {
    if (/^\d+$/.test(v) && +v >= 1 && +v <= 80) return true;
    toast('&#x274C; ' + label + ' must be a number from 1 to 80', 'error');
    return false;
  };
  for (const k of WL_TEXT_KEYS) {
    const v = _getVal('wl-' + k).replace(/^#/, '');
    if (!v) continue;                                   // blank = default
    if (!/^[A-Za-z_][A-Za-z0-9_:.-]*$/.test(v)) { toast('&#x274C; ' + k + ' has invalid characters', 'error'); return; }
    payload[k] = v;
  }
  const mc = _getVal('wl-min_cells');
  if (mc) { if (!num('Min. columns per row', mc)) return; payload.min_cells = mc; }
  for (const k of WL_COL_KEYS) {
    const v = _getVal('wl-col-' + k);
    if (!v) continue;
    if (!num(k + ' column', v)) return;
    payload.columns[k] = v;
  }
  _postWdlistTable(payload, 'WD list table saved');
}

function resetWdlistTable() {
  if (!confirm('Reset the WD list table settings to the original defaults?')) return;
  _postWdlistTable({}, 'WD list table reset');
}

// ── Teams GC names (rename a GC when it changes in Teams) ─────────────
function renderGcNames(list) {
  const box = document.getElementById('gc-names-list');
  const card = document.getElementById('agent-gc-card');
  if (!box) return;
  if (!list.length) { if (card) card.style.display = 'none'; return; }
  box.innerHTML = list.map(function (g) {
    const changed = g.current !== g.original;
    return '<div>' +
      '<div style="font-size:11px;font-weight:700;color:var(--text-tertiary);margin-bottom:5px">' +
        escHtml((g.sites || []).join(', ')) +
        (changed ? ' <span style="font-weight:400;color:var(--warning)">(renamed - original: ' + escHtml(g.original) + ')</span>' : '') +
      '</div>' +
      '<input type="text" class="gc-name-input" data-original="' + escHtml(g.original) + '" value="' + escHtml(g.current) + '" ' +
        'style="width:100%;background:var(--bg-elevated);border:1px solid var(--border-primary);border-radius:var(--radius-sm);padding:10px 13px;color:var(--text-primary);font-size:var(--text-sm);font-family:var(--font-mono);box-sizing:border-box">' +
      '</div>';
  }).join('');
}

async function saveGcNames() {
  const renames = {};
  document.querySelectorAll('#gc-names-list .gc-name-input').forEach(function (el) {
    const orig = el.getAttribute('data-original');
    const val = (el.value || '').replace(/\s+/g, ' ').trim();
    if (val && val !== orig) renames[orig] = val;   // blank or unchanged = use the original name
  });
  _showMsg('gc-names-msg', '&#x23F3; Saving...', 'var(--text-tertiary)');
  try {
    const res = await fetch(SETTINGS_API + '/api/agent-settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ teams_gc_renames: renames })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Save failed');
    toast('&#x2705; Teams GC names saved', 'success');
    _showMsg('gc-names-msg', '&#x2705; Saved - active now', 'var(--success)', 4000);
    await loadAgentSettings();
  } catch (e) {
    toast('&#x274C; ' + e.message, 'error');
    _showMsg('gc-names-msg', '&#x274C; ' + e.message, 'var(--danger)', 5000);
  }
}

// ── Save agent settings ──────────────────────────────────────────────
async function saveAgentSettings() {
  const payload = {};

  // Links section
  const mu = _getVal(LINK_FIELDS.url.id);
  const ml = _getVal(LINK_FIELDS.list.id);
  const tu = _getVal(LINK_FIELDS.teams.id);
  if (mu) payload[LINK_FIELDS.url.key]  = mu;
  if (ml) payload[LINK_FIELDS.list.key] = ml;
  if (tu) payload[LINK_FIELDS.teams.key] = tu;

  if (!Object.keys(payload).length) {
    toast('Nothing changed — all fields were blank', 'info');
    return;
  }

  const msgId = 'settings-links-msg';
  _showMsg(msgId, '&#x23F3; Saving...', 'var(--text-tertiary)');

  try {
    const res  = await fetch(SETTINGS_API + '/api/agent-settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Save failed');
    toast('&#x2705; Settings saved!', 'success');
    _showMsg(msgId, '&#x2705; Saved', 'var(--success)', 3000);
    await loadAgentSettings();
  } catch (e) {
    toast('&#x274C; ' + e.message, 'error');
    _showMsg(msgId, '&#x274C; ' + e.message, 'var(--danger)', 5000);
  }
}

// ── Bank Methods ──────────────────────────────────────────────────────
async function settingsLoadMethods() {
  const mpayEl   = document.getElementById('bm-mpay-list');
  const manualEl = document.getElementById('bm-manual-list');
  if (!mpayEl || !manualEl) return;
  mpayEl.innerHTML = manualEl.innerHTML = '<span style="color:var(--text-muted);font-size:12px">Loading...</span>';
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-methods');
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Failed');
    const mpay   = (data.mpay   || []).slice().sort();
    const manual = (data.manual || []).slice().sort();

    function bankChip(name, method) {
      const other = method === 'mpay' ? 'manual' : 'mpay';
      const chipColor = method === 'mpay'
        ? 'var(--success-soft);border:1px solid rgba(52,217,123,.25)'
        : 'var(--warning-soft);border:1px solid rgba(251,191,36,.25)';
      return '<div style="display:flex;align-items:center;justify-content:space-between;background:' + chipColor + ';border-radius:6px;padding:5px 10px;font-size:12px">' +
        '<span style="cursor:pointer;color:var(--text-primary);font-weight:600" title="Click to move to ' + other + '" ' +
          'onclick="bmMoveBank(\'' + name + '\',\'' + other + '\')">' + name + '</span>' +
        '<button onclick="bmRemoveBank(\'' + name + '\')" style="background:none;border:none;color:var(--text-muted);cursor:pointer;font-size:14px;padding:0 0 0 8px;line-height:1" title="Remove">&times;</button>' +
        '</div>';
    }

    mpayEl.innerHTML   = mpay.length   ? mpay.map(n => bankChip(n,'mpay')).join('')   : '<span style="color:var(--text-muted);font-size:12px">None</span>';
    manualEl.innerHTML = manual.length ? manual.map(n => bankChip(n,'manual')).join('') : '<span style="color:var(--text-muted);font-size:12px">None</span>';
  } catch (e) {
    mpayEl.innerHTML = manualEl.innerHTML = '<span style="color:var(--danger);font-size:12px">&#x274C; ' + e.message + '</span>';
  }
}

async function bmAddBank() {
  const bank   = _getVal('bm-new-bank').toLowerCase().trim();
  const method = _getVal('bm-new-method') || 'mpay';
  if (!bank) { toast('Enter a bank name first', 'warning'); return; }
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-methods/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bank, method })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error);
    document.getElementById('bm-new-bank').value = '';
    toast('&#x2705; Added ' + bank + ' as ' + method, 'success');
    settingsLoadMethods();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

async function bmMoveBank(bank, newMethod) {
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-methods/move', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bank, method: newMethod })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error);
    toast(bank + ' moved to ' + newMethod, 'success');
    settingsLoadMethods();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

async function bmRemoveBank(bank) {
  if (!confirm('Remove "' + bank + '" from bank methods?')) return;
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-methods/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bank })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error);
    toast(bank + ' removed', 'success');
    settingsLoadMethods();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

// ── Bank Aliases ──────────────────────────────────────────────────────
const BA_DEFAULTS = [
  ['bcadigi', 'digital'], ['danamon', 'danamon'], ['bca syariah', 'bca syariah'],
  ['bcasyariah', 'bca syariah'], ['bca', 'bca'], ['bni', 'bni'], ['bri', 'bri'],
  ['mandiri', 'mandiri'], ['cimb', 'cimb'], ['permata', 'permata'], ['maybank', 'maybank'],
  ['panin', 'panin'], ['ocbc', 'ocbc'], ['bsi', 'bsi'], ['seabank', 'seabank'],
  ['sumut', 'sumut'], ['btn', 'btn'], ['btpn', 'btpn'], ['jago', 'jago'], ['allo', 'allo'],
  ['superbank', 'spb'], ['spb', 'superbank'], ['line', 'keb hana'], ['bnc', 'neo'],
  ['nobu', 'nobu'], ['jenius', 'smbc'], ['uob', 'uob'], ['kaltimtara', 'kaltimtara'],
  ['dana', 'dana'], ['ovo', 'ovo'], ['gopay', 'gopay'], ['linkaja', 'linkaja'],
  ['shopeepay', 'shopeepay'], ['sakuku', 'sakuku']
];

async function baRestoreDefaults() {
  if (!confirm('Restore the built-in default alias list?\n\nAliases you added that are not in the default set will be removed.')) return;
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-aliases');
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Failed to read current aliases');
    const defaults = new Set(BA_DEFAULTS.map(d => d[0]));
    // Remove anything not in the default set
    for (const find of Object.keys(data.aliases || {})) {
      if (defaults.has(find)) continue;
      await fetch(SETTINGS_API + '/api/bank-aliases/remove', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ find })
      });
    }
    // Re-add in reverse order — the API prepends, so the final file matches the default order
    for (let i = BA_DEFAULTS.length - 1; i >= 0; i--) {
      const [find, replace] = BA_DEFAULTS[i];
      await fetch(SETTINGS_API + '/api/bank-aliases/add', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ find, replace })
      });
    }
    toast('&#x2705; Default aliases restored', 'success');
    settingsLoadAliases();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

async function settingsLoadAliases() {
  const list = document.getElementById('ba-list');
  if (!list) return;
  list.innerHTML = '<span style="color:var(--text-muted);font-size:12px">Loading...</span>';
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-aliases');
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Failed');
    const aliases = data.aliases || {};
    const entries = Object.entries(aliases);
    if (!entries.length) {
      list.innerHTML = '<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;background:var(--warning-soft);border:1px solid rgba(251,191,36,.3);border-radius:8px;padding:12px 14px;font-size:12px">'
        + '<span>No aliases configured — the list file is empty.</span>'
        + '<button class="btn btn-primary" onclick="baRestoreDefaults()" style="padding:6px 14px;font-size:12px;white-space:nowrap">&#x21B9; Restore defaults</button>'
        + '</div>';
      return;
    }
    list.innerHTML = entries.map(function(pair) {
      const find = pair[0], replace = pair[1];
      return '<div style="display:flex;align-items:center;gap:8px;background:var(--bg-elevated);border:1px solid var(--border-secondary);border-radius:6px;padding:7px 11px;font-size:12px">' +
        '<span style="color:var(--text-tertiary);flex:1;font-family:var(--font-mono)">' + find + '</span>' +
        '<span style="color:var(--text-muted);font-size:10px">&#x2192;</span>' +
        '<span style="color:var(--primary);font-weight:700;font-family:var(--font-mono)">' + replace + '</span>' +
        '<button onclick="baRemoveAlias(\'' + find.replace(/'/g, "\\'") + '\')" style="background:none;border:none;color:var(--text-muted);cursor:pointer;font-size:14px;margin-left:6px;padding:0" title="Remove">&times;</button>' +
        '</div>';
    }).join('');
  } catch (e) {
    list.innerHTML = '<span style="color:var(--danger);font-size:12px">&#x274C; ' + e.message + '</span>';
  }
}

async function baAddAlias() {
  const find    = _getVal('ba-new-find');
  const replace = _getVal('ba-new-replace').toLowerCase();
  if (!find || !replace) { toast('Both fields are required', 'warning'); return; }
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-aliases/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ find, replace })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error);
    document.getElementById('ba-new-find').value = '';
    document.getElementById('ba-new-replace').value = '';
    toast('&#x2705; Alias added', 'success');
    settingsLoadAliases();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

async function baRemoveAlias(find) {
  if (!confirm('Remove alias for "' + find + '"?')) return;
  try {
    const res  = await fetch(SETTINGS_API + '/api/bank-aliases/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ find })
    });
    const data = await res.json();
    if (!data.success) throw new Error(data.error);
    toast('Alias removed', 'success');
    settingsLoadAliases();
  } catch (e) { toast('&#x274C; ' + e.message, 'error'); }
}

// ── Load all sections ─────────────────────────────────────────────────
async function settingsLoadAll() {
  await Promise.all([
    loadAgentSettings(),
    settingsLoadDeviceNames(),
    settingsLoadMethods(),
    settingsLoadAliases(),
  ]);
}

// ── Live Scrape Table ─────────────────────────────────────────────────
async function loadScrapeTable() {
  if (CFG.agentR === false) return;
  const tbody   = document.getElementById('scrape-table-body');
  const countEl = document.getElementById('scrape-table-count');
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="8" style="padding:30px;text-align:center;color:var(--text-muted)">Loading...</td></tr>';
  try {
    const res  = await fetch(SETTINGS_API + '/api/wd/stats');
    const data = await res.json();
    if (!data.success) throw new Error(data.error || 'Agent R not available');
    const rows = data.pending || [];
    if (countEl) countEl.textContent = rows.length + ' ticket' + (rows.length !== 1 ? 's' : '');
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" style="padding:40px;text-align:center;color:var(--text-muted)">No pending tickets right now</td></tr>';
      return;
    }
    function fmtAmt(n) {
      var v = Number(String(n || '').replace(/[^0-9]/g, ''));
      return isNaN(v) || v === 0 ? (n || '—') : 'Rp ' + v.toLocaleString('id-ID');
    }
    function ssColor(v) {
      if (!v) return 'var(--text-muted)';
      return { 'VALID': 'var(--success)', 'NO MATCH': 'var(--danger)', 'SS ERROR': 'var(--warning)' }[v] || 'var(--info)';
    }
    tbody.innerHTML = rows.map(function(r, i) {
      var ss    = r.ss_result || r.screenshot_result || '';
      var reply = r.reply || '';
      var ssHtml    = ss    ? '<span style="color:' + ssColor(ss) + ';font-weight:600">' + ss + '</span>' : '<span style="color:var(--text-muted)">—</span>';
      var replyHtml = reply ? '<span style="color:' + (reply==='approved'||reply==='can'?'var(--success)':'var(--text-secondary)') + '">' + reply + '</span>'
                            : '<span style="color:var(--text-muted)">Waiting...</span>';
      return '<tr style="border-bottom:1px solid var(--border-secondary);' + (i%2 ? 'background:rgba(255,255,255,.018)' : '') + '">' +
        '<td style="padding:8px 12px;color:var(--text-muted);font-size:11px">' + (i+1) + '</td>' +
        '<td style="padding:8px 12px;font-family:var(--font-mono);font-size:11px;color:var(--text-tertiary)">' + (r.ticket_id||'—') + '</td>' +
        '<td style="padding:8px 12px;font-size:12px;color:var(--text-secondary)">' + (r.website||'—') + '</td>' +
        '<td style="padding:8px 12px;font-weight:700;color:var(--text-primary)">' + (r.username||'—') + '</td>' +
        '<td style="padding:8px 12px;text-align:right;font-weight:700;color:var(--success)">' + fmtAmt(r.amount||r.amount_text) + '</td>' +
        '<td style="padding:8px 12px;font-size:12px;color:var(--text-secondary)">' + (r.bank||r.bank_str||'—') + '</td>' +
        '<td style="padding:8px 12px">' + ssHtml + '</td>' +
        '<td style="padding:8px 12px">' + replyHtml + '</td>' +
        '</tr>';
    }).join('');
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="8" style="padding:30px;text-align:center;color:var(--danger)">&#x274C; ' + e.message + '</td></tr>';
    if (countEl) countEl.textContent = 'error';
  }
}

// ── Auto-load when tab opened ─────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function() {
  var nav = document.querySelector('[data-tab="settings"]');
  if (nav) {
    nav.addEventListener('click', function() {
      setTimeout(settingsLoadAll, 80);
    });
  }
});


// ── Device names (shared phone_ips.json) ─────────────────────────────────────
let _dnScanList = [];

async function settingsLoadDeviceNames() {
  if (!CFG.deviceNames) return;
  try {
    const res = await fetch('/api/device_names', { cache: 'no-store' });
    const j = await res.json().catch(() => ({}));
    if (!j.success) return;
    const names = j.names || {};
    const ips = j.ips || {};
    const grid = document.getElementById('devname-grid');
    if (!grid) return;
    const keys = Object.keys(names).length ? Object.keys(names)
      : ['Device1', 'Device2', 'Device3', 'Device4', 'Device5', 'Device6'];
    grid.innerHTML = keys.map(dn => '<div class="dn-row" data-dev="' + escHtml(dn) + '" data-ip="' + escHtml(ips[dn] || '') + '"'
      + ' style="background:var(--bg-elevated);border:1px solid var(--border-secondary);border-radius:12px;padding:13px 15px;display:flex;flex-direction:column;gap:8px">'
      + '<div style="font-size:11px;font-weight:800;letter-spacing:.6px;color:var(--primary)">' + escHtml(dn) + '</div>'
      + '<div style="display:flex;flex-direction:column;gap:4px">'
      + '<label style="font-size:10px;color:var(--text-tertiary);text-transform:uppercase;font-weight:700">Phone (IP / ADB id)</label>'
      + '<input type="text" class="dn-ip" data-dev="' + escHtml(dn) + '" value="' + escHtml(ips[dn] || '') + '" placeholder="192.168.1.10 or the ADB id"'
      + ' style="width:100%;background:var(--bg-secondary);border:1px solid var(--border-primary);border-radius:8px;padding:8px 11px;color:var(--text-primary);font-size:12px;font-family:var(--font-mono);box-sizing:border-box"'
      + ' onfocus="this.style.borderColor=\'var(--border-focus)\'" onblur="this.style.borderColor=\'var(--border-primary)\'">'
      + '</div>'
      + '<div style="display:flex;flex-direction:column;gap:4px">'
      + '<label style="font-size:10px;color:var(--text-tertiary);text-transform:uppercase;font-weight:700">Name</label>'
      + '<input type="text" class="dn-name" data-dev="' + escHtml(dn) + '" maxlength="40" value="' + escHtml(names[dn] || '') + '" placeholder="e.g. Yusuf"'
      + ' style="width:100%;background:var(--bg-secondary);border:1px solid var(--border-primary);border-radius:8px;padding:8px 11px;color:var(--text-primary);font-size:12px;font-family:var(--font-sans);box-sizing:border-box"'
      + ' onfocus="this.style.borderColor=\'var(--border-focus)\'" onblur="this.style.borderColor=\'var(--border-primary)\'">'
      + '</div></div>').join('');
  } catch (e) { /* keep the panel usable */ }
}

async function settingsScanDevices() {
  const box = document.getElementById('devname-scan-list');
  if (!box) return;
  box.innerHTML = '<span style="font-size:12px;color:var(--text-tertiary)">Scanning\u2026</span>';
  try {
    const res = await fetch(API + '/api/devices/find', { method: 'POST' });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Scan failed');
    _dnScanList = j.devices || [];
    if (!_dnScanList.length) {
      box.innerHTML = '<span style="font-size:12px;color:var(--warning)">No devices found — plug the phone in and enable USB debugging.</span>';
      return;
    }
    box.innerHTML = _dnScanList.map((d, i) =>
      '<span class="adb-device-id' + (d.matched ? ' matched' : '') + '" onclick="settingsPickDevice(' + i + ')"'
      + ' title="Click to put this phone in its slot, then type its name">'
      + '<b>' + escHtml(d.name || 'Unnamed phone') + '</b>'
      + (d.slot ? '<span class="adb-device-slot">' + escHtml(d.slot) + '</span>' : '')
      + '<span class="adb-device-serial">' + escHtml(d.id) + '</span></span>').join('');
  } catch (e) {
    box.innerHTML = '<span style="font-size:12px;color:var(--danger)">' + escHtml(e.message) + '</span>';
  }
}

function settingsPickDevice(i) {
  const d = _dnScanList[i];
  if (!d) return;
  const rows = Array.from(document.querySelectorAll('#devname-grid .dn-row'));
  if (!rows.length) return;
  let target = null;
  rows.forEach(r => { if (!target && r.dataset.ip === d.id) target = r; });        // this phone's slot
  if (!target) rows.forEach(r => { if (!target && !r.dataset.ip) target = r; });    // first free slot
  if (!target) target = rows[0];
  const ipEl = target.querySelector('.dn-ip');
  if (ipEl) ipEl.value = d.id;
  target.dataset.ip = d.id;
  target.style.borderColor = 'var(--success)';
  setTimeout(() => { target.style.borderColor = ''; }, 1400);
  const nameEl = target.querySelector('.dn-name');
  if (nameEl) { nameEl.focus(); nameEl.select(); }
  toast('📱 ' + (d.name || d.id) + ' \u2192 ' + target.dataset.dev + ' — type the name and press Save', 'info');
}

async function settingsSaveDeviceNames() {
  const payload = {};
  document.querySelectorAll('#devname-grid .dn-row').forEach(row => {
    const dn = row.dataset.dev;
    const ip = ((row.querySelector('.dn-ip') || {}).value || '').trim();
    const nm = ((row.querySelector('.dn-name') || {}).value || '').trim();
    payload[dn] = { ip: ip, name: nm };
  });
  const msgId = 'settings-names-msg';
  _showMsg(msgId, '&#x23F3; Saving...', 'var(--text-tertiary)');
  try {
    const res = await fetch('/api/device_names', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    const j = await res.json().catch(() => ({}));
    if (!j.success) throw new Error(j.error || 'Save failed');
    toast('&#x2705; Device names saved', 'success');
    _showMsg(msgId, '&#x2705; Saved', 'var(--success)', 3000);
    await settingsLoadDeviceNames();
  } catch (e) {
    toast('&#x274C; ' + e.message, 'error');
    _showMsg(msgId, '&#x274C; ' + e.message, 'var(--danger)', 5000);
  }
}
// ═══════════════════════════════════════════════════════════
// NO-REMARK TICKETS TRACKING
// ═══════════════════════════════════════════════════════════
let noRemarkTickets = [];
let noRemarkExpanded = false;
let _noRemarkDismissed = new Set();
let _noRemarkPopupQueue = [];
try { _noRemarkDismissed = new Set(JSON.parse(localStorage.getItem('no_remark_dismissed') || '[]')); } catch (e) { _noRemarkDismissed = new Set(); }
try { _noRemarkPopupQueue = JSON.parse(localStorage.getItem('no_remark_popup_queue') || '[]') || []; } catch (e) { _noRemarkPopupQueue = []; }

function _saveNoRemarkDismissed() {
  try { localStorage.setItem('no_remark_dismissed', JSON.stringify(Array.from(_noRemarkDismissed))); } catch (e) {}
}
function _saveNoRemarkPopupQueue() {
  try { localStorage.setItem('no_remark_popup_queue', JSON.stringify(_noRemarkPopupQueue.slice(0, 50))); } catch (e) {}
}

async function loadNoRemarkTickets() {
  try {
    const res = await fetch(API + '/api/wd-agent/no-remark-tickets');
    const j = await res.json();
    if (j.success) {
      noRemarkTickets = j.tickets || [];
      const activeIds = new Set(noRemarkTickets.map(t => t.ticket_id));
      noRemarkTickets.forEach(t => {
        if (!t.ticket_id || _noRemarkDismissed.has(t.ticket_id)) return;
        if (!_noRemarkPopupQueue.find(x => x.ticket_id === t.ticket_id)) {
          _noRemarkPopupQueue.push({ ticket_id: t.ticket_id, username: t.username || '', amount: t.amount || '', status: t.status || '', detected_at: t.detected_at || '' });
        }
      });
      _noRemarkPopupQueue = _noRemarkPopupQueue.filter(x => activeIds.has(x.ticket_id) && !_noRemarkDismissed.has(x.ticket_id));
      _saveNoRemarkPopupQueue();
      _noRemarkDismissed = new Set(Array.from(_noRemarkDismissed).filter(id => activeIds.has(id)));
      _saveNoRemarkDismissed();
      updateNoRemarkUI();
      maybeShowNoRemarkPopup();
      return noRemarkTickets;
    }
  } catch (e) {
    console.error('Failed to load no-remark tickets:', e);
  }
  return [];
}

function updateNoRemarkUI() {
  const countBadge = document.getElementById('no-remark-count');
  const card = document.getElementById('no-remark-card');
  const tableBody = document.getElementById('no-remark-table-body');
  const count = noRemarkTickets.length;

  if (countBadge) {
    countBadge.textContent = count;
    countBadge.style.display = count > 0 ? 'inline-block' : 'none';
  }
  if (card) card.style.display = count > 0 ? 'block' : 'none';
  if (tableBody && noRemarkExpanded) {
    if (count === 0) {
      tableBody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:20px;color:var(--text-tertiary)">No tickets with missing remarks</td></tr>';
    } else {
      tableBody.innerHTML = noRemarkTickets.map((t, i) => {
        const statusClass = (t.status || '').toLowerCase() === 'rejected' ? 'danger' : 'success';
        const statusBadge = `<span class="badge badge-${statusClass}">${escHtml(t.status || 'Unknown')}</span>`;
        return `<tr>
          <td style="color:var(--text-tertiary);font-weight:600">${i + 1}</td>
          <td style="font-size:var(--text-xs);font-family:var(--font-mono)">${escHtml(t.ticket_id || '')}</td>
          <td>${escHtml(t.username || '')}</td>
          <td style="color:var(--success);font-weight:700">${escHtml(t.amount || '')}</td>
          <td style="font-size:var(--text-xs)">${escHtml(t.bank || '')}</td>
          <td>${statusBadge}</td>
          <td style="font-size:var(--text-xs);color:var(--text-tertiary)">${escHtml(t.detected_at || '')}</td>
          <td><button class="btn btn-sm btn-primary" onclick="showRemarkModal('${escHtml(t.ticket_id || '')}', '${escHtml(t.username || '')}')"><i class="fas fa-check"></i> Mark Handled</button></td>
        </tr>`;
      }).join('');
    }
  }
  renderNoRemarkDashboard();
}

function renderNoRemarkDashboard() {
  const body = document.getElementById('no-remark-dashboard-body');
  const count = document.getElementById('no-remark-dashboard-count');
  if (count) count.textContent = noRemarkTickets.length;
  if (!body) return;
  if (!noRemarkTickets.length) {
    body.innerHTML = '<tr><td colspan="3" style="text-align:center;padding:14px;color:var(--text-tertiary);font-size:12px">No active no-remark tickets</td></tr>';
    return;
  }
  body.innerHTML = noRemarkTickets.map((t) => {
    const raw = (t.ticket_id || '').includes(':') ? (t.ticket_id || '').split(':').pop() : (t.ticket_id || '');
    return `<tr>
      <td style="font-size:var(--text-xs);font-family:var(--font-mono)">${escHtml(raw)}</td>
      <td>${escHtml(t.username || '')}</td>
      <td style="text-align:right"><button class="btn btn-sm btn-danger" style="padding:2px 8px;font-size:11px" onclick="removeNoRemarkTicket('${escHtml(t.ticket_id || '')}')">Remove</button></td>
    </tr>`;
  }).join('');
}

function toggleNoRemarkList() {
  noRemarkExpanded = !noRemarkExpanded;
  const tbody = document.getElementById('no-remark-table-body');
  const icon = document.getElementById('no-remark-toggle-icon');
  
  if (tbody) {
    tbody.style.display = noRemarkExpanded ? 'table-row-group' : 'none';
  }
  
  if (icon) {
    icon.className = noRemarkExpanded ? 'fas fa-chevron-up' : 'fas fa-chevron-down';
  }
  
  if (noRemarkExpanded) {
    updateNoRemarkUI();
  }
}

function showRemarkModal(ticketId, username) {
  const modal = document.getElementById('remark-modal');
  const overlay = document.getElementById('remark-modal-overlay');
  const ticketIdEl = document.getElementById('remark-ticket-id');
  const usernameEl = document.getElementById('remark-username');
  const remarkInput = document.getElementById('remark-input');
  
  if (ticketIdEl) ticketIdEl.textContent = ticketId;
  if (usernameEl) usernameEl.textContent = username;
  if (remarkInput) remarkInput.value = '';
  
  if (modal) modal.style.display = 'block';
  if (overlay) overlay.style.display = 'block';
  
  // Store ticket ID for save function
  window._currentRemarkTicketId = ticketId;
  
  // Focus input
  setTimeout(() => { if (remarkInput) remarkInput.focus(); }, 100);
}

function closeRemarkModal() {
  const modal = document.getElementById('remark-modal');
  const overlay = document.getElementById('remark-modal-overlay');
  
  if (modal) modal.style.display = 'none';
  if (overlay) overlay.style.display = 'none';
  
  window._currentRemarkTicketId = null;
}

function maybeShowNoRemarkPopup() {
  const pending = _noRemarkPopupQueue.filter(t => !_noRemarkDismissed.has(t.ticket_id));
  if (!pending.length) {
    closeNoRemarkPopup();
    return;
  }
  const t = pending[0];
  window._currentNoRemarkPopupTicketId = t.ticket_id;
  const modal = document.getElementById('no-remark-popup');
  const overlay = document.getElementById('no-remark-popup-overlay');
  const count = document.getElementById('no-remark-popup-count');
  const ticket = document.getElementById('no-remark-popup-ticket');
  const username = document.getElementById('no-remark-popup-username');
  const amount = document.getElementById('no-remark-popup-amount');
  const status = document.getElementById('no-remark-popup-status');
  const detected = document.getElementById('no-remark-popup-detected');
  if (count) count.textContent = pending.length;
  if (ticket) ticket.textContent = t.ticket_id || '-';
  if (username) username.textContent = t.username || '-';
  if (amount) amount.textContent = t.amount || '-';
  if (status) status.textContent = t.status || '-';
  if (detected) detected.textContent = t.detected_at || '-';
  const msg = document.getElementById('no-remark-popup-msg');
  if (msg) msg.textContent = 'Approved ticket has no remark. Dismiss manually, or it will disappear when remark is added.';
  if (overlay) overlay.style.display = 'block';
  if (modal) modal.style.display = 'block';
}

function closeNoRemarkPopup() {
  const modal = document.getElementById('no-remark-popup');
  const overlay = document.getElementById('no-remark-popup-overlay');
  if (modal) modal.style.display = 'none';
  if (overlay) overlay.style.display = 'none';
  window._currentNoRemarkPopupTicketId = null;
}

function dismissNoRemarkPopup() {
  if (window._currentNoRemarkPopupTicketId) {
    _noRemarkDismissed.add(window._currentNoRemarkPopupTicketId);
    _noRemarkPopupQueue = _noRemarkPopupQueue.filter(x => x.ticket_id !== window._currentNoRemarkPopupTicketId);
    _saveNoRemarkDismissed();
    _saveNoRemarkPopupQueue();
  }
  maybeShowNoRemarkPopup();
}

async function removeNoRemarkTicket(ticketId) {
  if (!ticketId) return;
  try {
    const res = await fetch(API + '/api/wd-agent/mark-handled', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket_id: ticketId, note: 'manual remove' })
    });
    const j = await res.json();
    if (j.success) {
      _noRemarkDismissed.add(ticketId);
      _noRemarkPopupQueue = _noRemarkPopupQueue.filter(x => x.ticket_id !== ticketId);
      _saveNoRemarkDismissed();
      _saveNoRemarkPopupQueue();
      await loadNoRemarkTickets();
    } else {
      toast('❌ ' + (j.error || 'Failed to remove'), 'error');
    }
  } catch (e) { toast('❌ ' + e.message, 'error'); }
}

function openNoRemarkFromPopup() {
  closeNoRemarkPopup();
  switchTab('wd');
  noRemarkExpanded = true;
  const tbody = document.getElementById('no-remark-table-body');
  const icon = document.getElementById('no-remark-toggle-icon');
  if (tbody) tbody.style.display = 'table-row-group';
  if (icon) icon.className = 'fas fa-chevron-up';
  updateNoRemarkUI();
  const card = document.getElementById('no-remark-card');
  if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function saveRemark() {
  const ticketId = window._currentRemarkTicketId;
  const remarkInput = document.getElementById('remark-input');
  const note = remarkInput ? remarkInput.value.trim() : '';
  
  if (!ticketId) {
    toast('❌ Ticket ID not found', 'error');
    return;
  }
  
  try {
    const res = await fetch(API + '/api/wd-agent/mark-handled', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket_id: ticketId, note })
    });
    
    const j = await res.json();
    if (j.success) {
      toast('✅ Ticket marked as handled', 'success');
      closeRemarkModal();
      await loadNoRemarkTickets();
    } else {
      toast('❌ ' + (j.error || 'Failed to mark ticket as handled'), 'error');
    }
  } catch (e) {
    toast('❌ ' + e.message, 'error');
  }
}

async function clearAllNoRemarkTickets() {
  if (!confirm('Clear all no-remark tickets from tracking?')) return;
  
  try {
    const res = await fetch(API + '/api/wd-agent/clear-no-remark', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' }
    });
    
    const j = await res.json();
    if (j.success) {
      toast('✅ All no-remark tickets cleared', 'success');
      await loadNoRemarkTickets();
    } else {
      toast('❌ ' + (j.error || 'Failed to clear'), 'error');
    }
  } catch (e) {
    toast('❌ ' + e.message, 'error');
  }
}

// Auto-refresh no-remark tickets (poll so popup appears on any tab)
setInterval(() => { loadNoRemarkTickets(); }, 10000);

// Load no-remark tickets when WD agent tab is opened
document.addEventListener('DOMContentLoaded', () => {
  const wdTabBtn = document.querySelector('[data-tab="wd"]');
  if (wdTabBtn) {
    wdTabBtn.addEventListener('click', () => {
      setTimeout(() => loadNoRemarkTickets(), 500);
    });
  }
  setTimeout(() => loadNoRemarkTickets(), 1500);
});