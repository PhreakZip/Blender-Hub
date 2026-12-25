"""What the hub remembers of every model ever made: when, by whom, how long it took, how many reviews, and its last shape.

Standard library only. worker.py writes (one file per Blender process, so nothing is ever locked), the Blender Hub app reads.

    <state>/history/<model id>/<start ms>-<pid>-<k>.json  one stay of a Blender with it: only its process writes it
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
import zlib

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
# A review number: "review 3", "rev. 3", "revisão 3" anywhere; "r3" and "round 3" only where a name ends (R6, R8 and R15 are not:
# those are rigs, cars and the like, so a capital R counts up to 5, and r15 never).
_A, _Z = r"(?<![^\W_])", r"(?![^\W_])"
_END = r"(?=\s*(?:$|[)\]:,;|/]|[-\u2013\u2014]\s))"
_REVIEW = re.compile(_A + r"(?:(?i:rev|review|revision|revis[aã]o)[\W_]{0,2}(\d{1,3})" + _Z + r"|(?i:review|revision|revis[aã]o)" + _Z +
                     r"|(?i:round|rodada)[\W_]{0,2}(\d{1,3})" + _Z + _END + r"|(?:r(?!15)(\d{1,2})|R([1-5]))" + _Z + _END + ")")


# ---------------------------------------------------------------- names
def clean(text):
    """Half an emoji (a client cut the text) cannot be written to a file."""
    return str(text or "").encode("utf-8", "replace").decode("utf-8")


def _name(label):
    """Without the review number, and without what follows it: "castle r2: new roof" is work on the castle."""
    label = clean(label)
    m = next((m for m in _REVIEW.finditer(label) if re.search(r"\w", label[:m.start()])), None)
    if m and re.match(r"[\s)\]]*[:,;|/\-\u2013\u2014]", label[m.end():]):
        label = label[:m.end()]
    return _REVIEW.sub(" ", label)


def work_name(label):
    """A label without its review number: "Castle r2", "castle (review 3)" and "castle" are the same work; "castle v2" is not."""
    return " ".join(re.findall(r"\w+", _name(label).lower().replace("_", " ")))


def review_number(label):
    return max([int(x) for m in _REVIEW.finditer(clean(label)) for x in m.groups() if x] or [0])


def title_of(label):
    """The label as written, without its review number."""
    s = re.sub(r"[\(\[]\s*[\)\]]", " ", _name(label))
    return re.sub(r"\s+", " ", s).strip(" -–—_:,;.·|/#([")[:80]


def related(a, b):
    """One name is the other, or the other with something added ("castle", "castle final"). A number added is another model."""
    a, b = set(work_name(a).split()), set(work_name(b).split())
    return bool(a and b) and (a <= b or b <= a) and not any(re.fullmatch(r"v?\d+", w) for w in a ^ b)


def versions(a, b):
    """File names of the same work: "castle", "castle_v2", "Castle final 3"."""
    a, b = ({w for w in work_name(x).split() if not re.fullmatch(r"v?\d+", w)} for x in (a, b))
    return a <= b or b <= a


def is_generic(label):
    words = [w for w in work_name(label).split() if not w.isdigit()]
    return len("".join(words)) < 3 or all(w in GENERIC for w in words)


def own_names(names):
    """Object names that say something: no Cube.001."""
    out = {re.sub(r"\.\d{3,}$", "", str(n)).strip().lower() for n in names or ()}
    return {n for n in out if n and n not in DEFAULTS}


def same_parts(new, old):
    """The same thing built again: at least half of the new objects have the names of before (two or more, or all of them)."""
    new, old = own_names(new), own_names(old)
    both = new & old
    return len(both) >= 2 and len(both) * 2 >= len(new) or bool(both) and new == old


# ---------------------------------------------------------------- files
def store(path, data, tries=20):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "wb") as f:
        f.write(raw)
    _move(tmp, path, tries)


def _move(tmp, path, tries=20):
    for i in range(tries):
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
        except ValueError:  # damaged: once more, it may have been replaced at this moment
            if i:
                return None
            time.sleep(0.01)
        except OSError:
            time.sleep(0.01 * (i + 1))
    return None


def folder(state, mid):
    return os.path.join(state, "history", mid)


def new_id():
    return "m_" + secrets.token_hex(10)


def _label_dir(state, name):
    return os.path.join(state, "history", "_labels", hashlib.blake2b(name.encode("utf-8", "replace"), digest_size=10).hexdigest())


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
    or were made on another computer). `part`: what was put into it (see whole)."""
    return length([s for p in parts for s in p.get("spans") or ()]) + max([p.get("s0") or 0 for p in parts if not p.get("part")], default=0) \
        + sum(p.get("s0") or 0 for p in parts if p.get("part"))


def whole(state, mid, but=None):
    """The sessions of a model, and of the parts that other agents made for it, until they were put in."""
    own = sessions(state, mid, but)
    return own + _parts(state, own, (mid,))


def _parts(state, own, seen):
    got, out = {}, []
    for p in own:
        for pid, x in (p.get("parts") or {}).items():
            at, s, born = (float(v or 0) for v in x)
            a = got.get(pid) or (0.0, 0.0, born)
            got[pid] = max(a[0], at), max(a[1], s), min(a[2], born)
    for pid, (at, s, born) in got.items():
        if pid in seen or len(seen) > 6:
            continue
        theirs = sessions(state, pid)
        theirs += _parts(state, theirs, (*seen, pid))
        spans, left = [], s
        for a, b in union([[a, min(b, at)] for p in theirs for a, b in p.get("spans") or () if a < at]):  # as much as its mark says
            if left > 0:
                spans.append([a, min(b, a + left)])
                left -= b - a
        agents = {}
        for p in theirs:
            agents.update({a["name"]: a for a in p.get("agents") or ()})
        out.append({"id": pid, "part": True, "first": born, "born": born, "last": at, "spans": spans, "s0": max(0.0, s - length(spans)), "agents": list(agents.values())})
    return out


def merged(parts, old=None):
    """One entry of the history out of its sessions."""
    put_in, parts = [p for p in parts if p.get("part")], [p for p in parts if not p.get("part")]
    if not parts:
        return dict(old, old=True, s=None, n=None, since=None) if old else None
    late = sorted(parts, key=lambda p: -(p.get("last") or 0))
    agents, labels, files, events = [], [], [], []
    for p in late + put_in:
        agents += [a for a in p.get("agents") or () if a["name"] not in {x["name"] for x in agents}]
        labels += [x for x in p.get("labels") or () if x not in labels]
        files += [x for x in p.get("files") or () if x not in files]
        events += p.get("events") or []
    new = late[0]
    return {"id": new["id"], "title": next((p["title"] for p in parts if p.get("title")), None),
            "first": min([parts[0].get("born") or parts[0]["first"]] + [p["born"] for p in put_in if p.get("born")]),
            "last": new["last"], "s": total(parts + put_in), "n": max(p.get("n") or 0 for p in parts), "agents": agents[:12], "labels": labels[:12],
            "files": files[:6], **{k: next((p[k] for p in late if p.get(k) is not None), None) for k in ("objects", "tris")},
            "end": (new.get("stopped") or {}).get("why"),
            "picture": max((p["picture"] for p in parts if p.get("picture")), key=lambda x: x["at"], default=None) or (old or {}).get("picture"),
            "events": sorted(events, key=lambda e: e.get("at") or 0)[-EVENTS:], "old": bool(old), "since": parts[0]["first"] if old else None}


# ---------------------------------------------------------------- one Blender process working on a model
class Track:
    """Time, reviews and record of the model in this Blender. `now` is always passed in: the clock can be simulated.

    Which model that is: what the opened file says (adopt); the same work built again by its script (join); or a new one. When
    the Blender goes on to another model (leave), the record of the first ends where the work on it did and stays as it was;
    each stay with a model has a file of its own."""

    def __init__(self, state, worker, pid, now):
        self.state, self.worker, self.pid, self.files_made = state, worker, pid, 0
        self.lock = threading.RLock()
        self.id = self.label = self.lease_at = self.number = self.cut = None
        self.others, self.saved_at, self.dirty, self.fresh, self.touched, self.changed = [], 0.0, False, 0, False, False
        self.gone = {}  # ids that turned out to be another model's
        self.left = None  # the model that was here before: its id and its files
        self._clean(now)

    def _clean(self, now):
        self.file = f"{int(now * 1000)}-{self.pid}-{self.files_made}.json"
        self.files_made += 1
        self.first, self.born, self.last, self.spans, self.open, self.running = now, None, now, [], False, False
        self.s0, self.n, self.armed, self.stopped, self.changers, self.look = 0.0, 0, False, None, [], None
        self.title, self.labels, self.agents, self.files, self.names, self.events, self.parts = None, [], {}, [], [], [], {}
        self.objects = self.tris = self.picture = self.forked_from = self.agent = None
        self.others, self.written, self.pics = [], False, []
        self._remember()

    def _remember(self):
        """How it was when this lease began, in case the lease turns out to be about another model."""
        self.was = {"n": self.n, "armed": self.armed, "stopped": self.stopped, "changers": list(self.changers), "labels": list(self.labels), "title": self.title,
                    "objects": self.objects, "tris": self.tris, "names": self.names, "agents": set(self.agents)}

    # ---- which model
    def adopt(self, mid, s=0.0, n=0, born=None):
        """The file in this Blender says that it is the model `mid`: its time and reviews go on from where they were."""
        with self.lock:
            if mid == self.id:
                return
            if self.id:
                theirs = [x for p in sessions(self.state, mid) for x in (p.get("title"), *(p.get("labels") or ())) if x]
                if self.fresh and self.title and any(related(x, self.title) for x in theirs):
                    return self.join(mid, s, n, born)  # begun a moment ago under the same name: that was already work on it
                self.leave(self.cut)
            self._hold(mid, s, n, born)
            if self.label and not self.fits(self.label):  # opened under the name of other work
                self.labels, self.number = [x for x in self.labels if x != self.label], None

    def join(self, mid, s=0.0, n=0, born=None):
        """What was begun as a new model is `mid`, built again: all of this session belongs to it."""
        with self.lock:
            for part in [p for p in self.parts if self._claim(p) == self.id]:
                self._claim(part, mid)
            d, self.gone[self.id] = folder(self.state, self.id), mid
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, self.file))
                shutil.rmtree(d) if not [f for f in os.listdir(d) if f.endswith(".json")] else None
            self._hold(mid, s, n, born)

    def _hold(self, mid, s, n, born):
        self.id, self.fresh = mid, 0
        with contextlib.suppress(OSError):
            os.remove(os.path.join(folder(self.state, mid), "removed"))
        own = sessions(self.state, mid, self.file)
        self.others = own + _parts(self.state, [*own, {"parts": self.parts}], (mid,))
        self.s0 = max(0.0, float(s or 0) - total([dict(p, s0=p["s0"] if p.get("part") else 0) for p in self.others]))
        self.n = max([self.n, int(n or 0)] + [p.get("n") or 0 for p in own])
        self.born = born or (own[0].get("born") or own[0]["first"] if own else None)
        if own:
            p = max(own, key=lambda p: p.get("last") or 0)
            self.title = next((x["title"] for x in own if x.get("title")), None) or self.title
            self.armed, self.stopped = bool(p.get("armed")) or self.armed, p.get("stopped") if not self.changers else None
            if self.changers and self.armed and p.get("stopped") and p.get("armed"):  # recognized after its first change: that was a return
                back = p["stopped"]
                if not (self.agent in (back.get("agents") or ()) and (self.spans or [[self.last]])[0][0] - back["at"] < PAUSE_S):
                    self.n = max([self.n] + [(q.get("n") or 0) + 1 for q in own])
            self.changers = sorted(set(self.changers) | set(p.get("changers") or ()))
        self.was = dict(self.was, title=self.title)
        self.dirty = True

    def leave(self, since=None, shape=None, title=None, built=False):
        """This Blender goes on to something else. The record of the model ends at `since`; the time after it is the next one's.
        shape: what it was like then; title: a better one; built: the work since then was already on the next one."""
        with self.lock:
            since = self.last if since is None else since
            self.left, pics = (self.id, self.known()), self.pics
            spans, was, label = self.spans, self.was, self.label
            keep = self.lease_at, self.open, self.running, self.agent, self.last, self.cut, self.touched
            self.spans = [[a, min(b, since)] for a, b in spans if a < since]
            whole_lease = self.lease_at is not None and since <= self.lease_at  # nothing of this lease was about it
            changed = built or (self.touched if whole_lease else self.changed and self.cut is not None)  # what goes on to the next one
            changers = [a for a in self.changers if whole_lease and a not in was["changers"] or a == self.agent] if changed else []
            if whole_lease:
                self.n, self.armed, self.stopped, self.changers, self.labels, self.title = (was[k] for k in ("n", "armed", "stopped", "changers", "labels", "title"))
                self.agents = {k: v for k, v in self.agents.items() if k in was["agents"]}  # who only emptied it did not work on it
            elif self.open:
                self.stopped = {"at": min(self.last, since), "agents": [self.agent] if self.agent else [], "why": "released"}
            shape = shape or (was if whole_lease and was["names"] else None)
            if shape:
                self.objects, self.tris, self.names = shape["objects"], shape["tris"], shape["names"]
            self.title = title or self.title
            self.picture = next((p for p in reversed(pics) if p["at"] < since), None)
            self.events = [e for e in self.events if (e.get("at") or 0) < since]
            if self.spans:
                self.last, self.dirty = max(b for _, b in self.spans), True
                self.save(self.last, force=True)
            elif self.written:
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(folder(self.state, self.id), self.file))
            self._clean(keep[4])
            self.lease_at, self.open, self.running, self.agent, self.last, self.cut, self.touched = keep
            self.changers, self.armed, self.number = changers, bool(changers), review_number(label) or None
            self.spans = [[max(a, since), b] for a, b in spans if b > since] or ([[self.last, self.last]] if self.open else [])
            self.id, self.fresh = None, 0
            self.pics = [p for p in pics if p["at"] >= since]
            self.picture = self.pics[-1] if self.pics else None
            if label:
                self.labels = [label]
                self.title = None if is_generic(label) else title_of(label)

    def begin_model(self, now):
        """A model nobody saw before."""
        with self.lock:
            self.id, self.others = new_id(), []
            self.fresh = 10  # commands during which it may still turn out to be an old one
            self.dirty = True

    def fork(self, now, since=None):
        """From now on this is another model, made from a copy: its clock starts with the work on it."""
        with self.lock:
            old = self.id
            self.leave(self.last if since is None else since)
            self.begin_model(now)
            self.forked_from, self.fresh = old, 0

    def split(self, now, since, file, shape):
        """Models made one after the other under one label, each with a file: `file` holds another one, begun at `since`."""
        with self.lock:
            first = os.path.splitext(self.files[0])[0]
            self.leave(since, shape, None if self.title and related(self.title, first) else title_of(first.replace("_", " ")).capitalize(), True)
            self.begin_model(now)
            self.labels = [x for x in self.labels if not related(x, first)]
            self.title, self.fresh = title_of(os.path.splitext(file)[0].replace("_", " ")).capitalize(), 0

    def known(self):
        """The names of the files this model was opened from or saved to."""
        return {x.lower() for x in [*self.files, *(x for p in self.others for x in p.get("files") or ())]}

    def fits(self, label):
        """Can work with this label be about this model, as far as its earlier sessions tell?"""
        have = [x for p in self.others if not p.get("part") for x in (p.get("title"), *(p.get("labels") or ())) if x and not is_generic(x)]
        return not have or is_generic(label) or any(related(x, label) for x in have)

    def elsewhere(self, label, before=False):
        """Is this label the name of other work? before: of a lease that has not begun."""
        if not self.id or not label or is_generic(label):
            return False
        have = [self.was["title"] if not before else self.title, *(self.labels if before else self.was["labels"]), *(x for p in self.others for x in p.get("labels") or ())]
        have = [x for x in have if x and not is_generic(x)]
        return bool(have) and not any(related(x, label) for x in have)

    def variant(self, label, file, before=False):
        """A copy that became another model: its label and its file name agree on a name that is not this model's, and it is not a
        file this model was saved to."""
        name = os.path.basename(file or "")
        return self.elsewhere(label, before) and name.lower() not in self.known() and related(label, os.path.splitext(name)[0])

    def is_mine(self, mid, label):
        """Is the model `mid` of a part that came in the very work of this lease (and not just something put into it)?"""
        names = {work_name(x) for p in sessions(self.state, mid) for x in (p.get("title"), *(p.get("labels") or ())) if x}
        return not label or is_generic(label) or work_name(label) in names

    def put_in(self, now, mid, s=0.0, n=0, born=None):
        """A part made elsewhere came into this model. It counts when it was made for it: its name says so, or it was begun
        within the last day and no other model had it first (a kit)."""
        with self.lock:
            theirs = sessions(self.state, mid)
            names = [x for p in theirs for x in (p.get("title"), *(p.get("labels") or ())) if x]
            born = born or (theirs[0].get("born") or theirs[0]["first"] if theirs else now)
            named = bool(self.title) and any(related(x, self.title) for x in names)
            if mid == self.id or not named and now - born >= 86400 or self._claim(mid) != self.id and not named:
                return
            self.parts[mid] = [now, s, born]
            own = [p for p in self.others if not p.get("part")]
            self.others, self.dirty = own + _parts(self.state, [*own, {"parts": self.parts}], (self.id,)), True

    def _claim(self, part, to=None):
        """Whose part is it? The first model that takes it keeps it. to: that one turned out to be this model."""
        p = os.path.join(folder(self.state, part), "used_by")
        with contextlib.suppress(OSError):
            with open(p, "w" if to else "x") as f:
                f.write(to or self.id)
        with contextlib.suppress(OSError, ValueError):
            with open(p) as f:
                who = f.read().strip()
            return self.gone.get(who, who) or self.id
        return self.id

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
                    same = same_parts(mine, p.get("names"))
                    if not same:
                        same = self.agent in {a["name"] for a in p.get("agents") or ()} and now - p["last"] < 86400 and not (mine and own_names(p.get("names")))
                    if same and (best is None or p["last"] > best[0]):
                        best = p["last"], mid
        return best and best[1]

    # ---- time
    def lease(self, now, label=None):
        with self.lock:
            label = clean(label)[:200] or None
            if not self.open:
                if not self.id:  # whoever was here before built nothing
                    self.spans, self.labels, self.title = [], [], None
                self.lease_at, self.touched = now, False
                self._remember()
            self.label = label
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
            self.cut = now if self.touched or self.lease_at is None else self.lease_at  # where another model would begin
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
            self.last, self.running, self.dirty = now, True, True
            self.save(now)

    def tick(self, now):
        """From another thread, every few seconds of a long command: Blender may be killed in the middle of it."""
        with self.lock:
            if self.running and self.spans:
                self.spans[-1][1], self.dirty = max(now, self.spans[-1][1]), True
                self.save(now)

    def end(self, now, agent=None, changed=False, photo=False):
        with self.lock:
            now = max(now, self.last)
            if not self.open:
                return
            self.spans[-1][1] = self.last = now
            self.running, self.dirty, self.changed = False, True, bool(changed)
            back = self.stopped
            if back:
                quick = agent in (back.get("agents") or ()) and self.spans[-1][0] - back["at"] < PAUSE_S
                if self.armed and not quick:
                    self.n, self.armed = self.n + 1, False
                self.stopped = None
            elif photo and self.armed and self.changers and agent and agent not in self.changers:
                self.n, self.armed, self.look = self.n + 1, False, agent  # a reviewer looks at it in the same Blender
            elif changed and agent and agent == self.look:  # no: somebody who looked before building
                self.n, self.look = max(0, self.n - 1), None
            if self.number:
                if self.number > self.n:
                    self.n, self.armed = self.number, False
                self.number = None
            if agent:
                self.agent = agent
            if changed:
                self.armed = self.touched = True
                if agent and agent not in self.changers:
                    self.changers.append(agent)

    def stop(self, now, why=None):
        """Nobody holds the model any more. why: released | expired | closed."""
        with self.lock:
            if self.open:
                self.spans[-1][1] = self.last = max(self.last, min(now, self.last + PAUSE_S))
                self.stopped = {"at": self.last, "agents": [self.agent] if self.agent else [], "why": why}
                self.open, self.running, self.lease_at, self.look, self.label, self.dirty = False, False, None, None, None, True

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
                "objects": self.objects, "tris": self.tris, "picture": self.picture, "events": self.events[-EVENTS:], "forked_from": self.forked_from, "parts": self.parts}

    def save(self, now, force=False, patient=False):
        """At most every 5 s, and whenever something ends. Never raises: a full disk must not stop the work."""
        with self.lock:
            if not self.id or not self.spans or not self.dirty or not force and now - self.saved_at < 5:
                return
            self.saved_at = now
            with contextlib.suppress(Exception):
                store(os.path.join(folder(self.state, self.id), self.file), self.record(), 20 if patient else 4)
                self.dirty, self.written = False, True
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
    except (OSError, ValueError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False


def read_manifest(state, mid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return json.loads(z.read("manifest.json"))
    except (OSError, ValueError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
        return None


def read_blob(state, mid, bid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return z.read(bid)
    except (OSError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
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
