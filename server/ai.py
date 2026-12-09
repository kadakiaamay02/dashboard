"""
Talks to the local LLM (Ollama on the web Pi, set up by remote/ai-setup.sh).

The model only ever *writes about* text the dashboard hands it (a log, a list of facts). It never runs
anything and never decides anything. A small model is quick at that and doesn't need to know any facts
itself, which is where small models go wrong.

config.json, all optional:
    "ai": {"url": "http://127.0.0.1:11434", "model": "qwen3.5:2b", "pi": "server",
           "digest_hour": 7, "digest_email": "",
           "print_hour": 9, "print_url": "http://127.0.0.1:5000/notes/print", "print_width": 32}

print_hour: when the summary goes to the receipt printer (through the Unifi API's /notes/print). null turns it off.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request

DEFAULTS = {"url": "http://127.0.0.1:11434", "model": "qwen3.5:2b", "digest_hour": 7, "digest_email": "",
            "print_hour": 9, "print_url": "http://127.0.0.1:5000/notes/print", "print_width": 32}

# One answer at a time: the Pi has 4 cores and Ollama gets 3 of them. A second request would only wait.
_busy = threading.Lock()
_busy_with = {"what": None, "since": None}


class AIError(Exception):
    """Something the user can act on, in plain words."""


def settings(cfg):
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (cfg.get("ai") or {}).items() if v is not None})
    out["pi"] = out.get("pi") or cfg.get("web_pi")
    out["url"] = str(out["url"]).rstrip("/")
    return out


def busy():
    return _busy_with["what"] if _busy.locked() else None


def _request(url, body=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    # never through a proxy: this is localhost
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def status(cfg):
    """Is the AI service there, which models does it have, is one loaded (using RAM) right now?"""
    s = settings(cfg)
    out = {"model": s["model"], "pi": s["pi"], "url": s["url"], "running": False, "installed": False,
           "loaded": None, "models": [], "busy": busy(), "digest_hour": s["digest_hour"],
           "print_hour": s["print_hour"] if s.get("print_url") else None}
    try:
        with _request(s["url"] + "/api/version", timeout=3) as r:
            out["version"] = json.load(r).get("version")
        out["running"] = True
        with _request(s["url"] + "/api/tags", timeout=3) as r:
            out["models"] = [{"name": m["name"], "size": m.get("size")} for m in json.load(r).get("models", [])]
        names = {m["name"] for m in out["models"]}
        out["installed"] = s["model"] in names or s["model"] + ":latest" in names
        with _request(s["url"] + "/api/ps", timeout=3) as r:
            ps = json.load(r).get("models", [])
        if ps:
            out["loaded"] = {"name": ps[0]["name"], "size": ps[0].get("size"), "until": ps[0].get("expires_at")}
    except (OSError, ValueError, KeyError):
        pass
    return out


def generate(cfg, system, prompt, on_text=None, max_tokens=300, what="a request", wait=0.0, fmt=None):
    """Stream an answer. Calls on_text(chunk) as words arrive and returns the whole text.
    Raises AIError with a message for the user. wait: seconds to wait if another answer is being written.
    fmt: a JSON schema the answer must follow (Ollama structured outputs)."""
    s = settings(cfg)
    got = _busy.acquire(timeout=wait) if wait else _busy.acquire(blocking=False)
    if not got:
        raise AIError(f"The AI is busy with {_busy_with['what'] or 'another request'}. Try again in a minute.")
    _busy_with.update(what=what, since=time.time())
    try:
        body = {
            "model": s["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "stream": True,
            "think": False,                 # thinking would double the wait on a Pi for no gain here
            "keep_alive": "5m",
            "options": {"temperature": 0.2, "num_predict": max_tokens, "num_ctx": 4096, "num_thread": 3},
        }
        if fmt:
            body["format"] = fmt
            body["options"]["temperature"] = 0
        try:
            resp = _request(s["url"] + "/api/chat", body, timeout=240)   # loading the model can take a while
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode()).get("error", "")
            except (ValueError, OSError):
                pass
            if e.code == 404 or "not found" in detail:
                raise AIError(f"The model {s['model']} isn't downloaded yet. Run AI setup on the web server Pi.")
            raise AIError(f"The AI service said: {detail or e.reason}")
        except (urllib.error.URLError, OSError):
            raise AIError("The AI service isn't running. Set it up from the Assistant card on the dashboard.")
        parts = []
        with resp:
            for line in resp:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("error"):
                    raise AIError(f"The AI service said: {m['error']}")
                chunk = (m.get("message") or {}).get("content") or ""
                if chunk:
                    parts.append(chunk)
                    if on_text:
                        on_text(chunk)
                if m.get("done"):
                    break
        return clean("".join(parts))
    finally:
        _busy_with.update(what=None, since=None)
        _busy.release()


def clean(text):
    """Drop any thinking the model printed anyway, and trailing spaces."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return text.strip()


# --------------------------------------------------------------------------- choosing what to send

_ERR = re.compile(r"error|fail|fatal|denied|refused|cannot|can't|couldn't|not found|no such|traceback|exception"
                  r"|killed|out of memory|oom|segfault|timed? ?out|warn|✗|!", re.I)
_NOISE = re.compile(r"^\s*(\d{1,3}%|[#=\-. ]{8,}|\[\d+/\d+\])")


def excerpt(lines, max_chars=2600, tail=25):
    """The part of a long log worth reading: lines that look like problems (with one line of context
    each) plus the last few lines. A Pi reads roughly 50-100 tokens a second, so every line costs time."""
    lines = [ln.rstrip() for ln in lines if ln.strip() and not _NOISE.match(ln)]
    keep = set(range(max(0, len(lines) - tail), len(lines)))
    for i, ln in enumerate(lines):
        if _ERR.search(ln):
            keep.update((i - 1, i, i + 1))
    picked, last = [], -2
    for i in sorted(k for k in keep if 0 <= k < len(lines)):
        if i != last + 1 and picked:
            picked.append("[…]")
        picked.append(lines[i][:300])
        last = i
    text = "\n".join(picked)
    if len(text) > max_chars:                       # keep the end: that's where things usually went wrong
        text = "[…]\n" + text[-max_chars:].split("\n", 1)[-1]
    return text


EXPLAIN_SYSTEM = (
    "You help someone look after their Raspberry Pis. You are shown output from a command or a service log. "
    "Explain in plain English: 1) what happened, 2) the most likely cause, 3) what to try next, with a command "
    "if one fits. Use at most 120 words and short sentences. Only use what is in the text; if the cause isn't "
    "clear from it, say so. Never invent file names, versions or numbers. Do not repeat the log back."
)

DIGEST_SYSTEM = (
    "You write a short morning summary of someone's Raspberry Pis, websites and home alarm. The facts come in two "
    "groups, Needs attention and Fine. Reply with 2 to 5 lines, each starting with '- '. First, one line per item that "
    "needs attention, most serious first, under 20 words each: say which Pi or site, what is wrong, and what to do if "
    "the fact makes that clear. Then one last line starting with '- Fine:' listing the healthy things in a few words. "
    "Use only the facts. Copy names, numbers and times exactly as written; don't reword who did something. "
    "Leave out routine counts. If Needs attention is 'nothing', write just the Fine line."
)

_ALL_FINE = re.compile(r"^\W*(everything|all)( else)? (is|looks|seems) (fine|good|ok|okay|normal|healthy)\W*$", re.I)


def digest_text(text, has_problems):
    """Tidy the model's summary: bullets only, and never 'everything is fine' when something isn't."""
    lines = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        body = re.sub(r"^[-*•\d.)\s]+", "", ln).strip()
        if has_problems and _ALL_FINE.match(body):
            continue
        lines.append("- " + body)
    return "\n".join(lines[:6])


VISITORS_SYSTEM = (
    "You summarise a website's visitor statistics for its owner. You are given the numbers. Write 2 to 4 short "
    "sentences in plain English: how busy it was, what people looked at, where they came from, and anything odd "
    "(lots of errors, bots, a page that is missing). Only use the numbers given and keep them exact."
)
