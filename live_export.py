"""Live model export for the Blender Hub app. Imported by worker.py the first time the app watches a worker.

export(known, agent_of, stop) -> (manifest, blobs) on Blender's main thread, between commands.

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
import os
import struct
import time

import bpy
import numpy as np

MESH_TYPES = {"MESH", "CURVE", "FONT", "SURFACE", "META"}
MAX_TRIS_OBJECT = 1_000_000
MAX_TRIS_TOTAL = 2_000_000
MAX_IMAGE = 2048
VERT = np.dtype([("p", "<f4", 3), ("n", "<i2", 4), ("uv", "<f4", 2), ("c", "u1", 4)])
_IMG = {}       # image key -> (stamp, id): avoids hashing the same pixels on every publish
_IMG_AT = {}    # image name -> time of the last read of unsaved pixels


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


# ---------------------------------------------------------------- geometry
def _geometry(me, uv_name, color_name, known):
    """(blob id, header, blob or None if the app already has it)"""
    me.calc_loop_triangles()
    nv, nl, nt, ne = len(me.vertices), len(me.loops), len(me.loop_triangles), len(me.edges)
    co = _get(me.vertices, "co", nv * 3, np.float32)
    vi = _get(me.loops, "vertex_index", nl, np.int32)
    tri = _get(me.loop_triangles, "loops", nt * 3, np.int32)
    mat = _get(me.loop_triangles, "material_index", nt, np.int32)
    edge = _get(me.edges, "vertices", ne * 2, np.int32)
    no = _get(me.corner_normals, "vector", nl * 3, np.float32) if nl else np.empty(0, np.float32)
    uv = None
    layer = me.uv_layers.get(uv_name) if uv_name else None
    if layer is None:
        layer = next((x for x in me.uv_layers if x.active_render), None)
    if layer is not None and nl:
        uv = _get(layer.uv, "vector", nl * 2, np.float32)
    col = None
    attr = me.color_attributes.get(color_name) if color_name else None
    if attr is None:
        attr = me.color_attributes.active_color
    if attr is not None and attr.domain in ("POINT", "CORNER") and len(attr.data):
        col = _get(attr.data, "color_srgb", len(attr.data) * 4, np.float32)
        col = np.rint(col * 255).clip(0, 255).astype(np.uint8).reshape(-1, 4)
        if attr.domain == "POINT":
            col = col[vi]
    parts = [struct.pack("<4I", nv, nl, nt, ne), co, vi, tri, mat, edge, no]
    parts += [b"uv", uv] if uv is not None else [b"-"]
    parts += [b"col", col] if col is not None else [b"-"]
    gid = _id("g_", *[p if isinstance(p, bytes) else np.ascontiguousarray(p).tobytes() for p in parts])
    if gid in known:
        return gid, None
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
    lo, hi = (co.min(0), co.max(0)) if nv else (np.zeros(3), np.zeros(3))
    head = {"nv": len(v), "nt": nt, "ne": ne, "groups": groups, "bbox": [lo.tolist(), hi.tolist()],
            "uv": uv is not None, "col": bool(col is not None and len(col) and (col != 255).any())}
    js = json.dumps(head, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    return gid, b"BHG1" + struct.pack("<I", len(js)) + js + v.tobytes() + tri.tobytes() + edges.tobytes()


# ---------------------------------------------------------------- images
def _magic(b):
    return b[:8] == b"\x89PNG\r\n\x1a\n" or b[:3] == b"\xff\xd8\xff" or (b[:4] == b"RIFF" and b[8:12] == b"WEBP")


def _image(im, known, blobs):
    """Blob id of an image, or None when it has no pixels (missing file)."""
    if not im.is_dirty:
        if im.packed_file is not None:
            data = im.packed_file.data
            if _magic(data[:12]):
                tid = _id("t_", data)
                if tid not in known and tid not in blobs:
                    blobs[tid] = bytes(data)
                return tid
        elif im.source == "FILE" and im.filepath:
            path = bpy.path.abspath(im.filepath, library=im.library)
            try:
                st = os.stat(path)
                stamp = (path, st.st_mtime_ns, st.st_size)
                hit = _IMG.get(path)
                if hit and hit[0] == stamp and (hit[1] in known or hit[1] in blobs):
                    return hit[1]
                with open(path, "rb") as f:
                    data = f.read()
                if _magic(data[:12]):
                    tid = _id("t_", data)
                    if tid not in known and tid not in blobs:
                        blobs[tid] = data
                    _IMG[path] = (stamp, tid)
                    return tid
            except OSError:
                return None
    # painted, generated, or another file type: the pixels in memory
    w, h = im.size
    if not w or not h:
        return None
    key = f"px:{im.name_full}"
    hit = _IMG.get(key)
    now = time.time()
    if hit and hit[0] == (w, h) and now - _IMG_AT.get(key, 0) < 1.0 and (hit[1] in known or hit[1] in blobs):
        return hit[1]
    ch = im.channels
    px = np.empty(w * h * ch, dtype=np.float32)
    im.pixels.foreach_get(px)
    px = px.reshape(h, w, ch)
    step = max(1, -(-max(w, h) // MAX_IMAGE))
    px = px[::step, ::step]
    if im.is_float and im.colorspace_settings.name not in ("Non-Color", "Raw"):  # float images are linear
        rgb = px[..., :3].clip(0, 1)
        px = np.concatenate([np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(rgb, 1 / 2.4) - 0.055), px[..., 3:]], axis=2)
    out = np.full((*px.shape[:2], 4), 255, dtype=np.uint8)
    n = min(px.shape[2], 4)
    out[..., :n] = np.rint(px[..., :n].clip(0, 1) * 255)
    if ch < 3:
        out[..., 1] = out[..., 2] = out[..., 0]
    data = b"BHI1" + struct.pack("<2I", out.shape[1], out.shape[0]) + out.tobytes()
    tid = _id("t_", data)
    if tid not in known and tid not in blobs:
        blobs[tid] = data
    _IMG[key], _IMG_AT[key] = ((w, h), tid), now
    return tid


# ---------------------------------------------------------------- materials
class _Mat:
    """Reads a node tree into one fixed description (see app/static/gl.js). What the viewer cannot compute exactly is
    replaced by a constant and named in `approx`, so the app can say so."""

    def __init__(self, m, known, blobs):
        self.m, self.known, self.blobs = m, known, blobs
        self.approx, self.uv, self.vc = set(), None, None

    def miss(self, node):
        self.approx.add(getattr(node, "bl_label", None) or str(node))

    @staticmethod
    def source(sock):
        """(node, output socket) feeding a socket, through reroutes; None when unlinked."""
        seen = 0
        while sock is not None and sock.is_linked and seen < 64:
            ln = next((x for x in sock.links if not x.is_muted), None)
            if ln is None:
                return None
            nd = ln.from_node
            if nd.bl_idname != "NodeReroute":
                return nd, ln.from_socket
            sock, seen = nd.inputs[0], seen + 1
        return None

    @staticmethod
    def const(v):
        if hasattr(v, "__len__"):
            c = [round(float(x), 5) for x in v]
            return {"c": (c + [1.0] * 4)[:4]}
        f = round(float(v), 5)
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
                out["xf"] = [round(float(x), 6) for x in (lo[0], lo[1], ro[2], sc[0], sc[1])]
                src = self.source(n.inputs["Vector"])
                continue
            self.miss(n)
            return

    def leaf(self, sock):
        src = self.source(sock)
        if src is None:
            return self.const(sock.default_value)
        nd, out = src
        t = nd.bl_idname
        if nd.mute:
            self.miss(nd)
            return self.const(getattr(sock, "default_value", 0.8))
        if t == "ShaderNodeTexImage":
            im = nd.image
            if im is None:
                return {"c": [0, 0, 0, 1]}
            if im.source in ("SEQUENCE", "MOVIE", "TILED") or nd.projection != "FLAT":
                self.miss(nd)
            r = {"tex": _image(im, self.known, self.blobs), "name": im.name}
            if im.colorspace_settings.name in ("Non-Color", "Raw", "Linear Rec.709"):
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
            if self.vc not in (None, name):
                self.miss(nd)
            self.vc = self.vc or name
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
        self.miss(nd)
        return self.const(self.guess(nd, sock))

    @staticmethod
    def guess(nd, sock):
        for i in nd.inputs:  # something close: the first colour of the node we cannot compute
            if i.type == "RGBA" and not i.is_linked:
                return i.default_value
        return getattr(sock, "default_value", 0.8)

    def color(self, sock):
        """A leaf, or one mix of two leaves: {"a","b","op","f"}."""
        src = self.source(sock)
        if src and src[0].bl_idname in ("ShaderNodeMix", "ShaderNodeMixRGB") and not src[0].mute:
            nd = src[0]
            if nd.bl_idname == "ShaderNodeMix":
                if nd.data_type != "RGBA":
                    self.miss(nd)
                    return {"a": self.leaf(sock)}
                fac, a, b = nd.inputs[0], next(i for i in nd.inputs if i.name == "A" and i.type == "RGBA"), \
                    next(i for i in nd.inputs if i.name == "B" and i.type == "RGBA")
            else:
                fac, a, b = nd.inputs[0], nd.inputs[1], nd.inputs[2]
            op = {"MIX": "mix", "MULTIPLY": "multiply", "ADD": "add", "SCREEN": "screen", "OVERLAY": "overlay",
                  "SUBTRACT": "subtract", "LIGHTEN": "lighten", "DARKEN": "darken"}.get(nd.blend_type)
            if op is None:
                self.miss(nd)
            return {"a": self.leaf(a), "b": self.leaf(b), "op": op or "mix", "f": self.leaf(fac)}
        return {"a": self.leaf(sock)}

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
            if nd.inputs["Emission Strength"].is_linked:
                self.miss(self.source(nd.inputs["Emission Strength"])[0])
            st = float(nd.inputs["Emission Strength"].default_value)
            em = self.color(nd.inputs["Emission Color"])
            if st > 0 and not (len(em) == 1 and em["a"].get("c", [1])[:3] == [0.0, 0.0, 0.0]):
                out["emit"] = dict(em, s=round(st, 4))
            nm = self.source(nd.inputs["Normal"])
            if nm:
                n = nm[0]
                if n.bl_idname == "ShaderNodeNormalMap" and n.space == "TANGENT":
                    r = self.leaf(n.inputs["Color"])
                    if r.get("tex"):
                        out["normal"] = dict(r, s=round(float(n.inputs["Strength"].default_value), 4))
                else:
                    self.miss(n)
            for k in ("Transmission Weight", "Subsurface Weight", "Coat Weight", "Sheen Weight"):
                i = nd.inputs.get(k)
                if i is not None and (i.is_linked or i.default_value > 0.01):
                    self.approx.add(k.replace(" Weight", ""))
        elif t == "ShaderNodeEmission":
            st = nd.inputs["Strength"]
            if st.is_linked:
                self.miss(self.source(st)[0])
            out["emit"] = dict(self.color(nd.inputs["Color"]), s=round(float(st.default_value), 4))
            out.setdefault("base", {"a": {"c": [0, 0, 0, 1]}})
            out["glow"] = True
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
                self.miss(nd)
                self.shader(nd.inputs[1], out, depth + 1)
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
        a = out.get("alpha")
        if a and a.get("c", [0])[0] >= 0.999:
            out.pop("alpha")
        out["name"] = m.name
        out["view"] = [round(float(x), 5) for x in m.diffuse_color]
        if m.use_backface_culling:
            out["cull"] = True
        if out.get("alpha"):
            out["blend"] = getattr(m, "surface_render_method", "DITHERED") == "BLENDED"
        if self.approx:
            out["approx"] = sorted(self.approx)
        return out


# ---------------------------------------------------------------- the whole scene
def export(known, agent_of, stop):
    """None when `stop()` asked to give way to a waiting command (nothing was published)."""
    blobs, mats, geo, nodes = {}, {}, {}, []
    total, partial = 0, False
    dg = bpy.context.evaluated_depsgraph_get()
    mat_id = {}

    def material(m):
        o = m.original
        k = o.as_pointer()
        if k not in mat_id:
            r = _Mat(o, known, blobs)
            d = r.read()
            js = json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
            mid = _id("m_", js)
            mats[mid] = d
            mat_id[k] = (mid, r.uv, r.vc)
        return mat_id[k]

    for inst in dg.object_instances:
        if stop():
            return None
        ob = inst.object
        if ob.type not in MESH_TYPES or not inst.show_self:
            continue
        name = ob.original.name
        if inst.is_instance:
            name = f"{name}#{'.'.join(str(x) for x in inst.persistent_id if x != 0x7fffffff)}"
        slots = [material(s.material) if s.material else None for s in ob.material_slots]
        uv = next((s[1] for s in slots if s and s[1]), None)
        vc = next((s[2] for s in slots if s and s[2]), None)
        world = [round(v, 6) for col in inst.matrix_world.transposed() for v in col]  # column-major, ready for WebGL
        node = {"id": name, "name": ob.original.name, "m": world, "mats": [s[0] if s else None for s in slots],
                "color": [round(v, 4) for v in ob.color]}
        parent = inst.parent.original if inst.is_instance and inst.parent else ob.original
        node["agent"] = agent_of(parent)
        if ob.display_type in ("WIRE", "BOUNDS"):
            node["disp"] = "wire"
        if parent.hide_render:
            node["norender"] = True
        gk = (ob.data.as_pointer() if ob.type == "MESH" else ob.as_pointer(), uv, vc)
        hit = geo.get(gk)
        if hit is None:
            tmp = None
            try:
                if ob.type == "MESH":
                    me = ob.data
                else:
                    tmp = me = ob.to_mesh()
                if me is None:
                    continue
                me.calc_loop_triangles()
                n = len(me.loop_triangles)
                if n > MAX_TRIS_OBJECT or total + n > MAX_TRIS_TOTAL:
                    partial = True
                    hit = (None, n)
                elif not n and not len(me.edges):
                    hit = (None, 0)
                else:
                    gid, blob = _geometry(me, uv, vc, known if not blobs else known | blobs.keys())
                    if blob is not None:
                        blobs[gid] = blob
                    hit = (gid, n)
            finally:
                if tmp is not None:
                    ob.to_mesh_clear()
            geo[gk] = hit
        if hit[0] is None and not hit[1]:
            continue
        total += hit[1]
        node["g"], node["tris"] = hit
        nodes.append(node)
    return {"nodes": nodes, "mats": mats, "tris": total, "partial": partial, "at": time.time(),
            "frame": bpy.context.scene.frame_current}, blobs
