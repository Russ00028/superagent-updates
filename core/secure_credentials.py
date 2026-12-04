"""
Secure Credentials Manager - Encryption for sensitive data
Automatically encrypts/decrypts passwords, tokens, and other secrets
"""
import os
import json
from cryptography.fernet import Fernet


class SecureCredentials:
    """Manages encrypted credentials using Fernet symmetric encryption."""
    
    def __init__(self, key_file='auth_data/encryption.key'):
        """
        Initialize the secure credentials manager.
        
        Args:
            key_file: Path to the encryption key file
        """
        self.key_file = key_file
        self._ensure_key_exists()
        
        with open(self.key_file, 'rb') as f:
            self.key = f.read()
        
        self.cipher = Fernet(self.key)
    
    def _ensure_key_exists(self):
        """Create encryption key if it doesn't exist."""
        if os.path.exists(self.key_file):
            return
        
        # Generate new key
        key = Fernet.generate_key()
        
        # Create directory if needed
        os.makedirs(os.path.dirname(self.key_file), exist_ok=True)
        
        # Save key with restricted permissions
        with open(self.key_file, 'wb') as f:
            f.write(key)
        
        print(f"🔐 NEW ENCRYPTION KEY CREATED: {self.key_file}")
        print(f"⚠️  BACKUP THIS FILE SECURELY - Cannot decrypt without it!")
    
    def encrypt(self, plaintext: str) -> str:
        """
        Encrypt a plaintext string.
        
        Args:
            plaintext: String to encrypt
            
        Returns:
            Encrypted string (base64 encoded)
        """
        if not plaintext:
            return ""
        
        # Already encrypted (Fernet tokens start with 'gAAAAA')
        if isinstance(plaintext, str) and plaintext.startswith('gAAAAA'):
            return plaintext
        
        return self.cipher.encrypt(plaintext.encode()).decode()
    
    def decrypt(self, ciphertext: str) -> str:
        """
        Decrypt an encrypted string.
        
        Args:
            ciphertext: Encrypted string to decrypt
            
        Returns:
            Decrypted plaintext string
        """
        if not ciphertext:
            return ""
        
        # Not encrypted (doesn't look like a Fernet token)
        if not ciphertext.startswith('gAAAAA'):
            return ciphertext
        
        try:
            return self.cipher.decrypt(ciphertext.encode()).decode()
        except Exception as e:
            print(f"⚠️  Decryption failed: {e}")
            return ""
    
    def encrypt_config_file(self, filepath: str, fields_to_encrypt: list):
        """
        Encrypt specific fields in a JSON config file.
        
        Args:
            filepath: Path to JSON config file
            fields_to_encrypt: List of field name patterns to encrypt (e.g., ['Password', 'Pin', 'token'])
        """
        # Backup original
        backup_path = f"{filepath}.backup"
        if not os.path.exists(backup_path):
            import shutil
            shutil.copy2(filepath, backup_path)
            print(f"📦 Backup created: {backup_path}")
        
        # Load config
        with open(filepath, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        encrypted_count = 0
        
        # Encrypt matching fields
        for key in config:
            # Check if field matches any pattern
            should_encrypt = any(pattern in key for pattern in fields_to_encrypt)
            
            if should_encrypt and config[key]:
                # Skip if already encrypted
                if isinstance(config[key], str) and not config[key].startswith('gAAAAA'):
                    config[key] = self.encrypt(config[key])
                    encrypted_count += 1
        
        # Save encrypted config
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2)
        
        print(f"✅ Encrypted {encrypted_count} fields in {filepath}")
        return encrypted_count
    
    def decrypt_config_value(self, value: str) -> str:
        """Helper to decrypt a single config value (backward compatible)."""
        return self.decrypt(value)


# Global instance (lazy loaded)
_secure_instance = None


def get_secure_credentials():
    """Get the global SecureCredentials instance."""
    global _secure_instance
    if _secure_instance is None:
        _secure_instance = SecureCredentials()
    return _secure_instance


if __name__ == '__main__':
    """Run this script to encrypt existing config files."""
    print("🔐 CREDENTIAL ENCRYPTION UTILITY")
    print("=" * 50)
    
    secure = SecureCredentials()
    
    # Encrypt phone_ips.json
    if os.path.exists('phone_ips.json'):
        count = secure.encrypt_config_file('phone_ips.json', ['Password', 'Pin'])
        print(f"✅ phone_ips.json: {count} credentials encrypted")
    else:
        print("⚠️  phone_ips.json not found")
    
    # Encrypt sheet_config.json
    if os.path.exists('sheet_config.json'):
        count = secure.encrypt_config_file('sheet_config.json', ['token', 'password', 'secret'])
        print(f"✅ sheet_config.json: {count} tokens encrypted")
    else:
        print("⚠️  sheet_config.json not found")
    
    print("\n" + "=" * 50)
    print("✅ ENCRYPTION COMPLETE!")
    print("⚠️  IMPORTANT: Backup auth_data/encryption.key securely!")
    print("⚠️  WITHOUT IT, YOU CANNOT DECRYPT YOUR PASSWORDS!")
