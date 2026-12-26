"""Time, reviews and record of the models in one Blender: identity.py says which model each stretch of time belongs to, this
writes it to the history. Standard library only; `now` is always passed in, so the clock can be simulated."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time

import history as H
import identity as I


class Book:
    """What the history knows of models, without what is told here. Reads the disk once per lease or file.
    mine: files of this process; taken: of the one it goes on from after a restart, whose chapters are in the log."""

    def __init__(self, state, mine):
        self.state, self.mine, self.taken = state, mine, set()
        self.fresh()

    def fresh(self):
        self.kept = {}

    def _once(self, what, key, make):
        if (what, key) not in self.kept:
            self.kept[what, key] = make()
        return self.kept[what, key]

    def _path(self, k):
        return os.path.join(self.state, "history", "_paths", hashlib.blake2b(k.encode("utf-8", "replace"), digest_size=10).hexdigest())

    def real(self, mid):
        """The id that this one turned out to be."""
        for _ in range(6):
            to = (H.load(os.path.join(H.folder(self.state, mid), "is")) or {}).get("id")
            if not to or not H.ID_RE.fullmatch(str(to)):
                break
            mid = to
        return mid

    def owner(self, k):
        def read():
            mid = (H.load(self._path(k)) or {}).get("id")
            mid = mid and H.ID_RE.fullmatch(str(mid)) and self.real(mid)
            return mid if mid and not os.path.exists(os.path.join(H.folder(self.state, mid), "removed")) else None
        return self._once("owner", k, read)

    def own(self, k, mid):
        """This file holds that model."""
        if (H.load(self._path(k)) or {}).get("id") != mid:
            H.store(self._path(k), {"id": mid})
        self.kept.pop(("owner", k), None)

    def sessions(self, mid):
        return self._once("sessions", mid, lambda: H.sessions(self.state, mid, {*self.mine, *self.taken}))

    def before(self, mid):
        """Everything but this process: for the time and the reviews."""
        return self._once("before", mid, lambda: H.sessions(self.state, mid, self.mine)) if self.taken else self.sessions(mid)

    def taken_from(self, mid):
        """The model that this one began as a copy of."""
        return next((self.real(p["forked_from"]) for p in self.sessions(mid) if p.get("forked_from")), None)

    def title(self, mid):
        return next((p["title"] for p in self.sessions(mid) if p.get("title")), None)

    def names(self, mid):
        return [x for p in self.sessions(mid) for x in (p.get("title"), *(p.get("labels") or ())) if x]

    def files(self, mid):
        return {f for p in self.sessions(mid) for f in p.get("files") or ()}

    def called(self, mid):
        return {x for p in self.sessions(mid) for x in p.get("called") or map(I.file_name, p.get("files") or ())}

    def parts(self, mid):
        return (max(self.sessions(mid), key=lambda p: p.get("last") or 0, default=None) or {}).get("names") or []

    def find(self, names, parts, agent, now):
        """The same work done again in a new Blender (its build script ran again): the same name, and mostly the same parts (sure), or
        the same agent within a day. -> (model or None, sure)"""
        best = None
        for name in {H.work_name(n) for n in names}:
            with contextlib.suppress(OSError):
                for mid in self._once("name", name, lambda: os.listdir(H.label_dir(self.state, name))):
                    ps = self.sessions(mid) if H.ID_RE.fullmatch(mid) else None
                    if not ps or os.path.exists(os.path.join(H.folder(self.state, mid), "removed")):
                        continue
                    if name not in {H.work_name(x) for p in ps for x in (p.get("title"), *(p.get("labels") or ()), *(I.stem(f) for f in p.get("files") or ())) if x}:
                        continue  # the index only says where to look
                    p, old = max(ps, key=lambda p: p.get("last") or 0), self.parts(mid)
                    sure = I.same_parts(parts, old)
                    weak = agent in {a["name"] for a in p.get("agents") or ()} and now - p["last"] < 86400 and not (H.own_names(parts) and H.own_names(old))
                    if (sure or weak) and (best is None or (sure, p["last"]) > best[0]):
                        best = (sure, p["last"]), mid
        return (best[1], best[0][0]) if best else (None, False)


class Count:
    """The reviews of one model: somebody else, or somebody after a while, comes back to work that was built; or a number in a label."""

    def __init__(self, past, n=0):
        p = max(past, key=lambda p: p.get("last") or 0, default={})
        self.n = max([int(n or 0)] + [int(q.get("n") or 0) for q in past])
        self.armed, self.stopped, self.changers, self.look = bool(p.get("armed")), p.get("stopped"), list(p.get("changers") or ()), None

    def step(self, c, number):
        agent, back = c["agent"], self.stopped
        if back:
            quick = agent in (back.get("agents") or ()) and c["span"] - back["at"] < H.PAUSE_S
            if self.armed and not quick:
                self.n, self.armed = self.n + 1, False
            self.stopped = None
        elif c["photo"] and self.armed and self.changers and agent and agent not in self.changers:
            self.n, self.armed, self.look = self.n + 1, False, agent  # a reviewer looks at it in the same Blender
        elif c["changed"] and agent and agent == self.look:  # no: somebody who looked before building
            self.n, self.look = max(0, self.n - 1), None
        if number and number > self.n:
            self.n, self.armed = number, False
        if c["changed"]:
            self.armed = True
            if agent and agent not in self.changers:
                self.changers.append(agent)

    def stop(self, at, agent, why):
        self.stopped, self.look = {"at": at, "agents": [agent] if agent else [], "why": why}, None


class Track:
    """What happens in this Blender, as facts. Everything that is shown or written is worked out of them: a model that turns out to be
    another one takes its time, its agents and its reviews along."""

    def __init__(self, state, worker, pid, now):
        self.state, self.worker, self.pid, self.made = state, worker, pid, 0
        self.lock = threading.RLock()
        self.disk, self.final, self.seen_ids, self.given = {}, {}, set(), set()   # disk: file -> (model, digest)
        self.book = Book(state, self.disk)
        self.log = I.Log(self.book)
        self.spans, self.facts, self.pics, self.tasks, self.events = [], [], [], {}, []
        self.last, self.open, self.running, self.lease_at, self.agent = now, False, False, None, None
        self.touched_at, self.began, self.cut_from, self.saved_at, self.dirty = 0.0, now, now, 0.0, False
        self.version, self.counts, self.known_parts = 0, (None, {}), (None, {})

    # ---- which model
    @staticmethod
    def _counts(c):
        """Not a file that was only opened and that nobody here ever worked on."""
        return bool(c and c.id and c.names and (c.mark or c.by or c.sealed or c.id != c.own))

    @property
    def id(self):
        c = self.log.now
        return c.id if self._counts(c) else None

    @property
    def sure(self):
        """Is it settled that what is here is this model? Until then its 3D copy stays as it is."""
        c = self.log.now
        return bool(c and (c.sealed or c.link != "unsure"))

    def changed(self):
        with self.lock:
            self._new()

    def _new(self):
        """A fact came in."""
        self.version, self.dirty = self.version + 1, True

    def _cut(self, lease):
        """Where another model would begin: the command, or the lease when nothing was done to the scene since it began."""
        at = self.log.leases[lease].at if lease is not None else None
        return at if at is not None and self.touched_at < at else self.cut_from if self.running else self.last

    def lease(self, now, label=None, asked=None, live=()):
        """live: the leases that go on. Returns the number of this one."""
        with self.lock:
            if not self.open:
                self.lease_at = now
            self.book.fresh()
            self._real()
            n = self.log.lease(now, H.clean(label)[:200] or None, asked, live)
            self.log.who()
            self._new()
            return n

    def seen(self, now, objs, lease, agent=None, count=None, tris=None):
        """Something changed. objs: {uid: name} of what is there now."""
        with self.lock:
            self.log.seen(now, objs, self._cut(lease), lease, agent)
            if objs:
                self.log.now.count, self.log.now.tris = count or len(objs), tris or getattr(self.log.now, "tris", None)   # of its last 3D copy
            if self.running:
                self.touched_at = now
            self._new()

    def by_hand(self, now, objs, count=None):
        """Before a save, an autosave or a lease: did the user add or remove anything in the window?"""
        with self.lock:
            c = self.log.now
            if objs != (c.have if c and c.empty is None else {}) and (objs or c):
                self.seen(now, objs, None, None, count)

    def _real(self):
        """Another Blender may have joined a copy to its model meanwhile."""
        for c in self.log.chapters:
            to = c.kept and c.id and self.book.real(c.id)
            if to and to != c.id:
                c.id, c.forked, c.sealed, c.mark, c.sure = to, None, c.sealed and to, c.mark and to, to

    def part(self, now, m, label):
        """A marked collection came in: work of another Blender. m: what its mark says."""
        with self.lock:
            if self.log.now and m["mid"] != self.log.now.id:
                names = {H.work_name(x) for x in self.book.names(m["mid"])}
                self.log.now.__dict__.setdefault("marks", {})[m["mid"]] = [m["s"], m["born"], not m.get("whole", True)]
                self.log.part(now, m["mid"], not label or H.is_generic(label) or H.work_name(label) in names)
                self._new()

    def opened(self, now, path, mtime, m, objs, lease=None, user=False, inner=False, piece=None):
        with self.lock:
            self.save(now, force=True)
            self.book.fresh()
            cut = self.last if user and self.open else self._cut(lease)
            self.log.opened(now, path, mtime, m and m["mid"], objs, cut, lease, user=user, inner=inner, piece=piece)
            self._marked(m)
            self.touched_at, self.cut_from = now, cut
            self._new()

    def _marked(self, m):
        """The file knows of time and reviews that no record here has: they are gone, or were made on another computer."""
        c = self.log.now
        if m and c.id == self.book.real(m["mid"]):
            own = self.book.before(c.id) + [r for r in self._records(c.id) if r["file"] in self.disk]
            c.s0, c.mark_n, c.born = max(0.0, m["s"] - H.total([dict(p, s0=p["s0"] if p.get("part") else 0) for p in own + self._put(own, c.id)])), m["n"], m["born"]
            with contextlib.suppress(OSError):
                os.remove(os.path.join(H.folder(self.state, c.id), "removed"))

    def undone(self, now, mid, objs, lease):
        """Ctrl+Z over the border between two models: the scene has the mark and the objects of an earlier one again."""
        with self.lock:
            c, mid = self.log.now, self.known(mid)
            if not c or mid == c.id or set(objs) & set(c.have) or not any(p.id == mid and set(p.names) & set(objs.values()) for p in self.log.chapters):
                return False
            self.log.undone(now, mid, objs, self._cut(lease), lease)
            self.touched_at = now
            self._new()
            return True

    def read(self, text):
        """The mark in a file: {"mid", "s", "n", "born"}, or None."""
        with contextlib.suppress(Exception):
            d = json.loads(text or "null")
            if d and H.ID_RE.fullmatch(str(d["id"])):
                born = float(d.get("born") or 0)
                return {"mid": self.known(d["id"]), "whole": d.get("whole", True), "of": min(max(float(d.get("of") or 0), 0.0), 1.0), "s": min(max(float(d.get("s") or 0), 0.0), 1e8), "n": min(max(int(d.get("n") or 0), 0), 9999),
                        "born": born if 0 < born < time.time() + 86400 else None}
        return None

    def known(self, mid):
        ids = {c.id for c in self.log.chapters}
        return next((c.id for c in self.log.chapters if c.own == mid and mid not in ids), None) or self.book.real(mid)

    def saving(self, now, path, lease, agent=None, export=False, whole=0, every=True, left=None, had=(), theirs=(), helpers=(), aside=(), copy=False):
        """Before the scene is written to a file of an agent or the user. Returns the mark for that file.
        whole: how much of what is here is exported, 0 to 1. Without its floor or a helper it is still the model, when the file is called like it.
        every: no action or other thing without an object stays behind. left: {uid: name} of the objects that do.
        had: what is in the file that it replaces. theirs: uids of others who work here now. helpers: of what is hidden from renders or drawn as wire.
        aside: of those and of what is in a hidden or excluded collection.
        copy: what is exported takes the same space as all that stays behind: the parts joined, a low poly, or a body without its armor."""
        with self.lock:
            self.book.fresh()
            self._real()
            of, titled, own = whole, False, False
            if export and self.log.now:
                said = [x for x in [*self.log.names(self.log.now.id), self.log.label(lease)] if x]
                called = [I.words(x) for x in said]
                one = [I.words(x) for x in said if not re.search(r"(?i)\b(?:and|with|plus|e|com|y|con)\b|[,&+]", x)]   # "table and chairs": chairs.blend is only a part
                name, here = I.words(I.stem(path)), os.path.basename(path).lower()
                floor = bool(left) and all(I.is_floor(n) for n in left.values())
                alone = not any(os.path.basename(x).lower() != here for x in [*self.book.files(self.log.now.id), *(f.full for f in self.log.now.files)])
                whole = whole >= 1 or whole >= .5 and bool(name) and (name in called or any(name <= x for x in one) or floor and (alone or any(name <= x for x in called)))   # alone: no other file has the model
                titled = not whole and bool(name) and name == I.words(self.book.title(self.log.now.id) or self.log.label(min(self.log.now.by, default=lease)) or "")   # the file of the model, with little of it
                label, rounds = self.log.label(lease), self.log.rounds(self.log.now, lease)
                first = self.log.leases[min(rounds)].names if lease is not None else None
                if not whole and not titled and name and first and name == I.words(label or "") and I.elsewhere(label, self.log.names(self.log.now.id, but=rounds)) and all(n in first for n in (left or {}).values()):
                    whole, left, own = True, {}, True   # armor made on a character that was opened for it: that is no part of the armor
                whole = whole or titled
            of = 1 if own else of
            mid = self.log.saving(now, path, lease, export, agent or self.agent, whole, of >= 1 and every, left, had, theirs, helpers, aside, titled and not copy, titled and copy)  # hub_save does not say who
            self.touched_at = self.cut_from = now
            self._new()
            if self.log.now.files[-1].kind == "foreign":
                self.given.add(mid)
                return json.dumps({"id": mid, "s": 0, "n": 0, "born": round(now)})
            mark = self.mark()
            part = export and (not whole or titled or getattr(self.log.now.files[-1], "lost", None))
            return mark and (json.dumps(dict(json.loads(mark), whole=False, of=round(of, 2))) if part else mark)

    def saved(self, now, path, mtime):
        """It is on disk."""
        with self.lock:
            c = self.log.now
            if not c or not c.files or c.files[-1].path != I.key(path):
                return
            f = self.log.saved(now, mtime)
            if c.names and (f.kind != "export" or f.whole):   # a piece is not the model
                self.book.own(f.path, getattr(f, "as_", None) or c.id)
            while self.log.joined:
                self._join(*self.log.joined.pop())
            self.touched_at = self.cut_from = now
            self.saved_at = 0.0
            self._new()

    def _join(self, was, to):
        """What other Blenders wrote about a copy goes to the model that it became again. Each file keeps its name: whoever still has one open writes it over."""
        self._new()
        self._sync(20)   # what this one wrote goes first
        d = H.folder(self.state, was)
        with contextlib.suppress(OSError):
            for f in [f for f in os.listdir(d) if f.endswith(".json") and f != "old.json"]:
                x = H.load(os.path.join(d, f))
                if x:
                    H.store(os.path.join(H.folder(self.state, to), f), dict(x, id=to, title=None, forked_from=None))
                    self._drop(was, f)
            H.store(os.path.join(d, "is"), {"id": to})
            os.remove(os.path.join(d, "model.zip"))
        self.book.fresh()

    def late(self, now, objs, by, count=None, tris=None):
        """That command changed something after all (worker.py: _settle)."""
        with self.lock:
            c = next((c for c in reversed(self.facts) if c["k"] == "cmd" and c["lease"] == by["lease"] and c["agent"] == by["agent"]), None)
            if c:
                c["changed"] = True
            self.seen(now, objs, by["lease"], by["agent"], count, tris)

    def mark(self):
        """What a file says about the model in it."""
        with self.lock:
            if not self.id:
                return None
            self.given.add(self.id)
            return json.dumps({"id": self.id, "s": round(self.seconds(sure=True)), "n": self.n, "born": round(self.born)})

    # ---- across a restart
    def dump(self):
        with self.lock:
            return self.log.dump()

    def load(self, data, m, objs, saved_at):
        """Booted from an autosave. False: that Blender knew nothing of its model."""
        with self.lock:
            try:
                self.log.load(data, objs, saved_at)
            except (KeyError, TypeError, ValueError, AttributeError):
                self.log = I.Log(self.book)
            if not self.log.now:
                return False
            for c in self.log.chapters:
                self.given |= {c.own, c.id}
                c.rec, c.rec_id, c.rec_title = getattr(c, "file", None), c.id, None
                c.file = None
            self.book.taken = {c.rec for c in self.log.chapters if c.rec}
            self.book.fresh()
            self._marked(m)
            self._new()
            return True

    # ---- time
    def begin(self, now, bridge=False):
        """A command starts. bridge: it ends a job that ran elsewhere all the time (a photo in the render worker)."""
        with self.lock:
            now = max(now, self.last if self.spans else now)
            self.began, self.cut_from = now, self.last + 1e-6 if self.open else now  # the thinking before a command was for that command
            if self.open:
                if bridge or now - self.last <= H.PAUSE_S:
                    self.spans[-1][1] = now
                else:
                    self.spans[-1][1] = self.last + H.PAUSE_S
                    self.spans.append([now, now])
            else:
                start = max(self.lease_at or now, now - H.PAUSE_S)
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

    def end(self, now, agent=None, changed=False, photo=False, lease=None):
        with self.lock:
            now = max(now, self.last)
            if not self.open:
                return
            self.spans[-1][1] = self.last = now
            self.running, self.agent = False, agent or self.agent
            self.facts.append({"k": "cmd", "begin": self.began, "end": now, "span": self.spans[-1][0], "agent": agent, "changed": bool(changed), "photo": bool(photo), "lease": lease,
                               "said": dict(self.tasks.get(agent) or {})})
            self._new()

    def stop(self, now, why=None):
        """Nobody holds the model any more. why: released | expired | closed."""
        with self.lock:
            if self.open:
                self.spans[-1][1] = self.last = max(self.last, min(now, self.last + H.PAUSE_S))
                self.facts.append({"k": "stop", "begin": self.last, "end": self.last, "agent": self.agent, "why": why})
                self.open, self.running, self.lease_at = False, False, None
                self._new()

    # ---- what the facts say
    def _runs(self):
        """Neighbouring chapters of one model: one file each. What is not decided yet has its own, which can go to another model."""
        out, cs = [], self.log.chapters
        for i, c in enumerate(cs):
            if not self._counts(c):
                continue
            end = cs[i + 1].start if i + 1 < len(cs) else float("inf")
            if out and out[-1]["next"] == i and out[-1]["id"] == c.id and out[-1]["kept"] == c.kept:
                out[-1]["cs"].append(c)
            else:
                out.append({"id": c.id, "kept": c.kept, "cs": [c], "start": c.start})
                if not getattr(c, "file", None):
                    c.file, self.made = f"{int(max(c.start, 0) * 1000)}-{self.pid}-{self.made}.json", self.made + 1
            out[-1].update(next=i + 1, end=end, closed=i + 1 < len(cs) and cs[i + 1].kept and cs[i + 1].id != c.id)
        for r in out:
            r["file"], last = r["cs"][0].file, r["end"] == float("inf")
            r["spans"] = [[max(a, r["start"]), min(b, r["end"])] for a, b in self.spans if min(b, r["end"]) > max(a, r["start"]) or last and b >= r["start"]]
        return [r for r in out if r["spans"]]

    def _facts(self, r):
        """What happened to it. Who only emptied the scene did not work on it."""
        for f in self.facts:
            if f["begin"] < r["end"] and (f["end"] > r["start"] or f["begin"] >= r["start"]) or f["k"] == "stop" and f["begin"] == r["end"]:
                c = next((c for c in reversed(r["cs"]) if c.start <= f["begin"]), r["cs"][0])
                if c.empty is None or f["k"] == "stop" or f["begin"] < c.empty:
                    yield c, f

    def _count(self, mid):
        """{file: state of the reviews after it} for each stretch of this model here."""
        if self.counts[0] != self.version:
            self.counts = self.version, {}
        if mid not in self.counts[1]:
            runs, out, used = [r for r in self._runs() if r["id"] == mid], {}, set()
            marks = [getattr(c, "mark_n", 0) for r in runs for c in r["cs"]]
            k = Count(self.book.before(mid), max(marks, default=0))
            ids = [c.id for c in self.log.chapters]
            for r in runs:
                f, agent = None, None
                for c, f in self._facts(r):
                    agent = f["agent"] or agent
                    if f["k"] == "stop":
                        k.stop(f["begin"], f["agent"], f["why"])
                        continue
                    n = f["lease"]
                    k.step(f, H.review_number(self.log.label(n)) if n is not None and n not in used and self.log.told(n, c) and self._older(n, mid) else 0)
                    used.add(n)
                if f and not k.stopped and r["next"] < len(ids) and ids[r["next"]] != mid:  # this Blender went on to something else
                    k.stop(r["spans"][-1][1], agent, "released")
                out[r["file"]] = {"n": k.n, "armed": k.armed, "stopped": k.stopped, "changers": k.changers[:20]}
            self.counts[1][mid] = out
        return self.counts[1][mid]

    def _older(self, n, mid):
        """Can the number in the label of lease n be of this model? One more prop, begun in the second round of a set, had no first round."""
        cs, at = self.log.chapters, self.log.leases[n].at
        if self.book.before(mid) or any(c.id == mid and (c.mark or c.start < at or any(f.kind == "open" for f in c.files)) for c in cs):
            return True
        return next((c.id for c in cs if n in c.by), mid) == mid   # or the rounds before were done without the hub

    def _record(self, r):
        cs, mid, facts = r["cs"], r["id"], list(self._facts(r))
        agents, leases = {}, {}
        for c, f in facts:
            if f["k"] == "cmd":
                if f["agent"] and (f["agent"] not in agents or f["changed"] or f["photo"]):  # a note after the last of these is about what comes next
                    agents.pop(f["agent"], None)
                    agents[f["agent"]] = {k: f["said"].get(k) for k in ("task", "step")}
                if f["lease"] is not None and self.log.told(f["lease"], c):
                    leases[f["lease"]] = True
        for c in cs:
            leases.update({n: True for n in c.by if self.log.told(n, c)})
        labels = list(dict.fromkeys(self.log.label(n) for n in sorted(leases, reverse=True)))[:12][::-1]
        inside = lambda at: r["start"] <= (at or 0) < r["end"]
        title = self.log.title(mid) or H.title_of(next((a["task"] for a in agents.values() if a.get("task")), None)) or None
        at = next((c for c in reversed(cs) if hasattr(c, "count")), None)
        born = next((c.born for c in cs if getattr(c, "born", None)), None)
        rec = {"v": 1, "id": mid, "worker": self.worker, "born": born or r["spans"][0][0], "first": r["spans"][0][0], "last": r["spans"][-1][1],
               "spans": [[round(a, 1), round(b, 1)] for a, b in r["spans"]], "s0": round(max(getattr(c, "s0", 0.0) for c in cs), 1), **self._count(mid)[r["file"]],
               "title": title, "labels": labels, "agents": [dict(v, name=k) for k, v in list(agents.items())[-20:]],
               "files": list(dict.fromkeys(os.path.basename(f.full) for c in cs for f in c.files if f.kind in ("save", "export")))[-6:], "names": cs[-1].names[:200],
               "objects": at.count if at else len(cs[-1].names), "tris": at and at.tris, "picture": next((p for p in reversed(self.pics) if inside(p["at"])), None),
               "events": [e for e in self.events if inside(e.get("at"))][-H.EVENTS:], "forked_from": next((c.forked for c in cs if c.forked), None)}
        rec["called"] = list(dict.fromkeys(I.file_name(f.full) for c in cs for f in c.files if f.kind in ("save", "export")))[-6:]  # barn/model.blend: barn
        return dict(rec, parts=self._parts(cs, mid, title), **({"open": True} if self._maybe(r) else {}))

    @staticmethod
    def _maybe(r):
        """Counted for this model as long as nothing else is known: what was built after it and is not saved yet."""
        return not r["kept"] and any(c.id != c.own and not c.mark and not c.sealed for c in r["cs"])

    def _parts(self, cs, mid, title):
        """Parts made elsewhere that came into this model. One counts when it was made for it: its name says so, or it was begun
        within the last day and no other model had it first (a kit)."""
        if self.known_parts[0] != self.version:
            self.known_parts = self.version, {}
        key = (mid, title, cs[0].start, len(cs))
        if key not in self.known_parts[1]:  # the app asks for the clock several times a second
            self.known_parts[1][key] = self._parts_of(cs, mid, title)
        return self.known_parts[1][key]

    def _parts_of(self, cs, mid, title):
        out = {}
        for c in cs:
            for pid, at in c.parts.items():
                s, born, piece = getattr(c, "marks", {}).get(pid) or (0.0, None, False)
                theirs = H.sessions(self.state, pid)
                born = born or (theirs[0].get("born") or theirs[0]["first"] if theirs else at)
                named = bool(title) and any(H.related(x, title) for p in theirs for x in (p.get("title"), *(p.get("labels") or ())) if x)
                if pid != mid and (named or at - born < 86400 and not piece) and (self._claim(pid, mid) == mid or named):
                    out[pid] = [at, s, born]
        return out

    def _claim(self, part, mid):
        """Whose part is it? The first model that takes it keeps it."""
        p = os.path.join(H.folder(self.state, part), "used_by")
        self.given.add(mid)
        with contextlib.suppress(OSError):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "x") as f:
                f.write(mid)
        with contextlib.suppress(OSError, ValueError):
            with open(p) as f:
                return self.known(f.read().strip()) or mid
        return mid

    def _put(self, own, mid):
        return H.parts_of(self.state, own, (mid,)) if any(p.get("parts") for p in own) else []

    def _records(self, mid):
        """Time only: enough for a clock."""
        for r in self._runs():
            if r["id"] == mid:
                yield {"file": r["file"], "open": self._maybe(r) and r["end"] != float("inf"), "spans": r["spans"], "s0": max(getattr(c, "s0", 0.0) for c in r["cs"]), "parts": self._parts(r["cs"], mid, self.log.title(mid))}

    def seconds(self, sure=False):
        """sure: without what may turn out to be another model's, for a mark: a file never forgets."""
        with self.lock:
            mid = self.id
            own = [p for p in self.book.before(mid) + list(self._records(mid)) if not (sure and p.get("open"))] if mid else [{"spans": self.spans}]
            return H.total(own + (self._put(own, mid) if mid else []))

    @property
    def n(self):
        with self.lock:
            mid = self.id
            here = list(self._count(mid).values()) if mid else ()
            return here[-1]["n"] if here else Count(self.book.before(mid), getattr(self.log.now, "mark_n", 0)).n if mid else 0

    @property
    def title(self):
        with self.lock:
            return self.log.title(self.id) or H.title_of(next((v["task"] for v in self.tasks.values() if v.get("task")), None)) or None if self.id else None

    @property
    def born(self):
        with self.lock:
            mid = self.id
            own, c = self.book.before(mid) if mid else (), self.log.now
            first = next((r["spans"][0][0] for r in self._runs() if r["id"] == mid), self.last)
            return (c and getattr(c, "born", None)) or (own[0].get("born") or own[0]["first"] if own else first)

    @property
    def since(self):
        """When the present stretch of work on the present model began."""
        with self.lock:
            runs = self._runs()
            return runs[-1]["spans"][0][0] if self.id and runs else self.last

    def work(self, deadline=None):
        """For a running clock: seconds at `at`, going on until `until` at most."""
        with self.lock:
            until = self.last if not self.open else max(deadline or 0, self.last) if self.running else self.last + H.PAUSE_S
            return {"s": round(self.seconds(), 1), "at": self.last, "until": until, "since": self.since}

    # ---- on disk
    def save(self, now, force=False, patient=False):
        """At most every 5 s, and whenever something ends. Never raises: a full disk must not stop the work."""
        with self.lock:
            if not self.dirty or not force and now - self.saved_at < 5 or not self.id and not self.disk:
                return
            self.saved_at = now
            with contextlib.suppress(Exception):
                self._sync(20 if patient else 4)
                self.dirty = False

    def _sync(self, tries):
        """The files on disk become what the facts say now."""
        want = {}
        for r in self._runs():
            if r["file"] in self.final:
                want[r["file"]] = None
                continue
            want[r["file"]] = self._record(r)
        for name, rec in want.items():
            if rec is None:
                continue
            mid, raw = rec["id"], json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
            was, digest = self.disk.get(name) or (None, None), hashlib.blake2b(raw, digest_size=16).digest()
            if was == (mid, digest):
                continue
            d = H.folder(self.state, mid)
            if mid not in self.seen_ids:  # a model that was deleted and is worked on again comes back
                self.seen_ids.add(mid)
                for f in ("removed", "is"):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(d, f))
            H.store(os.path.join(d, name), raw, tries)
            self.disk[name] = mid, digest
            for x in {*rec["labels"], rec["title"], *(I.file_name(f) for f in self._sealed(name))}:
                if x and not H.is_generic(x):
                    H.note_label(self.state, H.work_name(x), mid)
            if was[0] and was[0] != mid:
                self._drop(was[0], name)
        for name in [n for n in self.disk if n not in want]:
            self._drop(self.disk.pop(name)[0], name)
        if not self.running:
            self.final.update((r["file"], True) for r in self._runs() if r["closed"])  # nothing changes in it any more
        self._moved()

    def _sealed(self, name):
        return [f.full for c in self.log.chapters if c.sealed and getattr(c, "file", None) == name for f in c.files if f.kind == "save"]

    def _drop(self, mid, name):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(H.folder(self.state, mid), name))

    def _moved(self):
        """Ids that turned out to be another model: what still says the old one (autosaves, parts, exports) finds the way."""
        cs = self.log.chapters
        for c in cs:  # written by the Blender that this one goes on from; nobody else touches that file any more
            if not getattr(c, "rec", None):
                continue
            title = self.log.title(c.id)  # of a set, until a second one of it was saved
            sets = {H.title_of(self.log.label(n)) for q in cs for n in q.by if self.log.label(n) and any(q.id != p.id and n in p.by for p in cs)}
            if c.rec_id == c.id and (not sets or c.rec_title == title):
                continue
            x = H.load(os.path.join(H.folder(self.state, c.rec_id), c.rec))
            if x and (c.rec_id != c.id or x.get("title") in sets and title):
                H.store(os.path.join(H.folder(self.state, c.id), c.rec), dict(x, id=c.id, title=title))
                if c.rec_id != c.id:
                    self._drop(c.rec_id, c.rec)
            for q in cs:
                if getattr(q, "rec", None) == c.rec:
                    q.rec_id, q.rec_title = c.id, title
            self.book.fresh()
        ids = {c.id for c in cs}
        for c in cs:
            if c.own in self.given and c.own not in ids and c.id:
                d = H.folder(self.state, c.own)
                left = [f for f in os.listdir(d) if f.endswith(".json")] if os.path.isdir(d) else []
                if not left:
                    H.store(os.path.join(d, "is"), {"id": c.id})
                    self.given.discard(c.own)
                    self.seen_ids.discard(c.own)
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(d, "model.zip"))
