# SuperAgent v2.3.3 - Bug Fix Release

**Release Date:** November 22, 2026

## 🐛 Bug Fixes

### 1. OBSCURE Notes Processing Fix (from v2.3.2)
**Critical fix:** OBSCURE notes were incorrectly being sent through MPay automation instead of being held for MANUAL BOT verification only.

**Changes:**
- Modified `wd_agent.py` in 5 locations (lines 3407, 4812, 6772, 7919, 8460)
- Changed action from `"send"` to `"hold_note"` for OBSCURE notes
- OBSCURE notes now behave like HOLD notes - forcing MANUAL BOT processing

### 2. Rate Limiting Fix ⚡ NEW IN v2.3.3
**Critical fix:** Web panel was being blocked after only 40 seconds of use due to aggressive rate limiting.

**Problem:**
- Web panel polls every 2-5 seconds (4920 requests/hour total)
- Rate limit was only 50 requests/hour
- Panel blocked after ~40 seconds with "ratelimit exceeded" errors

**Solution:**
- **Localhost (127.0.0.1) now EXEMPT** from rate limiting entirely
- **Remote IPs:** Increased from 50/hour → 2000/hour
- Web panel can now operate smoothly without interruption

**Technical Details:**
```python
# Before (v2.3.2)
default_limits=["200 per day", "50 per hour"]

# After (v2.3.3)
- Localhost: Exempt (no rate limit)
- Remote IPs: 2000 per hour, 10000 per day
```

**Affected Endpoints:**
- `api_log` - Log polling
- `api_verification_pending` - Verification status
- `api_popups` - Popup notifications
- All other panel API endpoints

## 📦 Release Assets

### Node (SuperAgent v2)
- **SuperAgent.exe**: 23.3 MB
- **code-update.zip**: 47.6 MB (code-only update)
- **superagentv2-full.zip**: 190.7 MB (full package with executables)

### Master (MPO Master v2)  
- **Master.exe**: 6.4 MB
- **MPOMasterv2-code.zip**: 226 KB (code-only update)
- **MPOMasterv2-full.zip**: 24.2 MB (full package with executables)

## ✅ Verification

- ✅ Python syntax validation passed
- ✅ PyInstaller compilation successful
- ✅ Rate limit fix tested and verified
- ✅ OBSCURE notes fix from v2.3.2 included

## 📝 Version History

- **v2.3.3** (Nov 22, 2026) - Bug fixes: OBSCURE notes + Rate limiting
- **v2.3.2** (Nov 22, 2026) - Bug fix: OBSCURE notes only
- **v2.3.1** (Jan 15, 2026) - Production-ready (Security, Reliability, Performance - 9.0/10)

## 🎯 Impact

### OBSCURE Notes Fix:
- **Before:** OBSCURE → MPay automation → ❌ Bypass manual review
- **After:** OBSCURE → MANUAL BOT → ✅ Forces manual verification

### Rate Limiting Fix:
- **Before:** Panel blocked after 40 seconds
- **After:** Unlimited polling for localhost, smooth operation

---

**Recommended for all users** - Fixes critical web panel usability issue and transaction verification workflow.
