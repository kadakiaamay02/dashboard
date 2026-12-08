"""
Live terminal sessions: an interactive shell on a Pi (the browser terminal), or a read-only command that
keeps running, such as following a log. Each session is `ssh -tt` running inside a pseudo-terminal on
the web Pi. Its output is kept in a scrollback buffer and streamed to the browser with server-sent
events, and keystrokes come back as small POSTs. Plain HTTP, so Apache/nginx need no WebSocket setup.
"""
import codecs
import fcntl
import os
import pty
import select
import signal
import struct
import termios
import threading
import time
import uuid

MAX_SESSIONS = 8
SCROLLBACK = 256 * 1024            # characters kept for reconnecting / reopening a tab
IDLE_LIMIT = 15 * 60               # no browser attached and no typing for this long -> close
MAX_AGE = 12 * 3600                # hard limit


class Session:
    def __init__(self, cmd, title, target, user, interactive):
        self.id = uuid.uuid4().hex[:12]
        self.title, self.target, self.user, self.interactive = title, target, user, interactive
        self.started = self.last_active = time.time()
        self.chunks = []           # [(seq, text)]
        self.size = 0
        self.seq = 0
        self.exit_code = None
        self.viewers = 0
        self.cond = threading.Condition()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:          # child: become ssh
            try:
                os.environ["TERM"] = "xterm-256color"
                os.execvp(cmd[0], cmd)
            finally:
                os._exit(127)
        self.resize(120, 32)
        threading.Thread(target=self._pump, daemon=True).start()

    # ------------------------------------------------------------------ output
    def _pump(self):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                ready, _, _ = select.select([self.fd], [], [], 1.0)
                if not ready:
                    if self._child_done():
                        break
                    continue
                data = os.read(self.fd, 65536)
            except OSError:
                data = b""
            if not data:
                break
            self._append(decoder.decode(data))
        self._append(decoder.decode(b"", final=True))
        self._reap()

    def _append(self, text):
        if not text:
            return
        with self.cond:
            self.seq += 1
            self.chunks.append((self.seq, text))
            self.size += len(text)
            while self.size > SCROLLBACK and len(self.chunks) > 1:
                self.size -= len(self.chunks.pop(0)[1])
            self.cond.notify_all()

    def _child_done(self):
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if pid:
            self._set_exit(status)
            return True
        return False

    def _set_exit(self, status):
        if self.exit_code is None:
            self.exit_code = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status

    def _reap(self):
        try:
            _, status = os.waitpid(self.pid, 0)
            self._set_exit(status)
        except ChildProcessError:
            if self.exit_code is None:
                self.exit_code = 0
        try:
            os.close(self.fd)
        except OSError:
            pass
        with self.cond:
            self.cond.notify_all()

    def read_since(self, seq, timeout=15):
        """Chunks after `seq` (waits up to `timeout` for new output). Returns (chunks, finished)."""
        with self.cond:
            if not any(s > seq for s, _ in self.chunks) and self.exit_code is None:
                self.cond.wait(timeout)
            new = [(s, t) for s, t in self.chunks if s > seq]
            done = self.exit_code is not None and not new
            return new, done

    # ------------------------------------------------------------------ input
    def write(self, data):
        if not self.interactive or self.exit_code is not None:
            return
        self.last_active = time.time()
        os.write(self.fd, data.encode("utf-8", "replace"))

    def resize(self, cols, rows):
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 200))
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def close(self):
        if self.exit_code is None:
            for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(self.pid, sig)
                except ProcessLookupError:
                    break
                time.sleep(0.3)
                if self._child_done():
                    break

    def summary(self):
        return {"id": self.id, "title": self.title, "target": self.target, "interactive": self.interactive,
                "started": self.started, "running": self.exit_code is None, "exit_code": self.exit_code}


SESSIONS = {}
_lock = threading.Lock()


def open_session(cmd, title, target, user, interactive):
    with _lock:
        live = [s for s in SESSIONS.values() if s.exit_code is None]
        if len(live) >= MAX_SESSIONS:
            oldest = min(live, key=lambda s: s.last_active)
            if oldest.viewers:
                raise RuntimeError(f"Too many terminals open ({MAX_SESSIONS}). Close one first.")
            oldest.close()
        s = Session(cmd, title, target, user, interactive)
        SESSIONS[s.id] = s
        return s


def get(sid):
    return SESSIONS.get(sid)


def close(sid):
    s = SESSIONS.pop(sid, None)
    if s:
        s.close()


def reaper():
    """Close sessions nobody is looking at, and forget finished ones after a while."""
    while True:
        time.sleep(30)
        now = time.time()
        for sid, s in list(SESSIONS.items()):
            if s.exit_code is None:
                idle = s.viewers == 0 and now - s.last_active > IDLE_LIMIT
                if idle or now - s.started > MAX_AGE:
                    s.close()
            elif now - s.last_active > 600:
                SESSIONS.pop(sid, None)


threading.Thread(target=reaper, daemon=True).start()
