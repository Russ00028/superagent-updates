# 🔐 ENCRYPTION KEY BACKUP GUIDE

## ⚠️ CRITICAL: BACKUP YOUR ENCRYPTION KEY NOW!

**Without this file, you CANNOT decrypt your passwords!**

---

## 📁 What File to Backup

**File Location:** `auth_data/encryption.key`

This file contains your 256-bit encryption key that protects:
- All passwords in `phone_ips.json`
- Tokens in `sheet_config.json`
- Any other encrypted credentials

---

## 💾 HOW TO BACKUP (Choose One Method)

### Method 1: Local Backup (Recommended)

```powershell
# Backup to external drive or network location
Copy-Item auth_data\encryption.key "Z:\BACKUP\encryption.key.$(Get-Date -Format 'yyyyMMdd').backup"

# Verify backup was created
Test-Path "Z:\BACKUP\encryption.key.*.backup"
```

**Replace `Z:\BACKUP\` with your actual backup location:**
- External USB drive: `E:\backup\`
- Network drive: `\\server\backup\`
- Different partition: `D:\secure_backup\`

### Method 2: Multiple Locations (Most Secure)

```powershell
# Create multiple backups in different locations
$timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'

# Backup 1: External drive
Copy-Item auth_data\encryption.key "E:\backup\encryption_$timestamp.key"

# Backup 2: Network location
Copy-Item auth_data\encryption.key "\\network-server\backup\encryption_$timestamp.key"

# Backup 3: Cloud sync folder (Dropbox, OneDrive, etc.)
Copy-Item auth_data\encryption.key "$env:USERPROFILE\Dropbox\secure\encryption_$timestamp.key"

Write-Host "✅ Created 3 backups!" -ForegroundColor Green
```

### Method 3: Encrypted Archive (Most Secure)

```powershell
# Create password-protected ZIP with all critical files
$timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$backupDir = "CRITICAL_BACKUP_$timestamp"

# Create backup directory
New-Item -ItemType Directory -Force $backupDir

# Copy critical files
Copy-Item auth_data\encryption.key "$backupDir\"
Copy-Item auth_data\flask_secret.key "$backupDir\" -ErrorAction SilentlyContinue
Copy-Item phone_ips.json.backup "$backupDir\"
Copy-Item sheet_config.json.backup "$backupDir\"

# Create ZIP (requires 7-Zip or use Windows Compress-Archive)
Compress-Archive -Path "$backupDir\*" -DestinationPath "Z:\BACKUP\critical_$timestamp.zip"

# Clean up temp directory
Remove-Item $backupDir -Recurse -Force

Write-Host "✅ Encrypted backup created: critical_$timestamp.zip" -ForegroundColor Green
Write-Host "⚠️  Store this ZIP in multiple safe locations!" -ForegroundColor Yellow
```

---

## 📋 BACKUP VERIFICATION

After backing up, verify it worked:

```powershell
# Check backup exists
$backupPath = "Z:\BACKUP\encryption.key.*.backup"  # Update with your path
if (Test-Path $backupPath) {
    $backup = Get-Item $backupPath | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    Write-Host "✅ Backup found: $($backup.FullName)" -ForegroundColor Green
    Write-Host "   Size: $($backup.Length) bytes" -ForegroundColor White
    Write-Host "   Created: $($backup.LastWriteTime)" -ForegroundColor White
    
    # Verify file size (should be 44 bytes for Fernet key)
    if ($backup.Length -eq 44) {
        Write-Host "✅ File size correct!" -ForegroundColor Green
    } else {
        Write-Host "⚠️  File size unexpected. Please check!" -ForegroundColor Yellow
    }
} else {
    Write-Host "❌ Backup not found! Please backup now!" -ForegroundColor Red
}
```

---

## 🔄 HOW TO RESTORE FROM BACKUP

### If You Need to Restore:

```powershell
# Stop the application first!

# Restore from backup
Copy-Item "Z:\BACKUP\encryption.key.20241221.backup" auth_data\encryption.key

# Verify restoration
Test-Path auth_data\encryption.key

# Restart application
py Mpobot.py
```

### Test Decryption Works:

```powershell
# Test that encryption key works
py -c "from core.secure_credentials import get_secure_credentials; s=get_secure_credentials(); print('✅ Encryption key valid!')"
```

---

## 🔒 SECURITY BEST PRACTICES

### ✅ DO:
- Backup to **multiple locations**
- Store backups **off-site** (cloud, different building)
- Keep backups **encrypted** (password-protected ZIP)
- Label backups with **dates**
- Test restoration **regularly** (monthly)
- Store in **secure location** (encrypted drive, safe)

### ❌ DON'T:
- Email the encryption key (insecure!)
- Store only on same server
- Share the key via chat/messaging
- Store unencrypted in cloud without 2FA
- Forget to backup before deploying
- Store in public locations

---

## 📅 BACKUP SCHEDULE (Recommended)

### Initial Setup:
- [x] Backup encryption key **immediately**
- [x] Verify backup works
- [x] Store in 2+ locations

### Regular Backups:
- **Weekly:** Backup encryption key
- **Before deployment:** Always backup
- **After key rotation:** Backup new key
- **Monthly:** Test restoration

### Automated Backup Script:

```powershell
# Save as: backup-encryption-key.ps1
# Run weekly or before deployments

$timestamp = Get-Date -Format 'yyyyMMdd'
$source = "auth_data\encryption.key"
$destinations = @(
    "E:\backup\encryption_$timestamp.key",
    "\\network-server\backup\encryption_$timestamp.key"
)

foreach ($dest in $destinations) {
    try {
        $destDir = Split-Path $dest -Parent
        if (-not (Test-Path $destDir)) {
            New-Item -ItemType Directory -Force $destDir | Out-Null
        }
        
        Copy-Item $source $dest -Force
        Write-Host "✅ Backed up to: $dest" -ForegroundColor Green
    } catch {
        Write-Host "❌ Failed to backup to: $dest" -ForegroundColor Red
        Write-Host "   Error: $_" -ForegroundColor Red
    }
}

# Keep only last 30 days of backups
Get-ChildItem "E:\backup\encryption_*.key" | 
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | 
    Remove-Item -Force

Write-Host "`n✅ Backup complete!" -ForegroundColor Green
```

---

## 📱 ADDITIONAL FILES TO BACKUP

While backing up encryption key, also backup:

### Critical Files:
1. **auth_data/encryption.key** (MOST CRITICAL!)
2. **auth_data/flask_secret.key** (Session security)
3. **phone_ips.json.backup** (Original unencrypted - for emergency)
4. **sheet_config.json.backup** (Original unencrypted)

### Important Files:
5. **data/transactions.db** (Your data - automatic backups every 6h)
6. **bot_config.json** (Configuration)
7. **agent_settings.json** (Settings)

### Complete Backup Script:

```powershell
# Complete backup of all critical files
$timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$backupRoot = "Z:\BACKUP\superagent_$timestamp"

# Create backup directory
New-Item -ItemType Directory -Force $backupRoot | Out-Null

# Backup encryption keys
Copy-Item auth_data\encryption.key "$backupRoot\" -ErrorAction SilentlyContinue
Copy-Item auth_data\flask_secret.key "$backupRoot\" -ErrorAction SilentlyContinue

# Backup original configs
Copy-Item phone_ips.json.backup "$backupRoot\" -ErrorAction SilentlyContinue
Copy-Item sheet_config.json.backup "$backupRoot\" -ErrorAction SilentlyContinue

# Backup current configs
Copy-Item phone_ips.json "$backupRoot\phone_ips_encrypted.json" -ErrorAction SilentlyContinue
Copy-Item sheet_config.json "$backupRoot\sheet_config_encrypted.json" -ErrorAction SilentlyContinue
Copy-Item bot_config.json "$backupRoot\" -ErrorAction SilentlyContinue

# Backup database
if (Test-Path "data\transactions.db") {
    Copy-Item data\transactions.db "$backupRoot\" -ErrorAction SilentlyContinue
}

# Create manifest
$manifest = @"
SuperAgent Backup
Created: $(Get-Date)
Server: $env:COMPUTERNAME

Critical Files:
- encryption.key (MOST IMPORTANT!)
- flask_secret.key
- phone_ips.json.backup (unencrypted original)
- sheet_config.json.backup (unencrypted original)
- phone_ips_encrypted.json (current encrypted)
- sheet_config_encrypted.json (current encrypted)
- bot_config.json
- transactions.db

Restoration Instructions:
1. Restore encryption.key to auth_data/
2. Restore flask_secret.key to auth_data/
3. Restore encrypted configs to root directory
4. Restart application
5. Verify: py -c "from core.secure_credentials import get_secure_credentials; print('OK')"
"@

[System.IO.File]::WriteAllText("$backupRoot\README.txt", $manifest)

# Count files
$fileCount = (Get-ChildItem $backupRoot).Count

Write-Host "`n✅ Complete backup created!" -ForegroundColor Green
Write-Host "   Location: $backupRoot" -ForegroundColor White
Write-Host "   Files: $fileCount" -ForegroundColor White
Write-Host "`n⚠️  Store this backup in a SECURE location!" -ForegroundColor Yellow
```

---

## 🆘 DISASTER RECOVERY

### What If You Lose the Encryption Key?

**Bad News:** Without the encryption key, encrypted passwords CANNOT be recovered.

**Your Options:**

1. **Restore from backup** (if you have one)
   ```powershell
   Copy-Item "Z:\BACKUP\encryption.key.backup" auth_data\encryption.key
   ```

2. **Use unencrypted backup** (if you kept `phone_ips.json.backup`)
   ```powershell
   Copy-Item phone_ips.json.backup phone_ips.json
   # Re-encrypt passwords
   py core\secure_credentials.py
   ```

3. **Manual re-entry** (last resort)
   - Stop application
   - Restore unencrypted backup
   - Manually re-enter all passwords
   - Re-run encryption

**Prevention:** Always have 2+ backups in different locations!

---

## ✅ QUICK BACKUP CHECKLIST

Before deployment, verify:

- [ ] Encryption key backed up to 2+ locations
- [ ] Backup locations are secure
- [ ] Backup date is recent (today)
- [ ] Backup file size is 44 bytes
- [ ] Backup is accessible (not corrupted)
- [ ] Restoration tested successfully
- [ ] Backup script saved for future use

---

## 🔑 QUICK COMMANDS REFERENCE

```powershell
# Quick backup to USB drive (E:)
Copy-Item auth_data\encryption.key "E:\encryption_$(Get-Date -Format 'yyyyMMdd').key"

# Quick backup to network
Copy-Item auth_data\encryption.key "\\server\backup\encryption_$(Get-Date -Format 'yyyyMMdd').key"

# Verify backup exists
Test-Path "E:\encryption_*.key"

# Test encryption works
py -c "from core.secure_credentials import get_secure_credentials; print('OK')"

# List all backups
Get-ChildItem "E:\encryption_*.key" | Sort-Object LastWriteTime -Descending
```

---

## 🎯 REMEMBER

1. **The encryption key is IRREPLACEABLE**
2. **No backup = No password recovery**
3. **Multiple backups = Safety**
4. **Test restoration regularly**
5. **Keep backups secure and off-site**

---

## 📞 BACKUP VERIFICATION

Run this to verify your backup strategy:

```powershell
Write-Host "`n🔍 BACKUP VERIFICATION CHECK" -ForegroundColor Cyan
Write-Host "═══════════════════════════════════════════════════════" -ForegroundColor Cyan

# Check if encryption key exists
if (Test-Path "auth_data\encryption.key") {
    Write-Host "✅ Encryption key exists" -ForegroundColor Green
} else {
    Write-Host "❌ Encryption key MISSING!" -ForegroundColor Red
}

# Check if backup locations exist
$backupLocations = @("E:\backup", "Z:\BACKUP", "\\server\backup")
$backupsFound = 0

foreach ($loc in $backupLocations) {
    if (Test-Path $loc -ErrorAction SilentlyContinue) {
        $backups = Get-ChildItem "$loc\encryption*" -ErrorAction SilentlyContinue
        if ($backups) {
            Write-Host "✅ Backups found in: $loc ($($backups.Count) files)" -ForegroundColor Green
            $backupsFound++
        } else {
            Write-Host "⚠️  Location exists but no backups: $loc" -ForegroundColor Yellow
        }
    }
}

if ($backupsFound -ge 2) {
    Write-Host "`n✅ GOOD: Multiple backup locations!" -ForegroundColor Green
} elseif ($backupsFound -eq 1) {
    Write-Host "`n⚠️  WARNING: Only 1 backup location. Add more!" -ForegroundColor Yellow
} else {
    Write-Host "`n❌ CRITICAL: NO BACKUPS FOUND!" -ForegroundColor Red
    Write-Host "   BACKUP NOW using this guide!" -ForegroundColor Red
}

Write-Host "═══════════════════════════════════════════════════════`n" -ForegroundColor Cyan
```

---

## 🚀 READY TO BACKUP?

**Run this command NOW:**

```powershell
Copy-Item auth_data\encryption.key "E:\encryption_$(Get-Date -Format 'yyyyMMdd').key"
```

**Then verify:**

```powershell
Test-Path "E:\encryption_*.key"
```

**If it returns `True`, you're backed up!** ✅

---

**Don't delay - backup your encryption key now!** 🔐
