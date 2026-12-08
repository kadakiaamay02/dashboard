# Runs ON a Pi (streamed over SSH by the dashboard). Prints every systemd service as JSON:
# its state right now (running / failed / stopped) and whether it starts at boot.
import json
import subprocess


def run(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""


services = {}

# everything systemd has loaded (running, failed, or stopped after running)
for line in run(["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"]).splitlines():
    parts = line.split(None, 4)
    if len(parts) < 4 or not parts[0].endswith(".service"):
        continue
    name = parts[0][:-len(".service")]
    services[name] = {"name": name, "load": parts[1], "active": parts[2], "sub": parts[3],
                      "description": parts[4] if len(parts) > 4 else "", "enabled": ""}

# installed services and whether they start at boot (includes ones that never ran)
for line in run(["systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager"]).splitlines():
    parts = line.split()
    if len(parts) < 2 or not parts[0].endswith(".service"):
        continue
    name = parts[0][:-len(".service")]
    if name.endswith("@"):                     # templates like getty@ - their instances are listed above
        continue
    entry = services.setdefault(name, {"name": name, "load": "loaded", "active": "inactive", "sub": "dead",
                                       "description": "", "enabled": ""})
    entry["enabled"] = parts[1]

for s in services.values():
    if s["load"] == "not-found" and not s["enabled"]:
        s["enabled"] = "not-found"

print(json.dumps(sorted(services.values(), key=lambda s: s["name"])))
