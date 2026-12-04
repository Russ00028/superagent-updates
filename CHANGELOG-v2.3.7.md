# SuperAgent v2.3.7 - Critical Workflow Fix

**Release Date:** November 22, 2026

## 🔥 CRITICAL FIX - HOLD & OBSCURE Notes Workflow

### Problem (v2.3.6 and earlier):
**HOLD notes:**
- With `hold_note_mode = "manual"` → NOT sent to Teams (hidden in Agent UI only)
- Team had no visibility until manually checking
- No Teams notification for these critical transactions

**OBSCURE notes:**
- Sent to Teams BUT didn't respect `hold_note_mode` setting
- Couldn't control auto vs manual approval
- Inconsistent with HOLD note behavior

### Solution (v2.3.7):
✅ **Both HOLD and OBSCURE notes now:**
1. **Send to Teams immediately** (team notification)
2. **Wait for reply** ("can" or "approve" from Teams)
3. **Respect hold_note_mode setting:**
   - `hold_note_mode = "auto"` → Auto-approve after Teams notification
   - `hold_note_mode = "manual"` → Add to pending + wait for manual click
4. **Force MANUAL BOT** (never MPay automation)

## 📋 New Workflow

```
HOLD or OBSCURE note detected
  ↓
✅ SEND TO TEAMS (immediate notification)
  ↓
Team sees message in Teams
  ↓
Check hold_note_mode setting:
  ├─ "auto" → Auto-approve with MANUAL BOT
  └─ "manual" → Add to pending + wait for:
        • Teams reply ("can"/"approve") OR
        • Manual click in Agent UI
  ↓
Process with MANUAL BOT (never MPay)
```

## 🔧 Technical Changes

### 1. Removed Old hold_note Action Handler
**Location:** `wd_agent.py` lines 5418-5431

- **Removed:** Separate `elif action == "hold_note":` block
- **Why:** Consolidated into unified send workflow

### 2. Updated Send Logic
**Location:** `wd_agent.py` lines 5444-5455

**Before:**
```python
elif is_new_or_optional or is_always_send:
    send_queue.put(ticket)  # Only NEW/OPTIONAL sent
```

**After:**
```python
elif is_new_or_optional or is_always_send:
    send_queue.put(ticket)  # Sends to Teams
    
    # Handle HOLD/OBSCURE after sending
    if ticket.get("obscure_note") or ticket.get("is_hold_note"):
        if hold_mode == "auto":
            approve_queue.put(...)  # Auto-approve
        else:
            _hold_ticket_for_ui(ticket)  # Manual approval
```

### 3. Added is_hold_note Flag
**Location:** `wd_agent.py` line 6813 (Mystic scraper)

- Added `"is_hold_note": is_hold_note` to ticket dict
- Allows downstream logic to detect HOLD notes
- Same pattern as `"obscure_note": is_obscure_note`

### 4. Force MANUAL BOT for Both Types
**Location:** `wd_agent.py` line 6805

```python
# OBSCURE and HOLD notes: force MANUAL BOT
if is_obscure_note or is_hold_note:
    _remark_override[ticket_id] = HOLD_NOTE_REMARK
    _bank_method_override[ticket_id] = "manual"
```

### 5. Unified Action Assignment
**Location:** `wd_agent.py` line 6814

```python
"action": "send" if (is_obscure_note or is_hold_note) else ...
```

Both types now use `action = "send"` to ensure Teams notification.

## ⚙️ Configuration

### hold_note_mode Setting

Configure per-site in Agent settings:

```json
{
  "sites": {
    "mystic": {
      "hold_note_mode": "auto"  // or "manual"
    }
  }
}
```

**Options:**
- `"auto"` - Auto-approve after Teams notification (faster workflow)
- `"manual"` - Require Teams reply or manual click (more control)

**Default:** `"manual"`

## 📊 Comparison

| Feature | v2.3.6 | v2.3.7 ✅ |
|---------|--------|-----------|
| **HOLD notes send to Teams** | ❌ NO (manual mode) | ✅ YES (always) |
| **OBSCURE notes send to Teams** | ✅ YES | ✅ YES |
| **Respects hold_note_mode** | ⚠️ Partial | ✅ YES (both types) |
| **Force MANUAL BOT** | ✅ YES | ✅ YES |
| **Wait for Teams reply** | ❌ NO | ✅ YES |
| **Team visibility** | ⚠️ Obscure only | ✅ Both types |

## 🎯 Impact

### Before (v2.3.6):
```
HOLD note (manual mode)
  ↓
❌ NOT sent to Teams
  ↓
Hidden in Agent UI
  ↓
Team has no visibility
```

### After (v2.3.7):
```
HOLD note (manual mode)
  ↓
✅ Sent to Teams
  ↓
Team notified immediately
  ↓
Add to pending
  ↓
Wait for reply or manual click
```

## ✅ Verification

- ✅ Python syntax validation passed
- ✅ PyInstaller compilation successful
- ✅ HOLD notes now send to Teams
- ✅ OBSCURE notes respect hold_note_mode
- ✅ Both force MANUAL BOT processing
- ✅ Unified workflow for both note types

## 📝 Version History

- **v2.3.7** (Nov 22, 2026) - ⭐ HOLD & OBSCURE workflow unification
- **v2.3.6** (Nov 22, 2026) - OBSCURE Teams send + Auto-reject pending
- **v2.3.5** (Nov 22, 2026) - Rate limit Flask-Limiter fix
- **v2.3.4-v2.3.3** (Nov 22, 2026) - Rate limiting improvements
- **v2.3.2** (Nov 22, 2026) - OBSCURE notes MANUAL BOT enforcement
- **v2.3.1** (Jan 15, 2026) - Production-ready release

---

**🔴 CRITICAL UPGRADE** - Fixes major workflow visibility issue where HOLD notes were not notifying the team.

## Migration Notes

### If you were using HOLD notes:
- They now send to Teams (same as OBSCURE)
- Check your `hold_note_mode` setting
- Team will start receiving notifications for HOLD notes

### If you were using OBSCURE notes:
- Now respects `hold_note_mode` setting
- Can configure auto vs manual approval
- Behavior is now consistent with HOLD notes

### Recommended Settings:
- **High volume:** `hold_note_mode = "auto"` (faster)
- **High security:** `hold_note_mode = "manual"` (more control)
