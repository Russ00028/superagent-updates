# SuperAgent v2.3.8 Release Notes

**Release Date:** November 22, 2026

## Overview
Version 2.3.8 improves system update permissions, allowing Operators to check and apply updates on their own without requiring Admin intervention. This enhances operational efficiency while maintaining proper access controls.

---

## 🆕 New Features

### Update Permission Control
- **Operators can now apply updates** - Non-admin users with "operate" role can check for updates and apply them
- **Granular permission system** for update endpoints:
  - **Viewers**: Can check update status and availability (read-only)
  - **Operators**: Can check AND apply updates
  - **Admins**: Full control including update settings configuration

---

## 🔧 Technical Changes

### Files Modified

#### `auth.py` (line 488-495)
Changed update endpoint permission requirements:

**Before (v2.3.7):**
```python
if path.startswith('/api/update/'):
    return 'admin'  # All update operations required admin
```

**After (v2.3.8):**
```python
if path.startswith('/api/update/'):
    # Granular permissions for update system
    if '/status' in path or '/check' in path:
        return 'view'      # Anyone can check status
    if '/apply' in path:
        return 'operate'   # Operators can apply updates
    if '/settings' in path:
        return 'admin'     # Only admins can change settings
    return 'admin'
```

### Update Endpoint Permissions

| Endpoint | Permission Required | Description |
|----------|-------------------|-------------|
| `/api/update/status` | `view` | Check local version and update status |
| `/api/update/check` | `view` | Check for available updates |
| `/api/update/apply` | `operate` | Apply downloaded updates |
| `/api/update/settings` | `admin` | Configure auto-update settings |

---

## 📋 User Roles & Update Capabilities

### Viewer Role
- ✅ View current version
- ✅ Check for available updates
- ❌ Cannot apply updates
- ❌ Cannot change settings

### Operator Role
- ✅ View current version
- ✅ Check for available updates
- ✅ **Apply updates** (NEW in v2.3.8)
- ❌ Cannot change settings

### Admin Role
- ✅ View current version
- ✅ Check for available updates
- ✅ Apply updates
- ✅ Configure auto-update settings

---

## 🎯 Benefits

1. **Reduced Admin Burden** - Operators can keep systems updated without waiting for admin
2. **Faster Updates** - No bottleneck when multiple nodes need updating
3. **Maintained Security** - Update settings remain admin-controlled
4. **Audit Trail** - All update actions still logged in audit.log

---

## 🔄 Upgrade Path

### From v2.3.7 to v2.3.8
- **Code-only update works** - Just apply the Python files update
- **No configuration changes required** - Existing user roles automatically get new permissions
- **No database migration needed**
- **No EXE rebuild required** - PyInstaller EXE loads .py files at runtime

### Installation
1. Download code-update.zip from GitHub release
2. Apply through updater (operators can now do this!)
3. System will reload automatically

---

## 📝 Notes

- This is a **code-only release** (no EXE rebuild required)
- Compatible with existing v2.3.x installations
- Auth database structure unchanged
- All existing features from v2.3.7 remain intact:
  - HOLD/OBSCURE unified workflow
  - Teams integration with hold_note_mode
  - Auto-reject pending queue
  - Rate limit fixes

---

## 🐛 Known Issues
None reported.

---

## 📞 Support
For questions or issues, contact the development team.

---

**Previous Version:** v2.3.7 (HOLD/OBSCURE unified workflow)  
**Next Version:** TBD
