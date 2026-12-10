"""
Laezy Dashboard API - watches and runs your Raspberry Pis and the websites they host.

In production it runs on the web Pi under gunicorn (see deploy/install.sh), behind nginx, which
also serves the Angular app from web/. Locally:  python app.py   (then `npm start` in web/). Install on the Pi: bash deploy/install.sh

It reaches every Pi over SSH, including the one it runs on. Nothing is installed on the other Pis:
the helper scripts in remote/ are streamed over SSH each time. Every /api call except login needs
a signed-in session (password + authenticator code, see auth.py / manage.py).
"""
import collections
import concurrent.futures as cf
import hashlib
import datetime as dt
import json
import os
import queue
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import ai
import auth
import autodeploy
import backups
import fixes
import frame
import push
import sessions
import streams
import uptime

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("DASHBOARD_CONFIG", ROOT / "config.json"))
EXAMPLE_PATH = ROOT / "config.example.json"
REMOTE = ROOT / "remote"
LOG_DIR = ROOT / "logs"
DATA_DIR = ROOT / "data"        # settings the dashboard makes itself (webhook secret, phones, devices); git-ignored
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


def script_cmd(cfg, pi, script, args=(), path=None):
    """SSH command that uploads a local script through stdin and runs it with bash."""
    quoted = " ".join(shlex.quote(str(a)) for a in args)
    remote = f'f=$(mktemp) && cat > "$f" && bash "$f" {quoted}; rc=$?; rm -f "$f"; exit $rc'
    body = (path or REMOTE / script).read_bytes().replace(b"\r\n", b"\n")   # survive a Windows CRLF checkout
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

    def run_to_file(self, cmd, stdin, path, timeout=3 * 3600):
        """Run a command whose stdout is data (a backup): stdout goes to `path`, stderr lines into the job."""
        with open(path, "wb") as out:
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                     stdout=out, stderr=subprocess.PIPE, **POPEN_FLAGS)
            except FileNotFoundError:
                self.log("✗ Can't run ssh.")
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
            for raw in iter(p.stderr.readline, b""):
                self.log("  " + raw.decode("utf-8", "replace"))
            rc = p.wait()
            killer.cancel()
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
            try:
                push.deploy_finished(title, target, rc)
            except Exception as e:
                print("notifications:", e, file=sys.stderr)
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
        record_uptime(cfg)
        try:
            push.check(cfg, STATUS)
        except Exception as e:
            print("notifications:", e, file=sys.stderr)
    finally:
        _refresh_lock.release()


def record_uptime(cfg):
    """One row per website, Pi and the API in logs/uptime.db (uptime.py)."""
    rows = []
    for k, st in STATUS["sites"].items():
        h = st.get("https") or {}
        rows.append((f"site:{k}", st.get("up"), h.get("ms"), h.get("code")))
    for k, st in STATUS["pis"].items():
        rows.append((f"pi:{k}", st.get("online"), st.get("ssh_ms"), None))
    a = STATUS.get("api")
    if a is not None:
        rows.append(("api", bool(a.get("code")) and a["code"] < 400, a.get("ms"), a.get("code")))
    try:
        uptime.record(rows)
    except Exception as e:
        print("uptime record failed:", e, file=sys.stderr)


def refresh_pi(cfg, pi):
    """Check one Pi again now (after an action on it), without waiting for the next round."""
    STATUS["pis"] = {**STATUS["pis"], pi["id"]: pi_status(cfg, pi)}


def refresher():
    pruned = 0
    while True:
        try:
            refresh_all()
            if time.time() - pruned > 6 * 3600:
                uptime.prune()
                pruned = time.time()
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
    if not (data and session.get("user") == data["username"] and session.get("v") == data.get("session_version", 1)):
        return False
    sid = session.get("sid")
    if not sid:          # signed in before devices were listed: list this one now rather than sign it out
        session["sid"] = sessions.start(client_ip(), request.headers.get("User-Agent"), "password")
        return True
    return sessions.valid(sid, client_ip())      # signed out from another device -> no longer valid


OPEN_ENDPOINTS = {"login", "session_info", "health", "github_hook", "passkey_login_options", "passkey_login_verify",
                  "frame_data", "frame_screen", "frame_setup"}     # github_hook checks GitHub's signature; frame_* check a frame key


@app.before_request
def guard():
    # Only answer to our own domain, so another site pointed at this server gets nothing.
    host = (request.host or "").split(":")[0].lower()
    if host not in allowed_hosts():
        abort(403, "Unknown host")
    # Changes need a header other websites can't send (and the cookie is SameSite=Strict),
    # so a page you visit elsewhere can never make the dashboard deploy or reboot something.
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Dashboard") != "1" \
            and request.endpoint != "github_hook":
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
@app.errorhandler(410)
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
    return finish_login(data, "password")


def finish_login(data, how):
    session.clear()
    session.permanent = True
    session.update(user=data["username"], v=data.get("session_version", 1),
                   sid=sessions.start(client_ip(), request.headers.get("User-Agent"), how))
    audit(f"login ({how})")
    return jsonify(authenticated=True, user=data["username"])


@app.post("/api/logout")
def logout():
    audit("logout")
    sessions.end(session.get("sid"))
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
    bk = backups.load()
    return jsonify(config=cfg, status=STATUS, jobs=jobs, user=session.get("user"),
                   backups={k: v for k, v in bk["last"].items()} if bk.get("used") else None,
                   problems=fixes.problems(cfg, STATUS) if STATUS.get("refreshed") else [])


@app.post("/api/refresh")
def refresh_now():
    refresh_all()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- Pi actions

def pi_deploy_job(cfg, pi_id, title=None):
    pi = find_pi(cfg, pi_id)
    command = (pi.get("deploy") or "").strip()
    if not command:
        abort(400, f"No deploy command set for {pi['name']}. Add one in its settings.")
    cmd, _ = shell_cmd(cfg, pi, command)
    return start_job(title or f"Deploy: {command}", pi["name"], lambda job: job.run(cmd), pi_id)


@app.post("/api/pis/<pi_id>/deploy")
def deploy_pi(pi_id):
    return jsonify(pi_deploy_job(load_config(), pi_id).summary())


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


@app.post("/api/pis/<pi_id>/auto-updates")
def pi_auto_updates(pi_id):
    """Turn automatic security updates on or off (remote/auto-updates.sh)."""
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    on = bool((request.get_json(force=True) or {}).get("on"))
    cmd, stdin = script_cmd(cfg, pi, "auto-updates.sh", ["on" if on else "off"])

    def run(job):
        rc = job.run(cmd, stdin, timeout=900)
        threading.Thread(target=refresh_pi, args=(cfg, pi), daemon=True).start()
        return rc

    audit(f"automatic updates {'on' if on else 'off'} for {pi['name']}")
    return jsonify(start_job(f"Automatic updates {'on' if on else 'off'}", pi["name"], run, pi_id).summary())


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


def site_deploy_job(cfg, domain, title=None, check=False):
    """Deploy a site. check: afterwards make sure it answers, and roll back to the previous version if it
    answered before and doesn't now (auto-deploys do this; you're not there to notice)."""
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    if site.get("deploy_command"):
        cmd, stdin = shell_cmd(cfg, pi, site["deploy_command"])
    else:
        cmd, stdin = script_cmd(cfg, pi, "site-deploy.sh", [domain])
    was_up = (STATUS["sites"].get(domain) or {}).get("up")

    def run(job):
        rc = job.run(cmd, stdin)
        if rc != 0 or not check or not was_up or site.get("deploy_command"):
            return rc
        job.log("==> Checking the site answers")
        for _ in range(4):
            time.sleep(5)
            r = http_check(f"https://{domain}/")
            if (r["code"] or 0) in range(200, 400):
                job.log(f"  ✓ {domain} answers {r['code']} in {r['ms']} ms")
                return 0
        job.log(f"  ✗ {domain} doesn't answer after the deploy ({r['code'] or r['error']}). Rolling back.")
        try:
            info = run_py(cfg, pi, "site.py", [domain], sudo=True, timeout=45)
            rel = sorted(info.get("releases") or [], key=lambda x: -x.get("mtime", 0))
        except RemoteError as e:
            job.log(f"  ✗ Couldn't list the earlier versions: {e}")
            return 4
        if not rel:
            job.log("  ✗ There's no earlier version to roll back to.")
            return 4
        cmd2, stdin2 = script_cmd(cfg, pi, "site-action.sh", ["rollback", domain, rel[0]["name"]])
        job.run(cmd2, stdin2)
        job.log(f"  ↩ Rolled back to {rel[0]['name']}. The push is still on GitHub; fix it and push again.")
        return 5

    return start_job(title or f"Deploy {domain}", domain, run, site["pi"])


@app.post("/api/sites/<domain>/deploy")
def deploy_site(domain):
    return jsonify(site_deploy_job(load_config(), domain).summary())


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


# --------------------------------------------------------------------------- AI (a local model, see ai.py)

class RemoteError(Exception):
    pass


def run_py(cfg, pi, script, args=(), sudo=False, timeout=60):
    """Run remote/<script> on a Pi (python3, script on stdin) and return the JSON it prints last."""
    py = "sudo -n python3" if sudo else "python3"
    cmd = ssh_base(cfg, pi) + [f"{py} - " + " ".join(shlex.quote(str(a)) for a in args)]
    body = (REMOTE / script).read_bytes().replace(b"\r\n", b"\n")
    try:
        p = subprocess.run(cmd, input=body, capture_output=True, timeout=timeout, **POPEN_FLAGS)
    except subprocess.TimeoutExpired:
        raise RemoteError(f"{pi['name']} took too long to answer.")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        raise RemoteError(ssh_hint(err) or (err.splitlines()[-1] if err else f"{script} failed on {pi['name']}"))
    try:
        return json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RemoteError(f"{pi['name']} sent back something unexpected.")


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def stream_answer(cfg, system, prompt, what, before=(), max_tokens=300):
    """Server-sent events: any `before` events, then the answer as it's written (event: text),
    then `done` or `error`. Closing the page stops the model."""
    if ai.busy():
        abort(409, f"The AI is busy with {ai.busy()}. Try again in a minute.")
    q = queue.Queue()
    cancel = threading.Event()

    def on_text(t):
        if cancel.is_set():
            raise ai.AIError("Stopped")
        q.put(("text", t))

    def work():
        try:
            q.put(("done", {"text": ai.generate(cfg, system, prompt, on_text, max_tokens, what)}))
        except ai.AIError as e:
            q.put(("error", {"error": str(e)}))
        except Exception as e:                     # never leave the page waiting
            q.put(("error", {"error": f"{type(e).__name__}: {e}"}))

    def gen():
        for ev, data in before:
            yield sse(ev, data)
        threading.Thread(target=work, daemon=True).start()
        try:
            while True:
                try:
                    kind, val = q.get(timeout=15)
                except queue.Empty:
                    yield ": still thinking\n\n"          # keeps nginx/Apache from timing out while the model loads
                    continue
                yield sse(kind, val)
                if kind != "text":
                    return
        finally:
            cancel.set()

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/ai/status")
def ai_status():
    cfg = load_config()
    out = ai.status(cfg)
    pi = next((p for p in cfg["pis"] if p["id"] == out["pi"]), None)
    out["pi_name"] = pi["name"] if pi else out["pi"]
    return jsonify(out)


AI_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?$")


@app.post("/api/ai/setup")
def ai_setup():
    cfg = load_config()
    s = ai.settings(cfg)
    pi = find_pi(cfg, s["pi"])
    body = request.get_json(silent=True) or {}
    remove = bool(body.get("remove"))
    model = str(body.get("model") or s["model"]).strip().lower()
    # bigger models need a bigger cap: the 4B ones are ~3.4 GB before any context
    big = re.search(r":(?:e?4b|[4-9][.\d]*b)\b", model)
    memory = str(body.get("memory") or s.get("memory") or ("6G" if big else "4G")).strip().upper()
    if not remove and not AI_MODEL_RE.match(model):
        abort(400, "That doesn't look like an Ollama model name (e.g. qwen3.5:2b)")
    size = re.search(r":e?(\d+(?:\.\d+)?)b\b", model)
    if not remove and size and float(size.group(1)) >= 6:
        abort(400, f"{model} is too big for a Pi: it needs more memory than the websites can spare. qwen3.5:4b is the largest that fits.")
    if not re.match(r"^\d+[MG]$", memory):
        abort(400, "Memory limit should look like 4G")
    cmd, stdin = script_cmd(cfg, pi, "ai-setup.sh", ["remove"] if remove else [model, memory])

    def run(job):
        rc = job.run(cmd, stdin, timeout=3600)
        if rc == 0 and not remove and model != s["model"]:
            with _cfg_lock:
                c = load_config()
                c.setdefault("ai", {})["model"] = model
                save_config(c)
            job.log(f"  ✓ The dashboard now uses {model}")
        return rc

    title = "Remove AI" if remove else f"Set up AI ({model})"
    return jsonify(start_job(title, pi["name"], run, pi["id"]).summary())


@app.post("/api/ai/explain")
def ai_explain():
    """Explain a finished job's output, or a service's recent log, in plain English."""
    cfg = load_config()
    body = request.get_json(force=True) or {}
    kind = body.get("kind")
    if ai.busy():
        abort(409, f"The AI is busy with {ai.busy()}. Try again in a minute.")
    if kind == "job":
        job = JOBS.get(str(body.get("id"))) or abort(404, "That job is no longer in memory.")
        if job.rc is None:
            abort(409, "Wait for it to finish first.")
        outcome = "It succeeded." if job.rc == 0 else f"It FAILED with exit code {job.rc}."
        head = f"The command “{job.title}” ran on {job.target}. {outcome}"
        text = ai.excerpt(job.lines[1:])               # line 0 is our own "$ title" header
        what = f"explaining “{job.title}”"
    elif kind == "service":
        pi = find_pi(cfg, body.get("pi"))
        name = str(body.get("name") or "")
        if not SERVICE_RE.match(name):
            abort(400, "Bad service name")
        q = shlex.quote(name)
        remote = (f"systemctl show {q} -p ActiveState,SubState,Result,ExecMainStatus,NRestarts,Description --no-pager; "
                  f"echo ---; (sudo -n journalctl -u {q} -n 150 --no-pager -o short 2>/dev/null"
                  f" || journalctl -u {q} -n 150 --no-pager -o short)")
        try:
            p = subprocess.run(ssh_base(cfg, pi) + [remote], capture_output=True, timeout=30, **POPEN_FLAGS)
        except subprocess.TimeoutExpired:
            abort(504, f"{pi['name']} took too long to answer.")
        out = p.stdout.decode("utf-8", "replace")
        if p.returncode == 255:
            abort(502, ssh_hint(p.stderr.decode("utf-8", "replace")) or "Couldn't reach the Pi")
        props, _, log = out.partition("---\n")
        state = dict(ln.split("=", 1) for ln in props.splitlines() if "=" in ln)
        desc = f" ({state['Description']})" if state.get("Description") else ""
        head = (f"The systemd service {name}{desc} on {pi['name']} is "
                f"{state.get('ActiveState', '?')}/{state.get('SubState', '?')}, result={state.get('Result', '?')}, "
                f"exit status {state.get('ExecMainStatus', '?')}, restarted {state.get('NRestarts', '0')} times.")
        text = ai.excerpt(log.splitlines())
        what = f"explaining {name}"
    else:
        abort(400, "Say what to explain")
    if not text.strip():
        text = "(no output)"
    audit(what)
    return stream_answer(cfg, ai.EXPLAIN_SYSTEM, f"{head}\n\nOutput:\n{text}", what)


# ------------------------------------------------------------------ deploy on push (see autodeploy.py)

autodeploy.init(DATA_DIR / "autodeploy.json")
push.init(DATA_DIR / "push.json")


@app.post("/api/hooks/github")
def github_hook():
    """GitHub calls this on every push. Open to the internet, so it trusts nothing but the signature."""
    body = request.get_data(cache=True, as_text=False)
    if len(body) > 5_000_000:
        abort(413, "Too big")
    if not autodeploy.signature_ok(body, request.headers.get("X-Hub-Signature-256")):
        time.sleep(0.5)
        abort(401, "Bad signature")
    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return jsonify(ok=True, pong=True)
    if event != "push":
        return jsonify(ok=True, ignored=event)
    try:
        p = json.loads(body)
    except ValueError:
        abort(400, "Not JSON")
    repo = autodeploy.repo_name((p.get("repository") or {}).get("full_name") or "")
    branch = (p.get("repository") or {}).get("default_branch") or "main"
    head = p.get("head_commit") or {}
    sha, msg = (p.get("after") or "")[:7], (head.get("message") or "").splitlines()[0][:80] if head else ""
    if p.get("deleted") or p.get("ref") != f"refs/heads/{branch}":
        autodeploy.remember({"repo": repo, "ref": p.get("ref"), "commit": sha, "started": [], "note": f"not {branch}, ignored"})
        return jsonify(ok=True, ignored=p.get("ref"))
    cfg = load_config()
    keys, off = autodeploy.matching(cfg, repo)
    started = [auto_deploy(cfg, k, sha, msg) for k in keys]
    note = "" if keys else f"auto-deploy is off for {', '.join(k.split(':', 1)[1] for k in off)}" if off \
        else "no site or Pi is set up from this repo"
    autodeploy.remember({"repo": repo, "ref": p.get("ref"), "commit": sha, "message": msg, "started": started, "note": note})
    return jsonify(ok=True, started=started), 202


def auto_deploy(cfg, key, sha, msg):
    """Start one auto-deploy. If that site or Pi is busy, wait for it (up to 30 minutes) and then start."""
    kind, _, ident = key.partition(":")
    title = f"Auto-deploy {ident if kind == 'site' else find_pi(cfg, ident)['name']} · {sha} {msg}".strip()

    def go():
        return site_deploy_job(cfg, ident, title, check=True) if kind == "site" else pi_deploy_job(cfg, ident, title)

    try:
        return {"target": key, "job": go().id}
    except HTTPException as e:
        if e.code != 409:
            return {"target": key, "error": e.description}

    def later():
        for _ in range(360):
            time.sleep(5)
            try:
                go()
                return
            except HTTPException as e:
                if e.code != 409:
                    return
    threading.Thread(target=later, daemon=True).start()
    return {"target": key, "queued": True}


@app.get("/api/autodeploy")
def autodeploy_info():
    cfg = load_config()
    d = autodeploy.load()
    off = set(d.get("off") or [])
    domain = cfg.get("domain") or request.host
    return jsonify(
        url=f"https://{domain}/api/hooks/github", has_secret=bool(d.get("secret")),
        targets=[{"key": k, "label": label, "repo": autodeploy.repo_of(cfg, k, d), "on": k not in off}
                 for k, label in autodeploy.targets(cfg)],
        recent=(d.get("recent") or [])[:15], discovered=d.get("discovered"))


@app.post("/api/autodeploy/secret")
def autodeploy_secret():
    """Show the secret (making one the first time). new=true replaces it; GitHub then needs the new one."""
    new = bool((request.get_json(force=True, silent=True) or {}).get("new"))
    audit("auto-deploy: " + ("new webhook secret" if new else "show webhook secret"))
    return jsonify(secret=autodeploy.new_secret() if new else autodeploy.secret())


@app.post("/api/autodeploy/toggle")
def autodeploy_toggle():
    body = request.get_json(force=True) or {}
    key, on = str(body.get("key", "")), bool(body.get("on"))
    if key not in {k for k, _ in autodeploy.targets(load_config())}:
        abort(400, "Unknown site or Pi")

    def f(d):
        off = set(d.get("off") or [])
        (off.discard if on else off.add)(key)
        d["off"] = sorted(off)
    autodeploy.update(f)
    audit(f"auto-deploy {'on' if on else 'off'} for {key}")
    return jsonify(ok=True)


@app.post("/api/autodeploy/discover")
def autodeploy_discover():
    """Find each site's and Pi's GitHub repo from its checkout's git remote."""
    cfg = load_config()

    def remote_in(pi, command):
        """The repo of the folder a deploy command cds into."""
        folder = autodeploy.deploy_dir(command)
        if not folder or not re.match(r"^[~\w./-]+$", folder):
            return None
        try:
            r = subprocess.run(ssh_base(cfg, pi) + [f"git -C {folder} remote get-url origin"], capture_output=True,
                               timeout=20, **POPEN_FLAGS)
            return autodeploy.repo_name(r.stdout.decode().strip()) if r.returncode == 0 else None
        except subprocess.TimeoutExpired:
            return None

    def site_repo(s):
        pi = find_pi(cfg, s["pi"])
        if s.get("deploy_command"):                    # e.g. the dashboard itself: cd ~/dashboard && ./deploy.sh
            return remote_in(pi, s["deploy_command"])
        try:
            return autodeploy.repo_name((run_py(cfg, pi, "site.py", [s["domain"]], sudo=True, timeout=45)
                                         .get("git") or {}).get("remote"))
        except Exception:
            return None

    def pi_repo(p):
        return remote_in(p, p.get("deploy"))

    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        found = {f"site:{s['domain']}": ex.submit(site_repo, s) for s in cfg["sites"]}
        found.update({f"pi:{p['id']}": ex.submit(pi_repo, p) for p in cfg["pis"] if (p.get("deploy") or "").strip()})
        found = {k: f.result() for k, f in found.items()}

    def save(d):
        d["repos"] = {**(d.get("repos") or {}), **{k: v for k, v in found.items() if v}}
        d["discovered"] = time.time()
    autodeploy.update(save)
    return autodeploy_info()


# ------------------------------------------------------------------ phone notifications (see push.py)

@app.get("/api/push")
def push_info():
    d = push.load()
    on = push.events_on(d)
    return jsonify(public_key=push.public_key(), events=[{"key": k, "label": v, "on": on[k]} for k, v in push.EVENTS.items()],
                   devices=[{"endpoint": s["endpoint"], "label": s["label"], "created": s["created"]} for s in d.get("subs") or []])


@app.post("/api/push/subscribe")
def push_subscribe():
    body = request.get_json(force=True) or {}
    try:
        push.subscribe(body.get("subscription"), body.get("label"))
    except ValueError as e:
        abort(400, str(e))
    email = load_config().get("letsencrypt_email")
    if email:
        push.update(lambda d: d.__setitem__("contact", f"mailto:{email}"))
    audit(f"notifications on for {str(body.get('label'))[:40]}")
    return push_info()


@app.post("/api/push/unsubscribe")
def push_unsubscribe():
    push.unsubscribe(str((request.get_json(force=True) or {}).get("endpoint", "")))
    audit("notifications off for a device")
    return push_info()


@app.post("/api/push/events")
def push_events():
    body = request.get_json(force=True) or {}
    key, on = str(body.get("key")), bool(body.get("on"))
    if key not in push.EVENTS:
        abort(400, "Unknown kind of notification")
    push.update(lambda d: d.setdefault("events", {}).__setitem__(key, on))
    return push_info()


@app.post("/api/push/test")
def push_test():
    n = push.send("Notifications work", "This is how a problem will look. Tap to open the dashboard.", "/", "test", wait=True)
    if not n:
        abort(502, "No device got it. Turn notifications on again on your phone.")
    return jsonify(sent=n)


# ------------------------------------------------------------------ nightly backups (see backups.py)

backups.init(DATA_DIR / "backups.json")
BACKUP_SCRIPT = ROOT.parent / "deploy" / "migrate" / "backup.sh"


def backup_job(cfg, pi, why="by hand"):
    """Back up one Pi onto the drive: the two parts of backup.sh over SSH, put together into one file."""

    def run(job):
        ok, err = backups.ready()
        if not ok:
            job.log(f"✗ {err}")
            backups.record(pi["id"], {"ok": False, "error": err})
            return 2
        t0 = time.time()
        dest = Path(backups.MOUNT) / pi["id"]
        stage = Path(backups.MOUNT) / ".staging" / f"{pi['id']}-{int(t0)}"
        dest.mkdir(parents=True, exist_ok=True)
        stage.mkdir(parents=True, exist_ok=True)
        prev = (backups.files(pi["id"]) or [{}])[0].get("size") or 0
        free = shutil.disk_usage(backups.MOUNT).free
        if prev and free < prev * 2.2:            # the parts, then the finished file
            gone = backups.prune(pi["id"], max(1, backups.load()["keep"] - 1))
            if gone:
                job.log(f"  Made room by deleting the oldest backup: {', '.join(gone)}")
        try:
            job.log("==> Inventory and database copies")
            cmd, stdin = script_cmd(cfg, pi, None, ["--part", "inventory"], path=BACKUP_SCRIPT)
            rc = job.run_to_file(cmd, stdin, stage / "inventory.tar", timeout=1800)
            if rc != 0:
                raise RuntimeError(f"the inventory part failed (exit {rc})")
            with tarfile.open(stage / "inventory.tar") as t:
                names = t.getnames()
                top = names[0].split("/")[0] if names else ""
                # only plain files and folders, all inside one folder with a backup's name
                if not backups.NAME_RE.match(top + ".tar") or any(
                        n.split("/")[0] != top or ".." in n.split("/") or n.startswith("/") for n in names) or \
                        any(not (m.isfile() or m.isdir()) for m in t.getmembers()):
                    raise RuntimeError("the inventory came back in an unexpected shape")
                t.extractall(stage)
            (stage / "inventory.tar").unlink()
            job.log("==> Files (this takes a while)")
            cmd, stdin = script_cmd(cfg, pi, None, ["--part", "files"], path=BACKUP_SCRIPT)
            rc = job.run_to_file(cmd, stdin, stage / top / "files.tar.gz")
            if rc != 0:
                raise RuntimeError(f"the files part failed (exit {rc})")
            shutil.copy(BACKUP_SCRIPT, stage / top / "backup.sh")
            job.log("==> Putting it together on the drive")
            final = dest / f"{top}.tar"
            r = subprocess.run(["tar", "-cf", str(final) + ".part", "-C", str(stage), top], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"tar failed: {r.stderr.strip()[:200]}")
            os.replace(str(final) + ".part", final)
            h = hashlib.sha256()
            with open(final, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            (dest / f"{top}.tar.sha256").write_text(f"{h.hexdigest()}  {top}.tar\n")
            size = final.stat().st_size
            gone = backups.prune(pi["id"], backups.load()["keep"])
            secs = round(time.time() - t0)
            job.log(f"  ✓ {final.name}, {size / 1e6:,.0f} MB, in {secs // 60} min {secs % 60} s"
                    + (f". Deleted the oldest: {', '.join(gone)}" if gone else ""))
            backups.record(pi["id"], {"ok": True, "size": size, "file": final.name, "seconds": secs, "why": why})
            return 0
        except Exception as e:
            job.log(f"  ✗ {e}")
            backups.record(pi["id"], {"ok": False, "error": str(e)[:300], "why": why})
            push.send(f"Backup of {pi['name']} failed", str(e)[:150], "/settings#backups", f"backup:{pi['id']}", "backup_failed")
            return 3
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    return start_job(f"Back up {pi['name']}", pi["name"], run, pi["id"])


def backup_scheduler():
    """Once a night (backups.json "time", default 03:30): every Pi in turn, one at a time."""
    while True:
        time.sleep(60)
        try:
            now = dt.datetime.now()
            if not backups.load().get("used") or not backups.due(now):
                continue
            backups.mark_night(now)
            cfg = load_config()
            off = set(backups.load()["off"])
            for pi in cfg["pis"]:
                if pi["id"] in off or not (STATUS["pis"].get(pi["id"]) or {}).get("online"):
                    if pi["id"] not in off:
                        backups.record(pi["id"], {"ok": False, "error": "offline at backup time", "why": "nightly"})
                    continue
                for _ in range(120):                  # wait if it's busy with something else
                    try:
                        job = backup_job(cfg, pi, "nightly")
                        break
                    except HTTPException:
                        time.sleep(30)
                else:
                    continue
                with job.cond:
                    while job.rc is None:
                        job.cond.wait(30)
        except Exception as e:
            print("backup scheduler:", e, file=sys.stderr)


def web_pi(cfg):
    return find_pi(cfg, cfg.get("web_pi") or cfg["pis"][0]["id"])


def drive_script(cfg, *args):
    """Run usb-drive.sh on the web Pi and return its JSON."""
    cmd, stdin = script_cmd(cfg, web_pi(cfg), "usb-drive.sh", list(args))
    r = subprocess.run(cmd, input=stdin, capture_output=True, timeout=60, **POPEN_FLAGS)
    try:
        return json.loads(r.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RemoteError((r.stderr.decode().strip().splitlines() or ["usb-drive.sh gave no answer"])[-1])


@app.get("/api/backups")
def backups_info():
    cfg = load_config()
    d = backups.load()
    try:
        drive = drive_script(cfg, "status")
    except (RemoteError, subprocess.TimeoutExpired) as e:
        drive = {"mounted": False, "error": str(e)}
    pis = [{"id": p["id"], "name": p["name"], "on": p["id"] not in d["off"], "last": d["last"].get(p["id"]),
            "files": backups.files(p["id"])[:10]} for p in cfg["pis"]]
    return jsonify(drive=drive, time=d["time"], keep=d["keep"], pis=pis, used=bool(d.get("used")))


@app.post("/api/backups/drives")
def backups_drives():
    try:
        return jsonify(drive_script(load_config(), "list"))
    except (RemoteError, subprocess.TimeoutExpired) as e:
        abort(502, f"Couldn't list the USB drives: {e}")


@app.post("/api/backups/drive")
def backups_use_drive():
    """Use a USB partition for backups (mount it), or format it first (erases it)."""
    body = request.get_json(force=True) or {}
    cfg = load_config()
    if body.get("format"):
        dev = str(body.get("path", ""))
        if not re.match(r"^/dev/(sd[a-z]+[0-9]*|nvme[0-9]+n[0-9]+(p[0-9]+)?)$", dev):
            abort(400, "That isn't a USB drive")
        args, title = ["format", dev], f"Format {dev} for backups"
    else:
        uuid_ = str(body.get("uuid", ""))
        if not re.match(r"^[A-Za-z0-9-]{4,64}$", uuid_):
            abort(400, "That isn't a partition id")
        args, title = ["use", uuid_], "Set up the backup drive"
    pi = web_pi(cfg)
    cmd, stdin = script_cmd(cfg, pi, "usb-drive.sh", args)

    def run(job):
        rc = job.run(cmd, stdin, timeout=600)
        if rc == 0:
            backups.update(lambda d: d.__setitem__("used", True))
        return rc

    audit(title)
    return jsonify(start_job(title, pi["name"], run, pi["id"]).summary())


@app.post("/api/backups/run")
def backups_run():
    """Back up one Pi now (pi), or all of them one after another."""
    cfg = load_config()
    pid = (request.get_json(force=True, silent=True) or {}).get("pi")
    if pid:
        return jsonify(backup_job(cfg, find_pi(cfg, pid)).summary())

    def all_():
        for pi in cfg["pis"]:
            if pi["id"] in backups.load()["off"]:
                continue
            try:
                job = backup_job(cfg, pi)
            except HTTPException:
                continue
            with job.cond:
                while job.rc is None:
                    job.cond.wait(30)
    threading.Thread(target=all_, daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/backups/settings")
def backups_settings():
    body = request.get_json(force=True) or {}

    def f(d):
        if "time" in body:
            if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", str(body["time"])):
                abort(400, "Time looks like 03:30")
            d["time"] = body["time"]
        if "keep" in body:
            d["keep"] = max(1, min(int(body["keep"]), 60))
        if "pi" in body:
            off = set(d["off"])
            (off.discard if body.get("on") else off.add)(str(body["pi"]))
            d["off"] = sorted(off)
    backups.update(f)
    return backups_info()


# ------------------------------------------------------------------ passkeys and signed-in devices

sessions.init(DATA_DIR / "sessions.json")


def relying_party():
    """Passkeys belong to one site: this host, at this exact origin (https://laezydashboard.com). The origin is
    the browser's own (a proxy can drop the port from Host), accepted only for an allowed host, over https
    (plain http only on localhost)."""
    host = (request.host or "").split(":")[0].lower()
    if host not in allowed_hosts():
        abort(403, "Unknown host")
    origin = request.headers.get("Origin") or f"{request.scheme}://{request.host}"
    u = urllib.parse.urlsplit(origin)
    if (u.hostname or "").lower() != host or not (u.scheme == "https" or (u.scheme == "http" and host in ("localhost", "127.0.0.1"))):
        abort(403, "Passkeys only work on the dashboard's own https address")
    return host, f"{u.scheme}://{u.netloc}"


def _wa():
    import webauthn
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, structs
    return webauthn, base64url_to_bytes, bytes_to_base64url, structs


@app.get("/api/account")
def account_info():
    data = auth.load() or {}
    return jsonify(user=data.get("username"),
                   passkeys=[{k: p.get(k) for k in ("id", "name", "created", "last_used", "rp_id")} for p in data.get("passkeys") or []],
                   sessions=sessions.listing(session.get("sid")))


@app.post("/api/passkeys/register/options")
def passkey_register_options():
    wa, b2, tob, st = _wa()
    data = auth.load()
    host, _ = relying_party()
    opts = wa.generate_registration_options(
        rp_id=host, rp_name="Laezy Dashboard", user_id=data["username"].encode(), user_name=data["username"],
        user_display_name=data["username"],
        exclude_credentials=[st.PublicKeyCredentialDescriptor(id=b2(p["id"])) for p in data.get("passkeys") or []],
        authenticator_selection=st.AuthenticatorSelectionCriteria(
            resident_key=st.ResidentKeyRequirement.REQUIRED, user_verification=st.UserVerificationRequirement.REQUIRED))
    session["pk_reg"] = tob(opts.challenge)
    return Response(wa.options_to_json(opts), mimetype="application/json")


@app.post("/api/passkeys/register/verify")
def passkey_register_verify():
    wa, b2, tob, st = _wa()
    body = request.get_json(force=True) or {}
    host, origin = relying_party()
    chal = session.pop("pk_reg", None)
    if not chal:
        abort(400, "Start again: the request expired")
    try:
        v = wa.verify_registration_response(credential=body.get("credential"), expected_challenge=b2(chal),
                                            expected_origin=origin, expected_rp_id=host, require_user_verification=True)
    except Exception as e:
        abort(400, f"The passkey couldn't be checked: {e}")
    name = str(body.get("name") or "Passkey").strip()[:60] or "Passkey"
    data = auth.load()
    data.setdefault("passkeys", []).append({"id": tob(v.credential_id), "public_key": tob(v.credential_public_key),
                                            "sign_count": v.sign_count, "name": name, "rp_id": host,
                                            "created": time.time(), "last_used": None})
    auth.save(data)
    audit(f"passkey added: {name}")
    return account_info()


@app.post("/api/passkeys/delete")
def passkey_delete():
    pid = str((request.get_json(force=True) or {}).get("id", ""))
    data = auth.load()
    before = len(data.get("passkeys") or [])
    data["passkeys"] = [p for p in data.get("passkeys") or [] if p["id"] != pid]
    if len(data["passkeys"]) == before:
        abort(404, "No such passkey")
    auth.save(data)
    audit("passkey removed")
    return account_info()


@app.post("/api/login/passkey/options")
def passkey_login_options():
    wa, b2, tob, st = _wa()
    data = auth.load()
    if not data or not data.get("passkeys"):
        abort(400, "No passkeys are set up yet. Sign in with your password and code, then add one in Settings.")
    if auth.locked_out(client_ip()):
        abort(429, "Too many failed attempts. Try again later.")
    host, _ = relying_party()
    opts = wa.generate_authentication_options(rp_id=host, user_verification=st.UserVerificationRequirement.REQUIRED)
    session["pk_auth"] = tob(opts.challenge)                 # any passkey of this site will do: no username needed
    return Response(wa.options_to_json(opts), mimetype="application/json")


@app.post("/api/login/passkey/verify")
def passkey_login_verify():
    wa, b2, tob, st = _wa()
    ip = client_ip()
    wait = auth.locked_out(ip)
    if wait:
        abort(429, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.")
    body = request.get_json(force=True) or {}
    cred = body.get("credential") or {}
    host, origin = relying_party()
    chal = session.pop("pk_auth", None)
    data = auth.load() or {}
    pk = next((p for p in data.get("passkeys") or [] if p["id"] == cred.get("id") and p.get("rp_id", host) == host), None)
    try:
        if not chal or not pk:
            raise ValueError("unknown passkey" if chal else "expired")
        v = wa.verify_authentication_response(credential=cred, expected_challenge=b2(chal), expected_rp_id=host,
                                              expected_origin=origin, credential_public_key=b2(pk["public_key"]),
                                              credential_current_sign_count=pk.get("sign_count", 0), require_user_verification=True)
    except Exception as e:
        auth.record_failure(ip)
        time.sleep(1)
        audit(f"PASSKEY LOGIN FAILED ({str(e)[:60]})")
        abort(401, "That passkey didn't work here." if pk or not chal else "Start again: the request expired.")
    pk["sign_count"], pk["last_used"] = v.new_sign_count, time.time()
    auth.save(data)
    auth.clear_failures(ip)
    return finish_login(data, f"passkey: {pk['name']}")


@app.post("/api/account/sessions/end")
def end_session():
    """Sign out one device, or every device but this one (others=true)."""
    body = request.get_json(force=True) or {}
    if body.get("others"):
        n = sessions.end_others(session.get("sid"))
        audit(f"signed out {n} other device(s)")
    else:
        sid = str(body.get("id", ""))
        sessions.end(sid)
        audit("signed out a device")
        if sid == session.get("sid"):
            session.clear()
    return account_info() if signed_in() else jsonify(ok=True)



# ------------------------------------------------------------------ wall frame (see frame.py)

FRAME_SETUP = ROOT.parent / "deploy" / "frame" / "setup-frame.sh"


def need_frame_key():
    """Frame endpoints take a frame key instead of a sign-in. They only read a short summary."""
    if not frame.check(request.headers.get("X-Frame-Key", ""), client_ip()):
        abort(403, "This frame key isn't valid any more. Make a new one in Settings › Wall frame.")


def frame_problems(cfg):
    out = []
    for p in cfg["pis"]:
        s = STATUS["pis"].get(p["id"]) or {}
        if s and not s.get("online"):
            out.append({"id": f"offline:{p['id']}", "kind": "offline", "title": f"{p['name']} is offline",
                        "detail": s.get("error")})
    a = STATUS.get("api")
    if a is not None and not (a.get("code") and a["code"] < 400):
        out.append({"id": "api", "kind": "api", "title": "The API isn't answering", "detail": a.get("error")})
    for x in fixes.problems(cfg, STATUS) if STATUS.get("refreshed") else []:
        out.append({k: x.get(k) for k in ("id", "kind", "title", "detail")})
    return out


@app.get("/api/frame")
def frame_data():
    """Everything the wall frame shows. Names and figures only: no addresses, logs or settings."""
    need_frame_key()
    cfg = load_config()
    keys = [f"site:{s['domain']}" for s in cfg["sites"]] + [f"pi:{p['id']}" for p in cfg["pis"]]
    ut = uptime.summary(keys, 30)

    def hist(key):
        u = ut.get(key) or {}
        return {"up_pct": u.get("up_pct"), "daily": [d["up_pct"] for d in u.get("daily", [])]}

    pis = []
    for p in cfg["pis"]:
        s = STATUS["pis"].get(p["id"]) or {}
        down = [n for n, v in (s.get("services") or {}).items() if v.get("state") not in ("active", None)]
        pis.append({"id": p["id"], "name": p["name"], "online": bool(s.get("online")), "checked": s.get("checked"),
                    "temp_c": s.get("temp_c"), "disk_pct": s.get("disk_used_pct"), "mem_pct": s.get("mem_used_pct"),
                    "load": (s.get("load") or [None])[0], "cpus": s.get("cpus"), "uptime_s": s.get("uptime_s"),
                    "services_down": down, **hist(f"pi:{p['id']}")})
    sites = []
    for site in cfg["sites"]:
        s = STATUS["sites"].get(site["domain"]) or {}
        sites.append({"domain": site["domain"], "up": s.get("up") if s else None,
                      "ms": (s.get("https") or {}).get("ms"), "cert_days": (s.get("cert") or {}).get("days"),
                      **hist(f"site:{site['domain']}")})
    a = STATUS.get("api")
    api_state = None if a is None else {"up": bool(a.get("code")) and a["code"] < 400, "ms": a.get("ms")}

    d = latest_digest()
    summary = d and {"date": d.get("date"), "text": d.get("text"), "attention": (d.get("attention") or [])[:6],
                     "fine": (d.get("fine") or [])[:4]}

    bk = backups.load()
    backup_state = None
    if bk.get("used"):
        names = {p["id"]: p["name"] for p in cfg["pis"]}
        last = {pid: v for pid, v in bk["last"].items() if pid in names and pid not in bk.get("off", [])}
        backup_state = {"failed": [names[pid] for pid, v in last.items() if not v.get("ok")],
                        "ok": len([v for v in last.values() if v.get("ok")]),
                        "at": max((v.get("at") or 0 for v in last.values()), default=None) or None}

    with _jobs_lock:
        deploys = [JOBS[j].summary() for j in reversed(JOB_ORDER) if j in JOBS and "eploy" in JOBS[j].title]
    last_deploy = next(({"title": j["title"], "ok": j["rc"] == 0, "running": j["running"],
                         "at": j["finished"] or j["started"]} for j in deploys), None)

    return jsonify(now=time.time(), screen="on" if frame.screen_on() else "off", refreshed=STATUS.get("refreshed"),
                   pis=pis, sites=sites, api=api_state, problems=frame_problems(cfg), summary=summary,
                   backups=backup_state, last_deploy=last_deploy)


@app.get("/api/frame/screen")
def frame_screen():
    """`on` or `off`: the frame's Pi asks every minute and switches its screen to match."""
    need_frame_key()
    return Response("on\n" if frame.screen_on() else "off\n", mimetype="text/plain")


@app.get("/api/frame/setup.sh")
def frame_setup():
    """The setup script for the Pi behind the screen, with this dashboard's address filled in.
    The key isn't written into it: the script reads it from the X-Frame-Key header you send, via $FRAME_KEY."""
    need_frame_key()
    cfg = load_config()
    base = f"https://{cfg.get('domain') or request.host}"
    script = FRAME_SETUP.read_text(encoding="utf-8").replace("__DASHBOARD_URL__", base)
    return Response(script, mimetype="text/x-shellscript")


@app.get("/api/frame/keys")
def frame_keys():
    cfg = load_config()
    return jsonify(keys=frame.public_keys(), night=frame.load().get("night"),
                   url=f"https://{cfg.get('domain') or request.host}")


@app.post("/api/frame/keys")
def frame_key_create():
    name = str((request.get_json(force=True) or {}).get("name", "")).strip()[:40] or "Wall frame"
    key, entry = frame.create_key(name)
    audit(f"made a frame key: {name}")
    return jsonify(key=key, id=entry["id"])


@app.post("/api/frame/keys/delete")
def frame_key_delete():
    key_id = str((request.get_json(force=True) or {}).get("id", ""))
    if not frame.delete_key(key_id):
        abort(404, "No such key")
    audit("removed a frame key")
    return frame_keys()


@app.post("/api/frame/night")
def frame_night():
    body = request.get_json(force=True) or {}
    if not body.get("enabled"):
        frame.set_night(None)
    else:
        off, on = str(body.get("off", "")), str(body.get("on", ""))
        if not (re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", off) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", on)) or off == on:
            abort(400, "Pick two different times")
        frame.set_night({"off": off, "on": on})
    audit("changed the frame's night hours")
    return frame_keys()

# ------------------------------------------------------------------ fix it (see fixes.py)

@app.post("/api/fix/diagnose")
def fix_diagnose():
    """Look into one problem and suggest a fix. Server-sent events: `step` while it works, then `result`
    (or `error`). Nothing is changed on any Pi here; /api/fix/apply does that, after you approve."""
    cfg = load_config()
    p = fixes.parse_id((request.get_json(force=True) or {}).get("problem"), cfg)
    if not p:
        abort(400, "Unknown problem")
    live = next((x for x in fixes.problems(cfg, STATUS) if x["id"] == p["id"]), None)
    p = {**p, **(live or {})}
    pi = find_pi(cfg, p["pi"])
    q = queue.Queue()

    def work():
        try:
            if p["kind"] == "reboot":
                ev = {}
            else:
                q.put(("step", {"text": f"Looking on {pi['name']}"}))
                if p["kind"] == "api":
                    args = [p["kind"], fixes.api_port(cfg)] + ([fixes.api_service(cfg)] if fixes.api_service(cfg) else [])
                else:
                    args = [p["kind"]] + ([p["target"]] if p["target"] else [])
                ev = run_py(cfg, pi, "fixcheck.py", args, sudo=True, timeout=60)
            info = None
            if p["kind"] == "site":
                try:
                    info = run_py(cfg, pi, "site.py", [p["target"]], sudo=True, timeout=45)
                except RemoteError:
                    pass
            found = fixes.candidates(cfg, p, ev, info)
            pick, why, ai_error = None, "", None
            if ai.status(cfg).get("installed"):
                q.put(("step", {"text": "Asking the AI which fix fits"}))
                try:
                    pick, why = fixes.choose(cfg, p, ev, found)
                except ai.AIError as e:
                    ai_error = str(e)
            else:
                ai_error = "The AI isn't set up, so this is the dashboard's own guess."
            if ai_error and found:
                pick = found[0]["id"]                  # rules put the likeliest fix first
            sid = fixes.remember(p, found)
            q.put(("result", {"id": sid, "problem": {k: p.get(k) for k in ("id", "kind", "title", "detail")},
                              "pick": pick, "why": why, "ai_error": ai_error, "fixes": [fixes.public(f) for f in found],
                              "evidence": fixes.evidence_text(p, ev) if ev else None, "model": ai.settings(cfg)["model"]}))
        except RemoteError as e:
            q.put(("error", {"error": str(e)}))
        except Exception as e:
            q.put(("error", {"error": f"{type(e).__name__}: {e}"}))

    def gen():
        threading.Thread(target=work, daemon=True).start()
        while True:
            try:
                kind, val = q.get(timeout=15)
            except queue.Empty:
                yield ": still working\n\n"
                continue
            yield sse(kind, val)
            if kind != "step":
                return

    audit(f"look into: {p['title']}")
    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/fix/apply")
def fix_apply():
    """Run a fix that /api/fix/diagnose suggested. The page sends only the suggestion id and which fix;
    the commands come from what the dashboard stored, never from the page."""
    body = request.get_json(force=True) or {}
    sug = fixes.SUGGESTIONS.get(str(body.get("id")))
    if not sug:
        abort(410, "That suggestion is too old. Look into the problem again.")
    fix = next((f for f in sug["fixes"] if f["id"] == body.get("fix")), None)
    if not fix:
        abort(400, "Pick one of the suggested fixes")
    fixes.SUGGESTIONS.pop(str(body.get("id")), None)        # one use
    cfg = load_config()
    p = sug["problem"]
    pi = find_pi(cfg, p["pi"])

    def run(job):
        job.log(f"Problem: {p['title']}")
        job.log(f"Fix: {fix['title']}")
        for st in fix["steps"]:
            spi = find_pi(cfg, st["pi"])
            job.log(f"==> {st['show']}")
            cmd, stdin = script_cmd(cfg, spi, st["script"], st["args"]) if st["script"] else shell_cmd(cfg, spi, st["shell"])
            rc = job.run(cmd, stdin, timeout=900)
            if rc != 0 and fix["id"] != "reboot":      # a reboot drops the SSH connection on purpose
                job.log("  ✗ That step failed, so the rest was skipped.")
                return rc
        ok, msg = verify_fix(cfg, fix.get("verify") or {}, job)
        job.log(("  ✓ Fixed: " if ok else "  ✗ Not fixed yet: ") + msg)
        return 0 if ok else 3

    return jsonify(start_job(f"Fix: {fix['title']}", pi["name"], run, p["pi"]).summary())


def verify_fix(cfg, v, job):
    """Is the problem gone? Returns (ok, what it saw)."""
    job.log("==> Checking")
    time.sleep(3)
    if "service" in v:
        pi = find_pi(cfg, v["pi"])
        unit = v["service"]
        try:
            out = subprocess.run(ssh_base(cfg, pi) + [f"systemctl is-active {shlex.quote(unit)}"], capture_output=True,
                                 timeout=20, **POPEN_FLAGS).stdout.decode().strip()
        except subprocess.TimeoutExpired:
            out = "no answer"
        return out == "active", f"{unit} is {out or 'unknown'}"
    if "site" in v:
        r = http_check(f"https://{v['site']}/")
        if not r["code"]:
            r = http_check(f"http://{v['site']}/")
        ok = (r["code"] or 0) in range(200, 400)
        return ok, f"{v['site']} answers {r['code']}" if r["code"] else f"{v['site']} still doesn't answer ({r['error']})"
    if "cert" in v:
        c = cert_days(v["cert"])
        return (c["days"] or 0) >= 21, f"the certificate is valid for {c['days']} more days" if c["days"] is not None else c["error"]
    if "disk" in v:
        st = pi_status(cfg, find_pi(cfg, v["disk"]))
        pct = st.get("disk_used_pct")
        return pct is not None and pct < 85, f"the disk is {pct}% full"
    if "back" in v:
        pi = find_pi(cfg, v["back"])
        for _ in range(24):                            # up to 2 minutes
            time.sleep(5)
            if pi_status(cfg, pi).get("online"):
                return True, f"{pi['name']} is back up"
        return False, f"{pi['name']} hasn't come back after 2 minutes"
    if "api" in v:
        r = http_check(cfg["api"]["url"])
        ok = (r["code"] or 0) and r["code"] < 400
        return bool(ok), f"the API answers {r['code']}" if r["code"] else f"the API still doesn't answer ({r['error']})"
    return True, "done"


# ------------------------------------------------------------------ morning summary

DIGEST_DIR = LOG_DIR / "digests"
_digest_lock = threading.Lock()
_digest_state = {"step": None, "error": None}


def _hm(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


def times(n):
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def nfc_facts(nfc):
    """The NFC alarm's last 24 hours, from its own activity log: (needs attention, fine)."""
    events = nfc.get("events") or []
    if not events:
        return [], ["Alarm: no activity logged in the last 24 hours."]
    by = collections.defaultdict(list)
    for e in events:
        by[e.get("kind")].append(e)
    out, bad = [], []
    if by["intrusion"]:
        last = by["intrusion"][-1]
        bad.append(f"ALARM INTRUSION alerts: {len(by['intrusion'])} (last at {_hm(last['ts'])}"
                   + (f", {last.get('who')}" if last.get("who") else "") + ")")
    arms = [e for e in events if e.get("kind") in ("armed", "disarmed")]
    if arms:
        last = arms[-1]
        who = " by " + last["who"] if last.get("who") else ""
        out.append(f"Alarm: armed {times(len(by['armed']))} and disarmed {times(len(by['disarmed']))}; "
                   f"last change: {last['kind']} at {_hm(last['ts'])}{who}")
    if by["denied"]:
        n = len(by["denied"])
        bad.append(f"Alarm: {n} tap{'' if n == 1 else 's'} from unknown tags refused (last at {_hm(by['denied'][-1]['ts'])})")
    if by["error"]:
        last = by["error"][-1]
        bad.append(f"Alarm reader errors: {len(by['error'])} (last: {last.get('detail') or 'unknown'} at {_hm(last['ts'])})")
    if by["door"]:
        doors = collections.Counter(e.get("who") or "a door" for e in by["door"])
        out.append("Door alerts from the alarm: " + ", ".join(f"{d} ×{n}" for d, n in doors.most_common(3)))
    if by["webhook"]:
        out.append(f"Alarm: {len(by['webhook'])} tag actions ran")
    return bad, out


def recent_job_facts(hours=24):
    since = time.time() - hours * 3600
    runs, failed = 0, []
    for f in sorted(LOG_DIR.glob("*.log")):
        try:
            if f.stat().st_mtime < since or f.name == "audit.log":
                continue
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not lines or not lines[-1].startswith("[exit "):
            continue
        runs += 1
        if lines[-1] != "[exit 0]":
            title = re.sub(r"^\$ (.*?)\s+\[.*$", r"\1", lines[0])
            failed.append(title)
    if not runs:
        return [], []
    if not failed:
        return [], [f"Dashboard: {runs} deploys/actions ran, all succeeded"]
    return [f"Dashboard: {len(failed)} of {runs} actions FAILED: " + "; ".join(dict.fromkeys(failed))[:300]], []


def build_digest_facts(cfg):
    problems, fine = [], []
    pis = {p["id"]: p for p in cfg["pis"]}
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        remote = {pid: ex.submit(run_py, cfg, pi, "digest.py", [24], False, 90)
                  for pid, pi in pis.items() if (STATUS["pis"].get(pid) or {}).get("online")}
    alarm_bad, alarm_ok = [], []
    for pid, pi in pis.items():
        st = STATUS["pis"].get(pid) or {}
        name = pi["name"]
        if not st.get("online"):
            problems.append(f"{name} Pi is OFFLINE ({st.get('error') or 'no answer'})")
            continue
        notes = []
        if (st.get("disk_used_pct") or 0) >= 85:
            notes.append(f"disk {st['disk_used_pct']}% full")
        if (st.get("temp_c") or 0) >= 75:
            notes.append(f"running hot at {st['temp_c']}°C")
        if st.get("throttled") not in (None, "", "0x0"):
            notes.append("has had power or heat throttling")
        if st.get("reboot_needed"):
            notes.append("needs a restart to finish updates")
        down = [s for s, v in (st.get("services") or {}).items() if v.get("state") not in ("active", None)]
        if down:
            notes.append("watched services not running: " + ", ".join(down))
        try:
            r = remote[pid].result()
        except (KeyError, RemoteError) as e:
            r = {}
            notes.append(f"couldn't read its logs ({e})" if isinstance(e, RemoteError) else "")
        failed = [u for u in r.get("failed", []) if u not in down]
        if failed:
            notes.append("failed services: " + ", ".join(failed[:6]))
        errs = r.get("errors") or {}
        if errs.get("count"):
            top = "; ".join(f"{t['unit']}: {t['message'][:90]} (×{t['times']})" for t in errs.get("top", [])[:3])
            (problems if errs["count"] >= 20 else fine).append(
                f"{name}: {errs['count']} errors in its system log in 24h. Most common: {top}")
        if "nfc" in r:
            alarm_bad, alarm_ok = nfc_facts(r["nfc"])
        notes = [n for n in notes if n]
        if notes:
            problems.append(f"{name}: " + "; ".join(notes))
        else:
            fine.append(f"{name}: online, {st.get('temp_c', '?')}°C, disk {st.get('disk_used_pct', '?')}%, "
                        f"memory {st.get('mem_used_pct', '?')}%")
        if st.get("updates"):
            fine.append(f"{name}: {st['updates']} system updates waiting")
    up = 0
    for site in cfg["sites"]:
        d, st = site["domain"], STATUS["sites"].get(site["domain"]) or {}
        if not st:
            continue
        if not st.get("up"):
            problems.append(f"WEBSITE DOWN: {d} ({(st.get('https') or {}).get('error') or 'no answer'})")
        else:
            up += 1
        days = (st.get("cert") or {}).get("days")
        if days is not None and days < 21:
            problems.append(f"HTTPS certificate for {d} expires in {days} days")
        elif days is None and st.get("up"):
            problems.append(f"{d} has no valid HTTPS certificate")
    if cfg["sites"] and up == len(cfg["sites"]):          # any that are down are already listed above
        fine.append(f"All {up} websites are up")
    yesterday = dt.date.today() - dt.timedelta(days=1)
    for site in cfg["sites"]:
        try:
            n, mins = uptime.downtime_on(f"site:{site['domain']}", yesterday)
        except Exception:
            n = 0
        if n:
            problems.append(f"{site['domain']} was down {plural(n, 'time')} yesterday ({mins} min in all)")
    api = STATUS.get("api")
    if cfg.get("api", {}).get("url") and api is not None:
        (fine if (api.get("code") or 0) and api["code"] < 400 else problems).append(
            f"{cfg['api'].get('name', 'API')}: " + (f"answering in {api.get('ms')} ms" if api.get("code") else f"DOWN ({api.get('error')})"))
    bk = backups.load()
    if bk.get("used"):
        stale = []
        for pi in cfg["pis"]:
            if pi["id"] in bk["off"]:
                continue
            last = bk["last"].get(pi["id"]) or {}
            if not last.get("ok"):
                problems.append(f"Backup of {pi['name']} failed: {last.get('error') or 'never ran'}")
            elif time.time() - last.get("at", 0) > 48 * 3600:
                stale.append(pi["name"])
        if stale:
            problems.append(f"No backup in over 2 days of: {', '.join(stale)}")
        elif not any(not (bk["last"].get(p["id"]) or {}).get("ok") for p in cfg["pis"] if p["id"] not in bk["off"]):
            fine.append("Every Pi was backed up in the last 2 days")
    jobs_bad, jobs_ok = recent_job_facts()
    return problems + alarm_bad + jobs_bad, alarm_ok + jobs_ok + fine


def latest_digest():
    files = sorted(DIGEST_DIR.glob("????-??-??.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_digest(scheduled=False):
    if not _digest_lock.acquire(blocking=False):
        return
    try:
        cfg = load_config()
        s = ai.settings(cfg)
        _digest_state.update(step="Collecting facts from your Pis", error=None)
        attention, fine = build_digest_facts(cfg)
        today = dt.date.today().isoformat()
        rec = {"date": today, "created": time.time(), "facts": attention + fine, "attention": attention, "fine": fine,
               "text": None, "model": s["model"], "scheduled": scheduled}
        _digest_state["step"] = "Writing the summary"
        # The dashboard sorts the facts; the model only words them. Small models muddle the sorting.
        prompt = ("Needs attention:\n" + ("\n".join(f"- {f}" for f in attention) or "- nothing") +
                  "\n\nFine:\n" + "\n".join(f"- {f}" for f in fine))
        try:
            rec["text"] = ai.digest_text(ai.generate(cfg, ai.DIGEST_SYSTEM, prompt, max_tokens=260,
                                                     what="the morning summary", wait=300), bool(attention))
        except ai.AIError as e:
            rec["ai_error"] = str(e)
        DIGEST_DIR.mkdir(parents=True, exist_ok=True)
        tmp = DIGEST_DIR / f"{today}.tmp"
        tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
        os.replace(tmp, DIGEST_DIR / f"{today}.json")
        for old in sorted(DIGEST_DIR.glob("????-??-??.json"))[:-30]:
            old.unlink(missing_ok=True)
        if scheduled and s.get("digest_email"):
            email_digest(s["digest_email"], rec)
    except Exception as e:
        _digest_state["error"] = f"{type(e).__name__}: {e}"
        print("digest failed:", e, file=sys.stderr)
    finally:
        _digest_state["step"] = None
        _digest_lock.release()


def email_digest(to, rec):
    groups = [("Needs attention", rec.get("attention")), ("Fine", rec.get("fine"))] if "attention" in rec else [("Facts", rec["facts"])]
    body = (rec.get("text") or "(The AI couldn't write a summary: " + rec.get("ai_error", "?") + ")") + "\n" \
        + "".join(f"\n{name}:\n" + "\n".join(f"- {f}" for f in items) + "\n" for name, items in groups if items)
    try:
        subprocess.run(["mail", "-s", f"Laezy Dashboard · {rec['date']}", to], input=body.encode(),
                       timeout=30, check=True, capture_output=True)
    except (OSError, subprocess.SubprocessError) as e:
        print("digest email failed:", e, file=sys.stderr)


# ------------------------------------------------------------------ the summary on paper

PRINT_LOG = LOG_DIR / "digest-printed.json"   # the last print: {"date", "at", "ok", "error", "tries"}
_print_lock = threading.Lock()


def receipt_text(rec, width=32):
    """The summary laid out for a receipt printer: `width` characters a line, lists with a hanging indent.
    Just the summary; the facts behind it are only printed when the AI couldn't write one."""
    import textwrap
    width = max(24, min(int(width or 32), 64))
    made = dt.datetime.fromtimestamp(rec.get("created") or time.time())
    lines = [f"{made:%a} {made.day} {made:%b %Y}", ""]
    text = rec.get("text") or "The AI couldn't write a summary today, so here are the facts."
    for para in text.replace("**", "").splitlines():
        para = para.strip()
        if not para:
            lines.append("")
        elif para[:2] in ("- ", "* ", "• "):
            lines += textwrap.wrap(para[2:], width, initial_indent="- ", subsequent_indent="  ") or [""]
        else:
            lines += textwrap.wrap(para, width) or [""]
    groups = [] if rec.get("text") else \
        [("NEEDS ATTENTION", rec.get("attention")), ("FINE", rec.get("fine"))] if "attention" in rec else [("FACTS", rec.get("facts"))]
    for name, items in groups:
        if items:
            lines += ["", name]
            for f in items:
                lines += textwrap.wrap(str(f), width, initial_indent="- ", subsequent_indent="  ")
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def print_digest(rec, why="scheduled"):
    """Sends a summary to the receipt printer. Returns (ok, error) and remembers the attempt."""
    s = ai.settings(load_config())
    url = s.get("print_url")
    if not url:
        return False, "No printer set up (ai.print_url)"
    with _print_lock:
        body = json.dumps({"content": receipt_text(rec, s.get("print_width")), "title": "GOOD MORNING"}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            # never through a proxy: the Unifi API runs on the same Pi
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
                ok, err = 200 <= r.status < 300, None
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}").get("error") or f"HTTP {e.code}"
            except ValueError:
                err = f"HTTP {e.code}"
            ok = False
        except (OSError, urllib.error.URLError) as e:
            ok, err = False, f"Couldn't reach the printer API ({getattr(e, 'reason', e)})"
        prev = last_print()
        tries = (prev.get("tries", 0) + 1) if prev.get("date") == rec["date"] and not prev.get("ok") else 1
        log = {"date": rec["date"], "at": time.time(), "ok": ok, "error": err, "tries": tries, "why": why}
        try:
            PRINT_LOG.parent.mkdir(parents=True, exist_ok=True)
            PRINT_LOG.write_text(json.dumps(log), encoding="utf-8")
        except OSError:
            pass
        if not ok:
            print("digest print failed:", err, file=sys.stderr)
        return ok, err


def last_print():
    try:
        return json.loads(PRINT_LOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def print_due(s, now):
    """Print once a day at ai.print_hour. Only within 3 hours of it, so a restart in the evening doesn't print
    a morning summary; a failed print is tried again every 10 minutes, up to 4 times."""
    hour = s.get("print_hour")
    if hour is None or hour is False or not s.get("print_url"):
        return False
    if not int(hour) <= now.hour < int(hour) + 3:
        return False
    p = last_print()
    if p.get("date") != now.date().isoformat():
        return True
    if p.get("ok"):
        return False
    if p.get("why") != "scheduled":   # a print by hand failed earlier: still print at the hour
        return True
    return p.get("tries", 0) < 4 and time.time() - p.get("at", 0) >= 600


def digest_scheduler():
    """Writes the summary once a day, at ai.digest_hour (default 7 AM; null turns it off), and prints it at
    ai.print_hour (default 9 AM), writing it first if it isn't there yet."""
    while True:
        time.sleep(60)
        try:
            s = ai.settings(load_config())
            if not STATUS.get("refreshed"):
                continue
            now = dt.datetime.now()
            today = DIGEST_DIR / f"{now.date().isoformat()}.json"
            hour = s.get("digest_hour")
            if hour is not None and hour is not False and now.hour >= int(hour) and not today.exists():
                write_digest(scheduled=True)
            if print_due(s, now):
                if not today.exists():
                    write_digest(scheduled=True)
                rec = latest_digest()
                if rec and rec.get("date") == now.date().isoformat():
                    print_digest(rec)
        except Exception as e:
            print("digest scheduler:", e, file=sys.stderr)


@app.get("/api/ai/digest")
def get_digest():
    return jsonify({"latest": latest_digest(), "writing": _digest_state["step"], "error": _digest_state["error"],
                    "printed": last_print() or None})


@app.get("/api/uptime")
def uptime_summary():
    """30 days of history for every website, Pi and the API: per day, overall, and the outages."""
    cfg = load_config()
    days = max(1, min(int(request.args.get("days", 30)), 35))
    keys = [f"site:{s['domain']}" for s in cfg["sites"]] + [f"pi:{p['id']}" for p in cfg["pis"]] + \
           (["api"] if cfg.get("api", {}).get("url") else [])
    return jsonify(days=days, items=uptime.summary(keys, days))


@app.get("/api/uptime/series")
def uptime_series():
    """Response time and uptime for one key over the last hours (default a week, hourly)."""
    cfg = load_config()
    key = request.args.get("key", "")
    known = {f"site:{s['domain']}" for s in cfg["sites"]} | {f"pi:{p['id']}" for p in cfg["pis"]} | {"api"}
    if key not in known:
        abort(404, "Unknown key")
    hours = max(1, min(int(request.args.get("hours", 168)), 35 * 24))
    return jsonify(uptime.series(key, hours, buckets=min(hours, 168) if hours > 48 else hours * 4))


@app.post("/api/ai/digest/print")
def reprint_digest():
    rec = latest_digest()
    if not rec:
        abort(404, "There's no summary to print yet")
    audit("print morning summary")
    ok, err = print_digest(rec, why="by hand")
    if not ok:
        abort(502, err)
    return jsonify({"printed": last_print()})


@app.post("/api/ai/digest")
def new_digest():
    if _digest_lock.locked():
        abort(409, "Already writing one")
    audit("write morning summary")
    threading.Thread(target=write_digest, daemon=True).start()
    time.sleep(0.05)
    return jsonify({"writing": _digest_state["step"] or "Starting"}), 202


# ------------------------------------------------------------------ log explorer

_site_logs = {}                          # domain -> (when, logs): where each site's logs are
_log_queries = threading.BoundedSemaphore(2)


def site_logs(cfg, pi, domain, fresh=False):
    hit = _site_logs.get(domain)
    if hit and not fresh and time.time() - hit[0] < 300:
        return hit[1]
    info = run_py(cfg, pi, "site.py", [domain], sudo=True, timeout=45)
    logs = list(info.get("logs", []))
    # Apache sends sites without their own CustomLog to other_vhosts_access.log, with the site name on each line
    if info.get("webserver") == "apache2" and any(l.get("shared") and l["kind"] == "access" for l in logs):
        logs.append({"kind": "access", "path": "/var/log/apache2/other_vhosts_access.log", "shared": True})
    _site_logs[domain] = (time.time(), logs)
    return logs


@app.post("/api/sites/<domain>/logs/query")
def site_log_query(domain):
    """Search a site's access or error log on its Pi (remote/logquery.py): timeline, top fields, newest lines."""
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    b = request.get_json(force=True) or {}
    kind = "error" if b.get("kind") == "error" else "access"
    now = time.time()
    try:
        t1 = float(b.get("to") or now)
        t0 = float(b.get("from") or now - 86400)
        limit = int(b.get("limit") or 100)
        offset = int(b.get("offset") or 0)
        buckets = int(b.get("buckets") or 60)
    except (TypeError, ValueError):
        abort(400, "Bad time range")
    if not 0 < t0 < t1 or t1 - t0 > 92 * 86400:
        abort(400, "Pick a time range of up to 90 days")
    q = str(b.get("q") or "")[:500]
    if not _log_queries.acquire(timeout=8):
        abort(429, "Two searches are already running on the Pi. Try again in a moment.")
    try:
        try:
            logs = site_logs(cfg, pi, domain, fresh=bool(b.get("rescan")))
        except RemoteError as e:
            abort(502, str(e))
        mine = [l for l in logs if l["kind"] == kind]
        if not mine:
            abort(404, f"No {'error' if kind == 'error' else 'access'} log found for {domain}.")
        args = {"domain": domain, "kind": kind, "from": t0, "to": t1, "q": q,
                "limit": max(1, min(limit, 500)), "offset": max(0, offset), "buckets": max(10, min(buckets, 240)),
                "logs": [l["path"] for l in mine], "shared": [l["path"] for l in mine if l.get("shared")]}
        try:
            r = run_py(cfg, pi, "logquery.py", [json.dumps(args)], sudo=True, timeout=150)
        except RemoteError as e:
            abort(504 if "too long" in str(e) else 502, str(e))
    finally:
        _log_queries.release()
    if r.get("error"):
        abort(400, r["error"])
    return jsonify(r)


# ------------------------------------------------------------------ website visitors

def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def visitor_facts(st, shared):
    days = st["days"]
    period = "the last 24 hours" if days <= 1 else f"the last {days:g} days"
    f = [f"Website {st['domain']}, {period}.",
         f"{plural(st['visitors'], 'different visitor')} (people, not bots) viewed {plural(st['page_views'], 'page')}.",
         f"{st['requests']} requests in total, of which {st['bot_requests']} were bots and {st['hack_attempts']} "
         "were automated hacking probes (e.g. looking for WordPress or .env files)."]
    if st["top_pages"]:
        f.append("Most viewed: " + ", ".join(f"{p} ({n})" for p, n in st["top_pages"]))
    if st["top_referrers"]:
        f.append("Visitors came from: " + ", ".join(f"{h} ({n})" for h, n in st["top_referrers"]))
    else:
        f.append("No visits came from links on other sites (direct visits or bookmarks).")
    if st["missing_pages"]:
        f.append("Missing pages people asked for (404): " + ", ".join(f"{p} ({n})" for p, n in st["missing_pages"]))
    errors = st["status"].get("5xx", 0)
    if errors:
        f.append(f"{errors} requests failed with a server error (5xx).")
    if st.get("busiest_hour") is not None:
        f.append(f"Busiest hour: {st['busiest_hour']}:00.")
    if shared and not st.get("split_by_site"):
        f.append("Note: this log is shared with other sites on the Pi, so the numbers include them.")
    return f


@app.post("/api/sites/<domain>/visitors")
def site_visitors(domain):
    cfg = load_config()
    site = find_site(cfg, domain)
    pi = find_pi(cfg, site["pi"])
    days = 7 if (request.get_json(silent=True) or {}).get("days") == 7 else 1
    if ai.busy():
        abort(409, f"The AI is busy with {ai.busy()}. Try again in a minute.")
    try:
        info = run_py(cfg, pi, "site.py", [domain], sudo=True, timeout=45)
        logs = [l for l in info.get("logs", []) if l.get("kind") == "access"]
        if not logs:
            abort(404, "No access log found for this site.")
        stats = run_py(cfg, pi, "visitors.py", [domain, days] + [l["path"] for l in logs], sudo=True, timeout=120)
    except RemoteError as e:
        abort(502, str(e))
    shared = any(l.get("shared") for l in logs)
    stats["shared_log"] = shared and not stats.get("split_by_site")
    if not stats["requests"]:
        return Response(sse("stats", stats) + sse("done", {"text": "No visits in this period."}),
                        mimetype="text/event-stream")
    facts = visitor_facts(stats, shared)
    audit(f"visitor summary {domain}")
    return stream_answer(cfg, ai.VISITORS_SYSTEM, "\n".join(facts), f"summarising {domain}'s visitors",
                         before=[("stats", stats)], max_tokens=200)


# --------------------------------------------------------------------------- main

_started = threading.Event()


def start_background():
    """Status polling thread. gunicorn must run ONE worker: jobs and status live in memory."""
    if not _started.is_set():
        _started.set()
        load_config()
        LOG_DIR.mkdir(exist_ok=True)
        uptime.init(LOG_DIR / "uptime.db")
        threading.Thread(target=refresher, daemon=True).start()
        threading.Thread(target=digest_scheduler, daemon=True).start()
        threading.Thread(target=backup_scheduler, daemon=True).start()


def main():
    os.environ.setdefault("DASHBOARD_DEV", "1")
    app.config["SESSION_COOKIE_SECURE"] = False
    start_background()
    print(f"Laezy Dashboard API on http://localhost:{PORT}  (run `npm start` in web/ for the app)")
    app.run(host="127.0.0.1", port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
