"""What a tree of image nodes gives, computed as one picture for the Blender Hub app. Used by live_export.py.

The app draws an image, a tint or a mix of two images by itself, at full size. Anything deeper (a mask through a ramp, a mix
inside a mix, hue, levels, channels) is computed here with numpy, node by node, in the UV square of its images. Nodes that need
the surface or a pattern (noise, ambient occlusion, fresnel) count as their usual value and are named in `approx`.
Only reads the file. Raises CannotPaint when one picture cannot say it: vertex colours, or images that repeat differently.
"""
import bpy
import numpy as np

SIZE = 1024            # longest side of the picture
ROWS = 48              # computed at a time: small enough to stay in the processor's cache, and to stop when a command waits
MOST_PIXELS = 4096 ** 2  # of one float or unsaved image that is read
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
_BYTE = np.arange(256, dtype=np.float32) / 255
_LIN = np.where(_BYTE <= 0.04045, _BYTE / 12.92, ((_BYTE + 0.055) / 1.055) ** 2.4).astype(np.float32)
_TO_SRGB = np.arange(65536, dtype=np.float64) / 65535
_TO_SRGB = np.rint(np.where(_TO_SRGB <= 0.0031308, _TO_SRGB * 12.92, 1.055 * _TO_SRGB ** (1 / 2.4) - 0.055) * 255).astype(np.uint8)
_SKIP = {p.identifier for p in bpy.types.Node.bl_rna.properties} - {"mute"}
PROCEDURAL = {"ShaderNodeAmbientOcclusion": 1.0, "ShaderNodeFresnel": 0.1, "ShaderNodeLayerWeight": 0.3}  # else 0.5
KNOWN = {"ShaderNode" + x for x in ("Mix", "MixRGB", "ValToRGB", "Math", "MapRange", "Clamp", "Invert", "SeparateColor", "CombineColor", "RGBToBW",
                                    "Gamma", "BrightContrast", "HueSaturation", "VectorMath")}
VECTOR = {"ADD", "SUBTRACT", "MULTIPLY", "DIVIDE", "MULTIPLY_ADD", "MINIMUM", "MAXIMUM", "ABSOLUTE", "FLOOR", "CEIL", "MODULO", "SINE", "COSINE", "SIGN", "POWER", "ROUND"}  # the same as Math, once per channel


class CannotPaint(Exception):
    pass


class Later(Exception):
    """A command waits: go on in the next pass."""


def srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


_LINKS = [None]  # during one pass of live_export: {node tree: {input: its link}}; socket.links reads every link of the tree each time


def _link(sock):
    """The link that counts, of an input."""
    if _LINKS[0] is None:
        return next((x for x in sock.links if not x.is_muted), None)
    tree = sock.id_data
    k = tree.as_pointer()
    if k not in _LINKS[0]:
        at = _LINKS[0][k] = {}
        for x in tree.links:
            if not x.is_muted:
                to = x.to_socket.as_pointer()
                if to not in at or x.multi_input_sort_id < at[to].multi_input_sort_id:
                    at[to] = x
    return _LINKS[0][k].get(sock.as_pointer())


def source(sock):
    """(node, output socket) feeding a socket, through reroutes; None when unlinked."""
    seen = 0
    while sock is not None and sock.is_linked and seen < 64:
        ln = _link(sock)
        if ln is None:
            return None
        nd = ln.from_node
        if nd.bl_idname != "NodeReroute":
            return nd, ln.from_socket
        sock, seen = nd.inputs[0], seen + 1
    return None


def upstream(socks):
    """Every node that feeds these sockets."""
    out, todo = {}, list(socks)
    while todo:
        src = source(todo.pop())
        if src and src[0].as_pointer() not in out:
            out[src[0].as_pointer()] = src[0]
            todo += list(src[0].inputs) if src[0].bl_idname != "ShaderNodeTexImage" else []
    return list(out.values())


def has_image(sock):
    return any(n.bl_idname == "ShaderNodeTexImage" for n in upstream([sock]))


def _plain(v):
    return [round(float(x), 6) for x in v] if hasattr(v, "__len__") and not isinstance(v, str) else v


def signature(socks):
    """Everything the result depends on but the pixels."""
    nodes = upstream(socks)
    at = {n.as_pointer(): i for i, n in enumerate(nodes)}

    def link(s):
        src = source(s)
        return [at[src[0].as_pointer()], src[1].identifier] if src else _plain(getattr(s, "default_value", None))
    out = [[link(s) for s in socks]]
    for n in nodes:
        own = [[p.identifier, _plain(getattr(n, p.identifier))] for p in n.bl_rna.properties
               if p.identifier not in _SKIP and p.type in ("BOOLEAN", "INT", "FLOAT", "STRING", "ENUM")]
        if n.bl_idname == "ShaderNodeValToRGB":
            r = n.color_ramp
            own += [r.interpolation, r.color_mode, r.hue_interpolation, [[round(e.position, 6), _plain(e.color)] for e in r.elements]]
        out.append([n.bl_idname, own, [link(s) for s in n.inputs] if n.bl_idname != "ShaderNodeTexImage" else [],
                    [_plain(o.default_value) for o in n.outputs if n.bl_idname in ("ShaderNodeRGB", "ShaderNodeValue")]])
    return repr(out)


def _hsv(c):
    hi, lo = c.max(-1), c.min(-1)
    d = np.where(hi > lo, hi - lo, 1)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    h = np.where(hi == r, (g - b) / d, np.where(hi == g, 2 + (b - r) / d, 4 + (r - g) / d)) / 6 % 1
    return np.stack([np.where(hi > lo, h, 0), np.where(hi > 0, (hi - lo) / np.where(hi > 0, hi, 1), 0), hi], -1)


def _rgb(c):
    h, s, v = c[..., 0:1] * 6, c[..., 1:2], c[..., 2:3]
    k = h + np.array([0, 4, 2], np.float32)
    k = np.clip(np.abs(np.where(k >= 6, k - 6, k) - 3) - 1, 0, 1)
    return v * (1 - s + s * k)


def _blend(op, a, b):
    if op == "MULTIPLY":
        return a * b
    if op == "SCREEN":
        return 1 - (1 - a) * (1 - b)
    if op == "OVERLAY":
        return np.where(a < 0.5, 2 * a * b, 1 - 2 * (1 - a) * (1 - b))
    if op == "LIGHTEN":
        return np.maximum(a, b)
    if op == "DARKEN":
        return np.minimum(a, b)
    if op == "ADD":
        return a + b
    if op == "SUBTRACT":
        return a - b
    if op == "DIFFERENCE":
        return np.abs(a - b)
    if op == "DIVIDE":
        return np.where(b != 0, a / np.where(b != 0, b, 1), a)
    if op == "LINEAR_LIGHT":
        return a + 2 * b - 1
    if op == "SOFT_LIGHT":
        return (1 - a) * b * a + a * (1 - (1 - a) * (1 - b))
    return b if op == "MIX" else None


def _math(op, a, b, c):
    safe = np.where(b != 0, b, 1)
    f = {"ADD": lambda: a + b, "SUBTRACT": lambda: a - b, "MULTIPLY": lambda: a * b, "DIVIDE": lambda: np.where(b != 0, a / safe, 0),
         "MULTIPLY_ADD": lambda: a * b + c, "POWER": lambda: np.power(np.maximum(a, 0), b), "MINIMUM": lambda: np.minimum(a, b),
         "MAXIMUM": lambda: np.maximum(a, b), "LESS_THAN": lambda: (a < b) * 1.0, "GREATER_THAN": lambda: (a > b) * 1.0,
         "ABSOLUTE": lambda: np.abs(a), "SQRT": lambda: np.sqrt(np.maximum(a, 0)), "ROUND": lambda: np.floor(a + 0.5), "FLOOR": lambda: np.floor(a),
         "CEIL": lambda: np.ceil(a), "FRACT": lambda: a - np.floor(a), "TRUNC": lambda: np.trunc(a), "SIGN": lambda: np.sign(a),
         "MODULO": lambda: np.where(b != 0, np.fmod(a, safe), 0), "SNAP": lambda: np.where(b != 0, np.floor(a / safe) * b, 0),
         "COMPARE": lambda: (np.abs(a - b) <= np.maximum(c, 1e-5)) * 1.0, "SINE": lambda: np.sin(a), "COSINE": lambda: np.cos(a),
         "EXPONENT": lambda: np.exp(np.minimum(a, 50))}.get(op)
    return None if f is None else np.nan_to_num(np.asarray(f(), np.float32))


def _shrink(a, kx, ky):
    """Every kx-th column and ky-th row, each the mean of four places."""
    if kx <= 1 and ky <= 1:
        return np.array(a)
    h, w = a.shape[0] // ky, a.shape[1] // kx
    big = np.uint16 if a.dtype == np.uint8 else a.dtype
    s = sum(a[y::ky, x::kx][:h, :w].astype(big) for y in (0, ky // 2) for x in (0, kx // 2))
    return ((s + 2) // 4).astype(np.uint8) if a.dtype == np.uint8 else s / 4


def read_image(im, most, over=False):
    """(rows from the bottom, columns, 4) as bytes or, from a float image, as floats; at most `most` long (over: less than twice that); and the real size.
    A clean file is decoded aside: the image of the file stays as loaded, or as not loaded, as it was."""
    if not im.is_dirty and (im.packed_file is not None or im.source == "FILE" and im.filepath):
        import imbuf
        b = None
        if hasattr(imbuf.types.ImBuf, "with_buffer"):  # Blender 5
            try:
                b = imbuf.load_from_buffer(im.packed_file.data) if im.packed_file is not None else imbuf.load(bpy.path.abspath(im.filepath, library=im.library))
            except (OSError, ValueError, RuntimeError):
                b = None
        if b is not None:
            try:
                if b.buffer_type == "BYTE":
                    w, h = b.size
                    k = max(1, max(w, h) // most if over else -(-max(w, h) // most))
                    with b.with_buffer() as m:
                        return _shrink(np.asarray(m), k, k), (w, h)
            finally:
                b.free()
    had = im.has_data
    try:
        w, h = im.size
        ch = im.channels
        if not w or not h or w * h > MOST_PIXELS:
            return None, (w, h)
        a = np.empty(w * h * ch, np.float32)
        im.pixels.foreach_get(a)
        k = max(1, max(w, h) // most if over else -(-max(w, h) // most))
        a = _shrink(np.nan_to_num(a.reshape(h, w, ch)), k, k)
        out = np.ones((*a.shape[:2], 4), np.float32)
        n = min(ch, 4)
        out[..., :n] = a[..., :n]
        if ch < 3:
            out[..., 1] = out[..., 2] = out[..., 0]
        return out if im.is_float else np.rint(out.clip(0, 1) * 255).astype(np.uint8), (w, h)
    finally:
        if not had and not im.is_dirty and im.source == "FILE":
            im.buffers_free()


def _places(at, n, wrap, near):
    """[(rows or columns of an image of n, weight)] that make up these places (0..1)."""
    p = at * n - (0 if near else 0.5)
    i = np.floor(p + 1e-6).astype(np.int64)
    f = np.maximum(p - i, 0).astype(np.float32)

    def some(j):
        j = j % n if wrap else j.clip(0, n - 1)
        return slice(int(j[0]), int(j[-1]) + 1) if len(j) == j[-1] - j[0] + 1 and (np.diff(j) == 1).all() else j
    return [(some(i), None)] if near or n == 1 or f.max() < 1e-4 else [(some(i), 1 - f), (some(i + 1), f)]


class Paint:
    """images: {pointer of the image node: {"id", "xf", "ext", "near"}} as live_export.py reads them. busy(): somebody waits."""

    def __init__(self, socks, images, busy=None):
        self.images, self.busy, self.done, self.approx, self.read, self.small, self.rows = images, busy, {}, set(), {}, {}, slice(0, 1)
        nodes = upstream(socks)
        if len(nodes) > 60 or any(n.bl_idname in ("ShaderNodeVertexColor", "ShaderNodeAttribute") for n in nodes):
            raise CannotPaint
        self.pics = [n for n in nodes if n.bl_idname == "ShaderNodeTexImage" and not n.mute and n.image]
        self.most = SIZE if len(nodes) <= 20 else SIZE // 2
        self.place, self.w, self.h, self.own = {}, 1, 1, True
        if not self.pics:
            return
        spots = {(tuple(images[n.as_pointer()]["xf"]), images[n.as_pointer()]["ext"]) for n in self.pics}
        xf, ext = next(iter(spots))
        self.own = len(spots) == 1  # all lie on the surface in the same way: the picture lies there like them
        if self.own:
            if ext == "clip":
                raise CannotPaint
            if xf != (0, 0, 0, 1, 1):
                self.place["xf"] = list(xf)
            if ext:
                self.place["ext"] = ext
        elif any(e or abs(x[2]) > 1e-5 or any(abs(v - round(v)) > 1e-4 or not round(v) for v in x[3:]) for x, e in spots):
            raise CannotPaint  # else one square holds them: each comes round a whole number of times
        if all(images[n.as_pointer()]["near"] for n in self.pics):
            self.place["near"] = True

    def load(self, read):
        """read(image, id) -> what read_image gives."""
        for n in self.pics:
            if self.busy and self.busy():
                raise Later
            self.read[n.as_pointer()] = got = read(n.image, self.images[n.as_pointer()]["id"])
            if got[0] is None:
                raise CannotPaint
        xf = {n.as_pointer(): [1, 1] if self.own else self.images[n.as_pointer()]["xf"][3:] for n in self.pics}
        self.w, self.h = (max(self.read[p][1][i] * abs(x[i]) for p, x in xf.items()) for i in (0, 1))
        k = min(1.0, self.most / max(self.w, self.h, 1))
        self.w, self.h = max(1, round(self.w * k)), max(1, round(self.h * k))

    def picture_of(self, get, data, peak):
        """(rows, columns, RGBA) bytes of what get(self) computes, and by what they must be multiplied. data: linear (a mask, a roughness)."""
        out, top, held = np.full((self.h, self.w, 4), 255, np.uint8), 1.0, []

        def put(rows, a):
            out[rows, :, :3] = np.rint(a * 255) if data else _TO_SRGB[(a * 65535 + 0.5).astype(np.uint16)]
        for y in range(0, self.h, ROWS):
            if self.busy and self.busy():
                raise Later
            self.rows = slice(y, min(y + ROWS, self.h))
            self.done.clear()
            a = np.maximum(get(self), 0)
            if peak:  # a glow may be brighter than white
                top = max(top, float(a.max()))
                held.append((self.rows, a))
            else:
                put(self.rows, np.minimum(a, 1))
        for rows, a in held:
            put(rows, np.minimum(a / top, 1))
        self.done.clear()
        return out, top

    def val(self, sock):
        a = self.at(sock)
        if a.shape[-1] == 1:
            return a
        # as Blender: a vector into a number is the mean of its parts, a colour its brightness
        return a[..., :3].mean(-1, keepdims=True) if sock.type != "RGBA" and self.kind(sock) == "VECTOR" else (a[..., :3] @ LUMA)[..., None]

    @staticmethod
    def kind(sock):
        """Type of what really arrives here, None for nothing: a muted node only passes on what is linked to it."""
        src = source(sock)
        while src and src[0].mute:
            inner = next((x.from_socket for x in src[0].internal_links if x.to_socket == src[1]), None)
            src = source(inner) if inner is not None else None
        return src[1].type if src else None

    def at(self, sock):
        """(rows, columns, 1 or 3); (1, 1, n) for a constant."""
        src = source(sock)
        if src is None or src[0].mute and self.kind(sock) is None:  # nothing arrives: its own value
            v = getattr(sock, "default_value", 0.0)
            return np.array(list(v)[:3] if hasattr(v, "__len__") else [v], np.float32).reshape(1, 1, -1)
        nd, out = src
        key = (nd.as_pointer(), out.identifier)
        if key not in self.done:
            if nd.mute:
                inner = next((x.from_socket for x in nd.internal_links if x.to_socket == out), None)
                self.done[key] = self.at(inner) if inner is not None else np.zeros((1, 1, 1), np.float32)
            else:
                self.done[key] = np.nan_to_num(np.asarray(self.node(nd, out), np.float32))
        return self.done[key]

    def usual(self, nd, out):
        """A node that needs the surface or a pattern: what goes into it, or its usual value."""
        self.approx.add(nd.bl_label or nd.bl_idname)
        into = next((i for i in nd.inputs if i.type == "RGBA" and i.is_linked), None)
        if into is not None:
            return self.at(into)
        if out.type == "RGBA":
            i = next((i for i in nd.inputs if i.type == "RGBA"), None)
            if i is not None:
                return self.at(i)
        return np.full((1, 1, 1), PROCEDURAL.get(nd.bl_idname, 0.5), np.float32)

    def picture(self, nd, out):
        if not nd.image:  # as Blender shows a missing one
            return np.array([1.0] if out.name == "Alpha" else [1, 0, 1], np.float32).reshape(1, 1, -1)
        d = self.images[nd.as_pointer()]
        lx, ly, _, sx, sy = (0, 0, 0, 1, 1) if self.own else d["xf"]
        if out.name == "Alpha" and d["alpha"] == "NONE":
            return np.ones((1, 1, 1), np.float32)
        p = nd.as_pointer()
        if p not in self.small:
            a = self.read[p][0]
            kx, ky = (max(1, int(n * abs(s) / m + 1e-6)) for n, m, s in ((a.shape[1], self.w, sx), (a.shape[0], self.h, sy)))
            self.small[p] = np.ascontiguousarray(_shrink(a, kx, ky) if kx > 1 or ky > 1 else a)
        a = self.small[p]
        n, u, v = a.shape, *((np.arange(n) + 0.5) / n * s + o for n, s, o in ((self.w, sx, lx), (self.h, sy, ly)))
        alpha, whole = slice(3, 4) if out.name == "Alpha" else slice(0, 3), 0
        table = None if a.dtype != np.uint8 else _BYTE if d["data"] or out.name == "Alpha" else _LIN
        a = a if table is None else a.view(np.uint32)  # a pixel at a time
        for y, fy in _places(v[self.rows], n[0], not d["ext"], d["near"]):
            for x, fx in _places(u, n[1], not d["ext"], d["near"]):
                c = a[y][:, x]
                c = c[..., alpha] if table is None else table[np.ascontiguousarray(c).view(np.uint8).reshape(*c.shape[:2], 4)[..., alpha]]
                f = 1 if fx is None else fx[None, :, None]
                f = f if fy is None else f * fy[:, None, None]
                whole = whole + c * f
        return whole

    def ramp(self, nd, out):
        r, src = nd.color_ramp, source(nd.inputs[0])
        a = 3 if out.name == "Alpha" else slice(0, 3)
        if src and src[0].bl_idname not in KNOWN and src[0].bl_idname not in ("ShaderNodeTexImage", "ShaderNodeValue", "ShaderNodeRGB"):  # a pattern: the mean colour
            self.approx.add(src[0].bl_label)
            lo, hi = (0.35, 0.65) if src[0].bl_idname == "ShaderNodeTexNoise" else (0.45, 0.55) if src[1].name == "Pointiness" else (0, 1)
            return np.mean([np.array(r.evaluate(lo + (hi - lo) * i / 8))[a] for i in range(9)], axis=0).reshape(1, 1, -1)
        f = self.val(nd.inputs[0])[..., 0]
        if f.size == 1:
            return np.array(r.evaluate(float(f[0, 0])))[a].reshape(1, 1, -1)
        table = np.array([r.evaluate(i / 1023) for i in range(1024)], np.float32)[:, a].reshape(1024, -1)
        return table[np.rint(f.clip(0, 1) * 1023).astype(np.int64)]

    def mix(self, nd, out):
        kind = {"RGBA": "RGBA", "FLOAT": "VALUE", "VECTOR": "VECTOR"}.get(getattr(nd, "data_type", "RGBA"))
        if nd.bl_idname == "ShaderNodeMixRGB":
            fac, a, b, clamp, end = nd.inputs[0], nd.inputs[1], nd.inputs[2], True, nd.use_clamp
        elif kind is None:
            return self.usual(nd, out)
        else:
            fac, clamp, end = nd.inputs[0], nd.clamp_factor, nd.clamp_result and kind == "RGBA"
            a, b = (next(i for i in nd.inputs if i.name == x and i.type == kind) for x in "AB")
            if kind == "VECTOR" and nd.factor_mode == "NON_UNIFORM":
                return self.usual(nd, out)
        f = self.val(fac)
        f = f.clip(0, 1) if clamp else f
        a, b = (self.val(a), self.val(b)) if kind == "VALUE" else (self.at(a), self.at(b))
        r = _blend(nd.blend_type if kind == "RGBA" else "MIX", a, b)
        if r is None:
            self.approx.add(nd.bl_label)
            r = b
        r = a + (r - a) * f
        return r.clip(0, 1) if end else r

    def node(self, nd, out):
        t = nd.bl_idname
        if t == "ShaderNodeTexImage":
            return self.picture(nd, out)
        if t in ("ShaderNodeRGB", "ShaderNodeValue"):
            v = out.default_value
            return np.array(list(v)[:3] if hasattr(v, "__len__") else [v]).reshape(1, 1, -1)
        if t in ("ShaderNodeMix", "ShaderNodeMixRGB"):
            return self.mix(nd, out)
        if t == "ShaderNodeValToRGB":
            return self.ramp(nd, out)
        if t == "ShaderNodeMath":
            r = _math(nd.operation, *(self.val(i) for i in nd.inputs[:3]))
            if r is None:
                self.approx.add(nd.bl_label)
                r = self.val(nd.inputs[0])
            return r.clip(0, 1) if nd.use_clamp else r
        if t == "ShaderNodeVectorMath":  # a colour goes through it as three numbers
            a, b, c = (self.at(i) for i in nd.inputs[:3])
            if nd.operation == "SCALE":
                return a * self.val(nd.inputs["Scale"])
            if nd.operation == "DOT_PRODUCT":
                return np.sum(np.broadcast_to(a * b, (*np.broadcast_shapes(a.shape, b.shape)[:2], 3)), -1, keepdims=True)
            r = _math(nd.operation, a, b, c) if nd.operation in VECTOR else _math("FRACT", a, b, c) if nd.operation == "FRACTION" else None
            if r is None:
                self.approx.add(nd.bl_label)
                r = a
            return r
        if t == "ShaderNodeClamp":
            x, lo, hi = (self.val(i) for i in nd.inputs[:3])
            return np.minimum(np.maximum(x, np.minimum(lo, hi) if nd.clamp_type == "RANGE" else lo), np.maximum(lo, hi) if nd.clamp_type == "RANGE" else hi)
        if t == "ShaderNodeMapRange" and nd.data_type == "FLOAT":
            x, a, b, c, d = (self.val(nd.inputs[k]) for k in ("Value", "From Min", "From Max", "To Min", "To Max"))
            f = np.where(b != a, (x - a) / np.where(b != a, b - a, 1), 0)
            if nd.interpolation_type == "STEPPED":
                s = self.val(nd.inputs["Steps"])
                f = np.where(s > 0, np.floor(f * (s + 1)) / np.where(s > 0, s, 1), 0)
            elif nd.interpolation_type != "LINEAR":
                f = f.clip(0, 1)
                f = f * f * (3 - 2 * f) if nd.interpolation_type == "SMOOTHSTEP" else f ** 3 * (f * (f * 6 - 15) + 10)
            r = c + f * (d - c)
            return np.minimum(np.maximum(r, np.minimum(c, d)), np.maximum(c, d)) if nd.clamp else r
        if t == "ShaderNodeInvert":
            f, c = self.val(nd.inputs[0]), self.at(nd.inputs[1])
            return c + (1 - 2 * c) * f
        if t == "ShaderNodeSeparateColor" and nd.mode in ("RGB", "HSV"):
            c = np.broadcast_to(self.at(nd.inputs[0]), (*self.at(nd.inputs[0]).shape[:2], 3))
            i = list(nd.outputs).index(out)
            return (_hsv(c) if nd.mode == "HSV" else c)[..., i:i + 1]
        if t == "ShaderNodeCombineColor" and nd.mode in ("RGB", "HSV"):
            c = np.concatenate(np.broadcast_arrays(*(self.val(i) for i in nd.inputs[:3])), -1)
            return _rgb(c) if nd.mode == "HSV" else c
        if t == "ShaderNodeRGBToBW":
            return self.val(nd.inputs[0])
        if t == "ShaderNodeGamma":
            return np.power(np.maximum(self.at(nd.inputs[0]), 0), self.val(nd.inputs[1]))
        if t == "ShaderNodeBrightContrast":
            c, b, k = self.at(nd.inputs[0]), self.val(nd.inputs[1]), self.val(nd.inputs[2])
            return np.maximum((1 + k) * c + b - k * 0.5, 0)
        if t == "ShaderNodeHueSaturation":
            h, s, v, f = (self.val(nd.inputs[k]) for k in ("Hue", "Saturation", "Value", "Factor" if "Factor" in nd.inputs else "Fac"))
            c = np.broadcast_to(self.at(nd.inputs["Color"]), (*self.at(nd.inputs["Color"]).shape[:2], 3))
            q = _hsv(c)
            q = np.concatenate(np.broadcast_arrays(q[..., 0:1] + h + 0.5 - np.floor(q[..., 0:1] + h + 0.5), (q[..., 1:2] * s).clip(0, 1), q[..., 2:3] * v), -1)
            return np.maximum(c + (_rgb(q) - c) * f, 0)
        return self.usual(nd, out)
