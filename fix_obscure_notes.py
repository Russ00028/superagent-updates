#!/usr/bin/env python3
"""
Fix OBSCURE notes to use hold_note action instead of send.
This ensures OBSCURE notes are held for MANUAL BOT processing only, NOT MPay.

Version: 2.3.2 fix
"""
import re
import shutil
from pathlib import Path

def backup_file(filepath):
    """Create backup of original file"""
    backup_path = f"{filepath}.backup_before_v232"
    shutil.copy2(filepath, backup_path)
    print(f"✅ Backup created: {backup_path}")
    return backup_path

def fix_obscure_notes(filepath):
    """Fix all OBSCURE note actions in wd_agent.py"""
    
    print(f"\n🔧 Fixing OBSCURE notes in {filepath}...")
    
    # Read the file
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
    
    original_content = content
    fixes_applied = 0
    
    # Fix 1: Line ~3407 - action = "send" if is_obscure_note
    pattern1 = r'action = "send" if is_obscure_note else \("auto_approve_repeat" if is_repeat_auto_eligible else "send"\)'
    replacement1 = r'action = "hold_note" if is_obscure_note else ("auto_approve_repeat" if is_repeat_auto_eligible else "send")'
    
    new_content, count1 = re.subn(pattern1, replacement1, content)
    if count1 > 0:
        content = new_content
        fixes_applied += count1
        print(f"  ✅ Fixed {count1} occurrence(s) of pattern 1 (lines ~3407, 7919, 8460)")
    
    # Fix 2: Line ~4812 - if is_obscure_note: action = "send"
    pattern2 = r'if is_obscure_note:\s+action = "send"'
    replacement2 = 'if is_obscure_note:\n                action = "hold_note"'
    
    new_content, count2 = re.subn(pattern2, replacement2, content)
    if count2 > 0:
        content = new_content
        fixes_applied += count2
        print(f"  ✅ Fixed {count2} occurrence(s) of pattern 2 (line ~4812)")
    
    # Fix 3: Line ~6772 - "action": "send" if is_obscure_note in dict
    pattern3 = r'"action": "send" if is_obscure_note else \("hold_note" if is_hold_note'
    replacement3 = '"action": "hold_note" if is_obscure_note else ("hold_note" if is_hold_note'
    
    new_content, count3 = re.subn(pattern3, replacement3, content)
    if count3 > 0:
        content = new_content
        fixes_applied += count3
        print(f"  ✅ Fixed {count3} occurrence(s) of pattern 3 (line ~6772)")
    
    if fixes_applied == 0:
        print("  ⚠️  No patterns found to fix (may already be fixed)")
        return False
    
    # Write the fixed content
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(content)
    
    print(f"\n✅ Successfully applied {fixes_applied} fix(es) to {filepath}")
    return True

def verify_fixes(filepath):
    """Verify that fixes were applied correctly"""
    print(f"\n🔍 Verifying fixes in {filepath}...")
    
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
    
    # Check for any remaining "send" with obscure_note
    bad_pattern1 = r'action = "send" if is_obscure_note'
    bad_pattern2 = r'if is_obscure_note:\s+action = "send"'
    bad_pattern3 = r'"action": "send" if is_obscure_note'
    
    issues = []
    
    if re.search(bad_pattern1, content):
        issues.append("Pattern 1: action = \"send\" if is_obscure_note still exists")
    
    if re.search(bad_pattern2, content):
        issues.append("Pattern 2: if is_obscure_note: action = \"send\" still exists")
    
    if re.search(bad_pattern3, content):
        issues.append("Pattern 3: \"action\": \"send\" if is_obscure_note still exists")
    
    if issues:
        print("  ❌ Verification FAILED:")
        for issue in issues:
            print(f"     - {issue}")
        return False
    
    # Check that hold_note is used
    good_pattern = r'("hold_note"|"hold_note") if is_obscure_note'
    if re.search(good_pattern, content):
        print("  ✅ Verification PASSED: OBSCURE notes now use hold_note action")
        return True
    else:
        print("  ⚠️  Could not verify hold_note usage")
        return False

def main():
    print("╔═══════════════════════════════════════════════════════════════╗")
    print("║                                                               ║")
    print("║         🔧 FIX OBSCURE NOTES - v2.3.2 UPDATE 🔧              ║")
    print("║                                                               ║")
    print("╚═══════════════════════════════════════════════════════════════╝")
    
    filepath = Path("wd_agent.py")
    
    if not filepath.exists():
        print(f"\n❌ ERROR: {filepath} not found!")
        print("   Please run this script from the Superagentv3 directory.")
        return 1
    
    print(f"\n📂 Working on: {filepath.absolute()}")
    
    # Create backup
    backup_path = backup_file(filepath)
    
    # Apply fixes
    success = fix_obscure_notes(filepath)
    
    if not success:
        print("\n⚠️  No changes made. File may already be fixed.")
        return 0
    
    # Verify fixes
    if verify_fixes(filepath):
        print("\n╔═══════════════════════════════════════════════════════════════╗")
        print("║                                                               ║")
        print("║              ✅ FIXES APPLIED SUCCESSFULLY! ✅                ║")
        print("║                                                               ║")
        print("╚═══════════════════════════════════════════════════════════════╝")
        
        print("\n📋 WHAT WAS FIXED:")
        print("  • OBSCURE notes now use action='hold_note' instead of 'send'")
        print("  • OBSCURE tickets will be held for MANUAL BOT verification")
        print("  • OBSCURE tickets will NOT auto-process through MPay")
        print("  • Behavior now matches HOLD notes")
        
        print(f"\n💾 BACKUP:")
        print(f"  Original file saved to: {backup_path}")
        print(f"  To restore: copy {backup_path} to wd_agent.py")
        
        print("\n🚀 NEXT STEPS:")
        print("  1. Test: py -m py_compile wd_agent.py")
        print("  2. Update version to 2.3.2")
        print("  3. Build: .\\build-all-v2.ps1")
        print("  4. Publish to GitHub")
        
        return 0
    else:
        print("\n❌ Verification failed. Please check manually.")
        return 1

if __name__ == "__main__":
    import sys
    sys.exit(main())
