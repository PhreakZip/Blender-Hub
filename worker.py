"""Blender Hub worker: runs INSIDE a background Blender.

    blender -b [file.blend] --python worker.py -- --port 9881 --name a --secret XYZ
            [--idle 1800] [--autosave 300] [--keep 5] [--state DIR]

Protocol: TCP 127.0.0.1, one JSON line per request and per response.
Request:  {"id": 1, "secret": "...", "cmd": "exec", "token": "...", "agent": "A", "agent_key": "...", ...}
Response: {"id": 1, "ok": true, "result": {...}, "ms": 12.3, "wait_ms": 0.4,
           "lease": {...}, "notices": [...], "agent_key": "..." (only on the agent's first use)}

Rules (see docs/ARCHITECTURE.md):
- Every request carries the worker's `secret` (stored in the hub registry). Keys starting with
  "_" that come from outside are dropped.
- `lease` returns a token. Commands that touch the scene require a live token. exclusive = alone;
  shared = several, each with its own expiry. A token with a request queued or running does not expire.
- Agent: the first use returns an `agent_key`. After the lease expires, only the key holder
  can resume the name (and its collections). The name is never released to someone else.
- Owner "base": whatever came from the opened file (outside Agent_*). Only an exclusive lease
  may change it without a notice.
- Intrusion: hash of everything owned by someone else (object, mesh, attributes, weights, shape keys,
  pose, animation, curves, modifiers incl. Geometry Nodes, constraints, custom props, materials with
  all nodes and node groups, collections). Notice goes to the intruder and to the owner. Not undone
  (no undo in -b): the rotating autosaves are the way back.
- `ping`/`status`/`check_token` are answered on the network thread, without waiting for the queue.
- exec has a watchdog timeout (async exception on the main thread, resent every second).
  A long C call only stops once it returns to Python: that is what hub_kill_worker is for.
"""
import sys
import os
import re
import json
import time
import math
import glob
import queue
import socket
import ctypes
import secrets
import hashlib
import threading
import traceback
import io
import contextlib
import collections
import linecache
import shutil
import tempfile

import bpy
import bmesh
import mathutils
from mathutils.bvhtree import BVHTree

try:
    import numpy as np
except Exception:
    np = None

VERSION = "0.16.0"
LEASE_TTL_DEFAULT = 900.0
LEASE_TTL_MAX = 3600.0
NET_CMDS = {"ping", "status", "check_token", "live_watch", "live_blob", "render_cancel"}   # answered outside the queue, without bpy
NO_TOKEN_CMDS = {"lease", "render_job"}
MESH_TYPES = {"MESH", "CURVE", "FONT", "SURFACE", "META"}
BASE = "base"


# ---------------------------------------------------------------- arguments
def _args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out = {"port": "9881", "name": "worker", "host": "127.0.0.1", "secret": "", "idle": "1800",
           "autosave": "300", "keep": "5", "state": os.path.join(os.environ.get("TEMP", "."), "blender-hub"),
           "keys": "", "role": "model"}
    i = 0
    while i < len(argv):
        k = argv[i].lstrip("-")
        if k in out and i + 1 < len(argv):
            out[k] = argv[i + 1]
            i += 2
        else:
            i += 1
    for k in ("port", "keep"):
        out[k] = int(out[k])
    for k in ("idle", "autosave"):
        out[k] = float(out[k])
    return out


ARGS = _args()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import history as _history
    import track as _track
finally:
    sys.path.pop(0)
LOCK = threading.RLock()       # PARTS/AGENTS/KEYS/NOTICES/PENDING/STATUS between network and main thread
PARTS = {}                     # token -> {"label", "mode", "ttl", "expires"}
EXPIRED = {}                   # token -> when it expired
USED = {}                      # hash of a token that is over -> the agents that used it
GRANTED = {}                   # hash of a token -> its turn (1, 2, 3...), also after its lease ended and after a restart
SHARED = set()                 # tokens of shared leases
GRANTED_HERE = []              # leases since this process began
AGENTS = {}                    # agent -> live token currently using it
KEYS = {}                      # agent -> agent_key hash (persisted to --keys: survives restarts)
REISSUES = {}                  # agent -> [{"by": lease label, "at": date}] (the original owner gets told)
NOTICES = {}                   # owner -> [notices]
AWAY = set()                   # (token, owner): was told that it changed what somebody made who is gone
PENDING = {}                   # token -> requests queued/running (does not expire while > 0)
STATUS = {"busy": None, "busy_since": None, "busy_token": None, "busy_deadline": None, "file": None, "commands": 0, "dirty": False,
          "last_activity": time.time(), "last_autosave": None, "autosave_path": None,
          "started": time.time(), "objects": 0, "owners": {}, "gui": not bpy.app.background,
          "ended": None, "last_error": None, "labels": [], "saved": {}}
JOBS = queue.Queue()
AGENT_LAST = {}                # agent -> time of its last command (live overlay)
AGENT_INFO = {}                # agent -> {"task", "step", "step_at", "last_change", "stats"} (what it is doing)
MODULES = {}                   # name -> {"path", "mtime", "ns" (dict) or None, "error"}
HISTORY = collections.deque(maxlen=80)   # what each command did (the app's activity list)
RENDER_JOBS = {}               # id -> turntable/screenshot being rendered by the shared render worker
RENDER_JOB_S = 2400            # a picture that has not come back by then is forgotten
TRACK = None                   # track.Track: which model, time, reviews and record of the model in this Blender (not in the render worker)
KEEP = {"known": set(), "dirty": False, "at": 0.0, "cost": 0.0, "thread": None}   # its 3D copy for the history
CANCELED = set()               # render worker: jobs whose owner stopped waiting
VIEW = {}                      # background workers: where hub_view points (hub_screenshot and the app use it)
RUNNING = True
MAIN_TID = threading.get_ident()


# ---------------------------------------------------------------- agent keys (only the hash goes to disk)
def _khash(key):
    return hashlib.blake2b((key or "").encode(), digest_size=16).hexdigest()


def _load_keys():
    if ARGS["keys"] and os.path.exists(ARGS["keys"]):
        with contextlib.suppress(Exception):
            with open(ARGS["keys"], encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and "keys" in data:
                KEYS.update(data.get("keys") or {})
                REISSUES.update(data.get("reissues") or {})
                STATUS["log"] = data.get("log")
                GRANTED.update({str(k): int(v) for k, v in (data.get("granted") or {}).items()})
                STATUS.update({k: data[k] for k in KEPT if data.get(k) is not None})
                NOTICES.update(data.get("away") or {})
            else:  # older format: just the key dictionary
                KEYS.update(data)


KEPT = ("changer", "changer_label", "used", "full_save", "emptied", "whole", "solid", "changed", "base", "restored", "shape0", "wrote", "named", "began", "exported")  # of STATUS, across a restart


def _save_keys():
    if not ARGS["keys"]:
        return
    with contextlib.suppress(Exception):
        os.makedirs(os.path.dirname(ARGS["keys"]), exist_ok=True)
        tmp = ARGS["keys"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"keys": KEYS, "reissues": REISSUES, "labels": STATUS["labels"], "log": TRACK.dump() if TRACK else STATUS.get("log"),
                       **{k: dict(list((STATUS.get(k) or {}).items())[-20:]) for k in ("saved", "vouched")}, "granted": dict(list(GRANTED.items())[-40:]), **{k: STATUS.get(k) for k in KEPT},
                       "away": {a: x for a, x in ((a, [n for n in ns if "names" in n]) for a, ns in NOTICES.items()) if x}}, f)
        os.replace(tmp, ARGS["keys"])


# ---------------------------------------------------------------- lease
def _now():
    return time.time()


def _own_label(p):
    """The name a session gave its lease; the hub's own, and none at all, say nothing."""
    return None if p["auto_label"] or p["label"] == "stop" else p["label"]


def _gc_leases():
    with LOCK:
        t = _now()
        away = {j["token"] for j in RENDER_JOBS.values() if t - j["at"] < RENDER_JOB_S}  # its picture is being rendered elsewhere
        for tok in [k for k, p in PARTS.items() if p["expires"] <= t and PENDING.get(k, 0) == 0 and k not in away]:
            EXPIRED[tok] = t
            STATUS["ended"] = {"why": "expired", "at": time.time(), "label": _own_label(PARTS.pop(tok))}
            USED[_khash(tok)] = [a for a, o in AGENTS.items() if o == tok]
            for ag in USED[_khash(tok)]:
                AGENTS.pop(ag)  # the name stays bound to the agent_key
        for tok in [k for k, v in EXPIRED.items() if t - v > 86400]:
            EXPIRED.pop(tok)


def _lease_view(token):
    with LOCK:
        p = PARTS.get(token)
        others = [{"label": q["label"], "mode": q["mode"], "expires_in": round(q["expires"] - _now())}
                  for k, q in PARTS.items() if k != token]
        if not p:
            return {"active": False, "others": others}
        return {"active": True, "mode": p["mode"], "label": p["label"],
                "expires_in": round(p["expires"] - _now()), "others": others}


def _renew(tok):
    with LOCK:
        p = PARTS.get(tok)
        if p:
            p["expires"] = _now() + p["ttl"]


def _check_token(req):
    _gc_leases()
    tok = req.get("token")
    with LOCK:
        if tok in PARTS:
            _renew(tok)
            return tok
        if tok in EXPIRED and tok not in SHARED and GRANTED.get(STATUS.get("changer"), 0) > GRANTED.get(_khash(tok), 0) and STATUS.get("changer_label"):
            raise PermissionError(f"your lease expired and this Blender went on to {STATUS['changer_label']!r}: hub_acquire with your label for a new token "
                                  "(hub_lease only if that is your work too), then pass your agent_key")
        if tok in EXPIRED:
            raise PermissionError("your lease expired: call hub_lease(worker, mode=<your original mode>, label=<what you are doing>) for a new token, "
                                  "then pass your agent_key in the next hub_exec/hub_turntable/hub_export_collection "
                                  "(another session may have made changes)")
    raise PermissionError("command requires a valid lease token (hub_acquire/hub_lease)")


def _autoname(token, agent):
    """An unnamed lease is named after its first agent (called only after the bind succeeded)."""
    part = PARTS.get(token)
    if part and part.get("auto_label"):
        part["label"], part["auto_label"] = agent, False


def _bind_agent(req, token):
    """Returns (agent, new_key_or_None, warning_or_None)."""
    agent = req.get("agent") or f"p_{token[:6]}"
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", agent) or agent == BASE:
        raise ValueError("agent: letters, digits, _ and - only (up to 40), and not 'base'")
    with LOCK:
        cur = AGENTS.get(agent)
        exclusive = PARTS.get(token, {}).get("mode") == "exclusive"
        if cur and cur != token:
            raise PermissionError(f"agent {agent} is in use by another lease")
        if agent in KEYS:
            if cur == token or _khash(req.get("agent_key")) == KEYS[agent]:
                AGENTS[agent] = token
                _autoname(token, agent)
                return agent, None, None
            if exclusive:  # lost key: an exclusive lease reissues it, with a recorded notice
                key = secrets.token_hex(8)
                KEYS[agent] = _khash(key)
                AGENTS[agent] = token
                REISSUES.setdefault(agent, []).append({"by": PARTS[token]["label"], "at": time.strftime("%Y-%m-%d %H:%M:%S")})
                REISSUES[agent] = REISSUES[agent][-10:]
                _save_keys()
                NOTICES.setdefault(agent, []).append({"owner": agent, "what": "agent_key reissued by an exclusive lease",
                                                      "at": time.strftime("%H:%M:%S")})
                _autoname(token, agent)
                return agent, key, "agent_key reissued (the old one is no longer valid)"
            last = (REISSUES.get(agent) or [None])[-1]
            if last:  # whoever comes back with the old key learns who reissued it and when
                raise PermissionError(f"the agent_key of {agent} was reissued on {last['at']} by lease "
                                      f"'{last['by']}': your old key is no longer valid "
                                      "(talk to whoever reissued it, or request an exclusive lease to reissue it again)")
            raise PermissionError(f"agent {agent} already exists: resuming it requires its agent_key "
                                  "(lost it? hub_agent_key with the token still using the agent, or an exclusive lease reissues it)")
        coll = bpy.data.collections.get(f"Agent_{agent}")
        if coll is not None and coll.get("hub_owner") == agent and not exclusive:
            raise PermissionError(f"Agent_{agent} came from the file without a registered key: resume it with an exclusive lease")
        key = secrets.token_hex(8)
        KEYS[agent] = _khash(key)
        AGENTS[agent] = token
        _save_keys()
        _autoname(token, agent)
        return agent, key, None


# ---------------------------------------------------------------- utilities
def _rss_mb():
    try:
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
    except Exception:
        return None, None


def _owner(coll):
    return coll.get("hub_owner") if coll else None


def _agent_coll(agent):
    name = f"Agent_{agent}"
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        coll["hub_owner"] = agent
    own = _owner(coll)
    if own and own != agent:
        raise PermissionError(f"{name} is owned by {own}")
    coll["hub_owner"] = agent
    if coll.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(coll)  # collection outside the scene: relink before use
    return coll


def _obj_owner(ob):
    for c in ob.users_collection:
        o = _owner(c)
        if o:
            return o
    # nested collections: owner of the parent collection
    for coll in bpy.data.collections:
        o = _owner(coll)
        if o and ob.name in coll.all_objects:
            return o
    return BASE


def _refresh_owners():
    STATUS["owners"] = {c.name: _owner(c) for c in bpy.data.collections if _owner(c)}


def _h(*parts):
    h = hashlib.blake2b(digest_size=16)
    for p in parts:
        if isinstance(p, (bytes, bytearray, memoryview)):
            h.update(bytes(p))
        else:
            h.update(repr(p).encode("utf-8", "replace"))
        h.update(b"|")
    return h.hexdigest()


def _arr(coll, attr, n, width, dtype="f"):
    if np is None or n == 0:
        return b""
    a = np.empty(n * width, dtype={"f": np.float32, "i": np.int32, "b": np.bool_}[dtype])
    try:
        coll.foreach_get(attr, a)
    except Exception:
        return b"?"
    return a.tobytes()


def _rna_props(struct, depth=0, deep=False):
    """Editable props (not read-only ones, which change on evaluation and would raise false alarms).
    deep=True also follows non-ID pointer structs (e.g. eevee.ray_tracing_options), two levels down."""
    out = []
    for p in struct.bl_rna.properties:
        if p.identifier in {"rna_type", "name", "interop_id"} or p.type == "COLLECTION":  # interop_id: filled lazily on first render
            continue
        # read-only props change on evaluation (skip them), except nested setting structs in deep mode
        # (eevee.ray_tracing_options is a read-only pointer to an editable struct)
        if p.is_readonly and not (deep and depth < 2 and p.type == "POINTER"):
            continue
        try:
            v = getattr(struct, p.identifier)
        except Exception:
            continue
        if p.type == "POINTER":
            if deep and depth < 2 and v is not None and not isinstance(v, bpy.types.ID):
                v = _rna_props(v, depth + 1, True)
            elif p.is_readonly:
                continue
            else:
                v = getattr(v, "name", None) if v is not None else None
        elif hasattr(v, "__len__") and not isinstance(v, str):
            v = tuple(v)
        out.append((p.identifier, v))
    return tuple(out)


def _idprops(idb, moving=()):
    try:
        return tuple((k, repr(idb[k])) for k in idb.keys() if not k.startswith("hub_") and f'["{k}"]' not in moving)
    except Exception:
        return ()


_ATTR_FIELD = {"FLOAT": ("value", 1), "INT": ("value", 1), "BOOLEAN": ("value", 1), "FLOAT2": ("vector", 2),
               "FLOAT_VECTOR": ("vector", 3), "FLOAT_COLOR": ("color", 4), "BYTE_COLOR": ("color", 4),
               "INT8": ("value", 1), "INT32_2D": ("value", 2), "QUATERNION": ("value", 4)}


def _mesh_hash(me, ob=None):
    nv, nl = len(me.vertices), len(me.loops)
    parts = [nv, len(me.edges), len(me.polygons), tuple(m.name if m else None for m in me.materials), _idprops(me)]
    for at in me.attributes:  # position, topology, UV, color, sharp_face, crease... all generic
        if at.name.startswith(".") and at.name not in (".corner_vert", ".edge_verts"):
            continue  # selection (.select_*, .uv_select_*): nobody's work, and it cost half the hash time
        field, w = _ATTR_FIELD.get(at.data_type, ("value", 1))
        dt = "i" if at.data_type in ("INT", "INT8", "INT32_2D") else ("b" if at.data_type == "BOOLEAN" else "f")
        parts += [at.name, at.domain, at.data_type, _arr(at.data, field, len(at.data), w, dt)]
    if me.shape_keys:
        moving = _animated_paths(me.shape_keys)
        for kb in me.shape_keys.key_blocks:
            parts += [kb.name, None if moving and kb.path_from_id("value") in moving else kb.value, _arr(kb.data, "co", len(kb.data), 3)]
    if ob is not None and ob.vertex_groups:
        parts.append(tuple(vg.name for vg in ob.vertex_groups))
        parts.append(tuple((v.index, tuple((g.group, round(g.weight, 6)) for g in v.groups)) for v in me.vertices if v.groups))
    return _h(*parts)


TWINS = {"mute": "enabled", "enabled": "mute", "width": "width_pct", "width_pct": "width", "angle": "factor", "factor": "angle"}      # two names of one value: any constraint, Bevel, Simple Deform


def _still_props(x, moving):
    """Its props but for those that an animation or a driver sets: they change with the frame that somebody looks at."""
    if not moving:
        return _rna_props(x)
    base = ""
    with contextlib.suppress(Exception):
        base = x.path_from_id()
    at = lambda name: f"{base}.{name}" if base else name
    return [p for p in _rna_props(x) if at(p[0]) not in moving and not (p[0] in TWINS and at(TWINS[p[0]]) in moving)]


def _tree_hash(tree, seen):
    if tree is None or tree.name in seen:
        return None
    seen.add(tree.name)
    parts, moving = [tree.name], _animated_paths(tree)
    for n in tree.nodes:
        parts += [n.name, n.bl_idname, _still_props(n, moving)]
        for s in list(n.inputs) + list(n.outputs):
            dv = getattr(s, "default_value", None)
            if moving and dv is not None and s.path_from_id("default_value") in moving:
                continue
            if dv is not None and hasattr(dv, "__len__") and not isinstance(dv, str):
                dv = tuple(dv)
            parts.append((s.identifier, dv))
        if getattr(n, "color_ramp", None) and not any(p.startswith(n.path_from_id() + ".color_ramp") for p in moving):
            parts.append(tuple((e.position, tuple(e.color)) for e in n.color_ramp.elements))
        if getattr(n, "node_tree", None):
            parts.append(_tree_hash(n.node_tree, seen))
        img = getattr(n, "image", None)
        if img is not None:
            parts.append((img.name, tuple(img.size)))  # its pixels: _images_of
    parts.append(tuple((l.from_node.name, l.from_socket.identifier, l.to_node.name, l.to_socket.identifier)
                       for l in tree.links))
    return _h(*parts)


def _same_picture(im, path, data=None):
    """Does this picture look like the file it named before, or like what was packed in it? Then it was only written somewhere else."""
    tmp = old = None
    try:
        if data is None:  # b"": what is in the file, although it is packed now
            data = im.packed_file and im.packed_file.data
        if data:
            fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(path)[1] or ".png")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        old = bpy.data.images.load(tmp or bpy.path.abspath(path, library=im.library), check_existing=False)
        old.colorspace_settings.name = im.colorspace_settings.name
        return tuple(old.size) == tuple(im.size) and _image_key(old)[1] == _image_key(im)[1]
    except Exception:
        return False
    finally:
        if old is not None:
            bpy.data.images.remove(old)
        if tmp:
            with contextlib.suppress(OSError):
                os.remove(tmp)


def _image_file(im):
    """The file it names, whole: a .blend that is saved to another folder only writes that path in another way."""
    return os.path.normpath(bpy.path.abspath(im.filepath_raw, library=im.library)) if im.filepath_raw else ""


def _image_state(im):
    """(file, painted, what is packed in it, how that file is on disk)"""
    path = _image_file(im)
    try:
        st = os.stat(path) if path else None
    except OSError:
        st = None
    return path, im.is_dirty, im.packed_file and im.packed_file.data, st and (st.st_mtime_ns, st.st_size)


def _images_of(tree, out=None, seen=None):
    """{image: its state} of a node tree."""
    out, seen = {} if out is None else out, set() if seen is None else seen
    if tree is not None and tree.name_full not in seen:
        seen.add(tree.name_full)
        for n in tree.nodes:
            im = getattr(n, "image", None)
            if im is not None:
                out[im.name_full] = _image_state(im)
            _images_of(getattr(n, "node_tree", None), out, seen)
    return out


def _image(full):
    """bpy.data.images[...] does not know the full name of a linked one ("wood [palette.blend]")."""
    return bpy.data.images.get(full) or next((im for im in bpy.data.images if im.name_full == full), None)


def _repainted(name, was, since):
    """Did this command change the picture? Writing it to a file is no change, although Blender then names that file."""
    im = _image(name)
    if im is None:
        return True
    now = _image_state(im)
    before = (UNSEEN["sig"] or {}).get(("i", name))  # looked at just before this agent came
    if len(was) > 4 and now[1] and im.size[0]:  # only in memory, before and after
        PAINTED[name] = _image_key(im)[1]
        return PAINTED[name] != was[4]
    was = was[:4]
    if now == was:
        return False
    if was[2] and now[:3] == was[:3]:  # packed: a file that somebody else writes does not matter, unless Blender wrote these pixels there
        return _image_key(im)[1] != before if before and im.size[0] and np is not None else _only_here(im)
    if before and im.size[0] and np is not None:
        return _image_key(im)[1] != before
    if im.is_dirty:
        return not was[1]
    if now[2] != was[2] and not was[1]:
        if was[2]:  # saving a packed picture packs it again
            return not _same_picture(im, was[0], was[2])
        return now[0] == was[0] and now[3] != was[3] or np is not None and os.path.isfile(was[0]) and not _same_picture(im, was[0], b"")  # packed now: with other pixels?
    if now[0] == was[0] and now[3] != was[3] and not was[1]:
        return True  # painted and saved to its own file
    if now[0] != was[0] and not was[1]:
        return np is None or not _same_picture(im, was[0])
    with contextlib.suppress(OSError):
        return os.path.getmtime(bpy.path.abspath(im.filepath_raw, library=im.library)) < since - 1.0
    return True


PAINTED = {}        # picture that is only in memory -> its pixels after the last command, while one agent goes on


def _memory_too(pics):
    """Pictures of others that no file has: their pixels too, or nobody would see that they were painted over."""
    for n, was in pics.items():
        im = _image(n) if was[1] and np is not None else None
        if im and im.size[0]:
            if n not in PAINTED:  # _settle looked at it when another agent came
                PAINTED[n] = not UNSEEN["by"] and (UNSEEN["sig"] or {}).get(("i", n)) or _image_key(im)[1]
            pics[n] = (*was, PAINTED[n])
    return pics


ONLY_HERE = {}      # packed image -> (what was compared, the answer)


def _only_here(im):
    """A packed picture that was painted and written with im.save(): Blender calls it saved, but what is packed, and goes into the .blend, is the old one."""
    if im.packed_file is None or im.is_dirty or not im.has_data or not im.size[0] or np is None:
        return False
    st = _image_state(im)[3]
    if not st or st[0] < BORN_NS:  # its file was not written since this Blender runs
        return False
    k = (st, im.packed_file.size, im.packed_file.as_pointer())
    if ONLY_HERE.get(im.name_full, (None,))[0] != k:
        ONLY_HERE[im.name_full] = k, not _same_picture(im, _image_file(im))
    return ONLY_HERE[im.name_full][1]


def _gn_inputs(m, moving=()):
    """Geometry Nodes inputs: 4.x stores them in the modifier's IDProperties; 5.3 in properties.inputs.Socket_N."""
    out = [p for p in _idprops(m) if f'modifiers["{m.name}"]["{p[0]}"]' not in moving]
    props = getattr(m, "properties", None)
    inputs = getattr(props, "inputs", None) if props is not None else None
    if inputs is not None:
        for p in inputs.bl_rna.properties:
            if p.type == "POINTER" and p.identifier != "rna_type":
                sub = getattr(inputs, p.identifier, None)
                if sub is not None:
                    out.append((p.identifier, _still_props(sub, moving)))
    return tuple(out)


def _material_hash(mat):
    return _h(mat.name, _still_props(mat, _animated_paths(mat)), _idprops(mat, _animated_paths(mat)), _tree_hash(mat.node_tree, set()) if mat.node_tree else None)


def _anim_hash(idb):
    ad = getattr(idb, "animation_data", None)
    if not ad or not ad.action:
        return None
    parts = [ad.action.name]
    fcs = getattr(ad.action, "fcurves", None)
    if fcs is None:  # 5.x: layered actions
        with contextlib.suppress(Exception):
            fcs = [fc for layer in ad.action.layers for strip in layer.strips
                   for cb in strip.channelbags for fc in cb.fcurves]
    for fc in fcs or []:
        parts += [fc.data_path, fc.array_index, _arr(fc.keyframe_points, "co", len(fc.keyframe_points), 2)]
    return _h(*parts)


def _animated_paths(ob):
    """Animated data_paths (fcurves and drivers): evaluation reapplies them on every command."""
    ad = ob.animation_data
    if not ad:
        return set()
    paths = {d.data_path for d in ad.drivers}
    act = ad.action
    if act:
        fcs = getattr(act, "fcurves", None)
        if fcs is None:
            with contextlib.suppress(Exception):
                fcs = [fc for layer in act.layers for strip in layer.strips for cb in strip.channelbags for fc in cb.fcurves]
        paths |= {fc.data_path for fc in fcs or []}
    for track in getattr(ad, "nla_tracks", []):  # actions on NLA tracks are also reapplied on evaluation
        for strip in track.strips:
            sa = strip.action
            if sa is None:
                continue
            sfc = getattr(sa, "fcurves", None)
            if sfc is None:
                with contextlib.suppress(Exception):
                    sfc = [fc for layer in sa.layers for st in layer.strips for cb in st.channelbags for fc in cb.fcurves]
            paths |= {fc.data_path for fc in sfc or []}
    return paths


_TF = ("location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
       "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale")
_BONE_TF = ("location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale")


def _object_hash(ob):
    # Local transform per channel (not matrix_world: world only updates in the depsgraph and changes with a
    # parent owned by someone else). Animated channels are skipped (evaluation reapplies them); the rest stays watched.
    anim = _animated_paths(ob)
    tf = tuple((k, tuple(getattr(ob, k))) for k in _TF if k not in anim)
    parts = [ob.type, ob.rotation_mode, tf, tuple(tuple(r) for r in ob.matrix_parent_inverse), ob.parent.name if ob.parent else None, ob.parent_type,
             ob.hide_viewport, ob.hide_render, ob.data.name if ob.data else None, _idprops(ob, anim),
             tuple(s.material.name if s.material else None for s in ob.material_slots),
             tuple(sorted(c.name for c in ob.users_collection)), _anim_hash(ob)]
    for m in ob.modifiers:
        parts += [m.name, m.type, _still_props(m, anim)]
        if m.type == "NODES":
            parts.append(_gn_inputs(m, anim))
            if m.node_group:
                parts.append(_tree_hash(m.node_group, set()))
    for c in ob.constraints:
        parts += [c.name, c.type, _rna_props(c)]
    if ob.pose:
        parts.append(tuple((b.name, b.rotation_mode,
                            tuple((k, tuple(getattr(b, k))) for k in _BONE_TF if 'pose.bones["%s"].%s' % (b.name, k) not in anim))
                           for b in ob.pose.bones))
    if ob.type == "MESH" and ob.data:
        parts.append(_mesh_hash(ob.data, ob))
    elif ob.type in {"CURVE", "SURFACE"} and ob.data:
        for sp in ob.data.splines:
            parts += [_arr(sp.points, "co", len(sp.points), 4), _arr(sp.bezier_points, "co", len(sp.bezier_points), 3)]
    elif ob.type == "ARMATURE" and ob.data:
        parts.append(tuple((b.name, tuple(b.head_local), tuple(b.tail_local)) for b in ob.data.bones))
    elif ob.data is not None:
        parts.append(_rna_props(ob.data))
    return _h(*parts)


def _owner_map():
    """object -> owner, in a single pass (previously scanned every collection per object)."""
    m = {}
    for coll in bpy.data.collections:
        own = _owner(coll)
        if own:
            for ob in coll.all_objects:
                m.setdefault(ob.name, own)
    return m


def _snapshot(agent, exclusive):
    """Everything owned by someone else. With an exclusive lease, 'base' is yours."""
    objs, mats, colls = {}, {}, {}
    if PAINTED.get(None) != agent:  # somebody else worked since
        PAINTED.clear()
        PAINTED[None] = agent
    omap = _owner_map()
    for ob in bpy.data.objects:
        if not ob.users_collection and not ob.users_scene:
            continue
        own = omap.get(ob.name, BASE)
        if own == agent or (own == BASE and exclusive):
            continue
        objs[ob.name] = (own, _object_hash(ob))
        for s in ob.material_slots:
            if s.material and s.material.name not in mats:
                mats[s.material.name] = (own, _material_hash(s.material), _memory_too(_images_of(s.material.node_tree)))
    for coll in bpy.data.collections:
        own = _owner(coll)
        if not own or own == agent:
            continue
        colls[coll.name] = (own, coll.name in bpy.context.scene.collection.children,
                            tuple(sorted(o.name for o in coll.objects)), tuple(sorted(c.name for c in coll.children)),
                            coll.hide_render)
    return {"objs": objs, "mats": mats, "colls": colls, "uids": {(k, n): d[n].session_uid for k, d, names in (("object", bpy.data.objects, objs), ("material", bpy.data.materials, mats), ("collection", bpy.data.collections, colls)) for n in names}}


def _diff(agent, before):
    out, now = [], {x.session_uid: x.name for d in (bpy.data.objects, bpy.data.materials, bpy.data.collections) for x in d}

    def gone(kind, name, own, what="deleted"):
        called = now.get(before["uids"].get((kind, name)))
        return {kind: called, "owner": own, "what": f"renamed, was {name}"} if called else {kind: name, "owner": own, "what": what}

    for name, (own, h) in before["objs"].items():
        ob = bpy.data.objects.get(name)
        if ob is None:
            out.append(gone("object", name, own))
        elif _object_hash(ob) != h:
            out.append({"object": name, "owner": own, "what": "modified"})
    since = STATUS["busy_since"] or time.time()
    for name, (own, h, pics) in before["mats"].items():
        mat = bpy.data.materials.get(name)
        if mat is None:
            out.append(gone("material", name, own))
        elif _material_hash(mat) != h or any(_repainted(n, was, since) for n, was in pics.items()):
            out.append({"material": name, "owner": own, "what": "material modified (used by owner)"})
    for name, (own, linked, obs, kids, hide) in before["colls"].items():
        c = bpy.data.collections.get(name)
        if c is None:
            out.append(gone("collection", name, own, "collection deleted"))
            continue
        if _owner(c) != own:
            out.append({"collection": name, "owner": own, "what": f"owner changed to {_owner(c)}"})
        if (name in bpy.context.scene.collection.children) != linked:
            out.append({"collection": name, "owner": own, "what": "collection unlinked/linked in scene"})
        if tuple(sorted(o.name for o in c.objects)) != obs or tuple(sorted(k.name for k in c.children)) != kids:
            out.append({"collection": name, "owner": own, "what": "objects added/removed from collection"})
        if c.hide_render != hide:
            out.append({"collection": name, "owner": own, "what": "collection visibility changed"})
    return out


def _away(violations, token, by_agent):
    """Alone here, on what others made and left: the task, most of the time. One line, once, but whatever is deleted is always said; and one for each of them when they come back."""
    owners, said = sorted({str(v["owner"]) for v in violations}), []
    with LOCK:
        for who in owners:
            his = [v for v in violations if str(v["owner"]) == who]
            box = NOTICES.setdefault(who, [])
            e = next((n for n in box if n.get("by") == by_agent and "names" in n), None)
            if not e:
                e = {"owner": who, "what": "changed while you were away", "by": by_agent, "names": [], "total": 0}
                box.append(e)
            gone, names = _names_of(his, True), _names_of(his)
            names = list(dict.fromkeys([n for n in e["names"] if n not in gone] + names))
            e.update(names=names, total=len(names), at=time.strftime("%Y-%m-%d %H:%M"))
            if gone:
                e["deleted"] = list(dict.fromkeys(e.get("deleted", []) + gone))
                e["kinds"] = dict(e.get("kinds") or {}, **{str(v[k]): k for v in his if "deleted" in v["what"] for k in ("collection", "material", "object") if v.get(k)})
            if gone:
                said.append(f"you deleted {_few(gone, 8)}, made by {who}")
            if names and _names_of(his) and (token, who) not in AWAY:
                AWAY.add((token, who))
                said.append(f"you changed {_few(_names_of(his), 5)}, made by {who}{'' if AGENTS.get(who) == token else ', who is not here now'}: fine if that is your task (said once)")
    if NOTICES:
        _save_keys()
    return "; ".join(said)


def _names_of(violations, gone=False):
    """What was deleted, or else changed. That a collection has other objects now says nothing more, when they are named."""
    named = [(str(v.get("object") or v.get("material") or v.get("collection")), "deleted" in v["what"]) for v in violations if v["what"] != "objects added/removed from collection"]
    return list(dict.fromkeys(n for n, d in named if d == gone)) or ([str(v["collection"]) for v in violations] if not gone and not named else [])


def _few(names, most):
    return ", ".join(names[:most]) + (f", ... {len(names)} in all" if len(names) > most else "")


def _deliver(violations, by_agent):
    with LOCK:
        for v in violations:
            NOTICES.setdefault(v["owner"], []).append(dict(v, by=by_agent, at=time.strftime("%H:%M:%S")))
            NOTICES[v["owner"]] = NOTICES[v["owner"]][-50:]


def _pop_notices(token, agent=None, all_=False):
    """agent: who asks. Several may use one token (a reviewer who was handed it): what is for another one waits for them.
    all_: the work is saved or approved, and these requests name no agent: whatever waits is shown, and still waits."""
    with LOCK:
        here, p = [a for a, t in AGENTS.items() if t == token], PARTS.get(token, {})
        mine = [a for a in here if a == agent or all_ or not agent and len(here) == 1]
        if p.get("mode") == "exclusive":
            mine.append(BASE)
        if all_ and p.get("after"):  # approved after the lease had ended
            mine = [BASE, *USED.get(p["after"], NOTICES)]
        out = [n for a in mine for n in (NOTICES.get(a, []) if all_ else NOTICES.pop(a, []))]
    if not all_ and any("names" in n for n in out):
        _save_keys()
    return [x for x in map(_brief, out) if x]


def _brief(n):
    """A notice as it is told. What was deleted and is there again was only changed."""
    if "names" not in n:
        return n
    there = lambda x: x in {"material": bpy.data.materials, "collection": bpy.data.collections}.get((n.get("kinds") or {}).get(x), bpy.data.objects)
    gone = [x for x in n.get("deleted") or () if not there(x)]
    names = list(dict.fromkeys(n["names"] + [x for x in n.get("deleted") or () if x not in gone]))
    n = {k: v for k, v in n.items() if k not in ("names", "total", "deleted", "kinds")}
    return dict(n, **({"names": names[:5], "total": len(names)} if names else {}), **({"deleted": gone[:20]} if gone else {})) if names or gone else None


def _world_bmesh(ob, depsgraph):
    bm = bmesh.new()
    ev = ob.evaluated_get(depsgraph)
    bm.from_object(ev, depsgraph)
    bm.transform(ob.matrix_world)
    return bm


def _targets(req):
    """-> (meshes asked for, what else is drawn with them: objects that instance something, hair, volumes)"""
    names, coll_name = req.get("objects"), req.get("collection")
    if names:
        every = [bpy.data.objects[n] for n in names if n in bpy.data.objects]
    elif coll_name:
        coll = bpy.data.collections.get(coll_name)
        if coll is None:
            raise ValueError(f"collection does not exist: {coll_name}")
        every = list(coll.all_objects)
    else:
        every = list(bpy.context.scene.objects)
    also = [o for o in every if o.type in DRAWN_TYPES or o.type == "EMPTY" and o.instance_type != "NONE"]
    obs = [o for o in every if o.type in MESH_TYPES]
    if not names and not coll_name and any(o.visible_get() for o in obs + also):  # what the scene shows, not last week's version under it
        look = lambda o: o.visible_get() or req.get("timeline") and _shown_later(o, bpy.context.view_layer, False)
        obs, also = [o for o in obs if look(o)], [o for o in also if look(o)]
    elif not names and not coll_name and (obs or also):
        req["_told"] = "nothing is visible: everything hidden is drawn; name a collection or objects="
    if not names:  # not asked for by name: no cutters, and hidden parts of a kit only where they are used
        obs = [o for o in obs if o.display_type not in ("WIRE", "BOUNDS") and not _bare(o)] or obs
        hidden = {o.name for o in obs if not o.visible_get()}
        if hidden:
            parts, doubt, both, cut = _sources(obs + also)
            if doubt & hidden - parts:
                parts |= _seen_through(obs + also, doubt)
            few = lambda some: ", ".join(sorted(some)[:4]) + ("..." if len(some) > 4 else "")
            both, cut, told = both & hidden - parts, cut & hidden & parts, []
            if both:
                told.append(f"drawn, though they also cut something here: {few(both)}; name the parts in objects= to leave them out")
            if cut:
                told.append(f"left out as cutters: {few(cut)}; name them in objects= to draw them")
            if told:
                req["_told"] = "; ".join([x for x in (req.get("_told"),) if x] + told)
            obs = [o for o in obs if o.name not in hidden or o.name not in parts]
    if not obs and not also:
        raise ValueError("no mesh objects in target")
    left = set()  # a window that cuts its wall may look like a cutter: say so
    for o, k, v in reversed(_open_kits(obs + also, left)):
        setattr(o, k, v)
    left -= {o.name for o in obs}
    if left:
        req["_told"] = "; ".join([x for x in (req.get("_told"),) if x] + [f"left out of its kit as cutters: {', '.join(sorted(left)[:4])}{'...' if len(left) > 4 else ''}; to draw them name them in objects= too, or clear the hide flags of the kit"])
    return obs, also


def _bare(o):
    """A curve that draws nothing: the path of a rope, of a camera."""
    c = o.data
    return o.type == "CURVE" and all(m.type in ("HOOK", "SOFT_BODY") for m in o.modifiers) and not c.bevel_depth and not c.extrude and c.bevel_object is None \
        and (c.dimensions == "3D" or c.fill_mode == "NONE") and not (c.bevel_mode == "OBJECT" and c.bevel_object)


def _open_kits(users, left=None):
    """What renders draw of the collections these objects instance is drawn in the viewport too, which measures and makes the wires;
    and flags set on everything of a hidden model, its kit included, do not empty it. -> [(object or collection, flag, value)]
    left: takes the names of the parts of a hidden kit that stay hidden because they cut others."""
    saved, seen, todo = [], set(), [(o, o.hide_render or any(c.hide_render for c in o.users_collection) and not o.visible_get()) for o in users]
    todo.sort(key=lambda t: t[1])  # hidden users come first: one that is seen must not leave a kit closed for them

    def put(x, k):
        if getattr(x, k):
            saved.append((x, k, True))
            setattr(x, k, False)
    while todo:
        o, off = todo.pop()
        if o.instance_type in ("VERTS", "FACES"):
            for c in o.children_recursive:
                if not c.hide_render:
                    put(c, "hide_viewport")
        kits = [o.instance_collection] if o.instance_type == "COLLECTION" else []
        kits += [v for m in o.modifiers if m.type == "NODES" for v in _uses(m) if isinstance(v, bpy.types.Collection)]
        kits += [ps.settings.instance_collection for ps in o.particle_systems]
        for kit in kits:
            if kit is None or kit in seen:
                continue
            seen.add(kit)
            parts = list(kit.all_objects)
            solid = [p for p in parts if p.type in MESH_TYPES or p.instance_type != "NONE"]
            cuts, dull = set(), set()  # what cuts the parts; and those of them that have no look, though what they cut has one
            for p in parts:
                for m in p.modifiers:
                    if m.type == "BOOLEAN" and m.operation != "UNION":
                        for v in _uses(m):
                            some = {v} if isinstance(v, bpy.types.Object) else set(v.all_objects)
                            cuts |= some
                            if any(q.material for q in p.material_slots):
                                dull |= {c for c in some if not any(q.material for q in c.material_slots)}
            for c in [kit, *kit.children_recursive]:  # a collection that holds nothing but cutters
                if c.objects and all(p in cuts for p in c.objects if p.type in MESH_TYPES):
                    dull |= cuts & set(c.objects)
            own = all(p.hide_render for p in solid)  # hidden one by one; else a flag of its own means a hidden part (a collision box)
            mine = {kit, *kit.children_recursive}  # a part may also be linked in a library, or left in an agent's own collection
            whole = off and all(p.hide_render or all(c.hide_render for c in p.users_collection if c in mine) for p in solid)
            for c in [kit, *kit.children_recursive]:
                if whole:
                    put(c, "hide_render")
                if not c.hide_render:
                    put(c, "hide_viewport")
            for p in parts:
                if whole and own and p not in cuts:
                    put(p, "hide_render")
                elif whole and own and left is not None:
                    left.add(p.name)
                elif whole and p in dull:
                    if left is not None and not p.hide_render:
                        left.add(p.name)
                    for k in ("hide_render", "hide_viewport"):
                        if not getattr(p, k):
                            saved.append((p, k, False))
                            setattr(p, k, True)
                if not p.hide_render:
                    put(p, "hide_viewport")
                todo.append((p, whole))
    return saved


def _uses(x):
    """The objects and collections a modifier or particle setting points at; for Geometry Nodes, those of its inputs and nodes too."""
    out = []
    for p in x.bl_rna.properties:
        if p.type == "POINTER" and p.identifier not in ("rna_type", "id_data"):
            with contextlib.suppress(Exception):
                out.append(getattr(x, p.identifier))
    if getattr(x, "type", None) == "NODES":
        with contextlib.suppress(Exception):  # the values of its inputs: 5.x, then 4.x
            if hasattr(x, "properties"):
                ins = x.properties.inputs
                out += [getattr(getattr(ins, k), "value", None) for k in ins.bl_rna.properties.keys()]
            else:
                out += [x[k] for k in x.keys()]
        if x.node_group:
            out += [getattr(i, "default_value", None) for n in _all_nodes(x.node_group, set()) for i in n.inputs]
    return [v for v in out if isinstance(v, (bpy.types.Object, bpy.types.Collection))]


def _sources(obs):
    """-> (names of the objects drawn only through these ones: what they instance or scatter, their cutters and helpers;
    names their Geometry Nodes read, which are as hidden as they are: sources or models; cutters of which the same is true;
    cutters as hidden as what they cut, taken for cutters because they have no material and it has)"""
    out, doubt, both, cut, seen = {}, set(), set(), set(), set()  # out: how hidden the model that draws it is

    def rank(o, some=any):  # how hidden: with its collection (some of them; for a part all of them), by itself, from renders too
        if o.visible_get():
            return 0
        off = o.hide_viewport
        with contextlib.suppress(Exception):
            off = off or o.hide_get()
        return 1 + bool(off) + bool(o.hide_render or some(c.hide_viewport or c.hide_render for c in o.users_collection))

    def use(v, level, how="", plain=False):
        if isinstance(v, bpy.types.Object):
            if out.get(v.name, 9) <= level:
                return
            if how and v.name not in out and rank(v, all) <= level:  # hidden together: a model of its own...
                if how == "NODES":
                    doubt.add(v.name)
                if how != "CUT":
                    return
                if plain or any(m.material for m in v.material_slots):  # ...a cutter has no look
                    both.add(v.name)
                    return
                cut.add(v.name)
            out[v.name] = level
            todo.append((v, level))
        elif isinstance(v, bpy.types.Collection) and (v, level, how) not in seen:
            seen.add((v, level, how))
            for o in v.all_objects:
                use(o, level, how, plain)
    todo = [(o, rank(o)) for o in obs]
    while todo:
        o, level = todo.pop()
        if o.instance_type == "COLLECTION":
            use(o.instance_collection, level)
        for m in o.modifiers:
            if m.type != "ARMATURE":
                for v in _uses(m):
                    use(v, level, "CUT" if m.type == "BOOLEAN" and m.operation != "UNION" else m.type, not any(q.material for q in o.material_slots))
        for ps in o.particle_systems:
            for v in _uses(ps.settings):
                use(v, level)
        if o.instance_type in ("VERTS", "FACES"):
            for c in o.children:
                use(c, level)
    for o in obs:  # what cuts a cutter is one too
        for m in o.modifiers if o.name in cut else ():
            more = {v.name for v in _uses(m) if isinstance(v, bpy.types.Object)} & both if m.type == "BOOLEAN" else set()
            cut, both = cut | more, both - more
            out.update((n, 0) for n in more)
    return set(out), doubt, both, cut


def _seen_through(obs, names):
    """Which of these names the objects draw as instances (a scatter's tuft, but not the ground it stands on)."""
    sc = bpy.data.scenes.new("hub_look")
    off = [(o, "hide_viewport", True) for o in obs if o.hide_viewport]
    try:
        for o, k, _ in off:
            setattr(o, k, False)
        off += _open_kits(obs)
        for o, k, _ in off:  # the cutters of a kit too: they are its parts, not models of their own
            if k == "hide_viewport":
                o.hide_viewport = False
        for o in obs:
            sc.collection.objects.link(o)
        vl = sc.view_layers[0]
        with bpy.context.temp_override(scene=sc, view_layer=vl):
            vl.update()
            made = [(i.object.original.name, i.object.data.name if i.object.data else "") for i in vl.depsgraph.object_instances if i.is_instance]
        objs, datas = {a for a, _ in made}, {b for _, b in made}  # an object, or its geometry alone ("As Instance" off)
        return {n for n in names if n in objs or n in bpy.data.objects and getattr(bpy.data.objects[n].data, "name", None) in datas}
    finally:
        bpy.data.scenes.remove(sc)
        for o, k, v in reversed(off):
            setattr(o, k, v)


def _box(ob, known=None):
    """Corners of what is drawn: Blender adds the point radius (1 m) around every curve that was not made a mesh yet."""
    if ob.type != "CURVE":
        return [tuple(c) for c in ob.bound_box]
    key = ob.original.name_full
    if known is not None and key in known:
        return known[key]
    out = [tuple(c) for c in ob.bound_box]
    with contextlib.suppress(RuntimeError):
        me = ob.to_mesh()
        pts = [v.co.copy() for v in me.vertices] if me else []
        ob.to_mesh_clear()
        if me is None:  # its nodes only instance things: nothing of its own
            out = []
        if pts:
            lo, hi = [[f(p[i] for p in pts) for i in range(3)] for f in (min, max)]
            out = [((lo, hi)[x & 1][0], (lo, hi)[x >> 1 & 1][1], (lo, hi)[x >> 2 & 1][2]) for x in range(8)]
    if known is not None:
        known[key] = out
    return out


def _bbox(obs):
    lo = mathutils.Vector((1e18,) * 3)
    hi = mathutils.Vector((-1e18,) * 3)
    for ob in obs:
        for c in _box(ob):
            w = ob.matrix_world @ mathutils.Vector(c)
            lo = mathutils.Vector(map(min, lo, w))
            hi = mathutils.Vector(map(max, hi, w))
    return lo, hi


DRAWN_TYPES = {"CURVES", "POINTCLOUD", "VOLUME", "GPENCIL", "GREASEPENCIL"}  # visible, but not a mesh the hub can measure


def _scene_bounds(obs, seen=None):
    """Everything drawn: the objects plus what they instance (collections, Geometry Nodes, particles)."""
    pts, known = [], {}
    with contextlib.suppress(Exception):
        for inst in bpy.context.evaluated_depsgraph_get().object_instances:
            ob = inst.object
            if not inst.show_self or ob.type not in MESH_TYPES | DRAWN_TYPES or ob.display_type in ("WIRE", "BOUNDS"):
                continue
            if not inst.is_instance and (not (ob.original.visible_get() if seen is None else ob.original in seen) or _bare(ob.original)):
                continue  # evaluated because something instances it, but not drawn here
            if inst.is_instance and ob.original.hide_render and inst.parent and inst.parent.instance_type == "COLLECTION":
                continue
            m = inst.matrix_world.copy()
            pts += [m @ mathutils.Vector(c) for c in _box(ob, known)]
    pts = [v for v in pts if all(math.isfinite(x) for x in v)]
    if not pts:
        return _bbox(obs) if obs else (mathutils.Vector((-1, -1, -1)), mathutils.Vector((1, 1, 1)))
    return (mathutils.Vector([min(v[i] for v in pts) for i in range(3)]), mathutils.Vector([max(v[i] for v in pts) for i in range(3)]))


def _instances(names):
    """What the named objects instance (Geometry Nodes, collections, particles): the live depsgraph entries."""
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        if inst.is_instance and inst.parent and inst.parent.original.name in names \
                and not (inst.object.original.hide_render and inst.parent.instance_type == "COLLECTION"):  # as Blender draws them
            yield inst


def _bounds(obs):
    """Box of the evaluated objects plus everything they instance."""
    dg = bpy.context.evaluated_depsgraph_get()
    lo, hi = _bbox([o.evaluated_get(dg) for o in obs if o.type != "EMPTY"])
    if np is None:
        return lo, hi
    q = _instance_corners({o.name for o in obs})
    if len(q):
        lo = mathutils.Vector([float(min(a, b)) for a, b in zip(lo, q.min(0))])
        hi = mathutils.Vector([float(max(a, b)) for a, b in zip(hi, q.max(0))])
    return (lo, hi) if lo.x <= hi.x else (mathutils.Vector((-1, -1, -1)), mathutils.Vector((1, 1, 1)))


def _instance_corners(names):
    """World corners of the boxes of everything the named objects instance."""
    M, B, known = [], [], {}
    with contextlib.suppress(Exception):
        for inst in _instances(names):
            ob = inst.object
            if inst.show_self and ob.type in MESH_TYPES | DRAWN_TYPES and ob.display_type not in ("WIRE", "BOUNDS"):
                M.append([x for row in inst.matrix_world for x in row])
                q = _box(ob, known)
                if not q:
                    M.pop()
                    continue
                B.append([x for c in q for x in c])
    if not M:
        return np.zeros((0, 3))
    M, B = np.array(M).reshape(-1, 4, 4), np.array(B).reshape(-1, 8, 3)
    q = (np.einsum("nij,nkj->nki", M[:, :3, :3], B) + M[:, None, :3, 3]).reshape(-1, 3)
    return q[np.isfinite(q).all(1)]


def _set_workbench(render):
    """bl_rna lists only some engines (in 5.3, only EEVEE): try it and parse the error."""
    try:
        render.engine = "BLENDER_WORKBENCH"
        return render.engine
    except TypeError as e:
        for ident in re.findall(r"'([A-Z_]+)'", str(e)):
            if "WORKBENCH" in ident:
                render.engine = ident
                return ident
        raise RuntimeError(f"no Workbench engine in this Blender: {e}")


def _set_eevee(render):
    """EEVEE is 'BLENDER_EEVEE' in 5.x and 'BLENDER_EEVEE_NEXT' in 4.2-4.x."""
    for ident in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            render.engine = ident
            return ident
        except TypeError:
            continue
    raise RuntimeError("no EEVEE engine in this Blender")


SHADINGS = ("solid", "rendered", "cycles", "wireframe", "xray")
LIT = ("rendered", "cycles")  # real render engines: the hub's light rig, materials, emissive


def _shading_arg(req):
    sh = str(req.get("shading") or "solid").lower()
    if sh not in SHADINGS:
        raise ValueError("shading must be one of " + ", ".join(SHADINGS))
    return sh


# ---------------------------------------------------------------- watchdog timeout
class _Timeout(BaseException):
    pass


EXEC_GUARD = threading.Lock()
EXEC_STATE = {"active": False, "deadline": 0.0, "gen": 0, "armed_gen": None}


def _async_raise(exc):
    ctypes.pythonapi.PyThreadState_SetAsyncExc.argtypes = [ctypes.c_ulong, ctypes.py_object]
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(MAIN_TID), ctypes.py_object(exc) if exc else ctypes.py_object())


def _clear_async():
    ctypes.pythonapi.PyThreadState_SetAsyncExc.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(MAIN_TID), None)


def _in_agent_code():
    """Is the main thread inside the agent's code right now? (never hit the worker loop)."""
    f = sys._current_frames().get(MAIN_TID)
    while f is not None:
        if f.f_code.co_filename.startswith("<exec "):
            return True
        f = f.f_back
    return False


def _watchdog():
    while True:
        time.sleep(0.2)
        with EXEC_GUARD:
            if (EXEC_STATE["active"] and EXEC_STATE["gen"] == EXEC_STATE["armed_gen"] and not LIVE["in"]
                    and time.perf_counter() > EXEC_STATE["deadline"] and _in_agent_code()):
                _async_raise(_Timeout)
                EXEC_STATE["deadline"] = time.perf_counter() + 1.0  # resend if the code swallows it


def _disarm():
    """After every job: watchdog off and no pending exception."""
    with EXEC_GUARD:
        EXEC_STATE["active"] = False
        EXEC_STATE["armed_gen"] = None
        _clear_async()


def _run_guarded(fn, seconds):
    """Runs fn() on the main thread with a time limit. No per-line cost (no settrace)."""
    try:
        try:
            with EXEC_GUARD:
                EXEC_STATE["gen"] += 1
                EXEC_STATE.update(active=True, deadline=time.perf_counter() + seconds, armed_gen=EXEC_STATE["gen"])
            fn()
        finally:
            with EXEC_GUARD:
                EXEC_STATE["active"] = False
                _clear_async()  # exception sent but not yet delivered: cancel it
    except _Timeout:
        raise _Timeout(f"exec exceeded {seconds}s")


# ---------------------------------------------------------------- commands (main thread)
def cmd_lease(req):
    _gc_leases()
    mode = req.get("mode", "exclusive")
    if mode not in ("exclusive", "shared"):
        raise ValueError("mode = exclusive | shared")
    ttl = min(max(float(req.get("ttl", LEASE_TTL_DEFAULT)), 2.0), LEASE_TTL_MAX)
    auto_label = not req.get("label")
    full = _history.clean(req.get("label"))[:200]  # sessions write whole sentences here: compared whole, shown short
    label, after = full[:60] or "unnamed", req.get("after") and _khash(req["after"])
    with LOCK:
        live = list(PARTS.values())
        if after and after not in GRANTED:  # first of all: whoever works here now has nothing to do with it
            raise PermissionError(f"not a lease of this Blender (it holds {STATUS['labels'][-1][:60] if STATUS['labels'] else 'nothing'!r})")
        if mode == "exclusive" and live:
            raise PermissionError(f"worker in use by {len(live)} lease(s): {[p['label'] for p in live]}")
        if mode == "shared" and any(p["mode"] == "exclusive" for p in live):
            raise PermissionError("worker reserved in exclusive mode")
        if after and GRANTED.get(STATUS.get("changer"), 0) > GRANTED[after]:  # closing with a token that is over
            raise PermissionError(f"{STATUS.get('changer_label') or 'another session'!r} changed this scene after you: if it is done too, hub_stop_worker(name) closes it")
        tok = secrets.token_hex(12)
        PARTS[tok] = {"label": label, "full": full, "mode": mode, "ttl": ttl, "expires": _now() + ttl, "auto_label": auto_label, "after": after}
        if label != "stop":
            GRANTED[_khash(tok)] = max(GRANTED.values(), default=0) + 1
            GRANTED_HERE.append(1)
            if mode == "shared":
                SHARED.add(tok)
    names = STATUS["labels"]
    here = {"holds": {"label": names[-1][:60], "objects": STATUS["objects"]}} if names and full and not {_history.work_name(full)} & {_history.work_name(x) for x in names} else {}
    if TRACK:
        try:
            if not live:  # the one before left a moment ago
                TRACK.stop(_now(), (STATUS["ended"] or {}).get("why"))
            if label != "stop":
                _by_hand()
                blend = req.get("blend") and os.path.abspath(str(req["blend"]))
                n = TRACK.lease(_now(), None if auto_label else full, blend, [p["n"] for p in live if p.get("n") is not None])
                with LOCK:
                    PARTS[tok]["n"] = n
                _told()
                _save_keys()
        except Exception as e:  # the record must not keep anybody from working, nor leave a lease that nobody has
            print(f"[hub-worker] history: {type(e).__name__}: {e}", flush=True)
    return {"token": tok, "mode": mode, "ttl": ttl, "worker": ARGS["name"], **here}  # holds: work with another name than the one of this lease


def cmd_renew(req):
    return {"renewed": True}


def cmd_release(req):
    tok = req["token"]
    notes = _pop_notices(tok, all_=True) if req.get("done") else []  # approved, but others still work here
    with LOCK:
        p = PARTS.pop(tok, None)
        if p:
            STATUS["ended"] = {"why": "released", "at": time.time(), "label": _own_label(p)}
        USED[_khash(tok)] = [a for a, o in AGENTS.items() if o == tok]
        for ag in USED[_khash(tok)]:
            AGENTS.pop(ag)
        nobody = not PARTS
    if nobody and TRACK and ARGS["role"] != "render":  # the next hub_acquire asks right now what this Blender has
        with contextlib.suppress(Exception):
            _settle()
        with contextlib.suppress(Exception):
            _told()
    return {"released": True, **({"notices": notes} if notes else {})}


def cmd_info(req):
    return {"name": ARGS["name"], "blender": bpy.app.version_string, "file": bpy.data.filepath or None,
            "objects": len(bpy.data.objects), "owners": dict(STATUS["owners"]),
            "agents_mine": [a for a, t in AGENTS.items() if t == req.get("token")]}


def cmd_agent_key(req):
    """Lost key: the token that is STILL using the agent requests a new one (the old one stops working)."""
    agent = req.get("agent")
    with LOCK:
        if not agent or AGENTS.get(agent) != req["token"]:
            raise PermissionError(f"your token is not using agent {agent} right now")
        key = secrets.token_hex(8)
        KEYS[agent] = _khash(key)
        REISSUES.setdefault(agent, []).append({"by": PARTS[req["token"]]["label"] + " (hub_agent_key)",
                                               "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        REISSUES[agent] = REISSUES[agent][-10:]
        _save_keys()
    return {"agent": agent, "agent_key": key}


def _gui_window():
    wm = bpy.context.window_manager
    if bpy.app.background or not wm.windows:
        raise RuntimeError("only works on a worker with a window (hub_start_worker gui=true)")
    return wm.windows[0]


def _view3d(win):
    """The LARGEST 3D view of the window (a split layout may have a small one first)."""
    areas = [a for a in win.screen.areas if a.type == "VIEW_3D"]
    if not areas:
        return None, None
    area = max(areas, key=lambda a: a.width * a.height)
    return area, next((r for r in area.regions if r.type == "WINDOW"), None)


def _redraw():
    if bpy.app.background:
        return
    with contextlib.suppress(Exception):
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                area.tag_redraw()


LIVE = {"last": 0.0, "cost": 0.0, "count": 0, "progress": None, "in": False, "rendering": False,
        "loading": False, "op_depth": 0, "skip_turntable": False}


def _live_every():
    try:
        return max(float(os.environ.get("BLENDER_HUB_LIVE_EVERY", "0.25")), 0.0)
    except ValueError:
        return 0.25


LIVE_EVERY = _live_every()  # s between redraws while a command runs; 0 = off


def _live_safe():
    """Only at safe points: a command is running, no operator is executing (op_depth 0), no render / bake /
    composite job, no file load or undo in progress, and Object Mode (drawing a stale edit/sculpt mesh can crash)."""
    if bpy.app.background or LIVE_EVERY <= 0 or not STATUS.get("busy"):
        return False
    if LIVE["in"] or LIVE["rendering"] or LIVE["loading"] or LIVE["op_depth"] > 0 or LIVE["skip_turntable"]:
        return False
    with contextlib.suppress(Exception):
        for job in ("RENDER", "RENDER_PREVIEW", "OBJECT_BAKE", "COMPOSITE", "SEQ_BUILD_PROXY"):
            if bpy.app.is_job_running(job):
                return False
    try:
        return bpy.context.mode == "OBJECT"
    except Exception:
        return False


def _live_refresh(force=False):
    """Window mode, WHILE a command runs (the main thread is busy, so Blender would not redraw until it ends):
    draw the 3D view now. Throttled: at least LIVE_EVERY s apart, and never more than ~25% of the time
    (interval >= 4x the last draw's cost); force (refresh(), turntable frames) only skips LIVE_EVERY.
    Called after each top-level bpy.ops call, on frame changes, after turntable frames, from link() and
    refresh(). Costs no tokens: nothing goes back to the agent."""
    if not _live_safe():
        return
    now = time.time()
    floor = max(4.0 * LIVE["cost"], 1.0 / 30.0)
    if now - LIVE["last"] < (floor if force else max(LIVE_EVERY, floor)):
        return
    # context.mode only reflects the active object: any object left in Edit/Sculpt mode keeps a stale draw mesh
    with contextlib.suppress(Exception):
        if _edit_mode():
            return
    t0 = time.perf_counter()
    try:
        LIVE["in"] = True  # drawing may evaluate the depsgraph, which calls the handlers again
        wm = bpy.context.window_manager
        if not wm.windows:
            return
        win = wm.windows[0]
        area, region = _view3d(win)
        if area is None or region is None:
            return
        area.tag_redraw()  # only the 3D view (with the live panel), not the outliner/properties of a big scene
        # the window's own scene: drawing it while a script (or a picture) overrides the scene crashes Blender
        with bpy.context.temp_override(window=win, area=area, region=region, scene=win.scene, view_layer=win.view_layer):
            bpy.ops.wm.redraw_timer(type="DRAW_SWAP", iterations=1)
        LIVE["count"] += 1
    except Exception:
        pass
    finally:
        LIVE["cost"] = time.perf_counter() - t0
        LIVE["last"] = time.time()
        LIVE["in"] = False


class _LiveOp:
    # Wraps a bpy.ops callable: counts nesting, and after a TOP-LEVEL operator returns (a safe point: nothing
    # is being evaluated or rendered) lets the live window catch up. Everything else is delegated untouched.
    __slots__ = ("_op",)
    __doc__ = property(lambda self: self._op.__doc__)

    def __init__(self, op):
        self._op = op

    def __call__(self, *a, **k):
        LIVE["op_depth"] += 1
        try:
            return self._op(*a, **k)
        finally:
            LIVE["op_depth"] -= 1
            if LIVE["op_depth"] == 0 and STATUS.get("busy"):
                _live_refresh()

    def __getattr__(self, name):
        return getattr(self._op, name)

    def __repr__(self):
        return repr(self._op)


def _install_live_ops():
    """bpy.ops.<module>.<op> objects come from bpy.ops._bpy_ops_submodule__getattr__ (5.x): wrap what it returns."""
    import bpy.ops as _ops
    orig = getattr(_ops, "_bpy_ops_submodule__getattr__", None)
    if orig is None or getattr(orig, "_hub_live", False):
        return False

    def wrapped(module, func):
        return _LiveOp(orig(module, func))
    wrapped._hub_live = True
    _ops._bpy_ops_submodule__getattr__ = wrapped
    return True


def _ensure_object_mode():
    """Window mode: the user may be in Edit/Sculpt/Weight Paint. When leaving that mode, Blender writes
    the edit mesh back over the data and would wipe what the agent did: switch to Object Mode FIRST."""
    if bpy.app.background or bpy.context.mode == "OBJECT":
        return None
    prev = bpy.context.mode
    win = bpy.context.window_manager.windows[0]
    area, region = _view3d(win)
    kw = {"window": win}
    if area:
        kw.update(area=area, region=region)
    with bpy.context.temp_override(**kw):
        bpy.ops.object.mode_set(mode="OBJECT")
    return f"left the user's {prev} mode (so the agent's change is not lost)"


def cmd_view(req):
    """Frames the target (collection/objects) for whoever is watching: the window's viewport or, without a window,
    the view that hub_screenshot uses and that the Blender Hub app offers to go to."""
    if bpy.app.background:
        bpy.context.view_layer.update()
        obs = [o for some in _targets(req) for o in some]
        off = _open_kits(obs)
        try:
            lo, hi = _bounds(obs)
        finally:
            for o, k, v in reversed(off):
                setattr(o, k, v)
        VIEW.update(center=[round(v, 5) for v in (lo + hi) / 2], radius=max((hi - lo).length / 2, 1e-3),
                    names=[o.name for o in obs], seq=VIEW.get("seq", 0) + 1, at=time.time())
        if req.get("shading"):
            VIEW["color"] = str(req["shading"]).upper()
        return {"framed": [o.name for o in obs]}
    win = _gui_window()
    area, region = _view3d(win)
    if area is None:
        raise RuntimeError("window has no 3D viewport")
    obs = [o for some in _targets(req) for o in some]
    vl = bpy.context.view_layer
    sel = [o for o in vl.objects if o.select_get()]
    active = vl.objects.active
    with bpy.context.temp_override(window=win, area=area, region=region):
        for o in vl.objects:
            o.select_set(False)
        for o in obs:
            with contextlib.suppress(Exception):
                o.select_set(True)
        bpy.ops.view3d.view_selected()
        for o in vl.objects:  # restore the user's selection and active object
            with contextlib.suppress(Exception):
                o.select_set(o in sel)
        with contextlib.suppress(Exception):
            vl.objects.active = active
    sp = area.spaces.active
    shading = req.get("shading")
    if shading:
        with contextlib.suppress(Exception):
            sp.shading.type = "SOLID"
            sp.shading.color_type = shading
    return {"framed": [o.name for o in obs]}


def cmd_screenshot(req):
    """Window mode: what the user is seeing. By default only the 3D viewport, scaled so its longest side is
    `size` px (default 1024): image tokens grow with pixels, and the panels around the viewport rarely matter.
    full=true captures the whole window."""
    out_dir = os.path.join(ARGS["state"], "renders", ARGS["name"])
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"screen_{int(time.time() * 1000)}.png")
    size = min(max(int(req.get("size") or 1024), 256), 2048)
    if req.get("image"):  # an image instead of the screen: "Render Result", an image in the file, or a file path
        return _image_to_png(str(req["image"]), path, size)
    if bpy.app.background:
        return _photo_done(_photo_prepare(req), None)
    win = _gui_window()
    full = bool(req.get("full"))
    _redraw()
    area, region = (None, None) if full else _view3d(win)
    if area is None:
        area_v, _r = _view3d(win)
    else:
        area_v = area
    sp = area_v.spaces.active if area_v is not None else None
    want = str(req.get("shading") or "").upper()
    if want and want not in ("SOLID", "MATERIAL", "RENDERED", "WIREFRAME"):
        raise ValueError("shading must be solid, material, rendered or wireframe")
    prev = sp.shading.type if (sp is not None and want) else None
    try:
        if prev is not None and want != prev:
            sp.shading.type = want
        with bpy.context.temp_override(window=win):
            with contextlib.suppress(Exception):  # actually draw now (otherwise the screenshot may show the previous scene)
                # rendered viewport converges over several redraws
                bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=24 if want == "RENDERED" else 1)
        if area is not None:
            with bpy.context.temp_override(window=win, area=area, region=region):
                bpy.ops.screen.screenshot_area(filepath=path)
        else:
            with bpy.context.temp_override(window=win):
                bpy.ops.screen.screenshot(filepath=path)
    finally:
        if prev is not None and sp.shading.type != prev:
            with contextlib.suppress(Exception):
                sp.shading.type = prev
    w = h = None
    img = None
    try:
        img = bpy.data.images.load(path, check_existing=False)
        w, h = img.size
        scale = size / max(w, h)
        if scale < 1.0:
            w, h = max(1, round(w * scale)), max(1, round(h * scale))
            img.scale(w, h)
            img.filepath_raw = path
            img.file_format = "PNG"
            img.save()
    except Exception:
        pass  # the unscaled capture is still valid
    finally:
        if img is not None:  # never leave the capture inside the user's file (Image Editor, autosaves)
            with contextlib.suppress(Exception):
                bpy.data.images.remove(img)
    return {"path": path, "size": [w, h], "area": "window" if area is None else "viewport"}


def _photo_prepare(req):
    """hub_screenshot without a window: one picture of the whole visible scene from the hub_view camera
    (or framing everything), 16:9 with the longest side = size. Same cost in tokens as the window capture."""
    size = min(max(int(req.get("size") or 1024), 256), 2048)
    want = str(req.get("shading") or "solid").lower()
    if want not in ("solid", "material", "rendered", "wireframe"):
        raise ValueError("shading must be solid, material, rendered or wireframe")
    bpy.context.view_layer.update()
    shown = [o for o in bpy.context.scene.objects if o.visible_get() and o.display_type not in ("WIRE", "BOUNDS")]
    obs = [o for o in shown if o.type in MESH_TYPES and not _bare(o)]
    also = [o for o in shown if o.type in DRAWN_TYPES or o.type == "EMPTY" and o.instance_type != "NONE"]
    if not obs and not also:
        raise ValueError("nothing visible in the scene yet")
    off = _open_kits(obs + also)
    try:
        lo, hi = _scene_bounds(obs, set(shown))
    finally:
        for o, k, v in reversed(off):
            setattr(o, k, v)
    if VIEW.get("center") and any(n in bpy.data.objects for n in VIEW.get("names", ())):
        center, radius = list(VIEW["center"]), VIEW["radius"]
    else:
        center, radius = list((lo + hi) / 2), max((hi - lo).length / 2, 1e-3)
    shading = {"material": "rendered"}.get(want, want)
    return {"what": "screenshot", "names": [o.name for o in obs], "n": 1, "size": size, "shading": shading,
            "timeline": None, "scene_cam": False, "warning": None, "key": None, "fp": None,
            "req": {"_agent": "view", "sheet": False, "isolate": want != "rendered",
                    "color": VIEW.get("color") or "MATERIAL", "tag": f"screen{int(time.time() * 1000)}", "also": [o.name for o in also],
                    "fixed_view": {"lo": list(lo), "hi": list(hi), "center": center, "radius": radius, "az": -60.0, "el": 20.0,
                                   "w": size, "h": max(16, round(size * 9 / 16))}}}


def _photo_done(p, result):
    if result is None:
        obs = [bpy.data.objects[n] for n in p["names"] if n in bpy.data.objects]
        result = _turntable_render(p["req"], obs, 1, p["size"], p["shading"])
    fv = p["req"]["fixed_view"]
    out = {"path": result["frames"][0], "size": [fv["w"], fv["h"]], "area": "viewport"}
    if result.get("warning"):
        out["warning"] = result["warning"]
    return out


def _clean_text(v, n=120):
    """One line for the panel: newlines and control characters become spaces (blf draws them badly)."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(v or "")).split())[:n]


def cmd_note(req):
    """hub_note: the agent declares its current task (shown in the live panel and in status)."""
    task = _clean_text(req.get("task"))
    with LOCK:
        AGENT_INFO.setdefault(req["_agent"], {})["task"] = task or None
    return {"agent": req["_agent"], "task": task or None}


def _own_sig(agent):
    """Cheap signature of the agent's own objects: what it added, removed or changed in a command."""
    coll = bpy.data.collections.get(f"Agent_{agent}") if agent else None
    out = {}
    if coll is None:
        return out
    for ob in coll.all_objects:
        me = ob.data if ob.type == "MESH" else None
        out[ob.name] = (ob.type, len(me.vertices) if me else 0, len(me.polygons) if me else 0,
                        tuple(round(v, 4) for row in ob.matrix_basis for v in row), ob.data.name if ob.data else None,
                        len(ob.modifiers), ob.hide_render, ob.hide_viewport)
    return out


def _record_change(agent, before):
    after = _own_sig(agent)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(n for n in set(after) & set(before) if after[n] != before[n])
    faces = sum(v[2] for v in after.values())
    with LOCK:
        info = AGENT_INFO.setdefault(agent, {})
        if added or removed or changed:
            info["last_change"] = {"added": added[:20], "removed": removed[:20], "changed": changed[:20],
                                   "n_added": len(added), "n_removed": len(removed), "n_changed": len(changed),
                                   "at": time.time()}
            STATUS["just_changed"] = info["last_change"]
        info["stats"] = {"objects": len(after), "faces": faces}


def cmd_claim(req):
    return {"collection": _agent_coll(req["_agent"]).name}


def _module_specs():
    """BLENDER_HUB_MODULES="K=C:\\path\\kit.py;other=C:\\x.py" (name defaults to the file stem)."""
    out = []
    for item in os.environ.get("BLENDER_HUB_MODULES", "").split(";"):
        item = item.strip()
        if not item:
            continue
        name, path = item.split("=", 1) if "=" in item and not re.match(r"^[A-Za-z]:[\\/]", item) else (None, item)
        path = os.path.abspath(path.strip().strip('"'))
        name = (name or os.path.splitext(os.path.basename(path))[0]).strip()
        out.append((name, path))
    return out


MODULE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RESERVED_NAMES = {"bpy", "bmesh", "mathutils", "np", "math", "agent", "coll", "link", "result", "args", "refresh"}


AGENT_MODS = {}  # (module name, agent) -> (mtime, globals dict): every agent gets its own instance


def _load_modules(agent=None):
    """Each module is exec'd into its own dict (same as `K = {}; exec(open(path).read(), K)`),
    re-loaded when its file changes. A broken module never blocks hub_exec: its error is reported.

    MODULES holds the checked, compiled code. With `agent`, that agent gets ITS OWN instance (exec'd once per
    agent and file version), so `K` is the kit functions' own globals: `K["SCALE"] = 2; K["build"]()` works as in
    the plain pattern, and nothing an agent sets in its K reaches the other agents."""
    def put(name, value):
        with LOCK:  # status() reads MODULES from the network thread
            MODULES[name] = value
    for name, path in _module_specs():
        if not MODULE_NAME_RE.fullmatch(name):
            put(name, {"path": path, "mtime": None, "ns": None, "error": "invalid name (use letters, digits and _)"})
            continue
        if name in RESERVED_NAMES:
            put(name, {"path": path, "mtime": None, "ns": None, "error": f"reserved name: {sorted(RESERVED_NAMES)} are hub_exec built-ins"})
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError as e:
            put(name, {"path": path, "mtime": None, "ns": None, "error": f"{type(e).__name__}: {e}"})
            continue
        cur = MODULES.get(name)
        if cur and cur["mtime"] == mtime and cur["path"] == path:
            continue
        ns = {"__file__": path, "__name__": f"hub_module_{name}"}
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            # "<exec module ...>" filename: the exec watchdog can interrupt a module that hangs at load
            fname = f"<exec module {name}: {path}>"
            code = compile(src, fname, "exec")
            linecache.cache[fname] = (len(src), None, src.splitlines(True), fname)  # tracebacks show the kit's lines
            _run_guarded(lambda: exec(code, ns), 60)  # probe: a broken module is reported once, not per agent
            put(name, {"path": path, "mtime": mtime, "ns": ns, "code": code, "error": None})
        except BaseException:
            put(name, {"path": path, "mtime": mtime, "ns": None, "code": None, "error": traceback.format_exc(limit=3)[-600:]})
    if not agent:
        return
    with LOCK:
        ready = [(n, m) for n, m in MODULES.items() if m.get("code") is not None]
    for name, m in ready:
        key = (name, agent)
        cur = AGENT_MODS.get(key)
        if cur and cur[0] == m["mtime"]:
            continue
        ns = {"__file__": m["path"], "__name__": f"hub_module_{name}"}
        try:
            _run_guarded(lambda: exec(m["code"], ns), 60)
            AGENT_MODS[key] = (m["mtime"], ns)
        except BaseException:
            AGENT_MODS.pop(key, None)


def cmd_exec(req):
    agent = req["_agent"]
    coll = _agent_coll(agent)
    vl = bpy.context.view_layer

    def find_lc(lc):
        if lc.collection == coll:
            return lc
        for ch in lc.children:
            r = find_lc(ch)
            if r:
                return r
    lc = find_lc(vl.layer_collection)
    if lc:
        if lc.exclude:
            lc.exclude = False
        vl.active_layer_collection = lc

    def link(ob):
        if ob.name not in coll.objects:
            coll.objects.link(ob)
        _live_refresh()  # bpy.data-style building (no bpy.ops) shows up live too
        return ob

    mods = {n: inst[1] for (n, a), inst in AGENT_MODS.items() if a == agent and n in MODULES and MODULES[n].get("code")}
    ns = {**mods, "bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "np": np, "math": math,
          "agent": agent, "coll": coll, "link": link, "result": None,
          "refresh": _refresh_now}  # long scripts: show the work now (window and app)
    buf = io.StringIO()
    err = None
    timeout = min(max(float(req.get("timeout", 120)), 1.0), 1800.0)
    if req.get("script") and req.get("code"):
        raise ValueError("pass either `code` or `script`, not both")
    if req.get("script"):  # a saved .py file: agents edit the file instead of re-sending the whole code
        raw = str(req["script"])
        if not os.path.isabs(raw):
            raise ValueError(f"script must be an absolute path (relative paths resolve inside the Blender process): {raw}")
        spath = os.path.abspath(raw)
        if not spath.lower().endswith(".py") or not os.path.isfile(spath):
            raise ValueError(f"script must be an existing .py file: {spath}")
        with open(spath, encoding="utf-8-sig") as f:  # -sig: files saved by PowerShell 5.1 / some editors carry a BOM
            src = f.read()
        fname = f"<exec {agent}: {spath}>"
        linecache.cache[fname] = (len(src), None, src.splitlines(True), fname)  # tracebacks show the script's lines
        ns["__file__"] = spath
    elif req.get("code"):
        src, fname = req["code"], f"<exec {agent}>"
    else:
        raise ValueError("hub_exec needs `code` or `script`")
    ns["args"] = req.get("args") or {}
    code = compile(src, fname, "exec")
    with contextlib.redirect_stdout(buf):
        try:
            _run_guarded(lambda: exec(code, ns), timeout)
        except BaseException as e:  # SystemExit, timeout etc. do not bring the worker down
            tb = e.__traceback__
            while tb and tb.tb_frame.f_code.co_filename == _run_guarded.__code__.co_filename:  # the way to the agent's code
                tb = tb.tb_next
            err = "".join(traceback.format_exception(type(e), e, tb, limit=-6))  # the last ones: where it went wrong
    out = {"stdout": buf.getvalue()[-4000:], "result": ns.get("result")}
    if err:
        out["error"] = err
    return out


def _refresh_now():
    _live_refresh(force=True)
    _publish(mid=True)


def _count_hits(tree, origin, direction, limit=64):
    n, o = 0, origin.copy()
    for _ in range(limit):
        hit = tree.ray_cast(o, direction)
        if hit[0] is None:
            break
        n += 1
        o = hit[0] + direction * 1e-4
    return n


_RAY_DIRS = [mathutils.Vector(d).normalized() for d in ((0.577, 0.211, 0.789), (-0.613, 0.702, -0.362), (0.102, -0.894, 0.436))]


def _is_inside(tree, p):
    """Ray parity in 3 directions: inside if most of them cross an odd number of faces."""
    return sum(_count_hits(tree, p, d) % 2 for d in _RAY_DIRS) >= 2


def _samples(bm, tol, max_samples):
    """Vertices + points along edges spaced by `tol` (long edges get more points)."""
    edges = [(e.verts[0].co, e.verts[1].co, (e.verts[1].co - e.verts[0].co).length) for e in bm.edges]
    total = len(bm.verts) + sum(max(0, math.ceil(L / tol) - 1) for _, _, L in edges)
    if total > max_samples:  # widen the spacing before building the list
        tol *= total / max_samples
    pts = [v.co.copy() for v in bm.verts]
    for p0, p1, L in edges:
        k = min(max(0, math.ceil(L / tol) - 1), 256)
        for i in range(1, k + 1):
            pts.append(p0.lerp(p1, i / (k + 1)))
    return pts, tol


def cmd_measure(req):
    """Minimum distance, intersection and penetration between two objects (evaluated mesh, world space).

    delta_a_to_b = point on B - point on A: moving B by -delta makes B touch A.
    With penetration the delta separates nothing: it is None. An open mesh (manifold=false) has
    no 'inside': penetration then comes only from face intersection.
    """
    dg = bpy.context.evaluated_depsgraph_get()
    a, b = bpy.data.objects.get(req["a"]), bpy.data.objects.get(req["b"])
    for name, ob in ((req["a"], a), (req["b"], b)):
        if ob is None or ob.type not in MESH_TYPES:
            raise ValueError(f"object has no mesh or does not exist: {name}")
    bma, bmb = _world_bmesh(a, dg), _world_bmesh(b, dg)
    man = {"a": all(e.is_manifold for e in bma.edges), "b": all(e.is_manifold for e in bmb.edges)}
    ta, tb = BVHTree.FromBMesh(bma), BVHTree.FromBMesh(bmb)
    pairs = ta.overlap(tb)
    tol = float(req.get("tol", 0.02))
    max_samples = int(req.get("max_samples", 60000))
    best = (1e18, None, None)
    inside = {"a_in_b": 0, "b_in_a": 0}
    candidates = {"a": [], "b": []}
    used_tol = tol
    for side, src, tree, other_closed in (("a", bma, tb, man["b"]), ("b", bmb, ta, man["a"])):
        pts, used_tol = _samples(src, tol, max_samples)
        for p in pts:
            hit = tree.find_nearest(p)
            if hit[0] is None:
                continue
            if other_closed and (p - hit[0]).dot(hit[1]) < -1e-5 and len(candidates[side]) < 50000:
                candidates[side].append(p)
            if hit[3] < best[0]:
                pa, pb = (tuple(p), tuple(hit[0])) if side == "a" else (tuple(hit[0]), tuple(p))
                best = (hit[3], pa, pb)
    # normal-sign candidates are wrong near corners: confirm by ray parity
    import random
    rng = random.Random(7)  # the first candidates may all be corner false positives: sample randomly
    for side, tree in (("a", tb), ("b", ta)):
        cand = candidates[side]
        pick = cand if len(cand) <= 600 else rng.sample(cand, 600)
        inside["a_in_b" if side == "a" else "b_in_a"] = sum(1 for p in pick if _is_inside(tree, p))
    bma.free()
    bmb.free()
    d, pa, pb = best
    penetrating = inside["a_in_b"] > 0 or inside["b_in_a"] > 0 or (len(pairs) > 0 and not (man["a"] and man["b"]) and d > 1e-4)
    delta = tuple(round(pb[i] - pa[i], 5) for i in range(3)) if (pa and pb and not penetrating) else None
    return {"min_distance": round(d, 5), "intersecting_faces": len(pairs), "vertices_inside": inside,
            "penetrating": penetrating, "touching": (len(pairs) > 0 or d < 1e-4) and not penetrating,
            "manifold": man, "closest_a": pa, "closest_b": pb, "delta_a_to_b": delta,
            "sample_spacing": round(used_tol, 4)}


TT_CACHE = {}  # (agent, target, params) -> (fingerprint, result): a repeated turntable of an unchanged model


TT_CACHE_MAX = 50


def _tt_fingerprint(obs, color, shading="solid"):
    """Fingerprint of WHAT WORKBENCH DRAWS for self-contained meshes: the evaluated mesh of every target, all its
    modifier settings (render-only too), world matrix, mesh and object-linked materials, plus the scene display
    settings. Returns None (= always render) unless every target is a MESH with no particles, no Geometry Nodes
    and no modifier pointing at another object/collection (curves, text, metaballs, booleans with outside cutters
    always render), and also for TEXTURE color or when a target is instanced.
    shading='rendered' (EEVEE, isolated, with the hub's own fixed light rig and world) also hashes the EEVEE
    settings, and never reuses when a target material uses an image (its pixels are not hashed)."""
    if shading == "solid" and str(color).upper() == "TEXTURE":
        return None
    # Reuse only for SELF-CONTAINED meshes: anything whose render can depend on data outside the target's own
    # mesh/modifiers (curves/text/metaballs with render resolutions, particle hair, Geometry Nodes, modifiers
    # pointing at other objects or collections) always renders. Quality first: never a stale sheet.
    for ob in obs:
        if ob.type != "MESH" or len(ob.particle_systems) or not ob.visible_get():
            return None  # hidden: not evaluated, so its place and shape here may be old
        for m in ob.modifiers:
            if m.type == "NODES":
                return None
            for p in m.bl_rna.properties:
                if p.type == "POINTER" and p.identifier != "rna_type":
                    v = getattr(m, p.identifier, None)
                    if isinstance(v, (bpy.types.Object, bpy.types.Collection)):
                        return None
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    names = {o.name for o in obs}
    for inst in dg.object_instances:
        if inst.is_instance and inst.parent is not None and inst.parent.original.name in names:
            return None
    sc = bpy.context.scene
    vl = bpy.context.view_layer
    # scene-level settings that change the pixels (whatever the turntable does not force to a fixed value)
    parts = [shading, _rna_props(sc.display.shading), _rna_props(sc.display), _rna_props(sc.view_settings, deep=True),
             _rna_props(sc.display_settings), _rna_props(sc.render, deep=True), _rna_props(vl)]
    if shading in LIT:
        parts.append(_rna_props(sc.eevee, deep=True))
        if shading == "cycles" and hasattr(sc, "cycles"):
            parts.append(_rna_props(sc.cycles, deep=True))
        for ob in obs:
            for s in ob.material_slots:
                mt = s.material
                if mt and mt.node_tree and any(_node_reads_outside(nd) for nd in _all_nodes(mt.node_tree, set())):
                    return None  # image pixels, other objects, object/scene/view-layer attributes: not hashed
    for ob in sorted(obs, key=lambda o: o.name):
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            if me is None:
                return None
            nv, nl, npoly = len(me.vertices), len(me.loops), len(me.polygons)
            mesh_parts = [nv, nl, npoly, _arr(me.vertices, "co", nv, 3), _arr(me.loops, "vertex_index", nl, 1, "i"),
                          _arr(me.polygons, "material_index", npoly, 1, "i")]
            for at in me.attributes:  # vertex colors / UVs / sharp flags as drawn
                if at.name.startswith(".") and at.name not in (".corner_vert", ".edge_verts"):
                    continue
                field, w = _ATTR_FIELD.get(at.data_type, ("value", 1))
                dt = "i" if at.data_type in ("INT", "INT8", "INT32_2D") else ("b" if at.data_type == "BOOLEAN" else "f")
                mesh_parts += [at.name, at.domain, at.data_type, _arr(at.data, field, len(at.data), w, dt)]
            # mesh materials AND object-linked slots (link='OBJECT' overrides the mesh at draw time)
            mats = (tuple(_material_hash(m) if m else None for m in me.materials),
                    tuple((s.link, _material_hash(s.material) if s.material else None) for s in ev.material_slots))
            # render-only settings (render_levels, show_render, GN "Is Viewport" branches) do not change the
            # viewport-evaluated mesh above, but they change what render.render() draws: hash them too
            src = ob.original if hasattr(ob, "original") else ob
            mods = []
            for m in src.modifiers:
                mods.append((m.name, m.type, _rna_props(m)))
                if m.type == "NODES":
                    mods.append(_gn_inputs(m))
                    if m.node_group:
                        mods.append(_tree_hash(m.node_group, set()))
            vis = tuple(getattr(src, k, None) for k in _VIS_FLAGS)
            md = src.data
            texspace = (getattr(md, "use_auto_texspace", None), tuple(getattr(md, "texspace_location", ()) or ()),
                        tuple(getattr(md, "texspace_size", ()) or ()))
            parts.append((ob.name, _h(*mesh_parts), tuple(round(v, 5) for row in ev.matrix_world for v in row), mats,
                          ev.hide_render, tuple(ev.color), _h(*mods), vis, texspace, src.pass_index, _idprops(src)))
        finally:
            with contextlib.suppress(Exception):
                ev.to_mesh_clear()
    return _h(*parts)


_VIS_FLAGS = ("visible_camera", "visible_shadow", "visible_diffuse", "visible_glossy", "visible_transmission",
              "visible_volume_scatter", "hide_probe_volume", "hide_probe_sphere", "hide_probe_plane", "is_holdout",
              "is_shadow_catcher")


def _node_reads_outside(nd):
    """A shader node whose output depends on data the fingerprint does not hash."""
    if nd.bl_idname == "ShaderNodeAttribute" and getattr(nd, "attribute_type", "GEOMETRY") != "GEOMETRY":
        return True
    for p in nd.bl_rna.properties:
        if p.type == "POINTER" and p.identifier != "rna_type":
            v = getattr(nd, p.identifier, None)
            if isinstance(v, bpy.types.ID) and not isinstance(v, bpy.types.NodeTree):
                return True  # image, object (Texture Coordinate), text, ...
    return False


def _all_nodes(tree, seen):
    if tree is None or tree.name in seen:
        return
    seen.add(tree.name)
    for nd in tree.nodes:
        yield nd
        if getattr(nd, "node_tree", None):
            yield from _all_nodes(nd.node_tree, seen)


def _tt_prepare(req):
    """Everything cmd_turntable decides before rendering (validation, reuse of an unchanged sheet).

    If nothing the sheet depends on changed since this agent's last identical turntable, it returns
    {"unchanged": true, ...} without rendering (force=true renders anyway)."""
    bpy.context.view_layer.update()
    obs, also = _targets(req)
    n = int(req.get("views", 12))
    if n < 1 or n > 48:
        raise ValueError("views must be between 1 and 48")
    size = min(max(int(req.get("size", 256)), 64), 1024)
    shading = _shading_arg(req)
    scene_cam = str(req.get("camera") or "").lower() == "scene"
    if req.get("camera") and not scene_cam:
        raise ValueError("camera must be 'scene' (the scene camera) or omitted (orbit)")
    if scene_cam and bpy.context.scene.camera is None:
        raise ValueError("camera='scene' but the scene has no camera")
    timeline = _timeline_frames(req.get("timeline"))
    warning = req.pop("_told", None)
    if timeline:
        n = len(timeline)
        sims = _unbaked_sims()
        if sims and not req.get("force"):
            raise RuntimeError("a timeline jumps frames and would reset unbaked simulations (" + ", ".join(sims[:6])
                               + "): bake them first, or pass force=true to accept that their caches are reset")
        if sims:
            warning = "; ".join(filter(None, [warning, "unbaked simulation caches were reset by the timeline: " + ", ".join(sims[:6])]))
    elif scene_cam:
        n = 1
    isolate_req = req.get("isolate", True)
    key = (req["_agent"], tuple(sorted(o.name for o in obs + also)), n, size, shading, str(req.get("color", "MATERIAL")),
           str(req.get("elev")), bpy.context.scene.frame_current)
    # no reuse without isolation (other objects show) or with a caller-chosen tag/out_dir (the file may be overwritten)
    # never with the scene camera or a timeline: the fingerprint covers the targets at this frame, from the orbit
    reusable = isolate_req and not req.get("tag") and not req.get("out_dir") and not scene_cam and not timeline and not also
    fp = None
    if reusable:
        try:
            fp = _tt_fingerprint(obs, req.get("color", "MATERIAL"), shading)
        except Exception:
            fp = None  # cannot prove it unchanged: render
    cached = TT_CACHE.get(key)
    if (fp and not req.get("force") and cached and cached[0] == fp and cached[1].get("sheet")
            and os.path.exists(cached[1]["sheet"]) and os.path.getmtime(cached[1]["sheet"]) == cached[2]):
        return {"cached": dict(cached[1], unchanged=True)}
    return {"what": "turntable", "names": [o.name for o in obs], "n": n, "size": size, "shading": shading,
            "timeline": timeline, "scene_cam": scene_cam, "warning": warning, "key": key, "fp": fp,
            "req": dict({k: req[k] for k in ("_agent", "isolate", "color", "elev", "cols", "sheet", "tag", "out_dir")
                         if req.get(k) is not None}, also=[o.name for o in also])}


def cmd_turntable(req):
    """Review turntable: N frames around the target, from low to high, + contact sheet (rendered in this Blender;
    the hub normally sends background workers' sheets to the shared render worker, see cmd_render_begin)."""
    p = _tt_prepare(req)
    if p.get("cached"):
        return p["cached"]
    obs = [bpy.data.objects[n] for n in p["names"]]
    return _tt_store(p, _turntable_render(p["req"], obs, p["n"], p["size"], p["shading"], p["timeline"], p["scene_cam"]))


def _tt_store(p, result):
    key, fp = p["key"], p["fp"]
    if p["warning"]:
        result["warning"] = "; ".join(filter(None, [p["warning"], result.get("warning")]))
    if fp and result.get("sheet") and os.path.exists(result["sheet"]):
        TT_CACHE[key] = (fp, result, os.path.getmtime(result["sheet"]))
        while len(TT_CACHE) > TT_CACHE_MAX:
            TT_CACHE.pop(next(iter(TT_CACHE)))
    return result


# ---------------------------------------------------------------- shared render worker
# A background Blender that never renders stays at ~230 MB with no video memory; the first EEVEE sheet takes it to
# ~2 GB + 1.2 GB of VRAM until it exits. So the hub hands the pictures of every background worker to ONE extra
# Blender (--role render): the owner writes a copy of its file, the render worker opens it and runs the very same
# _turntable_render. Anything that a file round trip could change is rendered locally instead.
def _local_reason(p):
    """Why this picture must be rendered in this Blender (None = safe to hand over)."""
    sc = bpy.context.scene
    if not bpy.app.background:
        return "window worker"
    if p["shading"] == "cycles":
        return "cycles runs on the CPU"  # no video memory, and it would hold up everyone else's sheets
    if len(bpy.data.scenes) > 1 or len(sc.view_layers) > 1:
        return "several scenes or view layers"
    if _edit_mode():
        return "object in edit mode"
    if _unbaked_sims():
        return "unbaked simulation"
    if _foreign_handlers():
        return "Python handlers"
    if any(lib.users_id for lib in bpy.data.libraries):  # edits made in memory on linked data are not in any file
        return "linked library data"
    for f in bpy.data.fonts:
        if f.filepath and not f.filepath.startswith("<") and f.packed_file is None \
                and not os.path.exists(bpy.path.abspath(f.filepath, library=f.library)):
            return "a font file is gone"
    if p["timeline"] and _animated_values():
        pass  # frame_set drives everything: the file is enough
    elif any(getattr(d, "animation_data", None) for cn in _ANIM_COLLS for d in getattr(bpy.data, cn, []) or []):
        vals = _animated_values()
        if vals:
            sf = sc.frame_current_final
            for idb in {v[0] for v in vals}:
                ad = idb.animation_data
                if ad.nla_tracks or not ad.action:
                    return "NLA animation"
                for fc in _fcurves(ad.action):
                    try:
                        cur = idb.path_resolve(fc.data_path)
                        cur = cur[fc.array_index] if hasattr(cur, "__len__") and not isinstance(cur, str) else cur
                        if abs(float(cur) - fc.evaluate(sf)) > 1e-5:
                            return "unkeyed edits on animated values"
                    except Exception:
                        return "animation that could not be checked"
    for cn in _ANIM_COLLS:
        for d in getattr(bpy.data, cn, []) or []:
            ad = getattr(d, "animation_data", None)
            if ad and any(dr.driver.type == "SCRIPTED" for dr in ad.drivers):
                return "scripted drivers"
    trees = [d.node_tree for c in (bpy.data.materials, bpy.data.worlds, bpy.data.lights) for d in c if d.node_tree]
    for tree in trees + list(bpy.data.node_groups):
        for nd in tree.nodes:
            if getattr(getattr(nd, "image", None), "type", "") == "RENDER_RESULT":  # its own `users` is never 0
                return "material reads the Render Result"
    for im in bpy.data.images:
        if im.is_dirty and im.users and (im.source not in ("GENERATED", "FILE")):
            return "unsaved image sequence, tiles or movie"
    return None


HANDLER_LISTS = ("frame_change_pre", "frame_change_post", "depsgraph_update_pre", "depsgraph_update_post", "render_init",
                 "render_pre", "render_post", "render_write", "render_complete")
BOOT_HANDLERS = set()  # what Blender itself had registered when this worker started


def _handlers():
    return [h for n in HANDLER_LISTS for h in getattr(bpy.app.handlers, n, [])]


def _foreign_handlers():
    """Handlers registered by an agent's script: they drive the scene and no file stores them."""
    return [h for h in _handlers() if id(h) not in BOOT_HANDLERS and getattr(h, "__globals__", None) is not globals()]


def _edit_mode():
    """Any object of the view layer outside Object Mode. The list holds None for an object removed since the last
    update (every turntable removes its rig), hence the test."""
    return any(o is not None and o.mode != "OBJECT" for o in bpy.context.view_layer.objects)


def cmd_render_begin(req):
    """Validates like the real command and writes the job for the render worker.
    Returns {"done": result} (unchanged sheet), {"local": reason} or {"job": {...}}."""
    p = _photo_prepare(req) if req.get("what") == "screenshot" else _tt_prepare(req)
    if p.get("cached"):
        return {"done": p["cached"]}
    why = _local_reason(p)
    if why:
        return {"local": why}
    jid = secrets.token_hex(8)
    folder = os.path.join(ARGS["state"], "jobs", jid)
    os.makedirs(folder, exist_ok=True)
    blend = os.path.join(folder, "scene.blend")
    out_dir = os.path.abspath(p["req"].get("out_dir") or os.path.join(ARGS["state"], "renders", ARGS["name"]))
    STATUS["saving"] = True
    try:
        bpy.ops.wm.save_as_mainfile(filepath=blend, copy=True, compress=False, relative_remap=True)
        images, lost = _save_images(blend, os.path.join(ARGS["state"], "autosave", ARGS["name"], "images"))
        if lost:
            raise RuntimeError("; ".join(lost[:4]))
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        return {"local": f"could not write the copy: {e}"}
    finally:
        STATUS["saving"] = False
    tag = p["req"].get("tag") or str(int(time.time() * 1000))
    job = {"id": jid, "blend": blend, "params": dict(p["req"], out_dir=out_dir, tag=tag), "names": p["names"], "n": p["n"],
           "size": p["size"], "shading": p["shading"], "timeline": p["timeline"], "scene_cam": p["scene_cam"],
           "frame": bpy.context.scene.frame_current, "subframe": bpy.context.scene.frame_subframe}
    with LOCK:
        for old in [k for k, v in RENDER_JOBS.items() if time.time() - v["at"] > RENDER_JOB_S]:
            RENDER_JOBS.pop(old)
        RENDER_JOBS[jid] = {"p": p, "at": time.time(), "token": req["token"], "folder": folder, "images": images, "agent": req.get("_agent")}
    return {"job": job}


def cmd_render_commit(req):
    """The hub brings the render worker's answer back (or none: then the picture is rendered here)."""
    with LOCK:
        j = RENDER_JOBS.get(str(req.get("job")))
        if not j or j["token"] != req["token"]:
            raise ValueError("unknown render job")
        RENDER_JOBS.pop(str(req["job"]))
    req["_agent"] = j.get("agent")  # whoever asked for it is the one who looks at it
    p, result = j["p"], req.get("result")
    if p["what"] == "rig_sheet":
        try:
            return result or _rig_sheet(p["job"])
        finally:
            shutil.rmtree(j["folder"], ignore_errors=True)
    shutil.rmtree(j["folder"], ignore_errors=True)
    if p["what"] == "screenshot":
        return _photo_done(p, result)
    if result is None:
        obs = [bpy.data.objects[n] for n in p["names"] if n in bpy.data.objects]
        if not obs and not p["req"].get("also"):
            raise ValueError("the objects of this sheet no longer exist")
        p["fp"] = None  # the scene may have moved on since the sheet was asked for: never call it unchanged later
        result = _turntable_render(p["req"], obs, p["n"], p["size"], p["shading"], p["timeline"], p["scene_cam"])
    return _tt_store(p, result)


def cmd_render_job(req):
    """Render worker only: opens the copy and renders it."""
    if ARGS["role"] != "render":
        raise PermissionError("not a render worker")
    job = req["job"]
    if job["id"] in CANCELED:
        raise RuntimeError("canceled")
    TT_CACHE.clear()
    if job.get("rig"):
        bpy.ops.wm.read_homefile(use_empty=True, use_factory_startup=True)
        return _rig_sheet(job)
    bpy.ops.wm.open_mainfile(filepath=job["blend"], load_ui=False)
    lost = _load_images(job["blend"])
    if lost:
        raise RuntimeError("; ".join(lost))
    sc = bpy.context.scene
    if sc.frame_current != job["frame"] or abs(sc.frame_subframe - job["subframe"]) > 1e-6:
        raise RuntimeError("the copy opened on another frame")
    missing = [n for n in job["names"] if n not in bpy.data.objects]
    if missing:
        raise RuntimeError(f"objects missing in the copy: {missing[:5]}")
    obs = [bpy.data.objects[n] for n in job["names"]]
    return _turntable_render(job["params"], obs, job["n"], job["size"], job["shading"], job["timeline"], job["scene_cam"])


# ---------------------------------------------------------------- a rig in motion (rig_test.py)
_RIG_MOD = None


def _rig_mod():
    global _RIG_MOD
    if _RIG_MOD is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import rig_test
        finally:
            sys.path.pop(0)
        _RIG_MOD = rig_test
    return _RIG_MOD


def cmd_rig_test(req):
    """Moves the model through `moves` and says what breaks; the scene comes back exactly as it was."""
    if np is None:
        raise RuntimeError("this Blender has no numpy")
    mod = _rig_mod()
    hooks = {"animated": _animated_values, "restore": _restore_animated, "hash": _object_hash, "sims": _unbaked_sims,
             "fcurves": _fcurves, "refresh": _refresh_now, "progress": lambda s: LIVE.update(progress=f"testing motion: {s}")}
    kw = {k: req[k] for k in ("max_poses", "max_s") if req.get(k)}
    try:
        out, cases = mod.run(req.get("moves") or [], hooks, sheet=bool(req.get("sheet")), **kw)
    finally:
        LIVE["progress"] = None
    if cases:  # the picture needs only the posed meshes: the render worker draws them without a copy of the scene
        jid = secrets.token_hex(8)
        folder = os.path.join(ARGS["state"], "jobs", jid)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "cases.npz")
        mod.save_cases(cases, path)
        job = {"id": jid, "rig": path, "out": os.path.join(ARGS["state"], "renders", ARGS["name"], f"motion{int(time.time() * 1000)}_sheet.png")}
        with LOCK:
            RENDER_JOBS[jid] = {"p": {"what": "rig_sheet", "job": job}, "at": time.time(), "token": req["token"], "folder": folder}
        out["job"] = job
    return out


def _rig_sheet(job):
    """One tile per bad moment: the two parts in orange and blue, the rest of the model in grey."""
    os.makedirs(os.path.dirname(job["out"]), exist_ok=True)
    shots, cleanup = _rig_mod().show_cases(job["rig"])
    files = []
    try:
        for i, (obs, view) in enumerate(shots):
            r = _turntable_render({"_agent": "motion", "tag": f"{job['id']}_{i}", "out_dir": os.path.dirname(job["rig"]), "color": "OBJECT",
                                   "sheet": False, "fixed_view": dict(view, w=256, h=256)}, obs, 1, 256)
            files.append(r["frames"][0])
        _join_tiles(files, min(len(files), 3), 256, 256, job["out"])
    finally:
        cleanup()
    return {"sheet": job["out"]}


# ---------------------------------------------------------------- unsaved images
BORN_NS = time.time_ns()
IMG_SEEN = {}      # image -> (path, mtime, size) of its file when its pixels were known to match it
IMG_DIRTY = set()


def _img_stamp(im):
    path = bpy.path.abspath(im.filepath, library=im.library)
    try:
        st = os.stat(path)
        return (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return (os.path.normcase(os.path.abspath(path)), None, None)


def _note_images():
    """After every command: remember which file each loaded image came from (or was just saved to)."""
    alive = set()
    for im in bpy.data.images:
        if im.source != "FILE" or not im.filepath or im.packed_file is not None:
            continue
        k = im.name_full
        alive.add(k)
        if im.is_dirty:
            IMG_DIRTY.add(k)
        elif not im.has_data:
            IMG_SEEN.pop(k, None)
        else:
            st = _img_stamp(im)
            if k not in IMG_SEEN or IMG_SEEN[k][0] != st[0] or k in IMG_DIRTY:
                IMG_SEEN[k] = st
                IMG_DIRTY.discard(k)
    for k in [k for k in IMG_SEEN if k not in alive]:
        IMG_SEEN.pop(k)
    IMG_DIRTY.intersection_update(alive)


def _memory_images():
    """Images whose pixels only this process has: a .blend stores neither painted or generated pixels (unless packed)
    nor an image whose file was deleted, overwritten or reused for another image after it was loaded."""
    files, out = {}, []
    for im in bpy.data.images:
        if im.source == "FILE" and im.filepath and im.packed_file is None:
            k = _img_stamp(im)[0]
            files[k] = files.get(k, 0) + 1
    for im in bpy.data.images:
        if not im.users or im.type in ("RENDER_RESULT", "COMPOSITING") or im.source not in ("GENERATED", "FILE"):
            continue
        if not im.is_dirty and not _only_here(im):
            if im.source != "FILE" or im.packed_file is not None or not im.has_data:
                continue
            if im.filepath:  # without one: written with image.save(filepath=...), which does not remember the file
                st = _img_stamp(im)
                if st[1] is not None and files[st[0]] == 1 and IMG_SEEN.get(im.name_full, st) == st:
                    continue
        if im.size[0] > 0 and im.size[1] > 0:
            out.append(im)
    return out


def _full(path):
    """Of a library: Blender writes it relative to the file and may have had it whole before."""
    return os.path.normcase(os.path.abspath(bpy.path.abspath(path)))


def _own_picture(im):
    """What the .blend itself has of this picture: [the name of its file, the content of that or of what is packed]; ["", None] when nothing."""
    name, data = "", None
    if im.packed_file:
        data = im.packed_file.data
    elif im.source == "FILE" and im.filepath:
        name = re.split(r"[\\/]", im.filepath)[-1].lower()
        with contextlib.suppress(OSError), open(bpy.path.abspath(im.filepath, library=im.library), "rb") as f:
            data = f.read()
    return [name, None if data is None else hashlib.blake2b(data, digest_size=16).hexdigest()]


def _painted_since(im, held):
    """Was it painted anew in the .blend after the hub kept its pixels, by a person or a script? Then it counts as it is there.
    Not when the same content was packed or unpacked, nor when its file is only used again (a temporary one, for the next bake)."""
    name, now = _own_picture(im)
    return now is not None and now != held[1] and not (name and name == held[0])


def _images_index(blend):
    return blend + ".images.json"


def _clean_images(folder, used):
    """Removes the pictures of older versions of the same file, and the folder when nothing is left in it."""
    if not os.path.isdir(folder):
        return
    for f in os.listdir(folder):
        if re.fullmatch(r"[0-9a-f]{32}\.npy", f) and f not in used:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, f))
    with contextlib.suppress(OSError):
        os.rmdir(folder)  # only when empty


def _images_beside(path, names=None):
    """The images only this process has, kept next to a file the user will open or merge. -> fields of the answer"""
    sub, out = os.path.basename(path) + ".images", {}
    try:
        used, lost = _save_images(path, sub=sub, names=names)
    except Exception as e:
        used, lost = set(), [str(e)]
    if not lost:
        _clean_images(os.path.join(os.path.dirname(path), sub), used)
    if used:
        out["images"] = f"{len(used)} unsaved image(s) kept in {sub} for the hub; to have them inside the .blend: im.pixels[0] = im.pixels[0]; im.pack()"
    if lost:
        out["warning"] = "images not saved: " + "; ".join(lost[:4])
    return out


UNSEEN = {"sig": None, "by": None, "last": None, "images": None}


def _unseen_sig():
    """What Blender reports to nobody when it changes: pixels, keys of an action that is not playing, points of what is hidden."""
    out, budget = {}, 40_000_000
    known = UNSEEN["images"] and dict(UNSEEN["images"])  # an autosave just looked at them
    if known is None:
        known = {im.name_full: _image_key(im)[1] for im in _memory_images()} if np is not None else {}
    was = {k for t, k in UNSEEN["sig"] or () if t == "i"} - set(known)  # written to a file of its own since then: no change of the pixels
    known.update({im.name_full: _image_key(im)[1] for im in bpy.data.images if im.name_full in was and im.size[0]})
    out.update({("i", k): v for k, v in known.items()})
    for im in _held([i for i in bpy.data.images if i.packed_file is not None]):
        out["p", im.name_full] = (im.packed_file.size, hashlib.blake2b(im.packed_file.data, digest_size=16).hexdigest() if im.packed_file.size < 64_000_000 else 0)
    for im in bpy.data.images:
        if im.source == "FILE" and im.users and not im.is_dirty and im.name_full not in known and (im.filepath_raw or im.packed_file):
            out["f", im.name_full] = _image_file(im)
    new = {a for a in bpy.data.actions if ("a", a.name_full) not in (UNSEEN["sig"] or ())}
    for a in {*bpy.data.actions} - new | _held(new):
        h = hashlib.blake2b(digest_size=16)
        for fc in _fcurves(a):
            co = np.empty(2 * len(fc.keyframe_points), dtype=np.float32)
            fc.keyframe_points.foreach_get("co", co)
            h.update(co.tobytes())
        out["a", a.name_full] = h.hexdigest()
    objs = [o for o in bpy.data.objects if o.type == "MESH" and o.data.library is None]
    for me in {o.data for o in objs if not o.visible_get()} - {o.data for o in objs if o.visible_get()}:
        budget -= 3 * len(me.vertices)
        if budget < 0:
            break
        co = np.empty(3 * len(me.vertices), dtype=np.float32)
        me.vertices.foreach_get("co", co)
        out["m", me.name_full] = hashlib.blake2b(co.tobytes(), digest_size=16).hexdigest()
    return out


def _differ(a, b):
    """b: how it is now."""
    if any(a.get(k) != b.get(k) for k in a.keys() | b.keys() if k[0] not in "mf" or k[0] == "m" and k in a and k in b):
        return True
    named = [(_image(k[1]), a[k]) for k in a if k[0] == "f" and k in b and a[k] != b[k]]  # it names another file now
    return any(im and not _same_picture(im, was) for im, was in named)


def _settle(who=None):
    """Main thread. Did the last command that seemed to change nothing change something unseen? It costs too much to ask after
    every command: before somebody else works here or looks at it, before a save, and with every autosave.
    who: (token, agent) of the command that comes now; nothing to ask while the same one goes on."""
    by = UNSEEN["by"]
    if who and (by and (by["token"], by["agent"]) == who or not by and (UNSEEN["sig"] is not None or UNSEEN["last"] == who)):
        return
    if by or UNSEEN["sig"] is None:
        now, before = _unseen_sig(), UNSEEN["sig"]
        UNSEEN.update(sig=now, by=None)
        if by and before is not None and _differ(before, now):
            STATUS.update(changer=_khash(by["token"]), changer_label=by["label"])
            if TRACK:
                TRACK.late(by["at"], _things(), by, len(bpy.data.objects))
                _told()


def _image_key(im):
    """(its pixels as they are in memory, their name)"""
    px = np.empty(im.size[0] * im.size[1] * im.channels, dtype=np.float32)
    im.pixels.foreach_get(px)
    if not im.is_float:
        px = np.rint(px * 255.0).clip(0, 255).astype(np.uint8)
    return px, hashlib.blake2b(px.tobytes(), digest_size=16, person=b"f32" if im.is_float else b"u8").hexdigest() + ".npy"


def _save_images(blend, store=None, sub="images", names=None, look=False):
    """Writes the pixels only this process has, exactly as they are in memory. Each version is stored once, named by its
    content, in <folder>/images (look: _unseen_sig need not read them again); <file>.images.json says which ones the .blend needs. Call it BEFORE saving the
    .blend: a .blend on disk then always has its images. names: only these images of this file.
    -> (file names used, images that could not be written)"""
    imgs = [im for im in _memory_images() if names is None or im.name in names and im.library is None] if np is not None else []
    if look:
        UNSEEN["images"] = {}
    if not imgs:
        with contextlib.suppress(FileNotFoundError):
            os.remove(_images_index(blend))  # of an older version of the same file
        return set(), []
    folder = store or os.path.join(os.path.dirname(blend), sub)
    os.makedirs(folder, exist_ok=True)
    index, lost = [], []
    for im in imgs:
        w, h = im.size
        px, name = _image_key(im)
        if look:
            UNSEEN["images"][im.name_full] = name
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            try:
                with open(path + ".tmp", "wb") as f:
                    np.save(f, px)
                os.replace(path + ".tmp", path)
            except Exception as e:  # the others are still worth keeping
                with contextlib.suppress(OSError):
                    os.remove(path + ".tmp")
                lost.append(f"{im.name} ({e})")
                continue
        index.append({"name": im.name, "lib": _full(im.library.filepath) if im.library else None, "w": w, "h": h,
                      "float": bool(im.is_float), "channels": im.channels, "file": name, "held": _own_picture(im)})
    with open(_images_index(blend) + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"store": os.path.abspath(store) if store else sub, "images": index, "lost": lost}, f)
    os.replace(_images_index(blend) + ".tmp", _images_index(blend))
    return {e["file"] for e in index}, lost


def _load_images(blend, into=None):
    """Puts back what _save_images wrote. Returns what could not be restored (nothing without an index).
    into: {name in that file: image here}, for a file that was linked or appended (a name that existed already gets a number)."""
    try:
        with open(_images_index(blend), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        return [f"painted images not restored: {e}"]
    folder = os.path.join(os.path.dirname(blend), data["store"])  # an absolute store wins
    lost = [f"image {x} was not saved" for x in data.get("lost") or []]
    for e in data["images"]:
        if into is not None and (e["lib"] or e["name"] not in into):  # not what came from here
            continue
        try:
            im = into.get(e["name"]) if into is not None else next(
                (i for i in bpy.data.images if i.name == e["name"] and (_full(i.library.filepath) if i.library else None) == (e["lib"] and _full(e["lib"]))), None)
            if im is None:
                raise RuntimeError("not in the file")
            if e["lib"] and im.is_dirty or _painted_since(im, e["held"]):  # its own file had it, and that may be newer
                continue
            px = np.load(os.path.join(folder, e["file"]), allow_pickle=False)
            if not e["float"]:
                px = px.astype(np.float32) / 255.0
            if tuple(im.size) != (e["w"], e["h"]) or im.channels != e["channels"] or bool(im.is_float) != e["float"]:
                im.source = "GENERATED"  # its file is missing or is another image now: only these pixels are right
                im.generated_width, im.generated_height = e["w"], e["h"]
                im.use_generated_float = e["float"]
            if len(im.pixels) != px.size:
                raise RuntimeError("another size")
            im.pixels.foreach_set(px)
            im.update()
        except Exception as ex:
            lost.append(f"image {e.get('name')!r} not restored ({ex})")
    return lost


def _tell(text):
    """Said once to the agent, as `warning` in its next answer."""
    STATUS["tell"] = " | ".join(x for x in (STATUS.get("tell"), text) if x)[:600]


def _timeline_frames(v):
    """timeline: a count (2-48, spread over the scene frame range) or an explicit list of frame numbers."""
    if v in (None, False, 0, "", []):
        return None
    sc = bpy.context.scene
    if isinstance(v, (list, tuple)):
        fr = [int(x) for x in v][:48]
    else:
        k = int(v)
        if k < 2 or k > 48:
            raise ValueError("timeline must be 2-48 frames or a list of frame numbers")
        a, b = sc.frame_start, sc.frame_end
        fr = sorted({round(a + (b - a) * i / (k - 1)) for i in range(k)})
    if not fr:
        raise ValueError("timeline has no frames")
    return fr


def _wire_instances(names, most=300_000, boxes=40_000):
    """Everything the named objects instance, in world space, joined into one mesh per look (materials and colour).
    What would pass `most` faces is drawn as its box, the heaviest first. -> ([(vertices, faces..., materials, colour)], warning)"""
    kinds, warn = {}, None
    for inst in _instances(names):
        ob = inst.object
        if not inst.show_self or ob.type not in MESH_TYPES or ob.display_type in ("WIRE", "BOUNDS"):
            continue
        key = (ob.original.name_full, ob.data.as_pointer() if ob.data else 0)
        if key not in kinds:
            k = kinds[key] = {"name": ob.original.name, "at": [], "faces": 0, "color": tuple(ob.color)}
            with contextlib.suppress(RuntimeError):
                me = ob.to_mesh()
                if me is None:  # its nodes only instance things: they come as entries of their own
                    continue
                nv, nf, nl = len(me.vertices), len(me.polygons), len(me.loops)
                co, vi = np.empty(nv * 3, np.float32), np.empty(nl, np.int32)
                start, mat = np.empty(nf, np.int32), np.empty(nf, np.int32)
                me.vertices.foreach_get("co", co)
                me.loops.foreach_get("vertex_index", vi)
                me.polygons.foreach_get("loop_start", start)
                me.polygons.foreach_get("material_index", mat)
                mats = [m.original if m else None for m in me.materials]
                if ob.original != inst.parent.original:  # materials linked to the object, not to its mesh
                    for j, slot in enumerate(ob.original.material_slots):
                        if slot.link == "OBJECT" and j < len(mats):
                            mats[j] = slot.material
                k.update(co=co.reshape(-1, 3), vi=vi, start=start, mat=mat, mats=mats, faces=nf)
                ob.to_mesh_clear()
        kinds[key]["at"].append([x for row in inst.matrix_world for x in row])
    kinds = [k for k in kinds.values() if k["faces"]]
    total, boxed = sum(k["faces"] * len(k["at"]) for k in kinds), 0
    for k in sorted(kinds, key=lambda k: -k["faces"] * len(k["at"])):
        if total <= most:
            break
        if k["faces"] <= 6:
            continue
        total -= (k["faces"] - 6) * len(k["at"])
        boxed += len(k["at"])
        lo, hi = k["co"].min(0), k["co"].max(0)
        k["co"] = np.array([[(lo, hi)[x >> a & 1][a] for a in range(3)] for x in range(8)], np.float32)
        k["vi"] = np.array([0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3], np.int32)
        k.update(start=np.arange(6, dtype=np.int32) * 4, mat=np.full(6, k["mat"][0] if len(k["mat"]) else 0, np.int32), faces=6)
    left = max(boxes, most // 6)
    if boxed:
        warn = f"wireframe: {boxed} instances drawn as boxes (over {most} faces)"
    looks = {}
    for k in kinds:
        if len(k["at"]) > left:
            warn = f"wireframe: only {max(boxes, most // 6)} of {sum(len(q['at']) for q in kinds)} instances drawn"
        at = np.array(k["at"][:left], np.float64).reshape(-1, 4, 4)
        left -= len(at)
        if not len(at):
            continue
        co = (np.einsum("nij,vj->nvi", at[:, :3, :3], k["co"].astype(np.float64)) + at[:, None, :3, 3]).reshape(-1, 3)
        n, nv, nl = len(at), len(k["co"]), len(k["vi"])
        looks.setdefault((tuple(m.name_full if m else None for m in k["mats"]), k["color"]), [k["mats"], []])[1].append(
            (co, np.tile(k["vi"], n) + np.repeat(np.arange(n, dtype=np.int32) * nv, nl),
             np.tile(k["start"], n) + np.repeat(np.arange(n, dtype=np.int32) * nl, k["faces"]), np.tile(k["mat"], n)))
    out = []
    for (_, color), (mats, bits) in looks.items():
        v0 = np.cumsum([0] + [len(b[0]) for b in bits])
        l0 = np.cumsum([0] + [len(b[1]) for b in bits])
        out.append((np.concatenate([b[0] for b in bits]), np.concatenate([b[1] + v for b, v in zip(bits, v0)]),
                    np.concatenate([b[2] + v for b, v in zip(bits, l0)]), np.concatenate([b[3] for b in bits]), mats, color))
    return out, warn


def _wire_copies(obs, tag, size, rig, scene_cam=False, instances=(), px=None):
    """World-space copies of the evaluated meshes with a Wireframe modifier about 1.5 px thick at this tile size."""
    dg = bpy.context.evaluated_depsgraph_get()
    lo, hi = _bounds(obs)
    if instances or not obs:
        pts = np.concatenate([x[0] for x in instances] + ([np.array([lo, hi])] if obs else [])) if instances else np.zeros((1, 3))
        lo, hi = mathutils.Vector(pts.min(0).tolist()), mathutils.Vector(pts.max(0).tolist())
    thick = max((hi - lo).length, 1e-3) * 1.08 * 1.5 / size  # orbit: the target fills the tile
    cam = bpy.context.scene.camera if scene_cam else None
    if cam is not None:  # the user's camera decides how big the model looks
        cd = cam.data
        if cd.type == "ORTHO":
            world_px = cd.ortho_scale / size
        else:
            d = max((cam.matrix_world.translation - (lo + hi) / 2).length, 1e-3)
            world_px = 2 * d * math.tan(cd.angle / 2) / size
        thick = 1.5 * world_px
    elif px:
        thick = 1.5 * px
    out = []
    sc = bpy.context.scene
    for i, o in enumerate(list(obs) + list(instances)):
        if isinstance(o, tuple):
            co, vi, start, mat, mats, color = o
            me = bpy.data.meshes.new(f"hub_wire_{tag}")
            rig.append(("mesh", me))
            me.vertices.add(len(co))
            me.vertices.foreach_set("co", co.astype(np.float32).ravel())
            me.loops.add(len(vi))
            me.loops.foreach_set("vertex_index", vi)
            me.polygons.add(len(start))
            me.polygons.foreach_set("loop_start", start)
            for m in mats:
                me.materials.append(m)
            me.polygons.foreach_set("material_index", np.clip(mat, 0, max(len(mats) - 1, 0)).astype(np.int32))
            me.update(calc_edges=True)
        else:
            me, color = bpy.data.meshes.new_from_object(o.evaluated_get(dg)), o.color
            rig.append(("mesh", me))
            me.transform(o.evaluated_get(dg).matrix_world)  # world space: the thickness is in metres whatever the object scale
        wo = bpy.data.objects.new(f"hub_wire_{tag}_{i}", me)
        rig.append(("object", wo))
        wo.color = color
        for j, slot in enumerate(() if isinstance(o, tuple) else o.material_slots):  # object-linked materials too
            if j < len(wo.material_slots) and slot.link == "OBJECT":
                wo.material_slots[j].link = "OBJECT"
                wo.material_slots[j].material = slot.material
        md = wo.modifiers.new("wire", "WIREFRAME")
        if px and len(me.edges):  # a dense model far away: wires wider than its faces would turn them inside out
            e, v = np.empty(len(me.edges) * 2, np.int32), np.empty(len(me.vertices) * 3, np.float32)
            me.edges.foreach_get("vertices", e)
            me.vertices.foreach_get("co", v)
            v = v.reshape(-1, 3)[e.reshape(-1, 2)]
            md.thickness = min(thick, 0.5 * float(np.median(np.linalg.norm(v[:, 0] - v[:, 1], axis=1))) or thick)
        else:
            md.thickness = thick
        md.use_relative_offset = False
        sc.collection.objects.link(wo)
        out.append((wo, me))
    return out


def _emits(o):
    return [m for m in o.modifiers if m.type == "PARTICLE_SYSTEM" and m.particle_system.settings.type == "EMITTER"
            and not m.particle_system.point_cache.is_baked]


def _moved_by_sims():
    """What an unbaked rigid body world or emitter has moved, and what follows it: a scene of its own would start it again.
    -> {name: True when its shape or its instances depend on it, not only its place}"""
    sc = bpy.context.scene
    rbw, fall = sc.rigidbody_world, set()
    if rbw is not None and rbw.enabled and rbw.collection and not (rbw.point_cache and rbw.point_cache.is_baked):
        fall = {o.name for o in rbw.collection.objects if o.rigid_body and o.rigid_body.type == "ACTIVE"}
    emit = {o.name for o in sc.objects if _emits(o)}
    if not fall and not emit:
        return {}
    place, shape, near, nodes = {}, {}, {}, {}

    def names(vals):
        return {n for v in vals if v is not None for n in ([v.name] if isinstance(v, bpy.types.Object) else [q.name for q in v.all_objects])}

    def driven(idb):
        ad = getattr(idb, "animation_data", None)
        return [t.id for d in ad.drivers for v in d.driver.variables for t in v.targets if isinstance(t.id, bpy.types.Object)] if ad else []

    def aims(o):
        cons = list(o.constraints) + [c for b in (o.pose.bones if o.pose else ()) for c in b.constraints]
        return [v for c in cons for v in _uses(c)] + [t.target for c in cons if c.type == "ARMATURE" for t in c.targets]
    for o in bpy.data.objects:
        place[o.name] = names([o.parent] + aims(o) + driven(o))
        near[o.name] = names([v for m in o.modifiers if m.type in ("NODES", "PARTICLE_INSTANCE") for v in _uses(m)]
                             + [o.instance_collection if o.instance_type == "COLLECTION" else None])
        shape[o.name] = near[o.name] | names([v for m in o.modifiers for v in _uses(m)] + [v for ps in o.particle_systems for v in _uses(ps.settings)]
                                             + driven(o.data) + driven(getattr(o.data, "shape_keys", None)))
        if o.instance_type in ("VERTS", "FACES"):
            shape[o.name] |= {c.name for c in o.children_recursive}
    hit, more = {n: False for n in fall}, True
    while more:
        more = {n for n in place if n not in hit and (place[n] | shape[n]) & hit.keys()}
        hit.update((n, False) for n in more)
    more = emit | {n for n in near if near[n] & emit}  # the emitter itself stays where it is, its particles do not
    hit.update((n, False) for n in more)
    return {n: bool(shape.get(n, set()) & hit.keys()) for n in hit}


OWN_STATE = {"CLOTH", "SOFT_BODY", "FLUID", "DYNAMIC_PAINT", "EXPLODE", "OCEAN", "SURFACE"}


def _frozen(objs, hit, rig, tag):
    """Copies of these objects as they stand now, without their simulation. -> {name: [copies]}"""
    dg = bpy.context.evaluated_depsgraph_get()
    holder = bpy.data.objects.new(f"hub_still_{tag}", None)
    rig.append(holder)
    made, out = {}, {}

    def put(c, at):
        """At this matrix, whatever its shear: the parent's inverse can hold any."""
        rig.append(c)
        c.delta_location, c.delta_rotation_euler, c.delta_rotation_quaternion, c.delta_scale = (0, 0, 0), (0, 0, 0), (1, 0, 0, 0), (1, 1, 1)
        c.parent, c.matrix_basis = holder, mathutils.Matrix()
        c.matrix_parent_inverse = at
        return c

    def same(o, at):  # the object itself: it keeps its modifiers, materials, lamp or lens
        c = o.copy()
        c.name = f"hub_still_{tag}"
        c.animation_data_clear()
        c.constraints.clear()
        for m in _emits(c):
            c.modifiers.remove(m)
        return put(c, at)

    def shape(ev, o, at, key):  # its evaluated mesh
        if key not in made:
            made[key] = None
            with contextlib.suppress(RuntimeError):  # nothing to draw
                made[key] = bpy.data.meshes.new_from_object(ev)
                rig.append(made[key])
        if made[key] is None:
            return None
        c = bpy.data.objects.new(f"hub_still_{tag}", made[key])
        c.color = o.color
        for k in o.keys():
            with contextlib.suppress(Exception):
                c[k] = o[k]
        for j, slot in enumerate(o.material_slots):
            if j < len(c.material_slots) and slot.link == "OBJECT":
                c.material_slots[j].link = "OBJECT"
                c.material_slots[j].material = slot.material
        return put(c, at)

    dusty = any(_emits(o) for o in bpy.context.scene.objects)

    def bent(o):  # removing the copy of a rigid body would start the emitters again
        return hit.get(o.name) or dusty and o.rigid_body or any(m.type in OWN_STATE for m in o.modifiers)
    spread, drops = set(), {c.name for o in objs if o.instance_type in ("VERTS", "FACES") for c in o.children_recursive}
    for o in objs:
        ev, emits = o.evaluated_get(dg), _emits(o)
        out[o.name] = got = []
        if o.name in drops or o.type == "ARMATURE":
            continue
        if emits or hit[o.name]:
            spread.add(o.name)
        if (emits or o.instance_type != "NONE" and hit[o.name]) and not o.show_instancer_for_render or o.type == "EMPTY" and hit[o.name]:
            continue
        at = ev.matrix_world.copy()
        c = shape(ev, o, at, o.name) if o.type in MESH_TYPES and bent(o) else same(o, at)
        if c is not None:
            if o.name in spread and c.instance_type != "NONE":
                c.instance_type = "NONE"
            got.append(c)
    many = {}
    for i in _instances(spread):
        ob = i.object
        if i.show_self and ob.type in MESH_TYPES | DRAWN_TYPES | {"LIGHT"} and ob.display_type not in ("WIRE", "BOUNDS"):
            own = ob.original.name == i.parent.original.name  # a piece of geometry made by its nodes
            many.setdefault((i.parent.original.name, ob.original.name, ob.data.as_pointer() if own and ob.data else 0), []).append(i.matrix_world.copy())
            key = (ob.original.name, ob.data.as_pointer() if own and ob.data else 0)
            if (own or bent(ob.original)) and ob.type in MESH_TYPES and key not in made:
                shape(ob, ob.original, mathutils.Matrix(), key)
    for (user, name, ptr), ats in many.items():
        o, key = bpy.data.objects[name], (name, ptr)

        def one(at):
            return shape(None, o, at, key) if key in made else same(o, at)
        if len(ats) > 24:
            src = one(mathutils.Matrix())
            got = [_spread(src, ats, rig, tag)] if src is not None else []
        else:
            got = [one(at) for at in ats]
        for c in got:
            if c is not None:
                c.hide_render = c.hide_viewport = False
                if c.type in MESH_TYPES and c.instance_type != "NONE":
                    c.instance_type = "NONE"
                out[user].append(c)
    return out


def _spread(src, ats, rig, tag):
    """One object that instances `src` at these matrices: thousands of particles cost what one object costs."""
    me = bpy.data.meshes.new(f"hub_still_{tag}")
    ng = bpy.data.node_groups.new(f"hub_still_{tag}", "GeometryNodeTree")
    rig += [me, ng]
    parts = [at.decompose() for at in ats]
    me.vertices.add(len(ats))
    me.vertices.foreach_set("co", [x for loc, _, _ in parts for x in loc])
    me.attributes.new("hub_rot", "QUATERNION", "POINT").data.foreach_set("value", [x for _, q, _ in parts for x in q])
    me.attributes.new("hub_size", "FLOAT_VECTOR", "POINT").data.foreach_set("vector", [x for _, _, v in parts for x in v])
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    a, b, info, inst, rot, big = [ng.nodes.new(k) for k in (
        "NodeGroupInput", "NodeGroupOutput", "GeometryNodeObjectInfo", "GeometryNodeInstanceOnPoints",
        "GeometryNodeInputNamedAttribute", "GeometryNodeInputNamedAttribute")]
    info.inputs["Object"].default_value = src
    info.inputs["As Instance"].default_value = True
    rot.data_type, big.data_type = "QUATERNION", "FLOAT_VECTOR"
    rot.inputs["Name"].default_value, big.inputs["Name"].default_value = "hub_rot", "hub_size"
    out = lambda n: next(q for q in n.outputs if q.enabled)
    ng.links.new(a.outputs[0], inst.inputs["Points"])
    ng.links.new(info.outputs["Geometry"], inst.inputs["Instance"])
    ng.links.new(out(rot), inst.inputs["Rotation"])
    ng.links.new(out(big), inst.inputs["Scale"])
    ng.links.new(inst.outputs[0], b.inputs[0])
    c = bpy.data.objects.new(f"hub_still_{tag}", me)
    rig.append(c)
    c.color = src.color
    c.modifiers.new("spread", "NODES").node_group = ng
    return c


def _drop_wires(wires, rig):
    for wo, me in wires:
        with contextlib.suppress(Exception):
            bpy.data.objects.remove(wo)
        with contextlib.suppress(Exception):
            bpy.data.meshes.remove(me)
        rig[:] = [x for x in rig if x[1] is not wo and x[1] is not me]


_ANIM_COLLS = ("objects", "meshes", "materials", "shape_keys", "cameras", "lights", "worlds", "node_groups",
               "armatures", "curves", "hair_curves", "scenes", "grease_pencils", "grease_pencils_v3", "lattices",
               "particles", "textures", "speakers", "metaballs", "volumes", "pointclouds", "linestyles",
               "cache_files", "masks", "movieclips")
_CUSTOM_KEY = re.compile(r"""^(.*)\[(["'])(.*)\2\]$""")  # ...["key"]: a custom property


def _fcurves(action, slot=None):
    """slot: only those of this user of the action."""
    fcs = getattr(action, "fcurves", None)
    if fcs is None:  # 5.x layered actions
        fcs = []
        with contextlib.suppress(Exception):
            fcs = [fc for layer in action.layers for strip in layer.strips for cb in strip.channelbags if slot is None or cb.slot == slot for fc in cb.fcurves]
    return list(fcs or [])


def _unbaked_sims():
    """Simulation caches a frame jump would reset (and returning to the frame would not rebuild)."""
    sc = bpy.context.scene
    out = []
    rbw = sc.rigidbody_world
    if rbw is not None and rbw.enabled and rbw.collection and len(rbw.collection.objects) \
            and not (rbw.point_cache and rbw.point_cache.is_baked):
        out.append("rigid body world")
    for o in sc.objects:
        for m in o.modifiers:
            pc = getattr(m, "point_cache", None)
            if pc is not None and not pc.is_baked:
                out.append(f"{o.name}: {m.type.lower()}")
            elif m.type == "FLUID" and getattr(m, "fluid_type", "") == "DOMAIN":
                out.append(f"{o.name}: fluid domain")
            elif m.type == "NODES" and m.node_group and any(
                    n.bl_idname == "GeometryNodeSimulationOutput" for n in _all_nodes(m.node_group, set())):
                out.append(f"{o.name}: geometry nodes simulation")  # bake state is not exposed reliably: assume unbaked
        for ps in getattr(o, "particle_systems", []):
            if ps.settings.type == "EMITTER" or getattr(ps.settings, "use_hair_dynamics", False) or ps.use_hair_dynamics:
                if not ps.point_cache.is_baked:
                    out.append(f"{o.name}: particles {ps.name}")
    return out


def _animated_values():
    """Current values of every animated property, so a temporary frame change does not lose unkeyed edits."""
    out, seen = [], set()
    for cn in _ANIM_COLLS:
        for idb in getattr(bpy.data, cn, []) or []:
            ad = getattr(idb, "animation_data", None)
            if not ad:
                continue
            actions = [ad.action] if ad.action else []
            with contextlib.suppress(Exception):  # NLA-only animation too
                actions += [st.action for tr in ad.nla_tracks for st in tr.strips if st.action]
            for act in actions:
                for fc in _fcurves(act):
                    k = (idb.as_pointer(), fc.data_path, fc.array_index)
                    if k in seen:
                        continue
                    seen.add(k)
                    with contextlib.suppress(Exception):
                        prop = idb.path_resolve(fc.data_path)
                        if hasattr(prop, "__len__") and not isinstance(prop, str):
                            out.append((idb, fc.data_path, fc.array_index, prop[fc.array_index]))
                        else:
                            out.append((idb, fc.data_path, -1, prop))
    return out


def _restore_animated(vals):
    for idb, path, idx, v in vals:
        with contextlib.suppress(Exception):
            m = _CUSTOM_KEY.match(path)
            if m:  # custom property: ["key"] or pose.bones["Arm"]["ik"]
                owner = idb.path_resolve(m.group(1)) if m.group(1) else idb
                key = m.group(3).replace('\\"', '"').replace("\\'", "'")
                if idx < 0:
                    owner[key] = v
                else:
                    owner[key][idx] = v
            elif idx < 0:
                if "." in path:
                    owner_path, attr = path.rsplit(".", 1)
                    setattr(idb.path_resolve(owner_path), attr, v)
                else:
                    setattr(idb, path, v)
            else:
                idb.path_resolve(path)[idx] = v
    if vals:
        with contextlib.suppress(Exception):
            bpy.context.view_layer.update()


def _join_tiles(files, cols, tile_w, tile_h, path):
    """Pictures of one size -> one contact sheet, first one top left."""
    rows = math.ceil(len(files) / cols)
    grid = np.zeros((rows * tile_h, cols * tile_w, 4), dtype=np.float32)
    for i, p in enumerate(files):
        img = bpy.data.images.load(p, check_existing=False)
        img.colorspace_settings.is_data = True
        px = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(img.size[1], img.size[0], 4)
        rr, cc = divmod(i, cols)
        y0 = (rows - 1 - rr) * tile_h
        ph, pw = min(tile_h, px.shape[0]), min(tile_w, px.shape[1])
        grid[y0:y0 + ph, cc * tile_w:cc * tile_w + pw] = px[:ph, :pw]
        bpy.data.images.remove(img)
    img = bpy.data.images.new("hub_sheet", cols * tile_w, rows * tile_h, alpha=True)
    img.colorspace_settings.is_data = True
    img.pixels.foreach_set(grid.ravel())
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    bpy.data.images.remove(img)
    return path


def _directions(n=40):
    """n directions spread over half a sphere"""
    k = np.arange(n) + 0.5
    z, a = 1 - k / n, k * math.pi * (3 - math.sqrt(5))
    r = np.sqrt(1 - z ** 2)
    return np.c_[r * np.cos(a), r * np.sin(a), z]


def _points(obs, most=20_000):
    """World positions of the evaluated vertices of each object (every k-th of a dense one), and the outermost points of
    everything, instances too: the tip of a horn may be a handful of vertices. -> [points per object], outermost points"""
    dg, out, tips = bpy.context.evaluated_depsgraph_get(), [], [_instance_corners({o.name for o in obs})]
    far = _directions()
    for o in obs:
        ev = o.evaluated_get(dg)
        try:
            me = ev.to_mesh()
            co = np.empty(len(me.vertices) * 3 if me else 0, np.float32)
            if me:
                me.vertices.foreach_get("co", co)
            ev.to_mesh_clear()
        except RuntimeError:
            co = np.empty(0, np.float32)
        co = co.reshape(-1, 3)
        co = np.c_[co, np.ones(len(co))] @ np.array(ev.matrix_world, np.float64).T[:, :3]
        step = max(1, len(co) // most)
        if step > 1:
            d = co @ far.T
            tips.append(co[np.unique(np.r_[d.argmin(0), d.argmax(0)])])
        out.append(co[::step])
    return out, np.concatenate(tips)


def _motion_view(track, tips, center, dist, angle):
    """Three-quarter view of an animation: of 8 sides, the one where what moves moves across the picture and is not
    behind the model; and as close as everything stays in the picture. -> azimuth, point looked at, distance"""
    every = np.concatenate([p for f in track for p in f] + tips) if track else np.zeros((0, 3))
    if not len(every) or not np.isfinite(every).all():
        return 30.0, center, dist
    same = [k for k in range(len(track[0])) if len({len(f[k]) for f in track}) == 1 and len(track[0][k])]
    pos = np.stack([np.concatenate([f[k] for k in same]) for f in track]) if same else np.zeros((1, 0, 3))
    d = pos - pos.mean(0) if same else pos
    C = np.einsum("fvi,fvj->ij", d, d)
    how = (d ** 2).sum((0, 2))
    mid = (every.min(0) + every.max(0)) / 2
    size = max(float(np.linalg.norm(every.max(0) - every.min(0))) / 2, 1e-9)

    def toward(az):
        a, e = math.radians(az), math.radians(20)
        return np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])
    best = 30.0
    if np.trace(C) > 1e-10 * size ** 2 * max(d.shape[1], 1):
        near = (how[:, None] * (pos.mean(0) - mid)).sum(0) / how.sum() / size
        best = max((30 + 45 * k for k in range(8)),
                   key=lambda az: 1 - toward(az) @ C @ toward(az) / np.trace(C) + 0.6 * (near @ toward(az)) + 0.05 * (az == 30))
    v = toward(best)
    right = np.cross([0, 0, 1.0], v)
    right /= np.linalg.norm(right)
    up = np.cross(v, right)
    x, y, z = every @ right, every @ up, every @ v
    t = math.tan(angle / 2)
    cx, cy, cz = [(a.min() + a.max()) / 2 for a in (x, y, z)]
    for _ in range(4):  # perspective: re-center on what is really in the picture
        far = float(np.max(z - cz + np.maximum(np.abs(x - cx), np.abs(y - cy)) / t))
        w = np.maximum(far - (z - cz), 1e-9)
        cx += float(((x - cx) / w).min() + ((x - cx) / w).max()) / 2 * far
        cy += float(((y - cy) / w).min() + ((y - cy) / w).max()) / 2 * far
    far = float(np.max(z - cz + np.maximum(np.abs(x - cx), np.abs(y - cy)) / t))
    return best, mathutils.Vector((right * cx + up * cy + v * cz).tolist()), max(far, 1e-3) * 1.08


def _picture(req, obs, also, n, size, shading, timeline, scene_cam, tag, out_dir, saved, play):
    """Renders the n views in the context's scene, which exists only for this. -> files, sheet, warning"""
    sc, vl = bpy.context.scene, bpy.context.view_layer
    spread = {c for o in obs + also if o.instance_type in ("VERTS", "FACES") for c in o.children_recursive}
    obs = [o for o in obs if o not in spread]  # drawn on the carrier only, not where they are modelled
    isolate = req.get("isolate", True)
    r = sc.render
    shd = sc.display.shading
    vs = sc.view_settings
    lit = shading in LIT
    # scene camera: tiles keep the render aspect (before resolution and pixel aspect are forced below)
    aspect = (r.resolution_y * r.pixel_aspect_y) / max(r.resolution_x * r.pixel_aspect_x, 1e-6)
    if scene_cam:  # longest side = size, the other keeps the camera's aspect (same framing as the user's camera)
        tile_w, tile_h = (size, max(16, round(size * aspect))) if aspect <= 1 else (max(16, round(size / aspect)), size)
    else:
        tile_w, tile_h = size, size
    fixed = req.get("fixed_view")  # hub_screenshot without a window: one camera, its own aspect
    if fixed:
        tile_w, tile_h = fixed["w"], fixed["h"]
    wires = []
    # anything that would make the review differ from the model itself: forced off
    neutral = [(r, "use_compositing", False), (r, "use_sequencer", False), (r, "use_border", False),
               (r, "pixel_aspect_x", 1.0), (r, "pixel_aspect_y", 1.0), (r, "use_multiview", False),
               (r, "use_freestyle", False), (r, "use_motion_blur", False), (r, "use_simplify", False),
               (vs, "exposure", 0.0), (vs, "gamma", 1.0), (vs, "use_curve_mapping", False),
               (sc, "background_set", None), (vl, "use", True)]
    if hasattr(vl, "material_override"):
        neutral.append((vl, "material_override", None))
    if hasattr(vl, "samples"):
        neutral.append((vl, "samples", 0))
    cy = getattr(sc, "cycles", None)
    ee = getattr(sc, "eevee", None)
    frames, sheet, cam, cam_data = [], None, None, None
    rig = []  # temporary lights/world/wire copies, removed in finally
    warn = off = None
    try:
        for obj, attr, v in neutral:
            with contextlib.suppress(Exception):
                setattr(obj, attr, v)
        if not scene_cam:
            sc.timeline_markers.clear()  # a camera bound to a marker would take over
        vl.update()
        cutters = {i.object.original for i in bpy.context.evaluated_depsgraph_get().object_instances
                   if i.is_instance and i.object.display_type in ("WIRE", "BOUNDS")}
        for o in cutters:  # inside a kit: drawn as lines, not as a block
            if not o.hide_render:
                saved.append((o, "hide_render", False))
                o.hide_render = True
        if scene_cam:
            cam = None  # the user's camera, untouched
        else:
            cam_data = bpy.data.cameras.new(f"hub_cam_{tag}")
            cam = bpy.data.objects.new(f"hub_cam_{tag}", cam_data)
            sc.collection.objects.link(cam)
        if lit:
            if shading == "cycles":
                try:
                    r.engine = "CYCLES"
                except TypeError as e:
                    raise RuntimeError("the Cycles add-on is disabled in this Blender: enable it, or use "
                                       "shading='rendered' (EEVEE) or 'solid'") from e
                if cy is not None:
                    cy.samples = 16  # + denoising: clean at <= 1024 px per view
                    with contextlib.suppress(Exception):
                        cy.use_denoising = True
                    with contextlib.suppress(Exception):
                        cy.use_adaptive_sampling = True
            else:
                _set_eevee(r)
                if ee is not None and hasattr(ee, "taa_render_samples"):
                    ee.taa_render_samples = 16  # at <= 1024 px per view more samples change nothing visible
            no_light = sc.world is None and not any(o.type == "LIGHT" for o in sc.objects)
            if isolate or no_light:  # same light for every review: the hub's rig, not whatever the scene has
                tw = bpy.data.worlds.new(f"hub_world_{tag}")
                rig.append(("world", tw))
                tw.color = (0.25, 0.26, 0.28)
                if tw.node_tree is None and hasattr(tw, "use_nodes"):
                    with contextlib.suppress(Exception):
                        tw.use_nodes = True
                bg = tw.node_tree.nodes.get("Background") if tw.node_tree else None
                if bg is not None:
                    bg.inputs[0].default_value = (0.25, 0.26, 0.28, 1.0)
                    bg.inputs[1].default_value = 1.0
                sc.world = tw
                for nm, energy, rot in (("key", 4.0, (math.radians(50), 0, math.radians(35))),
                                        ("fill", 1.0, (math.radians(65), 0, math.radians(215)))):
                    ld = bpy.data.lights.new(f"hub_{nm}_{tag}", "SUN")
                    rig.append(("light", ld))
                    ld.energy = energy
                    lo_ = bpy.data.objects.new(f"hub_{nm}_{tag}", ld)
                    rig.append(("object", lo_))
                    lo_.rotation_euler = rot
                    sc.collection.objects.link(lo_)
        else:
            _set_workbench(r)
            shd.light = "STUDIO"
            want = req.get("color", "MATERIAL")
            try:
                shd.color_type = want
            except TypeError:  # 5.3: VERTEX; 4.x: ATTRIBUTE
                alt = {"ATTRIBUTE": "VERTEX", "VERTEX": "ATTRIBUTE"}.get(want)
                shd.color_type = alt if alt else "MATERIAL"
            shd.show_cavity = True
            if shading == "xray":
                shd.show_xray = True
                shd.xray_alpha = 0.35
            if shading == "wireframe":  # Workbench ignores display_type WIRE: wire copies of the evaluated meshes
                for o in obs + [*spread] + [o for o in also if o.type == "EMPTY"]:
                    if o.name in sc.collection.objects:
                        if off is None:
                            off = bpy.data.collections.new(f"hub_off_{tag}")
                            sc.collection.children.link(off)
                            off.hide_render = True
                        off.objects.link(o)
                        sc.collection.objects.unlink(o)
                vl.update()
                on = [o for o in obs + also if not (o.hide_render or _keyed_off(o, sc.frame_current_final))]
                inst, warn = _wire_instances({o.name for o in on})
                wires = _wire_copies([o for o in obs if o in on], tag, size, rig, scene_cam, inst)
        r.resolution_x, r.resolution_y = tile_w, tile_h
        r.resolution_percentage = 100
        r.image_settings.file_format = "PNG"
        r.film_transparent = False
        with contextlib.suppress(TypeError):
            vs.view_transform = "Standard"
        with contextlib.suppress(TypeError):
            vs.look = "None"
        if not lit:
            tw = bpy.data.worlds.new(f"hub_world_{tag}")  # Workbench takes the background from the world
            rig.append(("world", tw))
            tw.color = (0.55, 0.57, 0.6)
            sc.world = tw
        if cam is not None:
            sc.camera = cam
            if timeline:  # frame the whole motion, not only the current pose
                lo, hi, track, tips = None, None, [], []
                for f in timeline:
                    play(f)
                    if np is not None:
                        for x, y in zip((track, tips), _points(obs + also)):
                            x.append(y)
                    a_, b_ = _bounds(obs + also)
                    lo = a_ if lo is None else mathutils.Vector(map(min, lo, a_))
                    hi = b_ if hi is None else mathutils.Vector(map(max, hi, b_))
            else:
                lo, hi = (mathutils.Vector(fixed["lo"]), mathutils.Vector(fixed["hi"])) if fixed else _bounds(obs + also)
            center = (lo + hi) / 2
            radius = max((hi - lo).length / 2, 1e-3)
            cam_data.lens_unit = "FOV"
            dist = radius / math.sin(cam_data.angle / 2) * 1.08
            tl_az = 30.0
            if timeline and np is not None:
                tl_az, center, dist = _motion_view(track, tips, center, dist, cam_data.angle)
            if fixed:
                lo_all, hi_all = lo, hi
                center, radius = mathutils.Vector(fixed["center"]), fixed["radius"]
                half = math.atan(math.tan(cam_data.angle / 2) * min(tile_w, tile_h) / max(tile_w, tile_h))
                dist = radius / math.sin(half) * 1.02
                radius = max(radius, (hi_all - center).length, (lo_all - center).length)  # clip planes: the whole scene
            cam_data.clip_start = max(dist - radius * 2, 1e-3) * 0.5
            cam_data.clip_end = dist + radius * 4
        el_lo, el_hi = req.get("elev", (-15.0, 60.0))
        with contextlib.suppress(Exception):  # a Material Preview / Rendered viewport would start its own GPU render
            LIVE["skip_turntable"] = any(sp.type == "VIEW_3D" and sp.shading.type in ("MATERIAL", "RENDERED")
                                         for w_ in bpy.context.window_manager.windows for a_ in w_.screen.areas
                                         for sp in a_.spaces)
        for i in range(n):
            LIVE["progress"] = f"{'timeline' if timeline else 'turntable'} {i + 1}/{n}"
            if timeline:
                play(timeline[i])
                if shading == "wireframe":  # the copies are meshes of one pose: rebuild them for this frame
                    _drop_wires(wires, rig)
                    on = [o for o in obs + also if not o.hide_render]
                    wires = _wire_copies([o for o in obs if o in on], tag, size, rig, scene_cam, _wire_instances({o.name for o in on})[0],
                                         cam is not None and 2 * dist * math.tan(cam_data.angle / 2) / size)
            if cam is not None:
                if fixed:
                    az, el = math.radians(fixed["az"]), math.radians(fixed["el"])
                elif timeline:  # one fixed three-quarter view for the whole strip, on the side where the motion shows
                    az, el = math.radians(tl_az), math.radians(20)
                else:
                    az = math.radians(i * 360.0 / n + 30)
                    el = math.radians(el_lo + (el_hi - el_lo) * (i / max(n - 1, 1)))
                pos = center + mathutils.Vector((math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el))) * dist
                cam.location = pos
                cam.rotation_euler = (center - pos).to_track_quat("-Z", "Y").to_euler()
            path = os.path.join(out_dir, f"{tag}_{i:02d}.png")
            r.filepath = path
            try:
                bpy.ops.render.render(write_still=True)
            except Exception as e:
                if shading == "rendered":
                    raise RuntimeError(f"shading='rendered' failed: {e}. EEVEE needs a Blender that can use the GPU "
                                       "(a window, or -b with a GPU); use shading='cycles' (CPU) or 'solid'") from e
                if shading == "cycles":
                    raise RuntimeError(f"shading='cycles' failed: {e}") from e
                raise
            frames.append(path)
            LIVE["rendering"] = False  # render.render returned: safe to draw
            _live_refresh(force=True)  # (_live_safe skips it while a viewport renders on its own)
        if np is not None and req.get("sheet", True):
            sheet = _join_tiles(frames, min(int(req.get("cols", 4)), n), tile_w, tile_h, os.path.join(out_dir, f"{tag}_sheet.png"))
    finally:
        if cam is not None:
            with contextlib.suppress(Exception):
                bpy.data.objects.remove(cam)
        if cam_data is not None:
            with contextlib.suppress(Exception):
                bpy.data.cameras.remove(cam_data)
        _drop_wires(wires, rig)
        if off is not None:
            bpy.data.collections.remove(off)
        for want in ("object", "light", "mesh", "world"):  # objects before the data they use
            for kind, idb in rig:
                if kind == want:
                    with contextlib.suppress(Exception):
                        {"object": bpy.data.objects, "light": bpy.data.lights, "world": bpy.data.worlds,
                         "mesh": bpy.data.meshes}[kind].remove(idb)
    return frames, sheet, warn


def _keyed_off(o, frame):
    """Its own keys hide it from renders at this frame, whatever the flag says now."""
    ad = o.animation_data
    return bool(ad and ad.action and any(fc.data_path == "hide_render" and not fc.mute and fc.evaluate(frame) >= .5 for fc in _fcurves(ad.action, getattr(ad, "action_slot", None))))


def _shown_later(o, layer, scripts=True):
    """Hidden now by its own animated flags alone (a muzzle flash, broken pieces): a frame of the timeline may show it."""
    ad = o.animation_data
    if o.name not in layer.objects or o.hide_get() or not any(not c.hide_render and not c.hide_viewport for c in o.users_collection):
        return False
    if scripts and _foreign_handlers():  # a script may show it
        return True
    if not ad:
        return False
    acts = [ad.action] if ad.action else []
    acts += [st.action for tr in ad.nla_tracks for st in tr.strips if st.action]
    paths = {fc.data_path for a in acts for fc in _fcurves(a)} | {d.data_path for d in ad.drivers}
    return bool(paths & {"hide_render", "hide_viewport"})


def _scene_readers(home):
    """The driver targets that read a property of this scene (its frame, a custom property)."""
    trees = [d.node_tree for cn in ("materials", "worlds", "lights", "scenes") for d in getattr(bpy.data, cn)
             if getattr(d, "node_tree", None)]
    out = []
    for idb in [d for cn in _ANIM_COLLS for d in getattr(bpy.data, cn, []) or []] + trees:
        ad = getattr(idb, "animation_data", None)
        for d in ad.drivers if ad else ():
            for v in d.driver.variables:
                if v.type == "SINGLE_PROP":
                    out += [g for g in v.targets if g.id == home]
    return out


def _turntable_render(req, obs, n, size, shading="solid", timeline=None, scene_cam=False):
    out_dir = req.get("out_dir") or os.path.join(ARGS["state"], "renders", ARGS["name"])
    os.makedirs(out_dir, exist_ok=True)
    tag = f"{req['_agent']}_{re.sub(r'[^A-Za-z0-9_-]', '', str(req.get('tag') or int(time.time() * 1000)))}"
    isolate = req.get("isolate", True)
    home, layer = bpy.context.scene, bpy.context.view_layer
    also = [o for o in (bpy.data.objects.get(n_) for n_ in req.get("also") or ()) if o is not None]
    drawn = obs + also
    if not isolate:  # and the rest of the scene, as it is seen (at some frame of a timeline)
        drawn = drawn + [o for o in home.objects if o not in drawn and o.display_type not in ("WIRE", "BOUNDS")
                         and (o.visible_get() and not o.hide_render or timeline and _shown_later(o, layer))]
    drawn = drawn + [c for o in drawn if o.instance_type in ("VERTS", "FACES") for c in o.children_recursive if c not in drawn]
    anim_vals = _animated_values()  # evaluating a frame plays the fcurves: keep unkeyed edits
    frame0, subframe0 = home.frame_current, home.frame_subframe
    saved = []  # (object, flag, value)
    still = []  # copies of what a simulation has moved
    lost = []  # hidden, so what the simulation did to it is not known
    readers = []  # drivers that read the scene, which must read the one that plays
    sc = home.copy()  # the picture is taken in a scene of its own: the agent's keeps its settings, collections and selection

    def play(f, sub=0.0):
        if _foreign_handlers():  # a script may read its own scene by name, or objects that are not in the picture
            home.frame_set(f, subframe=sub)
        sc.frame_set(f, subframe=sub)
    try:
        saved += _open_kits(drawn)
        hit = {} if timeline else _moved_by_sims()
        if hit:
            cam = [home.camera] if scene_cam and home.camera and home.camera not in drawn else []
            blind = [o for o in drawn if o.name in hit and (o.name not in layer.objects or not o.visible_get() and (hit[o.name] or _emits(o)))]
            lost = [o.name for o in blind]
            keep = [o for o in blind if o.name not in layer.objects or not _emits(o)]  # an emitter is never linked elsewhere: it would start again
            new = _frozen([o for o in drawn + cam if o.name in hit and o not in keep], hit, still, tag)
            instead = lambda some: [c for o in some for c in new.get(o.name, [o])]
            if scene_cam and home.camera and new.get(home.camera.name):
                sc.camera = new[home.camera.name][0]
            mine, drawn = instead(obs + also), instead(drawn)
            obs, also = [o for o in mine if o.type in MESH_TYPES], [o for o in mine if o.type in DRAWN_TYPES | {"EMPTY"}]
            if sc.rigidbody_world:
                sc.rigidbody_world.enabled = False
        if timeline:
            readers = _scene_readers(home)
            for x in readers:
                x.id = sc
        sc.name = f"hub_{tag}"
        for vl in [v for v in sc.view_layers if v.name != layer.name]:
            sc.view_layers.remove(vl)
        vl = sc.view_layers[0]
        for c in list(sc.collection.children):
            sc.collection.children.unlink(c)
        for o in list(sc.collection.objects):
            sc.collection.objects.unlink(o)
        vl.update()  # it forgets the closed eyes that came with the copy
        shown = {o.name for o in obs + also}
        shown |= {c.name for o in obs + also if o.instance_type in ("VERTS", "FACES") and (o.hide_render or o.hide_viewport) for c in o.children_recursive}
        for o in drawn:  # hidden targets are shown; what is only the source of an instance is not here at all
            sc.collection.objects.link(o)
            for k in ("hide_render", "hide_viewport"):
                if getattr(o, k) and o.name in shown:
                    saved.append((o, k, True))
                    setattr(o, k, False)
        with bpy.context.temp_override(scene=sc, view_layer=vl):
            frames, sheet, warn = _picture(req, obs, also, n, size, shading, timeline, scene_cam, tag, out_dir, saved, play)
    finally:
        LIVE["progress"] = None
        if timeline:
            with contextlib.suppress(Exception):  # what moved goes back to its place, hidden targets too
                play(frame0, subframe0)
        for x in readers:
            with contextlib.suppress(Exception):
                x.id = home
        for obj, attr, val in reversed(saved):
            with contextlib.suppress(Exception):
                setattr(obj, attr, val)
        with contextlib.suppress(Exception):
            bpy.data.scenes.remove(sc)
        for kind in (bpy.types.Object, bpy.types.Mesh, bpy.types.GeometryNodeTree):  # not batch_remove: it starts simulations again
            for idb in [x for x in still if type(x) is kind or isinstance(x, kind)]:
                with contextlib.suppress(Exception):
                    {bpy.types.Object: bpy.data.objects, bpy.types.Mesh: bpy.data.meshes}.get(kind, bpy.data.node_groups).remove(idb)
        if anim_vals and _animated_values() != anim_vals:
            _restore_animated(anim_vals)
        with contextlib.suppress(Exception):
            layer.update()
    out = {"frames": frames, "sheet": sheet, "views": n, "size": size, "shading": shading}
    if lost:
        warn = "; ".join(filter(None, [warn, f"hidden and moved by a simulation, drawn as before it: {', '.join(lost[:4])}{'...' if len(lost) > 4 else ''}"]))
    if warn:
        out["warning"] = warn
    if timeline:
        out["timeline"] = timeline
    if scene_cam:
        out["camera"] = "scene"
    return out


def _image_to_png(src, path, size):
    """'Render Result', an image datablock name, or an image file path -> PNG scaled to `size` px."""
    img, tmp = bpy.data.images.get(src), None
    try:
        if img is None:
            if not os.path.isfile(src):
                raise ValueError(f"no image named {src!r} in the file and no such file")
            img = tmp = bpy.data.images.load(src, check_existing=False)
        if img.type == "RENDER_RESULT":
            img.save_render(filepath=path)  # with the scene's color management, like the render window
            img2 = tmp = bpy.data.images.load(path, check_existing=False)
        else:
            img2 = img if tmp is not None else img.copy()
            tmp = img2
        w, h = img2.size
        if not w or not h:
            raise ValueError(f"image {src!r} has no pixels (render first?)")
        sc_ = size / max(w, h)
        if sc_ < 1.0:
            w, h = max(1, round(w * sc_)), max(1, round(h * sc_))
            img2.scale(w, h)
        img2.filepath_raw = path
        img2.file_format = "PNG"
        img2.save()
        return {"path": path, "size": [w, h], "area": "image", "image": src}
    finally:
        if tmp is not None:
            with contextlib.suppress(Exception):
                bpy.data.images.remove(tmp)


# ---------------------------------------------------------------- scene facts (text, no image)
SCENE_FIELDS = {"location", "size", "ground", "rotation", "scale", "parent", "children", "hidden", "details",
                "materials", "modifiers", "animation", "topology", "weights", "settings"}


def _fmt(v, nd=2):
    return "(" + ", ".join(f"{x:.{nd}f}" for x in v) + ")"


def _world_bbox(ob):
    pts = [ob.matrix_world @ mathutils.Vector(c) for c in ob.bound_box]
    return (mathutils.Vector(map(min, *pts)), mathutils.Vector(map(max, *pts)))


def _topology(ob):
    """Base mesh (before modifiers); in Edit Mode the live edit mesh."""
    me = ob.data
    edit = ob.mode == "EDIT"
    bm = bmesh.from_edit_mesh(me) if edit else bmesh.new()
    try:
        if not edit:
            bm.from_mesh(me)
        q = t = ng = 0
        for f in bm.faces:
            k = len(f.verts)
            q, t, ng = q + (k == 4), t + (k == 3), ng + (k > 4)
        nonman = sum(1 for e in bm.edges if not e.is_manifold and not e.is_boundary)
        bound = sum(1 for e in bm.edges if e.is_boundary)
        loose = sum(1 for v in bm.verts if not v.link_edges)
        poles = sum(1 for v in bm.verts if len(v.link_edges) >= 6)
        return f"base mesh: quads {q} tris {t} ngons {ng} non-manifold {nonman} boundary {bound} loose {loose} poles {poles}"
    finally:
        if not edit:
            bm.free()


def _weights(ob):
    arm = ob.find_armature()
    if arm is None:
        return "no armature"
    deform = {b.name for b in arm.data.bones if b.use_deform}
    groups = {g.index: g.name for g in ob.vertex_groups if g.name in deform}
    free = sum(1 for v in ob.data.vertices if not any(g.group in groups and g.weight > 0 for g in v.groups))
    missing = sorted(deform - {g.name for g in ob.vertex_groups})
    return f"verts no bone moves {free}; deform bones without group {len(missing)}" + (
        f" ({', '.join(missing[:6])}{'...' if len(missing) > 6 else ''})" if missing else "")


def _obj_line(ob, fields):
    parts = [f"{ob.name} [{ob.type.lower()}]"]
    lo, hi = _world_bbox(ob)
    for f in fields:
        if f == "location":
            parts.append("loc " + _fmt(ob.matrix_world.translation))
        elif f == "size":
            parts.append("size " + _fmt(hi - lo))
        elif f == "ground":
            z = lo.z
            parts.append("on ground" if abs(z) < 1e-3 else (f"floating {z:.3f}" if z > 0 else f"below {-z:.3f}"))
        elif f == "rotation":
            parts.append("rot " + _fmt([math.degrees(a) for a in ob.matrix_world.to_euler()], 1))
        elif f == "scale":
            parts.append("scale " + _fmt(ob.matrix_world.to_scale(), 3))
        elif f == "parent" and ob.parent:
            parts.append("parent " + ob.parent.name)
        elif f == "children" and ob.children:
            parts.append(f"children {len(ob.children)}")
        elif f == "hidden":
            if ob.name not in bpy.context.view_layer.objects:
                parts.append("excluded")
            elif ob.hide_get() or ob.hide_render:
                parts.append("hidden" + (" (render)" if ob.hide_render else ""))
        elif f == "details":
            if ob.type == "MESH":
                parts.append(f"faces {len(ob.data.polygons)} verts {len(ob.data.vertices)}")
            elif ob.type == "ARMATURE":
                parts.append(f"bones {len(ob.data.bones)}")
            elif ob.type == "LIGHT":
                parts.append(f"{ob.data.type.lower()} light {ob.data.energy:g} W")
        elif f == "materials" and getattr(ob, "material_slots", None):
            parts.append("mats " + ",".join(s.material.name if s.material else "-" for s in ob.material_slots))
        elif f == "modifiers" and ob.modifiers:
            parts.append("mods " + ",".join(m.type.lower() for m in ob.modifiers))
        elif f == "animation":
            ad = ob.animation_data
            if ad and ad.action:
                fr = ad.action.frame_range
                parts.append(f"anim {ad.action.name} {int(fr[0])}-{int(fr[1])}")
        elif f == "topology" and ob.type == "MESH":
            parts.append(_topology(ob))
        elif f == "weights" and ob.type == "MESH":
            parts.append(_weights(ob))
    return " | ".join(parts)


def cmd_scene(req):
    """Scene facts as text: header + one line per object. Top-level objects by default; root=<name> lists its
    hierarchy; query=<text> every object whose name contains it."""
    sc = bpy.context.scene
    vl = bpy.context.view_layer
    fields = [f for f in (req.get("fields") or ["location", "size", "children", "hidden"]) if f in SCENE_FIELDS]
    bad = [f for f in (req.get("fields") or []) if f not in SCENE_FIELDS]
    if bad:
        raise ValueError(f"unknown fields {bad}; use: {', '.join(sorted(SCENE_FIELDS))}")
    limit = min(max(int(req.get("limit") or 20), 1), 500)
    counts = {}
    for o in sc.objects:
        counts[o.type.lower()] = counts.get(o.type.lower(), 0) + 1
    act = vl.objects.active
    sel = [o.name for o in vl.objects if o.select_get()]
    lines = [", ".join(f"{v} {k}" for k, v in sorted(counts.items())) +
             f" | active {act.name if act else '-'} | selected {', '.join(sel[:5]) or '-'}"
             f"{'...' if len(sel) > 5 else ''} | mode {bpy.context.mode.lower()}"]
    if "settings" in fields:
        env = None
        if sc.world and sc.world.node_tree:
            env = next((n.image.name for n in sc.world.node_tree.nodes if n.bl_idname == "ShaderNodeTexEnvironment"
                        and n.image), None)
        r = sc.render
        lines.append(f"file {os.path.basename(bpy.data.filepath) or '(unsaved)'} | engine {r.engine} | frames "
                     f"{sc.frame_start}-{sc.frame_end} @{sc.frame_current} | {r.resolution_x}x{r.resolution_y} "
                     f"{r.resolution_percentage}% | camera {sc.camera.name if sc.camera else '-'} | hdri {env or '-'} "
                     f"| unit scale {sc.unit_settings.scale_length:g}")
    if req.get("root"):
        root = bpy.data.objects.get(req["root"])
        if root is None:
            raise ValueError(f"no object named {req['root']!r}")
        obs = [root] + list(root.children_recursive)
    elif req.get("query"):
        q = str(req["query"]).lower()
        obs = [o for o in sc.objects if q in o.name.lower()]
    else:
        obs = [o for o in sc.objects if o.parent is None]
    obs.sort(key=lambda o: o.name)
    obj_fields = [f for f in fields if f != "settings"]
    lines.append(f"showing {min(len(obs), limit)} of {len(obs)}")
    for o in obs[:limit]:
        lines.append(_obj_line(o, obj_fields))
    return {"text": "\n".join(lines)}


# ---------------------------------------------------------------- asset libraries (search + import)
# Network work (API calls, downloads, unzip) runs in the connection thread BEFORE the job is queued
# (_assets_net): Blender's main thread, the window and the other agents never wait on the internet.
# Only the bpy part (preview sheet, import, material) runs as the queued command (cmd_assets).
ASSET_UA = {"User-Agent": "blender-hub"}
ASSET_SOURCES = ("polyhaven", "sketchfab", "polypizza")
PH_TYPES = {"hdris": 0, "textures": 1, "models": 2}
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_AUTH_HEADERS = ("Authorization", "X-auth-token")
ZIP_MAX_BYTES = 2 * 1024 ** 3


def _check_id(v, what="asset_id"):
    v = str(v or "")
    if not _SAFE_ID.match(v):
        raise ValueError(f"{what} must be letters, digits, _ or - (got {v[:40]!r})")
    return v


def _opener():
    import urllib.request
    import urllib.parse

    class _Redirect(urllib.request.HTTPRedirectHandler):
        """https only; an API key never follows a redirect to another host."""
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urllib.parse.urlparse(newurl).scheme != "https":
                raise ValueError(f"refusing a non-https redirect: {newurl[:80]}")
            new = super().redirect_request(req, fp, code, msg, headers, newurl)
            if new is not None and urllib.parse.urlparse(newurl).netloc != urllib.parse.urlparse(req.full_url).netloc:
                for h in _AUTH_HEADERS:
                    new.remove_header(h)
            return new
    return urllib.request.build_opener(_Redirect)


def _https(url):
    import urllib.parse
    if urllib.parse.urlparse(str(url)).scheme != "https":
        raise ValueError(f"refusing a non-https url: {str(url)[:80]}")
    return str(url)


def _http_json(url, headers=None, timeout=30):
    import urllib.request
    rq = urllib.request.Request(_https(url), headers={**ASSET_UA, **(headers or {})})
    with _opener().open(rq, timeout=timeout) as f:
        return json.loads(f.read().decode("utf-8"))


_PATH_LOCKS = {}


def _path_lock(path):
    """Downloads and unzips run in connection threads: two agents fetching the same asset take turns."""
    with LOCK:
        return _PATH_LOCKS.setdefault(os.path.normcase(os.path.abspath(path)), threading.Lock())


def _http_file(url, path, headers=None, timeout=120):
    import urllib.request
    with _path_lock(path):
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path  # cached (or just fetched by the other thread)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rq = urllib.request.Request(_https(url), headers={**ASSET_UA, **(headers or {})})
        tmp = path + ".part"
        with _opener().open(rq, timeout=timeout) as f, open(tmp, "wb") as out:
            shutil.copyfileobj(f, out)
        os.replace(tmp, path)
        return path


def _asset_dir(*parts):
    return os.path.join(ARGS["state"], "assets", *[_check_id(p, "path part") if i else p for i, p in enumerate(parts)])


def _safe_join(base, rel):
    """A relative path from an API response or a zip, kept inside `base`."""
    rel = str(rel).replace("\\", "/")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or any(p in ("..", "") for p in rel.split("/")):
        raise ValueError(f"unsafe path from the download: {rel[:80]!r}")
    # not realpath: under a client from the Microsoft Store a file that exists resolves to another root than its folder
    p = os.path.abspath(os.path.join(base, *rel.split("/")))
    root_ = os.path.abspath(base)
    if os.path.commonpath([root_, p]) != root_:
        raise ValueError(f"unsafe path from the download: {rel[:80]!r}")
    return p


def _extract_zip(z, ex):
    """Extract into ex.part, check every member and the total size first, then rename: never a half model."""
    with _path_lock(ex):
        return _extract_zip_locked(z, ex)


def _extract_zip_locked(z, ex):
    import zipfile
    if os.path.isdir(ex):
        return ex
    part = ex + ".part"
    shutil.rmtree(part, ignore_errors=True)
    with zipfile.ZipFile(z) as zf:
        total = 0
        for info in zf.infolist():
            if not info.is_dir():
                _safe_join(part, info.filename)
            total += info.file_size
        if total > ZIP_MAX_BYTES:
            raise ValueError(f"download unpacks to {total // 1024 ** 2} MB (limit {ZIP_MAX_BYTES // 1024 ** 2} MB)")
        zf.extractall(part)
    os.replace(part, ex)
    return ex


def _key(env):
    k = os.environ.get(env)
    if not k:
        raise PermissionError(f"this source needs an API key: set {env} in the hub's environment (MCP server env)")
    return k


def _limit(req):
    return min(max(int(req.get("limit") or 10), 1), 24)


def _ph_search(req):
    t = str(req.get("type") or "all").lower()
    if t != "all" and t not in PH_TYPES:
        raise ValueError("type must be hdris, textures, models or all")
    data = _http_json("https://api.polyhaven.com/assets" + ("" if t == "all" else f"?t={t}"))
    words = [w for w in re.split(r"\W+", str(req.get("query") or "").lower()) if w]
    cat = str(req.get("category") or "").lower()
    min_m = float(req.get("min_size_m") or 0)
    hits = []
    for aid, a in data.items():
        cats = [c.lower() for c in a.get("categories", [])]
        tags = [x.lower() for x in a.get("tags", [])]
        name = a.get("name", aid).lower()
        if cat and not any(cat in c for c in cats):
            continue
        dims = a.get("dimensions")
        size_m = round(max(dims) / 1000.0, 2) if dims else None
        if min_m and (size_m is None or size_m < min_m):
            continue
        score = sum(3 * (w in name) + 2 * any(w in x for x in tags) + any(w in c for c in cats) for w in words)
        if words and score == 0:
            continue
        hits.append((score, a.get("download_count", 0), aid, a, size_m))
    hits.sort(key=lambda h: (-h[0], -h[1]))
    inv = {v: k for k, v in PH_TYPES.items()}
    out = []
    for _s, _d, aid, a, size_m in hits[:_limit(req)]:
        row = {"id": aid, "name": a.get("name"), "type": inv.get(a.get("type")), "categories": a.get("categories", [])[:3]}
        if size_m:
            row["size_m"] = size_m
        if a.get("polycount"):
            row["polys"] = a["polycount"]
        row["thumb"] = f"https://cdn.polyhaven.com/asset_img/thumbs/{aid}.png?width=256&height=256"
        out.append(row)
    return out


def _sf_search(req):
    import urllib.parse
    lic = {"CC0": "cc0", "CC-BY": "by"}.get(str(req.get("licence") or "").upper())
    if req.get("licence") and not lic:
        raise ValueError("licence must be CC0 or CC-BY")
    q = urllib.parse.urlencode({k: v for k, v in {"type": "models", "q": req.get("query") or "", "downloadable": "true",
                                                    "count": _limit(req), "categories": req.get("category"),
                                                    "license": lic,
                                                    "animated": "true" if req.get("animated") else None}.items() if v})
    data = _http_json("https://api.sketchfab.com/v3/search?" + q)
    out = []
    for m in data.get("results", [])[:_limit(req)]:
        imgs = sorted((m.get("thumbnails") or {}).get("images", []), key=lambda i: abs((i.get("width") or 0) - 256))
        lic_ = m.get("license")
        out.append({"id": m.get("uid"), "name": m.get("name"), "author": (m.get("user") or {}).get("username"),
                    "license": lic_.get("label") if isinstance(lic_, dict) else lic_, "faces": m.get("faceCount"),
                    "animated": bool(m.get("animationCount")), "thumb": imgs[0]["url"] if imgs else None})
    return out


def _pp_search(req):
    import urllib.parse
    key = _key("POLYPIZZA_API_KEY")
    params = {k: v for k, v in {"Limit": _limit(req), "Category": req.get("category"),
                                "License": {"CC0": 1, "CC-BY": 0}.get(str(req.get("licence") or "").upper()),
                                "Animated": "true" if req.get("animated") else None}.items() if v is not None}
    data = _http_json("https://api.poly.pizza/v1.1/search/" + urllib.parse.quote(str(req.get("query") or ""))
                      + "?" + urllib.parse.urlencode(params), {"x-auth-token": key})
    out = []
    for m in (data.get("results") or [])[:_limit(req)]:
        out.append({"id": m.get("ID"), "name": m.get("Title"), "author": (m.get("Creator") or {}).get("Username"),
                    "license": m.get("Licence"), "tris": m.get("Tri Count"), "animated": bool(m.get("Animated")),
                    "thumb": m.get("Thumbnail")})
    return out


def _fetch_thumbs(src, rows, n):
    """Thumbnail files of the first n results, cached per asset (reused by later searches)."""
    paths = []
    for row in rows[:min(max(n, 0), 6)]:
        url, rid = row.get("thumb"), str(row.get("id") or "")
        if not url or not _SAFE_ID.match(rid):
            continue
        ext = os.path.splitext(url.split("?")[0])[1].lower()
        p = os.path.join(_asset_dir("thumbs", src), rid + (ext if ext in (".png", ".jpg", ".jpeg", ".webp") else ".png"))
        with contextlib.suppress(Exception):
            paths.append(_http_file(url, p, timeout=30))
    return paths


def _preview_sheet(paths, tag):
    """One image with the thumbnails, each letterboxed into a 256 px tile (no distortion)."""
    if np is None or not paths:
        return None
    tiles = []
    for p in paths:
        img = None
        try:
            img = bpy.data.images.load(p, check_existing=False)
            img.colorspace_settings.is_data = True
            w, h = img.size
            if not w or not h:
                continue
            f = 256.0 / max(w, h)
            nw, nh = max(1, round(w * f)), max(1, round(h * f))
            img.scale(nw, nh)
            px = np.empty(nw * nh * 4, dtype=np.float32)
            img.pixels.foreach_get(px)
            tile = np.zeros((256, 256, 4), dtype=np.float32)
            tile[..., 3] = 1.0
            y0, x0 = (256 - nh) // 2, (256 - nw) // 2
            tile[y0:y0 + nh, x0:x0 + nw] = px.reshape(nh, nw, 4)
            tiles.append(tile)
        except Exception:
            continue
        finally:
            if img is not None:
                with contextlib.suppress(Exception):
                    bpy.data.images.remove(img)
    if not tiles:
        return None
    cols = min(3, len(tiles))
    rws = math.ceil(len(tiles) / cols)
    grid = np.zeros((rws * 256, cols * 256, 4), dtype=np.float32)
    for i, t in enumerate(tiles):
        r_, c_ = divmod(i, cols)
        grid[(rws - 1 - r_) * 256:(rws - r_) * 256, c_ * 256:(c_ + 1) * 256] = t
    out_dir = os.path.join(ARGS["state"], "renders", ARGS["name"])
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"assets_{tag}.png")
    im = bpy.data.images.new(f"hub_prev_{tag}", cols * 256, rws * 256, alpha=True)
    try:
        im.colorspace_settings.is_data = True
        im.pixels.foreach_set(grid.ravel())
        im.filepath_raw = path
        im.file_format = "PNG"
        im.save()
    finally:
        bpy.data.images.remove(im)
    return path


def _ph_net(req, exclusive):
    aid = _check_id(req.get("asset_id"))
    res = _check_id(req.get("resolution") or "2k", "resolution")
    t = str(req.get("type") or "").lower()
    if not t:  # not given: ask Poly Haven what it is
        code = _http_json(f"https://api.polyhaven.com/info/{aid}").get("type")
        t = {v: k for k, v in PH_TYPES.items()}.get(code, "")
    if t not in PH_TYPES:
        raise ValueError("polyhaven type must be hdris, textures or models")
    if t == "hdris" and not exclusive:
        raise PermissionError("an HDRI replaces the world lighting for everyone: needs an exclusive lease")
    files = _http_json(f"https://api.polyhaven.com/files/{aid}")
    att = {"source": "polyhaven", "id": aid, "license": "CC0"}
    if t == "models":
        g = (files.get("gltf") or {}).get(res) or next(iter((files.get("gltf") or {}).values()), None)
        if not g:
            raise ValueError(f"{aid}: no glTF download")
        main = g["gltf"]
        d = _asset_dir("polyhaven", aid, res)
        path = _http_file(main["url"], _safe_join(d, os.path.basename(main["url"].split("?")[0])))
        for rel, inc in (main.get("include") or {}).items():
            _http_file(inc["url"], _safe_join(d, rel))
        return {"kind": "model", "path": path, "att": att}
    if t == "hdris":
        fmt = _check_id(req.get("file_format") or "hdr", "file_format")
        h = ((files.get("hdri") or {}).get(res) or {}).get(fmt)
        if not h:
            raise ValueError(f"{aid}: no {res} {fmt} HDRI")
        p = _http_file(h["url"], _safe_join(_asset_dir("polyhaven", aid), os.path.basename(h["url"].split("?")[0])))
        return {"kind": "hdri", "path": p, "att": att}
    fmt = _check_id(req.get("file_format") or "jpg", "file_format")
    maps = {}
    for key in ("Diffuse", "nor_gl", "Rough", "Metal", "arm"):  # only the maps the material uses
        if key == "arm" and "Rough" in maps:
            continue
        m = ((files.get(key) or {}).get(res) or {}).get(fmt)
        if m:
            maps[key] = _http_file(m["url"], _safe_join(_asset_dir("polyhaven", aid, res),
                                                        os.path.basename(m["url"].split("?")[0])))
    if "Diffuse" not in maps:
        raise ValueError(f"{aid}: no {res} {fmt} texture maps")
    return {"kind": "texture", "maps": maps, "att": att}


def _sf_net(req):
    uid = _check_id(req.get("asset_id"))
    if not req.get("target_size"):
        raise ValueError("sketchfab models come at arbitrary scale: pass target_size (metres of the largest side)")
    key = _key("SKETCHFAB_API_KEY")
    meta = _http_json(f"https://api.sketchfab.com/v3/models/{uid}")
    dl = _http_json(f"https://api.sketchfab.com/v3/models/{uid}/download", {"Authorization": f"Token {key}"})
    url = (dl.get("gltf") or {}).get("url")
    if not url:
        raise ValueError(f"{uid}: no glTF download (not downloadable with this account?)")
    d = _asset_dir("sketchfab", uid)
    z = _http_file(url, os.path.join(d, "model.zip"), timeout=300)
    ex = _extract_zip(z, os.path.join(d, "x"))
    gl = next((os.path.join(a, f) for a, _b, fs in os.walk(ex) for f in sorted(fs) if f.lower().endswith((".gltf", ".glb"))), None)
    if not gl:
        raise ValueError(f"{uid}: no glTF in the download")
    lic = meta.get("license")
    att = {"source": "sketchfab", "id": uid, "author": (meta.get("user") or {}).get("username"),
           "license": lic.get("label") if isinstance(lic, dict) else lic, "url": meta.get("viewerUrl")}
    return {"kind": "model", "path": gl, "att": att}


def _pp_net(req):
    key = _key("POLYPIZZA_API_KEY")
    mid = _check_id(req.get("asset_id"))
    m = _http_json(f"https://api.poly.pizza/v1.1/model/{mid}", {"x-auth-token": key})
    url = m.get("Download")
    if not url:
        raise ValueError(f"{mid}: no download url")
    name = os.path.basename(url.split("?")[0]) or "model.glb"
    if not name.lower().endswith((".glb", ".gltf")):
        name = "model.glb"
    p = _http_file(url, _safe_join(_asset_dir("polypizza", mid), name))
    att = {"source": "polypizza", "id": mid, "author": (m.get("Creator") or {}).get("Username"),
           "license": m.get("Licence")}
    return {"kind": "model", "path": p, "att": att}


def _assets_net(req):
    """Connection thread, before queuing: everything that waits on the internet. No bpy here."""
    action = str(req.get("action") or "search").lower()
    src = str(req.get("source") or "polyhaven").lower()
    if src not in ASSET_SOURCES:
        raise ValueError("source must be " + ", ".join(ASSET_SOURCES))
    if action == "search":
        rows = {"polyhaven": _ph_search, "sketchfab": _sf_search, "polypizza": _pp_search}[src](req)
        thumbs = _fetch_thumbs(src, rows, int(req.get("previews") or 0))
        return {"rows": rows, "thumbs": thumbs}
    if action != "import":
        raise ValueError("action must be search or import")
    with LOCK:
        exclusive = PARTS.get(req.get("token"), {}).get("mode") == "exclusive"
    if src == "polyhaven":
        return _ph_net(req, exclusive)
    return _sf_net(req) if src == "sketchfab" else _pp_net(req)


def _activate_agent_coll(agent):
    coll = _agent_coll(agent)
    vl = bpy.context.view_layer

    def find_lc(lc):
        if lc.collection == coll:
            return lc
        for ch in lc.children:
            r_ = find_lc(ch)
            if r_:
                return r_
    lc = find_lc(vl.layer_collection)
    if lc:
        if lc.exclude:
            lc.exclude = False
        vl.active_layer_collection = lc
    return coll


def _import_model(path, coll, target_size, attribution):
    before = set(bpy.data.objects)
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".gltf", ".glb"):
        raise ValueError(f"unsupported model file: {path}")
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    for o in new:  # always in the agent's collection, whatever the importer did
        if o.name not in coll.objects:
            coll.objects.link(o)
        for c in list(o.users_collection):
            if c != coll:
                c.objects.unlink(o)
        for k, v in attribution.items():
            o[f"asset_{k}"] = str(v)
    roots = [o for o in new if o.parent is None or o.parent not in new]
    meshes = [o for o in new if o.type in MESH_TYPES]
    if target_size and meshes:
        bpy.context.view_layer.update()
        lo, hi = _bbox(meshes)
        big = max(hi - lo)
        if big > 1e-9:
            f = float(target_size) / big
            for o in roots:
                o.scale = o.scale * f
                o.location = o.location * f
    bpy.context.view_layer.update()
    lo, hi = _bbox(meshes) if meshes else (mathutils.Vector(), mathutils.Vector())
    return {"objects": sorted(o.name for o in new), "size_m": [round(v, 3) for v in (hi - lo)],
            "min_z": round(lo.z, 3), **attribution}


def _texture_material(net, req, coll, exclusive):
    # validate every target before changing anything (no partial application)
    targets = []
    for name in req.get("apply_to") or []:
        ob = bpy.data.objects.get(name)
        if ob is None:
            raise ValueError(f"no object named {name!r}")
        if ob.type not in MESH_TYPES or ob.data is None or not hasattr(ob.data, "materials"):
            raise ValueError(f"{name} cannot take a material ({ob.type})")
        if not exclusive:
            if ob.name not in coll.all_objects:
                raise PermissionError(f"{name} is not in your collection {coll.name}")
            sharing = [o.name for o in bpy.data.objects if o.data == ob.data and o.name not in coll.all_objects]
            if sharing:
                raise PermissionError(f"{name}'s mesh is shared with objects outside your collection: {sharing[:5]}")
        targets.append(ob)
    maps = net["maps"]
    mat = bpy.data.materials.new(f"PH_{net['att']['id']}")
    if mat.node_tree is None and hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")

    def tex(key, color):
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = bpy.data.images.load(maps[key], check_existing=True)
        if not color:
            n.image.colorspace_settings.is_data = True
        return n
    nt.links.new(tex("Diffuse", True).outputs["Color"], bsdf.inputs["Base Color"])
    if "Rough" in maps:
        nt.links.new(tex("Rough", False).outputs["Color"], bsdf.inputs["Roughness"])
    elif "arm" in maps:  # AO / Roughness / Metal packed in R / G / B
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        nt.links.new(tex("arm", False).outputs["Color"], sep.inputs["Color"])
        nt.links.new(sep.outputs[1], bsdf.inputs["Roughness"])
        if "Metal" not in maps:
            nt.links.new(sep.outputs[2], bsdf.inputs["Metallic"])
    if "Metal" in maps:
        nt.links.new(tex("Metal", False).outputs["Color"], bsdf.inputs["Metallic"])
    if "nor_gl" in maps:
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(tex("nor_gl", False).outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    for ob in targets:
        ob.data.materials.clear()
        ob.data.materials.append(mat)
    return {"material": mat.name, "applied_to": [o.name for o in targets], "maps": sorted(maps), **net["att"]}


def cmd_assets(req):
    """bpy part of hub_assets (the network part already ran in the connection thread, see _assets_net)."""
    if req.get("_net_exc") is not None:
        raise req["_net_exc"]
    net = req.get("_net") or {}
    action = str(req.get("action") or "search").lower()
    if action == "search":
        out = {"results": net.get("rows", [])}
        sheet = _preview_sheet(net.get("thumbs") or [], f"{req.get('source', 'x')}_{int(time.time() * 1000)}")
        if sheet:
            out["sheet"] = sheet
        for row in out["results"]:
            row.pop("thumb", None)  # urls cost tokens; the previews show them
        return out
    with LOCK:
        exclusive = PARTS.get(req["token"], {}).get("mode") == "exclusive"
    vl = bpy.context.view_layer
    sel = {o.name for o in vl.objects if o.select_get()}
    active, active_lc = vl.objects.active, vl.active_layer_collection
    try:
        if net.get("kind") == "hdri":
            if not exclusive:
                raise PermissionError("an HDRI replaces the world lighting for everyone: needs an exclusive lease")
            w = bpy.data.worlds.new(f"PH_{net['att']['id']}")
            if w.node_tree is None and hasattr(w, "use_nodes"):
                w.use_nodes = True
            nt = w.node_tree
            env = nt.nodes.new("ShaderNodeTexEnvironment")
            env.image = bpy.data.images.load(net["path"], check_existing=True)
            nt.links.new(env.outputs["Color"], nt.nodes["Background"].inputs["Color"])
            bpy.context.scene.world = w
            return {"world": w.name, **net["att"]}
        coll = _activate_agent_coll(req["_agent"])
        if net.get("kind") == "texture":
            return _texture_material(net, req, coll, exclusive)
        return _import_model(net["path"], coll, req.get("target_size"), net["att"])
    finally:  # importers change selection, the active object and the active collection: give them back
        for o in vl.objects:
            with contextlib.suppress(Exception):
                o.select_set(o.name in sel)
        with contextlib.suppress(Exception):
            vl.objects.active = active
        with contextlib.suppress(Exception):
            vl.active_layer_collection = active_lc


def _require_owner_coll(req, name):
    coll = bpy.data.collections.get(name)
    if coll is None:
        raise ValueError(f"collection does not exist: {name}")
    own = _owner(coll)
    with LOCK:
        exclusive = PARTS.get(req["token"], {}).get("mode") == "exclusive"
    if own and own != req["_agent"] and not exclusive:
        raise PermissionError(f"{name} belongs to {own}")
    return coll


def cmd_export_collection(req):
    coll = _require_owner_coll(req, req["collection"])
    path = os.path.abspath(req["path"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Never write a Scene datablock (crashed Blender 5.2.3); write the collection only.
    if TRACK:
        with contextlib.suppress(Exception):
            mine, all_, had = _goes_along(coll), _things(), set()
            here = {o.session_uid for s in bpy.data.scenes for o in s.objects}  # what was unlinked is still in memory
            all_ = {u: n for u, n in all_.items() if u in here or u in mine}
            left = {u: n for u, n in all_.items() if u not in mine}
            if left and os.path.exists(path):
                had = _names_in(path)
            with LOCK:
                shared = PARTS.get(STATUS.get("busy_token"), {}).get("mode") == "shared"
            theirs = {o.session_uid for o in bpy.data.objects if _obj_owner(o) not in (None, BASE, req["_agent"])} if shared else set()
            helpers = {o.session_uid for o in bpy.data.objects if o.hide_render or o.display_type in ("WIRE", "BOUNDS")}
            shown, todo = set(), [v.layer_collection for s in bpy.data.scenes for v in s.view_layers]
            while todo:
                lc = todo.pop()
                if not lc.exclude and not lc.collection.hide_render:
                    shown |= {o.session_uid for o in lc.collection.objects}
                    todo += lc.children
            aside = helpers | (left.keys() - shown)
            mark = TRACK.saving(time.time(), path, _lease_n(), req["_agent"], export=True, left=left, whole=len(mine & all_.keys()) / max(1, len(all_)), every=not _left_behind(coll), had=had, theirs=theirs, helpers=helpers, aside=aside, copy=_same_space(mine, {u for u, n in left.items() if not _track.I.is_floor(n)} - helpers - theirs))
            if mark:
                coll["hub_model"] = mark  # the file holds no scene to carry it
    tmp = f"{os.path.splitext(path)[0]}.hub-{os.getpid()}.blend"  # beside it: its own file may be the one that is open here
    try:
        try:
            bpy.data.libraries.write(tmp, {coll}, fake_user=True, path_remap="ABSOLUTE")
        finally:
            if "hub_model" in coll:
                del coll["hub_model"]
        with bpy.data.libraries.load(tmp) as (src, _):
            names = set(src.images)
        for x in _bring_images():
            _tell(x)
        kept = _images_beside(path, names)  # before the file: see _save_images
        _keep_changed(path)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)
    if TRACK:
        with contextlib.suppress(Exception):
            TRACK.saved(time.time(), path, os.path.getmtime(path))
            _told()
            f, few, back = TRACK.log.now.files[-1], lambda names: names[:8] + [f"... {len(names)} in all"] * (len(names) > 8), "export a collection that has all of it, or hub_save(path=...) if the whole scene belongs in it"
            if f.lost:
                kept = dict(kept, no_longer_in_file=few(f.lost), warning=f"{os.path.basename(path)} had them, and they are still in the scene. If they belong in it: {back}")
            elif TRACK.log.all_of_it(f):  # what is new here and not in this collection; the first time whatever stays out, but no floor and no helper; every time when that is most of it
                out = f.rest or TRACK.log.now.out
                if out:
                    kept = dict(kept, left_out=few(out), **({"warning": f"most of the scene is not in {os.path.basename(path)}. If it belongs in it: {back}"} if f.part else {}))
            if not mine and all_:
                kept = dict(kept, warning=f"{coll.name} is empty, and so is {os.path.basename(path)}: {back}")
    return dict({"path": path, "objects": len(coll.all_objects)}, **kept)


def _bring_images(items=None):
    """Blender links and appends a painted picture empty: its pixels are beside the file that it comes from. They are put in when
    it arrives (items: what came now), so they are there for every picture taken here, and stay through make_local.
    None: before a save, for whatever still has none. -> what could not be read"""
    new = {it.id.session_uid: (it.source_library.filepath, it.name) for it in items or () if it.id and it.source_library and it.append_action != "REUSE_LOCAL"}
    came, lost = {}, []
    for i in bpy.data.images:
        r = i.library_weak_reference  # which picture of which file it was, whatever it is called here
        src = (i.library.filepath, i.name) if i.library else new.get(i.session_uid) or r and (r.filepath, r.id_name[2:])
        if src and not i.is_dirty and (i.source == "GENERATED" or items is not None and (i.library or i.session_uid in new)):
            came.setdefault(_full(src[0]), {})[src[1]] = i
    for f, his in came.items():
        lost += _load_images(f, his)
    return lost


@bpy.app.handlers.persistent
def _imported(ctx, _=None):
    with contextlib.suppress(Exception):  # what is still empty is said at the save
        _bring_images(ctx.import_items)


def _same_space(a, b):
    """Do these objects take the same space as those? A joined or a lighter copy of the model does."""
    def box(uids):
        p = [o.matrix_world @ mathutils.Vector(c) for o in bpy.data.objects if o.session_uid in uids and o.type in ("MESH", "CURVE", "SURFACE", "FONT", "META") for c in o.bound_box]
        return p and [f(v[i] for v in p) for f in (min, max) for i in range(3)]
    x, y = box(a), box(b)
    return bool(x and y) and max(abs(i - j) for i, j in zip(x, y)) <= .1 * max(y[i + 3] - y[i] for i in range(3))


def _goes_along(coll):
    """uids of all objects that Blender writes with a collection, also those that are not in it: a rig, a parent, a live cutter, what is instanced."""
    uses = {}
    for x, users in bpy.data.user_map().items():
        for u in users:
            uses.setdefault(u, []).append(x)
    seen, todo = {coll}, [coll]
    while todo:
        for x in uses.get(todo.pop(), ()):
            if x not in seen:
                seen.add(x)
                todo.append(x)
    return {x.session_uid for x in seen if isinstance(x, bpy.types.Object)}


def _names_in(path):
    """The objects of a .blend. Blender does not read the file that is open here: a copy of it."""
    look = path
    try:
        if bpy.data.filepath and os.path.normcase(os.path.abspath(bpy.data.filepath)) == os.path.normcase(path):
            look = os.path.join(tempfile.gettempdir(), f"hub-look-{os.getpid()}.blend")
            shutil.copyfile(path, look)
        with bpy.data.libraries.load(look) as (src, _):
            return set(src.objects)
    except Exception as e:
        print(f"[hub] {path} cannot be read: {e}")
        return set()
    finally:
        if look != path:
            with contextlib.suppress(OSError):
                os.remove(look)


def _left_behind(coll):
    """Does something stay here that is no object? An action that is not the active one does not go into the file of a collection."""
    goes = set()
    for o in coll.all_objects:
        for x in (o, o.data, getattr(o.data, "shape_keys", None)):
            ad = getattr(x, "animation_data", None)
            if ad:
                goes |= {ad.action, *(s.action for t in ad.nla_tracks for s in t.strips)}
    return any(a.library is None and a not in goes for a in bpy.data.actions)


def _keep_changed(path):
    """The file that is about to be replaced is not as this Blender last read or wrote it: somebody else's work. It stays beside it, under a name that no save uses."""
    had = TRACK and TRACK.log.wrote.get(os.path.normcase(os.path.abspath(path)))
    with contextlib.suppress(OSError):
        at = os.path.getmtime(path)
        if had and at > had + 0.01:
            kept = f"{os.path.splitext(path)[0]}.changed-{time.strftime('%Y%m%d-%H%M%S', time.localtime(at))}.blend"
            if not os.path.exists(kept):
                shutil.copy2(path, kept)
            _tell(f"{os.path.basename(path)} was changed by somebody else since this Blender opened or saved it: that version is kept as {kept}".replace("\\", "/"))


def cmd_merge(req):
    with LOCK:
        if PARTS.get(req["token"], {}).get("mode") != "exclusive":
            raise PermissionError("merge requires an exclusive lease (it is the step that assembles the final file)")
    got, lost, twice = [], [], []
    plain = lambda n: re.sub(r"\.\d{3,}$", "", n)
    inside = lambda c: {plain(o.name) for o in c.all_objects}
    for path in req["paths"]:
        path = os.path.abspath(path)
        here = [(plain(c.name), inside(c)) for c in bpy.data.collections]
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.collections, dst.scenes = list(src.collections), list(src.scenes)
            called = list(src.collections)
            names = list(src.images) if os.path.exists(_images_index(path)) else []
            dst.images = list(names)
        lost += _load_images(path, dict(zip(names, dst.images)))
        loaded = [c for c in dst.collections if c]
        twice += [n for n, c in zip(called, dst.collections) if c and c.name != n and any(k == plain(n) and 2 * len(inside(c) & v) > len(inside(c)) for k, v in here)]  # not only the same name: Agent_Ana of two props
        loose = list(dict.fromkeys(o for s in dst.scenes if s for o in s.collection.objects if o.type != "CAMERA" and not any(o.name in c.all_objects for c in loaded)))
        for s in dst.scenes:
            if s:
                bpy.data.scenes.remove(s)
        if loose:  # linked to the scene itself, in no collection
            c = bpy.data.collections.new(os.path.splitext(os.path.basename(path))[0])
            for o in loose:
                c.objects.link(o)
            loaded.append(c)
            twice += [k for k, v in here if k == plain(c.name) and 2 * len(inside(c) & v) > len(inside(c))][:1]
        kids = {ch.name for c in loaded for ch in c.children}
        for c in loaded:
            if "hub_owner" in c:
                del c["hub_owner"]  # the final file carries no session owner
            if c.name in kids:
                continue  # child: already comes along with its parent
            bpy.context.scene.collection.children.link(c)
            got.append({"collection": c.name, "objects": len(c.all_objects), "from": path})
    if twice:
        lost.insert(0, f"{', '.join(twice[:4])} was here already: these are second copies, in the same place")
    return {"merged": got, **({"warning": "; ".join(lost[:4])} if lost else {})}


def cmd_save(req):
    path = os.path.abspath(req["path"])
    copy = bool(req.get("copy", True))
    with LOCK:
        exclusive = PARTS.get(req["token"], {}).get("mode") == "exclusive"
    if not copy and not exclusive:
        raise PermissionError("save without copy changes everyone's file: requires an exclusive lease")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for x in _bring_images():
        _tell(x)
    libs = [x for x in bpy.data.libraries if not x.users_id and os.path.normcase(os.path.abspath(bpy.path.abspath(x.filepath))) == os.path.normcase(path)]
    kept = _images_beside(path)  # before the file: see _save_images
    for lib in libs:
        bpy.data.libraries.remove(lib)  # its objects were appended from this file, and Blender would not write it
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=copy)  # _saving and _saved do the rest, also for a script that saves by itself
    return dict({"path": path}, **kept)


def cmd_quit(req):
    global RUNNING
    with LOCK:
        others = [p["label"] for t, p in PARTS.items() if t != req.get("token")]
    if others:
        raise PermissionError(f"other live leases: {others}")
    _autosave(force=True)
    if STATUS.get("save_error"):  # a full disk: closing now would lose the work
        raise PermissionError(f"not closed, to keep the work: {STATUS['save_error']}")
    RUNNING = False
    _leave()
    newer, notes = STATUS.get("not_in"), _pop_notices(req.get("token"), all_=True)  # the file of this work that does not have its last changes
    return {"bye": True, "saved": STATUS["autosave_path"], **({"not_in": newer} if newer else {}), **({"notices": notes} if notes else {})}


CMDS = {k[4:]: v for k, v in list(globals().items()) if k.startswith("cmd_")}
TOUCHES_SCENE = {"exec", "claim", "merge", "assets"}
NEEDS_AGENT = {"exec", "claim", "turntable", "export_collection", "note", "assets"}
NOT_WORK = {"lease", "renew", "release", "info", "render_commit", "render_job", "quit", "agent_key"}  # not listed as activity


def dispatch(req):
    cmd = req.get("cmd")
    fn = CMDS.get(cmd)
    if fn is None:
        raise ValueError(f"unknown command: {cmd}")
    token, extra = None, {}
    if ARGS["role"] == "render" and cmd != "render_job":
        raise PermissionError("this Blender only renders pictures for the hub")
    if cmd not in NO_TOKEN_CMDS:
        token = _check_token(req)
        if cmd in NEEDS_AGENT or (cmd == "render_begin" and req.get("what") != "screenshot"):
            req["_agent"], key, warn = _bind_agent(req, token)
            STATUS["busy_agent"] = req["_agent"]
            AGENT_LAST[req["_agent"]] = time.time()
            step = _clean_text(req.get("note"))
            if step and cmd != "note":  # what this command does, declared by the agent
                with LOCK:
                    AGENT_INFO.setdefault(req["_agent"], {}).update(step=step, step_at=time.time())
            if key:
                extra["agent_key"] = key
            if warn:
                extra["warning"] = warn
    if ARGS["role"] != "render" and cmd in ("exec", "claim", "merge", "assets", "lease", "quit", "save", "turntable", "render_begin", "screenshot", "export_collection"):
        with contextlib.suppress(Exception):
            _settle((token, req.get("_agent")) if cmd in TOUCHES_SCENE else None)
    with LOCK:
        exclusive = PARTS.get(token, {}).get("mode") == "exclusive"
    touches = cmd in TOUCHES_SCENE and not (cmd == "assets" and str(req.get("action") or "search") != "import")
    if touches or cmd in {"measure", "turntable", "export_collection", "save", "view", "render_begin", "rig_test"}:
        warn = _ensure_object_mode()
        if warn:
            extra["warning"] = (extra.get("warning", "") + " | " if extra.get("warning") else "") + warn
    if cmd == "exec":  # (re)load modules BEFORE the ownership snapshot: their import is nobody's change
        _load_modules(req.get("_agent"))
    before = _snapshot(req.get("_agent"), exclusive) if touches else None
    if touches:  # what was still waiting there is not of this command, nor is the collection the hub makes for the agent
        if cmd in ("exec", "claim"):
            _agent_coll(req["_agent"])
        bpy.context.view_layer.update()
        STATUS.update(touched=False, settled=False, objects_before=_uids(), data_before=_data_count(), newest=_newest(), made=set())
    own_before = None
    if cmd in ("exec", "claim"):
        try:
            own_before = _own_sig(req.get("_agent"))
        except Exception:  # unusual object data must never fail the command itself
            own_before = None
    # job deadline, exposed in status: a timeout kill only applies after it (+ margin)
    limit = {"exec": min(max(float(req.get("timeout", 120)), 1.0), 1800.0), "turntable": 1800.0, "render_commit": 1800.0, "render_job": 1800.0}.get(cmd, 600.0)
    STATUS["busy_deadline"] = time.time() + limit
    try:
        result = fn(req)
    finally:
        # a render/load that failed before its *_complete/_post handler must not block live redraws
        LIVE.update(rendering=False, loading=False, op_depth=0, skip_turntable=False)
        LIVE["in"] = False
    if touches:
        with contextlib.suppress(Exception):
            bpy.context.view_layer.update()  # Blender tells what changed: see _touched
    if own_before is not None:  # seen by the hub itself, even if the agent never says what it does
        with contextlib.suppress(Exception):
            _record_change(req["_agent"], own_before)
    if before is not None:
        viol = _diff(req.get("_agent"), before)
        if viol:
            if exclusive:
                line = _away(viol, token, req.get("_agent"))
                if line:
                    extra["warning"] = (extra["warning"] + " | " if extra.get("warning") else "") + line
            else:
                _deliver(viol, req.get("_agent"))
                extra["violations"] = viol
        STATUS["dirty"] = True
        if _things():
            STATUS["used"] = None
        elif any(isinstance(x, int) for x in STATUS["objects_before"]) or _data_count() > STATUS.get("data_before", 0):
            who = PARTS.get(token) or {}  # no object, but not free: it was cleared by a script that failed, or holds textures
            STATUS["used"] = [*[x for x in STATUS.get("used") or () if x != who.get("full")], who.get("full") or who.get("label") or ""][-8:]
            _save_keys()
        if _uids() != STATUS["objects_before"] or not STATUS["touched"] and _made() or not STATUS.get("settled") and (STATUS.get("just_changed") or viol):
            STATUS["touched"] = True
        if STATUS["touched"] or STATUS.get("built") or STATUS.get("loaded"):
            STATUS.update(changer=_khash(token), changer_label=PARTS.get(token, {}).get("label"))
        UNSEEN["last"] = (token, req.get("_agent"))
        if STATUS["touched"]:
            UNSEEN.update(sig=None, by=None)  # whatever else it changed is the same change
        elif UNSEEN["by"] is None:
            UNSEEN["by"] = {"token": token, "agent": req.get("_agent"), "label": PARTS.get(token, {}).get("label"), "lease": _lease_n(token), "at": time.time()}
    if cmd == "lease":
        token = result["token"]
        STATUS["ended"] = None
    return result, extra, token


# ---------------------------------------------------------------- the history of every model (history.py)
# The model is what the user knows, not this process: its id travels in the .blend (a property of the scene), with the time and
# the reviews so far, so a model that comes back, from an autosave, a saved or a renamed file, goes on counting.
def _lease_n(token=None):
    """The number that track.py knows the lease of the present command by."""
    with LOCK:
        return (PARTS.get(token or STATUS.get("busy_token")) or {}).get("n")


def _stamp(autosaves=None):
    """Main thread, before an autosave is written."""
    if TRACK:
        with contextlib.suppress(Exception):
            _by_hand()
            _write_mark(TRACK.mark())
            if autosaves and TRACK.id and STATUS.get("model_json") != TRACK.id:
                _history.store(os.path.join(autosaves, "model.json"), {"id": TRACK.id})
                STATUS["model_json"] = TRACK.id


def _write_mark(mark):
    for sc in bpy.data.scenes:
        if sc.library is None and sc.get("hub_model") != mark:
            if mark:
                sc["hub_model"] = mark
            elif "hub_model" in sc:
                del sc["hub_model"]


def _read_mark(block):
    return TRACK.read(block.get("hub_model"))


def _in_autosave(path=None):
    path = path or bpy.data.filepath
    p = os.path.normcase(os.path.abspath(path)) if path else ""
    return p.startswith(os.path.normcase(os.path.abspath(os.path.join(ARGS["state"], "autosave"))) + os.sep)


def _new_shape(known=False):
    """The 3D copy of the history is behind; known: and what it has so far is of another model."""
    KEEP.update(dirty=True, late=0, **({"known": set()} if known else {}))


STUDIO = {"CAMERA", "LIGHT", "LIGHT_PROBE", "SPEAKER"}


def _things():
    """{uid: name} of what the model is made of. Cameras and lights stay between two models: they count when nothing else is there."""
    own = [o for o in bpy.data.objects if o.library is None]
    solid = {o.session_uid: o.name for o in own if o.type not in STUDIO}
    if solid or not own:
        STATUS["solid"] = bool(solid)
        return solid
    return {} if STATUS.get("solid") else {o.session_uid: o.name for o in own}  # a model was here: only its camera is left


def _show_all():
    """A file of hub_export_collection holds a collection and no scene: it is put where everybody sees it. Returns (the model that it is only a piece of, how much of it)."""
    piece = None
    if len(bpy.data.objects) and not len(bpy.context.scene.objects):
        inside = {k for c in bpy.data.collections for k in c.children}
        for c in bpy.data.collections:
            if c.library is None and c not in inside and len(c.all_objects):
                bpy.context.scene.collection.children.link(c)
        for c in bpy.data.collections:
            m = _read_mark(c) if TRACK and "hub_model" in c else None
            if m:  # where it was taken from: not a part that came in
                if m["whole"]:
                    _write_mark(c["hub_model"])
                else:
                    piece = m["mid"], m["of"]
                del c["hub_model"]
    return piece


def _observe(now, lease, agent):
    """Main thread, after something changed: what is here now? identity.py says what that means."""
    objs, m = _things(), _read_mark(bpy.context.scene)
    if not (m and TRACK.undone(now, m["mid"], objs, lease)):
        TRACK.seen(now, objs, lease, agent, len(bpy.data.objects))
    for c in [c for c in bpy.data.collections if c.library is None and "hub_model" in c]:  # exported by an agent, brought in here
        m = _read_mark(c)
        if m:
            TRACK.part(now, m, TRACK.log.label(lease))
        del c["hub_model"]


def _by_hand():
    TRACK.by_hand(time.time(), _things(), len(bpy.data.objects))
    _told()


SHAPE_S = [0.0]      # what the last look took


def _shape():
    """[what the parts are and look like, how they stand]: not whether they are seen, nor cameras and lights."""
    if np is None:
        return None
    form, place = hashlib.blake2b(digest_size=12), hashlib.blake2b(digest_size=12)
    flat = lambda m: [round(v, 4) for r in m for v in r]
    shown = lambda x: [p for p in _still_props(x, moving) if not str(p[0]).startswith("show_")]
    datas, mats = {}, {}
    for o in sorted((o for o in bpy.data.objects if o.library is None and o.type not in STUDIO), key=lambda o: o.name):
        d, moving, ad = o.data, _animated_paths(o), o.animation_data
        if d is not None and d.name_full not in datas:
            datas[d.name_full] = (_mesh_hash(d, o) if o.type == "MESH" else [(b.name, b.parent and b.parent.name, flat(b.matrix_local), tuple(b.tail_local), _rna_props(b)) for b in d.bones] if o.type == "ARMATURE" else
                                  [_still_props(d, _animated_paths(d)), [tuple(p.co_deform) for p in d.points] if o.type == "LATTICE" else None, [(_arr(s.points, "co", len(s.points), 4), _arr(s.bezier_points, "co", len(s.bezier_points), 3)) for s in getattr(d, "splines", ())]])
        mats.update({s.material.name_full: s.material for s in o.material_slots if s.material})
        form.update(repr((o.name, d and datas[d.name_full], [s.material and s.material.name for s in o.material_slots], _idprops(o, moving), [g.name for g in o.vertex_groups],
                          ad and ([(t.name, s.action and s.action.name, s.frame_start, s.frame_end) for t in ad.nla_tracks for s in t.strips], [(v.data_path, v.array_index, v.driver.expression) for v in ad.drivers]),
                          [(b.name, c.name, c.type, shown(c)) for b in (o.pose.bones if o.pose else ()) for c in b.constraints],
                          [(m.name, m.type, shown(m), m.type == "NODES" and (_gn_inputs(m, moving), _tree_hash(m.node_group, set()))) for m in o.modifiers], [(c.name, c.type, shown(c)) for c in o.constraints])).encode())
        place.update(repr((o.name, ad and ad.action and ad.action.name, o.parent and o.parent.name, flat(o.matrix_basis), [(b.name, flat(b.matrix_basis)) for b in (o.pose.bones if o.pose else ())])).encode())
    for n, m in sorted(mats.items()):
        form.update(repr((n, _material_hash(m), sorted((k, v[0], v[1], v[2] and _h(v[2]), _only_here(_image(k))) for k, v in _images_of(m.node_tree).items()))).encode())
    form.update(repr(sorted((a.name, [(f.data_path, f.array_index, _arr(f.keyframe_points, "co", len(f.keyframe_points), 2)) for f in _fcurves(a)]) for a in bpy.data.actions if a.library is None and a.users)).encode())   # whichever of them is playing: that is `place`
    return [form.hexdigest(), place.hexdigest()]


def _first_shape():
    """[] when it cannot be told: then whatever is done there may be work."""
    try:
        return _shape()
    except Exception as e:
        print(f"[hub-worker] shape: {type(e).__name__}: {e}", flush=True)
        return []


def _told():
    """What may lead hub_acquire to this Blender now, and what the app shows of its model."""
    h = TRACK.log.holds()
    if h.base and h.changed[1] and STATUS.get("shape0") == []:
        h.base[2] = 2
    if h.base and h.base[2] < 2 and STATUS.get("shape0") and h.changed[1]:  # a copy of a file: is it still what it was, was something moved, or is it other work now?
        was = STATUS.get("base") or [None] * 3
        known = was[2] if was[:2] == h.base[:2] else 0
        if SHAPE_S[0] > 0.25 and known == 2:  # a very large scene that is known to be other work: not after every command again
            h.base[2] = 2
        else:
            try:
                t0 = time.perf_counter()
                form, place = _shape()
                SHAPE_S[0] = time.perf_counter() - t0
                h.base[2] = 2 if form != STATUS["shape0"][0] else int(place != STATUS["shape0"][1])
            except Exception:  # what cannot be compared may be work
                h.base[2] = 2
    told = {"saved": h.files, "vouched": h.vouched, "maybe": h.maybe, "labels": h.labels[:1] * (len(h.labels) > 8) + h.labels[-(8 - (len(h.labels) > 8)):], "exported": h.exported, "not_in": h.not_in, "emptied": h.emptied[-8:], "whole": h.whole, "base": h.base, "wrote": dict(list(h.wrote.items())[-20:]), "named": dict(list(h.named.items())[-20:]), "began": h.began}
    mid, was = TRACK.id, STATUS.get("model_id")
    if mid != was:
        STATUS["model_id"] = mid
        _new_shape(True)
        if ((STATUS.get("picture") or {}).get("at") or 0) < TRACK.since:
            STATUS["picture"] = None
        m = _read_mark(bpy.context.scene)
        if (m and m["mid"]) != mid:
            _write_mark(TRACK.mark())  # or its scene would still say that it is the other one
    STATUS["changed"], STATUS["bare"] = h.changed, not _things()
    if mid != was or any(STATUS.get(k) != v for k, v in told.items()):
        with LOCK:
            STATUS.update(told)
        _save_keys()


def _saving(path):
    """A script, hub_save or the user is about to write this scene to `path`: which model is that? Its mark goes into the file."""
    now, lease = time.time(), _lease_n()
    with contextlib.suppress(Exception):
        bpy.context.view_layer.update()  # what was changed before it is in the file
    sig = UNSEEN["sig"] if STATUS["busy"] and STATUS["busy"] not in TOUCHES_SCENE and not UNSEEN["by"] else None  # the hub just looked: see dispatch
    with contextlib.suppress(Exception):
        sig = _unseen_sig() if sig is None else sig
    if STATUS["busy"] in TOUCHES_SCENE:  # built and saved in one command
        if sig is not None and UNSEEN["sig"] is not None and _differ(UNSEEN["sig"], sig):
            STATUS["touched"] = True
        if STATUS.get("touched") or _uids() != STATUS.get("objects_before") or _made():
            STATUS["built"] = True
            _observe(now, lease, STATUS.get("busy_agent"))
    else:
        _by_hand()
    UNSEEN["saving"] = sig
    _write_mark(TRACK.saving(now, path, lease, STATUS.get("busy_agent")))


def _saved(path):
    now = time.time()
    TRACK.saved(now, path, os.path.getmtime(path))
    _write_mark(TRACK.mark())  # the file may have got that of another model: a copy
    STATUS.update(dirty=True, soon=True, saved_at=now)  # whoever opens the last autosave must not find less than the file has
    _settled()
    if UNSEEN.get("saving") is not None:
        UNSEEN.update(sig=UNSEEN.pop("saving"), by=None)  # the file has it
    if not STATUS["busy"]:
        STATUS["hand_at"] = now
    _told()


def _settled():
    """From here on a command changes something only when it does so after this."""
    with contextlib.suppress(Exception):
        bpy.context.view_layer.update()
    STATUS.update(touched=False, settled=True, objects_before=_uids(), newest=_newest(), made=set())


@bpy.app.handlers.persistent
def _save_pre(path, *_a):
    if TRACK and path and not STATUS.get("saving") and not _in_autosave(path):
        _keep_changed(os.path.abspath(path))
        try:
            _saving(os.path.abspath(path))
        except Exception as e:  # the record must not keep anybody from saving
            print(f"[hub-worker] history: {type(e).__name__}: {e}", flush=True)


@bpy.app.handlers.persistent
def _save_post(path, *_a):
    if TRACK and path and not STATUS.get("saving") and not _in_autosave(path):
        with contextlib.suppress(Exception):
            _saved(os.path.abspath(path))


def _opened_images():
    """A file was opened: put back the painted images a .blend cannot hold."""
    try:
        _bring_images(())
        for x in _load_images(os.path.abspath(bpy.data.filepath)):
            _tell(x)
            print(f"[hub-worker] {x}", flush=True)
    except Exception as e:
        print(f"[hub-worker] unsaved images not restored: {e}", flush=True)


@bpy.app.handlers.persistent
def _load_post(*_a):
    if bpy.data.filepath and not STATUS.get("saving"):  # a script opened it
        _opened_images()
    if TRACK and bpy.data.filepath and not STATUS.get("saving"):  # without a file it is an empty scene: what an agent builds in it is seen later
        try:
            path, STATUS["solid"] = os.path.abspath(bpy.data.filepath), False
            piece = None if _in_autosave() else _show_all()
            TRACK.opened(time.time(), path, os.path.getmtime(path), _read_mark(bpy.context.scene), _things(), _lease_n(), not STATUS["busy"], _in_autosave(), piece)
            STATUS["loaded"], STATUS["shape0"] = True, _first_shape()
            _settled()
            UNSEEN.update(sig=_unseen_sig(), by=None)  # what was here before is gone
            _told()
        except Exception as e:
            print(f"[hub-worker] history: {type(e).__name__}: {e}", flush=True)


def _quiet_exporter(cls):
    """These two pose and evaluate the scene and put it back: writing a file is no change of the model."""
    run = getattr(cls, "execute", None)
    if not run:
        return

    def execute(self, context):
        bpy.context.view_layer.update()  # what was changed before it counts
        STATUS["exporting"] = True
        try:
            return run(self, context)
        finally:
            with contextlib.suppress(Exception):
                bpy.context.view_layer.update()
            STATUS["exporting"] = False
    cls.execute = execute


class _QuietOp:  # bpy.ops.wm.usd_export and the like: they switch modifiers off and on, which is no change of the model either
    __doc__ = property(lambda self: self._op.__doc__)

    def __init__(self, op):
        self._op = op

    def __call__(self, *a, **k):
        bpy.context.view_layer.update()
        STATUS["exporting"] = True
        try:
            return self._op(*a, **k)
        finally:
            with contextlib.suppress(Exception):
                bpy.context.view_layer.update()
            STATUS["exporting"] = False

    def __getattr__(self, name):
        return getattr(self._op, name)

    def __repr__(self):
        return repr(self._op)


QUIET = {("object", "duplicate"), ("object", "duplicate_move"), *(("wm", f"{k}_export") for k in ("usd", "alembic", "stl", "ply", "obj"))}


def _quiet_ops():
    """Exporters written in C have no class to change: the way to them is changed (scripts/modules/bpy/ops.py). duplicate: Blender
    also reports what was copied as changed; the copy itself is seen by _uids."""
    ops, way = sys.modules["bpy.ops"], "_bpy_ops_submodule__getattr__"
    make = getattr(ops, way, None)
    if make:
        setattr(ops, way, lambda module, func: _QuietOp(make(module, func)) if (module, func) in QUIET else make(module, func))


@bpy.app.handlers.persistent
def _touched(scene, depsgraph):
    """Did this command change anything? Also points, colours, weights and keys, which no object list shows."""
    if STATUS["busy"] in TOUCHES_SCENE and not STATUS.get("touched") and not STATUS.get("exporting") and not LIVE["rendering"] and depsgraph.mode != "RENDER":
        for u in depsgraph.updates:  # RENDER: an exporter looks at the scene with a graph of its own, in which everything is new
            if isinstance(u.id, (bpy.types.Scene, bpy.types.Collection)):
                continue  # the collection the hub made for an agent; objects that come or go are seen by _uids
            uid = (u.id.original or u.id).session_uid
            if uid > STATUS.get("newest", 1 << 60):
                STATUS["made"].add(uid)  # a copy made to be exported is gone at the end: see _made
                continue
            geometry = u.is_updated_geometry and not (isinstance(u.id, bpy.types.Object) and u.id.type == "CAMERA")  # the size of the picture was set; its lens is reported by itself
            if geometry or u.is_updated_transform or not isinstance(u.id, bpy.types.Object):
                STATUS["touched"] = True
                return


def _data_count():
    return sum(len(getattr(bpy.data, k)) for k in ("images", "materials", "meshes", "node_groups", "curves", "armatures", "actions", "textures", "texts"))


DATA = ("objects", "meshes", "materials", "node_groups", "images", "actions", "armatures", "curves", "textures", "lights", "cameras", "lattices", "metaballs", "hair_curves", "pointclouds", "volumes", "shape_keys", "fonts", "worlds", "grease_pencils", "particles", "speakers", "lightprobes")


def _newest():
    """Blender numbers its data-blocks as they are made."""
    return max((x.session_uid for k in DATA for x in getattr(bpy.data, k, ())), default=0)


def _made():
    """Is there anything left of what this command made, besides objects (_uids sees those)?"""
    return bool(STATUS.get("made")) and bool(_held({x for k in DATA[1:] for x in getattr(bpy.data, k, ()) if x.session_uid in STATUS["made"]}))


def _held(blocks):
    """Those that something holds: the material of a mesh that nothing uses is as good as gone."""
    blocks, out = {x for x in blocks if x.users}, set()
    users = bpy.data.user_map() if blocks else {}
    for x in blocks:
        way, seen = [x], {x}
        while way:
            y = way.pop()
            if isinstance(y, (bpy.types.Object, bpy.types.Scene, bpy.types.Collection, bpy.types.World)) or getattr(y, "use_fake_user", False):
                out.add(x)
                break
            new = set(users.get(y, ())) - seen
            seen |= new
            way += new
    return out


def _uids():
    """What the scene is made of, and how it is sorted into collections; the empty one the hub makes for an agent does not count."""
    out = {o.session_uid for o in bpy.data.objects if o.library is None}
    for c in bpy.data.collections:
        if c.library is None and (len(c.objects) or len(c.children)):
            out.add((c.session_uid, c.hide_viewport, c.hide_render, tuple(sorted(o.session_uid for o in c.objects)), tuple(k.session_uid for k in c.children)))
    return out


def _track_ticks():
    """A long command goes on for minutes: what it took so far is on disk if Blender does not survive it."""
    while RUNNING:
        time.sleep(2.0)
        if TRACK.running:
            with contextlib.suppress(Exception):
                TRACK.tick(time.time())


def _track_begin(req):
    cmd = req.get("cmd")
    if not TRACK or cmd in NOT_WORK and cmd != "render_commit" or cmd in NO_TOKEN_CMDS:
        return False
    with LOCK:
        if req.get("token") not in PARTS:
            return False
    if cmd in TOUCHES_SCENE:
        STATUS["objects_before"] = _uids()
    TRACK.begin(time.time(), bridge=cmd == "render_commit")
    return True


def _track_end(req, resp):
    cmd, agent, now = req.get("cmd"), req.get("_agent") or req.get("agent"), time.time()
    changed = cmd in TOUCHES_SCENE and bool(STATUS.get("touched") or STATUS.get("built"))
    photo = cmd in ("turntable", "render_commit", "screenshot") and bool(resp.get("ok"))
    agent, lease = agent if isinstance(agent, str) else None, _lease_n(req.get("token"))
    with LOCK:
        seen = TRACK.events[-1]["at"] if TRACK.events else 0  # HISTORY is short: the models before keep theirs
        TRACK.events = (TRACK.events + [e for e in HISTORY if e["at"] > seen])[-2000:]
        TRACK.tasks = {a: {"task": i.get("task"), "step": i.get("step")} for a, i in AGENT_INFO.items()}
    if cmd in TOUCHES_SCENE and STATUS.get("touched"):
        _observe(now, lease, agent)
    pic, base = STATUS.get("picture"), os.path.join(os.path.abspath(ARGS["state"]), "renders") + os.sep
    if pic and os.path.normcase(os.path.abspath(pic["file"])).startswith(os.path.normcase(base)):
        pic = {"at": pic["at"], "file": os.path.abspath(pic["file"])[len(base):].replace("\\", "/")}
        if pic not in TRACK.pics[-1:]:  # photos are rare: on disk at once
            TRACK.pics, TRACK.saved_at = TRACK.pics[-59:] + [pic], 0.0
    TRACK.end(now, agent, changed, photo, lease)
    if cmd in TOUCHES_SCENE:
        _new_shape()
        _told()


def _leave():
    """This Blender is about to close: the last word and the last shape of its model."""
    if TRACK:
        with contextlib.suppress(Exception):
            TRACK.stop(time.time(), "closed")
            if TRACK.sure or not os.path.exists(os.path.join(_history.folder(ARGS["state"], TRACK.id or "-"), "model.zip")):  # what may be another model leaves it alone
                _keep_model(True, leaving=True)
            TRACK.save(time.time(), force=True, patient=True)


def _keep_model(nobody, leaving=False):
    """The 3D copy the history shows, also when the app was closed all the time. Between commands: when it was saved to a file,
    after a photo (every two minutes at most, and rarely when it is slow), when the work is released, and before this Blender closes."""
    if not TRACK.id or not TRACK.spans or not KEEP["dirty"] or np is None or not _things():
        return
    now, busy = time.time(), KEEP["thread"] is not None and KEEP["thread"].is_alive()
    if not leaving:
        pic = (STATUS.get("picture") or {}).get("at") or 0
        due = STATUS.get("saved_at", 0) > KEEP["at"] and (now - KEEP["at"] > 20 * KEEP["cost"] or KEEP.get("id") != TRACK.id)
        due = due or pic > KEEP["at"] and now - KEEP["at"] > max(120.0, 20 * KEEP["cost"])
        if busy or not (nobody or due) or not TRACK.sure or now < KEEP.get("again", 0):
            return
        if LIVE["rendering"] or LIVE["loading"]:
            return
    elif KEEP.get("late"):  # it did not get ready in time a moment ago
        return
    elif busy:
        KEEP["thread"].join(3.0)
        if KEEP["thread"].is_alive():
            return
    t0 = time.perf_counter()
    limit = t0 + (5.0 if leaving else 8.0)
    was_in, LIVE["in"] = LIVE["in"], True
    try:
        mod, P = _live_mod(), LIVE_PUB
        with LIVE_CV:
            watched = P["until"] >= now
            known = set(KEEP["known"]) & P["known"] if watched else set(KEEP["known"])
        got, manifest = {}, None
        while True:
            out = mod.export(known | got.keys(), _agent_of, lambda: time.perf_counter() > limit or not leaving and not JOBS.empty(), lambda: False)
            if out is None:
                break
            manifest, blobs, more = out
            got.update(blobs)
            if not more:
                break
            if more == 1:  # an image was read less than a second ago and may have changed since
                time.sleep(max(0.0, min(1.05, limit - time.perf_counter())))
            if time.perf_counter() > limit:
                break
        if got and watched:  # what left Blender's memory here is not made again for the app
            with LIVE_CV:
                P["blobs"].update({k: v for k, v in got.items() if k not in P["known"]})
                P["known"].update(got)
        if out is None or manifest is None:
            KEEP["again"] = now + (20 if time.perf_counter() > limit else 0.5)  # a command wanted in: right after it
            if time.perf_counter() > limit:  # not a command that wanted in: a scene too large to try over and over
                KEEP["late"] = KEEP.get("late", 0) + 1
                KEEP["dirty"] = KEEP["late"] < 2
            return
        ids = mod.blob_ids(manifest)
        TRACK.log.now.tris, TRACK.log.now.count = manifest["tris"], len(manifest["nodes"])
        KEEP.update(dirty=False, at=now, cost=time.perf_counter() - t0, id=TRACK.id)
        TRACK.changed()
        KEEP["thread"] = threading.Thread(target=_write_model, args=(TRACK.id, manifest, ids, got), daemon=True)
        KEEP["thread"].start()
        if leaving:
            KEEP["thread"].join(max(1.0, 8.0 - (time.perf_counter() - t0)))
    except Exception as e:  # the record goes on without a new shape
        print(f"[hub-worker] no 3D copy: {type(e).__name__}: {e}", flush=True)
        KEEP.update(known=set(), at=now, again=now + 60)
    finally:
        LIVE["in"] = was_in


def _write_model(mid, manifest, ids, blobs):
    ok = _history.write_model(ARGS["state"], mid, manifest, ids, blobs)
    if TRACK.id == mid:
        KEEP["known"] = set(ids) if ok else set()
    if ok and not KEEP.get("pruned"):
        KEEP["pruned"] = True
        _history.prune(ARGS["state"])


def _live_mod():
    global _LIVE_MOD
    if _LIVE_MOD is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import live_export
        finally:
            sys.path.pop(0)
        _LIVE_MOD = live_export
    return _LIVE_MOD


# ---------------------------------------------------------------- live model for the Blender Hub app
# Costs nothing while nobody watches: live_export.py is only imported after the first live_watch, and a publish only
# happens BETWEEN commands (after the answer went out) or where the script itself calls refresh().
LIVE_CV = threading.Condition()
LIVE_PUB = {"until": 0.0, "gap": 0.25, "pending": False, "seq": 0, "epoch": f"{os.getpid()}-{int(time.time())}",
            "manifest": None, "blobs": {}, "known": set(), "last": 0.0, "cost": 0.0, "paint": 0.0, "skipped": 0, "info": {}, "error": None,
            "fresh": False, "paused": False, "old_ids": set()}
_LIVE_MOD = None


def _live_watch(req):
    """Network thread. Long poll: answers when a newer model than `since` exists, or after `wait` s."""
    now = time.time()
    P = LIVE_PUB
    with LIVE_CV:
        idle = P["until"] < now
        P["until"] = now + 35
        P["gap"] = 2.0 if req.get("level") == "thumb" else 0.25
        same = req.get("epoch") == P["epoch"]
        if req.get("fresh"):
            P["fresh"] = True
        for bid in req.get("have") or ():  # the app had these on disk already
            P["blobs"].pop(str(bid), None)
        if idle or req.get("fresh") or P["manifest"] is None:
            P["pending"] = True
            JOBS.put(None)  # wakes the main thread without counting as work
        since = int(req.get("since") or 0) if same else -1
        LIVE_CV.wait_for(lambda: P["manifest"] is not None and P["seq"] > since and not P["fresh"],
                         timeout=min(max(float(req.get("wait") or 0), 0.0), 25.0))
        if P["manifest"] is None or P["seq"] <= since:
            return {"epoch": P["epoch"], "seq": P["seq"], "manifest": None, "error": P["error"]}
        return {"epoch": P["epoch"], "seq": P["seq"], "manifest": P["manifest"], "error": P["error"]}


def _take_blob(bid):
    """A blob leaves this process once the app has it (the app keeps it on disk): the worker stays light."""
    with LIVE_CV:
        return LIVE_PUB["blobs"].pop(bid, None)


def _publish(mid=False):
    """Main thread. mid=True: inside an exec, called by refresh()."""
    P = LIVE_PUB
    now = time.time()
    if P["until"] < now:
        if P["blobs"]:  # nobody came for them: they are built again if somebody looks
            with LIVE_CV:
                P["known"] -= P["blobs"].keys()
                P["blobs"].clear()
        return
    if mid:
        if LIVE["in"] or now - P["last"] < max(0.25, 10 * P["cost"]):
            return
    elif not P["pending"] or now - P["last"] < (max(0.1, P["paint"]) if P["pending"] == 2 else max(P["gap"], 4 * P["cost"])):  # 2: only pictures are left to paint
        return
    if LIVE["rendering"] or LIVE["loading"] or np is None:
        return
    with contextlib.suppress(Exception):
        P["paused"] = _edit_mode()
        if P["paused"]:
            return
    t0 = time.perf_counter()
    was_in, LIVE["in"] = LIVE["in"], True  # the exec watchdog must not fire inside this
    try:
        _live_mod()
        with LIVE_CV:
            fresh = P["fresh"] or P["manifest"] is None
            if P["fresh"]:
                P["known"], P["blobs"], P["fresh"] = set(), {}, False
            known = set(P["known"])
        # another command waiting: let it go first (a few times at most, then finish the pass)
        stop = (lambda: False) if mid or P["skipped"] >= 3 else (lambda: not JOBS.empty())
        out = _LIVE_MOD.export(known, _agent_of, stop, (lambda: True) if mid else (lambda: not JOBS.empty()))
        if out is None:
            P["skipped"] += 1
            return
        P["skipped"] = 0
        manifest, blobs, stale = out  # stale: a painted image was read a moment ago or pictures are left to paint, look again soon
        manifest["view"] = dict(VIEW)
        manifest["posing"] = str(LIVE.get("progress") or "").startswith("testing motion")
        if not fresh and not blobs and P["error"] is None \
                and {**manifest, "at": 0} == {**P["manifest"], "at": 0}:
            P["pending"] = stale  # the command only looked: nothing new to show
            return
        ids = _LIVE_MOD.blob_ids(manifest)
        with LIVE_CV:
            P["blobs"].update(blobs)
            P["known"].update(blobs)
            for bid in [b for b in P["blobs"] if b not in ids and b not in P["old_ids"]]:  # two versions behind
                P["blobs"].pop(bid)
                P["known"].discard(bid)
            P["old_ids"] = ids
            P["manifest"], P["error"], P["pending"] = manifest, None, stale
            P["info"] = {"tris": manifest["tris"], "objects": len(manifest["nodes"]), "ms": round((time.perf_counter() - t0) * 1000)}
            P["seq"] += 1
            LIVE_CV.notify_all()
    except Exception as e:  # the live view must never affect the work
        P["error"], P["pending"] = f"{type(e).__name__}: {e}"[:300], False
        with LIVE_CV:
            LIVE_CV.notify_all()
    finally:
        LIVE["in"] = was_in
        P["paint"] = _LIVE_MOD.spent() if _LIVE_MOD else 0.0
        P["cost"], P["last"] = max(time.perf_counter() - t0 - P["paint"], 0.0), time.time()
        if mid:
            with EXEC_GUARD:
                EXEC_STATE["deadline"] += P["cost"] + P["paint"]


def _agent_of(ob):
    with contextlib.suppress(Exception):
        for c in ob.users_collection:
            if c.name.startswith("Agent_"):
                return c.name[6:]
    return None


# ---------------------------------------------------------------- autosave / idle
def _autosave(force=False):
    if not STATUS["dirty"] and not force:
        return
    d = os.path.join(ARGS["state"], "autosave", ARGS["name"])
    path = os.path.join(d, time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}.blend")
    t_save, error = time.perf_counter(), None
    STATUS["saving"] = True
    try:
        os.makedirs(d, exist_ok=True)
        try:
            lost = _save_images(path, look=True)[1]  # first: see its docstring
            with contextlib.suppress(Exception):
                _settle()
        except Exception as e:
            lost = [f"{type(e).__name__}: {e}"]
        finally:
            UNSEEN["images"] = None
        if lost:
            error = "painted images are not in the autosave: " + "; ".join(lost[:4])
        _stamp(d)
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
        old = STATUS.get("partial_save")
        if old and old != path:  # tried again: do not push the complete autosaves out
            for f in (old, _images_index(old)):
                with contextlib.suppress(OSError):
                    os.remove(f)
        STATUS.update(dirty=bool(lost), autosave_path=path, partial_save=path if lost else None)
        if _things():
            STATUS["full_save"] = os.path.basename(path)
    except Exception as e:
        error = f"autosave failed ({type(e).__name__}: {str(e).strip()[:200]})"
        for f in (path, path + "@", _images_index(path)):
            with contextlib.suppress(OSError):
                os.remove(f)
    finally:
        STATUS.update(saving=False, soon=False, last_autosave=time.time(), last_save_s=time.perf_counter() - t_save)
    if error:  # a full disk: try again later and later, never in a loop
        STATUS["save_wait"] = min(max(30.0, 2 * STATUS.get("save_wait", 0.0)), 600.0)
        print(f"[hub-worker] {error}", flush=True)
        if STATUS.get("save_error") is None:
            _tell(error + ": save your work with hub_save and free some disk space")
    else:
        STATUS["save_wait"] = 0.0
    STATUS["save_error"] = error
    _save_keys()
    with contextlib.suppress(Exception):
        _rotate(d)


def _rotate(d):
    """Keeps the last N autosaves and only the image versions they (or a picture being rendered) need."""
    files = sorted(glob.glob(os.path.join(d, "*.blend")))
    for f in files[:-ARGS["keep"]]:
        if os.path.basename(f) == STATUS.get("full_save"):  # the scene was cleared since: the only one with the model
            continue
        with contextlib.suppress(OSError):
            os.remove(f)
    used = set().union(*(j.get("images") or set() for j in RENDER_JOBS.values())) if RENDER_JOBS else set()
    for f in glob.glob(os.path.join(d, "*.images.json")):
        if not os.path.exists(f[:-len(".images.json")]):
            with contextlib.suppress(OSError):
                os.remove(f)
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                used |= {e["file"] for e in json.load(fh)["images"]}
        except (OSError, ValueError, KeyError):
            return  # cannot tell what it needs: delete no image
    for f in glob.glob(os.path.join(d, "images", "*.npy.tmp")):  # a Blender that was killed while writing
        with contextlib.suppress(OSError):
            os.remove(f)
    for f in glob.glob(os.path.join(d, "images", "*.npy")):
        if os.path.basename(f) not in used:
            with contextlib.suppress(OSError):
                os.remove(f)



def _modules_view():
    with LOCK:
        items = list(MODULES.items())
    return {n: ("ok" if m.get("ns") is not None else (m.get("error") or "not loaded")) for n, m in items}


def _emptied():
    """A Blender without objects that is not free: whose work was here, and the autosave that still has it."""
    if not STATUS.get("bare", not STATUS["objects"]) or not (STATUS.get("used") or STATUS.get("emptied")):
        return None
    return {"labels": [x for x in dict.fromkeys([*(STATUS.get("emptied") or ()), *(STATUS.get("used") or ())]) if x], "autosave": STATUS.get("full_save"), "file": STATUS.get("whole")}


def _status(app=False):
    rss, peak = _rss_mb()
    _gc_leases()
    with LOCK:
        parts = [{"label": p["label"], "mode": p["mode"], "expires_in": round(p["expires"] - _now())}
                 for p in PARTS.values()]
        agents = sorted(AGENTS)
        owners = dict(STATUS["owners"])
        reissues = {a: v[-1] for a, v in REISSUES.items() if v}
    more = {}
    if app:  # only the Blender Hub app asks for this: hub_list_workers stays as short as it was
        with LOCK:
            more = {"ended": STATUS["ended"], "history": list(HISTORY), "last_error": STATUS["last_error"],
                    "rendering": sum(1 for j in RENDER_JOBS.values() if time.time() - j["at"] < RENDER_JOB_S),
                    "live": dict(LIVE_PUB["info"]), "live_error": LIVE_PUB["error"], "live_paused": LIVE_PUB["paused"],
                    "picture": STATUS.get("picture"), "save_error": STATUS.get("save_error"), "view": dict(VIEW),
                    "busy_since": STATUS["busy_since"], "busy_agent": STATUS.get("busy_agent"),
                    "progress": LIVE.get("progress"), "agent_last": dict(AGENT_LAST), "started": STATUS["started"],
                    "last_activity": STATUS["last_activity"], "not_in": STATUS.get("not_in")}
            if TRACK and TRACK.id:
                more["model"] = {"id": TRACK.id, "title": TRACK.title, "n": TRACK.n, "born": TRACK.born, "work": TRACK.work(STATUS["busy_deadline"])}
    return {**more, "name": ARGS["name"], "pid": os.getpid(), "port": ARGS["port"], "worker": VERSION,
            "file": STATUS["file"], "gui": STATUS["gui"], "rss_mb": rss, "peak_mb": peak, "busy": STATUS["busy"],
            "busy_s": round(time.time() - STATUS["busy_since"], 1) if STATUS["busy_since"] else None,
            "busy_overdue_s": round(time.time() - STATUS["busy_deadline"], 1) if STATUS["busy"] and STATUS["busy_deadline"] else None,
            "queue": JOBS.qsize(), "participants": parts, "agents": agents, "owners": owners, "key_reissues": reissues,
            "modules": _modules_view(), "emptied": _emptied(), "model_id": STATUS.get("model_id"), "changed": STATUS.get("changed"), "base": STATUS.get("base"), "wrote": STATUS.get("wrote") or {}, "named": STATUS.get("named") or {}, "began": STATUS.get("began"), "exported": STATUS.get("exported") or {}, "restored": STATUS.get("restored"), "leased": bool(GRANTED_HERE),
            "agents_info": _agents_info_view(), "labels": STATUS["labels"], **{k: STATUS.get(k) or {} for k in ("saved", "vouched", "maybe")},
            "overlay": _overlay_lines(),
            "commands": STATUS["commands"], "objects": STATUS["objects"], "autosave": STATUS["autosave_path"],
            "live_redraws": LIVE["count"], "live_ops_hooked": bool(LIVE.get("ops_hooked")),
            "idle_s": round(time.time() - STATUS["last_activity"], 1), "uptime_s": round(time.time() - STATUS["started"], 1)}


def _check_token_net(req):
    _gc_leases()
    with LOCK:
        tok = req.get("token")
        live = tok in PARTS
        return {"live": live, "sole": live and len(PARTS) == 1,
                "busy_token_is_you": STATUS["busy_token"] == tok and tok is not None}


def _encode(resp):
    try:
        return json.dumps(resp, default=str)
    except (ValueError, TypeError) as e:
        return json.dumps({"id": resp.get("id"), "ok": False, "error": f"response is not JSON-serializable: {e}"})


def _client(conn):
    f = conn.makefile("rwb")
    try:
        for line in f:
            if not line.strip():
                continue
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("request is not an object")
            except Exception as e:
                f.write((json.dumps({"ok": False, "error": f"json: {e}"}) + "\n").encode())
                f.flush()
                continue
            req = {k: v for k, v in req.items() if not str(k).startswith("_")}  # internal keys never come from outside
            if not ARGS["secret"] or req.get("secret") != ARGS["secret"]:
                resp = {"id": req.get("id"), "ok": False, "error": "PermissionError: wrong worker secret"}
            elif req.get("cmd") in NET_CMDS:
                c = req["cmd"]
                if c == "live_blob":  # one JSON line with the size, then the raw bytes
                    data = _take_blob(str(req.get("blob") or ""))
                    head = {"id": req.get("id"), "ok": data is not None, "bytes": len(data or b"")}
                    f.write((json.dumps(head) + "\n").encode() + (data or b""))
                    f.flush()
                    continue
                if c == "ping":
                    res = {"pong": True, "name": ARGS["name"]}
                elif c == "status":
                    res = _status(app=bool(req.get("app")))
                elif c == "render_cancel":
                    CANCELED.add(str(req.get("job")))
                    res = {}
                elif c == "live_watch":
                    res = _live_watch(req)
                else:
                    res = _check_token_net(req)
                resp = {"id": req.get("id"), "ok": True, "result": res}
            else:
                tok = req.get("token")
                with LOCK:
                    if tok:
                        PENDING[tok] = PENDING.get(tok, 0) + 1  # queued: does not expire
                if req.get("cmd") == "assets" and _check_token_net(req)["live"]:  # internet work here, not on the main thread
                    try:
                        req["_net"] = _assets_net(req)
                    except Exception as e:  # raised by the queued command, after the token/agent checks
                        req["_net_exc"] = e
                box = queue.Queue(1)
                JOBS.put((req, box, time.perf_counter()))
                resp = box.get()
            f.write((_encode(resp) + "\n").encode("utf-8"))
            f.flush()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def _serve(sock):
    while RUNNING:
        try:
            conn, _ = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=_client, args=(conn,), daemon=True).start()


def _booted(path, piece=None):
    """Opened with a file: one of an agent, or an autosave of the Blender that this one goes on from."""
    at, inner, m, objs = os.path.getmtime(path), _in_autosave(path), _read_mark(bpy.context.scene), _things()
    if m is None and inner:  # an autosave of an older version
        d = os.path.dirname(path)
        mid = (_history.load(os.path.join(d, "model.json")) or {}).get("id") or _history.old_id(d)
        m = {"mid": mid, "s": 0.0, "n": 0, "born": None} if mid else None
    log = STATUS.pop("log", None)
    if not (inner and log and TRACK.load(log, m, objs, at)):
        if inner:  # opened by its path only: as old as the work in it, not as the moment it was put away
            at = ((_history.load(os.path.join(os.path.dirname(path), "keys.json")) or {}).get("changed") or [at])[0] or at
        TRACK.opened(time.time(), path, at, m, objs, None, False, inner, piece)
        STATUS["shape0"] = None if inner else _first_shape()
    _told()


def main():
    global RUNNING
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((ARGS["host"], ARGS["port"]))
    except OSError as e:
        print(f"[hub-worker] BIND_FAIL port {ARGS['port']}: {e}", flush=True)
        sys.stdout.flush()
        os._exit(3)  # guaranteed exit code (the hub tries the next port)
    sock.listen(32)
    sock.settimeout(0.5)
    _load_keys()  # before anything writes that file again
    d, own = os.path.split(os.path.dirname(os.path.abspath(bpy.data.filepath))) if bpy.data.filepath else ("", "")
    if own and own != ARGS["name"] and os.path.normcase(d) == os.path.normcase(os.path.join(os.path.abspath(ARGS["state"]), "autosave")):
        STATUS["restored"] = own  # the archive this work was opened from
    STATUS.update(file=bpy.data.filepath or None, objects=len(bpy.data.objects) if bpy.data.filepath else 0)
    threading.Thread(target=_serve, args=(sock,), daemon=True).start()  # from now on others see it: with work in it, not as a free one
    threading.Thread(target=_watchdog, daemon=True).start()
    if not bpy.data.filepath:  # no .blend: empty scene (the factory Cube/Camera/Light would become "base")
        for coll in (bpy.data.objects, bpy.data.meshes, bpy.data.cameras, bpy.data.lights):
            for idb in list(coll):
                with contextlib.suppress(Exception):
                    coll.remove(idb)
    else:
        _opened_images()
    if hasattr(bpy.app.handlers, "blend_import_post"):
        bpy.app.handlers.blend_import_post.append(_imported)
    if ARGS["role"] != "render":
        global TRACK
        with contextlib.suppress(Exception):
            TRACK = _track.Track(ARGS["state"], ARGS["name"], os.getpid(), time.time())
            threading.Thread(target=_track_ticks, daemon=True).start()
            if bpy.data.filepath:
                _booted(os.path.abspath(bpy.data.filepath), None if _in_autosave() else _show_all())
        for name, h in (("save_pre", _save_pre), ("save_post", _save_post), ("load_post", _load_post), ("depsgraph_update_post", _touched)):
            getattr(bpy.app.handlers, name).append(h)
        for op in ("EXPORT_SCENE_OT_fbx", "EXPORT_SCENE_OT_gltf"):
            _quiet_exporter(getattr(bpy.types, op, None))
        with contextlib.suppress(Exception):
            _quiet_ops()
    STATUS["objects"] = len(bpy.data.objects)
    BOOT_HANDLERS.update(id(h) for h in _handlers())
    if bpy.app.background and ARGS["role"] != "render":
        # Blender creates its undo stack only with a window, and sculpt operators crash without one
        with contextlib.suppress(Exception):
            bpy.ops.ed.undo_push(message="hub")
    _refresh_owners()
    print(f"[hub-worker] {ARGS['name']} ready on {ARGS['host']}:{ARGS['port']} (Blender {bpy.app.version_string}, "
          f"{'window' if STATUS['gui'] else 'background'})", flush=True)
    if STATUS["gui"]:
        _gui_start(sock)
        return  # the script ends and Blender keeps running with its UI; the timer serves the queue
    while RUNNING:
        try:
            _loop_once()
        except _Timeout:  # late watchdog exception outside the agent's code: ignore and continue
            _disarm()
    time.sleep(0.3)
    sock.close()


RENDER_MAX_MB = 3000
GUI_AUTOSAVE_S = 5.0  # window mode: the user may close it with the X at any time
OVERLAY = os.environ.get("BLENDER_HUB_OVERLAY", "1").strip().lower() not in ("0", "false", "no", "off", "")


def _ago(t):
    s = max(0, int(time.time() - t))
    return f"{s}s" if s < 60 else (f"{s // 60}m" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}")


def _agents_info_view():
    with LOCK:
        return {a: dict(v) for a, v in AGENT_INFO.items()}


def _cut(text, n):
    return text if len(text) <= n else text[:n - 1] + "…"


def _detail_line(info):
    """'step: ... · last: +2 (roof, gutter) ~3 -1 · 14 objects, 8,240 faces' (empty if nothing known)."""
    bits = []
    if info.get("step"):
        bits.append(f"step: {_cut(info['step'], 60)} ({_ago(info.get('step_at') or time.time())} ago)")
    ch = info.get("last_change")
    if ch:
        parts = []
        if ch["n_added"]:
            names = ", ".join(ch["added"][:3]) + ("…" if ch["n_added"] > 3 else "")
            parts.append(f"+{ch['n_added']} ({_cut(names, 40)})")
        if ch["n_changed"]:
            parts.append(f"~{ch['n_changed']}")
        if ch["n_removed"]:
            parts.append(f"-{ch['n_removed']}")
        bits.append("last: " + " ".join(parts) + f" {_ago(ch['at'])} ago")
    st = info.get("stats")
    if st:
        bits.append(f"{st['objects']} objects, {st['faces']:,} faces")
    return "  ·  ".join(bits)


def _overlay_lines():
    """[(text, kind)] for the live panel: kind = title | busy | active | idle | dim. Works without bpy."""
    _gc_leases()
    now = time.time()
    with LOCK:
        parts = dict(PARTS)
        agents = dict(AGENTS)
        busy_tok, busy_cmd, busy_agent = STATUS.get("busy_token"), STATUS.get("busy"), STATUS.get("busy_agent")
        busy_since = STATUS.get("busy_since")
        last = dict(AGENT_LAST)
        infos = {a: dict(v) for a, v in AGENT_INFO.items()}
    by_tok = {}
    for a, t in agents.items():
        by_tok.setdefault(t, []).append(a)
    working = sorted(agents)
    head = f"Blender Hub  {ARGS['name']}  |  {len(working)} agent{'s' if len(working) != 1 else ''} working"
    if len(parts) != len(by_tok):
        head += f", {len(parts)} lease{'s' if len(parts) != 1 else ''}"
    lines = [(head, "title")]
    MAX_SHOWN = 8  # the panel must fit the viewport: busy agents first, then the most recent
    order = sorted(working, key=lambda a: (not (busy_tok == agents[a] and busy_cmd and busy_agent in (None, a)),
                                           -(last.get(a) or 0)))
    hidden = order[MAX_SHOWN:]
    for a in order[:MAX_SHOWN]:
        t = agents[a]
        p = parts.get(t, {})
        lease = f"'{p.get('label', '?')}' {p.get('mode', '')}".strip()
        if busy_tok == t and busy_cmd and (busy_agent in (None, a)):
            prog = LIVE.get("progress")
            state, kind = f"running {prog or busy_cmd} {_ago(busy_since or now)}", "busy"
        elif a in last and now - last[a] < 60:
            state, kind = f"active, last command {_ago(last[a])} ago", "active"
        else:
            state, kind = (f"idle {_ago(last[a])}" if a in last else "idle"), "idle"
        info = infos.get(a, {})
        task = f"  ·  {_cut(info['task'], 50)}" if info.get("task") else ""
        lines.append((_cut(f"{a}{task}  ·  {state}  ·  lease {lease}", 140), kind))
        detail = _detail_line(info)
        if detail:
            lines.append((_cut("      " + detail, 140), "detail"))
    if hidden:
        lines.append((f"+{len(hidden)} more: " + ", ".join(sorted(hidden)[:10]), "dim"))
    for t, p in parts.items():
        if t not in by_tok:
            lines.append((f"lease '{p['label']}' ({p['mode']}) with no agent yet", "dim"))
    if not parts:
        lines.append(("no lease: nobody is working here", "dim"))
    return lines


_OVERLAY_COLORS = {"title": (1.0, 0.82, 0.35, 1.0), "busy": (0.45, 1.0, 0.45, 1.0), "active": (0.9, 0.95, 1.0, 1.0),
                   "idle": (0.62, 0.66, 0.72, 1.0), "dim": (0.55, 0.57, 0.6, 1.0),
                   "detail": (0.78, 0.82, 0.88, 1.0)}


def _draw_overlay():
    try:
        import blf
        region = bpy.context.region
        if region is None or region.type != "WINDOW":
            return
        ui = bpy.context.preferences.system.ui_scale
        size = int(12 * ui)
        font = 0
        blf.size(font, size)
        lines = _overlay_lines()
        pad, step = int(14 * ui), int(17 * ui)
        tools = next((r.width for r in bpy.context.area.regions if r.type == "TOOLS"), 0)
        x = pad + tools
        y = pad + step * (len(lines) - 1)
        blf.enable(font, blf.SHADOW)
        blf.shadow(font, 3, 0.0, 0.0, 0.0, 0.85)
        blf.shadow_offset(font, 1, -1)
        for text, kind in lines:
            blf.color(font, *_OVERLAY_COLORS.get(kind, (1, 1, 1, 1)))
            blf.position(font, x, y, 0)
            blf.draw(font, text)
            y -= step
        blf.disable(font, blf.SHADOW)
    except Exception:
        pass


def _redraw_views():
    with contextlib.suppress(Exception):
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()


def _gui_start(sock):
    def boot():
        # Reloading the empty scene closes the welcome screen (splash), which covered the viewport.
        # The queue is only served after that.
        if not bpy.data.filepath:
            with contextlib.suppress(Exception):
                with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                    bpy.ops.wm.read_homefile(use_empty=True)
        with contextlib.suppress(Exception):  # object/face count in the viewport
            for win in bpy.context.window_manager.windows:
                area, _ = _view3d(win)
                if area:
                    area.spaces.active.overlay.show_stats = True
        _refresh_owners()

        @bpy.app.handlers.persistent
        def _user_edit(scene, depsgraph):
            # Manual edits in the window go into the next autosave. Not counted: animation playback (fires
            # every frame), selection changes (not geometry/transform) and the autosave itself (thumbnail).
            if STATUS.get("saving"):
                return
            with contextlib.suppress(Exception):
                if bpy.context.screen and bpy.context.screen.is_animation_playing:
                    return
            for u in depsgraph.updates:
                if (u.is_updated_geometry or u.is_updated_transform
                        or isinstance(u.id, (bpy.types.Material, bpy.types.Collection))):
                    STATUS["dirty"] = True
                    if not STATUS["busy"]:
                        STATUS["hand_at"] = time.time()
                    return
        bpy.app.handlers.depsgraph_update_post.append(_user_edit)

        @bpy.app.handlers.persistent
        def _live(*_a):  # agent work shows up in the window while the command is still running
            _live_refresh()

        @bpy.app.handlers.persistent
        def _render_on(*_a):
            LIVE["rendering"] = True

        @bpy.app.handlers.persistent
        def _render_off(*_a):
            LIVE["rendering"] = False
        @bpy.app.handlers.persistent
        def _load_on(*_a):
            LIVE["loading"] = True

        @bpy.app.handlers.persistent
        def _load_off(*_a):
            LIVE["loading"] = False

        # first in line: handlers of other add-ons that run before ours must already see the flag
        bpy.app.handlers.render_init.insert(0, _render_on)
        bpy.app.handlers.render_pre.insert(0, _render_on)
        for h in (bpy.app.handlers.render_complete, bpy.app.handlers.render_cancel):
            h.append(_render_off)
        for name in ("load_pre", "undo_pre", "redo_pre"):
            getattr(bpy.app.handlers, name).insert(0, _load_on)
        for name in ("load_post", "load_post_fail", "undo_post", "redo_post"):
            if hasattr(bpy.app.handlers, name):
                getattr(bpy.app.handlers, name).append(_load_off)
        # depsgraph updates inside an operator are not safe points (_live_safe checks op_depth); frame changes
        # from the agent's own frame_set are
        for h in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.frame_change_post):
            h.append(_live)
        LIVE["ops_hooked"] = _install_live_ops()
        if OVERLAY:  # live panel: worker, how many / which agents are working (bottom-left of every 3D view)
            bpy.types.SpaceView3D.draw_handler_add(_draw_overlay, (), "WINDOW", "POST_PIXEL")
        bpy.app.timers.register(tick, first_interval=0.05, persistent=True)
        return None

    def tick():
        global RUNNING
        t_end = time.perf_counter() + 0.03  # up to ~30 ms of queue work per tick: the UI does not stutter
        try:
            while RUNNING and time.perf_counter() < t_end and not JOBS.empty():
                _loop_once(block=False)
            if JOBS.empty():
                _loop_once(block=False)  # idle tasks (autosave, leases)
        except _Timeout:
            _disarm()
        except Exception:
            traceback.print_exc()
        gap = max(GUI_AUTOSAVE_S, 5.0 * STATUS.get("last_save_s", 0.0), STATUS.get("save_wait", 0.0))  # heavy scene: save less often
        if ARGS["autosave"] > 0 and STATUS["dirty"] and (STATUS.get("soon") or time.time() - (STATUS["last_autosave"] or 0) > gap):
            with contextlib.suppress(Exception):
                _autosave()
        if OVERLAY and time.time() - STATUS.get("overlay_drawn", 0) > 1.0:  # clocks in the panel tick once a second
            STATUS["overlay_drawn"] = time.time()
            _redraw_views()
        if not RUNNING:
            with contextlib.suppress(Exception):
                sock.close()
            bpy.app.timers.register(_gui_quit, first_interval=0.3)
            return None
        return 0.01 if not JOBS.empty() else 0.05
    bpy.app.timers.register(boot, first_interval=0.3, persistent=True)


def _gui_quit():
    wm = bpy.context.window_manager
    with contextlib.suppress(Exception):  # only here: the hub quits without a "save?" prompt (the autosave already saved)
        bpy.context.preferences.view.use_save_prompt = False
    with contextlib.suppress(Exception):
        with bpy.context.temp_override(window=wm.windows[0]):
            bpy.ops.wm.quit_blender()
    return None


def _in_front():
    """Is the user in this Blender's window right now? Then it does not close by itself."""
    try:
        import ctypes
        u, pid = ctypes.windll.user32, ctypes.c_ulong()
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.GetWindowThreadProcessId(ctypes.c_void_p(u.GetForegroundWindow()), ctypes.byref(pid))
        return pid.value == os.getpid()
    except (ImportError, AttributeError, OSError):
        return False


def _loop_once(block=True):
    global RUNNING
    try:
        job = JOBS.get(timeout=0.25) if block else JOBS.get_nowait()
        if job is None:  # wake-up from live_watch
            _publish()
            return
        req, box, t_in = job
    except queue.Empty:
        now = time.time()
        _publish()
        gap = max(ARGS["autosave"], 5.0 * STATUS.get("last_save_s", 0.0), STATUS.get("save_wait", 0.0))  # heavy scene: save less often
        if ARGS["autosave"] > 0 and STATUS["dirty"] and (STATUS.get("soon") or now - (STATUS["last_autosave"] or 0) > gap):
            _autosave()
        _gc_leases()
        with LOCK:
            nobody = not PARTS
        if TRACK:
            try:
                if nobody:
                    TRACK.stop(now, (STATUS["ended"] or {}).get("why"))
                TRACK.save(now, force=nobody)
                _keep_model(nobody)
            except Exception as e:  # a wrong record must not take the work down with it
                if STATUS.get("track_error") != str(e):
                    STATUS["track_error"] = str(e)
                    print(f"[hub-worker] history: {type(e).__name__}: {e}", flush=True)
        if ARGS["role"] == "render" and _rss_mb()[0] > RENDER_MAX_MB:  # nothing queued: give the memory back
            RUNNING = False
            return
        used = max(STATUS["last_activity"], STATUS.get("hand_at") or 0)
        if ARGS["idle"] > 0 and nobody and now - used > ARGS["idle"] and not (STATUS["gui"] and _in_front()):
            print(f"[hub-worker] {ARGS['name']} idle for {ARGS['idle']}s: saving and exiting", flush=True)
            _autosave(force=True)  # also when nothing changed: it was opened from somewhere else, or a file is newer
            if STATUS.get("save_error"):
                STATUS["last_activity"] = now  # could not save: stays open and tries again later
            else:
                RUNNING = False
                _leave()
        return
    t0 = time.perf_counter()
    token = req.get("token")
    STATUS.update(busy=req.get("cmd"), busy_since=time.time(), busy_token=token, last_activity=time.time())
    STATUS.update(just_changed=None, touched=False, built=None, loaded=None, settled=False)
    tracked = False
    with contextlib.suppress(Exception):
        tracked = _track_begin(req)
    try:
        result, extra, token = dispatch(req)
        resp = dict({"id": req.get("id"), "ok": True, "result": result}, **extra)
    except BaseException as e:  # nothing brings down the main loop
        resp = {"id": req.get("id"), "ok": False, "error": f"{type(e).__name__}: {e}"}
    if ARGS["role"] != "render":
        _remember(req, resp, time.perf_counter() - t0)
    if tracked:
        with contextlib.suppress(Exception):
            _track_end(req, resp)
    _disarm()
    with contextlib.suppress(Exception):
        _refresh_owners()
    if ARGS["role"] != "render":
        with contextlib.suppress(Exception):
            _note_images()
    if token and resp["ok"] and STATUS.get("tell") and req.get("cmd") in ("exec", "turntable", "render_commit", "save", "export_collection"):
        resp["warning"] = " | ".join(x for x in (resp.get("warning"), STATUS.pop("tell")) if x)
    STATUS.update(busy=None, busy_since=None, busy_token=None, busy_deadline=None, busy_agent=None, commands=STATUS["commands"] + 1,
                  file=bpy.data.filepath or None, objects=len(bpy.data.objects), last_activity=time.time())
    with LOCK:
        tin = req.get("token")
        if tin and tin in PENDING:
            PENDING[tin] -= 1
            if PENDING[tin] <= 0:
                PENDING.pop(tin)
    if token:
        _renew(token)  # long work does not let the lease expire right after
        resp["lease"] = _lease_view(token)
        with LOCK:
            several = sum(t == token for t in AGENTS.values()) > 1
        notes = [] if req.get("cmd") == "quit" else _pop_notices(token, req.get("_agent"), req.get("cmd") == "save" and several)  # quit tells it itself
        if notes:
            resp["notices"] = notes
    resp["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    resp["wait_ms"] = round((t0 - t_in) * 1000, 2)
    box.put(resp)
    _redraw()  # window mode: viewers see the change immediately
    LIVE_PUB["pending"] = True
    _publish()
    if ARGS["role"] == "render" and JOBS.empty():  # keep Blender warm, but not somebody's scene
        with contextlib.suppress(Exception):
            bpy.ops.wm.read_homefile(use_empty=True)


def _remember(req, resp, secs):
    cmd = str(req.get("cmd"))
    res = resp.get("result")
    if cmd in ("turntable", "render_commit", "screenshot") and isinstance(res, dict) and not res.get("unchanged"):
        f = res.get("sheet") or res.get("path") or (res.get("frames") or [None])[0]
        if f:
            STATUS["picture"] = {"at": time.time(), "file": f}  # not rounded: the next model begins at the end of this command
    if cmd in NOT_WORK:
        return
    err = resp.get("error") or (res.get("error") if isinstance(res, dict) else None)
    if cmd == "render_begin":
        cmd = str(req.get("what") or "turntable")
    ch = STATUS.get("just_changed") or {}
    ev = {"at": time.time(), "cmd": cmd, "agent": req.get("agent"), "note": _clean_text(req.get("note") or req.get("task")),
          "s": round(secs, 2), "ok": not err}
    for k in ("n_added", "n_removed", "n_changed"):
        if ch.get(k):
            ev[k[2:]] = ch[k]
    if err:  # last line only: the reason, not the traceback
        ev["error"] = _clean_text(str(err).strip().splitlines()[-1], 160)
        STATUS["last_error"] = {"at": ev["at"], "text": ev["error"]}
    with LOCK:
        HISTORY.append(ev)


main()
