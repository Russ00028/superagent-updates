"""
github_storage.py - GitHub Repository as Database Storage Layer

This module provides a file storage interface that uses a GitHub repository
instead of local disk. Perfect for free hosting platforms like Render.com
that don't provide persistent disk storage.

Usage:
    from github_storage import GitHubStorage
    
    storage = GitHubStorage(
        token='ghp_xxxxxxxxxxxx',
        repo='username/repo-name',
        branch='main'
    )
    
    # Read JSON file
    data = storage.read_json('users.json')
    
    # Write JSON file (creates commit)
    storage.write_json('users.json', data, 
        commit_message='Updated users',
        author_name='admin')
    
    # Append to log file
    storage.append_log('audit.log', '2024-01-15 | admin | action')
"""
import base64
import json
import time
from datetime import datetime
from typing import Optional, Dict, Any
import requests


class GitHubStorageError(Exception):
    """Base exception for GitHub storage errors."""
    pass


class RateLimitError(GitHubStorageError):
    """GitHub API rate limit exceeded."""
    pass


class ConflictError(GitHubStorageError):
    """Concurrent modification conflict."""
    pass


class AuthenticationError(GitHubStorageError):
    """Invalid GitHub token or permissions."""
    pass


class GitHubStorage:
    """
    GitHub repository storage layer.
    
    Provides file read/write operations using GitHub API,
    with caching to minimize API calls.
    """
    
    def __init__(self, token: str, repo: str, branch: str = 'main'):
        """
        Initialize GitHub storage.
        
        Args:
            token: GitHub Personal Access Token (needs 'repo' scope)
            repo: Repository in format 'username/repo-name'
            branch: Git branch to use (default: main)
        """
        self.token = token
        self.repo = repo
        self.branch = branch
        self.base_url = f'https://api.github.com/repos/{repo}/contents'
        
        # Cache: filename -> {data, sha, timestamp}
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._cache_ttl = 60  # seconds
        
        # Log batching (append multiple lines before committing)
        self._log_buffer: Dict[str, list] = {}  # filepath -> [lines]
        self._log_buffer_max = 10  # commit after N lines
        
        print(f"✅ GitHub storage initialized: {repo} (branch: {branch})")
    
    def _headers(self) -> dict:
        """Get request headers with authentication."""
        return {
            'Authorization': f'token {self.token}',
            'Accept': 'application/vnd.github.v3+json',
            'User-Agent': 'SuperAgent-Master/1.0'
        }
    
    def _handle_response(self, response: requests.Response):
        """Handle API response and raise appropriate exceptions."""
        if response.status_code == 401:
            raise AuthenticationError('Invalid GitHub token or insufficient permissions')
        elif response.status_code == 403:
            # Check if rate limit
            if 'rate limit' in response.text.lower():
                raise RateLimitError('GitHub API rate limit exceeded')
            raise AuthenticationError('Access forbidden')
        elif response.status_code == 409:
            raise ConflictError('File was modified by another process')
        elif response.status_code >= 400:
            raise GitHubStorageError(f'GitHub API error: {response.status_code} - {response.text}')
    
    def _get_file(self, filepath: str) -> Optional[Dict[str, Any]]:
        """
        Get file from GitHub.
        
        Returns:
            Dict with 'content' (decoded), 'sha', 'size' or None if not found
        """
        url = f'{self.base_url}/{filepath}?ref={self.branch}'
        
        try:
            response = requests.get(url, headers=self._headers(), timeout=10)
            
            if response.status_code == 404:
                return None
            
            self._handle_response(response)
            
            data = response.json()
            # Decode base64 content
            content = base64.b64decode(data['content']).decode('utf-8')
            
            return {
                'content': content,
                'sha': data['sha'],
                'size': data['size']
            }
        except requests.RequestException as e:
            raise GitHubStorageError(f'Failed to fetch {filepath}: {e}')
    
    def _put_file(self, filepath: str, content: str, message: str, 
                  sha: Optional[str] = None, author_name: str = 'Master') -> str:
        """
        Create or update file in GitHub.
        
        Args:
            filepath: Path in repo
            content: File content (string)
            message: Commit message
            sha: Current file SHA (required for updates)
            author_name: Commit author name
        
        Returns:
            New file SHA
        """
        url = f'{self.base_url}/{filepath}'
        
        # Encode content to base64
        content_bytes = content.encode('utf-8')
        content_b64 = base64.b64encode(content_bytes).decode('utf-8')
        
        payload = {
            'message': message,
            'content': content_b64,
            'branch': self.branch,
            'author': {
                'name': author_name,
                'email': f'{author_name}@superagent.local'
            }
        }
        
        if sha:
            payload['sha'] = sha
        
        try:
            response = requests.put(url, headers=self._headers(), 
                                   json=payload, timeout=15)
            self._handle_response(response)
            
            data = response.json()
            return data['content']['sha']
        except requests.RequestException as e:
            raise GitHubStorageError(f'Failed to write {filepath}: {e}')
    
    def file_exists(self, filepath: str) -> bool:
        """Check if file exists in repository."""
        # Check cache first
        if filepath in self._cache:
            cached = self._cache[filepath]
            if time.time() - cached['timestamp'] < self._cache_ttl:
                return True
        
        # Check GitHub
        return self._get_file(filepath) is not None
    
    def read_json(self, filepath: str) -> dict:
        """
        Read and parse JSON file from GitHub.
        
        Uses cache if available and fresh.
        
        Args:
            filepath: Path to JSON file in repo
        
        Returns:
            Parsed JSON data as dict
        """
        # Check cache
        if filepath in self._cache:
            cached = self._cache[filepath]
            if time.time() - cached['timestamp'] < self._cache_ttl:
                return cached['data']
        
        # Fetch from GitHub
        file_data = self._get_file(filepath)
        if not file_data:
            # File doesn't exist, return empty structure
            return {}
        
        # Parse JSON
        try:
            data = json.loads(file_data['content'])
        except json.JSONDecodeError as e:
            raise GitHubStorageError(f'Invalid JSON in {filepath}: {e}')
        
        # Cache it
        self._cache[filepath] = {
            'data': data,
            'sha': file_data['sha'],
            'timestamp': time.time()
        }
        
        return data
    
    def write_json(self, filepath: str, data: dict, commit_message: str,
                   author_name: str = 'Master', max_retries: int = 3) -> bool:
        """
        Write JSON data to GitHub (creates commit).
        
        Uses optimistic locking - will retry if file was modified concurrently.
        
        Args:
            filepath: Path to JSON file in repo
            data: Data to write (will be JSON serialized)
            commit_message: Git commit message
            author_name: Commit author name
            max_retries: Max retry attempts on conflict
        
        Returns:
            True if successful
        """
        content = json.dumps(data, indent=2, ensure_ascii=False)
        
        for attempt in range(max_retries):
            try:
                # Get current SHA (needed for update)
                file_data = self._get_file(filepath)
                sha = file_data['sha'] if file_data else None
                
                # Write file
                new_sha = self._put_file(filepath, content, commit_message,
                                        sha=sha, author_name=author_name)
                
                # Clear cache
                self._cache.pop(filepath, None)
                
                return True
                
            except ConflictError:
                if attempt < max_retries - 1:
                    # Wait and retry
                    time.sleep(1)
                    continue
                raise GitHubStorageError(
                    f'Failed to write {filepath} after {max_retries} retries (conflict)'
                )
        
        return False
    
    def read_log(self, filepath: str, lines: int = 100) -> list:
        """
        Read last N lines from log file.
        
        Args:
            filepath: Path to log file
            lines: Number of lines to return (default: 100)
        
        Returns:
            List of log lines (most recent last)
        """
        file_data = self._get_file(filepath)
        if not file_data:
            return []
        
        all_lines = file_data['content'].strip().split('\n')
        return all_lines[-lines:] if lines else all_lines
    
    def append_log(self, filepath: str, line: str, 
                   commit_message: Optional[str] = None,
                   author_name: str = 'Master') -> bool:
        """
        Append line to log file.
        
        Buffers multiple appends to reduce commits (commits after 10 lines).
        
        Args:
            filepath: Path to log file
            line: Line to append (without newline)
            commit_message: Optional commit message (auto-generated if None)
            author_name: Commit author name
        
        Returns:
            True if committed, False if buffered
        """
        # Add to buffer
        if filepath not in self._log_buffer:
            self._log_buffer[filepath] = []
        
        self._log_buffer[filepath].append(line)
        
        # Commit if buffer is full
        if len(self._log_buffer[filepath]) >= self._log_buffer_max:
            return self._flush_log_buffer(filepath, commit_message, author_name)
        
        return False
    
    def _flush_log_buffer(self, filepath: str, 
                         commit_message: Optional[str] = None,
                         author_name: str = 'Master') -> bool:
        """Flush buffered log lines to GitHub."""
        if filepath not in self._log_buffer or not self._log_buffer[filepath]:
            return False
        
        lines_to_add = self._log_buffer[filepath]
        self._log_buffer[filepath] = []
        
        try:
            # Read current log
            file_data = self._get_file(filepath)
            if file_data:
                current_content = file_data['content'].rstrip('\n')
                sha = file_data['sha']
            else:
                current_content = ''
                sha = None
            
            # Append new lines
            new_lines = '\n'.join(lines_to_add)
            new_content = f'{current_content}\n{new_lines}' if current_content else new_lines
            
            # Commit
            if not commit_message:
                commit_message = f'audit: {len(lines_to_add)} entries'
            
            self._put_file(filepath, new_content, commit_message, 
                          sha=sha, author_name=author_name)
            
            return True
            
        except Exception as e:
            # On error, restore buffer
            self._log_buffer.setdefault(filepath, []).extend(lines_to_add)
            raise GitHubStorageError(f'Failed to flush log buffer for {filepath}: {e}')
    
    def flush_all_logs(self):
        """Flush all buffered logs (call on shutdown)."""
        for filepath in list(self._log_buffer.keys()):
            if self._log_buffer[filepath]:
                try:
                    self._flush_log_buffer(filepath)
                except Exception as e:
                    print(f"⚠️ Failed to flush log {filepath}: {e}")
    
    def clear_cache(self, filepath: Optional[str] = None):
        """
        Clear cache.
        
        Args:
            filepath: Clear specific file, or all if None
        """
        if filepath:
            self._cache.pop(filepath, None)
        else:
            self._cache.clear()
    
    def get_stats(self) -> dict:
        """Get storage statistics."""
        return {
            'repo': self.repo,
            'branch': self.branch,
            'cached_files': len(self._cache),
            'buffered_logs': sum(len(lines) for lines in self._log_buffer.values())
        }
