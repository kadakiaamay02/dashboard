# Runs ON a Raspberry Pi (streamed over SSH by the dashboard; nothing is installed).
# Prints one JSON object describing the Pi's health.
# Usage: python3 - service1 service2 ...   (the service names to report on)
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time


def sh(cmd, timeout=5):
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip()
    except Exception:
        return ""


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


info = {"hostname": socket.gethostname(), "time": int(time.time())}
info["model"] = read("/proc/device-tree/model").replace("\x00", "")

try:
    info["uptime_s"] = int(float(read("/proc/uptime").split()[0]))
except (IndexError, ValueError):
    info["uptime_s"] = None

try:
    info["load"] = [float(x) for x in read("/proc/loadavg").split()[:3]]
except ValueError:
    info["load"] = None
info["cpus"] = os.cpu_count()

temp = read("/sys/class/thermal/thermal_zone0/temp")
info["temp_c"] = round(int(temp) / 1000, 1) if temp.isdigit() else None

mem = {}
for line in read("/proc/meminfo").splitlines():
    k, _, v = line.partition(":")
    mem[k] = int(v.split()[0]) if v.split() else 0
if mem.get("MemTotal"):
    info["mem_total_mb"] = mem["MemTotal"] // 1024
    info["mem_used_pct"] = round(100 * (1 - mem.get("MemAvailable", 0) / mem["MemTotal"]))

du = shutil.disk_usage("/")
info["disk_total_gb"] = round(du.total / 1e9, 1)
info["disk_used_pct"] = round(100 * du.used / du.total)

# Undervoltage / throttling (Raspberry Pi firmware). 0x0 = all good.
thr = sh("vcgencmd get_throttled 2>/dev/null")
m = re.search(r"0x[0-9a-fA-F]+", thr)
info["throttled"] = m.group(0) if m else None

os_name = ""
for line in read("/etc/os-release").splitlines():
    if line.startswith("PRETTY_NAME="):
        os_name = line.split("=", 1)[1].strip('"')
info["os"] = os_name
info["ip"] = sh("hostname -I").split()[:2]

# Pending package updates. Working this out takes seconds of CPU (a lot on a Pi Zero), so it is
# done at most once an hour and remembered in ~/.cache. Never runs apt update itself.
def pending_updates():
    cache = os.path.expanduser("~/.cache/pi-dashboard-updates")
    try:
        if time.time() - os.path.getmtime(cache) < 3600:
            return json.loads(read(cache))
    except (OSError, ValueError):
        pass
    out = sh("nice -n 19 apt-get -s -o Debug::NoLocking=1 full-upgrade 2>/dev/null | grep -c '^Inst '", timeout=60)
    value = int(out) if out.isdigit() else None
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w") as f:
            json.dump(value, f)
    except OSError:
        pass
    return value


info["updates"] = pending_updates()


def auto_updates():
    """Whether unattended-upgrades installs updates by itself (see auto-updates.sh)."""
    try:
        with open("/etc/apt/apt.conf.d/20auto-upgrades") as f:
            on = re.search(r'Unattended-Upgrade\s+"([0-9]+)"', f.read())
        return bool(on and on.group(1) != "0" and os.path.exists("/usr/bin/unattended-upgrade"))
    except OSError:
        return False


info["auto_updates"] = auto_updates()


def newer_kernel():
    """A kernel of the running kind (rpi-v8, rpi-2712…) installed or rebuilt since boot. Automatic updates
    don't leave the dashboard's marker, and Pi kernels are often updated in place under the same name,
    so look at when modules.dep was last written."""
    running = os.uname().release
    flavour = running.rsplit("-", 1)[-1]
    since = time.time() - (info["uptime_s"] or 0) + 300     # ignore anything done while booting
    try:
        for v in os.listdir("/lib/modules"):
            if v.rsplit("-", 1)[-1] == flavour and os.path.getmtime(f"/lib/modules/{v}/modules.dep") > since:
                return True
    except OSError:
        pass
    return False


def reboot_needed():
    """True after updates that only take effect on a restart: the system's own flag, the dashboard's update
    action, or a kernel installed since boot (by automatic updates)."""
    if os.path.exists("/var/run/reboot-required") or newer_kernel():
        return True
    try:
        marker = os.path.getmtime(os.path.expanduser("~/.cache/pi-dashboard-reboot"))
        return info["uptime_s"] is not None and marker > time.time() - info["uptime_s"]   # set since the last boot
    except OSError:
        return False


info["reboot_needed"] = reboot_needed()

services = {}
for svc in sys.argv[1:]:
    state = sh(f"systemctl is-active {svc} 2>/dev/null") or "unknown"
    since = sh(f"systemctl show -p ActiveEnterTimestamp --value {svc} 2>/dev/null")
    services[svc] = {"state": state, "since": since}
info["services"] = services

# Web server + the sites it serves (only meaningful on the web Pi)
web = None
for name in ("nginx", "apache2", "caddy"):
    if sh(f"systemctl is-active {name} 2>/dev/null") == "active":
        web = name
        break
info["webserver"] = web
if web == "nginx":
    info["vhosts"] = sorted(os.listdir("/etc/nginx/sites-enabled")) if os.path.isdir("/etc/nginx/sites-enabled") else []
elif web == "apache2":
    info["vhosts"] = sorted(f[:-5] for f in os.listdir("/etc/apache2/sites-enabled") if f.endswith(".conf")) \
        if os.path.isdir("/etc/apache2/sites-enabled") else []

# Most recent deploy log line, from any of the deploy scripts we know about
last = []
for log in ("~/.nfc_deploy.log", "~/.site_deploy.log", "~/.deploy.log"):
    p = os.path.expanduser(log)
    if os.path.exists(p):
        line = sh(f"tail -n 1 {p}")
        if line:
            last.append((os.path.getmtime(p), line))
info["last_deploy"] = max(last)[1] if last else None

print(json.dumps(info))
