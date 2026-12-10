"""
Signed-in devices. Each sign-in gets an id here, kept in the browser's session cookie, so you can see
where you're signed in and sign any of those out (or all but this one).

Kept in data/sessions.json (git-ignored): id -> {created, seen, ip, ua, how}. A sign-in is forgotten
after 12 hours without a visit, the same as the cookie.
"""
import json
import secrets
import threading
import time
from pathlib import Path

LIFETIME = 12 * 3600
_path = None
_lock = threading.Lock()
_cache = None


def init(path):
    global _path
    _path = Path(path)
    _path.parent.mkdir(parents=True, exist_ok=True)


def _load():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {}
    return _cache


def _save():
    tmp = _path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cache, indent=2) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(_path)


def _prune(d):
    now = time.time()
    for k in [k for k, v in d.items() if now - v.get("seen", 0) > LIFETIME]:
        del d[k]


def start(ip, ua, how):
    with _lock:
        d = _load()
        _prune(d)
        sid = secrets.token_urlsafe(18)
        d[sid] = {"created": time.time(), "seen": time.time(), "ip": ip, "ua": (ua or "")[:300], "how": how}
        _save()
        return sid


def valid(sid, ip=None, ua=None):
    """Is this sign-in still on the list? Notes the visit (at most once a minute, to spare the card)."""
    if not sid:
        return False
    with _lock:
        d = _load()
        s = d.get(sid)
        if not s or time.time() - s.get("seen", 0) > LIFETIME:
            return False
        if time.time() - s["seen"] > 60:
            s["seen"] = time.time()
            if ip:
                s["ip"] = ip
            _save()
        return True


def end(sid):
    with _lock:
        if _load().pop(sid, None) is not None:
            _save()


def end_others(keep):
    with _lock:
        d = _load()
        n = len(d)
        for k in [k for k in d if k != keep]:
            del d[k]
        _save()
        return n - len(d)


def end_all():
    with _lock:
        _load().clear()
        _save()


def listing(current):
    with _lock:
        d = _load()
        _prune(d)
        return sorted(({"id": k, "current": k == current, **{x: v.get(x) for x in ("created", "seen", "ip", "ua", "how")}}
                       for k, v in d.items()), key=lambda x: -x["seen"])
