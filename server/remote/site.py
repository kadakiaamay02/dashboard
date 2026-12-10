# Runs ON the web Pi with sudo (streamed by the dashboard). Read-only: describes one website.
#   site.py <domain> [fetch]
# Finds its web server config files, web root, log files, HTTPS certificate, git checkout, kept
# releases (for rollback), maintenance mode and recent deploys, and prints them as JSON.
import glob
import json
import os
import pwd
import re
import subprocess
import sys

domain = sys.argv[1].lower()
fetch = len(sys.argv) > 2 and sys.argv[2] == "fetch"
names = {domain, "www." + domain}


def run(args, user=None, timeout=20):
    if user:
        args = ["sudo", "-u", user, "-H"] + args
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def active(svc):
    return run(["systemctl", "is-active", svc]) == "active"


user = os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
try:
    home = pwd.getpwnam(user).pw_dir
except KeyError:
    home = os.path.expanduser("~")

web = next((s for s in ("nginx", "apache2", "caddy") if active(s)), None)
info = {"domain": domain, "webserver": web, "configs": [], "aliases": [], "docroot": None, "logs": [],
        "cert": None, "redirectsWww": False}

# ------------------------------------------------------------------ web server config
def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


if web == "apache2":
    logdir = "/var/log/apache2"
    for conf in sorted(glob.glob("/etc/apache2/sites-available/*.conf")):
        text = read(conf)
        hosts = set(h.lower() for line in re.findall(r"^\s*Server(?:Name|Alias)\s+(.+)$", text, re.M | re.I) for h in line.split())
        if not hosts & names:
            continue
        enabled = os.path.exists("/etc/apache2/sites-enabled/" + os.path.basename(conf))
        info["configs"].append({"path": conf, "enabled": enabled, "ssl": "SSLEngine" in text or "443" in text})
        info["aliases"] = sorted(set(info["aliases"]) | (hosts - {domain}))
        m = re.search(r"^\s*DocumentRoot\s+\"?([^\s\"]+)", text, re.M | re.I)
        if m and not info["docroot"]:
            info["docroot"] = m.group(1)
        for kind, rx in (("access", r"^\s*CustomLog\s+(\S+)"), ("error", r"^\s*ErrorLog\s+(\S+)")):
            for p in re.findall(rx, text, re.M | re.I):
                p = p.strip('"').replace("${APACHE_LOG_DIR}", logdir)
                if p.startswith("/") and p not in [l["path"] for l in info["logs"]]:
                    info["logs"].append({"kind": kind, "path": p})
        m = re.search(r"^\s*SSLCertificateFile\s+(\S+)", text, re.M | re.I)
        if m:
            info["certFile"] = m.group(1)
        if re.search(r"RewriteCond\s+%\{HTTP_HOST\}\s+\^www", text, re.I):
            info["redirectsWww"] = True
    if not any(l["kind"] == "access" for l in info["logs"]):
        info["logs"] += [{"kind": "access", "path": f"{logdir}/access.log", "shared": True},
                         {"kind": "error", "path": f"{logdir}/error.log", "shared": True}]
elif web == "nginx":
    for conf in sorted(glob.glob("/etc/nginx/sites-available/*")):
        text = read(conf)
        hosts = set(h.lower().rstrip(";") for line in re.findall(r"^\s*server_name\s+([^;]+);", text, re.M) for h in line.split())
        if not hosts & names:
            continue
        enabled = os.path.exists("/etc/nginx/sites-enabled/" + os.path.basename(conf))
        info["configs"].append({"path": conf, "enabled": enabled, "ssl": "ssl_certificate" in text})
        info["aliases"] = sorted(set(info["aliases"]) | (hosts - {domain}))
        m = re.search(r"^\s*root\s+([^;]+);", text, re.M)
        if m and not info["docroot"]:
            info["docroot"] = m.group(1).strip()
        for kind in ("access", "error"):
            for p in re.findall(rf"^\s*{kind}_log\s+([^\s;]+)", text, re.M):
                if p.startswith("/") and p not in [l["path"] for l in info["logs"]]:
                    info["logs"].append({"kind": kind, "path": p})
        m = re.search(r"^\s*ssl_certificate\s+([^;]+);", text, re.M)
        if m:
            info["certFile"] = m.group(1).strip()
        if re.search(r"if\s*\(\$host\s*=\s*www\.", text):
            info["redirectsWww"] = True
    if not any(l["kind"] == "access" for l in info["logs"]):
        info["logs"] += [{"kind": "access", "path": "/var/log/nginx/access.log", "shared": True},
                         {"kind": "error", "path": "/var/log/nginx/error.log", "shared": True}]

for l in info["logs"]:
    try:
        l["size"] = os.path.getsize(l["path"])
    except OSError:
        l["size"] = None

# ------------------------------------------------------------------ certificate
cert = info.get("certFile") or (f"/etc/letsencrypt/live/{domain}/fullchain.pem"
                                if os.path.exists(f"/etc/letsencrypt/live/{domain}/fullchain.pem") else None)
if cert and os.path.exists(cert):
    out = run(["openssl", "x509", "-in", cert, "-noout", "-enddate", "-ext", "subjectAltName"])
    m = re.search(r"notAfter=(.+)", out)
    info["cert"] = {"file": cert, "expires": m.group(1).strip() if m else None,
                    "names": sorted(set(re.findall(r"DNS:([^,\s]+)", out)))}

# ------------------------------------------------------------------ dashboard site settings + source
meta = {}
for line in read(os.path.join(home, ".sites", f"{domain}.env")).splitlines():
    m = re.match(r'^([A-Z_]+)="?(.*?)"?$', line.strip())
    if m:
        meta[m.group(1)] = m.group(2)
info["kind"] = meta.get("KIND", "angular" if os.path.isdir(os.path.join(home, domain)) else None)
src = meta.get("SRC_DIR") or (os.path.join(home, domain) if os.path.isdir(os.path.join(home, domain, ".git")) else None)
webroot = meta.get("WEBROOT") or info["docroot"] or f"/var/www/{domain}/public_html"
info["webroot"] = webroot
info["src"] = src
info["managed"] = bool(meta)              # set up by the dashboard (or uses its standard layout)

if src and os.path.isdir(os.path.join(src, ".git")):
    g = lambda *a: run(["git", "-C", src, *a], user=user)
    if fetch:
        g("fetch", "--quiet")
    branch = g("rev-parse", "--abbrev-ref", "HEAD")
    info["git"] = {
        "branch": branch,
        "commit": g("log", "-1", "--format=%h"),
        "subject": g("log", "-1", "--format=%s"),
        "date": g("log", "-1", "--format=%ct"),
        "author": g("log", "-1", "--format=%an"),
        "remote": re.sub(r"//[^@/]+@", "//", g("remote", "get-url", "origin")),     # hide any token in the URL
        "dirty": bool(g("status", "--porcelain", "--untracked-files=no")),
        "behind": g("rev-list", "--count", f"HEAD..origin/{branch}") if branch else "",
        "fetched": fetch,
    }

# ------------------------------------------------------------------ releases, maintenance, history
parent = os.path.dirname(webroot)
info["maintenance"] = os.path.isdir(webroot + ".live")
current = read(os.path.join(parent, ".current-release")).strip()
info["current"] = current or None
info["version"] = read(os.path.join(parent, ".version")).strip() or None     # 0.0.N, counted by site-deploy.sh
rel_dir = os.path.join(parent, ".releases")
info["releases"] = []
if os.path.isdir(rel_dir):
    for n in sorted(os.listdir(rel_dir), reverse=True):
        p = os.path.join(rel_dir, n)
        if os.path.isdir(p):
            info["releases"].append({"name": n, "mtime": os.path.getmtime(p)})

hist = []
for line in read(os.path.join(home, ".site_deploy.log")).splitlines():
    if f" {domain} " in f" {line} ":
        hist.append(line)
info["history"] = hist[-12:][::-1]

print(json.dumps(info))
