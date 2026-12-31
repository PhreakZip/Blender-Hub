"""Blender Hub installer (Windows and macOS).

Registers hub.py as an MCP server for Claude Desktop, Claude Code and/or Cursor, after checking
Python, Blender and (optionally) running a smoke test. Safe to run again: it updates the entry.

    python install.py --check                      # only verify Python + Blender, change nothing
    python install.py --claude-desktop --test      # smoke test, then register (nothing registered if it fails)
    python install.py --claude-code                # register with `claude mcp add` (user scope)
    python install.py --cursor                     # register in ~/.cursor/mcp.json
    python install.py --print                      # print the JSON entry to paste by hand
    python install.py --claude-desktop --uninstall # remove the entry again

Options:
    --blender PATH   Blender executable (default: auto-detect, see blender_paths.py)
    --config PATH    Claude Desktop config file (default: auto-detect; required if several exist)
    --name NAME      MCP server name (default: blender-hub)
    --module N=PATH  load a Python file into every hub_exec as `N`; repeat the flag for several
                     (install.ps1: -Module "K=a.py","L=b.py"), e.g. --module K=C:\\kits\\kit.py
    --app            only (re)build the app: app\\BlenderHub.exe, its desktop icon and its entry in Windows' list of apps;
                     on a Mac, Blender Hub in ~/Applications
                     (with --uninstall: only remove them)
    --no-app         do not build the app, which is optional: without it each session opens a Blender window
                     (with --uninstall: leave it, e.g. another client still uses the hub)
    --windows        always a Blender window per session (~2.4 GB RAM + 1.2 GB VRAM each), also with the app
    --background     never a window unless an agent asks for one, also without the app
    --follow-app     a window only while the app is not installed. The default; takes back an earlier --windows or --background
    --yes            do not ask before writing a config file

Every config file is backed up next to itself (<file>.bak-blender-hub-<timestamp>) before writing.
"""
import os
import re
import sys
import json
import glob
import time
import shutil
import argparse
import ctypes
import tempfile
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from hub_system import MAC, SUPPORT, WINDOWS, NO_WINDOW, path_key, quiet_python  # noqa: E402
# works from any folder
RUN = f'bash "{os.path.join(HERE, "install.sh")}"' if MAC else f'powershell -ExecutionPolicy Bypass -File "{os.path.join(HERE, "install.ps1")}"'
HUB = os.path.join(HERE, "hub.py")
MIN_BLENDER = (4, 2)
TESTED_BLENDER = "5.3"
_MCP_PYTHON = {}


def flag(name):
    """An option as the installer of this system writes it: -NoApp for install.ps1, --no-app for install.sh."""
    return "--" + re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower() if MAC else "-" + name


def _speaks_mcp(exe):
    """Start `exe hub.py` the way an MCP client does (stdio pipes) and check it answers `initialize`."""
    p = None
    try:
        p = subprocess.Popen([exe, HUB], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", creationflags=NO_WINDOW)
        msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "install", "version": "1"}}}
        out, _err = p.communicate(json.dumps(msg) + "\n", timeout=30)
        return any('"serverInfo"' in line for line in out.splitlines())
    except Exception:
        return False
    finally:  # a pythonw that hangs instead of answering must not stay behind
        if p is not None and p.poll() is None:
            p.kill()
            p.wait()


def mcp_python(base=None):
    """The interpreter written into the MCP entry: pythonw.exe when it exists AND really serves the hub over stdio
    (an MCP client then never shows an empty console window; python.exe is a console program), else python.exe."""
    exe = os.path.abspath(sys.executable if base is None else base)
    if exe in _MCP_PYTHON:
        return _MCP_PYTHON[exe]
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    pick = exe
    if WINDOWS and os.path.isfile(w):
        if _speaks_mcp(w):
            pick = w
        else:
            say(f"{w} did not answer over stdio: registering {exe} (the client may show a console window)", "warn")
    _MCP_PYTHON[exe] = pick
    return pick


def say(msg, kind="info"):
    tag = {"ok": "[ OK ]", "warn": "[WARN]", "err": "[FAIL]", "info": "[....]"}[kind]
    print(f"{tag} {msg}", flush=True)


def fail(msg):
    say(msg, "err")
    sys.exit(1)


# ---------------------------------------------------------------- checks
def _apple_silicon():
    """Also when this Python is one for Intel, which macOS translates."""
    return subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True).stdout.strip() == "1"


def check_platform():
    if not WINDOWS and not MAC:
        fail("Blender Hub supports Windows and macOS.")
    need = (3, 9) if MAC else (3, 10)  # 3.9: the one that comes with Apple's Command Line Tools
    if sys.version_info < need:
        fail(f"Python {need[0]}.{need[1]}+ is required (this is {sys.version.split()[0]}).")
    if MAC:
        import platform
        chip = _apple_silicon()
        say(f"macOS {platform.mac_ver()[0]} ({'Apple Silicon' if chip else 'Intel'}) + Python {sys.version.split()[0]} ({sys.executable})", "ok")
        if not chip:
            say("this Mac has an Intel processor: Blender Hub is only tested on Apple Silicon", "warn")
        kept = [d for d in ("Desktop", "Documents", "Downloads", "Library/Mobile Documents") if path_key(HERE).startswith(path_key(os.path.join(os.path.expanduser("~"), d)) + "/")]
        if kept:
            say(f"this folder is inside {kept[0]}: macOS asks each program for permission to read it. A folder such as ~/Blender-Hub does not have that", "warn")
        return
    say(f"Windows + Python {sys.version.split()[0]} ({sys.executable})", "ok")


def check_blender(path):
    from blender_paths import find_blender, candidates, executable
    exe = os.path.abspath(executable(path)) if path else find_blender()
    if exe and os.path.basename(exe).lower().startswith("blender-launcher"):
        fail(f"{exe} is the Blender launcher; pass blender.exe from the same folder instead.")
    if not exe or not os.path.isfile(exe):
        found = candidates()
        if path:
            fail(f"no Blender at {exe} (given with --blender)." + (f" Found on this computer: {found}" if found else ""))
        fail("Blender not found. Install Blender 4.2+ or pass " + ("--blender /path/to/Blender.app." if MAC else "--blender \"C:\\path\\to\\blender.exe\".")
             + (f" Candidates seen: {found}" if found else ""))
    try:
        out = subprocess.run([exe, "-b", "--factory-startup", "--python-expr",
                              "import bpy; print('BLENDER_HUB_VERSION', bpy.app.version_string)"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        fail(f"could not run Blender at {exe}: {e}")
    m = re.search(r"BLENDER_HUB_VERSION (\d+)\.(\d+)\S*", out)
    if not m:
        fail(f"Blender at {exe} did not report its version. Output tail: {out[-400:]!r}")
    ver = (int(m.group(1)), int(m.group(2)))
    if ver < MIN_BLENDER:
        fail(f"Blender {m.group(0).split()[-1]} is too old: 4.2+ required.")
    note = "" if f"{ver[0]}.{ver[1]}" == TESTED_BLENDER else f" (tested on {TESTED_BLENDER}; others should work)"
    say(f"Blender {m.group(0).split()[-1]} at {exe}{note}", "ok")
    if MAC and _apple_silicon() and "arm64" not in subprocess.run(["/usr/bin/file", exe], capture_output=True, text=True).stdout:
        say("this Blender is the one for Intel processors: it runs, but slowly. Get the Apple Silicon one from blender.org", "warn")
    return exe


# ---------------------------------------------------------------- entry
def server_entry(blender, windows=False, modules=None, background=False):
    env = {"BLENDER_EXE": blender}
    if modules:
        env["BLENDER_HUB_MODULES"] = ";".join(modules)
    if windows:
        env["BLENDER_HUB_GUI_DEFAULT"] = "1"
    elif background:
        env["BLENDER_HUB_GUI_DEFAULT"] = "0"
    return {"command": mcp_python(), "args": [HUB], "env": env}


def backup(path):
    if os.path.exists(path):
        base = f"{path}.bak-blender-hub-{time.strftime('%Y%m%d-%H%M%S')}"
        dst, n = base, 1
        while os.path.exists(dst):  # two writes in the same second must not overwrite the first backup
            dst, n = f"{base}-{n}", n + 1
        shutil.copy2(path, dst)
        say(f"backup: {dst}", "ok")


def confirm(msg, yes):
    if yes:
        return True
    if not sys.stdin or not sys.stdin.isatty():
        fail(f"{msg} -> needs confirmation; re-run with --yes to write without asking.")
    try:
        return input(f"{msg} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:  # started by a program: the empty input of Windows (NUL) says it is a terminal
        fail(f"{msg} -> needs confirmation; re-run with --yes to write without asking.")


def keep_env(old, entry, args):
    """Updating an entry keeps what the user added to its env (API keys, modules, limits); only what this run decides
    changes: BLENDER_EXE, the modules when --module is given, the window mode when one is chosen."""
    old = dict(old) if isinstance(old, dict) else {}
    if args.follow_app or args.no_app and old.get("BLENDER_HUB_GUI_DEFAULT") == "0" and not args.background:  # no app and no window: nothing to see
        old.pop("BLENDER_HUB_GUI_DEFAULT", None)
    env = dict(old, **entry["env"])
    kept = sorted(k for k in old if k in env and k not in entry["env"])
    if kept:
        say("kept from the previous entry: " + ", ".join(kept), "info")
    if env.get("BLENDER_HUB_GUI_DEFAULT") == "1" and not args.windows:
        say("BLENDER_HUB_GUI_DEFAULT=1 is still set: agents open a Blender window each, also with the app. Use "
            f"--follow-app ({RUN} {flag('FollowApp')}, with your client) to work without windows and watch in the app", "warn")
    return dict(entry, env=env)


def write_mcp_json(path, name, entry, yes, remove=False, key="mcpServers", args=None):
    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:  # -sig: files saved by PowerShell 5.1 carry a BOM
                txt = f.read().strip()
            data = json.loads(txt) if txt else {}
        except json.JSONDecodeError as e:
            fail(f"{path} is not valid JSON ({e}); fix it by hand first, nothing was changed.")
    if not isinstance(data, dict):
        fail(f"{path}: the top level is not a JSON object; fix it by hand first, nothing was changed.")
    if data.get(key) is None:
        data[key] = {}
    servers = data[key]
    if not isinstance(servers, dict):
        fail(f"{path}: \"{key}\" is not a JSON object; fix it by hand first, nothing was changed.")
    if remove:
        if name not in servers:
            say(f"{name} is not registered in {path}", "warn")
            return
        if not confirm(f"Remove '{name}' from {path}?", yes):
            fail("cancelled")
        backup(path)
        servers.pop(name)
    else:
        action = "update" if name in servers else "add"
        if not confirm(f"{action.capitalize()} '{name}' in {path}?", yes):
            fail("cancelled")
        backup(path)
        if args is not None and isinstance(servers.get(name), dict):
            entry = keep_env(servers[name].get("env"), entry, args)
        servers[name] = entry
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-blender-hub"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    say(f"{'removed' if remove else 'wrote'} '{name}' in {path}", "ok")


def _desktop_config():
    return os.path.join(SUPPORT if MAC else os.environ.get("APPDATA", ""), "Claude", "claude_desktop_config.json")


def claude_desktop_configs():
    if MAC:
        return [p for p in [_desktop_config()] if os.path.exists(p)]
    appdata, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
    found = [os.path.join(appdata, "Claude", "claude_desktop_config.json")]
    found += glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude", "claude_desktop_config.json"))
    found += glob.glob(os.path.join(local, "Claude-Data", "*", "claude_desktop_config.json"))
    return [p for p in found if os.path.exists(p)]


def do_claude_desktop(args, entry):
    path = args.config
    if not path:
        cfgs = claude_desktop_configs()
        if len(cfgs) == 1:
            path = cfgs[0]
        elif not cfgs:
            if args.uninstall:
                say("no Claude Desktop config found: nothing to remove", "warn")
                return
            path = _desktop_config()
            say(f"no Claude Desktop config found; creating {path}", "warn")
        else:
            fail("several Claude Desktop configs found; choose one with --config:\n  " + "\n  ".join(cfgs))
    write_mcp_json(path, args.name, entry, args.yes, remove=args.uninstall, args=args)
    say(f"quit Claude Desktop completely ({'Cmd+Q' if MAC else 'tray icon -> Quit'}) and open it again so it "
        + ("drops" if args.uninstall else "loads") + " the server", "info")


def do_cursor(args, entry):
    path = os.path.join(os.path.expanduser("~"), ".cursor", "mcp.json")
    write_mcp_json(path, args.name, entry, args.yes, remove=args.uninstall, args=args)
    say("restart Cursor (or reload the window) and enable the server in Settings -> MCP", "info")


def do_claude_code(args, entry):
    claude = shutil.which("claude") or next((p for p in map(os.path.expanduser, ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude",
                                                                                "~/.claude/local/claude")) if MAC and os.access(p, os.X_OK)), None)
    if not args.uninstall:
        try:
            with open(os.path.join(os.path.expanduser("~"), ".claude.json"), encoding="utf-8") as f:
                entry = keep_env(json.load(f).get("mcpServers", {}).get(args.name, {}).get("env"), entry, args)
        except (OSError, ValueError, AttributeError):
            pass
    if args.uninstall:
        cmd = ["claude", "mcp", "remove", "--scope", "user", args.name]
    else:
        cmd = ["claude", "mcp", "add", "--scope", "user", args.name]
        for k, v in entry["env"].items():  # every env var (BLENDER_EXE, and BLENDER_HUB_GUI_DEFAULT with --windows)
            cmd += ["-e", f"{k}={v}"]
        cmd += ["--", entry["command"], HUB]
    if not claude:
        say("`claude` CLI not on PATH. Run this yourself:\n  " + (__import__("shlex").join(cmd) if MAC else subprocess.list2cmdline(cmd)), "warn")
        return
    cmd[0] = claude
    if not args.uninstall:  # idempotent: drop an old entry with the same name first
        subprocess.run([claude, "mcp", "remove", "--scope", "user", args.name], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        fail(f"claude mcp failed: {r.stderr.strip() or r.stdout.strip()}")
    say(f"{'removed' if args.uninstall else 'registered'} '{args.name}' in Claude Code (user scope); "
        "start a new Claude Code session and check with `claude mcp list`", "ok")


# ---------------------------------------------------------------- smoke test
DESKTOP = "$d=$env:BLENDER_HUB_DESKTOP; if(!$d){$d=[Environment]::GetFolderPath('Desktop')}; "  # the variable: only for the tests


def _launcher(**more):
    """app/launcher.json: what the app needs to start, and that it is installed."""
    path, cfg = os.path.join(HERE, "app", "launcher.json"), {}
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        pass
    cfg["python"] = quiet_python(mcp_python())  # the app never needs a console, whatever the MCP entry uses
    cfg["state"] = os.environ.get("BLENDER_HUB_STATE") or _state_guess(cfg.get("state"))
    cfg.update(more)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    return cfg


def _show_again(state):
    """Closed, or removed, a moment ago: the next job shows the new app all the same."""
    prefs = os.path.join(state, "app-prefs.json")
    try:
        with open(prefs, encoding="utf-8") as f:
            p = json.load(f)
        if p.get("closed_at"):
            with open(prefs, "w", encoding="utf-8") as f:
                json.dump(dict(p, closed_at=0), f)
    except (OSError, ValueError, AttributeError):
        pass


def build_app(shortcut=True):
    """app\\BlenderHub.exe: compiled here with the C# compiler that ships with Windows (.NET Framework 4), so no
    binary is downloaded or stored in the repository. Without it, the shortcut starts the app with Python directly."""
    if MAC:
        return build_mac_app()
    app = os.path.join(HERE, "app")
    exe = os.path.join(app, "BlenderHub.exe")
    cfg = _launcher(app=True)  # the hub works without windows from now on (hub.app_installed)
    win = os.environ.get("WINDIR", r"C:\Windows")
    csc = next((p for p in (os.path.join(win, "Microsoft.NET", d, "v4.0.30319", "csc.exe") for d in ("Framework64", "Framework"))
                if os.path.isfile(p)), None)
    target, args = exe, ""
    try:  # an uninstall without Python leaves it behind (BlenderHub.cs)
        os.remove(os.path.join(app, "BlenderHub.tmp"))
    except OSError:
        pass
    if csc:
        r = subprocess.run([csc, "/nologo", "/target:winexe", "/optimize+", "/codepage:65001", f"/out:{exe}", f"/win32icon:{os.path.join(app, 'icon.ico')}",
                            "/r:System.Windows.Forms.dll", "/r:System.Web.Extensions.dll", os.path.join(app, "launcher", "BlenderHub.cs")],
                           capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        if r.returncode != 0 and not os.path.isfile(exe):
            say(f"could not compile BlenderHub.exe ({(r.stdout or r.stderr).strip()[-300:]}): the shortcut will use Python", "warn")
            csc = None
    if not csc:
        target, args = cfg["python"], f'"{os.path.join(app, "server.py")}" --open'
    if shortcut:
        ps = (DESKTOP + "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Blender Hub.lnk'));"
              "$s.TargetPath=$env:BH_T; $s.Arguments=$env:BH_A; $s.WorkingDirectory=$env:BH_D; $s.IconLocation=$env:BH_I; $s.Save()")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], capture_output=True, text=True,
                           errors="replace", creationflags=NO_WINDOW,
                           env=dict(os.environ, BH_T=target, BH_A=args, BH_D=app, BH_I=os.path.join(app, "icon.ico")))
        if r.returncode != 0:
            shortcut = False
            say(f"no desktop shortcut ({r.stderr.strip()[-200:]}); open {target} directly", "warn")
    _show_again(cfg["state"])
    say(f"app ready: {target}" + (" (icon 'Blender Hub' on the desktop)" if shortcut else ""), "ok")
    if not csc:
        return
    if _private_registry():
        say("this installer runs inside a Microsoft Store app (Claude Desktop), whose registry Windows does not look at: open "
            "'Blender Hub' once from the desktop, and it also appears in Settings > Apps, where it can be uninstalled", "info")
    elif subprocess.run([exe, "--register"], creationflags=NO_WINDOW).returncode == 0:
        say("listed in Windows (Settings > Apps > Installed apps): uninstall the app there whenever you like", "ok")


BUNDLE_ID = "io.github.phreakzip.blenderhub"


def mac_bundle():
    return os.path.join(os.environ.get("BLENDER_HUB_APPLICATIONS") or os.path.expanduser("~/Applications"), "Blender Hub.app")  # the variable: only for the tests


def _bundle_home(bundle):
    """The folder of the hub that this Blender Hub.app belongs to."""
    try:
        with open(os.path.join(bundle, "Contents", "Resources", "launcher.json"), encoding="utf-8") as f:
            return json.load(f).get("home")
    except (OSError, ValueError, AttributeError):
        return None


def _is_ours(bundle):
    """Of this folder, or of a hub that is no longer where it was (moved, renamed or deleted)."""
    home = _bundle_home(bundle)
    return bool(home) and (path_key(os.path.abspath(home)) == path_key(HERE) or _bundle_id(bundle) == BUNDLE_ID and not os.path.isfile(os.path.join(home, "hub.py")))


def _bundle_id(bundle):
    import plistlib
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
        return None


def _tool(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"{os.path.basename(cmd[0])}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def build_bundle(bundle):
    """Blender Hub.app: made here out of app/launcher/BlenderHub.js with osacompile, which comes with macOS. Nothing that was
    downloaded, so Gatekeeper has nothing to ask. Python is read from app/launcher.json at each start: the bundle is signed
    (for this computer only) and may not change."""
    import plistlib
    if os.path.lexists(bundle) and _bundle_id(bundle) != BUNDLE_ID:
        raise RuntimeError(f"{bundle} is another program: move it away first")
    tmp = tempfile.mkdtemp(prefix="blender-hub-app-")
    try:
        new = os.path.join(tmp, "Blender Hub.app")
        _tool("/usr/bin/osacompile", "-l", "JavaScript", "-s", "-o", new, os.path.join(HERE, "app", "launcher", "BlenderHub.js"))
        res, plist = os.path.join(new, "Contents", "Resources"), os.path.join(new, "Contents", "Info.plist")
        with open(os.path.join(res, "launcher.json"), "w", encoding="utf-8") as f:
            json.dump({"home": HERE}, f)
        with open(plist, "rb") as f:
            d = plistlib.load(f)
        for name in ("Assets.car", "applet.icns"):  # the picture of a script
            if os.path.exists(os.path.join(res, name)):
                os.remove(os.path.join(res, name))
        shutil.copyfile(os.path.join(HERE, "app", "icon.icns"), os.path.join(res, "BlenderHub.icns"))
        d = {k: v for k, v in d.items() if not k.endswith("UsageDescription") and k != "CFBundleIconName"}
        d.update(CFBundleIdentifier=BUNDLE_ID, CFBundleName="Blender Hub", CFBundleDisplayName="Blender Hub", CFBundleIconFile="BlenderHub",
                 CFBundleShortVersionString=_version(), CFBundleVersion=_version(), CFBundleAllowMixedLocalizations=True, NSHighResolutionCapable=True,
                 NSAppTransportSecurity={"NSAllowsLocalNetworking": True})
        with open(plist, "wb") as f:
            plistlib.dump(d, f)
        subprocess.run(["/usr/bin/xattr", "-cr", new], capture_output=True)  # a program of a downloaded client marks what it writes
        _tool("/usr/bin/codesign", "--force", "--sign", "-", new)
        subprocess.run([sys.executable, os.path.join(HERE, "app", "server.py"), "--close"], timeout=20, capture_output=True)
        os.makedirs(os.path.dirname(bundle), exist_ok=True)
        shutil.rmtree(bundle, ignore_errors=True)
        if os.path.lexists(bundle):
            raise RuntimeError(f"the old {bundle} could not be removed")
        shutil.move(new, bundle)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _have_app():
    return _is_ours(mac_bundle()) if MAC else os.path.isfile(os.path.join(HERE, "app", "BlenderHub.exe"))


def _version():
    with open(HUB, encoding="utf-8") as f:
        return re.search(r'^VERSION = "([^"]+)"', f.read(), re.M).group(1)


def build_mac_app():
    bundle = mac_bundle()
    cfg = _launcher()
    try:
        build_bundle(bundle)
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        say(f"could not build Blender Hub.app ({e}). The hub works without it: each session opens a Blender window", "warn")
        return
    _launcher(bundle=bundle)
    _show_again(cfg["state"])
    say(f"app ready: {bundle} (also in Spotlight). To uninstall only the app, move it to the Trash", "ok")


def remove_mac_app():
    try:
        with open(os.path.join(HERE, "app", "launcher.json"), encoding="utf-8") as f:
            bundle = json.load(f).get("bundle") or mac_bundle()
    except (OSError, ValueError, AttributeError):
        bundle = mac_bundle()
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "app", "server.py"), "--close"], timeout=20, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
    ours = _is_ours(bundle)
    if ours:
        shutil.rmtree(bundle, ignore_errors=True)
    try:
        os.remove(os.path.join(HERE, "app", "launcher.json"))
    except OSError:
        pass
    if os.path.lexists(bundle):
        say(f"{bundle} was left where it is: " + ("it could not be removed, move it to the Trash" if ours else "it belongs to another copy of the hub"), "warn")
    say("app removed; models, history and autosaves stay in the blender-hub state folder. From now on each job opens a Blender window "
        "(if an entry has BLENDER_HUB_GUI_DEFAULT=0, not before you register it again with --no-app)", "ok")


APPS_KEY = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\"


def _private_registry():
    """Programs started by an app of the Microsoft Store write to a private copy of the registry, as they do for
    %LOCALAPPDATA%, and nothing tells them (they have no package name of their own): see where a file really lands."""
    probe = os.path.join(os.environ.get("LOCALAPPDATA", ""), f"blender-hub-probe-{os.getpid()}.tmp")
    try:
        with open(probe, "w"):
            real = os.path.realpath(probe)
        os.remove(probe)
        return "\\localcache\\" in real.lower() and "\\packages\\" in real.lower()
    except OSError:
        return False


def _unregister():
    """Off Windows' list of apps, if the entry is this folder's. False: it is still there."""
    import winreg
    key = APPS_KEY + (os.environ.get("BLENDER_HUB_UNINSTALL_KEY") or "BlenderHub")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            mine = path_key(winreg.QueryValueEx(k, "InstallLocation")[0]) == path_key(HERE)
        if mine:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            return not _private_registry()
    except OSError:
        pass
    return True


def _tell(en, pt):
    u = ctypes.windll.user32
    # MB_SYSTEMMODAL + MB_SETFOREGROUND: BlenderHub.exe has ended, and this process alone may not come in front of other windows
    u.MessageBoxW(None, pt if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3ff == 0x16 else en, "Blender Hub", 0x40 | 0x11000)


def remove_app(after=0, tell=False):
    """The files built here, the app's window, the desktop icon (only if it points to this folder) and the entry in
    Windows' list of apps. Work and history are kept, and the hub opens Blender windows again (hub.app_installed).
    after: the process of BlenderHub.exe that asked for it; tell: there is no console, say it in a window."""
    if MAC:
        return remove_mac_app()
    app = os.path.join(HERE, "app")
    exe, tmp = os.path.join(app, "BlenderHub.exe"), os.path.join(app, "BlenderHub.tmp")
    if after:
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x100000, False, after)  # SYNCHRONIZE
        if h:
            k.WaitForSingleObject(ctypes.c_void_p(h), 15000)
            k.CloseHandle(ctypes.c_void_p(h))
    for i in range(40):  # first of all: if it is in use, the app stays as it is. One that runs can be renamed, not deleted
        try:
            if os.path.isfile(exe):
                os.replace(exe, tmp)
            if os.path.isfile(tmp):
                os.remove(tmp)
            break
        except OSError:
            time.sleep(0.25)
    if os.path.isfile(exe):
        say(f"{exe} is in use: close Blender Hub and try again", "warn")
        return
    try:
        subprocess.run([sys.executable, os.path.join(app, "server.py"), "--close"], creationflags=NO_WINDOW, timeout=20,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass
    ps = (DESKTOP + "$p=Join-Path $d 'Blender Hub.lnk'; if(Test-Path $p){"
          "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p); if($s.WorkingDirectory -eq $env:BH_D){Remove-Item $p; 'gone'}}")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], capture_output=True, text=True,
                       errors="replace", creationflags=NO_WINDOW, env=dict(os.environ, BH_D=app))
    try:
        os.remove(os.path.join(app, "launcher.json"))
    except OSError:
        pass
    listed = not _unregister()
    say(("desktop icon and app removed" if "gone" in (r.stdout or "") else "app files removed")
        + "; models, history and autosaves stay in the blender-hub state folder. From now on each job opens a Blender window "
        "(if an entry has BLENDER_HUB_GUI_DEFAULT=0, not before you register it again with -NoApp)", "ok")
    if listed:
        say("Windows may still list 'Blender Hub' in Settings > Apps (this runs inside a Microsoft Store app): uninstall it there, "
            "Windows then takes it off the list", "info")
    if tell:
        _tell(f"Blender Hub was removed.\n\nThe agents go on working, now in Blender windows. To have the app back, run:\n{RUN} -App"
              f"\n\nIf you chose to work without windows (-Background), run this, with the name of your client:\n{RUN} -ClaudeDesktop -FollowApp -NoApp",
              f"O Blender Hub foi removido.\n\nOs agentes continuam trabalhando, agora em janelas do Blender. Para ter o aplicativo de volta, rode:\n{RUN} -App"
              f"\n\nSe você escolheu trabalhar sem janelas (-Background), rode isto, com o nome do seu cliente:\n{RUN} -ClaudeDesktop -FollowApp -NoApp")


def _state_guess(known=None):
    """Where the hub keeps its state. Claude Desktop from the Microsoft Store has its own private %LOCALAPPDATA%;
    the hub corrects this by itself the first time an agent uses it."""
    if MAC:
        return known or os.path.join(SUPPORT, "blender-hub")
    local = os.environ.get("LOCALAPPDATA", "")
    seen = [p for p in [known or "", os.path.join(local, "blender-hub"),
                        *glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Local", "blender-hub"))]
            if os.path.isfile(os.path.join(p, "registry.json"))]
    best = max(seen, key=lambda p: os.path.getmtime(os.path.join(p, "registry.json"))) if seen else None
    return os.path.dirname(os.path.realpath(os.path.join(best, "registry.json"))) if best else os.path.join(local, "blender-hub")


def smoke_test(blender, windows=False):
    """Starts one background worker in a throwaway state dir, runs the main tools, stops it."""
    state = tempfile.mkdtemp(prefix="blender-hub-install-test-")
    os.environ.update(BLENDER_EXE=blender, BLENDER_HUB_STATE=state, BLENDER_HUB_APP="0", BLENDER_HUB_PORT_BASE="9961")
    sys.path.insert(0, HERE)
    import importlib
    import hub as hubmod
    importlib.reload(hubmod)
    h = hubmod.Hub()
    t0 = time.time()
    try:
        lease = h.acquire("exclusive", label="install-test")
        w, tok = lease["worker"], lease["token"]
        r = h.call(w, "exec", token=tok, agent="installer", code=(
            "bpy.ops.mesh.primitive_cube_add(location=(0,0,0)); bpy.context.object.name='a'\n"
            "bpy.ops.mesh.primitive_cube_add(location=(3,0,0)); bpy.context.object.name='b'\n"
            "result = sorted(o.name for o in coll.objects)"))
        assert r.get("ok") and r["result"]["result"] == ["a", "b"], r
        m = h.call(w, "measure", token=tok, a="a", b="b")
        assert m.get("ok") and abs(m["result"]["min_distance"] - 1.0) < 1e-3, m
        tt = h.call(w, "turntable", token=tok, agent="installer", collection="Agent_installer", views=4, size=128)
        assert tt.get("ok") and os.path.exists(tt["result"]["sheet"]), tt
        h.stop_worker(w, token=tok)
        say(f"smoke test passed in {time.time() - t0:.1f}s (worker start, exec, measure, turntable, stop)", "ok")
        if windows:  # agents will open windows: check that they work on this machine
            t1 = time.time()
            try:
                h.start_worker("install-test-window", gui=True, wait=60)
                h.stop_worker("install-test-window")
                say(f"window test passed in {time.time() - t1:.1f}s (a Blender window opened and closed)", "ok")
            except Exception as e:
                with __import__("contextlib").suppress(Exception):
                    h.kill_all_unsafe()
                log = os.path.join(tempfile.gettempdir(), "blender-hub-install-window-test.log")
                with __import__("contextlib").suppress(OSError):
                    shutil.copyfile(os.path.join(state, "install-test-window.log"), log)
                say(f"a Blender WINDOW could not be opened here ({e!s:.200}). Install the app (run again without "
                    f"--windows and --no-app): agents then work in the background and you watch them there. Window log: {log}", "warn")
        h.kill_all_unsafe()  # the throwaway folder's own processes: the shared render worker too
        for _ in range(50):
            shutil.rmtree(state, ignore_errors=True)
            if not os.path.isdir(state):
                break
            time.sleep(0.1)
        for k in ("BLENDER_HUB_STATE", "BLENDER_HUB_PORT_BASE", "BLENDER_HUB_APP"):
            os.environ.pop(k, None)
    except Exception as e:
        with __import__("contextlib").suppress(Exception):
            h.kill_all_unsafe()
        fail(f"smoke test failed: {e!r}  (worker logs kept in {state})")  # state kept on purpose
    shutil.rmtree(state, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Install Blender Hub as an MCP server.")
    ap.add_argument("--blender")
    ap.add_argument("--config")
    ap.add_argument("--name", default="blender-hub")
    ap.add_argument("--claude-desktop", action="store_true")
    ap.add_argument("--claude-code", action="store_true")
    ap.add_argument("--cursor", action="store_true")
    ap.add_argument("--print", action="store_true", dest="print_entry")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--background", action="store_true")
    ap.add_argument("--windows", action="store_true")
    ap.add_argument("--follow-app", action="store_true")
    ap.add_argument("--app", action="store_true")
    ap.add_argument("--no-app", action="store_true")
    ap.add_argument("--after", type=int, default=0, help=argparse.SUPPRESS)  # these two: BlenderHub.exe --uninstall
    ap.add_argument("--tell", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--module", action="append", default=[])
    args = ap.parse_args()

    check_platform()
    if args.app:
        remove_app(args.after, args.tell) if args.uninstall else build_app()
        return
    if args.uninstall:  # removing must work even if Blender is gone
        entry = {"command": sys.executable, "args": [HUB], "env": {}}  # removal matches by name: no stdio probe
        blender = None
    else:
        blender = check_blender(args.blender)
        mods = []
        for m in args.module:
            name, _, path = m.partition("=")
            if not path or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                fail(f"--module must be NAME=PATH (NAME: ASCII letters, digits, _): {m!r}")
            if name in ("bpy", "bmesh", "mathutils", "np", "math", "agent", "coll", "link", "result", "args", "refresh"):
                fail(f"--module name {name!r} is reserved (hub_exec built-in)")
            path = os.path.abspath(path)
            if not os.path.isfile(path):
                fail(f"--module file not found: {path}")
            mods.append(f"{name}={path}")
        entry = server_entry(blender, args.windows, mods, args.background)
    if args.check:
        say("check only: nothing was changed", "ok")
        return
    if args.test and not args.uninstall:  # test first: register only a hub that works
        smoke_test(blender, args.windows or args.no_app and not args.background and not _have_app())
    did = False
    if args.claude_desktop:
        do_claude_desktop(args, entry)
        did = True
    if args.claude_code:
        do_claude_code(args, entry)
        did = True
    if args.cursor:
        do_cursor(args, entry)
        did = True
    if did and args.uninstall and not args.no_app:
        remove_app()
    elif did and not args.no_app:
        build_app()
    elif did and not args.uninstall and entry["env"].get("BLENDER_HUB_GUI_DEFAULT") == "0":
        say("BLENDER_HUB_GUI_DEFAULT=0: agents work without a window, also without the app. For a window per session without it: "
            f"run this again with {flag('FollowApp')} instead of {flag('Background')} (install.py: --follow-app)", "warn")
    elif did and not args.uninstall and not args.windows:
        say("the app is still installed from before: agents work without windows. To go back to a Blender window per session: "
            f"{RUN} {flag('App')} {flag('Uninstall')}" if _have_app() else
            f"without the app each session opens a Blender window. To add it later: {RUN} {flag('App')}", "info")
    if args.print_entry or not (did or args.test or args.uninstall):
        print(json.dumps({"mcpServers": {args.name: entry}}, indent=2))
        if not did:
            say("nothing registered; use --claude-desktop / --claude-code / --cursor, or paste the JSON above", "info")


if __name__ == "__main__":
    main()
