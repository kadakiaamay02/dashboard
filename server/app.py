"""
Laezy Dashboard API - watches and runs your Raspberry Pis and the websites they host.

In production it runs on the web Pi under gunicorn (see deploy/install.sh), behind nginx, which
also serves the Angular app from web/. Locally:  python app.py   (then `npm start` in web/). Install on the Pi: bash deploy/install.sh

It reaches every Pi over SSH, including the one it runs on. Nothing is installed on the other Pis:
the helper scripts in remote/ are streamed over SSH each time. Every /api call except login needs
a signed-in session (password + authenticator code, see auth.py / manage.py).
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, session
from werkzeug.middleware.proxy_fix import ProxyFix

import auth
import streams

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("DASHBOARD_CONFIG", ROOT / "config.json"))
EXAMPLE_PATH = ROOT / "config.example.json"
REMOTE = ROOT / "remote"
LOG_DIR = ROOT / "logs"
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
REFRESH_SECS = 30
DOMAIN_RE = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9@._-]{1,80}$")

DEV = os.environ.get("DASHBOARD_DEV") == "1"       # local development over plain http

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # trust nginx in front of us
app.config.update(
    SESSION_COOKIE_NAME="pidash",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=not DEV,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
_cfg_lock = threading.Lock()
_AUTH = auth.load()
app.secret_key = (_AUTH or {}).get("secret_key") or os.urandom(32)   # no login yet: nobody can sign in


# --------------------------------------------------------------------------- config

def load_config():
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save_config(cfg):
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def find_pi(cfg, pi_id):
    for pi in cfg["pis"]:
        if pi["id"] == pi_id:
            return pi
    abort(404, f"No Pi called {pi_id}")


def find_site(cfg, domain):
    for s in cfg["sites"]:
        if s["domain"] == domain:
            return s
    abort(404, f"No site called {domain}")


def clean_domain(value):
    d = (value or "").strip().lower()
    d = re.sub(r"^https?://", "", d).split("/")[0]
    if d.startswith("www."):
        d = d[4:]
    if not DOMAIN_RE.match(d):
        abort(400, f'"{value}" doesn\'t look like a domain name')
    return d


# --------------------------------------------------------------------------- ssh

def ssh_base(cfg, pi):
    s = cfg.get("ssh", {})
    cmd = [s.get("binary") or "ssh",
           "-o", "BatchMode=yes",
           "-o", f"ConnectTimeout={int(s.get('connect_timeout', 6))}",
           "-o", "ServerAliveInterval=15",
           "-o", "StrictHostKeyChecking=accept-new"]
    if s.get("key"):
        cmd += ["-i", os.path.expanduser(s["key"])]
    if pi.get("port"):
        cmd += ["-p", str(pi["port"])]
    cmd.append(f"{pi['user']}@{pi['host']}")
    return cmd


def script_cmd(cfg, pi, script, args=()):
    """SSH command that uploads a local script through stdin and runs it with bash."""
    quoted = " ".join(shlex.quote(str(a)) for a in args)
    remote = f'f=$(mktemp) && cat > "$f" && bash "$f" {quoted}; rc=$?; rm -f "$f"; exit $rc'
    body = (REMOTE / script).read_bytes().replace(b"\r\n", b"\n")   # survive a Windows CRLF checkout
    return ssh_base(cfg, pi) + [remote], body


def shell_cmd(cfg, pi, command):
    """SSH command that runs `command` in a login shell on the Pi."""
    return ssh_base(cfg, pi) + [f"bash -lc {shlex.quote(command)}"], None


POPEN_FLAGS = {"creationflags": 0x08000000} if os.name == "nt" else {}   # no console flash on Windows


def ssh_hint(text):
    t = text.lower()
    if "permission denied" in t:
        return "SSH key not accepted. Add the dashboard's key to this Pi (⋯ → Settings shows the command)."
    if "could not resolve hostname" in t:
        return "Hostname not found. Use the Pi's IP address in its settings."
    if "timed out" in t or "no route to host" in t:
        return "Pi didn't answer: it may be off, asleep or on another network."
    if "connection refused" in t:
        return "SSH is turned off on this Pi (sudo raspi-config → Interface Options → SSH)."
    if "host key verification failed" in t or "remote host identification has changed" in t:
        return "The Pi's SSH fingerprint changed (re-flashed?). Remove its line from ~/.ssh/known_hosts."
    return None


# --------------------------------------------------------------------------- jobs (streamed commands)

class Job:
    def __init__(self, title, target):
        self.id = uuid.uuid4().hex[:10]
        self.title = title
        self.target = target
        self.lines = []
        self.rc = None
        self.started = time.time()
        self.finished = None
        self.cond = threading.Condition()

    def log(self, line):
        with self.cond:
            self.lines.append(line.rstrip("\r\n"))
            self.cond.notify_all()

    def run(self, cmd, stdin=None, timeout=1800):
        """Run a command, streaming its output into the job. Returns the exit code."""
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **POPEN_FLAGS)
        except FileNotFoundError:
            self.log(f"✗ Can't run {cmd[0]!r}. Is OpenSSH installed? (Windows: Settings → Optional features → OpenSSH Client)")
            return 127
        if stdin is not None:
            def feed():
                try:
                    p.stdin.write(stdin)
                    p.stdin.close()
                except OSError:
                    pass
            threading.Thread(target=feed, daemon=True).start()
        killer = threading.Timer(timeout, p.kill)
        killer.start()
        tail = []
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace")
            self.log(line)
            tail = (tail + [line])[-5:]
        rc = p.wait()
        killer.cancel()
        if rc == 255:
            hint = ssh_hint("".join(tail))
            if hint:
                self.log(f"✗ {hint}")
        return rc

    def finish(self, rc):
        with self.cond:
            self.rc = rc
            self.finished = time.time()
            self.cond.notify_all()
        try:
            LOG_DIR.mkdir(exist_ok=True)
            stamp = dt.datetime.fromtimestamp(self.started).strftime("%Y-%m-%d_%H%M%S")
            slug = re.sub(r"[^A-Za-z0-9.-]+", "-", f"{self.target}-{self.title}")[:60]
            (LOG_DIR / f"{stamp}_{slug}.log").write_text("\n".join(self.lines) + f"\n[exit {rc}]\n", encoding="utf-8")
        except OSError:
            pass

    def summary(self):
        return {"id": self.id, "title": self.title, "target": self.target, "rc": self.rc,
                "started": self.started, "finished": self.finished, "running": self.rc is None}


JOBS = {}
JOB_ORDER = []
_busy = {}            # target -> job id; one job per Pi/site at a time
_jobs_lock = threading.Lock()


def start_job(title, target, fn, lock_key=None):
    lock_key = lock_key or target
    with _jobs_lock:
        running = _busy.get(lock_key)
        if running and JOBS[running].rc is None:
            abort(409, f"{target} is already busy with “{JOBS[running].title}”. Wait for it to finish.")
        job = Job(title, target)
        JOBS[job.id] = job
        JOB_ORDER.append(job.id)
        _busy[lock_key] = job.id
        while len(JOB_ORDER) > 40:
            JOBS.pop(JOB_ORDER.pop(0), None)

    def wrapper():
        rc = 1
        try:
            job.log(f"$ {title}  [{target}]  {dt.datetime.now():%Y-%m-%d %H:%M:%S}")
            rc = fn(job)
        except Exception as e:                    # never leave a job hanging
            job.log(f"✗ Dashboard error: {type(e).__name__}: {e}")
        finally:
            job.log("✓ Finished" if rc == 0 else f"✗ Failed (exit code {rc})")
            job.finish(rc)
            threading.Thread(target=refresh_all, daemon=True).start()

    threading.Thread(target=wrapper, daemon=True).start()
    audit(f"{title} [{target}]")
    return job


# --------------------------------------------------------------------------- status collection

STATUS = {"pis": {}, "sites": {}, "api": None, "refreshed": None}
_refresh_lock = threading.Lock()


def pi_status(cfg, pi):
    services = [s for s in pi.get("services", []) if SERVICE_RE.match(s)]
    quoted = " ".join(shlex.quote(s) for s in services)
    cmd = ssh_base(cfg, pi) + [f"python3 - {quoted}"]
    body = (REMOTE / "status.py").read_bytes().replace(b"\r\n", b"\n")
    t0 = time.time()
    try:
        p = subprocess.run(cmd, input=body, capture_output=True, timeout=25, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        return {"online": False, "error": "Timed out", "checked": time.time()}
    except FileNotFoundError:
        return {"online": False, "error": "OpenSSH client not found on this PC", "checked": time.time()}
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        return {"online": False, "error": ssh_hint(err) or (err.splitlines()[-1] if err else f"exit {p.returncode}"),
                "checked": time.time()}
    try:
        data = json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"online": True, "error": "Couldn't read the Pi's status (is python3 installed?)", "checked": time.time()}
    data.update(online=True, error=None, checked=time.time(), ssh_ms=round((time.time() - t0) * 1000))
    return data


def resolve(host):
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None, socket.AF_INET)})
    except OSError:
        return []


def cert_days(host, timeout=6):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                exp = ssl.cert_time_to_seconds(s.getpeercert()["notAfter"])
                return {"days": int((exp - time.time()) // 86400), "error": None}
    except ssl.SSLCertVerificationError as e:
        return {"days": None, "error": f"Invalid certificate: {e.verify_message}"}
    except (OSError, ssl.SSLError) as e:
        return {"days": None, "error": f"No HTTPS ({type(e).__name__})"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_check(url, timeout=8):
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "pi-dashboard/1.0"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        reason = getattr(e, "reason", e)
        return {"code": None, "ms": None, "error": str(reason)[:120]}
    return {"code": code, "ms": round((time.time() - t0) * 1000), "error": None}


def site_status(cfg, site, public_ips):
    d = site["domain"]
    ips = resolve(d)
    https = http_check(f"https://{d}/")
    out = {"dns": ips, "dns_ok": bool(public_ips) and bool(ips) and set(ips) <= set(public_ips),
           "https": https, "cert": cert_days(d), "checked": time.time()}
    if https["code"] is None:
        out["http"] = http_check(f"http://{d}/")
    out["up"] = (https["code"] or 0) in range(200, 400) or (out.get("http", {}).get("code") or 0) in range(200, 400)
    return out


def public_ips(cfg):
    host = cfg.get("public_host")
    return resolve(host) if host else []


def refresh_all():
    if not _refresh_lock.acquire(blocking=False):
        return
    try:
        cfg = load_config()
        pub = public_ips(cfg)
        with cf.ThreadPoolExecutor(max_workers=12) as ex:
            pis = {pi["id"]: ex.submit(pi_status, cfg, pi) for pi in cfg["pis"]}
            sites = {s["domain"]: ex.submit(site_status, cfg, s, pub) for s in cfg["sites"]}
            api = ex.submit(http_check, cfg["api"]["url"]) if cfg.get("api", {}).get("url") else None
            STATUS["pis"] = {k: f.result() for k, f in pis.items()}
            STATUS["sites"] = {k: f.result() for k, f in sites.items()}
            STATUS["api"] = api.result() if api else None
        STATUS["public_ips"] = pub
        STATUS["refreshed"] = time.time()
    finally:
        _refresh_lock.release()


def refresher():
    while True:
        try:
            refresh_all()
        except Exception as e:
            print("refresh failed:", e, file=sys.stderr)
        time.sleep(REFRESH_SECS)


# --------------------------------------------------------------------------- safety + login

def client_ip():
    return request.remote_addr or "?"


def audit(action):
    """Who did what, from where. Kept in logs/audit.log."""
    try:
        LOG_DIR.mkdir(exist_ok=True)
        with open(LOG_DIR / "audit.log", "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {session.get('user', '-'):<10} {client_ip():<15} {action}\n")
    except OSError:
        pass


def allowed_hosts():
    hosts = {"localhost", "127.0.0.1"}
    cfg = load_config()
    if cfg.get("domain"):
        hosts.add(cfg["domain"].lower())
    hosts.update(h.lower() for h in cfg.get("allowed_hosts", []))
    return hosts


def signed_in():
    data = auth.load()
    return bool(data and session.get("user") == data["username"]
                and session.get("v") == data.get("session_version", 1))


OPEN_ENDPOINTS = {"login", "session_info", "health"}


@app.before_request
def guard():
    # Only answer to our own domain, so another site pointed at this server gets nothing.
    host = (request.host or "").split(":")[0].lower()
    if host not in allowed_hosts():
        abort(403, "Unknown host")
    # Changes need a header other websites can't send (and the cookie is SameSite=Strict),
    # so a page you visit elsewhere can never make the dashboard deploy or reboot something.
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Dashboard") != "1":
        abort(403, "Missing X-Dashboard header")
    if request.endpoint not in OPEN_ENDPOINTS and not signed_in():
        abort(401, "Please sign in")


@app.after_request
def no_cache(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(429)
@app.errorhandler(502)
@app.errorhandler(504)
def json_error(e):
    return jsonify(error=getattr(e, "description", str(e))), e.code


@app.get("/api/health")
def health():
    return jsonify(ok=True, login_configured=auth.load() is not None)


@app.get("/api/session")
def session_info():
    return jsonify(authenticated=signed_in(), user=session.get("user") if signed_in() else None,
                   login_configured=auth.load() is not None)


@app.post("/api/login")
def login():
    data = auth.load()
    if not data:
        abort(400, "No login has been set up yet. On the Pi run: .venv/bin/python manage.py setup")
    ip = client_ip()
    wait = auth.locked_out(ip)
    if wait:
        abort(429, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.")
    body = request.get_json(force=True, silent=True) or {}
    ok_user = hmac_eq(str(body.get("username", "")), data["username"])
    ok_pass = auth.check_password(str(body.get("password", "")), data["password_hash"])
    ok_code = ok_user and ok_pass and auth.check_totp(data["totp_secret"], body.get("code", ""))
    if not (ok_user and ok_pass and ok_code):
        auth.record_failure(ip)
        time.sleep(1)
        session.clear()
        audit(f"LOGIN FAILED (user={str(body.get('username', ''))[:30]!r})")
        abort(401, "Wrong username, password or code.")
    auth.clear_failures(ip)
    session.clear()
    session.permanent = True
    session.update(user=data["username"], v=data.get("session_version", 1))
    audit("login")
    return jsonify(authenticated=True, user=data["username"])


@app.post("/api/logout")
def logout():
    audit("logout")
    session.clear()
    return jsonify(ok=True)


def hmac_eq(a, b):
    import hmac
    return hmac.compare_digest(a.encode(), b.encode())


# --------------------------------------------------------------------------- state

@app.get("/api/state")
def state():
    cfg = load_config()
    with _jobs_lock:
        jobs = [JOBS[j].summary() for j in reversed(JOB_ORDER) if j in JOBS][:15]
    return jsonify(config=cfg, status=STATUS, jobs=jobs, user=session.get("user"))


@app.post("/api/refresh")
def refresh_now():
    refresh_all()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- Pi actions

@app.post("/api/pis/<pi_id>/deploy")
def deploy_pi(pi_id):
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    command = (pi.get("deploy") or "").strip()
    if not command:
        abort(400, f"No deploy command set for {pi['name']}. Add one in its settings.")
    cmd, _ = shell_cmd(cfg, pi, command)
    return jsonify(start_job(f"Deploy: {command}", pi["name"], lambda job: job.run(cmd), pi_id).summary())


@app.post("/api/pis/<pi_id>/services/list")
def list_services(pi_id):
    """Every systemd service on the Pi, with its state and whether it starts at boot."""
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    cmd = ssh_base(cfg, pi) + ["python3 -"]
    body = (REMOTE / "services.py").read_bytes().replace(b"\r\n", b"\n")
    try:
        p = subprocess.run(cmd, input=body, capture_output=True, timeout=40, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        abort(504, "The Pi took too long to answer.")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        abort(502, ssh_hint(err) or (err.splitlines()[-1] if err else "Couldn't list services"))
    try:
        return jsonify(services=json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1]))
    except (ValueError, IndexError):
        abort(502, "The Pi sent back something unexpected.")


@app.post("/api/pis/<pi_id>/service")
def service_action(pi_id):
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    body = request.get_json(force=True)
    svc, action = body.get("service", ""), body.get("action", "")
    if not SERVICE_RE.match(svc):
        abort(400, "Bad service name")
    if action in ("restart", "start", "stop"):
        check = "! systemctl is-active --quiet" if action == "stop" else "systemctl is-active --quiet"
        command = (f"sudo -n systemctl {action} {svc}; rc=$?; sleep 2; "
                   f"echo \"==> {svc} is now: $(systemctl is-active {svc})\"; "
                   f"sudo -n journalctl -u {svc} -n 15 --no-pager -o short-iso; "
                   f"[ $rc -eq 0 ] && {check} {svc}")
        title = f"{action.capitalize()} {svc}"
    elif action in ("enable", "disable"):
        command = (f"sudo -n systemctl {action} {svc} 2>&1 && "
                   f"echo \"  ✓ {svc} {'now starts' if action == 'enable' else 'no longer starts'} at boot "
                   f"($(systemctl is-enabled {svc} 2>/dev/null))\"")
        title = f"{'Enable' if action == 'enable' else 'Disable'} {svc} at boot"
    elif action == "logs":
        command = f"journalctl -u {svc} -n 120 --no-pager 2>/dev/null || sudo -n journalctl -u {svc} -n 120 --no-pager"
        title = f"Logs: {svc}"
    else:
        abort(400, "action must be start, stop, restart, enable, disable or logs")
    cmd, _ = shell_cmd(cfg, pi, command)
    lock = f"{pi_id}:logs:{uuid.uuid4().hex}" if action == "logs" else pi_id
    return jsonify(start_job(title, pi["name"], lambda job: job.run(cmd, timeout=120), lock).summary())


@app.post("/api/pis/<pi_id>/upgrade")
def upgrade_pi(pi_id):
    """Install the Pi's pending system updates (apt full-upgrade), streamed like a deploy."""
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    cmd, stdin = script_cmd(cfg, pi, "apt-upgrade.sh")
    return jsonify(start_job("Install updates", pi["name"], lambda job: job.run(cmd, stdin, timeout=3600), pi_id).summary())


@app.post("/api/pis/<pi_id>/command")
def quick_command(pi_id):
    """A few fixed, read-mostly commands for the Pi's ⋯ menu."""
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    which = request.get_json(force=True).get("which")
    commands = {
        "reboot": ("Reboot", "sudo -n systemctl reboot && echo 'Rebooting… it will be back in about a minute.'"),
        "disk": ("Disk usage", "df -h / /boot* 2>/dev/null; echo; du -sh ~/* 2>/dev/null | sort -rh | head -15"),
        "top": ("Top processes", "ps -eo pid,pcpu,pmem,etime,comm --sort=-pcpu | head -20"),
        "failed": ("Failed services", "systemctl --failed --no-pager"),
        "updates": ("Pending updates", "apt list --upgradable 2>/dev/null | tail -n +2 | head -60"),
        "deploylog": ("Deploy history",
                      "for f in ~/.nfc_deploy.log ~/.site_deploy.log ~/.deploy.log; do [ -f $f ] && { echo \"== $f\"; tail -n 25 $f; echo; }; done; true"),
    }
    if which not in commands:
        abort(400, "Unknown command")
    title, command = commands[which]
    cmd, _ = shell_cmd(cfg, pi, command)
    lock = pi_id if which == "reboot" else f"{pi_id}:{which}:{uuid.uuid4().hex}"
    return jsonify(start_job(title, pi["name"], lambda job: job.run(cmd, timeout=60), lock).summary())


HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")    # hostname, name.local or IPv4
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")                               # Linux user name (never starts with -)


def apply_pi_fields(pi, body):
    """Validate and copy the editable fields of a Pi from a request body."""
    for key in ("name", "role", "deploy"):
        if key in body:
            pi[key] = str(body[key] or "").strip()
    if "host" in body:
        host = str(body["host"] or "").strip()
        if not HOST_RE.match(host):
            abort(400, f'"{host}" isn\'t a valid host name or IP address')
        pi["host"] = host
    if "user" in body:
        user = str(body["user"] or "").strip()
        if not USER_RE.match(user):
            abort(400, f'"{user}" isn\'t a valid user name')
        pi["user"] = user
    if "port" in body:
        port = str(body["port"] or "").strip()
        if port and not (port.isdigit() and 0 < int(port) < 65536):
            abort(400, "SSH port must be a number from 1 to 65535")
        pi["port"] = int(port) if port else None
    if "services" in body:
        svcs = [str(x).strip() for x in body["services"] if str(x).strip()]
        bad = [x for x in svcs if not SERVICE_RE.match(x)]
        if bad:
            abort(400, f"Bad service name: {bad[0]}")
        pi["services"] = svcs
    if "links" in body:
        pi["links"] = [{"label": str(l.get("label", "")).strip(), "url": str(l.get("url", "")).strip()}
                       for l in body["links"] if str(l.get("url", "")).startswith(("http://", "https://"))]
    if not pi.get("name"):
        abort(400, "Give the Pi a name")
    if not pi.get("host") or not pi.get("user"):
        abort(400, "Host and user are required")


@app.put("/api/pis/<pi_id>")
def edit_pi(pi_id):
    body = request.get_json(force=True)
    with _cfg_lock:
        cfg = load_config()
        pi = find_pi(cfg, pi_id)
        apply_pi_fields(pi, body)
        save_config(cfg)
    audit(f"edited settings of {pi_id}")
    threading.Thread(target=refresh_all, daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/pis")
def add_pi():
    body = request.get_json(force=True)
    with _cfg_lock:
        cfg = load_config()
        pi = {"id": "", "name": "", "role": "", "host": "", "user": "laezy", "port": None,
              "services": [], "deploy": "", "links": []}
        apply_pi_fields(pi, body)
        if any(p["host"] == pi["host"] and p["user"] == pi["user"] for p in cfg["pis"]):
            abort(409, f"{pi['user']}@{pi['host']} is already on the dashboard")
        base = re.sub(r"[^a-z0-9]+", "-", pi["name"].lower()).strip("-")[:30] or "pi"
        pid, n = base, 2
        while any(p["id"] == pid for p in cfg["pis"]):
            pid, n = f"{base}-{n}", n + 1
        pi["id"] = pid
        cfg["pis"].append(pi)
        save_config(cfg)
    audit(f"added Pi {pid} ({pi['user']}@{pi['host']})")
    threading.Thread(target=refresh_all, daemon=True).start()
    return jsonify(ok=True, pi=pi)


@app.delete("/api/pis/<pi_id>")
def remove_pi(pi_id):
    with _cfg_lock:
        cfg = load_config()
        pi = find_pi(cfg, pi_id)
        if pi_id == cfg.get("web_pi"):
            abort(400, "That's the Pi the dashboard runs on, so it can't be removed.")
        used = [s["domain"] for s in cfg["sites"] if s["pi"] == pi_id]
        if used or cfg.get("api", {}).get("pi") == pi_id:
            abort(400, f"{pi['name']} still hosts {', '.join(used) or 'the API'}. Remove or move those first.")
        cfg["pis"] = [p for p in cfg["pis"] if p["id"] != pi_id]
        save_config(cfg)
    STATUS["pis"].pop(pi_id, None)
    audit(f"removed Pi {pi_id} from the dashboard")
    return jsonify(ok=True)


@app.get("/api/ssh-key")
def ssh_public_key():
    """The dashboard's public SSH key, which a new Pi needs in its ~/.ssh/authorized_keys. Public, not secret."""
    cfg = load_config()
    key = cfg.get("ssh", {}).get("key")
    candidates = [os.path.expanduser(key) + ".pub"] if key else \
        [os.path.expanduser(f"~/.ssh/{n}.pub") for n in ("id_ed25519", "id_ecdsa", "id_rsa")]
    for path in candidates:
        try:
            return jsonify(key=Path(path).read_text(encoding="utf-8").strip())
        except OSError:
            continue
    abort(404, "No SSH key found for the dashboard. On the web Pi run: ssh-keygen -t ed25519")


@app.post("/api/pis/test")
def test_pi():
    """Try to log in to a Pi (new or existing) with the dashboard's key and report back in plain words."""
    body = request.get_json(force=True)
    probe = {"name": "test", "host": "", "user": ""}
    apply_pi_fields(probe, {"name": "test", **{k: body.get(k) for k in ("host", "user", "port") if k in body}})
    cfg = load_config()
    cmd = ssh_base(cfg, probe) + ["echo \"$(hostname)|$(sudo -n true 2>/dev/null && echo yes || echo no)\""]
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=20, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        return jsonify(ok=False, message="No answer within 20 seconds. Check the address and that the Pi is on.")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        return jsonify(ok=False, message=ssh_hint(err) or (err.splitlines()[-1] if err else f"SSH failed (exit {p.returncode})"))
    hostname, _, sudo = p.stdout.decode("utf-8", "replace").strip().partition("|")
    msg = f"Connected to {hostname}."
    if sudo != "yes":
        msg += " Note: this user has no passwordless sudo, so restarts and reboots won't work."
    return jsonify(ok=True, message=msg, hostname=hostname, sudo=sudo == "yes")


# --------------------------------------------------------------------------- website actions

@app.post("/api/sites")
def add_site():
    body = request.get_json(force=True)
    domain = clean_domain(body.get("domain"))
    mode = body.get("mode", "new")
    with _cfg_lock:
        cfg = load_config()
        if any(s["domain"] == domain for s in cfg["sites"]):
            abort(409, f"{domain} is already on the dashboard")
        pi_id = body.get("pi") or cfg.get("web_pi")
        pi = find_pi(cfg, pi_id)
        site = {"domain": domain, "pi": pi_id}
        if body.get("deploy_command"):
            site["deploy_command"] = str(body["deploy_command"]).strip()

        if mode == "existing":
            cfg["sites"].append(site)
            save_config(cfg)
            audit(f"tracking existing site {domain}")
            threading.Thread(target=refresh_all, daemon=True).start()
            return jsonify(ok=True, site=site)

    kind = body.get("kind", "angular")
    if kind not in ("angular", "static", "proxy"):
        abort(400, "kind must be angular, static or proxy")
    port = str(body.get("port") or "").strip()
    repo = str(body.get("repo") or "").strip()
    if repo and not re.match(r"^(https://|git@)[\w.@:/~-]+$", repo):
        abort(400, "Repo should be an https:// or git@ GitHub address")
    branch = str(body.get("branch") or "main").strip()
    if not re.match(r"^[\w./-]{1,100}$", branch):
        abort(400, "Bad branch name")
    email = str(body.get("email") or cfg.get("letsencrypt_email") or "").strip()
    notify = str(body.get("notify") or "").strip()
    want_https = bool(body.get("https", True))
    www = bool(body.get("www", True))

    def run(job):
        pub = public_ips(cfg)
        found = resolve(domain)
        www_found = resolve(f"www.{domain}") if www else []
        job.log("==> Checking DNS")
        job.log(f"  Your public IP ({cfg.get('public_host')}): {', '.join(pub) or 'unknown'}")
        job.log(f"  {domain} → {', '.join(found) or 'no record yet'}")
        if www:
            job.log(f"  www.{domain} → {', '.join(www_found) or 'no record yet'}")
        dns_ok = bool(pub) and bool(found) and set(found) <= set(pub) and (not www or (www_found and set(www_found) <= set(pub)))
        if dns_ok:
            job.log("  ✓ DNS points at your Pi")
        else:
            job.log("  ! DNS doesn't point at your Pi yet. The site will be set up on http only; "
                    "add an A record for @" + (" and www" if www else "") +
                    f" → {pub[0] if pub else 'your public IP'} at your registrar, then press Get HTTPS.")
        args = ["--domain", domain, "--www", int(www), "--kind", kind, "--branch", branch,
                "--https", int(want_https), "--dns-ok", int(dns_ok)]
        if port:
            args += ["--port", port]
        if repo:
            args += ["--repo", repo]
        if email:
            args += ["--email", email]
        if notify:
            args += ["--notify", notify]
        cmd, stdin = script_cmd(cfg, pi, "add-site.sh", args)
        rc = job.run(cmd, stdin)
        if rc != 0:
            return rc
        with _cfg_lock:
            c = load_config()
            if not any(s["domain"] == domain for s in c["sites"]):
                c["sites"].append(dict(site, kind=kind))
                save_config(c)
        job.log(f"  ✓ {domain} added to the dashboard")
        if repo and kind != "proxy":
            job.log("")
            job.log("==> First deploy")
            cmd, stdin = script_cmd(cfg, pi, "site-deploy.sh", [domain])
            return job.run(cmd, stdin)
        return 0

    return jsonify(start_job(f"Add site {domain}", domain, run, pi_id).summary())


@app.post("/api/sites/<domain>/deploy")
def deploy_site(domain):
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    if site.get("deploy_command"):
        cmd, stdin = shell_cmd(cfg, pi, site["deploy_command"])
    else:
        cmd, stdin = script_cmd(cfg, pi, "site-deploy.sh", [domain])
    return jsonify(start_job(f"Deploy {domain}", domain, lambda job: job.run(cmd, stdin), site["pi"]).summary())


@app.post("/api/sites/<domain>/https")
def site_https(domain):
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    email = cfg.get("letsencrypt_email") or ""
    if not email:
        abort(400, "Set letsencrypt_email in config.json first")
    names = f"-d {shlex.quote(domain)}"
    if resolve(f"www.{domain}"):
        names += f" -d {shlex.quote('www.' + domain)}"
    command = (
        "P=nginx; systemctl is-active --quiet apache2 && P=apache; "
        "command -v certbot >/dev/null || sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y -qq certbot python3-certbot-$P; "
        f"sudo -n certbot --$P {names} --non-interactive --agree-tos -m {shlex.quote(email)} --redirect --keep-until-expiring"
    )
    cmd, _ = shell_cmd(cfg, pi, command)
    return jsonify(start_job(f"Get HTTPS for {domain}", domain, lambda job: job.run(cmd), site["pi"]).summary())


@app.post("/api/sites/<domain>/info")
def site_info(domain):
    """Everything about one site, read on its Pi: config files, logs, certificate, git, kept versions."""
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    fetch = bool((request.get_json(silent=True) or {}).get("fetch"))
    cmd = ssh_base(cfg, pi) + [f"sudo -n python3 - {shlex.quote(domain)}" + (" fetch" if fetch else "")]
    body = (REMOTE / "site.py").read_bytes().replace(b"\r\n", b"\n")
    try:
        p = subprocess.run(cmd, input=body, capture_output=True, timeout=45, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        abort(504, "The Pi took too long to answer.")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        abort(502, ssh_hint(err) or (err.splitlines()[-1] if err else "Couldn't read the site's details"))
    try:
        info = json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        abort(502, "The Pi sent back something unexpected.")
    info["status"] = STATUS["sites"].get(domain)
    info["pi"] = {"id": pi["id"], "name": pi["name"]}
    return jsonify(info)


SITE_ACTIONS = {"maintenance-on": "Maintenance page on", "maintenance-off": "Maintenance page off",
                "rollback": "Roll back", "renew": "Renew HTTPS", "www": "Add www", "delete": "Delete site"}


@app.post("/api/sites/<domain>/action")
def site_action(domain):
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    body = request.get_json(force=True) or {}
    action = body.get("action")
    if action not in SITE_ACTIONS:
        abort(400, "Unknown action")
    args = [action, domain]
    if action == "rollback":
        release = str(body.get("release", ""))
        if not re.match(r"^[A-Za-z0-9._-]{1,80}$", release):
            abort(400, "Pick a version")
        args.append(release)
    if action == "www":
        email = cfg.get("letsencrypt_email") or ""
        if not email:
            abort(400, "Set letsencrypt_email in config.json first")
        args.append(email)
    if action == "delete" and body.get("confirm") != domain:
        abort(400, "Type the domain name to confirm")
    cmd, stdin = script_cmd(cfg, pi, "site-action.sh", args)

    def run(job):
        rc = job.run(cmd, stdin, timeout=600)
        if rc == 0 and action == "delete":
            with _cfg_lock:
                c = load_config()
                c["sites"] = [s for s in c["sites"] if s["domain"] != domain]
                save_config(c)
            STATUS["sites"].pop(domain, None)
            job.log(f"  ✓ {domain} removed from the dashboard")
        return rc

    title = SITE_ACTIONS[action] + (f" → {args[2]}" if action == "rollback" else "")
    return jsonify(start_job(f"{title}: {domain}", domain, run, site["pi"]).summary())


@app.delete("/api/sites/<domain>")
def remove_site(domain):
    with _cfg_lock:
        cfg = load_config()
        find_site(cfg, domain)
        cfg["sites"] = [s for s in cfg["sites"] if s["domain"] != domain]
        save_config(cfg)
    audit(f"removed {domain} from the dashboard")
    STATUS["sites"].pop(domain, None)
    return jsonify(ok=True)


# --------------------------------------------------------------------------- files

FILE_OPS = {"list", "read", "write", "mkdir", "delete", "backups", "restore", "upload"}
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024        # uploads


def files_cmd(cfg, pi, op, args, sudo):
    """SSH command running remote/files.py on the Pi. The script goes on the command line
    (python3 -c) so stdin stays free for file contents."""
    code = (REMOTE / "files.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    py = "sudo -n python3" if sudo else "python3"
    remote = f"{py} -c {shlex.quote(code)} {op} " + " ".join(shlex.quote(str(a)) for a in args)
    return ssh_base(cfg, pi) + [remote]


def run_files(pi_id, op, args, sudo=False, data=b"", timeout=60):
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    try:
        p = subprocess.run(files_cmd(cfg, pi, op, args, sudo), input=data, capture_output=True,
                           timeout=timeout, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        abort(504, "The Pi took too long to answer.")
    raw = p.stdout.decode("utf-8", "replace").strip()
    try:
        result = json.loads(raw) if raw else {}
    except ValueError:
        result = {}
    if p.returncode == 255 and not result:
        err = p.stderr.decode("utf-8", "replace")
        abort(502, ssh_hint(err) or "Couldn't reach the Pi.")
    if "error" in result:
        msg = result["error"]
        if result.get("code") == "EACCES" and not sudo:
            msg += ". Turn on “Admin (sudo)” to work on this."
        if result.get("code") == "CONFLICT":
            abort(409, msg)
        abort(400, msg)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        if "a password is required" in err or "sudo:" in err:
            abort(400, "This user needs passwordless sudo for admin mode.")
        abort(502, err.splitlines()[-1] if err else f"Failed (exit {p.returncode})")
    return result


def file_path_arg(value):
    path = str(value or "")
    if len(path) > 1000 or "\0" in path or "\n" in path:
        abort(400, "Bad path")
    return path


@app.post("/api/pis/<pi_id>/files/<op>")
def files_op(pi_id, op):
    if op not in FILE_OPS or op == "upload":
        abort(404, "Unknown file action")
    if op == "upload":
        abort(400)
    body = request.get_json(force=True) or {}
    sudo = bool(body.get("sudo"))
    path = file_path_arg(body.get("path"))
    args, data = [path], b""
    if op == "write":
        content = body.get("content")
        if not isinstance(content, str):
            abort(400, "Nothing to save")
        args.append(str(body.get("mtime") or ""))
        data = content.encode("utf-8")
    elif op == "restore":
        args.append(str(body.get("backup", "")))
    result = run_files(pi_id, op, args, sudo, data)
    if op in ("write", "mkdir", "delete", "restore"):
        audit(f"files {op}{' (sudo)' if sudo else ''}: {path} [{pi_id}]")
    return jsonify(result)


@app.post("/api/pis/<pi_id>/files/upload")
def files_upload(pi_id):
    folder = file_path_arg(request.form.get("path"))
    sudo = request.form.get("sudo") == "1"
    overwrite = "1" if request.form.get("overwrite") == "1" else "0"
    f = request.files.get("file")
    if not f or not f.filename:
        abort(400, "No file")
    name = os.path.basename(f.filename.replace("\\", "/"))
    result = run_files(pi_id, "upload", [folder, name, overwrite], sudo, f.read(), timeout=600)
    audit(f"files upload{' (sudo)' if sudo else ''}: {folder}/{name} [{pi_id}]")
    return jsonify(result)


@app.get("/api/pis/<pi_id>/files/download")
def files_download(pi_id):
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    path = file_path_arg(request.args.get("path"))
    sudo = request.args.get("sudo") == "1"
    proc = subprocess.Popen(files_cmd(cfg, pi, "cat", [path], sudo), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **POPEN_FLAGS)
    marker = proc.stdout.read(1)
    if marker != b"\x01":
        rest = (marker + proc.stdout.read()).decode("utf-8", "replace").strip()
        proc.wait()
        try:
            msg = json.loads(rest).get("error", "Couldn't read that file")
        except ValueError:
            msg = ssh_hint(proc.stderr.read().decode("utf-8", "replace")) or "Couldn't read that file"
        abort(400, msg + (". Turn on “Admin (sudo)” to work on this." if "Permission denied" in msg and not sudo else ""))

    def gen():
        while True:
            chunk = proc.stdout.read(1 << 20)
            if not chunk:
                break
            yield chunk
        proc.wait()

    audit(f"files download: {path} [{pi_id}]")
    name = os.path.basename(path) or "download"
    return Response(gen(), mimetype="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"})


# --------------------------------------------------------------------------- terminals + live logs

PATH_RE = re.compile(r"^/[A-Za-z0-9._@+/ -]{0,400}$")


def open_stream(pi, remote_command, title, interactive):
    cfg = load_config()
    cmd = ssh_base(cfg, pi)
    cmd.insert(1, "-tt")                       # a real terminal on the Pi (colours, full-screen programs)
    if remote_command:
        cmd.append(remote_command)
    try:
        sess = streams.open_session(cmd, title, pi["name"], session.get("user"), interactive)
    except RuntimeError as e:
        abort(409, str(e))
    audit(f"{'opened terminal' if interactive else 'following'}: {title} [{pi['name']}]")
    return jsonify(sess.summary())


@app.post("/api/pis/<pi_id>/terminal")
def open_terminal(pi_id):
    pi = find_pi(load_config(), pi_id)
    return open_stream(pi, None, "Terminal", interactive=True)


@app.post("/api/pis/<pi_id>/follow")
def follow(pi_id):
    """Follow a service's journal or a log file live (read-only)."""
    pi = find_pi(load_config(), pi_id)
    body = request.get_json(force=True)
    kind, lines = body.get("kind"), 200
    if kind == "service":
        name = str(body.get("name", ""))
        if not SERVICE_RE.match(name):
            abort(400, "Bad service name")
        return open_stream(pi, f"sudo -n journalctl -u {shlex.quote(name)} -f -n {lines} --no-pager -o short-iso",
                           f"Logs: {name}", interactive=False)
    if kind == "file":
        path = str(body.get("path", ""))
        if not PATH_RE.match(path) or "/../" in path or path.endswith("/.."):
            abort(400, "Bad log path")
        return open_stream(pi, f"sudo -n tail -n {lines} -F {shlex.quote(path)}", f"Log: {path}", interactive=False)
    abort(400, "kind must be service or file")


def find_stream(sid):
    sess = streams.get(sid)
    if not sess:
        abort(404, "That terminal has closed. Open a new one.")
    return sess


@app.get("/api/term/<sid>")
def term_info(sid):
    return jsonify(find_stream(sid).summary())


@app.get("/api/term/<sid>/stream")
def term_stream(sid):
    sess = find_stream(sid)
    after = request.args.get("after", type=int, default=0)

    def gen():
        nonlocal after
        sess.viewers += 1
        try:
            while True:
                chunks, done = sess.read_since(after)
                for seq, text in chunks:
                    after = seq
                    yield f"data: {json.dumps({'s': seq, 't': text})}\n\n"
                if done:
                    yield f"event: exit\ndata: {json.dumps({'code': sess.exit_code})}\n\n"
                    return
                if not chunks:
                    yield ": keep-alive\n\n"
                sess.last_active = time.time()
        finally:
            sess.viewers -= 1

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/term/<sid>/input")
def term_input(sid):
    data = (request.get_json(force=True) or {}).get("data", "")
    if not isinstance(data, str) or len(data) > 64 * 1024:
        abort(400, "Bad input")
    find_stream(sid).write(data)
    return ("", 204)


@app.post("/api/term/<sid>/resize")
def term_resize(sid):
    body = request.get_json(force=True) or {}
    try:
        find_stream(sid).resize(int(body.get("cols", 80)), int(body.get("rows", 24)))
    except (TypeError, ValueError):
        abort(400, "Bad size")
    return ("", 204)


@app.delete("/api/term/<sid>")
def term_close(sid):
    streams.close(sid)
    return ("", 204)


# --------------------------------------------------------------------------- job output

@app.get("/api/jobs/<job_id>/stream")
def job_stream(job_id):
    job = JOBS.get(job_id) or abort(404, "That job is no longer in memory; see the logs folder.")

    def gen():
        i = 0
        while True:
            with job.cond:
                while i >= len(job.lines) and job.rc is None:
                    if not job.cond.wait(timeout=15):
                        break
                new, i = job.lines[i:], len(job.lines)
                done = job.rc is not None and i >= len(job.lines)
            for line in new:
                yield f"data: {json.dumps(line)}\n\n"
            if not new and not done:
                yield ": keep-alive\n\n"
            if done:
                yield f"event: done\ndata: {json.dumps(job.summary())}\n\n"
                return

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/<job_id>")
def job_text(job_id):
    job = JOBS.get(job_id) or abort(404, "That job is no longer in memory; see the logs folder.")
    return jsonify(job.summary() | {"lines": job.lines})


# --------------------------------------------------------------------------- main

_started = threading.Event()


def start_background():
    """Status polling thread. gunicorn must run ONE worker: jobs and status live in memory."""
    if not _started.is_set():
        _started.set()
        load_config()
        threading.Thread(target=refresher, daemon=True).start()


def main():
    os.environ.setdefault("DASHBOARD_DEV", "1")
    app.config["SESSION_COOKIE_SECURE"] = False
    start_background()
    print(f"Laezy Dashboard API on http://localhost:{PORT}  (run `npm start` in web/ for the app)")
    app.run(host="127.0.0.1", port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
