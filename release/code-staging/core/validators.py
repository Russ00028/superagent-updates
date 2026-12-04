"""
Input Validation & Sanitization - Security Layer
Prevents injection attacks and validates user input
"""
import re
import ipaddress


def validate_device_ip(ip_string: str) -> bool:
    """
    Validate device IP/serial to prevent command injection.
    
    Accepts:
    - Valid IPv4 addresses (192.168.1.100)
    - ADB serials (alphanumeric + colon, typically 14940255AM016752)
    - localhost patterns
    
    Args:
        ip_string: IP address or ADB serial to validate
        
    Returns:
        True if valid, False otherwise
    """
    if not ip_string or not isinstance(ip_string, str):
        return False
    
    ip_string = ip_string.strip()
    
    # Empty is invalid
    if not ip_string:
        return False
    
    # Check for shell metacharacters (injection attempt)
    dangerous_chars = [';', '&', '|', '$', '`', '(', ')', '<', '>', '\n', '\r']
    if any(char in ip_string for char in dangerous_chars):
        return False
    
    # Allow localhost
    if ip_string.lower() in ('localhost', '127.0.0.1', '::1'):
        return True
    
    # Try to parse as IP address
    try:
        ipaddress.ip_address(ip_string)
        return True
    except ValueError:
        pass
    
    # Allow ADB serials (alphanumeric, underscore, colon, dot, hyphen)
    # Typical format: 14940255AM016752 or emulator-5554 or 192.168.1.100:5555
    if re.match(r'^[a-zA-Z0-9._:-]+$', ip_string):
        # Additional check: not too long (max 50 chars for ADB serial)
        if len(ip_string) <= 50:
            return True
    
    return False


def validate_bank_name(bank: str) -> bool:
    """
    Validate bank name to prevent injection.
    
    Args:
        bank: Bank name to validate
        
    Returns:
        True if valid, False otherwise
    """
    if not bank or not isinstance(bank, str):
        return False
    
    bank = bank.strip().lower()
    
    # Whitelist of known banks
    valid_banks = {
        'bca', 'bni', 'bri', 'mandiri', 'mdr', 'dnm', 'cimb', 'bsi',
        'dana', 'ovo', 'gopay', 'linkaja', 'shopeepay', 'sakuku',
        'seabank', 'jago', 'bnc', 'permata', 'danamon'
    }
    
    return bank in valid_banks


def validate_amount(amount) -> bool:
    """
    Validate transaction amount.
    
    Args:
        amount: Amount to validate (can be int, float, or string)
        
    Returns:
        True if valid positive number, False otherwise
    """
    try:
        amt = float(amount)
        return 0 < amt < 100_000_000_000  # Max 100 billion
    except (ValueError, TypeError):
        return False


def validate_account_number(account: str) -> bool:
    """
    Validate bank account number format.
    
    Args:
        account: Account number to validate
        
    Returns:
        True if valid, False otherwise
    """
    if not account or not isinstance(account, str):
        return False
    
    account = account.strip()
    
    # Bank accounts are typically 10-20 digits
    if not re.match(r'^\d{6,20}$', account):
        return False
    
    return True


def validate_name(name: str) -> bool:
    """
    Validate account holder name.
    
    Args:
        name: Name to validate
        
    Returns:
        True if valid, False otherwise
    """
    if not name or not isinstance(name, str):
        return False
    
    name = name.strip()
    
    # Must be 2-100 characters
    if len(name) < 2 or len(name) > 100:
        return False
    
    # Allow letters, spaces, dots, apostrophes, hyphens
    if not re.match(r'^[a-zA-Z\s.\'-]+$', name):
        return False
    
    return True


def sanitize_adb_command(device_ip: str) -> str:
    """
    Sanitize device IP for use in ADB commands.
    Raises ValueError if invalid.
    
    Args:
        device_ip: Device IP or serial to sanitize
        
    Returns:
        Sanitized device IP/serial
        
    Raises:
        ValueError: If device IP is invalid or dangerous
    """
    if not validate_device_ip(device_ip):
        raise ValueError(f"Invalid or dangerous device IP/serial: {device_ip}")
    
    return device_ip.strip()


def validate_port(port) -> bool:
    """
    Validate network port number.
    
    Args:
        port: Port number to validate
        
    Returns:
        True if valid, False otherwise
    """
    try:
        p = int(port)
        return 1 <= p <= 65535
    except (ValueError, TypeError):
        return False


def validate_ticket_number(ticket: str) -> bool:
    """
    Validate ticket/transaction ID format.
    
    Args:
        ticket: Ticket number to validate
        
    Returns:
        True if valid, False otherwise
    """
    if not ticket or not isinstance(ticket, str):
        return False
    
    ticket = ticket.strip()
    
    # Alphanumeric, underscore, hyphen only, 3-50 chars
    if not re.match(r'^[a-zA-Z0-9_-]{3,50}$', ticket):
        return False
    
    return True


# Quick validation wrapper for Flask routes
def validate_request_data(data: dict, rules: dict) -> tuple:
    """
    Validate request data against rules.
    
    Args:
        data: Request data dictionary
        rules: Validation rules {field: validator_function}
        
    Returns:
        (is_valid: bool, error_message: str)
    
    Example:
        is_valid, error = validate_request_data(
            request.json,
            {
                'device_ip': validate_device_ip,
                'bank': validate_bank_name,
                'amount': validate_amount
            }
        )
    """
    if not data or not isinstance(data, dict):
        return False, "Invalid request data"
    
    for field, validator in rules.items():
        if field not in data:
            return False, f"Missing required field: {field}"
        
        if not validator(data[field]):
            return False, f"Invalid {field}: {data[field]}"
    
    return True, ""


# Convenience validators for common patterns
def is_safe_string(s: str, max_length: int = 255) -> bool:
    """Check if string is safe (no control characters, reasonable length)."""
    if not s or not isinstance(s, str):
        return False
    
    if len(s) > max_length:
        return False
    
    # No control characters except space, tab, newline
    if any(ord(c) < 32 and c not in (' ', '\t', '\n') for c in s):
        return False
    
    return True
