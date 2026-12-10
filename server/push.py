"""
Phone notifications (Web Push) for real problems: a website down, a Pi offline, a service failed,
a deploy failed, a certificate about to expire. Tapping one opens the dashboard on Fix it.

Kept in data/push.json (git-ignored):
  vapid    this server's key pair (made once; phones trust notifications signed with it)
  subs     the phones and browsers that turned notifications on
  events   which kinds to send (all on by default)
  open     problems already announced, so a restart doesn't announce them again
  sent     when each once-a-day notice was last sent

Everything here is best effort: a phone that's off just gets it later, one that unsubscribed is dropped.
"""
import base64
import json
import threading
import time
from pathlib import Path

EVENTS = {
    "site_down": "A website goes down (and comes back)",
    "pi_service": "A Pi goes offline or a service fails",
    "deploy_failed": "A deploy fails or is rolled back",
    "cert": "A certificate has under 14 days left",
    "backup_failed": "A nightly backup fails",
}

_path = None
_lock = threading.Lock()
_streaks = {}          # key -> consecutive bad checks, in memory only


def init(path):
    global _path
    _path = Path(path)
    _path.parent.mkdir(parents=True, exist_ok=True)


def load():
    try:
        return json.loads(_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d):
    tmp = _path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(_path)


def update(fn):
    with _lock:
        d = load()
        r = fn(d)
        _save(d)
        return r if r is not None else d


def public_key():
    """The application server key phones subscribe with (base64url, uncompressed P-256 point)."""
    d = load()
    if not (d.get("vapid") or {}).get("private_pem"):
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid01
        v = Vapid01()
        v.generate_keys()
        pem = v.private_pem().decode()
        raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        pub = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        d = update(lambda x: x.__setitem__("vapid", {"private_pem": pem, "public": pub}))
    return d["vapid"]["public"]


def events_on(d=None):
    d = d or load()
    return {k: (d.get("events") or {}).get(k, True) for k in EVENTS}


def subscribe(sub, label):
    if not isinstance(sub, dict) or not str(sub.get("endpoint", "")).startswith("https://") or \
            not isinstance(sub.get("keys"), dict) or not sub["keys"].get("p256dh") or not sub["keys"].get("auth"):
        raise ValueError("That doesn't look like a push subscription")
    entry = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]},
             "label": str(label or "This device")[:60], "created": time.time()}

    def f(d):
        d["subs"] = [s for s in d.get("subs") or [] if s["endpoint"] != entry["endpoint"]] + [entry]
    update(f)


def unsubscribe(endpoint):
    update(lambda d: d.__setitem__("subs", [s for s in d.get("subs") or [] if s["endpoint"] != endpoint]))


def send(title, body, url="/", tag=None, event=None, wait=False):
    """Send to every subscribed device (in the background unless wait). Returns how many it reached when waiting."""
    d = load()
    if event and not events_on(d).get(event, True):
        return 0
    subs = d.get("subs") or []
    if not subs or not (d.get("vapid") or {}).get("private_pem"):
        return 0
    # Angular's service worker shows this itself, and on a tap opens (or focuses) the dashboard at `url`
    payload = json.dumps({"notification": {
        "title": title, "body": body, "icon": "/app-icons/icon-192.png", "tag": tag or title, "renotify": True,
        "data": {"onActionClick": {"default": {"operation": "navigateLastFocusedOrOpen", "url": url}}},
    }})

    def go():
        from pywebpush import WebPushException, webpush
        from py_vapid import Vapid01
        vapid = Vapid01.from_pem(d["vapid"]["private_pem"].encode())
        ok, gone = 0, []
        for s in subs:
            try:
                webpush({"endpoint": s["endpoint"], "keys": s["keys"]}, payload, vapid_private_key=vapid,
                        vapid_claims={"sub": d.get("contact") or "mailto:admin@localhost"}, ttl=6 * 3600, timeout=15)
                ok += 1
            except WebPushException as e:
                code = getattr(e.response, "status_code", None)
                if code in (404, 410):              # the browser dropped this subscription
                    gone.append(s["endpoint"])
                print(f"push to {s['label']} failed: {code} {e}")
            except Exception as e:
                print(f"push to {s['label']} failed: {e}")
        if gone:
            update(lambda x: x.__setitem__("subs", [s for s in x.get("subs") or [] if s["endpoint"] not in gone]))
        return ok

    if wait:
        return go()
    threading.Thread(target=go, daemon=True).start()
    return len(subs)


# ------------------------------------------------------------------ watching for changes

def _open(key, info=None):
    """Mark a problem announced. Returns False if it already was (so it isn't announced twice)."""
    def f(d):
        op = d.setdefault("open", {})
        if key in op:
            return False
        op[key] = {"since": time.time(), **(info or {})}
        return True
    return update(f)


def _close(key):
    """Mark a problem over. Returns when it started, or None if it was never announced."""
    def f(d):
        return (d.setdefault("open", {}).pop(key, None) or {}).get("since") or False
    r = update(f)
    return r or None


def _once_today(key):
    """True the first time it's asked for this key today."""
    today = time.strftime("%Y-%m-%d")

    def f(d):
        sent = d.setdefault("sent", {})
        if sent.get(key) == today:
            return False
        sent[key] = today
        return True
    return update(f)


def _mins(since):
    m = max(1, round((time.time() - since) / 60))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


def check(cfg, status):
    """Called after every status round. A problem is announced after 2 bad checks in a row (one slow
    answer isn't an outage), and its recovery once, if it was announced."""
    names = {p["id"]: p["name"] for p in cfg["pis"]}

    def bad(key, is_bad):
        _streaks[key] = _streaks.get(key, 0) + 1 if is_bad else 0
        return _streaks[key]

    for d, st in (status.get("sites") or {}).items():
        if not st:
            continue
        key = f"site:{d}"
        if bad(key, not st.get("up")) == 2 and _open(key):
            err = (st.get("https") or {}).get("error") or f"HTTP {(st.get('https') or {}).get('code')}"
            send(f"{d} is down", f"{err}. Tap to look into it.", f"/?fix=site:{d}", key, "site_down")
        elif st.get("up"):
            since = _close(key)
            if since:
                send(f"{d} is back up", f"It was down for about {_mins(since)}.", "/", key, "site_down")
        days = (st.get("cert") or {}).get("days")
        if st.get("up") and days is not None and days < 14 and 9 <= time.localtime().tm_hour < 21:
            if _once_today(f"cert:{d}"):
                send(f"{d}'s certificate expires in {days} day{'s' if days != 1 else ''}",
                     "Tap to renew it.", f"/?fix=cert:{d}", f"cert:{d}", "cert")

    for pid, st in (status.get("pis") or {}).items():
        name = names.get(pid, pid)
        key = f"pi:{pid}"
        if bad(key, not st.get("online")) == 2 and _open(key):
            send(f"{name} is offline", f"{st.get('error') or 'No answer over SSH'}.", "/", key, "pi_service")
        elif st.get("online"):
            since = _close(key)
            if since:
                send(f"{name} is back online", f"It was unreachable for about {_mins(since)}.", "/", key, "pi_service")
            for svc, v in (st.get("services") or {}).items():
                skey = f"service:{pid}:{svc}"
                state = v.get("state")
                if bad(skey, state not in ("active", None, "activating", "reloading")) == 2 and _open(skey):
                    send(f"{svc} {'failed' if state == 'failed' else 'stopped'} on {name}", "Tap to look into it.",
                         f"/?fix={skey}", skey, "pi_service")
                elif state == "active":
                    _close(skey)


def deploy_finished(title, target, rc):
    """Called when any job ends; only deploys that failed or were rolled back are worth a notification."""
    if rc in (0, None) or not (title.startswith("Deploy") or title.startswith("Auto-deploy")):
        return
    what = "was rolled back" if rc == 5 else "failed"
    send(f"Deploy of {target} {what}", title, "/", f"deploy:{target}", "deploy_failed")
