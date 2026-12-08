# Runs ON a Pi (sent by the dashboard as `python3 -c`, so stdin stays free for file contents).
# Browse, read, edit, upload and delete files. Every overwrite or delete first saves a backup in
# ~/.pi-dashboard-backups (last 10 versions per file, private to the owner), and saving is refused if
# the file changed since it was opened.
#   files.py list <path> | read <path> | write <path> <expected-mtime> | mkdir <path> | delete <path>
#            upload <dir> <name> <overwrite 0/1> | cat <path> | backups <path> | restore <path> <backup>
import base64
import datetime
import json
import os
import pwd
import grp
import stat
import sys
import tempfile

MAX_READ = 2 * 1024 * 1024
KEEP_BACKUPS = 10


class Fail(Exception):
    def __init__(self, message, code="ERROR"):
        super().__init__(message)
        self.code = code


def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def user_home():
    # when run with sudo, keep using the real user's home (not /root)
    name = os.environ.get("SUDO_USER")
    if name:
        try:
            return pwd.getpwnam(name).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def resolve(path):
    if not path or path == "~":
        return user_home()
    if path.startswith("~/"):
        path = os.path.join(user_home(), path[2:])
    if not path.startswith("/"):
        raise Fail("Use a full path starting with /")
    return os.path.normpath(path)


def name_of(uid, gid):
    try:
        u = pwd.getpwuid(uid).pw_name
    except KeyError:
        u = str(uid)
    try:
        g = grp.getgrgid(gid).gr_name
    except KeyError:
        g = str(gid)
    return u, g


def info(path, st=None):
    st = st or os.lstat(path)
    kind = "link" if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode) else \
        "file" if stat.S_ISREG(st.st_mode) else "other"
    target_dir = False
    if kind == "link":
        try:
            target_dir = os.path.isdir(path)
        except OSError:
            pass
    owner, group = name_of(st.st_uid, st.st_gid)
    return {"name": os.path.basename(path) or "/", "type": kind, "linkToDir": target_dir, "size": st.st_size,
            "mtime": st.st_mtime, "mode": stat.filemode(st.st_mode), "owner": owner, "group": group}


def match_owner(path, like):
    """New files and folders belong to whoever owns the folder they are created in."""
    if os.geteuid() == 0:
        st = os.stat(like)
        os.chown(path, st.st_uid, st.st_gid)


# ---------------------------------------------------------------------------- backups

def backup_dir_for(path):
    home = user_home()
    root = os.path.join(home, ".pi-dashboard-backups")
    if not os.path.isdir(root):
        os.makedirs(root, mode=0o700, exist_ok=True)
        match_owner(root, home)
    d = os.path.join(root, path.strip("/").replace("/", "__") or "_root")
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)
        match_owner(d, home)
    return d


def make_backup(path):
    """Copy the current file into the backup folder (same owner, readable only by them)."""
    if not os.path.isfile(path):
        return None
    d = backup_dir_for(path)
    name = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    dest = os.path.join(d, name)
    n = 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(d, f"{name}_{n}")
    st = os.stat(path)
    with open(path, "rb") as src, open(dest, "wb") as dst:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dst.write(chunk)
    os.chmod(dest, 0o600)
    if os.geteuid() == 0:
        os.chown(dest, st.st_uid, st.st_gid)
    for old in sorted(os.listdir(d))[:-KEEP_BACKUPS]:
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass
    return os.path.basename(dest)


def check_writable(path):
    """Fail before touching anything (no backup, no temp file) if we can't write here."""
    parent = os.path.dirname(path) or "/"
    if os.path.exists(path) and not os.access(path, os.W_OK):
        raise Fail(f"Permission denied: {path}", "EACCES")
    if not os.path.exists(path) and not os.access(parent, os.W_OK):
        raise Fail(f"Permission denied: {parent}", "EACCES")


def atomic_write(path, data):
    """Write via a temp file + rename, keeping the original owner and permissions."""
    parent = os.path.dirname(path) or "/"
    if not os.access(parent, os.W_OK):              # file writable but folder isn't: write in place
        with open(path, "wb") as f:
            f.write(data)
        return
    existing = os.stat(path) if os.path.exists(path) else None
    fd, tmp = tempfile.mkstemp(prefix=".pidash-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if existing:
            os.chmod(tmp, stat.S_IMODE(existing.st_mode))
            if os.geteuid() == 0:
                os.chown(tmp, existing.st_uid, existing.st_gid)
        else:
            os.chmod(tmp, 0o644)
            match_owner(tmp, parent)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------- operations

def op_list(path):
    p = resolve(path)
    if not os.path.isdir(p):
        raise Fail(f"{p} is not a folder", "ENOTDIR")
    entries = []
    names = os.listdir(p)
    for n in names[:3000]:
        try:
            entries.append(info(os.path.join(p, n)))
        except OSError:
            continue
    entries.sort(key=lambda e: (not (e["type"] == "dir" or e["linkToDir"]), e["name"].lower()))
    out({"path": p, "parent": os.path.dirname(p) if p != "/" else None, "home": user_home(),
         "writable": os.access(p, os.W_OK), "entries": entries, "truncated": len(names) > 3000})


def op_read(path):
    p = resolve(path)
    if os.path.isdir(p):
        raise Fail(f"{p} is a folder", "EISDIR")
    st = os.stat(p)
    meta = info(p, st) | {"path": p, "writable": os.access(p, os.W_OK)}
    if st.st_size > MAX_READ:
        out(meta | {"tooBig": True})
        return
    with open(p, "rb") as f:
        data = f.read()
    if b"\0" in data[:8192]:
        out(meta | {"binary": True})
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        out(meta | {"binary": True})
        return
    out(meta | {"content": text})


def op_write(path, expected):
    p = resolve(path)
    if os.path.isdir(p):
        raise Fail(f"{p} is a folder", "EISDIR")
    if os.path.exists(p) and expected:
        if abs(os.stat(p).st_mtime - float(expected)) > 0.001:
            raise Fail("The file changed on the Pi since you opened it. Reload it to see the new version.", "CONFLICT")
    if not os.path.isdir(os.path.dirname(p)):
        raise Fail("That folder doesn't exist", "ENOENT")
    check_writable(p)
    data = sys.stdin.buffer.read()
    saved = make_backup(p)
    atomic_write(p, data)
    out(info(p) | {"path": p, "backup": saved})


def op_mkdir(path):
    p = resolve(path)
    if os.path.exists(p):
        raise Fail(f"{os.path.basename(p)} already exists", "EEXIST")
    os.mkdir(p, 0o755)
    match_owner(p, os.path.dirname(p))
    out(info(p) | {"path": p})


def op_delete(path):
    p = resolve(path)
    if p in ("/", user_home()) or p.count("/") < 2:
        raise Fail("That folder can't be deleted from here.")
    if not os.access(os.path.dirname(p), os.W_OK):
        raise Fail(f"Permission denied: {p}", "EACCES")
    if os.path.isdir(p) and not os.path.islink(p):
        if os.listdir(p):
            raise Fail("Only empty folders can be deleted here. Use the terminal for anything bigger.", "ENOTEMPTY")
        os.rmdir(p)
        out({"deleted": p})
        return
    saved = make_backup(p) if os.path.isfile(p) and not os.path.islink(p) else None
    os.remove(p)
    out({"deleted": p, "backup": saved})


def op_upload(folder, name, overwrite):
    d = resolve(folder)
    if "/" in name or name in ("", ".", ".."):
        raise Fail("Bad file name")
    p = os.path.join(d, name)
    if os.path.exists(p) and overwrite != "1":
        raise Fail(f"{name} already exists here", "EEXIST")
    check_writable(p)
    data = sys.stdin.buffer.read()
    if os.path.exists(p):
        make_backup(p)
    atomic_write(p, data)
    out(info(p) | {"path": p})


def op_cat(path):
    p = resolve(path)
    with open(p, "rb") as f:
        sys.stdout.buffer.write(b"\x01")        # marker: file data follows (errors are JSON instead)
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            sys.stdout.buffer.write(chunk)
    sys.stdout.buffer.flush()


def op_backups(path):
    p = resolve(path)
    d = os.path.join(user_home(), ".pi-dashboard-backups", p.strip("/").replace("/", "__"))
    items = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d), reverse=True):
            st = os.stat(os.path.join(d, n))
            items.append({"name": n, "size": st.st_size, "mtime": st.st_mtime})
    out({"path": p, "backups": items})


def op_restore(path, name):
    p = resolve(path)
    if "/" in name or name.startswith("."):
        raise Fail("Bad backup name")
    src = os.path.join(user_home(), ".pi-dashboard-backups", p.strip("/").replace("/", "__"), name)
    check_writable(p)
    with open(src, "rb") as f:
        data = f.read()
    saved = make_backup(p)
    atomic_write(p, data)
    out(info(p) | {"path": p, "backup": saved, "restored": name})


OPS = {"list": op_list, "read": op_read, "write": op_write, "mkdir": op_mkdir, "delete": op_delete,
       "upload": op_upload, "cat": op_cat, "backups": op_backups, "restore": op_restore}

try:
    OPS[sys.argv[1]](*sys.argv[2:])
except Fail as e:
    out({"error": str(e), "code": e.code})
    sys.exit(1)
except PermissionError as e:
    out({"error": f"Permission denied: {e.filename or ''}", "code": "EACCES"})
    sys.exit(1)
except FileNotFoundError as e:
    out({"error": f"Not found: {e.filename or ''}", "code": "ENOENT"})
    sys.exit(1)
except OSError as e:
    out({"error": e.strerror or str(e), "code": "OSERROR"})
    sys.exit(1)
except (KeyError, IndexError, TypeError):
    out({"error": "Bad request", "code": "BADREQ"})
    sys.exit(1)
