"""What Windows and macOS do differently, in one place: locks, processes, memory, folders. Standard library only.

The hub, the worker (inside Blender), the app and the installer import it. Nothing here keeps a state."""
import contextlib
import ctypes
import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
HERE = os.path.dirname(os.path.abspath(__file__))
# the hub runs without a console (pythonw.exe): console children like taskkill would each flash a window
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SUPPORT = os.path.join(os.path.expanduser("~"), "Library", "Application Support")


def default_state_dir():
    """Where the hub keeps its state when BLENDER_HUB_STATE does not say it."""
    return os.path.join(SUPPORT if MAC else os.environ.get("LOCALAPPDATA", HERE), "blender-hub")


def private(folder):
    """Makes the folder of the state. On a Mac only its owner may look inside: keys lie there (on Windows others cannot anyway)."""
    os.makedirs(folder, **({"mode": 0o700} if MAC else {}), exist_ok=True)


# ---------------------------------------------------------------- paths
def path_key(path):
    """The same text for the ways to write one path. It still opens the same file, and the file need not exist."""
    return mac_key(path) if MAC else os.path.normcase(path)


def mac_key(p):
    """Disks of a Mac ignore case and how an accent is written, and /var, /tmp and /etc are links into /private."""
    p = unicodedata.normalize("NFC", os.fspath(p)).lower()
    return re.sub(r"^/private(?=/(?:var|tmp|etc)(?:/|$))", "", p)


# ---------------------------------------------------------------- locks: the system releases them if the process dies
if WINDOWS:
    import msvcrt

    def lock(f):
        """Locks an open file for this handle alone, or raises OSError at once."""
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def unlock(f):
        with contextlib.suppress(OSError):
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def lock(f):
        """Locks an open file for this handle alone, or raises OSError at once."""
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # not lockf: that one is per process, two threads would both get it

    def unlock(f):
        with contextlib.suppress(OSError):
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(path, timeout, message, step=0.05):
    """Holds the lock of this file, or raises TimeoutError(message)."""
    private(os.path.dirname(path))
    f = open(path, "a+")
    t0 = time.time()
    while True:
        try:
            lock(f)
            break
        except OSError:
            if time.time() - t0 > timeout:
                f.close()
                raise TimeoutError(message)
            time.sleep(step)
    try:
        yield
    finally:
        unlock(f)
        f.close()


# ---------------------------------------------------------------- processes
def _windows_identity(pid):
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


class _BsdInfo(ctypes.Structure):  # struct proc_bsdinfo of <sys/proc_info.h>
    _fields_ = [("head", ctypes.c_uint32 * 12), ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32), ("mid", ctypes.c_uint32 * 6),
                ("start_s", ctypes.c_uint64), ("start_us", ctypes.c_uint64)]


def _libproc():
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    return lib


def _mac_identity(pid):
    lib, info, path = _libproc(), _BsdInfo(), ctypes.create_string_buffer(4096)
    # one that has ended and was not collected by its parent yet gives nothing here: it reads as gone, which it is
    if lib.proc_pidinfo(int(pid), 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info) or info.head[1] == 5:
        return None
    lib.proc_pidpath(int(pid), path, 4096)
    return os.fsdecode(path.value), info.start_s * 1000000 + info.start_us


def identity(pid):
    """(executable path, creation time) of the PID, or None if it does not exist. The time tells a reused PID."""
    if not pid:
        return None
    return _mac_identity(pid) if MAC else _windows_identity(pid)


def is_blender(exe):
    return os.path.basename(exe).lower() in (("blender",) if MAC else ("blender.exe",))


def kill(pid):
    """Ends a process at once. The caller has checked whose it is."""
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(int(pid), signal.SIGKILL)


def secret_args(folder, secret):
    """How a worker is told its secret. On a Mac every account can read the command lines of all programs: a file that only
    this user can read, and that the worker deletes."""
    if not MAC:
        return ["--secret", secret]
    path = _secret_file(folder, secret)
    with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(secret)
    return ["--secret-file", path]


def _secret_file(folder, secret):
    return os.path.join(folder, "start-" + hashlib.sha256(secret.encode()).hexdigest()[:16])


def forget_secret(folder, secret):
    """The file of a worker that ended before it read it."""
    if MAC:
        with contextlib.suppress(OSError):
            os.remove(_secret_file(folder, secret))


def end(pid):
    """Asks a program of the Mac to close."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(int(pid), signal.SIGTERM)


def processes():
    """[(pid, command line)] of this user's programs on a Mac."""
    out = subprocess.run(["/bin/ps", "-xww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace", timeout=10).stdout
    return [(int(a), b) for a, b in re.findall(r"^\s*(\d+) (.*)$", out, re.M)]


def programs_in(folder):
    """The PIDs of this user's programs on a Mac that lie in a folder. The system may name it by another path (/private/var)."""
    at = path_key(os.path.abspath(folder)) + "/"
    return [pid for pid, line in processes() if path_key(line).startswith(at)]


def detached():
    """Arguments of Popen for a process that does not depend on this one or its console."""
    return {"creationflags": NO_WINDOW} if WINDOWS else {"start_new_session": True}


def leave(cmd):
    """Starts a program that goes on when the MCP client ends: not tied to its process job either, when the job allows it."""
    for how in ([{"creationflags": NO_WINDOW | 0x01000000}, {"creationflags": NO_WINDOW}] if WINDOWS else [detached()]):
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **how)
            return collect(p)
        except OSError:
            continue


def quiet_python(exe=None):
    """The same Python without a console window: pythonw.exe on Windows, when there is one."""
    exe = exe or sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return w if WINDOWS and os.path.isfile(w) else exe


def collect(p):
    """On a Mac a child that ended stays in the list of processes until somebody asks for its exit code."""
    if not WINDOWS:
        threading.Thread(target=p.wait, daemon=True).start()


def command_line(pid):
    """The command line of another process of this user, or ''."""
    if MAC:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            return subprocess.run(["/bin/ps", "-ww", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, errors="replace", timeout=5).stdout.strip()
        return ""
    k, buf = ctypes.windll.kernel32, ctypes.create_string_buffer(66000)  # a UNICODE_STRING (16 bytes) and its text
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    bad = ctypes.windll.ntdll.NtQueryInformationProcess(ctypes.c_void_p(h), 60, buf, ctypes.sizeof(buf), None)
    k.CloseHandle(ctypes.c_void_p(h))
    return "" if bad else buf.raw[16:16 + int.from_bytes(buf.raw[:2], "little")].decode("utf-16-le", "replace")


def reuse_port(s):
    """macOS keeps a port that was just used for half a minute; this one is ours again at once. Never on Windows: there it
    would let two programs listen at the same port."""
    if not WINDOWS:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


# ---------------------------------------------------------------- memory
def _windows_memory():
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


def mac_memory(total, vm_stat):
    """(total, free) in MB out of hw.memsize and the text of vm_stat. "Free" pages alone are always close to none on a Mac:
    what programs hold is their own pages, what the system wired down and what is compressed; the rest is only a cache."""
    page = int(re.search(r"page size of (\d+)", vm_stat).group(1))
    n = {k: int(v) for k, v in re.findall(r'^"?([^":\n]+)"?:\s+(\d+)\.', vm_stat, re.M)}
    used = n["Anonymous pages"] - n.get("Pages purgeable", 0) + n["Pages wired down"] + n["Pages occupied by compressor"]
    return round(total / 1048576), max(0, round((total - used * page) / 1048576))


def memory():
    """(total, free) RAM in MB."""
    if not MAC:
        return _windows_memory()
    libc, total, size = ctypes.CDLL(None), ctypes.c_uint64(), ctypes.c_size_t(8)
    libc.sysctlbyname(b"hw.memsize", ctypes.byref(total), ctypes.byref(size), None, ctypes.c_size_t(0))
    text = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=10, env=dict(os.environ, LC_ALL="C")).stdout
    return mac_memory(total.value, text)


def video_mb():
    """Memory of the largest graphics card, from its driver's registry entry; 0 = unknown. A Mac has none of its own: it is the RAM."""
    best = 0
    with contextlib.suppress(ImportError, OSError):
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}") as cards:
            for i in range(winreg.QueryInfoKey(cards)[0]):
                with contextlib.suppress(OSError, TypeError, ValueError):
                    with winreg.OpenKey(cards, winreg.EnumKey(cards, i)) as card:
                        best = max(best, int(winreg.QueryValueEx(card, "HardwareInformation.qwMemorySize")[0]) >> 20)
    return best


def _windows_own_memory():
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return None, None
    return round(pmc.WorkingSetSize / 1048576, 1), round(pmc.PeakWorkingSetSize / 1048576, 1)


def _mac_own_memory():
    buf = (ctypes.c_uint64 * 64)()  # struct rusage_info_v4: an uuid (two of these), then the numbers in order
    if _libproc().proc_pid_rusage(os.getpid(), 4, ctypes.byref(buf)):
        return None, None
    return round(buf[2 + 7] / 1048576, 1), round(buf[2 + 28] / 1048576, 1)  # ri_phys_footprint and its highest so far


def own_memory():
    """(now, highest so far) RAM of this process in MB, or (None, None)."""
    try:
        return _mac_own_memory() if MAC else _windows_own_memory()
    except Exception:
        return None, None


# ---------------------------------------------------------------- this process and the user's screen
def _objc():
    """send(object, selector, *arguments, returns=, types=): a message to an object of macOS. Main thread only."""
    lib = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    lib.objc_getClass.restype = lib.sel_registerName.restype = ctypes.c_void_p
    lib.objc_getClass.argtypes = lib.sel_registerName.argtypes = [ctypes.c_char_p]
    at = ctypes.cast(lib.objc_msgSend, ctypes.c_void_p).value

    def send(obj, sel, *a, returns=ctypes.c_void_p, types=()):
        return ctypes.CFUNCTYPE(returns, ctypes.c_void_p, ctypes.c_void_p, *types)(at)(obj, lib.sel_registerName(sel), *a)
    return lib.objc_getClass, send


def in_front():
    """Is the user in a window of this process right now?"""
    try:
        if MAC:
            cls, send = _objc()
            return bool(send(send(cls(b"NSApplication"), b"sharedApplication"), b"isActive", returns=ctypes.c_bool))
        u, pid = ctypes.windll.user32, ctypes.c_ulong()
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.GetWindowThreadProcessId(ctypes.c_void_p(u.GetForegroundWindow()), ctypes.byref(pid))
        return pid.value == os.getpid()
    except (ImportError, AttributeError, OSError):
        return False


def stay_awake(why="Blender Hub"):
    """macOS slows down a program whose window is covered: an agent works in this one."""
    if MAC:
        with contextlib.suppress(AttributeError, OSError):
            cls, send = _objc()
            text = send(cls(b"NSString"), b"stringWithUTF8String:", why.encode(), types=[ctypes.c_char_p])
            info = send(cls(b"NSProcessInfo"), b"processInfo")
            # NSActivityUserInitiatedAllowingIdleSystemSleep: the computer may still go to sleep
            send(send(info, b"beginActivityWithOptions:reason:", 0x00EFFFFF, text, types=[ctypes.c_uint64, ctypes.c_void_p]), b"retain")
