"""
Laezy Dashboard - one page to watch and run your Raspberry Pis and the websites they host.

Runs on your PC (not on a Pi) and talks to the Pis over SSH with your existing keys.
Start it with start-dashboard.ps1, or:  python app.py   then open http://localhost:8765

Nothing is installed on the Pis: the helper scripts in remote/ are streamed over SSH each time.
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
import urllib.request
import uuid
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_from_directory

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("DASHBOARD_CONFIG", ROOT / "config.json"))
EXAMPLE_PATH = ROOT / "config.example.json"
REMOTE = ROOT / "remote"
LOG_DIR = ROOT / "logs"
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
REFRESH_SECS = 30
DOMAIN_RE = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9@._-]{1,80}$")

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
_cfg_lock = threading.Lock()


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
        return "SSH key not accepted. Run setup-ssh-keys.ps1 once for this Pi."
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


# --------------------------------------------------------------------------- safety

@app.before_request
def guard():
    # Only answer to this PC, and refuse cross-site requests: a web page you visit elsewhere
    # must never be able to make the dashboard deploy or reboot something.
    host = (request.host or "").split(":")[0]
    if host not in ("localhost", "127.0.0.1"):
        abort(403)
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Dashboard") != "1":
        abort(403)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
def json_error(e):
    return jsonify(error=getattr(e, "description", str(e))), e.code


# --------------------------------------------------------------------------- pages + state

@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/state")
def state():
    cfg = load_config()
    with _jobs_lock:
        jobs = [JOBS[j].summary() for j in reversed(JOB_ORDER) if j in JOBS][:15]
    return jsonify(config=cfg, status=STATUS, jobs=jobs, config_path=str(CONFIG_PATH))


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


@app.post("/api/pis/<pi_id>/service")
def service_action(pi_id):
    cfg = load_config()
    pi = find_pi(cfg, pi_id)
    body = request.get_json(force=True)
    svc, action = body.get("service", ""), body.get("action", "")
    if not SERVICE_RE.match(svc):
        abort(400, "Bad service name")
    if action == "restart":
        command = (f"sudo -n systemctl restart {svc} && sleep 3 && systemctl is-active {svc} "
                   f"&& journalctl -u {svc} -n 15 --no-pager")
        title = f"Restart {svc}"
    elif action == "logs":
        command = f"journalctl -u {svc} -n 120 --no-pager 2>/dev/null || sudo -n journalctl -u {svc} -n 120 --no-pager"
        title = f"Logs: {svc}"
    else:
        abort(400, "action must be restart or logs")
    cmd, _ = shell_cmd(cfg, pi, command)
    lock = pi_id if action == "restart" else f"{pi_id}:logs:{uuid.uuid4().hex}"
    return jsonify(start_job(title, pi["name"], lambda job: job.run(cmd, timeout=120), lock).summary())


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


@app.put("/api/pis/<pi_id>")
def edit_pi(pi_id):
    body = request.get_json(force=True)
    with _cfg_lock:
        cfg = load_config()
        pi = find_pi(cfg, pi_id)
        for key in ("name", "host", "user", "role", "deploy"):
            if key in body:
                pi[key] = str(body[key]).strip()
        if "port" in body:
            pi["port"] = int(body["port"]) if str(body["port"]).strip() else None
        if "services" in body:
            svcs = [s.strip() for s in body["services"] if s.strip()]
            bad = [s for s in svcs if not SERVICE_RE.match(s)]
            if bad:
                abort(400, f"Bad service name: {bad[0]}")
            pi["services"] = svcs
        if "links" in body:
            pi["links"] = [{"label": str(l.get("label", "")).strip(), "url": str(l.get("url", "")).strip()}
                           for l in body["links"] if str(l.get("url", "")).startswith(("http://", "https://"))]
        if not pi.get("host") or not pi.get("user"):
            abort(400, "Host and user are required")
        save_config(cfg)
    threading.Thread(target=refresh_all, daemon=True).start()
    return jsonify(ok=True)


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


@app.delete("/api/sites/<domain>")
def remove_site(domain):
    with _cfg_lock:
        cfg = load_config()
        find_site(cfg, domain)
        cfg["sites"] = [s for s in cfg["sites"] if s["domain"] != domain]
        save_config(cfg)
    STATUS["sites"].pop(domain, None)
    return jsonify(ok=True)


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

def main():
    load_config()
    threading.Thread(target=refresher, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"Laezy Dashboard running at {url}  (Ctrl+C to stop)")
    if "--open" in sys.argv:
        import webbrowser
        threading.Timer(1.0, webbrowser.open, [url]).start()
    app.run(host="127.0.0.1", port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
