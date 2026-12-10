"""
"Fix it": the dashboard offers a fix for a problem, and runs it only when you approve.

How it stays safe:
  * Every fix is one of a fixed list below, written here. The commands are built from names the dashboard
    already checked (a service from the Pi's own list, a domain from config.json), never from the model's text.
  * Plain rules decide which fixes make sense at all (e.g. "stop the program holding port 80" is only offered
    when something else really is holding port 80; a restart isn't offered when the config test fails).
  * The model only picks one of those, or none, and says why in a sentence. Ollama is told to answer in a
    JSON shape where the pick can only be one of the offered ids.
  * After a fix runs, the dashboard checks whether the problem is gone and says so.
"""
import json
import re
import shlex
import time
import uuid

import ai

FIX_SYSTEM = """You help fix problems on Raspberry Pis that run websites.
You get a problem, what the dashboard found on the Pi, and a short list of fixes it can run.
Pick the ONE fix most likely to solve the problem, or "none" if no fix on the list would help
(for example a typo in a config file, a network or DNS problem, or a power supply problem).
Only judge from what you are shown. Never invent a fix that isn't on the list.
"why": one or two short plain sentences for the owner: what is wrong, and why this fix (or why none).
Don't repeat the problem's title. No markdown."""

SERVICE_RE = re.compile(r"^[A-Za-z0-9@._-]{1,80}$")
WEB = ("apache2", "nginx")


# ------------------------------------------------------------------ what's wrong right now

def problems(cfg, status):
    """Problems the dashboard can try to fix, from the last status check. No SSH, so it's instant."""
    out = []
    for pi in cfg["pis"]:
        st = (status.get("pis") or {}).get(pi["id"]) or {}
        if not st.get("online"):
            continue                                   # can't fix what we can't reach; the card says so
        for svc, v in (st.get("services") or {}).items():
            if v.get("state") not in ("active", None) and SERVICE_RE.match(svc):
                out.append({"id": f"service:{pi['id']}:{svc}", "kind": "service", "pi": pi["id"], "target": svc,
                            "title": f"{svc} isn't running on {pi['name']}", "state": v.get("state")})
        if (st.get("disk_used_pct") or 0) >= 85:
            out.append({"id": f"disk:{pi['id']}", "kind": "disk", "pi": pi["id"], "target": None,
                        "title": f"{pi['name']}'s disk is {st['disk_used_pct']}% full"})
        if st.get("reboot_needed"):
            out.append({"id": f"reboot:{pi['id']}", "kind": "reboot", "pi": pi["id"], "target": None,
                        "title": f"{pi['name']} needs a restart to finish installing updates"})
    for site in cfg["sites"]:
        d, st = site["domain"], (status.get("sites") or {}).get(site["domain"]) or {}
        if not st:
            continue
        if not st.get("up"):
            out.append({"id": f"site:{d}", "kind": "site", "pi": site["pi"], "target": d, "title": f"{d} is down",
                        "detail": (st.get("https") or {}).get("error")})
            continue
        days = (st.get("cert") or {}).get("days")
        if days is None or days < 21:
            out.append({"id": f"cert:{d}", "kind": "cert", "pi": site["pi"], "target": d,
                        "title": f"{d} has no valid HTTPS certificate" if days is None
                        else f"{d}'s HTTPS certificate expires in {days} day{'s' if days != 1 else ''}"})
    api, a = cfg.get("api") or {}, status.get("api")
    if api.get("url") and api.get("pi") and a is not None and not ((a.get("code") or 0) and a["code"] < 400):
        out.append({"id": "api", "kind": "api", "pi": api["pi"], "target": None,
                    "title": f"{api.get('name', 'The API')} isn't answering", "detail": a.get("error")})
    return out


def parse_id(pid, cfg):
    """A problem id from the page → the problem, checked against config. Works for any service too
    (the Services page offers Fix it on every failed one, not just the watched ones)."""
    parts = str(pid).split(":")
    pis = {p["id"]: p for p in cfg["pis"]}
    sites = {s["domain"]: s for s in cfg["sites"]}
    if parts[0] == "service" and len(parts) == 3 and parts[1] in pis and SERVICE_RE.match(parts[2]):
        return {"id": pid, "kind": "service", "pi": parts[1], "target": parts[2],
                "title": f"{parts[2]} isn't running on {pis[parts[1]]['name']}"}
    if parts[0] in ("disk", "reboot") and len(parts) == 2 and parts[1] in pis:
        name = pis[parts[1]]["name"]
        return {"id": pid, "kind": parts[0], "pi": parts[1], "target": None,
                "title": f"{name}'s disk is nearly full" if parts[0] == "disk" else f"{name} needs a restart"}
    if parts[0] in ("site", "cert") and len(parts) == 2 and parts[1] in sites:
        d = parts[1]
        return {"id": pid, "kind": parts[0], "pi": sites[d]["pi"], "target": d,
                "title": f"{d} is down" if parts[0] == "site" else f"{d}'s HTTPS certificate"}
    if pid == "api" and (cfg.get("api") or {}).get("pi") in pis:
        return {"id": "api", "kind": "api", "pi": cfg["api"]["pi"], "target": None,
                "title": f"{cfg['api'].get('name', 'The API')} isn't answering"}
    return None


def api_service(cfg):
    """The API's systemd service: api.service in config.json, else unifi-api (what its deploy.sh installs)."""
    svc = (cfg.get("api") or {}).get("service", "unifi-api")
    return svc if svc and SERVICE_RE.match(svc) else None


def api_port(cfg):
    """The port the API listens on, on its Pi: api.port, else the port in a local api.url, else 5000 (Unifi-API's)."""
    api = cfg.get("api") or {}
    if str(api.get("port", "")).isdigit():
        return str(api["port"])
    m = re.match(r"^https?://(?:127\.0\.0\.1|localhost)(?::(\d+))?", api.get("url", ""))
    return (m.group(1) or "80") if m else "5000"


# ------------------------------------------------------------------ the fixes it can run

def step(pi, shell=None, script=None, args=(), show=None):
    """One command on one Pi. `show` is what the owner sees in the confirm box."""
    return {"pi": pi, "shell": shell, "script": script, "args": list(args),
            "show": show or shell or f"{script} {' '.join(args)}"}


def candidates(cfg, p, ev, info=None):
    """The fixes that make sense for this problem, given what was found on the Pi."""
    pi, t = p["pi"], p["target"]
    fixes = []
    if p["kind"] == "service":
        unit = t
        q = shlex.quote(unit)
        state = ev.get("state") or {}
        ct = ev.get("config_test")
        config_broken = bool(ct) and ct[0] != 0
        # A web server whose config test fails won't start whatever we do: offer nothing, and the model explains
        for c in ([] if config_broken else ev.get("port_conflicts") or []):
            other = next((h["unit"] for h in c["holders"] if h.get("unit") and SERVICE_RE.match(h["unit"])), None)
            other = other and other.removesuffix(".service")
            if other and other != unit.removesuffix(".service"):
                o = shlex.quote(other)
                fixes.append({"id": "free-port", "danger": True,
                              "title": f"Stop {other} (it's using port {c['port']}), keep it off at boot, then start {unit}",
                              "about": f"{other} is listening on port {c['port']}, which {unit} needs",
                              "steps": [step(pi, f"sudo -n systemctl disable --now {o}"),
                                        step(pi, f"sudo -n systemctl reset-failed {q} 2>/dev/null; sudo -n systemctl restart {q}")],
                              "verify": {"service": unit, "pi": pi}})
        if not config_broken:
            fixes.append({"id": "restart", "title": f"Restart {unit}", "about": "start it again, clearing a crash or a stuck start",
                          "steps": [step(pi, f"sudo -n systemctl reset-failed {q} 2>/dev/null; sudo -n systemctl restart {q}")],
                          "verify": {"service": unit, "pi": pi}})
            if state.get("UnitFileState") == "disabled":
                fixes.append({"id": "enable", "title": f"Start {unit} and turn it on at boot",
                              "about": "it's switched off at boot, so it stops after every restart",
                              "steps": [step(pi, f"sudo -n systemctl enable --now {q}")], "verify": {"service": unit, "pi": pi}})
    elif p["kind"] == "disk":
        mb = (ev.get("apt_cache_mb") or 0) + max(0, (ev.get("journal_mb") or 0) - 200)
        if mb >= 50:
            fixes.append({"id": "clean", "title": f"Free about {mb:,} MB: empty the download cache and trim old system logs",
                          "about": f"apt cache {ev.get('apt_cache_mb', 0)} MB, system journal {ev.get('journal_mb', 0)} MB (kept to 200 MB)",
                          "steps": [step(pi, "sudo -n apt-get clean && sudo -n journalctl --vacuum-size=200M && df -h /")],
                          "verify": {"disk": pi}})
    elif p["kind"] == "reboot":
        fixes.append({"id": "reboot", "danger": True, "title": "Restart the Pi",
                      "about": "everything on it is down for about a minute",
                      "steps": [step(pi, "sudo -n systemctl reboot")], "verify": {"back": pi}})
    elif p["kind"] == "site":
        ws = ev.get("webservers") or {}
        for w in ev.get("configured_in") or []:
            if w in WEB and not ws.get(w):
                fixes.append({"id": f"start-{w}", "title": f"Start {w}, the web server for {t}",
                              "about": f"{w} isn't running",
                              "steps": [step(pi, f"sudo -n systemctl reset-failed {w} 2>/dev/null; sudo -n systemctl restart {w}")],
                              "verify": {"site": t}})
        code = int(ev.get("local_https") or ev.get("local_http") or 0)
        rel = [r["name"] for r in sorted((info or {}).get("releases") or [], key=lambda r: -r.get("mtime", 0))]
        if code >= 500 and rel:
            fixes.append({"id": "rollback", "title": f"Roll {t} back to the version before ({rel[0]})",
                          "about": f"the site answers {code} on the Pi itself, so the published version may be broken",
                          "steps": [step(pi, script="site-action.sh", args=["rollback", t, rel[0]])], "verify": {"site": t}})
    elif p["kind"] == "cert":
        if "No certificates found" in (ev.get("certbot") or "") or not ev.get("certbot"):
            fixes.append({"id": "get-https", "title": f"Get a new HTTPS certificate for {t}",
                          "about": "certbot has no certificate for it", "steps": [step(pi, https_command(cfg, t), show=f"certbot --{{apache|nginx}} -d {t} …")],
                          "verify": {"cert": t}})
        else:
            fixes.append({"id": "renew", "title": f"Renew the HTTPS certificate for {t}",
                          "about": "certbot has one; renew it now", "steps": [step(pi, script="site-action.sh", args=["renew", t])],
                          "verify": {"cert": t}})
        if ev.get("renew_timer") is False:
            fixes.append({"id": "renew-timer", "title": "Turn automatic certificate renewal back on",
                          "about": "certbot.timer is off, so certificates won't renew by themselves",
                          "steps": [step(pi, "sudo -n systemctl enable --now certbot.timer")], "verify": {"service": "certbot.timer", "pi": pi}})
    elif p["kind"] == "api":
        dep = next((x.get("deploy") for x in cfg["pis"] if x["id"] == pi), None)
        svc = api_service(cfg)
        if svc and ev.get("unit_exists"):
            q = shlex.quote(svc)
            fixes.append({"id": "api-restart", "title": f"Restart the {svc} service",
                          "about": "start the API again, clearing a crash or a stuck start",
                          "steps": [step(pi, f"sudo -n systemctl reset-failed {q} 2>/dev/null; sudo -n systemctl restart {q}")],
                          "verify": {"api": True}})
        if dep and not ev.get("listening"):
            fixes.append({"id": "api-deploy", "title": "Start the API with its deploy command",
                          "about": "nothing is listening on its port", "steps": [step(pi, dep)], "verify": {"api": True}})
    return fixes


def https_command(cfg, domain, with_www=False):
    email = cfg.get("letsencrypt_email") or ""
    names = f"-d {shlex.quote(domain)}" + (f" -d {shlex.quote('www.' + domain)}" if with_www else "")
    return ("P=nginx; systemctl is-active --quiet apache2 && P=apache; "
            "command -v certbot >/dev/null || sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y -qq certbot python3-certbot-$P; "
            f"sudo -n certbot --$P {names} --non-interactive --agree-tos -m {shlex.quote(email)} --redirect --keep-until-expiring")


# ------------------------------------------------------------------ asking the model

def evidence_text(p, ev):
    """What the model sees: short, and only what matters for this kind of problem."""
    lines = [f"Problem: {p['title']}" + (f" ({p['detail']})" if p.get("detail") else "")]
    k = p["kind"]
    if k == "service":
        s = ev.get("state") or {}
        lines.append(f"systemd: {s.get('ActiveState')}/{s.get('SubState')}, result={s.get('Result')}, "
                     f"exit status {s.get('ExecMainStatus')}, restarted {s.get('NRestarts')} times, at boot: {s.get('UnitFileState')}")
        for c in ev.get("port_conflicts") or []:
            lines.append(f"Port {c['port']} is already used by: " +
                         ", ".join(f"{h['program']} ({h.get('unit') or 'not a service'})" for h in c["holders"]))
        if ev.get("config_test"):
            rc, txt = ev["config_test"]
            lines.append(f"Config test {'PASSED' if rc == 0 else 'FAILED'}: {ai.excerpt(txt.splitlines(), 1200)}")
        lines.append("Recent log:\n" + ai.excerpt((ev.get("log") or "").splitlines(), 2500))
    elif k == "disk":
        lines.append(f"Disk {ev.get('used_pct')}% used, {ev.get('free_gb')} GB free. apt cache {ev.get('apt_cache_mb')} MB, "
                     f"system journal {ev.get('journal_mb')} MB.\nBiggest folders:\n{ev.get('biggest', '')}")
    elif k == "site":
        lines.append(f"Web servers on the Pi (running?): {ev.get('webservers')}. Site configured in: {ev.get('configured_in') or 'none found'}.")
        lines.append(f"On the Pi itself the site answers HTTP {ev.get('local_http') or 'nothing'}, HTTPS {ev.get('local_https') or 'nothing'}. "
                     f"The Pi resolves the name to {ev.get('dns_on_pi') or 'nothing'}.")
        if ev.get("webserver_log"):
            lines.append("Web server log:\n" + ai.excerpt(ev["webserver_log"].splitlines(), 1500))
    elif k == "cert":
        lines.append(f"certbot says:\n{ev.get('certbot') or '(no certbot answer)'}\nAutomatic renewal timer on: {ev.get('renew_timer')}")
        if ev.get("certbot_log"):
            lines.append("certbot log:\n" + ai.excerpt(ev["certbot_log"].splitlines(), 1200))
    elif k == "api":
        lines.append(f"Listening on its port: {ev.get('listening') or 'nothing'}")
        if ev.get("unit_exists"):
            lines.append(f"Its service {ev.get('unit')} is {'running' if ev.get('unit_active') else 'not running'}.")
            if ev.get("log"):
                lines.append("Service log:\n" + ai.excerpt(ev["log"].splitlines(), 2000))
    return "\n".join(lines)


def choose(cfg, p, ev, fixes):
    """Ask the model to pick. Returns (fix_id or None, why). Raises ai.AIError if the model can't answer."""
    ids = [f["id"] for f in fixes] + ["none"]
    menu = "\n".join(f"- {f['id']}: {f['title']} ({f['about']})" for f in fixes) or "(no fixes apply)"
    prompt = f"{evidence_text(p, ev)}\n\nFixes the dashboard can run:\n{menu}\n- none: don't run anything"
    schema = {"type": "object", "properties": {"fix": {"type": "string", "enum": ids}, "why": {"type": "string"}},
              "required": ["fix", "why"]}
    raw = ai.generate(cfg, FIX_SYSTEM, prompt, max_tokens=160, what=f"looking at “{p['title']}”", fmt=schema, wait=20)
    try:
        ans = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        ans = json.loads(m.group(0)) if m else {}
    pick = ans.get("fix") if ans.get("fix") in ids else None
    return (None if pick == "none" else pick), str(ans.get("why") or "").strip()[:500]


# ------------------------------------------------------------------ suggestions waiting for a yes

SUGGESTIONS = {}     # id -> {"problem", "fixes", "at"}; the page sends back only the id and which fix


def remember(p, fixes):
    for k in [k for k, v in SUGGESTIONS.items() if time.time() - v["at"] > 900]:
        SUGGESTIONS.pop(k, None)
    sid = uuid.uuid4().hex[:12]
    SUGGESTIONS[sid] = {"problem": p, "fixes": fixes, "at": time.time()}
    return sid


def public(fix):
    """A fix as the page shows it (no internals)."""
    return {"id": fix["id"], "title": fix["title"], "about": fix["about"], "danger": bool(fix.get("danger")),
            "commands": [s["show"] for s in fix["steps"]]}
