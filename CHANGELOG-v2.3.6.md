# SuperAgent v2.3.6 - Critical Workflow Fixes

**Release Date:** November 22, 2026

## 🔥 Critical Fixes

### 1. OBSCURE Notes - Send to Teams + Force MANUAL BOT ⚡ MAJOR FIX

**Problem (v2.3.2 - v2.3.5):**
- OBSCURE notes were held in pending BUT NOT sent to Teams
- Team wasn't notified about OBSCURE transactions
- No visibility until manually checking Agent UI

**Solution (v2.3.6):**
- ✅ **OBSCURE notes NOW send to Teams** for immediate notification
- ✅ **Still force MANUAL BOT** processing (never MPay automation)
- ✅ **Can be auto-approved** if hold_mode = "auto"
- ✅ **Can be manually clicked** if hold_mode = "manual"
- ✅ Uses special message: `"THIS ONE IS OBSCURE HELP CHECK IN MPAY"`

**Technical Changes:**
- Changed from `action = "hold_note"` → `action = "send"`
- Added `_bank_method_override[ticket_id] = "manual"` before sending
- Fixed in 5 locations (lines 3407, 4812, 6772, 7924, 8465 in wd_agent.py)

**Result:**
```
OBSCURE note found
  ↓
Send to Teams (immediate notification)
  ↓
Force MANUAL BOT processing
  ↓
Never uses MPay automation
```

### 2. Auto-Reject - Keep in Pending for Bulk Reject 📋 NEW BEHAVIOR

**Problem (v2.3.5 and earlier):**
- When team typed "username rej" in Teams
- System immediately processed rejection on website
- No chance to bulk-reject multiple tickets
- Had to reject them one-by-one

**Solution (v2.3.6):**
- ✅ **Auto-reject now MARKS in pending** (doesn't auto-process)
- ✅ **Shows in Agent UI** with rejection remark
- ✅ **Use bulk reject feature** to process all at once
- ✅ **Controlled workflow** - verify before final rejection

**Technical Changes:**
- Modified `_queue_auto_reject()` function
- Changed from: `approve_queue.put({"type": "auto_reject", ...})`
- Changed to: Mark in `pending_approvals` with `auto_reject_remark` and `auto_reject_queued` flags
- Log message: `"Auto-reject marked in pending (not auto-processing)... use bulk reject"`

**Result:**
```
Team types "username rej remark" in Teams
  ↓
Marked in pending approvals UI
  ↓
Shows with rejection remark
  ↓
Admin uses bulk reject to process all
```

## 📦 Release Assets

### Node (SuperAgent v2)
- **SuperAgent.exe**: ~23 MB
- **code-update.zip**: ~48 MB (code-only update)
- **superagentv2-full.zip**: ~191 MB (full package with executables)

### Master (MPO Master v2)  
- **Master.exe**: ~6.4 MB
- **MPOMasterv2-code.zip**: ~226 KB (code-only update)
- **MPOMasterv2-full.zip**: ~24 MB (full package with executables)

## ✅ Verification

- ✅ Python syntax validation passed
- ✅ PyInstaller compilation successful
- ✅ OBSCURE notes now send to Teams AND force MANUAL BOT
- ✅ Auto-reject keeps in pending for bulk processing

## 🔄 Workflow Changes

### OBSCURE Notes Workflow (NEW):
1. Transaction with "obscure" in notes detected
2. **Sends to Teams immediately** with OBSCURE_NOTE_MESSAGE
3. Forces MANUAL BOT remark
4. Never uses MPay automation
5. Can auto-approve OR manually approve from Agent UI

### Auto-Reject Workflow (NEW):
1. Team member types "username rej [remark]" in Teams
2. **Marked in pending approvals** (not processed yet)
3. Shows in Agent UI with rejection remark
4. Admin reviews all pending rejects
5. **Uses bulk reject** to process multiple at once

## 📝 Version History

- **v2.3.6** (Nov 22, 2026) - Critical: OBSCURE Teams notification + Auto-reject pending workflow
- **v2.3.5** (Nov 22, 2026) - Rate limit fix: Flask-Limiter empty key handling
- **v2.3.4** (Nov 22, 2026) - Master rebuild
- **v2.3.3** (Nov 22, 2026) - Rate limiting localhost exempt
- **v2.3.2** (Nov 22, 2026) - OBSCURE notes MANUAL BOT enforcement
- **v2.3.1** (Jan 15, 2026) - Production-ready (9.0/10 score)

## 🎯 Impact

### For OBSCURE Notes:
- **Before:** Hidden in Agent UI, no Teams notification
- **After:** Immediate Teams alert + controlled MANUAL BOT processing

### For Auto-Reject:
- **Before:** Immediately rejected on website (one-by-one)
- **After:** Marked in pending → bulk reject workflow

---

**Highly Recommended Upgrade** - Fixes critical workflow visibility and control issues.
