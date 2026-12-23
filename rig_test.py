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
CHANNEL = re.compile(rf"^(m?)([xyz])({NUM})(?:\.\.({NUM}))?$")
SPIN_RE = re.compile(rf"^spin(?:\(({NUM}),({NUM}),({NUM})\))?$")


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


def _p3(p):
    return ",".join(_n(round(float(x), 2) + 0.0) for x in p)


# ---------------------------------------------------------------- what the agent asked for
def _split(text):
    """Commas outside parentheses separate the parts of one move."""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth <= 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [x.strip() for x in out + [cur] if x.strip()]


def parse(text):
    """"Boom x-28..20, Stick x10" -> [(name, [(kind, axis, from, to)])]; a part without channels is an action name."""
    parts = []
    for part in _split(text):
        words = re.sub(r"\(([^)]*)\)", lambda m: "(" + re.sub(r"\s", "", m.group(1)) + ")", part).split()
        chans = []
        while len(words) > 1:  # from the right: names may contain spaces
            m, s = CHANNEL.match(words[-1]), SPIN_RE.match(words[-1])
            if m:
                a = float(m.group(3))
                chans.insert(0, ("move" if m.group(1) else "turn", "xyz".index(m.group(2)), a, float(m.group(4)) if m.group(4) else a))
            elif s:
                chans.insert(0, ("spin", tuple(float(x) for x in s.groups()) if s.group(1) else None, 0.0, 0.0))
            else:
                break
            words.pop()
        parts.append((" ".join(words), chans))
    if not parts:
        raise ValueError("empty move")
    if any(not c for _, c in parts) and len(parts) > 1:
        bad = next(n for n, c in parts if not c)
        raise ValueError(f"{bad!r} has no channel: write e.g. \"{bad} x-30..60\" (x y z turn in degrees, mx my mz shift, spin)")
    return parts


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
    """Edges of the triangles E against the triangles T (row by row). -> row, point, how far the edge goes in"""
    n = _cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 1e-14
    rows, pts, poke = [], [], []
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
    if not rows:
        return np.zeros(0, np.int64), np.zeros((0, 3)), np.zeros(0)
    return np.concatenate(rows), np.concatenate(pts), np.concatenate(poke)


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
        self.trees = {}

    def prepare(self, co, weld):
        self.verts, lt = np.unique(self.tris, return_inverse=True)
        self.lt = lt.reshape(-1, 3)                    # faces as indices into self.verts
        self.home = co[self.verts]                     # vertices at rest
        t = self.home[self.lt]
        self.home_box = (t, t.min(1), t.max(1))
        n = _cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None]
        self.face, edges = _facets(self.tris, n, weld)
        self.isl = _islands(self.tris, weld)
        self.n_isl = int(self.isl.max()) + 1 if len(self.isl) else 0
        w = weld[self.tris]
        two = np.array([all(edges[(a, b) if a < b else (b, a)] == 2 for a, b in ((x, y), (y, z), (z, x))) for x, y, z in w.tolist()], bool)
        self.closed = np.ones(self.n_isl, bool)
        np.logical_and.at(self.closed, self.isl, two)
        self.isl_verts = [np.unique(self.lt[self.isl == i]) for i in range(self.n_isl)]
        self.order = np.concatenate(self.isl_verts)
        self.first = np.cumsum([0] + [len(x) for x in self.isl_verts[:-1]])
        self.size = np.sort(self.home.max(0) - self.home.min(0))

    def tree(self, i, v, rigid):
        """BVH of one loose part; a rigid one is built once, in its rest place."""
        if rigid and i in self.trees:
            return self.trees[i]
        t = (self.home if rigid else v)[self.lt[self.isl == i]]
        tree = BVHTree.FromPolygons(t.reshape(-1, 3).tolist(), np.arange(len(t) * 3).reshape(-1, 3).tolist())
        if rigid:
            self.trees[i] = tree
        return tree

    def boxes(self, v):
        q = v[self.order]
        return np.minimum.reduceat(q, self.first), np.maximum.reduceat(q, self.first)


def _apply(M, p):
    return p @ M[:3, :3].T + M[:3, 3]


def contact(a, b, va, vb, Ta, Tb, tol):
    """Everything two parts do to each other in one pose, per pair of loose parts:
    {(ia, ib): (points, face ids, face normals, how far edges go in, inner points, inner depths)}, cut?
    va/vb: their vertices now; Ta/Tb: 4x4 from rest to now (None: the part bends)."""
    lo, hi = np.maximum(va.min(0), vb.min(0)), np.minimum(va.max(0), vb.max(0))
    if (lo > hi).any():
        return {}, False
    tri = []
    for q, v in ((a, va), (b, vb)):
        if v is q.home:
            tri.append(q.home_box)
        else:
            t = v[q.lt]
            tri.append((t, t.min(1), t.max(1)))
    (A, A0, A1), (B, B0, B1) = tri
    ka = np.nonzero(((A0 <= hi) & (A1 >= lo)).all(1))[0]
    kb = np.nonzero(((B0 <= hi) & (B1 >= lo)).all(1))[0]
    i, j, cut = _candidates(A[ka], B[kb])
    i, j = ka[i], kb[j]
    out = {}
    if len(i):
        r1, p1, d1 = _pierce(A[i], B[j])
        r2, p2, d2 = _pierce(B[j], A[i])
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
    a_in = (la[:, None] >= lb[None] - 1e-9).all(2) & (ha[:, None] <= hb[None] + 1e-9).all(2) & b.closed[None]
    b_in = (lb[None] >= la[:, None] - 1e-9).all(2) & (hb[None] <= ha[:, None] + 1e-9).all(2) & a.closed[:, None]
    todo = set(out) | {(int(x), int(y)) for x, y in zip(*np.nonzero(a_in | b_in))}
    for k in todo:
        touched = k in out
        pts, deep = [], []
        for src, dst, si, di, T, lohi, way in ((a, b, k[0], k[1], Tb, (lb[k[1]], hb[k[1]]), a_in), (b, a, k[1], k[0], Ta, (la[k[0]], ha[k[0]]), b_in)):
            if not dst.closed[di] or not touched and not way[k]:
                continue
            q = (va if src is a else vb)[src.isl_verts[si]]
            q = q[((q >= lohi[0]) & (q <= lohi[1])).all(1)]
            if not len(q):
                continue
            if len(q) > 300:
                q = q[np.linspace(0, len(q) - 1, 300).astype(int)]
            if not touched:
                q = q[:12]
            tree = dst.tree(di, va if dst is a else vb, T is not None)
            loc = _apply(np.linalg.inv(T), q) if T is not None else q
            reach = float(np.linalg.norm(lohi[1] - lohi[0])) * 2 + 1.0
            for w, l in zip(q, loc.tolist()):
                l = Vector(l)
                near = tree.find_nearest(l)
                if near[0] is not None and near[3] > tol * 0.05 and _inside(tree, l, reach):
                    pts.append(w)
                    deep.append(near[3])
                elif not touched:
                    break  # one point outside is enough: it is not inside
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


# ---------------------------------------------------------------- the model
class Model:
    def __init__(self, rig, movers, H):
        self.rig, self.H = rig, H
        self.movers = movers            # object mode: names of the objects that move
        self.skipped, self.notes, self.around = [], {}, []
        self.cache, self.cut = {}, set()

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
            box = [o.matrix_world @ Vector(c) for o in family if o.type == "MESH" for c in o.bound_box]
            if box:
                lo, hi = np.array(box).min(0), np.array(box).max(0)
                room = float(np.linalg.norm(hi - lo)) * 0.6
                for o in sc.objects:  # the wall next to a door is often not its parent
                    if o.type == "MESH" and o not in family and o.visible_get():
                        q = np.array([o.matrix_world @ Vector(c) for c in o.bound_box])
                        if (q.min(0) <= hi + room).all() and (q.max(0) >= lo - room).all():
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
        own = self.rest[own] if own.any() else self.rest
        self.lo, self.hi = own.min(0), own.max(0)  # the size of the model, not of the place around it
        self.diag = max(float(np.linalg.norm(self.hi - self.lo)), 1e-6)
        self.tol = 0.003 * self.diag
        self.ground = 0.0 if self.lo[2] >= -self.tol else float(self.lo[2])
        _, weld = np.unique(np.round(self.rest / (1e-5 * self.diag)).astype(np.int64), axis=0, return_inverse=True)
        weld = weld.reshape(-1)
        bins, base = {}, 0
        self.unweighted, self.unweighted_at, over4, off1 = 0, None, 0, 0
        self.bone_ids = {b.name: i for i, b in enumerate(rig.data.bones)} if rig else {}
        names = list(self.bone_ids)
        W1, WB, W2 = (np.full(len(self.rest), -1, np.int64), np.zeros(len(self.rest)), np.full(len(self.rest), -1, np.int64))
        for o in self.obs:
            e = o.evaluated_get(dg)
            me = e.data
            me.calc_loop_triangles()
            t = np.empty(len(me.loop_triangles) * 3, np.int32)
            me.loop_triangles.foreach_get("vertices", t)
            t = t.reshape(-1, 3).astype(np.int64)
            nv = len(me.vertices)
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
                    off1 += abs(s - 1) > 0.02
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
            self.notes["weights"] = "; ".join(filter(None, [self.notes.get("weights")] + extra))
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
        """(world position of the joint, name of the child) when the two parts are neighbours in the skeleton."""
        for x, y in ((a, b), (b, a)):
            for n in x.owners:
                if n not in M:
                    continue
                up = self.parent_of(n)
                if up in y.owners or up is None and self.rig is None and y.mover is None:
                    return M[n][:3, 3], n
        return None

    def subtree(self, name):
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
        self.cache, self.n_fits, self.want_co = {}, 0, False
        self.at_rest(model.rest)

    def frames(self, co, M):
        """Per part, the 4x4 that takes its rest place to this pose; None when it bends."""
        out = []
        for p in self.m.parts:
            if p.rigid:
                T = M[p.mover] @ np.linalg.inv(self.m.rest_m[p.mover]) if p.mover in M else np.eye(4)
                v = p.verts if len(p.verts) < 400 else p.verts[:: len(p.verts) // 200]
                if np.abs(_apply(T, self.m.rest[v]) - co[v]).max() < self.tol * 0.05:
                    out.append(T)
                    continue
                # carried by something else (a constraint, a modifier): is it still one rigid piece?
                a, b = self.m.rest[v], co[v]
                ca, cb = a.mean(0), b.mean(0)
                U, _, Vt = np.linalg.svd((a - ca).T @ (b - cb))
                R = (U @ np.diag([1, 1, np.sign(np.linalg.det(U @ Vt)) or 1]) @ Vt).T
                T = np.eye(4)
                T[:3, :3], T[:3, 3] = R, cb - R @ ca
                out.append(T if np.abs(_apply(T, a) - b).max() < self.tol * 0.05 else None)
            else:
                out.append(None)
        return out

    def pairs(self, co, only=None):
        P = self.m.parts
        lo = np.array([co[p.verts].min(0) for p in P])
        hi = np.array([co[p.verts].max(0) for p in P])
        ok = (lo[:, None] <= hi[None]).all(2) & (hi[:, None] >= lo[None]).all(2)
        for i in range(len(P)):
            for j in range(i + 1, len(P)):
                if ok[i, j] and not (P[i].owners & P[j].owners) and not (P[i].mover is None and P[j].mover is None and P[i].rigid and P[j].rigid) \
                        and (only is None or (i in only) != (j in only)):
                    yield i, j

    def at_rest(self, co):
        P, eye = self.m.parts, np.eye(4)
        for i, j in self.pairs(co):
            a, b = P[i], P[j]
            got, cut = contact(a, b, a.home, b.home, eye if a.rigid else None, eye if b.rigid else None, self.tol)
            if cut:
                self.m.cut.add(f"{a.name}>{b.name}: too many faces")
            for k, c in got.items():
                pts = np.concatenate([c[0], c[4]])
                d = depth_of(c)
                self.fits[(i, j) + k] = (d, pts.min(0) - 2 * self.tol, pts.max(0) + 2 * self.tol)
                if d > self.tol and not self.m.joint(a, b, self.m.rest_m) and self._apart(a, b) > 2:
                    n = f"{a.name}>{b.name}"
                    self.bad_rest[n] = max(self.bad_rest.get(n, 0), d)
        self.n_fits = len(self.fits)
        self.neigh = {}
        for (i, j, _, _), (d, *_x) in self.fits.items():
            if self.m.joint(P[i], P[j], self.m.rest_m) and P[i].rigid and P[j].rigid:
                self.neigh[(i, j)] = True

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
        """[(verdict, depth, point in a at rest, point in b at rest, world point)] for two parts in this pose."""
        P = self.m.parts
        a, b, Ta, Tb = P[i], P[j], F[i], F[j]
        key = None
        if Ta is not None and Tb is not None:
            key = (np.linalg.inv(Tb) @ Ta)[:3].ravel() / np.tile([1, 1, 1, self.m.diag], 3)
            old = self.cache.setdefault((i, j), ([], []))
            same = np.nonzero(np.abs(np.array(old[0]) - key).max(1) < 5e-5)[0] if old[0] else ()
            hit = old[1][same[0]] if len(same) else None  # the same place of one against the other: already judged
            if hit is not None:
                return [(v, d, pa, pb, _apply(Ta, pa[None])[0], k) for v, d, pa, pb, k in hit[0]], hit[1]
        near = self.m.joint(a, b, M)
        world = np.eye(4)
        if key is not None and abs(np.linalg.det(Tb[:3, :3]) - 1) < 1e-4:
            world, to_b = Tb, np.linalg.inv(Tb)
            Ta, Tb = to_b @ Ta, np.eye(4)
            va, vb = _apply(Ta, a.home), b.home
            near = near and (_apply(to_b, near[0][None])[0], near[1])
        else:
            va = _apply(Ta, a.home) if Ta is not None else co[a.verts]
            vb = _apply(Tb, b.home) if Tb is not None else co[b.verts]
        got, cut = contact(a, b, va, vb, Ta, Tb, self.tol)
        if cut:
            self.m.cut.add(f"{a.name}>{b.name}: too many faces")
        out, tol = [], self.tol

        def back(p, T, part):
            if T is not None:
                return _apply(np.linalg.inv(T), p)
            v = va if part is a else vb
            return np.array([part.home[int(((v - x) ** 2).sum(1).argmin())] for x in p]).reshape(-1, 3)
        for k, c in got.items():
            fit = self.fits.get((i, j) + k)
            if fit is not None:
                d0, lo, hi = fit
                p = np.concatenate([c[0], c[4]])
                pa, pb = back(p, Ta, a), back(p, Tb, b)
                z = ((pa >= lo) & (pa <= hi)).all(1) | ((pb >= lo) & (pb <= hi)).all(1)
                zone = z[:len(c[0])], z[len(c[0]):]
                d = depth_of(c, limit=d0 + 2 * tol)
                if not zone[0].all() or not zone[1].all():  # they also meet somewhere else
                    d2 = depth_of(c, ~zone[0], ~zone[1], tol)
                    if d2 > tol:
                        out.append(self._verdict(d2, _where(c, ~zone[0], ~zone[1]), near, a, b, Ta, Tb, back, True) + (k,))
                        continue
                if d > d0 + 2 * tol:
                    out.append(self._verdict(d, _where(c), near, a, b, Ta, Tb, back, True) + (k,))
            else:
                d = depth_of(c, limit=tol)
                if d > tol:
                    out.append(self._verdict(d, _where(c), near, a, b, Ta, Tb, back, False) + (k,))
                elif len(c[0]) and np.linalg.norm(c[0].max(0) - c[0].min(0)) > 10 * tol:
                    w = c[0].mean(0)
                    out.append(("light", d, back(w[None], Ta, a)[0], back(w[None], Tb, b)[0], w, k))
        if key is not None:
            old[0].append(key)
            old[1].append(([(v, d, pa, pb, k) for v, d, pa, pb, _, k in out], bool(got)))
        return [(v, d, pa, pb, _apply(world, w[None])[0], k) for v, d, pa, pb, w, k in out], bool(got)

    def _verdict(self, d, w, near, a, b, Ta, Tb, back, fitted):
        """Neighbours may sink into each other at their joint, if they already met there at rest (or barely do now)."""
        v = "cross"
        if near is not None and (fitted or d < 4 * self.tol):
            small = min(a.size[1], b.size[1])
            if np.linalg.norm(w - near[0]) < 0.75 * small and d < 0.5 * small:
                v = "joint"
        return v, d, back(w[None], Ta, a)[0], back(w[None], Tb, b)[0], w

    def look(self, co, M, label, spins=(), slid=()):
        """Judges the current pose (and the spinning parts in it). -> True when nothing crosses"""
        P, F = self.m.parts, self.frames(co, M)
        seen, clean = {}, True

        def note(i, j, res, lab):
            nonlocal clean
            for v, d, pa, pb, w, k in res:
                n = f"{P[i].name}>{P[j].name}"
                if v == "light":
                    self.light.setdefault(n, d)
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
            res, any_ = self.pair(i, j, co, F, M)
            if any_:
                touching.add((i, j))
            note(i, j, res, label)
        for (i, j) in self.neigh:  # neighbours that came apart
            if (i, j) in touching or (P[i].owners | P[j].owners) & set(slid):
                continue
            gap = self._gap(P[i], P[j], co)
            if gap > 2 * self.tol:
                n = f"{P[i].name}>{P[j].name}"
                if gap > self.open.get(n, (0,))[0]:
                    self.open[n] = (gap, label)
        base = [(self._spin_parts(s), s) for s in spins]
        for (mov, (name, axis)) in base:
            if not mov:
                continue
            D = M[name] @ np.linalg.inv(self.m.rest_m[name])
            ax, c0 = D[:3, :3] @ axis, M[name][:3, 3]
            ax = ax / np.linalg.norm(ax)
            vs = np.unique(np.concatenate([P[i].verts for i in mov]))
            r = np.linalg.norm(_cross(co[vs] - c0, ax), axis=1).max()
            along = (co[vs] - c0) @ ax
            lo = np.minimum(c0 + ax * along.min(), c0 + ax * along.max()) - r * np.sqrt(np.maximum(1 - ax ** 2, 0))
            hi = np.maximum(c0 + ax * along.min(), c0 + ax * along.max()) + r * np.sqrt(np.maximum(1 - ax ** 2, 0))
            others = [j for j in range(len(P)) if j not in mov and (co[P[j].verts].min(0) <= hi).all() and (co[P[j].verts].max(0) >= lo).all()]
            if not others:
                continue
            extra = [(m2, s2) for m2, s2 in base if s2[0] != name and set(m2) & set(others)] or [None]
            for ex in extra:
                for q in range(4 if ex else 1):
                    co1, F1 = co, F
                    if ex and q:
                        co1, F1 = self._turn(co, F, ex[0], M, ex[1], q * math.pi / 2)
                    for k in range(1, SPIN):
                        g = 2 * math.pi * k / SPIN
                        co2, F2 = self._turn(co1, F1, mov, M, (name, axis), g)
                        for i in mov:
                            for j in others:
                                x, y = min(i, j), max(i, j)
                                if P[x].owners & P[y].owners:
                                    continue
                                res, _ = self.pair(x, y, co2, F2, M)
                                note(x, y, res, f"{label + ', ' if label else ''}{name} spin {round(math.degrees(g))}")
        for n, v in seen.items():
            old = self.cross.get(n)
            self.cross[n] = (v if old is None or v[0] > old[0][0] else old[0], (old[1] if old else 0) + 1)
        self._ground(co, label)
        self._stretch(co, label)
        return clean

    def _spin_parts(self, s):
        sub = self.m.subtree(s[0])
        return [i for i, p in enumerate(self.m.parts) if p.owners <= sub]

    def _turn(self, co, F, mov, M, spin, g):
        name, axis = spin
        D = M[name] @ np.linalg.inv(self.m.rest_m[name])
        ax = Vector(D[:3, :3] @ axis).normalized()
        c0 = Vector(M[name][:3, 3])
        R = np.array(Matrix.Translation(c0) @ Matrix.Rotation(g, 4, ax) @ Matrix.Translation(-c0), np.float64)
        F2 = list(F)
        for i in mov:
            F2[i] = None if F[i] is None else R @ F[i]
        if any(f is None for f in F) or co is not None and self.want_co:  # skin that bends needs the vertices themselves
            co = co.copy()
            for i in mov:
                co[self.m.parts[i].verts] = _apply(R, co[self.m.parts[i].verts])
        return co, F2

    def _gap(self, a, b, co):
        va, vb = co[a.verts], co[b.verts]
        box = np.maximum(np.maximum(va.min(0) - vb.max(0), vb.min(0) - va.max(0)), 0)
        if np.linalg.norm(box) > 2 * self.tol:
            return float(np.linalg.norm(box))
        best = np.inf
        for x, y in ((a, b), (b, a)):
            t = co[y.tris]
            tree = BVHTree.FromPolygons(t.reshape(-1, 3).tolist(), np.arange(len(t) * 3).reshape(-1, 3).tolist())
            v = co[x.verts]
            for q in v[:: max(len(v) // 400, 1)].tolist():
                hit = tree.find_nearest(q)
                if hit[0] is not None and hit[3] < best:
                    best = hit[3]
                    if best <= 2 * self.tol:
                        return best
        return float(best)

    def _ground(self, co, label):
        z = co[:, 2]
        if z.min() >= self.m.ground - self.tol:
            return
        for p in self.m.parts:
            d = float(z[p.verts].min() - self.m.ground)
            if d < -self.tol:
                old = self.low.get(p.name)
                self.low[p.name] = ((d, label) if old is None or d < old[0] else old[:2]) + ((old[2] if old else 0) + 1,)

    def _stretch(self, co, label):
        m = self.m
        if not len(m.soft):
            return
        t = co[m.soft]
        ln = np.linalg.norm(t - np.roll(t, -1, 1), axis=2)
        ratio = np.where(m.soft_len > 2 * m.tol, ln / np.maximum(m.soft_len, 1e-12), 1).max(1)
        area = np.linalg.norm(_cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
        flat = (area < 0.1 * m.soft_area) & (m.soft_area > (2 * m.tol) ** 2)
        for i in np.unique(m.soft_name[(ratio > 2.2) | flat]):
            s = m.soft_name == i
            n, worst = int(((ratio > 2.2) & s).sum()), int(np.where(s, ratio, 0).argmax())
            f = int((flat & s).sum())
            old = m.parts[i].name
            score = max(float(ratio[worst]), 1 + f / 10)
            if score > self.skin.get(old, (0,))[0]:
                at = m.rest[m.soft[worst if n else int(np.nonzero(flat & s)[0][0])]].mean(0)
                txt = " and ".join(filter(None, [f"{ratio[worst]:.1f}x, {n} face{'s' if n != 1 else ''}" if n else "", f"{f} face{'s' if f != 1 else ''} crushed" if f else ""]))
                self.skin[old] = (score, f"{old} {txt} | {label} | rest {_p3(at)}")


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
            if act is not None and slot is not None and ad.action_slot != slot:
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
        return ", ".join(dict.fromkeys(names)) or "driver"


# ---------------------------------------------------------------- the test
class Move:
    def __init__(self, text, parts):
        self.text, self.parts = text, parts
        self.ranged = any(a != b for _, ch in parts for _, _, a, b in ch)
        self.done, self.bad, self.span = {}, set(), 0.0
        self.state = "not tested"

    def values(self, t):
        return [(n, [(k, ax, a + (b - a) * t) for k, ax, a, b in ch if k != "spin"]) for n, ch in self.parts]

    def label(self, t):
        return ", ".join(n + "".join(f" {'m' if k == 'move' else ''}{'xyz'[ax]}{_n(round(v, 1 if k == 'turn' else 3) + 0.0)}" for k, ax, v in ch)
                         for n, ch in self.values(t) if ch)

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
    prefix = None
    clean = []
    for x in texts:
        head, sep, tail = x.partition("/")
        if sep and head in sc.objects and head not in bpy.data.actions:
            prefix = head
            x = ", ".join(q[len(head) + 1:] if q.startswith(head + "/") else q for q in _split(x))
        clean.append(x)
    texts = clean
    rigs = [sc.objects[prefix]] if prefix and sc.objects[prefix].type == "ARMATURE" else _rigs()
    if not texts:
        mine = [r for r in rigs if r.name in LAST]
        if len(mine) == 1:
            texts, rigs, how = LAST[mine[0].name], mine, "the last moves"
        elif not rigs and None in LAST:
            texts, how = LAST[None], "the last moves"
        known = {b for r in rigs for b in r.data.bones.keys()} | set(sc.objects.keys())
        if any((n not in known if ch else n not in bpy.data.actions) for x in texts for n, ch in parse(x)):
            texts, how = [], None
    parsed = [parse(x) for x in texts]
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
            raise ValueError(f"no action named {p[0][0]!r}{_like(p[0][0], known)}; to move a bone add a channel, e.g. \"{p[0][0]} x-30..60\"")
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
    if val[1] < 0.3 * val[2] and val[0] > 0.3 * val[1]:
        k = 2  # long: a drill, an axle
    elif 1 - val[1] / val[2] < 0.15:
        k = 0  # flat and round: a wheel, a saw
    elif 1 - val[0] / val[1] < 0.15:
        k = 2
    else:
        raise ValueError(f"{name}: cannot tell which axis it spins about from its shape; give it at rest, e.g. \"{name} spin(0,0,1)\"")
    ax = vec[:, k]
    M = model.rest_m[name][:3, :3]
    for own in (M / np.linalg.norm(M, axis=0)).T:  # an axis of the bone itself, when it is nearly that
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
    m = Model(rig, objects, H)
    m.build()
    J = Judge(m)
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
    seen_co = {}
    moved = {}

    def full():
        return count[0] >= max_poses or time.perf_counter() > t_end

    def judge(label, own_spins, slid=()):
        count[0] += 1
        co, M = m.read(), m._matrices()
        H["progress"](f"{label or 'rest'} · {count[0]}")
        ok = J.look(co, M, label or "rest", own_spins, slid)
        H["refresh"]()
        return ok, co

    def pose(mv, t):
        """One pose of a move. -> (nothing crosses, vertices)"""
        if t in mv.done:
            return mv.done[t]
        stage.zero()
        for o in ([rig] if rig is None else []):
            pass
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
                up = M[b.name] @ np.linalg.inv(m.rest_m[b.name]) if b else None
            elif bpy.data.objects[n].parent is not None:
                continue  # its parent may move too: nothing to compare with
            D = M[n] @ np.linalg.inv(m.rest_m[n])
            if up is not None:
                D = np.linalg.inv(up) @ D
            A = D[:3, :3] / np.maximum(np.linalg.norm(D[:3, :3], axis=0), 1e-12)
            off = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R.T @ A) - 1) / 2))))
            head = m.rest_m[n][:3, 3]
            if off > 1.0 or np.linalg.norm(_apply(D, head[None])[0] - head - shift) > 2 * m.tol:
                held[n] = movers[n].why()
        own = [s for s in spins]
        ok, co = judge(mv.label(t), own, slid)
        for n in want:
            moved[n] = max(moved.get(n, 0.0), float(np.abs(co - m.rest).max()))
            if n in idle and moved[n] > 1e-4 * m.diag and (len(want) == 1 or links):
                idle.remove(n)  # a control bone: an IK target, the source of a constraint
        mv.done[t] = (ok, co if len(mv.done) < 6 else None)
        return mv.done[t]

    # 1. the rest pose with everything that spins
    base_ok = True
    if spins:
        stage.zero()
        bpy.context.view_layer.update()
        base_ok, _ = judge("", spins)
    # 2. every move at a few points; actions at their keys
    frames = {}
    for x in plan:
        if x[0] == "moves":
            mv = x[1]
            mv.pts = sorted({0.0, 0.25, 0.5, 0.75, 1.0, mv.rest_t()}) if mv.ranged else [0.0]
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
        ok, co = judge(f"{d['name']} f{int(f)}", spins)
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
                clear.append(f"{mv.text} all")
            continue
        n, k, ax, a, b = next((n, k, ax, a, b) for n, ch in mv.parts for k, ax, a, b in ch if a != b)
        if b0 == r0 or b1 == r0:
            clear.append(f"{mv.text}: not even {mv.label(r0)}")
        else:
            va, vb = sorted((a + (b - a) * g0, a + (b - a) * g1))
            nd = 1 if k == "turn" else 3
            clear.append(f"{n} {'m' if k == 'move' else ''}{'xyz'[ax]}{_n(round(va, nd) + 0.0)}..{_n(round(vb, nd) + 0.0)} of {_n(a)}..{_n(b)}")
    # ---------------- the answer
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
    cut += sorted(m.cut)[:3]
    cross = sorted(J.cross.items(), key=lambda kv: -kv[1][0][0])
    nb = len(rig.data.bones) if rig else len(objects)
    what = f"{count[0]} pose{'s' if count[0] != 1 else ''}" + (f" + {SPIN} spin steps each ({', '.join(f'{n} about {_p3(a)}' for n, a in spins)})" if spins else "") + f", {nb} {'bone' if rig else 'moving object'}{'s' if nb != 1 else ''}, " \
        f"{len(m.obs)} mesh{'es' if len(m.obs) != 1 else ''}, {time.perf_counter() - t0:.1f} s"
    if not count[0]:
        what += "; no motion tested"
    out = {"ok": True, "tested": what}
    if cut:
        out["cut"] = "; ".join(cut)
    if cross:
        out["cross"] = [f"{n} {_n(round(v[0], 3))} | {v[1]} | {c} pose{'s' if c != 1 else ''} | rest {_p3(v[2])} / {_p3(v[3])}{f' | {len(J.spots[n])} places' if len(J.spots[n]) > 1 else ''}" for n, (v, c) in cross[:8]]
        if len(cross) > 8:
            out["more"] = f"{len(cross) - 8} more, deepest {cross[8][0]} {_n(round(cross[8][1][0][0], 3))}"
    if J.open:
        out["open"] = [f"{n} {_n(round(g, 3))} apart | {lab}" for n, (g, lab) in sorted(J.open.items(), key=lambda kv: -kv[1][0])[:4]]
    if J.low:
        out["ground"] = [f"{n} {_n(round(d, 3))} | {lab} | {c} pose{'s' if c != 1 else ''}" for n, (d, lab, c) in sorted(J.low.items(), key=lambda kv: kv[1][0])[:4]]
    if J.skin:
        out["skin"] = [v[1] for v in sorted(J.skin.values(), reverse=True)[:4]]
    if "weights" in m.notes:
        out["weights"] = m.notes["weights"]
    if idle:
        out["idle"] = ", ".join(idle[:6]) + (" moves no mesh" if len(idle) == 1 else " move no mesh")
    if "still" in m.notes:
        out["idle"] = "; ".join(filter(None, [out.get("idle"), m.notes["still"]]))
    if len(out) > 2:
        out["ok"] = False
    if held:
        out["held"] = [f"{n}: {w}" for n, w in list(held.items())[:4]]
    if J.joints:
        jo = sorted(J.joints.items(), key=lambda kv: -kv[1])
        out["joint"] = ", ".join(f"{n} {_n(round(d, 3))}" for n, d in jo[:3]) + (f" +{len(jo) - 3}" if len(jo) > 3 else "")
    if clear:
        out["clear"] = clear[:8] + ([f"+{len(clear) - 8}"] if len(clear) > 8 else [])
    if J.n_fits:
        out["rest"] = f"{J.n_fits} fit{'s' if J.n_fits != 1 else ''} not counted"
        if J.bad_rest:
            out["rest"] += "; deep: " + ", ".join(f"{n} {_n(round(d, 3))}" for n, d in sorted(J.bad_rest.items(), key=lambda kv: -kv[1])[:4])
    if J.light:
        li = [n for n in J.light if n not in J.cross]
        if li:
            out["light"] = ", ".join(li[:4]) + (f" +{len(li) - 4}" if len(li) > 4 else "")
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
        q = re.match(r"^(?:(.*), )?(.+) spin (\d+)$", label)
        if q:
            base, turn = q.group(1) or "rest", (q.group(2), int(q.group(3)))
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
            J.want_co = True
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
