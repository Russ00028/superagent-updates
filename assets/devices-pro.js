/* devices-pro.js — redesigned Devices tab. Replaces devices-compact.js.
   Load ONCE per page, right after assets/panel.js (index.html and sepuh.html).
   - Keeps every existing id, so panel.js load/save keeps working untouched.
   - Cards collapse; the header shows IP + enabled banks at a glance.
   - Unsaved edits (incl. password / PIN) survive refresh until you press Save. */
(function () {
  'use strict';
  if (window.__devPro || window.__devCompact) return;
  window.__devPro = window.__devCompact = true;

  var BANKS = ['BCA', 'BNI', 'BRI', 'MDR', 'DNM'];

  /* ═════════════ 1. STYLE ═════════════ */
  var css = `
#tab-devices .devices-scroll{padding:20px var(--container-padding,24px) 32px!important}

/* page header */
#tab-devices .devices-header{padding:16px 20px!important;margin-bottom:12px!important;border-radius:14px!important;
  border:1px solid var(--border-secondary)!important;background:var(--bg-secondary)!important;box-shadow:none!important}
#tab-devices .devices-header-icon{width:40px!important;height:40px!important;font-size:19px!important;border-radius:11px!important}
#tab-devices .devices-header-text h2{font-size:18px!important;margin:0 0 2px!important;letter-spacing:-.01em}
#tab-devices .devices-header-text p{font-size:13px!important;margin:0!important;color:var(--text-tertiary)}
#tab-devices .devices-header-actions .btn{padding:8px 16px!important;min-height:0!important;font-size:13px!important}
.dp-stats{display:inline-flex;gap:10px;margin-top:6px;font-size:12px;color:var(--text-tertiary)}
.dp-stats b{color:var(--text-primary);font-weight:700}
.dp-stats .on b{color:var(--success)}

/* sticky toolbar */
.dp-toolbar{position:sticky;top:0;z-index:6;display:flex;flex-wrap:wrap;align-items:center;gap:8px;
  padding:8px 0 12px;margin-bottom:4px;background:linear-gradient(var(--bg-primary) 75%,transparent)}
.dp-seg{display:inline-flex;border:1px solid var(--border-secondary);border-radius:10px;overflow:hidden;background:var(--bg-secondary)}
.dp-seg button,.dp-tool{appearance:none;border:0;background:transparent;color:var(--text-secondary);font:600 12px/1 var(--font-sans);
  padding:9px 12px;cursor:pointer;display:inline-flex;align-items:center;gap:7px;transition:background .15s,color .15s}
.dp-seg button+button{border-left:1px solid var(--border-secondary)}
.dp-tool{border:1px solid var(--border-secondary);border-radius:10px;background:var(--bg-secondary)}
.dp-seg button:hover,.dp-tool:hover{background:var(--bg-hover,rgba(127,127,127,.12));color:var(--text-primary)}
.dp-tool[aria-pressed="true"]{background:var(--primary-soft);color:var(--primary);border-color:var(--primary)}
.dp-seg button:focus-visible,.dp-tool:focus-visible,.dp-save:focus-visible,.dp-discard:focus-visible,
.dp-head:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.dp-spacer{flex:1}
.dp-dirty{display:none;align-items:center;gap:10px;padding:5px 6px 5px 14px;border-radius:99px;
  background:var(--warning-soft,rgba(251,191,36,.15));color:var(--warning,#fbbf24);font-size:12px;font-weight:700}
.dp-dirty.on{display:inline-flex}
.dp-dirty i{width:7px;height:7px;border-radius:50%;background:currentColor}
.dp-discard,.dp-save{appearance:none;border:0;border-radius:99px;padding:7px 14px;font:700 12px/1 var(--font-sans);cursor:pointer}
.dp-discard{background:transparent;color:var(--text-secondary)}
.dp-discard:hover{color:var(--text-primary)}
.dp-save{background:var(--success);color:var(--text-inverse,#07120c)}
.dp-save:hover{filter:brightness(1.08)}

/* grid + cards */
#devices-grid{grid-template-columns:repeat(auto-fill,minmax(min(100%,660px),1fr))!important;gap:14px!important;margin-bottom:18px!important;align-items:start}
#devices-grid .device-card{position:relative;border-radius:14px!important;box-shadow:none!important;overflow:hidden;
  border:1px solid var(--border-secondary)!important;background:var(--bg-secondary)!important;transform:none!important}
#devices-grid .device-card::before{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:var(--border-primary);transition:background .2s}
#devices-grid .device-card.online::before{background:var(--success)}
#devices-grid .device-card.primary-device.offline::before{background:var(--primary)}

.dp-head{display:flex!important;align-items:center;gap:12px;padding:12px 16px 12px 18px!important;cursor:pointer;user-select:none;
  background:transparent!important;border:0!important}
.dp-head .device-card-header-left{flex:1;min-width:0;display:flex;align-items:center;gap:12px!important}
.dp-chev{flex:none;width:22px;height:22px;border-radius:7px;display:grid;place-items:center;color:var(--text-tertiary);transition:background .15s}
.dp-head:hover .dp-chev{background:var(--bg-hover,rgba(127,127,127,.12));color:var(--text-primary)}
.dp-chev::before{content:"";width:6px;height:6px;border:solid currentColor;border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);transition:transform .2s}
.device-card[data-collapsed="1"] .dp-chev::before{transform:translateX(-1px) rotate(-45deg)}
#devices-grid .device-icon{width:32px!important;height:32px!important;font-size:16px!important;border-radius:9px!important;flex:none}
#devices-grid .device-name{font-size:14px!important;margin:0!important;line-height:1.25;white-space:nowrap}
#devices-grid .device-subtitle{font-size:11px!important;letter-spacing:0!important;text-transform:none!important;color:var(--text-tertiary)}
.dp-sum{display:flex;flex-wrap:wrap;align-items:center;gap:5px;margin-left:auto;justify-content:flex-end;min-width:0}
.dp-ip{font:600 12px/1 var(--font-mono);color:var(--text-secondary);padding:5px 8px;border-radius:7px;background:var(--bg-tertiary);margin-right:4px}
.dp-ip.none{color:var(--text-muted);font-weight:500}
.dp-sum .bk-badge{min-width:0!important;padding:4px 7px!important;font-size:10px!important;border-radius:6px!important;letter-spacing:.4px!important}
.dp-none{font-size:12px;color:var(--text-muted)}
.dp-edited{font-size:10px;font-weight:700;padding:3px 8px;border-radius:99px;background:var(--warning-soft,rgba(251,191,36,.15));color:var(--warning,#fbbf24)}
#devices-grid .device-status{padding:4px 10px!important;font-size:11px!important;flex:none}

#devices-grid .device-body{padding:4px 16px 16px 18px!important;border-top:1px solid var(--border-secondary)}
.device-card[data-collapsed="1"] .device-body{display:none!important}
.device-card:not([data-collapsed="1"]) .device-body{animation:dpOpen .18s ease-out}
@keyframes dpOpen{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:none}}
@media(prefers-reduced-motion:reduce){.device-card .device-body{animation:none!important}.dp-chev::before{transition:none}}
#devices-grid .device-section{margin:12px 0 0!important}
#devices-grid .device-section-title{display:none!important}
#devices-grid .device-ip-wrapper{padding:0!important;gap:0!important;border:1px solid var(--border-secondary);border-radius:10px;overflow:hidden;background:var(--bg-tertiary)}
#devices-grid .device-ip-label{padding:0 12px!important;font-size:11px!important;display:flex;align-items:center;color:var(--text-tertiary);border-right:1px solid var(--border-secondary)}
#devices-grid .device-ip-wrapper input{flex:1;border:0!important;background:transparent!important;padding:9px 12px!important;min-height:0!important;
  font:500 13px var(--font-mono)!important;box-shadow:none!important}

/* bank table */
#devices-grid .device-banks{overflow-x:auto;border:1px solid var(--border-secondary);border-radius:10px;background:var(--bg-tertiary)}
#devices-grid .device-banks-header,#devices-grid .device-banks-row{display:grid!important;align-items:center;
  grid-template-columns:54px minmax(220px,2.2fr) 42px 42px 42px minmax(210px,1.7fr)!important;gap:10px!important;padding:9px 12px!important;min-width:640px;border-radius:0!important;margin:0!important}
#devices-grid .device-card:not(#device-card-1) .device-banks-header,
#devices-grid .device-card:not(#device-card-1) .device-banks-row{grid-template-columns:54px minmax(220px,2.2fr) 42px 42px 42px 42px minmax(210px,1.7fr)!important;min-width:690px}
#devices-grid .device-banks-header{font-size:11px!important;font-weight:600!important;letter-spacing:0!important;text-transform:none!important;
  color:var(--text-tertiary)!important;background:transparent!important;border-bottom:1px solid var(--border-secondary)}
#devices-grid .device-banks-header>div:nth-child(n+3):not(:last-child){text-align:center}
#devices-grid .device-banks-row{background:transparent!important;border:0!important;border-bottom:1px solid var(--border-secondary)!important;transition:opacity .15s}
#devices-grid .device-banks-row:last-child{border-bottom:0!important}
#devices-grid .device-banks-row:has(input[id$="-en"]:not(:checked)){opacity:.5}
#devices-grid .device-banks-row:has(input[id$="-en"]:not(:checked)):hover,
#devices-grid .device-banks-row:has(input[id$="-en"]:not(:checked)):focus-within{opacity:1}
#devices-grid.dp-hide-off .device-banks-row:has(input[id$="-en"]:not(:checked)){display:none!important}
#devices-grid .bank-name::before{display:none!important}
#devices-grid .bk-badge{min-width:48px!important;padding:5px 0!important;font-size:11px!important}

#devices-grid .bank-name-stack{display:grid!important;grid-template-columns:1fr 1fr;gap:6px;min-width:0}
#devices-grid .bank-name-input{min-width:0}
#devices-grid .bank-name-stack input,#devices-grid .bank-name-input input{width:100%;height:32px!important;min-height:0!important;font-size:12px!important;padding:0 10px!important;border-radius:8px!important;box-sizing:border-box}
#devices-grid .bank-name-stack .bank-name-input input{padding-left:28px!important}
#devices-grid .bank-name-input{min-width:0;width:100%}

#devices-grid .device-creds{display:grid!important;grid-template-columns:1fr 1fr;gap:6px!important;position:relative}
#devices-grid .bank-password{width:100%;box-sizing:border-box;height:32px!important;min-height:0!important;padding:0 28px 0 10px!important;font-size:12px!important;border-radius:8px!important}
#devices-grid .password-toggle{right:4px!important;width:24px!important;height:24px!important}
#devices-grid .password-toggle svg{width:14px!important;height:14px!important}
#devices-grid .cred-set{grid-column:1/-1;min-height:0!important;font-size:10px!important;font-weight:600;line-height:1}
#devices-grid .cred-set:empty{display:none}

#devices-grid .toggle-switch{width:34px!important;height:19px!important}
#devices-grid .toggle-slider{border-radius:19px!important}
#devices-grid .toggle-slider::before{height:13px!important;width:13px!important;left:3px!important;bottom:3px!important}
#devices-grid .toggle-switch input:checked+.toggle-slider::before{transform:translateX(15px)!important}

/* chips (own colours, so pages without .bk-badge CSS still look right) */
.dp-sum .bk-badge{display:inline-flex;align-items:center;justify-content:center;color:#fff;background:#64748b;font-weight:800}
.dp-sum .bk-BCA{background:linear-gradient(135deg,#2563eb,#3b82f6)}
.dp-sum .bk-BNI{background:linear-gradient(135deg,#ea580c,#fb923c)}
.dp-sum .bk-BRI{background:linear-gradient(135deg,#0369a1,#0ea5e9)}
.dp-sum .bk-MDR{background:linear-gradient(135deg,#d97706,#fbbf24);color:#1f1300}
.dp-sum .bk-DNM{background:linear-gradient(135deg,#0e7490,#22d3ee);color:#03252b}
#devices-grid .device-ip-wrapper:not(:last-child){margin-bottom:8px!important}

/* lite layout: rows with only bank | 3 toggles | password (markisa) */
#devices-grid.dp-lite .device-banks-header,#devices-grid.dp-lite .device-banks-row,
#devices-grid.dp-lite .device-card:not(#device-card-1) .device-banks-header,
#devices-grid.dp-lite .device-card:not(#device-card-1) .device-banks-row{
  grid-template-columns:64px 52px 52px 52px minmax(170px,1fr)!important;min-width:460px}
#devices-grid.dp-lite .device-banks-header>div:nth-child(n+2):not(:last-child){text-align:center}
#devices-grid.dp-lite .bank-name{font-size:13px!important;font-weight:800!important;color:var(--text-primary)}
#devices-grid.dp-lite .bank-password{width:100%;box-sizing:border-box}
#devices-grid.dp-lite .password-wrapper{position:relative}

/* interbank footer */
#tab-devices .interbank-section{padding:16px 20px!important;border-radius:14px!important;box-shadow:none!important;border:1px solid var(--border-secondary)!important}
#tab-devices .interbank-header{margin-bottom:12px!important;gap:12px!important}
#tab-devices .interbank-header-icon{width:34px!important;height:34px!important;font-size:17px!important}
#tab-devices .interbank-header-text h3{font-size:14px!important;margin:0 0 2px!important}
#tab-devices .interbank-header-text p{font-size:12px!important}
#tab-devices .interbank-tags{gap:8px!important}
#tab-devices .interbank-tag{padding:5px 11px!important;font-size:12px!important}

@media(max-width:700px){
  .dp-toolbar{gap:6px}.dp-tool span.t,.dp-seg button span.t{display:none}
  .dp-sum{display:none}
  #devices-grid .device-name{white-space:normal}
}
`;
  var st = document.createElement('style');
  st.id = 'devices-pro-css';
  st.textContent = css;
  document.head.appendChild(st);

  /* ═════════════ 2. DRAFTS ═════════════
     Every edit inside the grid is mirrored into sessionStorage (survives refresh,
     is wiped when the tab closes). Drafts are re-applied every time panel.js
     paints server data into the form, so timing no longer matters. */
  var DKEY = 'devcfg-drafts-v2';
  var drafts = {}, restoring = false;
  try { drafts = JSON.parse(sessionStorage.getItem(DKEY) || '{}') || {}; } catch (e) { drafts = {}; }
  function persist() { try { sessionStorage.setItem(DKEY, JSON.stringify(drafts)); } catch (e) {} }
  function draftCount() { return Object.keys(drafts).length; }
  function cardDrafts(n) {
    var a = 'dev-ip-' + n, a2 = 'dev-name-' + n, b = 'dev' + n + '-';
    return Object.keys(drafts).filter(function (k) { return k === a || k === a2 || k.indexOf(b) === 0; }).length;
  }

  document.addEventListener('input', onEdit, true);
  document.addEventListener('change', onEdit, true);
  function onEdit(e) {
    if (restoring) return;
    var t = e.target;
    if (!t || t.tagName !== 'INPUT' || !t.id || !t.closest || !t.closest('#devices-grid')) return;
    drafts[t.id] = t.type === 'checkbox' ? t.checked : t.value;
    persist();
    var c = t.closest('.device-card'); if (c) refreshCard(c, 'noopen');
    refreshChrome();
  }

  function applyDrafts() {
    var ids = Object.keys(drafts), n = 0;
    if (ids.length) {
      restoring = true;
      ids.forEach(function (id) {
        var el = document.getElementById(id);
        if (!el || el.tagName !== 'INPUT') return;
        if (el.type === 'checkbox') el.checked = !!drafts[id]; else el.value = drafts[id];
        n++;
      });
      restoring = false;
      for (var d = 1; d <= 6; d++) { try { if (cardDrafts(d) && window.deviceIpChanged) window.deviceIpChanged(d); } catch (e) {} }
    }
    return n;
  }
  function clearDrafts() { drafts = {}; persist(); }

  /* a successful save clears drafts BEFORE panel.js repaints the form */
  var _fetch = window.fetch;
  window.fetch = function (u, o) {
    var p = _fetch.apply(this, arguments);
    if (/\/api\/devices\/save/.test(String(u)) && o && String(o.method).toUpperCase() === 'POST') {
      return p.then(function (r) {
        return r.clone().json().then(function (j) { if (j && j.success) clearDrafts(); return r; }, function () { return r; });
      });
    }
    return p;
  };

  /* wrap the paint function so drafts are laid back over server data */
  var told = false;
  function wrapApply() {
    var o = window.applyDeviceConfigToUI;
    if (typeof o !== 'function' || o.__dp) return;
    var w = function () {
      var r = o.apply(this, arguments);
      var n = applyDrafts();
      if (n && !told) { told = true; try { toast('Restored ' + n + ' unsaved edit' + (n === 1 ? '' : 's'), 'info'); } catch (e) {} }
      refreshAll();
      return r;
    };
    w.__dp = true;
    window.applyDeviceConfigToUI = w;
  }
  wrapApply();

  /* standalone pages (macan, qqdewa) paint inside loadDeviceConfig itself */
  function wrapLoad() {
    if (typeof window.applyDeviceConfigToUI === 'function') return;
    var o = window.loadDeviceConfig;
    if (typeof o !== 'function' || o.__dp) return;
    var w = async function () {
      if (arguments[0] === true) clearDrafts();           // explicit Reload = discard drafts
      var r = await o.apply(this, arguments);
      var n = applyDrafts();
      if (n && !told) { told = true; try { toast('Restored ' + n + ' unsaved edit' + (n === 1 ? '' : 's'), 'info'); } catch (e) {} }
      refreshAll();
      return r;
    };
    w.__dp = true;
    window.loadDeviceConfig = w;
  }
  wrapLoad();

  /* ═════════════ 3. CARDS ═════════════ */
  var OPEN_KEY = 'dp-open-v1', openState = {};
  try { openState = JSON.parse(localStorage.getItem(OPEN_KEY) || '{}') || {}; } catch (e) {}
  function saveOpen() { try { localStorage.setItem(OPEN_KEY, JSON.stringify(openState)); } catch (e) {} }
  function num(card) { return +String(card.id).replace('device-card-', ''); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }

  function setCollapsed(card, v) {
    card.setAttribute('data-collapsed', v ? '1' : '0');
    var h = card.querySelector('.dp-head'); if (h) h.setAttribute('aria-expanded', v ? 'false' : 'true');
  }

  function enhance(card) {
    var head = card.querySelector('.device-card-header');
    if (!head || head.classList.contains('dp-head')) return;
    head.classList.add('dp-head');
    head.setAttribute('role', 'button'); head.setAttribute('tabindex', '0');
    var left = head.querySelector('.device-card-header-left');
    var chev = document.createElement('span'); chev.className = 'dp-chev'; chev.setAttribute('aria-hidden', 'true');
    left.insertBefore(chev, left.firstChild);
    var sum = document.createElement('div'); sum.className = 'dp-sum';
    left.appendChild(sum);
    var toggle = function () {
      var c = card.getAttribute('data-collapsed') !== '1';
      setCollapsed(card, c); openState[num(card)] = !c; saveOpen();
    };
    head.addEventListener('click', function (e) { if (!e.target.closest('input,button:not(.dp-head)')) toggle(); });
    head.addEventListener('keydown', function (e) {
      if ((e.key === 'Enter' || e.key === ' ') && e.target === head) { e.preventDefault(); toggle(); }
    });
    setCollapsed(card, false);
    refreshCard(card, true);
  }

  function refreshCard(card, initial) {
    var n = num(card), sum = card.querySelector('.dp-sum');
    if (!sum) return;
    var ip = ((document.getElementById('dev-ip-' + n) || {}).value || '').trim();
    var chips = BANKS.filter(function (b) {
      var el = document.getElementById('dev' + n + '-' + b.toLowerCase() + '-en'); return el && el.checked;
    }).map(function (b) { return '<span class="bk-badge bk-' + b + '">' + b + '</span>'; }).join('');
    var edited = cardDrafts(n) ? '<span class="dp-edited">Edited</span>' : '';
    sum.innerHTML = edited + '<span class="dp-ip' + (ip ? '' : ' none') + '">' + (ip ? esc(ip) : 'No IP') + '</span>' +
      (chips || '<span class="dp-none">No banks</span>');
    if (initial !== 'noopen') {
      var s = openState[n];
      if (s === undefined) setCollapsed(card, !(card.classList.contains('online') || cardDrafts(n) || n === 1));
      else setCollapsed(card, !s);
    }
  }

  function refreshAll() {
    var g = document.getElementById('devices-grid');
    if (g && g.querySelector('.device-banks-row')) g.classList.toggle('dp-lite', !g.querySelector('.bank-name-stack, .bank-name-input'));
    document.querySelectorAll('#devices-grid .device-card').forEach(function (c) { enhance(c); refreshCard(c); });
    refreshChrome();
  }

  /* ═════════════ 4. TOOLBAR ═════════════ */
  var tb, stats, dirty, sw = false, hideOff = false;
  try { hideOff = sessionStorage.getItem('dp-hide-off') === '1'; } catch (e) {}

  function mkBtn(parent, html, fn, id) {
    var b = document.createElement('button'); b.type = 'button'; b.innerHTML = html; b.onclick = fn;
    if (id) b.id = id; parent.appendChild(b); return b;
  }

  function buildToolbar() {
    if (document.getElementById('dp-toolbar')) return;
    var grid = document.getElementById('devices-grid'); if (!grid) return;
    tb = document.createElement('div'); tb.id = 'dp-toolbar'; tb.className = 'dp-toolbar';

    var seg = document.createElement('div'); seg.className = 'dp-seg'; tb.appendChild(seg);
    mkBtn(seg, '<span>▾</span><span class="t">Expand all</span>', function () { allOpen(true); });
    mkBtn(seg, '<span>▸</span><span class="t">Collapse all</span>', function () { allOpen(false); });

    var hide = mkBtn(tb, '<span>🙈</span><span class="t">Hide unused banks</span>', function () {
      hideOff = !hideOff; try { sessionStorage.setItem('dp-hide-off', hideOff ? '1' : '0'); } catch (e) {} paintHide();
    }, 'dp-hide'); hide.className = 'dp-tool';

    var show = mkBtn(tb, '<span>👁</span><span class="t">Show pass / PIN</span>', function () {
      sw = !sw;
      document.querySelectorAll('#devices-grid .bank-password').forEach(function (i) { i.type = sw ? 'text' : 'password'; });
      show.setAttribute('aria-pressed', sw); show.querySelector('.t').textContent = sw ? 'Hide pass / PIN' : 'Show pass / PIN';
    }, 'dp-show'); show.className = 'dp-tool'; show.setAttribute('aria-pressed', 'false');

    var sp = document.createElement('span'); sp.className = 'dp-spacer'; tb.appendChild(sp);

    dirty = document.createElement('div'); dirty.className = 'dp-dirty'; dirty.setAttribute('role', 'status');
    dirty.innerHTML = '<i></i><span id="dp-dirty-t"></span>';
    var dis = mkBtn(dirty, 'Discard', discard); dis.className = 'dp-discard';
    var sv = mkBtn(dirty, 'Save', function () { if (window.saveDeviceConfig) window.saveDeviceConfig(); }); sv.className = 'dp-save';
    tb.appendChild(dirty);

    grid.parentNode.insertBefore(tb, grid);
    paintHide();

    var p = document.querySelector('#tab-devices .devices-header-text p');
    if (p && !document.getElementById('dp-stats')) {
      stats = document.createElement('div'); stats.id = 'dp-stats'; stats.className = 'dp-stats';
      p.parentNode.appendChild(stats);
    }
  }

  function paintHide() {
    var g = document.getElementById('devices-grid'), b = document.getElementById('dp-hide');
    if (g) g.classList.toggle('dp-hide-off', hideOff);
    if (b) { b.setAttribute('aria-pressed', hideOff); b.querySelector('.t').textContent = hideOff ? 'Show all banks' : 'Hide unused banks'; }
  }

  function allOpen(v) {
    document.querySelectorAll('#devices-grid .device-card').forEach(function (c) {
      setCollapsed(c, !v); openState[num(c)] = v;
    });
    saveOpen();
  }

  function discard() {
    if (!confirm('Discard all unsaved changes on this page?')) return;
    clearDrafts();
    try { window.applyDeviceConfigToUI(deviceConfig); } catch (e) { location.reload(); }
  }

  function refreshChrome() {
    var n = draftCount();
    if (dirty) {
      dirty.classList.toggle('on', n > 0);
      var t = document.getElementById('dp-dirty-t');
      if (t) t.textContent = n + ' unsaved change' + (n === 1 ? '' : 's');
    }
    if (stats) {
      var cards = document.querySelectorAll('#devices-grid .device-card'), on = 0;
      cards.forEach(function (c) { if (c.classList.contains('online')) on++; });
      stats.innerHTML = '<span class="on"><b>' + on + '</b> online</span><span><b>' + (cards.length - on) + '</b> offline</span>';
    }
  }

  /* ═════════════ 5. BOOT ═════════════ */
  function boot() {
    wrapApply(); wrapLoad();
    buildToolbar();
    applyDrafts();
    refreshAll();
    var grid = document.getElementById('devices-grid');
    if (grid && window.MutationObserver) {
      new MutationObserver(function () { buildToolbar(); refreshAll(); applyDrafts(); }).observe(grid, { childList: true });
    }
    /* statuses are repainted by panel.js (className reset); keep summary + stats in step */
    if (grid) grid.addEventListener('input', function () { setTimeout(refreshChrome, 0); });
    [400, 1500, 4000].forEach(function (ms) { setTimeout(function () { wrapApply(); wrapLoad(); buildToolbar(); applyDrafts(); refreshAll(); }, ms); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
})();