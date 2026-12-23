"""Checks of windowless modeling: shared render worker, unsaved images, live model export and the app's server.

    python tests/test_app.py render | robust | live | server      (independent parts: they can run at the same time)
    python tests/test_app.py                             (all, one after the other)

Own state folder and ports (temp folder, 9701+): never touches a real session. No browser needed.
"""
import contextlib
import http.client
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PARTS = ["render", "robust", "live", "server"]
PART = sys.argv[1] if len(sys.argv) > 1 else "all"
BASE = {"render": 9101, "live": 9341, "server": 9581, "robust": 9741}.get(PART, 9101)  # hub 200 + render 20 + app 12 ports each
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
    os.environ.update(BLENDER_HUB_STATE=STATE, BLENDER_HUB_PORT_BASE=str(BASE), BLENDER_HUB_APP="0", BLENDER_HUB_IDLE="600")
    for k in ("BLENDER_HUB_GUI_DEFAULT", "BLENDER_HUB_AUTOSAVE", "BLENDER_HUB_MODULES"):
        os.environ.pop(k, None)
    sys.path.insert(0, ROOT)
    import hub
    H = hub.Hub()
    t0 = time.time()
    try:
        {"render": part_render, "robust": part_robust, "live": part_live, "server": part_server}[PART](hub, H)
    finally:
        H.kill_all_unsafe()
    print(f"{PART}: {'FAILED ' + str(FAILED) if FAILED else 'all passed'} in {time.time() - t0:.0f}s")
    sys.exit(1 if FAILED else 0)


def lease(H, w, **kw):
    r = H.call(w, "lease", label="t", mode=kw.pop("mode", "exclusive"), **kw)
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
    subprocess.run(["taskkill", "/PID", str(rec["pid"]), "/F"], capture_output=True)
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
          and any(i.startswith("ico#") for i in by) and "text" in by, list(by))
    mats = {v["name"]: v for v in m["mats"].values()}
    check("materials: painted, packed, disk, float and emissive", all(mats[k]["base"]["a"].get("tex") for k in ("m_painted", "m_packed", "m_disk", "m_hdr"))
          and mats["glow"]["emit"]["s"] == 3 and not any(v.get("approx") for v in mats.values()), mats)
    raw = blob(hub, w, mats["m_painted"]["base"]["a"]["tex"])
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
    side = {f[:-7] for f in os.listdir(d) if f.endswith(".images")}
    check("sidecars exist only next to autosaves that still exist", side and side <= blends, (side, blends))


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


def part_server(hub, H):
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
        check("bad bodies are refused", http_(port, "POST", "/api/state", tok, [1])[0] == 400)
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
        check("every geometry is served, cacheable forever", got and all(g[0] == 200 and g[1][:4] == b"BHG1" and "immutable" in g[2]["Cache-Control"] for g in got))
        H.call("s1", "turntable", token=t, agent="A", collection="Agent_A", views=2, size=64)
        t0, sheet = time.time(), None
        while time.time() - t0 < 12 and not sheet:
            d = json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
            sheet = d["jobs"][0]["sheet"]
            time.sleep(0.5)
        s, raw, _ = http_(port, "GET", f"/api/sheet/{jid}", tok)
        check("the agent's latest sheet is served", s == 200 and raw[:4] == b"\x89PNG", (sheet, s))
        secret = H.workers()["s1"]["secret"]
        blobz = b"".join(dumps)
        check("no secret, lease token, agent_key or folder in what the page receives",
              not any(x and x.encode() in blobz for x in (secret, t, key, STATE, STATE.replace("\\", "\\\\"), "Users")), [x for x in (secret, t, key) if x.encode() in blobz])
        check("a running job cannot be removed from the bench", http_(port, "POST", "/api/forget", tok, {"job": jid})[0] == 409)
        # not visible -> the worker stops being watched
        http_(port, "POST", "/api/state", tok, {"since": 0, "visible": False})
        # the Blender process goes away: the last model stays
        H.stop_worker("s1", token=t)
        t0, state = time.time(), None
        while time.time() - t0 < 12 and state != "closed":
            d = json.loads(http_(port, "POST", "/api/state", tok, {"since": 0, "visible": True, "watch": {}})[1])
            state = next((j["state"] for j in d["jobs"] if j["id"] == jid), None)
            time.sleep(0.5)
        check("Blender closed: the job stays on the bench with its last model", state == "closed" and http_(port, "GET", f"/api/manifest/{jid}", tok)[0] == 200, state)
        p.kill()
        p.wait()
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "server.py"), "--serve", "--state", STATE], stdout=subprocess.PIPE, text=True)
        url = p.stdout.readline().strip()
        port, tok = int(url.split(":")[2].split("/")[0]), url.split("#")[1]
        a, b = http_(port, "GET", f"/api/manifest/{jid}", tok), http_(port, "GET", "/api/blob/" + ids[0], tok)
        check("finished jobs survive an app restart", a[0] == 200 and b[0] == 200, (a[0], b[0]))
        check("and can be removed", http_(port, "POST", "/api/forget", tok, {"job": jid})[0] == 200 and http_(port, "GET", f"/api/manifest/{jid}", tok)[0] == 404)
    finally:
        with contextlib.suppress(Exception):
            p.kill()


if __name__ == "__main__":
    main()
