# Runs ON the web Pi as root (streamed over SSH: sudo -n python3 - <domain> <days> <log> [<log> ...]).
# Reads a site's access logs (and their rotated copies) and prints one JSON line of numbers.
# No IP addresses or user agents leave the Pi: only counts, paths and referrer domains.
import collections, glob, gzip, json, os, re, sys, time
from datetime import datetime

DOMAIN, DAYS = sys.argv[1].lower(), float(sys.argv[2])
LOGS = [p for p in sys.argv[3:] if p.startswith("/var/log/") and ".." not in p]
since = time.time() - DAYS * 86400

# combined format, optionally with Apache's "vhost:port " in front (other_vhosts_access.log / vhost_combined)
LINE = re.compile(r'^(?:(?P<vhost>[^\s:]+)(?::\d+)?\s+)?(?P<ip>\S+) \S+ \S+ \[(?P<time>[^\]]+)\] '
                  r'"(?P<method>[A-Z]+) (?P<path>\S+)[^"]*" (?P<status>\d{3}) \S+'
                  r'(?: "(?P<ref>[^"]*)" "(?P<ua>[^"]*)")?')
BOT = re.compile(r"bot|crawl|spider|slurp|curl|wget|python|go-http|httpclient|scanner|headless|monitor|uptime", re.I)
ASSET = re.compile(r"\.(js|css|png|jpe?g|gif|svg|ico|webp|avif|woff2?|ttf|map|json|txt|xml|webmanifest)$", re.I)
PROBE = re.compile(r"wp-|\.php|\.env|/\.git|/cgi-bin|/admin|phpmyadmin|/boaform|/actuator|\.\./", re.I)


def files(path):
    """The log, then its rotated copies (.1, .2.gz ...) for longer periods."""
    out = [path]
    if DAYS > 1:
        out += sorted(glob.glob(path + ".[0-9]*"), key=lambda p: int(re.search(r"\.(\d+)", p[len(path):]).group(1)))
    return [p for p in out if os.path.isfile(p)]


def lines(path):
    opener = gzip.open if path.endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            yield from f
    except OSError:
        return


req = collections.Counter()
pages, refs, missing, probes, statuses, hours = (collections.Counter() for _ in range(6))
ips, human_ips = set(), set()
total = bots = vhost_lines = 0
shared_unfiltered = False
first = last = None
for log in LOGS:
    for path in files(log):
        for ln in lines(path):
            m = LINE.match(ln)
            if not m:
                continue
            vhost = (m["vhost"] or "").lower()
            if vhost:
                vhost_lines += 1
            if vhost and vhost not in (DOMAIN, "www." + DOMAIN):
                continue
            if not vhost and "/other_vhosts" in path:
                continue
            try:
                ts = datetime.strptime(m["time"], "%d/%b/%Y:%H:%M:%S %z").timestamp()
            except ValueError:
                continue
            if ts < since:
                continue
            total += 1
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
            status = int(m["status"])
            statuses[f"{status // 100}xx"] += 1
            path_only = m["path"].split("?")[0][:120]
            is_bot = bool(BOT.search(m["ua"] or "")) or not m["ua"]
            ips.add(m["ip"])
            if PROBE.search(path_only):
                probes[path_only] += 1
                continue
            if is_bot:
                bots += 1
                continue
            human_ips.add(m["ip"])
            hours[datetime.fromtimestamp(ts).hour] += 1
            if status == 404:
                missing[path_only] += 1
            if m["method"] == "GET" and status < 400 and not ASSET.search(path_only) and not path_only.startswith("/api/"):
                pages[path_only] += 1
            ref = m["ref"] or ""
            rm = re.match(r"https?://([^/:]+)", ref)
            if rm:
                host = rm.group(1).lower()
                if host not in (DOMAIN, "www." + DOMAIN):
                    refs[host.removeprefix("www.")] += 1

busiest = hours.most_common(1)
print(json.dumps({
    "domain": DOMAIN, "days": DAYS, "logs": LOGS,
    "requests": total,
    "visitors": len(human_ips),
    "page_views": sum(pages.values()),
    "bot_requests": bots,
    "hack_attempts": sum(probes.values()),
    "top_pages": pages.most_common(5),
    "top_referrers": refs.most_common(5),
    "status": dict(statuses),
    "missing_pages": missing.most_common(3),
    "top_probes": probes.most_common(3),
    "busiest_hour": busiest[0][0] if busiest else None,
    "from": first, "to": last,
    "split_by_site": vhost_lines > 0,
}))
