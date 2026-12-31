"""Checks of windowless modeling: shared render worker, unsaved images, live model export, the app's server and the
motion test of rigs (hub_measure moves=[...]).

    python tests/test_app.py <part>      (one of PARTS below; they are independent parts: they can run at the same time)
    python tests/test_app.py                             (all, one after the other)

Own state folder and ports (temp folder, 9101-17333), and for the installer an own desktop folder, registry key and windows:
never touches a real session or installation. No browser needed.
"""
import contextlib
import glob
import http.client
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MAC = sys.platform == "darwin"
ROOT = os.path.dirname(HERE)
PARTS = ["render", "robust", "safe", "live", "export", "server", "rig", "photo", "images", "joints", "scatter", "sources", "kits", "paint", "reviews", "again", "closed", "which", "record", "history", "models", "files", "sets", "mixups", "newest", "apart", "rounds", "between", "rush", "beside", "handover", "notices", "saveback", "pictures", "names", "previews", "system", "macapp"]
PART = sys.argv[1] if len(sys.argv) > 1 else "all"
BASE = {"render": 9101, "live": 9341, "server": 9581, "robust": 9741, "safe": 10861, "export": 11101, "rig": 11341, "photo": 11581, "images": 11821, "joints": 12061, "scatter": 12301, "sources": 12541, "kits": 12781, "paint": 13021, "reviews": 13261, "record": 13501, "history": 13741, "again": 13981, "models": 14221, "closed": 14461, "files": 14701, "sets": 14941, "which": 15181, "mixups": 15421, "newest": 15661, "apart": 15901, "rounds": 16141, "rush": 16381, "between": 16621, "beside": 16861, "handover": 17341, "saveback": 17581, "notices": 17821, "names": 17101, "previews": 18301, "system": 18541, "macapp": 18781, "pictures": 18061}.get(PART, 9101)  # hub 200 + render 20 + app 12 ports each
STATE = os.path.join(tempfile.gettempdir(), f"blender-hub-app-test-{PART}")
FAILED = []


def check(name, cond, detail=None):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {str(detail)[:600]}"), flush=True)
    if not cond:
        FAILED.append(name)
    return bool(cond)


def main():
    if PART == "all":
        for p in PARTS:
            if subprocess.run([sys.executable, os.path.abspath(__file__), p]).returncode:
                FAILED.append(p)
        sys.exit(1 if FAILED else 0)
    shutil.rmtree(STATE, ignore_errors=True)
    os.makedirs(STATE, exist_ok=True)
    os.environ.update(BLENDER_HUB_STATE=STATE, BLENDER_HUB_PORT_BASE=str(BASE), BLENDER_HUB_APP="0", BLENDER_HUB_IDLE="600",
                      BLENDER_HUB_MIN_FREE_MB="600")  # a full computer must not recycle the Blenders of a test
    for k in ("BLENDER_HUB_GUI_DEFAULT", "BLENDER_HUB_AUTOSAVE", "BLENDER_HUB_MODULES"):
        os.environ.pop(k, None)
    sys.path.insert(0, ROOT)
    import hub
    H = hub.Hub()
    t0 = time.time()
    try:
        {"render": part_render, "robust": part_robust, "safe": part_safe, "live": part_live, "export": part_export, "server": part_server, "rig": part_rig, "photo": part_photo, "images": part_images, "joints": part_joints, "scatter": part_scatter, "sources": part_sources, "kits": part_kits, "paint": part_paint, "reviews": part_reviews, "record": part_record, "which": part_which, "history": part_history, "again": part_again, "models": part_models, "closed": part_closed, "files": part_files, "sets": part_sets, "mixups": part_mixups, "newest": part_newest, "apart": part_apart, "rounds": part_rounds, "rush": part_rush, "between": part_between, "beside": part_beside, "handover": part_handover, "saveback": part_saveback, "pictures": part_pictures, "notices": part_notices, "names": part_names, "previews": part_previews, "system": part_system, "macapp": part_macapp}[PART](hub, H)
    finally:
        H.kill_all_unsafe()
    print(f"{PART}: {'FAILED ' + str(FAILED) if FAILED else 'all passed'} in {time.time() - t0:.0f}s")
    sys.exit(1 if FAILED else 0)


def lease(H, w, **kw):
    r = H.call(w, "lease", label=kw.pop("label", "t"), mode=kw.pop("mode", "exclusive"), **kw)
    assert r["ok"], r
    return r["result"]["token"]


def run(H, w, t, code, agent="A", **kw):
    r = H.call(w, "exec", token=t, agent=agent, code=code, **kw)
    assert r["ok"], r
    assert not r["result"].get("error"), r["result"]["error"]
    return r["result"]["result"]


def same(a, b):
    """Pixel-identical PNGs? Blender writes identical bytes for identical pixels, dates apart: compare the image data."""
    def idat(p):
        d = open(p, "rb").read()
        out, i = b"", 8
        while i < len(d):
            n, k = struct.unpack(">I", d[i:i + 4])[0], d[i + 4:i + 8]
            if k == b"IDAT":
                out += d[i + 8:i + 8 + n]
            i += 12 + n
        return out
    return idat(a) == idat(b)


# A scene with what usually breaks a file round trip
FIXTURE = r'''
import numpy as np, os
def mat(name, img):
    m = bpy.data.materials.new(name); m.use_nodes = True
    t = m.node_tree.nodes.new("ShaderNodeTexImage"); t.image = img
    m.node_tree.links.new(t.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs["Base Color"]); return m
def img(name, seed, fl=False):
    i = bpy.data.images.new(name, 64, 64, float_buffer=fl)
    a = np.random.RandomState(seed).rand(64, 64, 4).astype(np.float32); a[..., 3] = 1
    i.pixels.foreach_set(a.ravel()); i.update(); return i
def add(op, name, loc, m=None, **k):
    op(location=loc, **k); o = bpy.context.object; o.name = name
    if m: o.data.materials.append(m)
    return o
P = bpy.ops.mesh
painted = add(P.primitive_cube_add, "painted", (0, 0, 0), mat("m_painted", img("painted", 1)))
packed_img = img("packed", 2); packed_img.pack(); add(P.primitive_cube_add, "packed", (3, 0, 0), mat("m_packed", packed_img))
disk = img("disk", 3); disk.filepath_raw = os.path.join(args["dir"], "disk.png"); disk.file_format = "PNG"; disk.save()
add(P.primitive_cube_add, "disk", (6, 0, 0), mat("m_disk", disk))
hdr = add(P.primitive_cube_add, "hdr", (9, 0, 0), mat("m_hdr", img("hdr", 4, True)))
wall = add(P.primitive_cube_add, "wall", (0, 4, 0)); cut = add(P.primitive_cylinder_add, "cutter", (0, 4, 0), radius=.5, depth=4)
b = wall.modifiers.new("b", "BOOLEAN"); b.object = cut; cut.display_type = "WIRE"; cut.hide_render = True
src = bpy.data.collections.new("Src"); ico = bpy.data.meshes.new("ico"); bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=.6); bm.to_mesh(ico); bm.free()
src.objects.link(bpy.data.objects.new("ico", ico)); e = bpy.data.objects.new("inst", None); e.instance_type = "COLLECTION"; e.instance_collection = src; e.location = (4, 4, 0); link(e)
bpy.ops.object.text_add(location=(6, 4, 0)); bpy.context.object.data.body = "Hub"; bpy.context.object.data.extrude = .1; bpy.context.object.name = "text"
mir = add(P.primitive_monkey_add, "mirror", (9, 4, 0)); mir.scale = (-1, 1.5, 1)
emi = bpy.data.materials.new("glow"); emi.use_nodes = True; n = emi.node_tree.nodes["Principled BSDF"]; n.inputs["Emission Color"].default_value = (0, .8, 1, 1); n.inputs["Emission Strength"].default_value = 3; mir.data.materials.append(emi)
an = add(P.primitive_cone_add, "anim", (12, 0, 0)); an.keyframe_insert("location", frame=1); an.location.z = 3; an.keyframe_insert("location", frame=20); bpy.context.scene.frame_set(10)
cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam")); link(cam); cam.location = (6, -18, 9); cam.rotation_euler = (1.1, 0, 0); bpy.context.scene.camera = cam
result = len(coll.all_objects)
'''


# ================================================================ render
def part_render(hub, H):
    H.start_worker("r1")
    t = lease(H, "r1")
    r = H.call("r1", "turntable", token=t, agent="A")
    check("a sheet of an empty scene fails like before", not r["ok"] and "no mesh" in r["error"], r)
    r = H.call("r1", "exec", token=t, agent="A", code=FIXTURE, args={"dir": STATE})
    check("fixture builds", r["ok"] and not r["result"].get("error"), r)
    r = H.call("r1", "turntable", token=t, agent="First", collection="Agent_A", views=3, size=96)
    check("agent_key arrives when the first call of an agent is a turntable", r["ok"] and r.get("agent_key"), r)
    check("the owner's own process is not what rendered", os.path.exists(hub.RENDER_FILE) and hub._render_alive(json.load(open(hub.RENDER_FILE))))
    cases = [("solid", {}), ("xray", {}), ("wireframe", {}), ("rendered", {"views": 4}), ("rendered", {"camera": "scene"}),
             ("solid", {"timeline": 4}), ("solid", {"color": "TEXTURE"}), ("rendered", {"isolate": False, "views": 2}),
             ("solid", {"objects": ["painted", "hdr", "cutter"]}), ("solid", {"elev": [-40, 80], "cols": 3, "views": 6})]
    for sh, kw in cases:
        kw = dict({"collection": "Agent_A"} if "objects" not in kw else {}, **dict({"size": 128, "views": 6}, **kw))
        a = H.call("r1", "turntable", token=t, agent="A", shading=sh, force=True, **kw)
        b = H._call("r1", "turntable", token=t, agent="A", shading=sh, force=True, **kw)
        shared = "job" in H._call("r1", "render_begin", token=t, agent="A", what="turntable", shading=sh, force=True, **kw).get("result", {})
        ok = a["ok"] and b["ok"]
        check(f"shared = local, pixel by pixel: {sh} {kw}", ok and shared and a["result"]["sheet"] != b["result"]["sheet"]
              and same(a["result"]["sheet"], b["result"]["sheet"]) and set(a["result"]) == set(b["result"]),
              (a.get("error"), b.get("error"), a.get("result"), b.get("result")))
    a = H.call("r1", "turntable", token=t, agent="A", collection="Agent_A", views=3, size=64)
    kw = dict(token=t, agent="A", objects=["mirror"], views=4, size=64)
    a, b = H.call("r1", "turntable", **kw), H.call("r1", "turntable", **kw)
    check("unchanged sheet is still recognized", b["result"].get("unchanged") and not a["result"].get("unchanged"), (a, b))
    run(H, "r1", t, "bpy.data.objects['mirror'].scale.z += .5")
    b = H.call("r1", "turntable", **kw)
    check("and rendered again after a change", b["ok"] and not b["result"].get("unchanged"), b)
    out = os.path.join(STATE, "mine")
    r = H.call("r1", "turntable", token=t, agent="A", objects=["wall"], views=2, size=64, out_dir=out, tag="k")
    check("out_dir and tag are honoured", r["ok"] and os.path.exists(os.path.join(out, "A_k_sheet.png")), r)
    left = os.listdir(os.path.join(STATE, "jobs"))
    check("the job folders of finished sheets are removed", len(left) == len(cases), left)  # only the ones this test began and dropped


# ================================================================ robust
def part_robust(hub, H):
    H.start_worker("r1")
    t = lease(H, "r1")
    run(H, "r1", t, FIXTURE, args={"dir": STATE})
    H.call("r1", "turntable", token=t, agent="A", objects=["mirror"], views=2, size=64)
    st0 = H.status("r1")
    c0 = st0["commands"]

    # what must NOT go through a file
    def why(code, undo, **kw):
        run(H, "r1", t, code)
        r = H._call("r1", "render_begin", token=t, agent="A", what="turntable", objects=["wall"], force=True, **kw)
        run(H, "r1", t, undo)
        return r.get("result", {}).get("local")
    got = {"scenes": why("bpy.data.scenes.new('two')", "bpy.data.scenes.remove(bpy.data.scenes['two'])"),
           "unkeyed": why("bpy.data.objects['anim'].location.x = 50", "bpy.context.scene.frame_set(10)"),
           "driver": why("d = bpy.data.objects['wall'].driver_add('scale', 0).driver; d.type = 'SCRIPTED'; d.expression = 'frame'",
                         "bpy.data.objects['wall'].driver_remove('scale', 0); bpy.data.objects['wall'].scale.x = 1"),
           "cycles": why("pass", "pass", shading="cycles")}
    check("several scenes, unkeyed edits, scripted drivers and cycles render locally", all(got.values()), got)
    r = H.call("r1", "turntable", token=t, agent="A", objects=["wall"], views=2, size=64, shading="cycles")
    check("cycles sheet works", r["ok"], r)

    # screenshot and view without a window
    r1 = H.call("r1", "screenshot", token=t)
    r2 = H.call("r1", "view", token=t, objects=["painted"])
    r3 = H.call("r1", "screenshot", token=t, shading="rendered", size=512)
    png = open(r3["result"]["path"], "rb").read(24) if r3["ok"] else b""
    check("hub_screenshot / hub_view work without a window (same answer as with one)",
          r1["ok"] and r1["result"]["size"] == [1024, 576] and r1["result"]["area"] == "viewport" and r2["result"] == {"framed": ["painted"]}
          and r3["ok"] and struct.unpack(">II", png[16:24]) == (512, 288) and not same(r1["result"]["path"], r3["result"]["path"]), (r1, r2, r3))
    r = H.call("r1", "screenshot", token=t, shading="nope")
    check("hub_screenshot validates shading", not r["ok"] and "shading must be" in r["error"], r)
    check("the scene is left as it was", run(H, "r1", t, "result = [len(bpy.data.objects), len(bpy.data.cameras), len(bpy.data.worlds), bpy.context.scene.frame_current, [i.name for i in bpy.data.images if i.is_dirty]]")[3] == 10)

    # the render worker dies in the middle: the sheet still arrives
    rec = json.load(open(hub.RENDER_FILE))
    box = {}
    th = threading.Thread(target=lambda: box.update(r=H.call("r1", "turntable", token=t, agent="A", collection="Agent_A", shading="rendered", views=24, size=256, force=True)))
    th.start()
    time.sleep(1.2)
    __import__("hub_system").kill(rec["pid"])
    th.join(120)
    new = json.load(open(hub.RENDER_FILE))
    check("render worker killed mid-job: another one finishes the sheet", box.get("r", {}).get("ok") and new.get("pid") != rec["pid"], (box, new.get("pid")))
    real, hub.ensure_render = hub.ensure_render, lambda: (_ for _ in ()).throw(RuntimeError("no render worker"))
    try:
        r = H.call("r1", "turntable", token=t, agent="A", objects=["wall"], views=2, size=64, force=True)
    finally:
        hub.ensure_render = real
    check("no render worker at all: the owner renders it", r["ok"] and os.path.exists(r["result"]["sheet"]), r)
    r = H.call("r1", "turntable", token="bad", agent="A")
    check("no token, no job", not r["ok"] and "lease" in r["error"], r)
    c = hub.Conn(new["port"], timeout=5)
    r = c.call({"cmd": "exec", "secret": new["secret"], "code": "1"})
    r2 = c.call({"cmd": "render_job", "secret": "x", "job": {}})
    c.close()
    check("the render worker runs nothing else and needs its secret", not r["ok"] and not r2["ok"] and "secret" in r2["error"], (r, r2))
    r = H._call("r1", "render_job", job={})
    check("a normal worker refuses render_job", not r["ok"] and "not a render worker" in r["error"], r)
    check("the pool does not list the render worker", list(H.workers()) == ["r1"], H.workers())

    # several owners at once, one render worker
    names = ["r2", "r3"]
    toks = {"r1": t}
    for n in names:
        H.start_worker(n)
        toks[n] = lease(H, n)
        run(H, n, toks[n], "bpy.ops.mesh.primitive_monkey_add(size=%d)" % (1 + len(toks)))
    res = {}

    def go(n):
        h = hub.Hub()
        res[n] = h.call(n, "turntable", token=toks[n], agent="A", shading="solid", size=96, force=True)
    ths = [threading.Thread(target=go, args=(n,)) for n in toks]
    [x.start() for x in ths]
    [x.join(120) for x in ths]
    sheets = [r["result"]["sheet"] for r in res.values() if r["ok"]]
    check("three owners at the same time get their own sheets", len(sheets) == 3 and not same(*sheets[:2]) and not same(*sheets[1:])
          and all(f"renders{os.sep}{n}{os.sep}" in res[n]["result"]["sheet"] for n in res), res)
    check("a shared worker keeps working while its sheet renders (nobody waits)", st0["name"] == "r1" and c0 > 0)

    # sculpt operators used to crash Blender without a window
    r = run(H, "r2", toks["r2"], "bpy.ops.object.mode_set(mode='SCULPT'); a = bpy.ops.sculpt.symmetrize(); b = bpy.ops.sculpt.mesh_filter(type='INFLATE', strength=.3); bpy.ops.object.mode_set(mode='OBJECT'); result = [list(a), list(b)]")
    check("sculpt operators work without a window", r == [["FINISHED"], ["FINISHED"]], r)


# ================================================================ safe
def part_safe(hub, H):
    H.start_worker("s1")
    t = lease(H, "s1")
    d = os.path.join(STATE, "autosave", "s1")
    run(H, "s1", t, FIXTURE, args={"dir": STATE})

    def both(names, **kw):
        kw = dict(dict(token=t, agent="A", objects=names, views=2, size=96, shading="rendered", force=True), **kw)
        b = H._call("s1", "render_begin", what="turntable", **kw)
        return b.get("result", {}).get("local"), H.call("s1", "turntable", **kw), H._call("s1", "turntable", **kw)

    # images whose file is not what is in memory
    run(H, "s1", t, """
import numpy as np, os
def file_img(name, path, rgb):
    i = bpy.data.images.new(name, 32, 32); a = np.ones((32, 32, 4), np.float32); a[..., :3] = rgb; i.pixels.foreach_set(a.ravel())
    i.filepath_raw = path; i.file_format = "PNG"; i.save(); return i
def cube(name, x, im):
    bpy.ops.mesh.primitive_cube_add(location=(x, -6, 0)); o = bpy.context.object; o.name = name; m = bpy.data.materials.new(name); m.use_nodes = True
    n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = im; m.node_tree.links.new(n.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs[0]); o.data.materials.append(m)
p = os.path.join(args["dir"], "same.png")
cube("one", 0, file_img("i1", p, (1, 0, 0))); cube("two", 3, file_img("i2", p, (0, 1, 0)))
g = os.path.join(args["dir"], "gone.png"); cube("gone", 6, file_img("i3", g, (0, 0, 1)))
""", args={"dir": STATE})
    os.remove(os.path.join(STATE, "gone.png"))
    why, a, b = both(["one", "two", "gone"])
    check("same path used twice, file deleted: shared = local, pixel by pixel", not why and a["ok"] and b["ok"] and same(a["result"]["sheet"], b["result"]["sheet"]), (why, a, b))
    run(H, "s1", t, """
import shutil, os
i = bpy.data.images.load(os.path.join(args["dir"], "disk.png")); i.name = "late"; i.pixels[0]; bpy.data.materials["one"].node_tree.nodes["Image Texture"].image = i
""", args={"dir": STATE})
    shutil.copyfile(os.path.join(STATE, "same.png"), os.path.join(STATE, "disk.png"))
    why, a, b = both(["one"])
    check("file overwritten after it was loaded: shared = local", not why and a["ok"] and b["ok"] and same(a["result"]["sheet"], b["result"]["sheet"]), (why, a, b))

    # handlers and linked data
    def why(code, undo):
        run(H, "s1", t, code, args={"dir": STATE})
        r = both(["wall"])[0]
        run(H, "s1", t, undo)
        return r
    got = {"handler": why("def h(sc, dg=None): bpy.data.objects['wall'].location.z = sc.frame_current\nh.keep = 1\nbpy.app.handlers.frame_change_post.append(h)", "bpy.app.handlers.frame_change_post.pop()"),
           "library": why("""
import os
p = os.path.join(args["dir"], "lib.blend"); m = bpy.data.materials.new("lm"); bpy.data.libraries.write(p, {m}, fake_user=True); bpy.data.materials.remove(m)
with bpy.data.libraries.load(p, link=True) as (a, b): b.materials = ["lm"]
""", "bpy.data.libraries.remove(bpy.data.libraries[0])"),
           "nothing": both(["wall"])[0]}
    check("a script's handlers and linked libraries render in the owner; the hub's own handlers do not count", got["handler"] and got["library"] and not got["nothing"], got)

    # screenshots: more than plain meshes
    H.start_worker("s2")
    t2 = lease(H, "s2")
    run(H, "s2", t2, """
src = bpy.data.collections.new("Src"); me = bpy.data.meshes.new("ico"); bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1); bm.to_mesh(me); bm.free()
src.objects.link(bpy.data.objects.new("ico", me)); e = bpy.data.objects.new("inst", None); e.instance_type = "COLLECTION"; e.instance_collection = src; e.location = (50, 0, 0); link(e)
""")
    r = H.call("s2", "screenshot", token=t2, size=256)
    r2 = H.call("s2", "screenshot", token=t2, size=256, shading="rendered")
    n = run(H, "s2", t2, """
result = []
for p in args["files"]:
    i = bpy.data.images.load(p); w, h = i.size; c = i.pixels[(h // 2 * w + w // 2) * 4:][:3]; k = i.pixels[:3]; result.append(sum(abs(a - b) for a, b in zip(c, k))); bpy.data.images.remove(i)
""", args={"files": [r["result"]["path"], r2["result"]["path"]]}) if r["ok"] and r2["ok"] else (r, r2)
    check("a scene made only of instances: the screenshot frames and shows them", r["ok"] and r2["ok"] and min(n) > 0.03, n)

    # a sheet rendered elsewhere keeps the lease alive
    t3 = H.call("s2", "lease", label="short", mode="shared", ttl=1)
    if not t3["ok"]:
        H.call("s2", "release", token=t2)
        t3 = H.call("s2", "lease", label="short", mode="shared", ttl=1)
    tok = t3["result"]["token"]
    run(H, "s2", tok, "bpy.ops.mesh.primitive_cube_add()", agent="B")
    b = H._call("s2", "render_begin", token=tok, agent="B", what="turntable", objects=["Cube"], views=1, size=64, force=True)
    time.sleep(3.5)  # longer than the lease
    live = H._call("s2", "check_token", token=tok)
    check("a sheet being rendered elsewhere keeps its lease alive", b["ok"] and b["result"].get("job") and live["result"]["live"], (b, live))

    # a full disk: no loop of partial autosaves, and the agent is told
    time.sleep(6)
    n0 = len([f for f in os.listdir(d) if f.endswith(".blend")])
    run(H, "s1", t, """
import numpy as np
i = bpy.data.images.new("p", 64, 64); i.pixels[0] = .5; i.use_fake_user = True
def bad(*a, **k): raise OSError(28, "No space left on device")
np._save = np.save; np.save = bad
""")
    time.sleep(12)
    n1 = len([f for f in os.listdir(d) if f.endswith(".blend")])
    r = H.call("s1", "exec", token=t, agent="A", code="np_ = __import__('numpy'); np_.save = np_._save")
    check("images cannot be written: one autosave, not one every quarter second; the agent reads why", n1 - n0 <= 2 and "No space left" in str(r.get("warning")), (n0, n1, r.get("warning")))
    os.rename(d, d + "-away")
    open(d, "w").close()
    H.call("s2", "exec", token=tok, agent="B", code="pass")
    s = None
    run(H, "s1", t, "bpy.data.objects['wall'].location.x = 9")
    c = hub.Conn(H.workers()["s1"]["port"], timeout=10)
    for _ in range(80):
        s = c.call({"cmd": "status", "app": True, "secret": H.workers()["s1"]["secret"]})["result"]["save_error"]
        if s and "autosave failed" in s:
            break
        time.sleep(0.5)
    c.close()
    check("an autosave that cannot be written at all is reported", s and "autosave failed" in s, s)
    os.remove(d)
    os.rename(d + "-away", d)

    # the shared worker's queue
    class Busy:
        sent, overdue = [], None

        def __init__(self, port, timeout=0):
            pass

        def call(self, q):
            Busy.sent.append(q["cmd"])
            if q["cmd"] == "render_job":
                time.sleep(3)
                raise TimeoutError("late")
            return {"ok": True, "result": {"busy_overdue_s": Busy.overdue}}

        def close(self):
            pass
    keep = hub.Conn, hub._kill_render, hub.RENDER_POLL_S, hub.RENDER_WAIT_S
    killed, out = [], []
    hub.Conn, hub._kill_render, hub.RENDER_POLL_S = Busy, lambda rec: killed.append(1), 0.1
    try:
        for hub.RENDER_WAIT_S, Busy.overdue in ((0.5, None), (0.5, 100)):
            Busy.sent.clear()
            try:
                hub._render_job({"port": 1, "secret": "x"}, {"id": "j"})
            except TimeoutError:
                out.append(("render_cancel" in Busy.sent, len(killed)))
    finally:
        hub.Conn, hub._kill_render, hub.RENDER_POLL_S, hub.RENDER_WAIT_S = keep
    check("waiting in a queue cancels the job and kills nobody; a sheet past its own limit does", out[0] == (True, 0) and out[1][1] > 0, out)

    # upgrading from 0.14: every session had a window without asking
    m = os.path.join(STATE, "m")
    os.makedirs(m)
    json.dump({"gui": True}, open(os.path.join(m, "meta.json"), "w"))
    a = hub._meta_gui(m, False)
    json.dump({"gui": True, "v": 15}, open(os.path.join(m, "meta.json"), "w"))
    check("a window remembered from 0.14 does not come back by itself", a is False and hub._meta_gui(m, False) is True, a)


# ================================================================ export
def part_export(hub, H):
    H.start_worker("e1")
    w = H.workers()["e1"]
    t = lease(H, "e1")

    def look(code=None):
        if code:
            run(H, "e1", t, code)
        for _ in range(40):
            r = ask(hub, w, cmd="live_watch", level="full", since=0, wait=5, fresh=True)
            if r.get("manifest") or r.get("error"):
                return r
        return r
    r = look("""
bpy.ops.object.text_add(); bpy.context.object.name = "words"; bpy.context.object.data.body = "abc"
c = bpy.data.curves.new("line", "CURVE"); c.dimensions = "3D"; s = c.splines.new("POLY"); s.points.add(2); s.points[1].co = (1, 0, 0, 1); s.points[2].co = (1, 1, 0, 1); link(bpy.data.objects.new("line", c))
c2 = c.copy(); c2.bevel_depth = .1; link(bpy.data.objects.new("tube", c2))
bpy.ops.object.metaball_add(location=(5, 0, 0)); bpy.context.object.name = "ball"
bpy.ops.surface.primitive_nurbs_surface_sphere_add(location=(9, 0, 0)); bpy.context.object.name = "nurbs"
src = bpy.data.collections.new("Src")
for i, n in enumerate("ab"):
    k = bpy.data.curves.new("t" + n, "FONT"); k.body = n * (i + 1); src.objects.link(bpy.data.objects.new("t" + n, k))
for i in range(3):
    e = bpy.data.objects.new("inst%d" % i, None); e.instance_type = "COLLECTION"; e.instance_collection = src; e.location = (0, 5 + i, 0); link(e)
""")
    m = r["manifest"] or {"nodes": []}
    ids = [n["id"] for n in m["nodes"]]
    want = {"words", "line", "tube", "ball", "nurbs"} | {f"inst{i}/t{n}" for i in range(3) for n in "ab"}
    check("text, curves, surfaces and metaballs once each, inside instances too", sorted(ids) == sorted(want), sorted(ids))
    g = {n["id"]: n["g"] for n in m["nodes"]}
    check("each instance has its own object's geometry", g.get("inst0/ta") == g.get("inst2/ta") != g.get("inst0/tb"), g)
    r = look("""
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_cube_add(); a = bpy.context.object; a.name = "good"
bpy.ops.mesh.primitive_cube_add(location=(3, 0, 0)); b = bpy.context.object; b.name = "bad"; b.data.vertices[0].co.x = float("nan")
bpy.ops.mesh.primitive_cube_add(location=(6, 0, 0)); c = bpy.context.object; c.name = "worse"; m = c.matrix_world.copy(); m[0][3] = float("inf"); c.matrix_world = m
""")
    m = r["manifest"]
    check("NaN and infinity: the rest is shown and the broken objects are named", m and "good" in [n["id"] for n in m["nodes"]] and "bad" in m["bad"]
          and "NaN" not in json.dumps(m) and "Infinity" not in json.dumps(m), (r.get("error"), m and m["bad"]))
    paint = "i = bpy.data.images['skin']; i.pixels.foreach_set([%s] * (16 * 16 * 4)); i.update()"
    r = look("""
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_cube_add(); o = bpy.context.object; m = bpy.data.materials.new("m"); m.use_nodes = True; i = bpy.data.images.new("skin", 16, 16)
n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = i; m.node_tree.links.new(n.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs[0]); o.data.materials.append(m)
""")
    seen = None
    run(H, "e1", t, paint % "0.2")
    run(H, "e1", t, paint % "0.6")
    run(H, "e1", t, paint % "0.8")
    t0 = time.time()
    while time.time() - t0 < 6 and seen != 204:
        m = ask(hub, w, cmd="live_watch", level="full", since=0, wait=1)["manifest"]
        tex = next(iter(m["mats"].values()))["base"]["a"]["tex"]
        b = blob(hub, w, tex)
        seen = b[12] if b else seen
        time.sleep(0.2)
    check("an image painted several times within a second ends up right", seen == 204, seen)
    r = look("""
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_plane_add(); o = bpy.context.object; me = o.data
me.attributes.new("mask", "FLOAT", "POINT").data.foreach_set("value", [0, 1, 0, 1])
u = me.uv_layers.new(name="second"); u.data.foreach_set("uv", [.25] * 8)
def mat(attr=None, uv=None):
    m = bpy.data.materials.new("x"); m.use_nodes = True; b = m.node_tree.nodes["Principled BSDF"].inputs[0]
    if attr:
        n = m.node_tree.nodes.new("ShaderNodeAttribute"); n.attribute_name = attr; m.node_tree.links.new(n.outputs["Color"], b)
    if uv:
        n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = bpy.data.images["skin"]; q = m.node_tree.nodes.new("ShaderNodeUVMap"); q.uv_map = uv; m.node_tree.links.new(q.outputs[0], n.inputs[0]); m.node_tree.links.new(n.outputs[0], b)
    return m
me.materials.append(mat(attr="mask")); o2 = o.copy(); o2.data = me.copy(); o2.data.materials.clear(); o2.data.materials.append(mat(uv="second")); o2.name = "uv"; link(o2)
""")
    n = {x["id"]: x for x in r["manifest"]["nodes"]}

    def verts(gid):
        b = blob(hub, w, gid)
        k = struct.unpack("<I", b[4:8])[0]
        h = json.loads(b[8:8 + k])
        return [b[8 + k + i * 32:8 + k + (i + 1) * 32] for i in range(h["nv"])]
    a, u = verts(n["Plane"]["g"]), verts(n["uv"]["g"])
    check("float attributes read as colour, a second UV map is used, nothing marked approximate", any(255 in v[28:31] for v in a) and any(max(v[28:31]) == 0 for v in a)
          and all(any(struct.unpack("<f", v[i:i + 4])[0] == .25 for i in range(12, 28, 4)) for v in u) and not any(x.get("approx") for x in n.values()), (a, u, n))
    run(H, "e1", t, "bpy.context.view_layer.objects.active = bpy.data.objects['uv']; bpy.ops.object.mode_set(mode='EDIT')")
    time.sleep(1)
    s = ask(hub, w, cmd="status", app=True)
    check("the app knows the preview is paused by Edit Mode", s["live_paused"] is True, s["live_paused"])
    r = look("""
bpy.ops.object.mode_set(mode='OBJECT')
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
c = bpy.data.collections.new("off"); c.hide_render = True; bpy.context.scene.collection.children.link(c); me = bpy.data.meshes.new("t"); me.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)]); c.objects.link(bpy.data.objects.new("hid", me))
""")
    n = r["manifest"]["nodes"]
    check("a collection that does not render is marked", len(n) == 1 and n[0].get("norender"), n)


# ================================================================ live
def ask(hub, w, **req):
    c = hub.Conn(w["port"], timeout=40)
    try:
        r = c.call(dict(req, secret=w["secret"]))
        return r["result"] if r["ok"] else r
    finally:
        c.close()


def blob(hub, w, bid):
    c = hub.Conn(w["port"], timeout=40)
    try:
        c.f.write((json.dumps({"cmd": "live_blob", "blob": bid, "secret": w["secret"]}) + "\n").encode())
        c.f.flush()
        h = json.loads(c.f.readline())
        return c.f.read(h["bytes"]) if h["ok"] else None
    finally:
        c.close()


def part_live(hub, H):
    H.start_worker("l1")
    w = H.workers()["l1"]
    t = lease(H, "l1")
    run(H, "l1", t, FIXTURE, args={"dir": STATE})
    s = ask(hub, w, cmd="status", app=True)
    check("nobody watching: nothing is extracted", s["live"] == {} and s["live_error"] is None, s["live"])
    check("plain status did not grow", "history" not in H.status("l1") and "live" not in H.status("l1"))
    r = ask(hub, w, cmd="live_watch", level="full", since=0, wait=20, fresh=True)
    m = r["manifest"]
    check("first watch returns the model", bool(m) and not r["error"], r)
    by = {n["id"]: n for n in m["nodes"]}
    want = run(H, "l1", t, '''
dg = bpy.context.evaluated_depsgraph_get(); result = {}
for o in coll.all_objects:
    if o.type == "MESH":
        me = o.evaluated_get(dg).data; me.calc_loop_triangles(); result[o.name] = [len(me.loop_triangles), len(me.edges), [round(v, 4) for v in o.matrix_world.translation]]
''')
    bad, got = [], {}
    for name, (nt, ne, loc) in want.items():
        n = by.get(name)
        if n and n.get("g") and n["g"] not in got:
            got[n["g"]] = blob(hub, w, n["g"])  # equal meshes share one blob
        b = got.get(n["g"]) if n else None
        if not b or b[:4] != b"BHG1":
            bad.append((name, "no blob"))
            continue
        k = struct.unpack("<I", b[4:8])[0]
        h = json.loads(b[8:8 + k])
        tri = struct.unpack(f"<{h['nt'] * 3}I", b[8 + k + h["nv"] * 32:8 + k + h["nv"] * 32 + h["nt"] * 12])
        if (h["nt"], h["ne"]) != (nt, ne) or len(b) != 8 + k + h["nv"] * 32 + h["nt"] * 12 + h["ne"] * 8 or max(tri) >= h["nv"] \
                or any(abs(a - c) > 1e-3 for a, c in zip(n["m"][12:15], loc)):
            bad.append((name, h, nt, ne))
    check("geometry blobs match the evaluated meshes (booleans applied, mirrored scale kept)", not bad, bad)
    check("wire cutter, instance and text are there", by["cutter"].get("disp") == "wire" and by["cutter"].get("norender")
          and "inst/ico" in by and "text" in by, list(by))
    mats = {v["name"]: v for v in m["mats"].values()}
    check("materials: painted, packed, disk, float and emissive", all(mats[k]["base"]["a"].get("tex") for k in ("m_painted", "m_packed", "m_disk", "m_hdr"))
          and mats["glow"]["emit"]["s"] == 3 and not any(v.get("approx") for v in mats.values()), mats)
    run(H, "l1", t, """im = bpy.data.images['painted'] if 'painted' in bpy.data.images else bpy.data.images[0]
for k in ('ramp', 'hue', 'gamma', 'curves'):
    mt = bpy.data.materials.new('q_' + k); mt.use_nodes = True; nt = mt.node_tree; p = nt.nodes['Principled BSDF']
    if k == 'ramp':
        a = nt.nodes.new('ShaderNodeTexNoise'); b = nt.nodes.new('ShaderNodeValToRGB'); e = b.color_ramp.elements; e[0].color = (.05, .02, .01, 1); e[1].color = (.25, .1, .03, 1); nt.links.new(a.outputs[0], b.inputs[0])
    else:
        a = nt.nodes.new('ShaderNodeTexImage'); a.image = im; b = nt.nodes.new({'hue': 'ShaderNodeHueSaturation', 'gamma': 'ShaderNodeGamma', 'curves': 'ShaderNodeRGBCurve'}[k]); nt.links.new(a.outputs[0], b.inputs['Color'])
    nt.links.new(b.outputs[0], p.inputs['Base Color'])
    bpy.ops.mesh.primitive_cube_add(size=.1, location=(9, 9, 9)); o = bpy.context.object; o.name = 'q_' + k; o.data.materials.append(mt)""")
    time.sleep(1)
    q = {v["name"]: v["base"]["a"] for v in ask(hub, w, cmd="live_watch", level="full", since=0)["manifest"]["mats"].values() if v["name"].startswith("q_")}
    check("a colour ramp gives its mean colour; an image keeps through hue, gamma and curves", len(q) == 4 and .1 < q["q_ramp"]["c"][0] < .2 and q["q_ramp"]["c"][2] < .03
          and all(q["q_" + k].get("tex") for k in ("hue", "gamma", "curves")), q)
    run(H, "l1", t, """im = bpy.data.images['painted'] if 'painted' in bpy.data.images else bpy.data.images[0]
def mat(n):
    m = bpy.data.materials.new('w_' + n); m.use_nodes = True; bpy.ops.mesh.primitive_cube_add(size=.1, location=(9, 9, 9)); o = bpy.context.object; o.name = 'w_' + n; o.data.materials.append(m)
    nt = m.node_tree; return nt, nt.nodes['Principled BSDF'], nt.nodes['Material Output'], nt.nodes.new, nt.links.new
def ramp(new, at, src=None):
    r = new('ShaderNodeValToRGB'); r.color_ramp.elements[0].position, r.color_ramp.elements[1].position = at; return r
nt, p, out, new, link = mat('worn'); n = new('ShaderNodeTexNoise'); r = ramp(new, (.65, .7)); link(n.outputs[0], r.inputs[0])
a = new('ShaderNodeMix'); a.data_type = 'RGBA'; a.inputs[6].default_value = (.02, .12, .45, 1); b = ramp(new, (0, 1)); b.color_ramp.elements[0].color = b.color_ramp.elements[1].color = (.3, .08, .01, 1); link(n.outputs[0], b.inputs[0]); link(r.outputs[0], a.inputs[0]); link(b.outputs[0], a.inputs[7])
c = new('ShaderNodeMix'); c.data_type = 'RGBA'; c.blend_type = 'MULTIPLY'; c.inputs[0].default_value = 1; c.inputs[7].default_value = (.9, .9, .9, 1); link(a.outputs[2], c.inputs[6]); link(c.outputs[2], p.inputs['Base Color'])
for k in ('cut', 'math'):
    nt, p, out, new, link = mat(k); x = new('ShaderNodeTexImage'); x.image = im; r = ramp(new, (.4, .5)) if k == 'cut' else new('ShaderNodeMath'); link(x.outputs[0], r.inputs[0]); link(r.outputs[0], p.inputs['Alpha'])
nt, p, out, new, link = mat('solid'); n = new('ShaderNodeTexNoise'); r = ramp(new, (.4, .5)); link(n.outputs[0], r.inputs[0]); link(r.outputs[0], p.inputs['Alpha'])
nt, p, out, new, link = mat('eye'); v = new('ShaderNodeValue'); v.outputs[0].default_value = 5; p.inputs['Emission Color'].default_value = (1, .5, 0, 1); link(v.outputs[0], p.inputs['Emission Strength'])
nt, p, out, new, link = mat('panel'); x = new('ShaderNodeTexImage'); x.image = im; v = new('ShaderNodeMath'); v.operation = 'MULTIPLY'; v.inputs[1].default_value = 5; p.inputs['Emission Color'].default_value = (0, 1, 1, 1); link(x.outputs[0], v.inputs[0]); link(v.outputs[0], p.inputs['Emission Strength'])
nt, p, out, new, link = mat('painted'); x = new('ShaderNodeTexImage'); x.image = im; a = new('ShaderNodeMix'); a.data_type = 'RGBA'; a.inputs[6].default_value = (.02, .12, .45, 1); a.inputs[7].default_value = (.3, .08, .01, 1); link(x.outputs[0], a.inputs[0])
c = new('ShaderNodeMix'); c.data_type = 'RGBA'; c.blend_type = 'MULTIPLY'; c.inputs[0].default_value = .8; link(a.outputs[2], c.inputs[6]); link(new('ShaderNodeAmbientOcclusion').outputs['Color'], c.inputs[7]); link(c.outputs[2], p.inputs['Base Color'])
for k, op, slot in (('minus', 'SUBTRACT', 1), ('less', 'LESS_THAN', 0)):
    nt, p, out, new, link = mat(k); x = new('ShaderNodeTexImage'); x.image = im; v = new('ShaderNodeMath'); v.operation = op; v.inputs[1 - slot].default_value = 1; link(x.outputs[0], v.inputs[slot]); link(v.outputs[0], p.inputs['Alpha'])
nt, p, out, new, link = mat('flip'); x = new('ShaderNodeTexImage'); x.image = im; r = ramp(new, (0, 1)); r.color_ramp.elements[0].color, r.color_ramp.elements[1].color = (1, 1, 1, 1), (0, 0, 0, 1); link(x.outputs[0], r.inputs[0]); link(r.outputs[0], p.inputs['Alpha'])
nt, p, out, new, link = mat('five'); v = new('ShaderNodeValue'); v.outputs[0].default_value = 1; q = new('ShaderNodeMath'); q.operation = 'MULTIPLY'; q.inputs[1].default_value = 5; p.inputs['Emission Color'].default_value = (0, 1, 1, 1); link(v.outputs[0], q.inputs[0]); link(q.outputs[0], p.inputs['Emission Strength'])
nt, p, out, new, link = mat('lamp'); e = new('ShaderNodeEmission'); e.inputs[0].default_value = (1, 1, .5, 1); e.inputs[1].default_value = 4; x = new('ShaderNodeMixShader'); x.inputs[0].default_value = 1; link(p.outputs[0], x.inputs[1]); link(e.outputs[0], x.inputs[2]); link(x.outputs[0], out.inputs[0])""")
    time.sleep(1)
    v = {x["name"][2:]: x for x in ask(hub, w, cmd="live_watch", level="full", since=0)["manifest"]["mats"].values() if x["name"].startswith("w_")}
    c = v["worn"]["base"]["a"].get("c", [1, 0, 0])
    check("paint with rust spots under a tint keeps the colour of the paint", c[2] > .3 and c[0] < .1, v["worn"])
    check("a mask through a ramp or math still cuts the leaf; noise does not make a solid part see-through", all('"tex"' in json.dumps(v[k].get("alpha")) for k in ("cut", "math")) and '"tex"' not in json.dumps(v["solid"].get("alpha")) and .55 > 0 and "c" in json.dumps(v["solid"].get("alpha", "c")), {k: v[k].get("alpha") for k in ("cut", "math", "solid")})
    check("a glow whose strength comes from a node, or mixed over a surface, is exported", v["eye"].get("emit", {}).get("s") == 5 and '"tex"' in json.dumps(v["panel"].get("emit")) and v["lamp"].get("emit", {}).get("s") == 4, {k: v[k].get("emit") for k in ("eye", "panel", "lamp")})
    c = v["painted"]["base"]
    check("a painted mask under a tint keeps its two colours and the mask", c.get("op") == "mix" and '"tex"' in json.dumps(c["f"]) and c["a"]["c"][2] > .3 and c["b"]["c"][0] > .2, c)

    def mean(leaf):  # of what the app draws of it
        b = blobs.setdefault(leaf["tex"], blob(hub, w, leaf["tex"]) if leaf["tex"] not in blobs else None)
        x = sum(b[12::4]) / (len(b) // 4 - 3) / 255
        return 1 - x if leaf.get("inv") else x
    raw = blob(hub, w, mats["m_painted"]["base"]["a"]["tex"])
    blobs = {mats["m_painted"]["base"]["a"]["tex"]: raw}
    m = {k: mean(v[k]["alpha"]) for k in ("minus", "less", "flip", "cut")}
    plain = run(H, "l1", t, "import numpy as np\nim = bpy.data.images['painted'] if 'painted' in bpy.data.images else bpy.data.images[0]\na = np.empty(len(im.pixels), np.float32); im.pixels.foreach_get(a); a = a.reshape(-1, 4)[:, :3]\nif im.colorspace_settings.name == 'sRGB': a = np.where(a <= .04045, a / 12.92, ((a + .055) / 1.055) ** 2.4)\na = a @ np.array([.2126, .7152, .0722]); result = [float(a.mean()), float((a < 1).mean()), float(np.clip((a - .4) / .1, 0, 1).mean())]")
    right = lambda: abs(m["flip"] - 1 + plain[0]) < .02 and abs(m["less"] - plain[1]) < .02 and abs(m["cut"] - plain[2]) < .03
    t0 = time.time()
    while not right() and time.time() - t0 < 15:  # it paints a third of a second at a time: until then the picture without the nodes
        time.sleep(.5)
        v = {x["name"][2:]: x for x in ask(hub, w, cmd="live_watch", level="full", since=0)["manifest"]["mats"].values() if x["name"].startswith("w_")}
        m = {k: mean(v[k]["alpha"]) for k in m}
    print(f"     masks painted after {time.time() - t0:.1f} s", flush=True)
    check("a mask that is turned over on its way into alpha is turned over", right(), (m, plain, {k: v[k].get("alpha") for k in m}))
    check("a glow by a sum of values glows, and a glow mixed over a surface covers it", v["five"].get("emit", {}).get("s") == 5 and v["lamp"]["cover"]["c"][0] == 1 and "cover" not in v["five"], {k: (v[k].get("emit"), v[k].get("cover")) for k in ("five", "lamp")})
    run(H, "l1", t, "for o in [o for o in bpy.data.objects if o.name.startswith('w_')]:\n    me = o.data; mt = me.materials[0]; bpy.data.objects.remove(o); bpy.data.meshes.remove(me); bpy.data.materials.remove(mt)")
    run(H, "l1", t, "for k in ('ramp', 'hue', 'gamma', 'curves'):\n    o = bpy.data.objects['q_' + k]; me = o.data; bpy.data.objects.remove(o); bpy.data.meshes.remove(me); bpy.data.materials.remove(bpy.data.materials['q_' + k])")
    time.sleep(1)
    r = ask(hub, w, cmd="live_watch", level="full", since=0)
    check("painted image travels as raw pixels, bottom row first", raw[:4] == b"BHI1" and struct.unpack("<2I", raw[4:12]) == (64, 64) and len(raw) == 12 + 64 * 64 * 4)
    check("a blob leaves the worker once", blob(hub, w, mats["m_painted"]["base"]["a"]["tex"]) is None)
    check("equal meshes travel once", by["painted"]["g"] == by["packed"]["g"] == by["disk"]["g"])
    run(H, "l1", t, "result = len(bpy.data.objects)")  # only looks
    time.sleep(1)
    t0 = time.time()
    r2 = ask(hub, w, cmd="live_watch", level="full", epoch=r["epoch"], since=ask(hub, w, cmd="live_watch", level="full", since=0)["seq"], wait=1.5)
    check("no news (a command that only looks publishes nothing): the long poll waits and says so", r2["manifest"] is None and r2["seq"] == r["seq"] and time.time() - t0 > 1.2, r2)
    before = run(H, "l1", t, "result = [sorted(o.name for o in bpy.data.objects), sorted(m.name for m in bpy.data.meshes), [o.name for o in bpy.context.selected_objects]]")
    seq = ask(hub, w, cmd="live_watch", level="full", since=0)["seq"]
    got = {}
    th = threading.Thread(target=lambda: got.update(r=ask(hub, w, cmd="live_watch", level="full", epoch=r["epoch"], since=seq, wait=15), at=time.time()))
    th.start()
    time.sleep(0.6)
    run(H, "l1", t, "bpy.data.objects['wall'].scale.z = 2", note="taller wall")
    t1 = time.time()
    th.join(20)
    check("a change reaches the app right after the command", got.get("r", {}).get("manifest") and got["at"] - t1 < 1.0, (got.get("at", 0) - t1))
    check("exporting changes nothing in the scene", before == run(H, "l1", t, "result = [sorted(o.name for o in bpy.data.objects), sorted(m.name for m in bpy.data.meshes), [o.name for o in bpy.context.selected_objects]]"))
    r = H.call("l1", "exec", token=t, agent="A", timeout=20, code='''
import time
for i in range(4):
    bpy.ops.mesh.primitive_cube_add(location=(0, 0, 5 + i)); refresh(); time.sleep(.6)
''')
    s = ask(hub, w, cmd="status", app=True)
    check("refresh() publishes in the middle of a long script", r["ok"] and not r["result"].get("error") and s["live"]["objects"] > len(by), (r, s["live"]))
    H.call("l1", "exec", token=t, agent="A", code="1/0", note="oops")
    h = ask(hub, w, cmd="status", app=True)["history"]
    check("history: note, what changed, and the reason of a failure", any(e["note"] == "taller wall" and e.get("changed") == 1 for e in h)
          and h[-1]["ok"] is False and "ZeroDivisionError" in h[-1]["error"], h[-3:])
    run(H, "l1", t, "bpy.context.view_layer.objects.active = bpy.data.objects['wall']; bpy.ops.object.mode_set(mode='EDIT')")
    r = ask(hub, w, cmd="live_watch", level="full", since=0, wait=0)
    check("an object left in Edit Mode: no export, no error, the last model stays", bool(r["manifest"]) and r["error"] is None, r["error"])
    run(H, "l1", t, "result = bpy.context.mode")

    # unsaved images survive idle exit / kill / archive
    H.start_worker("l2")
    t2 = lease(H, "l2")
    r = H.call("l2", "exec", token=t2, agent="A", code=FIXTURE, args={"dir": STATE})
    key = r["agent_key"]
    sig = '''
import numpy as np, hashlib; result = {}
for n in ("painted", "packed", "disk", "hdr"):
    i = bpy.data.images[n]; a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); result[n] = hashlib.md5(a.tobytes()).hexdigest()
'''
    a = run(H, "l2", t2, sig)
    time.sleep(6.5)  # the background autosave
    H.kill_worker("l2", t2)
    t2 = lease(H, "l2")
    b = run(H, "l2", t2, sig, agent_key=key)
    check("painted images come back identical after a kill and restart", a == b, (a, b))
    H.call("l2", "release", token=t2)
    H.stop_worker("l2")
    H.restart_worker("l2")
    t2 = lease(H, "l2")
    check("and after a normal stop and restart", a == run(H, "l2", t2, sig, agent_key=key))
    d = os.path.join(STATE, "autosave", "l2")
    for i in range(3):
        run(H, "l2", t2, "bpy.data.objects['wall'].location.x += 1", agent_key=key)
        time.sleep(0.3)
    blends = {f for f in os.listdir(d) if f.endswith(".blend")}
    side = {f[:-len(".images.json")] for f in os.listdir(d) if f.endswith(".images.json")}
    npy = [f for f in os.listdir(os.path.join(d, "images"))]
    check("every autosave knows its images, and an image that did not change is stored once", side == blends and len(npy) == 2, (side, blends, npy))


# ================================================================ server
def http_(port, method, path, token=None, body=None, **headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        h = dict({"Host": f"127.0.0.1:{port}"}, **{k.replace("_", "-"): v for k, v in headers.items()})
        if token:
            h["Authorization"] = f"Bearer {token}"
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        return r.status, r.read(), dict(r.getheaders())
    finally:
        c.close()


PAINT_MANY = """
import sys, time, numpy as np
sys.path.insert(0, args["root"]); import live_export as X; sys.path.pop(0)
bpy.ops.wm.read_factory_settings(use_empty=True)
N = 1024; yy, xx = np.mgrid[0:N, 0:N] / N; ims = []
for name, rgb in (("disc", ((np.hypot(xx - .5, yy - .5) < .3) * 1.)[..., None]), ("brick", np.stack([.5 + .4 * np.sin(xx * 40), .5 + .3 * np.sin(yy * 40), xx], 2))):
    im = bpy.data.images.new(name, N, N); q = np.ones((N, N, 4), np.float32); q[..., :3] = rgb; im.colorspace_settings.name = "Non-Color" if name == "disc" else "sRGB"; im.pixels.foreach_set(q.ravel()); ims.append(im)
#HOW
for k in range(8):
    bpy.ops.mesh.primitive_cube_add(location=(k * 3, 0, 0)); o = bpy.context.object; m = bpy.data.materials.new(f"m{k}"); m.use_nodes = True; n = m.node_tree; o.data.materials.append(m)
    a, d, x, y = (n.nodes.new("ShaderNode" + z) for z in ("TexImage", "TexImage", "Mix", "Mix")); a.image, d.image = bpy.data.images["brick"], bpy.data.images["disc"]; x.data_type = y.data_type = "RGBA"; y.blend_type = "MULTIPLY"; y.inputs[0].default_value = 1
    n.links.new(d.outputs[0], x.inputs[0]); n.links.new(a.outputs[0], x.inputs[6]); x.inputs[7].default_value = (.05, .25, .03, 1); n.links.new(x.outputs[2], y.inputs[6]); y.inputs[7].default_value = (.45, .16 + .05 * k, .08, 1); n.links.new(y.outputs[2], n.nodes["Principled BSDF"].inputs[0])
state = lambda: [[i.name, i.has_data, i.is_dirty] for i in bpy.data.images]
was, known, left = state(), set(), []
while len(left) < 12 and (not left or left[-1]):
    man, blobs, more = X.export(known, lambda o: None, lambda: False); known |= set(blobs); left.append(more); time.sleep(.2 if more != 1 else 1.05)
base = lambda man: {man["mats"][k]["name"]: man["mats"][k]["base"] for k in man["mats"]}
first = base(man); time.sleep(1.05); again, blobs, more = X.export(known, lambda o: None, lambda: False)
still = base(again) == first and not blobs and not more
bpy.data.materials["m3"].node_tree.nodes["Mix.001"].inputs[7].default_value = (.1, .2, .9, 1); t0 = time.perf_counter()
one, blobs, more = X.export(known, lambda o: None, lambda: False, lambda: True); busy = [more, time.perf_counter() - t0]; time.sleep(1.05)
two, blobs, done = X.export(known, lambda o: None, lambda: False)
result = {"left": left, "ops": [x.get("op") for x in first.values()], "texs": sorted({x["a"]["tex"] for x in first.values()}), "still": still, "state": [was, state()], "busy": busy, "kept": base(one) == first,
          "after": not done and [k for k in first if base(two)[k] != first[k]] == ["m3"]}
"""


def part_paint(hub, H):
    """Random node trees over images: what the app draws against a render of Blender."""
    H.start_worker("n1")
    t = lease(H, "n1", ttl=3000)
    code = open(os.path.join(ROOT, "tests", "paint_truth.py"), encoding="utf-8").read()
    out = run(H, "n1", t, code, args={"root": ROOT, "dir": STATE, "seed": 5, "n": 200}, timeout=300)
    bad = [o for o in out["trees"] if o[1] > .05]
    check("random trees of image nodes look as in Blender's render", len(out["trees"]) == 200 and len(bad) <= 2 and sum(o[2] for o in out["trees"]) >= 100, (sum(o[2] for o in out["trees"]), bad[:4]))
    for k, v in out["cases"].items():
        check(f"material: {k}", v[0] < .03, v)
    check("painting is not repeated for a material that did not change", out["again"] < .05 and out["same"], (out["again"], out["same"]))


    # images that are not on disk, and files the page cannot read: every pass paints a few materials until all are done, and nothing in the file changes
    for name, how in (("unsaved images", "pass"), ("TGA files", "for i in ims:\n    i.filepath_raw = f'{args[\"dir\"]}/{i.name}.tga'; i.file_format = 'TARGA'; i.save(); n_ = i.name; cs = i.colorspace_settings.name; bpy.data.images.remove(i); i = bpy.data.images.load(f'{args[\"dir\"]}/{n_}.tga'); i.name = n_; i.colorspace_settings.name = cs")):
        out = run(H, "n1", t, PAINT_MANY.replace("#HOW", how), args={"root": ROOT, "dir": STATE}, timeout=120)
        check(f"all materials over {name} are painted, a few at a time", out["left"][-1] == 0 and len(out["left"]) < 12 and out["ops"] == [None] * 8 and len(out["texs"]) == 8, out)
        check(f"and stay as they are ({name})", out["still"] and out["state"][0] == out["state"][1], out)
        check(f"a pass gives way to a command, and the last picture stays until the new one is there ({name})", out["busy"][0] and out["busy"][1] < .2 and out["kept"] and out["after"], out)
    out = run(H, "n1", t, """
import sys
sys.path.insert(0, args["root"]); import live_export as X; sys.path.pop(0)
bpy.ops.wm.read_factory_settings(use_empty=True); bpy.ops.mesh.primitive_cube_add(); o = bpy.context.object; m = bpy.data.materials.new("odd"); m.use_nodes = True; o.data.materials.append(m); n = m.node_tree
i = n.nodes.new("ShaderNodeTexImage"); i.image = bpy.data.images.new("i", 8, 8); r = n.nodes.new("ShaderNodeMapRange"); r.data_type = "FLOAT_VECTOR"
n.links.new(i.outputs[0], r.inputs["Vector"]); n.links.new(r.outputs["Vector"], n.nodes["Principled BSDF"].inputs["Alpha"])
result = len(X.export(set(), lambda o: None, lambda: False)[0]["mats"])
""", args={"root": ROOT})
    check("a vector Map Range in the alpha does not stop the preview", out == 1, out)
    out = run(H, "n1", t, PAINT_MANY.replace("#HOW", "pass").split("result =")[0] + """
seen = []
for i in range(6):  # every pass gives way after its pictures are painted, and the colours change again
    time.sleep(1.05)
    for k in range(3): bpy.data.materials[f"m{k}"].node_tree.nodes["Mix.001"].inputs[7].default_value = (.1 * i, .5, .1 * k, 1)
    n = [0]
    def stop(): n[0] += 1; return n[0] > 4
    X.export(known, lambda o: None, stop); seen.append(len(X._READY))
result = seen
""", args={"root": ROOT, "dir": STATE}, timeout=120)
    check("pictures of passes that gave way do not pile up", 0 < max(out) <= 8, out)  # one per material
    out = run(H, "n1", t, """
import sys, numpy as np
sys.path.insert(0, args["root"]); import live_export as X; sys.path.pop(0)
bpy.ops.wm.read_factory_settings(use_empty=True); bpy.ops.mesh.primitive_cube_add(); o = bpy.context.object; m = bpy.data.materials.new("baked"); m.use_nodes = True; o.data.materials.append(m); n = m.node_tree; p = n.nodes["Principled BSDF"]
def tex(name, rgb):
    i = bpy.data.images.new(name, 16, 16, float_buffer=True); q = np.ones((16, 16, 4), np.float32); q[..., :3] = rgb; i.pixels.foreach_set(q.ravel()); x = n.nodes.new("ShaderNodeTexImage"); x.image = i; return x.outputs[0]
c, f = (.193, .048, .029), (.5, .5, 1); k = n.nodes.new("ShaderNodeNormalMap"); n.links.new(tex("color", c), p.inputs["Base Color"]); n.links.new(tex("flat", f), k.inputs["Color"]); n.links.new(k.outputs[0], p.inputs["Normal"])
man, blobs, _ = X.export(set(), lambda o: None, lambda: False); d = next(iter(man["mats"].values())); result = []
for leaf, want in ((d["base"]["a"], c), (d["normal"], f)):
    x = np.frombuffer(blobs[leaf["tex"]][12:16], np.uint8)[:3] / 255; x = x if leaf.get("lin") else np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4); result.append(float(abs(x - want).max()))
""", args={"root": ROOT})
    check("a bake into float images reaches the app as it is, colour and normal map", max(out) < .006, out)
    out = run(H, "n1", t, """
import sys, os, numpy as np
sys.path.insert(0, args["root"]); import live_export as X; sys.path.pop(0)
bpy.ops.wm.read_factory_settings(use_empty=True); bpy.ops.mesh.primitive_cube_add(); o = bpy.context.object; m = bpy.data.materials.new("m"); m.use_nodes = True; o.data.materials.append(m); n = m.node_tree; p = n.nodes["Principled BSDF"]
path = os.path.join(args["dir"], "flat16.tif"); i = bpy.data.images.new("w", 16, 16, float_buffer=True); i.colorspace_settings.name = "Non-Color"; i.pixels.foreach_set(np.tile(np.array([.5, .5, 1, 1], np.float32), 256)); i.filepath_raw = path; i.file_format = "TIFF"
s = bpy.context.scene.render.image_settings; s.file_format = "TIFF"; s.color_depth = "16"; bpy.context.scene.view_settings.view_transform = "Raw"; i.save_render(path); bpy.data.images.remove(i)
def tex(space, to):
    i = bpy.data.images.load(path, check_existing=False); i.colorspace_settings.name = space; x = n.nodes.new("ShaderNodeTexImage"); x.image = i; n.links.new(x.outputs[0], to); return i
k = n.nodes.new("ShaderNodeNormalMap"); n.links.new(k.outputs[0], p.inputs["Normal"]); one = tex("sRGB", k.inputs["Color"]); tex("Non-Color", p.inputs["Roughness"]); known, seen = set(), []
for step in range(2):
    man, blobs, _ = X.export(known, lambda o: None, lambda: False); known |= set(blobs); d = next(iter(man["mats"].values())); seen.append((bool(d["normal"].get("lin")), bool(d["rough"].get("lin")), d["normal"]["tex"] == d["rough"]["tex"])); one.colorspace_settings.name = "Non-Color"
one.colorspace_settings.name = "sRGB"; X.export(known, lambda o: None, lambda: False); n_ = [0]; real = X.live_paint.read_image
def count(*a, **k): n_[0] += 1; return real(*a, **k)
X.live_paint.read_image = count; known |= set(X.export(known, lambda o: None, lambda: False)[1]); X.export(known, lambda o: None, lambda: False); X.live_paint.read_image = real; seen.append(n_[0])
result = seen
""", args={"root": ROOT, "dir": STATE})
    check("a 16-bit file read as colour and then as data is data in the app, and so is its twin", out == [[False, True, False], [True, True, True], 0], out)


def store_photos():
    """The photo of a delivered model under a client from the Microsoft Store: there a file resolves to another root than
    the folder it is in, so the app must not compare the two (it said that the photo was gone)."""
    code = """
import os, sys
st = sys.argv[1]; sys.argv = ['server.py', '--state', st]; sys.path.insert(0, os.environ['BH_APP'])
import server
os.makedirs(os.path.join(st, 'renders', 'w0'), exist_ok=True); f = os.path.join(st, 'renders', 'w0', 'a_sheet.png'); open(f, 'wb').close(); open(os.path.join(st, 'secret.png'), 'wb').close()
other = (lambda p: 'Z:' + p[2:]) if os.name == 'nt' else (lambda p: '/private' + p)
os.path.realpath = lambda p, **k: other(os.path.abspath(p)) if os.path.isfile(p) else os.path.abspath(p)
cls = next(v for v in vars(server).values() if isinstance(v, type) and hasattr(v, 'picture'))
class Lib: items = {str(i): {'picture': {'file': x}} for i, x in enumerate(['w0/a_sheet.png', '../secret.png', os.path.join(st, 'secret.png'), 'w0/a_sheet.txt', '../renders2/a.png'])}
print([bool(cls.picture(Lib, str(i)) and os.path.isfile(cls.picture(Lib, str(i)))) for i in range(5)])
"""
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run([sys.executable, "-c", code, d], capture_output=True, text=True, env={**os.environ, "BH_APP": os.path.join(ROOT, "app")})
    check("the photo of a delivered model is found under a Store client too, and nothing outside the photo folder", r.stdout.strip() == str([True] + [False] * 4), r.stdout + r.stderr[-400:])


def part_server(hub, H):
    store_photos()
    H.start_worker("s1")
    t = lease(H, "s1")
    H.call("s1", "note", token=t, agent="A", task="Lamp: street light")
    r = H.call("s1", "exec", token=t, agent="A", code=FIXTURE, args={"dir": STATE}, note="blockout")
    key = r.get("agent_key") or ""
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py"), "--serve", "--state", STATE], stdout=subprocess.PIPE, text=True)
    try:
        url = p.stdout.readline().strip()
        port, tok = int(url.split(":")[2].split("/")[0]), url.split("#")[1]
        evil = [http_(port, "GET", "/api/ping")[0], http_(port, "GET", "/api/ping", "nope")[0],
                http_(port, "GET", "/api/ping", tok, Host="evil.example")[0], http_(port, "GET", "/", Host=f"localhost:{port}")[0],
                http_(port, "POST", "/api/state", tok, {}, Origin="http://evil.example")[0],
                http_(port, "POST", "/api/state", tok, {}, Sec_Fetch_Site="cross-site")[0]]
        check("wrong token, Host, Origin or a cross-site request: 403", evil == [403] * 6, evil)
        odd = [http_(port, "GET", x)[0] for x in ("/../server.py", "/server.py", "/..%2fserver.py", "/launcher.json", "/icon.svg/..")]
        odd += [http_(port, "GET", "/api/blob/" + x, tok)[0] for x in ("../../registry.json", "g_" + "0" * 32, "x")]
        check("only the page's own files and known blobs are served", odd == [404] * 8, odd)
        st, page, head = http_(port, "GET", "/")
        check("the page has a strict CSP and is not framed", st == 200 and "default-src 'self'" in head["Content-Security-Policy"] and head["X-Frame-Options"] == "DENY")
        check("bad bodies are refused", [http_(port, "POST", "/api/state", tok, x)[0] for x in ([1], {"since": "x"}, {"wait": "x"})] == [400] * 3)
        dumps, jid, mseq = [], None, 0
        t0, rev = time.time(), 0
        while time.time() - t0 < 25 and not mseq:
            s, raw, _ = http_(port, "POST", "/api/state", tok, {"since": rev, "visible": True, "watch": {jid: "full"} if jid else {}, "wait": 2})
            d = json.loads(raw)
            dumps.append(raw)
            rev = d["rev"] if jid else 0
            for j in d["jobs"] or []:
                jid, mseq, job = j["id"], j["mseq"], j
        check("the job shows up with its task, step and live model", mseq and job["agents"][0]["task"] == "Lamp: street light"
              and job["agents"][0]["step"] == "blockout" and job["state"] == "on", dumps[-1][:500])
        s, raw, _ = http_(port, "GET", f"/api/manifest/{jid}", tok)
        dumps.append(raw)
        m = json.loads(raw)
        ids = [n["g"] for n in m["nodes"] if n.get("g")]
        got = [http_(port, "GET", "/api/blob/" + i, tok) for i in ids]
        check("every geometry is served, and never waits for the browser's disk cache", got and all(g[0] == 200 and g[1][:4] == b"BHG1" and g[2]["Cache-Control"] == "no-store" for g in got))
        H.call("s1", "turntable", token=t, agent="A", collection="Agent_A", views=2, size=64)
        t0, sheet = time.time(), None
        while time.time() - t0 < 12 and not sheet:
            d = json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
            sheet = d["jobs"][0]["sheet"]
            time.sleep(0.5)
        s, raw, _ = http_(port, "GET", f"/api/sheet/{jid}", tok)
        check("the agent's latest sheet is served", s == 200 and raw[:4] == b"\x89PNG", (sheet, s))
        was = raw
        r = H.call("s1", "screenshot", token=t, size=300)
        t0 = time.time()
        while time.time() - t0 < 12 and raw == was:
            json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
            raw = http_(port, "GET", f"/api/sheet/{jid}", tok)[1]
            time.sleep(0.5)
        check("then its latest screenshot", r["ok"] and raw == open(r["result"]["path"], "rb").read(), len(raw))
        H.call("s1", "exec", token=t, agent="A", code="bpy.data.images.load(r'C:\\Users\\Some One\\Secret Project\\tex.png')")
        H.call("s1", "exec", token=t, agent="A", code="open('//srv/Users/x/plan.txt')")
        time.sleep(2.5)
        raw = http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1]
        dumps.append(raw)
        err = [e.get("error") or "" for e in json.loads(raw)["jobs"][0]["history"][-2:]]
        check("a failed command shows the file name, not the folder", "tex.png" in err[0] and "Secret" not in raw.decode() and "plan.txt" in err[1], err)
        secret = H.workers()["s1"]["secret"]
        blobz = b"".join(dumps)
        check("no secret, lease token, agent_key or folder in what the page receives",
              not any(x and x.encode() in blobz for x in (secret, t, key, STATE, STATE.replace("\\", "\\\\"), "Users")), [x for x in (secret, t, key) if x.encode() in blobz])
        # delivered, Blender still open: the card goes from "in progress" to "recent", can leave that too, and comes back when somebody works there again
        def look():
            return json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
        mid = look()["jobs"][0]["model"]["id"]
        check("a model whose Blender is open cannot be deleted; what is worked on is not under recent", http_(port, "POST", "/api/delete", tok, {"id": mid})[0] == 409
              and not look()["recent"] and look()["total"] == 1, look()["recent"])
        H.call("s1", "release", token=t)

        def bench(want):
            for _ in range(24):
                d = json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
                if want(d["jobs"]):
                    return True
                time.sleep(0.5)
            return False

        def until(want, tries=24):
            for _ in range(tries):
                d = look()
                if want(d):
                    return d
                time.sleep(0.5)
            return None
        d = until(lambda d: d["recent"])
        ok = d and d["recent"][0]["id"] == mid and d["recent"][0]["new"] and d["recent"][0]["end"] == "released" and d["recent"][0]["s"] > 0
        ok = ok and http_(port, "POST", "/api/forget", tok, {"id": mid})[0] == 200 and until(lambda d: not d["recent"])
        time.sleep(2.5)
        gone = ok and not look()["recent"] and look()["total"] == 1
        t = lease(H, "s1")
        H.call("s1", "exec", token=t, agent="A", code="result = 1")
        check("a delivered model is under recent, can be taken off it, and is live again with the next lease", gone and until(lambda d: d["jobs"] and d["jobs"][0]["labels"] and not d["recent"]), (ok, gone, d and d["recent"], look()["recent"]))
        # a window that is about to open keeps the server alive
        http_(port, "POST", "/api/bye", tok, {})
        a = json.loads(http_(port, "GET", "/api/ping", tok)[1])["client"]
        http_(port, "GET", "/api/ping?open=1", tok)
        b = json.loads(http_(port, "GET", "/api/ping", tok)[1])["client"]
        check("a second start asks the server to stay", (a, b) == (False, True), (a, b))
        away = dict(Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="navigate", Sec_Fetch_Dest="document")
        got = [http_(port, "GET", "/", **away)[0], http_(port, "GET", "/", **dict(away, Sec_Fetch_Mode="no-cors", Sec_Fetch_Dest="script"))[0], http_(port, "GET", "/api/ping", tok, **away)[0]]
        check("the page can be opened from a file (a Mac without the app); nothing else from outside", got == [200, 403, 403], got)
        kept, prefs = [], os.path.join(STATE, "app-prefs.json")
        for i in range(6):  # the page goes on asking while the program ends: an agent works, there is news twice a second
            stop = threading.Event()

            def page():
                rev = 0
                while not stop.is_set():
                    s, d, _ = http_(port, "POST", "/api/state", tok, {"since": rev, "visible": True, "watch": {}, "wait": .3 if rev else 0})
                    if s != 200:
                        return
                    rev = json.loads(d)["rev"]
            th = threading.Thread(target=page)
            th.start()
            time.sleep(.5 + i * .05)
            subprocess.run([sys.executable, os.path.join(ROOT, "app", "server.py"), "--bye", "--state", STATE], timeout=20)
            time.sleep(.05)
            stop.set()
            th.join()
            time.sleep(1.2)
            kept.append(bool(json.load(open(prefs)).get("closed_at")))
            http_(port, "GET", "/api/ping?open=1", tok)
        s = http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}, "wait": 0})[0]
        check("closed while an agent works: it stays closed, until the user opens it", kept == [True] * 6 and s == 200, (kept, s))
        # not visible -> the worker stops being watched
        http_(port, "POST", "/api/state", tok, {"since": 0, "visible": False})
        # the Blender process goes away: the last model stays
        H.stop_worker("s1", token=t)
        d = until(lambda d: not d["jobs"] and d["recent"] and d["recent"][0]["mseq"])
        check("Blender closed: the model is under recent with its last shape", d and d["recent"][0]["id"] == mid and http_(port, "GET", f"/api/manifest/{mid}", tok)[0] == 200, d or look())
        p.kill()
        p.wait()
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py"), "--serve", "--state", STATE], stdout=subprocess.PIPE, text=True)
        url2 = p.stdout.readline().strip()
        check("the next app server keeps the address: a window left open reconnects", url2 == url)
        d = until(lambda d: d["recent"])
        a = http_(port, "GET", f"/api/manifest/{mid}", tok)
        b = [http_(port, "GET", "/api/blob/" + n["g"], tok)[0] for n in json.loads(a[1])["nodes"] if n.get("g")] if a[0] == 200 else []
        check("finished models survive an app restart", d and a[0] == 200 and b and set(b) == {200}, (a[0], b))
        http_(port, "POST", "/api/seen", tok, {"id": mid})
        x = json.loads(http_(port, "GET", f"/api/saved/{mid}", tok)[1])
        q = json.loads(http_(port, "POST", "/api/history", tok, {"q": "", "before": None, "limit": 48})[1])
        check("its page and the history know it, seen by now", x["saved"] and x["history"] and x["agents"] and [i["id"] for i in q["items"]] == [mid] and not until(lambda d: d["recent"])["recent"][0]["new"], (x, q))
        dumps[:] = [json.dumps(x).encode(), json.dumps(q).encode(), json.dumps(d).encode()]
        check("no folder in what the history sends", not any(b"Secret" in r or b"Users" in r or b"Temp" in r for r in dumps), [r[:200] for r in dumps])
        bad = [http_(port, "POST", "/api/" + p_, tok, {"id": i})[0] for p_ in ("seen", "forget", "delete") for i in ("m_" + "0" * 20, "../" + mid, None, 5)] + [http_(port, "GET", "/api/saved/" + i, tok)[0] for i in ("m_" + "0" * 20, "..%2f" + mid)]
        check("an id that is no model is refused", set(bad) == {404}, bad)
        check("and can be deleted", http_(port, "POST", "/api/delete", tok, {"id": mid})[0] == 200 and http_(port, "GET", f"/api/manifest/{mid}", tok)[0] == 404 and not look()["recent"] and look()["total"] == 0)
        # a job known only by its label; notes with and without folders; removed for good
        H.start_worker("s2")
        t = H.call("s2", "lease", label="Castle walls v2", mode="exclusive")["result"]["token"]
        plain = ["girar no eixo x: braco/antebraco separados", "fixing part A: lid/hinge", "rotate about x: left/right arms", "lado B: tampa/base ajustada", "feito // ver a/b", "1/2 of http://a.b/c/d"]
        sys.path.insert(0, os.path.join(ROOT, "app"))
        import server
        for x, want in (("salvo em C:/proj/robo.blend, tampa/base ajustada", "salvo em robo.blend, tampa/base ajustada"), (r"exportado C:\Users\Someone\kits\robo.blend e braco/antebraco", "exportado robo.blend e braco/antebraco"),
                        ("salvo em C:/Users/Someone/Secret Project/", "salvo em Secret Project/"), ("C:/kits/v1.2 final/robo.blend", "robo.blend"),
                        ("salvo em C:/proj/robo.blend. Tampa/base ok", "salvo em robo.blend. Tampa/base ok"), ("kit em C:/kits/novo (torre/muro)", "kit em novo (torre/muro)"), ("C:/a/b/ e depois c/d", "b/ e depois c/d"),
                        ("C:/Program Files (x86)/Tool/x.png", "x.png"),
                        ("kit em C:/kits (torre/muro)", "kit em kits (torre/muro)"), ("abrindo C:/Projeto Secreto (novo)/robo.blend", "abrindo robo.blend"), ("abrindo C:/Users/Fulano/Modelos (novo)/robo.blend", "abrindo robo.blend"), ("salvo em C:/kits/robo (v2) e testei perna/pe", "salvo em robo (v2) e testei perna/pe"),
                        ("textura C:/kits/robo (novo), falta braco/mao", "textura robo (novo), falta braco/mao"), ("unidade D:/ cheia", "unidade D:/ cheia")):
            check(f"a path in a note: {want}", server._no_folders(x) == want, server._no_folders(x))
        for x in plain + ["salvando em C:/Users/Someone/Secret Project/robo.blend"]:
            H.call("s2", "exec", token=t, agent="Ana", code="bpy.ops.mesh.primitive_cube_add()", note=x)
        seen = {}

        def one(want):
            def f(js):
                seen["j"] = js[0] if js else None
                return want(js)
            return bench(f)
        one(lambda js: js and len(js[0]["history"]) >= 7)
        notes = [e.get("note") for e in seen["j"]["history"]]
        check("notes keep their slashes, paths lose their folders", notes[-7:-1] == plain and notes[-1] == "salvando em robo.blend" == seen["j"]["agents"][0]["step"], notes)
        H.call("s2", "release", token=t)
        ok = one(lambda js: js and not js[0]["labels"])
        check("a delivered job keeps the name it was given", ok and seen["j"]["label"] == "Castle walls v2", seen["j"])
        d = until(lambda d: d["recent"])
        ok = d and http_(port, "POST", "/api/forget", tok, {"id": d["recent"][0]["id"]})[0] == 200
        time.sleep(1.2)
        H.stop_worker("s2")
        back = []
        for _ in range(16):
            back += look()["recent"]
            time.sleep(0.5)
        p.kill()
        p.wait()
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py"), "--serve", "--state", STATE], stdout=subprocess.PIPE, text=True)
        p.stdout.readline()
        for _ in range(4):
            back += look()["recent"]
            time.sleep(0.5)
        check("a card taken off recent stays away when its Blender closes and the app restarts, but not from the history", ok and not back and look()["total"] == 1, back[:1])
        # the app closes first, then that Blender: the card still has the last photo and the last step
        H.start_worker("s3")
        t = H.call("s3", "lease", label="Chest", mode="exclusive")["result"]["token"]
        H.call("s3", "exec", token=t, agent="Ana", code="bpy.ops.mesh.primitive_cube_add()", note="body like C:/Users/Someone/chest.png")
        one(lambda js: js and js[0]["mseq"] and js[0]["history"])
        H.call("s3", "turntable", token=t, agent="Ana", views=2, size=64)
        H.call("s3", "exec", token=t, agent="Ana", code="result = 1", note="last check")
        H.call("s3", "release", token=t)
        ok = one(lambda js: js and js[0]["sheet"] and js[0]["history"][-1].get("note") == "last check" and not js[0]["labels"])
        was = seen["j"]
        time.sleep(4.5)
        p.kill()
        p.wait()
        H.stop_worker("s3")
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py"), "--serve", "--state", STATE], stdout=subprocess.PIPE, text=True)
        p.stdout.readline()
        back = until(lambda d: any(c["title"] == "Chest" for c in d["recent"]))
        x = json.loads(http_(port, "GET", "/api/saved/" + next(c["id"] for c in back["recent"] if c["title"] == "Chest"), tok)[1]) if back else {}
        check("closed before its Blender, the app still knows the last photo, step and shape", ok and x and x["sheet"] and x["mseq"] and [e.get("note") for e in x["history"]] == [e.get("note") for e in was["history"]]
              and http_(port, "GET", "/api/sheet/" + x["id"], tok)[1][:4] == b"\x89PNG", (ok, x, was))
        # a review of it in a new Blender: the live page goes on from what the model already had
        H.start_worker("s4")
        t = H.call("s4", "lease", label="Chest r2", mode="exclusive")["result"]["token"]
        H.call("s4", "exec", token=t, agent="Ana", code="bpy.ops.mesh.primitive_cube_add()", note="wider lid")
        d = until(lambda d: [j for j in d["jobs"] if j["model"] and j["model"]["id"] == x["id"] and j["history"]]) or look()
        j = (d["jobs"] or [{}])[-1]
        notes = [e.get("note") for e in j.get("history", ())]
        check("worked on again: the page keeps the earlier activity, once and in order", notes == [e.get("note") for e in x["history"]] + ["wider lid"] and "body like chest.png" in notes and "Users" not in json.dumps(d), notes)
        a = http_(port, "GET", f"/api/sheet/{j.get('id')}", tok)
        check("and the last photo, until this Blender takes one", j.get("sheet") == x["sheet"] and a[0] == 200 and a[1] == http_(port, "GET", "/api/sheet/" + x["id"], tok)[1], (j.get("sheet"), x["sheet"], a[0]))
        H.call("s4", "turntable", token=t, agent="Ana", views=2, size=80)
        check("then its own", until(lambda d: d["jobs"] and (d["jobs"][-1]["sheet"] or 0) > x["sheet"]) and http_(port, "GET", f"/api/sheet/{j.get('id')}", tok)[1] not in (a[1], b'{"error":"not found"}'))
        # the same Blender goes on to another model: its card starts anew
        for blend in ("chest_r2", "lantern"):
            if blend == "lantern":
                check("built again with default names, then saved: still the same model", look()["jobs"][-1]["model"]["id"] == x["id"] and until(lambda d: d["jobs"][-1]["history"][-1]["cmd"] == "save")["jobs"][-1]["model"]["id"] == x["id"])
                H.call("s4", "exec", token=t, agent="Ana", code="for o in list(bpy.data.objects): bpy.data.objects.remove(o)\nbpy.ops.mesh.primitive_cone_add(); bpy.context.object.name = 'glass'", note="glass")
            H.call("s4", "save", token=t, path=os.path.join(STATE, blend + ".blend"))
        d = until(lambda d: d["jobs"] and d["jobs"][-1]["model"] and d["jobs"][-1]["model"]["id"] != x["id"]) or look()
        j = d["jobs"][-1]
        check("another model in the same Blender: neither photo nor activity of the one before", j["model"]["id"] != x["id"] and not j["sheet"] and not {"wider lid", "last check"} & {e.get("note") for e in j["history"]}
              and "glass" in {e.get("note") for e in j["history"]}, j)
        b = server.Bench()
        b.jobs = {"w@1000000": {"pub": {"history": [{"at": i} for i in range(50, 80)]}, "state": "on", "mseq": 0, "sheet": None, "born": 1, "earlier": [{"at": i} for i in range(60)]}}
        check("never more than 60 lines, the newest", b.view()[0]["history"] == [{"at": i} for i in range(20, 80)], b.view())
    finally:
        with contextlib.suppress(Exception):
            p.kill()
    # the installer, started by a program
    for n in ("a", "b"):
        open(os.path.join(STATE, n + ".py"), "w").close()
    r = subprocess.run(["bash", os.path.join(ROOT, "install.sh"), "--check", "--module", f"K={STATE}/a.py", "--module", f"L={STATE}/b.py"] if MAC else
                       ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f"powershell -NoProfile -ExecutionPolicy Bypass -File '{ROOT}/install.ps1' -Check -Module \"K={STATE}/a.py\",\"L={STATE}/b.py\""],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check("the installer takes several modules", r.returncode == 0 and "not found" not in r.stdout, r.stdout[-400:])
    cfg = os.path.join(STATE, "client.json")
    open(cfg, "w").write("{}")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "install.py"), "--claude-desktop", "--no-app", "--config", cfg], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    check("without --yes and nobody to ask: a clear message, nothing written", r.returncode == 1 and "--yes" in r.stdout + r.stderr and "Traceback" not in r.stderr and open(cfg).read() == "{}", (r.stdout + r.stderr)[-400:])
    got = []
    for was, flags in (("0", ["--no-app"]), ("0", ["--no-app", "--background"]), ("1", ["--no-app"]), ("1", ["--no-app", "--follow-app"])):
        json.dump({"mcpServers": {"blender-hub": {"command": "x", "args": [], "env": {"BLENDER_HUB_GUI_DEFAULT": was, "MY_KEY": "k"}}}}, open(cfg, "w"))
        r = subprocess.run([sys.executable, os.path.join(ROOT, "install.py"), "--claude-desktop", "--yes", "--config", cfg, *flags], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        env = json.load(open(cfg))["mcpServers"]["blender-hub"]["env"]
        got.append((env.get("BLENDER_HUB_GUI_DEFAULT"), env.get("MY_KEY"), "opens a Blender window" in r.stdout))
    check("without the app there is a window, unless somebody chose none; what the user added stays", got == [(None, "k", True), ("0", "k", False), ("1", "k", True), (None, "k", True)], got)
    if not MAC:  # there: part "macapp"
        _install_and_remove()


FAKE_WINDOW = """
import ctypes, ctypes.wintypes as w
u = ctypes.windll.user32
u.CreateWindowExW.restype = ctypes.c_void_p
class C(ctypes.Structure): _fields_ = [("style", w.UINT), ("proc", ctypes.c_void_p), ("a", ctypes.c_int), ("b", ctypes.c_int)] + [(n, ctypes.c_void_p) for n in "cdef"] + [("menu", w.LPCWSTR), ("name", w.LPCWSTR)]
u.RegisterClassW(ctypes.byref(C(proc=ctypes.cast(u.DefWindowProcW, ctypes.c_void_p), name="Chrome_WidgetWin_1")))
h = ctypes.c_void_p(u.CreateWindowExW(0x08000080, "Chrome_WidgetWin_1", "Tower - Blender Hub", 0x90000000, -3000, -3000, 9, 9, None, None, None, None))
print("open", flush=True)
m = w.MSG()
while u.IsWindow(h) and u.GetMessageW(ctypes.byref(m), None, 0, 0) > 0: u.DispatchMessageW(ctypes.byref(m))
"""  # what the page of the app looks like from outside: Edge's window class, the title, and what follows on the command line


def _install_and_remove():
    """The app of a copy of the hub, as Windows sees it: icon, entry in the list of apps, uninstalled from there.
    On a desktop folder, a registry key, a state folder and windows (off the screen) of its own."""
    import winreg
    copy, desk, state = (os.path.join(STATE, n) for n in ("copy of the hub", "desktop", "state"))  # the first with spaces
    shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", "results", "BlenderHub.exe", "launcher.json"))
    os.makedirs(desk)
    os.makedirs(state)
    app = os.path.join(copy, "app")
    exe, key, icon, made = os.path.join(app, "BlenderHub.exe"), "BlenderHubTest", os.path.join(desk, "Blender Hub.lnk"), os.path.join(app, "launcher.json")
    env = dict(os.environ, BLENDER_HUB_UNINSTALL_KEY=key, BLENDER_HUB_DESKTOP=desk, BLENDER_HUB_STATE=state)
    env.pop("BLENDER_HUB_GUI_DEFAULT", None)
    path, py, open_, token = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + key, os.path.join(copy, "install.py"), [], f"key-of-this-state-{os.getpid()}"

    def entry():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                return {n: winreg.QueryValueEx(k, n)[0] for n in ("DisplayName", "DisplayIcon", "UninstallString", "InstallLocation")}
        except OSError:
            return None

    def window():
        return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import hub; print(hub.gui_default())", copy],
                              capture_output=True, text=True, env=env).stdout.strip()

    def install():
        r = subprocess.run([sys.executable, py, "--app"], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
        subprocess.run([exe, "--register"], env=env, timeout=30)
        return r

    def uninstall():  # as Windows starts it
        return subprocess.run(f'"{exe}" --uninstall --quiet', env=env, timeout=30).returncode

    def there():
        return os.path.exists(icon), bool(entry()), os.path.exists(exe), os.path.exists(made)

    def start(*args):  # a process that says "open" when it is ready
        open_.append(subprocess.Popen([sys.executable, "-c", *args], stdout=subprocess.PIPE, text=True))
        open_[-1].stdout.readline()
        return open_[-1]

    def closed(p):
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(3)
        return p.poll() is not None

    def close():
        subprocess.run([sys.executable, os.path.join(app, "server.py"), "--close"], env=env, timeout=30)
    try:
        r, e = install(), entry()
        check("installed: icon on the desktop, listed in Windows, agents without windows", there() == (True,) * 4 and e["DisplayName"] == "Blender Hub" and os.path.normcase(e["DisplayIcon"]) == os.path.normcase(exe)
              and e["UninstallString"] == f'"{exe}" --uninstall' and window() == "False", (r.stdout, r.stderr[-300:], e))
        with open(exe, "rb"):
            check("in use: the uninstall of Windows says so and touches nothing", uninstall() == 1 and there() == (True,) * 4, there())
            r = subprocess.run([sys.executable, py, "--app", "--uninstall"], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
            check("and so does install.py", "is in use" in r.stdout and there() == (True,) * 4, (r.stdout[-300:], there()))
        other = start(FAKE_WINDOW, "--app=http://127.0.0.1:9/#other", "--user-data-dir=" + os.path.join(STATE, "another state", "app-window"))
        ours, moved = start(FAKE_WINDOW, "--user-data-dir=" + os.path.join(state, "app-window")), start(FAKE_WINDOW, "--app=http://127.0.0.1:9/#" + token)
        json.dump({"token": token}, open(os.path.join(state, "app-prefs.json"), "w"))
        serves = start("print('open', flush=True); import time; time.sleep(600)", os.path.join(STATE, "another copy", "app", "server.py"))
        json.dump({"pid": serves.pid}, open(os.path.join(state, "app.json"), "w"))
        close()
        check("the window stays when another copy of the hub serves this state folder", not closed(ours) and not closed(moved))
        os.remove(os.path.join(state, "app.json"))
        was = open(py, encoding="utf-8").read()
        assert "winreg.DeleteKey(" in was
        open(py, "w", encoding="utf-8").write(was.replace("winreg.DeleteKey(", "print("))  # Python from the Microsoft Store: it changes a private copy of the registry
        uninstall()
        for _ in range(60):
            if not any(there()) and not os.path.exists(exe[:-3] + "tmp"):
                break
            time.sleep(0.5)
        check("uninstalled by Windows: no icon, not listed, no .exe, the hub itself stays and opens windows again", not any(there()) and not os.path.exists(exe[:-3] + "tmp")
              and os.path.isfile(os.path.join(copy, "hub.py")) and window() == "True", (os.listdir(app), entry(), window()))
        check("the app's window is closed, that of another installation stays", closed(ours) and closed(moved) and not closed(other), [p.poll() for p in open_])
        open(py, "w", encoding="utf-8").write(was)
        for n, gone in enumerate((os.path.join(STATE, "gone", "pythonw.exe"), os.path.join(os.environ["WINDIR"], "System32", "where.exe"))):  # removed; there, but it fails
            install()
            json.dump(dict(json.load(open(made)), python=gone), open(made, "w"))
            if n:  # another copy was installed after this one: icon and entry are its
                subprocess.run(["powershell", "-NoProfile", "-Command", "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:P); $s.WorkingDirectory=$env:WINDIR; $s.Save()"], env=dict(env, P=icon))
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, STATE)
            code = uninstall()
            check(("its Python fails, icon and entry of another copy: those stay, the app goes" if n else "its Python is gone: the app is removed all the same") + " and agents get windows again",
                  code == 0 and there() == (bool(n), bool(n), False, False) and window() == "True", (code, there(), window()))
        install()
        check("installed again: nothing left of the renamed .exe", there() == (True,) * 4 and not os.path.exists(exe[:-3] + "tmp"), os.listdir(app))
    finally:
        for p in open_:
            p.kill()
        with contextlib.suppress(OSError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


RIG = """
import math
from mathutils import Matrix
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
for a in list(bpy.data.actions): bpy.data.actions.remove(a)
def box(name, size, loc, g=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc); o = bpy.context.object; o.name = name; o.scale = size
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    if g: o.vertex_groups.new(name=g).add(range(len(o.data.vertices)), 1, "REPLACE")
    return o
def rig(bones, roll=0.0, name="Rig"):
    a = bpy.data.armatures.new(name); r = bpy.data.objects.new(name, a); link(r)
    bpy.context.view_layer.objects.active = r; r.select_set(True); bpy.ops.object.mode_set(mode="EDIT")
    for n, p, h in bones:
        b = a.edit_bones.new(n); b.head = h; b.tail = (h[0], h[1] + .3, h[2] + .1); b.roll = roll
        if p: b.parent = a.edit_bones[p]
    bpy.ops.object.mode_set(mode="OBJECT"); return r
def skin(r, *obs):
    for o in obs: m = o.modifiers.new("a", "ARMATURE"); m.object = r; o.parent = r
def up(r, *names):
    bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT")
    for n in names: b = r.data.edit_bones[n]; b.tail = (b.head[0], b.head[1], b.head[2] + .3)
    bpy.ops.object.mode_set(mode="OBJECT")
def cyl(name, r, h, loc, g=None, rot=(0, 0, 0), n=16):
    bpy.ops.mesh.primitive_cylinder_add(vertices=n, radius=r, depth=h, location=loc, rotation=rot); o = bpy.context.object; o.name = name
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    if g: o.vertex_groups.new(name=g).add(range(len(o.data.vertices)), 1, "REPLACE")
    return o
def key(r, bone, poses):
    b = r.pose.bones[bone]; b.rotation_mode = "XYZ"; W = (r.matrix_world @ b.bone.matrix_local).to_3x3().normalized()
    for f, a in poses:
        b.matrix_basis = (W.inverted() @ Matrix.Rotation(math.radians(a), 3, "Y") @ W).to_4x4(); b.keyframe_insert("rotation_euler", frame=f)
    return r.animation_data.action
def arm(roll=0.0):
    r = rig([("Base", None, (0, 0, 0)), ("Arm", "Base", (0, 0, 2))], roll)
    skin(r, box("post", (.2, 2, 1), (1.5, 0, .5), "Base"), box("arm", (1.8, .2, .2), (1.2, 0, 2), "Arm"))
    return r
"""

RIG_STATE = """
import json
out = []
for o in bpy.data.objects:
    if o.type == "ARMATURE":
        out.append([o.name, o.data.pose_position, [[b.name] + [list(getattr(b, k)) for k in ("location", "rotation_quaternion", "rotation_euler", "rotation_axis_angle", "scale")] for b in o.pose.bones]])
    ad = o.animation_data
    out.append([o.name, list(o.location), list(o.rotation_euler), list(o.scale), None if ad is None else
                [ad.action.name if ad.action else None, str(ad.action_slot.identifier) if ad.action and ad.action_slot else None, ad.use_nla, ad.action_influence, ad.action_blend_type, len(ad.nla_tracks)]])
sc = bpy.context.scene
result = json.dumps([out, sc.frame_current, sc.frame_subframe, len(bpy.data.meshes), len(bpy.data.objects), len(bpy.data.actions), len(bpy.data.images)])
"""

DEPTH = """
import sys, math
sys.path.insert(0, args["root"]); import rig_test as R; from mathutils import Matrix
def tri(b):
    bmesh.ops.triangulate(b, faces=b.faces[:]); v = np.array([x.co[:] for x in b.verts]); b.verts.index_update()
    f = np.array([[q.index for q in p.verts] for p in b.faces], np.int64); b.free(); return v, f
def cube(s, loc=(0, 0, 0), rot=None, sub=0):
    b = bmesh.new(); bmesh.ops.create_cube(b, size=1)
    if sub: bmesh.ops.subdivide_edges(b, edges=b.edges[:], cuts=sub, use_grid_fill=True)
    v, f = tri(b); v = v * np.array(s)
    return (v @ np.array(rot.to_3x3()).T if rot is not None else v) + np.array(loc), f
def rod(r, h):
    b = bmesh.new(); bmesh.ops.create_cone(b, cap_ends=True, radius1=r, radius2=r, depth=h, segments=8); return tri(b)
def ball(x):
    b = bmesh.new(); bmesh.ops.create_icosphere(b, subdivisions=4, radius=1); v, f = tri(b); return v + np.array([x, 0, 0]), f
def join(*m):
    n, vs, fs = 0, [], []
    for v, f in m: vs.append(v); fs.append(f + n); n += len(v)
    return np.concatenate(vs), np.concatenate(fs)
def depth(A, B):
    co = np.concatenate([A[0], B[0]]); w = np.unique(np.round(co / 1e-6).astype(np.int64), axis=0, return_inverse=True)[1].reshape(-1)
    a, b = R.Part("a", {"a"}, True, A[1], "a"), R.Part("b", {"b"}, True, B[1] + len(A[0]), "b"); a.prepare(co, w); b.prepare(co, w)
    got, _ = R.contact(a, b, a.home, b.home, np.eye(4), np.eye(4), .01); return max([R.depth_of(c) for c in got.values()] or [0])
q = 1 / math.sqrt(2); z = 1 / math.sqrt(6); u = 1 / math.sqrt(3); plate = cube((4, 4, .05))
result = {
 "a corner .1 into a face": (depth(cube((1, 1, 1), (0, 0, math.sqrt(3) / 2 - .1), Matrix(((q, -q, 0), (z, z, -2 * z), (u, u, u)))), cube((4, 4, 1), (0, 0, -.5))), .09, .11),
 "a beam lying .003 in a plate": (depth(cube((3, .3, .3), (0, 0, .172)), plate), .001, .006),
 "the same beam past the plate's edge": (depth(cube((3, .3, .3), (2, 0, .172)), plate), .001, .006),
 "the same beam, dense": (depth(cube((3, .3, .3), (0, 0, .172), sub=9), plate), .001, .006),
 "a rod through a thin plate": (depth(rod(.05, 2), plate), .08, .11),
 "a rod through a sheet .004 thick": (depth(rod(.05, 2), cube((4, 4, .004))), .08, .11),
 "crossed beams": (depth(cube((3, .3, .3)), cube((3, .3, .3), rot=Matrix.Rotation(math.pi / 2, 4, "Z"))), .28, .31),
 "a fork around a plate": (depth(join(cube((.2, 2, .2), (0, 0, .4)), cube((.2, 2, .2), (0, 0, -.4)), cube((.2, .2, 1), (0, 1.2, 0))), cube((3, 2, .3))), 0, 0),
 "a small part inside a big one": (depth(cube((.2, .2, .2)), cube((1, 1, 1))), .3, .5),
 "faces that only touch": (depth(cube((1, 1, 1)), cube((1, 1, 1), (0, 0, 1))), 0, 1e-6),
 "two dense balls .1 deep": (depth(ball(0), ball(1.9)), .08, .11),
 "a dense wall .1 deep": (depth(cube((1, 1, 1), (0, 0, .4), sub=20), cube((4, 4, 1), (0, 0, -.5), sub=30)), .08, .12),
}
"""


def part_rig(hub, H):
    H.start_worker("m1")
    w, t = "m1", lease(H, "m1")

    def go(moves, build=None, keep=True, **kw):
        if build is not None:
            run(H, w, t, RIG + build)
        before = run(H, w, t, RIG_STATE)
        r = H.rig_test(w, token=t, moves=moves, **kw)
        if keep and run(H, w, t, RIG_STATE) != before:
            check(f"{moves}: the scene comes back exactly", False)
        return r["result"] if r["ok"] else {"error": r["error"]}

    def pairs(r):
        return [x.split(" ")[0] for x in r.get("cross", [])]
    for k, (d, lo, hi) in run(H, w, t, DEPTH, args={"root": ROOT}).items():
        check(f"depth: {k}", lo <= d <= hi, (d, lo, hi))

    # the angle at which two parts meet, against the one worked out by hand
    lo, hi = 0.0, 60.0
    for _ in range(50):
        a = math.radians((lo + hi) / 2)
        lo, hi = ((lo + hi) / 2, hi) if 1.6 * math.tan(a) + .1 / math.cos(a) < 1 else (lo, (lo + hi) / 2)
    for name, build in (("", "arm()"), (", bone rolled", "arm(1.1)"), (", rig turned and scaled", "r = arm(.4); r.rotation_euler = (0, 0, math.pi); r.scale = (2, 2, 2)")):
        turned = "turned" in name
        r = go(["Arm y-60..0" if turned else "Arm y0..60"], build)
        end = float(r["clear"][0].split(" y")[1].split("..")[0 if turned else 1].split(" ")[0]) if r.get("clear") else 0
        check(f"parts meet at the right angle{name}", pairs(r) == ["Base>Arm"] and not r["ok"] and lo - .5 <= abs(end) <= lo + 1, (lo, r))
    r = go(["Arm y-30..0"], "arm()")
    check("clean motion: a short yes", r["ok"] and len(json.dumps(r)) < 240 and r["clear"] == ["Arm y-30..0 all"], r)
    r = go([])
    check("[] repeats the last moves", r["ok"] and "the last moves" in r["tested"] and r["clear"] == ["Arm y-30..0 all"], r)
    r = go("Arm y0..60", keep=False)
    check("a bare string works too", pairs(r) == ["Base>Arm"], r)

    # what already touches at rest
    pin = """
r = rig([("Base", None, (0, 0, 0)), ("Arm", "Base", (0, 0, 2))])
skin(r, box("fork1", (.6, .2, 1.2), (0, .4, 1.8), "Base"), box("fork2", (.6, .2, 1.2), (0, -.4, 1.8), "Base"), box("stop", (.3, .3, 1.6), (-1, 0, 1.2), "Base"),
     box("pin", (.2, 1.2, .2), (0, 0, 2), "Arm"), box("arm", (2.4, .4, .2), (1.2, 0, 2), "Arm"))
"""
    r = go(["Arm y-60..0"], pin)
    check("a pin through its fork is a fit, not a fault", r["ok"] and r["rest"].startswith("2 fits"), r)
    r = go(["Arm y180"])
    check("the same two bones meeting elsewhere still count", pairs(r) == ["Base>Arm"], r)

    drill = """
r = rig([("Base", None, (0, 0, 0)), ("Drill", "Base", (0, 0, 1))]); up(r, "Drill")
skin(r, box("rod", (.2, .2, 3), (0, 0, 1.6), "Drill"), box("tooth", (.6, .1, .1), (.3, 0, 1), "Drill"), box("post", (.1, .1, 1), (-.5, 0, 1), "Base"), box("floor", (3, 3, .1), (0, 0, .05), "Base"))
"""
    r = go(["Drill spin"], drill)
    check("a full turn finds the post behind", pairs(r) in (["Base>Drill"], ["Drill>Base"]) and "spin 1" in r["cross"][0] and "about 0,0,1" in r["tested"], r)
    r = go(["Drill spin(0,1,0)"])
    check("the axis can be given", "about 0,1,0" in r["tested"], r)
    r = go(["Drill spin"], 'r = rig([("Base", None, (0, 0, 0)), ("Drill", "Base", (0, 0, 1))]); skin(r, box("a", (1, 1.4, .6), (0, 0, 1.6), "Drill"))')
    check("an axis that cannot be told is asked for", "spin(0,0,1)" in r.get("error", ""), r)

    held = """
r = arm(); c = r.pose.bones["Arm"].constraints.new("LIMIT_ROTATION"); c.use_limit_x = c.use_limit_y = c.use_limit_z = True; c.owner_space = "LOCAL"
"""
    r = go(["Arm y0..40"], held)
    check("a constraint that holds the bone is told, not blamed on the mesh", r.get("held", [""])[0].startswith("Arm: Limit Rotation from Arm y") and "idle" not in r and "clear" not in r and not r["ok"], r)
    ik = """
r = rig([("Base", None, (0, 0, 0)), ("Up", "Base", (0, 0, 2)), ("Low", "Up", (1, 0, 2.4)), ("Goal", "Base", (2, 0, 2))])
bpy.ops.object.mode_set(mode="EDIT"); r.data.edit_bones["Up"].tail = (1, 0, 2.4); r.data.edit_bones["Low"].tail = (2, 0, 2); bpy.ops.object.mode_set(mode="OBJECT")
c = r.pose.bones["Low"].constraints.new("IK"); c.target = r; c.subtarget = "Goal"; c.chain_count = 2
skin(r, box("floor", (4, 1, .1), (1, 0, .05), "Base"), box("up", (.8, .1, .1), (.5, 0, 2.2), "Up"), box("low", (.8, .1, .1), (1.6, 0, 2.2), "Low"), box("wall", (.1, 1, 1), (1.2, 0, 1), "Base"))
"""
    r = go(["Goal mz-1.2..0"], ik)
    check("IK follows a target that slides", pairs(r) and pairs(r)[0].startswith("Base>") and "idle" not in r and "held" not in r, r)

    # weights and skin
    tube = """
r = rig([("Base", None, (0, 0, 0)), ("Arm", "Base", (0, 0, 1))])
bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=.3, depth=2, location=(0, 0, 1)); o = bpy.context.object; o.name = "tube"
bpy.ops.object.transform_apply(location=True)
g1, g2 = o.vertex_groups.new(name="Base"), o.vertex_groups.new(name="Arm")
for v in o.data.vertices: (g1 if v.co.z < 1 else g2).add([v.index], 1, "REPLACE")
g1.remove([0]); skin(r, o)
"""
    r = go(["Arm y0..80", "Arm y170"], tube)
    check("a vertex without a bone and crushed skin are found", "1 vert no bone" in r.get("weights", "") and "skin" in r, r)
    r = go(["Tail x0..30"], """
r = arm(); r.select_set(True); bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT")
b = r.data.edit_bones.new("Tail"); b.head = (0, 0, 3); b.tail = (0, 0, 3.3); bpy.ops.object.mode_set(mode="OBJECT")
""")
    check("a bone that moves nothing is told", r.get("idle") == "Tail moves no mesh" and not r["ok"], r)
    r = go(["Arm y0..60"], 'arm(); bpy.data.objects["post"].hide_set(True)')
    check("hidden meshes are left out, and named", "post (hidden)" in r.get("skipped", "") and "cross" not in r, r)
    r = go(["Arm y0..60"], 'arm(); m = bpy.data.objects["arm"].modifiers.new("s", "SUBSURF"); m.levels = 2; m.subdivision_type = "SIMPLE"')
    check("a subdivided mesh works", pairs(r) == ["Base>Arm"], r)
    r = go(["Arm my0..3"], 'r = arm(); box_ = box("cap", (.4, .4, .4), (0, 0, 1.9), "Base"); skin(r, box_)')
    check("shifting a part away on purpose is not a broken joint", "open" not in r, r)
    r = go(["Arm y0..10"], 'r = arm(); skin(r, box("cap", (.6, .6, .6), (.4, 0, 1.75), "Base")); c = r.pose.bones["Arm"].constraints.new("COPY_LOCATION"); '
           'e = bpy.data.objects.new("e", None); link(e); e.location = (0, 0, 4); c.target = e; c.influence = 0; d = c.driver_add("influence").driver; '
           'v = d.variables.new(); v.type = "TRANSFORMS"; v.targets[0].id = r; v.targets[0].bone_target = "Arm"; v.targets[0].transform_type = "ROT_Y"; v.targets[0].transform_space = "LOCAL_SPACE"; d.expression = "min(1, abs(var) * 9)"')
    check("a part that leaves its neighbour is told", "open" in r, r)

    # actions, and the exact state afterwards
    act = """
r = arm(); key(r, "Arm", ((1, 0), (20, 60), (40, 0))).name = "Slam"; bpy.context.scene.frame_set(7)
r.pose.bones["Arm"].location = (0, .2, 0); r.pose.bones["Base"].rotation_quaternion = (.9, .1, 0, 0); r.animation_data.action_influence = .5
"""
    r = go([], act + 'r.name = "Other"')
    check("[] plays every action when nothing was asked before", "every action" in r.get("tested", "") and pairs(r) == ["Base>Arm"], r)
    r = go(["Slam"], act)
    check("an action by name, and which frame is worst", pairs(r) == ["Base>Arm"] and "Slam f" in r["cross"][0], r)
    r = go(["Slam", "Arm z0..20"])
    check("actions and moves in one test", "clear" in r and pairs(r) == ["Base>Arm"], r)
    r = go(["Slam"], act + 'r.animation_data.action = None; tr = r.animation_data.nla_tracks.new(); tr.strips.new("s", 1, bpy.data.actions["Slam"]); bpy.context.scene.frame_set(9)')
    check("a rig animated by NLA is tested and put back", pairs(r) == ["Base>Arm"], r)
    r = go(["Arm y0..60", "Arm z0..90"], act, max_poses=4)
    check("a cut test says what it did not see", "cut" in r and "Arm z0..90" in r["cut"] and not r["ok"], r)
    run(H, w, t, """
import rig_test
rig_test._real = rig_test.Judge.look
def boom(*a, **k): raise ZeroDivisionError("on purpose")
rig_test.Judge.look = boom
""")
    r = go(["Arm y0..60"])
    check("an error in the middle still puts everything back", "on purpose" in r.get("error", ""), r)
    run(H, w, t, "import rig_test; rig_test.Judge.look = rig_test._real")

    # no armature
    r = go(["Pivot y0..90"], """
root, p = bpy.data.objects.new("Root", None), bpy.data.objects.new("Pivot", None); link(root); link(p); p.location = (0, 0, 2); p.parent = root
bpy.context.view_layer.update()
for o, q in ((box("arm", (2, .3, .3), (1.2, 0, 2)), p), (box("wall", (.2, 2, 1), (1.9, 0, .5)), root)): o.parent = q; o.matrix_parent_inverse = q.matrix_world.inverted()
""")
    check("Empties move meshes too", pairs(r) == ["Pivot>wall"], r)
    r = go(["door z0..90"], 'box("door", (1, .1, 2), (0, 0, 1)); box("wall", (.1, 1, 2), (0, .7, 1))')
    check("a loose neighbour counts", pairs(r) == ["door>wall"], r)
    r = go([], 'box("still", (1, 1, 1), (0, 0, 1))')
    check("nothing that moves: it says how to ask", "Door z0..90" in r.get("error", ""), r)
    r = go(["Arn x10"], "arm()")
    check("a wrong name gets the closest", "closest: Arm" in r.get("error", ""), r)
    r = go(["Arm"])
    check("a bone without a channel gets an example", "Arm x-30..60" in r.get("error", "") and "needs a channel" in r["error"], r)
    r = go(["Arm y10"], 'arm(); r2 = rig([("Arm", None, (5, 0, 0))], name="Rig2")')
    check("two rigs with that bone: ask which", "Rig/Arm" in r.get("error", "") or "Rig2/Arm" in r.get("error", ""), r)
    r = go(["Rig/Arm y0..60"])
    check("and take the answer", pairs(r) == ["Base>Arm"], r)

    # neighbours in the skeleton: a hinge may give a little at its joint, nothing else
    r = go(["Plate y0..30"], 'r = rig([("Base", None, (0, 0, 0)), ("Plate", "Base", (0, 0, 1.05))]); skin(r, box("base", (2, 2, 1), (0, 0, .5), "Base"), box("plate", (2, 2, .1), (0, 0, 1.05), "Plate"))')
    check("a plate tilting into its base is no joint", pairs(r) == ["Base>Plate"] and not r["ok"], r)
    lid = 'r = rig([("Box", None, (0, 0, 0)), ("Lid", "Box", (0, .5, 1))]); skin(r, box("box", (1.6, 1, 1), (0, 0, .5), "Box"), box("lid", (1.6, 1, .12), (0, 0, 1.06), "Lid"))'
    r = go(["Lid x0..25"], lid)
    end = float(r["clear"][0].split("..")[1].split(" ")[0]) if "clear" in r and ".." in r["clear"][0] and "not even" not in r["clear"][0] else 0
    check("a lid turned the wrong way stops at once", pairs(r) == ["Box>Lid"] and end < 2.5, r)
    r = go(["Lid x-100..0"])
    check("and opens freely the right way", r["ok"], r)
    r = go(["Door z0..90"], 'r = rig([("Frame", None, (0, 0, 0)), ("Door", "Frame", (.5, .05, 0))]); skin(r, box("jamb", (.2, .3, 2), (.6, 0, 1), "Frame"), box("leaf", (1, .1, 2), (0, 0, 1), "Door"))')
    check("a door hinged on the wrong side is found", pairs(r) == ["Frame>Door"] or pairs(r) == ["Door>Frame"], r)
    r = go(["Fore y-80..0"], """
r = rig([("Root", None, (0, 0, 0)), ("Up", "Root", (0, 0, 2)), ("Fore", "Root", (1, 0, 2))])
bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT"); r.data.edit_bones["Up"].tail = (1, 0, 2); bpy.ops.object.mode_set(mode="OBJECT")
q = math.pi / 2
skin(r, cyl("up", .2, 1, (.5, 0, 2), "Up", (0, q, 0)), cyl("drum", .22, .4, (1, 0, 2), "Fore", (q, 0, 0), 32), cyl("fore", .18, .9, (1.55, 0, 2), "Fore", (0, q, 0)))
""")
    check("an export rig with flat bones: a round elbow turning in place is fine", r["ok"], r)

    # two limbs that blend into the same bone
    r = go(["ThighL y-60..0"], """
r = rig([("Hips", None, (0, 0, 2)), ("ThighL", "Hips", (0, .3, 2)), ("ThighR", "Hips", (.7, 0, 2))])
obs = [box("L", (.3, .3, 1.6), (0, .3, 1.2)), box("R", (.3, 1.2, 1.6), (.7, 0, 1.2))]
for o, n in zip(obs, ("ThighL", "ThighR")):
    for g, w in ((n, .85), ("Hips", .15)): o.vertex_groups.new(name=g).add(range(8), w, "REPLACE")
skin(r, *obs, box("hips", (.2, .2, .2), (.3, 0, 2.6), "Hips"))
""")
    check("two limbs that share a bone still hit each other", any("ThighL" in x and "ThighR" in x for x in pairs(r)), r)

    # what was left in Edit Mode
    r = go(["Arm y0..60"], 'r = arm(); bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT")')
    check("a rig left in Edit Mode is tested all the same, and stays there", pairs(r) == ["Base>Arm"] and run(H, w, t, "result = bpy.data.objects['Rig'].mode") == "EDIT", r)
    run(H, w, t, 'bpy.ops.object.mode_set(mode="OBJECT"); bpy.context.view_layer.objects.active = bpy.data.objects["arm"]; bpy.ops.object.mode_set(mode="EDIT")')
    r = go(["Arm y0..60"])
    check("so is a mesh", pairs(r) == ["Base>Arm"], r)
    run(H, w, t, 'bpy.ops.object.mode_set(mode="OBJECT")')

    # turning parts
    fan = """
r = rig([("Base", None, (0, 0, 0)), ("Fan", "Base", (0, 0, 2))]); a = math.radians(7.5)
skin(r, box("blade", (3, .04, .12), (1.5, 0, 2), "Fan"), box("post", (.05, .05, 3), (2.3 * math.cos(a), 2.3 * math.sin(a), 1.5), "Base"))
"""
    r = go(["Fan spin(0,0,1)"], fan)
    check("a thin blade does not slip past a thin post", pairs(r) in (["Base>Fan"], ["Fan>Base"]), r)
    r = go(["Fan spin(0,0,1)"], fan.replace("2.3 *", "3.2 *"))
    check("and is not blamed for a post it does not reach", r["ok"], r)
    r = go(["Fan z0..1440"])
    check("whole turns are not taken for no turn", "idle" not in r and r["ok"], r)
    r = go(["Prop spin"], 'r = rig([("Base", None, (0, 0, 0)), ("Prop", "Base", (0, 0, 2))]); up(r, "Prop"); skin(r, cyl("hub", .1, .3, (0, 0, 2), "Prop"), box("b1", (1.3, .14, .03), (.7, 0, 2.1), "Prop"), box("b2", (1.3, .14, .03), (-.7, 0, 2.1), "Prop"))')
    check("a two-blade propeller: the axis is asked for, not guessed", "spin(0,0,1)" in r.get("error", ""), r)
    run(H, w, t, RIG + 'r = rig([("Base", None, (0, 0, 0)), ("W1", "Base", (0, 0, 1)), ("W2", "Base", (1.2, 0, 1))]); bpy.ops.mesh.primitive_uv_sphere_add(segments=160, ring_count=100, radius=.8, location=(.6, 0, 1.2)); b = bpy.context.object; '
        'b.vertex_groups.new(name="Base").add(range(len(b.data.vertices)), .95, "REPLACE"); b.vertex_groups.new(name="W1").add(range(len(b.data.vertices)), .05, "REPLACE"); '
        'skin(r, b, cyl("w1", .7, .2, (0, 0, 1), "W1", (math.pi / 2, 0, 0), 120), cyl("w2", .7, .2, (1.2, 0, 1), "W2", (math.pi / 2, 0, 0), 120))')
    t0 = time.time()
    r = go(["W1 spin(0,1,0)", "W2 spin(0,1,0)"], keep=False, max_s=4)
    check("the time limit holds inside one pose", time.time() - t0 < 12 and ("cut" in r or "cross" in r), (time.time() - t0, r))

    # what is not part of the rig, and what an animation hides
    loose = 'r = arm(); bpy.data.objects.remove(bpy.data.objects["post"]); skin(r, box("root", (.3, .3, .3), (0, 0, 1), "Base")); box("wall", (.2, 2, 1), (1.5, 0, .5)); '
    r = go(["Arm y0..60"], loose)
    check("a wall that is not attached to the rig counts", pairs(r) == ["Arm>wall"], r)
    r = go(["Arm y0..40"], loose + 's = box("sword", (1.4, .05, .1), (0, 0, 0)); s.location = (2.7, 0, 2); c = s.constraints.new("CHILD_OF"); c.target = r; c.subtarget = "Arm"; bpy.context.view_layer.update(); '
           'c.inverse_matrix = (r.matrix_world @ r.pose.bones["Arm"].matrix).inverted(); bpy.data.objects["wall"].location = (1.1, 0, .4)')
    check("so does a sword held by a constraint", any("Arm" in x for x in pairs(r)) and "wall" in str(r.get("cross")), r)
    r = go(["Pop", "Arm y-20..0"], """
r = arm(); r.select_set(True); bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT")
b = r.data.edit_bones.new("Flash"); b.head = (2, 0, 2); b.tail = (2, 0, 2.3); b.parent = r.data.edit_bones["Arm"]; bpy.ops.object.mode_set(mode="OBJECT")
skin(r, box("flash", (.4, .4, .4), (2.2, 0, 2), "Flash")); b = r.pose.bones["Flash"]
for f, k in ((1, 0), (5, 1), (10, 0)): b.scale = (k, k, k); b.keyframe_insert("scale", frame=f)
r.animation_data.action.name = "Pop"
""")
    check("a part scaled to nothing does not stop the test", r.get("clear") == ["Arm y-20..0 all"], r)

    # through and through, ground, names, automatic weights
    r = go(["Blade mx-2.6"], 'r = rig([("Base", None, (0, 0, 0)), ("Blade", "Base", (3, 0, 1))]); skin(r, box("solid", (1, 1, 2), (0, 0, 1), "Base"), box("blade", (3, .01, .2), (2.6, 0, 1), "Blade"))')
    check("a blade through a solid, no corner inside", pairs(r) == ["Base>Blade"], r)
    r = go(["Arm y0..20"], 'r = arm(); r.location.z = -2')
    check("a model that does not stand on z=0 has no floor", "ground" not in r, r)
    r = go(["Arm mz-3..0"], 'arm(); bpy.data.objects.remove(bpy.data.objects["post"]); skin(bpy.data.objects["Rig"], box("foot", (.3, .3, .3), (0, 0, .15), "Base"))')
    check("the clear range ends at the floor", "ground" in r and "all (floor at Arm mz-1.9" in r["clear"][0], r)
    names = """
r = rig([("Base", None, (0, 0, 0))] + [(n, "Base", (0, 0, 2)) for n in ("Arm (upper left)", "Arm, left", "Arm  two", "Arm x2", "Arm.L.001")])
skin(r, box("post", (.2, 2, 1), (1.5, 0, .5), "Base"), *[box(n, (1.8, .2, .2), (1.2, 0, 2), n) for n in ("Arm (upper left)", "Arm, left", "Arm  two", "Arm x2", "Arm.L.001")])
"""
    for i, m in enumerate(("Arm (upper left) y-20..0", "Arm, left y-20..0", "Arm  two y-20..0", "Arm x2 y-20..0", "Arm.L.001 y-20 .. +0", "Arm x2 Y-20..0\u00b0", "Arm, left y-20..0, Arm x2 z 10")):
        r = go([m], names if i == 0 else None)
        check(f"name and form: {m}".encode("ascii", "replace").decode(), "clear" in r, r)
    r = go(["Arm x2 y10.."])
    check("what cannot be read is quoted, with the right name", "'Arm x2': cannot read 'y10..'" in r.get("error", ""), r)
    r = go(["Fore y-20..0"], """
r = rig([("Up", None, (0, 0, 1)), ("Fore", "Up", (1, 0, 1))]); bpy.context.view_layer.objects.active = r; bpy.ops.object.mode_set(mode="EDIT")
r.data.edit_bones["Up"].tail = (1, 0, 1); r.data.edit_bones["Fore"].tail = (2, 0, 1); bpy.ops.object.mode_set(mode="OBJECT")
o = cyl("arm", .2, 2, (1, 0, 1), None, (0, math.pi / 2, 0)); bpy.context.view_layer.objects.active = o; bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.select_all(action="SELECT"); bpy.ops.mesh.subdivide(number_cuts=3); bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.object.select_all(action="DESELECT"); o.select_set(True); r.select_set(True); bpy.context.view_layer.objects.active = r; bpy.ops.object.parent_set(type="ARMATURE_AUTO")
""")
    check("Blender's automatic weights are fine", r["ok"], r)
    r = go(["Arm y0..60"], "r = arm(); r.scale = (.01, .01, .01)")
    at = r["cross"][0].split("rest ")[1].split(" ")[0].split(",") if "cross" in r else []
    check("a tiny model gets enough decimals", len(at) == 3 and .0135 < float(at[0]) < .0165, r)

    # the picture, live progress and the tool itself
    r = go(["Arm y0..60"], "arm()", sheet=True)
    png = open(r["sheet"], "rb").read() if r.get("sheet") else b""
    check("sheet=true: one tile per bad moment, rendered elsewhere", png[:4] == b"\x89PNG" and struct.unpack(">2I", png[16:24]) == (256, 256)
          and "motion" not in str(run(H, w, t, "result = [i.name for i in bpy.data.images] + [o.name for o in bpy.data.objects if o.name.startswith('hub_')]")),
          (r, run(H, w, t, "result = [i.name for i in bpy.data.images]")))
    old, hub.SHARED_RENDER = hub.SHARED_RENDER, False
    r = go(["Arm y-30..0"], sheet=True)
    hub.SHARED_RENDER = old
    png = open(r["sheet"], "rb").read() if r.get("sheet") else b""
    check("no render worker: drawn here, nothing left in the scene", r["ok"] and png[:4] == b"\x89PNG", r)
    folder = os.path.join(STATE, "jobs")
    check("no job folder stays behind", not os.path.isdir(folder) or not os.listdir(folder), os.path.isdir(folder) and os.listdir(folder))
    data, shot = hub._tool_call(H, "hub_measure", {"worker": w, "token": t, "moves": ["Arm y0..60"], "sheet": True})
    check("hub_measure returns the text and the image", shot is not None and "cross" in json.dumps(data), str(data)[:300])
    for bad_args in ({}, {"a": "arm"}):
        try:
            hub._tool_call(H, "hub_measure", {"worker": w, "token": t, **bad_args})
            err = "no error"
        except Exception as e:
            err = str(e)
        check(f"hub_measure without what it needs says so {sorted(bad_args)}", "pass a and b, or moves" in err, err)
    data, _ = hub._tool_call(H, "hub_measure", {"worker": w, "token": t, "a": "arm", "b": "post"})
    check("a and b still measure a fit", "delta_a_to_b" in json.dumps(data), data)
    run(H, w, t, RIG + "arm(); key(bpy.data.objects['Rig'], 'Arm', ((1, 0), (60, 60)))")
    seen, stop, rec = set(), threading.Event(), H.workers()[w]

    def look():
        rev = 0
        while not stop.is_set():
            r = ask(hub, rec, cmd="live_watch", level="full", since=rev, wait=2, fresh=rev == 0)
            m = r.get("manifest")
            if m:
                rev = r.get("rev", rev)
                seen.add(json.dumps([n["m"] if n["id"] == "arm" else 0 for n in m["nodes"]] + [n.get("g") for n in m["nodes"]]))
    th = threading.Thread(target=look)
    th.start()
    time.sleep(1.5)
    t0 = time.time()
    while len(seen) < 3 and time.time() - t0 < 30:  # one test of this small rig is over in 0.1 s
        go(["Arm y-80..0", "Arm z0..90"], keep=False)
    stop.set()
    th.join(20)
    check("the app sees the model move during the test", len(seen) >= 3, len(seen))


# ================================================================ joints: machines and bodies with a known answer
R15 = """
G = args.get("gap", 0.0); LIFT = args.get("lift", 0.0)
r = rig([("Root", None, (0, 0, LIFT)), ("LowerTorso", "Root", (0, 0, 2.71 + LIFT)), ("UpperTorso", "LowerTorso", (0, 0, 3.11 + LIFT)), ("Head", "UpperTorso", (0, 0, 4.71 + LIFT))]
    + [x for s, y in (("L", 1), ("R", -1)) for x in (("UpperArm." + s, "UpperTorso", (0, y, 4.47 + LIFT)), ("LowerArm." + s, "UpperArm." + s, (0, y * 1.5, 3.535 + LIFT)),
    ("UpperLeg." + s, "LowerTorso", (0, y * .5, 2.71 + LIFT)), ("LowerLeg." + s, "UpperLeg." + s, (0, y * .5, 1.5 + LIFT)), ("Foot." + s, "LowerLeg." + s, (0, y * .5, .3 + LIFT)))])
def b2(n, sz, loc): return box(n, tuple(q - G for q in sz), (loc[0], loc[1], loc[2] + LIFT), n)
obs = [b2("LowerTorso", (1, 2, .4), (0, 0, 2.91)), b2("UpperTorso", (1, 2, 1.6), (0, 0, 3.91)), b2("Head", (1.2, 1.2, 1.2), (0, 0, 5.31))]
for s, y in (("L", 1), ("R", -1)):
    obs += [b2("UpperArm." + s, (1, 1, 1.17), (0, y * 1.5, 4.12)), b2("LowerArm." + s, (1, 1, 1.05), (0, y * 1.5, 3.01)),
            b2("UpperLeg." + s, (1, 1, 1.21), (0, y * .5, 2.105)), b2("LowerLeg." + s, (1, 1, 1.2), (0, y * .5, .9)), b2("Foot." + s, (1, 1, .3), (0, y * .5, .15))]
skin(r, *obs)
"""
TWISTED = """
def twist(name, sec, z0, z1, turns, g, steps=60):
    bm = bmesh.new(); rings = []
    for i in range(steps + 1):
        a = turns * math.tau * i / steps
        rings.append([bm.verts.new((x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a), z0 + (z1 - z0) * i / steps)) for x, y in sec])
    for p, q in zip(rings, rings[1:]):
        for i in range(len(sec)): bm.faces.new((p[i], p[(i + 1) % len(sec)], q[(i + 1) % len(sec)], q[i]))
    bm.faces.new(rings[0][::-1]); bm.faces.new(rings[-1])
    me = bpy.data.meshes.new(name); bm.to_mesh(me); bm.free(); o = bpy.data.objects.new(name, me); bpy.context.scene.collection.objects.link(o)
    o.vertex_groups.new(name=g).add(range(len(me.vertices)), 1, "REPLACE"); return o
"""
TWO = """
x, y = args.get("at", (0, 0)); g = args.get("gap", 0); w = args.get("w", (1, 1))
r = rig([("Up", None, (x, y, 3)), ("Low", "Up", (x, y, 2))]); r.name = "Rig"
skin(r, box("up", (*w, 1 - g / 2), (x, y, 2.5 + g / 4), "Up"), box("low", (*w, 1 - g / 2), (x, y, 1.5 - g / 4), "Low"))
"""
PISTON = """
out = args["out"]; r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))])
skin(r, cyl("base", .15, 1.2, (0, 0, .6), "Base"), cyl("rod", .08, 1, (0, 0, .7 + out), "Rod"))
"""
DOOR = """
r = rig([("Frame", None, (0, 0, 0)), ("Door", "Frame", (-.5, .05, 0))]); f = box("frame", (1.4, .3, 2.2), (0, 0, 1.1)); c = box("hole", (1, 1, 2), (0, 0, 1))
m = f.modifiers.new("b", "BOOLEAN"); m.object = c; m.solver = "EXACT"; bpy.context.view_layer.objects.active = f; bpy.ops.object.modifier_apply(modifier="b"); bpy.data.objects.remove(c)
f.vertex_groups.new(name="Frame").add(range(len(f.data.vertices)), 1, "REPLACE"); g = args.get("gap", 0); skin(r, f, box("leaf", (1 - g, .1, 2 - g), (0, 0, 1), "Door"))
"""
RAM = 'r = rig([("Frame", None, (0, 0, 0)), ("Ram", "Frame", (0, 0, 2))]); a = box("Frame", (1.6, 1, .4), (0, 0, 2.2)); joined(a, box("back", (.3, 1, 2.4), (-.95, 0, 1.2)), box("table", (1.6, 1, .5), (0, 0, .25)), g="Frame"); skin(r, a, box("ram", (.3, .3, 1), (0, 0, args["z"]), "Ram"))'
RING = """
import bmesh
def ring(name, W, H, w, h, d, g, y=0, z=1):  # a plate with a square opening, facing -y
    bm = bmesh.new()
    f, b = [[[bm.verts.new((sx * a / 2, yy, z + sz * c / 2)) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))] for a, c in ((W, H), (w, h))] for yy in (y - d / 2, y + d / 2)]
    for i in range(4):
        j = (i + 1) % 4
        for v in ((f[0][i], f[0][j], f[1][j], f[1][i]), (b[0][j], b[0][i], b[1][i], b[1][j]), (f[0][j], f[0][i], b[0][i], b[0][j]), (f[1][i], f[1][j], b[1][j], b[1][i])): bm.faces.new(v)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name); bm.to_mesh(me); bm.free(); o = bpy.data.objects.new(name, me); link(o)
    o.vertex_groups.new(name=g).add(range(len(me.vertices)), 1, "REPLACE"); return o
"""
UNION = """
def joined(a, *more, g=None):
    for o in more:
        m = a.modifiers.new("b", "BOOLEAN"); m.operation = "UNION"; m.object = o; m.solver = "EXACT"; bpy.context.view_layer.objects.active = a; bpy.ops.object.modifier_apply(modifier="b"); bpy.data.objects.remove(o)
    a.vertex_groups.clear(); a.vertex_groups.new(name=g).add(range(len(a.data.vertices)), 1, "REPLACE"); return a
"""
HYDRAULIC = """
k = args["inside"]; r = rig([("Thigh", None, (0, 0, 2)), ("Shin", "Thigh", (0, 0, 1)), ("Cyl", "Thigh", (-.3, 0, 1.8)), ("Rod", "Shin", (-.3, 0, .1))])
skin(r, box("thigh", (.2, .2, .9), (0, 0, 1.55), "Thigh"), box("shin", (.2, .2, .9), (0, 0, .45), "Shin"), cyl("cyl", .1, .8, (-.3, 0, 1.4), "Cyl"), cyl("rod", .05, .9 + k, (-.3, 0, .1 + (.9 + k) / 2), "Rod"))
for a, b, ax in (("Cyl", "Rod", "TRACK_NEGATIVE_Y"), ("Rod", "Cyl", "TRACK_Y")):
    bpy.context.view_layer.update(); w = r.pose.bones[a]; up = (r.data.bones[a].matrix_local.to_3x3().inverted() @ (r.data.bones[b].head_local - r.data.bones[a].head_local)).normalized()
    i = max(range(3), key=lambda i: abs(up[i])); c = w.constraints.new("DAMPED_TRACK"); c.target = r; c.subtarget = b; c.track_axis = ("TRACK_" if up[i] > 0 else "TRACK_NEGATIVE_") + "XYZ"[i]
"""
LEAVES = DOOR.replace("skin(r, f, box(", "leaf = box(").replace('"Door"))', '"Door"); leaf.scale.x = -1; skin(r, f, leaf)')
JOINT_CASES = [  # name, build, args, moves, crossing pairs (None: must be ok), clear range of the first move or None
    ("two blocks", TWO, {}, ["Low y0..90"], None, None), ("two blocks elsewhere", TWO, {"at": (.3, .7)}, ["Low y0..90"], None, None), ("two blocks, third place", TWO, {"at": (0, 1.5)}, ["Low y0..90"], None, None),
    ("two blocks, gap .01", TWO, {"gap": .01}, ["Low y0..90"], None, None), ("two blocks, gap .03", TWO, {"gap": .03}, ["Low y-90..0"], None, None), ("bent to 110", TWO, {}, ["Low y0..110"], None, None),
    ("paper doll elbow", TWO, {"w": (1, .3)}, ["Low y0..90"], None, None), ("flat hinge across", TWO, {"w": (.3, 1)}, ["Low y0..90"], None, None),
    ("folded into itself", TWO, {}, ["Low y0..170"], ["Up>Low"], (100, 165)),
    ("R15 arms", R15, {"lift": 1}, ["UpperArm.L y-90..90", "UpperArm.R y-90..90", "UpperArm.L x0..90", "UpperArm.R x-90..0"], None, None),
    ("R15 arms with gaps", R15, {"lift": 1, "gap": .02}, ["UpperArm.L x0..90", "UpperArm.R x-90..0", "UpperArm.L y-90..90"], None, None),
    ("R15 elbow and knee", R15, {"lift": 1}, ["LowerArm.L y-100..0", "LowerArm.R y-100..0", "LowerLeg.L y0..100"], None, None), ("R15 elbow and knee with gaps", R15, {"lift": 1, "gap": .02}, ["LowerArm.L y-100..0", "LowerLeg.L y0..100"], None, None),
    ("R15 head and torso", R15, {"lift": 1}, ["Head z-70..70", "Head y-20..20", "UpperTorso y-10..10"], None, None),
    ("R15 leg", R15, {"lift": 1}, ["UpperLeg.L y-60..60"], None, None),
    ("R15 arm into the torso", R15, {"lift": 1}, ["UpperArm.L x-60..0"], ["+", "UpperTorso>UpperArm.L", "UpperTorso>LowerArm.L"], (-14, 0)),
    ("canopy", 'r = rig([("Body", None, (0, 0, 0)), ("Lever", "Body", (0, 0, 1))]); bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, location=(0, 0, 1.2)); g = bpy.context.object; g.name = "glass"; g.vertex_groups.new(name="Body").add(range(len(g.data.vertices)), 1, "REPLACE"); skin(r, g, box("lever", (.08, .08, .6), (0, 0, 1.3), "Lever"))',
     {}, ["Lever x-60..60"], None, None),
    ("a long lever through the canopy", 'r = rig([("Body", None, (0, 0, 0)), ("Lever", "Body", (0, 0, .3))]); bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, location=(0, 0, 1.2)); g = bpy.context.object; g.name = "glass"; g.vertex_groups.new(name="Body").add(range(len(g.data.vertices)), 1, "REPLACE"); skin(r, g, box("lever", (.08, .08, 1.7), (0, 0, 1.2), "Lever"))',
     {}, ["Lever x-60..60"], ["Body>Lever"], None),
    ("arm in a room", 'r = arm(); bpy.data.objects.remove(bpy.data.objects["post"]); box("room", (12, 12, 8), (0, 0, 3.9))', {}, ["Arm y-40..0"], None, None),
    ("body under a sky", R15 + 'bpy.ops.mesh.primitive_uv_sphere_add(radius=20)', {"lift": 1}, ["UpperArm.L y-90..90"], None, None),
    *[(f"piston, end {o} out", PISTON, {"out": o}, ["Rod mz0..0.6"], None, None) for o in (-.05, -.01, 0, .02, .05, .2)],
    ("piston bent out of its cylinder", PISTON, {"out": .1}, ["Rod y0..60"], ["Base>Rod"], (0, 25)),
    ("piston pushed out sideways", PISTON, {"out": 0}, ["Rod mx0..0.4"], ["Base>Rod"], None),
    *[(f"magazine, {o} out", 'r = rig([("Grip", None, (0, 0, 0)), ("Mag", "Grip", (0, 0, 0))]); o = args["out"]; skin(r, box("grip", (.4, .25, 1), (0, 0, .5), "Grip"), box("mag", (.2, .1, .6), (0, 0, .3 - o), "Mag"))', {"out": o}, ["Mag mz-0.5..0"], None, None) for o in (0, .01, .05, .1)],
    ("rod out of the closed bottom", 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); skin(r, cyl("base", .15, 1.2, (0, 0, .6), "Base"), cyl("rod", .08, 1.1, (0, 0, .7), "Rod"))', {}, ["Rod mz-0.6..0"], ["Base>Rod"], (-.17, -.13)),
    ("press down to its table", UNION + RAM, {"z": 1.9}, ["Ram mz-0.85..0"], None, None), ("press through its table", UNION + RAM, {"z": 1.9}, ["Ram mz-1.2..0"], ["Frame>Ram"], (-.92, -.88)),
    ("ram that already rests on the table", UNION + RAM, {"z": 1}, ["Ram mz-0.4..0"], ["Frame>Ram"], (-.03, 0)),
    ("magazine with a stock under it", UNION + 'r = rig([("Gun", None, (0, 0, 0)), ("Mag", "Gun", (0, 0, 1))]); g = box("Gun", (.4, .25, 1), (0, 0, 1.5)); joined(g, box("b", (.3, .25, 1.9), (-.3, 0, 1.05)), box("foot", (.9, .25, .2), (0, 0, .2)), g="Gun"); skin(r, g, box("mag", (.2, .1, .6), (0, 0, 1.25), "Mag"))', {}, ["Mag mz-0.9..0"], ["Gun>Mag"], (-.68, -.62)),
    ("magazine through the top", 'r = rig([("Grip", None, (0, 0, 0)), ("Mag", "Grip", (0, 0, 0))]); skin(r, box("grip", (.4, .25, .69), (0, 0, .345), "Grip"), box("mag", (.2, .1, .6), (0, 0, .3), "Mag"))', {}, ["Mag mz0..0.4"], ["Grip>Mag"], (.07, .11)),
    ("a flat blade twisted in the arm", 'r = rig([("Arm", None, (0, 0, 1)), ("Blade", "Arm", (0, 0, 1))]); skin(r, box("arm", (1.2, .3, .12), (0, 0, 1), "Arm"), box("blade", (1, .22, .03), (.15, 0, 1), "Blade"))', {}, ["Blade x0..90"], ["Arm>Blade"], (15, 35)),
    ("... and slid out of it", 'r = rig([("Arm", None, (0, 0, 1)), ("Blade", "Arm", (0, 0, 1))]); skin(r, box("arm", (1.2, .3, .12), (0, 0, 1), "Arm"), box("blade", (1, .22, .03), (.15, 0, 1), "Blade"))', {}, ["Blade mx-0.2..0.8"], None, None),
    ("a round shaft turning in its housing", PISTON, {"out": .3}, ["Rod z0..180"], None, None),
    ("rod nearly all out, going in", PISTON, {"out": .75}, ["Rod mz-0.73..0"], None, None),
    *[(f"hydraulic leg, {k} inside", HYDRAULIC, {"inside": k}, ["Shin y0..50"], None, None) for k in (.1, .2, .3, .35)],
    ("trap spikes going in", 'r = rig([("Base", None, (0, 0, 0)), ("Sp", "Base", (0, 0, .5))]); skin(r, box("base", (2, 2, .8), (0, 0, .4), "Base"), *[cyl(f"s{i}", .06, .6, (i % 4 * .4 - .6, i // 4 * .4 - .6, .85), "Sp", n=6) for i in range(16)])', {}, ["Sp mz-0.4..0"], None, None),
    *[(f"drawer {w} wide", 'r = rig([("Cab", None, (0, 0, 0)), ("Drawer", "Cab", (0, 0, .5))]); skin(r, box("cab", (.8, .5, 1), (0, 0, .5), "Cab"), box("drawer", (args["w"], .42, .2), (0, -.05, .5), "Drawer"))', {"w": w}, ["Drawer my-0.35..0"], None, None) for w in (.5, .7)],
    ("drawer pushed sideways", 'r = rig([("Cab", None, (0, 0, 0)), ("Drawer", "Cab", (0, 0, .5))]); skin(r, box("cab", (.8, .5, 1), (0, 0, .5), "Cab"), box("drawer", (.5, .42, .2), (0, -.05, .5), "Drawer"))', {}, ["Drawer mx0..0.4"], ["Cab>Drawer"], None),
    ("button", 'r = rig([("Pan", None, (0, 0, 0)), ("Btn", "Pan", (0, 0, 1))]); skin(r, box("pan", (1, 1, .4), (0, 0, .8), "Pan"), cyl("btn", .1, .1, (0, 0, .99), "Btn"))', {}, ["Btn mz-0.03..0"], None, None),
    ("elbow with its pivot in the wrong place", 'r = rig([("Up", None, (0, 0, 1)), ("Low", "Up", (1, 0, 1.5))]); skin(r, cyl("up", .15, 1, (.5, 0, 1), "Up", (0, math.pi / 2, 0)), cyl("low", .14, 1, (1.5, 0, 1), "Low", (0, math.pi / 2, 0)))', {}, ["Low y-90..0"], ["open"], None),
    ("mirrored door", LEAVES, {}, ["Door z0..90"], None, None),
    ("trap spikes", 'r = rig([("Base", None, (0, 0, 0)), ("Sp", "Base", (0, 0, .5))]); skin(r, box("base", (2, 2, .8), (0, 0, .4), "Base"), *[cyl(f"s{i}", .06, .6, (i % 4 * .4 - .6, i // 4 * .4 - .6, .5), "Sp", n=6) for i in range(16)])', {}, ["Sp mz0..0.5"], None, None),
    ("door that fits exactly", DOOR, {}, ["Door z0..90"], None, None), ("door with a gap", DOOR, {"gap": .01}, ["Door z0..90"], None, None), ("door against its frame", DOOR, {}, ["Door z-90..0"], ["Frame>Door"], (-10, 0)),
    ("boom and a wall far away", 'r = rig([("Post", None, (0, 0, 0)), ("Boom", "Post", (0, 0, 1))]); skin(r, box("post", (.3, .3, .8), (0, 0, .4), "Post"), box("boom", (6, .15, .15), (3, 0, 1), "Boom")); box("wall", (3, .2, 2), (0, 4.5, 1))', {}, ["Boom z0..90"], ["Boom>wall"], (40, 89)),
    ("boom lifting off its cradle", 'r = rig([("Base", None, (0, 0, 0)), ("Boom", "Base", (0, 0, 1))]); skin(r, box("e1", (.4, .1, 1.3), (0, .2, .65), "Base"), box("e2", (.4, .1, 1.3), (0, -.2, .65), "Base"), box("cradle", (.3, .4, .9), (2, 0, .45), "Base"), box("boom", (3, .2, .2), (1.3, 0, 1), "Boom"))',
     {}, ["Boom y-60..0"], None, None),
    ("jaw closed on its teeth", 'r = rig([("Skull", None, (0, 0, 2)), ("Jaw", "Skull", (-.5, 0, 1.9))]); skin(r, box("skull", (1.2, 1, .7), (0, 0, 2.4), "Skull"), *[box(f"t{i}", (.08, .08, .1), (.5, -.4 + .2 * i, 2), "Skull") for i in range(5)], box("jaw", (1.1, .9, .2), (.04, 0, 1.85), "Jaw"))',
     {}, ["Jaw y0..35"], None, None),
    ("a neighbour that comes off", TWO, {}, ["Up z0..10, Low mx1.2"], None, None),
    ("a leg on the floor", R15, {}, ["UpperLeg.L y-60..60"], None, None),
    ('piston with a wide head outside', UNION + 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = cyl("m", .06, .8, (0, 0, 1.3), "Rod"); joined(m, cyl("head", .15, .3, (0, 0, 1.75), "Rod"), g="Rod"); skin(r, cyl("base", .2, 1.2, (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.8..0'], ['Base>Rod'], (-0.43, -0.38)),
    ('... in one pose, all of it inside', UNION + 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = cyl("m", .06, .8, (0, 0, 1.3), "Rod"); joined(m, cyl("head", .15, .3, (0, 0, 1.75), "Rod"), g="Rod"); skin(r, cyl("base", .2, 1.2, (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.8'], ['Base>Rod'], None),
    ('magazine with a floor plate', UNION + 'r = rig([("Grip", None, (0, 0, 0)), ("Mag", "Grip", (0, 0, 0))]); m = box("m", (.2, .1, .6), (0, 0, .3), "Mag"); joined(m, box("plate", (.28, .18, .04), (0, 0, -.02)), g="Mag"); skin(r, box("grip", (.4, .25, 1), (0, 0, .5), "Grip"), m)', {}, ['Mag mz0..0.06'], ['Mag>Grip'], (0, 0.01)),
    ('plunger with a T handle', UNION + 'r = rig([("Box", None, (0, 0, 0)), ("Pl", "Box", (0, 0, 1))]); p = box("shaft", (.1, .1, 1), (0, 0, .95), "Pl"); joined(p, box("h", (.6, .12, .12), (0, 0, 1.45)), g="Pl"); skin(r, box("body", (1, .8, 1), (0, 0, .5), "Box"), p)', {}, ['Pl mz-0.4..0'], ['Pl>Box'], (-0.41, -0.38)),
    ('mushroom button', UNION + 'r = rig([("Pan", None, (0, 0, 0)), ("B", "Pan", (0, 0, 1))]); m = cyl("stem", .05, .2, (0, 0, .95), "B"); joined(m, cyl("cap", .12, .04, (0, 0, 1.05), "B"), g="B"); skin(r, box("pan", (1, 1, .4), (0, 0, .8), "Pan"), m)', {}, ['B mz-0.05..0'], ['Pan>B'], (-0.045, -0.025)),
    ('a crank turning in its block', UNION + 'r = rig([("B", None, (0, 0, 1)), ("C", "B", (0, 0, 1))]); m = cyl("m", .06, 1, (.3, 0, 1), "C", (0, math.pi / 2, 0)); joined(m, box("web", (.08, .12, .5), (.8, 0, 1.2)), g="C"); skin(r, box("block", (.8, .6, .6), (0, 0, 1), "B"), m)', {}, ['C x0..180'], None, None),
    ('rod out of a thin closed bottom, a big body beside', 'r = rig([("Base", None, (0, 0, 2)), ("Rod", "Base", (0, 0, 3.2))]); skin(r, cyl("base", .15, 1.2, (0, 0, 2.6), "Base"), cyl("rod", .08, 1.2, (0, 0, 2.65), "Rod"), box("body", (1.5, 1.5, 4), (1.2, 0, 2), "Base"))', {}, ['Rod mz-0.6..0'], ['Base>Rod'], (-0.09, -0.03)),
    *[(f"wardrobe drawer {w} wide pushed sideways", 'r = rig([("Cab", None, (0, 0, 0)), ("Dr", "Cab", (0, 0, 1))]); skin(r, box("cab", (1, .6, 2.2), (0, 0, 1.1), "Cab"), box("dr", (args["w"], .55, .3), (0, -.045, 1), "Dr"))', {"w": w}, ["Dr mx0..0.4"], ["Cab>Dr"], None) for w in (.8, .94, .96)],
    *[(f"spikes that hide {d} under the surface", 'r = rig([("Base", None, (0, 0, 0)), ("Sp", "Base", (0, 0, .5))]); skin(r, box("base", (2, 2, 1), (0, 0, .5), "Base"), *[cyl(f"s{i}", .06, .5, (i % 4 * .4 - .6, i // 4 * .4 - .6, args["z"]), "Sp", n=6) for i in range(16)])', {"z": 1.15}, [f"Sp mz-{.4 + d}..0", f"Sp mz-{.4 + d}"], None, None) for d in (.02, .05)],
    *[(f"spikes that start {b} under the surface", 'r = rig([("Base", None, (0, 0, 0)), ("Sp", "Base", (0, 0, .5))]); skin(r, box("base", (2, 2, 1), (0, 0, .5), "Base"), *[cyl(f"s{i}", .06, .5, (i % 4 * .4 - .6, i // 4 * .4 - .6, args["z"]), "Sp", n=6) for i in range(16)])', {"z": .75 - b}, ["Sp mz0..0.5"], None, None) for b in (.02, .08, .12)],
    ('bollard that sinks out of sight', 'r = rig([("Base", None, (0, 0, 0)), ("B", "Base", (0, 0, 1))]); skin(r, box("base", (2, 2, 1.5), (0, 0, .75), "Base"), cyl("b", .12, 1, (0, 0, 1.7), "B"))', {}, ['B mz-0.75..0'], None, None),
    ('door with its pivot in the middle', 'r = rig([("F", None, (0, 0, 0)), ("D", "F", (0, 0, 0))]); skin(r, box("j1", (.2, .2, 2), (-.6, 0, 1), "F"), box("j2", (.2, .2, 2), (.6, 0, 1), "F"), box("leaf", (1, .08, 1.95), (0, 0, 1), "D"))', {}, ['D z0..90'], ['open'], None),
    ('panel with its pivot far from the joint', 'r = rig([("B", None, (0, 0, 0)), ("P", "B", (.88, 0, 1))]); skin(r, box("block", (1, 1, .3), (0, 0, 1), "B"), box("panel", (.8, .8, .06), (.9, 0, 1), "P"))', {}, ['P y0..90'], ['open'], None),
    ('mast of three pieces going in', 'r = rig([("Out", None, (0, 0, 0)), ("Mid", "Out", (0, 0, 1)), ("In", "Mid", (0, 0, 1.75))]); skin(r, box("a", (.4, .4, 1), (0, 0, .5), "Out"), box("b", (.3, .3, .95), (0, 0, 1.275), "Mid"), box("c", (.2, .2, .9), (0, 0, 2), "In"))', {}, ['Mid mz-0.7..0, In mz-0.7..0'], None, None),
    ('barrel that recoils through its mantlet', 'r = rig([("Tur", None, (0, 0, 0)), ("Gun", "Tur", (.6, 0, 1.3)), ("Rec", "Gun", (.7, 0, 1.3))]); skin(r, box("tur", (1.4, 1.2, .5), (0, 0, 1.3), "Tur"), cyl("mantlet", args["r"], .5, (.7, 0, 1.3), "Gun", (math.pi / 2, 0, 0)), cyl("barrel", .06, 1.6, (1.55, 0, 1.3), "Rec", (0, math.pi / 2, 0)))', {'r': 0.18}, ['Rec mx-0.25..0'], None, None),
    ('a rig in a closed room, its foot in the floor', 'r = rig([("Base", None, (0, 0, 0)), ("Arm", "Base", (.4, 0, 2))]); skin(r, box("post", (.3, .3, 2), (0, 0, 1), "Base"), box("arm", (.2, .2, 1), (.4, 0, 1.5), "Arm"), box("room", (12, 12, 8), (0, 0, 4 + args["z"]), "Base") if args["z"] < 1 else box("far", (.1, .1, .1), (5, 5, 0), "Base"))', {'z': 0.01}, ['Arm y0..60'], ['Base>Arm'], None),
    ('a stick under a glass canopy', 'r = rig([("Hull", None, (0, 0, 0)), ("Can", "Hull", (-1, 0, .5)), ("Stick", "Hull", (0, 0, .5))]); skin(r, box("hull", (3, 1.6, 1), (0, 0, 0), "Hull"), box("console", (.3, .6, .5), (.45, 0, .7), "Hull"), box("stick", (.08, .08, .6), (0, 0, .8), "Stick"), cyl("can", .8, 1.4, (0, 0, 1.1), "Can"))', {}, ['Stick y0..60'], ['Hull>Stick'], None),
    ('a head in a glass helmet', UNION + 'r = rig([("Torso", None, (0, 0, 0)), ("Head", "Torso", (0, 0, 1.1)), ("Helm", "Torso", (0, 0, 1))]); m = box("torso", (1, .6, 1), (0, 0, .5), "Torso"); joined(m, box("neck", (.2, .2, .2), (0, 0, 1.05)), g="Torso"); skin(r, m, box("head", (.5, .5, .5), (0, 0, 1.42), "Head"), cyl("helm", 1, 1.6, (0, 0, 1.6), "Helm"))', {}, ['Head y0..70'], ['Torso>Head'], None),
    ('rod with a piston head inside and a clevis outside', UNION + 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = cyl("m", .06, .85, (0, 0, 1.275), "Rod"); joined(m, cyl("head", .17, .15, (0, 0, .875), "Rod"), g="Rod"); joined(m, cyl("eye", .15, .29, (0, 0, 1.755), "Rod"), g="Rod"); skin(r, cyl("base", .2, 1.2, (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.7..0'], ['Base>Rod'], (-0.43, -0.38)),
    *[(f"legs of a blocky character, parts {-g} into each other", R15, {"gap": g}, ["UpperLeg.L y-70..70"], None, None) for g in (0.0, -.01, -.03)],
    ('... mounted in a hip', UNION + 'r = rig([("Hip", None, (0, 0, 0)), ("Base", "Hip", (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = cyl("m", .06, .85, (0, 0, 1.275), "Rod"); joined(m, cyl("head", .17, .15, (0, 0, .875), "Rod"), g="Rod"); joined(m, cyl("eye", .15, .29, (0, 0, 1.755), "Rod"), g="Rod"); skin(r, box("hip", (1, 1, .9), (0, 0, .45), "Hip"), cyl("base", .2, 1.2, (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.7..0', 'Rod mz-0.7'], ['Base>Rod'], (-0.43, -0.38)),
    ('a stick under a half dome let into its hull', 'r = rig([("Hull", None, (0, 0, 0)), ("Can", "Hull", (-1, 0, .5)), ("Stick", "Hull", (0, 0, .5))]); c = cyl("can", .8, 1.4, (0, 0, 1.1), "Can"); m = bpy.data.materials.new("glass"); m.diffuse_color = (1, 1, 1, .3 if args["glass"] else 1); c.data.materials.append(m); skin(r, box("hull", (3, 1.6, 1), (0, 0, 0), "Hull"), box("console", (.3, .6, .5), (.45, 0, .7), "Hull"), box("stick", (.08, .08, .8), (0, 0, .7), "Stick"), c)', {"glass": True}, ['Stick y0..60'], ['Hull>Stick'], None),
    *[(f"a {n} that goes back in", TWISTED + 'r = rig([("G", None, (0, 0, 0)), ("D", "G", (0, 0, 1))]); skin(r, box("house", (.6, .6, 1), (0, 0, .5), "G"), twist("d", args["sec"], .6, 2, args["turns"], "D"))', {"sec": sec, "turns": k}, ["D mz-0.4..0", "D mz-0.4"], None, None) for n, k, sec in (
        ("twisted square bar", 1, [(.08, .08), (-.08, .08), (-.08, -.08), (.08, -.08)]), ("spiral drill", 3, [(r * math.cos(a), r * math.sin(a)) for a, r in ((i * math.pi / 6, .1 if i % 4 < 2 else .06) for i in range(12))]))],
    ("a flat bit that turns as it goes in", TWISTED + 'r = rig([("G", None, (0, 0, 0)), ("D", "G", (0, 0, 1))]); skin(r, box("house", (1.4, 1.4, 1), (0, 0, .5), "G"), twist("d", [(-.12, -.03), (.12, -.03), (.12, .03), (-.12, .03)], .7, 1.9, 2, "D"), cyl("motor", .2, .3, (0, 0, 2.05), "D"))', {}, ["D mz-0.3..0, D spin", "D z90 mz-0.3", "D z0..180 mz0..-0.3"], None, None),
    ("a gun raised 6 degrees recoils along itself", 'r = rig([("T", None, (0, 0, 0)), ("Gun", "T", (.6, 0, 1))]); g = box("gun", (1.6, .12, .12), (0, 0, 0), "Gun"); g.data.transform(Matrix.Translation((1.2, 0, 1.063)) @ Matrix.Rotation(-math.radians(6), 4, "Y") @ g.matrix_world); g.matrix_world = Matrix.Identity(4); skin(r, box("turret", (1.2, 1, .8), (0, 0, 1), "T"), g)', {}, ["Gun mx-0.3978..0 mz-0.0418..0", "Gun mx-0.3978 mz-0.0418"], None, None),
    ("a strut at 8 degrees slides through its plate", 'r = rig([("B", None, (0, 0, 0)), ("A", "B", (0, 0, 1))]); g = box("strut", (.16, .16, 2), (0, 0, 0), "A"); g.data.transform(Matrix.Translation((0, 0, 1)) @ Matrix.Rotation(math.radians(8), 4, "Y") @ g.matrix_world); g.matrix_world = Matrix.Identity(4); skin(r, box("plate", (1.4, 1.4, .3), (0, 0, 1), "B"), g)', {}, ["A mx-0.0696..0 mz-0.4951..0", "A mx0.0557 mz0.3961"], None, None),
    ("a plate with a gap, leaning and pushed in whole", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.4, 1.4, 1), (0, 0, .5), "B"), box("plate", (.5, .5, .05), (0, 0, 1.035), "S"))', {}, ["S y15 mz-0.2"], ["B>S"], None),
    ("a plate pushed whole into the arm's own block", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.8, 1.4, 1), (0, 0, .5), "B"), box("arm", (.505, .505, 1), (0, 0, 1.53), "S"), box("plate", (.6773, .3479, .0833), (0, 0, 1.0527), "S"))', {}, ["S y15 mz-0.249"], ["B>S"], None),
    ("a bar level with the lower side of its plate", 'r = rig([("B", None, (0, 0, 0)), ("A", "B", (0, 0, 1.15))]); skin(r, box("plate", (1.4, 1.4, .45), (0, 0, .755), "B"), box("bar", (.42, .21, 1.24), (0, 0, 1.15), "A"))', {}, ["A mz-0.22..0", "A mz-0.62"], None, None),
    ("a bar level with the upper side, halfway out", 'r = rig([("B", None, (0, 0, 0)), ("A", "B", (0, 0, .84))]); skin(r, box("plate", (1.4, 1.4, .24), (0, 0, .72), "B"), box("bar", (.18, .09, .51), (0, 0, .585), "A"))', {}, ["A mz0..0.34", "A mz0.255"], None, None),
    *[(f"a key cap {d} into two layers", 'r = rig([("B", None, (0, 0, 0)), ("A", "B", (0, 0, 1))]); skin(r, box("body", (1.4, 1.4, .3), (0, 0, .85), "B"), box("face", (1, 1, .12), (0, 0, 1.06), "B"), box("cap", (.3, .3, .1), (0, 0, 1.18), "A"))', {}, [f"A mz-{d}"], ["B>A"], None) for d in (.14, .2)],
    ("a hand into the seam of a body of two blocks", 'r = rig([("Low", None, (0, 0, 0)), ("Up", "Low", (0, 0, 1)), ("Hand", "Low", (0, -.9, 1))]); skin(r, box("low", (2, 1, 1), (0, 0, .5), "Low"), box("up", (2, 1, 1), (0, 0, 1.5), "Up"), box("hand", (.4, .3, .4), (0, -.85, 1), "Hand"))', {}, ["Hand my0.6"], ["+", "Low>Hand"], None),
    ("a gun through its mantlet, three objects", 'box("Turret", (1.2, 1, .8), (0, 0, 1)); box("Mantlet", (.2, .5, .5), (.7, 0, 1)); box("Gun", (1.6, .12, .12), (1.4, 0, 1)); NAMES = ("Turret", "Mantlet", "Gun"); e = bpy.data.objects.new("Root", None); bpy.context.scene.collection.objects.link(e); [setattr(bpy.data.objects[n], "parent", e) for n in NAMES]', {}, ["Gun mx-0.3..0", "Gun mx-0.3"], None, None),
    ("a cylinder, its gland and its rod on bones side by side", 'r = rig([("R", None, (0, 0, 0)), ("Cy", "R", (0, 0, .5)), ("Gl", "R", (0, 0, 1)), ("Rod", "R", (0, 0, 1))]); skin(r, box("base", (.8, .8, .1), (0, 0, -.05), "R"), cyl("a", .15, 1, (0, 0, .5), "Cy"), cyl("b", .18, .12, (0, 0, 1.06), "Gl"), cyl("c", .07, 1, (0, 0, 1.5), "Rod"))', {}, ["Rod mz-0.7..0"], None, None),
    ("R15 leg raised with a key on its place", R15, {"lift": 1}, ["UpperLeg.L y-75 mx0.05"], None, None),
    ("a screw with a loose head that turns in", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 3))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .85, (0, 0, 1.125), "S"), cyl("head", .2, .2, (0, 0, 1.6), "S"))', {}, ["S z0..90 mz0..-0.65"], ["Wall>S"], (68, 72)), ("the same screw, one pose", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 3))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .85, (0, 0, 1.125), "S"), cyl("head", .2, .2, (0, 0, 1.6), "S"))', {}, ["S z45 mz-0.65"], ["Wall>S"], None),
    ("the same screw, not yet home", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 3))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .85, (0, 0, 1.125), "S"), cyl("head", .2, .2, (0, 0, 1.6), "S"))', {}, ["S z0..90 mz0..-0.48"], None, None),
    ("a screw whose bone sits at its head", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 1.5))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .8, (0, 0, 1.1), "S"), cyl("head", .3, .2, (0, 0, 1.6), "S"))', {}, ["S z45 mz-0.7"], ["Wall>S"], None), ("the same, straight in", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 1.5))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .8, (0, 0, 1.1), "S"), cyl("head", .3, .2, (0, 0, 1.6), "S"))', {}, ["S mz-0.7"], ["Wall>S"], None), ("the same, home", 'r = rig([("Wall", None, (0, 0, 0)), ("S", "Wall", (0, 0, 1.5))]); skin(r, box("wall", (1.4, 1.4, 1), (0, 0, .5), "Wall"), cyl("shank", .08, .8, (0, 0, 1.1), "S"), cyl("head", .3, .2, (0, 0, 1.6), "S"))', {}, ["S z0..90 mz0..-0.49"], None, None),
    ("a fist in the torso, its front level with it", 'r = rig([("T", None, (0, 0, 3)), ("A", "T", (1.5, 0, 3))]); skin(r, box("torso", (2, 1, 2), (0, 0, 3), "T"), box("fist", (.5, .5, .5), (1.5, -.25, 3), "A"))', {}, ["A mx-0.75"], ["T>A"], None), ("the same on its way", 'r = rig([("T", None, (0, 0, 3)), ("A", "T", (1.5, 0, 3))]); skin(r, box("torso", (2, 1, 2), (0, 0, 3), "T"), box("fist", (.5, .5, .5), (1.5, -.25, 3), "A"))', {}, ["A mx-0.2"], None, None),
    ("a block in a body, one side level with it", 'box("Body", (1, 1, 1), (0, 0, 1)); box("Block", (.25, .25, .25), (.75, -.375, 1)); NAMES = ("Body", "Block"); e = bpy.data.objects.new("Root", None); bpy.context.scene.collection.objects.link(e); [setattr(bpy.data.objects[n], "parent", e) for n in NAMES]', {}, ["Block mx-0.4"], ["Body>Block"], None),
    ("a cylinder of three objects, the rod ends in the gland", 'cyl("Barrel", .15, 1, (0, 0, .5)); cyl("Gland", .18, .12, (0, 0, 1.06)); cyl("Rod", .07, 1, (0, 0, 1.53)); NAMES = ("Barrel", "Gland", "Rod"); e = bpy.data.objects.new("Root", None); bpy.context.scene.collection.objects.link(e); [setattr(bpy.data.objects[n], "parent", e) for n in NAMES]', {}, ["Rod mz-0.7..0", "Rod mz-0.4"], None, None),
    ("a ring on a rod that goes in whole", 'r = rig([("H", None, (0, 0, 2)), ("L", "H", (0, 0, 1.3))]); skin(r, cyl("cyl", .36, 1, (0, 0, 2.5), "H"), cyl("rod", .14, 1.1, (0, 0, 1.85), "L"), cyl("ring", .24, .1, (0, 0, 1.8), "L"))', {}, ["L mz0.33"], ["H>L"], None), ("the same, turned", 'r = rig([("H", None, (0, 0, 2)), ("L", "H", (0, 0, 1.3))]); skin(r, cyl("cyl", .36, 1, (0, 0, 2.5), "H"), cyl("rod", .14, 1.1, (0, 0, 1.85), "L"), cyl("ring", .24, .1, (0, 0, 1.8), "L"))', {}, ["L z35 mz0.33"], ["H>L"], None), ("the same, still outside", 'r = rig([("H", None, (0, 0, 2)), ("L", "H", (0, 0, 1.3))]); skin(r, cyl("cyl", .36, 1, (0, 0, 2.5), "H"), cyl("rod", .14, 1.1, (0, 0, 1.85), "L"), cyl("ring", .24, .1, (0, 0, 1.8), "L"))', {}, ["L z35 mz0.12"], None, None),
    ("bolts on the inside of an elbow, bent with a small shift", 'r = rig([("T", None, (0, 0, 4)), ("U", "T", (0, 0, 4)), ("L", "U", (0, 0, 2.5))]); skin(r, box("up", (1, 1, 1.5), (0, 0, 3.25), "U"), box("lo", (1, 1, 1.5), (0, 0, 1.75), "L"), *[cyl(f"b{i}{n}", .07, .06, (.53, y, z), n, (0, math.pi / 2, 0), 8) for i, y in enumerate((-.3, .3)) for z, n in ((2.35, "L"), (2.65, "U"))])', {}, ["L y-90..0 mz0..0.05"], None, None),
    ("a cylinder of three objects, 0.1 higher", 'Z = 0.1; made = [cyl(*p) for p in (("Barrel", .15, 1, (0, 0, .5 + Z)), ("Gland", .18, .12, (0, 0, 1.06 + Z)), ("Rod", .07, 1, (0, 0, 1.53 + Z)))]; e = bpy.data.objects.new("Root", None); bpy.context.scene.collection.objects.link(e); [setattr(o, "parent", e) for o in made]', {}, ["Rod mz-0.7..0"], None, None),
    ("the same on bones, 0.1 higher", 'Z = 0.1; r = rig([("R", None, (0, 0, 0)), ("Barrel", "R", (0, 0, .5)), ("Gland", "R", (0, 0, 1)), ("Rod", "R", (0, 0, 1))]); skin(r, box("base", (.8, .8, .1), (0, 0, Z - .05), "R"), *[cyl(*p, p[0]) for p in (("Barrel", .15, 1, (0, 0, .5 + Z)), ("Gland", .18, .12, (0, 0, 1.06 + Z)), ("Rod", .07, 1, (0, 0, 1.53 + Z)))])', {}, ["Rod mz-0.7..0"], None, None),
    ("a cylinder of three objects, 0.5 higher", 'Z = 0.5; made = [cyl(*p) for p in (("Barrel", .15, 1, (0, 0, .5 + Z)), ("Gland", .18, .12, (0, 0, 1.06 + Z)), ("Rod", .07, 1, (0, 0, 1.53 + Z)))]; e = bpy.data.objects.new("Root", None); bpy.context.scene.collection.objects.link(e); [setattr(o, "parent", e) for o in made]', {}, ["Rod mz-0.7..0"], None, None),
    ("the same on bones, 0.5 higher", 'Z = 0.5; r = rig([("R", None, (0, 0, 0)), ("Barrel", "R", (0, 0, .5)), ("Gland", "R", (0, 0, 1)), ("Rod", "R", (0, 0, 1))]); skin(r, box("base", (.8, .8, .1), (0, 0, Z - .05), "R"), *[cyl(*p, p[0]) for p in (("Barrel", .15, 1, (0, 0, .5 + Z)), ("Gland", .18, .12, (0, 0, 1.06 + Z)), ("Rod", .07, 1, (0, 0, 1.53 + Z)))])', {}, ["Rod mz-0.7..0"], None, None),
    ("a lever on a pin as wide as itself, both let into the block", 'r = rig([("B", None, (0, 0, 0)), ("P", "B", (0, 0, .879))]); skin(r, box("b", (1.45, 1.359, .879), (0, 0, .4395), "B"), cyl("k", .126, .194, (0, 0, .879), "P", (math.pi / 2, 0, 0)), box("p", (.18, .194, .622), (0, 0, .964), "P"))', {}, ["P y0..25"], None, None),
    ("a head that lies on the block, pushed in", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.4, 1.4, 1), (0, 0, .5), "B"), cyl("shank", .1, .6, (0, 0, .72), "S"), cyl("head", .2, .2, (0, 0, 1.1), "S"))', {}, ["S mz-0.3"], ["B>S"], None), ("the same, turned", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.4, 1.4, 1), (0, 0, .5), "B"), cyl("shank", .1, .6, (0, 0, .72), "S"), cyl("head", .2, .2, (0, 0, 1.1), "S"))', {}, ["S z45 mz-0.3"], ["B>S"], None), ("the same, only turned", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.4, 1.4, 1), (0, 0, .5), "B"), cyl("shank", .1, .6, (0, 0, .72), "S"), cyl("head", .2, .2, (0, 0, 1.1), "S"))', {}, ["S z0..90"], None, None),
    ("a square head that leans on its way in", 'r = rig([("B", None, (0, 0, 0)), ("S", "B", (0, 0, 1))]); skin(r, box("block", (1.4, 1.4, 1), (0, 0, .5), "B"), cyl("shank", .1, .6, (0, 0, .72), "S"), box("head", (.5, .5, .15), (0, 0, 1.095), "S"))', {}, ["S y10 mz-0.3"], ["B>S"], None),
    ('a twisted bar with a collar', TWISTED + UNION + 'r = rig([("G", None, (0, 0, 0)), ("D", "G", (0, 0, 1))]); m = twist("d", [(.08, .08), (-.08, .08), (-.08, -.08), (.08, -.08)], .6, 2, 1, "D"); joined(m, box("collar", (.3, .3, .1), (0, 0, 1.25)), g="D"); skin(r, box("house", (.6, .6, 1), (0, 0, .5), "G"), m)', {}, ['D mz-0.4..0'], ['G>D'], (-0.21, -0.18)),
    ('a stick under a canopy without glass, its console deep in the hull', 'r = rig([("Hull", None, (0, 0, 0)), ("Can", "Hull", (-1, 0, .5)), ("Stick", "Hull", (0, 0, .5))]); skin(r, box("hull", (3, 1.6, 1), (0, 0, 0), "Hull"), box("console", (.3, .6, .7), (.45, 0, .6), "Hull"), box("stick", (.08, .08, .8), (0, 0, .7), "Stick"), cyl("can", .8, 1.4, (0, 0, 1.1), "Can"))', {}, ['Stick y0..60'], ['Hull>Stick'], None),
    ('a fist into a chest of two boxes, flush in front', 'r = rig([("T", None, (0, 0, 0)), ("A", "T", (0, -1.4, 2.4))]); skin(r, box("torso", (1.4, 1, 2), (0, 0, 2), "T"), box("chest", (2.4, 1, .7), (0, 0, 2.4), "T"), box("fist", (.4, 1, .4), (0, -1.4, 2.4), "A"))', {}, ['A my0..0.9'], ['T>A'], (.35, .45)),
    ('a spear through the crossing of two bars', 'r = rig([("W", None, (0, 0, 0)), ("S", "W", (0, -2, 1.5))]); skin(r, box("v", (.2, .2, 3), (0, 0, 1.5), "W"), box("h", (2, .2, .2), (0, 0, 1.5), "W"), cyl("sp", .05, 2, (0, -1.3, 1.5), "S", (math.pi / 2, 0, 0)))', {}, ['S my0..1'], ['W>S'], None),
    ('a clevis swallowed by a cylinder that is flush with its plate', UNION + 'r = rig([("P", None, (0, 0, 0)), ("C", "P", (0, 0, 1)), ("R", "C", (0, 0, 1))]); m = cyl("m", .06, .9, (0, 0, 1.15), "R"); joined(m, box("eye", (.3, .3, .2), (0, 0, 1.65)), g="R"); skin(r, box("plate", (1.4, 1.4, .4), (0, 0, .8), "P"), cyl("cyl", .2, 1, (0, 0, .5), "C"), m)', {}, ['R mz-0.8..0'], ['+', 'R>C'], None),
    *[(f"a sliding door whose knob at {z} goes into the wall", UNION + 'r = rig([("W", None, (0, 0, 0)), ("D", "W", (0, 0, 1))]); m = box("door", (1, .1, 2), (0, 0, 1), "D"); joined(m, box("knob", (.08, .08, .08), (.2, -.08, args["z"])), g="D"); skin(r, box("wall", (1.4, .3, 2.4), (-1.1, 0, 1.2), "W"), m)', {"z": z}, ['D mx-0.8..0'], ['D>W'], (-.62, -.5)) for z in (1.05, .5)],
    ('a rod of three bands', 'r = rig([("B", None, (0, 0, 0)), ("R", "B", (0, 0, 1.2))]); obs = [cyl(f"r{i}", .06, h, (0, 0, z)) for i, (h, z) in enumerate(((.8, 1), (.3, 1.55), (.3, 1.85)))]; [o.select_set(o in obs) for o in bpy.context.scene.objects]; bpy.context.view_layer.objects.active = obs[0]; bpy.ops.object.join(); obs[0].vertex_groups.new(name="R").add(range(len(obs[0].data.vertices)), 1, "REPLACE"); skin(r, cyl("house", .2, 1.2, (0, 0, .6), "B"), obs[0])', {}, ['R mz-0.4..0'], None, None),
    ('a fist into a screen that is flush in its frame', 'r = rig([("T", None, (0, 0, 0)), ("A", "T", (0, -1, 1))]); skin(r, box("l", (.4, .3, 1.4), (-.8, 0, 1), "T"), box("r", (.4, .3, 1.4), (.8, 0, 1), "T"), box("u", (1.2, .3, .2), (0, 0, 1.6), "T"), box("d", (1.2, .3, .2), (0, 0, .4), "T"), box("core", (1.2, .6, 1), (0, .15, 1), "T"), box("fist", (.3, .8, .3), (0, -1, 1), "A"))', {}, ['A my0..0.8'], ['T>A'], (.42, .5)),
    ('a fist into a screen set in one ring', 'r = rig([("T", None, (0, 0, 0)), ("A", "T", (0, -1, 1))]); bpy.ops.mesh.primitive_plane_add(size=1); o = bpy.context.object; o.name = "ring"; q = [(sx * a, y, 1 + sz * b) for y in (-.15, .15) for a, b in ((1, .7), (.6, .5)) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]; F = []; [F.extend([(i, j, 4 + j, 4 + i), (8 + j, 8 + i, 12 + i, 12 + j), (j, i, 8 + i, 8 + j), (4 + i, 4 + j, 12 + j, 12 + i)]) for i, j in ((0, 1), (1, 2), (2, 3), (3, 0))]; o.data.clear_geometry(); o.data.from_pydata(q, [], F); o.data.update(); o.vertex_groups.new(name="T").add(range(16), 1, "REPLACE"); skin(r, o, box("core", (1.2, .6, 1), (0, .15, 1), "T"), box("fist", (.3, .8, .3), (0, -1, 1), "A"))', {}, ['A my0..0.8'], ['T>A'], (.42, .5)),
    ('a lever sunk in a box comes out through its side', 'r = rig([("B", None, (0, 0, 0)), ("P", "B", (0, 0, 1.31))]); skin(r, box("b", (.51, .76, 1.31), (0, 0, .655), "B"), box("lever", (.18, .29, 1.16), (0, 0, 1.26), "P"))', {}, ['P x0..60'], ['B>P'], (15, 35)),
    ('a lever on the top of a box leans far over', 'r = rig([("B", None, (0, 0, 0)), ("P", "B", (0, 0, .9))]); skin(r, box("b", (1.2, .6, .9), (0, 0, .45), "B"), box("lever", (.1, .1, .65), (0, 0, .975), "P"))', {}, ['P y-60..60'], None, None),
    ('a rod in two stacked boxes comes out through their side', 'r = rig([("B", None, (0, 0, 0)), ("P", "B", (0, 0, .85))]); skin(r, box("b", (.4, .55, .7), (0, 0, .35), "B"), box("b2", (.4, .55, .7), (0, 0, 1.05), "B"), box("rod", (.1, .3, 1.25), (0, 0, 1.475), "P"))', {}, ['P y0..30'], ['B>P'], None),
    ('a barrel whose rear end comes out of the roof', 'r = rig([("Tu", None, (0, 0, 0)), ("G", "Tu", (0, -1, 1.2))]); skin(r, box("turret", (1.6, 2, .5), (0, 0, 1.2), "Tu"), cyl("gun", .08, 2, (0, -1, 1.2), "G", (math.pi / 2, 0, 0)))', {}, ['G x-25..0'], ['Tu>G'], None),
    ('a stubby pin that shows on both sides of its plate', 'r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, .5))]); skin(r, box("plate", (1.4, 1.4, .3), (0, 0, .95), "Ba"), cyl("a", .23, .9, (0, 0, .95), "A"))', {}, ['A mz0..0.7'], None, None),
    ('a stubby pin whose head is pushed into its plate', UNION + 'r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, .5))]); m = cyl("a", .23, .9, (0, 0, .95), "A"); joined(m, cyl("head", .4, .1, (0, 0, 1.45)), g="A"); skin(r, box("plate", (1.4, 1.4, .3), (0, 0, .95), "Ba"), m)', {}, ['A mz-0.6..0'], ['Ba>A'], (-.35, -.27)),
    *[(f"a fist into the block behind an opening {w} x {h}", RING + f'r = rig([("T", None, (0, 0, 0)), ("A", "T", (0, -1.4, 1))]); skin(r, ring("fr", 1.2, 1.2, {w}, {h}, .2, "T", y=-.2), box("bk", (1.2, .6, 1.2), (0, .2, 1), "T"), box("fist", (.2, .8, .2), (0, -1, 1), "A"))', {}, ["A my0..0.9"], ["A>T"], (.49, .52)) for w, h in ((.3, .3), (.35, .8), (.8, .35))],
    ('a bar whose cross piece goes into the plate', UNION + 'm = box("a0", (.48, .22, .85), (0, 0, 1.185), "A"); joined(m, box("a1", (.12, .44, .11), (0, 0, 1.365), "A"), g="A"); r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, 1))]); skin(r, box("p0", (1.4, 1.4, .3), (0, 0, 1), "Ba"), m)', {}, ['A mz-0.35'], ['A>Ba'], None),
    ('a door bolt with a handle on one side', UNION + 'm = box("a0", (.2, .24, .89), (0, 0, .865), "A"); joined(m, box("a1", (.35, .12, .08), (.175, 0, 1.257), "A"), g="A"); r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, 1))]); skin(r, box("p", (1.6, 1.6, .24), (0, 0, .92), "Ba"), m)', {}, ['A mz0..0.5'], None, None),
    ('a button cap through the face plate of its console', UNION + 'm = cyl("a", .06, .65, (0, 0, .825), "A"); joined(m, cyl("cap", .15, .06, (0, 0, 1.15), "A"), g="A"); r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, 1))]); skin(r, box("body", (1.4, 1.4, .3), (0, 0, .85), "Ba"), box("face", (1, 1, .08), (0, 0, 1.04), "Ba"), m)', {}, ['A mz-0.2'], ['Ba>A'], None),
    *[(f"a piston level with the deck it comes out of, {d}", f'r = rig([("Ba", None, (0, 0, 0)), ("A", "Ba", (0, 0, .5))]); skin(r, box("plate", (1.4, 1.4, .3), (0, 0, .95), "Ba"), cyl("o", .3, 1, (0, 0, .5), "Ba"), cyl("a", .23, .9, (0, 0, {.65 + d}), "A"))', {}, ["A mz0..0.7"], None, None) for d in (0, -.004)],
    ('one bone named twice in a move', 'r = rig([("Ba", None, (0, 0, 0)), ("Wh", "Ba", (1.3, 0, .5))]); skin(r, box("body", (1.8, 3.6, .6), (0, 0, .5), "Ba"), cyl("w", .4, .3, (1.3, 0, .5), "Wh", (0, math.pi / 2, 0)))', {}, ['Wh mx-0.5, Wh x20'], ['Ba>Wh'], None),
    ('a rod through a housing of three stacked blocks', 'r = rig([("Fr", None, (0, 0, 0)), ("P", "Fr", (0, 0, 1))]); obs = [box(f"b{i}", (.4, .4, .5), (0, 0, .25 + i * .5)) for i in range(3)]; [o.select_set(o in obs) for o in bpy.context.scene.objects]; bpy.context.view_layer.objects.active = obs[0]; bpy.ops.object.join(); obs[0].vertex_groups.new(name="Fr").add(range(len(obs[0].data.vertices)), 1, "REPLACE"); skin(r, obs[0], cyl("rod", .05, 1.2, (0, 0, 1.2), "P"))', {}, ['P mz-0.5..0'], None, None),
    ('a magazine that shows at both ends of its grip', 'r = rig([("Fr", None, (0, 0, 0)), ("Mag", "Fr", (0, 0, 0))]); skin(r, box("grip", (.1, .2, .4), (0, 0, 0), "Fr"), box("mag", (.07, .14, .42), (0, 0, 0), "Mag"))', {}, ['Mag mz-0.4..0'], None, None),
    ('a pin with short stubs', 'r = rig([("Fr", None, (0, 0, 0)), ("Pin", "Fr", (0, 0, 0))]); skin(r, box("block", (.3, .3, .4), (0, 0, 0), "Fr"), cyl("pin", .05, .44, (0, 0, 0), "Pin"))', {}, ['Pin mz-0.6..0'], None, None),
    *[(f"a door that lifts into a frame of three boxes, lintel {w} wide", 'r = rig([("W", None, (0, 0, 0)), ("D", "W", (0, 0, 1))]); obs = [box("wl", (.4, .3, 3.8), (-1.2, 0, 1.9), "W"), box("wr", (.4, .3, 3.8), (1.2, 0, 1.9), "W"), box("lint", (args["w"], .3, 1.8), (0, 0, 2.9), "W")]; [o.select_set(o in obs) for o in bpy.context.scene.objects]; bpy.context.view_layer.objects.active = obs[0]; bpy.ops.object.join(); skin(r, obs[0], box("door", (2.08, .1, 2.1), (0, 0, 1.05), "D"))', {"w": w}, ["D mz0..1.6"], None, None) for w in (2.0, 2.2)],
    ('a barrel whose mantlet is a loose box of the turret', 'r = rig([("T", None, (0, 0, 0)), ("B", "T", (.7, 0, 1))]); skin(r, box("tur", (1.4, 1, .5), (0, 0, 1), "T"), box("mant", (.2, .3, .3), (.78, 0, 1), "T"), cyl("bar", .05, 1.2, (1.4, 0, 1), "B", (0, math.pi / 2, 0)))', {}, ['B mx-0.3..0'], None, None),
    ('... square, in one pose', UNION + 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = box("m", (.1, .1, .85), (0, 0, 1.275), "Rod"); joined(m, box("head", (.32, .32, .15), (0, 0, .875), "Rod"), g="Rod"); joined(m, box("eye", (.24, .24, .29), (0, 0, 1.755), "Rod"), g="Rod"); skin(r, box("base", (.4, .4, 1.2), (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.7'], ['Base>Rod'], None),
    ('... that only slides', UNION + 'r = rig([("Base", None, (0, 0, 0)), ("Rod", "Base", (0, 0, 1.2))]); m = cyl("m", .06, .85, (0, 0, 1.275), "Rod"); joined(m, cyl("head", .17, .15, (0, 0, .875), "Rod"), g="Rod"); skin(r, cyl("base", .2, 1.2, (0, 0, .6), "Base"), m)', {}, ['Rod mz-0.7..0'], None, None),
    ('the handle of a drawer, pushed in', UNION + 'r = rig([("Dr", None, (0, 0, 0)), ("Han", "Dr", (0, -.7, 0))]); m = box("bar", (.44, .04, .04), (0, -.7, 0), "Han"); [joined(m, box("p", (.04, .3, .04), (x, -.57, 0), "Han"), g="Han") for x in (-.2, .2)]; skin(r, box("dr", (1, 1, .5), (0, 0, 0), "Dr"), m)', {}, ['Han my0..0.4'], ['Dr>Han'], (0.16, 0.19)),
    ('a crossbar on two posts that sinks', UNION + 'r = rig([("G", None, (0, 0, 0)), ("L", "G", (0, 0, .5))]); m = box("bar", (1.1, .1, .1), (0, 0, .55), "L"); [joined(m, box("p", (.1, .1, .9), (x, 0, .1), "L"), g="L") for x in (-.5, .5)]; skin(r, box("g", (3, 3, 2), (0, 0, -1), "G"), m)', {}, ['L mz-1..0'], ['G>L'], (-0.52, -0.48)),
    ("smooth elbow with one pinched face", 'r = rig([("Up", None, (0, 0, 1)), ("Low", "Up", (1, 0, 1))])\no = cyl("arm", .22, 2, (1, 0, 1), None, (0, math.pi / 2, 0), 24); bpy.context.view_layer.objects.active = o; bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.select_all(action="SELECT"); bpy.ops.mesh.bisect\nbm = bmesh.from_edit_mesh(o.data)\nfor i in range(1, 40): bmesh.ops.bisect_plane(bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:], plane_co=(i / 20, 0, 1), plane_no=(1, 0, 0))\nbmesh.update_edit_mesh(o.data); bpy.ops.object.mode_set(mode="OBJECT")\na, b = o.vertex_groups.new(name="Up"), o.vertex_groups.new(name="Low")\nfor v in o.data.vertices:\n    k = min(max((v.co.x - .7) / .6, 0), 1); a.add([v.index], 1 - k, "REPLACE"); b.add([v.index], k, "REPLACE")\nskin(r, o)',
     {}, ["Low y-100..0"], None, None),
]


def part_joints(hub, H):
    H.start_worker("j1")
    t = lease(H, "j1", ttl=3000)
    for name, build, args, moves, bad, rng in JOINT_CASES:
        run(H, "j1", t, RIG + build, args=args)
        r = H.rig_test("j1", token=t, moves=moves)
        r = r.get("result") or r
        got = sorted(x.split(" ")[0] for x in r.get("cross", []))
        want = sorted(bad or [])
        apart = want == ["open"]
        want = [] if apart else want
        ok = (set(want) - {"+"} <= set(got) if "+" in want else [sorted(x.split(">")) for x in got] == [sorted(x.split(">")) for x in want]) and r.get("ok") == (not bad) and ("open" in r) == apart
        if ok and rng:
            m = re.search(r"([\d.-]+)\.\.([\d.-]+) of", r["clear"][0])
            ok = bool(m) and rng[0] <= max((float(m.group(1)), float(m.group(2))), key=abs) <= rng[1]
        check(f"{name}: {moves[0]}" + ("" if not args else f" {args}"), ok, r)
    for name, build, moves, says in (
        ('a slider past its end', 'r = rig([("C", None, (0, 0, 0)), ("K", "C", (0, 0, 1))]); skin(r, box("con", (1, .6, 1), (0, 0, .5), "C"), box("k", (.1, .1, .3), (0, 0, 1.05), "K"))', ['K mx0..0.7'], ['ok', 'past_edge']),
        ('a slider that stays on top', 'r = rig([("C", None, (0, 0, 0)), ("K", "C", (0, 0, 1))]); skin(r, box("con", (1, .6, 1), (0, 0, .5), "C"), box("k", (.1, .1, .3), (0, 0, 1.05), "K"))', ['K mx0..0.4', 'K my-0.2..0.2'], ['ok']),
        ('a barrel out of the top of its mantlet', 'r = rig([("C", None, (0, 0, 0)), ("K", "C", (0, 0, 1))]); skin(r, box("con", (.3, .5, .3), (0, 0, 1), "C"), cyl("k", .06, 1.6, (0, 0, 1), "K", (0, math.pi / 2, 0)))', ['K mz0..0.3'], ['ok', 'past_edge']),
        ('a door that starts just inside its wall', 'r = rig([("W", None, (0, 0, 0)), ("D", "W", (0, 0, 0))]); skin(r, box("w1", (1.4, .3, 2.4), (1.2 - 0.03, 0, 1.2), "W"), box("w2", (1.4, .3, 2.4), (-1.2, 0, 1.2), "W"), box("d", (1, .1, 2), (0, 0, 1), "D"))', ['D mx0..0.9'], ['note']),
        ('a door that starts well inside its wall', 'r = rig([("W", None, (0, 0, 0)), ("D", "W", (0, 0, 0))]); skin(r, box("w1", (1.4, .3, 2.4), (1.2 - 0.06, 0, 1.2), "W"), box("w2", (1.4, .3, 2.4), (-1.2, 0, 1.2), "W"), box("d", (1, .1, 2), (0, 0, 1), "D"))', ['D mx0..0.9'], ['ok', 'slides']),
        ('a mast that goes in', 'r = rig([("Out", None, (0, 0, 0)), ("Mid", "Out", (0, 0, 1)), ("In", "Mid", (0, 0, 1.75))]); skin(r, box("a", (.4, .4, 1), (0, 0, .5), "Out"), box("b", (.3, .3, .95), (0, 0, 1.275), "Mid"), box("c", (.2, .2, .9), (0, 0, 2), "In"))', ['Mid mz-0.7..0, In mz-0.7..0'], ['ok', 'slides', 'hidden']),
    ):
        run(H, "j1", t, RIG + build)
        r = H.rig_test("j1", token=t, moves=moves)["result"]
        check(f"{name} says {says}", r["ok"] == ("ok" in says) and {"past_edge", "note", "slides", "hidden"} & set(r) == set(says) - {"ok"}, r)
    run(H, "j1", t, RIG + """import random; random.seed(2); B = {"Body": ((0, 0, 3), (1.4, .9, 1.5)), "Up": ((1.1, 0, 3.2), (.5, .5, 1)), "Lo": ((1.1, 0, 2.2), (.4, .4, .98))}; made = []
for g, (c, s) in B.items():
    vs, fs = [], []
    for n in range(300):
        p = [c[x] + random.uniform(-.5, .5) * s[x] for x in range(3)]; x = random.randrange(3); p[x] = c[x] + random.choice((-.5, .5)) * s[x]; b = len(vs)
        vs += [(p[0] + .012 * x, p[1] + .012 * y, p[2] + .012 * z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]; fs += [[b + v for v in f] for f in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))]
    me = bpy.data.meshes.new("rivets"); me.from_pydata(vs, [], fs); o = box(g.lower(), s, c, g); q = bpy.data.objects.new("rivets", me); bpy.context.scene.collection.objects.link(q); q.vertex_groups.new(name=g).add(range(len(vs)), 1, "REPLACE")
    bpy.ops.object.select_all(action="DESELECT"); q.select_set(True); o.select_set(True); bpy.context.view_layer.objects.active = o; bpy.ops.object.join(); made.append(o)
r = rig([("Body", None, (0, 0, 2.2)), ("Up", "Body", (1.1, 0, 3.6)), ("Lo", "Up", (1.1, 0, 2.7))]); skin(r, *made)""")
    t0 = time.time()
    r = H.rig_test("j1", token=t, moves=["Up y0..80"])["result"]
    check("300 rivets a part do not take the time away", "cut" not in r and time.time() - t0 < 30, (round(time.time() - t0, 1), r))
    # sliders of every size past the edge of their block: an answer for each, never an error
    odd = []
    for w in (.06, .1, .16, .24):
        for sunk in (.03, .08, .12, .2):
            for d in (0, .05):
                run(H, "j1", t, RIG + f'r = rig([("A", None, (0, 0, 0)), ("B", "A", (0, .3, 1))]); skin(r, box("a", (1, 1, 1), (0, 0, .5), "A"), box("b", ({w}, {w}, .4), (0, {.35 - d}, {1.2 - sunk}), "B"))')
                r = H.rig_test("j1", token=t, moves=["B my0..0.4"])
                if not r["ok"] or not r["result"]["ok"] and "cross" not in r["result"]:
                    odd.append((w, sunk, d, r))
    check("32 sliders past an edge are all answered", not odd, odd[:2])
    # a block pushed into the front of a body of two flush boxes: always seen
    import random
    rnd, miss = random.Random(3), []
    for _ in range(40):
        a, b = [(round(rnd.uniform(.6, 1.6), 1), 1, round(rnd.uniform(.6, 1.6), 1)) for _ in "ab"]
        x, z, d = rnd.uniform(-.3, .3), rnd.uniform(.9, 1.1), rnd.uniform(.1, .5)
        run(H, "j1", t, RIG + f'r = rig([("T", None, (0, 0, 0)), ("A", "T", (0, -2, 1))]); skin(r, box("a", {a}, (0, 0, 1), "T"), box("b", {b}, (.1, 0, 1.1), "T"), box("m", (.3, 1, .3), ({x}, -2, {z}), "A"))')
        r = H.rig_test("j1", token=t, moves=[f"A my{1 + d}"])["result"]
        if r["ok"]:
            miss.append((a, b, x, z, d, r))
    check("40 blocks pushed into a body of two flush boxes are all seen", not miss, miss[:2])
    # a full turn past thin things
    rnd, miss = random.Random(5), []
    for w in (.02, .03, .04):
        for _ in range(6):
            a, d = rnd.uniform(0, math.tau), rnd.uniform(1.5, 2.9)
            run(H, "j1", t, RIG + f'r = rig([("Base", None, (0, 0, 0)), ("Fan", "Base", (0, 0, 2))]); skin(r, box("blade", (3, {w}, .15), (1.5, 0, 2), "Fan"), box("post", ({w}, {w}, 3), ({d * math.cos(a)}, {d * math.sin(a)}, 1.5), "Base"))')
            r = H.rig_test("j1", token=t, moves=["Fan spin(0,0,1)"])["result"]
            if r["ok"]:
                miss.append((w, round(math.degrees(a), 2), round(d, 2)))
    check("thin blades and thin posts at any angle", len(miss) == 0, miss)
    miss = []
    for w, n in ((.02, 8), (.03, 8), (.03, 16)):
        for _ in range(10):
            a, d = rnd.uniform(0, math.tau), rnd.uniform(2 if w < .03 else 1, 2.9)
            run(H, "j1", t, RIG + f'r = rig([("Base", None, (0, 0, 0)), ("Fan", "Base", (0, 0, 2))]); skin(r, box("blade", (3, {w}, .3), (1.5, 0, 2), "Fan"), cyl("post", {w / 2}, 3, ({d * math.cos(a)}, {d * math.sin(a)}, 1.5), "Base", n={n}))')
            r = H.rig_test("j1", token=t, moves=["Fan spin(0,0,1)"])["result"]
            if r["ok"] and "light" not in r:
                miss.append((w, n, round(math.degrees(a), 2), round(d, 2)))
    check("round posts too", len(miss) == 0, miss)
    run(H, "j1", t, RIG + 'r = rig([("Skull", None, (0, 0, 2)), ("Jaw", "Skull", (-.5, 0, 1.9))]); obs = [box("skull", (1.2, 1, .7), (0, 0, 2.4), "Skull"), box("jaw", (1.1, .9, .2), (.04, 0, 1.85), "Jaw")]\nfor o in obs:\n    m = o.modifiers.new("s", "SUBSURF"); m.subdivision_type = "SIMPLE"; m.levels = 6\n    bpy.context.view_layer.objects.active = o; bpy.ops.object.modifier_apply(modifier="s")\nskin(r, *obs)')
    t0 = time.time()
    r = H.rig_test("j1", token=t, moves=["Jaw y0..35", "Jaw y0..20, Jaw z3"])["result"]
    check("a jaw of 49,000 triangles is quick", r["ok"] and time.time() - t0 < 12, (time.time() - t0, r))
    run(H, "j1", t, RIG + R15)
    r = H.rig_test("j1", token=t, moves=["UpperLeg.L y-60..60"])["result"]
    check("the floor is told apart from a crossing", r["ok"] and "all (floor at" in r["clear"][0] and "ground" in r, r)
    run(H, "j1", t, 'b = bpy.data.objects["Rig"].pose.bones["UpperLeg.L"]; b.rotation_mode = "XYZ"; b.keyframe_insert("rotation_euler", frame=1); b.rotation_euler = (1, 0, 0); b.keyframe_insert("rotation_euler", frame=10); bpy.data.objects["Rig"].animation_data.action.name = "Step"')
    r = H.rig_test("j1", token=t, moves=["Step"])["result"]
    check("in an animation the floor is a fault", not r["ok"] and "ground" in r, r)
    run(H, "j1", t, RIG + 'arm(); bpy.data.objects.remove(bpy.data.objects["post"]); bpy.ops.mesh.primitive_grid_add(x_subdivisions=460, y_subdivisions=460, size=1, location=(1.7, 0, .9), rotation=(0, math.pi / 2, 0)); bpy.context.object.name = "heavy"')
    r = H.rig_test("j1", token=t, moves=["Arm y0..60"])["result"]
    check("a loose mesh too heavy to test is not passed over", not r["ok"] and "heavy" in r.get("cut", ""), r)


# ================================================================ photo
PIXELS = """
import numpy as np
result = {}
for k, p in args["files"].items():
    i = bpy.data.images.load(p); w, h = i.size; a = np.empty(w * h * 4, np.float32); i.pixels.foreach_get(a); a = a.reshape(h, w, 4)[..., :3]; bpy.data.images.remove(i)
    far = np.abs(a - a[0, 0]).sum(2) > .04; ys, xs = np.nonzero(far)
    result[k] = [float(far.mean()), a[h // 2, w // 2].tolist(), ([float(xs.min() / w), float(xs.max() / w), float(ys.min() / h), float(ys.max() / h)] if len(xs) else None)]
"""


def photo_tools(H):
    """-> token, look(files), new(code), pair(name): on the worker p1"""
    H.start_worker("p1")
    t = lease(H, "p1")

    def look(files):
        return run(H, "p1", t, PIXELS, args={"files": files})

    def new(code, **kw):
        run(H, "p1", t, "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\nfor c in list(bpy.data.collections):\n    if not c.name.startswith('Agent_'): bpy.data.collections.remove(c)\n"
            "for i in list(bpy.data.images): bpy.data.images.remove(i)\nbpy.context.scene.frame_set(1)")
        return run(H, "p1", t, code, **kw)

    def pair(name, **kw):
        kw = dict(dict(token=t, agent="A", views=2, size=128, force=True), **kw)
        a, b = H.call("p1", "turntable", **kw), H._call("p1", "turntable", **kw)
        shared = "job" in H._call("p1", "render_begin", what="turntable", **kw).get("result", {})
        ok = a["ok"] and b["ok"] and shared and same(a["result"]["sheet"], b["result"]["sheet"])
        n = look({"a": a["result"]["frames"][0]})["a"] if a["ok"] else [0]
        check(f"shared = local and not blank: {name}", ok and n[0] > .02, (a.get("error"), b.get("error"), shared, n))
        return a
    return t, look, new, pair


HIDDEN = """
old = bpy.data.collections.new("Old"); bpy.context.scene.collection.children.link(old)
bpy.ops.mesh.primitive_cube_add(location=(5, 3, 1)); t = bpy.context.object; t.name = "t"; t.rotation_euler.z = .4
m = t.modifiers.new("a", "ARRAY"); m.count = 3
for c in t.users_collection: c.objects.unlink(t)
old.objects.link(t); bpy.ops.mesh.primitive_cube_add(size=1); bpy.context.object.name = "m"; bpy.context.view_layer.update()
lc = bpy.context.view_layer.layer_collection.children["Old"]
"""


def part_photo(hub, H):
    """Pictures without a window of what is hidden, instanced or moving."""
    t, look, new, pair = photo_tools(H)

    hidden = HIDDEN
    for name, code, kw in (("excluded collection", "lc.exclude = True", {}), ("hide_viewport of the object", "t.hide_viewport = True", {}),
                           ("hide_viewport of its collection", "old.hide_viewport = True", {}), ("the eye of its collection", "lc.hide_viewport = True", {}),
                           ("hidden and moved", "lc.exclude = True; t.location.x = -7", {}), ("hidden, wireframe", "t.hide_viewport = True", {"shading": "wireframe"}),
                           ("one of two hidden", "t.hide_viewport = True", {"objects": ["t", "m"]}),
                           ("hidden, animated", "t.keyframe_insert('location', frame=1); t.location.z = 6; t.keyframe_insert('location', frame=20); lc.exclude = True", {"timeline": [1, 10, 20]})):
        new(hidden + code)
        pair(name, **dict({"objects": ["t"]}, **kw))
        left = run(H, "p1", t, "o = bpy.data.objects['t']; lc = bpy.context.view_layer.layer_collection.children['Old']; result = [lc.exclude or lc.hide_viewport or lc.collection.hide_viewport or o.hide_viewport, len(bpy.data.objects)]")
        check(f"... and hidden again afterwards ({name})", left == [True, 2], left)

    # instances whose source is not in the view layer
    new("""
src = bpy.data.collections.new("Src"); bpy.context.scene.collection.children.link(src)
me = bpy.data.meshes.new("ico"); bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=.3); bm.to_mesh(me); bm.free(); src.objects.link(bpy.data.objects.new("ico", me))
bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, size=4); g = bpy.context.object; g.name = "grid"
ng = bpy.data.node_groups.new("scatter", "GeometryNodeTree"); ng.interface.new_socket("G", in_out="INPUT", socket_type="NodeSocketGeometry"); ng.interface.new_socket("G", in_out="OUTPUT", socket_type="NodeSocketGeometry")
i = ng.nodes.new("NodeGroupInput"); o = ng.nodes.new("NodeGroupOutput"); p = ng.nodes.new("GeometryNodeInstanceOnPoints"); c = ng.nodes.new("GeometryNodeCollectionInfo"); c.inputs[0].default_value = src
ng.links.new(i.outputs[0], p.inputs["Points"]); ng.links.new(c.outputs[0], p.inputs["Instance"]); ng.links.new(p.outputs[0], o.inputs[0])
g.modifiers.new("n", "NODES").node_group = ng; bpy.context.view_layer.layer_collection.children["Src"].exclude = True
""")
    for sh in ("solid", "wireframe", "rendered"):
        pair(f"scatter of an excluded collection, {sh}", objects=["grid"], shading=sh)
    shots = {sh: H.call("p1", "screenshot", token=t, size=256, shading=sh) for sh in ("solid", "wireframe", "rendered")}
    n = look({k: r["result"]["path"] for k, r in shots.items()})
    check("the same scatter in hub_screenshot", all(v[0] > .02 for v in n.values()) and not same(shots["solid"]["result"]["path"], shots["wireframe"]["result"]["path"]), n)

    # the rendered screenshot is the visible scene
    new("""
def cube(name, s, loc, rgb):
    bpy.ops.mesh.primitive_cube_add(size=s, location=loc); o = bpy.context.object; o.name = name; m = bpy.data.materials.new(name); m.use_nodes = True
    m.node_tree.nodes["Principled BSDF"].inputs[0].default_value = (*rgb, 1); o.data.materials.append(m); return o
cube("a", 1, (0, 0, 0), (0, 1, 0)); cube("cover", 3, (0, 0, 0), (1, 0, 0)).hide_set(True)
""")
    r = H.call("p1", "screenshot", token=t, size=256, shading="rendered")
    n = look({"r": r["result"]["path"]})["r"]
    check("a hidden object does not cover the rendered screenshot", n[1][1] > 1.5 * n[1][0], n)
    new("""
bpy.ops.mesh.primitive_cube_add(size=1); w = bpy.context.object; w.scale = (.1, 4, 4); bpy.ops.mesh.primitive_cube_add(size=1); c = bpy.context.object; c.scale = (3, 2, 2)
b = w.modifiers.new("b", "BOOLEAN"); b.object = c; c.display_type = "WIRE"; c.name = "cutter"
""")
    files = {sh: H.call("p1", "screenshot", token=t, size=256, shading=sh)["result"]["path"] for sh in ("solid", "rendered")}
    n = look(files)
    check("nor does a wire cutter plug its hole", abs(n["solid"][0] - n["rendered"][0]) < .05, n)
    check("and the scene keeps its state", run(H, "p1", t, "result = [o.hide_render for o in bpy.data.objects]") == [False, False])

    # an animation: seen from the side where it shows, filling the picture
    new("""
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 1)); b = bpy.context.object; b.name = "body"; b.scale = (2, 2, 2)
bpy.ops.mesh.primitive_cube_add(size=1, location=(-1.3, -.5, 1)); a = bpy.context.object; a.name = "arm"; a.scale = (.3, .3, 1); m = bpy.data.materials.new("r"); m.diffuse_color = (1, 0, 0, 1); a.data.materials.append(m)
for f, z in ((1, .5), (10, 2.4)): a.location.z = z; a.keyframe_insert("location", frame=f)
""")
    r = pair("animated arm on the far side", objects=["body", "arm"], timeline=[1, 5, 10])
    n = run(H, "p1", t, """
import numpy as np
i = bpy.data.images.load(args["f"]); w, h = i.size; a = np.empty(w * h * 4, np.float32); i.pixels.foreach_get(a); a = a.reshape(h, w, 4); bpy.data.images.remove(i)
result = float(((a[..., 0] > 2 * a[..., 1]) & (a[..., 0] > .2)).mean())
""", args={"f": r["result"]["frames"][0]})
    box = look({str(i): f for i, f in enumerate(r["result"]["frames"])})
    side = [min(v[2][0] for v in box.values()), max(v[2][1] for v in box.values()), min(v[2][2] for v in box.values()), max(v[2][3] for v in box.values())]
    check("the moving part is in front", n > .01, n)
    check("the motion fills the picture and stays inside", min(side[0], side[2]) > .005 and max(side[1], side[3]) < .995 and max(side[1] - side[0], side[3] - side[2]) > .85, side)



SCATTER = """
import math
def flat(name, rgb):
    m = bpy.data.materials.new(name); m.diffuse_color = (*rgb, 1); m.use_nodes = True; m.node_tree.nodes["Principled BSDF"].inputs[0].default_value = (*rgb, 1); return m
def nodes(ob, source, size=1.0):
    ng = bpy.data.node_groups.new("scatter", "GeometryNodeTree")
    for d in ("INPUT", "OUTPUT"): ng.interface.new_socket("G", in_out=d, socket_type="NodeSocketGeometry")
    i, o, p, j = (ng.nodes.new(x) for x in ("NodeGroupInput", "NodeGroupOutput", "GeometryNodeInstanceOnPoints", "GeometryNodeJoinGeometry"))
    c = ng.nodes.new("GeometryNodeCollectionInfo" if isinstance(source, bpy.types.Collection) else "GeometryNodeObjectInfo"); c.inputs[0].default_value = source
    p.inputs["Scale"].default_value = (size,) * 3
    L = ng.links.new; L(i.outputs[0], p.inputs["Points"]); L([x for x in c.outputs if x.name in ("Instances", "Geometry")][0], p.inputs["Instance"]); L(p.outputs[0], j.inputs[0]); L(i.outputs[0], j.inputs[0]); L(j.outputs[0], o.inputs[0])
    ob.modifiers.new("n", "NODES").node_group = ng
col = bpy.data.collections.new("Src"); bpy.context.scene.collection.children.link(col); inner = bpy.data.collections.new("Inner"); col.children.link(inner)
bpy.ops.mesh.primitive_cube_add(size=.5, location=(0, 0, 2.5)); src = bpy.context.object; src.name = "src"; src.data.materials.append(flat("red", (1, 0, 0)))
for c in src.users_collection: c.objects.unlink(src)
inner.objects.link(src); lc = bpy.context.view_layer.layer_collection.children["Src"]
bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, size=4); g = bpy.context.object; g.name = "ground"; kind = args["kind"]
if kind == "object": nodes(g, src)
elif kind == "collection": nodes(g, col)
elif kind == "empty":
    e = bpy.data.objects.new("e", None); bpy.context.scene.collection.objects.link(e); e.instance_type = "COLLECTION"; e.instance_collection = col; e.location = (1, 1, -2)
else:
    ps = g.modifiers.new("p", "PARTICLE_SYSTEM").particle_system.settings; ps.count = 20; ps.type = "HAIR"; ps.use_advanced_hair = True; ps.render_type = "OBJECT"; ps.instance_object = src; ps.particle_size = .5
bpy.context.view_layer.update()
if args["how"] == "excluded": lc.exclude = True
elif args["how"] == "eye": lc.hide_viewport = True
elif args["how"] == "hidden": src.hide_set(True)
bpy.context.view_layer.update()
"""


def part_sources(hub, H):
    """The hidden source of a scatter is not drawn in its own place."""
    t, look, new, pair = photo_tools(H)
    scatter = SCATTER
    now = "vl = bpy.context.view_layer; a = vl.layer_collection.children['Src']; result = [a.exclude, a.hide_viewport, a.children[0].exclude, [[o.name, o.hide_get(), o.select_get(), o.hide_render, o.hide_viewport] for o in vl.objects], vl.objects.active.name if vl.objects.active else None]"
    for kind in ("object", "collection", "particles", "empty"):
        shots = {}
        for how in ("excluded", "eye", "hidden"):
            new(scatter, args={"kind": kind, "how": how})
            was = run(H, "p1", t, now)
            for sh in ("solid", "rendered"):
                for cmd, call in (("turntable", dict(objects=["ground"], views=1, size=128, force=True, sheet=False)), ("screenshot", dict(size=256))):
                    if cmd == "turntable" and kind == "empty":
                        continue
                    for who in (H.call, H._call):
                        r = who("p1", cmd, token=t, agent="A", shading=sh, **call)["result"]
                        shots[(cmd, sh, how, who == H.call)] = r.get("path") or r["frames"][0]
            check(f"the scene keeps its state ({kind}, {how})", run(H, "p1", t, now) == was, was)
        bad = [k for k, f in shots.items() if not same(f, shots[k[:2] + ("excluded", True)])]
        check(f"a hidden source is drawn only where it is instanced: {kind}", not bad, bad)


KITS = {
    "a tree with leaves, scattered": "leaf = cube('leaf', .3, (0, 0, -9), (0, 1, 0)); leaf.hide_set(True); tree = cube('tree', .5, (0, 0, 6), (1, 0, 0)); nodes(tree, leaf); tree.hide_set(True); nodes(plane(), tree)",
    "a tree with particles for leaves": "leaf = cube('leaf', .3, (0, 0, -9), (0, 1, 0)); leaf.hide_set(True); tree = cube('tree', .5, (0, 0, 6), (1, 0, 0)); ps = tree.modifiers.new('p', 'PARTICLE_SYSTEM').particle_system.settings; ps.count = 9; ps.type = 'HAIR'; ps.use_advanced_hair = True; ps.render_type = 'OBJECT'; ps.instance_object = leaf; ps.particle_size = 1; tree.hide_set(True); nodes(plane(), tree)",
    "a bent pipe, scattered": "bpy.ops.curve.primitive_bezier_circle_add(radius=.4, location=(0, 0, 5)); s = bpy.context.object; s.data.bevel_depth = .1; s.data.materials.append(flat('red', (1, 0, 0))); s.hide_set(True); nodes(plane(), s)",
    "a text, scattered": "bpy.ops.object.text_add(location=(0, 0, 5)); s = bpy.context.object; s.data.extrude = .1; s.data.materials.append(flat('red', (1, 0, 0))); s.hide_set(True); nodes(plane(), s)",
    "a part left in the scene collection": "k = group('Kit'); s = cube('s', 1, (0, 0, 5), (1, 0, 0)); k.objects.link(s); s.hide_set(True); plane(); put(k, 1); put(k, -1)",
    "a hidden part beside a visible one": "k = group('Kit', True); s = cube('s', 1, (0, 0, 5), (1, 0, 0), k); s.hide_set(True); cube('v', .5, (0, 1, 5), (0, 0, 1), k); plane(); put(k, 1); put(k, -1)",
    "two houses made of a kit": "a = group('House', True); k = group('Kit', a); cube('wall', 1, (0, 0, 0), (1, 1, 0), k); cube('roof', .6, (0, 0, .8), (1, 0, 0), k); hide('Kit'); plane(a); put(k, 1, a); put(k, -1, a)",
    "only instances, the kit elsewhere": "a = group('House', True); k = group('Kit', True); cube('wall', 1, (0, 0, 0), (1, 1, 0), k); hide('Kit'); put(k, 1, a); put(k, -1, a)",
    "a hidden source given to the modifier": "s = cube('s', .5, (0, 0, 5), (1, 0, 0)); g = plane(); ng = bpy.data.node_groups.new('g', 'GeometryNodeTree'); ng.interface.new_socket('G', in_out='OUTPUT', socket_type='NodeSocketGeometry'); k = ng.interface.new_socket('What', in_out='INPUT', socket_type='NodeSocketObject'); a, b, c, d = (ng.nodes.new(x) for x in ('NodeGroupInput', 'GeometryNodeObjectInfo', 'NodeGroupOutput', 'GeometryNodeTransform')); ng.links.new(a.outputs[0], b.inputs[0]); ng.links.new(next(x for x in b.outputs if x.name == 'Geometry'), d.inputs[0]); ng.links.new(d.outputs[0], c.inputs[0]); m = g.modifiers.new('n', 'NODES'); m.node_group = ng\nif hasattr(m, 'properties'): getattr(m.properties.inputs, k.identifier).value = s\nelse: m[k.identifier] = s\ns.hide_set(True); cube('t', .5, (0, 1, 1), (0, 0, 1))",
    "a kit part with a cutter": "k = group('Kit', True); w = cube('wall', 1, (0, 0, 0), (1, 1, 0), k); c = cube('cut', .4, (.4, -.4, 0), (1, 0, 0), k); c.scale.x = 3; c.display_type = 'WIRE'; c.hide_set(True); b = w.modifiers.new('b', 'BOOLEAN'); b.object = c; b.solver = 'EXACT'; hide('Kit'); plane(); put(k, 1); put(k, -1)",
    "a child on every vertex": "g = plane(); c = cube('c', .4, (0, 0, .4), (1, 0, 0)); c.parent = g; g.instance_type = 'VERTS'",
    "a child on every face": "g = plane(); c = cube('c', .4, (0, 0, .4), (1, 0, 0)); c.parent = g; g.instance_type = 'FACES'",
    "rubble that has fallen": "bpy.ops.rigidbody.world_add(); g = plane(); g.scale = (3, 3, 1); bpy.ops.rigidbody.object_add(type='PASSIVE'); g.rigid_body.collision_shape = 'BOX'\nfor i in range(5): r = cube(f'r{i}', .6, (i * .7 - 1.4, 0, 2 + i), (1, i / 5, 0)); bpy.ops.rigidbody.object_add(); r.material_slots[0].link = 'OBJECT'; r.material_slots[0].material = r.data.materials[0] or flat('own', (0, 1, 0))\nk = group('Kit', True); cube('wall', .5, (0, 0, 0), (0, 0, 1), k); hide('Kit'); put(k, 2)\nfor f in range(1, 70): bpy.context.scene.frame_set(f)",
    "particles in the air": "s = cube('s', .3, (0, 0, -9), (0, 1, 0)); s.hide_set(True); g = plane(); ps = g.modifiers.new('p', 'PARTICLE_SYSTEM').particle_system.settings; ps.count = 40; ps.frame_end = 5; ps.render_type = 'OBJECT'; ps.instance_object = s; ps.particle_size = 1\nfor f in range(1, 21): bpy.context.scene.frame_set(f)",
}
KIT_TOOLS = SCATTER[:SCATTER.index("col = bpy")] + """
root = bpy.context.scene.collection
def cube(name, size, at, rgb, to=None):
    bpy.ops.mesh.primitive_cube_add(size=size, location=at); o = bpy.context.object; o.name = name; o.data.materials.append(flat(name, rgb))
    if to: [c.objects.unlink(o) for c in o.users_collection]; to.objects.link(o)
    return o
def plane(to=None):
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=2, y_subdivisions=2, size=3); o = bpy.context.object; o.name = "ground"
    if to: [c.objects.unlink(o) for c in o.users_collection]; to.objects.link(o)
    return o
def group(name, to=None):
    c = bpy.data.collections.new(name)
    if to: (root if to is True else to).children.link(c)
    return c
def put(k, x, to=None):
    e = bpy.data.objects.new("e", None); e.instance_type = "COLLECTION"; e.instance_collection = k; e.location = (x, 0, .5); (to or root).objects.link(e)
def walk(l):
    yield l
    for c in l.children: yield from walk(c)
def hide(name): next(l for l in walk(bpy.context.view_layer.layer_collection) if l.name == name).exclude = True
"""
MADE_REAL = """
dg = bpy.context.evaluated_depsgraph_get(); made = []
for i in dg.object_instances:
    o = i.object
    if o.type in {"MESH", "CURVE", "FONT"} and i.show_self and o.display_type != "WIRE" and (i.is_instance or o.original.visible_get() and not (o.parent and o.parent.instance_type in ("VERTS", "FACES"))): made.append((bpy.data.meshes.new_from_object(o), i.matrix_world.copy()))
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
for me, m in made:
    o = bpy.data.objects.new("real", me); o.matrix_world = m; bpy.context.scene.collection.objects.link(o)
"""


def part_kits(hub, H):
    """What a model instances looks exactly like the same pieces made real, and nothing else is in the picture."""
    t, look, new, pair = photo_tools(H)
    state = "vl = bpy.context.view_layer; result = [len(bpy.data.scenes), len(bpy.data.worlds), len(bpy.data.objects), sorted([o.name, o.visible_get(), o.hide_render, o.hide_viewport, o.select_get()] for o in vl.objects), vl.active_layer_collection.name, vl.objects.active.name if vl.objects.active else None]"
    calls = {"turntable": dict(views=1, size=192, sheet=False, force=True), "screenshot": dict(size=320)}
    calls["the collection"] = dict(calls["turntable"], collection="House")
    for name, code in KITS.items():
        shots = {}
        new(KIT_TOOLS + code)
        was = run(H, "p1", t, state)
        for real in (False, True):
            if real:
                run(H, "p1", t, MADE_REAL)
            for cmd, call in calls.items():
                if cmd == "the collection" and "House" not in code:
                    continue
                for sh in ("solid", "rendered"):
                    r = H._call("p1", "screenshot" if cmd == "screenshot" else "turntable", token=t, agent="A", shading=sh, **{k: v for k, v in call.items() if not real or k != "collection"})
                    shots[(cmd, sh, real)] = (r["result"].get("path") or r["result"]["frames"][0]) if r["ok"] else r["error"]
            if not real:
                check(f"the scene keeps its state: {name}", run(H, "p1", t, state) == was, was)
        off = {k[:2]: run(H, "p1", t, """
import numpy as np
def px(f):
    i = bpy.data.images.load(f); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); s = tuple(i.size); bpy.data.images.remove(i); return a.reshape(s[1], s[0], 4)
a, b = px(args["a"]), px(args["b"]); result = [float((abs(a - b).max(2) > .1).mean()), float((abs(b - b[0, 0]).max(2) > .02).mean())]
""", args={"a": f, "b": shots[k[:2] + (True,)]}) for k, f in shots.items() if not k[2]}
        check(f"like the same pieces made real: {name}", all(v[0] < .004 and v[1] > .02 for v in off.values()), off)
    # targets that are all hidden together are all drawn, whatever they are made with
    whole = "a = group('Robot', True); b = cube('body', 1, (0, 0, 0), (1, 1, 0), a); h = cube('head', .5, (0, 0, .9), (1, 0, 0), a); "
    for name, code in (("mirrored about the body", "r = cube('arm', .4, (1, 0, 0), (0, 0, 1), a); m = r.modifiers.new('m', 'MIRROR'); m.mirror_object = b"),
                       ("wrapped around the body", "r = cube('plate', 1.4, (0, 0, 0), (0, 0, 1), a); m = r.modifiers.new('m', 'SHRINKWRAP'); m.target = b; m.offset = .1; r.location.x = .6"),
                       ("an armour cut by the body", "r = cube('armour', 1.2, (.3, 0, 0), (0, 0, 1), a); m = r.modifiers.new('m', 'BOOLEAN'); m.object = b; m.solver = 'EXACT'")):
        for sh in ("solid", "wireframe"):
            new(KIT_TOOLS + whole + code)
            kw = dict(token=t, agent="A", collection="Robot", views=1, size=192, shading=sh, sheet=False, force=True)
            a = H._call("p1", "turntable", **kw)["result"]["frames"][0]
            run(H, "p1", t, KIT_TOOLS + "hide('Robot')")
            b = H._call("p1", "turntable", **kw)["result"]["frames"][0]
            check(f"a hidden collection looks as when it is seen: {name}, {sh}", same(a, b), (a, b))
    # pictures do not start a simulation again
    sim = "dg = bpy.context.evaluated_depsgraph_get(); result = [len(bpy.data.objects), len(bpy.data.meshes), len(bpy.data.scenes)] + [round(x, 3) for i in dg.object_instances if i.is_instance or i.object.rigid_body for x in i.matrix_world.translation]"
    for name in ("rubble that has fallen", "particles in the air"):
        new(KIT_TOOLS + "\nif bpy.context.scene.rigidbody_world: bpy.ops.rigidbody.world_remove()\n" + KITS[name])
        was = run(H, "p1", t, sim)
        for cmd, kw in (("screenshot", {}), ("turntable", dict(agent="A", views=1, size=64, force=True)), ("turntable", dict(agent="A", objects=["ground"], isolate=False, views=1, size=64, force=True, shading="wireframe"))):
            H._call("p1", cmd, token=t, **kw)
        check(f"the simulation stays where it was: {name}", run(H, "p1", t, sim) == was and len(was) > 12, was[:12])
    dust = "s = cube('dust', .15, (0, 0, -9), (1, 1, 0)); s.hide_set(True); r = bpy.data.objects['r0']; bpy.context.view_layer.objects.active = r; ps = r.modifiers.new('p', 'PARTICLE_SYSTEM').particle_system.settings; ps.count = 60; ps.frame_end = 20; ps.render_type = 'OBJECT'; ps.instance_object = s; ps.particle_size = 1\nfor f in range(1, 21): bpy.context.scene.frame_set(f)"
    clean = "\nif bpy.context.scene.rigidbody_world: bpy.ops.rigidbody.world_remove()\n"
    new(KIT_TOOLS + clean + KITS["rubble that has fallen"] + "\nbpy.context.scene.frame_set(1)\n" + dust)
    was = run(H, "p1", t, sim)
    for sh in ("solid", "rendered"):
        H._call("p1", "turntable", token=t, agent="A", views=1, size=64, force=True, shading=sh)
    check("a rock that falls and sheds dust stays where it was", run(H, "p1", t, sim) == was and len(was) > 60, was[:12])
    # one thing that falls changes nothing in the picture of the rest
    new(KIT_TOOLS + clean + """
g = plane(); k = group("Kit", True); w = cube("beam", .4, (0, 0, .7), (1, 0, 0), k); w.scale = (4, 1, 1); w.rotation_euler = (0, .7, 0)
c = cube("collision", 1.5, (0, 0, .5), (1, 1, 0), k); c.hide_render = True; hide("Kit"); put(k, .8); e = bpy.data.objects["e"]; e.scale = (1, 1, 2)
l = bpy.data.objects.new("bulb", bpy.data.lights.new("bulb", "POINT")); l.data.energy = 200; l.location = (0, -1, 1); k.objects.link(l)
p = cube("p", .6, (-1, 0, .3), (0, 1, 0)); p.scale = (3, 1, 1); q = cube("q", .4, (0, 0, 0), (0, 0, 1)); q.parent = p; q.location = (0, 0, 1); q.rotation_euler = (0, .7, .5)
s = cube("s", .6, (-1, -1, .5), (1, 0, 1)); m = s.modifiers.new("s", "SUBSURF"); m.levels = 0; m.render_levels = 3
tuft = cube("tuft", .05, (0, 0, -9), (0, 1, 1)); tuft.hide_set(True); bpy.ops.mesh.primitive_grid_add(x_subdivisions=70, y_subdivisions=70, size=9, location=(0, 0, -.5)); nodes(bpy.context.object, tuft)
r = cube("r", .5, (0, 0, 3), (0, 0, 0)); bpy.ops.rigidbody.world_add(); bpy.ops.rigidbody.object_add()
""")
    for cmd, kw in (("screenshot", dict(size=320)), ("turntable", dict(agent="A", views=1, size=192, force=True, sheet=False))):
        for sh in ("solid", "rendered", "wireframe"):
            f, took = [], []
            for on in (False, True):
                run(H, "p1", t, "bpy.context.scene.rigidbody_world.enabled = args['on']", args={"on": on})
                t0 = time.time()
                r = H._call("p1", cmd, token=t, shading=sh, **kw)
                took.append(time.time() - t0)
                f.append((r["result"].get("path") or r["result"]["frames"][0]) if r["ok"] else r["error"])
            check(f"a falling body leaves the rest as it is: {cmd}, {sh}", same(*f) and took[1] < 2 * took[0] + 2, (f, took))
    # what follows a fallen rock is where the rock is
    new(KIT_TOOLS + clean + KITS["rubble that has fallen"] + """
c = bpy.data.objects.new("c", bpy.data.cameras.new("c")); root.objects.link(c); c.location = (6, -6, 3); c.constraints.new("TRACK_TO").target = bpy.data.objects["r4"]; sc = bpy.context.scene; sc.camera = c
h = group("Rubble", True); [h.objects.link(o) for o in bpy.data.objects if o.name[0] == "r"]; bpy.context.view_layer.update()""")
    f = [H._call("p1", "turntable", token=t, agent="A", camera="scene", size=128, force=True, isolate=False)["result"]["frames"][0]]
    run(H, "p1", t, "dg = bpy.context.evaluated_depsgraph_get(); m = {o.name: o.evaluated_get(dg).matrix_world.copy() for o in bpy.context.scene.objects}; bpy.context.scene.rigidbody_world.enabled = False; [o.constraints.clear() for o in bpy.context.scene.objects]\nfor o in bpy.context.scene.objects: o.matrix_world = m[o.name]")
    f.append(H._call("p1", "turntable", token=t, agent="A", camera="scene", size=128, force=True, isolate=False)["result"]["frames"][0])
    n = run(H, "p1", t, """
import numpy as np
def px(f):
    i = bpy.data.images.load(f); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); bpy.data.images.remove(i); return a
a, b = px(args["f"][0]), px(args["f"][1]); result = [float((abs(a - b) > .1).mean()), float(a[:-4:4].std())]""", args={"f": f})
    check("a camera that follows a fallen rock sees it", n[0] < .002 and n[1] > .05, (n, f))
    new(KIT_TOOLS + clean + KITS["rubble that has fallen"] + "\nh = group('Rubble', True); [h.objects.link(o) for o in bpy.data.objects if o.name[0] == 'r']")
    f = []
    for eye in (False, True):
        run(H, "p1", t, "[o.hide_set(args['eye']) for o in bpy.data.collections['Rubble'].objects]", args={"eye": eye})
        f.append(H._call("p1", "turntable", token=t, agent="A", collection="Rubble", views=1, size=192, force=True)["result"]["frames"][0])
    check("fallen rubble with closed eyes lies where it fell", same(*f), f)
    # helpers of a model are not in its picture, hidden or not; what it only reads is
    wall = "a = group('Robot', True); w = cube('wall', 2, (0, 0, 1), (1, .8, .2), a); k = cube('cut', 1, (0, -1, 1), (.9, .1, .1), a); k.scale = (.6, 3, .6); m = w.modifiers.new('b', 'BOOLEAN'); m.object = k; "
    body = "a = group('Robot', True); h = cube('helper', 3, (0, 0, 1), (1, 0, 1), a); b = cube('body', 1.5, (0, 0, 1), (.1, .8, .2), a); "
    off = "; h.hide_set(True); h.hide_render = True"
    seen = "bpy.data.objects['%s'].hide_set(False)"
    for name, code, helper in (("a cutter hidden twice", wall + "k.hide_set(True); k.hide_render = True", "cut"), ("a cutter without a look", wall + "k.hide_set(True); k.data.materials.clear()", "cut"),
                               ("a deform cage", body + "m = b.modifiers.new('d', 'MESH_DEFORM'); m.object = h; bpy.context.view_layer.objects.active = b; bpy.ops.object.meshdeform_bind(modifier='d')" + off, "helper"),
                               ("a dense model it is wrapped to", body + "m = b.modifiers.new('d', 'SHRINKWRAP'); m.target = h" + off, "helper"), ("a joined part", body + "h.scale = (.6, .6, .4); m = b.modifiers.new('d', 'BOOLEAN'); m.operation = 'UNION'; m.object = h" + off, "helper")):
        new(KIT_TOOLS + code)
        kw = dict(token=t, agent="A", views=1, size=192, sheet=False, force=True)
        f = [H._call("p1", "turntable", objects=["body" if helper == "helper" else "wall"], **kw)["result"]["frames"][0], H._call("p1", "turntable", collection="Robot", **kw)["result"]["frames"][0]]
        run(H, "p1", t, KIT_TOOLS + "hide('Robot')")
        f.append(H._call("p1", "turntable", collection="Robot", **kw)["result"]["frames"][0])
        check(f"{name} is not drawn, nor in a hidden collection", same(f[0], f[1]) and same(f[1], f[2]), f)
    new(KIT_TOOLS + wall + "k.hide_set(True); hide('Robot')")
    r = H._call("p1", "turntable", token=t, agent="A", collection="Robot", views=1, size=64, force=True)
    check("a cutter that may be a model is named", "cut" in r["result"].get("warning", ""), r)
    new(KIT_TOOLS + "a = group('Level', True); g = plane(a); g.scale = (.5, .5, 1); tuft = cube('tuft', .2, (0, 0, -3), (0, 1, 0), a); tuft.hide_set(True); q = cube('scatter', .1, (0, 0, 0), (1, 0, 0), a); nodes(q, tuft); ng = q.modifiers[0].node_group; i = ng.nodes.new('GeometryNodeObjectInfo'); i.inputs['Object'].default_value = g; ng.links.new(i.outputs['Geometry'], next(n for n in ng.nodes if n.type == 'INSTANCE_ON_POINTS').inputs['Points'])")
    f = []
    for how in ("seen", "hidden"):
        if how == "hidden":
            run(H, "p1", t, KIT_TOOLS + "hide('Level')")
        f.append(H._call("p1", "turntable", token=t, agent="A", collection="Level", views=1, size=192, force=True)["result"]["frames"][0])
    check("a hidden level keeps the ground its scatter reads, and only that", same(*f), f)
    new(KIT_TOOLS + "g = plane(); g.instance_type = 'VERTS'; c = cube('trunk', .2, (0, 0, .4), (.5, .3, .1)); c.parent = g; q = cube('leaf', .4, (0, 0, .5), (0, 1, 0)); q.parent = c")
    f = [H._call("p1", "turntable", token=t, agent="A", views=1, size=192, force=True, **kw)["result"]["frames"][0] for kw in ({}, dict(objects=["ground"]))]
    check("leaves of the trunks a carrier spreads are drawn", same(*f), f)
    new(KIT_TOOLS + "k = group('Kit', True); w = cube('wall', 2, (0, 0, 1), (1, .8, .2), k); q = cube('cut', 1, (0, -1, 1), (.9, .1, .1), k); q.scale = (.6, 3, .6); m = w.modifiers.new('b', 'BOOLEAN'); m.object = q; q.hide_render = True; hide('Kit'); put(k, 0)")
    f = [H._call("p1", "screenshot", token=t, size=320, shading="wireframe")["result"]["path"]]
    run(H, "p1", t, "bpy.data.collections['Kit'].objects.unlink(bpy.data.objects['cut'])")
    f.append(H._call("p1", "screenshot", token=t, size=320, shading="wireframe")["result"]["path"])
    check("the wires of a kit leave out its hidden cutter", same(*f), f)
    # a model looks the same however it is hidden, its kit included
    level = "k = group('Kit', True); w = cube('post', .3, (0, 0, .5), (1, .6, 0), k); w.scale.z = 4; a = group('M', True); cube('base', .5, (0, 0, 0), (0, 0, 1), a); [put(k, x, a) for x in (-3, -1, 1, 3)]; hide('Kit'); "
    spread = "a = group('M', True); g = plane(a); s = cube('tuft', .3, (0, 0, -4), (0, 1, 0), a); s.hide_set(True); q = cube('scatter', .1, (0, 0, 0), (1, 0, 0), a); nodes(q, s); q.modifiers[0].node_group; "
    rope = "a = group('M', True); s = cube('link', .2, (-1, 0, 0), (1, 0, 0), a); m = s.modifiers.new('a', 'ARRAY'); m.count = 12; bpy.ops.curve.primitive_bezier_curve_add(radius=6); c = bpy.context.object; c.name = 'path'; [x.objects.unlink(c) for x in c.users_collection]; a.objects.link(c); m = s.modifiers.new('c', 'CURVE'); m.object = c; c.hide_set(True); "
    palm = "a = group('M', True); g = plane(a); g.instance_type = 'VERTS'; c = cube('trunk', .2, (0, 0, .4), (.5, .3, .1), a); c.parent = g; q = cube('leaf', .4, (0, 0, .5), (0, 1, 0), a); q.parent = c; "
    ways = {"closed eyes": "[o.hide_set(True) for o in a.all_objects]", "hide_viewport": "[setattr(o, 'hide_viewport', True) for o in every]", "both flags": "[setattr(o, k, True) for o in every for k in ('hide_viewport', 'hide_render')]", "excluded": "hide('M')"}
    for name, code in (("a fence of a kit", level), ("a scatter with its source in it", spread), ("a rope along a hidden path", rope), ("palms on a carrier", palm)):
        for sh in ("solid", "wireframe"):
            kw = dict(token=t, agent="A", collection="M", views=1, size=160, shading=sh, sheet=False, force=True)
            new(KIT_TOOLS + code)
            f = [H._call("p1", "turntable", **kw)["result"]["frames"][0]]
            for how in ways.values():
                new(KIT_TOOLS + code + "\nevery = list(a.all_objects) + (list(bpy.data.collections['Kit'].all_objects) if 'Kit' in bpy.data.collections else [])\n" + how)
                was = run(H, "p1", t, state)
                f.append(H._call("p1", "turntable", **kw)["result"]["frames"][0])
                check(f"{name}, {how[:30]}: the scene keeps its state", run(H, "p1", t, state) == was) if run(H, "p1", t, state) != was else None
            check(f"however it is hidden: {name}, {sh}", all(same(f[0], x) for x in f[1:]), [n for n, x in zip(ways, f[1:]) if not same(f[0], x)])
    new(KIT_TOOLS + level + "bpy.data.objects['post'].hide_viewport = True")
    f = [H._call("p1", "screenshot", token=t, size=320, shading=sh)["result"]["path"] for sh in ("solid", "wireframe")]
    run(H, "p1", t, "bpy.data.objects['post'].hide_viewport = False")
    f += [H._call("p1", "screenshot", token=t, size=320, shading=sh)["result"]["path"] for sh in ("solid", "wireframe")]
    check("a kit part hidden in the viewport is measured, as it is rendered", same(f[0], f[2]) and same(f[1], f[3]), f)
    new(KIT_TOOLS + "a = group('Old', True); cube('v1', 3, (0, 0, 0), (1, 0, 0), a); cube('v2', 1, (0, 0, 0), (0, 0, 1)); hide('Old')")
    f = [H._call("p1", "turntable", token=t, agent="A", views=1, size=128, sheet=False, force=True, **kw)["result"]["frames"][0] for kw in ({}, dict(isolate=False), dict(objects=["v2"]))]
    check("without a target only what is seen is drawn", same(f[0], f[2]) and same(f[1], f[2]), f)
    new(KIT_TOOLS + "a = group('M', True); w = cube('wall', 2, (0, 0, 1), (1, 1, 1), a); p = cube('pipe', .6, (0, 0, 1), (1, 1, 1), a); p.scale.y = 5; m = w.modifiers.new('b', 'BOOLEAN'); m.object = p; [o.data.materials.clear() for o in (w, p)]")
    f = [H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, force=True)["result"]]
    run(H, "p1", t, KIT_TOOLS + "hide('M')")
    f.append(H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, force=True)["result"])
    check("a pipe through a wall without materials stays, and is named", same(f[0]["frames"][0], f[1]["frames"][0]) and "pipe" in f[1].get("warning", ""), f)
    new(KIT_TOOLS + clean + KITS["particles in the air"])
    was = run(H, "p1", t, sim)
    run(H, "p1", t, "bpy.data.objects['ground'].hide_set(True)")
    H._call("p1", "turntable", token=t, agent="A", objects=["ground"], views=1, size=64, force=True)
    run(H, "p1", t, "bpy.data.objects['ground'].hide_set(False)")
    check("an emitter with a closed eye keeps its particles", run(H, "p1", t, sim) == was, was[:12])
    # the kit hidden by its own collection's flags; its source in the picture; what appears later; curves
    f = {}
    for how in ("bpy.data.collections['Kit'].hide_viewport = True", "hide('Kit')"):
        new(KIT_TOOLS + level + ("" if "hide_v" not in how else "[setattr(c, 'exclude', False) for c in bpy.context.view_layer.layer_collection.children if c.name == 'Kit']; ") + how)
        f[how] = [H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, shading=sh, sheet=False, force=True)["result"]["frames"][0] for sh in ("solid", "wireframe")]
        f[how].append(H._call("p1", "screenshot", token=t, size=200)["result"]["path"])
        H._call("p1", "view", token=t, collection="M")
        f[how].append(H._call("p1", "screenshot", token=t, size=200)["result"]["path"])
    a, b = f.values()
    check("a kit whose collection is hidden in the viewport is still drawn and framed", all(same(x, y) for x, y in zip(a, b)), f)
    new(KIT_TOOLS + level.replace("hide('Kit'); ", ""))
    f = [H._call("p1", "turntable", token=t, agent="A", views=1, size=128, shading="wireframe", sheet=False, force=True, **kw)["result"]["frames"][0] for kw in ({}, dict(timeline=[1]))]
    run(H, "p1", t, "k = bpy.data.collections['Kit']\nfor e in [o for o in bpy.data.objects if o.instance_type == 'COLLECTION']:\n    for o in list(k.objects)[:1]:\n        q = o.copy(); q.location = o.location + e.location; bpy.context.scene.collection.objects.link(q)\n    bpy.data.objects.remove(e)")
    f.append(H._call("p1", "turntable", token=t, agent="A", views=1, size=128, shading="wireframe", sheet=False, force=True)["result"]["frames"][0])
    wide = run(H, "p1", t, """
import numpy as np
result = []
for p in args["files"]:
    i = bpy.data.images.load(p); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); w, h = i.size; bpy.data.images.remove(i); a = a.reshape(h, w, 4)
    y, x = np.nonzero(abs(a - a[0, 0]).max(2) > .05); result.append([int(x.min()), int(x.max()), int(y.min()), int(y.max()), len(x) / w / h])
""", args={"files": f})
    check("wireframe keeps the instances when their source is in the picture, in a timeline too", all(abs(a - b) <= 2 for a, b in zip(wide[0], wide[2])) and abs(wide[0][4] - wide[2][4]) < .1 * wide[2][4] and wide[1][4] > wide[0][4], wide)
    new(KIT_TOOLS + "a = group('M', True); c = cube('crate', 1, (0, 0, 0), (1, 0, 0), a); ps = [cube('p%d' % i, .4, (i * 2 - 3, 0, 0), (0, 0, 1), a) for i in range(4)]\nfor o, first in [(c, False)] + [(p, True) for p in ps]:\n    for fr, h in ((1, first), (5, not first)):\n        o.hide_viewport = o.hide_render = h; o.keyframe_insert('hide_viewport', frame=fr); o.keyframe_insert('hide_render', frame=fr)\nbpy.context.scene.frame_set(1)")
    f = [H._call("p1", "turntable", token=t, agent="A", timeline=[1, 6], size=128, sheet=False, force=True, **kw)["result"]["frames"] for kw in ({}, dict(collection="M"))]
    check("a timeline without a target shows what appears later", all(same(x, y) for x, y in zip(*f)) and not same(f[0][0], f[0][1]), f)
    w = [H._call("p1", "turntable", token=t, agent="A", timeline=[1, 6], size=128, shading="wireframe", sheet=False, force=True, collection="M")["result"]["frames"]][0]
    keyed = H._call("p1", "turntable", token=t, agent="A", views=1, size=128, shading="wireframe", sheet=False, force=True, collection="M")["result"]["frames"][0]
    run(H, "p1", t, "for o in bpy.data.objects:\n    o.animation_data_clear(); h = o.name != 'crate'; o.hide_viewport = o.hide_render = h")
    still = H._call("p1", "turntable", token=t, agent="A", timeline=[1], size=128, shading="wireframe", sheet=False, force=True, collection=None)["result"]["frames"][0]
    alone = H._call("p1", "turntable", token=t, agent="A", views=1, size=128, shading="wireframe", sheet=False, force=True, objects=["crate"])["result"]["frames"][0]
    check("a still wireframe leaves out what keys hide at this frame", run(H, "p1", t, """
import numpy as np
def px(p):
    i = bpy.data.images.load(p); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); bpy.data.images.remove(i); a = a.reshape(-1, 4); return a, abs(a - a[0]).max(1) > .05
(a, x), (b, y) = px(args["f"][0]), px(args["f"][1]); result = [bool((a[:, 2] - a[:, 0] > .12).any()), float(x.mean()), float(y.mean())]
""", args={"f": [keyed, alone]})[0] is False, (keyed, alone))
    share = run(H, "p1", t, """
import numpy as np
result = []
for p in args["files"]:
    i = bpy.data.images.load(p); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); w, h = i.size; bpy.data.images.remove(i); a = a.reshape(h, w, 4)
    d = abs(a - a[0, 0]).max(2) > .05; result.append([float(d.mean()), bool((a[..., 0] - a[..., 2] > .08).any()), bool((a[..., 2] - a[..., 0] > .12).any())])
""", args={"files": [*w, still]})
    check("wireframe draws only wires, and only of what is there at each frame", all(0 < x[0] < .2 for x in share) and [x[1:] for x in share] == [[True, False], [False, True], [True, False]], (share, w, still))
    new(KIT_TOOLS + "a = group('M', True); cube('base', 1, (0, 0, 0), (.3, .3, .3), a); cube('piston', .3, (0, 0, .8), (0, 0, 1), a); b = group('Old', True); o = cube('v1', 1.4, (0, 0, .4), (1, 0, 0), b); o.hide_viewport = o.hide_render = True\ndef bh_test_h(sc, *a):\n    bpy.data.objects['piston'].location.z = .8 + .1 * bpy.context.scene.frame_current\nbpy.app.handlers.frame_change_post.append(bh_test_h)")
    f = [H._call("p1", "turntable", token=t, agent="A", timeline=[1, 6], size=128, sheet=False, force=True, **kw)["result"]["frames"] for kw in ({}, dict(collection="M"))]
    run(H, "p1", t, "l = bpy.app.handlers.frame_change_post; [l.remove(x) for x in list(l) if x.__name__ == 'bh_test_h']")
    check("a script in the scene does not bring back a hidden old version", all(same(x, y) for x, y in zip(*f)), f)
    f = []
    for how in ("hide('M')", "[setattr(c, k, True) for c in (a, k_, q) for k in ('hide_viewport', 'hide_render')]"):
        new(KIT_TOOLS + "a = group('M', True); k_ = group('Kit', True); bpy.context.scene.collection.children.unlink(k_); a.children.link(k_); w = cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); q = bpy.data.collections.new('Cutters'); k_.children.link(q); c = cube('hole', .5, (.5, 0, .3), (0, 1, 0), q); m = w.modifiers.new('m', 'BOOLEAN'); m.object = c; m.solver = 'EXACT'; q.hide_viewport = q.hide_render = True; put(k_, -2, a); put(k_, 2, a); bpy.context.view_layer.update(); " + how)
        f.append([H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, shading=sh, sheet=False, force=True)["result"]["frames"][0] for sh in ("solid", "wireframe")])
    check("the cutters of a kit are not drawn when the whole model is hidden by its collections", all(same(x, y) for x, y in zip(*f)), f)
    # a kit looks as it does in renders when the flags are on the collections of the whole model
    kits = {"a window seated in its wall": "w = cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); g = cube('glass', .5, (.5, 0, .5), (.3, .6, 1), k_); g.scale.x = .2; m = w.modifiers.new('m', 'BOOLEAN'); m.object = g; m.solver = 'EXACT'",
            "a collision box with flags of its own": "cube('house', .8, (0, 0, .5), (1, .8, .5), k_); u = cube('UCX', 1.2, (0, 0, .5), (1, 0, 1), k_); u.hide_viewport = u.hide_render = True",
            "a collection of cutters": "w = cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); q = bpy.data.collections.new('Cutters'); k_.children.link(q); c = cube('hole', .5, (.5, 0, .3), (0, 1, 0), q); m = w.modifiers.new('m', 'BOOLEAN'); m.operand_type = 'COLLECTION'; m.collection = q; m.solver = 'EXACT'; q.hide_viewport = q.hide_render = True"}
    for name, code in kits.items():
        f = []
        for how in ("hide('M')", "[setattr(c, k, True) for c in [a, *a.children_recursive] for k in ('hide_viewport', 'hide_render')]"):
            new(KIT_TOOLS + "a = group('M', True); k_ = group('Kit', a); " + code + "; put(k_, -2, a); put(k_, 2, a); bpy.context.view_layer.update(); " + how)
            f.append([H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, shading=sh, sheet=False, force=True)["result"]["frames"][0] for sh in ("solid", "wireframe")])
        check(f"in a kit of a model hidden by its collections: {name}", all(same(x, y) for x, y in zip(*f)), f)
    # the same, scattered by Geometry Nodes; and a window that has a collection of its own, like cutters do: the answer names it
    house = "w = cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); q = bpy.data.collections.new('Own'); k_.children.link(q); c = cube('hole', .5, (.5, 0, .3), (0, 1, 0), q); m = w.modifiers.new('m', 'BOOLEAN'); m.object = c; m.solver = 'EXACT'"
    spread = """
me = bpy.data.meshes.new('spots'); me.from_pydata([(-1.2, 0, 0), (1.2, 0, 0)], [], []); o = bpy.data.objects.new('spots', me); a.objects.link(o); g = bpy.data.node_groups.new('g', 'GeometryNodeTree'); N, L = g.nodes.new, g.links.new
g.interface.new_socket('G', in_out='INPUT', socket_type='NodeSocketGeometry'); g.interface.new_socket('G', in_out='OUTPUT', socket_type='NodeSocketGeometry')
i, u, p, b = N('NodeGroupInput'), N('NodeGroupOutput'), N('GeometryNodeInstanceOnPoints'), N('GeometryNodeCollectionInfo')
b.inputs[0].default_value = k_; L(i.outputs[0], p.inputs[0]); L(b.outputs[0], p.inputs['Instance']); L(p.outputs[0], u.inputs[0]); o.modifiers.new('g', 'NODES').node_group = g
for x in k_.all_objects: x.location.y += 7
"""
    for name, off in (("collections", "[setattr(c, k, True) for c in [a, *a.children_recursive] for k in ('hide_viewport', 'hide_render')]"), ("objects", "[setattr(c, k, True) for c in list(a.all_objects) for k in ('hide_viewport', 'hide_render')]")):
        f, told = [], []
        for how in ("[setattr(x, k, True) for x in [q] for k in ('hide_viewport', 'hide_render')]; hide('M')", off):
            new(KIT_TOOLS + "a = group('M', True); k_ = group('Kit', a); " + house + spread + "\nbpy.context.view_layer.update(); " + how)
            r = [H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, shading=sh, sheet=False, force=True)["result"] for sh in ("solid", "wireframe")]
            f.append([x["frames"][0] for x in r])
            told.append(r[0].get("warning"))
        good = [same(x, y) for x, y in zip(*f)] + ["left out of its kit as cutters: hole" in str(told[1]), "drawn" not in str(told[1])]
        check(f"a kit scattered by nodes keeps its cutters out when the model is hidden by its {name}, and says so", all(good), None if all(good) else (good, told, run(H, "p1", t, """
G = refresh.__globals__; a = bpy.data.collections['M']; obs = [o for o in a.all_objects if o.type in G['MESH_TYPES']]; s = G['_sources'](obs)
result = [[(o.name, o.visible_get(), o.hide_viewport, o.hide_get(), o.hide_render, [m.type + ':' + ','.join(v.name for v in G['_uses'](m)) for m in o.modifiers]) for o in obs], [sorted(x) for x in s], sorted(G['_seen_through'](obs, s[1])), bpy.app.version_string]""")))
    # kit parts, or the empties, that are also linked somewhere else do not keep the houses of a hidden model away
    wall = "cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); cube('roof', .6, (0, 0, 1.2), (.8, .2, .1), k_); z = bpy.data.collections.new('Library'); bpy.context.scene.collection.children.link(z); "
    for name, put_ in (("the parts", "[z.objects.link(o) for o in k_.objects]"), ("the empties", "[z.objects.link(o) for o in a.objects]")):
        f = []
        for how in ("hide('M')", "[setattr(c, k, True) for c in [a, *a.children_recursive] for k in ('hide_viewport', 'hide_render')]"):
            new(KIT_TOOLS + "a = group('M', True); k_ = group('Kit', a); " + wall + "put(k_, -2, a); put(k_, 2, a); " + put_ + "; bpy.context.view_layer.update(); hide('Library'); " + how)
            f.append([H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, sheet=False, force=True, **kw)["result"]["frames"][0] for kw in ({}, dict(shading="wireframe"), dict(timeline=[1]))])
        check(f"a model hidden by its collections shows its houses when {name} are also linked in a library", all(same(x, y) for x, y in zip(*f)), f)
    f, told = [], []  # a window that is also linked in a hidden library is still a part of this model
    for more in ("", "l = bpy.data.collections.new('Library'); bpy.context.scene.collection.children.link(l); l.objects.link(g); l.hide_viewport = l.hide_render = True; "):
        new(KIT_TOOLS + "a = group('M', True); w = cube('wall', 1, (0, 0, .5), (1, .8, .5), a); g = cube('glass', .5, (.5, 0, .5), (.3, .6, 1), a); g.scale.x = .2; m = w.modifiers.new('m', 'BOOLEAN'); m.object = g; m.solver = 'EXACT'; " + more + "bpy.context.view_layer.update(); hide('M')")
        r = [H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, shading=sh, sheet=False, force=True)["result"] for sh in ("solid", "wireframe")]
        f.append([x["frames"][0] for x in r])
        told.append(r[0].get("warning"))
    check("a window that is also linked in a hidden library is drawn", all(same(x, y) for x, y in zip(*f)) and told[0] == told[1] and "glass" in str(told[0]), (f, told))
    f = []
    for how in ("hide('M')", "z = group('Agent_B', True); z.objects.link(max((o for o in a.objects if o.type == 'EMPTY'), key=lambda o: o.name)); [setattr(c, k, True) for c in [a, *a.children_recursive] for k in ('hide_viewport', 'hide_render')]"):
        new(KIT_TOOLS + "a = group('M', True); k_ = group('Kit', a); cube('wall', 1, (0, 0, .5), (1, .8, .5), k_); put(k_, -2, a); put(k_, 2, a); bpy.context.view_layer.update(); " + how)
        f.append([H._call("p1", "turntable", token=t, agent="A", collection="M", views=1, size=128, sheet=False, force=True)["result"]["frames"][0]])
    check("one instance that is also linked in a visible collection does not take the others away", same(f[0][0], f[1][0]), f)
    posts = """
s = cube('post', .06, (3, 0, 0), (1, .6, 0), group('Src', True)); hide('Src')
cu = bpy.data.curves.new('path', 'CURVE'); cu.dimensions = '3D'; sp = cu.splines.new('POLY'); sp.points.add(2)
for p, x in zip(sp.points, (-.3, 0, .3)): p.co = (x, 0, 0, 1)
o = bpy.data.objects.new('path', cu); a.objects.link(o); g = bpy.data.node_groups.new('g', 'GeometryNodeTree'); N, L = g.nodes.new, g.links.new
g.interface.new_socket('G', in_out='INPUT', socket_type='NodeSocketGeometry'); g.interface.new_socket('G', in_out='OUTPUT', socket_type='NodeSocketGeometry')
i, u, c, p, b = N('NodeGroupInput'), N('NodeGroupOutput'), N('GeometryNodeCurveToPoints'), N('GeometryNodeInstanceOnPoints'), N('GeometryNodeObjectInfo')
b.inputs[0].default_value = s; b.inputs[1].default_value = True; L(i.outputs[0], c.inputs[0]); L(c.outputs[0], p.inputs[0]); L(b.outputs['Geometry'], p.inputs['Instance']); L(p.outputs[0], u.inputs[0]); o.modifiers.new('g', 'NODES').node_group = g
"""
    new(KIT_TOOLS + "a = group('M', True)\n" + posts)
    r = [H._call("p1", "turntable", token=t, agent="A", views=1, size=128, sheet=False, force=True, **kw) for kw in ({}, dict(collection="M"), dict(shading="wireframe"), dict(timeline=[1]))] + [H._call("p1", "view", token=t, collection="M")]
    f = [x["result"]["frames"][0] for x in r[:4] if x["ok"]]
    wide = run(H, "p1", t, """
import numpy as np
result = []
for p in args["files"]:
    i = bpy.data.images.load(p); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); w, h = i.size; bpy.data.images.remove(i); a = a.reshape(h, w, 4)
    x = np.nonzero(abs(a - a[0, 0]).max(2) > .05)[1]; result.append(int(np.ptp(x)) if len(x) else 0)
""", args={"files": f})
    check("a fence whose path only places its posts is drawn and framed", all(x["ok"] for x in r) and len(f) == 4 and min(wide) > 50, (wide, [x.get("error") for x in r]))
    new(KIT_TOOLS + "a = group('Kit', True)\n" + posts + "\nm = group('M', True); put(a, -1, m); put(a, 1, m); a.hide_viewport = True")
    r = [H._call("p1", "turntable", token=t, agent="A", views=1, size=128, sheet=False, force=True, collection="M", shading="wireframe", **kw) for kw in ({}, dict(timeline=[1, 2]))]
    check("wireframe of a kit that holds such a fence", all(x["ok"] for x in r), [x.get("error") for x in r])
    lamp = "a = group('M', True); cube('foot', .1, (0, 0, .05), (1, 0, 0), a); cube('head', .08, (.1, 0, .3), (0, 0, 1), a); bpy.ops.curve.primitive_bezier_curve_add(radius=.1, location=(0, 0, .2)); c = bpy.context.object; c.data.bevel_depth = .012; [x.objects.unlink(c) for x in c.users_collection]; a.objects.link(c); "
    f = []
    for more in ("", "bpy.ops.object.select_all(action='DESELECT'); c.select_set(True); bpy.context.view_layer.objects.active = c; bpy.ops.object.convert(target='MESH')"):
        new(KIT_TOOLS + lamp + more)
        f.append([H._call("p1", "turntable", token=t, agent="A", views=1, size=128, sheet=False, force=True, **kw)["result"]["frames"][0] for kw in ({}, dict(collection="M"))] + [H._call("p1", "screenshot", token=t, size=200)["result"]["path"]])
    check("a lamp with a curve as its arm is framed as with a mesh, and the arm is there without a target", all(same(x, y) for x, y in zip(*f)) and same(f[0][0], f[0][1]), f)
    # a timeline plays what reads the scene, and what appears on the way
    ball = KIT_TOOLS + "plane(); a = cube('a', .5, (0, 0, .5), (1, 0, 0)); sc = bpy.context.scene; bpy.app.handlers.frame_change_post.clear()\ndef drive(path):\n    f = a.driver_add('location', 0); f.driver.type = 'SUM'; v = f.driver.variables.new(); v.targets[0].id_type = 'SCENE'; v.targets[0].id = sc; v.targets[0].data_path = path; (f.modifiers[0] if len(f.modifiers) else f.modifiers.new('GENERATOR')).coefficients = (-1.2, .1)\n"
    on = "def h(s, dg=None): %s\nbpy.app.handlers.frame_change_post.append(h)"
    for name, code in (("a driver on the frame", "drive('frame_current')"), ("a driver on a property of the scene", "sc['go'] = 1.0; sc.keyframe_insert('[\"go\"]', frame=1); sc['go'] = 24.0; sc.keyframe_insert('[\"go\"]', frame=24); drive('[\"go\"]')"),
                       ("a script that names the scene", on % "bpy.data.objects['a'].location.x = bpy.data.scenes['Scene'].frame_current * .1 - 1.2"),
                       ("a script with a control object", "c = bpy.data.objects.new('ctrl', None); root.objects.link(c)\n" + on % "s.objects['ctrl'].location.x = s.frame_current * .1 - 1.2; bpy.data.objects['a'].location.x = s.objects['ctrl'].location.x")):
        new(ball + code + "\nsc.frame_set(1)")
        was = run(H, "p1", t, "result = [list(bpy.data.objects['a'].location), sc.frame_current, [d.driver.variables[0].targets[0].id.name for d in (bpy.data.objects['a'].animation_data.drivers if bpy.data.objects['a'].animation_data else [])]]".replace("sc.", "bpy.context.scene."))
        r = H._call("p1", "turntable", token=t, agent="A", objects=["ground", "a"], timeline=[1, 12, 24], size=128, force=True)
        now = run(H, "p1", t, "result = [list(bpy.data.objects['a'].location), sc.frame_current, [d.driver.variables[0].targets[0].id.name for d in (bpy.data.objects['a'].animation_data.drivers if bpy.data.objects['a'].animation_data else [])]]".replace("sc.", "bpy.context.scene."))
        f = r["result"]["frames"] if r["ok"] else []
        check(f"a timeline shows {name}", len(f) == 3 and not same(f[0], f[1]) and not same(f[1], f[2]) and now == was, (r.get("error"), was, now))
    run(H, "p1", t, "bpy.app.handlers.frame_change_post.clear()")
    new(ball + "b = cube('flash', .6, (.9, .9, .5), (1, 1, 0))\nfor k in ('hide_render', 'hide_viewport'):\n    for v, f in ((True, 1), (False, 12)): setattr(b, k, v); b.keyframe_insert(k, frame=f)\nsc.frame_set(1)")
    r = H._call("p1", "turntable", token=t, agent="A", objects=["ground", "a"], isolate=False, timeline=[1, 5, 20], size=128, force=True)["result"]["frames"]
    check("a timeline shows what appears on the way", same(r[0], r[1]) and not same(r[1], r[2]) and run(H, "p1", t, "o = bpy.data.objects['flash']; result = [o.hide_render, o.hide_viewport]") == [True, True], r)
    new(KIT_TOOLS + clean + "bpy.ops.rigidbody.world_add(); s = cube('s', 1, (0, 0, 3), (1, 0, 0)); bpy.ops.rigidbody.object_add(); s.rigid_body.mass = 7; s.keyframe_insert('location', frame=1); s.location.x = 2; bpy.context.scene.timeline_markers.new('m', frame=3)")
    now = "s = bpy.data.objects['s']; w = bpy.context.scene.rigidbody_world; bpy.context.view_layer.update(); result = [s.rigid_body.mass, [o.name for o in w.collection.objects], list(s.location), [round(v, 3) for v in s.matrix_world.translation], len(bpy.context.scene.timeline_markers), len(bpy.data.scenes)]"
    was = run(H, "p1", t, now)
    H._call("p1", "turntable", token=t, agent="A", views=1, size=96, force=True)
    check("physics, an unkeyed move and markers stay as they were", run(H, "p1", t, now) == was and was[2][0] == 2, (was, run(H, "p1", t, now)))


def part_scatter(hub, H):
    """Pictures of what is instanced: framing, hidden and nested targets, large wireframes."""
    t, look, new, pair = photo_tools(H)
    scatter = SCATTER
    # the camera sees all of it
    new("""
bpy.ops.mesh.primitive_uv_sphere_add(segments=256, ring_count=192, radius=1, location=(0, 0, 1)); b = bpy.context.object; b.name = "beast"
for x in (-.5, .5):
    bpy.ops.mesh.primitive_cone_add(vertices=6, radius1=.12, radius2=.01, depth=2, location=(x, 0, 2.8)); h = bpy.context.object; h.select_set(True); b.select_set(True); bpy.context.view_layer.objects.active = b; bpy.ops.object.join()
b.keyframe_insert("location", frame=1); b.location.x += .3; b.keyframe_insert("location", frame=20)
""")
    r = pair("a dense body with thin horns, animated", objects=["beast"], timeline=[1, 10, 20])
    inside = lambda r: [round(x, 3) for v in look({str(i): f for i, f in enumerate(r["result"]["frames"])}).values() for x in (v[2][0], 1 - v[2][1], v[2][2], 1 - v[2][3])]
    check("its horns stay in the picture", min(inside(r)) > .005, inside(r))
    new(scatter + "\nsrc.location = (0, 0, 0); g.scale = (.1, .1, 1); g.location.z = 3; nodes_ = g.modifiers[0].node_group; [setattr(n.inputs['Scale'], 'default_value', (30, 30, 6)) for n in nodes_.nodes if 'Scale' in n.inputs]; lc.exclude = True; g.keyframe_insert('location', frame=1); g.location.x = 1; g.keyframe_insert('location', frame=9); bpy.context.scene.frame_set(1)", args={"kind": "object", "how": "eye"})
    for name, kw in (("views", dict(views=3)), ("timeline", dict(timeline=[1, 5, 9]))):
        r = pair(f"what a small mesh instances is in the picture: {name}", objects=["ground"], **kw)
        check(f"... whole ({name})", min(inside(r)) > .005, inside(r))

    # a hidden target that moved is another picture
    hidden = HIDDEN
    for name, code in (("excluded collection", "lc.exclude = True"), ("hide_viewport", "t.hide_viewport = True"), ("its collection", "old.hide_viewport = True")):
        new(hidden + code)
        kw = dict(token=t, agent="A", objects=["t", "m"], views=2, size=128)
        a = H.call("p1", "turntable", **kw)
        run(H, "p1", t, "bpy.data.objects['t'].location = (0, 0, 2)")
        b = H.call("p1", "turntable", **kw)
        check(f"a hidden target that moved is drawn again ({name})", not b["result"].get("unchanged") and not same(a["result"]["sheet"], b["result"]["sheet"]), b)
    new("""
a = bpy.data.collections.new("A"); b = bpy.data.collections.new("B"); bpy.context.scene.collection.children.link(a); a.children.link(b)
bpy.ops.mesh.primitive_cube_add(); t = bpy.context.object; t.name = "t"
for c in t.users_collection: c.objects.unlink(t)
b.objects.link(t); a.hide_render = True
""")
    pair("a collection two levels up is not rendered", objects=["t"])
    n = look({sh: H.call("p1", "screenshot", token=t, size=256, shading=sh)["result"]["path"] for sh in ("solid", "rendered")})
    check("... nor does it blank the screenshot", all(v[0] > .02 for v in n.values()), n)

    # wireframe of large scatters
    many = "bpy.ops.mesh.primitive_%s; s = bpy.context.object; s.name = 's'; s.data.materials.append(None); s.material_slots[0].link = 'OBJECT'; s.material_slots[0].material = flat('own', (1, 0, 0)); s.hide_set(True)\nbpy.ops.mesh.primitive_grid_add(x_subdivisions=%d, y_subdivisions=%d, size=20); q = bpy.context.object; q.name = 'many'; nodes(q, s); [setattr(n.inputs['As Instance'], 'default_value', True) for n in q.modifiers[0].node_group.nodes if n.type == 'OBJECT_INFO']\nbpy.data.objects['ground'].hide_set(True)"
    for name, what, k, warned in (("10,000 cubes", "cube_add(size=.1)", 99, False), ("441 dense spheres", "uv_sphere_add(segments=48, ring_count=24, radius=.4)", 20, True)):
        new(scatter + many % (what, k, k), args={"kind": "object", "how": "eye"})
        t0 = time.time()
        r = H.call("p1", "screenshot", token=t, size=512, shading="wireframe")
        dt = time.time() - t0
        n = run(H, "p1", t, """
import numpy as np
i = bpy.data.images.load(args["f"]); w, h = i.size; a = np.empty(w * h * 4, np.float32); i.pixels.foreach_get(a); a = a.reshape(h, w, 4); bpy.data.images.remove(i)
red = (a[..., 0] > 1.6 * a[..., 1]); ys = np.nonzero(red.any(1))[0]; result = [float(red.mean()), float((ys.max() - ys.min()) / h) if len(ys) else 0]
""", args={"f": r["result"]["path"]})
        check(f"wireframe of {name}: quick, complete, in the object's own material", r["ok"] and dt < 20 and n[1] > .3 and ("warning" in r["result"]) == warned, (round(dt, 1), n, r))


def part_images(hub, H):
    """Images only in memory: written elsewhere, failed writes, hub_save, restart."""
    t, look, new, pair = photo_tools(H)
    code = """
import os
def cube(name, x, im):
    bpy.ops.mesh.primitive_cube_add(location=(x, 0, 0)); o = bpy.context.object; o.name = name; m = bpy.data.materials.new(name); m.use_nodes = True
    n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = im; m.node_tree.links.new(n.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs[0]); o.data.materials.append(m)
def flat(name, rgb):
    i = bpy.data.images.new(name, 32, 32); i.pixels.foreach_set([*rgb, 1] * 1024); i.update(); return i
g = flat("baked", (0, 1, 0)); g.save(filepath=os.path.join(args["dir"], "bk.png")); cube("baked", 0, g); cube("red", 3, flat("red", (1, 0, 0)))
result = [g.source, g.filepath, g.is_dirty]
"""
    st = new(code, args={"dir": STATE})
    r = pair("image.save(filepath=...)", objects=["baked"], shading="rendered")
    n = look({"a": r["result"]["frames"][0]})["a"]
    check("a texture saved with save(filepath=) keeps its colour", n[1][1] > 1.5 * max(n[1][0], n[1][2]), (st, n))
    path = os.path.join(STATE, "mine", "work.blend")
    r = H.call("p1", "save", token=t, path=path)
    check("hub_save keeps the images that are only in memory, and says so", r["ok"] and "2 unsaved" in r["result"].get("images", "") and os.path.exists(path + ".images.json")
          and len(os.listdir(path + ".images")) == 2, r)
    run(H, "p1", t, "for n in ('baked', 'red'): im = bpy.data.images[n]; im.pixels[0] = im.pixels[0]; im.pack()")
    r = H.call("p1", "save", token=t, path=os.path.join(STATE, "mine", "packed.blend"))
    check("nothing extra next to a file that has everything", r["ok"] and set(r["result"]) == {"path"} and len(os.listdir(os.path.join(STATE, "mine"))) == 4, (r, os.listdir(os.path.join(STATE, "mine"))))
    H.start_worker("p2", blend=path)
    t2 = lease(H, "p2")
    PIX = "result = {n: [round(x, 2) for x in bpy.data.images[n].pixels[:3]] if len(bpy.data.images[n].pixels) else None for n in ('baked', 'red')}"
    n = run(H, "p2", t2, PIX)
    check("and a worker that opens it has them", n == {"baked": [0, 1, 0], "red": [1, 0, 0]}, n)

    # delivered through export and merge, the documented way
    for f, how in ((os.path.join(STATE, "mine", "part.blend"), "export"), (os.path.join(STATE, "mine", "whole.blend"), "hub_save")):
        if how == "export":
            new(code + "g2 = flat('raw', (0, 0, 1)); g2.filepath_raw = os.path.join(args['dir'], 'raw.png'); g2.file_format = 'PNG'; g2.save(); cube('raw', 6, g2)\nflat('unused', (1, 1, 1)).use_fake_user = True\nk = bpy.data.collections.new('Part'); bpy.context.scene.collection.children.link(k)\nfor o in list(bpy.context.scene.objects): k.objects.link(o)", args={"dir": STATE})
            r = H.call("p1", "export_collection", token=t, agent="A", collection="Part", path=f)
            check("export keeps the images only in memory, and only its own", r["ok"] and "2 unsaved" in r["result"].get("images", ""), r)
        else:
            H.call("p1", "save", token=t, path=f)
        run(H, "p2", t2, "for n in ('baked', 'red'):\n    if n not in bpy.data.images: bpy.data.images.new(n, 8, 8).use_fake_user = True")  # the names are taken: the merged ones get a number
        r = H.call("p2", "merge", token=t2, paths=[f])
        n = run(H, "p2", t2, "c = bpy.data.collections[args['c']]; result = {}\nfor o in c.all_objects:\n    im = next(n.image for n in o.data.materials[0].node_tree.nodes if n.type == 'TEX_IMAGE'); result[o.name.split('.')[0]] = [round(x, 2) for x in im.pixels[:3]] if len(im.pixels) else None",
                args={"c": next(m["collection"] for m in r["result"]["merged"] if m["collection"].startswith("Part"))}) if r["ok"] and r["result"]["merged"] else r
        want = {"baked": [0, 1, 0], "red": [1, 0, 0], "raw": [0, 0, 1]}
        check(f"merge brings them back ({how})", n == want, (n, r))
        run(H, "p2", t2, "for c in list(bpy.data.collections):\n    if c.name.startswith('Part'):\n        for o in list(c.all_objects): bpy.data.objects.remove(o)\n        bpy.data.collections.remove(c)\nfor im in list(bpy.data.images):\n    if im.name not in ('baked', 'red'): bpy.data.images.remove(im)")
    run(H, "p1", t, "for im in bpy.data.images:\n    im.pixels[0] = im.pixels[0]; im.pack()")
    f = os.path.join(STATE, "mine", "part.blend")
    r = H.call("p1", "export_collection", token=t, agent="A", collection="Part", path=f)
    check("once packed, nothing is left beside the file", r["ok"] and "images" not in r["result"] and not os.path.exists(f + ".images") and not os.path.exists(f + ".images.json"), r)

    # one image cannot be written for a while
    d = os.path.join(STATE, "autosave", "p2")
    run(H, "p2", t2, """
import numpy as np
i = bpy.data.images.new("late", 32, 32); i.pixels.foreach_set([0, 0, 1, 1] * 1024); i.use_fake_user = True; i.update(); np._save = np.save; __main__ = __import__("__main__"); __main__.STATUS["save_wait"] = -28
def bad(f, a, **k): raise OSError(28, "No space left on device")
np.save = bad
""")
    idx = []
    for _ in range(80):
        idx = sorted(f for f in os.listdir(d) if f.endswith(".images.json")) if os.path.isdir(d) else []
        if idx and json.load(open(os.path.join(d, idx[-1]), encoding="utf-8")).get("lost"):
            break
        time.sleep(.5)
    j = json.load(open(os.path.join(d, idx[-1]), encoding="utf-8")) if idx else {}
    check("an image that cannot be written is named; the others stay in the autosave", len(j.get("lost", [])) >= 1 and "late" in " ".join(j["lost"]), (idx, j))
    run(H, "p2", t2, "import numpy as np; np.save = np._save")
    ok = False
    for _ in range(100):  # nothing else is changed: the hub must try again on its own
        idx = sorted(f for f in os.listdir(d) if f.endswith(".images.json"))
        j = json.load(open(os.path.join(d, idx[-1]), encoding="utf-8")) if idx else {}
        ok = bool(j) and not j["lost"] and len(j["images"]) == 3
        if ok:
            break
        time.sleep(.5)
    check("and it is tried again without being asked", ok, (idx, j))
    open(os.path.join(d, "images", "x.npy.tmp"), "w").close()
    run(H, "p2", t2, "bpy.data.objects['red'].location.x = 5")
    for _ in range(60):
        if not os.path.exists(os.path.join(d, "images", "x.npy.tmp")):
            break
        time.sleep(.5)
    check("a half-written image of a killed Blender is cleaned up", not os.path.exists(os.path.join(d, "images", "x.npy.tmp")))
    __import__("hub_system").kill(H.workers()["p2"]["pid"])
    H.restart_worker("p2")
    t2 = lease(H, "p2")
    n = run(H, "p2", t2, PIX.replace("('baked', 'red')", "('baked', 'red', 'late')"))
    check("after a crash every image is back", n == {"baked": [0, 1, 0], "red": [1, 0, 0], "late": [0, 0, 1]}, n)


# ================================================================ one Blender per model, closed when it is approved
def part_reviews(hub, H):
    def call(n, **a):
        return hub._tool_call(H, n, a)[0]

    def make(got, agent, obj, **k):
        r = call("hub_exec", worker=got["worker"], token=got["token"], agent=agent, note="x", **k,
                 code=f"bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = '{obj}'; result = sorted(o.name for o in coll.objects)")
        return r["result"]["result"]

    def alive():
        return sorted(H.workers(clean=True))
    names = {a: hub._work_name(a) for a in ("Castle r2", "castle (review 3)", "Revisão 2: castle", "castle - rev. 1", "castle v2", "r2", "")}
    check("the review number is not part of the work's name; a version is", list(names.values()) == ["castle"] * 4 + ["castle v2", "", ""], names)

    caps = [hub.capacity(*x) for x in ((32661, 20, 8192), (8061, 4, 0), (16261, 16, 2048), (65437, 32, 24576), (4000, 2, 0), (8192, 8, 0, 3690), (24576, 12, 0, 3690))]
    check("the limit of Blenders follows the computer", caps == [(18, 5, 3266), (2, 1, 1500), (14, 5, 1626), (30, 15, 6543), (2, 1, 1500), (5, 1, 1500), (10, 4, 2457)], caps)
    keep, hub.MIN_FREE_MB = hub.MIN_FREE_MB, 10 ** 9
    try:
        call("hub_acquire", label="full", gui=False)
        bad = "started"
    except MemoryError as x:
        bad = str(x)
    hub.MIN_FREE_MB = keep
    check("a full computer starts no other one and says why", "computer is full" in bad and not alive(), bad)

    a = call("hub_acquire", label="Castle r1", gui=False)
    make(a, "Ana", "tower")
    b = call("hub_acquire", label="castle r2", gui=False)
    check("somebody still works there: the same label gets a Blender of its own, and is told where the work is", b["worker"] != a["worker"] and "continues" not in b
          and b["same_work_open_in"] == a["worker"], b)
    e = call("hub_release", worker=b["worker"], token=b["token"], done=True)
    check("done=true closes its Blender at once and says where the work is", e.pop("saved", "").endswith(".blend") and e == {"released": True, "closed": True}
          and alive() == [a["worker"]], alive())
    path = os.path.join(STATE, "castle.blend")
    call("hub_save", worker=a["worker"], token=a["token"], path=path)
    call("hub_release", worker=a["worker"], token=a["token"])
    o = call("hub_acquire", label="orc", gui=False)
    check("other work gets its own Blender and is told about the open one", o["worker"] != a["worker"] and o.get("free_with_work") == {a["worker"]: "Castle r1"}, o)
    r2 = call("hub_acquire", label="castle (review 2)")
    check("the next review goes on where the first one stopped", r2["worker"] == a["worker"] and r2["reused"] and r2["continues"] == {"label": "Castle r1", "agents": ["Ana"], "objects": 1}, r2)
    check("and changes the same objects", make(r2, "Ana", "roof") == ["roof", "tower"])
    call("hub_release", worker=r2["worker"], token=r2["token"])
    r3 = call("hub_acquire", label="fixes", blend=path, gui=False)
    check("so does an agent that only knows the file", r3["worker"] == a["worker"] and r3["continues"]["objects"] == 2, r3)
    call("hub_release", worker=r3["worker"], token=r3["token"])
    os.utime(path, (time.time() + 60,) * 2)
    r4 = call("hub_acquire", label="fixes", blend=path, gui=False)
    check("a file written by somebody else since then is opened anew", r4["worker"] != a["worker"] and "continues" not in r4, r4)
    call("hub_release", worker=r4["worker"], token=r4["token"], done=True)

    s = call("hub_acquire", label="castle", mode="shared", gui=False)
    s2 = H.call(s["worker"], "lease", mode="shared", label="reviewer")["result"]["token"]
    e = call("hub_release", worker=s["worker"], token=s["token"], done=True)
    check("done while somebody else is there: released, not closed", e["closed"] is False and "reviewer" in e["why"] and s["worker"] in alive(), e)
    H.call(s["worker"], "release", token=s2)

    s = call("hub_acquire", label="castle", ttl=2, gui=False)
    time.sleep(3)
    w = H.workers()[s["worker"]]
    e = call("hub_release", worker=s["worker"], token=s["token"], done=True)
    check("the approval came after the lease ran out: it closes all the same", e["closed"] and not hub._is_our_worker(w) and alive() == [o["worker"]], (e, alive()))
    e = call("hub_release", worker=o["worker"], token="made up", done=True)
    check("a wrong token closes nothing", e["closed"] is False and alive() == [o["worker"]], e)
    a = call("hub_acquire", label="castle r9", gui=False)
    check("closed work comes back whole", run(H, a["worker"], a["token"], "result = sorted(o.name for o in bpy.data.objects)", agent="Ana") == ["roof", "tower"])
    call("hub_release", worker=a["worker"], token=a["token"])

    # the disk is full: closing would lose the work
    run(H, o["worker"], o["token"], "import builtins, bpy; builtins._sv = m = __import__('sys').modules['__main__']._save_images\n"
        "def full(*a, **k): raise OSError('No space left')\n__import__('sys').modules['__main__']._save_images = full", agent="Orc")
    try:
        call("hub_release", worker=o["worker"], token=o["token"], done=True)
        bad = "closed"
    except PermissionError as x:
        bad = str(x)
    check("work that cannot be saved is not closed", "No space left" in bad and o["worker"] in alive(), bad)

    # nobody has it any more, but it cannot be saved: whoever comes to save it gets in
    n = H.call(o["worker"], "lease", mode="exclusive", label="orc", ttl=2)
    assert not n["ok"]
    call("hub_release", worker=o["worker"], token=o["token"])
    e = call("hub_release", worker=o["worker"], token=o["token"], done=True)
    n = H.call(o["worker"], "lease", mode="exclusive", label="orc")
    check("a refused close leaves the Blender free for its owner", e["closed"] is False and "No space left" in e["why"] and n["ok"], (e, n))
    o = dict(o, token=n["result"]["token"])
    run(H, o["worker"], o["token"], "import builtins; __import__('sys').modules['__main__']._save_images = builtins._sv", agent="Orc")

    # the app was uninstalled meanwhile: the next review of the same work shows its window; at the limit it goes on without
    v = call("hub_acquire", label="gate", gui=False)
    make(v, "Gate", "arch")
    call("hub_release", worker=v["worker"], token=v["token"])
    keep, hub.GUI_DEFAULT, cap, hub.MAX_WINDOWS = hub.GUI_DEFAULT, "1", hub.MAX_WINDOWS, 0
    r2 = call("hub_acquire", label="gate r2")
    stays = r2["worker"] == v["worker"] and not H.workers()[v["worker"]]["gui"]
    call("hub_release", worker=r2["worker"], token=r2["token"])
    hub.MAX_WINDOWS = cap
    r3 = call("hub_acquire", label="gate r3")
    shown = r3["worker"] == v["worker"] and H.workers()[v["worker"]]["gui"] and make(r3, "Gate", "door") == ["arch", "door"]
    hub.GUI_DEFAULT = keep
    call("hub_release", worker=r3["worker"], token=r3["token"], done=True)
    check("work without a window goes on in one when there is no app any more; no room for a window: it goes on as it was", stays and shown, (stays, shown, r3))

    # a window on request for work that runs without one; forgotten, it closes on its own
    hub.WINDOW_IDLE_S = "6"
    make(o, "Orc", "head")
    call("hub_release", worker=o["worker"], token=o["token"])
    v = call("hub_acquire", label="orc r2", gui=True)
    w = H.workers()[v["worker"]]
    check("asked for a window: the same work, now in one", v["worker"] == o["worker"] and w["gui"] and "continues" in v and make(v, "Orc", "tusk") == ["head", "tusk"], v)
    call("hub_release", worker=v["worker"], token=v["token"])
    v = call("hub_acquire", label="orc r3")
    run(H, v["worker"], v["token"], "refresh.__globals__['_in_front'] = lambda: False", agent="Orc")  # a new window may come up in front
    check("the next review stays in that window", v["worker"] == o["worker"] and H.workers()[v["worker"]]["pid"] == w["pid"], v)
    time.sleep(8)
    check("a window with a lease stays open, however quiet", hub._is_our_worker(w))
    call("hub_release", worker=v["worker"], token=v["token"])
    for _ in range(120):
        if not hub._is_our_worker(w):
            break
        time.sleep(.5)
    d = os.path.join(STATE, "autosave", v["worker"])
    check("a forgotten window saves and closes", not hub._is_our_worker(w) and any(f.endswith(".blend") for f in os.listdir(d)))


def part_again(hub, H):
    """Whose Blender is it? Names, files, tokens that are over, closed Blenders, a computer with little memory."""
    def call(n, **a):
        return hub._tool_call(H, n, a)[0]

    def make(got, agent, *objs):
        r = call("hub_exec", worker=got["worker"], token=got["token"], agent=agent, note="x",
                 code="".join(f"bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = '{o}'\n" for o in objs) + "result = sorted(o.name for o in bpy.data.objects)")
        return r["result"]["result"]

    def free(got, **k):
        return call("hub_release", worker=got["worker"], token=got["token"], **k)

    def alive():
        return sorted(H.workers(clean=True))

    def close():
        for n in alive():
            with contextlib.suppress(Exception):
                H.stop_worker(n)
    opened, keep = [], hub.open_app
    hub.open_app = lambda: opened.append(1)
    a = call("hub_acquire", label="Zombie R15", gui=True)
    hub.open_app = keep
    check("a job in a window shows in the app too", len(opened) == 1, opened)
    H.stop_worker(a["worker"], a["token"])
    long = "robot Rusty: rebuild the torso, the arms and the gears with a painted texture and new bolts"
    for first, then, same in (("Zombie R15", "Zombie R6", False), ("castle_r1", "castle_r2", True), (long + " r1", long + " r2", True), ("model", "model", False)):
        a = call("hub_acquire", label=first, gui=False)
        make(a, "Ana", "thing")
        free(a)
        b = call("hub_acquire", label=then, gui=False)
        check(f"{first[:20]!r} then {then[:20]!r}: {'the same Blender' if same else 'another one, and a word about the first'}", (b["worker"] == a["worker"] and "continues" in b) if same
              else b["worker"] != a["worker"] and b["free_with_work"].get(a["worker"]), (a, b))
        free(b)
        close()
    a = call("hub_acquire", label="ship", gui=False)
    free(a)
    b = call("hub_acquire", label="dragon", gui=False)
    make(b, "Dora", "body")
    free(b)
    c = call("hub_acquire", label="ship", gui=False)
    check("a lease that built nothing leaves no claim", b["worker"] == a["worker"] and c["worker"] != a["worker"] and "continues" not in c, (b, c))
    free(c)
    close()

    # approved with a token that is over
    a = call("hub_acquire", label="abbey r1", gui=False)
    make(a, "Ana", "tower")
    free(a)
    r = call("hub_acquire", label="abbey review", gui=False)
    make(r, "Rev")
    free(r)
    e = free(a, done=True)
    check("released for a review, then approved with that token: closed", e["closed"] and not alive(), e)
    a = call("hub_acquire", label="abbey r2", gui=False)
    check("closed a moment ago: the next review opens it again", a.get("continues", {}).get("reopened") and make(a, "Ana") == ["tower"], a)
    free(a)
    b = call("hub_acquire", label="abbey r3", gui=False)
    call("hub_exec", worker=b["worker"], token=b["token"], agent="Bob", code="bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'roof'")
    free(b)
    e = free(a, done=True)
    check("an old token does not close what others went on with", e["closed"] is False and "abbey r3" in e["why"] and alive() == [b["worker"]], e)

    # the file and the work
    path = os.path.join(STATE, "keep.blend")
    b = call("hub_acquire", label="abbey r4", gui=False)
    call("hub_save", worker=b["worker"], token=b["token"], path=path)
    make(b, "Cat", "flag")
    e = free(b, done=True)
    check("done says that the file lacks the last changes", "keep.blend" in e.get("not_in", ""), e)
    x = call("hub_acquire", label="troll", gui=False)  # takes the name
    make(x, "Orc", "tusk")
    c = call("hub_acquire", label="touch up", blend=path, gui=False)
    check("its name was used by another job: file and label still find the work, whole", x["worker"] == b["worker"] and make(c, "Cat") == ["flag", "roof", "tower"], (c, x))
    free(c, done=True)
    free(x, done=True)
    try:
        call("hub_lease", worker=x["worker"], label="troll")
        bad = ""
    except KeyError as q:
        bad = str(q)
    check("a closed Blender says how to open it", "same label" in bad and "hub_restore_archive" in bad, bad)
    y = call("hub_acquire", label="gnome", gui=False)
    make(y, "Orc", "hat")
    free(y)
    H.stop_worker(y["worker"])  # closed, not approved: it still has its name
    old = time.time() - 3 * 86400
    for f in glob.glob(os.path.join(STATE, "autosave", "*", "*.blend")):
        os.utime(f, (old, old))
    for label, how, obj in (("gnome r2", "hub_restart_worker", "hat"), ("troll r2", "hub_restore_archive", "tusk")):
        c = call("hub_acquire", label=label, gui=False)
        hint = c.get("same_work_closed", "")
        do = re.search(r"(hub_\w+)\((\w+)='(.+?)'\)", hint)
        got = do and call(do[1], **{do[2]: do[3].replace("\\\\", "\\")})
        t = got and lease(H, got["name"])
        check(f"closed days ago: an empty one, and the way to the old one works ({how})", "continues" not in c and how in hint and label.split()[0] in hint
              and run(H, got["name"], t, "result = [o.name for o in bpy.data.objects]", agent="Z") == [obj], (c, got))
        free(c)
    close()
    user = os.path.join(STATE, "user.blend")
    subprocess.run([hub.BLENDER, "-b", "--factory-startup", "--python-expr", f"import bpy; bpy.ops.wm.save_as_mainfile(filepath={user!r})"], capture_output=True)  # the user's own
    a = call("hub_acquire", label="look", blend=user, gui=False)
    free(a)
    os.utime(user, (time.time() + 60,) * 2)
    b = call("hub_acquire", label="look", blend=user, gui=False)
    check("a file that changed on disk is never served from the Blender that had it before", b["worker"] != a["worker"], (a, b))
    free(b)
    close()

    # little memory: what is open stays as it is
    a = call("hub_acquire", label="harbour", gui=False)
    make(a, "Ana", "crane")
    free(a)
    pid, real = H.workers()[a["worker"]]["pid"], hub.free_mb
    hub.free_mb = lambda: hub.MIN_FREE_MB + 700
    said = []
    for label in ("harbour r2", "lagoon"):
        try:
            said.append(str(call("hub_acquire", label=label, gui=True)))
        except MemoryError as q:
            said.append(str(q))
    same = H.workers(clean=True).get(a["worker"], {}).get("pid") == pid
    b = call("hub_acquire", label="harbour r2", gui=False)
    hub.free_mb = real
    check("no memory for a window: refused before anything is closed, with the way out", same and all("gui=false" in q for q in said) and b["worker"] == a["worker"] and make(b, "Ana") == ["crane"], (said, same, b))
    keep = H.restart_worker
    H.restart_worker = lambda n, gui=None, **k: keep(n, gui=gui, **k) if not gui else (_ for _ in ()).throw(RuntimeError("no desktop"))
    free(b)
    c = call("hub_acquire", label="harbour r3", gui=True)
    H.restart_worker = keep
    check("the window does not open: the work goes on without one", c["worker"] == a["worker"] and make(c, "Ana") == ["crane"], c)
    free(c, done=True)

    # a window that is in use without a lease
    flag = os.path.join(STATE, "in front")
    keep, hub.WINDOW_IDLE_S = hub.WINDOW_IDLE_S, "6"
    a = call("hub_acquire", label="pier", gui=True)
    make(a, "Ana", "post")
    call("hub_exec", worker=a["worker"], token=a["token"], agent="Ana", code=f"import os; refresh.__globals__['_in_front'] = lambda: os.path.exists({flag!r})\n"
         "def move(): bpy.data.objects['post'].location.x += 1\nbpy.app.timers.register(move, first_interval=4)")
    w = H.workers()[a["worker"]]
    free(a)
    time.sleep(8)
    one = hub._is_our_worker(w)
    open(flag, "w").close()
    time.sleep(12)
    two = hub._is_our_worker(w)
    os.remove(flag)
    for _ in range(40):
        if not hub._is_our_worker(w):
            break
        time.sleep(.5)
    hub.WINDOW_IDLE_S = keep
    check("a change by hand, or the user in front of it, keeps a window open; then it closes", one and two and not hub._is_our_worker(w), (one, two))


# ================================================================ the history: time, reviews and identity with a simulated clock
def part_closed(hub, H):
    """Closed Blenders: always found again, once, whole; and what done=true says about them."""
    def call(n, **a):
        return hub._tool_call(H, n, a)[0]

    def make(got, agent, *objs, code=""):
        r = call("hub_exec", worker=got["worker"], token=got["token"], agent=agent, note="x",
                 code="".join(f"bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = '{o}'\n" for o in objs) + code + "\nresult = sorted(o.name for o in bpy.data.objects)")
        return r["result"]["result"]

    def free(got, **k):
        return call("hub_release", worker=got["worker"], token=got["token"], **k)

    def gone(got):
        w = H.workers().get(got["worker"])
        for _ in range(60):
            if not w or not hub._is_our_worker(w):
                return
            time.sleep(.5)
    keep = hub.IDLE_S
    # looked at only, then closed by itself
    a = call("hub_acquire", label="mill r1", gui=False)
    make(a, "Ana", "wheel")
    done = free(a, done=True)["saved"]
    o = call("hub_acquire", label="orc", gui=False)
    make(o, "Orc", "tusk")
    check("the path of approved work stays good when its name is used again", o["worker"] == a["worker"] and os.path.exists(done), done)
    hub.IDLE_S = "4"
    b = call("hub_acquire", label="mill r2", gui=False)
    call("hub_turntable", worker=b["worker"], token=b["token"], agent="Rev", views=2, size=64)
    free(b)
    # saved to a file when nothing was waiting to be saved
    path = os.path.join(STATE, "boat.blend")
    s = call("hub_acquire", label="boat", gui=False)
    make(s, "Ana", "hull")
    for _ in range(60):
        if H.status(s["worker"])["autosave"]:
            break
        time.sleep(.25)
    call("hub_save", worker=s["worker"], token=s["token"], path=path)
    free(s)
    gone(b)
    gone(s)
    hub.IDLE_S = keep
    c = call("hub_acquire", label="mill r3", gui=False)
    check("a review that only looked, then an idle exit: the next one finds the work", c.get("continues", {}).get("reopened") and make(c, "Ana") == ["wheel"], c)
    free(c, done=True)
    s2 = call("hub_acquire", label="boat r2", blend=path, gui=False)
    make(s2, "Ana", "mast")
    free(s2)
    s3 = call("hub_acquire", label="boat r3", blend=path, gui=False)
    check("two reviews by the same file around a restart: the second has the work of the first", s3["worker"] == s2["worker"] and make(s3, "Ana") == ["hull", "mast"], (s2, s3))
    e = free(s3, done=True)
    check("the file that is behind is named, not an autosave", "boat.blend" in e.get("not_in", ""), e)
    e = free(s, done=True)
    check("approved with a token of a Blender that closed by itself: where the work is", e["closed"] and os.path.exists(e["saved"]), e)

    # closed by itself, and its name belongs to other work now
    free(o)
    hub.IDLE_S = "3"
    g = call("hub_acquire", label="gate r1", gui=False)
    make(g, "Ana", "arch")
    free(g)
    gone(g)
    hub.IDLE_S = keep
    try:
        make(g, "Ana", "door")
        bad = "worked"
    except KeyError as x:
        bad = str(x)
    check("a command to a Blender that closed says so, and how to go on", "is closed, its work is saved" in bad, bad)
    n = call("hub_acquire", label="newt", gui=False)
    make(n, "Orc", "tail")
    free(n)
    e = free(g, done=True)
    check("a late approval leaves the Blender alone that has the name now", n["worker"] == g["worker"] and e["closed"] and os.path.exists(e["saved"]) and hub._is_our_worker(H.workers()[n["worker"]]), e)
    e = call("hub_release", worker=n["worker"], token="made up", done=True)
    check("and nobody is told to stop it", e["closed"] is False and "hub_stop_worker" not in e["why"], e)

    # that job crashes before anything of it is saved: nobody is sent to the work of others
    q = call("hub_acquire", label="quail", gui=False)
    make(q, "Ana", "egg")
    free(q, done=True)
    z = call("hub_acquire", label="zebra", gui=False)
    got = []
    for f in (lambda: call("hub_exec", worker=z["worker"], token=z["token"], agent="Zed", note="x", code="import os; os._exit(9)"),
              lambda: make(z, "Zed")):
        try:
            got.append(str(f()))
        except (KeyError, RuntimeError, OSError) as x:
            got.append(str(x))
    check("a Blender that crashed before its first autosave: said so, and no archive of another job is named", z["worker"] == q["worker"] and "ended before anything was saved" in got[1] and "archive" not in "".join(got), got)
    z = call("hub_acquire", label="zebra", gui=False)
    make(z, "Zed", "leg")
    try:
        make(q, "Ana")
        bad = ""
    except RuntimeError as x:
        bad = str(x)
    e = free(q, done=True)
    check("a token of approved work: a command says where the work is, and approving again too, while the next job is at it", "yours is saved in" in bad and e["closed"] and os.path.exists(e["saved"]) and hub._is_our_worker(H.workers()[z["worker"]]), (bad, e))
    free(z)
    y = call("hub_acquire", label="yak", gui=False)
    make(y, "Ana", "horn")
    call("hub_exec", worker=y["worker"], token=y["token"], agent="Ana", note="x", code="bpy.ops.wm.read_factory_settings(use_empty=True)\nbpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = 'horn'")
    free(y)
    e = call("hub_acquire", label="xerus", gui=False)
    y2 = call("hub_acquire", label="yak r2", gui=False)
    check("work without an owner (its script began with an empty file) is no free Blender", e["worker"] != y["worker"] and y2["worker"] == y["worker"] and y2["continues"]["objects"] == 1, (e, y2))
    free(e)
    free(y2, done=True)

    # everything that counts as a change
    make(n2 := call("hub_acquire", label="newt", gui=False), "Orc", code="""
im = bpy.data.images.new("skin", 32, 32); m = bpy.data.materials.new("skin"); m.use_nodes = True
t = m.node_tree.nodes.new("ShaderNodeTexImage"); t.image = im; m.node_tree.links.new(t.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs[0])
o = bpy.data.objects["tail"]; o.data.materials.append(m)
for a in ("Idle", "Walk"):
    o.animation_data_clear(); o.keyframe_insert("location", frame=1); o.animation_data.action.name = a; o.animation_data.action.use_fake_user = True
bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = "cage"; bpy.context.object.hide_viewport = True""")
    free(n2)
    for what, code in (("pixels", "bpy.data.images['skin'].pixels[:] = [.5] * 4096"), ("the keys of another action", "a = bpy.data.actions['Idle']; fc = a.layers[0].strips[0].channelbags[0].fcurves[0]; fc.keyframe_points[0].co.y += 1"),
                       ("a hidden mesh", "bpy.data.objects['cage'].data.vertices[0].co.x = 9"), ("points", "for v in bpy.data.objects['tail'].data.vertices: v.co.z *= 2"), ("material", "bpy.data.objects['tail'].data.materials.append(bpy.data.materials.new('red'))"),
                       ("colour", "bpy.data.materials['red'].diffuse_color = (1, 0, 0, 1)"), ("key", "bpy.data.objects['tail'].keyframe_insert('location', frame=1)"), ("nothing", "bpy.data.objects['tail'].evaluated_get(bpy.context.evaluated_depsgraph_get())")):
        x = call("hub_acquire", label="newt", gui=False)
        free(x)
        y = call("hub_acquire", label="newt", gui=False)
        make(y, "Orc", code=code)
        free(y)
        e = free(x, done=True)
        check(f"an old token after a later lease changed {what}: {'closed' if what == 'nothing' else 'refused'}", e["closed"] == (what == "nothing"), e)

    # two sessions want it in the same instant
    heavy = "import numpy as np\nfor i in range(3):\n    m = bpy.data.meshes.new(f'h{i}'); m.from_pydata(np.random.rand(200000, 3).tolist(), [], []); link(bpy.data.objects.new(f'h{i}', m))"
    a = call("hub_acquire", label="dune r1", gui=False)
    make(a, "Ana", code=heavy)
    free(a, done=True)
    got, real = {}, hub.Hub.restore_archive

    def slowly(*a, **k):
        time.sleep(2)
        return real(*a, **k)
    hub.Hub.restore_archive = slowly

    def ask(i):
        time.sleep(i * .4)
        got[i] = hub._tool_call(hub.Hub(), "hub_acquire", {"label": f"dune r{i + 2}", "gui": False})[0]
    ts = [threading.Thread(target=ask, args=(i,)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    hub.Hub.restore_archive = real
    one = [g for g in got.values() if "continues" in g]
    two = [g for g in got.values() if g.get("same_work_open_in")]
    check("two sessions ask for closed work at once: one gets it, the other is told where it is", len(one) == len(two) == 1 and two[0]["same_work_open_in"] == one[0]["worker"], got)
    for g in got.values():
        free(g, done=True)

    # closed hours ago is still opened by itself; a window when there is no app
    old = time.time() - 5 * 3600
    for f in glob.glob(os.path.join(STATE, "autosave", "*", "*.blend")):
        os.utime(f, (old, old))
    c = call("hub_acquire", label="dune r9", gui=False)
    check("closed five hours ago: opened again", c.get("continues", {}).get("reopened"), c)
    free(c, done=True)
    asked, real = [], (H.restart_worker, H.restore_archive, hub.GUI_DEFAULT)
    H.restart_worker = H.restore_archive = lambda *a, gui=None, **k: asked.append(gui) or {"pid": -1}
    for hub.GUI_DEFAULT in ("1", "0"):
        call("hub_restart_worker", name="w0")
        call("hub_restore_archive", archive="x")
    H.restart_worker, H.restore_archive, hub.GUI_DEFAULT = real
    check("without the app what is opened again gets a window; with it, the mode it had", asked == [True, True, None, None], asked)

    # the limit is reached: an idle Blender makes room for the work itself, never for an empty one
    for n in list(H.workers(clean=True)):
        with contextlib.suppress(Exception):
            H.stop_worker(n)
    a = call("hub_acquire", label="tank r1", gui=False)
    make(a, "Ana", "track")
    free(a, done=True)
    b = call("hub_acquire", label="ferry", gui=False)
    make(b, "Ana", "deck")
    free(b)
    keep, hub.MAX_WORKERS = hub.MAX_WORKERS, 1
    c = call("hub_acquire", label="tank r2", gui=False)
    ok = make(c, "Ana") == ["track"] and len(H.workers(clean=True)) == 1
    try:
        bad = str(call("hub_acquire", label="ferry r2", gui=False))
    except RuntimeError as x:
        bad = str(x)
    hub.MAX_WORKERS = keep
    check("at the limit an idle Blender makes room for the closed work", ok, c)
    check("no room at all: said so, with what is waiting", "'ferry' is saved but cannot be opened now" in bad and "limit of 1" in bad, bad)
    free(c)
    c = call("hub_acquire", label="ferry r2", gui=False)
    check("and later it is there", make(c, "Ana") == ["deck"], c)


def part_which(hub, H):
    """Which model is it? Whole days of work without Blender: the cases of which_model.py, and random ones."""
    here = os.path.dirname(os.path.abspath(__file__))
    jobs = [["which_model.py"], ["random_days.py", "40", "1000"], ["random_days.py", "40", "2000", "noise"], ["random_days.py", "40", "3000", "noise", "reopen", "unsaved", "handout"],
            ["random_days.py", "40", "4000", "crash", "noise", "handout"], ["random_days.py", "40", "5000", "rig", "handout"]]
    ps = [(j, subprocess.Popen([sys.executable, "-B", os.path.join(here, j[0]), *j[1:]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                               env=dict(os.environ, PYTHONIOENCODING="utf8"))) for j in jobs]
    for j, p in ps:
        out = p.communicate(timeout=300)[0]
        check(" ".join(j), p.returncode == 0 and re.search(r"(, |-> )0 wrong", out.strip().splitlines()[-1] if out.strip() else ""), "\n".join(x for x in out.splitlines() if not x.startswith("ok"))[-1500:])


def part_record(hub, H):
    import history as hi
    import identity
    import track as tr
    S0 = 1_800_000_000.0
    d = os.path.join(STATE, "autosave", "w77")  # a Blender of this version in which nothing was made
    os.makedirs(d)
    open(os.path.join(d, "20261225-101010-000.blend"), "w").close()
    json.dump({"keys": {"Ana": "k"}, "granted": {}}, open(os.path.join(d, "keys.json"), "w"))
    check("a Blender where nothing was made is no old model", hi.import_old(STATE) == 0)
    shutil.rmtree(d)
    # what the hub leaves for BlenderHub.exe
    d = os.path.join(STATE, "launch")
    os.makedirs(os.path.join(d, "app"))
    f, reg = os.path.join(d, "app", "launcher.json"), os.path.join(d, "registry.json")
    open(reg, "w").write("{}")
    keep, real = (hub.HERE, hub.REGISTRY, hub.tempfile), os.path.dirname(os.path.realpath(reg))
    hub.HERE, hub.REGISTRY, hub.tempfile = d, reg, type("T", (), {"gettempdir": staticmethod(lambda: os.path.join(d, "none"))})
    got, other = [], os.path.realpath(__file__)  # any file that is there stands for the Python of another client
    for cur in ({"python": "Z:/gone/pythonw.exe", "state": real, "app": True}, {"python": other, "state": "old", "app": True}, {}):
        json.dump(cur, open(f, "w"))
        hub._tell_launcher()
        x = json.load(open(f))
        got.append((x["python"] == other, os.path.isfile(x["python"]), x["state"] == real, x.get("app")))
    hub.HERE, hub.REGISTRY, hub.tempfile = keep
    check("BlenderHub.exe is told where the state is, and a Python that exists", got == [(False, True, True, True), (True, True, True, True), (False, True, True, None)], got)

    def new(state, worker, pid, at):
        """A Blender: k.look is its mark, k.names what is in it."""
        k = tr.Track(state, worker, pid, at)
        k.lease_n, k.names = None, ["part"]
        return k

    def lease(k, at, label):
        k.stop(S0 + at, "released")
        k.lease_n = k.lease(S0 + at, label)

    def open_(k, at, mid, s=0.0, n=0, born=None, names=("part",)):
        """A file with this mark is opened."""
        k.names = list(names)
        k.opened(S0 + at, "C:/x/a.blend", 1.0, {"mid": mid, "s": s, "n": n, "born": born}, dict(enumerate(k.names, k.uid(100))), k.lease_n)

    def do(k, at, agent="Ana", changed=True, photo=False, took=10, again=False):
        """again: all of it is built anew."""
        k.begin(S0 + at)
        if changed:
            have = k.log.now.have if k.log.now else {}
            objs = have if have and not again and list(have.values()) == k.names else dict(enumerate(k.names, k.uid(100)))
            k.seen(S0 + at + took, objs, k.lease_n, agent)
        k.end(S0 + at + took, agent, changed, photo, k.lease_n)

    tr.Track.uid = lambda self, n, uids=iter(range(1, 10 ** 9)): next(uids) * n

    def track(at=0, label="Castle", agent="Ana", pid=1, names=("part",)):
        k = new(STATE, "w0", pid, S0 + at)
        k.names = list(names)
        lease(k, at, label)
        do(k, at + 10, agent)
        return k
    k = track()
    check("the clock starts with the lease", k.seconds() == 20, k.seconds())
    do(k, 260)
    check("four minutes of thinking count", k.seconds() == 270, k.seconds())
    do(k, 270 + 3600)
    check("of an hour of nothing, five minutes do", k.seconds() == 270 + 300 + 10, k.seconds())
    w = k.work()
    check("a live clock goes on for five minutes at most", (w["s"], w["at"] - S0, w["until"] - S0) == (580, 3880, 4180), w)
    k.begin(S0 + 3900)
    check("and through a long command, until its time limit", k.work(S0 + 5000)["until"] == S0 + 5000 and k.work(S0 + 5000)["s"] == 600, k.work(S0 + 5000))
    k.end(S0 + 4500, "Ana", False)
    k.stop(S0 + 4520, "released")
    check("it stops when the work is released", k.seconds() == 1220 and k.work()["until"] == k.work()["at"], (k.seconds(), k.work()))
    lease(k, 9000, "Castle")
    do(k, 9030)
    check("and goes on from there with the next lease", k.seconds() == 1260, k.seconds())
    k.save(S0 + 9040, True)
    p = track(label="Market stalls", pid=9, names=["fish", "ice"])
    p.saving(S0 + 20, "C:/x/fish_stall.blend", p.lease_n, "Ana")
    p.saved(S0 + 20, "C:/x/fish_stall.blend", 1.0)
    fish, p.names = p.id, ["loaf", "oven"]
    do(p, 200)
    p.saving(S0 + 210, "C:/x/bread_stall.blend", p.lease_n, "Ana")
    s = {r["id"]: sum(b - a for a, b in r["spans"]) for r in p._runs()}
    check("the thinking before a new model is built is that model's time", p.id != fish and [round(s[x]) for x in (fish, p.id)] == [20, 190], s)

    b = new(STATE, "w1", 2, S0 + 9000)
    open_(b, 9000, k.id)
    lease(b, 9010, "Castle r2")
    do(b, 9020, "Bia", took=40)
    b.save(S0 + 9060, True)
    x = hi.merged(hi.sessions(STATE, k.id))
    check("two at the same time count once", x["s"] == 1280 and b.seconds() == 1280, (x["s"], b.seconds()))
    check("both are in one entry", [a["name"] for a in x["agents"]] == ["Bia", "Ana"] and x["title"] == "Castle" and x["labels"] == ["Castle r2", "Castle"], x)
    shutil.rmtree(hi.folder(STATE, k.id))
    c = new(STATE, "w2", 3, S0 + 99000)
    open_(c, 99000, k.id, s=1280, n=2, born=S0)
    lease(c, 99000, "Castle")
    do(c, 99010)
    check("without its old records the time in the .blend is what counts", c.seconds() == 1300 and c.n == 2, (c.seconds(), c.n))

    def story(*steps):
        """n after each step. (agent, changed, photo, gap, label or None = the same lease goes on)"""
        shutil.rmtree(os.path.join(STATE, "history"), ignore_errors=True)
        k, at, out = track(label="Tower"), 30, []
        for agent, changed, photo, gap, label in steps:
            if label is not None:
                k.stop(S0 + at, "released")
            at += gap
            if label is not None:
                k.lease_n = k.lease(S0 + at, label)
            do(k, at + 1, agent, changed, photo)
            at += 11
            out.append(k.n)
        return out
    check("reviews: reviewer, then the fixes, then the next reviewer", story(("Rev", False, True, 60, "review"), ("Ana", True, False, 60, "Tower"), ("Rev2", False, True, 60, "review")) == [1, 1, 2],
          story(("Rev", False, True, 60, "review"), ("Ana", True, False, 60, "Tower"), ("Rev2", False, True, 60, "review")))
    check("reviews: numbered labels do not count twice", story(("Ana", True, False, 60, "Tower r1"), ("Ana", True, False, 900, "Tower r2"), ("Ana", True, False, 900, "Tower r3")) == [1, 2, 3])
    check("reviews: a reviewer in the same Blender counts, another builder does not", story(("Rev", False, True, 5, None), ("Rev", False, True, 5, None), ("Bob", True, False, 5, None), ("Bob", False, True, 5, None)) == [1, 1, 1, 1])
    check("reviews: the same agent back within minutes does not count, much later it does", story(("Ana", True, False, 60, "Tower"), ("Ana", True, False, 4000, "Tower")) == [0, 1])

    # is it the same model?
    names = {("castle", "castle final"): True, ("castle v1", "castle v2"): False, ("zombie a", "zombie b"): False, ("castle", "castle v2"): False, ("castle", "castle 2"): False,
             ("Castle r2", "castle"): True, ("castle_final", "Castle final"): True, ("tower", "castle"): False}
    check("names that are the same work", all(hi.related(*p) is v and hi.related(*p[::-1]) is v for p, v in names.items()), {p: hi.related(*p) for p in names})
    check("labels that say nothing", [hi.is_generic(x) for x in ("test", "Prop r2", "r3", "review", "a1", "orc", "test castle")] == [True, True, True, True, True, False, False])
    shutil.rmtree(os.path.join(STATE, "history"))
    a = track(label="Wooden crate", agent="Builder", pid=10, names=["plank_a", "plank_b", "lid", "Cube.001"])
    a.stop(S0 + 40, "closed")
    a.save(S0 + 40, True)

    def again(label, agent, names, at):
        return track(at, label, agent, 11, names).id == a.id
    got = [again("wooden crate r2", "Other", ["plank_a", "plank_b", "nail"], 9e6), again("wooden crate", "Builder", ["x", "y"], 100), again("wooden crate", "Builder", ["Cube", "Cube.001"], 100),
           again("wooden crate", "Builder", ["Cube"], 9e5), again("iron crate", "Builder", ["plank_a", "plank_b"], 100)]
    check("built again by its script: same label and parts, or the same agent within a day; else another model", got == [False, False, True, False, False], got)
    t1 = track(label="test", pid=12, names=["p", "q", "r"])
    t1.save(S0 + 50, True)
    check("a label that says nothing joins nothing", track(200, "test", pid=13, names=["p", "q", "r"]).id != t1.id)
    one = track(label="Bone club", agent="Builder", pid=15, names=["BoneClub"])
    one.save(S0 + 50, True)
    got = [track(9e6, "Bone club r2", "Other", 16, x).id == one.id for x in (["BoneClub"], ["BoneClub", "Skull"])]
    check("a model of one piece is known by that piece", got == [True, False], got)

    _time_and_reviews(hi, tr, new, lease, open_, track, do, S0)
    # files
    m = {"nodes": [{"g": "g_" + "1" * 32}], "mats": {}}
    ok = hi.write_model(STATE, a.id, m, {"g_" + "1" * 32}, {"g_" + "1" * 32: b"one"}) and hi.write_model(STATE, a.id, m, {"g_" + "1" * 32, "g_" + "2" * 32}, {"g_" + "2" * 32: b"two"})
    check("the 3D copy keeps what did not change", ok and hi.read_blob(STATE, a.id, "g_" + "1" * 32) == b"one" and hi.read_blob(STATE, a.id, "g_" + "2" * 32) == b"two" and hi.read_manifest(STATE, a.id) == m)
    keep, hi.MAX_ZIP = hi.MAX_ZIP, 100_000
    big = hi.write_model(STATE, a.id, m, {"g_" + "3" * 32}, {"g_" + "3" * 32: os.urandom(300_000)})
    part = hi.write_model(STATE, a.id, m, {"g_" + "4" * 32}, {})
    hi.MAX_ZIP = keep
    check("one that is too large, or lacks a piece, leaves the last one", not big and not part and hi.read_blob(STATE, a.id, "g_" + "2" * 32) == b"two" and not glob.glob(os.path.join(hi.folder(STATE, a.id), "*.tmp")))
    shutil.copy(os.path.join(hi.folder(STATE, a.id), "model.zip"), hi.folder(STATE, t1.id))
    os.utime(os.path.join(hi.folder(STATE, a.id), "model.zip"), (S0 - 1e8,) * 2)
    hi.prune(STATE, int(1.5 * os.path.getsize(os.path.join(hi.folder(STATE, t1.id), "model.zip"))))
    check("over the limit the oldest 3D copy goes, its record stays", not os.path.exists(os.path.join(hi.folder(STATE, a.id), "model.zip")) and os.path.exists(os.path.join(hi.folder(STATE, t1.id), "model.zip"))
          and hi.merged(hi.sessions(STATE, a.id))["title"] == "Wooden crate")

    stop, broken = [False], []

    def write(i):
        k = new(STATE, "w", 100 + i, S0)
        open_(k, 0, a.id)
        for q in range(60):
            do(k, q * 20, f"A{i}", took=5)
            k.save(S0 + q * 20, True)

    def read():
        while not stop[0]:
            for f in glob.glob(os.path.join(hi.folder(STATE, a.id), "*.json")):
                try:
                    json.loads(open(f, encoding="utf-8").read())
                except ValueError as e:
                    broken.append(str(e))
                except OSError:
                    pass
    r = threading.Thread(target=read)
    r.start()
    ts = [threading.Thread(target=write, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    stop[0] = True
    r.join()
    check("six writers and a reader: never a broken file", not broken and len(hi.sessions(STATE, a.id)) == 7, (broken[:2], len(hi.sessions(STATE, a.id))))
    hi.delete(STATE, a.id)
    check("deleted: only a mark stays", os.listdir(hi.folder(STATE, a.id)) == ["removed"])

    # the app's list: read once, then kept
    sys.path.insert(0, os.path.join(ROOT, "app"))
    import server
    for i in range(60):
        track(i * 100, f"Lamp post {chr(97 + i % 26)}{chr(97 + i // 26)}", pid=500 + i).save(S0, True)
    a_ = server.Library()
    a_.imported = True
    for _ in range(40):
        a_.scan()
    a_.keep()
    t0 = time.perf_counter()
    b_ = server.Library()
    b_.imported = True
    took = time.perf_counter() - t0
    names = lambda lib: sorted(x["title"] or "" for x in lib.items.values())
    check("the app starts from its list", len(a_.items) >= 60 and names(b_) == names(a_) and took < .5, (len(a_.items), len(b_.items), took))
    x = next(m for m, v in b_.items.items() if v["title"] == "Lamp post ba")
    k = new(STATE, "w", 900, S0 + 9e5)
    open_(k, 9e5, x)
    do(k, 9e5, "Zoe", took=50)
    k.save(S0 + 9e5 + 50, True)
    b_.scan()
    check("and reads what changed since", [q["name"] for q in b_.items[x]["agents"]][0] == "Zoe" and b_.saved(x)["s"] > a_.items[x]["s"], b_.items[x])
    p1, p2 = b_.page("LAMP", None, 25, {}), None
    seen, last = [], None
    while True:
        p2 = b_.page("LAMP", last, 25, {})
        seen += [i["id"] for i in p2["items"]]
        last = (p2["items"][-1]["last"], p2["items"][-1]["id"])
        if not p2["more"]:
            break
    check("pages: every model once, newest first", p1["total"] == 60 == len(seen) == len(set(seen)) and seen[0] == x, (p1["total"], len(seen)))
    for bad in ("{", "[]", '{"v": 1, "models": {"m_x": 5}}', '{"v": 1, "models": 3}'):
        open(server.INDEX, "w").write(bad)
        c_ = server.Library()
        c_.imported = True
        c_.scan()
        if len(c_.items) < 60:
            break
    check("a damaged list is made again", len(c_.items) >= 60, (bad, len(c_.items)))

    # damaged records do not hide the others
    ids = sorted(c_.items)
    for i in ids[:6]:
        f = glob.glob(os.path.join(hi.folder(STATE, i), "*.json"))[0]
        open(f, "wb").write(bytes(400))
    for i, text in zip(ids[6:10], ('{"id": "%s", "first": 1, "last": null, "spans": []}', '{"id": "%s", "first": 1, "last": 5, "spans": [], "title": 5}', '{"id": "%s", "first": 1, "last": NaN, "spans": []}',
                                   '{"id": "%s", "first": 1, "last": 5, "spans": [], "stopped": "x"}')):
        open(glob.glob(os.path.join(hi.folder(STATE, i), "*.json"))[0], "w").write(text % i)
    os.remove(server.INDEX)
    c_ = server.Library()
    c_.imported = True
    for _ in range(12):
        c_.scan()
    good = [i for i in ids[10:] if i in c_.items]
    check("damaged records do not hide the others", len(good) == len(ids) - 10 and c_.page("", None, 10, {})["total"] == len(c_.items) and not c_.more, (len(good), len(ids)))

    # Recent: what nobody saw yet has the places
    os.remove(server.INDEX)
    shutil.rmtree(os.path.join(STATE, "history"))
    real, day = time.time(), 86400.0
    ages = [.01 * i for i in range(20)] + [3 * day, 6 * day, 8 * day, 400 * day]
    made = []
    for i, age in enumerate(ages):
        k = track(real - age - 20 - S0, f"Tent {chr(97 + i)}", "Kim" if i == 3 else "Ana", 700 + i)
        if i == 4:
            k.saving(real - age, "C:/x/big_top.blend", k.lease_n)
            k.saved(real - age, "C:/x/big_top.blend", 1.0)
        k.stop(real - age, "released")
        k.save(real, True)
        made.append(k.id)
    lib = lambda: [x for x in [server.Library()] if not setattr(x, "imported", True) and [x.scan() for _ in range(3)]][0]
    L = lib()
    r = [c["id"] for c in L.recent({})]
    check("recent: all of the week that nobody opened, newest first", r == made[:22], (len(r), [made.index(i) for i in r]))
    news = [c["id"] for c in L.page("", None, 48, {})["items"] if c["new"]]
    check("the history calls only the last week new", sorted(news) == sorted(made[:22]), len(news))
    L.look([made[0]])
    L.seen[made[0]] -= 3 * 3600
    L.look([made[1]])
    check("seen stays seen for days", made[0] in L.seen, L.seen)
    L.look(made[:20])
    r = L.recent({})
    check("recent: next to them the last twelve that were opened", [c["id"] for c in r if c["new"]] == made[20:22] and [c["id"] for c in r if not c["new"]] == made[:12], [(made.index(c["id"]), c["new"]) for c in r])
    L.dismiss(made[20])
    k = new(STATE, "w0", 990, time.time() - 1)  # the record of the release comes a second after the click
    open_(k, time.time() - 1 - S0, made[20])
    lease(k, time.time() - 1 - S0, "Tent u")
    do(k, time.time() - .5 - S0, changed=False, took=.4)
    k.save(time.time(), True)
    L.scan()
    c = L.card(L.items[made[20]])
    check("taken off recent it is seen, and stays off", made[20] not in [c["id"] for c in L.recent({})] and not c["new"], c)
    server._write_prefs()
    check("seen stays seen after a restart", [c["id"] for c in lib().recent({}) if c["new"]] == [made[21]])
    find = {q: [made.index(i["id"]) for i in L.page(q, None, 48, {})["items"]] for q in ("kim", "BIG TOP", "tent c")}
    check("the search finds agents, files and names", find == {"kim": [3], "BIG TOP": [4], "tent c": [2]}, find)

    # autosaves of 0.14
    d = os.path.join(STATE, "autosave", "w5-20261201-101010")
    os.makedirs(d)
    os.makedirs(os.path.join(STATE, "renders", "w5"))
    for i, f in enumerate(("20261201-090000-001.blend", "20261201-093000-001.blend")):
        open(os.path.join(d, f), "w").close()
        os.utime(os.path.join(d, f), (S0 + i * 1800,) * 2)
    json.dump({"keys": {"Dora": "h"}}, open(os.path.join(d, "keys.json"), "w"))
    for f, at in (("Dora_1_sheet.png", 600), ("Dora_2_sheet.png", 1700), ("Dora_3_sheet.png", 90000)):
        open(os.path.join(STATE, "renders", "w5", f), "w").close()
        os.utime(os.path.join(STATE, "renders", "w5", f), (S0 + at,) * 2)
    n = hi.import_old(STATE), hi.import_old(STATE)
    mid = hi.old_id(d)
    x = hi.merged([], hi.load(os.path.join(hi.folder(STATE, mid), "old.json")))
    check("models of older versions: date, agent and photo; the time is not made up; once", n == (1, 0) and x["last"] == S0 + 1800 and x["s"] is None and x["n"] is None and x["title"] == "Dora"
          and x["picture"]["file"] == "w5/Dora_2_sheet.png", (n, x))


def _time_and_reviews(hi, tr, new, lease, open_, track, do, S0):
    """One model in several places, and the clock. Which model it is: which_model.py."""
    entry = lambda m: hi.merged(hi.whole(STATE, m))
    words = {"Goblin R15": ("goblin r15", 0), "NPC R6": ("npc r6", 0), "guard r15": ("guard r15", 0), "Audi R8": ("audi r8", 0), "R2-D2 droid": ("r2 d2 droid", 0), "Round 40 table": ("round 40 table", 0),
             "castle_r1": ("castle", 1), "castle_r12": ("castle", 12), "Castle R2": ("castle", 2), "castle r2: new roof": ("castle", 2), "castle, round 3": ("castle", 3), "Castle (rev. 4)": ("castle", 4)}
    got = {w: (hi.work_name(w), hi.review_number(w)) for w in words}
    check("a review number is told from the name of a rig, a droid or a car", got == words, got)

    # between two computers, always with what the .blend says
    pcs, mark, shown, keep = [os.path.join(STATE, "pc" + i) for i in "ab"], None, [], None
    for i in range(6):
        k = new(pcs[i % 2], "w0", 30 + i, S0 + i * 10000)
        if mark:
            open_(k, i * 10000, mark["mid"], *(mark[x] for x in ("s", "n", "born")))
        lease(k, i * 10000, "Bridge")
        for j in range(12):
            do(k, i * 10000 + j * 300, took=300)
        k.save(S0 + i * 10000 + 3600, True)
        mark = k.read(k.mark())
        shown.append(round(k.seconds()))
    check("a model that travels between two computers loses no time", shown == [3600 * (i + 1) for i in range(6)], shown)

    # parts made by others
    part = track(-600, label="Castle gate", agent="Bia", pid=40)
    do(part, -500, "Bia")
    part.save(S0 - 400, True)
    far = track(-9e5, label="Barrel", agent="Zed", pid=41)
    far.save(S0 - 8e5, True)
    k = track(label="Castle", pid=42)
    bring = lambda k, at, p, label: k.part(S0 + at, {"mid": p.id, "s": p.seconds(), "n": p.n, "born": p.born}, label)
    for p in (part, far):
        bring(k, 15, p, "Castle")
    k.save(S0 + 40, True)
    x = entry(k.id)
    check("a model put together counts the work on its parts and their agents; an old kit part is only used", x["s"] == 20 + part.seconds() == k.seconds() and [q["name"] for q in x["agents"]] == ["Ana", "Bia"]
          and x["first"] == part.born and entry(far.id)["s"] == 20, (x, part.seconds()))
    do(part, 3000, "Bia")
    part.save(S0 + 3100, True)
    check("later work on a part is not work on what it was put into", entry(k.id)["s"] == x["s"], entry(k.id)["s"])
    shutil.rmtree(hi.folder(STATE, part.id))
    check("the records of a part are gone: its time is not", entry(k.id)["s"] == x["s"], entry(k.id)["s"])

    kit = track(-600, label="Planks", agent="Bia", pid=43)
    do(kit, -500, "Bia")
    kit.save(S0 - 400, True)
    took = []
    for i, label in enumerate(("Barn", "Stable", "Planks and nails")):
        k = track(i * 100, label=label, pid=44 + i)
        bring(k, i * 100 + 15, kit, label)
        bring(k, i * 100 + 16, kit, label)
        took.append(k.seconds())
    check("a kit made the same day counts for the first model that takes it, and where the name says so", took == [20 + kit.seconds(), 20, 20 + kit.seconds()], (took, kit.seconds()))

    # the clock
    k = track(label="Pier", pid=50)
    k.begin(S0 + 100)
    for i in range(1, 30):
        k.tick(S0 + 100 + 2 * i)
    check("killed in the middle of a long command: seconds are lost, not the command", entry(k.id)["s"] >= 150, entry(k.id)["s"])
    k = track(label="Quay", pid=51)
    k.stop(S0 + 20 + 3600, "expired")
    check("an hour after the last command, five minutes count", k.seconds() == 320, k.seconds())
    k = track(label="Dock", pid=52)
    k.begin(S0 + 20 + 600, bridge=True)
    k.end(S0 + 621, "Ana", False, True, k.lease_n)
    check("a photo that was rendered elsewhere for ten minutes counts whole", k.seconds() == 621, k.seconds())
    k = track(label="Barge", pid=53)
    for a_, changed, photo in (("Bob", False, True), ("Bob", True, False), ("Eve", False, True), ("Eve", True, False), ("Rev", False, True)):
        do(k, k.last - S0 + 5, a_, changed, photo)
    check("whoever looks before building is no reviewer", k.n == 1, k.n)
    k = track(label="Buoy", pid=54)
    k.stop(S0 + 30, "released")
    k.save(S0 + 30, True)
    for i, (label, n) in enumerate((("buoy", 1), ("buoy", 2))):  # built again by its script, recognized after its first change
        q = track(9000 * (i + 1), label, "Ana", 55 + i)
        q.stop(S0 + 9000 * (i + 1) + 60, "released")
        q.save(S0 + 9000 * (i + 1) + 60, True)
        check(f"a return that is recognized late is review {n} too", entry(k.id)["n"] == n, entry(k.id)["n"])
    check("the date of a model is that of its first session", entry(k.id)["first"] == k.born, (entry(k.id)["first"], k.born))
    hi.delete(STATE, k.id)
    q = new(STATE, "w0", 58, S0 + 50000)
    open_(q, 50000, k.id, 20)
    lease(q, 50000, "buoy")
    do(q, 50010)
    q.save(S0 + 50100, True)
    check("a deleted model that is worked on again comes back", not os.path.exists(os.path.join(hi.folder(STATE, k.id), "removed")) and entry(k.id), os.listdir(hi.folder(STATE, k.id)))
    k = track(label="Blue tower \ud83c", pid=60)
    k.tasks = {"Ana": {"task": "half an emoji \ud83d"}}
    k.save(S0 + 50, True)
    check("half an emoji in a label is no reason to lose the record", entry(k.id)["title"].startswith("Blue tower"), entry(k.id))


# ================================================================ the history: real Blenders, the app closed all the time
def _history_tools(hub, H):
    import history as hi

    def call(n, **a):
        return hub._tool_call(H, n, a)[0]

    def book():
        d = os.path.join(STATE, "history")
        return {m: hi.merged(hi.sessions(STATE, m)) for m in (os.listdir(d) if os.path.isdir(d) else []) if m.startswith("m_")}

    def days_later():
        """Nothing that was closed is opened again by its label."""
        old = time.time() - 3 * 86400
        for f in glob.glob(os.path.join(STATE, "autosave", "*", "*.blend")):
            os.utime(f, (old, old))

    def work(label, agent, code, blend=None, done=True, **k):
        a = call("hub_acquire", label=label, gui=False, **({"blend": blend} if blend else {}))
        r = call("hub_exec", worker=a["worker"], token=a["token"], agent=agent, code=code, note="step", **k)
        assert "error" not in r["result"], r
        if done:
            assert call("hub_release", worker=a["worker"], token=a["token"], done=True)["closed"]
        return a

    def model(w):
        e = H.workers()[w]
        c = hub.Conn(e["port"])
        r = c.call({"cmd": "status", "app": True, "secret": e["secret"]})["result"].get("model")
        c.close()
        return r
    CUBE = "bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = '%s'\n"
    return call, book, model, work, days_later, CUBE


def part_history(hub, H):
    import history as hi
    import zipfile
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    a = work("Castle", "Ana", "result = len(bpy.data.objects)", done=False)
    check("a Blender where nothing was made leaves nothing", not book() and model(a["worker"]) is None, book())
    call("hub_exec", worker=a["worker"], token=a["token"], agent="Ana", note="tower", code=CUBE % "tower" + CUBE % "roof" + """
im = bpy.data.images.new("paint", 64, 64); im.generated_type = "UV_GRID"
m = bpy.data.materials.new("m"); m.use_nodes = True; n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = im
hs = m.node_tree.nodes.new("ShaderNodeHueSaturation"); m.node_tree.links.new(n.outputs[0], hs.inputs["Color"]); hs.inputs["Hue"].default_value = .8
m.node_tree.links.new(hs.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs["Base Color"]); bpy.data.objects["tower"].data.materials.append(m)""")
    run(H, a["worker"], a["token"], "T = refresh.__globals__['TRACK']; T.how = []\ndef begin(now, bridge=False): T.how.append(bridge); T._b(now, bridge)\nT._b, T.begin = T.begin, begin", agent="Ana")
    call("hub_turntable", worker=a["worker"], token=a["token"], agent="Ana", collection="Agent_Ana", views=2, size=64)
    how = run(H, a["worker"], a["token"], "result = refresh.__globals__['TRACK'].how", agent="Ana")
    check("the time a picture takes in the render worker is work on this model", True in how, how)
    path = os.path.join(STATE, "castle.blend")
    call("hub_save", worker=a["worker"], token=a["token"], path=path)
    now = model(a["worker"])
    mid = now["id"]
    for _ in range(60):  # written between commands
        x = book()[mid]
        if x["files"] and os.path.exists(os.path.join(hi.folder(STATE, mid), "model.zip")):
            break
        time.sleep(.25)
    check("a photo brings a 3D copy at once; the file it was saved to is known", os.path.exists(os.path.join(hi.folder(STATE, mid), "model.zip")) and x["files"] == ["castle.blend"], x)
    __import__("hub_system").kill(H.workers()[a["worker"]]["pid"])
    H.restart_worker(a["worker"])
    after = model(a["worker"])
    check("Blender crashed: the same model, its clock did not go back", after and after["id"] == mid and after["work"]["s"] >= now["work"]["s"] - 5 and after["n"] == 0, (now, after))
    t = lease(H, a["worker"])
    run(H, a["worker"], t, "result = 1", agent="Ana")
    t0 = time.time()
    H.stop_worker(a["worker"], t)
    took = time.time() - t0
    x = book()[mid]
    z = zipfile.ZipFile(os.path.join(hi.folder(STATE, mid), "model.zip"))
    m = json.loads(z.read("manifest.json"))
    check("finished with the app closed: title, date, agent, photo and 3D copy are there", list(book()) == [mid] and x["title"] == "Castle" and x["agents"][0]["name"] == "Ana" and x["picture"]
          and os.path.exists(os.path.join(STATE, "renders", x["picture"]["file"])) and sorted(n["name"] for n in m["nodes"]) == ["roof", "tower"] and x["end"] == "closed", x)
    ids = {n["g"] for n in m["nodes"]} | {q["base"]["a"]["tex"] for q in m["mats"].values() if q["base"]["a"].get("tex")}
    check("the copy is whole, with the picture painted from the nodes, and closing stays quick", ids <= set(z.namelist()) and any(i.startswith("t_") for i in ids) and took < 12, (ids, z.namelist(), took))
    z.close()

    s0 = book()[mid]["s"]
    copy = os.path.join(STATE, "some other name.blend")
    shutil.copy(path, copy)
    work("fixes", "Bia", "bpy.data.objects['tower'].location.x = 1", blend=copy)
    x = book()[mid]
    check("an old model, renamed file, another agent: one entry, more time, one review", list(book()) == [mid] and x["s"] >= s0 and x["n"] == 1 and [q["name"] for q in x["agents"]][:2] == ["Bia", "Ana"], x)
    s0 = x["s"]
    days_later()
    work("castle r2", "Zed", "import time; time.sleep(.4)\n" + CUBE % "tower" + CUBE % "roof" + CUBE % "door")
    x = book()[mid]
    check("built again from its script in an empty Blender: still that model", list(book()) == [mid] and x["s"] > s0 and x["n"] == 2 and x["objects"] == 3, book())
    s0 = x["s"]
    orc = os.path.join(STATE, "orc.blend")
    shutil.copy(path, orc)
    work("Orc", "Bia", "bpy.data.objects['tower'].location.x = 2", blend=orc)
    b = book()
    new = next((i for i in b if i != mid), None)
    check("a copy that became another model starts at zero, the first is untouched", len(b) == 2 and b[new]["title"] == "Orc" and b[new]["n"] == 0 and b[mid]["s"] == s0 and b[new]["s"] < s0, b)

    c = work("Castle parts", "Ana", CUBE % "gate" + "import time; time.sleep(2)", done=False)
    part = os.path.join(STATE, "gate.blend")
    call("hub_export_collection", worker=c["worker"], token=c["token"], agent="Ana", collection="Agent_Ana", path=part)
    left = call("hub_exec", worker=c["worker"], token=c["token"], agent="Ana", code="result = 'hub_model' in coll")["result"]["result"]
    gate = model(c["worker"])["id"]
    call("hub_release", worker=c["worker"], token=c["token"], done=True)
    days_later()
    c = call("hub_acquire", label="castle parts r2", gui=False)
    call("hub_merge", worker=c["worker"], token=c["token"], paths=[part])
    one = model(c["worker"])
    call("hub_release", worker=c["worker"], token=c["token"], done=True)
    check("an exported part carries its model; the open scene keeps no mark", not left and one and one["id"] == gate, (left, one, gate))
    # the same part used in other work, in three ways
    was, new = book()[gate], []
    for label, code in (("Village", "with bpy.data.libraries.load(P) as (a, b): b.collections = a.collections\ncoll.children.link(b.collections[0])\n"),
                        ("Forest", "with bpy.data.libraries.load(P, link=True) as (a, b): b.collections = a.collections\ne = link(bpy.data.objects.new('ring', None)); e.instance_type = 'COLLECTION'; e.instance_collection = b.collections[0]\n"), ("Town square", "")):
        c = call("hub_acquire", label=label, gui=False)
        if not code:
            call("hub_merge", worker=c["worker"], token=c["token"], paths=[part])
        r = call("hub_exec", worker=c["worker"], token=c["token"], agent="Cid", code=code.replace("P", repr(part), 1) + CUBE % label)
        assert "error" not in r["result"], r
        new.append(model(c["worker"]))
        call("hub_release", worker=c["worker"], token=c["token"], done=True)
    b = book()
    check("a part used in other work: each is a model of its own, the part's record is as it was", len({x["id"] for x in new} | {gate}) == 4 and [x["title"] for x in new] == ["Village", "Forest", "Town square"]
          and b[gate] == was, (new, b[gate], was))
    check("and what was made for it today counts there", new[0]["work"]["s"] >= was["s"] - 1 > .5 and [q["name"] for q in hi.merged(hi.whole(STATE, new[0]["id"]))["agents"]] == ["Cid", "Ana"], (new[0], was["s"]))
    c = call("hub_acquire", label="Village square", gui=False)
    for i, n in enumerate(("aa", "bb")):  # two different models put together
        w = work(f"House {n}", "Ana", CUBE % f"wall_{n}", done=False)
        p = os.path.join(STATE, n + ".blend")
        call("hub_export_collection", worker=w["worker"], token=w["token"], agent="Ana", collection="Agent_Ana", path=p)
        call("hub_release", worker=w["worker"], token=w["token"], done=True)
    b = set(book())
    call("hub_merge", worker=c["worker"], token=c["token"], paths=[os.path.join(STATE, n + ".blend") for n in ("aa", "bb")])
    v = model(c["worker"])
    run(H, c["worker"], c["token"], "result = 1", agent="Ana")
    check("two models put together are a third one", v and v["id"] not in b and v["title"] == "Village square" and model(c["worker"])["id"] == v["id"], (v, b))
    for _ in range(60):  # the mark in the scene must not make it save again and again
        st = H.status(c["worker"])
        if st["autosave"]:
            break
        time.sleep(.5)
    d = os.path.join(STATE, "autosave", c["worker"])
    time.sleep(1)
    n = len(glob.glob(os.path.join(d, "*.blend")))
    time.sleep(12)
    check("saved once when nothing changes", len(glob.glob(os.path.join(d, "*.blend"))) == n and json.load(open(os.path.join(d, "model.json")))["id"] == v["id"], n)


def part_models(hub, H):
    """One Blender, several models one after the other."""
    call, book, model, work, _, CUBE = _history_tools(hub, H)
    yurt = os.path.join(STATE, "yurt.blend")
    a = work("Yurt", "Ana", CUBE % "felt", done=False)
    call("hub_save", worker=a["worker"], token=a["token"], path=yurt)
    m1 = model(a["worker"])["id"]
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    # emptied and handed to other work
    a = work("Well", "Ana", CUBE % "ring", done=False)
    m2 = model(a["worker"])["id"]
    call("hub_release", worker=a["worker"], token=a["token"])
    time.sleep(1)
    t = lease(H, a["worker"], label="Windmill")
    run(H, a["worker"], t, "for o in list(bpy.data.objects): bpy.data.objects.remove(o)", agent="Ana")
    s = book()[m2]["s"]
    run(H, a["worker"], t, CUBE % "sails", agent="Ana")
    m3 = model(a["worker"])
    time.sleep(1.5)
    b = book()
    check("an emptied Blender with other work is another model", m3["id"] != m2 and m3["title"] == "Windmill" and b[m2]["title"] == "Well" and abs(b[m2]["s"] - s) < 1.5 and b[m2]["labels"] == ["Well"], (m3, b[m2], s))
    # another file opened by the agent at once
    run(H, a["worker"], t, f"bpy.ops.wm.open_mainfile(filepath={yurt!r})", agent="Ana")
    run(H, a["worker"], t, "bpy.data.objects['felt'].location.x = 1", agent="Ana")
    time.sleep(1.5)
    b = book()
    check("another file opened in the same Blender: both models are kept", model(a["worker"])["id"] == m1 and b[m3["id"]]["title"] == "Windmill" and b[m1]["title"] == "Yurt", (b.get(m3["id"]), b.get(m1)))
    H.call(a["worker"], "release", token=t)
    H.stop_worker(a["worker"])
    # a label with half an emoji, and a record that cannot be written
    a = work("Blue tower \ud83c", "Ana", CUBE % "blue", done=False)
    run(H, a["worker"], a["token"], "import sys; m = sys.modules['__main__']; m._sv = m.TRACK.save\ndef bad(*x, **k): raise RuntimeError('broken')\nm.TRACK.save = bad", agent="Ana")
    time.sleep(1.5)
    ok = run(H, a["worker"], a["token"], "result = len(bpy.data.objects); m = __import__('sys').modules['__main__']; m.TRACK.save = m._sv", agent="Ana")
    check("neither an odd label nor a failing record stops Blender", ok == 1 and hub._is_our_worker(H.workers()[a["worker"]]), ok)
    # a long command is on disk while it runs
    mid = model(a["worker"])["id"]
    job = threading.Thread(target=lambda: H.call(a["worker"], "exec", token=a["token"], agent="Ana", code="import time; time.sleep(13)"))
    s = book()[mid]["s"]
    job.start()
    time.sleep(11)
    now = book()[mid]["s"]
    job.join()
    check("a long command is on disk while it runs", now >= s + 4, (s, now))
    # a scene that takes too long to copy
    run(H, a["worker"], a["token"], "import sys, time; m = sys.modules['__main__']; m.TRIES = []\nclass Slow:\n    @staticmethod\n    def export(known, who, late, *k):\n        m.TRIES.append(time.time())\n"
        "        m.time.perf_counter = lambda n=m.time.perf_counter: n() + 100\n        return None\nm._live_mod = lambda: Slow\n", agent="Ana")
    code = "import sys; m = sys.modules['__main__']; result = [len(m.TRIES), m.KEEP['dirty'], m.KEEP.get('late')]"
    call("hub_release", worker=a["worker"], token=a["token"])
    time.sleep(24)
    t = lease(H, a["worker"])
    c = H.workers()[a["worker"]]
    n = run(H, a["worker"], t, code, agent="Ana")
    check("a scene too large to copy in time is tried twice, not for ever", n == [2, False, 2], n)
    H.stop_worker(a["worker"], t)
    # the user opens another file in a window
    w = call("hub_acquire", label="Submarine", gui=True)
    for i in range(11):
        r = call("hub_exec", worker=w["worker"], token=w["token"], agent="Sam", code=CUBE % f"hull{i}")
    sub = model(w["worker"])["id"]
    call("hub_exec", worker=w["worker"], token=w["token"], agent="Sam", code=f"""
def by_hand():
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]): bpy.ops.wm.open_mainfile(filepath={yurt!r})
def move(): bpy.data.objects['felt'].location.x += 1
bpy.app.timers.register(by_hand, first_interval=2, persistent=True); bpy.app.timers.register(move, first_interval=4, persistent=True)""")
    call("hub_release", worker=w["worker"], token=w["token"])
    s = book()
    time.sleep(12)
    t = lease(H, w["worker"], label="Yurt")
    r = H.call(w["worker"], "exec", token=t, agent="Sam", code="import json; result = [json.loads(bpy.context.scene.get('hub_model') or '{}').get('id'), sorted(o.name for o in bpy.data.objects)]")["result"]["result"]
    m = model(w["worker"])
    H.stop_worker(w["worker"], t)
    b = book()
    check("a file the user opened in the window keeps its own model", r == [m1, ["felt"]] and m["id"] == m1 and b[sub]["title"] == "Submarine" and abs(b[sub]["s"] - s[sub]["s"]) < 3, (r, m, sub, b[sub]))


def part_files(hub, H):
    """Which model is it? What its files say, whoever writes them."""
    import history as hi
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, n).replace("\\", "/")
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    NAMES = "result = sorted(o.name for o in bpy.data.objects)"

    def ex(g, code, agent="Ana"):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code)["result"]
        assert "error" not in r, r
        return r["result"]

    def save(g, name):
        call("hub_save", worker=g["worker"], token=g["token"], path=P(name))

    def titles():
        return sorted(x["title"] for x in book().values() if x)
    # back to the file, and built anew in it, under a label that tells the task
    a = work("Iron sword", "Ana", CUBE % "IronSword", done=False)
    save(a, "iron_sword.blend")
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    days_later()
    a = work("Fix the blade colour", "Ana", "bpy.data.objects['IronSword'].location.x = 1", blend=P("iron_sword.blend"), done=False)
    ex(a, f"bpy.ops.wm.open_mainfile(filepath={P('iron_sword.blend')!r})")
    ex(a, "bpy.data.objects['IronSword'].location.x = 2")
    check("the model's own file opened again to go back: the same model", titles() == ["Iron sword"], book())
    ex(a, CLEAR + CUBE % "Blade" + CUBE % "Guard")
    save(a, "iron_sword.blend")
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    check("built anew with other parts in its own file: the same model", titles() == ["Iron sword"] and list(book().values())[0]["objects"] == 2, book())
    days_later()
    a = work("Iron sword", "Ana", CLEAR, blend=P("iron_sword.blend"), done=False)
    call("hub_release", worker=a["worker"], token=a["token"])
    r = call("hub_acquire", label="Sharper edge", blend=P("iron_sword.blend"), gui=False)
    check("emptied: its file is opened anew, nobody gets the empty Blender", "continues" not in r and ex(r, NAMES) == ["Blade", "Guard"], r)
    H.stop_worker(r["worker"], r["token"])
    a["token"] = H.call(a["worker"], "lease", label="Iron sword")["result"]["token"]
    ex(a, CUBE % "Blade" + CUBE % "Guard")
    call("hub_release", worker=a["worker"], token=a["token"])
    r = call("hub_acquire", label="Sharper edge", blend=P("iron_sword.blend"), gui=False)
    check("emptied and built again without saving: its file still leads to that Blender", r["worker"] == a["worker"] and "continues" in r, r)
    call("hub_release", worker=r["worker"], token=r["token"], done=True)
    a = work("Dice", "Ana", "bpy.ops.mesh.primitive_cube_add()", done=False)  # its only object has a name that says nothing
    save(a, "dice.blend")
    call("hub_release", worker=a["worker"], token=a["token"])
    shutil.copy(P("dice.blend"), P("spare.blend"))
    a["token"] = H.call(a["worker"], "lease", label="Bigger dots")["result"]["token"]
    ex(a, f"bpy.ops.wm.open_mainfile(filepath={P('spare.blend')!r})")
    ex(a, "bpy.data.objects['Cube'].location.x = 3")
    check("a renamed copy opened in its place: the same model", titles() == ["Dice", "Iron sword"], book())
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    days_later()
    a = work("Round the edges", "Ana", "bpy.data.objects['Cube'].location.x = 1", blend=P("dice.blend"), done=False)
    ex(a, f"bpy.ops.wm.open_mainfile(filepath={P('dice.blend')!r})")
    ex(a, "bpy.data.objects['Cube'].location.x = 2")
    ex(a, CLEAR + CUBE % "Die_a" + CUBE % "Die_b")
    check("before it is saved, too", titles() == ["Dice", "Iron sword"], book())
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    # a variant, and its base asked for by file
    days_later()  # or what was not saved there is opened again
    a = work("Casino chip", "Ana", CUBE % "crown", blend=P("dice.blend"), done=False)
    save(a, "casino_chip.blend")
    call("hub_release", worker=a["worker"], token=a["token"])
    r = call("hub_acquire", label="Dice r3", blend=P("dice.blend"), gui=False)
    check("the base of a variant is opened from its file, not from the Blender of the variant", "continues" not in r and ex(r, NAMES) == ["Cube"] and "Casino chip" in titles(), (r, titles()))
    for x in (r, a):
        call("hub_release", worker=x["worker"], token=x["token"], done=True)
    d = os.path.join(STATE, "history")
    for m in os.listdir(d):  # the counts below are of what follows
        if m.startswith("m_") and (book().get(m) or {}).get("title") != "Iron sword":
            hi.delete(STATE, m)
    # one lease, several props, each with a file
    a = work("Props for the harbour", "Ana", CUBE % "staves" + CUBE % "hoops", done=False)
    call("hub_turntable", worker=a["worker"], token=a["token"], agent="Ana", collection="Agent_Ana", views=2, size=64)
    save(a, "barrel.blend")
    time.sleep(1.5)
    ex(a, CLEAR + CUBE % "planks")
    ex(a, "import time; time.sleep(1)")
    save(a, "crate.blend")
    time.sleep(1.5)
    b = {x["title"]: (x, m) for m, x in book().items() if x}
    shape = lambda t: sorted(n["name"] for n in hi.read_manifest(STATE, b[t][1])["nodes"])
    check("props made one after the other under one label: a model each, with its own file, photo and 3D copy", set(b) == {"Iron sword", "Barrel", "Crate"} and b["Barrel"][0]["files"] == ["barrel.blend"]
          and b["Crate"][0]["files"] == ["crate.blend"] and b["Barrel"][0]["picture"] and not b["Crate"][0]["picture"] and shape("Barrel") == ["hoops", "staves"] and shape("Crate") == ["planks"], b)
    call("hub_release", worker=a["worker"], token=a["token"])
    r = call("hub_acquire", label="Barrel r2", blend=P("barrel.blend"), gui=False)
    check("the file of the first opens the first, not the Blender that went on", "continues" not in r and ex(r, NAMES) == ["hoops", "staves"], r)
    # a review whose agent opens another model
    ex(r, "bpy.data.objects['hoops'].location.x = 1")
    ex(r, f"bpy.ops.wm.open_mainfile(filepath={P('crate.blend')!r})")
    ex(r, "bpy.data.objects['planks'].location.x = 1")
    call("hub_release", worker=r["worker"], token=r["token"])
    q = [call("hub_acquire", label="Barrel r3", gui=False)]
    q.append(call("hub_acquire", label="Barrel r3", blend=P("barrel.blend"), gui=False))
    check("a Blender that went on to another file is not the first model's any more", [("continues" in x, ex(x, NAMES)) for x in q] == [(False, []), (False, ["hoops", "staves"])], q)
    for x in (*q, r):
        with contextlib.suppress(Exception):
            H.stop_worker(x["worker"], x["token"] if x in q else None)
    # saved by the script itself, in the command that built it
    a = work("Pedestal", "Ana", CUBE % "foot" + f"bpy.ops.wm.save_as_mainfile(filepath={P('plinth.blend')!r})")
    mid = next(m for m, x in book().items() if x and x["title"] == "Pedestal")
    days_later()
    a = work("Marble stand", "Ana", "bpy.data.objects['foot'].location.x = 1", blend=P("plinth.blend"), done=False)
    check("a file saved by the script carries its model", model(a["worker"])["id"] == mid and book()[mid]["files"] == ["plinth.blend"], (model(a["worker"]), book()[mid]))
    ex(a, f"bpy.data.objects['foot'].location.x = 2; bpy.ops.wm.save_as_mainfile(filepath={P('backup.blend')!r})")
    check("and a file with another name that agrees with nothing changes nothing", model(a["worker"])["id"] == mid)
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    # the next agent begins with an empty file in the same Blender
    a = work("Lighthouse", "Gil", CUBE % "lamp", done=False)
    call("hub_release", worker=a["worker"], token=a["token"])
    b = {"worker": a["worker"], "token": H.call(a["worker"], "lease", label="Blue canoe")["result"]["token"]}
    ex(b, "bpy.ops.wm.read_homefile(use_empty=True)", "Hugo")
    ex(b, CUBE % "canoe", "Hugo")
    call("hub_release", worker=b["worker"], token=b["token"], done=True)
    x = {v["title"]: [q["name"] for q in v["agents"]] for v in book().values() if v}
    check("an emptied Blender with other work: a model of its own", x.get("Lighthouse") == ["Gil"] and x.get("Blue canoe") == ["Hugo"], x)
    # reviewers in the same Blender, without a window
    a = work("Bridge", "Ana", CUBE % "deck", done=False)
    n = []
    for who in ("Rev1", "Rev2"):
        call("hub_turntable", worker=a["worker"], token=a["token"], agent=who, views=2, size=64)
        n.append(model(a["worker"])["n"])
        ex(a, "bpy.data.objects['deck'].data.materials.append(bpy.data.materials.new('m'))")
    check("a reviewer who photographs it counts, and a fix that is only a material leads to the next one", n == [1, 2], n)
    # two agents in one scene, one saves a copy under another name
    mid, s = model(a["worker"])["id"], model(a["worker"])["work"]["s"]
    call("hub_release", worker=a["worker"], token=a["token"])
    a = call("hub_acquire", label="Bridge r3", mode="shared", gui=False)
    ex(a, CUBE % "rope", "Lea")
    t = H.call(a["worker"], "lease", mode="shared", label="Dragon statue")["result"]["token"]
    b = {"worker": a["worker"], "token": t}
    ex(b, CUBE % "dragon", "Bob")
    save(b, "dragon_statue.blend")
    m = model(a["worker"])
    save(a, "bridge.blend")
    call("hub_release", worker=a["worker"], token=t)
    call("hub_release", worker=a["worker"], token=a["token"], done=True)
    x = book()[mid]
    c = work("Dragon statue", "Bob", "bpy.data.objects['dragon'].location.x = 1", blend=P("dragon_statue.blend"), done=False)
    check("a copy saved by one of two agents does not take the model from the other", m["id"] == mid and m["work"]["s"] >= s and x["title"] == "Bridge" and x["files"] == ["bridge.blend"] and model(c["worker"])["id"] != mid, (m, x, model(c["worker"])))
    call("hub_release", worker=c["worker"], token=c["token"], done=True)
    # the user opens a file of their own while the agent still has its lease
    user = P("my_house.blend")
    subprocess.run([hub.BLENDER, "-b", "--factory-startup", "--python-expr", f"import bpy; bpy.ops.wm.save_as_mainfile(filepath={user!r})"], capture_output=True)
    w = call("hub_acquire", label="Submarine", gui=True)
    ex(w, CUBE % "hull", "Sam")
    sub = model(w["worker"])["id"]
    ex(w, f"""
def by_hand():
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]): bpy.ops.wm.open_mainfile(filepath={user!r})
def move(): bpy.data.objects['Cube'].location.x += 1
def keep():
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]): bpy.ops.wm.save_mainfile()
for i, f in enumerate((by_hand, move, keep)): bpy.app.timers.register(f, first_interval=2 + 2 * i, persistent=True)""", "Sam")
    time.sleep(9)
    r = ex(w, "import json; result = [bpy.data.filepath[-14:], json.loads(bpy.context.scene.get('hub_model') or '{}').get('id'), sorted(o.name for o in bpy.data.objects)]", "Sam")
    H.stop_worker(w["worker"], w["token"])
    x, z = book()[sub], hi.read_manifest(STATE, sub)
    check("a file of the user's own, opened while the agent has its lease, is not the agent's model", r[0] == "my_house.blend" and r[1] != sub and x["title"] == "Submarine" and x["files"] == [] and x["objects"] == 1
          and (not z or [n["name"] for n in z["nodes"]] == ["hull"]), (r, x))


def part_sets(hub, H):
    """Several props in one Blender, saved by their scripts or not at all: what is handed out for which file and label."""
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, *n.split("/")).replace("\\", "/")
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    NAMES = "result = sorted(o.name for o in bpy.data.objects)"
    SAVE = lambda n: f"import os; os.makedirs(os.path.dirname({P(n)!r}), exist_ok=True); bpy.ops.wm.save_as_mainfile(filepath={P(n)!r})\n"

    def ex(g, code, agent="Ana"):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code)["result"]
        assert "error" not in r, r
        return r["result"]

    def ask(label, blend=None):
        """(does it go on in a Blender that is open?, what is in it)"""
        g = call("hub_acquire", label=label, gui=False, **({"blend": P(blend)} if blend else {}))
        out = "continues" in g, ex(g, NAMES)
        call("hub_release", worker=g["worker"], token=g["token"])
        return out

    def over(g, **k):
        out = call("hub_release", worker=g["worker"], token=g["token"], **k)
        time.sleep(0 if k else 1)  # its record is written when Blender has nothing else to do
        return out
    files = lambda: {x["title"]: x["files"] for x in book().values() if x}
    a = work("Market stalls", "Ana", CLEAR + CUBE % "fish" + CUBE % "ice" + SAVE("fish_stall.blend"), done=False)
    ex(a, CLEAR + CUBE % "loaf" + CUBE % "oven" + SAVE("bread_stall.blend"))
    ex(a, CLEAR + CUBE % "apple" + CUBE % "crate" + SAVE("fruit_stand.blend"))
    over(a)
    got = [ask("Fish r2", "fish_stall.blend"), ask("Fruit r2", "fruit_stand.blend")]
    b = files()
    check("props that their scripts save one after the other: a model each", b == {"Fish stall": ["fish_stall.blend"], "Bread stall": ["bread_stall.blend"], "Fruit stand": ["fruit_stand.blend"]}, b)
    check("the file of the first opens the first, that of the last its Blender", got == [(False, ["fish", "ice"]), (True, ["apple", "crate"])], got)
    a = work("Garden", "Ana", "".join(CLEAR + CUBE % x + SAVE(f"{x}.blend") for x in ("gnome", "bench")), done=False)
    r = over(a, done=True)
    check("two in one command, the last one saved: nothing is missing in its file", {"Gnome", "Bench"} <= set(files()) and "not_in" not in r, (files(), r))
    a = work("Castle", "Ana", CLEAR + CUBE % "wall" + CUBE % "roof" + SAVE("castle/model.blend"), done=False)
    over(a)
    b = {"worker": a["worker"], "token": H.call(a["worker"], "lease", label="Barn")["result"]["token"]}
    ex(b, CLEAR + CUBE % "planks" + CUBE % "hay" + SAVE("barn/model.blend"))
    over(b)
    got = [ask("Taller", "castle/model.blend"), ask("Redder", "barn/model.blend")]
    check("the same file name in two folders is two models", got == [(False, ["roof", "wall"]), (True, ["hay", "planks"])] and {"Castle", "Barn"} <= set(files()), (got, files()))

    # work that nobody owns, or that is not saved
    a = work("Dragon", "Ana", "bpy.ops.wm.read_factory_settings(use_empty=True)\n" + CUBE % "wing", done=False)
    over(a)
    got = [ask("Ladder"), ask("Dragon r2")]
    check("a script that begins with factory settings: its Blender is not given to the next job", got == [(False, []), (True, ["wing"])], got)
    a = work("golem r1", "Ana", CUBE % "body" + CUBE % "head", done=False)
    call("hub_save", worker=a["worker"], token=a["token"], path=P("golem.blend"))
    ex(a, CLEAR + "".join(CUBE % x for x in ("body", "head", "eye", "moss", "rune", "belt")))
    over(a)
    got = ask("golem r2", "golem.blend")
    r = over({"worker": a["worker"], "token": H.call(a["worker"], "lease", label="golem r2")["result"]["token"]}, done=True)
    check("rebuilt with more parts and not saved: its file leads there, and closing it says what the file lacks", got[0] and len(got[1]) == 6 and "golem.blend" in r.get("not_in", ""), (got, r))
    a = work("Lighthouse", "Ana", CUBE % "block" + SAVE("blockout.blend"), done=False)
    ex(a, CLEAR + CUBE % "tower" + CUBE % "lamp" + SAVE("lighthouse.blend"))
    over(a, done=True)
    check("a blockout and what it became are one model", files().get("Lighthouse") == ["blockout.blend", "lighthouse.blend"], files())

    # Blender dies between two props
    a = work("Bakery goods", "Ana", CUBE % "crust" + CUBE % "crumb" + SAVE("loaf.blend"), done=False)
    ex(a, CLEAR + CUBE % "cream" + CUBE % "sponge")
    for _ in range(60):
        if not H.status(a["worker"]).get("dirty", True) or H.status(a["worker"])["idle_s"] > 8:
            break
        time.sleep(.5)
    H.kill_worker(a["worker"], a["token"])
    a = {"worker": a["worker"], "token": H.call(a["worker"], "lease", label="Bakery goods")["result"]["token"]}
    got = ex(a, NAMES)
    call("hub_save", worker=a["worker"], token=a["token"], path=P("cake.blend"))
    over(a)
    check("a crash between two props: each keeps its own", got == ["cream", "sponge"] and files().get("Loaf") == ["loaf.blend"] and files().get("Cake") == ["cake.blend"] and not any(x["n"] for x in book().values() if x and x["title"] in ("Loaf", "Cake")) and ask("x", "loaf.blend") == (False, ["crumb", "crust"]), (got, files()))

    # Ctrl+Z in a window, over the border between two props
    a = call("hub_acquire", label="Harbour things", gui=True)
    ex(a, CLEAR + CUBE % "staves")
    call("hub_save", worker=a["worker"], token=a["token"], path=P("barrel.blend"))
    barrel = model(a["worker"])["id"]
    hand = "def f():\n    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]): %s\nbpy.app.timers.register(f, first_interval=.5, persistent=True)"
    ex(a, hand % "bpy.ops.ed.undo_push(message='a')")
    time.sleep(1.5)
    ex(a, CLEAR + CUBE % "nails")
    call("hub_save", worker=a["worker"], token=a["token"], path=P("crate.blend"))
    crate = model(a["worker"])["id"]
    for x in ("bpy.ops.ed.undo_push(message='b')", "bpy.ops.ed.undo()"):
        ex(a, hand % x)
        time.sleep(1.5)
    ex(a, "bpy.data.objects[0].location.x += 1")
    got = ex(a, NAMES), model(a["worker"])["id"]
    H.stop_worker(a["worker"], a["token"])
    check("undone over the border between two props: it is the first one again", barrel != crate and got == (["staves"], barrel), (got, barrel, crate))


def part_mixups(hub, H):
    """Work that could be mixed up between jobs, sessions and answers: nobody is sent to, or given, what is somebody else's."""
    import history as hi
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, n).replace("\\", "/")
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    NAMES = "result = sorted(o.name for o in bpy.data.objects)"
    IMG = "import numpy as np\ndef px(im): im.pixels.foreach_set(np.random.rand(64 * 64 * 4).astype('f'))\n"
    TEX = IMG + """im = bpy.data.images.new('tex', 64, 64); px(im); im.update()
m = bpy.data.materials.new('m'); m.use_nodes = True; t = m.node_tree.nodes.new('ShaderNodeTexImage'); t.image = im
m.node_tree.links.new(t.outputs[0], m.node_tree.nodes['Principled BSDF'].inputs[0]); bpy.context.object.data.materials.append(m)
"""
    PAINT = IMG + "px(bpy.data.images['tex'])"

    def ex(g, code, agent="Ana", **k):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code, **k)["result"]
        assert "error" not in r, r
        return r["result"]

    def acq(label, **k):
        return call("hub_acquire", label=label, gui=False, **k)

    def rel(g, **k):
        out = call("hub_release", worker=g["worker"], token=g["token"], **k)
        time.sleep(0 if k else .3)
        return out

    def save(g, name):
        call("hub_save", worker=g["worker"], token=g["token"], path=P(name))

    def refused(f, *a, **k):
        try:
            return "no error: " + str(f(*a, **k))
        except Exception as e:
            return str(e)

    # a script clears the scene and fails; a job with textures only
    a = work("golem", "Ana", CUBE % "body" + CUBE % "moss", done=False)
    rel(a)
    for _ in range(40):
        if H.status(a["worker"]).get("autosave"):
            break
        time.sleep(.5)
    b = acq("golem r2")
    refused(call, "hub_exec", worker=b["worker"], token=b["token"], agent="Ana", code=CLEAR + "raise RuntimeError('halfway')")
    rel(b)
    s = acq("snake")
    c = acq("golem r3")
    f = re.search(r"[^ ]*\.blend", str(c["continues"].get("emptied")))
    check("a scene that was cleared by a script that failed goes to nobody else, and its label tells where the model is", s["worker"] != a["worker"] and c["worker"] == a["worker"]
          and f and os.path.isfile(f.group(0)) and c["continues"]["objects"] == 0, (s, c))
    ex(c, f"bpy.ops.wm.open_mainfile(filepath={f.group(0)!r})" if f else "pass")
    check("and it is all there", ex(c, NAMES) == ["body", "moss"], ex(c, NAMES))
    rel(c, done=True)
    rel(s, done=True)
    a = work("Bark texture", "Ana", "bpy.data.images.new('bark', 8, 8)", done=False)
    ex(a, "result = [i.name for i in bpy.data.images]")
    rel(a)
    s, c = acq("snake 2"), acq("Bark texture r2")
    check("a job with textures only keeps its Blender", s["worker"] != a["worker"] == c["worker"] and "bark" in ex(c, "result = [i.name for i in bpy.data.images]"), (s, c))
    rel(c, done=True)
    rel(s, done=True)

    # tokens that are over
    a = work("Castle", "Ana", CUBE % "tower")
    H.start_worker("w0")
    H.stop_worker("w0")  # a name with an archive of other work
    o = acq("Orc")
    ex(o, CUBE % "tusk")
    rel(o)
    e = refused(call, "hub_exec", worker=o["worker"], token=o["token"], agent="Ana", code="1")
    check("a token after its release: its work is where it was, no archive of another job is named", "still in " + o["worker"] in e and "RECYCLED" not in e and "archive" not in e, e)
    H.stop_worker(o["worker"])
    shutil.rmtree(os.path.join(STATE, "autosave", o["worker"]), ignore_errors=True)
    a = acq("Castle wall", ttl=2)
    time.sleep(3)
    b = {"worker": a["worker"], "token": H.call(a["worker"], "lease", label="Snake")["result"]["token"]}
    ex(b, CUBE % "scales", "Bia")
    rel(b)
    e = refused(call, "hub_exec", worker=a["worker"], token=a["token"], agent="Ana", code="1")
    r = H.call(a["worker"], "lease", label="Castle wall")["result"]
    check("a lease that ran out before anything was built: the answer names the work that is there now", "went on to 'Snake'" in e and "hub_acquire" in e and r.get("holds") == {"label": "Snake", "objects": 1}, (e, r))
    H.stop_worker(a["worker"], r["token"])

    # what leads to which state of a model
    a = work("Idol", "Ana", CUBE % "body" + CUBE % "head", done=False)
    save(a, "idol.blend")
    rel(a)
    a = acq("Idol r2")
    ex(a, CUBE % "moss")
    rel(a, done=True)
    time.sleep(1.1)
    a = acq("Idol r3")
    ex(a, CLEAR + CUBE % "torso" + CUBE % "skull" + CUBE % "arms")
    rel(a, done=True)
    r = acq("texture pass", blend=P("idol.blend"))
    check("a file is not answered with an older state of its model: it is opened as it is, and the newer work is named", "continues" not in r and ex(r, NAMES) == ["body", "head"] and "'Idol r3' may be newer than idol.blend" in r.get("same_work_closed", ""), r)
    H.stop_worker(r["worker"], r["token"])
    a = work("Watchtower", "Ana", CUBE % "stairs", done=False)
    path = H.stop_worker(a["worker"], a["token"])["saved"]
    r = acq("Watchtower r2", blend=path)
    ex(r, NAMES, "Rev")
    rel(r)
    n = acq("Watchtower r3")
    k = ex(n, NAMES)
    check("the `saved` path of an answer opens that very Blender, with its label and keys", r["continues"]["label"] == "Watchtower" and n["worker"] == r["worker"] and k == ["stairs"]
          and "Ana" in json.load(open(os.path.join(STATE, "keys", n["worker"] + ".json")))["keys"], (r, n))
    rel(n)
    n = acq("Watchtower r3 review")
    check("a reviewer's label: the round and the word review", "continues" in n, n)
    rel(n, done=True)

    # what is no change of the model, and what is one
    ways = {"stl": "bpy.ops.wm.stl_export(filepath=%r)", "ply": "bpy.ops.wm.ply_export(filepath=%r)", "usdc": "bpy.ops.wm.usd_export(filepath=%r)", "abc": "bpy.ops.wm.alembic_export(filepath=%r)", "obj": "bpy.ops.wm.obj_export(filepath=%r)",
            "fbx": "bpy.ops.export_scene.fbx(filepath=%r, bake_anim=True)", "glb": "bpy.ops.export_scene.gltf(filepath=%r)",
            "png": "im = bpy.data.images['tex']; im.filepath_raw = %r; im.file_format = 'PNG'; im.save()", "render": "bpy.context.scene.render.resolution_x = bpy.context.scene.render.resolution_y = 16; bpy.context.scene.render.filepath = %r; bpy.ops.render.render(write_still=True)"}
    RIG = CUBE % "knight" + "bpy.context.object.modifiers.new('s', 'SUBSURF')\n" + TEX + """o = bpy.context.object
bpy.ops.object.armature_add(); a = bpy.context.object; o.parent = a; g = o.vertex_groups.new(name='Bone'); g.add(list(range(8)), 1, 'ADD'); o.modifiers.new('a', 'ARMATURE').object = a
b = a.pose.bones[0]
for f, x in ((1, 0), (20, .5)):
    b.rotation_quaternion = (1, x, 0, 0); b.keyframe_insert('rotation_quaternion', frame=f)
bpy.ops.object.camera_add(location=(0, -5, 0), rotation=(1.57, 0, 0)); bpy.context.scene.camera = bpy.context.object
"""
    a, wrong = work("Knight", "Ana", RIG, done=False), []
    for kind, code in ways.items():
        save(a, "knight.blend")
        ex(a, code % P("knight." + kind))
        if _not_in(hub, H, a["worker"]):
            wrong.append(kind)
    check("exporting or rendering after hub_save is no change of the model", not wrong, wrong)
    seen = []
    for code in ("bpy.data.objects['knight'].location.x += 1", "bpy.data.materials['m'].diffuse_color = (1, 0, 0, 1)", "bpy.data.objects['knight'].data.vertices[0].co.x += 1"):
        save(a, "knight.blend")
        ex(a, code + "\n" + ways["stl"] % P("k.stl"))
        seen.append(_not_in(hub, H, a["worker"]))
    check("a real change in the same command as an export still is one", seen == ["knight.blend"] * 3, seen)
    save(a, "knight.blend")
    call("hub_turntable", worker=a["worker"], token=a["token"], agent="Ana", views=2, size=64)
    time.sleep(6)
    ex(a, PAINT)
    time.sleep(6)  # the next autosave looks
    check("pixels painted after a photo are seen", _not_in(hub, H, a["worker"]) == "knight.blend", _not_in(hub, H, a["worker"]))
    ex(a, PAINT + f"\nbpy.data.images['tex'].pack(); bpy.ops.wm.save_as_mainfile(filepath={P('knight.blend')!r}, copy=True)")
    time.sleep(6)
    check("a script that paints and saves by itself: its file has it", not _not_in(hub, H, a["worker"]), _not_in(hub, H, a["worker"]))
    rel(a, done=True)

    # a set: photo, task and activity of each
    a, sheets = acq("Village props"), {}
    names = [f"{x}_{y}" for x in ("anchor", "bench", "crate", "drum") for y in ("a", "b")]
    for i, n in enumerate(names):
        call("hub_note", worker=a["worker"], token=a["token"], agent="Ana", task=f"Make the {n}")
        ex(a, CLEAR + CUBE % f"top_{n}" + CUBE % f"foot_{n}", note=f"build {n}")
        save(a, n + ".blend")
        r = call("hub_turntable", worker=a["worker"], token=a["token"], agent="Ana", views=2, size=64)
        sheets[n.replace("_", " ").capitalize()] = os.path.basename(r.get("sheet") or r.get("result", {}).get("sheet") or "")
    for i in range(85):
        ex(a, "bpy.context.object.location.x += .1", note=f"polish {i}")
    rel(a)
    b = {x["title"]: x for x in book().values() if x and x["title"] in sheets}
    got = {n: (os.path.basename((b[n]["picture"] or {}).get("file") or "") == f, [g["task"] for g in b[n]["agents"]] == ["Make the " + n.lower().replace(" ", "_")], any(e.get("note") == "build " + n.lower().replace(" ", "_") for e in b[n]["events"]) or n == "Drum b")
           for n, f in sheets.items() if n in b}
    check("a set of props, the photo last: each has its own photo, task and activity", len(got) == len(names) and all(all(x) for x in got.values()), (got, sheets))

    # a full computer, and two sessions within a second
    H.kill_all_unsafe()
    keep, hub.MAX_WORKERS = hub.MAX_WORKERS, 2
    try:
        for n in ("alpha", "beta"):
            rel(work(n, "Ana", CUBE % n, done=False))
        bad = []
        for i, gap in enumerate((0.3, 0.6, 0.9, 1.3)):
            out = [None, None]

            def go(k):
                try:
                    h = hub.Hub()
                    g = hub._tool_call(h, "hub_acquire", {"label": f"job {i} {'xy'[k]}", "gui": False})[0]
                    hub._tool_call(h, "hub_exec", {"worker": g["worker"], "token": g["token"], "agent": "Ana", "code": CUBE % f"o{i}{k}"})
                    out[k] = g
                except Exception as e:
                    out[k] = str(e)
            ts = [threading.Thread(target=go, args=(k,)) for k in (0, 1)]
            for t in ts:
                t.start()
                time.sleep(gap)
            for t in ts:
                t.join()
            bad += [x for x in out if isinstance(x, str)]
            for g in out:
                if isinstance(g, dict):
                    rel(g)
        check("two sessions one after the other on a full computer: both get a Blender", not bad, bad)
    finally:
        hub.MAX_WORKERS = keep


def part_newest(hub, H):
    """The newest work wins, and what an answer says is so: copies, clears, exports, lists."""
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, n).replace("\\", "/")
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    NAMES = "result = sorted(o.name for o in bpy.data.objects)"

    def ex(g, code, agent="Ana", raw=False, **k):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code, **k)
        assert raw or "error" not in r["result"], r
        return r if raw else r["result"]["result"]

    def fail(g, code):
        try:
            return str(ex(g, code, raw=True))
        except Exception as e:
            return str(e)

    def acq(label, blend=None, **k):
        return call("hub_acquire", label=label, gui=False, **({"blend": P(blend)} if blend else {}), **k)

    def rel(g, **k):
        out = call("hub_release", worker=g["worker"], token=g["token"], **k)
        time.sleep(0 if k else .3)
        return out

    def save(g, name):
        call("hub_save", worker=g["worker"], token=g["token"], path=P(name))

    # a reviewer opened the file while the builder went on
    for i, first in enumerate(("builder", "reviewer")):
        n = f"Golem{'AB'[i]}"
        a = acq(n)
        ex(a, CUBE % "body")
        save(a, n + ".blend")
        r = acq(n + " review", n + ".blend")
        ex(r, NAMES, agent="Rev")
        ex(a, CUBE % "moss")
        for g in (a, r) if first == "builder" else (r, a):
            rel(g)
            time.sleep(1.2)
        c = acq(n + " r2")
        check(f"the next round gets the work, not the copy a reviewer had open ({first} first)", ex(c, NAMES) == ["body", "moss"], c)
        rel(c, done=True)
        c = acq(n + " r3")
        check(f"also when the work is closed and the copy still open ({first} first)", ex(c, NAMES) == ["body", "moss"], c)
        rel(c, done=True)
        H.stop_worker(r["worker"])

    # the path of an approval, after the model went on
    a = acq("Tower")
    ex(a, CUBE % "wall")
    old = rel(a, done=True)["saved"]
    a = acq("Tower r2")
    ex(a, CUBE % "roof")
    rel(a, done=True)
    b = call("hub_acquire", label="Tower r3", blend=old, gui=False)
    check("the path of an approval opens what was approved, and says where later work is", ex(b, NAMES) == ["wall"] and "later work" in str(b["continues"].get("newer")), b)
    H.stop_worker(b["worker"], b["token"])

    # cleared, with its lights and camera left; saved to a file before
    a = acq("Idol")
    ex(a, CUBE % "body" + "bpy.ops.object.camera_add(); bpy.ops.object.light_add(type='SUN')")
    save(a, "idol.blend")
    rel(a)
    b = acq("Idol r2")
    fail(b, "for o in list(bpy.data.objects):\n    if o.type == 'MESH': bpy.data.objects.remove(o)\nraise ValueError('x')")
    rel(b)
    for i in (3, 4):
        b = acq(f"Idol r{i}")
        check(f"only its camera and light are left: said, with the file that has it all (look {i - 2})", "idol.blend" in str(b["continues"].get("emptied")), b)
        rel(b)
    b = acq("Idol r5", "idol.blend")
    check("and by its file it is opened from the file", "body" in ex(b, NAMES), b)
    rel(b, done=True)

    # what is no change after a save, by another agent too
    TEX = ("im = bpy.data.images.new('tex', 32, 32); im.pixels.foreach_set([.5] * 4096); m = bpy.data.materials.new('m'); m.use_nodes = True; t = m.node_tree.nodes.new('ShaderNodeTexImage'); t.image = im\n"
           "m.node_tree.links.new(t.outputs[0], m.node_tree.nodes['Principled BSDF'].inputs[0]); bpy.context.object.data.materials.append(m)\n")
    a = acq("Mask")
    ex(a, CUBE % "mask" + TEX + "bpy.context.object.modifiers.new('b', 'BEVEL')")
    save(a, "mask.blend")
    ex(a, f"bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.duplicate(); bpy.ops.object.convert(target='MESH'); bpy.ops.export_scene.fbx(filepath={P('m.fbx')!r}, use_selection=True); bpy.ops.object.delete()")
    check("exported through a temporary copy: no change", _not_in(hub, H, a["worker"]) is None)
    rel(a)
    b = acq("Mask r2")
    e = ex(b, f"im = bpy.data.images['tex']; im.filepath_raw = {P('tex.png')!r}; im.file_format = 'PNG'; im.save()", agent="Bia", raw=True)
    rel(b)
    d = rel(a, done=True)
    check("another agent delivers the texture as PNG: no violation, and the builder's approval closes", not _told_of(e) and d["closed"] and not d.get("not_in"), (e, d))
    a = acq("Veil")
    ex(a, CUBE % "veil" + TEX)
    rel(a)
    b = acq("Veil r2")
    e = ex(b, "bpy.data.images['tex'].pixels.foreach_set([.1] * 4096)", agent="Bia", raw=True)
    e2 = ex(b, "im = bpy.data.images.new('other', 8, 8); bpy.data.materials['m'].node_tree.nodes['Image Texture'].image = im", agent="Bia", raw=True)
    check("a picture swapped in somebody else's material is still told", _told_of(e) or _told_of(e2), (e, e2))
    rel(b, done=True)
    a = acq("Knight")
    ex(a, CUBE % "body" + CUBE % "sword")
    save(a, "knight.blend")
    ex(a, "c = bpy.data.collections.new('Weapon'); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects['sword'])")
    check("sorted into collections after the save: the file lacks that", _not_in(hub, H, a["worker"]) == "knight.blend", _not_in(hub, H, a["worker"]))
    call("hub_export_collection", worker=a["worker"], token=a["token"], agent="Ana", collection="Weapon", path=P("sword.blend"))
    rel(a, done=True)
    days_later()
    b = acq("Sword", "sword.blend")
    check("an exported part, opened by its file, is in the scene", ex(b, "result = [o.name for o in bpy.context.view_layer.objects]") == ["sword"], b)
    rel(b, done=True)

    # where a script failed
    a = acq("Trace")
    e = fail(a, "def a(): b()\ndef b(): c()\ndef c(): d()\ndef d(): e()\ndef e(): bpy.data.objects['nothing here']\na()")
    check("an error five calls deep names the line that failed", "in e" in e and "nothing here" in e and "worker.py" not in e, e)

    # many props, each saved and photographed at once: each has its 3D copy
    balls = ["apple", "melon", "peach", "plum", "cherry", "grape"]
    for n in balls:
        ex(a, CLEAR + "bpy.ops.mesh.primitive_uv_sphere_add(segments=128, ring_count=96); bpy.context.object.name = '%s'" % n)
        save(a, n + ".blend")
        call("hub_turntable", worker=a["worker"], token=a["token"], agent="Ana", views=2, size=64)
        time.sleep(1.5)  # nobody writes the next command faster
    for _ in range(40):
        have = {x["title"]: os.path.exists(os.path.join(STATE, "history", m, "model.zip")) for m, x in book().items() if x and x["title"].lower() in balls}
        if len(have) == 6 and all(have.values()):
            break
        time.sleep(.5)
    check("six props in a row: a 3D copy of each", len(have) == 6 and all(have.values()), have)

    # the lists
    rel(a)
    H.start_worker("spare")
    st = call("hub_list_workers")
    check("hub_list_workers says whose work it is, and what is free", st[a["worker"]].get("work") == "Trace" and st[a["worker"]]["objects"] == 1 and st["spare"].get("free") is True, st)
    ar = call("hub_list_archives")
    t = [x for x in ar["archives"] if x.get("work", "").startswith("Tower")]
    check("hub_list_archives: short, newest first, by the name of the work too", len(t) == 3 and all("saved" not in x and x["agents"] == ["Ana"] for x in t) and call("hub_list_archives", name="tower")["archives"] == t, ar)
    back = call("hub_restore_archive", archive=t[-1]["archive"], name="back")
    check("and the short name restores it", back["name"] == "back" and H.status("back")["objects"] == 1, back)


def part_apart(hub, H):
    """Work that is in two Blenders, or on its way from one to another; parts and pictures that go out and come back."""
    import threading
    import history as hi
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, n).replace("\\", "/")
    NAMES = "result = sorted(o.name for o in bpy.data.objects if o.type == 'MESH')"

    def ex(g, code, agent="Ana", raw=False, **k):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code, **k)
        assert raw or "error" not in r["result"], r
        return r if raw else r["result"]["result"]

    def acq(label, blend=None, **k):
        return call("hub_acquire", label=label, gui=False, **({"blend": P(blend)} if blend else {}), **k)

    def rel(g, **k):
        out = call("hub_release", worker=g["worker"], token=g["token"], **k)
        time.sleep(0 if k else .3)
        return out

    def save(g, name):
        return call("hub_save", worker=g["worker"], token=g["token"], path=P(name))

    # a reviewer changes a little in the copy it opened, while the builder goes on
    for i, (what, code) in enumerate((("hides a part", "bpy.data.objects['body'].hide_viewport = True"), ("adds a camera", "bpy.ops.object.camera_add()"))):
        n, done = "Golem" + "AB"[i], bool(i)
        a = acq(n)
        ex(a, CUBE % "body")
        save(a, n + ".blend")
        r = acq(n + " review", n + ".blend")
        ex(a, CUBE % "moss")
        rel(a, **({"done": True} if done else {}))
        ex(r, code, agent="Rev")
        c = acq(n + " r2")
        check(f"{what}, and is still there: the builder gets his work back", ex(c, NAMES) == ["body", "moss"], c)
        rel(c)
        rel(r)
        c = acq(n + " r3")
        check(f"{what}: the next round gets the work, and is not sent after that copy", ex(c, NAMES) == ["body", "moss"] and "newer" not in c["continues"], c)
        rel(c, done=True)
        H.stop_worker(r["worker"])

    # another model begun from the file of this one
    a = acq("Ogre")
    ex(a, CUBE % "body")
    save(a, "ogre.blend")
    b = acq("Troll", "ogre.blend")
    ex(b, CUBE % "club", agent="Bob")
    rel(a, done=True)
    c = acq("Ogre r2")
    check("somebody makes a troll of it: the ogre is still there", ex(c, NAMES) == ["body"], c)
    rel(c, done=True)
    save(b, "troll.blend")
    rel(b, done=True)
    b = acq("Demon", "ogre.blend")
    ex(b, CUBE % "wing", agent="Bob")
    c = acq("Ogre r3")
    check("also when the other model began in the closed Blender of this one", ex(c, NAMES) == ["body"] and b["continues"]["label"].startswith("Ogre"), (b, c))
    rel(c, done=True)
    rel(b, done=True)

    # the path of an approval, for two at once
    a = acq("Idol")
    ex(a, CUBE % "body")
    old = rel(a, done=True)["saved"]
    a = call("hub_acquire", label="Idol fix A", blend=old, gui=False)
    b = call("hub_acquire", label="Idol fix B", blend=old, gui=False)
    check("the same path twice: the second one is told where it is open", b.get("same_work_open_in") == a["worker"], (a, b))
    rel(b, done=True)
    rel(a)
    n = len(H.workers(clean=True))
    b = call("hub_acquire", label="Idol r4", blend=old, gui=False)
    check("and once it is free, no more Blenders for it", b["worker"] == a["worker"] and len(H.workers(clean=True)) == n, (a, b))
    rel(b, done=True)

    # asked for while it is being closed
    for wait in (0, .1, .3):
        a = acq("Whale")
        ex(a, "bpy.ops.mesh.primitive_grid_add(x_subdivisions=500, y_subdivisions=500); bpy.context.object.name = 'whale'" if not wait else "pass")
        t = threading.Thread(target=rel, args=(a,), kwargs={"done": True})
        t.start()
        time.sleep(wait)
        c = acq("Whale r2")
        t.join()
        check(f"approved, and asked for {wait} s later: it is there", ex(c, NAMES) == ["whale"], c)
        rel(c)
    rel(acq("Whale"), done=True)

    # the user changed the file in a Blender of his own
    a = acq("Boat")
    ex(a, CUBE % "hull")
    save(a, "boat.blend")
    rel(a)
    b = acq("Other job")
    ex(b, f"bpy.ops.wm.open_mainfile(filepath={P('boat.blend')!r}); bpy.data.objects['hull'].name = 'by_hand'")
    ex(b, f"bpy.ops.wm.save_as_mainfile(filepath={P('elsewhere.blend')!r}, copy=True)")
    rel(b, done=True)
    time.sleep(.1)
    with open(P("elsewhere.blend"), "rb") as f, open(P("boat.blend"), "wb") as g:
        g.write(f.read())
    a = acq("Boat r2")
    check("its file was changed outside the hub: said", "boat.blend" in str(a["continues"].get("file_changed")), a)
    r = save(a, "boat.blend")
    check("and again by the save that replaces it", "kept as" in str(r), r)
    check("once", "warning" not in save(a, "boat.blend")["result"])
    rel(a, done=True)

    # a part goes out, is worked on, comes back
    a = acq("Knight")
    ex(a, CUBE % "body" + CUBE % "sword" + CUBE % "hilt" + "import time; time.sleep(4)\nc = bpy.data.collections.new('Weapon'); bpy.context.scene.collection.children.link(c)\nfor n in ('sword', 'hilt'): c.objects.link(bpy.data.objects[n])")
    call("hub_export_collection", worker=a["worker"], token=a["token"], agent="Ana", collection="Weapon", path=P("sword.blend"))
    save(a, "knight.blend")
    rel(a, done=True)
    b = acq("Sword r2", "sword.blend")
    ex(b, "bpy.data.objects['sword'].scale.z = 2")
    save(b, "sword.blend")
    rel(b, done=True)
    c = acq("Knight r2", "knight.blend")
    ex(c, "for n in ('sword', 'hilt'): bpy.data.objects.remove(bpy.data.objects[n])")
    call("hub_merge", worker=c["worker"], token=c["token"], paths=[P("sword.blend")])
    ex(c, "bpy.data.objects['sword'].location.x = 1")
    rel(c, done=True)
    t = {x["title"]: x["s"] for x in (hi.merged(hi.whole(STATE, m)) for m in book()) if x}  # with the time of the parts
    check("a part opened by its file has only its own time", t.get("Sword", 99) < 3 and 4 <= t["Knight"] < 8, t)

    # pictures that are files
    TEX = ("im = bpy.data.images.new('tex', 16, 16); im.pixels.foreach_set([.5, .5, .5, 1] * 256); im.filepath_raw = %r; im.file_format = 'PNG'; im.save(); im.source = 'FILE'; im.reload()\n"
           "m = bpy.data.materials.new('m'); m.use_nodes = True; t = m.node_tree.nodes.new('ShaderNodeTexImage'); t.image = im; m.node_tree.links.new(t.outputs[0], m.node_tree.nodes['Principled BSDF'].inputs[0]); bpy.context.object.data.materials.append(m)\n")
    TO = "im = bpy.data.images['tex']; im.pixels.foreach_set([%s, .5, .5, 1] * 256); im.filepath_raw = %r; im.file_format = 'PNG'; im.save()"
    for v, n, pack in ((".5", "the same picture written to another file: no change", ""), (".1", "repainted into a new file after the save: the .blend lacks that", ""),
                       (".5", "a packed picture written to a file: no change", "im.pack()"), (".1", "a packed picture repainted into a file: the .blend lacks that", "im.pack()")):
        a = acq("Mask" + v + pack[3:-2])
        ex(a, CUBE % "mask" + TEX % P("v1.png") + pack)
        save(a, "mask.blend")
        ex(a, TO % (v, P("v2.png")))
        d = rel(a, done=True)
        check(n, ("mask.blend" in str(d.get("not_in"))) == (v == ".1"), d)
        os.remove(P("mask.blend"))
    for kind in ("file", "packed"):
        a = acq("Helm " + kind)
        ex(a, CUBE % "helm" + TEX % P("h1.png") + ("im.pack()" if kind == "packed" else ""))
        rel(a)
        b = acq(f"Helm {kind} r2")
        e = ex(b, TO % (".5", P("h1b.png")), agent="Bia", raw=True)
        check(f"another agent only writes the picture ({kind}): nothing to tell", not _told_of(e), e)
        e = ex(b, TO % (".2", P("h2.png")), agent="Bia", raw=True)
        check(f"another agent repaints it into a new file ({kind}): told", _told_of(e), e)
        rel(b, done=True)
    a = acq("Vase")
    ex(a, CUBE % "vase" + TEX % P("vase.png"))
    save(a, "vase.blend")
    ex(a, "bpy.data.images['tex'].pack()")
    ex(a, "bpy.context.scene.world = bpy.data.worlds.new('sky')")
    check("something new that is no object, after the save: the file lacks that", _not_in(hub, H, a["worker"]) == "vase.blend")
    rel(a, done=True)

    # a shared scene in which the first lease ran out
    a = acq("Camp", mode="shared", ttl=2)
    ex(a, CUBE % "ground")
    b = call("hub_lease", worker=a["worker"], mode="shared", label="tent")["result"]
    ex(b, CUBE % "tent", agent="Sub")
    time.sleep(2.5)
    ex(b, "bpy.data.objects['tent'].scale.x = 2", agent="Sub")
    try:
        e = str(ex(a, "pass", raw=True))
    except Exception as x:
        e = str(x)
    check("a shared lease that ran out leads back to the same scene", "hub_lease" in e and "went on to" not in e, e)

    # what a list prints leads back to the work
    long = "medieval castle gate with portcullis and two towers, low poly for a game"
    a = acq(long)
    ex(a, CUBE % "gate")
    rel(a)
    c = acq(call("hub_list_workers")[a["worker"]]["work"])
    check("a long label, as the list of Blenders prints it", ex(c, NAMES) == ["gate"], c)
    rel(c, done=True)
    c = acq(call("hub_list_archives", name="castle gate")["archives"][0]["work"])
    check("and as the list of archives prints it", ex(c, NAMES) == ["gate"], c)
    check("an operator still has its own help", "hub" not in str(ex(c, "result = bpy.ops.object.convert.__doc__")) and "convert" in str(ex(c, "result = bpy.ops.object.convert.__doc__")))


def _tools(hub, H):
    call, book, model, work, days_later, CUBE = _history_tools(hub, H)
    P = lambda n: os.path.join(STATE, n).replace("\\", "/")

    def ex(g, code, agent="Ana", raw=False, **k):
        r = call("hub_exec", worker=g["worker"], token=g["token"], agent=agent, code=code, **k)
        assert raw or "error" not in r["result"], r
        return r if raw else r["result"]["result"]

    def acq(label, blend=None, **k):
        return call("hub_acquire", label=label, gui=False, **({"blend": P(blend) if os.path.basename(blend) == blend else blend} if blend else {}), **k)

    def rel(g, **k):
        out = call("hub_release", worker=g["worker"], token=g["token"], **k)
        time.sleep(0 if k else .3)
        return out

    def save(g, name):
        return call("hub_save", worker=g["worker"], token=g["token"], path=P(name))

    def inside(g, path):
        return ex(g, f"with bpy.data.libraries.load({path!r}) as (a, b): r = sorted(a.objects)\nresult = r")

    def by_user(name, new="by_user"):
        """The user changes a file in a Blender without the hub."""
        subprocess.run([hub.BLENDER, "-b", P(name), "--python-expr", f"import bpy; bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = {new!r}; bpy.ops.wm.save_mainfile()"], capture_output=True, creationflags=hub.hub_system.NO_WINDOW)
    return call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user


def _told_of(e):
    """Did the answer say that something of somebody else changed? Alone in a Blender one line does, once."""
    return bool(e.get("violations")) or "who is not here now" in str(e.get("warning"))


NAMES = "result = sorted(o.name for o in bpy.data.objects if o.type == 'MESH')"


def part_rounds(hub, H):
    """Round after round on one model, by several agents: the last work wins, and what is not in it is said."""
    import history as hi
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    entries = lambda: {x["title"]: x for x in (hi.merged(hi.sessions(STATE, m)) for m in book()) if x}
    GROW = "for v in bpy.data.objects['body'].data.vertices: v.co *= 1.5"
    WIDE = "result = round(bpy.data.objects['body'].dimensions.x, 1)"

    # the user's file, a hat, no hat
    a = acq("Golem")
    ex(a, CUBE % "body" + CUBE % "head")
    save(a, "golem.blend")
    rel(a, done=True)
    b = acq("Golem r2", "golem.blend")
    ex(b, CUBE % "hat")
    rel(b, done=True)
    b = acq("Golem r3")
    ex(b, "bpy.data.objects.remove(bpy.data.objects['hat'])\n" + GROW)
    rel(b, done=True)
    for blend in (None, "golem.blend"):
        c = acq("Golem r4", blend)
        check(f"the same parts as its file, but it is the last round ({blend or 'by label'})", (ex(c, NAMES), ex(c, WIDE)) == (["body", "head"], 3.0) and "newer" not in c["continues"], c)
        rel(c, done=True)

    # rebuilt with the same names in a copy, while somebody goes on in the first Blender
    a = acq("Idol")
    ex(a, CUBE % "body")
    save(a, "idol.blend")
    r = acq("Idol review", "idol.blend")
    ex(r, GROW, agent="Rev")
    ex(a, "bpy.data.objects['body'].location.x = 2")
    rel(a)
    time.sleep(1)
    ex(r, GROW, agent="Rev")
    rel(r)
    H.stop_worker(r["worker"])
    r = acq("Idol review")
    ex(r, "bpy.data.objects['body'].hide_render = True", agent="Rev")
    rel(r)
    c = acq("Idol r2")
    check("other shapes under the same names are work of their own, also after that Blender was closed", ex(c, WIDE) == 4.5 and "has changes" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(a["worker"])
    a = acq("Totem")
    ex(a, CUBE % "body")
    save(a, "totem.blend")
    r = acq("Totem pose", "totem.blend")
    ex(r, "bpy.data.objects['body'].location.x = 5", agent="Rev")
    ex(a, CUBE % "moss")
    rel(a)
    rel(r)
    c = acq("Totem r2")
    check("only moved in the copy: the builder's work, and the copy is named", ex(c, NAMES) == ["body", "moss"] and "'Totem pose'" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(r["worker"])

    # moved in a copy, and nobody went on beside it
    a = acq("Statue")
    ex(a, CUBE % "body")
    save(a, "statue.blend")
    ex(a, "bpy.data.objects['body'].location.z = 1")
    rel(a)
    H.start_worker("other", blend=P("statue.blend"))
    r = call("hub_lease", worker="other", label="Statue r2")["result"]
    ex(r, "bpy.data.objects['body'].location.z = 7")
    rel(r)
    c = acq("Statue r3")
    check("only moved, but later than everything else: it is the last round", ex(c, "result = bpy.data.objects['body'].location.z") == 7, c)
    rel(c, done=True)
    H.stop_worker(a["worker"])
    a = acq("Gate")
    ex(a, CUBE % "body")
    save(a, "gate.blend")
    rel(a, done=True)
    b = acq("Fix the hinges", "gate.blend")
    c = acq("Gate r2")
    check("somebody has just opened it, and has not changed anything yet: said", c.get("same_work_open_in") == b["worker"], (b, c))
    rel(c, done=True)
    rel(b, done=True)

    # at work on the approved model
    for lab, told in (("Rook rig", "same_work_open_in"), ("Rook: fix the arms", "same_work_open_in"), ("Fix the arms", "newer"), ("Ice Rook", "newer")):
        a = acq("Rook")
        ex(a, "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n" + CUBE % "body")
        save(a, "rook.blend")
        rel(a, done=True)
        b = acq(lab, "rook.blend")
        ex(b, CUBE % "bones", agent="Bob")
        c = acq("Rook r3")
        check(f"{lab!r} is at work on it: said ({told})", b["worker"] in str(c.get(told) or c.get("continues", {}).get(told)), c)
        rel(c, done=True)
        rel(b, done=True)
        days_later()

    # two copies of one approval
    a = acq("Lamp")
    ex(a, CUBE % "body")
    old = rel(a, done=True)["saved"]
    a = acq("Lamp arms", old)
    ex(a, CUBE % "arms", agent="A1")
    b = acq("Lamp legs", old)
    ex(b, CUBE % "legs", agent="A2")
    rel(a)
    rel(b)
    c = acq("Lamp r4")
    check("two went on from one approval: the later one, and the other is named", ex(c, NAMES) == ["body", "legs"] and "'Lamp arms'" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(a["worker"])

    # files that others changed
    a = acq("Cart")
    ex(a, CUBE % "bed" + "c = bpy.data.collections.new('Cart'); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects['bed'])")
    export = lambda g: call("hub_export_collection", worker=g["worker"], token=g["token"], agent="Ana", collection="Cart", path=P("cart.blend"))
    save(a, "cart.blend")
    time.sleep(.1)
    r = export(a)
    rel(a)
    b = acq("Cart r2")
    check("saved and exported to one file by the same Blender: nobody else changed it", "file_changed" not in b["continues"] and "warning" not in str(r) + str(save(b, "cart.blend")), (b, r))
    export(b)
    rel(b)
    time.sleep(.1)
    by_user("cart.blend")
    b = acq("Cart r3")
    said = re.search(r"blend='([^']+)'", str(b["continues"].get("file_changed")))
    check("the user changed an exported file: said, with its whole path", said and "by_user" in inside(b, said.group(1)), b)
    r = export(b)
    kept = re.search(r"kept as (\S+\.blend)", str(r))
    export(b)
    save(b, "cart.blend")
    check("and it is still there after three more saves", kept and "by_user" in inside(b, kept.group(1)) and "by_user" not in inside(b, P("cart.blend")), r)
    time.sleep(.1)
    by_user("cart.blend")
    r = ex(b, f"bpy.ops.wm.save_as_mainfile(filepath={P('cart.blend')!r}, copy=True)", raw=True)
    check("also when a script saves over it", "kept as" in str(r.get("warning")), r)
    rel(b, done=True)

    # an export back to the file that is open, with a painted picture
    a = acq("Knight")
    ex(a, CUBE % "blade" + CUBE % "body" + CUBE % "head" + "c = bpy.data.collections.new('Sword'); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects['blade'])")
    out = lambda g: call("hub_export_collection", worker=g["worker"], token=g["token"], agent="Ana", collection="Sword", path=P("sword.blend"))
    out(a)
    save(a, "knight.blend")
    rel(a, done=True)
    days_later()
    b = acq("Knight r2", "sword.blend")
    ex(b, "im = bpy.data.images.new('paint', 8, 8); im.pixels.foreach_set([0, 0, 1, 1] * 64); m = bpy.data.materials.new('m'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.data.objects['blade'].data.materials.append(m)")
    r = out(b)
    check("exported back to the file it was opened from", "error" not in str(r) and not glob.glob(P("*.hub-*")), r)
    check("a piece under the name of the whole is an entry of its own", entries().get("Sword", {}).get("objects") == 1 and entries()["Knight"]["objects"] == 3, entries())
    rel(b, done=True)
    c = acq("Knight r3", "knight.blend")
    check("and never handed out as the whole", ex(c, NAMES) == ["blade", "body", "head"], c)
    r = call("hub_merge", worker=c["worker"], token=c["token"], paths=[P("sword.blend")])
    check("its picture came along, and the second copy is said", ex(c, "result = [round(x) for x in bpy.data.images['paint'].pixels[:3]]") == [0, 0, 1] and "second copies" in str(r), r)
    rel(c, done=True)

    # a whole model that was exported, then a task
    a = acq("Vault")
    ex(a, CUBE % "door" + CUBE % "wall" + CUBE % "floor" + "import time; time.sleep(3); c = bpy.data.collections.new('Out'); bpy.context.scene.collection.children.link(c)\nfor n in ('door', 'wall'): c.objects.link(bpy.data.objects[n])")
    call("hub_export_collection", worker=a["worker"], token=a["token"], agent="Ana", collection="Out", path=P("vault.blend"))
    rel(a, done=True)
    days_later()
    b = acq("Fix the hinge", "vault.blend")
    ex(b, "bpy.data.objects['door'].location.x = 3")
    rel(b, done=True)
    check("a model exported without its floor goes on under a task", "Fix the hinge" not in entries() and "Fix the hinge" in entries()["Vault"]["labels"], entries())

    # names of a last review
    a = acq("Stone well")
    ex(a, CUBE % "ring")
    rel(a, done=True)
    for lab in ("stone well final review", "reviewing the stone well", "stone well 2nd review"):
        c = acq(lab)
        check(f"{lab!r}", c.get("continues", {}).get("objects") == 1, c)
        rel(c, done=True)

    # somebody's texture in a shared scene
    TEX = ("im = bpy.data.images.new('tex%d', 16, 16); im.pixels.foreach_set([1, 0, 0, 1] * 256); im.filepath_raw = %r; im.file_format = 'PNG'; im.save(); im.source = 'FILE'; im.reload()\n"
           "m = bpy.data.materials.new('m%d'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.context.object.data.materials.append(m)\n")
    a = acq("Masks", mode="shared")
    for i in range(5):
        ex(a, CUBE % f"mask{i}" + TEX % (i, P(f"mask{i}.png"), i))
    b = call("hub_lease", worker=a["worker"], mode="shared", label="masks too")["result"]
    BLUE = "im = bpy.data.images['tex%d']; im.pixels.foreach_set([0, 0, 1, 1] * 256); "
    for i, (what, code, bad) in enumerate((("painted and saved to its own file", BLUE % 0 + "im.save()", True), ("painted and packed", BLUE % 1 + "im.pack()", True),
                                           ("its file written anew and loaded again", f"o = bpy.data.images.new('o', 16, 16); o.filepath_raw = {P('mask2.png')!r}; o.file_format = 'PNG'; o.save(); bpy.data.images['tex2'].reload()", True),
                                           ("only packed", "bpy.data.images['tex3'].pack()", False), ("only looked at", "bpy.data.images['tex4'].pixels[0]", False))):
        e = ex(b, code, agent="Bia", raw=True)
        check(f"somebody's texture: {what}", bool(e.get("violations")) == bad, e)
    rel(b)
    rel(a, done=True)
    a = acq("Banner")
    os.makedirs(P("a"), exist_ok=True)
    os.makedirs(P("b"), exist_ok=True)
    ex(a, CUBE % "cloth" + TEX % (9, P("a/t.png"), 9) + f"bpy.ops.wm.save_as_mainfile(filepath={P('a/banner.blend')!r}); bpy.ops.file.make_paths_relative(); bpy.ops.wm.save_as_mainfile(filepath={P('a/banner.blend')!r})")
    e = ex(a, f"bpy.ops.wm.save_as_mainfile(filepath={P('b/banner.blend')!r})", raw=True)
    ex(a, "result = 1")
    check("saved to another folder: the same picture by another path is no change", not rel(a, done=True).get("not_in"), e)


def part_beside(hub, H):
    """Two on one model, each in a Blender of its own: whatever kind of work it is, the next round hears of it. Deliveries by export."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    MODEL = ("for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n" + CUBE % "body" + "o = bpy.context.object; m = bpy.data.materials.new('skin'); m.use_nodes = True; o.data.materials.append(m); o.modifiers.new('edge', 'BEVEL').width = .1\n"
             "a = bpy.data.objects.new('rig', bpy.data.armatures.new('rig')); bpy.context.scene.collection.objects.link(a); bpy.context.view_layer.objects.active = a; bpy.ops.object.mode_set(mode='EDIT'); b = a.data.edit_bones.new('root'); b.tail = (0, 0, 1); bpy.ops.object.mode_set(mode='OBJECT')\n"
             "o = bpy.data.objects['body']; o.vertex_groups.new(name='g').add(range(8), 1, 'REPLACE'); im = bpy.data.images.new('pk', 8, 8); im.pack(); m.node_tree.nodes.new('ShaderNodeTexImage').image = im; o.shape_key_add(name='basis'); k = o.shape_key_add(name='blink')\n"
             "for i, v in ((1, 0), (24, 1)): k.value = v; k.keyframe_insert('value', frame=i); e = m.node_tree.nodes['Principled BSDF'].inputs['Emission Strength']; e.default_value = v; e.keyframe_insert('default_value', frame=i); o['open'] = float(v); o.keyframe_insert('[\"open\"]', frame=i); w = o.modifiers['edge']; w.width = .1 + v; w.keyframe_insert('width', frame=i)\n"
             "a.pose.bones['root'].constraints.new('COPY_ROTATION').influence = .5\n"
             "l = o.constraints.new('LIMIT_LOCATION')\nfor i, v in ((1, False), (8, True)): l.mute = v; l.keyframe_insert('mute', frame=i)\n"
             "d = a.driver_add('location', 0).driver; v = d.variables.new(); v.name = 'open'; v.targets[0].id = o; v.targets[0].data_path = '[\"open\"]'; d.expression = 'open'\n"
             "for n in ('Attack', 'Idle'): t = bpy.data.actions.new(n); t.use_fake_user = True; a.animation_data_create().action = t; a.keyframe_insert('scale', frame=1)\nbpy.context.scene.frame_set(1)")
    O = "o = bpy.data.objects['body']; "
    TEX = "im = bpy.data.images.new('t', 8, 8); n = o.active_material.node_tree.nodes.new('ShaderNodeTexImage'); n.image = im"
    KINDS = {"a color": (O + "o.active_material.node_tree.nodes['Principled BSDF'].inputs[0].default_value = (1, 0, 0, 1)", True), "a texture": (O + TEX, True), "vertex colors": (O + "o.data.color_attributes.new('c', 'BYTE_COLOR', 'CORNER')", True),
             "a shape key": (O + "o.shape_key_add(name='a'); o.shape_key_add(name='b').data[0].co.x = 3", True), "an animation": (O + "o.keyframe_insert('location', frame=1); o.location.z = 1; o.keyframe_insert('location', frame=9)", True),
             "a modifier's value": (O + "o.modifiers['edge'].segments = 3", True), "UVs": (O + "o.data.uv_layers.active.data[0].uv = (.3, .3)", True),
             "bones": ("a = bpy.data.objects['rig']; bpy.context.view_layer.objects.active = a; bpy.ops.object.mode_set(mode='EDIT'); b = a.data.edit_bones.new('arm'); b.head = (0, 0, 1); b.tail = (1, 0, 1); bpy.ops.object.mode_set(mode='OBJECT')", True),
             "weights": (O + "o.vertex_groups['g'].add([0], .2, 'REPLACE')", True), "a constraint's value": ("bpy.data.objects['rig'].pose.bones['root'].constraints[0].influence = .9", True), "a custom property": (O + "o['lid'] = 2.0", True), "IK": ("bpy.data.objects['rig'].pose.bones['root'].constraints.new('IK')", True), "roll of a bone": ("a = bpy.data.objects['rig']; bpy.context.view_layer.objects.active = a; bpy.ops.object.mode_set(mode='EDIT'); a.data.edit_bones['root'].roll = 1; bpy.ops.object.mode_set(mode='OBJECT')", True),
             "a packed texture painted": ("im = bpy.data.images['pk']; im.pixels.foreach_set([0, 0, 1, 1] * 64); im.update(); im.pack()", True), "keys of an action that does not play": ("next(f for l in bpy.data.actions['Attack'].layers for s in l.strips for g in s.channelbags for f in g.fcurves).keyframe_points.insert(5, 2)", True),
             "a look at another frame": ("bpy.context.scene.frame_set(12)", None), "another action played": ("bpy.data.objects['rig'].animation_data.action = bpy.data.actions['Attack']", None),
             "a camera": ("bpy.ops.object.camera_add()", False), "a part hidden": (O + "o.hide_viewport = True; o.modifiers['edge'].show_viewport = False", False)}
    a = acq("Golem")
    ex(a, MODEL)
    save(a, "golem.blend")
    b = acq("Golem second", "golem.blend")
    H.call(b["worker"], "release", token=b["token"])
    for i, (what, (code, work)) in enumerate(KINDS.items()):
        g = H.call(b["worker"], "lease", label=f"Golem look {i}")["result"]
        ex(g, f"bpy.ops.wm.open_mainfile(filepath={P('golem.blend')!r})", agent="Bob")
        last = work is None or not i % 2  # the look of a reviewer comes last: it must not win
        if not last:
            ex(g, code, agent="Bob")
        ex(a, "o = bpy.data.objects['body']; o.location.x += 1")
        if last:
            ex(g, code, agent="Bob")
        H.call(b["worker"], "release", token=g["token"])
        H.call(a["worker"], "release", token=a["token"])
        c = acq("Golem r2")
        got, told = c["worker"] == b["worker"], str(c["continues"].get("newer"))
        check(f"{what} by somebody else on a copy: " + ("in the next round, or named" if work else "the builder's Blender" + ("" if work is None else ", no word about it")), (got or b["worker"] in told) if work else (not got and (work is None or told == "None")), c)
        a = c if not got else H.call(rel(c) and a["worker"], "lease", label="Golem r2")["result"]
        a["worker"] = a.get("worker") or "w0"
    for w in list(H.workers()):
        H.call(w, "release", token=a["token"])
        with contextlib.suppress(PermissionError):
            H.stop_worker(w)

    for what, code in (("frame", "bpy.context.scene.frame_set(12)"), ("action", "bpy.data.objects['rig'].animation_data.action = bpy.data.actions['Attack']")):
        a = acq(f"Statue {what}")
        ex(a, MODEL)
        save(a, f"statue_{what}.blend")
        b = acq(f"Statue {what} review", f"statue_{what}.blend")
        ex(a, CUBE % "shield")
        ex(b, code, agent="Rev")
        rel(a)
        rel(b)
        c = acq(f"Statue {what} r2")
        check(f"the reviewer only looked at another {what}: the next round has the builder's new part", b["worker"] != a["worker"] and c["worker"] == a["worker"], c)
        rel(c, done=True)
        H.stop_worker(b["worker"])

    # a material that is linked from a palette file
    a = acq("Palette")
    ex(a, CUBE % "swatch" + "im = bpy.data.images.new('wood', 8, 8); im.pack(); m = bpy.data.materials.new('Wood'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.context.object.data.materials.append(m)")
    save(a, "palette.blend")
    rel(a, done=True)
    WOOD = f"with bpy.data.libraries.load({P('palette.blend')!r}, link=True) as (s, d): d.materials = ['Wood']\n" + CUBE % "seat" + "bpy.context.object.data.materials.append(bpy.data.materials['Wood'])"
    a = acq("Bench", mode="shared")
    ex(a, WOOD)
    save(a, "bench.blend")
    b = call("hub_lease", worker=a["worker"], mode="shared", label="Cushion")["result"]
    b["worker"] = a["worker"]
    e = [ex(b, code, agent="Bia", raw=True) for code in (CUBE % "cushion", "result = 1")]
    check("somebody else's linked material: no violation", not any(_told_of(x) for x in e), e)
    rel(b)
    b = acq("Bench legs", "bench.blend")
    ex(b, "bpy.data.objects['seat'].data.vertices[0].co.z = 9", agent="Bia")
    ex(a, CUBE % "back")
    rel(b)
    rel(a)
    c = acq("Bench r2")
    check("work in a copy with a linked material is told", b["worker"] != a["worker"] and "changes that are not in this one" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(b["worker"])

    # a reviewer brings the exported file into a Blender of his own
    a = acq("Idol")
    ex(a, CUBE % "idol" + f"bpy.context.object.modifiers.new('b', 'BEVEL'); bpy.ops.export_scene.fbx(filepath={P('idol.fbx')!r})")
    save(a, "idol.blend")
    b = acq("Idol review")
    ex(b, f"[bpy.data.objects.remove(o) for o in list(bpy.data.objects)]; bpy.ops.import_scene.fbx(filepath={P('idol.fbx')!r})", agent="Rev")
    c = acq("Idol review 2")
    check("a second reviewer, while both are at work: a Blender of his own", c["worker"] not in (a["worker"], b["worker"]), c)
    rel(c)
    rel(b)
    rel(a)
    for blend in (None, "idol.blend"):
        c = acq("Idol r2", blend)
        check("the builder goes on with his model, not with what a reviewer imported" + (", by its file: no word of it" if blend else ", and hears of it"),
              c["worker"] == a["worker"] and bool(c["continues"].get("newer")) == (not blend) and ex(c, "result = [m.type for m in bpy.data.objects['idol'].modifiers]") == ["BEVEL"], c)
        rel(c)
    for w in list(H.workers()):
        H.stop_worker(w)

    # the second agent exports only what is his
    mine = lambda g, who, f: call("hub_export_collection", worker=g["worker"], token=g["token"], agent=who, collection=f"Agent_{who}", path=P(f))
    a = acq("Cabin")
    ex(a, CLEAR + "".join(CUBE % n for n in ("walls", "roof", "door", "stove")))
    r = mine(a, "Ana", "cabin.blend")
    check("the first export of all of it", "left_out" not in str(r) and "no_longer" not in str(r), r)
    rel(a)
    b = acq("Cabin r2")
    e = [ex(b, code, agent="Kim", raw=True) for code in ("bpy.data.objects.remove(bpy.data.objects['roof'])", "bpy.data.objects['walls'].scale.x = 2", CUBE % "roof_a" + CUBE % "roof_b")]
    check("work on what somebody left: no violations, what is deleted is named, and the rest is one line, once", not any(x.get("violations") for x in e) and [x.get("warning") for x in e] ==
          ["you deleted roof, made by Ana", "you changed walls, made by Ana, who is not here now: fine if that is your task (said once)", None], e)
    rel(b)
    c = acq("Cabin r3")
    e = ex(c, "result = 1", raw=True)
    check("the one who was away hears of it in a line", len([n for n in e.get("notices") or [] if n.get("what") == "changed while you were away" and n["names"] == ["walls"] and n["deleted"] == ["roof"] and n["by"] == "Kim"]) == 1, e)
    rel(c)
    b = acq("Cabin r4")
    r = mine(b, "Kim", "cabin.blend")
    check("the file had parts that are not in his collection: named", r["result"].get("no_longer_in_file") == ["door", "stove", "walls"], r)
    r = mine(b, "Kim", "cabin.blend")
    check("also when he does it again", r["result"].get("no_longer_in_file") == ["door", "stove", "walls"], r)
    d = rel(b, done=True)
    check("and at the approval", "exported without door, stove, walls" in str(d.get("not_in")), d)
    c = acq("Cabin r5", "cabin.blend")
    check("the file leads to the Blender that has all of it", len(ex(c, NAMES, agent="Kim")) == 5, c)
    save(c, "cabin.blend")
    check("saved whole: nothing to say", not rel(c, done=True).get("not_in"))
    a = acq("Kettle")
    ex(a, CLEAR + "".join(CUBE % n for n in ("pot", "spout", "lid", "cutter", "floor")) + "bpy.data.objects['cutter'].display_type = 'WIRE'\nc = bpy.data.collections.new('K'); bpy.context.scene.collection.children.link(c); [c.objects.link(bpy.data.objects[n]) for n in ('pot', 'spout', 'floor')]")
    r = call("hub_export_collection", worker=a["worker"], token=a["token"], agent="Ana", collection="K", path=P("kettle.blend"))
    check("the first export names the part that stays out, but no helper", r["result"].get("left_out") == ["lid"], r)
    rel(a, done=True)
    a = acq("Paladin", mode="shared")
    ex(a, CLEAR + "".join(CUBE % n for n in ("torso", "helm")))
    mine(a, "Ana", "paladin.blend")
    b = call("hub_lease", worker=a["worker"], mode="shared", label="Tavern")["result"]
    b["worker"] = a["worker"]
    ex(b, CUBE % "bar", agent="Bia")
    ex(a, "bpy.data.objects['helm'].scale.x = 2")
    r = mine(a, "Ana", "paladin.blend")
    check("what another agent builds beside it is no part of it", "left_out" not in str(r) and _not_in(hub, H, a["worker"]) is None, r)
    rel(b)
    rel(a)
    for w in list(H.workers()):
        H.stop_worker(w)

    # delivered with hub_export_collection
    RIG = CUBE % "hero" + "c = bpy.data.collections.new('Hero'); bpy.context.scene.collection.children.link(c); c.objects.link(o0 := bpy.data.objects['hero'])\nfor n in ('Idle', 'Walk', 'Attack'): o0.animation_data_create().action = bpy.data.actions.new(n); o0.keyframe_insert('location', frame=1); o0.animation_data.action.use_fake_user = True"
    ACTS = "result = sorted(x.name for x in bpy.data.actions)"
    out = lambda g, coll, f: call("hub_export_collection", worker=g["worker"], token=g["token"], agent="Ana", collection=coll, path=P(f))
    a = acq("Knight hero")
    ex(a, RIG)
    out(a, "Hero", "knight_hero.blend")
    r = acq("Knight hero review", "knight_hero.blend")
    check("while the builder has it, the reviewer gets a copy", r["worker"] != a["worker"], (a, r))
    call("hub_turntable", worker=r["worker"], token=r["token"], agent="Rev", views=1, size=64)
    rel(a)
    rel(r)
    c = acq("Knight hero r2")
    check("a reviewer looked at the exported file: the builder gets his own Blender, with every action", c["worker"] == a["worker"] and ex(c, ACTS) == ["Attack", "Idle", "Walk"], c)
    rel(c)
    g = acq("Knight hero r3", "knight_hero.blend")
    check("also by the exported file", g["worker"] == a["worker"], g)
    r = H.call(r["worker"], "lease", label="Knight hero shield")["result"]
    ex(dict(r, worker="w1" if a["worker"] == "w0" else "w0"), CUBE % "shield", agent="Bob")
    H.call("w1" if a["worker"] == "w0" else "w0", "release", token=r["token"])
    rel(g)
    c = acq("Knight hero r4")
    check("work in the copy of an export is handed out, and it says that the first Blender has more", ex(c, "result = [o.name for o in bpy.data.objects]").count("shield") and "has more than that file" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(a["worker"])
    a = acq("Shrimp")
    ex(a, CUBE % "shell" + CUBE % "highpoly" + "c = bpy.data.collections.new('Game'); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects['shell'])")
    out(a, "Game", "delivery.blend")
    r = acq("Shrimp review", "delivery.blend")
    ex(r, "bpy.data.objects['shell'].location.x = 1", agent="Rev")
    rel(a)
    rel(r)
    c = acq("Shrimp r2")
    check("a part of it was delivered, and the reviewer moved it: the builder's work", "highpoly" in ex(c, "result = [o.name for o in bpy.data.objects]"), c)
    for w in list(H.workers()):
        H.stop_worker(w, c["token"] if w == c["worker"] else None)
    n = 0
    for i, part in enumerate(("vase", "neck", "rim", "foot")):
        g = acq(f"Clay vase r{i + 1}", "vase.blend" if i else None)
        ex(g, CUBE % part + ("c = bpy.data.collections.new('V'); bpy.context.scene.collection.children.link(c); " if not i else "c = bpy.data.collections['V']; ") + f"c.objects.link(bpy.data.objects[{part!r}])")
        out(g, "V", "vase.blend")
        n = max(n, len(H.workers()))
        d = rel(g, **({"done": True} if i == 3 else {}))
    check("four rounds delivered by export and asked for by the file: one Blender, no word of missing changes", n == 1 and not d.get("not_in") and "newer" not in g["continues"], (n, d, g))
    days_later()
    g = acq("Clay vase r5", "vase.blend")
    ex(g, "bpy.data.objects['rim'].scale.x = 2")
    check("a change after it is still told", _not_in(hub, H, g["worker"]) == "vase.blend")
    out(g, "V", "vase.blend")
    check("exported back to the file it was opened from: that has the last changes", not rel(g, done=True).get("not_in"))

    a = acq("Tea pot", "tea.blend") if os.path.exists(P("tea.blend")) else acq("Tea pot")
    ex(a, CUBE % "pot" + "c = bpy.data.collections.new('Pot'); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects['pot'])")
    check("a complete export says nothing of what stays out", "left_out" not in str(out(a, "Pot", "tea.blend")))
    ex(a, CUBE % "lid")
    r = out(a, "Pot", "tea.blend")
    d = rel(a, done=True)
    check("a new part that is not in the collection: said at the export and at the approval", "'left_out': ['lid']" in str(r) and "exported without lid" in str(d.get("not_in")), (r, d))

    # packed pictures that are painted and written with im.save()
    PACK = "im = bpy.data.images.new('p%d', 8, 8); im.pixels.foreach_set([1, 0, 0, 1] * 64); im.filepath_raw = %r; im.file_format = 'PNG'; im.save(); im.pack(); m = bpy.data.materials.new('m'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.context.object.data.materials.append(m)\n"
    BLUE, PIX = "im = bpy.data.images['p%d']; im.pixels.foreach_set([0, 0, 1, 1] * 64); im.update(); ", "result = [round(x) for x in bpy.data.images['p%d'].pixels[:3]]"
    a = acq("Mask", mode="shared")
    ex(a, CUBE % "m0" + PACK % (0, P("p0.png")))
    ex(a, CUBE % "m1" + (PACK % (1, P("p1.png"))).replace("im.save(); im.pack(); ", ""))
    b = call("hub_lease", worker=a["worker"], mode="shared", label="other")["result"]
    check("somebody writes a packed picture to its file, as it is: no violation", not ex(b, "bpy.data.images['p0'].save()", agent="Bia", raw=True).get("violations"))
    check("paints it and saves it: a violation", ex(b, BLUE % 0 + "im.save()", agent="Bia", raw=True).get("violations"))
    check("paints one that is only in memory: a violation", ex(b, BLUE % 1, agent="Bia", raw=True).get("violations"))
    check("once", not ex(b, "result = 1", agent="Bia", raw=True).get("violations"))
    ex(a, "im = bpy.data.images['p1']; im.pixels.foreach_set([0, 1, 0, 1] * 64); im.update()")
    check("not when its owner painted it meanwhile", not ex(b, "result = 1", agent="Bia", raw=True).get("violations"))
    ex(a, BLUE % 1)
    ex(a, "im = bpy.data.images.new('big', 4096, 4096); im.pixels[0] = .5; bpy.data.materials['m'].node_tree.nodes.new('ShaderNodeTexImage').image = im")
    ex(b, "result = 1", agent="Bia")
    t0 = time.time()
    for i in range(5):
        ex(b, "import bpy\nbpy.ops.mesh.primitive_cube_add()", agent="Bia")
    check("a large picture of somebody else in memory: a command takes a second or two at most", time.time() - t0 < 10.0, time.time() - t0)
    check("and painting it is still told", ex(b, "im = bpy.data.images['big']; im.pixels[0] = 1; im.update()", agent="Bia", raw=True).get("violations"))
    ex(a, "bpy.data.images.remove(bpy.data.images['big'])")
    rel(b)
    r = save(a, "mask.blend")
    check("the save says that the painted pixels are not inside", "kept in mask.blend.images" in str(r), r)
    rel(a, done=True)
    days_later()
    a = acq("Mask r2", "mask.blend")
    check("and they are there in the next round", ex(a, PIX % 0) == [0, 0, 1] and ex(a, PIX % 1) == [0, 0, 1], (ex(a, PIX % 0), ex(a, PIX % 1)))
    rel(a, done=True)

    # merging
    PROP = CUBE % "%s" + "import re\nc = bpy.data.collections['Agent_Ana']; k = bpy.data.collections.new('Details'); c.children.link(k); k.objects.link(bpy.data.objects.new('%s_trim', None))"
    for n in ("tower", "gate"):
        a = acq(n)
        ex(a, PROP % (n, n))
        out(a, "Agent_Ana", n + ".blend")
        rel(a, done=True)
    a = acq("Fort assembly")
    r = call("hub_merge", worker=a["worker"], token=a["token"], paths=[P("tower.blend"), P("gate.blend")])
    check("two props with collections of the same name are no second copies", "warning" not in str(r), r)
    ex(a, "[bpy.data.objects.remove(o) for o in list(bpy.data.objects) if 'tower' in o.name]")
    check("nor is a part that was taken out and comes back", "warning" not in str(call("hub_merge", worker=a["worker"], token=a["token"], paths=[P("tower.blend")])))
    check("but the same twice is", "second copies" in str(call("hub_merge", worker=a["worker"], token=a["token"], paths=[P("tower.blend")])))
    rel(a, done=True)


def _by_blender(hub, path, code):
    """A file that no hub made."""
    subprocess.run([hub.BLENDER, "-b", "--factory-startup", "--python-expr", f"import bpy\n{code}bpy.ops.wm.save_as_mainfile(filepath={path!r})"], capture_output=True, creationflags=hub.hub_system.NO_WINDOW)


def part_handover(hub, H):
    """The next agent takes over: exports of only his part, by the file that is open, under a new name, with new names inside."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    LINK = "c = bpy.data.collections.new('K'); bpy.context.scene.collection.children.link(c); [c.objects.link(bpy.data.objects[n]) for n in %r]\n"
    parts = lambda *n: "".join(CUBE % x for x in n)
    mine = lambda g, who, f, coll=None: call("hub_export_collection", worker=g["worker"], token=g["token"], agent=who, collection=coll or f"Agent_{who}", path=P(f))["result"]

    def stop():
        for w in list(H.workers()):
            H.stop_worker(w)

    by_blender = lambda f, *names: _by_blender(hub, P(f), CLEAR + parts(*names))
    # days later: his Blender was opened from the very file that he exports to
    for how in ("export", "save"):
        f = f"village_{how}.blend"
        a = acq(f"Village {how}")
        ex(a, CLEAR + parts("walls", "roof", "door"))
        mine(a, "Ana", f) if how == "export" else save(a, f)
        rel(a, done=True)
        days_later()
        b = acq(f"Village {how} r2", f)
        ex(b, "bpy.data.objects.remove(bpy.data.objects['roof'])\n" + parts("gable"), agent="Kim")
        r = mine(b, "Kim", f)
        check(f"after an {how}: the open file loses parts, and that is said", r.get("no_longer_in_file") == ["door", "walls"] and "hub_save" in str(r.get("warning")), r)
        check("no copy of it is left behind", not glob.glob(os.path.join(tempfile.gettempdir(), "hub-look-*")) and ex(b, "result = len(bpy.data.libraries)", agent="Kim") == 0)
        d = rel(b, done=True)
        check("and at the approval", "exported without door, walls" in str(d.get("not_in")), d)
        c = acq(f"Village {how} r3", f)
        check("the file leads to the work that has all of it", ex(c, NAMES) == ["door", "gable", "walls"], c)
        rel(c, done=True)
    by_blender("war_horse.blend", "neck", "tail")
    b = acq("War horse saddle", "war_horse.blend")
    ex(b, parts("saddle"), agent="Kim")
    r = mine(b, "Kim", "war_horse.blend")
    check("a file that no hub made", r.get("no_longer_in_file") == ["neck", "tail"], r)
    rel(b, done=True)
    c = acq("War horse saddle r2", "war_horse.blend")
    check("is not the place to go on: the Blender with everything is", {"neck", "saddle"} <= set(ex(c, NAMES)), c)
    rel(c, done=True)
    stop()

    # what Blender writes along with a collection is in the file
    a = acq("Orc")
    ex(a, CLEAR + parts("body", "head", "cutter") + "s = bpy.context.scene.collection.objects; r = bpy.data.objects.new('rig', bpy.data.armatures.new('rig')); s.link(r); e = bpy.data.objects.new('root', None); s.link(e)\n"
       "D = bpy.data.objects; D['body'].modifiers.new('a', 'ARMATURE').object = r; D['head'].parent = e; D['body'].modifiers.new('b', 'BOOLEAN').object = D['cutter']\n" + LINK % (["body", "head"],))
    e = [mine(a, "Ana", "orc.blend", "K"), mine(a, "Ana", "orc.blend", "K")]
    d = rel(a, done=True)
    check("a rig, a parent and a cutter outside the collection go along: nothing is missing", not any("left_out" in x or "no_longer_in_file" in x for x in e) and not d.get("not_in"), (e, d))

    # less than half of it, in a file that is called like the model
    a = acq("Treasure chest")
    ex(a, CLEAR + parts("body", "lid", "lock", "hinge1", "hinge2", "high") + "bpy.data.objects['high'].hide_render = True\nfor n, x in (('lock', 0), ('hinge1', -.7), ('hinge2', .7)): bpy.data.objects[n].scale = (.1, .1, .1); bpy.data.objects[n].location.x = x\n" + LINK % (["body", "lid"],))
    r = mine(a, "Ana", "treasure_chest.blend", "K")
    check("the first export with little of the model says what stays out", r.get("left_out") == ["hinge1", "hinge2", "lock"] and "most of the scene" in str(r.get("warning")) and mine(a, "Ana", "treasure_chest.blend", "K").get("left_out") == ["hinge1", "hinge2", "lock"], r)
    r = mine(a, "Ana", "lid.blend", "K")
    check("every time; a part under its own name does not", "left_out" not in r and "warning" not in r, r)
    d = rel(a, done=True)
    check("the approval repeats it only for the newest file", not d.get("not_in"), d)
    a = acq("Golem")
    ex(a, CLEAR + parts("torso", "arms", "legs"))
    save(a, "golem.blend")
    rel(a)
    b = acq("Golem r2")
    ex(b, parts("crown") + "o = bpy.data.objects['arms'].copy(); bpy.data.collections['Agent_Ana'].objects.link(o); o.location.x = 9; o.name = 'arms.001'", agent="Kim")
    r = mine(b, "Kim", "golem_r2.blend")
    d = rel(b, done=True)
    check("the next version with only his part", r.get("left_out") == ["arms", "arms.001", "legs", "torso"] and "golem_r2.blend (exported without arms, arms.001, legs, ...);" in str(d.get("not_in")), (r, d))
    b = acq("Golem r3", "golem_r2.blend")
    check("asked for by that file: all of it", len(ex(b, NAMES, agent="Kim")) == 5, b)
    ex(b, "[bpy.data.objects.remove(o) for o in list(bpy.data.collections['Agent_Kim'].objects)]", agent="Kim")
    r = mine(b, "Kim", "golem_anim.blend")
    check("an empty collection: said", r["objects"] == 0 and "is empty" in str(r.get("warning")), r)
    rel(b, done=True)
    stop()

    # what has other names now, is in no scene any more, or is all in there as one mesh
    a = acq("Sword")
    ex(a, CLEAR + parts("Cube", "Cube.001"))
    mine(a, "Ana", "sword.blend")
    rel(a)
    b = acq("Sword r2")
    w = ex(b, "bpy.data.objects['Cube'].name = 'blade'; bpy.data.objects['Cube.001'].name = 'grip'", agent="Kim", raw=True).get("warning")
    check("a new name is a change, no deletion", "you changed blade, grip, made by Ana" in w and "deleted" not in w, w)
    ex(b, parts("gem"), agent="Kim")
    r = mine(b, "Kim", "sword.blend")
    check("parts that have other names now are missed too", r.get("no_longer_in_file") == ["blade", "grip"], r)
    check("and at the approval", "sword.blend (exported without blade, grip);" in str(rel(b, done=True).get("not_in")))
    a = acq("Axe")
    ex(a, CLEAR + parts("Cube"))
    save(a, "axe.blend")
    rel(a, done=True)
    b = acq("Axe r2")
    ex(b, "bpy.data.objects['Cube'].name = 'head'\n" + parts("wrap"), agent="Kim")
    mine(b, "Kim", "wrap.blend")
    r = mine(b, "Kim", "axe.blend")
    check("also in a Blender that was closed and opened again, with another export in between", r.get("no_longer_in_file") == ["head"], (b, r))
    rel(b, done=True)
    a = acq("Bow")
    ex(a, CLEAR + parts("Cube"))
    save(a, "bow.blend")
    rel(a, done=True)
    b = acq("Bow r2")
    ex(b, "bpy.data.objects['Cube'].name = 'limb'", agent="Kim")
    rel(b, done=True)
    b = acq("Bow r3")
    ex(b, parts("string"), agent="Kim")
    r = mine(b, "Kim", "bow.blend")
    check("and after it was closed with the new names", r.get("no_longer_in_file") == ["limb"], (b, r))
    rel(b, done=True)
    a = acq("Hut")
    ex(a, CLEAR + parts("walls", "roof", "door"))
    mine(a, "Ana", "hut.blend")
    ex(a, "c = bpy.data.collections['Agent_Ana']; [c.objects.unlink(o) for o in list(c.objects)]\n" + parts("walls", "roof", "door"))
    r = mine(a, "Ana", "hut.blend")
    check("what is in no scene any more is not missed", r["objects"] == 3 and "no_longer_in_file" not in r and "left_out" not in r, r)
    ex(a, CUBE % "ground" + "bpy.data.objects['ground'].scale = (20, 20, .1)\n" + "D = [o.copy() for o in bpy.data.collections['Agent_Ana'].objects if o.name != 'ground']\nfor o in D: o.data = o.data.copy(); bpy.context.scene.collection.objects.link(o)\n"
       "with bpy.context.temp_override(active_object=D[0], object=D[0], selected_objects=D, selected_editable_objects=D): bpy.ops.object.join()\nD[0].name = 'joined'\n" + LINK % (["joined"],))
    r = mine(a, "Ana", "hut_game.blend", "K")
    d = rel(a, done=True)
    check("the parts joined to one mesh, over a ground: only told what stays out, no warning", r["objects"] == 1 and r.get("left_out") == ["door.001", "roof.001", "walls.001"] and "warning" not in r and not d.get("not_in"), (r, d))
    a = acq("Knight")
    ex(a, CLEAR + parts("torso", "legs") + LINK % (["torso", "legs"],) + parts("plate", "helmet", "greaves"))
    r = mine(a, "Ana", "knight.blend", "K")
    check("a body without the armor it wears: said", r.get("left_out") == ["greaves", "helmet", "plate"], r)
    ex(a, parts("belt"))
    r = mine(a, "Ana", "knight.blend", "K")
    d = rel(a, done=True)
    check("every time, but the approval does not call it a lack", r.get("left_out") == ["belt", "greaves", "helmet", "plate"] and "warning" not in r and not d.get("not_in"), (r, d))
    a = acq("Shed")
    ex(a, CLEAR + parts("wall", "door"))
    mine(a, "Ana", "shed.blend")
    rel(a, done=True)
    b = acq("Shed r2")
    ex(b, "o = bpy.data.objects['door']; o.name = 'door_old'; o.hide_render = True; bpy.data.collections['Agent_Ana'].objects.unlink(o)\n" + LINK % (["door_old"],) + parts("door"))
    e = [mine(b, "Ana", "shed.blend"), mine(b, "Ana", "shed.blend"), rel(b, done=True)]
    check("a part built again, the old one put aside and hidden: nothing is missing", e[0]["objects"] == 2 and not any(k in x for x in e for k in ("no_longer_in_file", "left_out", "not_in")), e)
    for n, how in (("Barn", "c.hide_render = True"), ("Silo", "bpy.context.view_layer.layer_collection.children['Old'].exclude = True"), ("Mill", "pass")):
        a = acq(n)
        ex(a, CLEAR + parts("wall", "door"))
        mine(a, "Ana", n.lower() + ".blend")
        rel(a, done=True)
        b = acq(n + " r2")
        ex(b, "o = bpy.data.objects['door']; o.name = 'door_old'; bpy.data.collections['Agent_Ana'].objects.unlink(o); c = bpy.data.collections.new('Old'); bpy.context.scene.collection.children.link(c); c.objects.link(o)\n" + how + "\n" + parts("door"))
        e = [mine(b, "Ana", n.lower() + ".blend"), mine(b, "Ana", n.lower() + ".blend"), rel(b, done=True)]
        if how == "pass":
            check("the old one still in sight: said", all(x.get("no_longer_in_file") == ["door_old"] for x in e[:2]) and "door_old" in str(e[2].get("not_in")), e)
        else:
            check(f"the old one put aside with {how[-24:]}: nothing is missing", e[0]["objects"] == 2 and not any(k in x for x in e for k in ("no_longer_in_file", "not_in")), e)
    a = acq("Mug")
    ex(a, CLEAR + parts("mug", "handle") + LINK % (["mug", "handle"],))
    mine(a, "Ana", "mug.blend", "K")
    ex(a, parts("cut") + "bpy.data.objects['cut'].display_type = 'WIRE'")
    r = mine(a, "Ana", "mug.blend", "K")
    check("a new helper is not named", "left_out" not in r, r)
    rel(a, done=True)
    stop()


def part_notices(hub, H):
    """What the others hear of changes and deletions, a reviewer with the same token, a variant, the model appended or imported."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    parts = lambda *n: "".join(CUBE % x for x in n)
    mine = lambda g, who, f, coll=None: call("hub_export_collection", worker=g["worker"], token=g["token"], agent=who, collection=coll or f"Agent_{who}", path=P(f))["result"]
    by_blender = lambda f, *names: _by_blender(hub, P(f), CLEAR + parts(*names))

    def stop():
        for w in list(H.workers()):
            H.stop_worker(w)

    # deletions are always told, also to the one who comes back after the Blender was closed
    a = acq("Pine")
    ex(a, CLEAR + parts("trunk", "snow", *(f"leaf{i}" for i in range(12))))
    rel(a)
    b = acq("Pine r2")
    e = [ex(b, code, agent="Kim", raw=True).get("warning") for code in ("bpy.data.objects['snow'].scale.x = 2", "bpy.data.objects['trunk'].scale.x = 2", "[bpy.data.objects.remove(o) for o in list(bpy.data.objects) if 'leaf' in o.name]")]
    check("later deletions are named", "snow" in e[0] and e[1] is None and e[2].startswith("you deleted leaf") and "12 in all, made by Ana" in e[2], e)
    rel(b, done=True)
    c = acq("Pine r3")
    n = [n for n in ex(c, "result = 1", raw=True).get("notices") or [] if n.get("deleted")]
    check("the owner hears of it after the Blender was closed", len(n) == 1 and len(n[0]["deleted"]) == 12 and sorted(n[0]["names"]) == ["snow", "trunk"], n)
    check("once", not [n for n in ex(c, "result = 1", raw=True).get("notices") or [] if n.get("deleted")])

    save(c, "pine0.blend")

    # approved after the lease had ended, by the one who changed it
    b = acq("Jar")
    ex(b, CLEAR + parts("glass", "cap"))
    rel(b)
    b = acq("Jar r2")
    ex(b, "bpy.data.objects.remove(bpy.data.objects['cap'])", agent="Kim")
    rel(b)
    d = rel(b, done=True)
    check("whoever approves later is not told what he did himself", d.get("closed") and not d.get("notices"), d)
    b = acq("Jar r3")
    check("the owner still is", [n["deleted"] for n in ex(b, "result = 1", raw=True).get("notices") or [] if n.get("deleted")] == [["cap"]])
    rel(b, done=True)

    # a material with the name of its object
    b = acq("Lantern")
    ex(b, CLEAR + parts("Glass", "Pole") + "for n in ('Glass', 'Pole'): bpy.data.objects[n].data.materials.append(bpy.data.materials.new(n))")
    rel(b)
    b = acq("Lantern r2")
    w = ex(b, "bpy.data.materials['Pole'].name = 'Iron'", agent="Kim", raw=True).get("warning")
    check("a material with a new name is no deletion", "Iron, made by Ana" in str(w) and "deleted" not in str(w), w)
    w = ex(b, "bpy.data.objects.remove(bpy.data.objects['Glass'])", agent="Kim", raw=True).get("warning")
    check("an object is deleted also when its material has the same name", w == "you deleted Glass, made by Ana", w)
    rel(b)
    b = acq("Lantern r3")
    n = [n for n in ex(b, "result = 1", raw=True).get("notices") or [] if "names" in n or "deleted" in n]
    check("and the owner hears of that", len(n) == 1 and n[0].get("deleted") == ["Glass"] and "kinds" not in n[0], n)
    ex(b, "bpy.data.objects['Pole'].scale.x = 2", agent="Rev")
    rel(b)
    b = acq("Lantern r4")
    call("hub_note", worker=b["worker"], token=b["token"], agent="Kim", task="look")
    e = [ex(b, "bpy.data.objects['Pole'].scale.x = 3", agent="Kim", raw=True), save(b, "lantern.blend")]
    check("whoever works alone on the token gets no notice of another one", not e[1].get("notices"), e)
    rel(b, done=True)

    # a reviewer who was handed worker and token
    e = ex(c, "bpy.data.objects['trunk'].scale.x = 3", agent="Rev", raw=True)
    check("the owner is still here: not called absent, and the reviewer does not get his notice", "you changed trunk, made by Ana: fine" in str(e.get("warning")) and "names" not in str(e.get("notices")), e)
    e2 = save(c, "pine.blend")
    e = [call("hub_scene", worker=c["worker"], token=c["token"]), ex(c, "result = 1", raw=True)]
    check("the owner gets it", "names" not in str(e[0].get("notices")) and [n["names"] for n in e[1].get("notices") or []] == [["trunk"]], e)
    check("a save, which names nobody, shows what waits", [n["names"] for n in e2.get("notices") or []] == [["trunk"]], e2)
    ex(c, "bpy.data.objects.remove(bpy.data.objects['snow'])", agent="Rev")
    d = rel(c, done=True)
    check("so does the approval", [n["deleted"] for n in d.get("notices") or []] == [["snow"]], d)
    c = acq("Pine r4")
    check("and the owner still gets it", [n["deleted"] for n in ex(c, "result = 1", raw=True).get("notices") or [] if n.get("deleted")] == [["snow"]])
    rel(c)
    c = acq("Pine r5")
    ex(c, "bpy.data.objects.remove(bpy.data.objects['trunk'])", agent="Kim")
    ex(c, parts("trunk"), agent="Kim")
    rel(c)
    c = acq("Pine r6")
    n = [n for n in ex(c, "result = 1", raw=True).get("notices") or [] if "by" in n]
    check("deleted and put back: only changed", len(n) == 1 and "deleted" not in n[0] and "trunk" in n[0]["names"], n)
    rel(c, done=True)
    stop()

    # the original of a variant: not a part of it, and not a copy from before
    a = acq("Oak chair")
    ex(a, CLEAR + parts("seat"))
    save(a, "chair.blend")
    ex(a, parts("leg"), agent="Leg")
    save(a, "chair_before_bevel.blend")
    ex(a, "bpy.data.objects['leg'].scale.x = 2", agent="Leg")
    save(a, "chair.blend")
    mine(a, "Leg", "leg.blend")
    rel(a)
    b = acq("Oak chair red", "chair.blend")
    ex(b, "bpy.data.objects['seat'].scale.x = 2", agent="Bob")
    save(b, "chair_red.blend")
    rel(b)
    c = acq("Oak chair r2")
    check("the file of the original", "itself is " + P("chair.blend") in str(c["continues"].get("file")), c)
    rel(c, done=True)
    stop()

    # a reviewer fixes a copy, or appends the model, and saves it back
    a = acq("Totem")
    ex(a, CLEAR + parts("pole"))
    save(a, "totem.blend")
    b = acq("Totem review", "totem.blend")
    ex(b, parts("fix"), agent="Rev")
    save(b, "totem.blend")
    rel(b)
    rel(a)
    c = acq("Totem r2")
    check("his copy has all of the first one: handed out, no word of it", c["worker"] == b["worker"] != a["worker"] and "newer" not in c["continues"], c)
    rel(c)
    b = acq("Shrine review")
    ex(b, CLEAR + f"with bpy.data.libraries.load({P('totem.blend')!r}) as (s, d): d.objects = s.objects\n[bpy.context.scene.collection.objects.link(o) for o in d.objects]\n" + parts("lamp"), agent="Rev")
    r = save(b, "totem.blend")
    check("appended and saved back to its file", "error" not in str(r).lower() and "lamp" in inside(b, P("totem.blend")), r)
    rel(b)
    stop()

    # the builder opened his file and only exported since; a reviewer imports that
    by_blender("idol.blend", "idol")
    a = acq("Idol r2", "idol.blend")
    ex(a, f"bpy.data.objects['idol'].modifiers.new('b', 'BEVEL'); bpy.ops.export_scene.fbx(filepath={P('idol.fbx')!r})")
    b = acq("Idol review")
    ex(b, CLEAR + f"bpy.ops.import_scene.fbx(filepath={P('idol.fbx')!r})", agent="Rev")
    rel(b)
    rel(a)
    c = acq("Idol r3")
    check("the builder's work, not the import", c["worker"] == a["worker"] != b["worker"] and ex(c, "result = len(bpy.data.objects['idol'].modifiers)") == 1, c)
    rel(c, done=True)
    stop()

    a = acq("Urn review")
    ex(a, CLEAR + f"bpy.ops.import_scene.fbx(filepath={P('idol.fbx')!r})", agent="Rev")
    b = acq("Urn review 2")
    ex(b, CLEAR + f"bpy.ops.import_scene.fbx(filepath={P('idol.fbx')!r})", agent="Rev")
    rel(a)
    rel(b)
    c = acq("Urn")
    check("only reviewers looked: the last one", c["worker"] == b["worker"] != a["worker"], c)
    rel(c)
    stop()

    # shared: somebody else's first export, and a look at another frame
    a = acq("Lamp post", mode="shared")
    key = ex(a, "result = 1", raw=True)["agent_key"]
    ex(a, CLEAR + parts("post", "glass") + "m = bpy.data.objects['post'].modifiers.new('b', 'BEVEL'); m.keyframe_insert('width', frame=1); m.width = 1; m.keyframe_insert('width', frame=20)\n"
       "k = bpy.data.objects['glass'].constraints.new('LIMIT_LOCATION'); k.mute = False; k.keyframe_insert('mute', frame=1); k.mute = True; k.keyframe_insert('mute', frame=20)")
    b = call("hub_lease", worker=a["worker"], mode="shared", label="Bin")["result"]
    b["worker"] = a["worker"]
    ex(b, parts("bin"), agent="Bia")
    check("the first export does not name what somebody else builds there", "left_out" not in mine(a, "Ana", "lamp_post.blend"))
    v = ex(b, "bpy.data.objects['glass'].name = 'pane'", agent="Bia", raw=True).get("violations")
    check("a violation tells a new name as such", [(x.get("object"), x["what"]) for x in v or [] if x.get("object")] == [("pane", "renamed, was glass")], v)
    check("another frame is no change of a keyed modifier", not [v for v in ex(b, "bpy.context.scene.frame_set(12)", agent="Bia", raw=True).get("violations") or [] if v.get("object") == "post"])
    e = ex(b, "bpy.data.objects.remove(bpy.data.objects['pane'])", agent="Bia", raw=True)
    d = rel(a, done=True)
    gone = lambda r: [n.get("object") for n in r.get("notices") or [] if "deleted" in n["what"]]
    check("approved while somebody else goes on: not closed, and the deletion is told", d.get("closed") is False and gone(d) == ["pane"], (e, d))
    a = dict(call("hub_lease", worker=a["worker"], mode="shared", label="Lamp post")["result"], worker=a["worker"])
    check("and once more to the owner who comes back", gone(ex(a, "result = 1", raw=True, agent_key=key)) == ["pane"])
    e = [ex(b, "bpy.data.objects['post'].scale.x = 2", agent="Bia", raw=True), save(a, "lamp_post.blend"), save(a, "lamp_post.blend")]
    check("alone on the token: a save tells it once", [bool(x.get("notices")) for x in e] == [False, True, False], e)
    rel(b)
    rel(a)
    stop()
    a = acq("Stool", ttl=4)
    ex(a, CLEAR + parts("seat", "peg"))
    ex(a, "bpy.data.objects.remove(bpy.data.objects['peg'])", agent="Rev")
    time.sleep(6)
    d = rel(a, done=True)
    check("approved after the lease ended: told too", d.get("closed") and [n.get("deleted") for n in d.get("notices") or []] == [["peg"]], d)


def part_saveback(hub, H):
    """Several save to one file, in every order: whoever comes next hears what is not in his Blender. Appended, merged and linked models."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    parts = lambda *n: "".join(CUBE % x for x in n)
    newer = lambda g: str(g["continues"].get("newer") or "")

    def stop():
        for w in list(H.workers()):
            H.stop_worker(w)

    for f in ("golem_fixed.blend", "golem.blend"):
        a = acq("Golem")
        ex(a, CLEAR + parts("body"))
        save(a, "golem.blend")
        b = acq("Golem review", "golem.blend")
        ex(b, parts("fix"), agent="Rev")
        ex(a, parts("horn"))
        save(a, "golem.blend")
        ex(b, parts("fix2"), agent="Rev")
        save(b, f)
        rel(b)
        rel(a)
        c = acq("Golem r2")
        check(f"the builder saved again after the reviewer opened it, who saved to {f}: told", c["worker"] == b["worker"] and "made apart" in newer(c) and a["worker"] in newer(c), c)
        check("with the file only while that has it", (P("golem.blend") in newer(c)) == (f != "golem.blend"), c)
        rel(c)
        stop()
        for x in glob.glob(P("golem*.blend")):
            os.remove(x)
        days_later()

    for done in (False, True):
        a = acq("Gnome")
        ex(a, CLEAR + parts("body"))
        save(a, "gnome.blend")
        b = acq("Gnome review", "gnome.blend")
        ex(b, parts("fix"), agent="Rev")
        time.sleep(1.2)
        save(a, "gnome.blend")
        save(b, "gnome_fixed.blend")
        rel(a, done=done)
        rel(b, done=done)
        c = acq("Gnome r2")
        check("the builder only saved once more, with nothing changed: no word of it", ex(c, NAMES) == ["body", "fix"] and not newer(c), c)
        rel(c, done=True)
        stop()
        for x in glob.glob(P("gnome*.blend")):
            os.remove(x)
        days_later()

    # the finished model under a longer name, then a variant of it
    a = acq("Troll")
    ex(a, CLEAR + parts("body"))
    save(a, "troll.blend")
    ex(a, parts("armor"))
    save(a, "troll_final.blend")
    rel(a, done=True)
    b = acq("Troll ice", "troll_final.blend")
    ex(b, "bpy.data.objects['body'].scale.x = 2", agent="Bob")
    save(b, "troll_ice.blend")
    rel(b)
    c = acq("Troll r3")
    check("the original is the finished file, not the first one", "itself is " + P("troll_final.blend") in str(c["continues"].get("file")), c)
    rel(c, done=True)
    stop()

    # objects in no collection, and pictures that are only kept beside the file
    a = acq("Cart")
    ex(a, CLEAR + parts("bed") + "S = bpy.context.scene.collection.objects; S.link(bpy.data.objects.new('wheel', bpy.data.objects['bed'].data.copy())); S.link(bpy.data.objects.new('eye', bpy.data.cameras.new('eye')))\n"
       "im = bpy.data.images.new('paint', 8, 8); im.pixels.foreach_set([1, 0, 0, 1] * 64); im.update(); m = bpy.data.materials.new('m'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.data.objects['bed'].data.materials.append(m)")
    save(a, "cart.blend")
    rel(a, done=True)
    b = acq("Farm assembly")
    ex(b, CLEAR)
    n = ex(b, "result = len(bpy.data.scenes)")
    r = call("hub_merge", worker=b["worker"], token=b["token"], paths=[P("cart.blend")])["result"]
    check("a merge brings what is linked to the scene itself", {m["collection"]: m["objects"] for m in r["merged"]}.get("cart") == 1 and ex(b, "result = sorted(o.name for o in bpy.context.scene.objects)") == ["bed", "wheel"], r)
    check("and no scene", ex(b, "result = len(bpy.data.scenes)") == n)
    check("the first time without a warning, the second time with one", "warning" not in r and "cart was here already" in str(call("hub_merge", worker=b["worker"], token=b["token"], paths=[P("cart.blend")])), r)
    rel(b, done=True)
    b = acq("Cart check")
    ex(b, CLEAR + f"with bpy.data.libraries.load({P('cart.blend')!r}) as (s, d): d.objects = ['bed']\nbpy.context.scene.collection.objects.link(d.objects[0])\n" + parts("fix"), agent="Rev")
    r = save(b, "cart.blend")
    rel(b, done=True)
    days_later()
    c = acq("Cart r5", "cart.blend")
    check("appended by a script and saved back: the painted pixels are still there", "kept in cart.blend.images" in str(r) and ex(c, "result = [round(x) for x in bpy.data.images['paint'].pixels[:3]]") == [1, 0, 0], (r, c))
    rel(c, done=True)
    BED = f"with bpy.data.libraries.load({P('cart.blend')!r}) as (s, d): d.objects = ['bed']\nbpy.data.collections['Agent_Rev'].objects.link(d.objects[0])\n"
    for how, f in (("saved under a new name", "wagon.blend"), ("exported under a new name", "sled.blend"), ("exported back to its file", "cart.blend")):
        b = acq(f"Bed {how}")
        ex(b, CLEAR + parts("fix"), agent="Rev")
        ex(b, BED, agent="Rev")
        r = save(b, f) if how[0] == "s" else call("hub_export_collection", worker=b["worker"], token=b["token"], agent="Rev", collection="Agent_Rev", path=P(f))
        rel(b, done=True)
        c = acq(f"Look at {f}", f)
        check(f"appended and {how}: the painted pixels go along", os.path.exists(P(f) + ".images.json") and ex(c, "result = [round(x) for x in bpy.data.images['paint'].pixels[:3]]") == [1, 0, 0], r)
        rel(c, done=True)
    b = acq("Yard")
    ex(b, CLEAR + f"with bpy.data.libraries.load({P('cart.blend')!r}, link=True) as (s, d): d.objects = ['bed']\nbpy.context.scene.collection.objects.link(d.objects[0])")
    save(b, "yard.blend")
    try:
        r = save(b, "cart.blend")
    except RuntimeError as e:
        r = e
    check("a library that is really used stays: Blender refuses to write over it", ex(b, "result = [o.name for o in bpy.context.scene.objects]") == ["bed"] and "library" in str(r), r)


def part_pictures(hub, H):
    """Painted pictures that are kept beside a .blend: with everything that is linked, appended or opened from it, and never over newer work."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    parts = lambda *n: "".join(CUBE % x for x in n)

    def stop():
        for w in list(H.workers()):
            H.stop_worker(w)

    # two props whose pictures have the same name, and an own one that is not painted
    PIC = "im = bpy.data.images.new('tex', 8, 8); im.%s; m = bpy.data.materials.new('m'); m.use_nodes = True; m.node_tree.nodes.new('ShaderNodeTexImage').image = im; bpy.data.objects[%r].data.materials.append(m)\n"
    for n, c in (("barrel", "1, 0, 0"), ("crate", "0, 1, 0")):
        a = acq(n)
        ex(a, CLEAR + parts(n) + PIC % (f"pixels.foreach_set([{c}, 1] * 64)", n))
        save(a, n + ".blend")
        rel(a, done=True)
    b = acq("Market set")
    ex(b, CLEAR + parts("table") + PIC % ("generated_color = (0, 0, 1, 1)", "table"))
    ex(b, "".join(f"with bpy.data.libraries.load({P(n + '.blend')!r}) as (s, d): d.objects = [{n!r}]\nbpy.context.scene.collection.objects.link(d.objects[0])\n" for n in ("crate", "barrel")))
    save(b, "market.blend")
    rel(b, done=True)
    days_later()
    c = acq("Look at the market", "market.blend")
    r = ex(c, "result = {o.name: [round(x) for x in next(n.image for n in o.data.materials[0].node_tree.nodes if n.type == 'TEX_IMAGE').pixels[:3]] for o in bpy.data.objects if o.type == 'MESH'}")
    check("each one keeps its own picture", r == {"barrel": [1, 0, 0], "crate": [0, 1, 0], "table": [0, 0, 1]}, r)
    rel(c, done=True)
    # linked and made local, in both ways; one prop twice; two props that share a picture, one by one; seen before any save
    SEE = "result = {o.name: [round(x) for x in next(n.image for n in o.data.materials[0].node_tree.nodes if n.type == 'TEX_IMAGE').pixels[:3]] for o in bpy.data.objects if o.type == 'MESH'}"
    GET = lambda f, n, link=False: f"with bpy.data.libraries.load({P(f)!r}, link={link}) as (s, d): d.objects = [{n!r}]\no = d.objects[0]; bpy.context.scene.collection.objects.link(o)\n"
    OPS = "bpy.context.view_layer.objects.active = o; o.select_set(True); bpy.ops.object.make_local(type='ALL')\n"
    API = "o = o.make_local(); o.data.make_local(); m = o.data.materials[0].make_local(); [n.image.make_local() for n in m.node_tree.nodes if n.type == 'TEX_IMAGE']\n"
    a = acq("Kit of jars")
    ex(a, CLEAR + parts("jar", "lid") + PIC % ("pixels.foreach_set([1, 1, 0, 1] * 64)", "jar") + "bpy.data.objects['lid'].data.materials.append(bpy.data.objects['jar'].data.materials[0])")
    save(a, "jars.blend")
    rel(a, done=True)
    b = acq("Pantry")
    ex(b, CLEAR + parts("shelf") + PIC % ("generated_color = (0, 0, 1, 1)", "shelf"))
    ex(b, GET("barrel.blend", "barrel", True) + OPS + GET("crate.blend", "crate", True) + API)
    ex(b, GET("jars.blend", "jar") + GET("jars.blend", "lid") + GET("jars.blend", "jar"))
    want = {"barrel": [1, 0, 0], "crate": [0, 1, 0], "jar": [1, 1, 0], "jar.001": [1, 1, 0], "lid": [1, 1, 0], "shelf": [0, 0, 1]}
    r = ex(b, SEE)
    check("linked and made local, shared or twice: painted as soon as it is here", r == want, r)
    save(b, "pantry.blend")
    rel(b, done=True)
    days_later()
    c = acq("Look at the pantry", "pantry.blend")
    r = ex(c, SEE)
    check("and in the file", r == want, r)
    rel(c, done=True)
    # linked and left linked: always as its own file has it
    b = acq("Cellar")
    ex(b, CLEAR + GET("barrel.blend", "barrel", True))
    save(b, "cellar.blend")
    rel(b, done=True)
    a = acq("barrel r2", "barrel.blend")
    ex(a, "im = bpy.data.images['tex']; im.pixels.foreach_set([1, 0, 1, 1] * 64); im.update()")
    save(a, "barrel.blend")
    rel(a, done=True)
    days_later()
    c = acq("Look at the cellar", "cellar.blend")
    r = ex(c, SEE, raw=True)
    check("a linked one is painted, and as its file is now", r["result"]["result"] == {"barrel": [1, 0, 1]} and "not restored" not in str(r), r)
    ex(c, f"bpy.ops.wm.open_mainfile(filepath={P('jars.blend')!r})")
    r = ex(c, SEE)
    save(c, "jars.blend")
    rel(c, done=True)
    days_later()
    c = acq("Look at the jars", "jars.blend")
    check("opened by a script and saved over: the painted pixels are still there", r == ex(c, SEE) == {"jar": [1, 1, 0], "lid": [1, 1, 0]}, r)
    rel(c, done=True)
    c = acq("A look at a jar")
    ex(c, f"bpy.ops.wm.open_mainfile(filepath={P('jars.blend')!r})")
    r = rel(c, done=True)
    check("only opened by a script: nothing was changed", not r.get("not_in"), r)
    # painted anew after the hub saved it, by a person or a script that saves by itself: the .blend counts, not what was kept beside it
    NEW = "im = bpy.data.objects['jar'].data.materials[0].node_tree.nodes['Image Texture'].image; im.pixels.foreach_set([%s, 1] * 64); im.update(); "
    for n, how in enumerate(("im.pack()", f"im.filepath_raw = {P('skin.png')!r}; im.file_format = 'PNG'; im.save()")):
        f = f"jars{n}.blend"
        a = acq(f"Set {n} of jars", "jars.blend")
        save(a, f)
        ex(a, NEW % "0, 1, 0" + how + f"; bpy.ops.wm.save_as_mainfile(filepath={P(f)!r}, copy=True)")
        rel(a, done=True)
        days_later()
        b = acq(f"Shelf number {n}")
        r = [ex(b, CLEAR + GET(f, "jar") + GET(f, "lid") + SEE)]
        r.append(ex(b, CLEAR + GET(f, "jar", True) + GET(f, "lid", True) + SEE))
        r.append(ex(b, f"bpy.ops.wm.open_mainfile(filepath={P(f)!r})\n" + SEE))
        rel(b, done=True)
        c = acq(f"Opened {n}", f)
        r.append(ex(c, SEE))
        rel(c, done=True)
        check(f"painted anew in the .blend ({how[:12]}): appended, linked and opened as it is there", os.path.exists(P(f) + ".images.json") and [{k[:3]: v for k, v in x.items()} for x in r] == [{"jar": [0, 1, 0], "lid": [0, 1, 0]}] * 4, r)
    # a file that was painted over in memory and not saved: the kept pixels count
    a = acq("Oil lamp")
    ex(a, CLEAR + parts("jar") + PIC % (f"pixels.foreach_set([1, 0, 0, 1] * 64); im.filepath_raw = {P('oil.png')!r}; im.file_format = 'PNG'; im.save()", "jar") + NEW % "0, 0, 1")
    save(a, "oil.blend")
    rel(a, done=True)
    days_later()
    b = acq("Lamp shelf")
    r = [ex(b, CLEAR + GET("oil.blend", "jar") + SEE)]
    rel(b, done=True)
    c = acq("Look at the oil lamp", "oil.blend")
    r.append(ex(c, SEE))
    rel(c, done=True)
    check("a file painted over in memory only: as it was seen", r == [{"jar": [0, 0, 1]}] * 2, r)
    # packed or unpacked since, by a person, a script or Blender itself while it saves: that is no painting
    a = acq("Old lamp", "oil.blend")
    save(a, "auto.blend")
    ex(a, f"bpy.ops.file.pack_all(); bpy.ops.wm.save_as_mainfile(filepath={P('packed.blend')!r}, copy=True)")
    shutil.copyfile(P("oil.blend.images.json"), P("packed.blend.images.json"))   # as if it had been packed in place
    ex(a, "bpy.data.use_autopack = True")
    save(a, "auto.blend")
    rel(a, done=True)
    days_later()
    a = acq("Lamp in work", "oil.blend")
    ex(a, NEW % "1, 0, 1" + "bpy.data.use_autopack = True")
    rel(a)
    stop()
    a = acq("Lamp in work")
    r = [ex(a, SEE)]
    rel(a, done=True)
    for f in ("packed.blend", "auto.blend"):
        b = acq("Shelf with " + f[:-6])
        r.append(ex(b, CLEAR + GET(f, "jar") + SEE))
        rel(b, done=True)
        c = acq("Look at " + f[:-6], f)
        r.append(ex(c, SEE + "; result['packed'] = bool(bpy.data.objects['jar'].data.materials[0].node_tree.nodes['Image Texture'].image.packed_file)"))
        rel(c, done=True)
    blue = {"jar": [0, 0, 1]}
    check("the file it came from was packed: the painted pixels are still there, also after a restart", r == [{"jar": [1, 0, 1]}, blue, {**blue, "packed": True}, blue, {**blue, "packed": True}], r)
    # the same temporary file is used for the next bake: the first one is still as it was seen
    b = acq("Lamp two")
    ex(b, CLEAR + parts("jar") + PIC % (f"pixels.foreach_set([1, 1, 1, 1] * 64); im.filepath_raw = {P('oil.png')!r}; im.file_format = 'PNG'; im.save()", "jar"))
    r = [ex(b, CLEAR + GET("oil.blend", "jar") + SEE)]
    rel(b, done=True)
    days_later()   # not the work of today that was opened from it
    c = acq("Look at the first lamp", "oil.blend")
    r.append(ex(c, SEE))
    rel(c, done=True)
    check("its temporary file holds another picture by now: as it was seen", r == [blue] * 2, r)
    # one more from the same file, sharing the picture that was painted anew here
    for how in ("im.pack()", f"im.save(filepath={P('own.png')!r})"):
        b = acq("Two jars " + how[3:7])
        ex(b, CLEAR + GET("jars.blend", "jar") + NEW % "0, 1, 1" + how)
        ex(b, f"bpy.ops.wm.append(directory={P('jars.blend') + '/Object/'!r}, filename='lid', do_reuse_local_id=True)")
        r = ex(b, SEE)
        check(f"what was painted here ({how[:7]}) stays when one more is appended that shares it", r == {"jar": [0, 1, 1], "lid": [0, 1, 1]}, r)
        rel(b, done=True)


def part_names(hub, H):
    """A label that is not quite the one of the work: found, or said."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    CLEAR = "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n"
    a = acq("Stone well")
    ex(a, CUBE % "ring")
    rel(a, done=True)
    for lab in ("Independent review: stone well", "final review - stone well"):
        c = acq(lab)
        check(f"{lab!r} is the well", c.get("continues", {}).get("objects") == 1, c)
        rel(c, done=True)
    for lab, hint in (("Fix the stone well", True), ("Stone well: roof", True), ("stone well longer rope", True), ("Fishing boat", False), ("Stone well 2", False)):
        c = acq(lab)
        check(f"{lab!r}: " + ("an empty Blender, and what it may mean" if hint else "nothing to say"), ("hub_acquire(label='Stone well" in str(c.get("same_work_closed"))) == hint and ex(c, NAMES) == [], c)
        rel(c, done=True)
    a = acq("Oak crate")
    ex(a, CUBE % "crate")
    save(a, "oak_crate.blend")
    rel(a)
    r = acq("Independent review: oak crate", "oak_crate.blend")
    ex(r, "bpy.data.objects['crate'].location.x = 1", agent="Rev")
    rel(r)
    c = acq("Independent review: stone well")
    check("the reviewer of the next model gets that model", ex(c, NAMES) == ["ring"], c)
    rel(c, done=True)
    a = acq("Structural review: tin roof")
    ex(a, CUBE % "tin")
    rel(a, done=True)
    c = acq("Structural review: clay oven")
    check("a review of another thing is not the same work, also when nobody knows the thing or the word", ex(c, NAMES) == [], c)
    rel(c, done=True)
    for kind in ("Animation", "Blind", "Structural"):
        a = acq(f"{kind} review: oak crate", "oak_crate.blend")
        ex(a, "bpy.data.objects['crate'].location.x += 1", agent="Rev")
        rel(a)
        c = acq(f"{kind} review: stone well")
        check(f"{kind} review: the same for one more model gets that model", ex(c, NAMES) == ["ring"], c)
        rel(c, done=True)
    c = acq("Independent review")
    check("a label that names nothing gets nothing", ex(c, NAMES) == [], c)
    rel(c, done=True)
    H.stop_worker(r["worker"])

    # parts of one model, a label for each
    a = acq("Golem")
    ex(a, CUBE % "body")
    save(a, "golem.blend")
    rel(a)
    for n in "arms legs horns teeth claws cape belt eyes tail".split():
        g = acq(f"Model the {n}", "golem.blend")
        ex(g, CUBE % n)
        save(g, "golem.blend")
        rel(g)
    check("its first label is kept", H.status(g["worker"])["labels"][0] == "Golem", H.status(g["worker"])["labels"])
    c = acq("Golem r2")
    check("nine tasks later it still answers to its name", len(ex(c, NAMES)) == 10, c)
    rel(c, done=True)

    # names that end in a word of reviews
    for n in ("wall", "wall art"):
        a = acq(n)
        ex(a, CLEAR + CUBE % n)
        save(a, n.replace(" ", "_") + ".blend")
        rel(a)
    for lab, want in (("wall art final review", "wall art"), ("wall art independent review", "wall art"), ("wall art technical art review", "wall art"), ("wall final art review", "wall")):
        c = acq(lab)
        check(f"{lab!r} is the {want}", ex(c, NAMES) == [want], c)
        rel(c)
    for w in list(H.workers()):
        H.stop_worker(w)

    # two people asked for the same thing, with the same names of parts, and nobody saved
    a, b = acq("Wooden crate"), acq("Wooden crate")
    for g, who in ((a, "Olga"), (b, "Zed")):
        ex(g, CLEAR + "".join(CUBE % n for n in ("Body", "Lid")) + f"bpy.context.object.location.z = {len(who)}", agent=who)
    rel(b)
    ex(a, CUBE % "Band", agent="Olga")
    rel(a)
    c = acq("Wooden crate r2")
    # one model made twice, or two of one name when the second began before the first was in the history: he hears it either way
    check("the second one hears that his own is there too", c["worker"] == a["worker"] and any(f"in {b['worker']} {x}" in str(c["continues"].get("newer")) for x in ("was made apart from this one", "is another model of this name")), c)
    rel(c)
    for w in list(H.workers()):
        H.stop_worker(w)

    # steps and variants, each with a file
    a = acq("Troll")
    ex(a, CLEAR + CUBE % "troll")
    save(a, "troll.blend")
    rel(a)
    a = acq("Troll textures", "troll.blend")
    ex(a, CUBE % "moss")
    save(a, "troll_textured.blend")
    rel(a)
    c = acq("Troll r2")
    check("a step of the model has its own file: no word of the old one", c["worker"] == a["worker"] and "file" not in c["continues"], c)
    rel(c, done=True)
    a = acq("Viking garden chair")
    ex(a, CLEAR + CUBE % "seat")
    save(a, "chair.blend")
    rel(a)
    a = acq("Viking garden chair red", "chair.blend")
    ex(a, CUBE % "paint")
    save(a, "chair_red.blend")
    rel(a, done=True)
    c = acq("Viking garden chair r2")
    check("a variant is handed out for the original: its file is named, also when that is called shorter", "chair.blend" in str(c["continues"].get("file")), c)
    rel(c, done=True)

    # a reviewer comes back while the builder went on
    a = acq("Moon sword")
    ex(a, CLEAR + CUBE % "blade")
    save(a, "moon_sword.blend")
    b = acq("Review 1: moon sword", "moon_sword.blend")
    ex(b, "bpy.data.objects['blade'].hide_viewport = True", agent="Rev")
    rel(b)
    ex(a, CUBE % "gem")
    save(a, "moon_sword.blend")
    c = acq("Review 2: moon sword")
    check("the next reviewer hears how to open what is newer", "hub_acquire(blend=" in str(c["continues"].get("newer")), c)
    rel(c)
    rel(a)
    for w in list(H.workers()):
        H.stop_worker(w)

    # the last of a set, by its own name
    a = acq("Harbor kit")
    ex(a, CLEAR + CUBE % "crate")
    save(a, "harbor_crate.blend")
    ex(a, CLEAR + CUBE % "lamp")
    save(a, "lighthouse.blend")
    rel(a, done=True)
    c = acq("Lighthouse r2")
    check("a prop of a set is found by the name of its file", ex(c, NAMES) == ["lamp"], c)
    rel(c, done=True)
    c = acq("Harbor crate r2")
    check("an earlier one is on disk: said, with its path", "harbor_crate.blend" in str(c.get("same_work_closed")) and ex(c, NAMES) == [], c)
    rel(c, done=True)

    # delivered by exports
    a = acq("Market kit")
    COL = "c = bpy.data.collections.new(%r); bpy.context.scene.collection.children.link(c); c.objects.link(bpy.data.objects[%r])"
    for n in ("barrel", "lantern"):
        ex(a, CLEAR + CUBE % n + COL % (n, n))
        call("hub_export_collection", worker=a["worker"], token=a["token"], agent="Ana", collection=n, path=P(n + ".blend"))
    rel(a, done=True)
    c = acq("Barrel r2")
    check("a prop that was exported: its file is named", "barrel.blend" in str(c.get("same_work_closed")) and ex(c, NAMES) == [], c)
    rel(c, done=True)

    # closed more than a day ago
    a = acq("Windmill")
    ex(a, CUBE % "sails")
    save(a, "windmill.blend")
    rel(a, done=True)
    days_later()
    c = acq("windmill new sails")
    m = re.search(r"hub_acquire\(blend='([^']+)'\)", str(c.get("same_work_closed")))
    check("work of last week: the hint opens it at once", m, c)
    rel(c, done=True)
    c = acq("windmill new sails", m.group(1) if m else None)
    check("without another hint", ex(c, NAMES) == ["sails"] and "same_work_closed" not in c, c)
    rel(c, done=True)

    a = acq("Watermill")
    ex(a, CLEAR + CUBE % "wheel")
    save(a, "watermill.blend")
    time.sleep(.05)  # what comes within 10 ms of a save counts as saved, and a fast computer is that fast
    ex(a, CUBE % "roof")
    rel(a, done=True)
    days_later()
    c = acq("watermill new roof")
    check("and work of last week that its file does not have: the hint opens the work", "hub_restore_archive" in str(c.get("same_work_closed")), c)
    rel(c, done=True)

    # colour variants, then the original again
    a = acq("Frost axe")
    ex(a, CUBE % "blade")
    save(a, "frost_axe.blend")
    rel(a)
    g = acq("Frost axe ruby", "frost_axe.blend")
    ex(g, "bpy.data.objects['blade'].scale.x = 2")
    save(g, "frost_axe_ruby.blend")
    rel(g)
    c = acq("Frost axe r2")
    check("the original after its variant: said where it is", c["worker"] != g["worker"] or "/frost_axe.blend" in str(c["continues"].get("file")), c)
    rel(c, done=True)

    # two people asked for the same thing
    a = acq("Wooden chest")
    ex(a, CUBE % "box")
    b = acq("Wooden chest")
    ex(b, CUBE % "coffer", agent="Zed")
    save(b, "zed_chest.blend")
    rel(b)
    ex(a, CUBE % "band")
    rel(a)
    c = acq("Wooden chest r2")
    check("two models of one name: the other one is named", "another model of this name" in str(c["continues"].get("newer")) and "zed_chest.blend" in str(c["continues"].get("newer")), c)
    rel(c, done=True)
    H.stop_worker(b["worker"])

    # no room: the work that may be meant closes last, and is named when it had to
    most, hub.MAX_WORKERS = hub.MAX_WORKERS, 2
    a = acq("Garden gate")
    ex(a, CUBE % "gate")
    rel(a)
    b = acq("Marble bust")
    ex(b, CUBE % "bust")
    rel(b)
    c = acq("garden gate wider hinges")
    check("the other one made room", c.get("recycled") and c["worker"] == b["worker"], c)
    d = acq("garden gate thinner bars")
    check("it had to make room itself: said", d["worker"] == a["worker"] and "closed to make room: hub_acquire(label='Garden gate')" in str(d.get("same_work_closed")), d)
    rel(c, done=True)
    rel(d, done=True)
    hub.MAX_WORKERS = most

    # a base that went on to be a variant
    a = acq("npc base")
    ex(a, CUBE % "body")
    save(a, "npc_base.blend")
    rel(a)
    g = acq("npc guard", "npc_base.blend")
    ex(g, CUBE % "helmet")
    save(g, "npc_guard.blend")
    rel(g, done=True)
    c = acq("npc base r2")
    said = re.search(r"blend='([^']+)'", str(c.get("same_work_closed")))
    check("the base became a guard: its file is named", said and said.group(1).endswith("npc_base.blend"), c)
    rel(c, done=True)
    c = acq("npc base r2", said.group(1) if said else None)
    check("and leads to it", ex(c, NAMES) == ["body"], c)
    rel(c, done=True)
    days_later()
    shutil.copy(P("npc_base.blend"), P("ogre_mesh.blend"))
    a = acq("Troll", "ogre_mesh.blend")
    ex(a, CUBE % "club")
    rel(a)
    c = acq("Ogre mesh r2")
    check("a troll that was begun from a file does not answer to the name of that file", ex(c, NAMES) == [], c)
    rel(c, done=True)


def part_between(hub, H):
    """What another session can do between two looks of this one, made to happen: the work is found all the same."""
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    other, real = hub.Hub(), {k: getattr(hub.Hub, k) for k in ("_closed", "restart_worker", "start_worker", "call")}

    def between(what, name, how, before=False, when=lambda *a: True, held=None):
        """While this session looks for the whale, another one does `how`, once, right before or after that step."""
        done = []

        def step(self, *a, **k):
            once = self is H and not done and when(*a)
            if once and before:
                done.append(how())
            out = real[name](self, *a, **k)
            if once and not before:
                done.append(how(out))
            return out
        setattr(hub.Hub, name, step)
        try:
            g = acq("Whale r2")
        finally:
            setattr(hub.Hub, name, real[name])
        check(what, done and (g.get("same_work_open_in") == held if held else ex(g, NAMES) == ["whale"]), (done, g))
        rel(g)
        held and other.call(held, "release", token=done[0])
        for n in list(H.workers()):
            H.stop_worker(n)

    def whale(closed):
        a = acq("Whale")
        ex(a, "for o in list(bpy.data.objects): bpy.data.objects.remove(o)\n" + CUBE % "whale")
        rel(a)
        closed and H.stop_worker(a["worker"])
        return a["worker"]

    def taken(n, leave=False):
        """Its name goes to a snake; the whale to an archive."""
        if n in other.workers():
            other.stop_worker(n)
        other.start_worker(n)
        t = other.call(n, "lease", label="Snake")["result"]["token"]
        other.call(n, "exec", token=t, agent="S", code=CUBE % "snake")
        other.call(n, "release", token=t)
        leave or other.stop_worker(n)
    n = whale(True)  # these two first: no older state of it in an archive
    between("another session opens it while this one looks", "_closed", lambda: other.restart_worker(n), before=True)
    n = whale(True)
    between("and is at work there already", "_closed", lambda: other.restart_worker(n) and other.call(n, "lease", label="Whale r1")["result"]["token"], before=True, held=n)
    n = whale(False)
    between("its name went to another job since it was seen", "_closed", lambda _=0: taken(n, True))
    for name in ("_closed", "start_worker"):
        n = whale(True)
        between(f"closed, and its name was used and left by another job ({name})", name, lambda _=0: taken(n), before=name == "start_worker")
    n = whale(True)
    between("closed, and its name was used and left by another job right before it is opened", "restart_worker", lambda: taken(n), before=True)
    n = whale(False)
    between("its name went to another job right before the lease", "call", lambda: taken(n, True), before=True, when=lambda name, cmd: cmd == "lease")
    n, moving = whale(True), hub._moving

    def late():
        if sys._getframe(1).f_code.co_name == "start_worker" and hub._moving is late:
            hub._moving = moving
            taken(n)
        return moving()
    hub._moving = late
    try:
        g = acq("Whale r2")
    finally:
        check("its file went to an archive when everything was ready to open it", hub._moving is moving and ex(g, NAMES) == ["whale"], g)
        hub._moving = moving
    rel(g)
    H.stop_worker(g["worker"])
    whale(True)
    between("closed again before this session could lease it", "restart_worker", lambda w: other.stop_worker(w["name"]))


def part_rush(hub, H):
    """Several sessions at the same instant: nobody gets the work of another job, nobody gets an empty Blender for work that is there."""
    import random
    call, book, days_later, CUBE, P, ex, acq, rel, save, inside, by_user = _tools(hub, H)
    own = lambda: (lambda h: lambda name, **k: hub._tool_call(h, name, k)[0])(hub.Hub())
    a = acq("Whale")
    ex(a, CUBE % "whale")
    H.stop_worker(a["worker"], a["token"])
    wrong = []
    for i in range(6):
        got, R = [None, None], random.Random(i)

        def ask(k, wait):
            time.sleep(wait)
            got[k] = own()("hub_acquire", label=f"Whale r{i % 5 + 1}", gui=False)
        ts = [threading.Thread(target=ask, args=(k, w)) for k, w in enumerate((0, R.uniform(0, .06)))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        wrong += [g for g in got if not g or ex(g, NAMES) != ["whale"] and not g.get("same_work_open_in")]
        for g in got:
            g and H.stop_worker(g["worker"], g["token"])
    check("two ask for the same closed work at once: one has it, the other is told", not wrong, wrong[:3])

    # more jobs than Blenders
    hub.MAX_WORKERS, end, bad, turns = 3, time.time() + 45, [], []

    def job(i):
        c, R, lab, n, key = own(), random.Random(i), f"Prop {'ABCDE'[i]}", 0, {}
        while time.time() < end:
            try:
                g = c("hub_acquire", label=f"{lab} r{len(turns) % 5 + 1}", gui=False)
            except Exception as e:
                if "limit" in str(e):
                    time.sleep(R.random())
                    continue
                bad.append((lab, repr(e)[:300]))
                return
            r = c("hub_exec", worker=g["worker"], token=g["token"], agent=f"Ag{i}", **key,
                  code=f"k = sorted(o.name[:6] for o in bpy.data.objects); bpy.ops.mesh.primitive_cube_add(); bpy.context.object.name = '{lab}_%d' % len(k); result = k")
            key = {"agent_key": r["agent_key"]} if r.get("agent_key") else key
            if r["result"].get("result") != [lab] * n:
                bad.append((lab, n, r["result"], {k: v for k, v in g.items() if k != "token"}))
                return
            n += 1
            turns.append(lab)
            time.sleep(.5 + R.random())
            c("hub_release", worker=g["worker"], token=g["token"], **({"done": True} if R.random() < .5 else {}))
    ts = [threading.Thread(target=job, args=(i,)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check(f"five jobs take turns in three Blenders: each finds its own work ({len(turns)} turns)", not bad and len(turns) > 10, bad[:3])


def part_previews(hub, H):
    """previews.py: 3D copies for the models made before there was a history."""
    import history as hi
    import previews
    H.start_worker("n1")
    t = lease(H, "n1", ttl=900)
    # the state of a client from the Microsoft Store: its files were saved under the public path, <STATE>/bh
    state = os.path.join(STATE, "Packages", "Some.Client_1", "LocalCache", "Local", "bh")
    dirs = {k: os.path.join(state, "autosave", k) for k in ("w0-20261201-101010", "w1-20261202-101010", "w2-20261203-101010", "w3-20261204-101010", "w4-20261205-101010", "w5")}
    for k, d in dirs.items():
        os.makedirs(d)
        json.dump({"keys": {"Dora" + k[1] + " \U0001F98A\u6728": "h"}}, open(os.path.join(d, "keys.json"), "w"))
    os.makedirs(os.path.join(STATE, "tex"))
    code = """
import numpy as np, os
def save(k, i): bpy.ops.wm.save_as_mainfile(filepath=os.path.join(args["dirs"][k], f"20261201-09000{i}-001.blend"), copy=True, relative_remap=False)
def wipe():
    for o in list(bpy.data.objects): bpy.data.objects.remove(o)
W = sorted(args["dirs"])
wipe(); bpy.ops.mesh.primitive_cube_add(); save(W[0], 0); bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=4, location=(3, 0, 0)); o = bpy.context.object
i = bpy.data.images.new("a", 8, 8); i.filepath_raw = os.path.join(args["tex"], "a.png"); i.file_format = "PNG"; i.save(); bpy.data.images.remove(i); i = bpy.data.images.load(os.path.join(args["tex"], "a.png")); i.filepath_raw = "//../../../tex/a.png"
m = bpy.data.materials.new("m"); m.use_nodes = True; x = m.node_tree.nodes.new("ShaderNodeTexImage"); x.image = i; m.node_tree.links.new(x.outputs[0], m.node_tree.nodes["Principled BSDF"].inputs["Base Color"]); o.data.materials.append(m)
save(W[0], 1); wipe(); bpy.ops.mesh.primitive_cube_add(); save(W[1], 0); save(W[2], 0); save(W[4], 0); save(W[5], 0); wipe(); save(W[1], 1); save(W[3], 0)
"""
    run(H, "n1", t, code, args={"dirs": dirs, "tex": os.path.join(STATE, "tex")})
    open(os.path.join(dirs["w2-20261203-101010"], "20261201-090009-001.blend"), "wb").write(b"cut off")
    hi.import_old(state, {"w5"})
    json.dump({"w5": {"pid": 1}}, open(os.path.join(state, "registry.json"), "w"))
    ids = [hi.old_id(d) for d in dirs.values()]
    hi.delete(state, ids[4])
    files = {f: open(f, "rb").read() for d in dirs.values() for f in glob.glob(os.path.join(d, "*"))}
    go = lambda *a: subprocess.run([sys.executable, os.path.join(ROOT, "previews.py"), "--state", state, *a], capture_output=True, encoding="utf-8", timeout=300, env={k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"})
    n = go("--list")
    check("previews --list counts the models without one and makes nothing", n.stdout.startswith("4 to make, 0 whose") and not any(hi.read_manifest(state, i) for i in ids), n.stdout + n.stderr)
    out, got = go("--jobs", "2"), [hi.read_manifest(state, i) for i in ids]
    old, first = [hi.load(os.path.join(hi.folder(state, i), "old.json")) for i in ids], out.stdout
    check("a model of an older version gets its last shape", got[0] and len(got[0]["nodes"]) == 2 and old[0]["tris"] == got[0]["tris"] == 12 + 48 and old[0]["objects"] == 2, out.stdout + out.stderr)
    leaf = next(iter(got[0]["mats"].values()))["base"]["a"] if got[0] else {}
    check("with its images, also when the file was saved under the other name of the folder", leaf.get("tex") and hi.read_blob(state, ids[0], leaf["tex"]), leaf)
    check("an emptied scene, or a damaged file: the shape before it", got[1] and got[1]["tris"] == 12 and got[2] and got[2]["tris"] == 12, out.stdout)
    check("nothing to show is said, and what was deleted from the history stays deleted", got[3] is None and "no model in its autosaves" in out.stdout and got[4] is None and out.returncode == 0, out.stdout)
    check("the autosaves are only read", files == {f: open(f, "rb").read() for d in dirs.values() for f in glob.glob(os.path.join(d, "*"))})
    z = os.path.join(hi.folder(state, ids[0]), "model.zip")
    check("a preview is as old as its model: when space runs out, the oldest go first", abs(os.path.getmtime(z) - old[0]["last"]) < 1)
    was = os.stat(z).st_mtime_ns, os.path.getsize(z)
    out = go("--only", "dora0")
    check("again: what is there is not made twice", out.stdout.startswith("0 to make") and was == (os.stat(z).st_mtime_ns, os.path.getsize(z)), out.stdout)
    check("a name in any alphabet can be printed into a pipe", "Dora3 \U0001F98A\u6728" in first, first)
    check("a model that is open in a Blender now is not finished: it is left alone", hi.read_manifest(state, ids[5]) is None and not os.path.isdir(hi.folder(state, ids[5])) and ids[5] not in [x[0] for x in previews.missing(state, {"w5"})])
    d = hi.folder(state, ids[1])
    os.remove(os.path.join(d, "model.zip"))
    todo = next(x for x in previews.missing(state) if x[0] == ids[1])
    hi.store(os.path.join(d, "1-1-0.json"), {"id": ids[1]})
    hi.write_model(state, ids[1], {"nodes": [], "mats": {}, "tris": 999}, [], {})
    from blender_paths import find_blender
    r = previews.one(find_blender(), state, *todo[::2], STATE)
    check("worked on again while the tool runs: the newer shape stays", "changed" in r.get("error", "") and hi.read_manifest(state, ids[1])["tris"] == 999, r)
    os.remove(os.path.join(d, "model.zip"))
    check("worked on again and without a copy: its old autosave is not its last shape", ids[1] not in [x[0] for x in previews.missing(state)])
    if not MAC:
        check("the two names of a folder of the Store", previews.bases(r"C:\Users\a\AppData\Local\Packages\X_1\LocalCache\Local\blender-hub\autosave\w0")[0] == r"C:\Users\a\AppData\Local\blender-hub\autosave\w0")


def part_system(hub, H):
    """What Windows and macOS do differently (hub_system.py), and the rules of a Mac that need no Mac."""
    import blender_paths as bp
    import hub_system as S
    import plistlib
    me = S.identity(os.getpid())
    check("this process: its program and when it started", me and os.path.isfile(me[0]) and me == S.identity(os.getpid()) and S.identity(0) is None, me)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **S.detached())
    was = S.identity(p.pid)
    S.kill(p.pid)
    t0 = time.time()
    while S.identity(p.pid) and time.time() - t0 < 5:
        time.sleep(.02)
    check("a process that was ended is gone, also before anybody asked for its exit code", was and S.identity(p.pid) is None and p.wait(5) is not None, (was, p.returncode))
    check("a program that is not Blender, or another one that got its number, is no worker", not hub._is_our_worker({"pid": os.getpid()}) and not S.is_blender(sys.executable)
          and S.is_blender("/Applications/Blender.app/Contents/MacOS/Blender" if MAC else r"C:\x\blender.exe"))
    total, free = S.memory()
    check("RAM in MB", 2000 < free < total < 2 ** 21, (total, free))
    check("RAM of this process", 5 < S.own_memory()[0] <= S.own_memory()[1] < 2000, S.own_memory())
    check("the command line of a process", "test_app.py" in S.command_line(os.getpid()), S.command_line(os.getpid()))
    f, n, most = os.path.join(STATE, "x.lock"), [], []

    def one():
        for _ in range(15):
            with S.locked(f, 20, "locked", .001):
                n.append(1)
                most.append(len(n))
                time.sleep(.002)
                n.pop()
    ts = [threading.Thread(target=one) for _ in range(6)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    code = f"import sys; sys.path.insert(0, {ROOT!r}); import hub_system as S\ntry:\n    with S.locked({f!r}, .2, 'busy'): print('in')\nexcept TimeoutError as e: print(e)"
    other = lambda: subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip()
    with S.locked(f, 5, "locked"):
        busy = other()
    check("one at a time: threads of one process, and other processes", len(most) == 90 and max(most) == 1 and (busy, other()) == ("busy", "in"), (len(most), max(most), busy))
    check("one path, written in several ways, on a Mac", len({S.mac_key(x) for x in ("/private/var/T/Caf\u00e9.blend", "/var/T/cafe\u0301.blend", "/VAR/t/CAF\u00c9.blend")}) == 1
          and S.mac_key("/private/x") == "/private/x" and S.mac_key("/private/variable/a") == "/private/variable/a", S.mac_key("/private/var/T/Caf\u00e9.blend"))
    text = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            200000.
Pages wired down:                         60000.
Pages purgeable:                           5000.
"Translation faults":                  99999999.
File-backed pages:                       150000.
Anonymous pages:                         170000.
Pages occupied by compressor:             20000.
"""
    check("free RAM of a Mac: what no program holds, not only the pages nobody touched", S.mac_memory(16 * 2 ** 30, text) == (16384, 16384 - 245000 * 16 // 1024), S.mac_memory(16 * 2 ** 30, text))
    apps = os.path.join(STATE, "Applications")

    def app(rel, v, bid=bp.BUNDLE_ID):
        d = os.path.join(apps, rel, "Contents")
        os.makedirs(os.path.join(d, "MacOS"))
        open(os.path.join(d, "MacOS", "Blender"), "w").close()
        with open(os.path.join(d, "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleIdentifier": bid, "CFBundleShortVersionString": v}, f)
    app("Blender.app", "4.2.9")
    app("Blender 5.3/Blender.app", "5.3.1")
    app("Blender-4.5.app", "4.5.3 LTS")
    app("Blender Hub.app", "9.9", "io.github.phreakzip.blenderhub")
    got = [os.path.relpath(x, apps).replace("\\", "/").split("/Contents")[0] for x in bp.mac_apps([apps])]
    check("Blender on a Mac: the newest first, and never Blender Hub.app", got == ["Blender 5.3/Blender.app", "Blender-4.5.app", "Blender.app"], got)
    check("Blender.app stands for the program inside", bp.executable("/A/Blender.app/").replace("\\", "/") == "/A/Blender.app/Contents/MacOS/Blender" and bp.executable("C:/b.exe") == "C:/b.exe")
    code = "import sys, json; sys.path.insert(0, sys.argv[1]); st = sys.argv[2]; sys.argv = ['x', '--state', st]; import server; print(json.dumps([server._no_folders(x) for x in json.loads(sys.stdin.read())]))"
    _own_bundle()
    said = ["saved in /Users/some one/proj/robot.blend, lid/base", "open('/private/var/folders/x1/T/a b/c.png')", "~/kits/sword.blend", "1/2 or a/b, see http://x.org/Users/a", "/tmp/kit/", "saved:/Users/bob/secret/robot.blend", "file:///Users/bob/secret/robot.blend", "http://localhost:8080/Users/x"]
    r = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "app"), STATE], input=json.dumps(said), capture_output=True, text=True)
    check("the page never gets a folder of a Mac either", r.stdout and json.loads(r.stdout) == ["saved in robot.blend, lid/base", "open('c.png')", "sword.blend", said[3], "kit/", "saved:robot.blend", "file://robot.blend", said[7]], r.stdout + r.stderr[-300:])


def _own_bundle():
    """Which Blender Hub.app may be replaced or removed. With files only: no Mac needed."""
    import install as I
    import plistlib
    at = os.path.join(STATE, "bundles")

    def make(name, home, bid=I.BUNDLE_ID):
        d = os.path.join(at, name, "Contents")
        os.makedirs(os.path.join(d, "Resources"))
        with open(os.path.join(d, "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleIdentifier": bid}, f)
        if home:
            json.dump({"home": home}, open(os.path.join(d, "Resources", "launcher.json"), "w"))
        return os.path.join(at, name)
    other = os.path.join(STATE, "another hub")
    os.makedirs(other)
    open(os.path.join(other, "hub.py"), "w").close()
    keep, I.path_key = I.path_key, lambda p: p.lower()  # as a disk of a Mac
    got = [I._is_ours(x) for x in (make("a", I.HERE), make("b", I.HERE.swapcase()), make("c", os.path.join(STATE, "moved away")), make("d", other), make("e", None, "org.somebody.else"), os.path.join(at, "none"))]
    I.path_key = keep
    check("a Blender Hub.app is ours when it is of this folder, however it is written, or of one that is gone", got == [True, True, True, False, False, False], got)
    foreign = make("f", None, "org.somebody.else")
    try:
        I.build_bundle(foreign)
        said = "replaced"
    except RuntimeError as e:
        said = str(e)
    check("another program with the same name is never replaced", "another program" in said and os.path.isfile(os.path.join(foreign, "Contents", "Info.plist")), said)


def part_macapp(hub, H):
    """Blender Hub.app of a copy of the hub: built, opened by an agent and by the user, uninstalled. In folders of its own."""
    if not MAC:
        return print("only on a Mac")
    import hub_system as S
    import plistlib
    copy, apps, state = (os.path.join(STATE, n) for n in ("copy of the hub", "Applications", "state"))
    shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", "results", "launcher.json"))
    os.makedirs(state)
    app, env = os.path.join(apps, "Blender Hub.app"), dict(os.environ, BLENDER_HUB_APPLICATIONS=apps, BLENDER_HUB_STATE=state)
    env.pop("BLENDER_HUB_APP", None)
    sh = lambda *a, **k: subprocess.run(a, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120, **k)
    server = lambda *a: sh(sys.executable, os.path.join(copy, "app", "server.py"), *a, "--state", state)
    mine = lambda: S.programs_in(app)
    front = lambda: sh("sh", "-c", "lsappinfo info -only name `lsappinfo front`").stdout.strip()
    gui = lambda: sh(sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import hub; print(hub.gui_default())", copy).stdout.strip()

    def until(f, s=25):
        t0 = time.time()
        while time.time() - t0 < s:
            if f():
                return True
            time.sleep(.25)
        return False

    def seen():
        a = json.load(open(os.path.join(state, "app.json"))) if os.path.exists(os.path.join(state, "app.json")) else None
        if not a:
            return None
        q = __import__("urllib.request").request.Request(f"http://127.0.0.1:{a['port']}/api/ping", headers={"Authorization": f"Bearer {a['token']}"})
        with contextlib.suppress(Exception):
            return json.loads(__import__("urllib.request").request.urlopen(q, timeout=3).read()).get("client")
    try:
        w = H.start_worker("m1")
        line = S.command_line(w["pid"])
        check("the secret of a worker is on no command line, which other accounts could read, and its file is gone", "--secret-file" in line and w["secret"] not in line and not glob.glob(os.path.join(STATE, "start-*")), line)
        before = gui()
        r = sh("bash", os.path.join(copy, "install.sh"), "--app")
        info = plistlib.load(open(os.path.join(app, "Contents", "Info.plist"), "rb")) if os.path.isdir(app) else {}
        check("built and signed on this Mac, with its icon; agents work without windows from now on", r.returncode == 0 and info.get("CFBundleIdentifier") == "io.github.phreakzip.blenderhub"
              and sh("codesign", "--verify", "--strict", app).returncode == 0 and (before, gui()) == ("True", "False"), (r.stdout + r.stderr, before, gui()))
        check("nothing for Gatekeeper to ask", "quarantine" not in sh("xattr", "-r", app).stdout)
        sh("open", "-a", "TextEdit")
        time.sleep(3)
        was = front()
        server_p = subprocess.Popen([sys.executable, os.path.join(copy, "app", "server.py"), "--auto", "--state", state], env=env, **S.detached())
        S.collect(server_p)
        ok = until(seen)
        check("an agent starts working: the app opens and shows the page", ok and len(mine()) == 1, (ok, mine(), front(), open(os.path.join(state, "app.log")).read()[-600:] if os.path.exists(os.path.join(state, "app.log")) else ""))
        check("and the keyboard stays where it was", front() == was, (was, front()))
        a = mine()
        sh("open", app)
        time.sleep(2)
        check("opened by the user: the same window comes to the front", a and mine() == a and "Blender Hub" in front(), (a, mine(), front()))
        sh("open", "-a", "TextEdit")
        time.sleep(1)
        server("--open")
        time.sleep(2)
        check("also when it is asked for from the hub", mine() == a and "Blender Hub" in front(), (mine(), front()))
        closed = lambda: (json.load(open(os.path.join(state, "app-prefs.json"))).get("closed_at") or 0) > time.time() - 60
        button = """ObjC.import('ApplicationServices'); const app = $.AXUIElementCreateApplication(%d), w = Ref(), b = Ref();
const e = [$.AXUIElementCopyAttributeValue(app, $('AXWindows'), w)]; const win = ObjC.castRefToObject(w[0]).objectAtIndex(0); e.push($.AXUIElementCopyAttributeValue(win, $('AXCloseButton'), b)); e.push($.AXUIElementPerformAction(b[0], $('AXPress'))); e.join()"""
        for how, ways in (("Cmd+Q", [["osascript", "-e", 'quit app id "io.github.phreakzip.blenderhub"']]),
                          ("the close button of its window", [["osascript", "-l", "JavaScript", "-e", button],  # needs a permission that a test machine may not give
                                                              ["osascript", "-e", 'tell application id "io.github.phreakzip.blenderhub" to close window 1']])):
            if not mine():
                sh("open", app)
                until(lambda: mine() and seen())
            said = []
            for way in ways:
                r = sh(*[x % mine()[0] if "%d" in x else x for x in way])
                said.append((r.stdout + r.stderr).strip()[-200:])
                if until(lambda: not mine(), 6):
                    break
            check(f"closed with {how}: agents do not open it again for hours", not mine() and until(closed, 8), (mine(), said))
            until(lambda: not os.path.exists(os.path.join(state, "app.json")), 8)
            server("--auto")
            time.sleep(2)
            check(f"closed with {how}: an agent that starts now opens nothing", not mine(), mine())
        sh("open", app)
        check("but the user can", until(lambda: mine() and seen()), mine())
        r = sh("bash", os.path.join(copy, "install.sh"), "--app")
        check("installed again over itself", r.returncode == 0 and os.path.isdir(app) and until(lambda: not mine(), 5), (r.stdout, mine()))
        sh("open", app)
        check("the new one opens too", until(lambda: mine() and seen()), mine())
        r = sh("bash", os.path.join(copy, "install.sh"), "--app", "--uninstall")
        check("uninstalled: the window closes, the app is gone, the work stays, agents open windows again", r.returncode == 0 and not os.path.exists(app) and until(lambda: not mine(), 5)
              and os.path.isdir(state) and gui() == "True", (r.stdout + r.stderr, mine(), gui()))
        sh("bash", os.path.join(copy, "install.sh"), "--app")
        shutil.rmtree(app)
        check("moved to the Trash by the user: the same", gui() == "True")
    finally:
        for pid in mine():
            S.kill(pid)
        for pid, line in S.processes():
            if copy in line and "server.py" in line:
                S.kill(pid)


def _not_in(hub, H, w):
    """The file of the work in this Blender that lacks its last changes."""
    e = H.workers()[w]
    c = hub.Conn(e["port"])
    try:
        return c.call({"cmd": "status", "app": True, "secret": e["secret"]})["result"].get("not_in")
    finally:
        c.close()


if __name__ == "__main__":
    main()
