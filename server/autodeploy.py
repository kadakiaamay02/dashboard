"""
Deploy on push: GitHub calls POST /api/hooks/github when you push. The dashboard checks the signature,
finds the sites and Pis built from that repo, and deploys them like the Deploy button does.

Kept in data/autodeploy.json (git-ignored):
  secret      the webhook secret GitHub signs every delivery with (made here; paste it into GitHub)
  repos       target -> "owner/name", found by looking at each checkout's git remote (or set in config.json
              as "repo" on a site or Pi)
  off         targets you switched off ("site:<domain>" or "pi:<id>")
  recent      the last 30 deliveries and what they started
"""
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from pathlib import Path

_path = None
_lock = threading.Lock()


def init(path):
    global _path
    _path = Path(path)
    _path.parent.mkdir(parents=True, exist_ok=True)


def load():
    try:
        return json.loads(_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(data):
    tmp = _path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(_path)


def update(fn):
    with _lock:
        d = load()
        fn(d)
        save(d)
        return d


def secret():
    """The webhook secret, made the first time it's needed."""
    d = load()
    if not d.get("secret"):
        d = update(lambda x: x.setdefault("secret", secrets.token_urlsafe(32)))
    return d["secret"]


def new_secret():
    return update(lambda x: x.__setitem__("secret", secrets.token_urlsafe(32)))["secret"]


def signature_ok(body, header):
    """GitHub's X-Hub-Signature-256: sha256=<hex HMAC of the raw body with the secret>."""
    s = load().get("secret")
    if not s or not header or not header.startswith("sha256="):
        return False
    want = hmac.new(s.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header[7:])


def repo_name(url):
    """'https://github.com/Owner/Name.git', 'git@github.com:Owner/Name.git', 'Owner/Name' -> 'owner/name'."""
    if not url:
        return None
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip()) or \
        re.match(r"^([\w.-]+)/([\w.-]+?)(?:\.git)?$", url.strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def deploy_dir(command):
    """The folder a Pi's deploy command works in: 'cd ~/Unifi-API && ./deploy.sh' -> '~/Unifi-API'."""
    m = re.match(r"^\s*cd\s+(\S+)\s*(?:&&|;)", command or "")
    return m.group(1) if m else None


def targets(cfg):
    """Everything that can deploy: sites, and Pis with a deploy command. [(key, label)]"""
    out = [(f"site:{s['domain']}", s["domain"]) for s in cfg["sites"]]
    out += [(f"pi:{p['id']}", f"{p['name']} ({p['deploy']})") for p in cfg["pis"] if (p.get("deploy") or "").strip()]
    return out


def repo_of(cfg, key, d=None):
    """A target's repo: set in config.json ("repo"), else what was found on the Pi."""
    kind, _, ident = key.partition(":")
    item = next((s for s in cfg["sites"] if s["domain"] == ident), None) if kind == "site" else \
        next((p for p in cfg["pis"] if p["id"] == ident), None)
    if item and item.get("repo"):
        return repo_name(item["repo"])
    return ((d or load()).get("repos") or {}).get(key)


def matching(cfg, repo):
    """The targets built from this repo: (switched on, switched off)."""
    d = load()
    off = set(d.get("off") or [])
    keys = [k for k, _ in targets(cfg) if repo_of(cfg, k, d) == repo]
    return [k for k in keys if k not in off], [k for k in keys if k in off]


def remember(entry):
    def f(d):
        d.setdefault("recent", []).insert(0, {**entry, "at": time.time()})
        del d["recent"][30:]
    update(f)
