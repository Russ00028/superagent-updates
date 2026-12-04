"""
config.py - Environment Configuration for Master Dashboard

Centralizes environment variable handling and validation for production deployment.

Usage:
    from config import Config
    
    if Config.is_production():
        # Production behavior
        
    token = Config.get_github_token()
"""
import os
import sys


class ConfigError(Exception):
    """Configuration error."""
    pass


class Config:
    """Environment configuration manager for Master Dashboard."""
    
    @staticmethod
    def is_production() -> bool:
        """Check if running in production environment."""
        return os.environ.get('ENVIRONMENT', '').lower() == 'production'
    
    @staticmethod
    def is_development() -> bool:
        """Check if running in development environment."""
        return not Config.is_production()
    
    @staticmethod
    def get_port() -> int:
        """
        Get server port.
        
        Returns:
            Port number (default: 9091 for dev, from PORT env var for production)
        """
        return int(os.environ.get('PORT', 9091))
    
    @staticmethod
    def get_github_token() -> str:
        """
        Get GitHub Personal Access Token.
        
        Returns:
            GitHub token (required in production)
        
        Raises:
            ConfigError: If token missing in production
        """
        token = os.environ.get('GITHUB_TOKEN', '')
        if Config.is_production() and not token:
            raise ConfigError('GITHUB_TOKEN environment variable is required in production')
        return token
    
    @staticmethod
    def get_github_repo() -> str:
        """
        Get GitHub repository in format 'username/repo-name'.
        
        Returns:
            Repository path (required in production)
        
        Raises:
            ConfigError: If repo missing in production
        """
        repo = os.environ.get('GITHUB_REPO', '')
        if Config.is_production() and not repo:
            raise ConfigError('GITHUB_REPO environment variable is required in production')
        return repo
    
    @staticmethod
    def get_github_branch() -> str:
        """
        Get GitHub branch name.
        
        Returns:
            Branch name (default: main)
        """
        return os.environ.get('GITHUB_BRANCH', 'main')
    
    @staticmethod
    def get_sync_token() -> str:
        """
        Get Master-Node sync token.
        
        Returns:
            Sync token (empty string if not set)
        """
        token = os.environ.get('MASTER_SYNC_TOKEN', '')
        if Config.is_production() and not token:
            print('⚠️ WARNING: MASTER_SYNC_TOKEN not set - Nodes will not be able to sync')
        return token
    
    @staticmethod
    def get_master_name() -> str:
        """
        Get Master dashboard name.
        
        Returns:
            Dashboard name (default: MPOPLAY MASTER)
        """
        return os.environ.get('MASTER_NAME', 'MPOPLAY MASTER')
    
    @staticmethod
    def get_secret_key() -> bytes:
        """
        Get Flask secret key.
        
        Returns:
            Secret key as bytes
        """
        key = os.environ.get('SECRET_KEY', '')
        if key:
            return key.encode('utf-8')
        
        # In production, this should be set
        if Config.is_production():
            print('⚠️ WARNING: SECRET_KEY not set - generating random key (sessions will not persist across restarts)')
        
        # Generate random key (not persistent!)
        import secrets
        return secrets.token_bytes(32)
    
    @staticmethod
    def github_enabled() -> bool:
        """
        Check if GitHub storage is enabled.
        
        Returns:
            True if GITHUB_TOKEN and GITHUB_REPO are set
        """
        return bool(os.environ.get('GITHUB_TOKEN') and os.environ.get('GITHUB_REPO'))
    
    @staticmethod
    def validate():
        """
        Validate required environment variables.
        
        Raises:
            ConfigError: If validation fails
        """
        errors = []
        
        if Config.is_production():
            # Required in production
            if not Config.get_github_token():
                errors.append('GITHUB_TOKEN is required in production')
            if not Config.get_github_repo():
                errors.append('GITHUB_REPO is required in production')
            
            # Recommended in production
            if not os.environ.get('MASTER_SYNC_TOKEN'):
                print('⚠️ WARNING: MASTER_SYNC_TOKEN is recommended for Node sync')
            if not os.environ.get('SECRET_KEY'):
                print('⚠️ WARNING: SECRET_KEY is recommended for persistent sessions')
        
        if errors:
            print('❌ Configuration validation failed:')
            for err in errors:
                print(f'   - {err}')
            raise ConfigError('\n'.join(errors))
        
        print('✅ Configuration validated')
    
    @staticmethod
    def print_config():
        """Print current configuration (for debugging)."""
        print('=' * 60)
        print('Configuration:')
        print(f'  Environment: {("PRODUCTION" if Config.is_production() else "DEVELOPMENT")}')
        print(f'  Port: {Config.get_port()}')
        print(f'  Master Name: {Config.get_master_name()}')
        print(f'  GitHub Enabled: {Config.github_enabled()}')
        if Config.github_enabled():
            print(f'  GitHub Repo: {Config.get_github_repo()}')
            print(f'  GitHub Branch: {Config.get_github_branch()}')
        print(f'  Sync Token: {"SET" if Config.get_sync_token() else "NOT SET"}')
        print(f'  Secret Key: {"SET" if os.environ.get("SECRET_KEY") else "GENERATED"}')
        print('=' * 60)
