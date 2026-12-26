"""What the hub remembers of every model ever made: when, by whom, how long it took, how many reviews, and its last shape.

Standard library only. Names, files and time; track.py writes for one Blender (its own files, so nothing is ever locked), the
Blender Hub app reads.

    <state>/history/<model id>/<start ms>-<pid>-<k>.json  one stay of a Blender with it: only its process writes it
                               is                      {"id"}: this one turned out to be that model
                               model.zip               the last 3D model: manifest.json + its blobs
                               old.json                found in the autosaves of a hub older than 0.15
                               removed                 the user deleted it from the history
    <state>/history/_labels/<name hash>/<model id>     which models had this label, title or file name
    <state>/history/_paths/<path hash>                 {"id"}: the model that was saved to this file
"""
import contextlib
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
import zlib

PAUSE_S = 300            # an agent thinks between commands; after this long nobody is working
MAX_ZIP = 32 << 20       # a model larger than this keeps its record and photo only
MAX_ALL = 2 << 30        # all 3D copies together: the oldest go first, the records stay
EVENTS = 60
INDEX = 1                # goes up when merged() changes: the app reads every record again
ID_RE = re.compile(r"m_[0-9a-f]{20}")
ARCHIVE_RE = re.compile(r"-\d{8}-\d{6}.*$")
GENERIC = set("test teste tests testing prop props model models modelo modelos asset assets review reviewer revisao revisor work trabalho job "
              "task tarefa build fix fixes blender scene cena object objeto item new novo unnamed agent agente main tmp temp demo final last second independent visual art code quality qa peer".split())
DEFAULTS = {"cube", "sphere", "icosphere", "cylinder", "cone", "torus", "plane", "circle", "grid", "suzanne", "monkey", "empty", "light", "sun", "point",
            "spot", "area", "camera", "curve", "beziercurve", "text", "mesh", "object", "armature", "cubo", "esfera", "cilindro", "plano"}
# A review number: "review 3", "rev. 3", "revisão 3" anywhere; "r3" and "round 3" only where a name ends (R6, R8 and R15 are not:
# those are rigs, cars and the like, so a capital R counts up to 5, and r15 never).
_A, _Z = r"(?<![^\W_])", r"(?![^\W_])"
_WORD = r"(?i:fix(?:es)?|corrections?|corre[c\u00e7](?:[a\u00e3]o|[o\u00f5]es)|changes?|ajustes?|adjustments?|updates?|polish|bugs?|pass|final|feedback|check|reviewer|revisor|re-?review)"
_END = r"(?=\s*(?:$|[\s_)\]\-]*(?:" + _WORD + r"\s*)+$|[()\[\]:,;|/]|[-\u2013\u2014]\s))"
_REVIEW = re.compile(_A + r"(?:(?i:rev|review|revision|revis[aã]o)[\W_]{0,2}(\d{1,3})" + _Z + r"|(?i:review|revision|revis[aã]o)" + _Z +
                     r"|(?i:round|rodada)[\W_]{0,2}(\d{1,3})" + _Z + _END + r"|(?:r(?!15)(\d{1,2})|R([1-5]))" + _Z + _END + ")")


# What a review is of, or how it is done; before "review", never a model. "castle review: new roof" is the castle.
_SUBJECT = (r"art|arte|visual|design|code|quality|qualidade|qa|animations?|anima[c\u00e7][a\u00e3]o|motion|textures?|texturas?|materials?|materia(?:l|is)|lighting|ilumina[c\u00e7][a\u00e3]o|rig|rigging|uvs?|topology|topologia|"
            r"geometry|geometria|mesh|malha|shading|colou?rs?|cor|cores|sculpt|sculpting|escultura|proportions?|propor[c\u00e7](?:[a\u00e3]o|[o\u00f5]es)|silhouette|silhueta|scale|escala|style|estilo|3d|export|gameplay|performance|desempenho|security")
_KIND = (_SUBJECT + r"|first|second|third|final|last|independent|peer|technical|blind|quick|fast|full|complete|detailed|general|overall|internal|external|senior|lead|expert|fresh|new|another|cold|critical|adversarial|"
         r"primeira|segunda|terceira|[u\u00fa]ltima|nova|cega|geral|t[e\u00e9]cnica|completa|r[a\u00e1]pida|detalhada|independente|cr[i\u00ed]tica")
_OF = re.compile(r"^\s*(?i:(?:the|an?|uma?|[ao])\s+)?(?i:(\d{1,3})(?:st|nd|rd|th|[a\u00aa\u00ba])?\s+|(?:(?:" + _KIND + r")[\s-]+){1,2})?"
                 r"(?i:(?:(?:re-?)?review|revis[a\u00e3]o|revision|round|rodada)(?:[\W_]{0,2}(\d{1,3}))?(?:\s+(?:(?:de|da|do)\s+)?(?:" + _KIND + r"))?|r(\d{1,2}))(?:\s+(?i:of|de|d[oa]s?)\s+|\s*[:\u2013\u2014]\s*|\s+-\s+)(?i:(?:the|an?|os?|as?|uma?)\s+)?(?=\w)")   # "review 2 of the well", "final review: well"


# ---------------------------------------------------------------- names
def clean(text):
    """Half an emoji (a client cut the text) cannot be written to a file."""
    return str(text or "").encode("utf-8", "replace").decode("utf-8")


def _name(label):
    """Without the review number, and without what follows it: "castle r2: new roof" is work on the castle."""
    return _reviews(label)[0]


def _reviews(label):
    """(the label without its review numbers, the numbers)"""
    label = clean(label)
    m = _OF.match(label)
    label, found = label[m.end():] if m else label, [int(x) for x in m.groups() if x] if m else []
    while True:
        m = next((m for m in _REVIEW.finditer(label) if re.search(r"\w", label[:m.start()])), None)
        if m and re.match(r"[\s)\]]*[(\[:,;|/\-\u2013\u2014]|[\s_)\]\-]*(?:" + _WORD + r"\s*)+$", label[m.end():]):
            label = label[:m.end()]
        found += [int(x) for m in _REVIEW.finditer(label) for x in m.groups() if x]
        less = _REVIEW.sub(" ", label)
        if less == label or not re.search(r"\w", less):
            return less, found
        label = less  # "castle r2 review": r2 is at the end now


def work_name(label):
    """A label without its review number: "Castle r2", "castle (review 3)" and "castle" are the same work; "castle v2" is not."""
    return " ".join(re.findall(r"\w+", _name(label).lower().replace("_", " ")))


def shorter_name(label, most=1):
    """The name inside "stone well final review" and "reviewing the stone well", or None. work_name keeps the word, because "castle final" may be a work of its own.
    most: how many words go before "review"; two ("technical art review") only when nothing is called by the longer name ("wall art final review")."""
    less = re.sub(r"(?i)^\s*(?:reviewing|checking|inspecting|revisando|revisar|conferindo|conferir)\s+(?:(?:the|an?|os?|as?|d[oa]s?)\s+)?(?=\w)", "", clean(label))
    less = re.sub(r"(?i)(?<=\w)[\W_]+(?:\d{1,2}(?:st|nd|rd|th)|(?:(?:" + _KIND + r")[\W_]+){0,%d}(?:" % (most - 1) + _KIND + r"))[\W_]+(?=(?:review|revision|revis[a\u00e3]o)\b)", " ", less)
    return work_name(less) if less != clean(label) else None


def other_reading(label):
    """"<word or two> review: well": the well, when nobody knows what the first words mean. None when there is only one reading."""
    m = None if _OF.match(clean(label)) else re.match(r"(?i)\s*[^\W_][\w-]*(?:\s+[^\W_][\w-]*)?\s+(?:review|revis[a\u00e3]o)(?:[\W_]{0,2}\d{1,3})?\s*(?::|\s[-\u2013\u2014]\s)\s*(?=\w)", clean(label))
    return m and work_name(clean(label)[m.end():]) or None


def review_number(label):
    return max(_reviews(label)[1] or [0])


def title_of(label):
    """The label as written, without its review number."""
    s = re.sub(r"[\(\[]\s*[\)\]]", " ", _name(label))
    return re.sub(r"\s+", " ", s).strip(" -–—_:,;.·|/#([")[:80]


def related(a, b):
    """One name is the other, or the other with something added ("castle", "castle final"). A number added is another model."""
    a, b = set(work_name(a).split()), set(work_name(b).split())
    return bool(a and b) and (a <= b or b <= a) and not any(re.fullmatch(r"v?\d+", w) for w in a ^ b)


def is_generic(label):
    if re.fullmatch(r"(?i)[\W_]*(?:(?:" + _KIND + r")[\W_]+){1,2}(?:review|reviewer|revis[a\u00e3]o|revisor)[\W_]*\d*[\W_]*|[\W_]*revis[a\u00e3]o\s+(?:(?:de|da|do)\s+)?(?:" + _KIND + r")[\W_]*", clean(label)):   # "animation review": of what?
        return True
    words = [w for w in work_name(label).split() if not w.isdigit()]
    return len("".join(words)) < 3 or all(w in GENERIC for w in words)


def own_names(names):
    """Object names that say something: no Cube.001."""
    out = {re.sub(r"\.\d{3,}$", "", str(n)).strip().lower() for n in names or ()}
    return {n for n in out if n and n not in DEFAULTS}


# ---------------------------------------------------------------- files
def store(path, data, tries=20):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "wb") as f:
        f.write(raw)
    _move(tmp, path, tries)


def _move(tmp, path, tries=20):
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # somebody is reading it
            time.sleep(0.01 * (i + 1))
    with contextlib.suppress(OSError):
        os.remove(tmp)
    raise OSError(f"could not replace {os.path.basename(path)}")


def load(path):
    for i in range(6):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
        except FileNotFoundError:
            return None
        except ValueError:  # damaged: once more, it may have been replaced at this moment
            if i:
                return None
            time.sleep(0.01)
        except OSError:
            time.sleep(0.01 * (i + 1))
    return None


def folder(state, mid):
    return os.path.join(state, "history", mid)


def new_id():
    return "m_" + secrets.token_hex(10)


def label_dir(state, name):
    return os.path.join(state, "history", "_labels", hashlib.blake2b(name.encode("utf-8", "replace"), digest_size=10).hexdigest())


def note_label(state, name, mid):
    p = os.path.join(label_dir(state, name), mid)
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()


# ---------------------------------------------------------------- time
def union(spans):
    """Moments when somebody worked: two agents at the same time count once."""
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in spans if b >= a):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def length(spans):
    return sum(b - a for a, b in union(spans))


def sessions(state, mid, but=()):
    """but: names of files that do not count."""
    d, out = folder(state, mid), []
    with contextlib.suppress(OSError):
        for f in os.listdir(d):
            if f.endswith(".json") and f != "old.json" and f not in but:
                x = load(os.path.join(d, f))
                if x and x.get("id") == mid:
                    out.append(x)
    return sorted(out, key=lambda x: x.get("first") or 0)


def total(parts):
    """Every session of one model -> seconds. s0: time that the model's own file knows of and no record here has (they are gone,
    or were made on another computer). `part`: what was put into it (see whole)."""
    return length([s for p in parts for s in p.get("spans") or ()]) + max([p.get("s0") or 0 for p in parts if not p.get("part")], default=0) \
        + sum(p.get("s0") or 0 for p in parts if p.get("part"))


def whole(state, mid, but=()):
    """The sessions of a model, and of the parts that other agents made for it, until they were put in."""
    own = sessions(state, mid, but)
    return own + parts_of(state, own, (mid,))


def parts_of(state, own, seen):
    got, out = {}, []
    for p in own:
        for pid, x in (p.get("parts") or {}).items():
            at, s, born = (float(v or 0) for v in x)
            a = got.get(pid) or (0.0, 0.0, born)
            got[pid] = max(a[0], at), max(a[1], s), min(a[2], born)
    for pid, (at, s, born) in got.items():
        if pid in seen or len(seen) > 6:
            continue
        theirs = sessions(state, pid)
        theirs += parts_of(state, theirs, (*seen, pid))
        spans, left = [], s
        for a, b in union([[a, min(b, at)] for p in theirs for a, b in p.get("spans") or () if a < at]):  # as much as its mark says
            if left > 0:
                spans.append([a, min(b, a + left)])
                left -= b - a
        agents = {}
        for p in theirs:
            agents.update({a["name"]: a for a in p.get("agents") or ()})
        out.append({"id": pid, "part": True, "first": born, "born": born, "last": at, "spans": spans, "s0": max(0.0, s - length(spans)), "agents": list(agents.values())})
    return out


def merged(parts, old=None):
    """One entry of the history out of its sessions."""
    put_in, parts = [p for p in parts if p.get("part")], [p for p in parts if not p.get("part")]
    if not parts:
        return dict(old, old=True, s=None, n=None, since=None) if old else None
    late = sorted(parts, key=lambda p: -(p.get("last") or 0))
    agents, labels, files, events = [], [], [], []
    for p in late + put_in:
        agents += [a for a in p.get("agents") or () if a["name"] not in {x["name"] for x in agents}]
        labels += [x for x in p.get("labels") or () if x not in labels]
        files += [x for x in p.get("files") or () if x not in files]
        events += p.get("events") or []
    new = late[0]
    return {"id": new["id"], "title": next((p["title"] for p in parts if p.get("title")), None),
            "first": min([parts[0].get("born") or parts[0]["first"]] + [p["born"] for p in put_in if p.get("born")]),
            "last": new["last"], "s": total(parts + put_in), "n": max(p.get("n") or 0 for p in parts), "agents": agents[:12], "labels": labels[:12],
            "files": files[:6], **{k: next((p[k] for p in late if p.get(k) is not None), None) for k in ("objects", "tris")},
            "end": (new.get("stopped") or {}).get("why"),
            "picture": max((p["picture"] for p in parts if p.get("picture")), key=lambda x: x["at"], default=None) or (old or {}).get("picture"),
            "events": sorted(events, key=lambda e: e.get("at") or 0)[-EVENTS:], "old": bool(old), "since": parts[0]["first"] if old else None}


# ---------------------------------------------------------------- the 3D copy
def write_model(state, mid, manifest, ids, blobs):
    """model.zip out of what is new and what the last copy already had. False: too large, or a piece is missing."""
    path = os.path.join(folder(state, mid), "model.zip")
    tmp = f"{path}.{os.getpid()}.tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with (zipfile.ZipFile(path) if any(b not in blobs for b in ids) else contextlib.nullcontext()) as old:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                z.writestr("manifest.json", json.dumps(manifest, separators=(",", ":")))
                for b in sorted(ids):
                    data = blobs[b] if b in blobs else old.read(b)
                    z.writestr(b, data, zipfile.ZIP_STORED if data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"RIFF") else None)
                    if z.fp.tell() > MAX_ZIP:
                        raise ValueError("too large")
        _move(tmp, path)
        return True
    except (OSError, ValueError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False


def read_manifest(state, mid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return json.loads(z.read("manifest.json"))
    except (OSError, ValueError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
        return None


def read_blob(state, mid, bid):
    try:
        with zipfile.ZipFile(os.path.join(folder(state, mid), "model.zip")) as z:
            return z.read(bid)
    except (OSError, KeyError, EOFError, zlib.error, zipfile.BadZipFile):
        return None


def prune(state, limit=None):
    """Over the limit, the 3D copies of the models that rested longest go. What was cut off while writing goes too."""
    limit, found = MAX_ALL if limit is None else limit, []
    for p in glob.glob(os.path.join(state, "history", "m_*", "*")):
        with contextlib.suppress(OSError):
            st = os.stat(p)
            if p.endswith(".tmp") and time.time() - st.st_mtime > 3600:
                os.remove(p)
            elif p.endswith("model.zip"):
                found.append((st.st_mtime, st.st_size, p))
    left = sum(f[1] for f in found)
    for _, size, p in sorted(found):
        if left <= limit:
            break
        with contextlib.suppress(OSError):
            os.remove(p)
            left -= size


def delete(state, mid):
    """Off the history: record and 3D copy. The .blend files, autosaves and photos stay."""
    d = folder(state, mid)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "removed"), "w").close()  # first: also what cannot be deleted now is gone for the reader
    for f in os.listdir(d):
        if f != "removed":
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, f))


# ---------------------------------------------------------------- models made before there was a history
def old_id(d):
    """Id of the work in an autosave folder without a mark of its own; the same before and after the folder is archived."""
    blends = sorted(f for f in os.listdir(d) if f.endswith(".blend"))
    if not blends:
        return None
    base = ARCHIVE_RE.sub("", os.path.basename(d.rstrip("\\/")))
    return "m_" + hashlib.blake2b(f"{base}/{blends[0]}".encode(), digest_size=10).hexdigest()


def import_old(state, busy=()):
    """What the autosaves of older versions still tell: the date, the agents, a photo. Not the time, and nothing is guessed.
    busy: workers that are open now. Returns how many were added."""
    added = 0
    for d in glob.glob(os.path.join(state, "autosave", "*")):
        with contextlib.suppress(OSError, ValueError):
            name = os.path.basename(d)
            if name in busy or os.path.exists(os.path.join(d, "model.json")):
                continue
            mid = old_id(d)
            if not mid or os.path.isdir(folder(state, mid)):
                continue
            keys = load(os.path.join(d, "keys.json")) or load(os.path.join(state, "keys", name + ".json")) or {}
            if "granted" in keys or ((load(os.path.join(d, "meta.json")) or {}).get("v") or 0) >= 15:
                continue  # of this version, and without model.json: nothing was made there
            agents = sorted(keys["keys"] if isinstance(keys.get("keys"), dict) else keys)
            if not agents:
                continue
            blends = sorted(f for f in os.listdir(d) if f.endswith(".blend"))
            first, last = (os.path.getmtime(os.path.join(d, f)) for f in (blends[0], blends[-1]))
            base, pic = ARCHIVE_RE.sub("", name), None
            with contextlib.suppress(OSError):
                for e in os.scandir(os.path.join(state, "renders", base)):
                    if e.name.endswith("_sheet.png"):
                        at = e.stat().st_mtime
                        if first - 60 <= at <= last + 600 and (pic is None or at > pic["at"]):
                            pic = {"at": round(at, 2), "file": f"{base}/{e.name}"}
            store(os.path.join(folder(state, mid), "old.json"), {
                "id": mid, "title": " + ".join(agents[:3]), "first": None, "last": last, "agents": [{"name": a} for a in agents[:12]],
                "labels": [], "files": [], "objects": None, "tris": None, "picture": pic, "events": []})
            added += 1
    return added
