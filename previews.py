"""3D previews for the models of the history that have none: those made before version 0.15.

    python previews.py            makes the missing ones (again: only what is still missing)
    python previews.py --list     only counts them
    python previews.py --jobs 2   how many Blenders at a time (default: a third of the processor's threads, 8 at most)

Every model is opened from its autosaves in a Blender of its own, without a window and without running scripts of the file.
The .blend files are only read. It can be stopped (Ctrl+C) and started again at any time; the app shows each preview as it comes.
"""
import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import history  # noqa: E402
import hub_system  # noqa: E402
from hub_system import path_key  # noqa: E402

MARK = "[preview] "
LIMIT_S = 240  # one model


# ---------------------------------------------------------------- in Blender
def bases(folder):
    """The other names of a folder. A client from the Microsoft Store has a private %LOCALAPPDATA%, so one folder has two paths of
    different depth, and a relative path in a file only fits the one that it was saved under."""
    out = [re.sub(r"(?i)[\\/]Packages[\\/][^\\/]+[\\/]LocalCache[\\/]Local(?=[\\/])", "", folder), os.path.realpath(folder)]
    return [b for b in out if path_key(b) != path_key(folder)]


def find_images(folder):
    import bpy
    for im in bpy.data.images:
        if im.source == "FILE" and im.packed_file is None and im.filepath.startswith("//") and not os.path.exists(bpy.path.abspath(im.filepath)):
            for b in bases(folder):
                p = os.path.normpath(os.path.join(b, im.filepath[2:]))
                if os.path.isfile(p):
                    im.filepath = p
                    break


def shape(path):
    """The model in a file: (manifest, blobs)."""
    import bpy
    import live_export
    bpy.ops.wm.open_mainfile(filepath=path, load_ui=False, use_scripts=False)
    find_images(os.path.dirname(path))

    def agent_of(ob):
        return next((c.name[6:] for c in ob.users_collection if c.name.startswith("Agent_")), None)
    blobs, until = {}, time.time() + 60
    while True:
        manifest, more_blobs, more = live_export.export(set(blobs), agent_of, lambda: False)
        blobs.update(more_blobs)
        if not more or time.time() > until:
            return manifest, blobs
        if more == 1:
            time.sleep(1.05)


def touched(d):
    """Is this no longer a model that only the older version knew? Worked on again, deleted, or it has its copy."""
    names = set(os.listdir(d)) if os.path.isdir(d) else set()
    return "old.json" not in names or bool(names & {"model.zip", "removed", "is"}) or any(f.endswith(".json") and f != "old.json" for f in names)


def in_blender(state, mid, folder):
    out = {"error": "no model in its autosaves"}
    for name in sorted((f for f in os.listdir(folder) if f.endswith(".blend")), reverse=True):  # the last one may be an emptied scene
        try:
            manifest, blobs = shape(os.path.join(folder, name))
        except Exception as e:  # a damaged file: the one before it
            out = {"error": f"{type(e).__name__}: {str(e).strip()[:200]}"}
            continue
        if not any(n["g"] and n["tris"] for n in manifest["nodes"]):
            continue
        import live_export
        d = history.folder(state, mid)
        if touched(d):
            return {"error": "changed meanwhile, left as it is"}
        if not history.write_model(state, mid, manifest, live_export.blob_ids(manifest), blobs):
            return {"error": "too large for a preview"}
        zipped, old = os.path.join(d, "model.zip"), history.load(os.path.join(d, "old.json"))
        if not old or os.path.exists(os.path.join(d, "removed")):  # deleted from the history in this moment
            with contextlib.suppress(OSError):
                os.remove(zipped)
            return {"error": "deleted meanwhile"}
        os.utime(zipped, (old["last"],) * 2)  # as old as the model: when space runs out, the oldest go first
        history.store(os.path.join(d, "old.json"), dict(old, objects=len(manifest["nodes"]), tris=manifest["tris"]))
        return {"ok": name, "tris": manifest["tris"], "size": os.path.getsize(zipped)}
    return out


# ---------------------------------------------------------------- outside
def missing(state, busy=()):
    """[(id, title, autosave folder or None)], newest first. busy: Blenders that are open now, their models are not finished."""
    where, now, out = {}, set(), []
    with contextlib.suppress(OSError):
        for e in os.scandir(os.path.join(state, "autosave")):
            with contextlib.suppress(OSError):
                if e.is_dir() and not os.path.exists(os.path.join(e.path, "model.json")):
                    where.setdefault(history.old_id(e.path), e.path)
                    if e.name in busy:
                        now.add(history.old_id(e.path))
    with contextlib.suppress(OSError):
        for mid in os.listdir(os.path.join(state, "history")):
            d = os.path.join(state, "history", mid)
            old = history.ID_RE.fullmatch(mid) and history.load(os.path.join(d, "old.json"))
            if old and mid not in now and not touched(d):
                out.append((old.get("last") or 0, mid, old.get("title") or mid, where.get(mid)))
    return [x[1:] for x in sorted(out, key=lambda x: x[:2], reverse=True)]


def one(blender, state, mid, folder, config):
    env = dict(os.environ, BLENDER_USER_RESOURCES=config, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")  # the user's list of recent files stays as it is
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if hub_system.WINDOWS else 0
    nice = [] if hub_system.WINDOWS else ["/usr/bin/nice", "-n", "10"]
    try:
        p = subprocess.run([*nice, blender, "-b", "--factory-startup", "-Y", "--python-exit-code", "3", "--python", os.path.abspath(__file__), "--", state, mid, folder],
                           capture_output=True, env=env, creationflags=flags, timeout=LIMIT_S)
    except subprocess.TimeoutExpired:
        return {"error": f"took longer than {LIMIT_S} s"}
    text = p.stdout.decode("utf-8", "replace")
    for line in reversed(text.splitlines()):
        if line.startswith(MARK):
            return json.loads(line[len(MARK):])
    return {"error": f"Blender ended with code {p.returncode}: {(p.stderr.decode('utf-8', 'replace') or text).strip()[-200:]}"}


def state_dir():
    """As the app finds it: with a client from the Microsoft Store the folder is a private one, which the installer wrote down."""
    return os.environ.get("BLENDER_HUB_STATE") or (history.load(os.path.join(HERE, "app", "launcher.json")) or {}).get("state") \
        or hub_system.default_state_dir()


@contextlib.contextmanager
def _folder():
    d = tempfile.mkdtemp(prefix="blender-hub-previews-")
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="3D previews for the models of the history that have none")
    ap.add_argument("--state", default=state_dir(), help="the hub's state folder")
    ap.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 3)), help="Blenders at a time")
    ap.add_argument("--only", help="part of a title")
    ap.add_argument("--limit", type=int, help="this many at most")
    ap.add_argument("--list", action="store_true", help="only count them")
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")  # into a pipe or a file it is the computer's code page, and a name may not fit it
    state = os.path.abspath(a.state)
    busy = set(history.load(os.path.join(state, "registry.json")) or {})
    history.import_old(state, busy)
    todo = [x for x in missing(state, busy) if not a.only or a.only.lower() in x[1].lower()]
    lost, todo = [x for x in todo if not x[2]], [x for x in todo if x[2]][:a.limit]
    print(f"{len(todo)} to make, {len(lost)} whose autosaves are gone", flush=True)
    if a.list or not todo:
        return 0
    from blender_paths import find_blender
    blender = find_blender()
    if not blender:
        print("Blender was not found: set BLENDER_EXE to its program (blender.exe, or Blender.app on a Mac)")
        return 1
    t0, done, failed, size = time.time(), 0, [], 0
    with _folder() as config, ThreadPoolExecutor(max(1, a.jobs)) as pool:
        try:
            for (_, title, _), r in zip(todo, pool.map(lambda x: one(blender, state, x[0], x[2], config), todo)):
                done += 1
                size += r.get("size", 0)
                if "ok" not in r:
                    failed.append(f"{title}: {r['error']}")
                print(f"{done}/{len(todo)} {title}: " + (f"{r['tris']} triangles" if "ok" in r else r["error"]), flush=True)
        except KeyboardInterrupt:
            pool.shutdown(wait=True, cancel_futures=True)
            print("stopped: start it again for the rest")
            return 1
    history.prune(state)
    print(f"{done - len(failed)} made in {time.time() - t0:.0f} s, {size / 2 ** 20:.0f} MB; {len(failed)} without a preview" + "".join("\n  " + x for x in failed))
    return 0


if __name__ == "__main__":
    if "--" in sys.argv and "bpy" in sys.modules:
        print(MARK + json.dumps(in_blender(*sys.argv[sys.argv.index("--") + 1:][:3])), flush=True)
    else:
        sys.exit(main())
