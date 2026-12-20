/* devices-compact.js — compact Devices tab + keeps unsaved edits across refresh.
   Works with the existing markup/ids (dev-ip-N, devN-bank-name/en/ew/ib/pass/pin/set).
   Include it ONCE per page, after the page's own scripts (after assets/panel.js on index/sepuh). */
(function () {
  'use strict';
  if (window.__devCompact) return;
  window.__devCompact = true;

  /* ───────────── 1. COMPACT STYLE ───────────── */
  var css = `
.devices-scroll{padding:16px var(--container-padding,24px)!important}
.devices-header{padding:12px 18px!important;margin-bottom:14px!important;border-radius:12px!important;gap:12px!important}
.devices-header-content{gap:12px!important}
.devices-header-icon{width:38px!important;height:38px!important;font-size:19px!important;border-radius:10px!important}
.devices-header-text h2{font-size:17px!important;margin:0 0 2px!important}
.devices-header-text p{font-size:12px!important}
.devices-header-actions{gap:8px!important;flex-wrap:wrap}
.devices-header-actions .btn{padding:7px 14px!important;min-height:0!important;font-size:12px!important}
.dc-dirty{display:none;font-size:11px;font-weight:700;padding:3px 10px;border-radius:99px;
  background:var(--warning-soft,rgba(245,158,11,.15));color:var(--warning,#f59e0b);align-self:center}
.dc-dirty.on{display:inline-block}
.dc-on{outline:1px solid var(--primary,#6366f1)}

.devices-grid{grid-template-columns:repeat(auto-fill,minmax(580px,1fr))!important;gap:14px!important;margin-bottom:16px!important}
.device-card{border-radius:12px!important;box-shadow:none!important}
.device-card:hover{transform:none!important}
.device-card-header{padding:9px 14px!important;gap:10px!important}
.device-card-header-left{gap:10px!important}
.device-icon{width:30px!important;height:30px!important;font-size:15px!important;border-radius:8px!important}
.device-name{font-size:14px!important;margin:0!important;line-height:1.2}
.device-subtitle{font-size:10px!important}
.device-status,.device-status-badge{padding:3px 10px!important;font-size:10px!important}
.device-body{padding:10px 14px 12px!important}
.device-section{margin-bottom:8px!important}
.device-section-title{display:none!important}
.device-ip-wrapper{padding:2px!important;gap:6px!important}
.device-ip-label{padding:5px 10px!important;font-size:10px!important}
.device-ip-wrapper input{padding:5px 10px!important;min-height:0!important;font-size:12px!important}

.device-banks{overflow-x:auto}
.device-banks-header,.device-banks-row{
  grid-template-columns:42px minmax(80px,1.1fr) 52px 52px 52px minmax(200px,2.4fr)!important;
  gap:8px!important;padding:6px 10px!important;min-width:520px}
.device-banks-header{font-size:8px!important;letter-spacing:.3px!important;padding:6px 10px!important}
.device-banks-header>div:not(:first-child):not(:nth-child(2)):not(:last-child){text-align:center}
.bank-name{font-size:12px!important;font-weight:700!important}
.bank-name::before{display:none!important}
.bank-name-input input{height:30px!important;font-size:12px!important;padding:0 8px!important;border-radius:8px!important}
.device-banks-row{transition:opacity .15s}
.device-banks-row:has(input[id$="-en"]:not(:checked)){opacity:.55}
.device-banks-row:has(input[id$="-en"]:not(:checked)):hover,
.device-banks-row:has(input[id$="-en"]:not(:checked)):focus-within{opacity:1}
.dc-hide-off .device-banks-row:has(input[id$="-en"]:not(:checked)){display:none!important}

.toggle-switch{width:34px!important;height:18px!important}
.toggle-slider{border-radius:18px!important}
.toggle-slider::before{height:12px!important;width:12px!important;left:3px!important;bottom:3px!important}
.toggle-switch input:checked+.toggle-slider::before{transform:translateX(16px)!important}

.device-creds{display:grid!important;grid-template-columns:1fr 1fr;gap:6px!important}
.cred-set{grid-column:1/-1;min-height:0!important;line-height:1.1;font-size:9px!important}
.cred-set:empty{display:none}
.bank-password{height:30px!important;min-height:0!important;padding:4px 26px 4px 8px!important;font-size:11px!important}
.password-toggle{right:3px!important;width:22px!important;height:22px!important}
.password-toggle svg{width:14px!important;height:14px!important}

.interbank-section{padding:14px 18px!important;border-radius:12px!important}
.interbank-header{margin-bottom:10px!important;gap:12px!important}
.interbank-header-icon{width:34px!important;height:34px!important;font-size:17px!important}
.interbank-header-text h3{font-size:14px!important;margin:0 0 2px!important}
.interbank-header-text p{font-size:12px!important}
.interbank-tag{padding:4px 10px!important;font-size:11px!important}

@media(max-width:700px){.devices-grid{grid-template-columns:minmax(0,1fr)!important}}
`;
  var st = document.createElement('style');
  st.id = 'devices-compact-css';
  st.textContent = css;
  document.head.appendChild(st);

  /* ───────────── 2. DRAFTS (survive refresh until saved) ─────────────
     Stored in sessionStorage: kept on refresh, wiped when the tab closes. */
  var KEY = 'devcfg-drafts-v1';
  var restoring = false;
  var drafts = {};
  try { drafts = JSON.parse(sessionStorage.getItem(KEY) || '{}') || {}; } catch (e) { drafts = {}; }
  function persist() { try { sessionStorage.setItem(KEY, JSON.stringify(drafts)); } catch (e) {} }
  function count() { return Object.keys(drafts).length; }

  function badge() {
    var b = document.getElementById('dc-dirty');
    if (!b) {
      var bar = document.querySelector('.devices-header-actions');
      if (!bar) return null;
      b = document.createElement('span');
      b.id = 'dc-dirty'; b.className = 'dc-dirty';
      bar.insertBefore(b, bar.firstChild);
    }
    return b;
  }
  function paintBadge() {
    var b = badge(); if (!b) return;
    var n = count();
    b.textContent = '● ' + n + ' unsaved change' + (n === 1 ? '' : 's');
    b.classList.toggle('on', n > 0);
  }

  function onEdit(e) {
    if (restoring) return;
    var t = e.target;
    if (!t || !t.id || !t.closest || !t.closest('#devices-grid')) return;
    if (t.tagName !== 'INPUT') return;
    drafts[t.id] = t.type === 'checkbox' ? t.checked : t.value;
    persist(); paintBadge();
  }
  document.addEventListener('input', onEdit, true);
  document.addEventListener('change', onEdit, true);

  function applyDrafts() {
    var ids = Object.keys(drafts);
    if (!ids.length) { paintBadge(); return; }
    restoring = true;
    ids.forEach(function (id) {
      var el = document.getElementById(id);
      if (!el || el.tagName !== 'INPUT') return;
      if (el.type === 'checkbox') el.checked = !!drafts[id];
      else {
        el.value = drafts[id];
        if (/^dev-ip-/.test(id)) { try { el.dispatchEvent(new Event('input')); } catch (e) {} }
      }
    });
    restoring = false;
    paintBadge();
  }

  function clearDrafts() { drafts = {}; persist(); paintBadge(); }

  /* a successful save (POST …/api/devices/save) clears the drafts */
  var _fetch = window.fetch;
  window.fetch = function (u, o) {
    var p = _fetch.apply(this, arguments);
    try {
      if (/\/api\/devices\/save/.test(String(u)) && o && String(o.method).toUpperCase() === 'POST') {
        p.then(function (r) {
          return r.clone().json().then(function (j) { if (j && j.success) clearDrafts(); });
        }).catch(function () {});
      }
    } catch (e) {}
    return p;
  };

  /* re-apply drafts after the config loads; an explicit Reload (force=true) discards them */
  function wrapLoad() {
    var o = window.loadDeviceConfig;
    if (typeof o !== 'function' || o.__dc) return;
    var w = async function () {
      if (arguments[0] === true && !window.__dcSaving) { /* explicit reload */ }
      var r = await o.apply(this, arguments);
      setTimeout(applyDrafts, 0);
      return r;
    };
    w.__dc = true;
    window.loadDeviceConfig = w;
  }
  wrapLoad();

  /* ───────────── 3. EXTRA BUTTONS ───────────── */
  function addButtons() {
    var bar = document.querySelector('.devices-header-actions');
    if (!bar || document.getElementById('dc-show')) return;

    var show = document.createElement('button');
    show.id = 'dc-show'; show.type = 'button'; show.className = 'btn';
    show.innerHTML = '<span>👁</span><span>Show pass/PIN</span>';
    var shown = false;
    show.onclick = function () {
      shown = !shown;
      document.querySelectorAll('#devices-grid .bank-password').forEach(function (i) {
        i.type = shown ? 'text' : 'password';
      });
      show.classList.toggle('dc-on', shown);
      show.lastChild.textContent = shown ? 'Hide pass/PIN' : 'Show pass/PIN';
    };

    var hide = document.createElement('button');
    hide.id = 'dc-hide'; hide.type = 'button'; hide.className = 'btn';
    hide.innerHTML = '<span>🙈</span><span>Hide unused banks</span>';
    var hidden = false;
    try { hidden = sessionStorage.getItem('dc-hide-off') === '1'; } catch (e) {}
    function paintHide() {
      var g = document.getElementById('devices-grid');
      if (g) g.classList.toggle('dc-hide-off', hidden);
      hide.classList.toggle('dc-on', hidden);
      hide.lastChild.textContent = hidden ? 'Show all banks' : 'Hide unused banks';
    }
    hide.onclick = function () {
      hidden = !hidden;
      try { sessionStorage.setItem('dc-hide-off', hidden ? '1' : '0'); } catch (e) {}
      paintHide();
    };

    bar.insertBefore(hide, bar.firstChild);
    bar.insertBefore(show, bar.firstChild);
    paintHide();
    paintBadge();
  }

  function boot() {
    wrapLoad();
    addButtons();
    [600, 1800, 4000].forEach(function (ms) { setTimeout(function () { wrapLoad(); addButtons(); applyDrafts(); }, ms); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  /* keep password inputs shown/hidden consistently when the grid is rebuilt */
  var grid = document.getElementById('devices-grid');
  if (grid && window.MutationObserver) {
    new MutationObserver(function () { addButtons(); }).observe(grid.parentNode || document.body, { childList: true });
  }
})();
