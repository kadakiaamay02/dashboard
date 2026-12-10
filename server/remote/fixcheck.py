# Runs ON a Pi (streamed over SSH: sudo -n python3 - <kind> [target]). Read-only.
# Collects what the dashboard needs to pick a fix for one problem, and prints one JSON line:
#   service <unit>   its state, recent log, what holds the ports it wanted, and a config test for web servers
#   disk             how full / is, and how much the apt cache and the system journal could give back
#   site <domain>    which web server serves it, whether it's running, what the site answers on the Pi itself
#   cert <domain>    the certificate certbot has for it, and whether automatic renewal is on
#   api <port> [unit]  whether anything listens on the API's port, and its service's state and log
import json, os, re, subprocess, sys

KIND = sys.argv[1] if len(sys.argv) > 1 else ""
TARGET = sys.argv[2] if len(sys.argv) > 2 else ""
NAME_RE = re.compile(r"^[A-Za-z0-9@._-]{1,80}$")
out = {"kind": KIND, "target": TARGET}


def run(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def active(unit):
    return run(["systemctl", "is-active", unit])[1].splitlines()[-1:] == ["active"]


def tail(text, n):
    return "\n".join(text.splitlines()[-n:])


def unit_of(pid):
    """The systemd service a process belongs to, from its cgroup (…/system.slice/nginx.service)."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            m = re.search(r"/([A-Za-z0-9@._-]+\.service)", f.read())
            return m.group(1) if m else None
    except OSError:
        return None


def holders(port):
    """Which programs (and their services) listen on a TCP port."""
    rc, txt = run(["ss", "-ltnpH", f"sport = :{port}"])
    found = []
    seen = set()
    for pid, comm in sorted({(m.group(2), m.group(1)) for m in re.finditer(r'\("([^"]+)",pid=(\d+)', txt)}):
        unit = unit_of(pid)
        if not unit and NAME_RE.match(comm) and run(["systemctl", "cat", comm + ".service"])[0] == 0:
            unit = comm + ".service"               # started outside its unit, or no cgroup info: go by the name
        if (comm, unit) not in seen:               # nginx has a master and several workers
            seen.add((comm, unit))
            found.append({"pid": int(pid), "program": comm, "unit": unit})
    return found


def webservers():
    return {w: active(w) for w in ("apache2", "nginx") if run(["systemctl", "cat", w])[0] == 0}


if KIND == "service" and NAME_RE.match(TARGET):
    unit = TARGET if "." in TARGET else TARGET + ".service"
    rc, props = run(["systemctl", "show", unit, "-p", "ActiveState,SubState,Result,ExecMainStatus,NRestarts,UnitFileState,Description,LoadState"])
    out["state"] = dict(l.split("=", 1) for l in props.splitlines() if "=" in l)
    rc, log = run(["journalctl", "-u", unit, "-n", "80", "--no-pager", "-o", "short"])
    out["log"] = tail(log, 80)
    # "Address already in use" and friends: find the ports, and who has them
    ports = set()
    for m in re.finditer(r"(?:address already in use|bind\(\)|could not bind|make_sock|EADDRINUSE)[^\n]*", log, re.I):
        ports |= {int(p) for p in re.findall(r"[:\s](\d{2,5})\b", m.group(0)) if 0 < int(p) < 65536}
    out["port_conflicts"] = []
    for port in sorted(ports):
        hs = [h for h in holders(port) if h["unit"] != unit]
        if hs:
            out["port_conflicts"].append({"port": port, "holders": hs})
    base = unit.rsplit(".", 1)[0]
    if base == "apache2":
        out["config_test"] = run(["apache2ctl", "configtest"])
    elif base == "nginx":
        out["config_test"] = run(["nginx", "-t"])

elif KIND == "disk":
    st = os.statvfs("/")
    out["used_pct"] = round(100 * (1 - st.f_bavail / st.f_blocks)) if st.f_blocks else None
    out["free_gb"] = round(st.f_bavail * st.f_frsize / 1e9, 1)
    rc, apt = run(["du", "-sb", "/var/cache/apt/archives"])
    out["apt_cache_mb"] = round(int(apt.split()[0]) / 1e6) if rc == 0 and apt.split()[0].isdigit() else 0
    rc, j = run(["journalctl", "--disk-usage"])
    m = re.search(r"take up ([\d.]+)([KMGT])", j)
    out["journal_mb"] = round(float(m.group(1)) * {"K": 1e-3, "M": 1, "G": 1e3, "T": 1e6}[m.group(2)]) if m else 0
    rc, big = run(["sh", "-c", "du -xsh /home/* /var/log /var/lib/docker /tmp 2>/dev/null | sort -rh | head -6"])
    out["biggest"] = big

elif KIND == "site" and re.match(r"^[a-z0-9.-]{1,253}$", TARGET):
    out["webservers"] = webservers()
    serving = []
    for w, d in (("apache2", "/etc/apache2/sites-enabled"), ("nginx", "/etc/nginx/sites-enabled")):
        rc, txt = run(["grep", "-rlsw", TARGET, d])
        if txt and rc == 0:
            serving.append(w)
    out["configured_in"] = serving
    rc, code = run(["curl", "-s", "-o", "/dev/null", "-m", "8", "-w", "%{http_code}", "-H", f"Host: {TARGET}", "http://127.0.0.1/"])
    out["local_http"] = code if code.isdigit() else None
    rc, code = run(["curl", "-sk", "-o", "/dev/null", "-m", "8", "-w", "%{http_code}", "--resolve", f"{TARGET}:443:127.0.0.1", f"https://{TARGET}/"])
    out["local_https"] = code if code.isdigit() else None
    for w in serving[:1]:
        rc, log = run(["journalctl", "-u", w, "-n", "30", "--no-pager", "-o", "short"])
        out["webserver_log"] = tail(log, 30)
    rc, dns = run(["getent", "hosts", TARGET])
    out["dns_on_pi"] = dns.split()[0] if rc == 0 and dns else None

elif KIND == "cert" and re.match(r"^[a-z0-9.-]{1,253}$", TARGET):
    rc, txt = run(["certbot", "certificates", "-d", TARGET], timeout=40)
    out["certbot"] = tail(txt, 25) if rc == 0 else None
    out["certbot_installed"] = rc != 127 and "No such file" not in txt
    out["renew_timer"] = active("certbot.timer")
    rc, log = run(["sh", "-c", "tail -n 25 /var/log/letsencrypt/letsencrypt.log 2>/dev/null"])
    out["certbot_log"] = log

elif KIND == "api" and TARGET.isdigit():
    out["listening"] = holders(int(TARGET))
    unit = sys.argv[3] if len(sys.argv) > 3 and NAME_RE.match(sys.argv[3]) else None
    if unit:
        out["unit"] = unit
        out["unit_exists"] = run(["systemctl", "cat", unit + ".service"])[0] == 0
        if out["unit_exists"]:
            out["unit_active"] = active(unit)
            out["log"] = tail(run(["journalctl", "-u", unit, "-n", "40", "--no-pager", "-o", "short"])[1], 40)

print(json.dumps(out))
