"""Runs inside a worker (test_app.py paint): materials against Blender's own render.
Every material lies on a plane under an even white light, so the picture is base colour + glow. args: root, dir, seed, n."""
import math
import random
import struct
import sys
import time

import numpy as np

sys.path.insert(0, args["root"])
import live_export as X
import live_paint as LP
sys.path.pop(0)

R, rs = random.Random(args["seed"]), np.random.RandomState(args["seed"])
N, Q = 128, 64
yy, xx = (np.mgrid[0:N, 0:N] + .5) / N


def image(name, rgb, cs="Non-Color"):
    im = bpy.data.images.new(name, N, N)
    a = np.ones((N, N, 4), np.float32)
    a[..., :3] = rgb if np.ndim(rgb) == 3 else np.asarray(rgb)[..., None]
    im.colorspace_settings.name = cs
    im.pixels.foreach_set(a.ravel())
    im.update()
    return im


def wave():
    return .5 + .45 * np.sin(2 * np.pi * (xx * rs.randint(1, 3) + yy * rs.randint(0, 3) + rs.rand()))


GRAY = [image(f"g{i}", wave()) for i in range(3)]
COLOR = [image(f"c{i}", np.stack([wave(), wave(), wave()], 2), "sRGB") for i in range(3)]
DISC = image("disc", np.clip((.3 - np.hypot(xx - .5, yy - .5)) / .05 + .5, 0, 1))
u = lambda a=0.0, b=1.0: round(R.uniform(a, b), 3)
words, TILE = [], False


def node(n, t, **k):
    x = n.nodes.new(t)
    for a, b in k.items():
        setattr(x, a, b)
    return x


def put(n, s, v):
    if isinstance(v, bpy.types.NodeSocket):
        n.links.new(v, s)
    else:
        s.default_value = v


def tex(n, im):
    return node(n, "ShaderNodeTexImage", image=im).outputs[0]


def mix(n, op, f, a, b, **k):
    x = node(n, "ShaderNodeMix", data_type="RGBA", blend_type=op, **k)
    for i, v in ((0, f), (6, a), (7, b)):
        put(n, x.inputs[i], v)
    return x.outputs[2]


def ramp(n, f, at, c):
    x = node(n, "ShaderNodeValToRGB")
    for e, p, q in zip(x.color_ramp.elements, at, c):
        e.position, e.color = p, q if hasattr(q, "__len__") else (q, q, q, 1)
    put(n, x.inputs[0], f)
    return x.outputs[0]


def calc(n, op, *v, **k):
    x = node(n, "ShaderNodeMath", operation=op, **k)
    for i, a in enumerate(v):
        put(n, x.inputs[i], a)
    return x.outputs[0]


def color(n, d):
    k = R.choice(["img", "img", "rgb"] if d <= 0 else ["mix", "mix", "mix", "old mix", "hue", "gamma", "levels", "invert", "ramp", "combine", "img", "mute"])
    words.append(k)
    if k == "img":
        s = tex(n, R.choice(COLOR))
        if TILE and R.random() < .5:
            m = node(n, "ShaderNodeMapping")
            m.inputs["Scale"].default_value, m.inputs["Location"].default_value = (R.choice((1, 2, 3)), R.choice((1, 2)), 1), (u(), u(), 0)
            n.links.new(node(n, "ShaderNodeTexCoord").outputs["UV"], m.inputs[0])
            n.links.new(m.outputs[0], s.node.inputs[0])
        return s
    if k == "rgb":
        return (u(), u(), u(), 1)
    if k in ("mix", "old mix"):
        op = R.choice(["MIX"] * 4 + ["MULTIPLY"] * 3 + ["ADD", "SCREEN", "OVERLAY", "SUBTRACT", "LIGHTEN", "DARKEN", "DIFFERENCE", "DIVIDE", "LINEAR_LIGHT", "SOFT_LIGHT"])
        words.append(op)
        if k == "mix":
            return mix(n, op, value(n, d - 1), color(n, d - 1), color(n, d - 1), clamp_result=R.random() < .2)
        x = node(n, "ShaderNodeMixRGB", blend_type=op)
        for i, v in enumerate((value(n, d - 1), color(n, d - 1), color(n, d - 1))):
            put(n, x.inputs[i], v)
        return x.outputs[0]
    if k == "ramp":
        a = u(0, .5)
        return ramp(n, value(n, d - 1), (a, a + u(.2, .5)), ((u(), u(), u(), 1), (u(), u(), u(), 1)))
    if k == "combine":
        x = node(n, "ShaderNodeCombineColor", mode=R.choice(("RGB", "HSV")))
        for i in range(3):
            put(n, x.inputs[i], value(n, d - 1))
        return x.outputs[0]
    t, vals = {"hue": ("HueSaturation", {"Hue": u(), "Saturation": u(0, 1.6), "Value": u(.3, 1.3)}), "gamma": ("Gamma", {"Gamma": u(.4, 2.2)}), "mute": ("HueSaturation", {}),
               "levels": ("BrightContrast", {1: u(-.2, .2), 2: u(-.3, .5)}), "invert": ("Invert", {0: R.choice((1, 1, u()))})}[k]
    x = node(n, "ShaderNode" + t, mute=k == "mute")
    for a, v in vals.items():
        x.inputs[a].default_value = v
    s = color(n, d - 1)
    put(n, x.inputs["Color"], tex(n, COLOR[0]) if k == "mute" and not isinstance(s, bpy.types.NodeSocket) else s)
    return x.outputs[0]


def value(n, d):
    k = R.choice(["map", "map", "v"] if d <= 0 else ["map", "math", "math", "ramp", "range", "separate", "clamp", "one minus", "mix", "luma", "v"])
    words.append(k)
    if k == "map":
        return tex(n, R.choice(GRAY))
    if k == "v":
        return u()
    if k == "one minus":
        return calc(n, "SUBTRACT", 1.0, value(n, d - 1))
    if k == "math":
        op = R.choice(["ADD", "SUBTRACT", "MULTIPLY", "DIVIDE", "POWER", "MINIMUM", "MAXIMUM", "ABSOLUTE", "MULTIPLY_ADD", "SQRT", "SINE", "COSINE"])
        words.append(op)
        return calc(n, op, value(n, d - 1), R.choice((u(.2, 2), value(n, d - 1))), u(), use_clamp=R.random() < .4)
    if k == "ramp":
        a, f = u(0, .5), R.random() < .5
        return ramp(n, value(n, d - 1), (a, a + u(.2, .5)), (float(f), float(not f)))
    if k == "range":
        x = node(n, "ShaderNodeMapRange", clamp=R.random() < .7, interpolation_type=R.choice(("LINEAR", "LINEAR", "SMOOTHSTEP", "SMOOTHERSTEP")))
        put(n, x.inputs["Value"], value(n, d - 1))
        x.inputs["From Min"].default_value, x.inputs["From Max"].default_value = R.choice(((0, 1), (1, 0), (.2, .8)))
        x.inputs["To Min"].default_value, x.inputs["To Max"].default_value = R.choice(((0, 1), (1, 0), (.2, .8)))
        return x.outputs[0]
    if k == "separate":
        x = node(n, "ShaderNodeSeparateColor", mode=R.choice(("RGB", "HSV")))
        put(n, x.inputs[0], color(n, d - 1))
        return x.outputs[R.choice((1, 2))]
    x = node(n, *{"clamp": ("ShaderNodeClamp",), "mix": ("ShaderNodeMix",), "luma": ("ShaderNodeRGBToBW",)}[k])
    if k == "luma":
        put(n, x.inputs[0], color(n, d - 1))
    elif k == "clamp":
        for i, v in enumerate((value(n, d - 1), u(0, .4), u(.5, 1))):
            put(n, x.inputs[i], v)
    else:
        for i in (0, 2, 3):
            put(n, x.inputs[i], value(n, d - 1))
    return x.outputs[0]


# ---------------------------------------------------------------- the two pictures
sc = bpy.context.scene
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_plane_add(size=2)
plane = bpy.context.object
cam = bpy.data.objects.new("c", bpy.data.cameras.new("c"))
cam.data.type, cam.data.ortho_scale, cam.location = "ORTHO", 2, (0, 0, 2)
sc.collection.objects.link(cam)
sc.camera = cam
w = sc.world = bpy.data.worlds.new("w")
w.use_nodes = True
w.node_tree.nodes.clear()
bg, end = node(w.node_tree, "ShaderNodeBackground"), node(w.node_tree, "ShaderNodeOutputWorld")
bg.inputs[0].default_value = (1, 1, 1, 1)
w.node_tree.links.new(bg.outputs[0], end.inputs[0])
r = sc.render
r.engine, r.resolution_x, r.resolution_y, r.resolution_percentage = "CYCLES", Q, Q, 100
r.image_settings.file_format, r.image_settings.color_depth, sc.view_settings.view_transform = "OPEN_EXR", "32", "Raw"
sc.cycles.samples, sc.cycles.use_denoising, sc.cycles.filter_width, sc.cycles.max_bounces = 16, False, .01, 8


def blender(m):
    plane.data.materials.clear()
    plane.data.materials.append(m)
    r.filepath = f"{args['dir']}/truth_{args['seed']}.exr"
    bpy.ops.render.render(write_still=True)
    im = bpy.data.images.load(r.filepath, check_existing=False)
    a = np.empty(len(im.pixels), np.float32)
    im.pixels.foreach_get(a)
    bpy.data.images.remove(im)
    return np.nan_to_num(a).reshape(Q, Q, -1)[..., :3]


def take(a, at, axis):
    """The rows or columns of a repeating image at these places, as a texture unit reads them."""
    p = at * a.shape[axis] - .5
    i = np.floor(p).astype(np.int64)
    f = (p - i).astype(np.float32).reshape([-1 if x == axis else 1 for x in range(3)])
    return a.take(i % a.shape[axis], axis) * (1 - f) + a.take((i + 1) % a.shape[axis], axis) * f


def app(m):
    """What app/static/gl.js computes from the exported material: base colour, what a glow leaves of it, the glow, the cut."""
    B = {}
    X._STALE[0], X._SPENT[0] = False, 0.0
    for some in (X._PIXELS, X._IMG_AT, X._SEEN, X._AGED, X._LAST):
        some.clear()
    X.live_paint._LINKS[0] = {}  # as in a pass of export()
    d = X._Mat(m, set(), B).read()
    X.live_paint._LINKS[0] = None
    q = (np.arange(Q) + .5) / Q

    def leaf(L):
        if "c" in L:
            return np.array(L["c"][:3]).reshape(1, 1, 3)
        b = B[L["tex"]]
        a = np.frombuffer(b[12:], np.uint8).reshape(*struct.unpack("<2I", b[4:12])[::-1], 4) / 255.
        c = a[..., :3] if L.get("lin") else np.where(a[..., :3] <= .04045, a[..., :3] / 12.92, ((a[..., :3] + .055) / 1.055) ** 2.4)
        s = L.get("xf", [0, 0, 0, 1, 1])
        c = take(take(c.astype(np.float32), q * s[4] + s[1], 0), q * s[3] + s[0], 1)
        c = c[..., ["rgb".index(L["ch"])] * 3] if L.get("ch") else c
        return 1 - c if L.get("inv") else c

    def mixed(e):
        a = leaf(e["a"])
        if "b" in e:
            b, f, op = leaf(e["b"]), leaf(e["f"])[..., :1].clip(0, 1), e["op"].upper()
            a = a + b * f if op == "ADD" else a - b * f if op == "SUBTRACT" else a + (LP._blend(op, a, b) - a) * f
        return a
    out = mixed(d["base"])
    if "emit" in d:
        out = out * (1 - (leaf(d["cover"])[..., :1].clip(0, 1) if "cover" in d else 0)) + np.maximum(mixed(d["emit"]), 0) * d["emit"]["s"]
    if "alpha" in d:
        al = leaf(d["alpha"])[..., :1].clip(0, 1)
        out = out * al + 1 - al
    return np.broadcast_to(np.maximum(out, 0), (Q, Q, 3)), d, any(k not in {v[1] for v in X._IMG.values()} for k in B)


def off(m):
    a, d, painted = app(m)
    b = np.maximum(blender(m), 0)
    return float(np.percentile(abs(a - b) / max(1, b.max()), 97)), painted, d


def material(name="m"):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    n = m.node_tree
    n.nodes.clear()
    return m, n, node(n, "ShaderNodeOutputMaterial").inputs[0]


def surface(n, c, **k):
    b = node(n, "ShaderNodeBsdfDiffuse")
    put(n, b.inputs[0], c)
    return b.outputs[0]


def glow(n, c, s):
    e = node(n, "ShaderNodeEmission")
    put(n, e.inputs[0], c)
    put(n, e.inputs[1], s)
    return e.outputs[0]


def vector(n, op, *v):
    x = node(n, "ShaderNodeVectorMath", operation=op)
    for i, y in enumerate(v):
        put(n, x.inputs["Scale" if op == "SCALE" and i else i], y)
    return x.outputs["Value" if op == "DOT_PRODUCT" else "Vector"]


def through(n, t, v, **k):
    x = node(n, t, **k)
    put(n, x.inputs[0], v)
    return x.outputs[0]


def over(n, f, a, b):
    s = node(n, "ShaderNodeMixShader")
    for i, v in enumerate((f, a, b)):
        put(n, s.inputs[i], v)
    return s.outputs[0]


trees = []
for _ in range(args["n"]):
    words.clear()
    TILE = R.random() < .3
    m, n, out = material()
    n.links.new(glow(n, color(n, R.choice((1, 2, 2, 3))), 1.0), out)
    v, painted, d = off(m)
    trees.append([" ".join(words), v, painted, d.get("approx"), {k: str(x)[:160] for k, x in d.get("emit", {}).items()}])
    bpy.data.materials.remove(m)

TINT, PAINT, METAL, CYAN = (.45, .16, .08, 1), (.6, .03, .02, 1), (.45, .45, .47, 1), (0, .7, 1, 1)
CASES = {
    "a brick wall with moss, tinted": lambda n: surface(n, mix(n, "MULTIPLY", 1.0, mix(n, "MIX", tex(n, DISC), tex(n, COLOR[0]), (.05, .25, .03, 1)), TINT)),
    "two images by a mask, tinted": lambda n: surface(n, mix(n, "MULTIPLY", .8, mix(n, "MIX", tex(n, DISC), tex(n, COLOR[0]), tex(n, COLOR[1])), TINT)),
    "paint where the mask is white, under dirt": lambda n: surface(n, mix(n, "MIX", tex(n, GRAY[0]), mix(n, "MIX", calc(n, "SUBTRACT", 1.0, tex(n, DISC)), METAL, PAINT), (.12, .06, .02, 1))),
    "a lamp painted over a tinted image": lambda n: over(n, tex(n, DISC), surface(n, mix(n, "MULTIPLY", 1.0, tex(n, COLOR[0]), (.9, .5, .3, 1))), glow(n, CYAN, 3.0)),
    "a lamp whose strength is a map too": lambda n: over(n, tex(n, DISC), surface(n, (.8, .8, .8, 1)), glow(n, CYAN, calc(n, "MULTIPLY", tex(n, DISC), 3.0))),
    "a lamp in the first input": lambda n: over(n, tex(n, DISC), glow(n, tex(n, COLOR[1]), calc(n, "MULTIPLY", tex(n, GRAY[1]), 2.0)), surface(n, PAINT)),
    "a glow of the colour where a mask is white (Vector Math)": lambda n: glow(n, vector(n, "MULTIPLY", tex(n, COLOR[0]), tex(n, DISC)), 1.0),
    "Vector Math: scaled and added": lambda n: glow(n, vector(n, "ADD", vector(n, "SCALE", tex(n, COLOR[0]), .4), vector(n, "MINIMUM", tex(n, COLOR[1]), (.3, .5, .2))), 1.0),
    "Vector Math: fraction and dot product": lambda n: glow(n, vector(n, "MULTIPLY_ADD", tex(n, COLOR[1]), (.5, .5, .5), (.1, 0, .2)), vector(n, "DOT_PRODUCT", tex(n, COLOR[0]), (.3, .4, .3))),
    "Vector Math: a coloured vector into a number is its mean": lambda n: glow(n, CYAN, vector(n, "ABSOLUTE", tex(n, COLOR[0]))),
    "a coloured vector into RGB to BW is its brightness": lambda n: glow(n, CYAN, through(n, "ShaderNodeRGBToBW", vector(n, "ABSOLUTE", tex(n, COLOR[0])))),
    "a colour through a muted Vector Math stays a colour": lambda n: glow(n, CYAN, through(n, "ShaderNodeVectorMath", tex(n, COLOR[0]), mute=True)),
    "a vector through a muted Gamma stays a vector": lambda n: glow(n, CYAN, through(n, "ShaderNodeGamma", vector(n, "ABSOLUTE", tex(n, COLOR[0])), mute=True)),
    "a leaf cut by Map Range backwards": lambda n: over(n, _range(n, tex(n, DISC)), node(n, "ShaderNodeBsdfTransparent").outputs[0], surface(n, tex(n, COLOR[0]))),
    "a leaf cut by a ramp and an Invert": lambda n: over(n, _turned(n, ramp(n, tex(n, DISC), (.3, .7), (0.0, 1.0))), node(n, "ShaderNodeBsdfTransparent").outputs[0], surface(n, tex(n, COLOR[0]))),
}


def _range(n, v):
    x = node(n, "ShaderNodeMapRange")
    x.inputs["From Min"].default_value, x.inputs["From Max"].default_value = 1, 0
    put(n, x.inputs["Value"], v)
    return x.outputs[0]


def _turned(n, v):
    x = node(n, "ShaderNodeInvert")
    put(n, x.inputs[1], v)
    return x.outputs[0]


cases = {}
for k, make in CASES.items():
    m, n, out = material(k)
    n.links.new(make(n), out)
    v, painted, d = off(m)
    cases[k] = [v, d]
known, ids = set(X._PAINTED and [h[0] for h in X._PAINTED.values()]) | {h[1] for h in X._IMG.values()}, []
for _ in range(2):
    B, t0 = {}, time.perf_counter()
    X._SPENT[0] = 0.0
    X._SEEN.clear()
    ids.append(X._Mat(m, known, B).read())
    again = time.perf_counter() - t0
result = {"trees": trees, "cases": cases, "again": again, "same": ids[0] == ids[1] and not B}
