# Runs ON a Pi (streamed over SSH: python3 - [hours]). Prints one JSON line of facts for the morning summary:
#   failed systemd services, how many errors the system logged and the most common ones,
#   and the NFC alarm's activity if this Pi runs it (~/.nfc_events.jsonl, written by nfc-tags).
# Read-only. Uses sudo for the journal when it can, so it sees every service's errors.
import collections, json, os, re, subprocess, sys, time

HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 24
since = time.time() - HOURS * 3600
out = {"hours": HOURS}


def run(cmd, timeout=40):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


rc, txt = run(["systemctl", "--failed", "--no-legend", "--plain", "--no-pager"])
out["failed"] = [ln.split()[0] for ln in txt.splitlines() if ln.strip()]

jcmd = ["journalctl", "-p", "err", "--since", f"-{int(HOURS * 60)}min", "-q", "--no-pager", "-o", "json",
        "--output-fields=MESSAGE,SYSLOG_IDENTIFIER,_SYSTEMD_UNIT"]
rc, txt = run(["sudo", "-n"] + jcmd)
if rc != 0:
    rc, txt = run(jcmd)
counts, n = collections.Counter(), 0
for ln in txt.splitlines():
    try:
        e = json.loads(ln)
    except ValueError:
        continue
    msg = e.get("MESSAGE")
    if isinstance(msg, list):                     # binary message: journald sends bytes
        msg = bytes(msg).decode("utf-8", "replace")
    who = e.get("_SYSTEMD_UNIT") or e.get("SYSLOG_IDENTIFIER") or "?"
    # numbers and hex ids make every line unique; fold them so repeats group together
    key = re.sub(r"0x[0-9a-f]+|\b\d+\b", "#", str(msg or "")[:160])
    counts[(who, key)] += 1
    n += 1
out["errors"] = {"count": n, "top": [{"unit": w, "message": m, "times": c} for (w, m), c in counts.most_common(4)]}

# ------------------------------------------------------------------ NFC alarm (nfc-tags)
txt = None
home_events = os.path.expanduser("~/.nfc_events.jsonl")
if os.path.exists(home_events):
    try:
        with open(home_events, encoding="utf-8", errors="replace") as f:
            txt = "".join(collections.deque(f, maxlen=600))
    except OSError:
        pass
else:                                             # the reader may run as root
    rc, t = run(["sudo", "-n", "tail", "-n", "600", "/root/.nfc_events.jsonl"])
    if rc == 0:
        txt = t
if txt is not None:
    events = []
    for ln in txt.splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("ts", 0) >= since:
            events.append({k: e.get(k) for k in ("ts", "kind", "who", "via", "detail") if e.get(k) not in (None, "")})
    out["nfc"] = {"events": events[-120:], "total": len(events)}

print(json.dumps(out))
