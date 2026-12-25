"""Tests a rig in motion inside Blender (hub_measure with moves=[...]).

Loaded by worker.py on first use. Blender itself poses the model (constraints, IK and drivers included); this file
finds what breaks: parts of different bones going through each other, through the ground, stretched skin, bad weights.
It answers in a few lines, so that no agent has to write (and re-send) a test script for every model.

What touches when the model is at rest is a fit, not a fault. It is remembered per pair of loose parts and per ZONE: the
same two parts meeting somewhere else, or much deeper, still count.
"""
import difflib
import math
import re
import time

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

MAX_POSES = 400
MAX_S = 60.0
SPIN = 24                # steps of a full turn
MAX_PAIRS = 250_000      # candidate face pairs of two parts in one pose
LAST = {}                # rig name -> moves of the last test ([] repeats them)

NUM = r"-?(?:\d+(?:\.\d+)?|\.\d+)"
CHANNEL = re.compile(rf"\s*(?:(m?)([xyz])\s*({NUM})(?:\.\.({NUM}))?|spin(?:\(({NUM}),({NUM}),({NUM})\))?)(?=\s|$)", re.I)


def _n(v):
    return f"{v:.4g}"


def _cross(a, b):
    """np.cross for (..., 3), several times faster on the small arrays used here."""
    a, b = np.broadcast_arrays(a, b)
    out = np.empty(a.shape, np.float64)
    out[..., 0] = a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1]
    out[..., 1] = a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2]
    out[..., 2] = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    return out


DIG = [2]  # decimals of a position: finer than the tolerance whatever the size of the model


def _p3(p):
    return ",".join(f"{round(float(x), DIG[0]) + 0.0:.6g}" for x in p)


def _d(v):
    return _n(round(float(v), DIG[0] + 1) + 0.0)


def _inv(M):
    """Inverse; of something scaled to nothing, the nearest thing to one."""
    try:
        out = np.linalg.inv(M)
        if np.abs(out).max() < 1e12:
            return out
    except np.linalg.LinAlgError:
        pass
    return np.linalg.pinv(M)


# ---------------------------------------------------------------- what the agent asked for
def _channels(text):
    """"x-20..30 mz.5 spin(0,0,1)" -> channels; None when something cannot be read."""
    text = re.sub(r"[\u00b0\u00ba+]", "", text)
    text = re.sub(r"\s*(?:\.\.\.?|\u2026)\s*", "..", text)
    text = re.sub(r"\(([^)]*)\)", lambda m: "(" + re.sub(r"\s", "", m.group(1)) + ")", text).strip()
    out, i = [], 0
    while i < len(text):
        m = CHANNEL.match(text, i)
        if not m:
            return None
        if m.group(2):
            a = float(m.group(3))
            out.append(("move" if m.group(1) else "turn", "xyz".index(m.group(2).lower()), a, float(m.group(4)) if m.group(4) else a))
        else:
            out.append(("spin", tuple(float(x) for x in m.groups()[4:7]) if m.group(5) else None, 0.0, 0.0))
        i = m.end()
    return out


def parse(text, known=()):
    """"Boom x-28..20, Stick x10" -> [(name, [(kind, axis, from, to)])]; a part without channels is an action name.
    Names that exist in the scene are read first and as they are: they may contain spaces, commas or brackets."""
    parts, rest = [], text.strip()
    while rest:
        name = max((n for n in known if rest.startswith(n) and (len(rest) == len(n) or rest[len(n)] in " ,\t")), key=len, default=None)
        body = _first(rest[len(name or ""):]).strip()
        if name is None:
            words = body.split(" ")
            k = next((k for k in range(1, len(words)) if _channels(" ".join(words[k:]))), len(words))
            name, body = " ".join(words[:k]).strip(), " ".join(words[k:])
            used = len(_first(rest))
        else:
            used = len(name) + len(_first(rest[len(name):]))
        ch = _channels(body)
        if ch is None:
            raise ValueError(f"{name!r}: cannot read {body!r}; write e.g. \"{name} x-30..60\" (x y z turn in degrees, mx my mz shift, spin)")
        parts.append((name, ch))
        rest = rest[used:].lstrip(" ,\t")
    if not parts:
        raise ValueError("empty move")
    if all(c for _, c in parts):  # "Wheel mx-0.5, Wheel x20" is one bone that does both
        whole = {}
        for n, c in parts:
            whole.setdefault(n, []).extend(c)
        parts = list(whole.items())
    if any(not c for _, c in parts) and len(parts) > 1:
        bad = next(n for n, c in parts if not c)
        raise ValueError(f"{bad!r} has no channel: write e.g. \"{bad} x-30..60\" (x y z turn in degrees, mx my mz shift, spin)")
    return parts


def _first(text):
    """Up to the first comma outside brackets."""
    depth = 0
    for i, c in enumerate(text):
        depth += (c == "(") - (c == ")")
        if c == "," and depth <= 0:
            return text[:i]
    return text


def _like(name, names):
    near = difflib.get_close_matches(name, names, 3, 0.4)
    return f" (closest: {', '.join(near)})" if near else ""


# ---------------------------------------------------------------- geometry of two parts
def _facets(tris, nrm, weld):
    """Label of the flat face each triangle belongs to: neighbours in the same plane are one face."""
    edges = {}
    lab = list(range(len(tris)))

    def root(i):
        while lab[i] != i:
            lab[i] = lab[lab[i]]
            i = lab[i]
        return i
    w = weld[tris]
    closed = {}
    for i, (a, b, c) in enumerate(w.tolist()):
        for e in ((a, b), (b, c), (c, a)):
            k = e if e[0] < e[1] else (e[1], e[0])
            closed[k] = closed.get(k, 0) + 1
            j = edges.get(k)
            if j is None:
                edges[k] = i
            elif float(nrm[i] @ nrm[j]) > 0.99985:  # 1 degree
                lab[root(i)] = root(j)
    return np.array([root(i) for i in range(len(tris))], np.int64), closed


def _islands(tris, weld):
    """Loose part of each triangle."""
    if not len(tris):
        return np.zeros(0, np.int64)
    _, w = np.unique(weld[tris], return_inverse=True)
    w = w.reshape(-1, 3)
    lab = np.arange(w.max() + 1)
    while True:
        low = lab[w].min(1)
        new = lab.copy()
        for k in range(3):
            np.minimum.at(new, w[:, k], low)
        new = new[new]
        if (new == lab).all():
            break
        lab = new
    return np.unique(lab[w[:, 0]], return_inverse=True)[1].reshape(-1)


SPREAD = np.random.default_rng(1).dirichlet((1, 1, 1), 64)  # places in a triangle
_a = np.arccos(1 - 2 * (np.arange(120) + 0.5) / 120), np.pi * (1 + 5 ** 0.5) * np.arange(120)
AROUND = np.stack([np.sin(_a[0]) * np.cos(_a[1]), np.sin(_a[0]) * np.sin(_a[1]), np.cos(_a[0])], 1)  # directions all around


def _whole(tris, weld):
    """-> (piece of each triangle by its own vertices, is that piece closed by itself?)"""
    raw = _islands(tris, np.arange(len(weld)))
    e = np.concatenate([np.sort(weld[tris[:, k]], axis=1) for k in ([0, 1], [1, 2], [2, 0])])
    keys, n = np.unique(np.c_[np.tile(raw, 3), e], axis=0, return_counts=True)
    whole = np.ones(int(raw.max()) + 1, bool)
    whole[keys[n % 2 == 1, 0]] = False
    return raw, whole


def _inner(tris, weld, co):
    """The faces two closed solids of one mesh share (the bands of a rod, stacked blocks): they are inside. Both must have a face
    there, one looking against the other: the front of a screen that is flush in its frame only shares its corners. And only
    whole flat faces count, against whole flat faces: a ring on a plate leaves the plate open behind its hole."""
    out = np.zeros(len(tris), bool)
    if not len(tris) or _islands(tris, weld).max() == _islands(tris, np.arange(len(weld))).max():
        return out
    raw, whole = _whole(tris, weld)
    t = co[tris]
    n = _cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    first = np.unique(raw, return_index=True)[1]
    vol = np.zeros(len(whole))
    np.add.at(vol, raw, np.einsum("ni,ni->n", t[:, 0] - t[first[raw], 0], n))  # which way its normals point
    mine = np.nonzero(whole[raw])[0]
    at, w, own = {}, weld[tris[mine]].tolist(), raw[mine].tolist()
    for q, x in zip(own, w):
        for v in x:
            at.setdefault(v, set()).add(q)
    trees, at_of, mate = {}, {}, np.zeros(len(tris), np.int64)
    for m, q, (x, y, z) in zip(mine.tolist(), own, w):
        for o in (at[x] & at[y] & at[z]) - {q}:
            if o not in trees:
                at_of[o] = np.nonzero(raw == o)[0]
                f = t[at_of[o]]
                trees[o] = BVHTree.FromPolygons(f.reshape(-1, 3).tolist(), np.arange(len(f) * 3).reshape(-1, 3).tolist())
            hit = trees[o].find_nearest(Vector(t[m].mean(0)))
            if hit[0] is not None and hit[3] < 1e-4 * float(np.linalg.norm(np.ptp(t[m], axis=0))) and float(n[m] @ np.array(hit[1])) * vol[q] * vol[o] < 0:
                out[m], mate[m] = True, at_of[o][hit[2]]
                break
    if out.any():
        face = _facets(tris, n / np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None], np.arange(len(weld)))[0]
        while True:
            bad = np.unique(face[~out])
            new = out & ~np.isin(face, bad)
            new[new] = ~np.isin(face[mate[new]], bad)
            if (new == out).all():
                break
            out = new
    return out


def _loose(tris, weld):
    """Loose part of each triangle; closed solids that only meet at corners or edges (a frame of three boxes) are parts of their own."""
    isl = _islands(tris, weld)
    if not len(isl) or _islands(tris, np.arange(len(weld))).max() == isl.max():
        return isl
    raw, whole = _whole(tris, weld)
    return np.unique(np.where(whole[raw], raw + int(isl.max()) + 1, isl), return_inverse=True)[1].reshape(-1)


def _candidates(A, B):
    """Index pairs of triangles (n x 3 x 3) whose boxes overlap. (i, j, cut?)"""
    if not len(A) or not len(B):
        return np.zeros(0, np.int64), np.zeros(0, np.int64), False
    alo, ahi, blo, bhi = A.min(1), A.max(1), B.min(1), B.max(1)
    if len(A) * len(B) > 6_000_000:
        ta = BVHTree.FromPolygons(A.reshape(-1, 3).tolist(), np.arange(len(A) * 3).reshape(-1, 3).tolist())
        tb = BVHTree.FromPolygons(B.reshape(-1, 3).tolist(), np.arange(len(B) * 3).reshape(-1, 3).tolist())
        ov = np.array(ta.overlap(tb), np.int64).reshape(-1, 2)
        return ov[:MAX_PAIRS, 0], ov[:MAX_PAIRS, 1], len(ov) > MAX_PAIRS
    ii, jj, n = [], [], 0
    for s in range(0, len(A), 512):
        ok = np.ones((min(512, len(A) - s), len(B)), bool)
        for k in range(3):
            ok &= (alo[s:s + 512, k][:, None] <= bhi[:, k]) & (ahi[s:s + 512, k][:, None] >= blo[:, k])
        i, j = np.nonzero(ok)
        ii.append(i + s)
        jj.append(j)
        n += len(i)
        if n > MAX_PAIRS:
            return np.concatenate(ii), np.concatenate(jj), True
    return np.concatenate(ii), np.concatenate(jj), False


def _pierce(E, T):
    """Edges of the triangles E against the triangles T (row by row). -> row, point, how far the edge goes in, edge (corner numbers), where along it"""
    n = _cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-14
    rows, pts, poke, edge, along = [], [], [], [], []
    n = n / np.maximum(ln, 1e-30)[:, None]
    d = np.einsum("nki,ni->nk", E - T[:, :1], n)
    for a, b in ((0, 1), (1, 2), (2, 0)):
        da, db = d[:, a], d[:, b]
        r = np.nonzero(ok & (da * db < 0))[0]
        if not len(r):
            continue
        t = da[r] / (da[r] - db[r])
        x = E[r, a] + (E[r, b] - E[r, a]) * t[:, None]
        inside = np.ones(len(r), bool)
        for u, v in ((0, 1), (1, 2), (2, 0)):
            side = np.einsum("ni,ni->n", _cross(T[r, v] - T[r, u], x - T[r, u]), n[r])
            inside &= side >= -1e-9 * ln[r]
        r2 = r[inside]
        rows.append(r2)
        pts.append(x[inside])
        poke.append(np.minimum(np.abs(da[r2]), np.abs(db[r2])))
        edge.append(np.tile([a, b], (len(r2), 1)))
        along.append(t[inside])
    if not rows:
        return np.zeros(0, np.int64), np.zeros((0, 3)), np.zeros(0), np.zeros((0, 2), np.int64), np.zeros(0)
    return tuple(np.concatenate(x) for x in (rows, pts, poke, edge, along))


def _through(src, dst, fs, fd, edge, along, x):
    """Middle of every stretch of an edge of src that enters and leaves the same loose part of dst: a blade can cross a
    solid without one corner inside. -> {(island of src, island of dst): points}"""
    out = {}
    if len(fs) < 2:
        return out
    v0, v1 = src.lt[fs, edge[:, 0]], src.lt[fs, edge[:, 1]]
    t = np.where(v0 < v1, along, 1 - along)
    e = np.minimum(v0, v1) * len(src.verts) + np.maximum(v0, v1)
    isl = dst.isl[fd]
    o = np.lexsort((t, isl, e))
    same = (e[o][1:] == e[o][:-1]) & (isl[o][1:] == isl[o][:-1]) & (t[o][1:] - t[o][:-1] > 1e-6)
    for a, b in zip(o[:-1][same][:400], o[1:][same][:400]):
        out.setdefault((int(src.isl[fs[a]]), int(isl[a])), []).append((x[a] + x[b]) / 2)
    return out


ANG = np.linspace(0, math.pi, 12, endpoint=False)


def _flat_depth(pts, face, nrm, poke):
    """Per flat face the contact points lie on: the smaller of how far edges go in and how wide the mark is in that
    plane. A beam lying 0.003 inside a plate leaves a long mark 0.003 wide; a rod through a plate, one as wide as the rod."""
    if not len(pts):
        return 0.0
    order = np.argsort(face, kind="stable")
    pts, face, nrm, poke = pts[order], face[order], nrm[order], poke[order]
    first = np.nonzero(np.r_[True, face[1:] != face[:-1]])[0]
    grp = np.repeat(np.arange(len(first)), np.diff(np.r_[first, len(face)]))
    n = nrm[first][grp]
    ref = np.where(np.abs(n[:, :1]) < 0.9, np.array([[1.0, 0, 0]]), np.array([[0, 1.0, 0]]))
    u = _cross(n, ref)
    u /= np.maximum(np.linalg.norm(u, axis=1), 1e-30)[:, None]
    v = _cross(n, u)
    q = pts - pts[first][grp]
    x, y = np.einsum("ni,ni->n", q, u), np.einsum("ni,ni->n", q, v)
    wide = np.full(len(first), np.inf)
    for a in ANG:
        s = x * math.cos(a) + y * math.sin(a)
        wide = np.minimum(wide, np.maximum.reduceat(s, first) - np.minimum.reduceat(s, first))
    return float(np.minimum(np.maximum.reduceat(poke, first), wide).max())


RAYS = [Vector(v).normalized() for v in ((0.577, 0.211, 0.789), (-0.613, 0.707, 0.353), (0.123, -0.894, -0.431))]


def _inside(tree, p, reach):
    votes = 0
    for k, d in enumerate(RAYS):
        n, o = 0, p.copy()
        for _ in range(64):
            hit = tree.ray_cast(o, d, reach)
            if hit[0] is None:
                break
            n += 1
            o = hit[0] + d * (reach * 1e-6)
        votes += n % 2
        if votes == 2 or votes + 2 - k < 2:
            break
    return votes >= 2


class Part:
    """The faces one bone (or object) carries; skin shared by two bones is a part of its own ('A~B')."""

    def __init__(self, name, owners, rigid, tris, mover):
        self.name, self.owners, self.rigid, self.tris, self.mover = name, owners, rigid, tris, mover
        self.trees, self.stamp, self.cur = {}, None, None

    def prepare(self, co, weld):
        self.tris = self.tris[~_inner(self.tris, weld, co)]
        self.verts, lt = np.unique(self.tris, return_inverse=True)
        self.lt = lt.reshape(-1, 3)                    # faces as indices into self.verts
        self.home = co[self.verts]                     # vertices at rest
        t = self.home[self.lt]
        self.home_box = (t, t.min(1), t.max(1))
        n = _cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None]
        self.face, edges = _facets(self.tris, n, weld)
        self.isl = _loose(self.tris, weld)
        self.n_isl = int(self.isl.max()) + 1 if len(self.isl) else 0
        w = weld[self.tris]
        two = np.array([all(edges[(a, b) if a < b else (b, a)] % 2 == 0 for a, b in ((x, y), (y, z), (z, x))) for x, y, z in w.tolist()], bool)
        self.closed = np.ones(self.n_isl, bool)
        np.logical_and.at(self.closed, self.isl, two)
        self.isl_verts = [np.unique(self.lt[self.isl == i]) for i in range(self.n_isl)]
        area = np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
        by = np.argsort(-area, kind="stable")
        self.big = [by[self.isl[by] == i][:60] for i in range(self.n_isl)]  # the middle of a big face may be inside when no corner is
        self.order = np.concatenate(self.isl_verts)
        self.first = np.cumsum([0] + [len(x) for x in self.isl_verts[:-1]])
        self.size = np.sort(self.home.max(0) - self.home.min(0))
        vol = np.zeros(self.n_isl)
        mid = np.array([self.home[v].mean(0) for v in self.isl_verts])[self.isl]
        np.add.at(vol, self.isl, np.einsum("ni,ni->n", t[:, 0] - mid, _cross(t[:, 1] - mid, t[:, 2] - mid)) / 6)
        self.side = np.where(vol < 0, -1.0, 1.0)      # mirrored, or its normals point inwards
        full = np.zeros(self.n_isl)
        np.add.at(full, self.isl, area / 2)
        self.thick = np.where(self.closed, 2 * np.abs(vol) / np.maximum(full, 1e-30), 0)  # of a plate; half of a rod's
        of = np.zeros(len(self.verts), np.int64)
        of[self.lt] = self.isl[:, None]
        self.weld = np.unique(weld[self.verts] * (self.n_isl + 1) + of, return_inverse=True)[1].reshape(-1)
        self.spans, self.small = {}, None

    def span(self, axis):
        """Smallest width of the part at rest, seen along an axis (None: from any side)."""
        if axis is None:
            return float(self.size[0])
        axis = axis if axis[int(np.abs(axis).argmax())] > 0 else -axis
        key = tuple(np.round(axis, 2))
        if key not in self.spans:
            u = _cross(axis, np.eye(3)[int(np.abs(axis).argmin())])
            u /= max(np.linalg.norm(u), 1e-30)
            v = _cross(axis, u)
            q = self.home[:: max(1, len(self.home) // 600)]
            x, y = q @ u, q @ v
            self.spans[key] = float(min(np.ptp(x * math.cos(a) + y * math.sin(a)) for a in ANG))
        return self.spans[key]

    def inset(self, v, tol):
        """The same vertices with every face moved inwards by tol (less in what is thinner than that)."""
        if v is self.home and self.small is not None:
            return self.small
        t = v[self.lt]
        n = _cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        ln = np.linalg.norm(n, axis=1)
        ok = ln > 1e-14
        f, w = n[ok] / ln[ok][:, None], self.weld[self.lt[ok]]
        k = int(self.weld.max()) + 1
        out = np.zeros((k, 3))
        for c in range(3):  # each corner by its angle: a square made of two triangles does not weigh double
            a, b, d = t[ok][:, c], t[ok][:, (c + 1) % 3], t[ok][:, (c + 2) % 3]
            e, g = b - a, d - a
            ang = np.arccos(np.clip(np.einsum("ni,ni->n", e, g) / np.maximum(np.linalg.norm(e, axis=1) * np.linalg.norm(g, axis=1), 1e-30), -1, 1))
            np.add.at(out, w[:, c], f * ang[:, None])
        out /= np.maximum(np.linalg.norm(out, axis=1), 1e-30)[:, None]
        least = np.ones(k)
        for c in range(3):
            np.minimum.at(least, w[:, c], np.einsum("ni,ni->n", out[w[:, c]], f))
        by = np.full(len(v), 0.0)
        for i, q in enumerate(self.isl_verts):
            by[q] = min(tol, 0.25 * self.thick[i]) * self.side[i]
        res = v - out[self.weld] * (by / np.maximum(least[self.weld], 0.45))[:, None]
        if v is self.home:
            self.small = res
        return res

    def now(self, v):
        """Triangles and their boxes; of a part that bends, once per pose."""
        if v is self.home:
            return self.home_box
        if self.stamp is not None and self.cur and self.cur[0] == self.stamp:
            return self.cur[1]
        t = v[self.lt]
        out = (t, t.min(1), t.max(1))
        if self.stamp is not None:
            self.cur = (self.stamp, out, {})
        return out

    def tree(self, i, v, rigid):
        """BVH of one loose part; a rigid one is built once, in its rest place."""
        keep = self.trees if rigid else self.cur[2] if self.stamp is not None and self.cur and self.cur[0] == self.stamp else {}
        if i not in keep:
            t = (self.home if rigid else v)[self.lt[self.isl == i]]
            keep[i] = BVHTree.FromPolygons(t.reshape(-1, 3).tolist(), np.arange(len(t) * 3).reshape(-1, 3).tolist())
        return keep[i]

    def whole(self):
        """BVH of all of it, in its rest place."""
        if None not in self.trees:
            self.trees[None] = BVHTree.FromPolygons(self.home_box[0].reshape(-1, 3).tolist(), np.arange(len(self.lt) * 3).reshape(-1, 3).tolist())
        return self.trees[None]

    def boxes(self, v):
        q = v[self.order]
        return np.minimum.reduceat(q, self.first), np.maximum.reduceat(q, self.first)


def _unit(v):
    return v / max(float(np.linalg.norm(v)), 1e-30)


def _apply(M, p):
    return p @ M[:3, :3].T + M[:3, 3]


def contact(a, b, va, vb, Ta, Tb, tol, seam=None, housed=()):
    """Everything two parts do to each other in one pose, per pair of loose parts:
    {(ia, ib): (points, face ids, face normals, how far edges go in, inner points, inner depths)}, cut?
    va/vb: their vertices now; Ta/Tb: 4x4 from rest to now (None: the part bends); seam: the faces of each that count;
    housed: pairs of loose parts where one is inside the other at rest: how deep it is there means nothing."""
    lo, hi = np.maximum(va.min(0), vb.min(0)), np.minimum(va.max(0), vb.max(0))
    if (lo > hi).any():
        return {}, False
    (A, A0, A1), (B, B0, B1) = a.now(va), b.now(vb)
    ka = np.nonzero(((A0 <= hi) & (A1 >= lo)).all(1))[0]
    kb = np.nonzero(((B0 <= hi) & (B1 >= lo)).all(1))[0]
    if seam is not None:
        ka, kb = ka[seam[0][ka]], kb[seam[1][kb]]
    i, j, cut = _candidates(A[ka], B[kb])
    i, j = ka[i], kb[j]
    out, midA, midB = {}, {}, {}
    if len(i):
        r1, p1, d1, e1, t1 = _pierce(A[i], B[j])
        r2, p2, d2, e2, t2 = _pierce(B[j], A[i])
        midA = _through(a, b, i[r1], j[r1], e1, t1, p1)
        midB = {(k[1], k[0]): v for k, v in _through(b, a, j[r2], i[r2], e2, t2, p2).items()}
        r, p, d = np.r_[r1, r2], np.r_[p1, p2], np.r_[d1, d2]
        if len(r):
            nA = _cross(A[i[r], 1] - A[i[r], 0], A[i[r], 2] - A[i[r], 0])
            nB = _cross(B[j[r], 1] - B[j[r], 0], B[j[r], 2] - B[j[r], 0])
            nA /= np.maximum(np.linalg.norm(nA, axis=1), 1e-30)[:, None]
            nB /= np.maximum(np.linalg.norm(nB, axis=1), 1e-30)[:, None]
            on_b = np.arange(len(r)) < len(r1)  # this point is where an edge of a goes through a face of b
            fa, fb = a.face[i[r]], b.face[j[r]] + len(a.tris)
            key = a.isl[i[r]] * b.n_isl + b.isl[j[r]]
            for k in np.unique(key):
                s = key == k
                out[(int(k) // b.n_isl, int(k) % b.n_isl)] = [
                    np.r_[p[s], p[s]], np.r_[fa[s], fb[s]], np.r_[nA[s], nB[s]],
                    np.r_[np.where(on_b[s], 0, d[s]), np.where(on_b[s], d[s], 0)], np.zeros((0, 3)), np.zeros(0)]
    # a small loose part may be completely inside a big one without touching its surface
    (la, ha), (lb, hb) = a.boxes(va), b.boxes(vb)
    hair = tol * 0.05
    a_in = (la[:, None] >= lb[None] - hair).all(2) & (ha[:, None] <= hb[None] + hair).all(2) & b.closed[None]
    b_in = (lb[None] >= la[:, None] - hair).all(2) & (hb[None] <= ha[:, None] + hair).all(2) & a.closed[:, None]
    todo = (set(out) | {(int(x), int(y)) for x, y in zip(*np.nonzero(a_in | b_in))}) - set(housed)
    for k in todo:
        touched = k in out
        pts, deep = [], []
        for src, dst, si, di, T, lohi, way, mid in ((a, b, k[0], k[1], Tb, (lb[k[1]], hb[k[1]]), a_in, midA), (b, a, k[1], k[0], Ta, (la[k[0]], ha[k[0]]), b_in, midB)):
            if seam is not None or not dst.closed[di] or not touched and not way[k]:
                continue
            q = (va if src is a else vb)[src.isl_verts[si]]
            mids = (A if src is a else B)[src.big[si]].mean(1)
            q = q[((q >= lohi[0] - hair) & (q <= lohi[1] + hair)).all(1)]
            if len(q) > 300:
                q = q[np.linspace(0, len(q) - 1, 300).astype(int)]
            if touched:
                q = np.concatenate([q, mids[((mids >= lohi[0]) & (mids <= lohi[1])).all(1)]])
            if k in mid:
                q = np.concatenate([q, np.array(mid[k])[:200]])
            if not len(q):
                continue
            if not touched:
                q = np.concatenate([q[:12], mids[:12]])
            tree = dst.tree(di, va if dst is a else vb, T is not None)
            loc = _apply(_inv(T), q) if T is not None else q
            reach = float(np.linalg.norm(lohi[1] - lohi[0])) * 2 + 1.0
            for w, l in zip(q, loc.tolist()):
                l = Vector(l)
                near = tree.find_nearest(l)
                if near[0] is not None and near[3] > hair and _inside(tree, l, reach):
                    pts.append(w)
                    deep.append(near[3])
                elif not touched and (near[0] is None or near[3] > hair):
                    break  # one point outside is enough: it is not inside (on the surface it says nothing: sides that are level)
        if pts:
            if not touched:
                out[k] = [np.zeros((0, 3)), np.zeros(0, np.int64), np.zeros((0, 3)), np.zeros(0), None, None]
            out[k][4], out[k][5] = np.array(pts), np.array(deep)
    return out, cut


def depth_of(c, keep=None, keep_in=None, limit=0.0):
    """Exact above `limit`; below it only "not more than limit" (the common case, and much cheaper)."""
    p, f, n, d, q, e = c
    if keep is not None:
        p, f, n, d = p[keep], f[keep], n[keep], d[keep]
        q, e = q[keep_in], e[keep_in]
    inner = float(e.max()) if len(e) else 0.0
    top = float(d.max()) if len(d) else 0.0
    if top <= max(limit, inner):
        return max(inner, min(top, limit))
    return max(_flat_depth(p, f, n, d), inner)


def _where(c, keep=None, keep_in=None):
    p, _, _, d, q, e = c
    if keep is not None:
        p, d, q, e = p[keep], d[keep], q[keep_in], e[keep_in]
    return q[int(e.argmax())] if len(e) else p.mean(0)


# ---------------------------------------------------------------- a full turn: at which angles can two parts touch?
def _cloud(T, h, c, ax, R, zlo, zhi, most=1_500_000):
    """Points on the faces T no further apart than h, inside the cylinder a turning part sweeps. None: more than `most`."""
    out, n = [T.reshape(-1, 3)], 0
    for _ in range(24):
        lo = np.linalg.norm(T - np.roll(T, -1, 1), axis=2).max(1)
        q = T.mean(1) - c
        z = q @ ax
        r = np.linalg.norm(q - z[:, None] * ax, axis=1)
        near = (r - lo <= R) & (z + lo >= zlo) & (z - lo <= zhi)
        T, lo = T[near], lo[near]
        done = lo <= h
        out.append(T[done].mean(1))
        T = T[~done]
        n += len(out[-1])
        if not len(T):
            break
        if n + 4 * len(T) > most:
            return None
        m = (T + np.roll(T, -1, 1)) / 2
        T = np.concatenate([np.stack([T[:, 0], m[:, 0], m[:, 2]], 1), np.stack([m[:, 0], T[:, 1], m[:, 1]], 1), np.stack([m[:, 2], m[:, 1], T[:, 2]], 1), m])
    return np.concatenate(out)


class Sweep:
    """Angles (whole degrees) of a full turn worth testing, from a coarse picture of both parts around the axis: a thin
    blade passes a thin post between two regular steps, but not unseen here."""

    def __init__(self, c, ax, u, R, zlo, zhi):
        self.c, self.ax, self.u, self.v, self.R = c, ax, u, _cross(ax, u), R
        self.h = float(f"{max(R, (zhi - zlo) / 2) / 32:.2g}")  # a round number: the same in every pose
        self.zlo, self.zhi = zlo - self.h, zhi + self.h
        self.nr, self.nz = int(R / self.h) + 2, int((self.zhi - self.zlo) / self.h) + 2
        r = (np.arange(self.nr) + 0.5) * self.h
        wide = np.minimum(np.ceil(np.degrees(self.h / r)).astype(int) + 1, 179)
        k = np.abs((np.arange(360) + 180) % 360 - 180)[None] <= wide[:, None]
        self.soft = np.fft.rfft(k.astype(np.float32), axis=1).real

    def grid(self, T=None, p=None):
        if p is None:
            p = _cloud(T, self.h, self.c, self.ax, self.R + self.h, self.zlo, self.zhi)
        if p is None:
            return None
        q = p - self.c
        z, x, y = q @ self.ax, q @ self.u, q @ self.v
        ir, iz = (np.hypot(x, y) / self.h).astype(int), np.floor((z - self.zlo) / self.h).astype(int)
        ok = (ir < self.nr) & (iz >= 0) & (iz < self.nz)
        g = np.zeros((self.nr, self.nz, 360), bool)
        g[ir[ok], iz[ok], np.degrees(np.arctan2(y[ok], x[ok])).astype(int) % 360] = True
        return g

    @staticmethod
    def fat(g):
        out = g.copy()
        out[1:] |= g[:-1]
        out[:-1] |= g[1:]
        out[:, 1:] |= out[:, :-1].copy()
        out[:, :-1] |= out[:, 1:].copy()
        return out

    def angles(self, gm, go):
        rows = np.nonzero(gm.any(2) & go.any(2))
        if not len(rows[0]):
            return []
        fm, fo = np.fft.rfft(gm[rows].astype(np.float32), axis=1), np.fft.rfft(go[rows].astype(np.float32), axis=1)
        c = np.fft.irfft((np.conj(fm) * fo * self.soft[rows[0]]).sum(0), 360)
        on = c > 0.5
        near = np.stack([np.roll(c, k) for k in range(-3, 4)])
        best = on & (c >= near.max(0) - 1e-3)
        ends = [a for a in range(360) if best[a] and not best[a - 1]]  # the middle of every flat top
        top = np.array([(a + (next(k for k in range(1, 361) if not best[(a + k) % 360] or k == 360) - 1) // 2) % 360 for a in ends], np.int64)
        rise = c - np.stack([np.roll(c, k) for k in range(-12, 13)]).min(0)
        out = []
        for a in top[np.argsort(-rise[top], kind="stable")].tolist():  # where they overlap most, a few degrees apart
            if len(out) < 16 and rise[a] > 0.5 and a and all(abs((a - b + 180) % 360 - 180) > 3 for b in out):
                out.append(a)
        step = [a for a in range(360 // SPIN, 360, 360 // SPIN) if on[a] and all(abs((a - b + 180) % 360 - 180) > 3 for b in out)]
        return out + sorted(step, key=lambda a: -c[a])


# ---------------------------------------------------------------- the model
def _clear(m):
    """Can one look through this material?"""
    if m is None:
        return False
    if m.use_nodes and m.node_tree:
        for n in m.node_tree.nodes:
            if n.type == "BSDF_PRINCIPLED":
                for k, low in (("Alpha", False), ("Transmission Weight", True), ("Transmission", True)):
                    q = n.inputs.get(k)
                    if q is not None and not q.is_linked and (q.default_value > 0.05 if low else q.default_value < 0.95):
                        return True
            if n.type in ("BSDF_GLASS", "BSDF_TRANSPARENT", "BSDF_REFRACTION"):
                return True
    return m.diffuse_color[3] < 0.95


class Model:
    def __init__(self, rig, movers, H, shift=0.0):
        self.rig, self.H = rig, H
        self.movers = movers            # object mode: names of the objects that move
        self.skipped, self.notes, self.around = [], {}, []
        self.links, self.trees, self.cut = {}, {}, set()
        self.shift, self.heavy = shift, []

    # ---- which mesh belongs to what
    def _collect(self):
        rig, sc = self.rig, bpy.context.scene
        self.obs = []
        if rig is not None:
            family = [o for o in sc.objects if o is not rig and self._link(o)[0]]
        else:
            tops = set()
            for n in self.movers:
                o = sc.objects[n]
                while o.parent:
                    o = o.parent
                tops.add(o)
            family = [o for o in sc.objects if any(o == t or t in _parents(o) for t in tops)]
        box = [o.matrix_world @ Vector(c) for o in family if o.type == "MESH" and o.visible_get() for c in o.bound_box]
        if box:
            lo, hi, faces = np.array(box).min(0), np.array(box).max(0), 0
            room = float(np.linalg.norm(hi - lo)) * 1.2 + self.shift  # an arm that turns about its end sweeps its own length
            self.searched = (lo - room, hi + room)
            dg = bpy.context.evaluated_depsgraph_get()
            for o in sc.objects:  # the wall next to a door, the sword on another rig: often not in the same family
                if o.type == "MESH" and o not in family and o.visible_get():
                    q = np.array([o.matrix_world @ Vector(c) for c in o.bound_box])
                    if (q.min(0) <= hi + room).all() and (q.max(0) >= lo - room).all():
                        n = len(o.evaluated_get(dg).data.polygons)
                        if faces + n > 200_000:
                            self.skipped.append(f"{o.name} (not attached, {n} faces)")
                            self.heavy.append((o.name, q.min(0), q.max(0)))
                            continue
                        faces += n
                        self.around.append(o)
        family += self.around
        for o in family:
            if o.type != "MESH":
                if o.type in ("CURVE", "FONT", "SURFACE", "META"):
                    self.skipped.append(f"{o.name} (not a mesh)")
                continue
            if o.display_type in ("WIRE", "BOUNDS") and o.hide_render:
                continue  # cutters and guides
            if not o.visible_get():
                self.skipped.append(f"{o.name} (hidden)")
                continue
            self.obs.append(o)
        if not self.obs:
            raise ValueError("no visible mesh follows " + (f"rig {rig.name!r}" if rig else "these objects")
                             + (": skipped " + ", ".join(self.skipped[:4]) if self.skipped else ""))

    def _link(self, o):
        """(follows the rig?, 'skin' | bone name | None)"""
        rig = self.rig
        for m in o.modifiers:
            if m.type == "ARMATURE" and m.object == rig:
                return True, "skin" if m.show_viewport else None
        for q in [o] + _parents(o):  # held by a constraint instead of a parent
            for c in q.constraints:
                if c.enabled and c.influence > 0 and c.type in ("CHILD_OF", "COPY_TRANSFORMS", "COPY_LOCATION", "ARMATURE"):
                    to = [(x.target, x.subtarget) for x in c.targets] if c.type == "ARMATURE" else [(c.target, c.subtarget)]
                    for t, b in to:
                        if t == rig and b in rig.data.bones:
                            return True, ("bone", b)
        q = o
        while q.parent:
            if q.parent == rig:
                if q.parent_type == "BONE":
                    return True, ("bone", q.parent_bone)
                return True, "skin" if q.parent_type == "ARMATURE" and q == o else None
            q = q.parent
        return False, None

    def read(self):
        """World vertices of every evaluated mesh, in one array."""
        dg = bpy.context.evaluated_depsgraph_get()
        out = []
        for o in self.obs:
            e = o.evaluated_get(dg)
            me = e.data
            v = np.empty(len(me.vertices) * 3, np.float32)
            me.vertices.foreach_get("co", v)
            out.append(_apply(np.array(e.matrix_world, np.float64), v.reshape(-1, 3).astype(np.float64)))
        co = np.concatenate(out)
        if hasattr(self, "rest") and len(co) != len(self.rest):
            raise ValueError("the meshes change their number of vertices while the rig moves (a modifier after the Armature?): "
                             "apply it on a copy to test")
        return co

    def build(self):
        self._collect()
        rig = self.rig
        dg = bpy.context.evaluated_depsgraph_get()
        self.rest = self.read()
        if not np.isfinite(self.rest).all():
            raise ValueError("a mesh has invalid coordinates (NaN)")
        own, base = np.ones(len(self.rest), bool), 0
        for o in self.obs:
            n = len(o.evaluated_get(dg).data.vertices)
            own[base:base + n] = o not in self.around
            base += n
        self.own = own if own.any() else ~own
        own = self.rest[self.own]
        self.lo, self.hi = own.min(0), own.max(0)  # the size of the model, not of the place around it
        self.diag = max(float(np.linalg.norm(self.hi - self.lo)), 1e-6)
        self.tol = 0.003 * self.diag
        DIG[0] = max(2, int(math.ceil(-math.log10(0.002 * self.diag))))
        self.ground = 0.0 if -self.tol <= self.lo[2] <= 0.05 * self.diag else None  # only a model that stands on z=0 has a floor
        _, weld = np.unique(np.round(self.rest / (1e-5 * self.diag)).astype(np.int64), axis=0, return_inverse=True)
        self.weld = weld = weld.reshape(-1)
        bins, base = {}, 0
        self.unweighted, self.unweighted_at, over4, off1 = 0, None, 0, 0
        self.bone_ids = {b.name: i for i, b in enumerate(rig.data.bones)} if rig else {}
        names = list(self.bone_ids)
        self.glass = np.zeros(len(self.rest), bool)
        W1, WB, W2 = (np.full(len(self.rest), -1, np.int64), np.zeros(len(self.rest)), np.full(len(self.rest), -1, np.int64))
        for o in self.obs:
            e = o.evaluated_get(dg)
            me = e.data
            me.calc_loop_triangles()
            t = np.empty(len(me.loop_triangles) * 3, np.int32)
            me.loop_triangles.foreach_get("vertices", t)
            t = t.reshape(-1, 3).astype(np.int64)
            nv = len(me.vertices)
            see = [i for i, x in enumerate(o.material_slots) if _clear(x.material)]
            if see:
                mi = np.empty(len(me.loop_triangles), np.int32)
                me.loop_triangles.foreach_get("material_index", mi)
                self.glass[base + np.unique(t[np.isin(mi, see)])] = True
            link = self._link(o)[1] if rig else None
            if link == "skin":
                gmap = {g.index: self.bone_ids[g.name] for g in o.vertex_groups
                        if g.name in self.bone_ids and rig.data.bones[g.name].use_deform}
                got = 0
                for i, v in enumerate(me.vertices):
                    ws = sorted(((g.weight, gmap[g.group]) for g in v.groups if g.group in gmap and g.weight > 1e-4), reverse=True)
                    got += bool(v.groups)
                    s = sum(w for w, _ in ws)
                    if not ws:
                        self.unweighted += 1
                        if self.unweighted_at is None:
                            self.unweighted_at = self.rest[base + i]
                        continue
                    over4 += len(ws) > 4
                    off1 += abs(s - 1) > 0.1
                    W1[base + i], WB[base + i] = ws[0][1], ws[0][0] / s
                    if len(ws) > 1:
                        W2[base + i] = ws[1][1]
                if not got and nv and len(o.vertex_groups):
                    raise ValueError(f"{o.name}: a modifier drops the vertex groups, so its parts cannot be told apart")
                a = W1[base + t]
                same = (a[:, 0] == a[:, 1]) & (a[:, 1] == a[:, 2])
                rigid = same & (WB[base + t].min(1) >= 0.9) & (a[:, 0] >= 0)
                for i in np.unique(a[rigid, 0]):
                    bins.setdefault((names[i],), []).append(base + t[rigid & (a[:, 0] == i)])
                loose = np.nonzero(~rigid & (a >= 0).any(1))[0]
                for f in loose.tolist():
                    vs = base + t[f]
                    score = {}
                    for q in vs.tolist():
                        if W1[q] >= 0:
                            score[W1[q]] = score.get(W1[q], 0) + WB[q]
                        if W2[q] >= 0:
                            score[W2[q]] = score.get(W2[q], 0) + 1 - WB[q]
                    top = sorted(score, key=score.get, reverse=True)[:2]
                    bins.setdefault(tuple(sorted(names[x] for x in top)) + ("~",), []).append(vs[None])
                dead = ~rigid & (a < 0).all(1)
                if dead.any():
                    bins.setdefault((None, o.name + " (no weights)"), []).append(base + t[dead])
            elif isinstance(link, tuple):
                bins.setdefault((link[1],), []).append(base + t)
            elif rig is None:
                m = next((p.name for p in [o] + _parents(o) if p.name in self.movers), None)
                bins.setdefault((m,) if m else (None, o.name), []).append(base + t)
            else:
                bins.setdefault((None, o.name), []).append(base + t)
            base += nv
        if self.unweighted:
            self.notes["weights"] = f"{self.unweighted} vert{'s' if self.unweighted != 1 else ''} no bone moves, rest {_p3(self.unweighted_at)}"
        extra = [f"{n} verts {txt}" for n, txt in ((over4, "with more than 4 bones"), (off1, "whose weights do not add up to 1")) if n]
        if extra:
            self.notes["note"] = "; ".join(extra)
        self.parts = []
        for k, t in bins.items():
            t = np.concatenate(t)
            if k[-1] == "~":
                own = k[:-1]
                p = Part("~".join(own), set(own), False, t, None)
            elif k[0] is None:
                p = Part(k[1], {k[1]}, True, t, None)
            else:  # loose parts with every weight at 1 move as one solid; the rest of this bone bends a little
                solid = (WB[t] > 0.999).all(1) | (W1[t] < 0).all(1)
                isl = _islands(t, weld)
                firm = np.ones(int(isl.max()) + 1, bool)
                np.logical_and.at(firm, isl, solid)
                for q, rigid in ((t[firm[isl]], True), (t[~firm[isl]], False)):
                    if len(q):
                        p = Part(k[0], {k[0]}, rigid, q, k[0] if rigid else None)
                        p.prepare(self.rest, weld)
                        self.parts.append(p)
                continue
            p.prepare(self.rest, weld)
            self.parts.append(p)
        self.rest_m = self._matrices()
        self._skin_setup()
        # an export rig keeps its bones flat under the root: neighbours are then the bones that meet at a joint
        self.meet = {}
        if rig:
            have = [n for n in {n for p in self.parts for n in p.owners} if n in rig.data.bones]
            W = rig.matrix_world
            ends = {n: (np.array(W @ rig.data.bones[n].head_local), np.array(W @ rig.data.bones[n].tail_local)) for n in have}
            for x in have:
                for y in have:
                    if x != y and np.linalg.norm(ends[x][0] - ends[y][1]) < 2 * self.tol:
                        self.meet[(x, y)] = self.meet[(y, x)] = x

    def _matrices(self):
        """World 4x4 of every bone (from rest) or moving object."""
        dg = bpy.context.evaluated_depsgraph_get()
        if self.rig is not None:
            r = self.rig.evaluated_get(dg)
            W = np.array(r.matrix_world, np.float64)
            return {b.name: W @ np.array(b.matrix, np.float64) for b in r.pose.bones}
        return {n: np.array(bpy.data.objects[n].evaluated_get(dg).matrix_world, np.float64) for n in self.movers}

    def _skin_setup(self):
        soft = [p.tris for p in self.parts if not p.rigid]
        self.soft = np.concatenate(soft) if soft else np.zeros((0, 3), np.int64)
        self.soft_name = np.concatenate([np.full(len(p.tris), i) for i, p in enumerate(self.parts) if not p.rigid]) if soft else np.zeros(0, int)
        t = self.rest[self.soft]
        self.soft_len = np.linalg.norm(t - np.roll(t, -1, 1), axis=2)
        self.soft_area = np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)

    # ---- who is whose neighbour
    def parent_of(self, name):
        """Nearest ancestor that carries faces."""
        have = {n for p in self.parts for n in p.owners if len(p.owners) == 1 and (p.mover or self.rig is not None)}
        if self.rig is not None:
            b = self.rig.data.bones.get(name)
            b = b.parent if b else None
            while b is not None and b.name not in have:
                b = b.parent
            return b.name if b else None
        return next((q.name for q in _parents(bpy.data.objects[name]) if q.name in have), None)

    def joint(self, a, b, M):
        """(world position of the joint, axis they turned about since rest or None, angle, is a the child?) when the two parts are neighbours."""
        who = self.links.get((id(a), id(b)), 0)
        if who == 0:
            who = self.links[(id(a), id(b))] = self._neighbours(a, b)
        if who is None or who[0] not in M:
            return None
        n, up = who
        D = M[n] @ _inv(self.rest_m[n])
        U = M[up] @ _inv(self.rest_m[up]) if up in M else np.eye(4)
        R = _inv(U)[:3, :3] @ D[:3, :3]
        ax = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
        if np.linalg.norm(ax) < 0.01:  # not turned, or half a turn
            val, vec = np.linalg.eigh((R + R.T) / 2)
            ax = vec[:, 2] if val[0] < 0 else None
        if ax is not None:
            ax = U[:3, :3] @ ax
            ax = ax / max(np.linalg.norm(ax), 1e-30)
        return M[n][:3, 3], ax, math.acos(max(-1.0, min(1.0, (np.trace(R) / max(abs(np.linalg.det(R)), 1e-30) ** (1 / 3) - 1) / 2))), n in a.owners

    def _neighbours(self, a, b):
        """(child bone, parent bone) or None"""
        for x, y in ((a, b), (b, a)):
            for n in sorted(x.owners):
                if n not in self.rest_m:
                    continue
                up = self.parent_of(n)
                if up in y.owners or up is None and self.rig is None and y.mover is None:
                    return n, up
        for x in sorted(a.owners):
            for y in sorted(b.owners):
                if (x, y) in self.meet:
                    n = self.meet[(x, y)]
                    return n, y if n == x else x
        return None

    def subtree(self, name):
        if name not in self.trees:
            self.trees[name] = self._subtree(name)
        return self.trees[name]

    def _subtree(self, name):
        if self.rig is not None:
            return {name} | {b.name for b in self.rig.data.bones[name].children_recursive}
        return {n for n in self.movers if n == name or bpy.data.objects[name] in _parents(bpy.data.objects[n])}


def _parents(o):
    out = []
    while o.parent:
        o = o.parent
        out.append(o)
    return out


# ---------------------------------------------------------------- judging one pose
class Judge:
    def __init__(self, model):
        self.m, self.tol = model, model.tol
        self.fits, self.cross, self.joints, self.light, self.open = {}, {}, {}, {}, {}
        self.low, self.skin, self.bad_rest, self.spots = {}, {}, {}, {}
        self.cache, self.n_fits, self.serial = {}, 0, 0
        self.gone, self.sweeps, self.clouds, self.t_end, self.late = set(), {}, {}, math.inf, False
        self.exact, self.deepest, self.low_fault, self.pinched, self.opens = False, 0.0, False, {}, {}
        self.bare = {}  # (pair, loose solids) with a head pushed in -> was that head in the open at rest?
        self.sunk = []  # (the frames of one pose, what went in whole in it), the last few
        self.unmoved = None, {}  # (the frames of one pose, the same without the shift of a joint)
        self.shallow, self.over, self.hid, self.samples = {}, {}, {}, {}
        P = model.parts
        n = len(P)
        self.allow, self.seams = np.zeros((n, n), bool), {}
        for i in range(n):
            for j in range(i + 1, n):
                a, b = P[i], P[j]
                still = a.mover is None and b.mover is None and a.rigid and b.rigid
                self.allow[i, j] = not (still or a.owners <= b.owners or b.owners <= a.owners)
                if self.allow[i, j] and a.owners & b.owners:
                    self.seams[(i, j)] = self._seam(a, b)
        self.at_rest(model.rest)

    def _seam(self, a, b):
        """Two skins that share a bone (both thighs and the hips): the faces around their common edge do not count."""
        w = self.m.weld
        out = []
        both = np.intersect1d(w[a.verts], w[b.verts])
        for p in (a, b):
            f = w[p.tris]
            near = np.isin(f, both).any(1)
            for _ in range(2):
                near = np.isin(f, np.unique(f[near])).any(1) if near.any() else near
            out.append(~near)
        return out if len(both) else None

    def frames(self, co, M):
        """Per part, the 4x4 that takes its rest place to this pose; None when it bends. What is scaled to nothing is `gone`."""
        out, self.gone = [], set()
        for i, p in enumerate(self.m.parts):
            v = p.verts if len(p.verts) < 400 else p.verts[:: len(p.verts) // 200]
            b = co[v]
            if (b.max(0) - b.min(0)).max() < 1e-3 * p.size[2]:
                self.gone.add(i)
                out.append(None)
                continue
            if p.rigid:
                T = M[p.mover] @ _inv(self.m.rest_m[p.mover]) if p.mover in M else np.eye(4)
                if abs(np.linalg.det(T[:3, :3])) > 1e-9 and np.abs(_apply(T, self.m.rest[v]) - b).max() < self.tol * 0.05:
                    out.append(T)
                    continue
                # carried by something else (a constraint, a modifier): is it still one rigid piece?
                a = self.m.rest[v]
                ca, cb = a.mean(0), b.mean(0)
                U, _, Vt = np.linalg.svd((a - ca).T @ (b - cb))
                R = (U @ np.diag([1, 1, np.sign(np.linalg.det(U @ Vt)) or 1]) @ Vt).T
                T = np.eye(4)
                T[:3, :3], T[:3, 3] = R, cb - R @ ca
                out.append(T if np.abs(_apply(T, a) - b).max() < self.tol * 0.05 else None)
            else:
                out.append(None)
        return out

    def pairs(self, co):
        P = self.m.parts
        lo = np.array([co[p.verts].min(0) for p in P])
        hi = np.array([co[p.verts].max(0) for p in P])
        ok = self.allow & (lo[:, None] <= hi[None]).all(2) & (hi[:, None] >= lo[None]).all(2)
        for g in self.gone:
            ok[g] = ok[:, g] = False
        return [(int(i), int(j)) for i, j in zip(*np.nonzero(ok))]

    def at_rest(self, co):
        P, eye = self.m.parts, np.eye(4)
        self.house, self.touch, self.rest_gap = {}, set(), {}
        self.marks, self.holes, self.slid_in, self.points, self.lines = {}, {}, {}, {}, {}
        for i, j in self.pairs(co):
            a, b = P[i], P[j]
            inside = self._housed(a, b)
            self.house.update({(i, j) + k: v for k, v in inside.items()})
            got, cut = contact(a, b, a.home, b.home, eye if a.rigid else None, eye if b.rigid else None, self.tol, self.seams.get((i, j)), inside)
            if cut:
                self.m.cut.add(f"{a.name}>{b.name}: too many faces")
            less = None
            for k, c in got.items():
                pts = np.concatenate([c[0], c[4]])
                h = len(c[0]) // 2
                if h:
                    self.marks[(i, j) + k] = (c[0][:h], c[2][:h], c[2][h:])
                    self.lines[(i, j) + k] = (c[0].min(0) - 2 * self.tol, c[0].max(0) + 2 * self.tol)
                d = depth_of(c)
                if d > self.tol and k not in inside:  # faces in the same plane may read as deep: measure again a hair apart
                    if less is None:
                        less = contact(a, b, a.inset(a.home, self.tol), b.home, None, None, self.tol, self.seams.get((i, j)), inside)[0]
                    d = min(d, depth_of(less[k]) + 2 * self.tol) if k in less else 0.0
                self.fits[(i, j) + k] = (d, pts.min(0) - 2 * self.tol, pts.max(0) + 2 * self.tol)
                if d > self.tol and k not in inside and not self.m.joint(a, b, self.m.rest_m) and self._apart(a, b) > 2:
                    n = f"{a.name}>{b.name}"
                    self.bad_rest[n] = max(self.bad_rest.get(n, 0), d)
            if got:
                self.touch.add((i, j))
        self.n_fits = len(self.fits)
        # neighbours that meet at their joint, with a small gap or none: measured, not left to rounding
        for i in range(len(P)):
            for j in range(i + 1, len(P)):
                near = self.allow[i, j] and self.m.joint(P[i], P[j], self.m.rest_m)
                if near:
                    r = 2 * min(P[i].size[1], P[j].size[1])
                    meet = [v for k, v in self.fits.items() if k[:2] == (i, j)]  # they cut each other there: no gap to measure
                    most = max(2 * self.tol, 0.05 * min(P[i].size[0], P[j].size[0]))
                    if (P[i].home.min(0) - most > P[j].home.max(0)).any() or (P[j].home.min(0) - most > P[i].home.max(0)).any():
                        continue
                    g = 0.0 if any(np.linalg.norm(np.clip(near[0], lo, hi) - near[0]) < r for _, lo, hi in meet) else self._gap(P[i], P[j], co, near[0], most=most)
                    if g is not None and g <= most:
                        self.touch.add((i, j))
                        if P[i].rigid and P[j].rigid:
                            self.rest_gap[(i, j)] = g

    def _housed(self, a, b):
        """Loose parts that are mostly inside another one at rest (a rod in its cylinder, a lever under a canopy):
        {(ia, ib): 1 when a's is inside, 2 when b's}"""
        (la, ha), (lb, hb) = a.boxes(a.home), b.boxes(b.home)
        out = {}
        for src, dst, sl, sh, dl, dh, way in ((a, b, la, ha, lb, hb, 1), (b, a, lb, hb, la, ha, 2)):
            size = np.maximum(sh - sl, 1e-12)[:, None]
            part = (np.minimum(sh[:, None], dh[None]) - np.maximum(sl[:, None], dl[None])) / size
            for x, y in zip(*np.nonzero((part >= 0.45).all(2) & dst.closed[None])):
                k = (int(x), int(y)) if way == 1 else (int(y), int(x))
                if k in out:
                    continue
                faces = np.nonzero(src.isl == x)[0]
                t = src.home[src.lt[faces]]
                area = np.cumsum(np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1))
                on = np.searchsorted(area / max(area[-1], 1e-30), (np.arange(64) + 0.5) / 64).clip(0, len(t) - 1)  # evenly over the surface
                q = np.einsum("nk,nkd->nd", SPREAD, t[on])
                tree, reach, n, m = dst.tree(int(y), dst.home, True), float(np.linalg.norm(dh[y] - dl[y])) * 2 + 1.0, 0, 0
                for l in q.tolist():
                    l = Vector(l)
                    near = tree.find_nearest(l)
                    if near[0] is not None and near[3] > self.tol * 0.05:  # on the surface: says nothing
                        m += 1
                        n += _inside(tree, l, reach)
                if m and n >= 0.5 * m:
                    out[k] = way
        return out

    def _hole(self, i, j, k, way):
        """The part that sits in the other one (a rod, a magazine, a button): the ways it could slide, and for each the mouths
        where it goes through the surface, with the section that is there at rest."""
        key = (i, j) + k + (way,)
        if key in self.holes:
            return self.holes[key]
        P, tol = self.m.parts, self.tol
        src, dst, si, di = (P[i], P[j], *k) if way == 1 else (P[j], P[i], k[1], k[0])
        q = src.home[src.isl_verts[si]]
        c = (q.min(0) + q.max(0)) / 2
        val, vec = np.linalg.eigh((q - c).T @ (q - c))
        size = [float(np.ptp(q @ vec[:, x])) for x in range(3)]
        tree, out_way = dst.tree(di, dst.home, True), dst.side[di]
        far = 1e3 * self.m.diag + 1

        def sunk(v, frame=False):
            """Is this point in the other part (or in a loose solid next to it: a frame of several boxes)?"""
            if (tree.find_nearest(v)[3] or 0.0) <= tol or _inside(tree, v, far):
                return True
            if frame:
                lo, hi = self._boxes(dst)
                for x in np.nonzero(((lo <= v) & (hi >= v)).all(1))[0]:
                    if x != di and dst.closed[x] and _inside(dst.tree(int(x), dst.home, True), v, far):
                        return True
            return False
        cuts, level = (i, j) + k in self.marks, False
        if cuts:
            p, nA, nB = self.marks[(i, j) + k]
            n = (nB if way == 1 else nA) * out_way
            body = src.tree(si, src.home, True)  # a rim that only lies on the surface does not go on inside: no hole there
            on = np.array([(body.find_nearest(v)[3] or 0.0) < 3.6 * tol for v in (p - n * 4 * tol).tolist()], bool)
            p, n, cuts = p[on], n[on], bool(on.any())
        if not cuts:  # nothing of it comes through: what counts is the surface it is level with, or the nearest one
            near = [tree.find_nearest(v) for v in q[:: max(1, len(q) // 200)].tolist()]
            near = [(x[3], np.array(x[0]), np.array(x[1]) * out_way) for x in near if x[0] is not None]
            near = [x for x in near if (c - x[1]) @ x[2] < 0]
            first = min((x[0] for x in near), default=0.0)
            level = bool(near) and first <= tol
            near = [x for x in near if x[0] <= max(tol, first * 1.1)]
            p, n = np.array([x[1] for x in near]).reshape(-1, 3), np.array([x[2] for x in near]).reshape(-1, 3)
        ways = [vec[:, 2]] if size[2] > 1.15 * size[1] else []
        if ways and len(n):  # a handle on one side tilts the long axis: the hole runs square to the flat face it goes through
            same = n[np.abs(n @ ways[0]) > 0.985]
            if len(same) and np.abs(same @ same[0]).min() > 0.9999:
                ways = [same[0]] + (ways if abs(float(same[0] @ ways[0])) < 0.9999 else [])  # a barrel that leans slides along itself
        for x in n:
            if len(ways) < 4 and all(abs(x @ y) < 0.985 for y in ways):
                ways.append(x)
        out = []
        for ax in ways or [vec[:, 2]]:
            e = _unit(_cross(ax, np.eye(3)[int(np.abs(ax).argmin())]))
            g = _cross(ax, e)
            flat, z = np.stack([(q - c) @ e, (q - c) @ g], 1), (q - c) @ ax
            mouths = []  # [way out, lowest, highest: along that way, points of the section, those at the surface alone]
            if cuts:
                for w in (1, -1):
                    s = n @ ax * w > 0.3
                    if s.any():
                        at = (p[s] - c) @ ax * w
                        sec = np.stack([(p[s] - c) @ e, (p[s] - c) @ g], 1)
                        mouths.append([w, float(at.min()), float(at.max()), sec, sec])
                for x in list(mouths):  # rounding: only some edges of a level end leave a mark
                    if len(mouths) == 2 and abs(float((z * x[0]).max()) - x[2]) <= 2 * tol:
                        mouths = [y for y in mouths if y is not x]
                if len(mouths) == 1:  # the other end may be level with the surface: it comes out there
                    w = -mouths[0][0]
                    top = float((z * w).max())
                    end = z * w > top - 2 * tol
                    near = [tree.find_nearest(v) for v in [q[end].mean(0).tolist(), *q[end].tolist()]]
                    if all(x[0] is not None and x[3] <= 2 * tol for x in near) and float(np.array(near[0][1]) @ ax) * w * out_way > 0.9:
                        mouths.append([w, top, top, flat[end], flat[end]])
                within = np.ones(len(q), bool)
                for x in mouths:
                    within &= z * x[0] < x[2] - tol
                for x in mouths:  # what is inside at rest may come out by it too (a spike is wider below)
                    x[3] = np.concatenate([x[3], flat[within]])
            else:
                reach, hits = float(np.linalg.norm(dst.home.max(0) - dst.home.min(0))) * 2 + 1.0, []
                for w, half in ((1, float(z.max())), (-1, float(-z.min()))):
                    hit = tree.ray_cast(Vector(c), Vector(ax * w), reach)
                    if hit[0] is not None and hit[3] - half <= (1.5 * tol if level else max(4 * tol, half)):
                        hits.append((hit[3] - half, w, hit[3]))
                for d, w, at in hits:
                    if d <= max(1.1 * min(hits)[0], min(hits)[0]) + tol:
                        end = z * w > (z * w).max() - 2 * tol
                        mouths.append([w, at, at, flat, flat[end]])
            if not mouths:
                continue
            hole = {"ax": ax, "e": e, "g": g, "len": float(np.ptp(z)), "mouths": [], "in": None}
            around = cuts  # does the other part go all around it? (a groove, a corner that is cut is no hole)
            for w, lo, hi, sec, rim in mouths:
                t = min(ANG, key=lambda t: np.ptp(sec @ (math.cos(t), math.sin(t))) * np.ptp(sec @ (-math.sin(t), math.cos(t))))
                turn = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
                a = sec @ turn
                mid, half = (a.min(0) + a.max(0)) / 2, np.ptp(a, axis=0) / 2
                r = float(np.linalg.norm(a - mid, axis=1).max())
                wide = min(float(((a - mid) @ (math.cos(x), math.sin(x))).max()) for x in np.linspace(0, math.tau, 48, endpoint=False))
                if around:
                    all_ = np.sort(np.arctan2(*((a - mid) / np.maximum(half, 1e-30)).T))
                    around = half.min() > 2 * tol and float(np.diff(np.r_[all_, all_[0] + math.tau]).max()) < 2.6
                hole["mouths"].append({"out": w, "lo": lo, "hi": hi, "turn": turn, "mid": mid, "half": half, "r": r, "round": wide > 0.85 * r, "width": float(half.min()) * 2,
                                       "rim": float(np.linalg.norm(rim @ turn - mid, axis=1).max())})
            m = hole["mouths"][0]
            off = m["turn"] @ m["mid"]
            hole["c"] = c + e * off[0] + g * off[1]  # on the axis of the hole, wherever a handle or a crank puts the middle of the part
            hole["z"] = float(c @ ax)
            for x in hole["mouths"]:  # each section seen from that axis
                x["mid"] = x["mid"] - off @ x["turn"]
            for m in hole["mouths"]:  # how far one whole end is inside
                end = q[z * m["out"] < (z * m["out"]).min() + 0.02 * max(np.ptp(z), 1e-12)]
                deep = m["lo"] - float((z * m["out"]).min())
                need = max(4 * tol, 0.04 * np.ptp(z))
                end = end[:: max(1, len(end) // 12)]
                if deep > tol and _inside(tree, Vector(end.mean(0)), far) and all(sunk(Vector(v), True) for v in end.tolist()):
                    if deep >= need:
                        hole["in"] = m["out"]
                    else:
                        hole["need"] = (m["out"], deep, need)
            hole["through"] = around and {m["out"] for m in hole["mouths"]} == {1, -1}
            out.append(hole)
        self.holes[key] = out
        return out

    def _slide(self, i, j, k, way, Ta, Tb, sure, through=False):
        """Does the part only go in and out by the hole it already has (or turn in it)? None: no. Else (the test for points of
        contact that are nothing but that hole, what was pushed in and does not fit it: None or (depth, point at rest, where it went in: a point of the other part at rest)).
        sure: most of it is inside at rest. through: it shows on both sides."""
        P = self.m.parts
        rel = _inv(Tb) @ Ta if way == 1 else _inv(Ta) @ Tb
        R = rel[:3, :3] / max(abs(np.linalg.det(rel[:3, :3])), 1e-30) ** (1 / 3)
        turned = math.acos(max(-1.0, min(1.0, (np.trace(R) - 1) / 2))) > 0.035
        src, dst, si, di = (P[i], P[j], *k) if way == 1 else (P[j], P[i], k[1], k[0])
        best = None
        for h in self._hole(i, j, k, way):
            if through and (not h["through"] or turned and not all(m["round"] for m in h["mouths"])) or not through and not sure and h["in"] is None and "need" not in h:
                continue
            t = _apply(rel, h["c"][None])[0] - h["c"]
            far = float(np.linalg.norm(t))
            lean = math.acos(min(1.0, max(-1.0, float(h["ax"] @ R @ h["ax"]))))
            along = 1.0 if far <= self.tol else abs(float(t @ h["ax"])) / far
            if lean < 0.035 and along > 0.985:
                if not sure and h["in"] is None and not through:  # too little of it is inside to tell a slide from a part that is pushed in
                    if float(t @ h["ax"]) * h["need"][0] < -self.tol:
                        self.shallow[f"{src.name} into {dst.name}"] = h["need"][1:]
                elif best is None or along > best[0]:
                    best = (along, h, lean, t)
        if best is None:
            return None
        _, h, lean, t = best
        slack, far = 2 * self.tol + lean * h["len"], 1e3 * self.m.diag + 1
        body, solid = src.tree(si, src.home, True), dst.tree(di, dst.home, True)

        def off(x, w, under=slack + self.tol):
            """How far points on the other part's surface are from the hole: the space this one filled at rest, just below there."""
            near = [(v, body.find_nearest(v)[3]) for v in map(Vector, (x - h["ax"] * w * under).tolist())]
            return np.array([0.0 if d is None or d <= slack or _inside(body, v, far) else d for v, d in near])

        def twisted(x, w):
            """Do they all fit that hole turned by one angle? The flutes of a drill, a twisted bar."""
            d = x - h["c"]
            up = (d @ h["ax"])[:, None] * h["ax"]
            flat = d - up
            side = np.cross(h["ax"], flat)
            if len(x) > 40:
                keep = np.argsort(-np.linalg.norm(flat, axis=1))[:: max(1, len(x) // 40)]
                up, flat, side = up[keep], flat[keep], side[keep]
            for a in np.radians(np.arange(5, 360, 5)):
                q = h["c"] + up + flat * math.cos(a) + side * math.sin(a)
                if all(off(q[n:n + 1], w)[0] <= 0 for n in range(len(q))):
                    return True
            return False

        def outline(z, w, at):
            """The section of the part at rest at this height (a hair inside), turned with it and moved to where it went in."""
            t = src.home[src.lt[src.isl == si]]
            s = t @ h["ax"] - h["z"] - (z - w * 2 * self.tol)
            got = []
            for a, b in ((0, 1), (1, 2), (2, 0)):
                e = np.nonzero(s[:, a] * s[:, b] < 0)[0]
                got.append(t[e, a] + (t[e, b] - t[e, a]) * (s[e, a] / (s[e, a] - s[e, b]))[:, None])
            got = _apply(rel, np.concatenate(got))
            return list(got + h["ax"] * ((at - got) @ h["ax"])[:, None])

        def fits(m, x, rim=False):
            """How far points (seen along the axis) are outside the section of this mouth."""
            q = x @ m["turn"] - m["mid"]
            if turned or m["round"]:
                return np.linalg.norm(q, axis=1) - (m["rim"] if rim else m["r"])
            return (np.abs(q) - m["half"]).max(1)

        def seen(p):
            d = p - h["c"]
            return np.stack([d @ h["e"], d @ h["g"]], 1), p @ h["ax"] - h["z"]
        q = src.home[src.isl_verts[si]]
        (_, z0), (_, z1) = seen(q), seen(_apply(rel, q))
        stuck, gone = None, 0.0
        for m in h["mouths"]:
            w, low = m["out"], m["lo"]
            if float(t @ h["ax"]) * w < -self.tol and (stuck is None):  # a head, a cap or a handle that followed the rod into the body
                x = self._sample(src, si)
                y = _apply(rel, x)
                deep = low - seen(y)[1] * w
                bad = np.nonzero((seen(x)[1] * w > low - self.tol) & (deep > self.tol))[0]
                into, fine = [], []
                for n in bad[np.argsort(-deep[bad])][:: max(1, len(bad) // 40)]:
                    v = Vector(y[n] + h["ax"] * w * 2 * self.tol)  # from a hair back: it may have come as far as the other surface
                    if not _inside(solid, v, far):
                        continue
                    out = solid.ray_cast(v, Vector(h["ax"] * w), far)[0]  # where it went in
                    if out is None:
                        continue
                    out = np.array(out)[None]
                    d = off(out, w)[0]
                    d = float(min(max(d, off(out, w, slack + deep[n])[0]), deep[n])) if d else 0.0
                    if d > self.tol and not (turned and fits(m, seen(out)[0], True)[0] <= slack):
                        into.append((d, n, out[0]))
                    elif not d:
                        fine.append((round(float(seen(x[n][None])[1][0]) / self.tol), out[0]))
                level = np.round(np.array([seen(x[n][None])[1][0] for _, n, _ in into]) / self.tol)
                for z in np.unique(level):  # what went in at the same moment, at one angle: a screw turns as it goes, a disc fits at none
                    some = [q_ for q_, y_ in zip(into, level) if y_ == z]
                    whole = [q_[2] for q_ in some] + [o_ for y_, o_ in fine if y_ == z] + outline(z * self.tol, w, some[0][2])
                    if not twisted(np.array(whole), w):  # the whole section, not only what does not fit
                        d, n, out = max(some, key=lambda q_: q_[0])
                        if stuck is None or d > stuck[0]:
                            stuck = (d, x[n], out)
            if sure and (z0 * w).max() > m["hi"] + 2 * self.tol and (z1 * w).max() < low - 2 * self.tol:
                gone = max(gone, float(-(t @ h["ax"]) * w))  # nothing of it is left outside
        if stuck and (i, j) + k not in self.bare:
            v = Vector(stuck[1])
            self.bare[(i, j) + k] = not any(p.closed[y] and _inside(p.tree(y, p.home, True), v, far) for p in P if p is not src
                                            for y in np.nonzero(((self._boxes(p)[0] <= v) & (self._boxes(p)[1] >= v)).all(1))[0].tolist())
        into = gone if sure else -float(t @ h["ax"]) * (h["in"] or 0)
        if into > 2 * self.tol and not stuck:
            n = f"{src.name} into {dst.name}"
            self.slid_in[n] = max(self.slid_in.get(n, 0.0), into)
        T, side = (Tb if way == 1 else Ta), dst.side[di]

        def ours(p, nA, nB):
            p = _apply(_inv(T), p)
            x, z = seen(p)
            n = (nB if way == 1 else nA) @ T[:3, :3] * side @ h["ax"]
            ok = np.zeros(len(p), bool)
            for m in h["mouths"]:
                w, g = m["out"], slack + 0.25 * m["width"]
                at = (n * w > 0.1) & (z * w >= m["lo"] - g) & (z * w <= m["hi"] + g)
                if float(t @ h["ax"]) * w > self.tol:  # on its way out: what is inside may be wider than the hole
                    ok |= at & (fits(m, x) <= slack)
                elif turned:
                    ok |= at & (fits(m, x, True) <= slack)
                every = np.nonzero(at)[0]
                at = np.nonzero(at & ~ok)[0]
                ok[at] = off(p[at], w) <= 0
                rest = at[~ok[at]]
                if len(rest) and twisted(p[every], w):
                    ok[rest] = True
            return ok
        return ours, stuck

    def _sample(self, part, x):
        """Corners of a loose part, and the middles of its big faces and their edges."""
        key = (id(part), x)
        if key not in self.samples:
            v, t = part.home[part.isl_verts[x]], part.home[part.lt[part.big[x]]]
            self.samples[key] = np.concatenate([v[:: max(1, len(v) // 400)], t.mean(1), ((t + np.roll(t, -1, 1)) / 2).reshape(-1, 3)])
        return self.samples[key]

    def _apart(self, a, b):
        """Steps between two parts in the skeleton."""
        def up(n):
            out = [n]
            while out[-1] is not None and len(out) < 99:
                out.append(self.m.parent_of(out[-1]))
            return out[:-1]
        best = 99
        for x in a.owners:
            for y in b.owners:
                if x not in self.m.rest_m or y not in self.m.rest_m:
                    continue
                ux, uy = up(x), up(y)
                best = min([best] + [ux.index(q) + uy.index(q) for q in ux if q in uy])
        return best

    def pair(self, i, j, co, F, M):
        """[(verdict, depth, point in a at rest, point in b at rest, world point)] for two parts in this pose, and how
        deep they touch (0: they do not)."""
        P = self.m.parts
        a, b, Ta, Tb = P[i], P[j], F[i], F[j]
        key = None
        if Ta is not None and Tb is not None:
            key = (_inv(Tb) @ Ta)[:3].ravel() / np.tile([1, 1, 1, self.m.diag], 3)
            old = self.cache.setdefault((i, j), ([], []))
            same = np.nonzero(np.abs(np.array(old[0]) - key).max(1) < 5e-5)[0] if old[0] else ()
            hit = old[1][same[0]] if len(same) else None  # the same place of one against the other: already judged
            if hit is not None:
                return [(v, d, pa, pb, _apply(Ta, pa[None])[0], k, None if q is None else _apply(Tb, q)) for v, d, pa, pb, k, q in hit[0]], hit[1]
        near = self.m.joint(a, b, M)
        world = np.eye(4)
        if key is not None and abs(np.linalg.det(Tb[:3, :3]) - 1) < 1e-4:
            world, to_b = Tb, _inv(Tb)
            Ta, Tb = to_b @ Ta, np.eye(4)
            va, vb = _apply(Ta, a.home), b.home
            near = near and (_apply(to_b, near[0][None])[0], None if near[1] is None else to_b[:3, :3] @ near[1], *near[2:])
        else:
            va = _apply(Ta, a.home) if Ta is not None else co[a.verts]
            vb = _apply(Tb, b.home) if Tb is not None else co[b.verts]
        housed = {k[2:]: v for k, v in self.house.items() if k[:2] == (i, j)} if self.house else {}
        got, cut = contact(a, b, va, vb, Ta, Tb, self.tol, self.seams.get((i, j)), housed)
        if cut:
            self.m.cut.add(f"{a.name}>{b.name}: too many faces")
        out, tol = [], self.tol

        def back(p, T, part):
            if T is not None:
                return _apply(_inv(T), p)
            v = va if part is a else vb
            return np.array([part.home[int(((v - x) ** 2).sum(1).argmin())] for x in p]).reshape(-1, 3)
        small = reach = 0.0
        if near is not None:
            def own(T, part):  # the axis as the part sees it at rest
                return near[1] if T is None or near[1] is None else _unit(_inv(T)[:3, :3] @ near[1])
            wa, wb = a.span(own(Ta, a)), b.span(own(Tb, b))
            small = min(wa, 2.5 * wb) if near[3] else min(wb, 2.5 * wa)  # the width of what turns
            reach = small * min(max(0.75, 0.56 / max(math.cos(near[2] / 2), 0.1)), 1.3)  # the inner corner of two blocks at this angle

        def at_joint(p):
            """Points within the thickness of the thinner part around the joint: there neighbours may sink a little."""
            if near is None or not len(p):
                return np.zeros(len(p), bool)
            q = p - near[0]
            if near[1] is not None:
                q = q - (q @ near[1])[:, None] * near[1]
            return np.linalg.norm(q, axis=1) < reach

        turn = None if Ta is None or Tb is None else (_inv(Tb) @ Ta)[:3, :3]
        slides = turn is not None and np.trace(turn) > 2.9988 and abs(np.linalg.det(turn) - 1) < 1e-3  # it moves without turning

        def past(k, c, h, in_a, in_b):
            """Points that count as the fit at rest, but are on a side of the other part it did not touch then: it went past an edge."""
            out = np.zeros(len(in_a), bool)
            if slides and h and (i, j) + k in self.marks:
                _, ra, rb = self.marks[(i, j) + k]
                for inside, other, n, T, r in ((in_a, in_b, c[2][h:], Tb, rb), (in_b, in_a, c[2][:h], Ta, ra)):
                    n = n @ T[:3, :3]
                    out[: 2 * h] |= np.tile((n @ r[:: max(1, len(r) // 60)].T).max(1) < 0.64, 2) & inside[: 2 * h] & ~other[: 2 * h]
            return out

        holes = {}

        def pushed(s, way):  # (depth, where that corner is, where it went in)
            own, other = (Ta, Tb) if way == 1 else (Tb, Ta)
            return s[0], _apply(own, s[1][None])[0], _apply(other, s[2][None])[0]

        def hole(k):
            """None: the part does not slide in a hole of its own. Else (what tells that hole from real contact, does only its
            section count?, what was pushed in and does not fit)"""
            if k not in holes:
                holes[k] = None
                if Ta is not None and Tb is not None:
                    if k in housed:
                        test = self._slide(i, j, k, housed[k], Ta, Tb, True)
                        holes[k] = test and (test[0], housed[k], test[1] and pushed(test[1], housed[k]))
                    elif (i, j) + k in self.marks:
                        for way, part, x, through in ((1, b, k[1], False), (2, a, k[0], False), (1, b, k[1], True), (2, a, k[0], True)):
                            test = part.closed[x] and self._slide(i, j, k, way, Ta, Tb, False, through)
                            if test:
                                holes[k] = (test[0], way if through else 0, test[1] and pushed(test[1], way))
                                break
            return holes[k]

        def verdict(k, c, less=0.0):
            """(verdict, depth, where) of one pair of loose parts, or None. A crossing has a fourth: the points that show it"""
            d0, lo, hi = self.fits.get((i, j) + k, (None, None, None))
            slide, h = hole(k), len(c[0]) // 2
            if slide and slide[2]:
                return "cross", slide[2][0], slide[2][1], slide[2][2][None]
            keep = np.ones(h, bool)
            if slide:
                keep = ~slide[0](c[0][:h], c[2][:h], c[2][h:]) if h else np.zeros(0, bool)
                if not keep.any():
                    return None
                if slide[1]:  # it comes out somewhere else
                    keep = np.r_[keep, keep]
                    c = [x[keep] for x in c[:4]] + [np.zeros((0, 3)), np.zeros(0)]
                    p, most = c[0], max(tol - less, 0.25 * tol)
                    if d0 is not None:
                        q = back(p, Tb, b) if slide[1] == 1 else back(p, Ta, a)
                        new = ~((q >= lo) & (q <= hi)).all(1)
                        if not new.any():
                            return None
                        c = [x[new] for x in c[:4]] + c[4:]
                    d = depth_of(c, limit=0.0 if self.exact else most)
                    self.deepest = max(self.deepest, d)
                    return ("cross", d, _where(c), c[0]) if d > most else None
            p, n, show = np.concatenate([c[0], c[4]]), len(c[0]), c[0][:h][keep] if h else c[4]
            free = ~at_joint(p)
            if d0 is None:
                new = np.ones(len(p), bool)
            else:  # where they already met at rest
                pa, pb = back(p, Ta, a), back(p, Tb, b)
                in_a, in_b = ((pa >= lo) & (pa <= hi)).all(1), ((pb >= lo) & (pb <= hi)).all(1)
                if n and not slides and (i, j) + k in self.lines:  # what was sunk in it may come out by another side as it turns
                    lo, hi = self.lines[(i, j) + k]
                    lean = np.zeros(n, bool)  # a lever that leans is cut by the surface at its pivot in a longer section
                    if near is not None:
                        q = p[:n] - near[0]
                        if near[1] is not None:
                            q = q - (q @ near[1])[:, None] * near[1]
                        lean = np.linalg.norm(q, axis=1) < 0.5 * small / max(math.cos(near[2]), 0.2) + 2 * tol
                    in_a[:n] &= lean | ((pa[:n] >= lo) & (pa[:n] <= hi)).all(1)
                    in_b[:n] &= lean | ((pb[:n] >= lo) & (pb[:n] <= hi)).all(1)
                new = ~(in_a | in_b)
                edge = past(k, c, h, in_a, in_b) & free
            most_new, limit = max(tol - less, 0.25 * tol), max((tol if d0 is None else d0 + 2 * tol) - less, 0.25 * tol)
            for keep, most in ((new & free, most_new), (free, limit)):  # somewhere new; deeper than at rest
                if keep.any():
                    d = depth_of(c, keep[:n], keep[n:], most)
                    if d > most:
                        return "cross", d, _where(c, keep[:n], keep[n:]), show
            d = depth_of(c, limit=0.0 if self.exact else most_new if new.any() else limit)
            self.deepest = max(self.deepest, d)
            if d > limit or new.any() and depth_of(c, new[:n], new[n:], most_new) > most_new:
                ok = near is not None and ((i, j) in self.touch or d < 4 * tol) and d - (d0 or 0) < (0.75 if near[2] < 2.27 else 0.5) * small  # past 130 degrees two blocks are folded into each other
                return "joint" if ok else "cross", d, _where(c), show
            if d0 is None and n and np.linalg.norm(c[0].max(0) - c[0].min(0)) > 10 * tol:
                return "light", d, c[0].mean(0)
            if d0 is not None and d > 2 * tol and edge.any() and np.ptp(p[edge], axis=0).max() > 6 * tol:
                return "past", d, p[edge].mean(0)
            return None
        thinner = pressed = None
        self.deepest = 1e-9 if got else 0.0
        if key is not None and np.abs(key - np.eye(4)[:3].ravel()).max() < 1e-6:
            got, housed = {}, {}  # as at rest
        for k in housed:  # wholly inside there is no contact, but a head may have been pushed in
            if k not in got and hole(k) and hole(k)[2]:
                got[k] = None
        for k, c in got.items():
            v = verdict(k, c) if c else ("cross", *hole(k)[2][:2], hole(k)[2][2][None])
            if v and v[0] == "cross" and hole(k) and hole(k)[2]:
                self.deepest = max(self.deepest, v[1])
            elif v and v[0] == "cross":  # would it still be there if one of them were a hair smaller? if not, it is a graze
                if thinner is None:
                    if a.size.sum() <= b.size.sum():
                        va2, vb2 = (_apply(Ta, a.inset(a.home, tol)) if Ta is not None else a.inset(va, tol)), vb
                    else:
                        va2, vb2 = va, (_apply(Tb, b.inset(b.home, tol)) if Tb is not None else b.inset(vb, tol))
                    stamps, a.stamp, b.stamp = (a.stamp, b.stamp), None, None
                    keep_trees, a.trees, b.trees = (a.trees, b.trees), {}, {}
                    thinner = contact(a, b, va2, vb2, None, None, tol, self.seams.get((i, j)), housed)[0]
                    (a.stamp, b.stamp), (a.trees, b.trees) = stamps, keep_trees
                v2 = verdict(k, thinner[k], 2 * tol) if k in thinner else None
                if v2 is None or v2[0] == "light":
                    v = ("light", 0.0, v[2])
                elif v2[0] != "cross":
                    v = (v2[0], v[1], v[2])
                else:
                    v = ("cross", min(v[1], v2[1] + 2 * tol), v2[2], v2[3])
                    self.deepest = max(self.deepest, v[1])
            if v and v[0] == "joint":  # did the turn do it, or a slide along the axis (the head of a screw)? and is it still a joint, or has all of it gone in?
                if pressed is None:
                    pressed = self._pressed(i, j, co, F, M)
                if k in pressed or not self._pinned(i, j, F) and any(self._moved_in(x, o, i, j, F, M) for x, o in (((i, k[0]), j), ((j, k[1]), i))):
                    v = "cross", v[1], v[2], c[0][: len(c[0]) // 2] if len(c[0]) else c[4]
            if v:
                w = v[2]
                show = v[3][:: max(1, len(v[3]) // 60)] if v[0] == "cross" else None
                out.append((v[0], v[1], back(w[None], Ta, a)[0], back(w[None], Tb, b)[0], w, k, show))
        if key is not None:
            old[0].append(key)
            old[1].append(([(v, d, pa, pb, k, None if q is None else _apply(_inv(Tb), q)) for v, d, pa, pb, _, k, q in out], self.deepest))
        return [(v, d, pa, pb, _apply(world, w[None])[0], k, None if q is None else _apply(world, q)) for v, d, pa, pb, w, k, q in out], self.deepest

    def _moved_in(self, x, o, i, j, F, M):
        """Did a move take (part, loose solid) x, which was in the open, whole into part o? A turn alone may do that to a small part
        (bolts on the inside of an elbow), and then a small shift changes nothing: it has to be as long as x is thick, and x still in the open with the turn alone."""
        if not self._outside(x) or not self._sunk(x, F, o):
            return False
        F2, shift = self._turned(i, j, F, M)
        if ("thick", x) not in self.samples:
            q = self.m.parts[x[0]].home[self.m.parts[x[0]].isl_verts[x[1]]]
            axes = np.linalg.svd(q - q.mean(0), full_matrices=False)[2] if len(q) < 5000 else np.eye(3)
            self.samples["thick", x] = min(float(np.ptp(q, axis=0).min()), float(np.ptp(q @ axes.T, axis=0).min()))
        if ("rest", x, o) not in self.samples:  # a head may lie on the other part from the start
            self.samples["rest", x, o] = self._sunk(x, [np.eye(4)] * len(self.m.parts), o, True)
        rest = self.samples["rest", x, o]  # a leaning plate dips one side, exactly half of its corners: that alone is not "taken in"
        return shift >= 0.9 * self.samples["thick", x] and (F2 is None or self._sunk(x, F2, o, True) - rest < 0.5 * (1 - rest) + 0.01)

    def _turned(self, i, j, F, M):
        """(the same pose without the shift of their joint, how long that shift is)"""
        a, b = self.m.parts[i], self.m.parts[j]
        at, who = self.m.joint(a, b, M), self.m.links.get((id(a), id(b)))
        if at is None or who is None:
            return None, np.inf
        if self.unmoved[0] is not F:
            self.unmoved = F, {}
        if (i, j) not in self.unmoved[1]:
            n, up = who
            U = M[up] @ _inv(self.m.rest_m[up]) if up in M else np.eye(4)
            back, F2, child = np.eye(4), list(F), i if at[3] else j
            back[:3, 3] = _apply(U, self.m.rest_m[n][:3, 3][None])[0] - at[0]
            F2[child] = back @ F[child]
            self.unmoved[1][i, j] = F2, float(np.linalg.norm(back[:3, 3]))
        return self.unmoved[1][i, j]

    def _pressed(self, i, j, co, F, M):
        """Of two neighbours that turned about an axis and moved along it too: the loose solids that the move alone pushes into each other, and the turn alone does not."""
        a, b = self.m.parts[i], self.m.parts[j]
        at, who = self.m.joint(a, b, M), self.m.links.get((id(a), id(b)))
        if at is None or at[1] is None or F[i] is None or F[j] is None:
            return set()
        n, up = who
        U = M[up] @ _inv(self.m.rest_m[up]) if up in M else np.eye(4)
        slid = float((at[0] - _apply(U, self.m.rest_m[n][:3, 3][None])[0]) @ at[1])
        if abs(slid) <= 2 * self.tol:
            return set()
        child, deep, move = i if at[3] else j, self.deepest, np.eye(4)
        move[:3, 3] = slid * at[1]
        out = []
        for T, B, bad in ((move @ U, move @ U @ self.m.rest_m[n], ("cross",)), (_inv(move) @ F[child], _inv(move) @ M[n], ("cross", "joint"))):
            F2, M2 = list(F), dict(M)
            F2[child], M2[n] = T, B
            out.append({x[5] for x in self.pair(i, j, co, F2, M2)[0] if x[0] in bad})
            if not out[0]:
                break
        self.deepest = deep
        return out[0] - out[-1] if len(out) > 1 else set()

    def seen(self, i, j, co, F, M):
        """pair(), with the crossings nobody can see told apart: every point where the two surfaces meet is inside a third solid
        that one of them goes through (a mast of three pieces, a barrel that goes back through its mantlet into the turret)."""
        res, deep = self.pair(i, j, co, F, M)
        if not any(x[0] == "cross" for x in res):
            return res, deep
        # a head that was in the open and went in whole is a fault, not something hidden: there is one point, where it went in
        names = [self._cover(i, j, x[5], x[6], F) if x[0] == "cross" and not (len(x[6]) == 1 and self.bare.get((i, j) + tuple(x[5]))) else None for x in res]
        return [("hidden", *x[1:6], n) if n else x for x, n in zip(res, names)], deep

    def _touching(self):
        """{(part, loose solid): those of other parts that touch it at rest}"""
        out = {}
        for a, b, x, y in self.fits:
            out.setdefault((a, x), set()).add((b, y))
            out.setdefault((b, y), set()).add((a, x))
        P, some = self.m.parts, {k[:2] for k in self.fits}
        still = np.array([n for n, p in enumerate(P) if p.rigid], dtype=np.int64)
        if len(still):  # parts that only share a side, or never move, are not among the fits, but one may hide what the other does
            lo, hi = np.array([P[n].home.min(0) for n in still]) - self.tol, np.array([P[n].home.max(0) for n in still])
            for n, a in enumerate(still.tolist()):
                for b in still[n + 1:][((lo[n] <= hi[n + 1:]) & (lo[n + 1:] <= hi[n])).all(1)].tolist():
                    (la, ha), (lb, hb) = self._boxes(P[a]), self._boxes(P[b])
                    for x, y in zip(*np.nonzero(((la[:, None] - self.tol <= hb[None]) & (ha[:, None] + self.tol >= lb[None])).all(2))):
                        out.setdefault((a, int(x)), set()).add((b, int(y)))
                        out.setdefault((b, int(y)), set()).add((a, int(x)))
        for a, b in self.touch - some:  # neighbours with a small gap: the loose solids next to it
            (la, ha), (lb, hb) = P[a].boxes(P[a].home), P[b].boxes(P[b].home)
            gap = 0.05 * min(P[a].size[0], P[b].size[0]) + 2 * self.tol
            for x, y in zip(*np.nonzero(((la[:, None] - gap <= hb[None]) & (ha[:, None] + gap >= lb[None])).all(2))):
                out.setdefault((a, int(x)), set()).add((b, int(y)))
                out.setdefault((b, int(y)), set()).add((a, int(x)))
        return out

    def _boxes(self, p):
        if ("box", id(p)) not in self.samples:
            self.samples["box", id(p)] = p.boxes(p.home)
        return self.samples["box", id(p)]

    def _own(self, x):
        """The other loose solids of the same part next to (part, loose solid)."""
        if ("own", x) not in self.samples:
            p = self.m.parts[x[0]]
            lo, hi = self._boxes(p)
            by = ((lo <= hi[x[1]] + self.tol) & (hi >= lo[x[1]] - self.tol)).all(1) if len(lo) > 1 else np.zeros(1, bool)
            self.samples["own", x] = {(x[0], int(n)) for n in np.nonzero(by)[0] if n != x[1]}
        return self.samples["own", x]

    def _cover(self, i, j, k, pts, F):
        """The name of what hides these points, or None. A loose solid hides where two others meet when one of them touches it at
        rest from outside, or goes through its surface. A shell around the model (a room, a canopy, a helmet) and glass do not.
        A place on the very surface of what hides it is only hidden if nothing is open there."""
        P = self.m.parts
        if "near" not in self.samples:
            self.samples["near"] = self._touching()
        near, two = self.samples["near"], ((i, k[0]), (j, k[1]))
        some = set().union(*(near.get(x, set()) | self._own(x) for x in two)) - set(two)
        skin, alone = np.zeros(len(pts), bool), len(pts) == 1
        left, every, tol = np.arange(len(pts)), pts, 1.02 * self.tol  # the points were taken exactly tol inside: just outside of g counts as on it, just inside as in it, or rounding decides
        for part in sorted({x for x, _ in some}):
            p = P[part]
            if part in self.gone or F[part] is None:
                continue
            (lo, hi), back = self._boxes(p), _inv(F[part])
            q = _apply(back, every[left])
            for x in np.nonzero(((q.min(0) <= hi + tol) & (q.max(0) >= lo - tol)).all(1) & p.closed)[0].tolist():
                if (part, x) not in some:
                    continue
                out = ~((q >= lo[x] - tol) & (q <= hi[x] + tol)).all(1)
                if out.all():
                    continue
                tree, thin = p.tree(x, p.home, True), np.zeros(len(q), bool)
                for n in np.nonzero(~out)[0]:
                    at = tree.find_nearest(q[n].tolist())[3] or 0.0
                    deep = at > 0.98 * self.tol and _inside(tree, Vector(q[n].tolist()), 1e3 * self.m.diag + 1)
                    thin[n] = at <= tol and not deep
                    out[n] = not thin[n] and not deep
                if out.all():
                    continue
                g = part, x
                free = tuple(y for y in two if y[0] != part and self._outside(y) and not self._pinned(y[0], part, F) and self._sunk(y, F))
                if (g, two, free) not in self.samples:
                    self.samples[g, two, free] = self._hides(g, two, near, free)
                if self.samples[g, two, free]:
                    skin[left[~out & thin]] = True
                    left, q = left[out], q[out]
                    if not len(left):
                        seen = every[skin]
                        return None if len(seen) and (self._open(seen[::8], F, alone) or self._open(seen, F, alone)) else p.name
        return None

    def _open(self, pts, F, any_way):
        """Can one of these places, on the surface of a solid, be seen? Only if there is room around it in a corner between two of
        them: where the surfaces run on flat (sides that are flush) nothing goes into anything."""
        if not any_way and len(pts):  # a rough look first: most places are shut all around
            pts = pts[self._room(pts, AROUND[::4], F) > 0]
        part = self._room(pts, AROUND, F)
        return bool((part > 0.02).any() if any_way else ((part > 0.02) & (part < 0.3)).any())  # a flat surface leaves a third

    def _room(self, pts, around, F):
        """The part of these directions with nothing solid right next to each point."""
        tol, far, n = self.tol, 1e3 * self.m.diag + 1, len(around)
        free = (pts[:, None] + around[None] * 3 * tol).reshape(-1, 3)
        of = np.repeat(np.arange(len(pts)), n)
        for i, p in enumerate(self.m.parts):
            if i in self.gone or F[i] is None or not len(free):
                continue
            (lo, hi), q = self._boxes(p), _apply(_inv(F[i]), free)
            shut = np.zeros(len(q), bool)
            for x in np.nonzero(((q.min(0) <= hi + tol) & (q.max(0) >= lo - tol)).all(1) & p.closed)[0].tolist():
                at = np.nonzero(~shut & ((q >= lo[x] - tol) & (q <= hi[x] + tol)).all(1))[0]
                if len(at) and self.m.glass[p.verts[p.isl_verts[x]]].mean() <= 0.5:
                    tree = p.tree(x, p.home, True)
                    for y, z in zip(at.tolist(), map(Vector, q[at].tolist())):
                        shut[y] = (tree.find_nearest(z, tol)[0] is not None) or _inside(tree, z, far)
            free, of = free[~shut], of[~shut]
        return np.bincount(of, minlength=len(pts)) / n

    def _outside(self, x):
        """Is no corner of (part, loose solid) inside a solid of another part at rest?"""
        if ("out", x) not in self.samples:
            P = self.m.parts
            q, far = P[x[0]].home[P[x[0]].isl_verts[x[1]]], 1e3 * self.m.diag + 1
            q = q[:: max(1, len(q) // 60)]
            self.samples["out", x] = not any(
                (p.tree(y, p.home, True).find_nearest(v)[3] or 0.0) > self.tol and _inside(p.tree(y, p.home, True), Vector(v), far)
                for n, p in enumerate(P) if n != x[0]
                for y in np.nonzero(((self._boxes(p)[0] <= q.max(0)) & (self._boxes(p)[1] >= q.min(0))).all(1) & p.closed)[0].tolist()
                for v in q[((q >= self._boxes(p)[0][y]) & (q <= self._boxes(p)[1][y])).all(1)].tolist())
        return self.samples["out", x]

    def _sunk(self, x, F, only=None, share=False):
        """Is every corner of (part, loose solid) in a solid of another part (of this one) in this pose? Then it went in whole. share: how many of them."""
        known = next((d for f, d in self.sunk if f is F), None)
        if known is None:
            known = {}
            self.sunk = [(F, known)] + self.sunk[:3]
        if (x, only) not in known:
            P, far = self.m.parts, 1e3 * self.m.diag + 1
            q = P[x[0]].home[P[x[0]].isl_verts[x[1]]]
            q = _apply(F[x[0]], q[:: max(1, len(q) // 60)])
            every = len(q)
            for n, p in enumerate(P):
                if n == x[0] or only not in (None, n) or n in self.gone or F[n] is None or not len(q):
                    continue
                (lo, hi), v = self._boxes(p), _apply(_inv(F[n]), q)
                out = np.ones(len(q), bool)
                for y in np.nonzero(((v.min(0) <= hi + self.tol) & (v.max(0) >= lo - self.tol)).all(1) & p.closed)[0].tolist():
                    t = p.tree(y, p.home, True)
                    for i in np.nonzero(out & ((v >= lo[y] - self.tol) & (v <= hi[y] + self.tol)).all(1))[0]:
                        out[i] = (t.find_nearest(v[i].tolist())[3] or 0.0) > 2 * self.tol and not _inside(t, Vector(v[i].tolist()), far)
                q = q[out]
            known[x, only] = 1.0 - len(q) / every
        return known[x, only] if share else known[x, only] == 1.0

    def _pinned(self, a, b, F):
        """Did these two not move against each other, or only turn about their joint? There a block may sink into the next one.
        (Skin is not judged.)"""
        if F[a] is None or F[b] is None:
            return True
        lo, hi = self.m.parts[a].home.min(0), self.m.parts[a].home.max(0)
        box = np.array([[(lo, hi)[n >> d & 1][d] for d in range(3)] for n in range(8)])
        if np.linalg.norm(_apply(_inv(F[b]) @ F[a], box) - box, axis=1).max() <= 2 * self.tol:  # neither moved: a turret and its mantlet
            return True
        at = self.m.joint(self.m.parts[a], self.m.parts[b], self.m.rest_m)
        return at is not None and float(np.linalg.norm(_apply(F[a], at[0][None]) - _apply(F[b], at[0][None]))) <= 2 * self.tol

    def _hides(self, g, two, near, free):
        P = self.m.parts
        shell = P[g[0]].isl_verts[g[1]]
        if self.m.glass[P[g[0]].verts[shell]].mean() > 0.5:
            return False
        for x in free:  # what was in the open at rest and went in whole is a fault, whatever covers it now
            a, b = sorted((x, g))
            if self.fits.get((a[0], b[0], a[1], b[1]), (0,))[0] <= self.tol:
                return False
        v = P[g[0]].home[shell]
        lo, hi, ok, full = v.min(0), v.max(0), False, 0
        for x, other in (two, two[::-1]):
            q = P[x[0]].home[P[x[0]].isl_verts[x[1]]]
            size = np.maximum(q.max(0) - q.min(0), 1e-12)
            m = self.marks.get((min(x[0], g[0]), max(x[0], g[0])) + ((x[1], g[1]) if x[0] < g[0] else (g[1], x[1])))
            share = (np.minimum(q.max(0), hi) - np.maximum(q.min(0), lo)) / size
            if m is not None and (share >= 0.5).all():  # most of it inside, and it comes out only where it is sunk in the other one: a canopy let into its hull
                p, at = P[other[0]], m[0][:: max(1, len(m[0]) // 40)]
                trees = [p.tree(int(y), p.home, True) for y in np.nonzero(((self._boxes(p)[0] <= at.max(0) + 2 * self.tol) & (self._boxes(p)[1] >= at.min(0) - 2 * self.tol)).all(1) & p.closed)[0]]
                if all(any((y.find_nearest(z)[3] or 0.0) <= 2 * self.tol or _inside(y, Vector(z), 1e3 * self.m.diag + 1) for y in trees) for z in at.tolist()):
                    return False
            if not (share >= 0.9).all():
                ok |= g in near.get(x, ()) or g in self._own(x)
                continue
            full += 1  # nearly all of it is inside: only if it comes out
            if m is None or not P[other[0]].closed[other[1]]:
                return False
            ok = True
        return ok and full < 2

    def look(self, co, M, label, spins=(), slid=(), ranged=False):
        """Judges the current pose (and the spinning parts in it). -> (nothing is wrong?, something under the floor?)
        A range asks how far a joint can go: there the floor is told apart, because the whole model could be lifted."""
        P, F = self.m.parts, self.frames(co, M)
        seen, clean = {}, True
        self.serial += 1
        for i, p in enumerate(P):
            p.stamp = self.serial if F[i] is None else None

        def note(i, j, res, lab):
            nonlocal clean
            for v, d, pa, pb, w, k, _ in res:
                n = f"{P[i].name}>{P[j].name}"
                if v == "light":
                    self.light.setdefault(n, d)
                    continue
                if v == "hidden":
                    if d > self.hid.get(n, (0,))[0]:
                        self.hid[n] = (d, _)
                    continue
                if v == "past":
                    if n not in self.over:
                        self.over[n] = lab
                    continue
                if v == "joint":
                    self.joints[n] = max(self.joints.get(n, 0), d)
                    continue
                clean = False
                self.spots.setdefault(n, set()).add((i, j) + k)
                old = seen.get(n)
                if old is None or d > old[0]:
                    seen[n] = (d, lab, pa, pb, w, i, j)
        touching = set()
        for i, j in self.pairs(co):
            if time.perf_counter() > self.t_end:
                self.late = True
                break
            res, any_ = self.seen(i, j, co, F, M)
            if any_:
                touching.add((i, j))
            note(i, j, res, label)
        for (i, j), g0 in self.rest_gap.items():  # neighbours that came apart at their joint
            self.late |= time.perf_counter() > self.t_end
            if (i, j) in touching or self.late or {i, j} & self.gone or (P[i].owners | P[j].owners) & set(slid):
                continue
            if F[i] is not None and F[j] is not None and np.abs(_inv(F[j]) @ F[i] - np.eye(4)).max() < 1e-4:
                continue  # one carries the other
            hinge = self._hinge(i, j, M)
            gap = self._gap(P[i], P[j], co, self.m.joint(P[i], P[j], M)[0], g0, F[i], F[j], hinge)
            if gap is not None:
                n = f"{P[i].name}>{P[j].name}"
                if hinge:
                    self.opens[n] = max(self.opens.get(n, 0.0), gap)
                    continue
                clean = False
                if gap > self.open.get(n, (0,))[0]:
                    self.open[n] = (gap, label)
        self._beyond(co)
        turning = [([i for i in self._spin_parts(s) if i not in self.gone], s) for s in spins]
        for mov, s in turning:
            if mov and not self.late:
                self._full_turn(co, F, M, mov, s, [x for x in turning if x[1][0] != s[0] and x[0]], label, note)
        for n, v in seen.items():
            old = self.cross.get(n)
            self.cross[n] = (v if old is None or v[0] > old[0][0] else old[0], (old[1] if old else 0) + 1)
        low, torn = self._ground(co, label), self._stretch(co, label)
        self.low_fault |= low and not ranged
        return clean and not torn and (ranged or not low), low

    def _hinge(self, i, j, M):
        """A jaw or a lid that turns about a pivot on both parts is meant to open."""
        P, who = self.m.parts, self.m.links.get((id(self.m.parts[i]), id(self.m.parts[j])))
        if not who or who[1] not in M:
            return False
        head = self.m.rest_m[who[0]][:3, 3]
        if (i, j) not in self.points:
            near = [p.whole().find_nearest(head.tolist())[3] or 0.0 for p in (P[i], P[j])]
            inside = [any(p.closed[x] and _inside(p.tree(x, p.home, True), Vector(head), 1e3 * self.m.diag + 1) for x in range(min(p.n_isl, 60))) for p in (P[i], P[j])]
            self.points[(i, j)] = all(y or x <= max(0.5 * p.size[0], 0.1 * p.size[1]) + 4 * self.tol for x, y, p in zip(near, inside, (P[i], P[j])))  # half its thickness away, or a tenth of its width
        return self.points[(i, j)] and np.linalg.norm(_apply(M[who[1]] @ _inv(self.m.rest_m[who[1]]), head[None])[0] - M[who[0]][:3, 3]) <= 2 * self.tol

    def _beyond(self, co):
        """What the model reaches but nobody tested is said, never passed over."""
        m = self.m
        own = co[m.own]
        if hasattr(m, "searched") and ((own.min(0) < m.searched[0]).any() or (own.max(0) > m.searched[1]).any()):
            m.cut.add("it moves farther than the area searched for meshes that are not attached")
        for name, lo, hi in m.heavy:
            for p in m.parts:
                if p.mover or not p.rigid:
                    v = co[p.verts]
                    if (v.min(0) <= hi).all() and (v.max(0) >= lo).all() and not ((p.home.min(0) <= hi).all() and (p.home.max(0) >= lo).all()):
                        m.cut.add(f"{p.name} against {name}: too many faces")

    def _full_turn(self, co, F, M, mov, spin, others_turning, label, note):
        P, (name, axis) = self.m.parts, spin
        D = M[name] @ _inv(self.m.rest_m[name])
        ax, c0 = D[:3, :3] @ axis, M[name][:3, 3]
        ax = ax / max(np.linalg.norm(ax), 1e-30)
        vs = np.concatenate([co[P[i].verts] for i in mov]) - c0
        along = vs @ ax
        R = float(np.linalg.norm(vs - along[:, None] * ax, axis=1).max())
        side = R * np.sqrt(np.maximum(1 - ax ** 2, 0))
        lo = c0 + np.minimum(ax * along.min(), ax * along.max()) - side
        hi = c0 + np.maximum(ax * along.min(), ax * along.max()) + side
        rest = [j for j in range(len(P)) if j not in mov and j not in self.gone and (co[P[j].verts].min(0) <= hi).all() and (co[P[j].verts].max(0) >= lo).all()]
        rest = [j for j in rest if any(self.allow[min(i, j), max(i, j)] for i in mov)]
        if not rest or R < 1e-9:
            return
        u = np.cross(D[:3, :3] @ np.roll(axis, 1) + 0.01 * np.roll(ax, 1), ax)
        u = u / max(np.linalg.norm(u), 1e-30)
        sw = Sweep(c0, ax, u, R, float(along.min()), float(along.max()))
        mine = {}
        for ex in [None] + [x for x in others_turning if set(x[0]) & set(rest)]:
            for q in range(1, 4) if ex else (0,):
                co1, F1, M1 = (co, F, M) if ex is None else self._turn(co, F, ex[0], M, ex[1], q * math.pi / 2)
                for i in mov:
                    for j in rest:
                        x, y = min(i, j), max(i, j)
                        if not self.allow[x, y] or ex and j not in ex[0]:
                            continue
                        rel = None
                        if F1[i] is not None and F1[j] is not None:  # the same two solids placed the same: same angles
                            rel = (_inv(F1[j]) @ F1[i])[:3].ravel() / np.tile([1, 1, 1, self.m.diag], 3)
                            old = self.sweeps.setdefault((name, i, j), ([], []))
                            hit = np.nonzero(np.abs(np.array(old[0]) - rel).max(1) < 5e-5)[0] if old[0] else ()
                        if rel is not None and len(hit):
                            ang = old[1][hit[0]]
                        else:
                            if i not in mine:
                                g = self._around(sw, i, co1, F1)
                                mine[i] = None if g is None else sw.fat(g)
                            go = self._around(sw, j, co1, F1)
                            ang = sw.angles(mine[i], go) if mine[i] is not None and go is not None else list(range(5, 360, 5))
                            if rel is not None:
                                old[0].append(rel)
                                old[1].append(ang)
                        bad, todo, had, peaks = 0, [(a, True) for a in ang], set(ang), set(ang[:8])
                        thin = P[x].thick.min() + P[y].thick.min() < 0.05 * R  # together, not wide enough to be sure at whole degrees
                        self.exact = thin
                        for deg, more in todo:  # worst first: three crossings say it all
                            if bad == 3:
                                break
                            if time.perf_counter() > self.t_end:
                                self.late = True
                                return
                            co2, F2, M2 = self._turn(co1, F1, mov, M1, spin, math.radians(deg), F1[i] is None)
                            res, touch = self.seen(x, y, co2, F2, M2)
                            if touch and more:  # they graze here: look a little to both sides
                                side = {(deg + k) % 360 for k in (-5, -2, 2, 5)} - had - {0}
                                had |= side
                                todo += [(a, False) for a in sorted(side)]
                            if thin and deg in peaks and not any(r[0] == "cross" for r in res):  # narrower than a degree: look between
                                def at(g):
                                    co2, F2, M2 = self._turn(co1, F1, mov, M1, spin, math.radians(g), F1[i] is None)
                                    r2, t2 = self.seen(x, y, co2, F2, M2)
                                    return t2, g, r2
                                top = max([(touch, deg, res)] + [at(deg + k) for k in (-1, 1, -2, 2)], key=lambda q: q[0])
                                if not top[0]:  # they may touch for less than a degree: in steps of half that
                                    step = max(math.degrees((P[x].thick.min() + P[y].thick.min()) / R) / 2, 0.1)
                                    for q in range(1, int(2 / step) + 1):
                                        top = max(at(deg - q * step), at(deg + q * step), key=lambda q: q[0])
                                        if top[0]:
                                            break
                                for by in (0.5, 0.25, 0.12, 0.06) if top[0] and not any(r[0] == "cross" for r in top[2]) else ():
                                    for _ in range(3 if by == 0.5 else 1):
                                        best = max([top, at(top[1] - by), at(top[1] + by)], key=lambda q: q[0])
                                        if best is top or any(r[0] == "cross" for r in best[2]):
                                            break
                                        top = best
                                    top = best
                                    if not top[0] or any(r[0] == "cross" for r in top[2]):
                                        break
                                top = (top[0], round(top[1] % 360, 2), top[2])
                                deg, res = top[1], top[2]
                            bad += any(r[0] == "cross" for r in res)
                            note(x, y, res, f"{label + ', ' if label else ''}{name} spin {deg}")
                        self.exact = False

    def _around(self, sw, i, co, F):
        """What part i occupies around the axis; the points of a solid are made once."""
        p = self.m.parts[i]
        if F[i] is None:
            return sw.grid(co[p.verts][p.lt])
        key = (i, round(sw.h, 6))
        if key not in self.clouds:
            self.clouds[key] = _cloud(p.home[p.lt], sw.h, np.zeros(3), np.array([0, 0, 1.0]), math.inf, -math.inf, math.inf)
        q = self.clouds[key]
        return sw.grid(_apply(F[i], p.home)[p.lt]) if q is None else sw.grid(p=_apply(F[i], q))

    def _spin_parts(self, s):
        sub = self.m.subtree(s[0])
        return [i for i, p in enumerate(self.m.parts) if p.owners <= sub]

    def _turn(self, co, F, mov, M, spin, g, move_co=True):
        """The pose with one spinning part (and all it carries) turned by g. -> vertices, frames, bone matrices"""
        name, axis = spin
        D = M[name] @ _inv(self.m.rest_m[name])
        ax = Vector(D[:3, :3] @ axis).normalized()
        c0 = Vector(M[name][:3, 3])
        R = np.array(Matrix.Translation(c0) @ Matrix.Rotation(g, 4, ax) @ Matrix.Translation(-c0), np.float64)
        F2, M2 = list(F), dict(M)
        for n in self.m.subtree(name):
            if n in M2:
                M2[n] = R @ M2[n]
        for i in mov:
            F2[i] = None if F[i] is None else R @ F[i]
            self.m.parts[i].stamp = None  # no longer the shape of this pose
        if move_co:
            co = co.copy()
            for i in mov:
                co[self.m.parts[i].verts] = _apply(R, co[self.m.parts[i].verts])
        return co, F2, M2

    def _gap(self, a, b, co, at, rest=None, Fa=None, Fb=None, rough=False, most=None):
        """Distance between two surfaces near their joint; None when too far from it. With the distance at rest: only
        when it clearly grew. Fa, Fb: where two solids are now. rough: their corners are enough.
        most: farther than this does not matter."""
        r = 2 * min(a.size[1], b.size[1])
        h = r / 24
        best, z = np.inf, np.array([0, 0, 1.0])
        enough = 0.0 if rest is None else rest + max(2 * self.tol, 0.6 * h)
        for quick in (True, False):  # corners first: they mostly say it all
            for x, y, Fx, Fy in ((a, b, Fa, Fb), (b, a, Fb, Fa)):
                if Fx is None or Fy is None:
                    v, here, tree, T = co[x.verts], at, None, None
                    w = co[y.verts][y.lt]
                    tree = BVHTree.FromPolygons(w.reshape(-1, 3).tolist(), np.arange(len(w) * 3).reshape(-1, 3).tolist())
                else:  # both measured in their rest place
                    v, here, tree, T = x.home, _apply(_inv(Fx), at[None])[0], y.whole(), _inv(Fy) @ Fx
                key = (id(x), quick, *np.round((here - x.home[0]) / (0.02 * r)))
                pts = self.points.get(key) if T is not None else None
                if pts is None:
                    pts = v if quick else _cloud(v[x.lt], h, here, z, r, -r, r, 200_000)
                    pts = np.zeros((0, 3)) if pts is None else pts[np.linalg.norm(pts - here, axis=1) <= r]
                    pts = pts[:: max(len(pts) // 1500, 1)]
                    if T is not None:
                        self.points[key] = pts
                if T is not None and len(pts):
                    pts = _apply(T, pts)
                for q in pts.tolist():
                    hit = tree.find_nearest(q) if most is None else tree.find_nearest(q, min(most * 1.01, best))
                    if hit[0] is not None and hit[3] < best:
                        best = hit[3]
                        if best <= max(enough, 1e-9 if rest is not None else 0.5 * self.tol):
                            return None if rest is not None else best
            if rough and np.isfinite(best):
                break
        return float(best) if np.isfinite(best) else None

    def _ground(self, co, label):
        """Parts under the floor. -> any?"""
        z, bad = co[:, 2], False
        if self.m.ground is None or z.min() >= self.m.ground - self.tol:
            return False
        for i, p in enumerate(self.m.parts):
            d = float(z[p.verts].min() - self.m.ground)
            if i not in self.gone and d < min(0.0, float(p.home[:, 2].min()) - self.m.ground) - self.tol:
                bad = True
                old = self.low.get(p.name)
                self.low[p.name] = ((d, label) if old is None or d < old[0] else old[:2]) + ((old[2] if old else 0) + 1,)
        return bad

    def _stretch(self, co, label):
        """Skin pulled apart or crushed. -> any?"""
        m = self.m
        if not len(m.soft):
            return False
        t = co[m.soft]
        ln = np.linalg.norm(t - np.roll(t, -1, 1), axis=2)
        ratio = np.where(m.soft_len > 2 * m.tol, ln / np.maximum(m.soft_len, 1e-12), 1).max(1)
        area = np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
        flat = (area < 0.1 * m.soft_area) & (m.soft_area > (2 * m.tol) ** 2)
        bad = []
        for i in np.unique(m.soft_name[(ratio > 2.2) | flat]):
            if i in self.gone:
                continue
            s = m.soft_name == i
            if not ((ratio > 2.2) & s).any() and (flat & s).sum() <= 0.05 * s.sum() and m.soft_area[flat & s].sum() < 2 * (0.03 * m.diag) ** 2:
                n = m.parts[i].name  # a pinched face or two inside a bent elbow: what skin does
                self.pinched[n] = max(self.pinched.get(n, 0), int((flat & s).sum()))
                continue
            bad.append(i)
            n, worst = int(((ratio > 2.2) & s).sum()), int(np.where(s, ratio, 0).argmax())
            f = int((flat & s).sum())
            old = m.parts[i].name
            score = max(float(ratio[worst]), 1 + f / 10)
            if score > self.skin.get(old, (0,))[0]:
                at = m.rest[m.soft[worst if n else int(np.nonzero(flat & s)[0][0])]].mean(0)
                txt = " and ".join(filter(None, [f"{ratio[worst]:.1f}x, {n} face{'s' if n != 1 else ''}" if n else "", f"{f} face{'s' if f != 1 else ''} crushed" if f else ""]))
                self.skin[old] = (score, f"{old} {txt} | {label} | rest {_p3(at)}")
        return bool(bad)


# ---------------------------------------------------------------- moving the model and putting it back
RAW = ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale")
AD = ("action_influence", "action_blend_type", "action_extrapolation", "use_nla")


class Stage:
    """Remembers the exact state, poses the model, and restores it whatever happens."""

    def __init__(self, rig, objects, H):
        self.rig, self.H, sc = rig, H, bpy.context.scene
        self.things = ([rig] if rig else []) + list(objects)
        self.frame = (sc.frame_current, sc.frame_subframe)
        for o in self.things:
            ad = o.animation_data
            if ad and ad.use_tweak_mode:
                raise ValueError(f"{o.name}: leave the NLA tweak mode first")
        self.vals = H["animated"]()
        self.pose = [(b, {k: tuple(getattr(b, k)) for k in RAW}) for b in rig.pose.bones] if rig else []
        self.obj = [(o, {k: tuple(getattr(o, k)) for k in RAW}) for o in self.things]
        self.pp = rig.data.pose_position if rig else None
        self.ad = [(o, None if o.animation_data is None else
                    (o.animation_data.action, getattr(o.animation_data, "action_slot", None),
                     {k: getattr(o.animation_data, k) for k in AD})) for o in self.things]
        self.before = self.sign()
        self.played = False

    def sign(self):
        return [self.H["hash"](o) for o in self.things] + [
            [round(x, 5) for b, _ in self.pose for k in RAW for x in getattr(b, k)],
            [round(x, 5) for o, _ in self.obj for k in RAW for x in getattr(o, k)],
            [str(getattr(getattr(o.animation_data, "action_slot", None), "identifier", None)) for o in self.things],
            bpy.context.scene.frame_current, round(bpy.context.scene.frame_subframe, 5)]

    def hands_off(self):
        """The channels obey us, not an action."""
        for o in self.things:
            ad = o.animation_data
            if ad:
                if ad.action is not None:
                    ad.action = None
                if ad.use_nla:
                    ad.use_nla = False

    def zero(self):
        self.hands_off()
        if self.rig:
            self.rig.data.pose_position = "POSE"
            for b in self.rig.pose.bones:
                b.matrix_basis = Matrix.Identity(4)
        for o, raw in self.obj:
            if o is not self.rig:
                for k, v in raw.items():
                    setattr(o, k, v)

    def play(self, act, owner):
        ad = owner.animation_data or owner.animation_data_create()
        ad.use_nla = False
        if ad.action != act:
            ad.action = act
        if hasattr(ad, "action_slot") and ad.action_slot is None and len(ad.action_suitable_slots):
            ad.action_slot = ad.action_suitable_slots[0]
        ad.action_influence, ad.action_blend_type = 1.0, "REPLACE"
        self.played = True

    def restore(self):
        sc = bpy.context.scene
        for o, old in self.ad:
            ad = o.animation_data
            if old is None:
                if ad is not None:
                    o.animation_data_clear()
                continue
            act, slot, more = old
            if ad.action != act:
                ad.action = act
            if act is not None and hasattr(ad, "action_slot") and ad.action_slot != slot:
                ad.action_slot = slot
            for k, v in more.items():
                if getattr(ad, k) != v:
                    setattr(ad, k, v)
        if self.rig and self.rig.data.pose_position != self.pp:
            self.rig.data.pose_position = self.pp
        sc.frame_set(self.frame[0], subframe=self.frame[1])
        for t, raw in self.pose + self.obj:
            for k, v in raw.items():
                setattr(t, k, v)
        self.H["restore"](self.vals)
        for t, raw in self.pose + self.obj:  # the line above updates the scene: once more, and leave it like that
            for k, v in raw.items():
                if tuple(getattr(t, k)) != v:
                    setattr(t, k, v)
        bpy.context.view_layer.update()
        if self.sign() != self.before:
            raise RuntimeError("state not restored: the pose, action or frame changed during the test; reload with hub_restart_worker "
                               "or set it again")


class Mover:
    def __init__(self, rig, name):
        self.name, self.rig = name, rig
        self.bone = rig is not None and name in rig.data.bones

    def put(self, turn, shift):
        """Degrees about / shift along the world axes, measured on the model at rest; the parent carries it along."""
        R = Matrix.Rotation(math.radians(turn[2]), 3, "Z") @ Matrix.Rotation(math.radians(turn[1]), 3, "Y") @ Matrix.Rotation(math.radians(turn[0]), 3, "X")
        if self.bone:
            pb = self.rig.pose.bones[self.name]
            W = (self.rig.matrix_world @ pb.bone.matrix_local).to_3x3()
            Wn = W.normalized()
            pb.matrix_basis = Matrix.Translation(W.inverted() @ Vector(shift)) @ (Wn.inverted() @ R @ Wn).to_4x4()
        else:
            o = bpy.data.objects[self.name]
            P = (o.matrix_world @ o.matrix_basis.inverted()).to_3x3()
            Pn = P.normalized()
            L, Q, S = o.matrix_basis.decompose()
            o.matrix_basis = Matrix.LocRotScale(L + P.inverted() @ Vector(shift), (Pn.inverted() @ R @ Pn @ Q.to_matrix()).to_quaternion(), S)
        return R

    def why(self):
        o = self.rig.pose.bones[self.name] if self.bone else bpy.data.objects[self.name]
        names = [c.type.replace("_", " ").title().replace("Ik", "IK") for c in o.constraints if c.enabled and c.influence > 0]
        if self.bone and not names:
            for b in self.rig.pose.bones:  # an IK chain also moves the bones above the one that has the constraint
                for c in b.constraints:
                    if c.type == "IK" and c.enabled and b.name in {x.name for x in self.rig.data.bones[self.name].children_recursive}:
                        names.append("IK of " + b.name)
        if not names and self.bone and self.rig.data.bones[self.name].use_connect:
            names = ["connected bone, cannot shift"]
        ad = (self.rig if self.bone else o).animation_data
        return ", ".join(dict.fromkeys(names)) or ("a driver" if ad and len(ad.drivers) else "something else sets it")


def _leave_edit():
    """An armature or mesh in Edit Mode shows its rest shape, whatever the pose. -> what to put back"""
    vl = bpy.context.view_layer
    obs = [o for o in bpy.context.scene.objects if o.mode == "EDIT"]
    if not obs:
        return None
    was = vl.objects.active
    if was not in obs:
        vl.objects.active = obs[0]
    bpy.ops.object.mode_set(mode="OBJECT")
    if any(o.mode == "EDIT" for o in obs):
        raise RuntimeError(f"{obs[0].name} is in Edit Mode: bpy.ops.object.mode_set(mode=\"OBJECT\") first")
    return obs, was


def _back_to_edit(old):
    obs, was = old
    vl = bpy.context.view_layer
    sel = [(o, o.select_get()) for o in bpy.context.scene.objects]
    for o, _ in sel:
        o.select_set(o in obs)
    vl.objects.active = was if was in obs else obs[0]
    bpy.ops.object.mode_set(mode="EDIT")
    for o, on in sel:
        o.select_set(on)
    vl.objects.active = was


# ---------------------------------------------------------------- the test
class Move:
    def __init__(self, text, parts):
        self.text, self.parts = text, parts
        self.ranged = any(a != b for _, ch in parts for _, _, a, b in ch)
        self.done, self.low, self.span = {}, set(), 0.0
        self.state = "not tested"

    def values(self, t):
        return [(n, [(k, ax, a + (b - a) * t) for k, ax, a, b in ch if k != "spin"]) for n, ch in self.parts]

    def label(self, t):
        return ", ".join(n + "".join(f" {'m' if k == 'move' else ''}{'xyz'[ax]}{_n(round(v, 1 if k == 'turn' else 3) + 0.0)}" for k, ax, v in ch)
                         for n, ch in self.values(t) if ch)

    def floor(self):
        """Where the range first goes under the floor, on each side of the rest pose."""
        r = self.rest_t()
        at = [min((t for t in self.low if (t - r) * w >= 0), key=lambda t: abs(t - r), default=None) for w in (-1, 1)]
        at = list(dict.fromkeys(self.label(t) for t in at if t is not None))
        return f" (floor at {' and '.join(at)})" if at else ""

    def rest_t(self):
        """Where the range is closest to the rest pose."""
        for _, ch in self.parts:
            for k, _, a, b in ch:
                if a != b:
                    return min(max(-a / (b - a), 0.0), 1.0)
        return 0.0

    def width(self):
        return max([abs(b - a) for _, ch in self.parts for k, _, a, b in ch if k == "turn"] or [0]) or \
            max([abs(b - a) * 100 for _, ch in self.parts for _, _, a, b in ch] or [0])


def _rigs():
    return [o for o in bpy.context.scene.objects if o.type == "ARMATURE" and o.visible_get()] or \
        [o for o in bpy.context.scene.objects if o.type == "ARMATURE"]


def _moves_bones(act, rig, H):
    names = {m.group(1) for fc in H["fcurves"](act) for m in [re.match(r'pose\.bones\["(.+?)"\]', fc.data_path)] if m}
    return len(names & set(rig.data.bones.keys()))


def _choose(texts, H):
    """-> rig (or None), [("moves", Move) | ("action", action, owner) | ("scene",)], {names of objects that move}, how it was chosen"""
    sc = bpy.context.scene
    how = None
    texts = [str(x).strip() for x in texts if str(x).strip()]
    names = {}
    for r in _rigs():
        names.update({f"{r.name}/{b}": (r.name, b) for b in r.data.bones.keys()})
    names.update({n: (None, n) for n in list(bpy.data.actions.keys()) + list(sc.objects.keys())})
    names.update({b: (None, b) for r in _rigs() for b in r.data.bones.keys()})
    prefix = None

    def read(text):
        nonlocal prefix
        out = []
        for n, ch in parse(text, names):
            pre, n = names.get(n, (None, n))
            if pre is None and "/" in n and n not in names and n.partition("/")[0] in sc.objects:
                pre, n = n.partition("/")[0], n.partition("/")[2]
            prefix = pre or prefix
            out.append((n, ch))
        return out
    parsed = [read(x) for x in texts]
    rigs = [sc.objects[prefix]] if prefix and sc.objects[prefix].type == "ARMATURE" else _rigs()
    if not texts:
        mine = [r for r in rigs if r.name in LAST]
        if len(mine) == 1:
            texts, rigs, how = LAST[mine[0].name], mine, "the last moves"
        elif not rigs and None in LAST:
            texts, how = LAST[None], "the last moves"
        known = {b for r in rigs for b in r.data.bones.keys()} | set(sc.objects.keys())
        parsed = [read(x) for x in texts]
        if any((n not in known if ch else n not in bpy.data.actions) for p in parsed for n, ch in p):
            texts, how, parsed = [], None, []
    bones = {n for p in parsed for n, ch in p if ch}
    acts = [p[0][0] for p in parsed if not p[0][1]]
    rig = None
    if bones:
        fit = [r for r in rigs if bones & set(r.data.bones.keys())]
        best = max((len(bones & set(r.data.bones.keys())) for r in fit), default=0)
        fit = [r for r in fit if len(bones & set(r.data.bones.keys())) == best]
        if len(fit) > 1:
            raise ValueError(f"several rigs have these bones: write \"{fit[0].name}/{texts[0]}\" ({', '.join(r.name for r in fit[:5])})")
        rig = fit[0] if fit else None
        for n in sorted(bones):
            if not (rig and n in rig.data.bones) and n not in sc.objects:
                known = [b for r in rigs for b in r.data.bones.keys()] + [o.name for o in sc.objects if o.type in ("EMPTY", "MESH")]
                raise ValueError(f"no bone or object named {n!r}{_like(n, known)}")
    plan = []
    if rig is None and not bones and rigs:
        rel = [a for a in ([bpy.data.actions.get(n) for n in acts] if acts else list(bpy.data.actions)) if a]
        score = {r.name: sum(_moves_bones(a, r, H) > 0 for a in rel) for r in rigs}
        top = [r for r in rigs if score[r.name] == max(score.values())]
        if len(top) > 1 and max(score.values()) and len({r.data.name for r in top}) >= 1:
            used = [r for r in top if r.animation_data and r.animation_data.action in rel]
            top = used if len(used) == 1 else top
            if len(top) > 1:
                raise ValueError(f"several rigs could play this: name one bone, e.g. \"{top[0].name}/{top[0].data.bones[0].name} x0\"")
        if max(score.values()) or len(rigs) == 1:
            rig = top[0]
    objects = {n for n in bones if not (rig and n in rig.data.bones)}
    for x, p in zip(texts, parsed):
        if p[0][1]:
            plan.append(("moves", Move(x, p)))
            continue
        a = bpy.data.actions.get(p[0][0])
        if a is None:
            known = list(bpy.data.actions.keys()) + (list(rig.data.bones.keys()) if rig else [])
            if p[0][0] in known or p[0][0] in sc.objects:
                raise ValueError(f"{p[0][0]!r} needs a channel, e.g. \"{p[0][0]} x-30..60\" (x y z turn in degrees, mx my mz shift, spin)")
            raise ValueError(f"no bone, object or action named {p[0][0]!r}{_like(p[0][0], known)}")
        if rig is not None and _moves_bones(a, rig, H):
            plan.append(("action", a, rig))
        else:
            own = [o for o in sc.objects if o.animation_data and o.animation_data.action == a]
            if not own:
                raise ValueError(f"action {a.name!r} moves neither bones of a rig here nor an object it is assigned to")
            objects |= {o.name for o in own}
            plan += [("action", a, o) for o in own]
    if not plan:
        if rig is not None:
            plan = [("action", a, rig) for a in bpy.data.actions if _moves_bones(a, rig, H)]
            how = "every action" if plan else None
        anim = [o for o in sc.objects if o.type in ("MESH", "EMPTY") and o.animation_data and (o.animation_data.action or len(o.animation_data.nla_tracks))]
        if not plan and anim:
            objects |= {o.name for o in anim}
            plan, how = [("scene",)], "the scene timeline"
        if not plan and rig is None:
            raise ValueError("nothing here moves: no armature, action or animated object. Name an object, e.g. moves=[\"Door z0..90\"]")
    return rig, plan, objects, how, texts


def _spin_axis(model, name, given):
    if given is not None:
        v = np.array(given, np.float64)
        if np.linalg.norm(v) < 1e-9:
            raise ValueError("spin(0,0,0) has no direction")
        return v / np.linalg.norm(v)
    sub = model.subtree(name)
    t = [p.tris for p in model.parts if p.owners <= sub]
    if not t:
        raise ValueError(f"{name}: no faces to spin")
    t = model.rest[np.concatenate(t)]
    area = np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    c = t.mean(1)
    w = area / max(area.sum(), 1e-30)
    q = c - (c * w[:, None]).sum(0)
    val, vec = np.linalg.eigh((q * w[:, None]).T @ q)  # ascending
    val = np.maximum(val, 1e-30)
    y = model.rest_m[name][:3, 1] / max(np.linalg.norm(model.rest_m[name][:3, 1]), 1e-30)
    far = t.reshape(-1, 3) @ vec[:, 2]
    off = abs(float(model.rest_m[name][:3, 3] @ vec[:, 2]) - (far.min() + far.max()) / 2) / max(far.max() - far.min(), 1e-30)
    # long: a drill, an axle; but a two-blade propeller is long too, across its axis: there the pivot is in the middle
    along = model.rig is not None and abs(float(y @ vec[:, 2])) > 0.95 or val[0] > 0.7 * val[1] and off > 0.2
    if val[1] < 0.3 * val[2] and along:
        k = 2
    elif val[1] < 0.3 * val[2]:
        k = None
    elif 1 - val[1] / val[2] < 0.15:
        k = 0  # flat and round: a wheel, a saw
    elif 1 - val[0] / val[1] < 0.15:
        k = 2
    else:
        k = None
    if k is None:
        raise ValueError(f"{name}: cannot tell which axis it spins about from its shape; give it at rest, e.g. \"{name} spin(0,0,1)\" (its length runs {_p3(vec[:, 2])})")
    ax = vec[:, k]
    M = model.rest_m[name][:3, :3]
    for own in (M / np.maximum(np.linalg.norm(M, axis=0), 1e-30)).T:  # an axis of the bone itself, when it is nearly that
        if abs(own @ ax) > 0.996:
            return own * np.sign(own @ ax)
    for own in np.eye(3):
        if abs(own @ ax) > 0.998:
            return own * np.sign(own @ ax)
    return ax


def run(moves, H, sheet=False, max_poses=MAX_POSES, max_s=MAX_S):
    """-> (answer for the agent, cases for the picture)"""
    t0 = time.perf_counter()
    if isinstance(moves, str):
        moves = [moves]
    edit = _leave_edit()
    try:
        return _tested(moves, H, sheet, max_poses, max_s, t0)
    finally:
        if edit:
            _back_to_edit(edit)


def _tested(moves, H, sheet, max_poses, max_s, t0):
    rig, plan, objects, how, texts = _choose(moves, H)
    if any(x[0] != "moves" for x in plan) and H["sims"]():
        raise RuntimeError("playing an animation would reset unbaked simulations (" + ", ".join(H["sims"]()[:4]) + "): bake them first")
    stage = Stage(rig, [bpy.data.objects[n] for n in sorted(objects)], H)
    answer, cases = None, []
    try:
        answer, cases = _run(rig, plan, objects, stage, H, sheet, max_poses, t0 + max_s, t0)
    finally:
        stage.restore()
    LAST[rig.name if rig else None] = texts or LAST.get(rig.name if rig else None, [])
    if how:
        answer["tested"] += f" ({how})"
    return answer, cases


def _run(rig, plan, objects, stage, H, sheet, max_poses, t_end, t0):
    stage.zero()
    bpy.context.view_layer.update()
    m = Model(rig, objects, H, max([abs(v) for x in plan if x[0] == "moves" for _, ch in x[1].parts for k, _, a, b in ch if k == "move" for v in (a, b)] or [0]))
    m.build()
    J = Judge(m)
    J.t_end = t_end
    movers = {n: Mover(rig, n) for x in plan if x[0] == "moves" for n, _ in x[1].parts}
    spins, held, idle = [], {}, []
    for x in plan:
        if x[0] == "moves":
            for n, ch in x[1].parts:
                for k, ax, _, _ in ch:
                    if k == "spin" and n not in [s[0] for s in spins]:
                        spins.append((n, _spin_axis(m, n, ax)))
    for n in movers:
        if not any(p.owners & m.subtree(n) for p in m.parts):
            idle.append(n)
    links = rig is not None and any(b.constraints for b in rig.pose.bones)
    only_spin = [x for x in plan if x[0] == "moves" and all(k == "spin" for _, ch in x[1].parts for k, *_ in ch)]
    plan = [x for x in plan if x not in only_spin]
    count = [0]
    moved = {}

    def full():
        return count[0] >= max_poses or time.perf_counter() > t_end

    def judge(label, own_spins, slid=(), ranged=False):
        count[0] += 1
        co, M = m.read(), m._matrices()
        H["progress"](f"{label or 'rest'} · {count[0]}")
        ok, low = J.look(co, M, label or "rest", own_spins, slid, ranged)
        H["refresh"]()
        return ok, co, low

    def pose(mv, t):
        """One pose of a move. -> (nothing crosses, vertices)"""
        if t in mv.done:
            return mv.done[t]
        stage.zero()
        want = {}
        if rig is None or objects:
            bpy.context.view_layer.update()
        slid = set()
        for n, ch in mv.values(t):
            turn, shift = [0.0] * 3, [0.0] * 3
            for k, ax, v in ch:
                (turn if k == "turn" else shift)[ax] += v
            if ch:
                want[n] = (np.array(movers[n].put(turn, shift), np.float64), np.array(shift))
            if any(shift):
                slid |= {n}
        bpy.context.view_layer.update()
        M = m._matrices()
        for n, (R, shift) in want.items():  # did the rig let it get there?
            up = None
            if movers[n].bone:
                b = rig.data.bones[n].parent
                up = M[b.name] @ _inv(m.rest_m[b.name]) if b else None
                if up is not None and abs(np.linalg.det(up[:3, :3])) < 1e-9:
                    continue
            elif bpy.data.objects[n].parent is not None:
                continue  # its parent may move too: nothing to compare with
            D = M[n] @ _inv(m.rest_m[n])
            if up is not None:
                D = _inv(up) @ D
            A = D[:3, :3] / np.maximum(np.linalg.norm(D[:3, :3], axis=0), 1e-12)
            off = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R.T @ A) - 1) / 2))))
            head = m.rest_m[n][:3, 3]
            if off > 1.0 or np.linalg.norm(_apply(D, head[None])[0] - head - shift) > 2 * m.tol:
                far = abs(t - mv.rest_t())
                if n not in held or far < held[n][0]:
                    held[n] = (far, movers[n].why() + (f" from {mv.label(t)}" if mv.ranged else ""))
        own = [s for s in spins]
        ok, co, low = judge(mv.label(t), own, slid, mv.ranged)
        if low:
            mv.low.add(t)
        for n in want:
            moved[n] = max(moved.get(n, 0.0), float(np.abs(co - m.rest).max()))
            if n in idle and moved[n] > 1e-4 * m.diag and (len(want) == 1 or links):
                idle.remove(n)  # a control bone: an IK target, the source of a constraint
        mv.span = max(mv.span, float(np.abs(co - m.rest).max()))
        mv.done[t] = (ok, co if len(mv.done) < 60 and len(co) < 200_000 else None)
        return mv.done[t]

    # 1. the rest pose with everything that spins
    base_ok = True
    if spins:
        stage.zero()
        bpy.context.view_layer.update()
        base_ok, *_ = judge("", spins)
    # 2. every move at a few points; actions at their keys
    frames = {}
    for x in plan:
        if x[0] == "moves":
            mv = x[1]
            turn = max([abs(b - a) for _, ch in mv.parts for k, _, a, b in ch if k == "turn"] or [0])
            n = min(max(4, int(math.ceil(turn / 80))), 48)  # a whole turn must not look like no turn
            mv.pts = sorted({i / n for i in range(n + 1)} | {mv.rest_t()}) if mv.ranged else [0.0]
        else:
            act, own = (x[1], x[2]) if x[0] == "action" else (None, None)
            sc = bpy.context.scene
            lo, hi = (act.frame_range[0], act.frame_range[1]) if act else (sc.frame_start, sc.frame_end)
            keys = sorted({float(k.co[0]) for fc in (H["fcurves"](act) if act else []) for k in fc.keyframe_points if lo <= k.co[0] <= hi} | {float(lo), float(hi)})
            if len(keys) > 40:
                keys = [keys[int(i)] for i in np.linspace(0, len(keys) - 1, 40)]
            mids = [(a + b) / 2 for a, b in zip(keys, keys[1:]) if b - a > 1]
            frames[id(x)] = {"name": act.name if act else "timeline", "lo": lo, "hi": hi, "todo": sorted({round(f) for f in keys + mids}), "co": {}, "state": "not tested"}

    def play(x, f):
        d = frames[id(x)]
        if x[0] == "action":
            stage.zero()
            stage.play(x[1], x[2])
        else:
            for o, old in stage.ad:
                if old and o.animation_data and o.animation_data.action != old[0]:
                    o.animation_data.action = old[0]
                    if old[1] is not None:
                        o.animation_data.action_slot = old[1]
        bpy.context.scene.frame_set(int(f))
        ok, co, _ = judge(f"{d['name']} f{int(f)}", spins)
        d["co"][int(f)] = co if len(d["co"]) < 100 else None
        moved["*"] = max(moved.get("*", 0.0), float(np.abs(co - m.rest).max()))
        return ok
    for x in plan:
        if x[0] == "moves":
            for t in x[1].pts:
                if full():
                    break
                pose(x[1], t)
            else:
                x[1].state = "coarse"
        else:
            for f in frames[id(x)]["todo"]:
                if full():
                    break
                play(x, f)
            else:
                frames[id(x)]["state"] = "coarse"
    # 3. finer where things travel far, then the exact limit of every range
    step = 0.02 * m.diag
    clear = []
    for x in plan:
        if x[0] == "moves":
            mv = x[1]
            if mv.state != "coarse":
                continue
            if not mv.ranged:
                mv.state = "all"
                continue
            pts = sorted(mv.done)
            for a, b in zip(pts, pts[1:]):
                ca, cb = mv.done[a][1], mv.done[b][1]
                far = float(np.linalg.norm(ca - cb, axis=1).max()) if ca is not None and cb is not None else 0
                n = min(int(math.ceil(far / step)), 12)
                for k in range(1, n):
                    if full():
                        break
                    pose(mv, a + (b - a) * k / n)
            if full():
                continue
            mv.state = "all"
        else:
            d = frames[id(x)]
            if d["state"] != "coarse":
                continue
            fs = sorted(d["co"])
            for a, b in zip(fs, fs[1:]):
                ca, cb = d["co"][a], d["co"][b]
                far = float(np.linalg.norm(ca - cb, axis=1).max()) if ca is not None and cb is not None else 0
                n = min(int(math.ceil(far / step)), b - a)
                for k in range(1, n):
                    if full():
                        break
                    f = round(a + (b - a) * k / n)
                    if f not in d["co"]:
                        play(x, f)
            if not full():
                d["state"] = "all"
    for x in plan:
        mv = x[1] if x[0] == "moves" else None
        if mv is None or not mv.ranged or not mv.done:
            continue
        if mv.span < 1e-4 * m.diag:
            continue  # nothing moved: there is no range to speak of
        r0, pts = mv.rest_t(), sorted(mv.done)
        fine = max(0.5 / max(mv.width(), 0.5), 1e-3)
        ends = []
        for way in (-1, 1):
            good = r0
            line = [t for t in (reversed(pts) if way < 0 else pts) if (t - r0) * way >= 0]
            bad = None
            for t in line:
                if mv.done[t][0]:
                    good = t
                else:
                    bad = t
                    break
            while bad is not None and bad != r0 and abs(bad - good) > fine and not full():
                mid = (bad + good) / 2
                if pose(mv, mid)[0]:
                    good = mid
                else:
                    bad = mid
            ends.append((good, bad))
        (g0, b0), (g1, b1) = ends
        if b0 is None and b1 is None:
            if mv.state == "all":
                clear.append(f"{mv.text} all" + mv.floor())
            continue
        n, k, ax, a, b = next((n, k, ax, a, b) for n, ch in mv.parts for k, ax, a, b in ch if a != b)
        if b0 == r0 or b1 == r0:
            clear.append(f"{mv.text}: not even {mv.label(r0)}")
        else:
            va, vb = sorted((a + (b - a) * g0, a + (b - a) * g1))
            nd = 1 if k == "turn" else 3
            clear.append(f"{n} {'m' if k == 'move' else ''}{'xyz'[ax]}{_n(round(va, nd) + 0.0)}..{_n(round(vb, nd) + 0.0)} of {_n(a)}..{_n(b)}" + mv.floor())
    # ---------------- the answer
    stuck = [x[1].text for x in plan if x[0] == "moves" and x[1].done and x[1].span < 1e-4 * m.diag and any(a or b for _, ch in x[1].parts for _, _, a, b in ch)]
    for n in movers:
        if n not in idle and n not in held and n not in [s[0] for s in spins] and n in moved and moved[n] < 1e-4 * m.diag:
            idle.append(n)
    if "*" in moved and moved["*"] < 1e-4 * m.diag:
        m.notes["still"] = "the animation moves no mesh"
    cut = []
    if any(s not in ("all",) for s in [x[1].state for x in plan if x[0] == "moves"] + [d["state"] for d in frames.values()]):
        why = "time" if time.perf_counter() > t_end else f"{max_poses} poses"
        for st, txt in (("not tested", "not tested"), ("coarse", "only a few poses of")):
            who = [x[1].text for x in plan if x[0] == "moves" and x[1].state == st] + [d["name"] for d in frames.values() if d["state"] == st]
            if who:
                cut.append(f"{txt} {'; '.join(who[:4])}{' ...' if len(who) > 4 else ''}")
        cut = [f"{why} limit: " + ", ".join(cut)]
    if J.late and not cut:
        cut.append("time limit: the last poses were tested only in part")
    cut += sorted(m.cut)[:3]
    cross = sorted(J.cross.items(), key=lambda kv: -kv[1][0][0])
    nb = len(rig.data.bones) if rig else len(objects)
    what = f"{count[0]} pose{'s' if count[0] != 1 else ''}" + (f" x full turn ({', '.join(f'{n} about {_p3(a)}' for n, a in spins)})" if spins else "") + f", {nb} {'bone' if rig else 'moving object'}{'s' if nb != 1 else ''}, " \
        f"{len(m.obs)} mesh{'es' if len(m.obs) != 1 else ''}, {time.perf_counter() - t0:.1f} s"
    if not count[0]:
        cut.append("no motion tested: name a bone, e.g. moves=[\"Arm x-30..60\"]")
    out = {"ok": True, "tested": what}
    if cut:
        out["cut"] = "; ".join(cut)
    if cross:
        out["cross"] = [f"{n} {_d(v[0])} | {v[1]} | {c} pose{'s' if c != 1 else ''} | rest {_p3(v[2])} / {_p3(v[3])}{f' | {len(J.spots[n])} places' if len(J.spots[n]) > 1 else ''}" for n, (v, c) in cross[:8]]
        if len(cross) > 8:
            out["more"] = f"{len(cross) - 8} more, deepest {cross[8][0]} {_d(cross[8][1][0][0])}"
    if J.open:
        out["open"] = [f"{n} {_d(g)} apart | {lab}" for n, (g, lab) in sorted(J.open.items(), key=lambda kv: -kv[1][0])[:4]]
    if J.low and J.low_fault:
        out["ground"] = [f"{n} {_d(d)} | {lab} | {c} pose{'s' if c != 1 else ''}" for n, (d, lab, c) in sorted(J.low.items(), key=lambda kv: kv[1][0])[:4]]
    if J.skin:
        out["skin"] = [v[1] for v in sorted(J.skin.values(), reverse=True)[:4]]
    if "weights" in m.notes:
        out["weights"] = m.notes["weights"]
    if idle:
        out["idle"] = ", ".join(idle[:6]) + (" moves no mesh" if len(idle) == 1 else " move no mesh")
    if "still" in m.notes:
        out["idle"] = "; ".join(filter(None, [out.get("idle"), m.notes["still"]]))
    if len(out) > 2 or stuck and held:
        out["ok"] = False
    if J.low and not J.low_fault:
        out["ground"] = [f"{n} {_d(d)} | {lab} | {c} pose{'s' if c != 1 else ''}" for n, (d, lab, c) in sorted(J.low.items(), key=lambda kv: kv[1][0])[:2]]
    if held:
        out["held"] = [f"{n}: {w}" for n, (_, w) in list(held.items())[:4]]
    if J.joints:
        jo = sorted(J.joints.items(), key=lambda kv: -kv[1])
        out["joint"] = ", ".join(f"{n} {_d(d)}" for n, d in jo[:3]) + (f" +{len(jo) - 3}" if len(jo) > 3 else "")
    if clear:
        out["clear"] = clear[:8] + ([f"+{len(clear) - 8}"] if len(clear) > 8 else [])
    if J.n_fits:
        out["rest"] = f"{J.n_fits} fit{'s' if J.n_fits != 1 else ''} not counted"
        if J.bad_rest:
            out["rest"] += "; deep: " + ", ".join(f"{n} {_d(d)}" for n, d in sorted(J.bad_rest.items(), key=lambda kv: -kv[1])[:4])
    if J.light:
        li = [n for n in J.light if n not in J.cross]
        if li:
            out["light"] = ", ".join(li[:4]) + (f" +{len(li) - 4}" if len(li) > 4 else "")
    if J.slid_in:
        out["slides"] = ", ".join(f"{n} {_d(g)}" for n, g in sorted(J.slid_in.items(), key=lambda kv: -kv[1])[:3])
    few = [n for n in J.shallow if any(set(n.split(" into ")) == set(c.split(">")) for c in J.cross)]
    if few:
        m.notes["note"] = "; ".join(filter(None, [m.notes.get("note"), *(f"{n}: only {_d(J.shallow[n][0])} of it is inside at rest; from {_d(J.shallow[n][1])} it would count as a slide" for n in few[:2])]))
    past = [n for n in J.over if n not in J.cross]
    if past:
        out["past_edge"] = ", ".join(f"{n} | {J.over[n]}" for n in past[:3])
    if J.hid:
        out["hidden"] = ", ".join(f"{n} {_d(d)} inside {g}" for n, (d, g) in sorted(J.hid.items(), key=lambda kv: -kv[1][0])[:3])
    if J.opens:
        out["opens"] = ", ".join(f"{n} {_d(g)}" for n, g in sorted(J.opens.items(), key=lambda kv: -kv[1])[:3])
    if J.pinched:
        m.notes["note"] = "; ".join(filter(None, [m.notes.get("note"), ", ".join(f"{n}: {c} face{'s' if c != 1 else ''} pinched" for n, c in list(J.pinched.items())[:3])]))
    if "note" in m.notes:
        out["note"] = m.notes["note"]
    if m.skipped:
        out["skipped"] = f"{len(m.skipped)}: " + ", ".join(m.skipped[:3])
    return out, _cases(m, J, cross, plan, frames, stage, spins, movers, pose, play) if sheet else []


# ---------------------------------------------------------------- the picture: the worst moments
def _cases(m, J, cross, plan, frames, stage, spins, movers, pose, play):
    """[{co, a, b (triangles), rest, at, label}] with the meshes as they were in that pose (no need to pose again)."""
    out = []
    P = m.parts

    def again(label):
        """Poses the model as in the label of a finding; -> vertices"""
        base, turn = label, None
        q = re.match(r"^(?:(.*), )?(.+) spin ([\d.]+)$", label)
        if q:
            base, turn = q.group(1) or "rest", (q.group(2), float(q.group(3)))
        stage.zero()
        bpy.context.view_layer.update()
        if base not in ("", "rest"):
            for x in plan:
                if x[0] == "moves":
                    hit = next((t for t in x[1].done if x[1].label(t) == base), None)
                    if hit is not None:
                        for n, ch in x[1].values(hit):
                            tr, sh = [0.0] * 3, [0.0] * 3
                            for k, ax, v in ch:
                                (tr if k == "turn" else sh)[ax] += v
                            if ch:
                                movers[n].put(tr, sh)
                        bpy.context.view_layer.update()
                        break
                else:
                    d = frames[id(x)]
                    if base.startswith(d["name"] + " f") and base[len(d["name"]) + 2:].isdigit():
                        if x[0] == "action":
                            stage.play(x[1], x[2])
                        bpy.context.scene.frame_set(int(base[len(d["name"]) + 2:]))
                        break
        co, M = m.read(), m._matrices()
        if turn:
            s = next(x for x in spins if x[0] == turn[0])
            co = J._turn(co, [np.eye(4)] * len(P), J._spin_parts(s), M, s, math.radians(turn[1]))[0]
        return co
    done = set()
    for n, (v, _) in cross:
        d, label, _, _, w, i, j = v
        if len(out) == 6:
            break
        out.append({"co": again(label), "a": P[i].tris, "b": P[j].tris, "at": np.array(w), "label": f"{n} | {label}", "near": True})
        done.add(label)
    if not out:  # nothing crosses: the ends of the motion
        labels = []
        for x in plan:
            if x[0] == "moves":
                labels += [x[1].label(t) for t in ((min(x[1].done), max(x[1].done)) if x[1].ranged else x[1].done) if x[1].done]
            elif frames[id(x)]["co"]:
                f = sorted(frames[id(x)]["co"])
                labels += [f"{frames[id(x)]['name']} f{f[len(f) // 4]}", f"{frames[id(x)]['name']} f{f[3 * len(f) // 4]}"]
        for lab in list(dict.fromkeys(labels))[:6] or ["rest"]:
            none = np.zeros((0, 3), np.int64)
            out.append({"co": again(lab), "a": none, "b": none, "at": None, "label": lab, "near": False})
    tris = np.concatenate([p.tris for p in P])
    for c in out:
        c["tris"], c["radius"] = tris, m.diag / 2
        if c["near"]:
            side = c["co"][np.unique(c["b"])].mean(0) - c["co"][np.unique(c["a"])].mean(0)
            c["az"], c["el"] = _view(c["co"], tris, c["at"], m.diag, side / max(np.linalg.norm(side), 1e-9))
        else:
            c["az"], c["el"], c["at"] = 30.0, 18.0, (c["co"].min(0) + c["co"].max(0)) / 2
    return out


def _view(co, tris, at, diag, side):
    """The direction from which few faces hide the spot and the two parts stand side by side."""
    T = co[tris]
    best = None
    for el in (18.0, 50.0, -15.0):
        for az in range(0, 360, 45):
            a, e = math.radians(az), math.radians(el)
            d = np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])
            o = at + d * diag * 0.02
            e1, e2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
            h = _cross(d, e2)
            det = np.einsum("ni,ni->n", e1, h)
            ok = np.abs(det) > 1e-14
            inv = np.where(ok, 1 / np.where(ok, det, 1), 0)
            s = o - T[:, 0]
            u = np.einsum("ni,ni->n", s, h) * inv
            q = _cross(s, e1)
            v = q @ d * inv
            t = np.einsum("ni,ni->n", e2, q) * inv
            n = int((ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)).sum()) + 3 * abs(float(d @ side))
            if best is None or n < best[0]:
                best = (n, float(az), el)
    return best[1], best[2]


def save_cases(cases, path):
    data = {}
    for i, c in enumerate(cases):
        data.update({f"co{i}": c["co"].astype(np.float32), f"a{i}": c["a"], f"b{i}": c["b"], f"t{i}": c["tris"],
                     f"v{i}": np.array([*c["at"], c["radius"], c["az"], c["el"], c["near"]], np.float64)})
    np.savez(path, **data)


def show_cases(path):
    """Builds the posed meshes as plain objects. -> [(objects, fixed view)], cleanup"""
    made, out = [], []
    with np.load(path, allow_pickle=False) as z:
        n = sum(k.startswith("co") for k in z.files)
        for i in range(n):
            co, v = z[f"co{i}"], z[f"v{i}"]
            A, B, T = z[f"a{i}"], z[f"b{i}"], z[f"t{i}"]
            code = lambda t: {tuple(x) for x in t.tolist()}
            sa, sb = code(A), code(B)
            rest = np.array([x for x in T.tolist() if tuple(x) not in sa and tuple(x) not in sb], np.int64).reshape(-1, 3)
            obs = []
            for tris, col in ((A, (1.0, 0.35, 0.02, 1)), (B, (0.05, 0.35, 1.0, 1)), (rest, (0.55, 0.55, 0.55, 1))):
                if not len(tris):
                    continue
                used, idx = np.unique(tris, return_inverse=True)
                me = bpy.data.meshes.new("hub_rig")
                me.from_pydata(co[used].tolist(), [], idx.reshape(-1, 3).tolist())
                ob = bpy.data.objects.new("hub_rig", me)
                ob.color = col
                bpy.context.scene.collection.objects.link(ob)
                made.append(ob)
                obs.append(ob)
            lo, hi = co.min(0), co.max(0)
            r = float(v[3])
            out.append((obs, {"center": [float(x) for x in v[:3]], "radius": r * (0.5 if v[6] else 1.0), "az": float(v[4]), "el": float(v[5]),
                              "lo": [float(x) for x in lo], "hi": [float(x) for x in hi]}))

    def cleanup():
        for ob in made:
            me = ob.data
            bpy.data.objects.remove(ob)
            bpy.data.meshes.remove(me)
    return out, cleanup
