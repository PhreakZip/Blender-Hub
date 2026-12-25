"""What the hub remembers of every model ever made: when, by whom, how long it took, how many reviews, and its last shape.

Standard library only. worker.py writes (one file per Blender process, so nothing is ever locked), the Blender Hub app reads.

    <state>/history/<model id>/<start ms>-<pid>.json   one session: only its process writes it
                               model.zip               the last 3D model: manifest.json + its blobs
                               old.json                found in the autosaves of a hub older than 0.15
                               removed                 the user deleted it from the history
    <state>/history/_labels/<label hash>/<model id>    which models had this label
"""
import contextlib
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import zipfile

PAUSE_S = 300            # an agent thinks between commands; after this long nobody is working
MAX_ZIP = 32 << 20       # a model larger than this keeps its record and photo only
MAX_ALL = 2 << 30        # all 3D copies together: the oldest go first, the records stay
EVENTS = 60
INDEX = 1                # goes up when merged() changes: the app reads every record again
ID_RE = re.compile(r"m_[0-9a-f]{20}")
ARCHIVE_RE = re.compile(r"-\d{8}-\d{6}.*$")
GENERIC = set("test teste tests testing prop props model models modelo modelos asset assets review reviewer revisao revisor work trabalho job "
              "task tarefa build fix fixes blender scene cena object objeto item new novo unnamed agent agente main tmp temp demo".split())
DEFAULTS = {"cube", "sphere", "icosphere", "cylinder", "cone", "torus", "plane", "circle", "grid", "suzanne", "monkey", "empty", "light", "sun", "point",
            "spot", "area", "camera", "curve", "beziercurve", "text", "mesh", "object", "armature", "cubo", "esfera", "cilindro", "plano"}
_REVIEW = re.compile(r"\b(?:r|rev|review|revision|revis[aã]o|round|rodada)\W{0,2}(\d{1,3})\b|\b(?:review|revision|revis[aã]o)\b", re.I)


# ---------------------------------------------------------------- names
def work_name(label):
    """A label without its review number: "Castle r2", "castle (review 3)" and "castle" are the same work; "castle v2" is not."""
    return " ".join(re.findall(r"\w+", _REVIEW.sub(" ", str(label or "").lower()).replace("_", " ")))


def review_number(label):
    return max([int(m.group(1)) for m in _REVIEW.finditer(str(label or "")) if m.group(1)] or [0])


def title_of(label):
    """The label as written, without its review number."""
    s = re.sub(r"[\(\[]\s*[\)\]]", " ", _REVIEW.sub(" ", str(label or "")))
    return re.sub(r"\s+", " ", s).strip(" -–—:,;.·|/#")[:80]


def related(a, b):
    """One name is the other, or the other with something added ("castle", "castle final"). A number added is another model."""
    a, b = set(work_name(a).split()), set(work_name(b).split())
    return bool(a and b) and (a <= b or b <= a) and not any(re.fullmatch(r"v?\d+", w) for w in a ^ b)


def is_generic(label):
    words = [w for w in work_name(label).split() if not w.isdigit()]
    return len("".join(words)) < 3 or all(w in GENERIC for w in words)


def own_names(names):
    """Object names that say something: no Cube.001."""
    out = {re.sub(r"\.\d{3,}$", "", str(n)).strip().lower() for n in names or ()}
    return {n for n in out if n and n not in DEFAULTS}


# ---------------------------------------------------------------- files
def store(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "wb") as f:
        f.write(raw)
    _move(tmp, path)


def _move(tmp, path):
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # somebody is reading it
            time.sleep(0.01 * (i + 1))
    with contextlib.suppress(OSError):
        os.remove(tmp)
    raise OSError(f"could not replace {os.path.basename(path)}")


def load(path):
    for i in range(6):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            time.sleep(0.01 * (i + 1))
    return None


def folder(state, mid):
    return os.path.join(state, "history", mid)


def new_id():
    return "m_" + secrets.token_hex(10)


def _label_dir(state, name):
    return os.path.join(state, "history", "_labels", hashlib.blake2b(name.encode(), digest_size=10).hexdigest())


# ---------------------------------------------------------------- time
def union(spans):
    """Moments when somebody worked: two agents at the same time count once."""
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in spans if b >= a):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def length(spans):
    return sum(b - a for a, b in union(spans))


def sessions(state, mid, but=None):
    d, out = folder(state, mid), []
    with contextlib.suppress(OSError):
        for f in os.listdir(d):
            if f.endswith(".json") and f != "old.json" and f != but:
                x = load(os.path.join(d, f))
                if x and x.get("id") == mid:
                    out.append(x)
    return sorted(out, key=lambda x: x.get("first") or 0)


def total(parts):
    """Every session of one model -> seconds. s0: time that the model's own file knows of and no record here has (they are gone,
    or were made on another computer)."""
    return length([s for p in parts for s in p.get("spans") or ()]) + max([p.get("s0") or 0 for p in parts], default=0)


def merged(parts, old=None):
    """One entry of the history out of its sessions."""
    if not parts:
        return dict(old, old=True, s=None, n=None, since=None) if old else None
    new = max(parts, key=lambda p: p.get("last") or 0)
    agents, labels, files, events = [], [], [], []
    for p in sorted(parts, key=lambda p: -(p.get("last") or 0)):
        agents += [a for a in p.get("agents") or () if a["name"] not in {x["name"] for x in agents}]
        labels += [x for x in p.get("labels") or () if x not in labels]
        files += [x for x in p.get("files") or () if x not in files]
        events += p.get("events") or []
    return {"id": new["id"], "title": next((p["title"] for p in parts if p.get("title")), None), "first": parts[0].get("born") or parts[0]["first"],
            "last": new["last"], "s": total(parts), "n": max(p.get("n") or 0 for p in parts), "agents": agents[:12], "labels": labels[:12],
            "files": files[:6], **{k: next((p[k] for p in sorted(parts, key=lambda p: -(p.get("last") or 0)) if p.get(k) is not None), None) for k in ("objects", "tris")},
            "end": (new.get("stopped") or {}).get("why"),
            "picture": max((p["picture"] for p in parts if p.get("picture")), key=lambda x: x["at"], default=None) or (old or {}).get("picture"),
            "events": sorted(events, key=lambda e: e.get("at") or 0)[-EVENTS:], "old": bool(old), "since": parts[0]["first"] if old else None}


# ---------------------------------------------------------------- one Blender process working on a model
class Track:
    """Time, reviews and record of the model in this Blender. `now` is always passed in: the clock can be simulated."""

    def __init__(self, state, worker, pid, now):
        self.state, self.worker, self.pid = state, worker, pid
        self.lock = threading.RLock()
        self.file = f"{int(now * 1000)}-{pid}.json"
        self.id = None
        self.others, self.saved_at, self.dirty, self.fresh = [], 0.0, False, 0
        self.lease_at = self.number = None
        self._clean(now)

    def _clean(self, now):
        self.first, self.born, self.last, self.spans, self.open, self.running = now, None, now, [], False, False
        self.s0, self.n, self.armed, self.stopped, self.changers = 0.0, 0, False, None, []
        self.title, self.labels, self.agents, self.files, self.names, self.events = None, [], {}, [], [], []
        self.objects = self.tris = self.picture = self.forked_from = self.agent = None

    # ---- which model
    def adopt(self, mid, s=0.0, n=0, born=None):
        """This Blender holds the model `mid`, known from before: its time and reviews go on from where they were."""
        with self.lock:
            if mid == self.id:
                return
            self._leave_file(mid)
            self.id, self.fresh = mid, 0
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder(self.state, mid), "removed"))
            self.others = sessions(self.state, mid, self.file)
            self.s0 = max(0.0, float(s or 0) - total(self.others))
            self.n = max([self.n, int(n or 0)] + [p.get("n") or 0 for p in self.others])
            self.born = born or (self.others[0].get("born") or self.others[0]["first"] if self.others else None)
            if self.others:
                p = max(self.others, key=lambda p: p.get("last") or 0)
                self.title = next((x["title"] for x in self.others if x.get("title")), None) or self.title
                self.armed, self.stopped = bool(p.get("armed")) or self.armed, p.get("stopped") if not self.changers else None
                if self.changers and self.armed and p.get("stopped") and p.get("armed"):  # recognized after its first change: that was a return
                    back = p["stopped"]
                    if not (self.agent in (back.get("agents") or ()) and (self.spans or [[self.last]])[0][0] - back["at"] < PAUSE_S):
                        self.n = max([self.n] + [(q.get("n") or 0) + 1 for q in self.others])
                self.changers = sorted(set(self.changers) | set(p.get("changers") or ()))
            self.dirty = True

    def _leave_file(self, new):
        """What this process wrote under a provisional id moves along; a finished model keeps its record."""
        if self.id and self.fresh:
            d = folder(self.state, self.id)
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, self.file))
                shutil.rmtree(d) if not [f for f in os.listdir(d) if f.endswith(".json")] else None
        elif self.id:
            self.save(self.last, force=True)
            keep = self.lease_at, self.last, self.open, self.number
            self._clean(self.last)
            self.lease_at, last, was_open, self.number = keep
            if was_open:
                self.spans, self.open = [[last, last]], True

    def begin_model(self, now):
        """A model nobody saw before."""
        with self.lock:
            self.id, self.others = new_id(), []
            self.fresh = 10  # commands during which it may still turn out to be an old one
            self.dirty = True

    def fork(self, now):
        """From now on this is another model, made from a copy: its clock starts at zero."""
        with self.lock:
            old, was, lease_at, agent = self.id, self.open, self.lease_at, self.agent
            labels = self.labels[-1:]
            self.save(now, force=True)
            self._clean(now)
            self.id, self.others, self.forked_from, self.fresh = new_id(), [], old, 0
            self.labels, self.lease_at, self.agent, self.open = labels, lease_at, agent, was
            self.title = title_of(labels[0]) if labels and not is_generic(labels[0]) else None
            self.spans = [[now, now]] if was else []
            self.dirty = True

    def another(self, label, file):
        """A copy that became another model: its label and its file name agree on a name that is not this model's."""
        stem = os.path.splitext(os.path.basename(file or ""))[0]
        return bool(self.id and self.title and label and stem) and related(label, stem) and not is_generic(label) \
            and not related(self.title, label) and not related(self.title, stem) and not any(related(x, label) for x in self.labels)

    def same_as(self, now):
        """The same work done again in a new Blender (its build script ran again): same label, and mostly the same parts, or
        the same agent within a day. Returns that model's id."""
        mine, best = own_names(self.names), None
        for label in self.labels:
            if is_generic(label):
                continue
            with contextlib.suppress(OSError):
                for mid in os.listdir(_label_dir(self.state, work_name(label))):
                    if mid == self.id or not ID_RE.fullmatch(mid) or os.path.exists(os.path.join(folder(self.state, mid), "removed")):
                        continue
                    ps = sessions(self.state, mid)
                    if not ps:
                        continue
                    p = max(ps, key=lambda p: p.get("last") or 0)
                    both = mine & own_names(p.get("names"))
                    same = len(both) >= 2 and len(both) * 2 >= len(mine)
                    if not same:
                        same = self.agent in {a["name"] for a in p.get("agents") or ()} and now - p["last"] < 86400 and not (mine and own_names(p.get("names")))
                    if same and (best is None or p["last"] > best[0]):
                        best = p["last"], mid
        return best and best[1]

    # ---- time
    def lease(self, now, label=None):
        with self.lock:
            if not self.open:
                self.lease_at = now
            if label:
                self.labels = [x for x in self.labels if x != label][-11:] + [label]
                self.number = review_number(label) or None
                if not self.title and not is_generic(label):
                    self.title = title_of(label)
                self.dirty = True

    def begin(self, now, bridge=False):
        """A command starts. bridge: it ends a job that ran elsewhere all the time (a photo in the render worker)."""
        with self.lock:
            now = max(now, self.last if self.spans else now)
            if self.open:
                if bridge or now - self.last <= PAUSE_S:
                    self.spans[-1][1] = now
                else:
                    self.spans[-1][1] = self.last + PAUSE_S
                    self.spans.append([now, now])
            else:
                start = max(self.lease_at or now, now - PAUSE_S)
                self.spans.append([min(start, now), now])
                self.open = True
            self.last, self.running = now, True

    def end(self, now, agent=None, changed=False, photo=False):
        with self.lock:
            now = max(now, self.last)
            if not self.open:
                return
            self.spans[-1][1] = self.last = now
            self.running, self.dirty = False, True
            back = self.stopped
            if back:
                quick = agent in (back.get("agents") or ()) and self.spans[-1][0] - back["at"] < PAUSE_S
                if self.armed and not quick:
                    self.n, self.armed = self.n + 1, False
                self.stopped = None
            elif photo and self.armed and self.changers and agent and agent not in self.changers:
                self.n, self.armed = self.n + 1, False  # a reviewer looks at it in the same Blender
            if self.number:
                if self.number > self.n:
                    self.n, self.armed = self.number, False
                self.number = None
            if agent:
                self.agent = agent
            if changed:
                self.armed = True
                if agent and agent not in self.changers:
                    self.changers.append(agent)

    def stop(self, now, why=None):
        """Nobody holds the model any more. why: released | expired | closed."""
        with self.lock:
            if self.open:
                self.spans[-1][1] = self.last = max(self.last, min(now, self.last + PAUSE_S))
                self.stopped = {"at": self.last, "agents": [self.agent] if self.agent else [], "why": why}
                self.open, self.running, self.lease_at, self.dirty = False, False, None, True

    def seconds(self):
        with self.lock:
            return total(self.others + [{"s0": self.s0, "spans": self.spans}])

    def work(self, deadline=None):
        """For a running clock: seconds at `at`, going on until `until` at most."""
        with self.lock:
            until = self.last if not self.open else max(deadline or 0, self.last) if self.running else self.last + PAUSE_S
            return {"s": round(self.seconds(), 1), "at": self.last, "until": until}

    # ---- on disk
    def record(self):
        return {"v": 1, "id": self.id, "worker": self.worker, "born": self.born or self.first, "first": self.spans[0][0] if self.spans else self.first,
                "last": self.last, "spans": [[round(a, 1), round(b, 1)] for a, b in self.spans], "s0": round(self.s0, 1), "n": self.n,
                "armed": self.armed, "stopped": self.stopped, "changers": self.changers[:20], "title": self.title, "labels": self.labels,
                "agents": [dict(v, name=k) for k, v in list(self.agents.items())[-20:]], "files": self.files[-6:], "names": self.names[:200],
                "objects": self.objects, "tris": self.tris, "picture": self.picture, "events": self.events[-EVENTS:], "forked_from": self.forked_from}

    def save(self, now, force=False):
        """At most every 5 s, and whenever something ends. Never raises: a full disk must not stop the work."""
        with self.lock:
            if not self.id or not self.spans or not self.dirty or not force and now - self.saved_at < 5:
                return
            self.saved_at = now
            with contextlib.suppress(OSError):
                store(os.path.join(folder(self.state, self.id), self.file), self.record())
                self.dirty = False
                for label in self.labels:
                    if not is_generic(label):
                        d = _label_dir(self.state, work_name(label))
                        p = os.path.join(d, self.id)
                        if not os.path.exists(p):
                            os.makedirs(d, exist_ok=True)
                            open(p, "w").close()


# ---------------------------------------------------------------- the 3D copy
def write_model(state, mid, manifest, ids, blobs):
    """model.zip out of what is new and what the last copy already had. False: too large, or a piece is missing."""
    path = os.path.join(folder(state, mid), "model.zip")
    tmp = f"{path}.{os.getpid()}.tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with (zipfile.ZipFile(path) if any(b not in blobs for b in ids) else contextlib.nullcontext()) as old:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                z.writestr("manifest.json", json.dumps(manifest, separators=(",", ":")))
                for b in sorted(ids):
                    data = blobs[b] if b in blobs else old.read(b)
                    z.writestr(b, data, zipfile.ZIP_STORED if data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"RIFF") else None)
                    if z.fp.tell() > MAX_ZIP:
                        raise ValueError("too large")
        _move(tmp, path)
        return True
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False


def read_manifest(state, mid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return json.loads(z.read("manifest.json"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None


def read_blob(state, mid, bid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return z.read(bid)
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def prune(state, limit=None):
    """Over the limit, the 3D copies of the models that rested longest go. What was cut off while writing goes too."""
    limit, found = MAX_ALL if limit is None else limit, []
    for p in glob.glob(os.path.join(state, "history", "m_*", "*")):
        with contextlib.suppress(OSError):
            st = os.stat(p)
            if p.endswith(".tmp") and time.time() - st.st_mtime > 3600:
                os.remove(p)
            elif p.endswith("model.zip"):
                found.append((st.st_mtime, st.st_size, p))
    left = sum(f[1] for f in found)
    for _, size, p in sorted(found):
        if left <= limit:
            break
        with contextlib.suppress(OSError):
            os.remove(p)
            left -= size


def delete(state, mid):
    """Off the history: record and 3D copy. The .blend files, autosaves and photos stay."""
    d = folder(state, mid)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "removed"), "w").close()  # first: also what cannot be deleted now is gone for the reader
    for f in os.listdir(d):
        if f != "removed":
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, f))


# ---------------------------------------------------------------- models made before there was a history
def old_id(d):
    """Id of the work in an autosave folder without a mark of its own; the same before and after the folder is archived."""
    blends = sorted(f for f in os.listdir(d) if f.endswith(".blend"))
    if not blends:
        return None
    base = ARCHIVE_RE.sub("", os.path.basename(d.rstrip("\\/")))
    return "m_" + hashlib.blake2b(f"{base}/{blends[0]}".encode(), digest_size=10).hexdigest()


def import_old(state, busy=()):
    """What the autosaves of older versions still tell: the date, the agents, a photo. Not the time, and nothing is guessed.
    busy: workers that are open now. Returns how many were added."""
    added = 0
    for d in glob.glob(os.path.join(state, "autosave", "*")):
        with contextlib.suppress(OSError, ValueError):
            name = os.path.basename(d)
            if name in busy or os.path.exists(os.path.join(d, "model.json")):
                continue
            mid = old_id(d)
            if not mid or os.path.isdir(folder(state, mid)):
                continue
            keys = load(os.path.join(d, "keys.json")) or load(os.path.join(state, "keys", name + ".json")) or {}
            agents = sorted(keys["keys"] if isinstance(keys.get("keys"), dict) else keys)
            if not agents:
                continue
            blends = sorted(f for f in os.listdir(d) if f.endswith(".blend"))
            first, last = (os.path.getmtime(os.path.join(d, f)) for f in (blends[0], blends[-1]))
            base, pic = ARCHIVE_RE.sub("", name), None
            with contextlib.suppress(OSError):
                for e in os.scandir(os.path.join(state, "renders", base)):
                    if e.name.endswith("_sheet.png"):
                        at = e.stat().st_mtime
                        if first - 60 <= at <= last + 600 and (pic is None or at > pic["at"]):
                            pic = {"at": round(at, 2), "file": f"{base}/{e.name}"}
            store(os.path.join(folder(state, mid), "old.json"), {
                "id": mid, "title": " + ".join(agents[:3]), "first": None, "last": last, "agents": [{"name": a} for a in agents[:12]],
                "labels": [], "files": [], "objects": None, "tris": None, "picture": pic, "events": []})
            added += 1
    return added
