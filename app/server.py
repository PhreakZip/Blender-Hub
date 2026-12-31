"""Blender Hub app: local server + window. Standard library only.

    pythonw app/server.py --open              # what BlenderHub.exe runs: start (or focus) the app
    pythonw app/server.py --auto --state DIR  # what the hub runs when an agent starts working
    python  app/server.py --address           # what Blender Hub.app (Mac) asks: starts the server if needed, prints the address
    python  app/server.py --serve             # server only, prints the address (tests, any browser)

It is a VIEWER. It reads the hub's registry, asks each worker for its status and its model (worker.py: live_watch /
live_blob) and serves them to one page. It never leases a worker, never runs code in Blender and never writes to the
registry. While no page is visible it watches nothing, and it exits by itself when the page is closed.

Only this computer can reach it (127.0.0.1) and only a page that has the token: exact Host, same Origin, bearer token.
Worker secrets and lease tokens never leave this process.
"""
import contextlib
import ctypes
import glob
import json
import math
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import history  # noqa: E402
import hub_system  # noqa: E402
sys.path.pop(0)
STATIC = os.path.join(HERE, "static")
VERSION = "0.18.0"
TITLE = "Blender Hub"
QUIET_AFTER_CLOSE_S = 8 * 3600   # the user closed the app: agents do not pop it up again for this long
RECENT, UNSEEN = 12, 60          # finished models under the live ones: those opened already (a day), and those nobody opened yet (a week)
WEEK = 7 * 86400
CACHE_MB = 768
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
BLOB_RE = re.compile(r"[gt]_[0-9a-f]{32}")
JOB_RE = re.compile(r"[A-Za-z0-9_\-]{1,32}@\d{6,20}")
MODEL_RE = history.ID_RE


def _arg(name, default=None):
    a = sys.argv
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else default


def _load(path, empty):
    for i in range(8):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            time.sleep(0.01 * (i + 1))
    return empty


def _store(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
    with open(tmp, "wb") as f:
        f.write(raw)
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.01 * (i + 1))
    with contextlib.suppress(OSError):
        os.remove(tmp)


def state_dir():
    """The hub's state folder. An MCP client installed from the Microsoft Store gets a private %LOCALAPPDATA%, so a
    program started from the desktop would look in the wrong place: the installer writes the real path in launcher.json."""
    d = _arg("--state") or _load(os.path.join(HERE, "launcher.json"), {}).get("state") or os.environ.get("BLENDER_HUB_STATE") \
        or hub_system.default_state_dir()
    hub_system.private(d)
    return os.path.realpath(d)


STATE = state_dir()
CACHE = os.path.join(STATE, "app-cache")
APP_FILE = os.path.join(STATE, "app.json")        # {port, token, pid} of the running server
PREFS = os.path.join(STATE, "app-prefs.json")     # {closed_at, port, token}: a window left open finds the next server


# ---------------------------------------------------------------- workers
class Link:
    """One connection to a worker (one request at a time)."""

    def __init__(self, port, secret, timeout):
        self.secret = secret
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.f = self.sock.makefile("rwb")

    def ask(self, **req):
        self.f.write((json.dumps(dict(req, secret=self.secret)) + "\n").encode())
        self.f.flush()
        line = self.f.readline()
        if not line:
            raise ConnectionError("closed")
        r = json.loads(line)
        if "bytes" in r:
            data = self.f.read(r["bytes"]) if r["bytes"] else b""
            if len(data) != r["bytes"]:
                raise ConnectionError("closed mid-blob")
            return data if r.get("ok") else None
        if not r.get("ok"):
            raise RuntimeError(r.get("error"))
        return r["result"]

    def close(self):
        with contextlib.suppress(Exception):
            self.f.close()
        with contextlib.suppress(Exception):
            self.sock.close()


def _blob_path(bid):
    return os.path.join(CACHE, "blobs", bid[2:4], bid)


FOLDER_RE = re.compile(r"""(?:\b[A-Za-z]:[\\/]+|(?:(?<=file://)|(?<![/\w.~]))~?/(?=(?:Users|private|var|tmp|Volumes|Applications|Library|opt|home)/)|(?<![/\w.])~/|(?<![:/\w])//(?=[^\s/])|\\\\(?=[^\s\\]))(?:(?![ (])(?:(?!\.[A-Za-z]\w{1,5}[\s,;.)]| \((?![^()\\/]*\)[\\/]))[^'"<>|*?:\r\n\\/])+[\\/]+)+(?=(\Z|[\s'",;)])?)""")


def _no_folders(text):
    """Error messages and notes may quote files: only the last name of a path goes to the page."""
    last = lambda m: re.split(r"[\\/]+", m.group(0))[-2] + "/" if m.group(1) is not None else ""  # it ends in a folder
    return re.sub(r"\b[A-Za-z]:[\\/]+(?=\S)", "", FOLDER_RE.sub(last, text)) if isinstance(text, str) else text


def _model(m):
    """Which model of the history this is, with its running clock."""
    if not isinstance(m, dict) or not MODEL_RE.fullmatch(str(m.get("id"))):
        return None
    return {"id": m["id"], "title": _no_folders(m.get("title")), "n": m.get("n") or 0, "born": m.get("born"), "work": m.get("work")}


INDEX = os.path.join(CACHE, "history.json")  # the records as last read
PREFS_LOCK, PREFS_NEW = threading.Lock(), {}


def _prefs(**change):
    PREFS_NEW.update(change)  # written by the loop: a slow disk must not hold up the page's requests


def _write_prefs():
    with PREFS_LOCK, contextlib.suppress(OSError):
        new = dict(PREFS_NEW)
        if new:
            _store(PREFS, dict(_load(PREFS, {}), **new))
            for k, v in new.items():
                if PREFS_NEW.get(k) is v:
                    PREFS_NEW.pop(k)


def _public(name, st):
    """What the page may see of a worker. Everything else (secrets, tokens, folders, keys) stays here."""
    info = st.get("agents_info") or {}
    last = st.get("agent_last") or {}
    names = sorted(set(st.get("agents") or []) | set(info), key=lambda a: -(last.get(a) or 0))
    agents = [{"name": a, "task": _no_folders((info.get(a) or {}).get("task")), "step": _no_folders((info.get(a) or {}).get("step")),
               "step_at": (info.get(a) or {}).get("step_at"), "live": a in (st.get("agents") or []),
               "stats": (info.get(a) or {}).get("stats")} for a in names[:12]]
    parts = [{"label": _no_folders(p["label"]), "mode": p["mode"]} for p in st.get("participants") or []
             if p["label"] != "stop"]  # the hub itself, closing a delivered Blender
    file = os.path.basename(st["file"]) if st.get("file") else None
    return {"worker": name, "gui": bool(st.get("gui")), "file": file, "labels": parts, "agents": agents,
            "busy": st.get("busy"), "busy_since": round(st["busy_since"], 1) if st.get("busy_since") else None,
            "overdue": (st.get("busy_overdue_s") or -1) > 60, "progress": _no_folders(st.get("progress")),
            "rendering": st.get("rendering") or 0, "objects": st.get("objects"),
            "ram": int(round((st.get("rss_mb") or 0) / 20.0) * 20), "ended": dict(st["ended"], label=_no_folders(st["ended"].get("label"))) if st.get("ended") else None,
            "last_at": round(max([*last.values(), 0]) or st.get("last_activity") or 0, 1),
            "history": [{k: _no_folders(v) for k, v in e.items()} for e in (st.get("history") or [])[-60:]],
            "view": st.get("view") or {}, "live_error": _no_folders(st.get("live_error")),
            "model": _model(st.get("model")), "live": st.get("live") or {}, "live_paused": bool(st.get("live_paused")), "old": "history" not in st}


class Library:
    """The history of every model (history.py), read from disk again only where something changed."""

    def __init__(self):
        self.items, self.stamps, self.bad = {}, {}, {}  # bad: records that cannot be read -> (stamp, when to try again)
        self.where = {}  # blob -> a model whose 3D copy has it
        p = _load(PREFS, {})
        self.seen, self.dismissed = (dict(p.get(k) or {}) if isinstance(p.get(k), dict) else {} for k in ("seen", "dismissed"))
        self.imported = self.more = False
        self.lock, self.full_at, self.kept_at, self.unkept = threading.Lock(), 0.0, 0.0, False
        with contextlib.suppress(Exception):  # no index, or a damaged one: everything is read again
            i = _load(INDEX, {})
            if i["v"] == history.INDEX:
                self.items = {m: x for m, (_, x) in i["models"].items() if x and x["id"] == m and x["last"] and x["mseq"] >= 0 and isinstance(x["agents"], list)}
                self.stamps = {m: t for m, (t, x) in i["models"].items() if not x or m in self.items}
        for m, t in list(self.stamps.items()):  # what changed or was deleted meanwhile is not shown as it was
            try:
                same = os.stat(history.folder(STATE, m)).st_mtime_ns == t
            except (OSError, ValueError, TypeError):
                same = False
            if not same:
                self.stamps.pop(m)
                self.items.pop(m, None)

    def keep(self):
        """What was read, for the next start: opening a thousand records takes seconds."""
        with self.lock:
            if self.unkept:
                self.unkept, self.kept_at = False, time.time()
                with contextlib.suppress(OSError):
                    os.makedirs(CACHE, exist_ok=True)
                    _store(INDEX, {"v": history.INDEX, "models": {m: (t, self.items.get(m)) for m, t in self.stamps.items()}})

    def scan(self):
        """True when something changed. New models and those of the last hour every time, the others every 10 s."""
        with self.lock:
            changed = self._scan()
            self.unkept = self.unkept or changed
        if self.unkept and time.time() - self.kept_at > 30:
            self.keep()
        return changed

    def _scan(self):
        if not self.imported:
            self.imported = True
            with contextlib.suppress(Exception):
                history.import_old(STATE, set(_load(os.path.join(STATE, "registry.json"), {})))
        found, changed = set(), False
        with contextlib.suppress(OSError):
            found = {n for n in os.listdir(os.path.join(STATE, "history")) if MODEL_RE.fullmatch(n)}
        now, more, spent = time.time(), False, 0.0
        full = now - self.full_at > 10
        for mid in found:
            if not full and mid in self.stamps and not (mid in self.items and now - self.items[mid]["last"] < 3600):
                continue
            d = history.folder(STATE, mid)
            try:
                stamp = os.stat(d).st_mtime_ns
            except OSError:
                continue
            if self.stamps.get(mid) == stamp or mid in self.bad and self.bad[mid][0] == stamp and now < self.bad[mid][1]:
                continue
            if spent > 0.5:  # many at once (the first start): the page shows them as they come
                more = True
                break
            t0, x, gone = time.perf_counter(), None, any(os.path.exists(os.path.join(d, f)) for f in ("removed", "is"))
            with contextlib.suppress(Exception):  # damaged: one record must not hide the others
                x = None if gone else self._read(mid, d)
            spent += time.perf_counter() - t0
            if not x and not gone:  # or its first record is being written
                self.bad[mid] = stamp, now + 60
                continue
            self.bad.pop(mid, None)
            self.stamps[mid], changed = stamp, True
            if x:
                self.items[mid] = x
            else:
                self.items.pop(mid, None)
        for mid in [m for m in self.stamps if m not in found]:
            self.stamps.pop(mid)
            changed = self.items.pop(mid, None) is not None or changed
        self.more = more
        if full and not more:
            self.full_at = now
        return changed

    @staticmethod
    def _read(mid, d):
        x = history.merged(history.whole(STATE, mid), history.load(os.path.join(d, "old.json")))
        if x:
            x.pop("events", None)
            z = os.path.join(d, "model.zip")
            x["mseq"] = os.stat(z).st_mtime_ns // 1000000 if os.path.exists(z) else 0
            number = lambda k, need=False: isinstance(x.get(k), (int, float)) and math.isfinite(x[k]) or not need and x.get(k) is None
            if not (x["id"] == mid and number("last", True) and all(map(number, ("first", "s", "n", "since", "objects", "tris"))) and isinstance(x.get("title"), (str, type(None)))
                    and all(isinstance(v, str) for k in ("labels", "files") for v in x[k]) and all(isinstance(a["name"], str) for a in x["agents"])
                    and isinstance(x.get("picture") or {}, dict)):
                raise ValueError("damaged")
        return x

    def card(self, x, job=None):
        return {"id": x["id"], "title": _no_folders(x.get("title")), "first": x.get("first"), "last": x["last"], "s": x.get("s"), "since": x.get("since"), "n": x.get("n"),
                "agents": [a["name"] for a in x["agents"][:3]], "more": max(0, len(x["agents"]) - 3), "objects": x.get("objects"), "tris": x.get("tris"),
                "end": x.get("end"), "mseq": x["mseq"], "photo": bool(x.get("picture")), "old": bool(x.get("old")), "job": job,
                "new": not (x.get("old") and x.get("s") is None) and (self.seen.get(x["id"]) or 0) < x["last"] and time.time() - x["last"] < WEEK}

    def recent(self, busy, still=()):
        """Those the user did not see yet never lose their place to others. still: models whose Blender is open. Released a moment
        ago, their record does not say so yet."""
        now = time.time()
        out = [c for c in (self.card(x) for x in list(self.items.values()) if x["id"] not in busy and x.get("s") is not None)
               if (self.dismissed.get(c["id"]) or 0) < c["last"] and now - c["last"] < (WEEK if c["new"] else 86400)]
        for c in out:
            if not c["end"] and c["id"] in still:
                c["end"] = "released"
        out.sort(key=lambda c: -c["last"])
        return sorted([c for c in out if c["new"]][:UNSEEN] + [c for c in out if not c["new"]][:RECENT], key=lambda c: -c["last"])

    def page(self, q, before, limit, busy):
        """Newest work first. before: (last, id) of the last card the page has."""
        words = _plain(q).split()
        hit = [x for x in list(self.items.values()) if not words or all(w in _plain(" ".join(
            [x.get("title") or "", *x.get("labels", ()), *x.get("files", ()), *(a["name"] for a in x["agents"])])) for w in words)]
        hit.sort(key=lambda x: (-x["last"], x["id"]))
        rest = [x for x in hit if (-x["last"], x["id"]) > (-before[0], before[1])] if before else hit
        return {"items": [self.card(x, busy.get(x["id"])) for x in rest[:limit]], "total": len(hit), "all": len(self.items), "more": len(rest) > limit}

    @staticmethod
    def events(mid):
        """What was done to a model, in every Blender that had it."""
        x = history.merged(history.whole(STATE, mid), history.load(os.path.join(history.folder(STATE, mid), "old.json"))) or {}
        return [{k: _no_folders(v) for k, v in e.items()} for e in x.get("events") or ()]

    def saved(self, mid):
        """A model of the history in the shape of a live job, for the same page."""
        x = self.items.get(mid)
        if not x:
            return None
        return dict(self.card(x), state="closed", saved=True, labels=[], file=next(iter(x.get("files") or ()), None), history=self.events(mid),
            live={"tris": x.get("tris")}, view={}, sheet=(x.get("picture") or {}).get("at"),
            agents=[{k: _no_folders(v) for k, v in a.items()} for a in x["agents"]])

    def manifest(self, mid):
        x = self.items.get(mid)
        m = history.read_manifest(STATE, mid) if x and x["mseq"] else None
        if m:
            if len(self.where) > 100000:
                self.where.clear()
            self.where.update(dict.fromkeys(Bench._refs(m), mid))
            m["mseq"] = x["mseq"]
        return m

    def picture(self, mid):
        p = ((self.items.get(mid) or {}).get("picture") or {}).get("file")
        # not realpath: in a client from the Microsoft Store a folder keeps its public path while the file in it
        # resolves to the client's private one, and the two never match
        base = os.path.abspath(os.path.join(STATE, "renders"))
        f = os.path.abspath(os.path.join(base, str(p))) if p else ""
        return f if f.startswith(base + os.sep) and f.lower().endswith(".png") else None

    def _since(self, marks, ids):
        """Models -> the moment of the click: the record of one that was just released is still being written."""
        now = time.time()
        return {m: t for m, t in {**marks, **{m: max(now, self.items[m]["last"]) for m in ids if m in self.items}}.items() if now - t < WEEK + 86400}

    def look(self, ids):
        self.seen = self._since(self.seen, ids)
        _prefs(seen=self.seen)

    def dismiss(self, mid):
        self.dismissed = self._since(self.dismissed, [mid])
        _prefs(dismissed=self.dismissed)
        self.look([mid])


def _plain(text):
    return "".join(c for c in unicodedata.normalize("NFD", str(text).lower().replace("_", " ")) if not unicodedata.combining(c))


class Bench:
    """Every Blender that is open, and the history. `rev` grows on every visible change."""

    def __init__(self):
        self.cv = threading.Condition()
        self.rev = 1
        self.jobs = {}      # jid -> {"pub", "mseq", "manifest", "state", "sheet"}
        self.reg = {}       # jid -> registry entry (secret inside: never leaves)
        self.want = {}      # jid -> (level, until)
        self.watchers = {}  # jid -> thread
        self.links = {}
        self.marks = {}     # jid -> (epoch, seq) of the last model received
        self.pruned_at = time.time()
        self.client_at = 0.0
        self.visible_until = 0.0
        self.had_client = False
        self.bye_at = self.over_until = 0.0
        self.stopping = False
        self.lib = Library()
        self.scanned = 0.0
        os.makedirs(os.path.join(CACHE, "blobs"), exist_ok=True)
        shutil.rmtree(os.path.join(CACHE, "jobs"), ignore_errors=True)  # an older app kept its own list there
        self._prune()

    def _prune(self):
        """Disk: versions no live model shows any more go when they are old or the cache is over its size."""
        self.pruned_at = time.time()
        used, blobs = set(), []
        for j in list(self.jobs.values()):
            used |= self._refs(j.get("manifest"))
        for p in glob.glob(os.path.join(CACHE, "blobs", "*", "*")):
            with contextlib.suppress(OSError):
                blobs.append((os.path.getatime(p), os.path.getsize(p), p))
        total = sum(b[1] for b in blobs)
        for at, size, p in sorted(blobs):  # oldest first, never what a kept job shows
            age = time.time() - at
            if os.path.basename(p) in used or age < 60 or not (age > 3 * 86400 or total > CACHE_MB * 2 ** 20):
                continue
            with contextlib.suppress(OSError):
                os.remove(p)
                total -= size

    @staticmethod
    def _refs(manifest):
        out = set()

        def walk(v):
            if isinstance(v, dict):
                if isinstance(v.get("tex"), str):
                    out.add(v["tex"])
                for x in v.values():
                    walk(x)
        for n in (manifest or {}).get("nodes") or []:
            if n.get("g"):
                out.add(n["g"])
        walk((manifest or {}).get("mats") or {})
        return out

    def bump(self):
        with self.cv:
            self.rev += 1
            self.cv.notify_all()

    # ---- status of every worker, once a second while a page is open
    def poll(self):
        reg = _load(os.path.join(STATE, "registry.json"), {})
        alive, changed = set(), False
        for name, w in list(reg.items()):
            if not w.get("pid"):
                continue
            jid = f"{name}@{int(w.get('started', 0) * 1000)}"
            alive.add(jid)
            self.reg[jid] = w
            try:
                link = self.links.get(jid)
                if link is None:
                    link = self.links[jid] = Link(w["port"], w["secret"], 4)
                st = link.ask(cmd="status", app=True)
                if st.get("name") != name:
                    raise ConnectionError("another worker answers there")
                pub, state = _public(name, st), "on"
            except (OSError, ValueError, RuntimeError):
                old = self.links.pop(jid, None)
                if old:
                    old.close()
                old_j = self.jobs.get(jid)
                if old_j is None:
                    continue
                misses = old_j["misses"] = old_j.get("misses", 0) + 1
                if misses < 3:
                    continue
                pub, state = old_j["pub"], "closed"
            j = self.jobs.setdefault(jid, {"pub": None, "manifest": None, "mseq": 0, "state": None, "sheet": None,
                                           "born": w.get("started")})
            if state == "on":
                j["misses"], j["end"] = 0, None
                j["pub_full"] = pub
                j["label"] = next((p["label"] for p in pub["labels"] if p["label"]), None) or j.get("label") or (pub["ended"] or {}).get("label")
                mid = (pub["model"] or {}).get("id")
                if mid != j.get("of"):
                    j["of"], j["earlier"], j["since"] = mid, [], ((pub["model"] or {}).get("work") or {}).get("since") or 0
                    j["sheet"] = None if "picture" in st else j["sheet"]  # the photo of the model before
                    with contextlib.suppress(Exception):  # a damaged record: the work in this Blender still shows
                        j["earlier"] = [e for e in self.lib.events(mid) if isinstance(e.get("at"), (int, float))] if mid else []
                pic = st.get("picture")
                if pic and str(pic.get("file", "")).lower().endswith(".png") and pic != j["sheet"]:
                    j["sheet"], changed = {"at": pic["at"], "file": pic["file"]}, True
                elif "picture" in st and not pic:
                    j["sheet"] = None  # another model since then
                sheet_ev = None if "picture" in st else next((e["at"] for e in reversed(pub["history"]) if e["cmd"] in ("turntable", "screenshot")), None)
                if "picture" not in st and (sheet_ev != j.get("sheet_ev") or j.get("sheet") is None):
                    j["sheet_ev"] = sheet_ev
                    j["look_until"] = time.time() + 900  # the picture arrives a little after the event
                if j.get("look_until", 0) > time.time() and (pub["rendering"] or time.time() - (sheet_ev or 0) < 30):
                    new = self._sheet(name, w.get("started", 0))
                    if new and new != j["sheet"]:
                        j["sheet"], changed = new, True
            if pub != j["pub"] or state != j["state"]:
                if state == "closed" and j["state"] != "closed":
                    j["end"] = time.time()
                j["pub"], j["state"], changed = pub, state, True
        for jid in [k for k in self.jobs if k not in alive]:  # the Blender process is gone: from now on its model is in the history
            self.jobs.pop(jid)
            self.reg.pop(jid, None)
            link = self.links.pop(jid, None)
            if link:
                link.close()
            changed = True
        if time.time() - self.scanned > 2 or changed or self.lib.more:
            self.scanned = time.time()
            changed = self.lib.scan() or changed
        if changed:
            self.bump()

    @staticmethod
    def _sheet(name, since):
        best = None
        with contextlib.suppress(OSError):
            for e in os.scandir(os.path.join(STATE, "renders", name)):
                if e.name.endswith("_sheet.png"):
                    m = e.stat().st_mtime
                    if m >= since and (best is None or m > best["at"]):
                        best = {"at": round(m, 2), "file": e.path}
        return best

    # ---- the live model of the jobs the page is showing
    def set_want(self, watch):
        until = time.time() + 40
        with self.cv:
            for jid, level in watch.items():
                self.want[jid] = (level, until)
            for jid in [k for k in self.want if k not in watch]:
                self.want.pop(jid)
        for jid in watch:
            t = self.watchers.get(jid)
            if (t is None or not t.is_alive()) and jid in self.reg and self.jobs.get(jid, {}).get("state") == "on" \
                    and not self.jobs[jid]["pub"]["old"]:
                t = self.watchers[jid] = threading.Thread(target=self._watch, args=(jid,), daemon=True)
                t.start()

    def _wanted(self, jid):
        w = self.want.get(jid)
        return w[0] if w and w[1] > time.time() and jid in self.reg else None

    def _watch(self, jid):
        w = self.reg.get(jid)
        epoch, since = self.marks.get(jid) or (None, 0)
        fresh, link, lost, have = epoch is None, None, 0, []
        try:
            while w:
                level = self._wanted(jid)
                if not level:
                    return
                if link is None:
                    link = Link(w["port"], w["secret"], 60)
                r = link.ask(cmd="live_watch", level=level, epoch=epoch, since=since, wait=8, fresh=fresh, have=have)
                fresh, have = False, []
                m = r.get("manifest")
                if not m:
                    continue
                epoch, since = r["epoch"], r["seq"]
                whole = True
                for bid in self._refs(m):
                    if not BLOB_RE.fullmatch(bid):
                        continue
                    if os.path.exists(_blob_path(bid)):
                        have.append(bid)  # the worker need not keep it for us
                        continue
                    data = link.ask(cmd="live_blob", blob=bid)
                    if data is None:
                        whole = False
                        break
                    os.makedirs(os.path.dirname(_blob_path(bid)), exist_ok=True)
                    _store(_blob_path(bid), data)
                if not whole:  # a newer model replaced it meanwhile: take that one; twice in a row: ask for everything again
                    lost += 1
                    since, fresh = 0, lost > 1
                    time.sleep(0.2)
                    continue
                lost = 0
                self.marks[jid] = (epoch, since)
                j = self.jobs[jid]
                j["manifest"], j["mseq"] = m, j["mseq"] + 1
                self.bump()
                time.sleep(0.15 if level == "full" else 1.0)
        except (OSError, ValueError, RuntimeError, KeyError):
            time.sleep(1.0)
        finally:
            if link:
                link.close()

    def still(self):
        return {j["pub"]["model"]["id"] for j in list(self.jobs.values()) if j["pub"] and j["pub"]["model"] and j["state"] == "on"}

    def busy(self):
        """model id -> the job that works on it now."""
        return {j["pub"]["model"]["id"]: jid for jid, j in list(self.jobs.items())
                if j["pub"] and j["pub"]["model"] and j["state"] == "on" and (j["pub"]["labels"] or j["pub"]["busy"])}

    def view(self):
        out = []
        for jid, j in list(self.jobs.items()):
            if not j["pub"]:
                continue
            own = [e for e in j["pub"]["history"] if e["at"] >= j.get("since", 0)]  # not what this Blender did to another model; and, of a model that was opened again, what was done to it before
            here = {e["at"] for e in own}
            before = [e for e in j.get("earlier") or () if e["at"] not in here]
            photo = j["sheet"] or (self.lib.items.get(j.get("of")) or {}).get("picture") or {}
            out.append(dict(j["pub"], id=jid, state=j["state"], mseq=j["mseq"], born=j.get("born"), end=j.get("end"),
                            label=j.get("label"), sheet=photo.get("at"), history=sorted(before + own, key=lambda e: e["at"])[-60:]))
        out.sort(key=lambda j: j["born"] or 0)
        return out

    def loop(self, stop):
        t0 = last = time.time()
        while True:
            now = time.time()
            if now - last > 10:  # the PC slept: the page gets its time to answer again
                self.client_at, t0 = self.client_at + (now - last), t0 + (now - last)
            last = now
            if now - self.pruned_at > 180:
                with contextlib.suppress(Exception):
                    self._prune()
            if self.had_client and now - self.client_at > 40 or not self.had_client and now - t0 > 120:
                self.stopping = True
                _write_prefs()
                self.lib.keep()
                stop()
                return
            _write_prefs()
            if now < self.visible_until:
                with contextlib.suppress(Exception):
                    self.poll()
                time.sleep(1.0)
            else:
                time.sleep(0.5)


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BlenderHub"
    sys_version = ""
    bench = token = port = None
    boot = secrets.token_hex(4)  # the page notices when another server took over

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _allowed(self, api):
        me = f"127.0.0.1:{self.port}"
        if self.headers.get("Host") != me:  # another name pointing here (DNS rebinding)
            return False
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{me}":
            return False
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            # only the empty page may be opened from elsewhere (open_window, a Mac without the app); all that it shows needs the key
            if api or self.headers.get("Sec-Fetch-Mode") != "navigate" or self.headers.get("Sec-Fetch-Dest") != "document":
                return False
        if api:
            got = self.headers.get("Authorization") or ""
            return secrets.compare_digest(got.encode(), f"Bearer {self.token}".encode())
        return True

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        api = path.startswith("/api/")
        if not self._allowed(api):
            return self._send(403, {"error": "forbidden"})
        if not api:
            return self._static(path)
        parts = path.split("/")[2:]
        b = self.bench
        if parts == ["ping"]:
            if self.path.endswith("?open=1"):  # a window is about to open on this server: stay
                if b.stopping:
                    return self._send(503, {"error": "closing"})
                b.client_at, b.bye_at, b.over_until = time.time(), 0.0, 0.0
            return self._send(200, {"app": "blender-hub", "version": VERSION, "client": time.time() - b.client_at < 15})
        if len(parts) == 2 and parts[0] == "blob" and BLOB_RE.fullmatch(parts[1]):
            try:
                with open(_blob_path(parts[1]), "rb") as f:
                    data = f.read()
            except OSError:
                mid = b.lib.where.get(parts[1])
                data = history.read_blob(STATE, mid, parts[1]) if mid else None
                if data is None:
                    return self._send(404, {"error": "gone"})
            return self._send(200, data, "application/octet-stream")  # never cached: the browser needs up to 0.4 s to put one on its disk, this server 3 ms to read it again
        if len(parts) == 2 and parts[0] in ("manifest", "sheet", "saved") and MODEL_RE.fullmatch(parts[1]):
            if parts[0] == "sheet":
                with contextlib.suppress(OSError, TypeError):
                    with open(b.lib.picture(parts[1]), "rb") as f:
                        return self._send(200, f.read(), "image/png")
            else:
                d = b.lib.manifest(parts[1]) if parts[0] == "manifest" else b.lib.saved(parts[1])
                if d:
                    return self._send(200, dict(d, job=b.busy().get(parts[1])) if parts[0] == "saved" else d)
        elif len(parts) == 2 and parts[0] in ("manifest", "sheet") and JOB_RE.fullmatch(parts[1]):
            j = b.jobs.get(parts[1])
            if j and parts[0] == "manifest" and j["manifest"]:
                return self._send(200, dict(j["manifest"], mseq=j["mseq"]))
            if j and parts[0] == "sheet":
                with contextlib.suppress(OSError, TypeError):
                    with open(j["sheet"]["file"] if j["sheet"] else b.lib.picture(j.get("of")), "rb") as f:
                        return self._send(200, f.read(), "image/png")
        return self._send(404, {"error": "not found"})

    do_HEAD = do_GET

    def _static(self, path):
        name = "index.html" if path == "/" else path.lstrip("/")
        if not re.fullmatch(r"[a-z0-9_]+\.(html|js|css|svg|png|ico)", name):
            return self._send(404, {"error": "not found"})
        try:
            with open(os.path.join(STATIC, name), "rb") as f:
                return self._send(200, f.read(), MIME[os.path.splitext(name)[1]], "no-cache")
        except OSError:
            return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._allowed(True):
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 65536:
                raise ValueError
            req = json.loads(self.rfile.read(n) or b"{}")
            assert isinstance(req, dict)
            since, wait = int(req.get("since") or 0), float(req.get("wait") or 0)
        except (ValueError, TypeError, OverflowError, AssertionError):
            self.close_connection = True
            return self._send(400, {"error": "bad request"})
        b = self.bench
        if self.path == "/api/state":
            now = time.time()
            if now < b.over_until:
                return self._send(503, {"error": "closed"})
            first = not b.had_client or b.bye_at or now - b.client_at > 30  # after a bye: it was a reload
            b.bye_at = 0.0
            b.client_at, b.had_client = now, True
            if first:
                _prefs(closed_at=0)
            if req.get("visible"):
                b.visible_until = now + 30
                watch = req.get("watch") if isinstance(req.get("watch"), dict) else {}
                b.set_want({k: ("full" if v == "full" else "thumb") for k, v in list(watch.items())[:40] if JOB_RE.fullmatch(str(k))})
            else:
                b.visible_until = 0
                b.set_want({})
            with b.cv:
                b.cv.wait_for(lambda: b.rev != since, timeout=min(max(wait, 0), 20))
                rev = b.rev
            if not b.bye_at:  # not the last request of a page that was closed meanwhile
                b.client_at = time.time()
            out = {"rev": rev, "now": time.time(), "version": VERSION, "boot": self.boot, "jobs": None}
            if rev != since:
                out.update(jobs=b.view(), recent=b.lib.recent(b.busy(), b.still()), total=len(b.lib.items))
            return self._send(200, out)
        if self.path == "/api/history":
            try:
                q, at, limit = str(req.get("q") or "")[:80], req.get("before"), int(req.get("limit") or 48)
                if at is not None:
                    at = float(at[0]), str(at[1])
                    if not MODEL_RE.fullmatch(at[1]) or at[0] != at[0]:
                        raise ValueError
                if not 1 <= limit <= 60:
                    raise ValueError
            except (ValueError, TypeError, IndexError, KeyError, OverflowError):
                return self._send(400, {"error": "bad request"})
            return self._send(200, b.lib.page(q, at, limit, b.busy()))
        if self.path == "/api/seen" and req.get("all") is True:
            b.lib.look(list(b.lib.items))
            b.bump()
            return self._send(200, {})
        if self.path in ("/api/seen", "/api/forget", "/api/delete"):
            mid = str(req.get("id"))
            if not MODEL_RE.fullmatch(mid) or mid not in b.lib.items:
                return self._send(404, {"error": "not found"})
            if self.path == "/api/seen":
                b.lib.look([mid])
            elif self.path == "/api/forget":  # off "Recent"; it stays in the history
                b.lib.dismiss(mid)
            else:
                if any(j["pub"] and (j["pub"]["model"] or {}).get("id") == mid and j["state"] == "on" for j in list(b.jobs.values())):
                    return self._send(409, {"error": "its Blender is open"})
                with contextlib.suppress(OSError):
                    history.delete(STATE, mid)
                    with b.lib.lock:
                        b.lib.items.pop(mid, None)
                        b.lib.stamps.pop(mid, None)
                        b.lib.unkept = True
            b.bump()
            return self._send(200, {})
        if self.path == "/api/bye":
            b.bye_at = time.time()
            b.over_until = time.time() + 5 if req.get("end") else 0.0  # the program is ending: a last request of its page is no return
            b.client_at = time.time() - 25  # a reload comes back within seconds
            b.visible_until = 0
            b.set_want({})
            _prefs(closed_at=time.time())
            return self._send(200, {})
        return self._send(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not hub_system.WINDOWS  # on Windows it would let two servers listen at one port
    request_queue_size = 64  # the page asks for many pieces at once: a full queue would make the browser wait and try again

    def handle_error(self, *a):  # a page that navigates away mid-answer is not an error
        pass


# ---------------------------------------------------------------- window
def _running(stay=False):
    """{port, token} of a live server for this state folder, or None. stay: and ask it not to close now."""
    import urllib.request
    a = _load(APP_FILE, {})
    if not a.get("port"):
        return None
    try:
        q = urllib.request.Request(f"http://127.0.0.1:{a['port']}/api/ping{'?open=1' if stay else ''}", headers={"Authorization": f"Bearer {a['token']}"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=2) as r:
            d = json.loads(r.read())
        return dict(a, client=d.get("client")) if d.get("app") == "blender-hub" else None
    except Exception:
        return None


def _command(pid):
    """The command line of another process of this user, or ''."""
    return hub_system.command_line(pid)


def _bundle():
    """Blender Hub.app, the window of the app on a Mac (built by install.py), or None."""
    b = _load(os.path.join(HERE, "launcher.json"), {}).get("bundle")
    return b if hub_system.MAC and b and os.path.isdir(b) else None


def _mac_app():
    """The process of Blender Hub.app: macOS keeps it to one, with one window."""
    b = _bundle()
    return hub_system.programs_in(os.path.join(b, "Contents", "MacOS")) if b else []


def _app_windows():
    """The windows open_window() made for this state folder: another installation has its own, with the same title. Known by
    the profile or the key in the address: a hub under a Microsoft Store app calls the same folder by another path."""
    if hub_system.MAC:
        return _mac_app()
    u = ctypes.windll.user32
    path, key = os.path.join(STATE, "app-window").lower(), _load(PREFS, {}).get("token")
    found = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def each(h, _):
        cls, txt = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(256)
        u.GetClassNameW(ctypes.c_void_p(h), cls, 64)
        u.GetWindowTextW(ctypes.c_void_p(h), txt, 256)
        if cls.value.startswith("Chrome_WidgetWin") and txt.value.endswith(TITLE) and u.IsWindowVisible(ctypes.c_void_p(h)):
            pid = ctypes.c_ulong()
            u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(pid))
            line = _command(pid.value)
            if path in line.lower() or key and key in line:
                found.append(h)
        return True
    u.EnumWindows(proto(each), None)
    return found


def close_windows():
    """The app is being uninstalled. Two copies of the hub can share a state folder: the window is of the one that serves it."""
    line = _command(_load(APP_FILE, {}).get("pid") or 0).lower()
    if "server.py" in line and os.path.abspath(__file__).lower() not in (line if hub_system.MAC else line.replace("/", "\\")):
        return
    if hub_system.MAC:
        for pid in _mac_app():
            hub_system.end(pid)
        return
    for h in _app_windows():
        ctypes.windll.user32.PostMessageW(ctypes.c_void_p(h), 0x10, None, None)  # WM_CLOSE


def _focus_window():
    """Brings an open app window to the front. True if there was one."""
    if hub_system.MAC:
        return bool(_mac_app()) and _open_mac(_bundle())
    u = ctypes.windll.user32
    found = _app_windows()
    for h in found[:1]:
        if u.IsIconic(ctypes.c_void_p(h)):
            u.ShowWindow(ctypes.c_void_p(h), 9)
        u.SetForegroundWindow(ctypes.c_void_p(h))
    return bool(found)


def _keep_focus(prev, seconds=8.0):
    """Edge activates its new window whatever it is told. When an agent (not the user) opened the app, the window the
    user was typing in gets the keyboard back right away and the app stays behind it."""
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetForegroundWindow.restype = ctypes.c_void_p
    t0, back = time.time(), 0
    while time.time() - t0 < seconds and back < 3:
        cur = u.GetForegroundWindow()
        if cur and cur != prev and cur in _app_windows():
            me, his = k.GetCurrentThreadId(), u.GetWindowThreadProcessId(ctypes.c_void_p(cur), None)
            u.AttachThreadInput(me, his, True)
            u.SetForegroundWindow(ctypes.c_void_p(prev))
            u.AttachThreadInput(me, his, False)
            back += 1
        time.sleep(0.01)


def _edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        p = os.path.join(base or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if base and os.path.isfile(p):
            return p
    return shutil.which("msedge")


def _open_mac(what, quiet=False):
    """quiet: "open -g" leaves the keyboard where it is."""
    return subprocess.run(["/usr/bin/open", *(["-g"] if quiet else []), what], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def open_window(port, token, quiet):
    url = f"http://127.0.0.1:{port}/#{token}"
    if hub_system.MAC:  # Blender Hub.app asks for the address itself (--address); without it, the browser shows the same page
        if not (_bundle() and _open_mac(_bundle(), quiet)):
            page = os.path.join(STATE, "app-open.html")  # not the address itself: every account of a Mac can read command lines, and it has the key
            with contextlib.suppress(OSError):
                os.remove(page)
            with open(os.open(page, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
                f.write(f"<!doctype html><title>{TITLE}</title><script>location.replace({json.dumps(url)})</script>")
            _open_mac(page, quiet)
        return
    exe = _edge()
    if not exe:  # no Edge: the default browser shows the same page
        os.startfile(url)
        return
    if quiet:
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = ctypes.c_void_p
        prev = u.GetForegroundWindow()
        if prev:
            threading.Thread(target=_keep_focus, args=(prev,), daemon=True).start()
    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={os.path.join(STATE, 'app-window')}", "--no-first-run",
                      "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
                      "--disable-component-update", "--window-size=1440,900"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _show(bench, quiet):
    if _app_windows():  # a window that lost its server: it reconnects within seconds
        for _ in range(80):
            if bench.had_client:
                if not quiet:
                    _focus_window()
                return
            time.sleep(0.1)
    open_window(Handler.port, Handler.token, quiet)


def serve(window, quiet=False):
    bench = Bench()
    base = int(os.environ.get("BLENDER_HUB_PORT_BASE", "9881")) + 221
    prefs, srv = _load(PREFS, {}), None
    for port in sorted(range(base, base + 12), key=lambda p: p != prefs.get("port")):
        try:
            srv = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        raise RuntimeError("no free port for the app")
    Handler.bench, Handler.port, Handler.token = bench, srv.server_address[1], secrets.token_urlsafe(24)
    if Handler.port == prefs.get("port") and len(str(prefs.get("token") or "")) >= 32:
        Handler.token = prefs["token"]  # same address and key: a window that outlived its server works again
    _store(PREFS, dict(prefs, port=Handler.port, token=Handler.token))
    _store(APP_FILE, {"port": Handler.port, "token": Handler.token, "pid": os.getpid()})
    if "--serve" in sys.argv:
        bench.had_client, bench.client_at = True, time.time() + 600  # tests: stay up without a page for a while
        if sys.stdout:
            print(f"http://127.0.0.1:{Handler.port}/#{Handler.token}", flush=True)
    threading.Thread(target=bench.loop, args=(lambda: threading.Thread(target=srv.shutdown, daemon=True).start(),), daemon=True).start()
    if window:
        threading.Thread(target=_show, args=(bench, quiet), daemon=True).start()
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()
        if _load(APP_FILE, {}).get("pid") == os.getpid():
            with contextlib.suppress(OSError):
                os.remove(APP_FILE)


def address():
    """The address of the page, for Blender Hub.app. The server is started when there is none and goes on by itself."""
    run = _running(stay=True)
    if not run:
        hub_system.leave([hub_system.quiet_python(), os.path.abspath(__file__), "--behind", "--state", STATE])
        t0 = time.time()
        while not run and time.time() - t0 < 20:
            time.sleep(0.1)
            run = _running(stay=True)
    if not run:
        raise RuntimeError(f"the server did not start: see app.log in {STATE}")
    print(f"http://127.0.0.1:{run['port']}/#{run['token']}", flush=True)


def bye():
    """Blender Hub.app was closed by the user: its page cannot be trusted to say so when the program ends."""
    import urllib.request
    a = _load(APP_FILE, {})
    if a.get("port"):
        q = urllib.request.Request(f"http://127.0.0.1:{a['port']}/api/bye", data=b'{"end": true}', headers={"Authorization": f"Bearer {a['token']}", "Content-Type": "application/json"})
        with contextlib.suppress(OSError):
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=2).close()


def main():
    if "--close" in sys.argv:
        return close_windows()
    if "--bye" in sys.argv:
        return bye()
    if "--address" in sys.argv:
        return address()
    if "--serve" in sys.argv:
        return serve(window=False)
    auto = "--auto" in sys.argv
    if auto and time.time() - (_load(PREFS, {}).get("closed_at") or 0) < QUIET_AFTER_CLOSE_S:
        return
    behind = "--behind" in sys.argv  # the window that asked for the address is there already
    lock = open(os.path.join(STATE, "app.lock"), "a+")  # two starts at the same moment: one server
    for _ in range(100):
        try:
            hub_system.lock(lock)
            break
        except OSError:
            time.sleep(0.1)
            run = _running(stay=not auto)
            if run:
                if not auto and not behind and not _focus_window():
                    open_window(run["port"], run["token"], False)
                return
    else:
        return
    serve(window=not behind, quiet=auto)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        with contextlib.suppress(Exception):
            with open(os.path.join(STATE, "app.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(e).__name__}: {e}\n")
        raise
