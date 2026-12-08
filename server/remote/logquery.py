# Runs ON the web Pi as root (streamed over SSH: sudo -n python3 - '<json>'). Searches one site's access or
# error log, including rotated copies (.1, .2.gz ...), and prints one JSON line:
#   stats, a timeline (counts per time bucket, split by status or level), the top values of each field,
#   and the newest matching lines (paged).
#
# Search language (Splunk-like, all terms must match):
#   word  "a phrase"            text anywhere in the line (case-insensitive)
#   status=404  status=4xx      a field; * is a wildcard (path=/blog*); a,b means either (status=404,500)
#   status>=500  bytes>100000   numbers compare
#   -word  -path=/api*  path!=/ leaving things out
#   bot  -bot  probe  -probe    flags: bots / hacking probes (or bot=false)
import collections, fnmatch, glob, gzip, heapq, json, os, re, sys, time
from datetime import datetime

A = json.loads(sys.argv[1])
DOMAIN = str(A["domain"]).lower()
KIND = "error" if A.get("kind") == "error" else "access"
T0, T1 = float(A["from"]), float(A["to"])
LIMIT = max(1, min(int(A.get("limit", 100)), 500))
OFFSET = max(0, int(A.get("offset", 0)))
NB = max(10, min(int(A.get("buckets", 60)), 240))
LOGS = [p for p in A.get("logs", []) if p.startswith("/var/log/") and ".." not in p]
started = time.time()

# ------------------------------------------------------------------ parsing
ACCESS = re.compile(r'^(?:(?P<vhost>[^\s:]+)(?::\d+)?\s+)?(?P<ip>\S+) \S+ \S+ \[(?P<time>[^\]]+)\] '
                    r'"(?P<method>[A-Z]+) (?P<url>\S+)[^"]*" (?P<status>\d{3}) (?P<bytes>\S+)'
                    r'(?: "(?P<ref>[^"]*)" "(?P<ua>[^"]*)")?')
BOT = re.compile(r"bot|crawl|spider|slurp|curl|wget|python|go-http|httpclient|scanner|headless|monitor|uptime|"
                 r"facebookexternalhit|preview|feed|java/|okhttp|axios|libwww", re.I)
ASSET = re.compile(r"\.(js|css|png|jpe?g|gif|svg|ico|webp|avif|woff2?|ttf|map|txt|xml|webmanifest|mp4|pdf)$", re.I)
PROBE = re.compile(r"wp-|\.php|\.env|/\.git|/cgi-bin|phpmyadmin|/boaform|/actuator|\.\./|/\.aws|/config\.json|"
                   r"/vendor/|/owa/|/HNAP1|/solr|/console|/\.DS_Store|/xmlrpc", re.I)
APACHE_ERR = re.compile(r'^\[(?P<time>[^\]]+)\] \[(?:(?P<module>[^:\]]+):)?(?P<level>[a-z0-9]+)\]'
                        r'(?: \[pid [^\]]*\])?(?: \[client (?P<client>[^\]]+)\])?\s*(?P<msg>.*)$')
NGINX_ERR = re.compile(r'^(?P<time>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \[(?P<level>\w+)\] [^:]*: (?:\*\d+ )?(?P<msg>.*)$')


def browser(ua):
    for key, name in (("Edg", "Edge"), ("OPR", "Opera"), ("SamsungBrowser", "Samsung"), ("CriOS", "Chrome"),
                      ("FxiOS", "Firefox"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Safari", "Safari")):
        if key in ua:
            return name
    return "other"


def system(ua):
    for key, name in (("iPhone", "iOS"), ("iPad", "iOS"), ("Android", "Android"), ("Windows", "Windows"),
                      ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux")):
        if key in ua:
            return name
    return "other"


def parse_access(line):
    m = ACCESS.match(line)
    if not m:
        return None
    try:
        ts = datetime.strptime(m["time"], "%d/%b/%Y:%H:%M:%S %z").timestamp()
    except ValueError:
        return None
    url = m["url"]
    path, _, query = url.partition("?")
    status = int(m["status"])
    ua = m["ua"] or ""
    ref = "" if m["ref"] in (None, "-") else m["ref"]
    rh = re.match(r"https?://([^/:]+)", ref)
    is_probe = bool(PROBE.search(path))
    is_bot = not ua or bool(BOT.search(ua))
    return ts, {
        "vhost": (m["vhost"] or "").lower(), "ip": m["ip"], "method": m["method"], "path": path[:300],
        "query": query[:300], "status": status, "class": f"{status // 100}xx",
        "bytes": int(m["bytes"]) if m["bytes"].isdigit() else 0,
        "ref": ref[:300], "ref_host": rh.group(1).lower().removeprefix("www.") if rh else "",
        "ua": ua[:300], "browser": "bot" if is_bot else browser(ua), "os": "bot" if is_bot else system(ua),
        "bot": is_bot, "probe": is_probe,
        "type": "probe" if is_probe else "api" if path.startswith("/api/") else "asset" if ASSET.search(path) else "page",
    }


def err_level(level):
    level = level.lower()
    return "error" if level in ("emerg", "alert", "crit", "error") else "warn" if level.startswith("warn") else "info"


def parse_error(line):
    m = APACHE_ERR.match(line)
    if m:
        t = m["time"]
        for fmt in ("%a %b %d %H:%M:%S.%f %Y", "%a %b %d %H:%M:%S %Y"):
            try:
                ts = datetime.strptime(t, fmt).timestamp()
                break
            except ValueError:
                ts = None
        if ts is None:
            return None
        msg = m["msg"]
        client = (m["client"] or "").rsplit(":", 1)[0]
        ref = re.search(r", referer: (\S+)$", msg)
        host = ""
        path = (re.search(r"(?:File does not exist|script '[^']*'|not found or unable to stat): (\S+)", msg) or [None, ""])[1]
    else:
        m = NGINX_ERR.match(line)
        if not m:
            return None
        try:
            ts = datetime.strptime(m["time"], "%Y/%m/%d %H:%M:%S").timestamp()
        except ValueError:
            return None
        rest = m["msg"]
        msg = rest.split(", client: ")[0]
        client = (re.search(r", client: ([^,]+)", rest) or [None, ""])[1]
        host = (re.search(r', host: "([^"]+)"', rest) or [None, ""])[1].lower().split(":")[0]
        req = re.search(r', request: "\S+ (\S+)', rest)
        path = req.group(1) if req else ""
        ref = None
    level = m["level"].lower()
    return ts, {"level": level, "severity": err_level(level), "module": (m.groupdict().get("module") or ""),
                "client": client, "message": msg[:600], "path": path[:300], "host": host,
                "ref": ref.group(1) if ref else ""}


PARSE = parse_access if KIND == "access" else parse_error

# ------------------------------------------------------------------ search
FIELDS = {"access": ["status", "class", "path", "query", "method", "ip", "ref", "ref_host", "ua", "browser", "os",
                     "type", "bytes", "bot", "probe", "vhost"],
          "error": ["level", "severity", "module", "client", "message", "path", "host", "ref"]}[KIND]
ALIASES = {"code": "status", "url": "path", "uri": "path", "referer": "ref", "referrer": "ref", "agent": "ua",
           "useragent": "ua", "user_agent": "ua", "from": "ref_host", "site": "ref_host", "host": "vhost" if KIND == "access" else "host",
           "client": "ip" if KIND == "access" else "client", "ip": "ip" if KIND == "access" else "client",
           "msg": "message", "size": "bytes"}
NUMERIC = {"status", "bytes"}
FLAGS = {"bot", "probe"} if KIND == "access" else set()
TOKEN = re.compile(r'(-)?(?:([A-Za-z_]+)(!=|>=|<=|=|>|<))?(?:"([^"]*)"|(\S+))')


class QueryError(Exception):
    pass


def compile_query(q):
    terms = []
    for m in TOKEN.finditer(q or ""):
        neg, field, op, quoted, bare = m.groups()
        value = quoted if quoted is not None else (bare or "")
        if field is None and value in ("AND",):
            continue
        if field is None and value.lower() in FLAGS:
            field, op, value = value.lower(), "=", "true"
        if field is None:
            if value:
                terms.append(("text", bool(neg), value.lower()))
            continue
        field = ALIASES.get(field.lower(), field.lower())
        if field not in FIELDS:
            raise QueryError(f"There's no field called “{m.group(2)}”. Fields: {', '.join(FIELDS)}")
        if op == "!=":
            neg, op = not neg, "="
        if op in (">", "<", ">=", "<="):
            if field not in NUMERIC:
                raise QueryError(f"Only {', '.join(sorted(NUMERIC))} can be compared with {op}")
            try:
                num = float(value)
            except ValueError:
                raise QueryError(f"“{value}” isn't a number")
            terms.append(("cmp", bool(neg), field, op, num))
            continue
        alts = [v.lower() for v in value.split(",") if v != ""] or [""]
        terms.append(("eq", bool(neg), field, alts))
    return terms


def field_text(f, name):
    v = f.get(name)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v).lower() if v is not None else ""


def matches(raw_lower, f, terms):
    for t in terms:
        if t[0] == "text":
            ok = t[2] in raw_lower
        elif t[0] == "cmp":
            v = f.get(t[2]) or 0
            ok = {">": v > t[4], "<": v < t[4], ">=": v >= t[4], "<=": v <= t[4]}[t[3]]
        else:
            have = field_text(f, t[2])
            ok = False
            for want in t[3]:
                if t[2] == "status" and re.fullmatch(r"[1-5]xx", want):
                    ok = have[:1] == want[0]
                elif "*" in want or "?" in want:
                    ok = fnmatch.fnmatchcase(have, want)
                elif t[2] in ("bot", "probe"):
                    ok = have == ("true" if want in ("true", "yes", "1") else "false")
                else:
                    ok = have == want
                if ok:
                    break
        if ok == t[1]:          # matched but negated, or didn't match
            return False
    return True


# ------------------------------------------------------------------ which files
def files_for(path):
    """The log and its rotated copies that can hold lines from our time range (oldest first)."""
    out = [path]
    rot = glob.glob(path + ".[0-9]*")
    rot.sort(key=lambda p: int(re.search(r"\.(\d+)(?:\.gz)?$", p).group(1)) if re.search(r"\.(\d+)(?:\.gz)?$", p) else 0)
    for r in rot:
        try:
            if os.path.getmtime(r) < T0:       # finished writing before our range began: nothing for us
                break
        except OSError:
            continue
        out.append(r)
    return [p for p in reversed(out) if os.path.isfile(p)]


def read(path):
    opener = gzip.open if path.endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
            yield from fh
    except (OSError, EOFError):
        return


# ------------------------------------------------------------------ scan
try:
    TERMS = compile_query(A.get("q", ""))
except QueryError as e:
    print(json.dumps({"error": str(e)}))
    sys.exit(0)

width = (T1 - T0) / NB
SERIES = ["2xx", "3xx", "4xx", "5xx", "other"] if KIND == "access" else ["error", "warn", "info"]
hist = {s: [0] * NB for s in SERIES}
TOP_FIELDS = (["status", "path", "ip", "method", "ref_host", "browser", "os", "type", "vhost"] if KIND == "access"
              else ["level", "module", "client", "path", "host", "message"])
tops = {k: collections.Counter() for k in TOP_FIELDS}
heap, seq = [], 0                 # newest OFFSET+LIMIT matches
keep = OFFSET + LIMIT
total = scanned = unparsed = bytes_sum = bots = errors5 = vhost_seen = other_sites = 0
ips = set()
first = last = None
files = []
last_parsed = None

for log in LOGS:
    shared_apache = "/other_vhosts" in log
    for path in files_for(log):
        try:
            files.append({"path": path, "size": os.path.getsize(path)})
        except OSError:
            continue
        for line in read(path):
            line = line.rstrip("\n")
            if not line:
                continue
            scanned += 1
            p = PARSE(line)
            if p is None:
                if KIND == "error" and last_parsed is not None:
                    p = (last_parsed, {"level": "-", "severity": "info", "module": "", "client": "", "message": line[:600],
                                       "path": "", "host": "", "ref": ""})
                else:
                    unparsed += 1
                    continue
            ts, f = p
            last_parsed = ts
            if ts < T0 or ts >= T1:
                continue
            host = f.get("vhost") if KIND == "access" else f.get("host")
            if host:
                vhost_seen += 1
                if host not in (DOMAIN, "www." + DOMAIN):
                    other_sites += 1
                    continue
            elif shared_apache:
                continue
            if TERMS and not matches(line.lower(), f, TERMS):
                continue
            total += 1
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
            b = min(NB - 1, int((ts - T0) / width))
            if KIND == "access":
                s = f["class"] if f["class"] in hist else "other"
                bytes_sum += f["bytes"]
                ips.add(f["ip"])
                bots += f["bot"]
                errors5 += f["status"] >= 500
            else:
                s = f["severity"]
                if f["client"]:
                    ips.add(f["client"])
            hist[s][b] += 1
            for k in TOP_FIELDS:
                v = f.get(k)
                if v not in (None, ""):
                    tops[k][v if k != "message" else re.sub(r"\d+", "#", str(v))[:140]] += 1
            seq += 1
            item = (ts, seq, line[:2000], f)
            if len(heap) < keep:
                heapq.heappush(heap, item)
            elif item[:2] > heap[0][:2]:
                heapq.heapreplace(heap, item)

newest = sorted(heap, key=lambda x: (x[0], x[1]), reverse=True)[OFFSET:OFFSET + LIMIT]
notes = []
if other_sites:
    notes.append(f"This log is shared: {other_sites} lines from your other sites were left out.")
elif not vhost_seen and any(l in LOGS and "other_vhosts" not in l for l in A.get("shared") or []):
    notes.append("This log is shared with your other sites and doesn't say which site each line is for, so it includes them.")
if unparsed:
    notes.append(f"{unparsed} lines weren't in a format I can read.")

print(json.dumps({
    "kind": KIND, "from": T0, "to": T1, "q": A.get("q", ""),
    "stats": {"events": total, "scanned": scanned, "unique_ips": len(ips), "bytes": bytes_sum, "bots": bots,
              "server_errors": errors5, "first": first, "last": last,
              "ms": int((time.time() - started) * 1000)},
    "timeline": {"start": T0, "width": width, "series": hist},
    "fields": {k: {"distinct": len(c), "top": [[v, n] for v, n in c.most_common(8)]} for k, c in tops.items()},
    "events": [{"ts": ts, "raw": raw, "f": f} for ts, _, raw, f in newest],
    "offset": OFFSET, "more": total > OFFSET + LIMIT,
    "files": files, "notes": notes,
}, default=str))
