"""What a Mac really does, before the code depends on it. Run by .github/workflows/mac.yml; each result is an annotation."""
import http.server, json, os, plistlib, shutil, subprocess, sys, tempfile, threading, time, traceback
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import hub_system as S

BLENDER, OUT = os.environ.get("BLENDER_EXE", ""), {}


def sh(*a, t=120, **k):
    r = subprocess.run(a, capture_output=True, text=True, errors="replace", timeout=t, **k)
    return (r.stdout + r.stderr).strip()


def probe(f):
    t0 = time.time()
    try:
        r = f()
    except BaseException:
        r = "FAILED " + traceback.format_exc()[-900:]
    text = f"{r} [{time.time() - t0:.1f}s]"
    print(f"::notice title={f.__name__}::" + text[:3800].replace("%", "%25").replace("\r", "").replace("\n", "%0A"), flush=True)


def system():
    me, mem = S.identity(os.getpid()), S.memory()
    p = subprocess.Popen(["/bin/sleep", "0"]); time.sleep(.5)
    zombie = S.identity(p.pid); p.wait()
    q = subprocess.Popen(["/bin/sleep", "30"], **S.detached()); S.collect(q); a = S.identity(q.pid); S.kill(q.pid); time.sleep(.3)
    f, g = open("/tmp/l", "a+"), open("/tmp/l", "a+"); S.lock(f)
    try:
        S.lock(g); both = True
    except OSError:
        both = False
    S.unlock(f); S.lock(g)
    return dict(me=me, mem=mem, zombie=zombie, sleep=a, killed=S.identity(q.pid) is None and q.poll(), two_locks=both, own=S.own_memory(), line=S.command_line(os.getpid()),
                gpu=sh("system_profiler", "SPDisplaysDataType")[:500], os=sh("sw_vers"), front=sh("lsappinfo", "front"))


INSIDE = r'''
import sys, time, os, json, ctypes, threading; sys.path.insert(0, ROOT)
import bpy, hub_system as S, numpy as np
R = {"version": bpy.app.version_string, "python": sys.version, "own": S.own_memory(), "front": S.in_front()}
try: S.stay_awake(); R["awake"] = "ok"
except Exception as e: R["awake"] = repr(e)
def tryit(k, f):
    t = time.time()
    try: R[k] = f()
    except BaseException as e: R[k] = "FAILED " + repr(e)[:300]
    R[k + "_s"] = round(time.time() - t, 2)
def picture(engine):
    s = bpy.context.scene; s.render.engine = engine; s.render.resolution_x = s.render.resolution_y = 128; s.render.filepath = "/tmp/probe_%s.png" % engine
    bpy.ops.render.render(write_still=True); i = bpy.data.images.load(s.render.filepath); a = np.array(i.pixels[:]).reshape(-1, 4)
    return [i.size[:], [round(float(x), 3) for x in a.mean(0)], round(float(a[:, :3].std()), 4)]
def gpuinfo():
    import gpu
    return [gpu.platform.backend_type_get(), gpu.platform.renderer_get(), gpu.platform.version_get()]
def stop():
    ok = []
    def later():
        time.sleep(.3); ctypes.pythonapi.PyThreadState_SetAsyncExc.argtypes = [ctypes.c_ulong, ctypes.py_object]; ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(me), ctypes.py_object(KeyError))
    me = threading.get_ident(); threading.Thread(target=later).start()
    try:
        t = time.time()
        while time.time() - t < 3: pass
    except KeyError: ok = "stopped"
    return ok
def web():
    import urllib.request
    return urllib.request.urlopen("https://api.polyhaven.com/types", timeout=20).status
def files():
    bpy.ops.export_scene.fbx(filepath="/tmp/p.fbx"); bpy.ops.export_scene.gltf(filepath="/tmp/p.glb"); return [os.path.getsize(x) for x in ("/tmp/p.fbx", "/tmp/p.glb")]
tryit("gpu", gpuinfo); tryit("workbench", lambda: picture("BLENDER_WORKBENCH")); tryit("eevee", lambda: picture("BLENDER_EEVEE" if "BLENDER_EEVEE" in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items] else "BLENDER_EEVEE_NEXT"))
tryit("cycles", lambda: (setattr(bpy.context.scene.cycles, "samples", 4), picture("CYCLES"))[1])
tryit("stop", stop); tryit("web", web); tryit("files", files); R["own_after"] = S.own_memory()
print("PROBE" + json.dumps(R, default=str), flush=True)
'''


def blender_background():
    f = "/tmp/inside.py"; open(f, "w").write(f"ROOT = {ROOT!r}\n" + INSIDE)
    r = sh(BLENDER, "-b", "--factory-startup", "--python", f, t=600)
    return next((x[5:] for x in r.splitlines() if x.startswith("PROBE")), "") or "NO RESULT " + r[-2500:]


WINDOW = r'''
import bpy, sys, time, json; sys.path.insert(0, ROOT)
import hub_system as S
n = [0]
def go():
    n[0] += 1
    if n[0] < 4: return .5
    R = {"front": S.in_front(), "own": S.own_memory()}
    try:
        w = bpy.context.window_manager.windows[0]
        with bpy.context.temp_override(window=w): bpy.ops.screen.screenshot(filepath="/tmp/window.png")
        i = bpy.data.images.load("/tmp/window.png"); R["shot"] = [i.size[:], [w.width, w.height], round(sum(i.pixels[:4000]) / 4000, 3)]
    except Exception as e: R["shot"] = repr(e)
    print("PROBE" + json.dumps(R), flush=True)
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]): bpy.ops.wm.quit_blender()
bpy.app.timers.register(go)
'''


def blender_window():
    f = "/tmp/window.py"; open(f, "w").write(f"ROOT = {ROOT!r}\n" + WINDOW)
    r = sh(BLENDER, "--factory-startup", "--python", f, t=120)
    return next((x[5:] for x in r.splitlines() if x.startswith("PROBE")), "") or "NO RESULT " + r[-2500:]


def native_app():
    seen, bye = [], []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            b = b"""<title>x</title><body style="background:#a33"><script>const c=document.createElement('canvas').getContext('webgl2');
            const say=()=>fetch('/api/say',{method:'POST',body:JSON.stringify({gl:c&&c.getParameter(c.VERSION),aniso:!!(c&&c.getExtension('EXT_texture_filter_anisotropic')),focus:document.hasFocus(),vis:document.visibilityState,w:innerWidth,lock:!!document.body.requestPointerLock,lang:navigator.language,ua:navigator.userAgent,hash:location.hash})});say();setInterval(say,1500)</script>"""
            self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(b)

        def do_POST(self):
            d = self.rfile.read(int(self.headers.get("Content-Length") or 0)); (bye if self.path == "/api/bye" else seen).append(d.decode()); self.send_response(204); self.end_headers()

        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = os.path.expanduser("~/Applications"); os.makedirs(home, exist_ok=True)
    app = home + "/Blender Hub.app"; shutil.rmtree(app, ignore_errors=True)
    R = {"compile": sh("/usr/bin/osacompile", "-l", "JavaScript", "-s", "-o", app, ROOT + "/app/launcher/BlenderHub.js")}
    json.dump({"url": f"http://127.0.0.1:{srv.server_address[1]}/#key"}, open(app + "/Contents/Resources/launcher.json", "w"))
    p = app + "/Contents/Info.plist"; d = plistlib.load(open(p, "rb")); R["plist"] = {k: str(v)[:60] for k, v in d.items() if "Usage" not in k}
    d.update(CFBundleIdentifier="io.github.phreakzip.blenderhub", CFBundleName="Blender Hub", NSAppTransportSecurity={"NSAllowsLocalNetworking": True}, CFBundleAllowMixedLocalizations=True)
    plistlib.dump(d, open(p, "wb")); R["sign"] = sh("/usr/bin/codesign", "--force", "-s", "-", app); R["resources"] = os.listdir(app + "/Contents/Resources")
    sh("open", "-a", "TextEdit"); time.sleep(4)
    front = lambda: sh("sh", "-c", "lsappinfo info -only name `lsappinfo front`")
    procs = lambda: sh("pgrep", "-fl", "Blender Hub.app")
    R["before"] = front(); R["open"] = sh("open", "-g", app); time.sleep(9); R["after_quiet"] = front(); R["quiet_page"] = seen[-1:]; R["procs"] = procs()
    sh("open", app); time.sleep(4); R["after_open"] = front(); R["page"] = seen[-1:]; R["procs2"] = procs()
    sh("screencapture", "-x", "/tmp/screen.png"); R["screen"] = os.path.exists("/tmp/screen.png") and os.path.getsize("/tmp/screen.png")
    R["xattr"] = sh("xattr", "-r", app)[:200]; R["spctl"] = sh("spctl", "-a", "-vv", app)[:300]
    pid = procs().split(" ")[0]
    if pid.isdigit():
        os.kill(int(pid), 15); time.sleep(2)
    R["after_term"] = procs(); R["bye"] = bye; R["log"] = sh("sh", "-c", "log show --last 1m --predicate 'process == \"applet\"' --style compact | grep -i error | tail -5", t=60)[-600:]
    return json.dumps(R)


if __name__ == "__main__":
    for f in (system, blender_background, blender_window, native_app):
        if not sys.argv[1:] or f.__name__ in sys.argv[1:]:
            probe(f)
