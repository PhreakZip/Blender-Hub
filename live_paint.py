"""What a tree of image nodes gives, computed as one picture for the Blender Hub app. Used by live_export.py.

The app draws an image, a tint or a mix of two images by itself, at full size. Anything deeper (a mask through a ramp, a mix
inside a mix, hue, levels, channels) is computed here with numpy, node by node, in the UV square of its images. Nodes that need
the surface or a pattern (noise, ambient occlusion, fresnel) count as their usual value and are named in `approx`.
Only reads the file. Raises CannotPaint when one picture cannot say it: vertex colours, or images that repeat differently.
"""
import math

import bpy
import numpy as np

SIZE = 1024            # longest side of the picture
MOST_PIXELS = 4096 ** 2  # of one image that is read
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
_BYTE = np.arange(256, dtype=np.float32) / 255
_LIN = np.where(_BYTE <= 0.04045, _BYTE / 12.92, ((_BYTE + 0.055) / 1.055) ** 2.4).astype(np.float32)
_SKIP = {p.identifier for p in bpy.types.Node.bl_rna.properties} - {"mute"}
PROCEDURAL = {"ShaderNodeAmbientOcclusion": 1.0, "ShaderNodeFresnel": 0.1, "ShaderNodeLayerWeight": 0.3}  # else 0.5
KNOWN = {"ShaderNode" + x for x in ("Mix", "MixRGB", "ValToRGB", "Math", "MapRange", "Clamp", "Invert", "SeparateColor", "CombineColor", "RGBToBW",
                                    "Gamma", "BrightContrast", "HueSaturation")}


class CannotPaint(Exception):
    pass


def srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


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
    k = np.clip(np.abs((h + np.array([0, 4, 2], np.float32)) % 6 - 3) - 1, 0, 1)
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


def _pixels(im, k, w, h, cache):
    """The image as linear floats (rows from the bottom), averaged down towards w x h."""
    iw, ih = im.size
    if not iw or not ih or iw * ih > MOST_PIXELS:
        raise CannotPaint
    sx, sy = max(1, iw // max(w, 1)), max(1, ih // max(h, 1))
    key = (k, sx, sy)
    if key not in cache:
        had = im.has_data
        ch = im.channels
        a = np.empty(iw * ih * ch, np.float32)
        im.pixels.foreach_get(a)
        if not had and not im.is_dirty:
            im.buffers_free()
        a = a.reshape(ih, iw, ch)
        out = np.ones((ih // sy, iw // sx, 4), np.float32)
        flat = im.colorspace_settings.name in ("Non-Color", "Raw", "Linear Rec.709") or im.is_float
        for i in range(4):
            if i == 3 and ch < 4:
                break
            x = a[..., i if ch >= 3 else 0]
            if i < 3 and not flat:
                x = _LIN[np.rint(np.nan_to_num(x).clip(0, 1) * 255).astype(np.uint8)]
            x = x[:out.shape[0] * sy, :out.shape[1] * sx]
            out[..., i] = x if sx == sy == 1 else x.reshape(out.shape[0], sy, out.shape[1], sx).mean((1, 3))
        cache[key] = np.nan_to_num(out)
    return cache[key]


def _take(a, at, axis, wrap, near):
    """The rows or columns of an image at these places (0..1)."""
    n = a.shape[axis]
    p = at * n - (0 if near else 0.5)
    i = np.floor(p).astype(np.int64)

    def pick(j):
        return a.take(j % n if wrap else j.clip(0, n - 1), axis)
    if near or n == 1:
        return pick(i)
    f = (p - i).astype(np.float32).reshape([-1 if x == axis else 1 for x in range(3)])
    return pick(i) if not f.any() else pick(i) * (1 - f) + pick(i + 1) * f


class Paint:
    """images: {pointer of the image node: {"id", "xf", "ext", "near"}} as live_export.py reads them."""

    def __init__(self, socks, images, cache):
        self.images, self.cache, self.done, self.approx = images, cache, {}, set()
        nodes = upstream(socks)
        if len(nodes) > 60 or any(n.bl_idname in ("ShaderNodeVertexColor", "ShaderNodeAttribute") for n in nodes):
            raise CannotPaint
        pics = [n for n in nodes if n.bl_idname == "ShaderNodeTexImage" and not n.mute and n.image]
        if not pics:
            self.w = self.h = 1
            return
        spots = {(tuple(images[n.as_pointer()]["xf"]), images[n.as_pointer()]["ext"]) for n in pics}
        xf, ext = next(iter(spots))
        self.own = len(spots) == 1  # all lie on the surface in the same way: the picture lies there like them
        if self.own:
            if ext == "clip":
                raise CannotPaint
            self.place = {"xf": list(xf)} if xf != (0, 0, 0, 1, 1) else {}
            if ext:
                self.place["ext"] = ext
            self.w, self.h = (max(n.image.size[i] for n in pics) for i in (0, 1))
        else:  # different repeats: one square holds them when each comes round a whole number of times
            if any(e or abs(x[2]) > 1e-5 or any(abs(v - round(v)) > 1e-4 or not round(v) for v in x[3:]) for x, e in spots):
                raise CannotPaint
            self.place = {}
            self.w, self.h = (max(n.image.size[i] * abs(images[n.as_pointer()]["xf"][3 + i]) for n in pics) for i in (0, 1))
        k = min(1.0, (SIZE if len(nodes) <= 20 else SIZE // 2) / max(self.w, self.h, 1))
        self.w, self.h = max(1, round(self.w * k)), max(1, round(self.h * k))
        if all(images[n.as_pointer()]["near"] for n in pics):
            self.place["near"] = True

    def val(self, sock):
        a = self.at(sock)
        return a if a.shape[-1] == 1 else (a[..., :3] @ LUMA)[..., None]

    def at(self, sock):
        """(rows, columns, 1 or 3); (1, 1, n) for a constant."""
        src = source(sock)
        if src is None:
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
        if not nd.image:
            return np.zeros((1, 1, 1), np.float32)
        d = self.images[nd.as_pointer()]
        lx, ly, _, sx, sy = (0, 0, 0, 1, 1) if self.own else d["xf"]
        a = _pixels(nd.image, d["id"], math.ceil(self.w / abs(sx)), math.ceil(self.h / abs(sy)), self.cache)
        u, v = ((np.arange(n) + 0.5) / n * s + o for n, s, o in ((self.w, sx, lx), (self.h, sy, ly)))
        a = _take(_take(a, v, 0, not d["ext"], d["near"]), u, 1, not d["ext"], d["near"])
        return a[..., 3:4] if out.name == "Alpha" else a[..., :3]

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
            q = np.concatenate(np.broadcast_arrays((q[..., 0:1] + h + 0.5) % 1, (q[..., 1:2] * s).clip(0, 1), q[..., 2:3] * v), -1)
            return np.maximum(c + (_rgb(q) - c) * f, 0)
        return self.usual(nd, out)


def rgba8(a, data, w, h):
    """(rows, columns, 1 or 3) linear -> RGBA bytes; data: keep it linear (a mask, a roughness)."""
    a = np.broadcast_to(a, (h, w, a.shape[-1]))
    out = np.full((h, w, 4), 255, np.uint8)
    out[..., :3] = np.rint((a.clip(0, 1) if data else srgb(a)) * 255)
    return out
