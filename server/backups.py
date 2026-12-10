"""
Nightly backups of every Pi onto the USB drive plugged into the web Pi (mounted at /mnt/pi-backups by
remote/usb-drive.sh). Each backup is the same file deploy/migrate/backup.sh makes, so restore.sh can put
a Pi back from it:  /mnt/pi-backups/<pi id>/webpi-backup-<host>-<time>.tar  (+ .sha256)

Kept in data/backups.json (git-ignored):
  time   when the nightly round starts, "HH:MM" (default 03:30)
  keep   how many to keep per Pi (default 7)
  off    Pi ids left out
  last   per Pi: {at, ok, size, file, seconds, error}
  night  the date of the last nightly round (so it runs once)
"""
import datetime as dt
import json
import os
import re
import threading
import time
from pathlib import Path

MOUNT = "/mnt/pi-backups"
NAME_RE = re.compile(r"^webpi-backup-[\w.-]+-\d{8}-\d{4}\.tar$")
_path = None
_lock = threading.Lock()


def init(path):
    global _path
    _path = Path(path)
    _path.parent.mkdir(parents=True, exist_ok=True)


def load():
    try:
        d = json.loads(_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("time", "03:30")
    d.setdefault("keep", 7)
    d.setdefault("off", [])
    d.setdefault("last", {})
    return d


def update(fn):
    with _lock:
        d = load()
        r = fn(d)
        tmp = _path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
        tmp.replace(_path)
        return r if r is not None else d


def ready():
    """(ok, why not): the drive is mounted and writable."""
    if not os.path.ismount(MOUNT):
        return False, f"The backup drive isn't mounted at {MOUNT}. Plug it in, or set it up in Settings › Backups."
    if not os.access(MOUNT, os.W_OK):
        return False, f"The dashboard can't write to {MOUNT}."
    return True, None


def files(pi_id):
    """This Pi's backups on the drive, newest first: [{name, size, at}]"""
    d = Path(MOUNT) / pi_id
    try:
        out = [{"name": f.name, "size": f.stat().st_size, "at": f.stat().st_mtime}
               for f in d.iterdir() if f.is_file() and NAME_RE.match(f.name)]
    except OSError:
        return []
    return sorted(out, key=lambda x: -x["at"])


def prune(pi_id, keep):
    """Delete all but the newest `keep` backups of this Pi. Returns the names deleted."""
    gone = []
    for f in files(pi_id)[max(1, keep):]:
        for p in (Path(MOUNT) / pi_id / f["name"], Path(MOUNT) / pi_id / (f["name"] + ".sha256")):
            try:
                p.unlink()
            except OSError:
                pass
        gone.append(f["name"])
    return gone


def record(pi_id, info):
    update(lambda d: d["last"].__setitem__(pi_id, {**info, "at": time.time()}))


def due(now):
    """True once a night, at the set time (or within 2 hours after, if the dashboard was down then)."""
    d = load()
    try:
        h, m = (int(x) for x in d["time"].split(":"))
    except ValueError:
        h, m = 3, 30
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return d.get("night") != now.date().isoformat() and start <= now < start + dt.timedelta(hours=2)


def mark_night(now):
    update(lambda d: d.__setitem__("night", now.date().isoformat()))
