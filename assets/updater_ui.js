// Shared updater UI: async job start, progress polling, auto code/full, reconnect.
let _updUiStatus = null;
let _updRunning = false;
let _updRunHeader = [];
let _updWatchToken = 0;

function updApi(path) {
  if (location.protocol === 'file:') return 'http://127.0.0.1:9090' + path;
  return location.origin + path;
}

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
  el.style.border = '1px solid ' + (ok ? 'rgba(34,197,94,.25)' : 'rgba(56,189,248,.25)');
  el.style.color = ok ? 'var(--success)' : 'var(--info)';
  el.textContent = text;
}

function updSetFullAvailable(available) {
  const btn = document.getElementById('upd-full-btn');
  if (!btn || available === undefined || available === null) return;
  btn.style.display = available ? '' : 'none';
  btn.disabled = !available;
}

function updSetBusy(busy) {
  ['upd-check-btn', 'upd-now-btn', 'upd-full-btn', 'upd-restart-btn'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.disabled = !!busy;
  });
}

function updSetMsg(text) {
  const msg = document.getElementById('upd-msg');
  if (msg) msg.textContent = text || '';
}

function updActiveJob(job) {
  return job && ['queued', 'checking', 'downloading', 'extracting', 'applying', 'restarting'].includes(job.state);
}

function updJobText(job) {
  const lines = _updRunHeader.slice();
  if (job.effective_kind) {
    const label = job.effective_kind === 'full' ? 'full update (auto-restart)' : 'code update';
    lines.push('Kind: ' + label);
  }
  if (job.message) lines.push(job.message);
  if (job.fallback_reason) lines.push('Fallback: ' + job.fallback_reason);
  if (job.state === 'downloading' && job.total) {
    lines.push('Progress: ' + (job.progress || 0) + '%  (' +
      Math.round((job.downloaded || 0) / 1024) + ' / ' + Math.round(job.total / 1024) + ' KB)');
  } else if (job.progress && job.state !== 'done' && job.state !== 'error') {
    lines.push('Progress: ' + job.progress + '%');
  }
  return lines.join('\n');
}

async function updLoadStatus(opts) {
  opts = opts || {};
  const st = document.getElementById('upd-status-text');
  try {
    const r = await fetch(updApi('/api/update/status'));
    const j = await r.json();
    if (!j.success) throw new Error(j.error || 'Updater unavailable');
    _updUiStatus = j.status || {};
    const local = (_updUiStatus.local && _updUiStatus.local.version) || '—';
    const badge = document.getElementById('upd-version-badge');
    if (badge) badge.textContent = 'v' + local;
    const lc = _updUiStatus.last_check || {};
    if (lc.success) updSetFullAvailable(!!lc.full_available);
    const job = _updUiStatus.job || null;
    if (!_updRunning && updActiveJob(job) && !_updUiStatus.restart_pending) {
      _updAdoptJob(job);
    }
    if (st) {
      if (_updRunning && job) {
        st.textContent = job.message || 'Update in progress…';
      } else if (_updUiStatus.restart_pending) {
        st.textContent = 'Restarting… waiting for the app to come back';
      } else if (lc.checked_at) {
        st.textContent = lc.update_available
          ? ('New version ' + lc.remote_version + ' available (checked ' + lc.checked_at + ')')
          : ('✓ Already up to date — v' + local + ' (checked ' + lc.checked_at + ')');
      } else {
        st.textContent = 'Ready — not checked yet';
      }
    }
    if (_updRunning) return;
    if (lc.checked_at && lc.update_available) {
      const req = lc.full_pending || lc.full_required;
      updSetNote('⬆ New version v' + (lc.remote_version || '?') + ' is available' +
        (req ? ' — a full update is required.' : '.') + ' Press Update Now to install it.', false);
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
  updSetMsg('Checking…');
  updShowResult('⏳ Contacting the update server…');
  try {
    const r = await fetch(updApi('/api/update/check'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    const j = await r.json();
    const res = j.result || {};
    if (res.success) updSetFullAvailable(!!res.full_available);
    const lines = [];
    lines.push('🕐 Checked: ' + (res.checked_at || new Date().toLocaleString()));
    lines.push('💻 This PC: v' + (res.local_version || '?'));
    if (res.remote_version) lines.push('🌐 Latest: v' + res.remote_version);
    if (res.update_available) {
      if (res.full_pending || res.full_required) {
        lines.push('🆕 A full update is required for this release.');
      } else {
        lines.push('🆕 A newer version is available!');
      }
      if (res.notes) lines.push('\n' + res.notes);
    } else if (res.success) {
      lines.push('✅ You already have the newest version.');
    }
    if (res.error) lines.push('⚠️ ' + res.error);
    updShowResult(lines.join('\n'), res.update_available ? 'var(--info)' : (res.success ? 'var(--success)' : 'var(--danger)'));
    updSetMsg(res.update_available ? 'Update available' : (res.success ? 'Up to date' : 'Check failed'));
    await updLoadStatus({ quiet: true });
    if (showMsg) toast(res.update_available ? '🆕 Update available' : (res.success ? '✅ Up to date' : '⚠️ Check failed'), res.success ? 'success' : 'warning');
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    updSetMsg('Error: ' + e.message);
  }
}

async function updRunJob(kind, checked) {
  if (_updRunning) return;
  const local = (checked && checked.local_version) || (_updUiStatus && _updUiStatus.local && _updUiStatus.local.version) || '?';
  const remote = (checked && checked.remote_version) || local;
  _updRunHeader = ['🆕 v' + local + ' → v' + remote];
  _updRunning = true;
  updSetBusy(true);
  updSetMsg('Starting update…');
  updShowResult('⏳ Starting the update…\nPlease wait, do not close this page.');
  try {
    const r = await fetch(updApi('/api/update/start'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: kind || 'auto' })
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.success) {
      const err = new Error(j.error || ('Could not start update (HTTP ' + r.status + ')'));
      err.job = j.job || null;
      throw err;
    }
    const jobId = j.job_id || (j.job && j.job.job_id);
    if (!jobId) throw new Error('Server did not return an update job id');
    if (j.job) _updShowJob(j.job);
    await _updWatchJob(jobId);
  } catch (e) {
    _updRunning = false;
    updSetBusy(false);
    if (e && e.job && updActiveJob(e.job)) {
      _updAdoptJob(e.job);
      return;
    }
    updShowResult('❌ ' + (e && e.message ? e.message : String(e)), 'var(--danger)');
    updSetMsg('Error: ' + (e && e.message ? e.message : String(e)));
    toast('❌ ' + (e && e.message ? e.message : String(e)), 'error');
  }
}

function _updShowJob(job) {
  updShowResult(updJobText(job), job.state === 'error' ? 'var(--danger)' : 'var(--info)');
  updSetMsg(job.message || 'Updating…');
}

async function _updWatchJob(jobId) {
  const token = ++_updWatchToken;
  let failures = 0;
  while (token === _updWatchToken) {
    await new Promise(resolve => setTimeout(resolve, 700));
    let job = null;
    try {
      const r = await fetch(updApi('/api/update/progress?job_id=' + encodeURIComponent(jobId)), { cache: 'no-store' });
      const j = await r.json();
      if (r.ok && j.success) {
        failures = 0;
        job = j.job || null;
      } else {
        failures += 1;
      }
    } catch (e) {
      failures += 1;
    }
    if (!job) {
      if (failures >= 5) throw new Error('Lost contact with the updater');
      continue;
    }
    _updShowJob(job);
    if (job.state === 'error') {
      throw new Error(job.error || job.message || 'Update failed');
    }
    if (job.state === 'restarting' || (job.state === 'done' && job.restarting)) {
      await _updWaitForReconnect(job);
      return;
    }
    if (job.state === 'done') {
      const lines = _updRunHeader.slice();
      lines.push('✅ ' + (job.message || 'Update complete.'));
      if (job.applied && job.applied.length) {
        lines.push('\nUpdated files (' + job.applied.length + '):\n  ' + job.applied.join('\n  '));
      }
      if (job.restart_required || job.restart_recommended) {
        lines.push('\n⚠️ Restart the app to finish loading the new code.');
      }
      updShowResult(lines.join('\n'), 'var(--success)');
      updSetMsg(job.already_current ? 'Up to date' : 'Done');
      toast(job.already_current ? '✅ Already up to date' : '✅ Update installed', 'success');
      _updRunning = false;
      updSetBusy(false);
      _updRunHeader = [];
      await updLoadStatus();
      return;
    }
  }
}

function _updAdoptJob(job) {
  if (_updRunning || !job || !job.job_id) return;
  _updRunning = true;
  updSetBusy(true);
  _updRunHeader = [];
  if (job.local_version || job.target_version) {
    _updRunHeader = ['🆕 v' + (job.local_version || '?') + ' → v' + (job.target_version || '?')];
  }
  _updShowJob(job);
  _updWatchJob(job.job_id).catch(e => {
    _updRunning = false;
    updSetBusy(false);
    updShowResult('❌ ' + e.message, 'var(--danger)');
    updSetMsg('Error: ' + e.message);
  });
}

async function _updWaitForReconnect(job) {
  const token = ++_updWatchToken;
  updShowResult(
    (_updRunHeader.length ? _updRunHeader.join('\n') + '\n' : '') +
    '♻️ ' + (job.message || 'Restarting…') +
    '\nPlease wait — this page reconnects and reloads automatically.',
    'var(--info)');
  updSetMsg('Restarting…');
  toast('✅ Update installed — restarting', 'success');
  let sawDown = false;
  const maxTries = 120;
  for (let tries = 0; tries < maxTries && token === _updWatchToken; tries++) {
    await new Promise(resolve => setTimeout(resolve, tries === 0 ? 2500 : 1500));
    try {
      const r = await fetch(updApi('/api/update/status'), { cache: 'no-store' });
      if (!r.ok) { sawDown = true; continue; }
      const j = await r.json();
      const pending = !!(j && j.success && j.status && j.status.restart_pending);
      if (sawDown || !pending) {
        location.reload();
        return;
      }
    } catch (e) {
      sawDown = true;
    }
  }
  _updRunning = false;
  updSetBusy(false);
  updSetMsg('Restart did not complete');
  updShowResult('⚠️ The app did not reconnect automatically. Refresh this page after a moment.', 'var(--danger)');
}

async function updUpdateNow() {
  updSetMsg('Checking…');
  updShowResult('⏳ Looking for the newest version…');
  try {
    const r = await fetch(updApi('/api/update/check'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    const j = await r.json();
    const res = j.result || {};
    if (!res.success) throw new Error(res.error || j.error || 'Update check failed');
    const local = res.local_version || '?';
    const remote = res.remote_version || local;
    if (!res.update_available) {
      updShowResult('✅ You already have the newest version (v' + local + ').', 'var(--success)');
      updSetMsg('Up to date');
      await updLoadStatus();
      return;
    }
    const kind = res.recommended_kind || ((res.full_pending || res.full_required) ? 'full' : 'code');
    const isFull = kind === 'full';
    let question = 'Install the ' + (isFull ? 'full ' : 'code ') +
      'update v' + local + ' → v' + remote + '?';
    if (isFull) {
      question += '\n\nA full update is required for this release. The app will restart automatically.';
    } else {
      question += '\n\nThe app will restart automatically if needed.';
    }
    question += '\nYour passwords, settings, screenshots and logs are preserved.';
    if (!confirm(question)) {
      updShowResult('Update cancelled.');
      updSetMsg('Cancelled');
      return;
    }
    await updRunJob('auto', res);
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    updSetMsg('Error: ' + e.message);
    toast('❌ ' + e.message, 'error');
  }
}

async function updApply(kind) {
  if (kind === 'full' && !confirm(
    'Download the complete package, replace the program files and restart the app?\n\n' +
    'Your passwords, settings, screenshots and logs are preserved.')) return;
  await updRunJob(kind || 'auto', null);
}

async function updRestart() {
  if (_updRunning) return;
  if (!confirm('Restart the app now?')) return;
  updSetMsg('Restarting…');
  updShowResult('♻️ Requesting restart…', 'var(--info)');
  try {
    const r = await fetch(updApi('/api/restart'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.success) throw new Error(j.error || 'Restart failed');
    await _updWaitForReconnect({ message: 'Restarting…' });
  } catch (e) {
    updShowResult('❌ ' + e.message, 'var(--danger)');
    updSetMsg('Error: ' + e.message);
  }
}

document.addEventListener('DOMContentLoaded', function () {
  if (document.getElementById('upd-status-text')) updLoadStatus();
});
