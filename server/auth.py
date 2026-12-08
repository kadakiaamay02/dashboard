"""
Login for the dashboard: a password plus a 6-digit code from an authenticator app (TOTP).

Credentials live in auth.json next to this file (git-ignored). Create or change them with:
    python manage.py setup      # first time
    python manage.py password   # change the password (signs out every browser)
    python manage.py 2fa        # new authenticator secret (signs out every browser)
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from pathlib import Path

AUTH_PATH = Path(os.environ.get("DASHBOARD_AUTH", Path(__file__).resolve().parent / "auth.json"))
PBKDF2_ITERATIONS = 600_000

MAX_FAILS_PER_IP = 5          # then that address is locked out ...
MAX_FAILS_TOTAL = 25          # ... and past this many from anywhere, everyone is
LOCK_WINDOW = 15 * 60         # seconds


# --------------------------------------------------------------------------- storage

def load():
    try:
        return json.loads(AUTH_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save(data):
    tmp = AUTH_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, AUTH_PATH)


# --------------------------------------------------------------------------- passwords

def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def check_password(password, stored):
    try:
        _, iters, salt, want = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


# --------------------------------------------------------------------------- TOTP (RFC 6238)

def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_at(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


_last_counter = {"value": -1}
_totp_lock = threading.Lock()


def check_totp(secret, code, now=None):
    """Accepts the current code or the one either side (clock drift). Each code works only once."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != 6:
        return False
    counter = int((now or time.time()) // 30)
    with _totp_lock:
        for c in (counter - 1, counter, counter + 1):
            if c > _last_counter["value"] and hmac.compare_digest(totp_at(secret, c), code):
                _last_counter["value"] = c
                return True
    return False


def otpauth_uri(username, secret, issuer="Laezy Dashboard"):
    from urllib.parse import quote
    return f"otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"


# --------------------------------------------------------------------------- brute-force protection

_fails = {}          # ip -> [timestamps]
_fails_lock = threading.Lock()


def _prune(now):
    for ip in list(_fails):
        _fails[ip] = [t for t in _fails[ip] if now - t < LOCK_WINDOW]
        if not _fails[ip]:
            del _fails[ip]


def locked_out(ip):
    """Seconds until this address may try again (0 = allowed)."""
    now = time.time()
    with _fails_lock:
        _prune(now)
        mine = _fails.get(ip, [])
        total = sum(len(v) for v in _fails.values())
        if len(mine) >= MAX_FAILS_PER_IP:
            return int(LOCK_WINDOW - (now - mine[0])) + 1
        if total >= MAX_FAILS_TOTAL:
            oldest = min(t for v in _fails.values() for t in v)
            return int(LOCK_WINDOW - (now - oldest)) + 1
        return 0


def record_failure(ip):
    with _fails_lock:
        _fails.setdefault(ip, []).append(time.time())


def clear_failures(ip):
    with _fails_lock:
        _fails.pop(ip, None)
