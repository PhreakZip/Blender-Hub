"""Blenders, files and sessions around track.py, without Blender: for which_model.py and random_days.py. Time is in minutes."""
import contextlib
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import history as H  # noqa: E402
import identity as I  # noqa: E402
import track  # noqa: E402

DAY = 1440.0
sec = lambda t: 1_800_000_000.0 + t * 60


class Box:
    """One Blender."""

    def __init__(self, world, blend=None):
        self.w, self.name = world, f"w{len(world.boxes)}"
        self.track, self.objs, self.live, self.alive, self.auto, self.used = self._track(), {}, {}, True, None, sec(world.t)
        world.boxes.append(self)
        if blend:
            self.load(blend, None)

    def _track(self):
        self.w.pid += 1
        return track.Track(self.w.state, self.name, self.w.pid, sec(self.w.t))

    @property
    def log(self):
        return self.track.log

    def shown(self):
        return {u: self.w.shown(n) for u, n in self.objs.items()}

    def load(self, path, lease, user=False):
        d = self.w.disk[I.key(path)]
        self.objs = {self.w.uid(): n for n in d["objs"]}
        m = self.track.read(d["mark"])
        piece = (m["mid"], m["of"]) if m and not m["whole"] else None
        self.track.opened(sec(self.w.t), path, d["mtime"], None if piece else m, self.shown(), lease, user=user, piece=piece)

    def seen(self, lease=None, agent=None):
        self.track.seen(sec(self.w.t), self.shown(), lease, agent)

    def save(self, path, lease=None, agent=None):
        t = sec(self.w.t)
        mark = self.track.saving(t, path, lease, agent)
        self.w.disk[I.key(path)] = {"mtime": t, "mark": mark, "objs": list(self.objs.values())}
        self.track.saved(t, path, t)

    def restart(self, crash=False):
        """Closed and booted again from its last autosave. crash: that one is older (self.auto)."""
        mark = self.track.mark()
        if not crash:
            self.track.stop(sec(self.w.t), "closed")
        self.track.save(sec(self.w.t), True)
        data = json.loads(json.dumps(self.track.dump()))
        at, objs = self.auto if crash else (self.w.t, list(self.objs.values()))
        self.objs, self.live = {self.w.uid(): n for n in objs}, {}
        self.track = self._track()
        self.track.load(data, None if crash else self.track.read(mark), self.shown(), sec(at))
        self.w.t += 1


class World:
    shown = staticmethod(lambda name: name)  # what the model's parts are called in Blender

    def __init__(self):
        self.t, self.disk, self.boxes, self.n, self.pid, self.state = 1000.0, {}, [], 0, 0, tempfile.mkdtemp(prefix="bh-world-")

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        shutil.rmtree(self.state, ignore_errors=True)

    def uid(self):
        self.n += 1
        return self.n

    def sync(self):
        for b in self.boxes:
            if b.alive:
                b.track.save(sec(self.t), True)

    def book(self):
        """{id: {"title", "s" (minutes), "files", "names"}} as the app reads it."""
        self.sync()
        out, d = {}, os.path.join(self.state, "history")
        for m in os.listdir(d) if os.path.isdir(d) else []:
            own = H.sessions(self.state, m) if H.ID_RE.fullmatch(m) else None
            if own:
                x = H.merged(own)
                out[m] = {"title": x["title"], "s": round(x["s"] / 60, 1), "files": sorted(x["files"]), "names": max(own, key=lambda p: p["last"])["names"], "n": x["n"]}
        return out

    def user_file(self, path, objs, mark=None):
        self.disk[I.key(path)] = {"mtime": sec(self.t), "mark": mark, "objs": list(objs)}

    def owner(self, path):
        return track.Book(self.state, {}).owner(I.key(path))

    def find(self, label=None, blend=None):
        """Hub.resume: (box, "continues" | "used" | None)"""
        want = "" if not label or H.is_generic(label) else H.work_name(label)
        found = []
        for i, b in enumerate(self.boxes):
            if not b.alive:
                continue
            h = b.log.holds()
            named = bool(want) and want in {H.work_name(x) for x in h.labels}
            if blend:
                k = I.key(blend)
                both = {**h.files, **(h.vouched if named else {})}
                ok = k in both and k in self.disk and self.disk[k]["mtime"] == both[k]
            else:
                ok = named
            if ok:
                found.append([h.changed[0], not h.emptied, h.changed[1], -i, b, h.base, b.used, h.exported])
        for f in found:   # the newest work wins; a copy with nothing new in it only when nobody went on beside it (hub._State)
            by = [o[0] - .001 for o in found if o is not f and f[5] and abs((o[7].get(f[5][0]) or [0])[0] - f[5][1]) < .01]
            if f[5] and f[5][2] < 2 and by:
                f[0] = min(by)
            elif f[5] and f[5][2] < 2 and any(o[0] > f[5][1] + .01 and o[6] > f[5][3] for o in found if o is not f and not o[5]):
                f[0] = f[5][1] + .005 * f[2]
        found = [tuple(f[:5]) for f in found]
        best = max(found, key=lambda f: f[:4], default=(None,))[-1]
        return best, best and ("used" if best.live else "continues")

    def ask(self, label=None, blend=None):
        """What hub_acquire would give: (kind, objects). Changes nothing."""
        b, how = self.find(label, blend)
        if how == "continues":
            return how, sorted(b.objs.values())
        return ("disk", sorted(self.disk[I.key(blend)]["objs"])) if blend else ("empty", [])

    def acq(self, label=None, blend=None, agent="Ana"):
        self.sync()
        b, how = self.find(label, blend)
        if how != "continues":
            b = None if blend else next((x for x in self.boxes if x.alive and not x.live and not x.objs and x.log.holds().free), None)
            if not b:
                b = Box(self, blend)
                self.t += .05   # a Blender opens the file, then it is leased
        return b, self.lease(b, label, blend, agent)

    def lease(self, b, label=None, blend=None, agent="Ana"):
        self.sync()
        n = b.track.lease(sec(self.t), label, blend, list(b.live))
        b.live[n] = True
        return Session(self, b, n, agent)


class Session:
    def __init__(self, w, b, n, agent):
        self.w, self.b, self.n, self.agent = w, b, n, agent

    @contextlib.contextmanager
    def command(self):
        self.b.track.begin(sec(self.w.t))
        out = {}
        yield out
        self.b.track.end(sec(self.w.t), self.agent, out.get("changed"), False, self.n)
        self.b.used = sec(self.w.t)

    def ex(self, minutes, *steps):
        """One hub_exec: ("clear",) ("build", names) ("rm", names) ("move",) ("save", path) ("open", path)"""
        w, b, new = self.w, self.b, False
        with self.command() as out:
            for s in steps:
                w.t += minutes / len(steps)
                if s[0] in ("clear", "rm", "build", "move"):
                    new = out["changed"] = True
                    if s[0] == "clear":
                        b.objs = {}
                    elif s[0] == "rm":
                        b.objs = {u: n for u, n in b.objs.items() if n not in s[1]}
                    elif s[0] == "build":
                        b.objs.update({w.uid(): n for n in s[1]})
                elif s[0] == "save":
                    if new:
                        b.seen(self.n, self.agent)
                    b.save(s[1], self.n, self.agent)
                    new = False
                elif s[0] == "open":
                    b.load(s[1], self.n)
                    new = False
            if new:
                b.seen(self.n, self.agent)
        return self

    def export(self, path, only=None, theirs=()):
        """hub_export_collection. only: the names in that collection, when it is not everything"""
        with self.command():
            self.w.t += 1e-6
            b, k = self.b, I.key(path)
            mark = b.track.saving(sec(self.w.t), path, self.n, self.agent, export=True, whole=len(only or b.objs) / max(1, len(b.objs)), left={u: n for u, n in b.objs.items() if only and n not in only}, had=set((self.w.disk.get(k) or {}).get("objs") or ()), theirs=theirs)
            self.w.disk[k] = {"mtime": sec(self.w.t), "mark": mark, "objs": list(only or b.objs.values())}
            b.track.saved(sec(self.w.t), path, sec(self.w.t))
        return self

    def hub_save(self, path, minutes=0):
        with self.command():
            self.w.t += minutes + 1e-6
            self.b.save(path, self.n, None)  # hub_save does not say who
        return self

    def rel(self, done=False):
        """Returns not_in when done."""
        self.b.live.pop(self.n, None)
        if not self.b.live:
            self.b.track.stop(sec(self.w.t), "released")
        if done:
            r = self.b.log.holds().not_in
            self.w.sync()
            self.b.alive = False
            return r
        self.w.t += 1
