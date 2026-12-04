/* Shared auth/user-management helpers — loaded after panel.js. */
// ── login (auth.py): who am I + send to the login page if the session has expired ──
let CURRENT_USER = null;

function currentIsAdmin() {
  return !!(CURRENT_USER && CURRENT_USER.role === 'admin');
}

function openUserForm() {
  const f = document.getElementById('user-form');
  if (f) f.style.display = 'block';
}

function closeUserForm() {
  const f = document.getElementById('user-form');
  if (f) f.style.display = 'none';
}

async function createUser() {
  const username = (document.getElementById('new-user-username').value || '').trim();
  const display_name = (document.getElementById('new-user-name').value || '').trim();
  const password = document.getElementById('new-user-password').value || '';
  const role = document.getElementById('new-user-role').value || 'viewer';
  const nodes = (document.getElementById('new-user-nodes').value || '*').trim() || '*';
  if (!username) {
    toast('Username is required', 'error');
    return;
  }
  if (role === 'admin' && password.length < 8) {
    toast('Admins need a password of at least 8 characters', 'error');
    return;
  }
  if (password && password.length < 8) {
    toast('Password must be at least 8 characters', 'error');
    return;
  }
  try {
    const r = await fetch(USER_API + '/api/users/create', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username, name: display_name || username, password, role, nodes})
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Create failed');
    toast('User created', 'success');
    ['new-user-username', 'new-user-name', 'new-user-password', 'new-user-nodes']
      .forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
    closeUserForm();
    loadUsers();
  } catch (e) { toast(e.message || 'Create failed', 'error'); }
}

async function loadUsers() {
  const box = document.getElementById('user-list');
  if (!box) return;
  try {
    const r = await fetch(USER_API + '/api/users');
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Could not load users');
    const users = j.users || [];
    const local = j.managed_by === 'local';
    const canEdit = local && currentIsAdmin();
    const note = document.getElementById('user-admin-note');
    if (note) note.textContent = local
      ? (canEdit ? 'Only admins can create, disable, delete, re-role, assign Nodes or reset passwords.'
                 : 'Only admins can manage users.')
      : 'This Node receives users from the Master. Manage users on the Master Dashboard.';
    const addBtn = document.getElementById('user-add-btn');
    const pushBtn = document.getElementById('user-push-btn');
    if (addBtn) addBtn.style.display = canEdit ? '' : 'none';
    if (pushBtn) pushBtn.style.display = (local && canEdit) ? '' : 'none';
    if (!users.length) {
      box.innerHTML = '<div class="user-meta" style="padding:12px">No users.</div>';
      return;
    }
    box.innerHTML = users.map(u => {
      const uname = safeAttr(u.username || '');
      const role = u.role || 'viewer';
      const roleOpts = ['admin', 'operator', 'viewer'].map(r =>
        `<option value="${r}" ${r === role ? 'selected' : ''}>${r}</option>`).join('');
      const nodes = (u.nodes && u.nodes.length) ? u.nodes.join(', ') : '*';
      const roleCell = canEdit
        ? `<select onchange="updateUserField('${uname}','role',this.value)">${roleOpts}</select>`
        : `<span class="user-pill ${escHtml(role)}">${escHtml(role)}</span>`;
      return `<div class="user-row">
        <div>
          <div style="font-weight:700">${escHtml(u.name || u.username)}
            ${u.must_change_password ? '<span class="user-meta">(must change)</span>' : ''}</div>
          <div class="user-meta">@${escHtml(u.username)} &middot; Nodes: ${escHtml(nodes)}</div>
        </div>
        <div>${roleCell}</div>
        <label class="user-meta" style="display:flex;align-items:center;gap:6px">
          <input type="checkbox" ${u.enabled ? 'checked' : ''} ${canEdit ? '' : 'disabled'}
                 onchange="updateUserField('${uname}','enabled',this.checked)"> enabled
        </label>
        <div class="user-meta">${escHtml(u.last_login || 'never')}</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button class="btn btn-primary" ${canEdit ? '' : 'disabled'} onclick="assignUserNodes('${uname}')"
                  style="width:auto;padding:6px 10px;font-size:12px">Nodes</button>
          <button class="btn btn-primary" ${canEdit ? '' : 'disabled'} onclick="resetUserPassword('${uname}')"
                  style="width:auto;padding:6px 10px;font-size:12px">Reset</button>
          <button class="btn btn-primary" ${canEdit ? '' : 'disabled'} onclick="deleteUser('${uname}')"
                  style="width:auto;padding:6px 10px;font-size:12px;background:var(--danger);color:#fff">Delete</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) {
    box.innerHTML = `<div class="user-meta" style="padding:12px;color:var(--danger)">${escHtml(e.message || 'Could not load users')}</div>`;
  }
}

async function updateUserField(username, field, value) {
  try {
    const body = {username};
    body[field] = value;
    const r = await fetch(USER_API + '/api/users/update', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Update failed');
    toast('User updated', 'success');
    loadUsers();
  } catch (e) {
    toast(e.message || 'Update failed', 'error');
    loadUsers();
  }
}

async function assignUserNodes(username) {
  const current = prompt('Nodes this user may access (comma separated node_id, or * for all):', '*');
  if (current === null) return;
  updateUserField(username, 'nodes', current);
}

async function resetUserPassword(username) {
  const pwd = prompt('New password for @' + username + ' (leave blank to generate one):', '');
  if (pwd === null) return;
  if (pwd && pwd.length < 8) { toast('Password must be at least 8 characters', 'error'); return; }
  try {
    const r = await fetch(USER_API + '/api/users/reset-password', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username, new_password: pwd})
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Reset failed');
    if (j.new_password) alert('New password for @' + username + ':\n\n' + j.new_password);
    else toast('Password reset', 'success');
    loadUsers();
  } catch (e) { toast(e.message || 'Reset failed', 'error'); }
}

async function deleteUser(username) {
  if (!confirm('Delete user @' + username + '? This cannot be undone.')) return;
  try {
    const r = await fetch(USER_API + '/api/users/delete', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username})
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Delete failed');
    toast('User deleted', 'success');
    loadUsers();
  } catch (e) { toast(e.message || 'Delete failed', 'error'); }
}

async function pushUsersToNodes() {
  try {
    const r = await fetch(USER_API + '/api/users/push-nodes', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Push failed');
    const ok = Number(j.pushed || 0);
    const failed = Number(j.failed || 0);
    toast(`Users synced to ${ok} Node(s)` + (failed ? `, ${failed} failed` : ''), failed ? 'error' : 'success');
  } catch (e) { toast(e.message || 'Push failed', 'error'); }
}

function openChangePassword() {
  const m = document.getElementById('pwd-modal');
  if (!m) return;
  ['pwd-current', 'pwd-new', 'pwd-new2'].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = '';
  });
  const msg = document.getElementById('pwd-msg');
  if (msg) msg.textContent = '';
  m.style.display = 'flex';
}

function closeChangePassword() {
  const m = document.getElementById('pwd-modal');
  if (m) m.style.display = 'none';
}

async function submitPasswordChange() {
  const cur = document.getElementById('pwd-current').value || '';
  const n1 = document.getElementById('pwd-new').value || '';
  const n2 = document.getElementById('pwd-new2').value || '';
  const msg = document.getElementById('pwd-msg');
  if (n1.length < 8) { if (msg) msg.textContent = 'New password must be at least 8 characters.'; return; }
  if (n1 !== n2) { if (msg) msg.textContent = 'New passwords do not match.'; return; }
  try {
    const r = await fetch(USER_API + '/api/me/password', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({current_password: cur, new_password: n1})
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || 'Could not change password');
    toast('Password changed', 'success');
    closeChangePassword();
  } catch (e) {
    if (msg) msg.textContent = e.message || 'Could not change password';
  }
}

(function () {
  const _f = window.fetch;
  window.fetch = function () {
    return _f.apply(this, arguments).then(r => {
      if (r.status === 401 && location.protocol !== 'file:') location.href = '/login';
      return r;
    });
  };
  fetch('/api/me').then(r => r.json()).then(d => {
    if (!d || !d.user) return;
    CURRENT_USER = d.user;
    const n = d.user.name || d.user.username || '';
    document.getElementById('auth-av').textContent = n.split(' ').map(w => w[0]).join('').slice(0, 2).toUpperCase();
    document.getElementById('auth-name').textContent = n;
    document.getElementById('auth-role').textContent = d.user.role || 'user';
    document.getElementById('auth-chip').style.display = 'flex';
    const pwdLink = document.getElementById('auth-pwd-link');
    if (pwdLink && !d.password_login) pwdLink.style.display = 'none';
    if (d.user.role !== 'admin') {
      const adminTab = document.querySelector('[data-tab="admin"]');
      if (adminTab) adminTab.style.display = 'none';
      const adminPage = document.getElementById('tab-admin');
      if (adminPage) adminPage.style.display = 'none';
    } else {
      const card = document.getElementById('user-admin-card');
      if (card) card.style.display = 'block';
      loadUsers();
    }
  }).catch(() => {});
})();
