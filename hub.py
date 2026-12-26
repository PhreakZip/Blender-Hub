"""Blender Hub: library + MCP server (stdio) for multiple Blender workers.

    python hub.py      -> MCP server on stdio (one process can serve the whole app)

Identity: there is NO per-process session. The agent is identified by the token that
hub_acquire / hub_lease returns; it goes into every tool call. That way several conversations
in the same MCP process (the Claude Desktop case) stay separate, and a server restart
locks nobody out: the token lives in the worker.

Registry: %LOCALAPPDATA%/blender-hub/registry.json (or BLENDER_HUB_STATE), guarded by an
msvcrt lock (Windows releases the lock by itself if the process dies).
"""
import os
import re
import sys
import json
import time
import base64
import glob
import hashlib
import random
import shutil
import socket
import secrets
import tempfile
import subprocess
import threading
import zlib
import contextlib

from history import is_generic as _is_generic, title_of as _title_of, related as _related, shorter_name as _shorter_name, work_name as _work_name, other_reading as _other_reading
from identity import words as _words

VERSION = "0.17.0"
# the hub runs without a console (pythonw.exe): console children like taskkill would each flash a window
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "worker.py")
sys.path.insert(0, HERE)
from blender_paths import find_blender  # noqa: E402

BLENDER = os.environ.get("BLENDER_EXE") or find_blender() or "blender"
STATE_DIR = os.environ.get("BLENDER_HUB_STATE") or os.path.join(os.environ.get("LOCALAPPDATA", HERE), "blender-hub")
REGISTRY = os.path.join(STATE_DIR, "registry.json")
PORT_BASE = int(os.environ.get("BLENDER_HUB_PORT_BASE", "9881"))
PORT_MAX = PORT_BASE + 200
ADDON_PORT = 9876  # the user's windowed Blender (official addon): never use it
IDLE_S = os.environ.get("BLENDER_HUB_IDLE", "7200")  # an idle background worker costs ~230 MB and no CPU
AUTOSAVE_S = os.environ.get("BLENDER_HUB_AUTOSAVE", "5")  # s after a change (never more than ~20% of the time)
# The user always sees the work. With the Blender Hub app installed, MCP tools work in background Blenders and every model
# is in the app (app/server.py); without it (it is optional) each session opens a Blender window (~2.4 GB of RAM + 1.2 GB
# of VRAM each). BLENDER_HUB_GUI_DEFAULT decides for both cases: 1 = always windows, 0 = always the background.
GUI_DEFAULT = os.environ.get("BLENDER_HUB_GUI_DEFAULT", "").strip().lower()


# a window nobody works in or looks at saves and closes too: it costs ten times more than a background worker. 0 = never
WINDOW_IDLE_S = os.environ.get("BLENDER_HUB_WINDOW_IDLE", "3600")
def _memory():
    """(total, free) RAM in MB."""
    import ctypes
    from ctypes import wintypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return round(m.ullTotalPhys / 1048576), round(m.ullAvailPhys / 1048576)


def free_mb():
    return _memory()[1]


def _video_mb():
    """Memory of the largest graphics card, from its driver's registry entry; 0 = unknown."""
    best = 0
    with contextlib.suppress(ImportError, OSError):
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}") as cards:
            for i in range(winreg.QueryInfoKey(cards)[0]):
                with contextlib.suppress(OSError, TypeError, ValueError):
                    with winreg.OpenKey(cards, winreg.EnumKey(cards, i)) as card:
                        best = max(best, int(winreg.QueryValueEx(card, "HardwareInformation.qwMemorySize")[0]) >> 20)
    return best


WORKER_MB, WINDOW_MB, WINDOW_VIDEO_MB = 700, 2400, 1290  # a background job with a model in it; a window after hours of work (measured)
WINDOW_START_MB = 1100  # what a window needs to open and begin


def capacity(total_mb, threads, video_mb):
    """How many Blenders this computer takes with room to spare for everything else: (jobs, windows among them, RAM that
    must stay free). A quarter of the RAM (4 GB at least), two processor threads and a fifth of the video memory are not ours."""
    ours = total_mb - max(4096, total_mb // 4)
    jobs = max(2, min(ours // WORKER_MB, threads - 2, 64))
    windows = ours // WINDOW_MB
    if video_mb >= 3072:  # less: a card that borrows its memory from the RAM
        windows = min(windows, int(video_mb * 0.8) // WINDOW_VIDEO_MB)
    return jobs, max(1, min(windows, jobs)), max(1500, total_mb // 10)


_CAP = capacity(_memory()[0], os.cpu_count() or 4, _video_mb())  # each variable replaces its own number
MAX_WORKERS = int(os.environ.get("BLENDER_HUB_MAX_WORKERS") or _CAP[0])
MAX_WINDOWS = int(os.environ.get("BLENDER_HUB_MAX_WINDOWS") or _CAP[1])
MIN_FREE_MB = int(os.environ.get("BLENDER_HUB_MIN_FREE_MB") or _CAP[2])


def _no_room(gui=False):
    """Why another Blender does not fit right now, or None."""
    free, need = free_mb(), WINDOW_START_MB if gui else 300
    if free - need < MIN_FREE_MB:
        return (f"the computer is full: {free} MB of RAM free, {'a window' if gui else 'a Blender'} takes ~{need} MB and {MIN_FREE_MB} MB stay "
                "free for other programs. " + ("Pass gui=false: a Blender without a window fits" if gui and free - 300 >= MIN_FREE_MB else
                                               "Close finished work (hub_release done=true) or wait"))
    return None


def _is_full(e):
    return isinstance(e, MemoryError) or "worker limit of" in str(e)


_FALSE = ("0", "false", "no", "off", "")


def _parse_bool(v):
    if isinstance(v, str):  # some clients send booleans as strings: "false" must stay false
        return v.strip().lower() not in _FALSE
    return bool(v)


def app_installed():
    """Did the installer build the app here? Asked each time: it can be added or removed while the hub runs."""
    app = os.path.join(HERE, "app")
    return os.path.isfile(APP_SERVER) and (os.path.isfile(os.path.join(app, "BlenderHub.exe"))
                                           or bool(_read_json(os.path.join(app, "launcher.json"), {}).get("app")))


def gui_default():
    return GUI_DEFAULT not in _FALSE if GUI_DEFAULT else not app_installed()


def _as_opened(st, blend, named=False, where=None):
    """Is this file still the one this worker opened or saved? One that somebody wrote since then is not what is open there.
    named: the label is the one of that work too, so what was built anew after the save and is not saved yet counts as well."""
    with contextlib.suppress(OSError):
        path = os.path.abspath(blend)
        have = (st.get(where) or {}) if where else {**(st.get("saved") or {}), **((st.get("vouched") or {}) if named else {})}
        return abs(os.path.getmtime(path) - have.get(os.path.normcase(path), 0)) < 0.01
    return False


def _is_review(label):
    """A session that looks at a model, not one that makes it."""
    return bool(re.search(r"(?i)(?<![^\W_])(?:re-?)?(?:review|reviewer|reviewing|revis[a\u00e3]o|revisor|revisando|qa|check|checking|inspect\w*|confer\w*)(?![^\W_])", str(label)))


def _parts(name):
    """The words of a name without those that tell a step of the work on it."""
    return _words(name) - set("anim anims animation animations texture textures material materials rig rigging color colors colour colours".split())


def _stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def _autosave_of(blend):
    """The folder in autosave/ whose newest autosave this file is, or None."""
    if blend:
        d, f = os.path.split(os.path.abspath(blend))
        if os.path.normcase(os.path.dirname(d)) == os.path.normcase(os.path.join(os.path.abspath(STATE_DIR), "autosave")) and (_blends(d) or [None])[-1] == f:
            return os.path.basename(d)
    return None


def _autosave_folder(path):
    return os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.join(os.path.abspath(STATE_DIR), "autosave")) + os.sep)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _no_holds(lease):
    return {k: v for k, v in lease.items() if k != "holds"}  # "continues" says it


def _gui_arg(args):
    """gui from the tool call; when omitted: BLENDER_HUB_GUI_DEFAULT, else a window only if there is no app to watch in."""
    v = args.get("gui")
    return gui_default() if v is None else _parse_bool(v)


def _meta_path(folder):
    return os.path.join(folder, "meta.json")


def _read_meta(folder):
    try:
        with open(_meta_path(folder), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _meta_gui(folder, default):
    """The mode a worker had. Before 0.15 every session got a window without asking for one: that says nothing."""
    m = _read_meta(folder)
    return m.get("gui", default) if (m.get("v") or 0) >= 15 else default


def _write_meta(name, **data):
    """Saved next to the autosaves (and moved with them into archives): restart/restore keep the window mode."""
    folder = os.path.join(STATE_DIR, "autosave", name)
    with contextlib.suppress(OSError):
        os.makedirs(folder, exist_ok=True)
        cur = _read_meta(folder)
        cur.update(data)
        tmp = _meta_path(folder) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f)
        os.replace(tmp, _meta_path(folder))


NAME_RE = re.compile(r"[A-Za-z0-9_\-]{1,32}")


# ---------------------------------------------------------------- Windows: lock and processes
@contextlib.contextmanager
def _locked(timeout=30):
    import msvcrt
    os.makedirs(STATE_DIR, exist_ok=True)
    f = open(REGISTRY + ".lock", "a+")
    t0 = time.time()
    while True:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if time.time() - t0 > timeout:
                f.close()
                raise TimeoutError("registry locked")
            time.sleep(0.02)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        f.close()


def _read_json(path, empty):
    # Python opens without FILE_SHARE_DELETE: a read at the instant of os.replace raises PermissionError on Windows
    last = None
    for i in range(50):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return empty
        except (PermissionError, json.JSONDecodeError) as e:
            last = e
            time.sleep(0.01 * (i + 1))
    if isinstance(last, json.JSONDecodeError):  # truly corrupted: keep it aside and start empty
        with contextlib.suppress(OSError):
            os.replace(path, path + f".{int(time.time())}.bad")
        return empty
    raise TimeoutError(f"unreadable: {path}")


def _write_json(path, data):
    tmp = path + f".{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    for i in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # a reader has the file open: try again
            time.sleep(0.01 * (i + 1))
    raise TimeoutError(f"could not write {path}")


def _read_reg():
    return _read_json(REGISTRY, {})


def _write_reg(reg):
    _write_json(REGISTRY, reg)


RECYCLED = os.path.join(STATE_DIR, "recycled.json")


def _read_recycled():
    return _read_json(RECYCLED, [])


def _moving():
    """Held while the work of a closed Blender goes to its archive, is looked for, or is about to be opened again: nobody finds half of it."""
    return _file_lock(os.path.join(STATE_DIR, "opening", "moving.lock"), 60)


def _add_recycled(rec):
    with _locked():
        _write_json(RECYCLED, (_read_recycled() + [rec])[-200:])


def _write_recycled_update(rec):
    with _locked():
        recs = [rec if os.path.normcase(r["archived"]) == os.path.normcase(rec["archived"]) else r for r in _read_recycled()]
        _write_json(RECYCLED, recs)


def _retry(fn, tries=20):
    last = None
    for i in range(tries):
        try:
            return fn()
        except OSError as e:
            last = e
            time.sleep(0.05 * (i + 1))
    raise last


def _blends(d):
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(d, "*.blend")))


def _pictures(d):
    """Images only the worker had in memory, saved with the autosaves (worker.py: _save_images)."""
    return sorted(os.path.relpath(p, d) for p in glob.glob(os.path.join(d, "*.images.json")) + glob.glob(os.path.join(d, "images", "*.npy")))


def _archive_worker_files(name, arch):
    """Move autosave/<name> and keys/<name>.json into `arch` WITHOUT losing anything.

    1) rename with retries; 2) if Windows refuses (open handle: Defender, indexer, Explorer),
    copy, verify that every .blend arrived, and only then try to delete the source (if that fails,
    the copy is already safe). A real failure raises OSError: the caller does NOT recycle the worker.
    """
    src = os.path.join(STATE_DIR, "autosave", name)
    want = _blends(src) if os.path.isdir(src) else []
    if os.path.isdir(src):
        try:
            _retry(lambda: os.replace(src, arch), tries=10)
        except OSError:
            if os.path.exists(arch):
                shutil.rmtree(arch, ignore_errors=True)
            shutil.copytree(src, arch)
            if _blends(arch) != want:
                shutil.rmtree(arch, ignore_errors=True)
                raise OSError(f"autosave copy of {name} incomplete")
            if _pictures(arch) != _pictures(src):
                shutil.rmtree(arch, ignore_errors=True)
                raise OSError(f"autosave copy of {name} incomplete (painted images)")
            for f in want + _pictures(src):  # source: delete what we can; the replacement must not rotate over the old work
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(src, f))
    os.makedirs(arch, exist_ok=True)
    if want and _blends(arch) != want:
        raise OSError(f"archive of {name} is missing .blend files")
    ksrc = os.path.join(STATE_DIR, "keys", f"{name}.json")
    kdst = os.path.join(arch, "keys.json")
    if os.path.exists(ksrc):
        try:
            _retry(lambda: os.replace(ksrc, kdst), tries=10)
        except OSError:
            shutil.copyfile(ksrc, kdst)  # the replacement's start_worker deletes the source later
    return {"blends": want, "keys": os.path.exists(kdst)}


def _proc_identity(pid):
    """(executable path, creation time) of the PID, or None if it does not exist."""
    if not pid:
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000 | 0x00100000, False, int(pid))  # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        if code.value != 259:  # STILL_ACTIVE
            return None
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        ft = [wintypes.FILETIME() for _ in range(4)]
        k32.GetProcessTimes(h, *[ctypes.byref(x) for x in ft])
        created = (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
        return buf.value, created
    finally:
        k32.CloseHandle(h)


def _is_our_worker(w):
    ident = _proc_identity(w.get("pid"))
    if not ident:
        return False
    exe, created = ident
    return os.path.basename(exe).lower() == "blender.exe" and (not w.get("created") or w["created"] == created)


def _port_free(port):
    # bind, not connect: on Windows a refused connect to localhost takes ~2 s
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


# ---------------------------------------------------------------- connection
class Conn:
    def __init__(self, port, timeout=1900):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.f = self.sock.makefile("rwb")
        self.lock = threading.Lock()
        self.n = 0

    def call(self, req):
        with self.lock:
            self.n += 1
            req = dict(req, id=self.n)
            self.f.write((json.dumps(req) + "\n").encode("utf-8"))
            self.f.flush()
            line = self.f.readline()
            if not line:
                raise ConnectionError("worker closed the connection")
            return json.loads(line)

    def close(self):
        with contextlib.suppress(Exception):
            self.sock.close()


# ---------------------------------------------------------------- shared render worker
# Its own file and ports: the pool (registry, limits, acquire, recycling, hub_list_workers) never sees it.
RENDER_FILE = os.path.join(STATE_DIR, "render.json")
RENDER_IDLE_S = os.environ.get("BLENDER_HUB_RENDER_IDLE", "180")  # it holds ~2 GB while warm, so it leaves soon
SHARED_RENDER = os.environ.get("BLENDER_HUB_SHARED_RENDER", "1").strip().lower() not in _FALSE


@contextlib.contextmanager
def _file_lock(path, timeout=60):
    import msvcrt
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a+")
    t0 = time.time()
    while True:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if time.time() - t0 > timeout:
                f.close()
                raise TimeoutError(f"locked: {path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        f.close()


def _render_alive(rec):
    if not rec or not _is_our_worker(rec):
        return False
    try:
        c = Conn(rec["port"], timeout=3)
        try:
            r = c.call({"cmd": "ping", "secret": rec["secret"]})
        finally:
            c.close()
        return bool(r.get("ok") and r["result"].get("name") == "_render")
    except (OSError, ValueError):
        return False


RENDER_POLL_S = 10
RENDER_WAIT_S = 2300  # queue + render; the worker keeps the lease alive for 2400 s


def _render_job(rec, job):
    """Runs a job in the render worker. It may first wait behind other sessions' sheets: only a sheet that is past its
    own time limit gets the worker killed, never one that is merely waiting."""
    box = {}
    c = Conn(rec["port"], timeout=RENDER_WAIT_S + 60)

    def go():
        try:
            box["r"] = c.call({"cmd": "render_job", "secret": rec["secret"], "job": job})
        except Exception as e:
            box["e"] = e
    th = threading.Thread(target=go, daemon=True)
    th.start()
    t0 = time.time()
    try:
        while True:
            th.join(RENDER_POLL_S)
            if not th.is_alive():
                break
            with contextlib.suppress(OSError, ValueError, KeyError):
                q = Conn(rec["port"], timeout=5)
                try:
                    st = q.call({"cmd": "status", "secret": rec["secret"]})["result"]
                    if (st.get("busy_overdue_s") or -1) > 30:
                        _kill_render(rec)
                    elif time.time() - t0 > RENDER_WAIT_S:
                        q.call({"cmd": "render_cancel", "secret": rec["secret"], "job": job["id"]})
                finally:
                    q.close()
            if time.time() - t0 > RENDER_WAIT_S:
                raise TimeoutError("the render worker is too busy")
    finally:
        if not th.is_alive():
            c.close()
    if "e" in box:
        raise box["e"] if isinstance(box["e"], (OSError, ValueError)) else ConnectionError(str(box["e"]))
    return box["r"]


def _kill_render(rec):
    if rec and _is_our_worker(rec):
        subprocess.run(["taskkill", "/PID", str(rec["pid"]), "/F"], capture_output=True, creationflags=NO_WINDOW)


def ensure_render():
    """The one Blender that renders the pictures of every background worker; boots it when needed."""
    rec = _read_json(RENDER_FILE, {})
    if _render_alive(rec):
        return rec
    with _file_lock(RENDER_FILE + ".lock"):
        rec = _read_json(RENDER_FILE, {})
        if _render_alive(rec):  # another process started it while we waited
            return rec
        _kill_render(rec)
        jobs = os.path.join(STATE_DIR, "jobs")  # left behind by a crash
        for d in glob.glob(os.path.join(jobs, "*")):
            with contextlib.suppress(OSError):
                if time.time() - os.path.getmtime(d) > 3600:
                    shutil.rmtree(d, ignore_errors=True)
        for port in range(PORT_MAX + 1, PORT_MAX + 21):
            if not _port_free(port):
                continue
            secret = secrets.token_hex(16)
            log_path = os.path.join(STATE_DIR, "_render.log")
            with open(log_path, "w", encoding="utf-8", errors="replace") as log:
                p = subprocess.Popen([BLENDER, "-b", "--factory-startup", "--python", WORKER, "--", "--port", str(port),
                                      "--name", "_render", "--secret", secret, "--role", "render", "--autosave", "0",
                                      "--idle", RENDER_IDLE_S, "--state", STATE_DIR],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            ident = _proc_identity(p.pid)
            rec = {"port": port, "secret": secret, "pid": p.pid, "created": ident[1] if ident else None}
            t0 = time.time()
            while time.time() - t0 < 60 and p.poll() is None:
                if _render_alive(rec):
                    _write_json(RENDER_FILE, rec)
                    return rec
                time.sleep(0.1)
            if p.poll() is None:
                p.kill()
        raise RuntimeError("the render worker did not start")


# ---------------------------------------------------------------- the Blender Hub app (viewer)
APP_SERVER = os.path.join(HERE, "app", "server.py")
APP_AUTO = os.environ.get("BLENDER_HUB_APP", "1").strip().lower() not in _FALSE


def _tell_launcher():
    """BlenderHub.exe is started by the user, outside the MCP client. A client installed from the Microsoft Store gives
    its children a private %LOCALAPPDATA%: only the hub knows where its state really is, so it leaves the path there."""
    path = os.path.join(HERE, "app", "launcher.json")
    cur = _read_json(path, {})
    real = os.path.dirname(os.path.realpath(REGISTRY))  # a file: a folder alone may resolve to the public path
    if os.path.normcase(real).startswith(os.path.normcase(os.path.realpath(tempfile.gettempdir()))):
        return  # tests and the installer's smoke test: not the user's hub
    if not os.path.isfile(cur.get("python") or ""):  # not there, or a Python that was removed or updated: BlenderHub.exe could not start
        w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        cur.update(python=w if os.path.isfile(w) else sys.executable, state=None)
    if os.path.isfile(REGISTRY) and os.path.isfile(APP_SERVER) and cur.get("state") != real:
        _write_json(path, {**cur, "state": real})


def open_app():
    """Opens the viewer when an agent starts working. Silent and best effort: the work never
    depends on it. The app itself decides whether to show up (already open, or closed by the user recently)."""
    if not APP_AUTO or not app_installed():
        return

    def go():
        with contextlib.suppress(Exception):
            w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            cmd = [w if os.path.isfile(w) else sys.executable, APP_SERVER, "--auto", "--state", STATE_DIR]
            breakaway = 0x01000000  # not tied to the MCP client's process job, when the job allows it
            for flags in (NO_WINDOW | breakaway, NO_WINDOW):
                try:
                    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=flags, close_fds=True)
                    return
                except OSError:
                    continue
    threading.Thread(target=go, daemon=True).start()


class _TakenMeanwhile(Exception):
    """Another session took the free place between the look and the lease."""


class _State:
    """Work in a Blender, open or closed, as hub_acquire compares it."""

    def __init__(self, name, st, same, at, open=False, busy=False, archive=None):
        self.name, self.st, self.same, self.at, self.open, self.busy, self.archive, self.label = name, st, same, at, open, busy, archive, ""
        self.mid = st.get("model_id")
        self.when, self.worked, self.did = [*(st.get("changed") or (0, False)), None][:3]
        self.did = self.when if self.did is None else self.did  # without a save that changed nothing
        self.when, self.base, self.exported = self.when or at, st.get("base"), st.get("exported") or {}
        # what a reviewer brought into an empty Blender to look at (the exported .fbx): never saved, and nobody else worked there
        self.look = not self.base and not st.get("saved") and bool(st.get("labels")) and all(map(_is_review, st["labels"]))
        # how new it is; then: not cleared away, made there (not only opened), open, used last
        self.rank = (self.when, not (st.get("emptied") or st.get("used")), bool(self.worked), open, at)

    def beside(self, others):
        """A copy that somebody opened from a file, and that is still what the file has (something moved, a camera added), must not win over the
        work of whoever went on since it was opened. When nobody did, it is the newest there is."""
        own = [o.when for o in others if o.worked and not o.look and (not o.base or o.base[2])] if self.look else []
        if own:
            self.rank = (min(own) - 1, *self.rank[1:])
        origin = [o.when - 0.001 for o in others if o.gave(self)]  # delivered with hub_export_collection: the Blender it came from has all that the file has, and perhaps more
        if self.base and self.base[2] < 2 and origin:
            self.rank = (min(origin), *self.rank[1:])
        elif self.base and self.base[2] < 2 and any(o.when > self.base[1] + 0.01 and o.at > self.base[3] for o in others if not o.base):
            self.rank = (self.base[1] + 0.005 * bool(self.worked), *self.rank[1:])

    def gave(self, other):
        """Was the file that the other one was opened from exported here? -> [when, with everything] or None"""
        x = other.base and self.exported.get(other.base[0])
        return x if x and abs(x[0] - other.base[1]) < 0.01 else None

    def lacks(self, other):
        """Does the other one have work that is not in this one? They went apart at the file that one of them was opened from.
        Not a copy where nothing of the model changed: a reviewer hid a part or added a camera."""
        return bool(other.worked) and (bool(other.base and other.base[2]) or bool(self.base) and not other.base and other.did > self.base[1] + 0.01)

    def in_it(self, other):
        """Was the other one opened from a file that was saved here, and nothing done here since that version?"""
        path, at = other.st.get("began") or (None, 0)  # and when that version was written
        return self.did <= at + 0.01 and any(os.path.normcase(p) == path for p in self.st.get("wrote") or {})

    def files(self):
        """What the files of this work are called; not the one it was only opened from."""
        return {_work_name(_stem(p)): _stem(p) for p in self.st.get("saved") or {} if not (self.base and self.base[0] == p)}

    def called(self):
        return [_title_of(x) for x in self.st.get("labels") or [] if x] + [x.replace("_", " ") for x in self.files().values()]

    def way(self):
        """How to open it when it was closed long ago: by its own file, while that has all of it."""
        for p, t in (self.st.get("wrote") or {}).items():
            k = os.path.normcase(p)
            if k in (self.st.get("saved") or {}) and (self.exported.get(k) or (0, True))[1] and t >= self.when - 0.01 and abs(_mtime(p) - t) < 0.01 and not _autosave_folder(p):
                return f"hub_acquire(blend={p!r})".replace("\\\\", "/")
        return self.how

    @property
    def how(self):
        return f"hub_restore_archive(archive={os.path.basename(self.archive)!r})" if self.archive else f"hub_restart_worker(name={self.name!r})"


class Hub:
    def __init__(self):
        self._conns = {}
        self._lock = threading.Lock()

    # ---- registry
    def workers(self, clean=False):
        reg = _read_reg()  # atomic write: read without the lock
        if clean:
            boot_grace = 180
            dead = [n for n, w in reg.items()
                    if (w.get("pid") and not _is_our_worker(w))
                    or (not w.get("pid") and time.time() - w.get("started", 0) > boot_grace)]  # orphan with pid 0
            if dead:
                with _locked():
                    reg = _read_reg()
                    for n in dead:
                        w = reg.get(n)
                        if w and ((w.get("pid") and not _is_our_worker(w))
                                  or (not w.get("pid") and time.time() - w.get("started", 0) > boot_grace)):
                            reg.pop(n)
                    _write_reg(reg)
        return reg

    def _w(self, name):
        w = self.workers().get(name)
        if not w:
            if _blends(os.path.join(STATE_DIR, "autosave", str(name))):
                raise KeyError(f"{name} is closed, its work is saved: hub_acquire with the same label, or hub_restart_worker(name={name!r})")
            if self._ended_empty(name):  # what is in the archives under this name is the work of others
                raise KeyError(f"the Blender of {name} ended before anything was saved: hub_acquire again")
            rec = next((r for r in reversed(_read_recycled()) if r["name"] == name), None)
            raise KeyError(f"{name} is closed, its work is saved: hub_acquire with the same label, or hub_restore_archive(archive={rec['archived']!r})" if rec
                           else f"worker does not exist: {name}")
        return w

    @staticmethod
    def _ended_empty(name):
        """The last Blender with this name left no autosave. Its folder is made when it starts, and moves away with its work."""
        d = os.path.join(STATE_DIR, "autosave", str(name))
        return os.path.exists(_meta_path(d)) and not _blends(d)

    def _gone(self, name, w):
        """No answer: when its Blender closed meanwhile, say so and how to go on, not what the socket says."""
        if w.get("pid") and not _is_our_worker(w):
            self.workers(clean=True)
            self._w(name)

    def status(self, name, timeout=3, w=None):
        """Answered on the worker's network thread: does not wait for long-running work. w: that very Blender, not another one that has its name now."""
        w = w or self._w(name)
        c = Conn(w["port"], timeout=timeout)
        try:
            r = c.call({"cmd": "status", "secret": w["secret"]})
        finally:
            c.close()
        return r.get("result") if r.get("ok") else {"error": r.get("error")}

    # ---- lifecycle
    def start_worker(self, name, blend=None, wait=90, limit=None, check_ram=False, keep_keys=False,
                     keys_from=None, recycled_from=None, gui=False):
        """gui=True: windowed Blender (the user watches live). The queue is served by a timer."""
        if not NAME_RE.fullmatch(name or ""):
            raise ValueError("worker name: letters, digits, _ and - (max 32)")
        blend = os.path.abspath(blend) if blend else None
        if check_ram and _no_room(gui):
            raise MemoryError(_no_room(gui) or "try again")
        if blend and not os.path.exists(blend):
            raise FileNotFoundError(blend)
        cur = self.workers(clean=True).get(name)
        if cur:
            try:
                st = self.status(name)
            except OSError:  # reserved by another process and still booting
                raise RuntimeError(f"{name} was just created by another process")
            if st.get("name") != name:
                raise RuntimeError(f"port of {name} answers as {st.get('name')}")
            if blend and os.path.normcase(st.get("file") or "") != os.path.normcase(blend):
                raise RuntimeError(f"{name} is already running with another file: {st.get('file')}")
            return dict(cur, reused=True)
        for attempt in range(5):
            with _moving(), _locked():
                reg = _read_reg()
                if name in reg or blend and not os.path.exists(blend):  # or its work went to an archive meanwhile
                    raise RuntimeError(f"{name} was just created by another process")
                if limit and len(reg) >= limit:  # inside the lock: two acquires cannot exceed the limit
                    raise RuntimeError(f"worker limit of {limit} reached; free one (hub_release/hub_stop_worker)")
                used = {w["port"] for w in reg.values()}
                port = PORT_BASE
                while port in used or port == ADDON_PORT or not _port_free(port):
                    port += 1
                    if port > PORT_MAX:
                        raise RuntimeError("no free port")
                secret = secrets.token_hex(16)
                log_path = os.path.join(STATE_DIR, f"{name}.log")
                keys_path = os.path.join(STATE_DIR, "keys", f"{name}.json")
                reg[name] = {"name": name, "port": port, "pid": 0, "secret": secret, "blend": blend,
                             "log": log_path, "started": time.time(), "gui": bool(gui)}
                if recycled_from:
                    reg[name]["recycled_from"] = recycled_from
                _write_reg(reg)  # name and port reserved; the rest happens outside the lock
            # Name reused (the previous one exited on idle, crashed, or this is a restore over it): what it left
            # in autosave/<name> and keys/<name>.json goes into an archive BEFORE booting, otherwise the autosave
            # rotation and the "fresh keys" step would delete the work. Restarting from its own autosave does not archive.
            own_dir = os.path.join(STATE_DIR, "autosave", name)
            from_own = bool(blend) and os.path.normcase(os.path.dirname(blend)) == os.path.normcase(own_dir)
            if not from_own and (_blends(own_dir) or (not keep_keys and os.path.exists(keys_path))):
                arch = os.path.join(STATE_DIR, "autosave", f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
                try:
                    with _moving():
                        _add_recycled({"name": name, "archived": arch, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "saved": _archive_worker_files(name, arch),
                                       "agents": [], "file": None, "idle_s": None,
                                       "reason": "name reused: the previous worker exited (idle or crash) or a restore over it"})
                except OSError as e:
                    with _locked():
                        reg = _read_reg()
                        if reg.get(name, {}).get("pid") == 0 and reg[name].get("secret") == secret:
                            reg.pop(name)
                            _write_reg(reg)
                    raise RuntimeError(f"pending archive for {name}: not starting with this name, to avoid losing work ({e})")
                with _locked():
                    reg = _read_reg()
                    if name in reg:
                        reg[name]["recycled_from"] = arch
                        _write_reg(reg)
                recycled_from = arch  # if the port fails and we retry, the mark goes along
            if not keep_keys and not from_own:  # new worker: old keys are not valid (already archived above)
                with contextlib.suppress(OSError):
                    os.remove(keys_path)
            if keys_from and os.path.exists(keys_from):
                os.makedirs(os.path.dirname(keys_path), exist_ok=True)
                shutil.copyfile(keys_from, keys_path)
            cmd = [BLENDER] + ([] if gui else ["-b"]) + ["--factory-startup"] + ([blend] if blend else []) + [
                "--python", WORKER, "--", "--port", str(port), "--name", name, "--secret", secret,
                "--idle", WINDOW_IDLE_S if gui else IDLE_S, "--autosave", AUTOSAVE_S, "--state", STATE_DIR, "--keys", keys_path,
                "--keep", "20"]
            with open(log_path, "w", encoding="utf-8", errors="replace") as log:
                # stdin=DEVNULL: Blender must not inherit (and steal) the MCP stdio
                # NO_WINDOW in both modes: blender.exe is a console program, and with the hub running as
                # pythonw.exe a window worker would otherwise get its own empty console (the Blender window is unaffected)
                p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=NO_WINDOW)
            ident = _proc_identity(p.pid)
            with _locked():
                reg = _read_reg()
                reg[name] = dict(reg.get(name, {}), pid=p.pid, created=ident[1] if ident else None)
                _write_reg(reg)
            t0 = time.time()
            while time.time() - t0 < wait:
                if p.poll() is not None:
                    break
                try:
                    c = Conn(port, timeout=5)
                    r = c.call({"cmd": "ping", "secret": secret})
                    c.close()
                    if r.get("ok") and r["result"].get("name") == name:
                        _write_meta(name, gui=bool(gui), v=15)
                        old = self._conns.pop(name, None)  # connection to the previous (dead) process
                        if old:
                            old.close()
                        return dict(reg[name], boot_s=round(time.time() - t0, 2))
                except (OSError, ConnectionError, ValueError):
                    pass
                time.sleep(0.1)
            code = p.poll()
            with _locked():
                reg = _read_reg()
                if reg.get(name, {}).get("secret") == secret:  # it may be another one already
                    reg.pop(name)
                    _write_reg(reg)
            if code == 3:  # BIND_FAIL (port reserved by Windows, etc.): try another
                continue
            if code is None:
                p.kill()
                raise TimeoutError(f"worker {name} did not answer in {wait}s; see {log_path}")
            hint = (" | a Blender WINDOW could not be opened here (no desktop session / OpenGL?): pass gui=false, "
                    "or set BLENDER_HUB_GUI_DEFAULT=0 in the MCP server env" if gui else "")
            raise RuntimeError(f"Blender exited (code {code}); see {log_path}{hint}")
        raise RuntimeError("5 ports failed to bind")

    def stop_worker(self, name, token=None, after=None, w=None):
        """Stops only if: the given token is the only live lease, or there is no lease at all.
        after: a token whose lease is over; refused when a later lease changed the scene. w: only that Blender. Returns where the work was saved."""
        w = w or self._w(name)
        if not _is_our_worker(w):
            self.workers(clean=True)
            return {"stopped": True, "note": "was already dead"}
        tok = token
        if not tok:  # no token: stop only if nobody holds a lease (take an exclusive one to prove it)
            r = self.call(name, "lease", mode="exclusive", label="stop", _w=w, **({"after": after} if after else {}))
            if not r.get("ok"):
                raise PermissionError(f"did not stop {name}: {r.get('error')}")
            tok = r["result"]["token"]
        asked = time.time()
        try:
            r = self.call(name, "quit", token=tok, _w=w)
        except (OSError, KeyError, ValueError):  # it saves, answers and leaves: now and then the answer is lost, or cut, on the way out
            t0 = time.time()
            while time.time() - t0 < 5 and _is_our_worker(w):
                time.sleep(0.1)
            d = os.path.join(STATE_DIR, "autosave", name)
            saved = max((os.path.join(d, x) for x in _blends(d)), key=os.path.getmtime, default=None)
            if _is_our_worker(w) or not saved or os.path.getmtime(saved) < asked:  # quit always writes a new file: without one it did not get that far
                raise
            r = {"ok": True, "result": {"saved": saved, "note": "it closed before its answer arrived, after saving"}}
        if not r.get("ok"):
            if not token:  # ours: whoever comes to save the work must get in
                with contextlib.suppress(Exception):
                    self.call(name, "release", token=tok, _w=w)
            raise PermissionError(f"did not stop {name}: {r.get('error')}")
        bye = r.get("result") or {}
        c = self._conns.pop(name, None)
        if c:
            c.close()
        t0 = time.time()
        while time.time() - t0 < 15 and _is_our_worker(w):
            time.sleep(0.1)
        if _is_our_worker(w):  # accepted the quit but did not exit: identity checked before killing
            subprocess.run(["taskkill", "/PID", str(w["pid"]), "/F"], capture_output=True, creationflags=NO_WINDOW)
        with _locked():
            reg = _read_reg()
            if reg.get(name, {}).get("pid") == w["pid"]:
                reg.pop(name)
            _write_reg(reg)
        out = {"stopped": True, "saved": bye.get("saved")}
        if bye.get("not_in"):  # the file the agent knows is older than the work
            what = os.path.basename(bye["not_in"])
            out["not_in"] = f"{what}{'' if '(exported without' in what else ' does not have the last changes'}; hub_acquire(blend=...) or the same label opens the saved work"
        out["notices"], out["note"] = bye.get("notices"), bye.get("note")
        return {k: v for k, v in out.items() if v}

    def kill_all_unsafe(self):
        """Benchmark only (its own registry): kills every worker in the registry."""
        for n, w in list(self.workers().items()):
            with contextlib.suppress(Exception):
                c = self._conns.pop(n, None)
                if c:
                    c.close()
            if _is_our_worker(w):
                subprocess.run(["taskkill", "/PID", str(w["pid"]), "/F"], capture_output=True, creationflags=NO_WINDOW)
        with _locked():
            _write_reg({})
        with contextlib.suppress(Exception):
            _kill_render(_read_json(RENDER_FILE, {}))
            _write_json(RENDER_FILE, {})

    def restart_worker(self, name, gui=None, default_gui=False, _from_kill=False, check_ram=True, last=None):
        """Dead worker (crash/idle/closed window): boots it again from its autosave. last: only while that one is its newest.

        gui=None keeps the mode it had (registry entry, else meta.json next to its autosaves, else default_gui).
        """
        w = self.workers().get(name)
        if w and _is_our_worker(w):
            raise RuntimeError(f"{name} is alive")
        files = sorted(glob.glob(os.path.join(STATE_DIR, "autosave", name, "*.blend")))
        auto = files[-1] if files else None
        if last and (not auto or os.path.basename(auto) != last):
            raise RuntimeError(f"{name} was just created by another process")
        prev = (w or {}).get("recycled_from")
        self.workers(clean=True)
        if not w and not auto and not self._ended_empty(name) and any(r["name"] == name for r in _read_recycled()):
            self._w(name)  # its work is in an archive: say which instead of opening an empty one
        if gui is None:
            gui = (w or {}).get("gui")
        if gui is None:
            gui = _meta_gui(os.path.join(STATE_DIR, "autosave", name), default_gui)
        if gui and not _from_kill:
            self.check_window_cap()
        return dict(self.start_worker(name, blend=auto, limit=MAX_WORKERS, check_ram=check_ram, keep_keys=bool(auto),
                                      recycled_from=prev, gui=bool(gui)),
                    from_autosave=auto, autosaves=len(files))

    def kill_worker(self, name, token=None, grace=None):
        """Hung worker (long C call, code that swallows the timeout): kill it and boot from autosave.

        Allowed if: the caller holds the only live lease, or the running job is past its OWN
        deadline (requested timeout) by more than `grace` s (default BLENDER_HUB_KILL_GRACE = 60).
        A legitimate exec with a long timeout is never killed before its deadline.
        """
        grace = float(os.environ.get("BLENDER_HUB_KILL_GRACE", "60") if grace is None else grace)
        w = self._w(name)
        st = self.status(name)
        sole = False
        if token:
            c = Conn(w["port"], timeout=3)
            try:
                chk = c.call({"cmd": "check_token", "secret": w["secret"], "token": token})
            finally:
                c.close()
            sole = bool(chk.get("ok") and chk["result"]["sole"])
        overdue = st.get("busy_overdue_s")
        busy_s = st.get("busy_s") or 0
        if not sole and not (overdue is not None and overdue > grace):
            raise PermissionError(f"did not kill {name}: you must hold the only live lease, or the job must be past "
                                  f"its deadline by > {grace:.0f}s (overdue {overdue}s)")
        if not _is_our_worker(w):
            raise RuntimeError("the registry PID is not the worker (not killing)")
        subprocess.run(["taskkill", "/PID", str(w["pid"]), "/F"], capture_output=True, creationflags=NO_WINDOW)
        t0 = time.time()
        while time.time() - t0 < 10 and _is_our_worker(w):
            time.sleep(0.1)
        c = self._conns.pop(name, None)
        if c:
            c.close()
        with _locked():
            reg = _read_reg()
            if reg.get(name, {}).get("pid") == w["pid"]:
                reg.pop(name)
            _write_reg(reg)
        return dict(self.restart_worker(name, gui=bool(w.get("gui")), _from_kill=True), killed=True, was_busy=st.get("busy"), busy_s=busy_s)

    def windows(self):
        """Open windows: name, leases, idle minutes (for actionable errors)."""
        out = []
        for n, w in self.workers(clean=True).items():
            if not w.get("gui"):
                continue
            try:
                st = self.status(n)
                out.append({"name": n, "leases": len(st.get("participants") or []),
                            "idle_min": round((st.get("idle_s") or 0) / 60, 1)})
            except Exception:
                out.append({"name": n, "leases": None, "idle_min": None})
        return out

    def _windows_hint(self):
        wins = self.windows()
        free = [w for w in wins if not w["leases"]]
        if not free:
            return ""
        return (" | open windows with no lease: " + ", ".join(f"{w['name']} (idle {w['idle_min']} min)" for w in free)
                + ": ask the user to close one (hub_stop_worker name=...), keep working in one with hub_lease(worker=name, label=..., mode=\"shared\" if it has leases), "
                  "or use gui=false")

    def check_window_cap(self):
        wins = self.windows()
        if len(wins) >= MAX_WINDOWS:
            raise RuntimeError(f"window limit of {MAX_WINDOWS} reached (BLENDER_HUB_MAX_WINDOWS): "
                               + ", ".join(f"{w['name']} (leases {w['leases']}, idle {w['idle_min']} min)" for w in wins)
                               + " | ask the user to close a window they no longer watch (hub_stop_worker name=...), "
                                 "keep working in an existing one with hub_lease(worker=name, label=..., mode=\"shared\" if it has leases), "
                                 "or pass gui=false to work in the background"
                               + " (the cap can be exceeded by one when two sessions open windows at the same instant)")

    def acquire(self, mode="exclusive", label=None, blend=None, ttl=900, gui=False, skip=None, keep=None):
        """Pool: takes a free worker (no lease) or boots a new one, and leases it. skip: a name that something closed still has. keep: the last one to close for room."""
        for left in range(7, -1, -1):
            try:
                return self._acquire(mode, label, blend, ttl, gui, skip, keep)
            except _TakenMeanwhile as e:  # another session was faster: look again, there may be room elsewhere
                if not left:
                    raise RuntimeError(str(e)) from None
                time.sleep(random.uniform(0.05, 0.4))

    def _acquire(self, mode, label, blend, ttl, gui, skip, keep=None):
        in_use = lambda r: "worker in use" in str(r.get("error")) or "exclusive mode" in str(r.get("error"))
        # no label: the worker names the lease after its first agent
        reg = self.workers(clean=True)
        for name in sorted(reg):
            try:
                st = self.status(name, w=reg[name])
            except Exception:
                continue
            if bool(st.get("gui")) != bool(gui):
                continue  # asked for a window and this one is background (or vice versa)
            if blend or st.get("participants") or st.get("objects") or st.get("file") or st.get("emptied"):
                continue  # busy, or something is in it: only resume() may say whose that is
            try:
                r = self.call(name, "lease", mode=mode, label=label, ttl=ttl, blend=blend, _w=reg[name])
            except (OSError, KeyError, ValueError):  # it is being closed
                continue
            if r.get("ok"):
                return dict(r["result"], reused=True)
        if gui:  # before the pool-full branch: recycling may boot the replacement as a window
            self.check_window_cap()
        full = _no_room(gui)
        if len(reg) >= MAX_WORKERS or full:  # an idle one is saved and makes room
            rec = self._recycle_one(reg, blend, gui=gui, short=max(0, MIN_FREE_MB + WINDOW_START_MB - free_mb()) if full and gui else 0, keep=keep)
            if rec:
                try:
                    r = self.call(rec["name"], "lease", mode=mode, label=label, ttl=ttl, blend=blend, _w=rec.pop("_w"))
                except (OSError, KeyError, ValueError) as e:  # closed again at once, for another job
                    raise _TakenMeanwhile(str(e)) from None
                if r.get("ok"):
                    return dict(r["result"], reused=False, recycled=rec)
                if in_use(r):
                    raise _TakenMeanwhile(r["error"])
            why = getattr(self, "_last_recycle_error", None)
            if full and len(reg) < MAX_WORKERS:
                raise MemoryError(full + self._windows_hint())
            raise RuntimeError(f"worker limit of {MAX_WORKERS} reached and none is free; free one (hub_release/hub_stop_worker)"
                               + (f" [did not recycle, to avoid losing work: {why}]" if why else "") + self._windows_hint())
        for i in range(MAX_WORKERS * 2):
            name = f"w{i}"
            reg = self.workers()
            if len(reg) >= MAX_WORKERS:
                raise _TakenMeanwhile(f"worker limit of {MAX_WORKERS} reached; free one (hub_release/hub_stop_worker)"
                                      + self._windows_hint())
            if name not in reg and name != skip:
                try:
                    w = self.start_worker(name, blend=blend, limit=MAX_WORKERS, gui=gui)
                except RuntimeError as e:
                    if "was just created" in str(e) or "pending archive" in str(e):
                        continue
                    if "worker limit of" in str(e):
                        raise _TakenMeanwhile(str(e)) from None
                    raise
                if w.get("reused"):
                    continue  # another session opened it a moment before
                try:
                    r = self.call(name, "lease", mode=mode, label=label, ttl=ttl, blend=blend, _w=w)
                except (OSError, KeyError, ValueError) as e:  # closed again at once, for another job
                    raise _TakenMeanwhile(str(e)) from None
                if not r.get("ok"):
                    if in_use(r):
                        continue  # another session saw it a moment before
                    raise RuntimeError(r.get("error"))
                return dict(r["result"], reused=False)
        raise RuntimeError("no free name")

    def resume(self, label=None, blend=None, mode="exclusive", ttl=900, window=False, waited=False, again=6, closing=60, want=None):
        """The next review of the same work goes on in the Blender where it is: free, with the same file, or the same label
        (review numbers do not count), also when that Blender was closed less than a day ago. The newest work wins.
        Returns (lease or None, {free worker with work: its label}).
        window: it is reopened as a window when it is not one ("default", e.g. after the app was removed: if there is room for one).
        {None: name} in the dictionary: it is there, but in use; {"closed": (its name, how to open it)}: it was closed longer ago."""
        full = "" if _is_generic(label) else _work_name(label)[:150]  # "model", "test"...: whose?
        want = full if want is None else want
        look = lambda **k: self.resume(label, blend, mode, ttl, window, **{**dict(waited=waited, again=again, closing=closing, want=want), **k})
        own = _autosave_of(blend)  # the `saved` path of an answer: that Blender itself, not a copy without its labels and keys
        was = _read_json(os.path.join(STATE_DIR, "autosave", own, "keys.json"), {}) if own else {}

        rest = _other_reading(label) if want == full and not blend else None  # "structural review: well": the well, or something called "structural"

        def is_same(labels, st, folder=None):  # a worker keeps the first 200 letters of a label
            named = bool(want) and any(want == _work_name(x)[:150] and (not rest or _other_reading(x) in (None, rest)) for x in labels)
            if own:  # also the Blender that it was opened in since, while nothing changed there
                return folder == own or st.get("restored") == own and bool(was.get("changed")) and (st.get("changed") or [0])[0] <= was["changed"][0] + 0.01
            return _as_opened(st, blend, named) if blend else named
        states, free, booting = [], {}, set()
        reg = self.workers(clean=True)
        for name in sorted(reg):
            try:
                st = self.status(name, w=reg[name])
            except Exception:
                booting.add(name)
                continue
            gone = st.get("emptied") or {}
            if not (st.get("saved") or st.get("objects") or gone):
                continue
            labels = st.get("labels") or gone.get("labels") or []
            s = _State(name, st, is_same(labels, st, name), time.time() - (st.get("idle_s") or 0), open=True, busy=bool(st.get("participants") or st.get("busy")))
            s.last, s.w = labels[-1] if labels else "", reg[name]
            s.label = labels[-1][:200] if labels else os.path.basename(list(st.get("saved") or [""])[-1]) or ", ".join(sorted(set((st.get("owners") or {}).values()))) or "no label"
            if s.same and closing and (st.get("busy") == "quit" or [p["label"] for p in st.get("participants") or []] == ["stop"]):  # it is being saved and closed
                time.sleep(random.uniform(0.2, 0.5))
                return look(closing=closing - 1)
            states.append(s)
            if s.busy:
                if s.same:
                    free[None] = name
                continue
            free[name] = s.label + (" (its scene was cleared)" if gone else "")
            if blend and not s.same and _as_opened(st, blend, where="maybe"):
                free[name] += f" (may be newer than {os.path.basename(blend)})"
        shut = self._closed(is_same, booting)
        if closing and any(reg.get(n, {}).get("secret") != w["secret"] for n, w in self.workers().items()):  # one began meanwhile: it may be this very work, and _closed left it out
            time.sleep(random.uniform(0.05, 0.2))
            return look(closing=closing - 1)
        states += shut
        now = time.time()
        if rest and any(rest[:150] in s.files() or rest[:150] in (_work_name(x)[:150] for x in s.st.get("labels") or []) for s in states):
            return look(want=rest[:150], waited=False)
        if want and not blend and not any(s.same for s in states):  # no lease was called that, but the file of the work is
            for s in states:
                s.same = want in s.files()
                if s.same and s.busy:
                    free[None] = s.name
        for s in states:
            s.beside([o for o in states if o is not s and (o.same and s.same or o.mid and o.mid == s.mid)])
        same = [s for s in states if s.same and not s.busy]
        best = max((s for s in same if s.open or now - s.at < 86400), key=lambda s: s.rank, default=None) or max(same, key=lambda s: s.rank, default=None)
        if not best:
            for less in dict.fromkeys((_shorter_name(label), _shorter_name(label, 2))) if want == full and not blend else ():  # "stone well final review"
                if not less or less[:150] == want or _is_generic(less):
                    continue
                found, others = look(want=less[:150], waited=False)
                if found or None in others or "closed" in others:
                    return found, others
            if full and want == full and not blend and None not in free:
                hint, s, title = self._mentioned(label, states, free)
                if hint:
                    free["closed"] = (None, hint)
                if s and s.open:
                    free["near"] = (s.name, title)  # not this one, when one has to close to make room
            return None, free
        akin = [s for s in states if s is not best and (s.same or s.mid and s.mid == best.mid)]
        newer = max((s for s in akin if s.rank[0] > best.rank[0] + 0.01), key=lambda s: s.rank, default=None)
        n = len(want.split())
        at_work = lambda s: s.same and s.busy and (blend or _work_name(s.last).split()[:n] == want.split())  # on this very work, or a part of it ("golem rig"); not on another one that began with it ("ice golem")
        if newer and not best.open and (at_work(newer) and not blend or blend and not own):
            # somebody is at work on it, or the file asked for is older than its model: that one is opened as it is on disk
            if newer.busy:
                free[None] = newer.name
            elif newer.open:
                free[newer.name] = f"{newer.label} (may be newer than {os.path.basename(blend)})"
            else:
                free["closed"] = (newer.name, f"{newer.label!r} may be newer than {os.path.basename(blend)}: {newer.how}")
            return None, free
        told = lambda s, what: f"{s.label!r} " + (f"in {s.name} " if s.open else "") + what + (", and somebody is at work there now" + (f": {s.way()}" if "blend=" in s.way() else "") if s.busy else "" if s.open else f": {s.how}")
        hint = told(newer, "has later work" if newer.when > best.when else "also has changes that are not in this one") if newer else None
        if not newer:  # two copies of one file, both worked on: say what is not in this one
            before, x = {best.name}, best  # what it was opened from is in it
            while x and x.st.get("restored") and x.st["restored"] not in before:
                before.add(x.st["restored"])
                x = next((s for s in states if s.name == x.st["restored"]), None)
            went_on = lambda s: any(x.name in before and x.name == s.st.get("restored") and s.when > x.when + 0.01 for x in states)  # from the same archive as this one
            other = max((s for s in akin if s.name not in before and s.st.get("restored") != best.name and now - s.at < 86400 and (best.lacks(s) or went_on(s))), key=lambda s: s.rank, default=None)
            hint = other and told(other, "also has changes that are not in this one")
            if not hint and not blend:  # two people asked for the same thing
                other = max((s for s in akin if s.same and s.worked and (s.mid != best.mid or not s.base and not best.base and s.st.get("restored") != best.name and not s.in_it(best)) and s.name not in before and now - s.at < 86400), key=lambda s: s.rank, default=None)
                if other:
                    file = next((p.replace("\\", "/") for p, t in reversed(list((other.st.get("wrote") or {}).items())) if abs(_mtime(p) - t) < 0.01 and os.path.normcase(p) in (other.st.get("saved") or {})), None)  # still what it wrote
                    hint = told(other, ("is another model of this name" if other.mid != best.mid else "was made apart from this one" + ", later" * (other.when > best.when)) + (f" ({file})" if file else ""))
            part = next((s for s in states if s is not best and (s.gave(best) or (0, True))[1] is False), None)
            hint = hint or part and told(part, f"is what {os.path.basename(best.base[0])} was exported from, and has more than that file")
        if want and not blend and best.files() and want not in best.files() and _work_name(best.last)[:150] != want:  # it went on as a variant ("ruby axe"): the file of that name is older, and not what is here
            by, here = best.st.get("named") or {}, next(iter(best.files().values()))
            own_file = next((p for p, _ in sorted((best.st.get("wrote") or {}).items(), key=lambda x: x[1], reverse=True) if want in (_work_name(_stem(p)), _work_name(by.get(p) or "")[:150]) and os.path.normcase(p) not in best.st["saved"] and os.path.exists(p) and not _autosave_folder(p)), None)
            if own_file and _parts(here) - _parts(own_file) - _parts(want):  # golem_textured.blend is a step of the golem
                own_file = own_file.replace("\\", "/")
                best.file_of = f"{_title_of(label)!r} itself is {own_file}, this is {here}: hub_acquire(blend={own_file!r}) opens the first"
        best.changed = [p for p, t in (best.st.get("wrote") or {}).items() if _mtime(p) > t + 0.01 and not any(abs(_mtime(p) - (s.st.get("wrote") or {}).get(p, 0)) < 0.01 for s in states)]
        if best.open:
            name, st = best.name, best.st
            if not st.get("gui") and self._window_fits(window):
                try:
                    saved = os.path.basename(self.stop_worker(name, w=best.w).get("saved") or "") or None
                    try:
                        best.w = self.restart_worker(name, gui=True, last=saved)
                    except (OSError, RuntimeError, MemoryError):  # its work must not end up closed because of that
                        best.w = self.restart_worker(name, gui=False, last=saved)
                except PermissionError:  # somebody came in, or it could not be saved: it stays as it is
                    pass
            try:
                r = self.call(name, "lease", mode=mode, label=label, ttl=ttl, blend=blend, _w=best.w)
            except (OSError, KeyError, ValueError):  # it is being closed for another job
                if not again:
                    raise
                time.sleep(random.uniform(0.1, 0.5))
                return look(again=again - 1)
            if r.get("ok"):
                return dict(_no_holds(r["result"]), reused=True, continues=self._continues(best, st, hint)), free
            if closing and "'stop'" in str(r.get("error")):  # it is being closed for another job
                time.sleep(random.uniform(0.2, 0.5))
                return look(closing=closing - 1)
            free.pop(name, None)  # another session was faster
            free[None] = name
            return None, free
        if any(at_work(s) and s.rank[0] > best.rank[0] - 0.01 for s in states):  # not when they only look at an older copy
            return None, free
        if now - best.at >= 86400:
            way = best.way()
            same_file = blend and f"blend={os.path.abspath(blend)!r}".replace("\\\\", "/").lower() in way.lower()  # it is about to be opened
            free["closed"] = (best.name, None if same_file else f"{best.label!r}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(best.at))}: {way}")
            return None, free
        if not waited:  # one at a time: two sessions that want the same work must not open it twice
            with _file_lock(os.path.join(STATE_DIR, "opening", f"{zlib.crc32(os.path.basename(best.archive or best.name).encode()) % 64}.lock"), 150):
                return look(waited=True)
        gui, room, made, races, new = self._window_fits(window), 3, False, 20, None
        while not new:
            try:
                if best.archive:
                    reg = self.workers(clean=True)  # a name without work of its own
                    to = next(n for n in (f"w{i}" for i in range(10 ** 6)) if n not in reg and not _blends(os.path.join(STATE_DIR, "autosave", n))
                              and not os.path.exists(os.path.join(STATE_DIR, "keys", f"{n}.json")))
                    new = self.restore_archive(best.archive, to, gui=gui, check_ram=not made)
                else:
                    new = self.restart_worker(best.name, gui=gui, check_ram=not made, last=best.file)
            except (OSError, RuntimeError, ValueError, MemoryError) as e:
                if best.archive and races and ("was just created" in str(e) or "already exists" in str(e)):  # another session took that name: the next one
                    races -= 1
                    time.sleep(random.uniform(0.02, 0.2))
                elif again and (isinstance(e, FileNotFoundError) or any(x in str(e) for x in ("was just created", "already exists", "is alive", "running with another file", "Blender exited (code 0)"))):  # its name went to another job, its work to an archive; or another job closed it at once
                    time.sleep(random.uniform(0.2, 0.5))
                    return look(again=again - 1)
                elif _is_full(e):  # an idle one is saved and makes room: one for one, as for new work
                    room -= 1
                    if room < 0 or not self._recycle_one(self.workers(clean=True), boot=False):
                        raise RuntimeError(f"{best.label!r} is saved but cannot be opened now: {str(e)[:300]}. Then the same label opens it") from e
                    made = True
                elif gui:
                    gui = False  # no window: its work must not stay closed because of that
                else:
                    free["closed"] = (best.name, f"{best.label!r}: {best.how} ({str(e)[:160]})")
                    return None, free
        w, new = new, new["name"]
        try:
            r = self.call(new, "lease", mode=mode, label=label, ttl=ttl, blend=blend, _w=w)
        except (OSError, KeyError, ValueError):
            r = None
        if again and (r is None or "'stop'" in str(r.get("error")) or "wrong worker secret" in str(r.get("error"))):  # closed again at once, for another job
            time.sleep(random.uniform(0.2, 0.5))
            return look(again=again - 1)
        if r and r.get("ok"):
            return dict(_no_holds(r["result"]), reused=True, continues=dict(self._continues(best, self.status(new, w=w), hint), reopened=True)), free
        free[None] = new  # somebody took it at once
        return None, free

    @staticmethod
    def _mentioned(label, states, free):
        """Nothing is called like that, but there is a file of that name, or work whose whole name is in the label ("fix the stone well"): said, not opened.
        -> (what to say or None, that work, its name)"""
        name, found = _work_name(label), {}
        for p in [*glob.glob(os.path.join(STATE_DIR, "autosave", "*", "keys.json")), *glob.glob(os.path.join(STATE_DIR, "keys", "*.json"))]:
            log = _read_json(p, {}).get("log") or {}
            for c in log.get("chapters") or []:  # its Blender went on to other work
                called = {_work_name(log["leases"][n].get("label") or "") for n in c.get("by") or []}
                for f in c.get("files") or []:
                    whole, own = f["kind"] == "save" or f["kind"] == "export" and f.get("whole"), name == _work_name(_stem(f["full"]))
                    if (own and f["kind"] in ("save", "export") or whole and name in called) and os.path.exists(f["full"]) and not _autosave_folder(f["full"]):
                        found[f["full"].replace("\\", "/")] = (own, f.get("mtime") or 0)
        if found:
            path = max(found, key=found.get)
            return f"{_title_of(label)!r} was saved in {path}: hub_acquire(blend={path!r})", None, None
        near = [(len(n.split()), s.rank[0], t, s) for s in states for t in s.called() for n in [_work_name(t)] if set(n.split()) < set(name.split()) and _related(n, name) and not _is_generic(n)]
        if near:
            _, _, title, s = max(near, key=lambda x: x[:2])
            if not s.open or title.lower() not in free.get(s.name, "").lower():
                return f"{title!r} may be the work you mean: " + (f"hub_acquire(label={title!r})" if s.open or time.time() - s.at < 86400 else s.way()), s, title
            return None, s, title
        return None, None, None

    def _window_fits(self, window):
        """May this job get a window now? Raises when the user asked for one and there is no room: nothing was touched yet."""
        if not window:
            return False
        try:
            self.check_window_cap()
            if _no_room(True):
                raise MemoryError(_no_room(True) or "try again")
        except (RuntimeError, MemoryError):
            if window != "default":
                raise
            return False
        return True

    @staticmethod
    def _continues(s, st, newer=None):
        """What the answer says of the work somebody goes on with."""
        out = {"label": s.label, "agents": sorted(set((st.get("owners") or {}).values())), "objects": st.get("objects")}
        gone = st.get("emptied") or {}
        if gone:
            last = gone.get("autosave")
            last = gone.get("file") or last and max(glob.glob(os.path.join(STATE_DIR, "autosave", "*", os.path.basename(last))), default=None, key=os.path.getmtime)
            out["emptied"] = "its scene was cleared" + (f"; the model is in {last}" if last else "")
        if newer:
            out["newer"] = newer
        if getattr(s, "file_of", None):
            out["file"] = s.file_of
        if getattr(s, "changed", None):
            path = s.changed[0].replace("\\", "/")
            out["file_changed"] = f"{os.path.basename(path)} was changed outside the hub since: what is here lacks that; hub_acquire(blend={path!r}) opens the file"
        return out

    def _closed(self, is_same, booting=()):
        """Work in Blenders that are closed. booting: names that do not answer yet; somebody may be opening this very work there."""
        with _moving():
            alive, recs, found = self.workers(), {os.path.normcase(os.path.abspath(r["archived"])): r for r in _read_recycled()}, []
            with contextlib.suppress(OSError):
                for d in os.scandir(os.path.join(STATE_DIR, "autosave")):
                    rec = recs.get(os.path.normcase(os.path.abspath(d.path)))
                    if d.name in alive and d.name not in booting:
                        continue
                    with contextlib.suppress(OSError, ValueError, AttributeError):
                        with open(os.path.join(d.path, "keys.json") if rec else os.path.join(STATE_DIR, "keys", f"{d.name}.json"), encoding="utf-8") as f:
                            keys = json.load(f)
                        blends = _blends(d.path)
                        if not blends:
                            continue
                        labels = [str(x) for x in keys.get("labels") or [*(keys.get("emptied") or ()), *(keys.get("used") or ())] if x]
                        s = _State(d.name, keys, is_same(labels, keys, d.name), os.path.getmtime(os.path.join(d.path, blends[-1])), archive=os.path.abspath(d.path) if rec else None)
                        s.file = blends[-1]
                        s.last, s.label, s.mid = (labels or [""])[-1], (labels or ["no label"])[-1][:200], ((keys.get("log") or {}).get("chapters") or [{}])[-1].get("id")
                        found.append(s)
        return found

    def finish(self, name, token):
        """The work is approved: saves and closes its Blender, unless somebody else still works there."""
        def close(**kw):
            r = self.stop_worker(name, **kw)
            return {"released": True, "closed": True, **{k: r[k] for k in ("saved", "not_in", "notices", "note") if k in r}, **self._put_away(name, r.get("saved"))}

        def closed_before():
            """Its Blender closed by itself, and perhaps another job has its name now."""
            was, path = self._work_of(token)
            if was in self.workers():
                return {"released": True, "closed": False, "why": f"it had closed by itself and was opened again as {was}"}
            return path and {"released": True, "closed": True, "saved": path, "note": "it had closed by itself", **self._put_away(was, path)}
        try:
            if name not in self.workers(clean=True):
                return closed_before() or self._w(name)
            return close(token=token)
        except PermissionError as e:
            why = str(e)
            if "lease expired" in why or "requires a valid lease token" in why:  # approved after the lease ended: closed unless others went on in it
                if "labels" not in self.status(name):
                    return {"released": True, "closed": False, "why": f"started by an older hub: hub_stop_worker(name={name!r}) if nobody needs it"}
                try:
                    return close(after=token)
                except PermissionError as e:
                    why = str(e).split("PermissionError: ", 1)[-1]
                    return "not a lease of" in why and closed_before() or {"released": True, "closed": False, "why": why}
            if "other live leases" not in why:
                raise
            r = self.call(name, "release", token=token, done=True)
            if not r.get("ok"):
                raise RuntimeError(r.get("error"))
            return {"released": True, "closed": False, "why": why.split("PermissionError: ", 1)[-1], **{k: v for k, v in (r.get("result") or {}).items() if k == "notices"}}

    def _put_away(self, name, saved):
        """Approved work moves to its archive at once: the path the agent gets stays good when the next job takes the name."""
        arch = os.path.join(STATE_DIR, "autosave", f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
        with _moving():
            if not saved or name in self.workers() or not os.path.exists(saved) or os.path.exists(os.path.join(STATE_DIR, "autosave", name, "keys.json")):  # or it is an archive already
                return {}
            try:
                files = _archive_worker_files(name, arch)
            except OSError:  # somebody reads it: it goes when the name is used again
                return {}
            _add_recycled({"name": name, "archived": arch, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "saved": files, "agents": [], "file": None, "idle_s": None,
                           "reason": "approved"})
        return {"saved": os.path.join(arch, os.path.basename(saved))}

    @staticmethod
    def _gave(name, token):
        """Did the Blender that has this name now give that token?"""
        with contextlib.suppress(OSError, ValueError, AttributeError):
            with open(os.path.join(STATE_DIR, "keys", f"{name}.json"), encoding="utf-8") as f:
                return hashlib.blake2b(str(token).encode(), digest_size=16).hexdigest() in (json.load(f).get("granted") or {})
        return False

    def _work_of(self, token):
        """The Blender that gave this token (its name now, its last autosave), or (None, None)."""
        h, found = hashlib.blake2b(str(token).encode(), digest_size=16).hexdigest(), []
        for keys in glob.glob(os.path.join(STATE_DIR, "autosave", "*", "keys.json")) + glob.glob(os.path.join(STATE_DIR, "keys", "*.json")):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                with open(keys, encoding="utf-8") as f:
                    if h not in (json.load(f).get("granted") or {}):
                        continue
                d = os.path.dirname(keys) if keys.endswith("keys.json") else os.path.join(STATE_DIR, "autosave", os.path.basename(keys)[:-5])
                found += [(os.path.getmtime(os.path.join(d, f)), os.path.join(d, f)) for f in _blends(d)[-1:]]
        path = max(found)[1] if found else None
        return path and os.path.basename(os.path.dirname(path)), path

    def _recycle_one(self, reg, blend=None, gui=False, short=0, boot=True, keep=None):
        """Limit reached: the unleased worker idle for the longest is stopped (autosave) and booted clean.

        The work it held is archived in autosave/<name>-<date>/ (keys included). short: RAM (MB) that closing it must give back.
        boot=False: only make room.
        """
        free = []
        for name in reg:
            try:
                st = self.status(name, w=reg[name])
            except Exception:
                continue
            if st.get("gui"):
                continue  # open window: closing it is the user's decision, recycling never touches it
            if st.get("leased") is False and (99 if st.get("uptime_s") is None else st["uptime_s"]) < 20:
                continue  # just opened: the session that did it is about to lease it
            if not st.get("participants") and not st.get("busy") and (st.get("rss_mb") or 0) >= short:
                free.append((name != keep, st.get("idle_s") or 0, name))
        for *_, name in sorted(free, reverse=True):
            try:
                before = self.status(name, w=reg[name])
                self.stop_worker(name, w=reg[name])
            except (PermissionError, OSError, KeyError):
                continue  # someone just joined it, or it already exited
            arch = os.path.join(STATE_DIR, "autosave", f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
            try:
                with _moving():
                    if name in self.workers():
                        continue  # somebody opened it again at once
                    rec = {"name": name, "archived": arch, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "saved": _archive_worker_files(name, arch),
                           "agents": sorted({o for o in (before.get("owners") or {}).values() if o}),
                           "file": before.get("file"), "idle_s": before.get("idle_s")}
                    _add_recycled(rec)  # whoever comes back is told and finds the archive
            except OSError as e:
                # could not save the work: do NOT recycle. If the folder already went into the archive,
                # move it back; then boot it again from its own autosave, with its keys.
                src = os.path.join(STATE_DIR, "autosave", name)
                if not os.path.isdir(src) and os.path.isdir(arch) and _blends(arch):
                    with contextlib.suppress(OSError):
                        _retry(lambda: os.replace(arch, src), tries=10)
                with contextlib.suppress(Exception):
                    self.restart_worker(name)
                self._last_recycle_error = f"{name}: {e}"
                continue
            if not boot:
                return rec
            try:
                w = self.start_worker(name, blend=blend, limit=MAX_WORKERS, gui=gui)
            except RuntimeError as e:
                if "was just created" in str(e):
                    continue  # another process took the name between the stop and the start
                raise
            if w.get("reused"):
                continue
            with _locked():  # mark the replacement: only it gives the "RECYCLED" hint for an unknown token
                reg = _read_reg()
                if reg.get(name, {}).get("secret") == w["secret"]:
                    reg[name]["recycled_from"] = arch
                    _write_reg(reg)
            return dict(rec, _w=w)
        return None

    def archives(self, name=None, most=20):
        """For agents: what each archive is, newest first. name: of the worker, or of the work."""
        out, older = [], 0
        for r in reversed(_read_recycled()):
            keys = _read_json(os.path.join(r["archived"], "keys.json"), {})
            labels = [x for x in keys.get("labels") or keys.get("emptied") or [] if x]
            files = [os.path.basename(f) for f in keys.get("saved") or {}]
            if name and r["name"] != name and not any(_related(name, x) for x in [*labels, *(os.path.splitext(f)[0] for f in files)]):
                continue
            if len(out) == most:
                older += 1
                continue
            if "log" in keys and not (labels or files or keys.get("keys") or (keys["log"] or {}).get("chapters")):
                continue  # nobody worked in it
            why = str(r.get("reason") or "recycled").split(":")[0]
            e = {"archive": os.path.basename(r["archived"]), "work": labels[-1][:200] if labels else None, "files": files[-3:], "agents": sorted(keys.get("keys") or {})[:4], "at": r.get("at", "")[:16], "why": why,
                 "restored_as": r.get("restored_as")}
            out.append({k: v for k, v in e.items() if v})
        return {"archives": out, **({"older": older} if older else {})}

    def recycled(self, name=None):
        """Work archived by recycling (newest last)."""
        recs = _read_recycled()
        return [r for r in recs if name is None or r["name"] == name]

    def restore_archive(self, archive, name=None, gui=None, default_gui=False, check_ram=True):
        """Boots a new worker with the newest autosave of a recycle archive and its keys.

        Agents resume as usual: hub_lease (shared) + agent_key.
        """
        archive = os.path.abspath(archive if os.path.dirname(str(archive)) else os.path.join(STATE_DIR, "autosave", str(archive)))
        known = {os.path.normcase(os.path.abspath(r["archived"])) for r in _read_recycled()}
        if os.path.normcase(archive) not in known or not os.path.isdir(archive):
            raise ValueError(f"is not a registered recycle archive (hub_list_archives): {archive}")
        files = sorted(glob.glob(os.path.join(archive, "*.blend")))
        if not files:
            raise FileNotFoundError(f"no .blend in {archive}")
        base = os.path.basename(archive)
        # default name differs from the archive folder: the restored worker writes autosave/<name>-r/ and the
        # archived snapshot stays intact
        name = name or (re.sub(r"[^A-Za-z0-9_\-]", "", base)[:30] + "-r")
        keys_src = os.path.join(archive, "keys.json")
        if name in self.workers(clean=True):
            raise RuntimeError(f"worker {name} already exists: choose another name")
        rec = next((r for r in _read_recycled() if os.path.normcase(r["archived"]) == os.path.normcase(archive)), {})
        own_dir = os.path.join(STATE_DIR, "autosave", name)
        if rec.get("restored_as") == name and (_blends(own_dir) or os.path.exists(os.path.join(STATE_DIR, "keys", f"{name}.json"))):
            # already restored under this name and the restored worker has a life of its own (newer autosave/keys)
            raise RuntimeError(f"this archive was already restored as {name}: use hub_restart_worker {name} "
                               "(keeps the newer autosave and keys)")
        # restore over a name already in use: start_worker archives what was there and only then copies the keys
        if gui is None:  # the mode the archived worker had, else the default
            gui = _meta_gui(archive, default_gui)
        if gui:
            self.check_window_cap()
        w = self.start_worker(name, blend=files[-1], limit=MAX_WORKERS, check_ram=check_ram, keep_keys=False,
                              keys_from=keys_src, gui=bool(gui))
        for r in _read_recycled():
            if os.path.normcase(r["archived"]) == os.path.normcase(archive):
                r["restored_as"] = name
                _write_recycled_update(r)
        return dict(w, restored_from=files[-1], keys=os.path.exists(keys_src))

    # ---- commands
    def _conn(self, name, w=None):
        """Cached connection, checked against the registry: a worker recycled/restarted by ANOTHER process
        or another Hub instance has a new port and secret, so the stale connection is replaced."""
        w = w or self._w(name)
        ident = (w["port"], w["secret"])
        with self._lock:
            c = self._conns.get(name)
            if c is not None and getattr(c, "ident", None) != ident:
                self._conns.pop(name)
                c.close()
                c = None
            if c is None:
                c = Conn(w["port"])
                c.ident = ident
                self._conns[name] = c
            return c

    def call(self, name, cmd, **params):
        if SHARED_RENDER and (cmd == "turntable" or (cmd == "screenshot" and not params.get("image"))) \
                and not self._w(name).get("gui") and str(params.get("shading") or "").lower() != "cycles":
            return self._call_picture(name, cmd, params)
        return self._call(name, cmd, **params)

    @staticmethod
    def _shared(job):
        """The shared render worker's answer to a job; None: it could not, so the owner renders it."""
        for _ in range(2):
            try:
                r = _render_job(ensure_render(), job)
                return r["result"] if r.get("ok") else None  # an error answer would repeat itself
            except TimeoutError:
                return None
            except (OSError, ConnectionError, ValueError, RuntimeError):  # it crashed or was leaving: once more
                continue
        return None

    def rig_test(self, name, **params):
        """hub_measure with moves: the test runs in the owner, its picture in the shared render worker."""
        r = self._call(name, "rig_test", **params)
        if "unknown command" in (r.get("error") or ""):
            r["error"] = "this Blender was started by an older hub without the motion test: save, hub_stop_worker, hub_restart_worker"
        job = r["result"].pop("job", None) if r.get("ok") else None
        if job:
            shared = SHARED_RENDER and not self._w(name).get("gui")
            p = self._call(name, "render_commit", token=params.get("token"), job=job["id"], result=self._shared(job) if shared else None)
            if p.get("ok"):
                r["result"]["sheet"] = p["result"]["sheet"]
            else:
                r["result"]["sheet_error"] = str(p.get("error"))[:200]
        return r

    def _call_picture(self, name, cmd, params):
        """A background worker's picture, rendered by the shared render worker (same code, same pixels).
        Whatever goes wrong over there, the owner renders it itself: a picture always comes back."""
        t0 = time.perf_counter()
        first = self._call(name, "render_begin", **dict(params, what=cmd))
        if not first.get("ok"):
            if "unknown command" in (first.get("error") or ""):  # worker still running an older worker.py
                return self._call(name, cmd, **params)
            return first
        got = first["result"]
        if "done" in got:
            return dict(first, result=got["done"])
        if "local" in got:
            last = self._call(name, cmd, **params)
        else:
            last = self._call(name, "render_commit", token=params.get("token"), job=got["job"]["id"], result=self._shared(got["job"]))
        out = dict(last)
        for k in ("agent_key", "warning"):  # given only once, with the first answer
            if first.get(k) and not out.get(k):
                out[k] = first[k]
        if first.get("notices"):
            out["notices"] = first["notices"] + (out.get("notices") or [])
        if out.get("ms") is not None:
            out["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        return out

    def _call(self, name, cmd, **params):
        w = params.get("_w") or self._w(name)
        req = dict({k: v for k, v in params.items() if not k.startswith("_")}, cmd=cmd, secret=w["secret"])
        conn = self._conn(name, w)
        try:
            r = conn.call(req)
            err = r.get("error") or ""
            if not r.get("ok") and "requires a valid lease token" in err:
                # a token this Blender never gave: whose is it, and where is that work now?
                was, path = self._work_of(req.get("token")) if req.get("token") else (None, None)
                if req.get("token") and self._gave(name, req["token"]):
                    r["error"] = err + f" | that lease is over (released, or its Blender was opened again) and its work is still in {name}: hub_acquire with the same label for a new token"
                    return r
                at = os.path.dirname(path) if path and was != name else w.get("recycled_from")
                at = at if at and _blends(at) else None
                rec = next((x for x in reversed(_read_recycled())
                            if at and os.path.normcase(x["archived"]) == os.path.normcase(at)), None)
                if was and was != name and (was in self.workers() or not rec or rec.get("reason")):
                    where = (f"is open again as {was}" if was in self.workers() else
                             f"is saved in {at}: hub_acquire with the same label opens it" + (f", or hub_restore_archive({at!r})" if rec else ""))
                    r["error"] = err + f" | your Blender was closed and {name} belongs to other work now; yours {where}"
                elif rec:
                    r["recycled"] = rec
                    r["error"] = (err + f" | worker {name} was RECYCLED at {rec['at']} (pool full) and the work of "
                                  f"{rec['agents']} was archived in {rec['archived']}: use hub_restore_archive"
                                  + (f" (already restored as {rec['restored_as']})" if rec.get("restored_as") else ""))
            return r
        except (OSError, ConnectionError):
            with self._lock:
                c = self._conns.get(name)
                if c is conn:  # close only the connection that failed (another thread may have opened a new one)
                    self._conns.pop(name)
            conn.close()
            self._gone(name, w)
            raise


# ======================================================================= MCP
S = {"type": "string"}
# explained once in the server instructions instead of in every tool (tool definitions are sent with every request)
TOKEN = S
KEY = S
NOTE = S
TOOLS = [
    ("hub_acquire", "Lease a Blender worker. Same label or blend as a free one: goes on in it (next review). The user watches in the Blender Hub app, or in a Blender window if it is not installed (gui=true: always a window). Returns worker + token. mode: exclusive (default) | shared.",
     {"mode": {"type": "string", "enum": ["exclusive", "shared"]},
      "label": {"type": "string", "description": "what you are doing (shown live)"},
      "blend": S, "ttl": {"type": "number"}, "gui": {"type": "boolean"}}, ["label"]),
    ("hub_lease", "Join a specific worker; returns a token. mode: exclusive (default) | shared (next to others).",
     {"worker": S, "mode": {"type": "string", "enum": ["exclusive", "shared"]},
      "label": S, "ttl": {"type": "number"}}, ["worker", "label"]),
    ("hub_renew", "Renew your lease (every command already renews it).", {"worker": S, "token": TOKEN}, ["worker", "token"]),
    ("hub_release", "Release your lease. done=true: the work is approved, save and close its Blender.",
     {"worker": S, "token": TOKEN, "done": {"type": "boolean"}}, ["worker", "token"]),
    ("hub_list_workers", "Status of every worker (leases, agents and what they do, busy, RAM); verbose=true: everything.",
     {"verbose": {"type": "boolean"}}, []),
    ("hub_start_worker", "Boot a worker with a name/.blend (hub_acquire does it for you).",
     {"name": S, "blend": S, "gui": {"type": "boolean"}}, ["name"]),
    ("hub_view", "Point the user's view (and hub_screenshot) at a collection/objects. Optional shading (VERTEX, MATERIAL).",
     {"worker": S, "token": TOKEN, "collection": S, "objects": {"type": "array", "items": S}, "shading": S}, ["worker", "token"]),
    ("hub_screenshot", "The scene as the user sees it, longest side `size` px (default 1024). full=true: a whole Blender window; shading: solid/material/rendered/wireframe; image: Render Result, an image name or file. Prefer hub_turntable.",
     {"worker": S, "token": TOKEN, "size": {"type": "integer"}, "full": {"type": "boolean"}, "shading": S, "image": S}, ["worker", "token"]),
    ("hub_stop_worker", "Stop a worker (refused while another session holds a lease).", {"name": S, "token": TOKEN}, ["name"]),
    ("hub_restart_worker", "Boot a dead/closed worker from its newest autosave.",
     {"name": S, "gui": {"type": "boolean"}}, ["name"]),
    ("hub_agent_key", "New agent_key for an agent your token still uses (the old one stops working). No such token: an exclusive lease reissues it.",
     {"worker": S, "token": TOKEN, "agent": S}, ["worker", "token", "agent"]),
    ("hub_list_archives", "Closed work, newest first; hub_acquire with its label is the usual way back.", {"name": S}, []),
    ("hub_restore_archive", "Boot a new worker from an archive (newest autosave + keys); then hub_lease(worker, label).",
     {"archive": S, "name": S, "gui": {"type": "boolean"}}, ["archive"]),
    ("hub_kill_worker", "Kill a hung worker and boot it from autosave (sole lease holder, or its job is past timeout + grace).",
     {"name": S, "token": TOKEN}, ["name"]),
    ("hub_exec", "Run bpy Python as `agent`: `code`, or `script` (path of a .py: edit the file instead of re-sending code) with optional `args` (dict). New objects go to Agent_<agent> (link(ob) for bpy.data.objects.new); set `result` to return data; refresh() shows the work mid-script; BLENDER_HUB_MODULES (e.g. K) are preloaded. timeout s (default 120). A new agent's first call returns agent_key: keep it.",
     {"worker": S, "token": TOKEN, "agent": S, "agent_key": KEY, "code": S, "script": S, "args": {"type": "object"},
      "timeout": {"type": "number"}, "note": NOTE},
     ["worker", "token", "agent"]),
    ("hub_note", "Declare your task (shown live; at start and when it changes). Returns agent_key on a new agent's first call.",
     {"worker": S, "token": TOKEN, "agent": S, "agent_key": KEY, "task": S}, ["worker", "token", "agent", "task"]),
    ("hub_measure", "Distance and penetration between objects a and b (world space). Move b by -delta_a_to_b to make it touch a (null if they penetrate). "
     "Or moves=[...] (experimental: check a surprise with sheet): test a rig in motion without a script; answers only what breaks (parts through each other, ground, skin, weights). One test per item: "
     "\"Arm x-30..60\" (degrees, world axes at rest), \"Arm z40, Elbow x90\", \"Slide mz.5\" (shift), \"Drill spin\" (turns during all the others), \"Walk\" (action); "
     "[] repeats the last ones or plays every action. sheet=true: image of the worst.",
     {"worker": S, "token": TOKEN, "a": S, "b": S, "tol": {"type": "number"},
      "moves": {"type": "array", "items": S}, "sheet": {"type": "boolean"}}, ["worker", "token"]),
    ("hub_turntable", "Review sheet: N renders around collection/objects (low to high) as one image; views 12, size 256 px each. shading: solid (form, color), xray, wireframe, rendered (EEVEE) or cycles (materials, emissive, light; hub lights unless isolate=false). camera=scene: the scene camera; timeline: N frames of the animation or a list. An unchanged model answers unchanged, no image (force=true renders again); frames=true lists the files.",
     {"worker": S, "token": TOKEN, "agent": S, "agent_key": KEY, "collection": S, "objects": {"type": "array", "items": S},
      "views": {"type": "integer"}, "size": {"type": "integer"}, "color": S,
      "shading": {"type": "string", "enum": ["solid", "xray", "wireframe", "rendered", "cycles"]}, "isolate": {"type": "boolean"},
      "camera": S, "timeline": {"anyOf": [{"type": "integer"}, {"type": "array", "items": {"type": "integer"}}]},
      "note": NOTE, "frames": {"type": "boolean"}, "force": {"type": "boolean"}},
     ["worker", "token", "agent"]),
    ("hub_scene", "Scene facts as text, one line per object. fields: location size ground rotation scale parent children hidden details materials modifiers animation topology weights settings (default: location size children hidden). query filters names; root lists a hierarchy; limit 20.",
     {"worker": S, "token": TOKEN, "query": S, "root": S, "fields": {"type": "array", "items": S}, "limit": {"type": "integer"}},
     ["worker", "token"]),
    ("hub_assets", "Asset libraries. search: query in polyhaven (CC0; filters type hdris/textures/models, category, min_size_m), sketchfab or polypizza (low poly) (filters category, licence CC0/CC-BY, animated); previews=N (max 6) adds one thumbnail image. import asset_id (polyhaven type is looked up if omitted): models into Agent_<agent> (target_size m, required for sketchfab); polyhaven textures make a material (apply_to); hdris set the world (exclusive lease); resolution 1k-8k. Keys in the hub env: SKETCHFAB_API_KEY (import), POLYPIZZA_API_KEY.",
     {"worker": S, "token": TOKEN, "agent": S, "agent_key": KEY, "action": {"type": "string", "enum": ["search", "import"]},
      "source": {"type": "string", "enum": ["polyhaven", "sketchfab", "polypizza"]}, "query": S, "filters": {"type": "object"},
      "limit": {"type": "integer"}, "previews": {"type": "integer"}, "asset_id": S, "target_size": {"type": "number"},
      "apply_to": {"type": "array", "items": S}, "resolution": S, "note": NOTE},
     ["worker", "token", "agent", "action"]),
    ("hub_export_collection", "Save your collection to a .blend. A whole model that others made too: hub_save.",
     {"worker": S, "token": TOKEN, "agent": S, "agent_key": KEY, "collection": S, "path": S, "note": NOTE},
     ["worker", "token", "agent", "collection", "path"]),
    ("hub_merge", "Append collections from .blend files (exclusive lease).",
     {"worker": S, "token": TOKEN, "paths": {"type": "array", "items": S}}, ["worker", "token", "paths"]),
    ("hub_save", "Save the worker's .blend (a copy by default; in place needs an exclusive lease).",
     {"worker": S, "token": TOKEN, "path": S, "copy": {"type": "boolean"}}, ["worker", "token", "path"]),
]
_MAP = {"hub_lease": "lease", "hub_renew": "renew", "hub_release": "release", "hub_exec": "exec",
        "hub_measure": "measure", "hub_turntable": "turntable", "hub_export_collection": "export_collection",
        "hub_merge": "merge", "hub_save": "save", "hub_agent_key": "agent_key", "hub_view": "view",
        "hub_screenshot": "screenshot", "hub_note": "note", "hub_scene": "scene", "hub_assets": "assets"}


def _short_status(st):
    """What an agent needs to decide: who is there, doing what, and whether the worker is free."""
    info = st.get("agents_info") or {}
    agents = {}
    for a in st.get("agents") or []:
        i = info.get(a) or {}
        agents[a] = {k: v for k, v in (("task", i.get("task")), ("step", i.get("step")),
                                       ("objects", (i.get("stats") or {}).get("objects"))) if v}
    gone, holds = st.get("emptied") or {}, st.get("labels") or []
    out = {"gui": st.get("gui"), "file": os.path.basename(st["file"]) if st.get("file") and not _autosave_folder(st["file"]) else None,
           "leases": [f"{p['label']} ({p['mode']}, {p['expires_in']}s)" for p in st.get("participants") or []],
           "agents": agents, "busy": st.get("busy"), "idle_s": st.get("idle_s"), "rss_mb": st.get("rss_mb")}
    if not st.get("participants"):
        if st.get("objects") or gone or st.get("file"):
            out.update(work=(holds or gone.get("labels") or ["no label"])[-1][:200], objects=st.get("objects"))
        else:
            out["free"] = True
    bad = {k: v for k, v in (st.get("modules") or {}).items() if v != "ok"}
    if bad:
        out["module_errors"] = bad
    if st.get("note"):
        out["note"] = st["note"]
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def _compact_lease(lease):
    """Only when it needs attention: lost, or expiring within 5 minutes (every call renews it anyway)."""
    if not lease:
        return None
    if not lease.get("active"):
        return {"active": False}
    if (lease.get("expires_in") or 0) < 300:
        return {"mode": lease.get("mode"), "expires_in": lease.get("expires_in")}
    return None


def _round_floats(v, nd=4):
    if isinstance(v, float):
        return round(v, nd)
    if isinstance(v, (list, tuple)):
        return [_round_floats(x, nd) for x in v]
    if isinstance(v, dict):
        return {k: _round_floats(x, nd) for k, x in v.items()}
    return v


def _working(hub, worker, out):
    """An agent starts (or resumes) work: the desktop shortcut learns where this hub lives, and the app opens for a
    worker without a window."""
    with contextlib.suppress(Exception):
        _tell_launcher()
    open_app()  # also when the job has a window of its own: the app shows every job
    return out


def _tool_call(hub, name, args):
    """Returns (data, png_image_or_None); raises on error."""
    if name == "hub_acquire":
        g, mode, ttl = _gui_arg(args), args.get("mode", "exclusive"), args.get("ttl", 900)
        out, free = hub.resume(args.get("label"), args.get("blend"), mode, ttl, window=g and ("asked" if args.get("gui") is not None else "default"))
        if not out:
            closed, near = free.pop("closed", (None, None)), free.pop("near", (None, None))
            out = hub.acquire(mode, args.get("label"), args.get("blend"), ttl, gui=g, skip=closed[0], keep=near[0])
            free.pop(out["worker"], None)
            if out.get("recycled") and out["worker"] in (near[0], free.get(None)):  # that very work had to close for this one
                title = near[1] if out["worker"] == near[0] else _title_of(args.get("label"))
                closed = (None, closed[1] or f"{title!r} was closed to make room: hub_acquire(label={title!r})")
                free = {k: v for k, v in free.items() if k is not None or v != out["worker"]}
            if None in free:
                out["same_work_open_in"] = free.pop(None)  # its holder can hand worker + token over instead
            if closed[1]:
                out["same_work_closed"] = closed[1]
            if free:
                out["free_with_work"] = free
        return _working(hub, out["worker"], out), None
    if name == "hub_start_worker":
        g = _gui_arg(args)
        if g:
            hub.check_window_cap()
        return _working(hub, args["name"], hub.start_worker(args["name"], args.get("blend"), limit=MAX_WORKERS, check_ram=True, gui=g)), None
    if name == "hub_release" and _parse_bool(args.get("done", False)):
        return hub.finish(args["worker"], args["token"]), None
    if name == "hub_stop_worker":
        return hub.stop_worker(args["name"], args.get("token")), None
    if name == "hub_restart_worker":
        g = _gui_arg(args) if args.get("gui") is not None or gui_default() else None  # no app to watch in: a window, whatever it was
        return _working(hub, args["name"], hub.restart_worker(args["name"], gui=g, default_gui=gui_default())), None
    if name == "hub_list_archives":
        return hub.archives(args.get("name")), None
    if name == "hub_restore_archive":
        g = _gui_arg(args) if args.get("gui") is not None or gui_default() else None
        out = hub.restore_archive(args["archive"], args.get("name"), gui=g, default_gui=gui_default())
        return _working(hub, next((n for n, w in hub.workers().items() if w.get("pid") == out.get("pid")), None), out), None
    if name == "hub_kill_worker":
        return hub.kill_worker(args["name"], args.get("token")), None
    if name == "hub_list_workers":
        out = {}
        verbose = _parse_bool(args.get("verbose", False))
        for n in hub.workers(clean=True):
            try:
                st = hub.status(n)
                if st.get("gui") and not st.get("participants"):
                    st["note"] = "released window: if its work is yours and approved, hub_acquire(label=its work), then hub_release(done=true)"
                out[n] = st if verbose else _short_status(st)
            except Exception as e:
                out[n] = {"error": f"no answer: {e}"}
        return out, None
    args = {k: v for k, v in args.items() if not str(k).startswith("_")}  # internal keys are not passed through
    if name == "hub_assets" and isinstance(args.get("filters"), str):  # some clients send objects as JSON text
        try:
            args["filters"] = json.loads(args["filters"])
        except ValueError:
            raise ValueError("filters must be an object, e.g. {\"type\": \"models\"}")
    if name == "hub_assets" and args.get("filters") is not None and not isinstance(args["filters"], dict):
        raise ValueError("filters must be an object, e.g. {\"type\": \"models\"}")
    if name == "hub_assets" and isinstance(args.get("filters"), dict):  # one schema slot for the per-source filters
        allowed = {"type", "category", "min_size_m", "licence", "animated", "file_format"}
        bad = sorted(set(args["filters"]) - allowed)
        if bad:
            raise ValueError(f"unknown filters {bad}; use {sorted(allowed)}")
        args = {**{k: v for k, v in args.items() if k != "filters"}, **args["filters"]}
    worker = args.pop("worker")
    if name == "hub_measure" and args.get("moves") is not None:
        r = hub.rig_test(worker, **{k: args[k] for k in ("token", "moves", "sheet") if k in args})
    elif name == "hub_measure" and not (args.get("a") and args.get("b")):
        raise ValueError("pass a and b, or moves")
    else:
        r = hub.call(worker, _MAP[name], **args)
    if not r.get("ok"):
        raise RuntimeError(r.get("error"))
    res = r["result"]
    shown = res
    if name == "hub_turntable" and isinstance(res, dict) and not _parse_bool(args.get("frames", False)):  # the image IS the answer
        shown = {k: v for k, v in res.items() if k != "frames"}
    elif name == "hub_measure":
        shown = _round_floats(res)
    data = {"result": shown}
    lease = _compact_lease(r.get("lease"))
    if lease:
        data["lease"] = lease
    for k in ("violations", "notices", "agent_key", "warning", "recycled"):
        if r.get(k):
            data[k] = r[k]
    if isinstance(res, dict) and res.get("error"):
        raise RuntimeError(json.dumps(data, ensure_ascii=False, default=str))
    img = None
    if name == "hub_turntable" and isinstance(res, dict) and res.get("unchanged"):
        data["result"] = {"unchanged": True, "sheet": res.get("sheet"),
                          "note": "model unchanged since your last identical turntable: that sheet is still valid "
                                  "(force=true to render again)"}
        return data, None
    if name == "hub_scene" and isinstance(res, dict) and "text" in res:
        data["result"] = res["text"]
    shot = (res.get("sheet") if name in ("hub_turntable", "hub_assets", "hub_measure") else
            (res.get("path") if name == "hub_screenshot" else None)) if isinstance(res, dict) else None
    if shot and os.path.exists(shot):
        with open(shot, "rb") as f:
            img = base64.b64encode(f.read()).decode("ascii")
    return data, img


SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]


def serve_mcp():
    hub = Hub()
    cancelled = set()  # notifications/cancelled: the work in Blender does not stop, but the response is not sent
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    out_lock = threading.Lock()

    def send(msg):
        if msg.get("id") is not None and msg.get("id") in cancelled:
            cancelled.discard(msg["id"])
            if "agent_key" not in json.dumps(msg, default=str):  # a response carrying a new key is never dropped
                return
        with out_lock:
            sys.stdout.write(json.dumps(msg, default=str, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def handle(msg):
        mid, method = msg.get("id"), msg.get("method")
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                res = {"protocolVersion": asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                       "capabilities": {"tools": {}},
                       "serverInfo": {"name": "blender-hub", "version": VERSION},
                       "instructions": "Multi-agent Blender. hub_acquire(label=...) -> keep worker+token (the user watches live). "
                                       "Use one `agent` name; keep the agent_key from its first call (pass it only to resume after the lease expired). "
                                       "hub_note(task=) at start; note= (short line, shown live) on each hub_exec. "
                                       "Change only your Agent_<agent> collection; undo what is in `violations` unless the user asked for it; `notices` mean someone changed your objects. "
                                       "Review with hub_turntable (one image), fit parts and test rigs with hub_measure, read sizes with hub_scene (text); use hub_screenshot sparingly (images cost tokens). "
                                       "One Blender per model: for the next review keep it, hand worker+token over, or hub_acquire with the same label (same `agent` name). "
                                       "Approved, no more edits: hub_release(done=true) saves and closes it."}
            elif method == "tools/list":
                res = {"tools": [{"name": n, "description": d,
                                  "inputSchema": {"type": "object", "properties": p, "required": r}}
                                 for n, d, p, r in TOOLS]}
            elif method == "tools/call":
                p = msg.get("params") or {}
                try:
                    data, img = _tool_call(hub, p.get("name"), p.get("arguments") or {})
                    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":"))}]
                    if img:
                        content.append({"type": "image", "data": img, "mimeType": "image/png"})
                    res = {"content": content}
                except Exception as e:
                    res = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
            elif method == "ping":
                res = {}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method: {method}"}})
                return
            send({"jsonrpc": "2.0", "id": mid, "result": res})
        except Exception as e:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse: {e}"}})
            continue
        if not isinstance(msg, dict):
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})
            continue
        if msg.get("id") is None:  # notification: nothing to answer
            if msg.get("method") == "notifications/cancelled":
                rid = (msg.get("params") or {}).get("requestId")
                if rid is not None:
                    cancelled.add(rid)
            continue
        if msg.get("method") in ("initialize", "tools/list", "ping"):
            handle(msg)  # fast and in order
        else:
            threading.Thread(target=handle, args=(msg,), daemon=True).start()  # tools/call does not block ping


if __name__ == "__main__":
    serve_mcp()
