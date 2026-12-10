"""Wall frame: a screen in a room that shows the dashboard's status, opened with a read-only key.

A frame key can only read a short status summary (no IPs, no logs, no actions), so a screen on the wall
that anyone can touch can't change anything. Keys are stored hashed; the full key is shown once.
"""
import hashlib
import json
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
FILE = DATA_DIR / "frame.json"
_lock = threading.Lock()


def _blank():
    return {"keys": [], "night": None}


def load():
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return {**_blank(), **data}
    except (OSError, ValueError):
        return _blank()


def _save(data):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def create_key(name):
    key = "fk_" + secrets.token_urlsafe(24)
    entry = {"id": secrets.token_hex(4), "name": name, "hash": _hash(key), "created": time.time(),
             "last_seen": None, "last_ip": None}
    with _lock:
        data = load()
        data["keys"].append(entry)
        _save(data)
    return key, entry


def delete_key(key_id):
    with _lock:
        data = load()
        before = len(data["keys"])
        data["keys"] = [k for k in data["keys"] if k["id"] != key_id]
        _save(data)
    return len(data["keys"]) < before


def check(key, ip=None):
    """The key's entry if it's valid. Notes when it was last used, at most once a minute (no disk churn)."""
    if not key or not key.startswith("fk_") or len(key) > 100:
        return None
    h = _hash(key)
    data = load()
    for k in data["keys"]:
        if secrets.compare_digest(k["hash"], h):
            now = time.time()
            if not k.get("last_seen") or now - k["last_seen"] > 60 or k.get("last_ip") != ip:
                with _lock:
                    fresh = load()
                    for f in fresh["keys"]:
                        if f["id"] == k["id"]:
                            f["last_seen"], f["last_ip"] = now, ip
                    _save(fresh)
            return k
    return None


def public_keys():
    return [{k2: v for k2, v in k.items() if k2 != "hash"} for k in load()["keys"]]


def set_night(night):
    """night: {"off": "HH:MM", "on": "HH:MM"} or None to keep the screen on all the time."""
    with _lock:
        data = load()
        data["night"] = night
        _save(data)


def _minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def screen_on(now=None):
    """False during the night hours (which may run past midnight)."""
    night = load().get("night")
    if not night:
        return True
    now = now or datetime.now()
    t = now.hour * 60 + now.minute
    off, on = _minutes(night["off"]), _minutes(night["on"])
    if off == on:
        return True
    asleep = (off <= t < on) if off < on else (t >= off or t < on)
    return not asleep
