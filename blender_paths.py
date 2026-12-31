"""Find a Blender executable.

Order: BLENDER_EXE env var -> `blender` on PATH -> where it is installed (newest version) -> Steam.
Windows: Program Files\\Blender Foundation, and the .blend file association in the registry.
Mac: Blender*.app in /Applications and ~/Applications, then Spotlight. PATH comes last there: Homebrew's `blender` is a
script that starts the real one, and the hub needs the process it starts to be Blender itself.
"""
import glob
import os
import plistlib
import re
import shutil
import subprocess

from hub_system import MAC, SUPPORT, path_key

BUNDLE_ID = "org.blenderfoundation.blender"
INSIDE = os.path.join("Contents", "MacOS", "Blender")


def _version_key(path):
    m = re.search(r"Blender\s*(\d+)\.(\d+)", path)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def executable(path):
    """The program inside Blender.app when the .app itself is given."""
    path = path.rstrip("/\\") if path else path
    return os.path.join(path, INSIDE) if path and path.lower().endswith(".app") else path


def _windows():
    out = []
    for root in filter(None, {os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), r"C:\Program Files"}):
        found = glob.glob(os.path.join(root, "Blender Foundation", "Blender*", "blender.exe"))
        out += sorted(found, key=_version_key, reverse=True)
    for steam in (r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
                  r"C:\Program Files\Steam\steamapps\common\Blender\blender.exe"):
        out.append(steam)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"blendfile\shell\open\command") as k:
            cmd = winreg.QueryValue(k, None)
        m = re.match(r'\s*"([^"]+blender[^"]*\.exe)"', cmd, re.I)
        if m:
            out.append(m.group(1))
    except (ImportError, OSError):
        pass
    return out


def app_version(app):
    """(5, 3, 1) from the Info.plist of a Blender.app; () when it is not Blender."""
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            d = plistlib.load(f)
        if d.get("CFBundleIdentifier") != BUNDLE_ID:
            return ()
        return tuple(int(x) for x in re.findall(r"\d+", str(d.get("CFBundleShortVersionString")))[:3])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ()


def mac_apps(roots, more=()):
    """The Blender programs under these folders, newest first. Not the ones on a disk image, nor a copy macOS runs from a place
    that changes each time."""
    apps = [a for r in roots for pattern in ("Blender*.app", os.path.join("Blender*", "Blender*.app")) for a in glob.glob(os.path.join(r, pattern))]
    apps = [a for a in dict.fromkeys([*apps, *more]) if app_version(a) and not a.startswith("/Volumes/") and "/AppTranslocation/" not in a]
    return [os.path.join(a, INSIDE) for a in sorted(apps, key=app_version, reverse=True)]


def _mac():
    out = mac_apps(["/Applications", os.path.expanduser("~/Applications"), os.path.join(SUPPORT, "Steam", "steamapps", "common", "Blender")])
    if not out:
        try:
            r = subprocess.run(["/usr/bin/mdfind", f"kMDItemCFBundleIdentifier == '{BUNDLE_ID}'"], capture_output=True, text=True, timeout=15)
            out = mac_apps([], r.stdout.splitlines())
        except (OSError, subprocess.SubprocessError):
            pass
    return out


def candidates():
    out, which = [], shutil.which("blender")
    env = executable(os.environ.get("BLENDER_EXE"))
    if env:
        out.append(env)
    if which and not MAC:
        out.append(which)
    out += _mac() if MAC else _windows()
    if which and MAC:
        out.append(which)
    seen, uniq = set(), []
    for p in out:
        n = path_key(os.path.abspath(p))
        if n not in seen and os.path.isfile(p) and not os.path.basename(p).lower().startswith("blender-launcher"):
            seen.add(n)
            uniq.append(os.path.abspath(p))
    return uniq


def find_blender():
    c = candidates()
    return c[0] if c else None


if __name__ == "__main__":
    for p in candidates():
        print(p)
