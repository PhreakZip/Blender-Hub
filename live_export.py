"""Live model export for the Blender Hub app. Imported by worker.py the first time the app watches a worker.

export(known, agent_of, stop, busy) -> (manifest, blobs, more) on Blender's main thread, between commands.

- The manifest lists what is visible (evaluated: modifiers, Geometry Nodes, instances) with its transform, materials
  and the id of its geometry. Geometry and images are content-addressed blobs: only ids the app does not have yet
  (`known`) are built, so an unchanged object costs a hash and nothing travels.
- It only READS the scene. Nothing is created, linked, selected or changed.

Geometry blob "BHG1": magic, u32 header length, JSON header (padded to 4), then the buffers, little-endian:
  vertices  32 bytes per corner: position f32x3, normal i16x4 (normalized), uv f32x2, colour u8x4 (sRGB)
  triangles u32x3, sorted by material slot; edges u32x2 (the real mesh edges, for the wireframe)
Image blob "BHI1": magic, u32 width, u32 height, RGBA8 rows from the bottom up. Otherwise the original PNG/JPG/WebP.
"""
import hashlib
import json
import math
import os
import struct
import time

import bpy
import numpy as np

import live_paint

MESH_TYPES = {"MESH", "CURVE", "FONT", "SURFACE", "META"}
MAX_TRIS_OBJECT = 1_000_000   # one mesh
MAX_TRIS_TOTAL = 2_000_000    # all different meshes together (memory)
MAX_TRIS_DRAWN = 8_000_000    # with every instance counted (drawing speed)
MAX_NODES = 6000
MAX_IMAGE = 2048
VERT = np.dtype([("p", "<f4", 3), ("n", "<i2", 4), ("uv", "<f4", 2), ("c", "u1", 4)])
_IMG = {}       # image key -> (stamp, id): avoids hashing the same pixels on every publish
_IMG_AT = {}    # image name -> time of the last read of unsaved pixels
_STALE = [False]  # this pass reused pixels read less than a second ago: another pass must follow
_SEEN = {}      # image -> id, during one pass
_ENCODED = set()  # ids of float images that were sent as sRGB bytes
_AGED = set()   # ids of this pass whose pixels may be older than the image
# painting (live_paint.py)
_PAINTED = {}   # what a tree of nodes computes -> (blob id, its highest value, what is only approximate)
_READY = {}     # painted pictures that no finished pass has carried away yet
_LAST = {}      # input of a material -> its last painted leaf, shown until the new one is there
_PIXELS = {}    # image id -> its pixels, small, while there is something left to paint
_MORE = [False]  # pictures are left for the next pass
_SPENT = [0.0]  # seconds painted in this pass
_BUSY = [lambda: False]
MAX_PAINT_S = 0.3
MAX_PIXELS = 64_000_000  # bytes in _PIXELS


class _All:
    def __contains__(self, _):
        return True


def _id(prefix, *parts):
    h = hashlib.blake2b(digest_size=16)
    for p in parts:
        h.update(p)
    return prefix + h.hexdigest()


def _get(coll, attr, n, dtype):
    a = np.empty(n, dtype=dtype)
    if n:
        coll.foreach_get(attr, a)
    return a


def _f(v, nd=5):
    """A finite rounded float: one NaN would make the whole manifest unreadable."""
    v = float(v)
    return round(v, nd) if math.isfinite(v) else 0.0


def blob_ids(manifest):
    out, todo = {n["g"] for n in manifest["nodes"] if n.get("g")}, list(manifest["mats"].values())
    while todo:
        for v in todo.pop().values():
            if isinstance(v, dict):
                if isinstance(v.get("tex"), str):
                    out.add(v["tex"])
                todo.append(v)
    return out


# ---------------------------------------------------------------- geometry
def _corner_colors(me, name, vi, loop_poly):
    """(corners x 4 uint8 sRGB, exact?) of a colour attribute, or of any other attribute a material reads as a colour."""
    attr = me.attributes.get(name) if name else me.color_attributes.active_color
    if attr is None:  # Blender reads a missing attribute as black
        return np.tile(np.array([0, 0, 0, 255], np.uint8), (len(vi), 1)), True
    n, t = len(attr.data), attr.data_type
    if t in ("FLOAT_COLOR", "BYTE_COLOR"):
        col = _get(attr.data, "color_srgb", n * 4, np.float32).reshape(-1, 4)
    elif t in ("FLOAT", "INT", "BOOLEAN", "INT8", "FLOAT_VECTOR", "FLOAT2"):
        k = {"FLOAT_VECTOR": 3, "FLOAT2": 2}.get(t, 1)
        raw = _get(attr.data, "vector" if k > 1 else "value", n * k,
                   np.float32 if t.startswith("FLOAT") else bool if t == "BOOLEAN" else np.int32).astype(np.float32).reshape(-1, k)
        lin = np.zeros((n, 3), np.float32)
        lin[:, :k] = raw
        if k == 1:
            lin[:] = raw
        lin = np.nan_to_num(lin).clip(0, 1)
        col = np.ones((n, 4), np.float32)
        col[:, :3] = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    else:
        return np.full((len(vi), 4), 255, np.uint8), False
    col = np.rint(np.nan_to_num(col) * 255).clip(0, 255).astype(np.uint8)
    if attr.domain == "POINT":
        return col[vi], True
    if attr.domain == "FACE":
        return col[loop_poly], True
    if attr.domain == "CORNER":
        return col, True
    return np.full((len(vi), 4), 255, np.uint8), False


def _geometry(me, uv_names, color_names, known):
    """(blob id, blob or None if the app already has it, what is only approximate). uv_names / color_names: what the
    material of each slot reads (None: nothing named, the render UV map / the active colour)."""
    me.calc_loop_triangles()
    nv, nl, nt, ne = len(me.vertices), len(me.loops), len(me.loop_triangles), len(me.edges)
    co = _get(me.vertices, "co", nv * 3, np.float32)
    vi = _get(me.loops, "vertex_index", nl, np.int32)
    tri = _get(me.loop_triangles, "loops", nt * 3, np.int32)
    mat = _get(me.loop_triangles, "material_index", nt, np.int32)
    edge = _get(me.edges, "vertices", ne * 2, np.int32)
    no = _get(me.corner_normals, "vector", nl * 3, np.float32) if nl else np.empty(0, np.float32)
    approx = set()
    finite = np.isfinite(co)
    if not finite.all():
        approx.add("invalid coordinates")
        co = np.nan_to_num(co, nan=0.0, posinf=0.0, neginf=0.0)
    no = np.nan_to_num(no)
    loop_poly = loop_slot = None
    if nl and (len(set(uv_names)) > 1 or any(c is not None for c in color_names)):
        np_ = len(me.polygons)
        loop_poly = np.repeat(np.arange(np_), _get(me.polygons, "loop_total", np_, np.int32))
        loop_slot = _get(me.polygons, "material_index", np_, np.int32)[loop_poly]
        loop_slot = loop_slot.clip(0, max(len(uv_names) - 1, 0))
    uv, layers = None, {}
    base = next((x for x in me.uv_layers if x.active_render), None)
    for name in set(uv_names) or {None}:
        layer = me.uv_layers.get(name) if name else base
        if name and layer is None:
            approx.add("UV Map")
        layers[name] = _get((layer or base).uv, "vector", nl * 2, np.float32).reshape(-1, 2) if (layer or base) is not None and nl else None
    if len(layers) == 1:
        uv = next(iter(layers.values()))
    elif any(a is not None for a in layers.values()):  # each slot reads its own UV map
        uv = np.zeros((nl, 2), np.float32)
        for i, name in enumerate(uv_names):
            if layers[name] is not None:
                at = loop_slot == i
                uv[at] = layers[name][at]
    if uv is not None:
        uv = np.nan_to_num(uv)
    col = None
    if nl and me.color_attributes.active_color is not None:
        col = _corner_colors(me, None, vi, None if loop_poly is None else loop_poly) if me.color_attributes.active_color.domain != "FACE" else None
        col = col[0] if col else None
    for i, name in enumerate(color_names):
        if name is not None and nl:
            got, exact = _corner_colors(me, name, vi, loop_poly)
            if not exact:
                approx.add("Attribute")
            if col is None:
                col = np.full((nl, 4), 255, np.uint8)
            at = loop_slot == i
            col = np.where(at[:, None], got, col).astype(np.uint8)
    parts = [struct.pack("<4I", nv, nl, nt, ne), co, vi, tri, mat, edge, no]
    parts += [b"uv", uv] if uv is not None else [b"-"]
    parts += [b"col", col] if col is not None else [b"-"]
    gid = _id("g_", *[p if isinstance(p, bytes) else np.ascontiguousarray(p).tobytes() for p in parts])
    if gid in known:
        return gid, None, approx
    # loose vertices of edges (no face corner) are appended after the corners
    corner = np.full(nv, -1, dtype=np.int64)
    corner[vi] = np.arange(nl)
    used = np.unique(edge) if ne else np.empty(0, np.int32)
    loose = used[corner[used] < 0] if len(used) else used
    corner[loose] = nl + np.arange(len(loose))
    v = np.zeros(nl + len(loose), dtype=VERT)
    co = co.reshape(-1, 3)
    v["p"][:nl] = co[vi]
    v["p"][nl:] = co[loose]
    if nl:
        v["n"][:nl, :3] = np.rint(no.reshape(-1, 3).clip(-1, 1) * 32767)
    if uv is not None:
        v["uv"][:nl] = uv.reshape(-1, 2)
    v["c"][:] = 255
    if col is not None:
        v["c"][:nl] = col
    order = np.argsort(mat, kind="stable")
    tri = tri.reshape(-1, 3)[order].astype("<u4")
    mat = mat[order]
    groups = []
    if nt:
        cut = np.flatnonzero(np.diff(mat)) + 1
        for a, b in zip([0, *cut], [*cut, nt]):
            groups.append([int(mat[a]), int(a) * 3, int(b - a) * 3])
    edges = corner[edge].astype("<u4") if ne else np.empty(0, "<u4")
    good = co[finite.reshape(-1, 3).all(1)]
    lo, hi = (good.min(0), good.max(0)) if len(good) else (np.zeros(3), np.zeros(3))
    head = {"nv": len(v), "nt": nt, "ne": ne, "groups": groups, "bbox": [lo.tolist(), hi.tolist()],
            "uv": uv is not None, "col": bool(col is not None and len(col) and (col != 255).any())}
    js = json.dumps(head, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    return gid, b"BHG1" + struct.pack("<I", len(js)) + js + v.tobytes() + tri.tobytes() + edges.tobytes(), approx


# ---------------------------------------------------------------- images
def _magic(b):
    return b[:8] == b"\x89PNG\r\n\x1a\n" or b[:3] == b"\xff\xd8\xff" or (b[:4] == b"RIFF" and b[8:12] == b"WEBP")


def _image(im, known, blobs):
    """Blob id of an image, or None when it has no pixels (missing file)."""
    k = im.as_pointer()
    if k not in _SEEN or not (_SEEN[k] is None or _SEEN[k] in known or _SEEN[k] in blobs):
        _SEEN[k] = _image_id(im, known, blobs)
    return _SEEN[k]


def _image_id(im, known, blobs):
    key = None
    if not im.is_dirty:
        if im.packed_file is not None:
            data = im.packed_file.data
            tid = _id("t_", data)
            if _magic(data[:12]):
                if tid not in known and tid not in blobs:
                    blobs[tid] = bytes(data)
                return tid
            key, stamp = f"packed:{tid}:{im.colorspace_settings.name}", None
        elif im.source == "FILE" and im.filepath:
            path = bpy.path.abspath(im.filepath, library=im.library)
            try:
                st = os.stat(path)
                key, stamp = (path, im.colorspace_settings.name), (st.st_mtime_ns, st.st_size)  # one file can be colour in one image and data in another
                hit = _IMG.get(key)
                if hit and hit[0] == stamp and (hit[1] in known or hit[1] in blobs):
                    return hit[1]
                with open(path, "rb") as f:
                    data = f.read()
                if _magic(data[:12]):
                    tid = _id("t_", data)
                    if tid not in known and tid not in blobs:
                        blobs[tid] = data
                    _IMG[key] = (stamp, tid)
                    return tid
            except OSError:
                return None
        if key:  # another file type
            hit = _IMG.get(key)
            if hit and hit[0] == stamp and (hit[1] in known or hit[1] in blobs):
                return hit[1]
            px = live_paint.read_image(im, MAX_IMAGE)[0]
            if px is None:
                return None
            tid = _send(_as_bytes(im, px, True), known, blobs, px.dtype != np.uint8 and im.colorspace_settings.name not in ("Non-Color", "Raw"))
            _IMG[key] = stamp, tid
            return tid
    # painted or generated: the pixels in memory
    w, h = im.size
    if not w or not h:
        return None
    stamp = w, h, im.colorspace_settings.name
    key = f"px:{im.name_full}"
    hit = _IMG.get(key)
    now = time.time()
    if hit and hit[0] == stamp and now - _IMG_AT.get(key, 0) < 1.0 and (hit[1] in known or hit[1] in blobs):
        _STALE[0] = True
        _AGED.add(hit[1])
        return hit[1]
    ch = im.channels
    px = np.empty(w * h * ch, dtype=np.float32)
    im.pixels.foreach_get(px)
    px = px.reshape(h, w, ch)
    step = max(1, -(-max(w, h) // MAX_IMAGE))
    tid = _send(_as_bytes(im, px[::step, ::step]), known, blobs, im.is_float and im.colorspace_settings.name not in ("Non-Color", "Raw"))
    _IMG[key], _IMG_AT[key] = (stamp, tid), now
    return tid


def _as_bytes(im, px, light=None):
    """light: are these floats linear? (Asking a file's image would load it.)"""
    if px.dtype == np.uint8:
        return px
    if (im.is_float if light is None else light) and im.colorspace_settings.name not in ("Non-Color", "Raw"):  # float images are linear
        px = np.concatenate([live_paint.srgb(px[..., :3]), px[..., 3:]], axis=2)
    out = np.full((*px.shape[:2], 4), 255, dtype=np.uint8)
    n = min(px.shape[2], 4)
    out[..., :n] = np.rint(np.nan_to_num(px[..., :n]).clip(0, 1) * 255)
    if px.shape[2] < 3:
        out[..., 1] = out[..., 2] = out[..., 0]
    return out


def _send(px, known, blobs, coded=False):
    data = b"BHI1" + struct.pack("<2I", px.shape[1], px.shape[0]) + px.tobytes()
    tid = _id("t_", data, b"coded" if coded else b"")  # the same bytes can be data in another image
    if coded:
        _ENCODED.add(tid)
    if tid not in known and tid not in blobs:
        blobs[tid] = data
    return tid


def _pixels(im, tid):
    if tid not in _PIXELS:
        got = live_paint.read_image(im, live_paint.SIZE, True)
        while _PIXELS and sum(x[0].nbytes for x in _PIXELS.values() if x[0] is not None) > MAX_PIXELS:
            _PIXELS.pop(next(iter(_PIXELS)))
        _PIXELS[tid] = got
    return _PIXELS[tid]


# ---------------------------------------------------------------- materials
class _Mat:
    """Reads a node tree into one fixed description (see app/static/gl.js). What the viewer cannot compute exactly is
    replaced by a constant and named in `approx`, so the app can say so."""

    def __init__(self, m, known, blobs):
        self.m, self.known, self.blobs = m, known, blobs
        self.approx, self.uv, self.vc = set(), None, None
        self.busy, self.lost, self.memo = False, False, {}

    def miss(self, node):
        self.approx.add(getattr(node, "bl_label", None) or str(node))

    source = staticmethod(live_paint.source)

    def whole(self, f, sock, peak):
        """What this input is: as the app can draw it by itself or, when that loses something of its images, as one picture
        painted from its nodes. peak: values above 1 count (a glow): the leaf carries its highest one in "k"."""
        key = (f.__name__, sock.as_pointer())
        if self.busy:
            if key not in self.memo:
                self.memo[key] = f(sock)
            return self.memo[key]
        nodes = live_paint.upstream([sock])
        r = self.plain(sock)
        if r:
            return r if f == self._leaf else {"a": r}
        if any(n.bl_idname == "ShaderNodeTexImage" for n in nodes) and any(n.mute or n.bl_idname in live_paint.KNOWN for n in nodes):
            was, real = (set(self.approx), self.uv, self.vc), (self.known, self.blobs)
            self.known, self.blobs, self.lost = _All(), {}, False  # only to see whether something gets lost: no image travels for it
            try:
                self.raw(f, sock)
            finally:
                self.known, self.blobs = real
                self.approx, self.uv, self.vc = set(was[0]), *was[1:]
            if self.lost:
                p = self.paint([sock], lambda P: P.val(sock) if sock.type == "VALUE" else P.at(sock), "one", sock.type == "VALUE", peak)
                if p:
                    return p if f == self._leaf else {"a": p}
        return self.raw(f, sock)

    def plain(self, sock):
        """A colour computed from nothing but colours is known exactly."""
        nodes = live_paint.upstream([sock])
        if not nodes or not all(n.bl_idname in live_paint.KNOWN | {"ShaderNodeRGB", "ShaderNodeValue"} for n in nodes):
            return None
        P = live_paint.Paint([sock], {}, {})
        v = (P.val if sock.type == "VALUE" else P.at)(sock)[0, 0]
        return None if P.approx else self.const([float(x) for x in v] if len(v) > 1 else float(v[0]))

    def raw(self, f, sock):
        self.busy, self.memo = True, {}
        try:
            return f(sock)
        finally:
            self.busy = False

    def paint(self, socks, get, tag, data, peak):
        """A leaf with the picture get(Paint) computes from these inputs, or None."""
        was, uv = set(self.approx), self.uv
        place = (self.m.name_full, tag, *((s.node.name, s.identifier) for s in socks))
        try:
            pics, ids, uvs = {}, [], set()
            for n in live_paint.upstream(socks):
                if n.bl_idname != "ShaderNodeTexImage" or n.mute or not n.image:
                    continue
                im, d, self.uv = n.image, {}, None
                self.mapping(n, d)
                uvs.add(self.uv)
                if im.source in ("SEQUENCE", "MOVIE", "TILED") or n.projection != "FLAT":
                    self.miss(n)
                k = _image(im, _All(), {})
                if k is None:
                    raise live_paint.CannotPaint
                d = {"id": k, "data": im.colorspace_settings.name in ("Non-Color", "Raw", "Linear Rec.709"), "alpha": im.alpha_mode, "xf": d.get("xf", [0, 0, 0, 1, 1]), "near": n.interpolation == "Closest",
                     "ext": {"REPEAT": None, "MIRROR": "mirror", "CLIP": "clip"}.get(n.extension, "extend"), "name": im.name}
                pics[n.as_pointer()] = d
                ids.append(d)
            if len(uvs) != 1 or uv and uvs != {uv}:
                raise live_paint.CannotPaint  # no image, or two UV maps
            self.uv = next(iter(uvs))
            key = _id("p_", repr((tag, data, peak, ids)).encode(), live_paint.signature(socks).encode())
            hit = _PAINTED.get(key)
            if hit and hit[0] in _READY and hit[0] not in self.known:
                self.blobs[hit[0]] = _READY[hit[0]]
            if not hit or not (hit[0] in self.known or hit[0] in self.blobs):
                P = live_paint.Paint(socks, pics, _BUSY[0])
                if _SPENT[0] > MAX_PAINT_S or _AGED & {d["id"] for d in ids}:
                    raise live_paint.Later
                t0 = time.perf_counter()
                try:
                    P.load(_pixels)
                    px, top = P.picture_of(get, data, peak)
                finally:
                    _SPENT[0] += time.perf_counter() - t0
                t0 = time.perf_counter()
                blob = b"BHI1" + struct.pack("<2I", P.w, P.h) + px.tobytes()
                hit = _id("t_", blob), top, sorted(P.approx), P.place
                self.blobs[hit[0]] = _READY[hit[0]] = blob
                if len(_PAINTED) > 500:
                    _PAINTED.clear()
                    _LAST.clear()
                _PAINTED[key] = hit
                _SPENT[0] += time.perf_counter() - t0
            self.approx.update(hit[2])
            r = dict(hit[3], tex=hit[0], name=ids[0]["name"])
            if data:
                r["lin"] = True
            if peak and hit[1] > 1:
                r["k"] = _f(hit[1], 4)
            _LAST[place] = r, self.uv
            return dict(r)
        except live_paint.Later:
            _MORE[0] = True
            self.approx, self.uv = was, uv
            r, at = _LAST.get(place, (None, None))
            if r and r["tex"] in _READY and r["tex"] not in self.known:
                self.blobs[r["tex"]] = _READY[r["tex"]]
            if r and (r["tex"] in self.known or r["tex"] in self.blobs) and uv in (None, at):
                self.uv = at
                return dict(r)
            return None
        except live_paint.CannotPaint:
            self.approx, self.uv = was, uv
            return None

    @staticmethod
    def const(v):
        if hasattr(v, "__len__"):
            c = [_f(x) for x in v]
            return {"c": (c + [1.0] * 4)[:4]}
        f = _f(v)
        return {"c": [f, f, f, 1.0]}

    def mapping(self, nd, out):
        """Vector input of an image: UV (one layer per material) with an optional constant Mapping."""
        src = self.source(nd.inputs.get("Vector"))
        for _ in range(2):
            if src is None:
                return
            n, sock = src
            if n.bl_idname == "ShaderNodeUVMap":
                if n.uv_map:
                    if self.uv not in (None, n.uv_map):
                        self.miss(n)
                    self.uv = self.uv or n.uv_map
                return
            if n.bl_idname == "ShaderNodeTexCoord" and sock.name == "UV":
                return
            if n.bl_idname == "ShaderNodeMapping" and n.vector_type == "POINT" \
                    and not any(n.inputs[k].is_linked for k in ("Location", "Rotation", "Scale")):
                lo, ro, sc = (list(n.inputs[k].default_value) for k in ("Location", "Rotation", "Scale"))
                if abs(ro[0]) + abs(ro[1]) > 1e-5:
                    self.miss(n)
                out["xf"] = [_f(x, 6) for x in (lo[0], lo[1], ro[2], sc[0], sc[1])]
                src = self.source(n.inputs["Vector"])
                continue
            self.miss(n)
            return

    def leaf(self, sock, peak=False):
        return self.whole(self._leaf, sock, peak)

    def color(self, sock, peak=False):
        """A leaf, or one mix of two leaves: {"a","b","op","f"}."""
        return self.whole(self._color, sock, peak)

    def _leaf(self, sock):
        src = self.source(sock)
        if src is None:
            return self.const(sock.default_value)
        nd, out = src
        t = nd.bl_idname
        r = self.plain(sock)
        if r:
            return r
        if nd.mute:
            self.miss(nd)
            self.lost |= live_paint.has_image(sock)
            return self.const(getattr(sock, "default_value", 0.8))
        if t == "ShaderNodeTexImage":
            im = nd.image
            if im is None:
                return {"c": [0, 0, 0, 1]}
            if im.source in ("SEQUENCE", "MOVIE", "TILED") or nd.projection != "FLAT":
                self.miss(nd)
            if out.name == "Alpha" and im.alpha_mode == "NONE":
                return self.const(1.0)
            r = {"tex": _image(im, self.known, self.blobs), "name": im.name}
            if im.colorspace_settings.name in ("Non-Color", "Raw", "Linear Rec.709") and r["tex"] not in _ENCODED:
                r["lin"] = True
            if nd.interpolation == "Closest":
                r["near"] = True
            if nd.extension != "REPEAT":
                r["ext"] = "mirror" if nd.extension == "MIRROR" else ("clip" if nd.extension == "CLIP" else "extend")
            if out.name == "Alpha":
                r["ch"] = "a"
            self.mapping(nd, r)
            return r
        if t in ("ShaderNodeVertexColor", "ShaderNodeAttribute"):
            name = nd.layer_name if t == "ShaderNodeVertexColor" else nd.attribute_name
            if t == "ShaderNodeAttribute" and nd.attribute_type != "GEOMETRY":
                self.miss(nd)
            if t == "ShaderNodeAttribute" and not name:
                return self.const(0.0)
            if self.vc not in (None, name):
                self.miss(nd)
            self.vc = name if self.vc is None else self.vc
            return {"vc": name, **({"ch": "a"} if out.name == "Alpha" else {})}
        if t in ("ShaderNodeRGB", "ShaderNodeValue"):
            return self.const(out.default_value)
        if t == "ShaderNodeSeparateColor" and nd.mode == "RGB":  # packed channels (ORM)
            r = dict(self.leaf(nd.inputs[0]))
            ch = {"Red": "r", "Green": "g", "Blue": "b"}.get(out.name)
            if "c" in r:
                return self.const(r["c"]["rgb".index(ch)] if ch else 0.0)
            r["ch"] = ch or "r"
            return r
        if t == "ShaderNodeInvert" and not nd.inputs[0].is_linked:
            r = dict(self.leaf(nd.inputs[1]))
            if "c" in r:
                f = nd.inputs[0].default_value
                return self.const([x * (1 - f) + (1 - x) * f for x in r["c"][:3]])
            if nd.inputs[0].default_value > 0.99:
                return dict(r, inv=not r.get("inv"))
        if t == "ShaderNodeMath" and nd.operation == "SUBTRACT" and not nd.inputs[0].is_linked and nd.inputs[0].default_value == 1:
            r = self.leaf(nd.inputs[1])
            if "c" not in r:
                return dict(r, inv=not r.get("inv"))
        self.miss(nd)
        self.lost |= t in live_paint.KNOWN and live_paint.has_image(sock)
        if sock.type == "VALUE" and t in ("ShaderNodeValToRGB", "ShaderNodeMath", "ShaderNodeMapRange", "ShaderNodeClamp"):
            for i in nd.inputs:
                if i.is_linked:
                    x = self.leaf(i)
                    if x.get("tex") or "vc" in x:
                        op = getattr(nd, "operation", "")
                        flip = op == "SUBTRACT" and i == nd.inputs[1] or op == "LESS_THAN" and i == nd.inputs[0] or op == "GREATER_THAN" and i == nd.inputs[1] \
                            or t == "ShaderNodeValToRGB" and nd.color_ramp.evaluate(0)[0] > nd.color_ramp.evaluate(1)[0] \
                            or t == "ShaderNodeMapRange" and nd.data_type == "FLOAT" and nd.inputs["To Min"].default_value > nd.inputs["To Max"].default_value
                        return dict(x, inv=not x.get("inv")) if flip else x
            if sock.name == "Alpha":
                return self.const(1.0)
            if t == "ShaderNodeMath" and nd.operation in ("MULTIPLY", "ADD", "SUBTRACT", "DIVIDE"):
                p, q = (self.leaf(i).get("c", [1.0])[0] for i in nd.inputs[:2])
                return self.const({"MULTIPLY": p * q, "ADD": p + q, "SUBTRACT": p - q, "DIVIDE": p / (q or 1)}[nd.operation])
        if t == "ShaderNodeValToRGB":  # the mean colour of the ramp
            f = self.source(nd.inputs[0])
            lo, hi = (.35, .65) if f and f[0].bl_idname == "ShaderNodeTexNoise" else (.45, .55) if f and f[1].name == "Pointiness" else (0, 1)  # where it really is
            c = [nd.color_ramp.evaluate(lo + (hi - lo) * i / 8) for i in range(9)]
            return self.const([sum(x[k] for x in c) / 9 for k in range(3)])
        if t in ("ShaderNodeMix", "ShaderNodeMixRGB") and (t == "ShaderNodeMixRGB" or nd.data_type == "RGBA"):
            x = self.color(sock)  # a mix inside a mix: one leaf for both
            a, b, f = x["a"], x["b"], x["f"]
            w = f["c"][0] if "c" in f else 0.0  # a mask that cannot be painted: the surface is mostly what is under it
            if "c" in a and "c" in b and x["op"] in ("mix", "multiply"):
                return self.const([p + (q - p) * w if x["op"] == "mix" else p * (1 - w + w * q) for p, q in zip(a["c"][:3], b["c"][:3])])
            if x["op"] == "mix":
                return b if w > 0.5 else a
            return a if "c" not in a else b
        into = next((i for i in nd.inputs if i.type == "RGBA" and i.is_linked), None)
        if into is not None:  # Hue/Saturation, Curves, Gamma: what goes in is close to what comes out
            return self.leaf(into)
        return self.const(self.guess(nd, sock))

    @staticmethod
    def guess(nd, sock):
        for i in nd.inputs:  # something close: the first colour of the node we cannot compute
            if i.type == "RGBA" and not i.is_linked:
                return i.default_value
        return 1.0 if sock.name == "Emission Strength" else getattr(sock, "default_value", 0.8)  # something drives it: it is not dark

    def _color(self, sock):
        src = self.source(sock)
        if src and src[0].bl_idname in ("ShaderNodeMix", "ShaderNodeMixRGB") and not src[0].mute:
            nd = src[0]
            if nd.bl_idname == "ShaderNodeMix":
                if nd.data_type != "RGBA":
                    self.miss(nd)
                    self.lost |= live_paint.has_image(sock)
                    return {"a": self.leaf(sock)}
                fac, a, b = nd.inputs[0], next(i for i in nd.inputs if i.name == "A" and i.type == "RGBA"), \
                    next(i for i in nd.inputs if i.name == "B" and i.type == "RGBA")
            else:
                fac, a, b = nd.inputs[0], nd.inputs[1], nd.inputs[2]
            op = {"MIX": "mix", "MULTIPLY": "multiply", "ADD": "add", "SCREEN": "screen", "OVERLAY": "overlay",
                  "SUBTRACT": "subtract", "LIGHTEN": "lighten", "DARKEN": "darken"}.get(nd.blend_type)
            if op is None:
                self.miss(nd)
                self.lost |= live_paint.has_image(sock)
            f, lb = self.leaf(fac), self.leaf(b)
            under = self.source(a)
            if op == "multiply" and "c" in lb and "c" in f and under and under[0].bl_idname in ("ShaderNodeMix", "ShaderNodeMixRGB") and not under[0].mute:
                x = self.color(a)
                if x.get("op") == "mix":
                    k = [1 - f["c"][0] + f["c"][0] * v for v in lb["c"][:3]]
                    if any("c" not in x[i] for i in "ab") and min(k) < 0.98:
                        self.miss(under[0])
                        self.lost |= live_paint.has_image(a)
                    return dict(x, **{i: self.const([p * q for p, q in zip(x[i]["c"][:3], k)]) for i in "ab" if "c" in x[i]})
            return {"a": self.leaf(a), "b": lb, "op": op or "mix", "f": f}
        return {"a": self.leaf(sock)}

    def glow(self, color, strength):
        """(colour, strength) of an emission; a strength that is an image or an attribute cuts the colour."""
        was, uv = set(self.approx), self.uv
        em, st = self.color(color, True), self.leaf(strength, True)
        k = em["a"].get("k", 1.0) * st.get("k", 1.0)
        if "c" in st:
            return em, _f(st["c"][0] * k, 4)
        if "b" in em:
            now, self.approx, self.uv = (self.approx, self.uv), was, uv
            p = self.paint([color, strength], lambda P: P.at(color) * P.val(strength), "glow", False, True)
            if p:
                return {"a": p}, p.get("k", 1.0)
            self.approx, self.uv = now
            self.miss("Emission Strength")
            return em, _f(k, 4)
        return {"a": em["a"], "b": st, "op": "multiply", "f": {"c": [1.0] * 4}}, _f(k, 4)

    def shader(self, sock, out, depth=0):
        src = self.source(sock)
        if src is None or depth > 3:
            return
        nd = src[0]
        t = nd.bl_idname
        if t == "ShaderNodeBsdfPrincipled":
            out["base"] = self.color(nd.inputs["Base Color"])
            out["metal"], out["rough"] = self.leaf(nd.inputs["Metallic"]), self.leaf(nd.inputs["Roughness"])
            out["alpha"] = self.leaf(nd.inputs["Alpha"])
            em, st = self.glow(nd.inputs["Emission Color"], nd.inputs["Emission Strength"])
            if st > 0 and not (len(em) == 1 and em["a"].get("c", [1])[:3] == [0.0, 0.0, 0.0]):
                out["emit"] = dict(em, s=round(st, 4))
            nm = self.source(nd.inputs["Normal"])
            if nm:
                n = nm[0]
                if n.bl_idname == "ShaderNodeNormalMap" and n.space == "TANGENT":
                    r = self.leaf(n.inputs["Color"])
                    if r.get("tex"):
                        out["normal"] = dict(r, s=_f(n.inputs["Strength"].default_value, 4))
                else:
                    self.miss(n)
            for k in ("Transmission Weight", "Subsurface Weight", "Coat Weight", "Sheen Weight"):
                i = nd.inputs.get(k)
                if i is not None and (i.is_linked or i.default_value > 0.01):
                    self.approx.add(k.replace(" Weight", ""))
        elif t == "ShaderNodeEmission":
            em, st = self.glow(nd.inputs["Color"], nd.inputs["Strength"])
            out["emit"] = dict(em, s=st)
            out.setdefault("base", {"a": {"c": [0, 0, 0, 1]}})
            out["glow"] = nd.inputs["Color"], nd.inputs["Strength"]
        elif t in ("ShaderNodeBsdfDiffuse", "ShaderNodeBsdfAnisotropic", "ShaderNodeBsdfGlossy"):
            out["base"] = self.color(nd.inputs["Color"])
            if t != "ShaderNodeBsdfDiffuse":
                out["metal"], out["rough"] = self.const(1.0), self.leaf(nd.inputs["Roughness"])
            else:
                out["rough"] = self.const(1.0)
        elif t == "ShaderNodeMixShader":
            a, b = self.source(nd.inputs[1]), self.source(nd.inputs[2])
            fac = self.leaf(nd.inputs[0])
            ta = a is not None and a[0].bl_idname == "ShaderNodeBsdfTransparent"
            tb = b is not None and b[0].bl_idname == "ShaderNodeBsdfTransparent"
            if ta != tb:
                self.shader(nd.inputs[2] if ta else nd.inputs[1], out, depth + 1)
                out["alpha"] = fac if ta else ({"c": [1 - fac["c"][0]] * 3 + [1.0]} if "c" in fac else dict(fac, inv=True))
            else:
                x, y = {}, {}
                self.shader(nd.inputs[1], x, depth + 1)
                self.shader(nd.inputs[2], y, depth + 1)
                heavy = "c" in fac and fac["c"][0] > 0.5
                if y.get("glow") and not x.get("glow") or x.get("glow") and not y.get("glow"):  # a glow painted over a surface
                    e, o = (y, x) if y.get("glow") else (x, y)
                    out.update(o)
                    f = fac if e is y else (dict(fac, inv=not fac.get("inv")) if "c" not in fac else {"c": [1 - fac["c"][0]] * 3 + [1.0]})
                    out["cover"] = f  # what the glow hides of the surface
                    if "b" not in e["emit"]:
                        out["emit"] = {"a": e["emit"]["a"], "b": f, "op": "multiply", "f": {"c": [1.0] * 4}, "s": e["emit"]["s"]}
                    elif "c" in f:
                        out["emit"] = dict(e["emit"], s=_f(e["emit"]["s"] * f["c"][0], 4))
                    else:
                        c, s, m = *e["glow"], nd.inputs[0]
                        p = self.paint([c, s, m], (lambda P: P.at(c) * P.val(s) * P.val(m).clip(0, 1)) if e is y else (lambda P: P.at(c) * P.val(s) * (1 - P.val(m).clip(0, 1))),
                                       "over" if e is y else "under", False, True)
                        if not p:
                            self.miss(nd)
                        out["emit"] = {"a": p, "s": p.get("k", 1.0)} if p else e["emit"]
                else:
                    self.miss(nd)
                    out.update(y if heavy else x)
        elif t == "ShaderNodeAddShader":
            self.shader(nd.inputs[0], out, depth + 1)
            em = {}
            self.shader(nd.inputs[1], em, depth + 1)
            if em.get("emit"):
                out["emit"] = em["emit"]
            if not em.get("glow"):
                self.miss(nd)
        else:
            self.miss(nd)

    def read(self):
        m = self.m
        out = {}
        tree = m.node_tree if getattr(m, "use_nodes", True) else None
        if tree is not None:
            o = next((n for n in tree.nodes if n.bl_idname == "ShaderNodeOutputMaterial" and n.is_active_output), None)
            if o is not None:
                self.shader(o.inputs["Surface"], out)
                if o.inputs["Displacement"].is_linked:
                    self.approx.add("Displacement")
        if "base" not in out:
            out["base"] = {"a": self.const(m.diffuse_color)}
            out.setdefault("rough", self.const(m.roughness))
            out.setdefault("metal", self.const(m.metallic))
        out.pop("glow", None)
        a = out.get("alpha")
        if a and a.get("c", [0])[0] >= 0.999:
            out.pop("alpha")
        out["name"] = m.name
        out["view"] = [_f(x, 5) for x in m.diffuse_color]
        if m.use_backface_culling:
            out["cull"] = True
        if out.get("alpha"):
            out["blend"] = getattr(m, "surface_render_method", "DITHERED") == "BLENDED"
        if self.approx:
            out["approx"] = sorted(self.approx)
        return out


# ---------------------------------------------------------------- the whole scene
def _rendered_objects():
    """Objects in at least one collection that renders."""
    out, todo = set(), [bpy.context.scene.collection]
    while todo:
        c = todo.pop()
        if not c.hide_render:
            out.update(o.as_pointer() for o in c.objects)
            todo += list(c.children)
    return out


def spent():
    """Seconds the last pass painted."""
    return _SPENT[0]


def export(known, agent_of, stop, busy=lambda: False):
    """See _export. No command runs meanwhile, so the links of the materials are read once."""
    live_paint._LINKS[0] = {}
    try:
        return _export(known, agent_of, stop, busy)
    finally:
        live_paint._LINKS[0] = None


def _export(known, agent_of, stop, busy):
    """(manifest, blobs, another pass must follow: 0, 1 or, only to go on painting, 2). None when `stop()` asked to give way to a
    waiting command (nothing was published). While `busy()` no picture is painted."""
    blobs, mats, geo, nodes, used = {}, {}, {}, [], {}
    unique = drawn = total = 0
    omitted, bad = [], set()
    _STALE[0], _MORE[0], _SPENT[0], _BUSY[0] = False, False, 0.0, busy
    _SEEN.clear()
    _AGED.clear()
    last = {r["tex"] for r, _ in _LAST.values()}
    for tid in [x for x in _READY if x not in last]:  # of a pass that gave way, and changed since
        _READY.pop(tid)
    dg = bpy.context.evaluated_depsgraph_get()
    rendered = _rendered_objects()
    mat_id = {}
    came, waiting = set(), {}  # text, curves, surfaces and metaballs: Blender lists them AND, normally, the mesh they become

    def material(m):
        o = m.original
        k = o.as_pointer()
        if k not in mat_id:
            r = _Mat(o, known, blobs)
            try:
                d = r.read()
            except Exception as e:  # one odd node must not hide the model
                r = _Mat(o, known, blobs)
                d = {"name": o.name, "view": [_f(x, 5) for x in o.diffuse_color], "base": {"a": r.const(o.diffuse_color)}, "approx": [type(e).__name__]}
            js = json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
            mid = _id("m_", js)
            mats[mid] = d
            mat_id[k] = (mid, r.uv, r.vc)
        return mat_id[k]

    def shape(gk, me, uvs, vcs):
        """(geometry id or None, triangles, approx)"""
        nonlocal unique
        hit = geo.get(gk)
        if hit is None:
            me.calc_loop_triangles()
            n = len(me.loop_triangles)
            if not n and not len(me.edges):
                hit = (None, 0, ())
            elif n > MAX_TRIS_OBJECT or unique + n > MAX_TRIS_TOTAL:
                hit = (None, n, ())
            else:
                gid, blob, approx = _geometry(me, uvs, vcs, known if not blobs else known | blobs.keys())
                if blob is not None:
                    blobs[gid] = blob
                unique += n
                hit = (gid, n, tuple(sorted(approx)))
            geo[gk] = hit
        return hit

    def add(node, hit):
        nonlocal drawn, total
        gid, n, approx = hit
        if gid is None and not n:
            return
        total += n
        if gid is not None and (drawn + n > MAX_TRIS_DRAWN or len(nodes) >= MAX_NODES):
            gid = None
        if gid is None:
            if len(omitted) < 5:
                omitted.append(node["name"])
            else:
                omitted[4] = "..."
            if len(nodes) >= MAX_NODES:
                return
        else:
            drawn += n
        k = used.get(node["id"], 0) + 1  # ids are unique: the page compares versions by them
        used[node["id"]] = k
        if k > 1:
            node["id"] += f"~{k}"
        if approx:
            node["approx"] = list(approx)
            if "invalid coordinates" in approx:
                bad.add(node["name"])
        node["g"], node["tris"] = gid, n
        nodes.append(node)

    for inst in dg.object_instances:
        if stop():
            return None
        ob = inst.object
        if ob.type not in MESH_TYPES or not inst.show_self:
            continue
        orig = ob.original
        pid = tuple(x for x in inst.persistent_id if x != 0x7fffffff) if inst.is_instance else ()
        made = ob.type == "MESH" and orig.type in MESH_TYPES and orig.type != "MESH"  # the mesh of a text, curve...
        if made:
            pid = pid[1:]
        by = inst.parent.original if inst.is_instance and inst.parent else None
        if made and by == orig:
            by = None
        world = [v for col in inst.matrix_world.transposed() for v in col]  # column-major, ready for WebGL
        if not all(map(math.isfinite, world)):
            bad.add(orig.name)
            continue
        slots = [material(s.material) if s.material else None for s in ob.material_slots]
        uvs = tuple(s[1] if s else None for s in slots)
        vcs = tuple(s[2] if s else None for s in slots)
        node = {"id": f"{by.name_full}/{orig.name_full}" if by else orig.name_full, "name": orig.name,
                "m": [round(v, 6) for v in world], "mats": [s[0] if s else None for s in slots], "color": [_f(v, 4) for v in ob.color]}
        if by:
            node["by"] = by.name
        parent = by or orig
        node["agent"] = agent_of(parent)
        if ob.display_type in ("WIRE", "BOUNDS"):
            node["disp"] = "wire"
        if parent.hide_render or orig.hide_render or parent.as_pointer() not in rendered:
            node["norender"] = True
        key = (orig.as_pointer(), by.as_pointer() if by else 0, pid)
        if ob.type == "MESH":
            if made:
                came.add(key)
            add(node, shape((ob.data.as_pointer(), uvs, vcs), ob.data, uvs, vcs))
        else:
            waiting[key] = (node, orig, uvs, vcs)
    for key, (node, orig, uvs, vcs) in waiting.items():
        if key in came:
            continue  # else no mesh came: a curve without bevel, only edges
        if stop():
            return None
        ob = orig.evaluated_get(dg)
        try:
            me = ob.to_mesh()
            if me is not None:
                add(node, shape((orig.as_pointer(), uvs, vcs), me, uvs, vcs))
        finally:
            ob.to_mesh_clear()
    for tid in [x for x in _READY if x in blobs or x in known]:
        _READY.pop(tid)
    if not _MORE[0]:
        _PIXELS.clear()
    return {"nodes": nodes, "mats": mats, "tris": total, "partial": bool(omitted), "omitted": omitted, "bad": sorted(bad)[:5],
            "at": time.time(), "frame": bpy.context.scene.frame_current}, blobs, 1 if _STALE[0] else 2 if _MORE[0] else 0
