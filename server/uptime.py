"""
Uptime history: every status check (every 30 s) is recorded here, for each website, each Pi and the API.
Kept 35 days in logs/uptime.db (SQLite). Keys: "site:<domain>", "pi:<id>", "api".

An incident is two or more failed checks in a row (one slow answer isn't an outage).
"""
import datetime as dt
import sqlite3
import threading
import time

_path = None
_lock = threading.Lock()
KEEP_DAYS = 35


def init(path):
    global _path
    _path = str(path)
    with _db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS checks (key TEXT NOT NULL, t INTEGER NOT NULL, up INTEGER NOT NULL,"
                    " ms INTEGER, code INTEGER)")
        db.execute("DROP INDEX IF EXISTS checks_key_t")
        db.execute("CREATE INDEX IF NOT EXISTS checks_cover ON checks (key, t, up, ms)")   # answers from the index alone


def _db():
    db = sqlite3.connect(_path, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    return db


def record(rows, t=None):
    """rows: [(key, up, ms, code)]"""
    if not _path or not rows:
        return
    t = int(t or time.time())
    with _lock, _db() as db:
        db.executemany("INSERT INTO checks VALUES (?, ?, ?, ?, ?)",
                       [(k, t, 1 if up else 0, int(ms) if ms is not None else None, code) for k, up, ms, code in rows])


def prune():
    with _lock, _db() as db:
        db.execute("DELETE FROM checks WHERE t < ?", (int(time.time()) - KEEP_DAYS * 86400,))


def _incidents(rows, now):
    """Down spans of 2+ failed checks in a row: [{start, end (None = still down), minutes}]"""
    out, start, fails, last_down = [], None, 0, None
    for t, up in rows:
        if not up:
            if start is None:
                start = t
            fails += 1
            last_down = t
        else:
            if start is not None and fails >= 2:
                out.append({"start": start, "end": t, "minutes": max(1, round((t - start) / 60))})
            start, fails = None, 0
    if start is not None and fails >= 2:
        out.append({"start": start, "end": None, "minutes": max(1, round((now - start) / 60))})
    return out


def _incidents_fast(db, key, since, now, until=None):
    """Like _incidents, but reads only the failed checks (outages are rare, checks are not). Failed checks
    less than 3 minutes apart belong to one outage; it ends at the next successful check."""
    q = "SELECT t FROM checks WHERE key = ? AND up = 0 AND t >= ?" + (" AND t < ?" if until else "") + " ORDER BY t"
    downs = [r[0] for r in db.execute(q, (key, since) + ((until,) if until else ()))]
    groups, cur = [], []
    for t in downs:
        if cur and t - cur[-1] > 180:
            groups.append(cur)
            cur = []
        cur.append(t)
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        if len(g) < 2:
            continue
        nxt = db.execute("SELECT MIN(t) FROM checks WHERE key = ? AND up = 1 AND t > ?", (key, g[-1])).fetchone()[0]
        end = nxt if nxt is not None else None
        out.append({"start": g[0], "end": end, "minutes": max(1, round(((end or now) - g[0]) / 60))})
    return out


_cache = {}


def summary(keys, days=30, max_age=60):
    """Cached for a minute: the page asks every few minutes, and a Pi takes a moment to add up 30 days.
    Per key: one entry per local day (oldest first; None for days with no checks), overall uptime,
    average response time and the incidents."""
    ck = (tuple(keys), days)
    hit = _cache.get(ck)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    now = int(time.time())
    today = dt.date.today()
    first = today - dt.timedelta(days=days - 1)
    since = int(dt.datetime.combine(first, dt.time()).timestamp())
    epoch_days = (first - dt.date(1970, 1, 1)).days      # day numbers counted from 1970-01-01
    day0 = first.toordinal()
    out = {}
    with _db() as db:
        for key in keys:
            # whole local days, by arithmetic (much faster than formatting a date per row)
            off = int(dt.datetime.now().astimezone().utcoffset().total_seconds())
            per_day = {dt.date.fromordinal(day0 + int(b)).isoformat(): (n, ups, ms) for b, n, ups, ms in db.execute(
                "SELECT (t + ?) / 86400 - ?, COUNT(*), SUM(up), AVG(CASE WHEN up THEN ms END)"
                " FROM checks WHERE key = ? AND t >= ? GROUP BY 1", (off, epoch_days, key, since))}
            daily = []
            for i in range(days):
                d = (first + dt.timedelta(days=i)).isoformat()
                if d in per_day:
                    n, ups, ms = per_day[d]
                    daily.append({"day": d, "checks": n, "up_pct": round(100 * ups / n, 2), "ms": round(ms) if ms else None})
                else:
                    daily.append({"day": d, "checks": 0, "up_pct": None, "ms": None})
            n = sum(x["checks"] for x in daily)
            ups = sum((x["up_pct"] or 0) * x["checks"] / 100 for x in daily)
            inc = _incidents_fast(db, key, since, now)
            ms_all = [x["ms"] for x in daily if x["ms"]]
            out[key] = {"daily": daily, "checks": n, "up_pct": round(100 * ups / n, 2) if n else None,
                        "ms": round(sum(ms_all) / len(ms_all)) if ms_all else None,
                        "incidents": inc[-50:]}
    _cache.clear()
    _cache[ck] = (time.time(), out)
    return out


def series(key, hours=168, buckets=168):
    """Response time and uptime over the last `hours`, in `buckets` equal slices (oldest first)."""
    now = int(time.time())
    since = now - hours * 3600
    size = max(60, hours * 3600 // buckets)
    with _db() as db:
        rows = db.execute("SELECT (t - ?) / ?, COUNT(*), SUM(up), AVG(CASE WHEN up THEN ms END), MAX(CASE WHEN up THEN ms END)"
                          " FROM checks WHERE key = ? AND t >= ? GROUP BY 1", (since, size, key, since)).fetchall()
    got = {int(b): (n, ups, avg, mx) for b, n, ups, avg, mx in rows}
    out = []
    for b in range(buckets):
        n, ups, avg, mx = got.get(b, (0, 0, None, None))
        out.append({"t": since + b * size, "checks": n, "up_pct": round(100 * ups / n, 1) if n else None,
                    "ms": round(avg) if avg else None, "max_ms": mx})
    return {"key": key, "from": since, "to": now, "bucket_s": size, "points": out}


def downtime_on(key, day):
    """Incidents that started on a local day: (count, minutes)."""
    start = int(dt.datetime.combine(day, dt.time()).timestamp())
    end = start + 86400
    with _db() as db:
        inc = [i for i in _incidents_fast(db, key, start - 600, int(time.time()), until=end)
               if start <= i["start"] < end]
    return len(inc), sum(i["minutes"] for i in inc)
