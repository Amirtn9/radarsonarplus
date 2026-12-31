"""Write-only runtime vault for global IP intelligence credentials.

The bot and web service share SONAR_STATE_DIR and the existing encryption key.
Only encrypted bytes reach disk. Runtime overrides supersede legacy environment
keys; explicit clearing suppresses the old key. No value is returned to the UI.
"""
from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path

import settings

PROVIDERS = {
    'proxycheck': ('ProxyCheck.io', 'SONAR_PROXYCHECK_API_KEY', 'https://proxycheck.io/'),
    'ipqs': ('IPQualityScore', 'SONAR_IPQS_API_KEY', 'https://www.ipqualityscore.com/create-account'),
    'abuseipdb': ('AbuseIPDB', 'SONAR_ABUSEIPDB_API_KEY', 'https://www.abuseipdb.com/register'),
    'ipinfo': ('IPinfo', 'SONAR_IPINFO_TOKEN', 'https://ipinfo.io/signup'),
    'iplocation': ('IPLocation.net', 'SONAR_IPLOCATION_API_KEY', 'https://api.iplocation.net/create-api-key'),
}
_MAX = 32768


class VaultUnavailable(RuntimeError):
    """Safe, non-secret error for callers and logs."""


def _paths():
    root = Path(settings.STATE_DIR)
    return root, root / 'ip_provider_keys.enc', root / '.ip_provider_keys.lock'


def _private_fd(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            info.st_uid != os.geteuid() or info.st_mode & 0o077):
        os.close(fd)
        raise VaultUnavailable('Private credential storage is unavailable')
    return fd


def _cipher():
    from cryptography.fernet import Fernet
    # Read the existing key without any create-on-missing path; even a race on
    # a missing key must not create a replacement that breaks SSH credentials.
    try:
        fd=_private_fd(settings.KEY_FILE,os.O_RDONLY)
        with os.fdopen(fd,'rb') as stream:
            key=stream.read(4097).strip()
        return Fernet(key)
    except Exception:
        raise VaultUnavailable('Application encryption key is unavailable') from None


def valid_key(value):
    return (isinstance(value, str) and 1 <= len(value) <= 512 and
            all(33 <= ord(c) <= 126 for c in value))


def _read():
    _, path, _ = _paths()
    try:
        fd = _private_fd(path, os.O_RDONLY)
    except FileNotFoundError:
        return {}
    try:
        with os.fdopen(fd, 'rb') as stream:
            data = stream.read(_MAX + 1)
        if not data or len(data) > _MAX:
            raise ValueError
        raw = json.loads(_cipher().decrypt(data))
        if not isinstance(raw, dict) or any(k not in PROVIDERS or v is not None and not valid_key(v) for k,v in raw.items()):
            raise ValueError
        return raw
    except Exception:
        raise VaultUnavailable('Private credential storage cannot be opened') from None


def credentials():
    """Return a server-only snapshot; never serialize this object over HTTP."""
    try:
        overrides = _read()
    except (OSError, VaultUnavailable):
        return {slug:('', 'unavailable') for slug in PROVIDERS}
    resolved = {}
    for slug, (_, env, _) in PROVIDERS.items():
        if slug in overrides:
            value = overrides[slug]
            resolved[slug] = (value or '', 'managed' if value else 'cleared')
        else:
            value = os.getenv(env, '').strip()
            resolved[slug] = (value, 'environment' if value else 'not_configured')
    return resolved


def statuses():
    snapshot = credentials()
    return [{'id':slug, 'name':name, 'status':snapshot[slug][1], 'signup_url':url}
            for slug,(name,_,url) in PROVIDERS.items()]


def update_key(slug, action, value=None):
    """Atomic cross-process update; unknown provider/action or corrupt vault fails closed."""
    if slug not in PROVIDERS or action not in ('save','clear','environment'):
        raise ValueError('Invalid provider or action')
    if action == 'save' and not valid_key(value):
        raise ValueError('Enter a non-empty API key without spaces (up to 512 characters)')
    if action != 'save' and value is not None:
        raise ValueError('Unexpected key value')
    root, path, lock = _paths()
    temp = None
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink():
            raise VaultUnavailable('Private credential storage is unavailable')
        fd = _private_fd(lock, os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = _read()
            if action == 'environment':
                data.pop(slug, None)
            else:
                data[slug] = value if action == 'save' else None
            encrypted = _cipher().encrypt(json.dumps(data, separators=(',', ':')).encode('utf-8'))
            with tempfile.NamedTemporaryFile(dir=root, prefix='.ipkeys-', delete=False) as stream:
                temp = stream.name
                os.fchmod(stream.fileno(), 0o600)
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            temp = None
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try: os.fsync(directory)
            finally: os.close(directory)
        finally:
            os.close(fd)
    except (OSError, VaultUnavailable, RuntimeError, ValueError):
        raise VaultUnavailable('Private credential storage could not be updated') from None
    finally:
        if temp:
            try: os.unlink(temp)
            except OSError: pass
    return statuses()
