"""Which model is in a Blender, and what may be handed out. Pure: no bpy, no clock, no disk (a `book` answers what the history knows).

Facts go in (lease, seen, opened, saving, saved, part); two questions come out:
    who()    whose time is each chapter?          an unsure link counts as THE SAME model
    holds()  what may lead somebody to this scene? an unsure link counts as ANOTHER one
"""
import os
import re

from hub_system import path_key
import history as H   # clean, work_name, related, is_generic, own_names, title_of, new_id

# Words of a file name that tell a stage or a place, not a model.
STAGE = set("blockout block blocking blocks wip draft sketch rough scratch final low high lowpoly highpoly game export exports exported out output outputs clean "
            "cleaned fixed old copy backup backups bkp bak checkpoint snapshot save saved saves latest current template empty start untitled default file files blend blends blender scene scenes "
            "step steps iteration attempt progress stage pass session part piece safe safety autosave etapa passo parte progresso seguranca base studio starter setup asset assets model models modelo modelos mesh meshes render renders source src work working test teste tests tmp temp desktop documents downloads "
            "sculpt sculpted retopo retopology hipoly lopoly hp lp bake baked uv uvs unwrapped textured painted rigged animated decimated optimized detailed "
            "rascunho copia bloco blocagem escultura esculpido retopologia texturizado pintado cena novo new version versao r rev".split())
STAGE |= set(H.work_name(os.path.basename(os.path.expanduser("~"))).split())      # C:/Users/<name>/model.blend
STEP = {"before", "pre", "after", "antes", "depois", "pos"}      # before_decimate.blend, pre_boolean.blend: a copy on the way
THING = {"safe", "stage", "step", "steps", "part", "piece", "session", "pass"}      # alone, and without a number, it is a thing: a safe, a stage
BASE = {"base", "rig", "template", "starter", "blank"}      # made to be opened again for others: npc_base -> npc_guard
FLOOR = {"floor", "ground", "plane", "backdrop", "chao", "ch\u00e3o", "piso", "plano", "fundo"}
TASK = STAGE | set("fix fixes review revisao rebuild redo update improve".split())
STUDIO = {"CAMERA", "LIGHT", "LIGHT_PROBE", "SPEAKER"}      # the worker leaves these out of `objs` when anything else is there


# ------------------------------------------------------------ names
def words(text, drop=STAGE):
    """Without stages and numbers, also one that is attached: knight2 and castleV2 are knight and castle, r15 is itself."""
    found = [re.sub(r"(?<=[^\W\d_]{3})v?\d+$", "", w) for w in H.work_name(text).split()]
    if len(found) > 1 and found[0] in STEP:
        return set()
    if drop is STAGE and len(found) == 1 and found[0] in THING and found == H.work_name(text).split():
        return set(found)
    return {w for w in found if w not in drop and not re.fullmatch(r"v?\d+", w)}


def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def file_name(path):
    """What a file is called after: its name, or its folder when that says nothing (barn/model.blend). "" = says nothing."""
    for s in (stem(path), os.path.basename(os.path.dirname(path))):
        if words(s):
            return s
    return ""


def names_beside(new, olds):
    """What the older files are called, seen from a new one. A folder that both are in tells nothing (tavern/wip2.blend, tavern/fruit_stand.blend)."""
    here = os.path.dirname(key(new))
    return [stem(o) if os.path.dirname(key(o)) == here else file_name(o) for o in olds]


def same_file_name(a, b):
    """castle, castle_v2, Castle final 3: one work. A name that says nothing contradicts nothing."""
    a, b = words(a), words(b)
    return a <= b or b <= a


def elsewhere(label, names):
    """The label is the name of other work than what these names tell."""
    names = [n for n in names if n and not H.is_generic(n)]
    return bool(label) and not H.is_generic(label) and bool(names) and not any(H.related(n, label) for n in names)


def is_floor(name):
    """What a model stands on for a picture."""
    return bool(FLOOR & set(re.findall(r"[^\W\d_]+", H.clean(name).lower())))


def is_base(name):
    return bool(BASE & set(H.work_name(name).split()))


def names_it(label, name):
    """The label is the name of this very thing: nothing in it that the name does not say ("golem r2", "golem final" for golem)."""
    a, b = words(label, TASK), words(name)
    return bool(a) and bool(b) and a <= b


def same_parts(new, old):
    new, old = H.own_names(new), H.own_names(old)
    both = new & old
    if len(both) >= 2 and both in (new, old):                 # all of the smaller one is in the other: more was added, or taken away
        return True
    return len(both) >= 3 and len(both) * 2 > max(len(new), len(old)) or bool(both) and new == old   # a floor and a rig in common are not a work


# ------------------------------------------------------------ facts
class Obj:
    def __init__(self, **k):
        self.__dict__.update(k)

    def __repr__(self):
        return str(self.__dict__)


class Log:
    """One Blender. `book`: owner(path) -> id; names(id) -> [titles and labels]; files(id) -> [base names]; called(id) -> [what its files are called after]; real(id) -> id;
    find(names of the work, parts, agent, now) -> (id or None, sure)."""

    def __init__(self, book):
        self.book, self.leases, self.chapters = book, [], []
        self.wrote = {}     # {path: mtime} of every file as this Blender last read or wrote it
        self.joined = []    # [(id, id)]: a copy that became the model it was taken from; track.py brings its records along

    @property
    def now(self):
        return self.chapters[-1] if self.chapters else None

    # ---- facts
    def lease(self, at, label=None, asked=None, live=()):
        """live: numbers of the leases that are alive. Returns the number of this one."""
        n, about = len(self.leases), False
        if self.now and not self.now.empty and self.now.have:     # it came for what is here
            about = bool(label) and H.work_name(label) in {H.work_name(x) for x in self.holds().labels}
        self.leases.append(Obj(at=at, label=label, asked=asked and key(asked), about=about, company=bool(live), names=self.now and list(self.now.names)))
        for i in live:
            self.leases[i].company = True
        if self.now and self.now.lease is None:   # opened for it
            self.now.lease = n
            self._most_of_it(self.now)
        return n

    def _most_of_it(self, c):
        """A file with at least half of the model, asked for under the model's very name ("knight armor" is a part of the knight): that is the model (it was exported without its floor)."""
        L = self.label(c.lease)
        if c.piece and c.of >= .5 and L and not H.is_generic(L) and H.work_name(L) in map(H.work_name, self.book.names(c.piece)):
            c.mark, c.piece = c.piece, None

    def chapter(self, start, how, lease, **k):
        c = Obj(own=H.new_id(), start=start, how=how, lease=lease, by=[], names=[], made=[], gone=[], left=set(), anchor=set(), have={}, last=[], empty=None, empty_by=None, clean=True, files=[],
                parts={}, mark=None, forked=None, sealed=None, sure=None, guess=None, moved=False, since=None, changed_at=None, id=None, link=None, not_about=set(), kept=False, weak=False, inner=False, whole=False, was_at=None, first=None, piece=None, of=0, back=False, fresh=False, out=[])
        c.__dict__.update(k)
        self.chapters.append(c)
        return c

    def seen(self, now, objs, cut, lease, agent=None):
        """After a command that changed something, and before every save inside one. objs: {uid: name}. cut: where a new chapter
        would begin: the command, or the last save inside it, or the lease when this is the first thing it does."""
        c = self.now
        new = {u: n for u, n in objs.items() if not c or u not in c.anchor}
        if not objs:
            if c and c.have:
                if c.empty is None:   # whole: its file has all of it; was_at: how old what was cleared away is
                    c.empty, c.empty_by, c.whole, c.was_at = cut, lease, not c.moved, c.changed_at or c.was_at
                c.moved = c.fresh = True
                c.changed_at = now
            return self.who()
        if c and c.empty is not None and set(objs) & c.anchor:   # undone
            c.empty = None
        left = {u for u in c.anchor if u in objs} if c else set()
        if c is None or not c.anchor or c.empty is not None or new and len(left) * 2 <= len(c.anchor):
            clean = c is None or c.empty is not None or not set(c.have) & set(objs)
            if c is None or c.empty is not None and c.empty_by != lease:   # who only cleared it away did it for the model that was there
                start = cut
            elif c.empty is not None:
                start = c.empty
            else:                                                 # replaced at once, or bit by bit since the last save
                start = cut if clean or c.since is None else c.since
            old = c
            c = self.chapter(start, "built", lease, clean=clean, anchor=set(objs), left=left,
                             gone=[] if old is None else [n for u, n in old.have.items() if u not in objs] or old.names)
            if old is not None and not old.anchor and not old.files:   # nothing ever was there
                self.chapters.remove(old)
        c.have, c.names, c.changed_at = dict(objs), list(objs.values()), now
        c.moved = c.fresh = True     # since the last save; since the last file that has everything, also an export
        c.made = [n for u, n in objs.items() if u not in c.left]
        c.since = cut if c.since is None else c.since
        if lease is not None:
            c.by += [lease] if lease not in c.by else []
        c.sure, c.guess = self.recognize(c, agent, now)
        return self.who()

    def opened(self, now, path, mtime, mark, objs, cut, lease, user=False, inner=False, agent=None, piece=None):
        """load_post, boot. inner: one of the hub's own autosaves. An empty file says nothing about a model.
        piece: (the model that this was exported from, how much of it) when it is not all of it."""
        c = self.chapter(cut, "user" if user else "opened", None if user else lease, mark=self.book.real(mark) if mark and objs else None,
                         anchor=set(objs), have=dict(objs), names=list(objs.values()), inner=inner, first=None if inner else sorted(objs.values()), was_at=mtime if inner else None, piece=piece and self.book.real(piece[0]), of=piece[1] if piece else 0)
        self._most_of_it(c)
        c.known = {u: [n] for u, n in objs.items()}
        if not inner:
            self.wrote[key(path)] = mtime
            c.files = [Obj(path=key(path), full=path, at=now, kind="open", lease=lease, moved=True, mtime=mtime)]
        return self.who()

    def undone(self, now, mark, objs, cut, lease):
        """The scene suddenly carries the mark of an earlier chapter (Ctrl+Z over the border)."""
        self.chapter(cut, "opened", lease, mark=self.book.real(mark), anchor=set(objs), have=dict(objs), names=list(objs.values()))
        return self.who()

    def part(self, now, mid, mine):
        """A marked collection came in. mine: the label of the lease is its very name."""
        c = self.now
        c.parts[mid] = now
        if mine and len(c.parts) == 1 and not c.sealed and not c.mark:
            c.sure = mid
        return self.who()

    def saving(self, now, path, lease, export=False, agent=None, whole=False, every=False, left=None, had=(), theirs=(), helpers=(), aside=(), part=False, copy=False):
        """save_pre. Returns the id that goes into the file. Everything about models that change hands is here.
        whole: an export of the model, not of a part. every: nothing that is here is missing in it. left: {uid: name} of what an export leaves out.
        part: the file is called like the model, but most of it stays out. copy: and that takes the same space, so it may be the same once more."""
        c = self.now
        if c is None or c.empty is not None:                # an empty scene is saved: the file is remembered, no model yet
            c = self.chapter(now if c is None else c.empty, "built", lease, moved=True)
        me, k, L = self.leases[lease] if lease is not None else None, key(path), self.label(lease)
        f = Obj(path=k, full=path, at=now, kind="export" if export else "save", lease=lease, moved=c.fresh, mtime=None, whole=whole, every=every)
        if export:   # what the file that is replaced had, is still here, and does not go into the new one
            was = next((x for y in reversed(self.chapters) for x in reversed(y.files) if x.path == k), None)
            f.part = part
            f.rest = [n for u, n in (left or {}).items() if whole and (part or copy or was is None) and u not in theirs and u not in helpers and not is_floor(n)]   # the first time: all that stays out
            known = getattr(c, "known", None) or {}          # every name that it had in a file
            went = {n for u, n in c.have.items() if u not in (left or {})}   # built again: the old one is only put aside, hidden
            f.lost = [n for u, n in (left or {}).items() if (n in had or any(x in had and not (x in went and u in aside) for x in known.get(u, ())) or was and n in getattr(was, "lost", ())) and not is_floor(n)]
        owner = self.book.owner(k)
        if export and f.lost and (was and (was.kind == "open" or self.all_of_it(was)) or owner and owner == c.id):   # still the file of this model, only broken
            f.whole = whole = True
        if owner and owner != c.id and (not export or whole) and owner == self.taken_from(c.id):   # back into the file it was taken from: what was saved in between was a copy on the way
            own = [x.full for y in self.chapters if y.id == c.id for x in y.files if x.kind in ("save", "export")] + list(self.book.files(c.id))
            if is_base(stem(path)) and any(words(stem(x)) for x in own):   # the character, which has a file with a name, also brings its base up to date
                f.kind, f.as_ = "foreign", owner
                c.files.append(f)
                return owner
            self.join(c.id, owner)
        named = [x for x in c.files if x.kind == "save" and words(stem(x.full))]   # not steps on the way
        # this lease, and the rounds before it that did not save it under a name yet: not those that came for the file that was opened
        origin = [x for x in (c.id and self.book.title(c.id), *(file_name(x.full) for x in c.files if x.kind == "open")) if x]
        mine = {lease} | ({n for n in c.by if not (self.label(n) and any(H.related(self.label(n), x) for x in origin))} if c.how == "opened" and not named else set())
        rounds = self.rounds(c, lease)
        if min(c.by, default=lease) not in rounds:           # its reviews: they came for this too, on what was other work before
            mine |= rounds
        first = me and self.leases[min(mine)]
        if (c.sealed or c.mark or me and c.start < me.at) and not self.knows(c.id, path):   # it was a model before this lease or this save
            told = self.names(c.id, but=mine)
            frm = stem(c.files[0].full) if c.how == "opened" and c.files and c.lease == lease and not export and not named else ""
            if not told and frm and (is_base(frm) or not words(frm) & words(stem(path))) and not H.related(L, file_name(path)):   # a base made by this lease, opened again for the next one; not a stage of one model
                told = [file_name(f.full) for x in self.chapters if x.id == c.id for f in x.files if words(file_name(f.full))]
            begun = not export and c.how == "opened" and not named and any(map(is_base, origin)) and not words(stem(path)) and not set(H.work_name(L).split()) & TASK   # zombie, from the base, saved as wip.blend
            new = not export or whole and c.moved and c.how == "opened" and not named      # delivered by an export
            if elsewhere(L, told) and (H.related(L, file_name(path)) or new and self.one_more(c.id, path, mine) or begun or owner and owner != c.id and any(H.related(L, n) for n in self.book.names(owner))):
                if me.company:                               # others work on what is here: only the file is another model
                    f.kind, f.as_ = "foreign", owner or H.new_id()
                    c.files.append(f)
                    return f.as_
                own = [x.at for x in named if x.lease in mine]
                if own:                                      # it was saved to its own file before: from then on
                    c = self.chapter(own[-1], "fork", lease, anchor=c.anchor, have=c.have, names=c.names, by=[lease], changed_at=c.changed_at, forked=c.id, clean=False)
                elif c.how == "opened" and c.lease in mine and min(c.by, default=lease) >= min(mine):   # opened for it: all of it, with the steps on the way
                    c.forked, c.mark, c.sealed, c.files, c.how, c.kept = c.id, None, None, [], "fork", False
                elif c.start < first.at:                     # the work since this lease began goes along
                    names, c.names = c.names, first.names or c.names
                    c = self.chapter(first.at, "fork", lease, anchor=c.anchor, have=c.have, names=names, by=[lease], changed_at=c.changed_at, forked=c.id, clean=False)
                else:
                    c.forked, c.mark, c.sealed, c.files, c.how, c.kept = c.id, None, None, [], "fork", False
                c.sure, c.guess = self.recognize(c, agent, now, [L, file_name(path)])
        c.files.append(f)
        if not c.sealed and not c.mark and not c.forked:
            c.sure, c.guess = self.recognize(c, agent, now)
        self.who()
        if c.names:                                          # sealed: from now on this id is in a file
            c.sealed, c.last = c.id, list(c.names)
            for x in self.chapters:
                x.kept = True
        if not export or copy:
            c.out = []
        elif whole:   # what is new here since its last file and not in this one: the first time nothing is known, and a floor may stay out
            before = len(c.files) > 1 or c.how in ("opened", "fork")
            c.out = [n for u, n in (left or {}).items() if u not in theirs and u not in helpers and not is_floor(n) and (n in c.out or before and u not in c.anchor)]
        known = getattr(c, "known", None) or {}
        c.anchor, c.since, c.known = set(c.have), None, {u: [*(x for x in known.get(u, ()) if x != n), n] for u, n in c.have.items()}
        return c.id

    def saved(self, now, mtime):
        """save_post: it is on disk. Until here nobody may be led to it."""
        c = self.now
        f = c.files[-1]
        f.mtime = self.wrote[f.path] = mtime
        if f.kind == "save":
            c.moved = False
        if self.all_of_it(f) and not c.out and not getattr(f, "lost", None):
            c.fresh = False
        return f

    @staticmethod
    def all_of_it(f):
        """This file was written with the whole model: a save, or an export that is no piece."""
        return f.kind == "save" or f.kind == "export" and f.whole

    def taken_from(self, mid):
        """The model that this one began as a copy of."""
        return next((c.forked for c in self.chapters if c.id == mid and c.forked), None) or self.book.taken_from(mid)

    def join(self, was, to):
        for i, x in enumerate(self.chapters):
            if x.id == was:
                x.back = True
                x.id, x.forked, x.mark, x.sealed, x.sure = to, None, x.mark and to, x.sealed and to, to
                x.link = "same" if i and self.chapters[i - 1].id == to else "other"
        self.joined.append((was, to))

    # ---- help
    def label(self, n):
        return self.leases[n].label if n is not None else None

    def rounds(self, c, lease):
        """This lease and those right before it that had its name: Knight armor, Knight armor r2."""
        out, L = {lease}, words(self.label(lease) or "")
        for n in reversed(c.by):
            if n != lease:
                if not L or words(self.label(n) or "") != L:
                    break
                out.add(n)
        return out

    def names(self, mid, but=()):
        """What a model is called: title and labels of its earlier sessions, labels and files of its chapters here (without what the leases `but` said)."""
        out = list(self.book.names(mid))
        for c in self.chapters:
            if c.id == mid:
                out += [self.label(n) for n in dict.fromkeys(([c.lease] if c.lease is not None else []) + c.by) if n not in but and self.told(n, c)]
                out += [file_name(f.full) for f in c.files if f.kind in ("save", "open") and f.lease not in but]
        return [x for x in out if x]

    def told(self, n, c):
        """Does the label of this lease speak of this chapter? Not when it is the name of what the lease worked on before, or of the model that this is only a piece of."""
        L = self.label(n)
        return bool(L) and n not in c.not_about and not (c.piece and any(H.related(L, x) for x in self.book.names(c.piece)) and not any(H.related(L, file_name(f.full)) for f in c.files))

    def knows(self, mid, path):
        """A file of the model itself."""
        k = key(path)
        return self.book.owner(k) == mid or bool(words(stem(path))) and os.path.basename(k) in {x.lower() for x in self.book.files(mid)} and self.book.owner(k) is None \
            or any(f.path == k and f.kind == "save" for c in self.chapters if c.id == mid for f in c.files)

    def recognize(self, c, agent, now, names=None):
        names = names or [self.label(n) for n in c.by[-1:] or [c.lease]] + [file_name(f.full) for f in c.files if f.kind != "open"]
        mid, sure = self.book.find([n for n in names if n and not H.is_generic(n)], c.names, agent, now)
        if mid == c.piece:                                    # it has the parts of that one, but not all of them
            mid = None
        return (c.sure or (mid if sure else None)), (None if sure else mid)    # surely recognized once: stays

    # ---- the link between two chapters
    def line(self, i):
        """The chapters before i that were one work as far as is known, oldest first."""
        j = i - 1
        while j > 0 and self.chapters[j].link != "other":
            j -= 1
        return self.chapters[max(j, 0):i]

    def link_of(self, line, b):
        """same | other | unsure: is chapter b the work of the chapters before it, built again? Only from what happened here."""
        a, b.weak = line[-1], False
        L, me = self.label(b.by[-1] if b.by else b.lease), self.leases[b.by[-1] if b.by else b.lease] if (b.by or b.lease is not None) else None
        if b.how == "user":
            return "same" if b.mark and b.mark == a.id else "other"
        if b.how == "fork":
            return "other"
        if b.mark:
            return "same" if b.mark == a.id else "other"
        told = [self.label(n) for c in line for n in c.by if self.told(n, c) and n != (b.by[-1] if b.by else b.lease)] + self.book.names(a.id)
        told += [file_name(f.full) for c in line for f in c.files if f.kind != "foreign" and (f.lease is None or f.lease != (b.by[-1] if b.by else b.lease))]
        olds = [f for c in line for f in c.files if f.kind != "foreign"]
        news = [f for f in b.files if f.kind != "foreign"]
        kept = next((c for c in reversed(line) if c.sealed), a)   # what was saved last
        again = same_parts(b.made or b.names, b.gone or a.names) and (kept is a or same_parts(a.names, kept.last)) or same_parts(b.names, kept.last)
        # 1. the same file
        if {f.path for f in news} & {f.path for f in olds if f.kind != "export"}:
            return "same"
        if news:
            new, old = file_name(news[-1].full), names_beside(news[-1].full, [f.full for f in olds])
            # 2. label and file agree on a name that is not this work's
            if elsewhere(L, told) and H.related(L, new):
                return "other"
            if olds and words(new) and any(words(o) for o in old):
                old = [o for o in old if words(o)]
                # 3. files of one work, or steps towards the one the label names
                if any(same_file_name(new, o) for o in old) or H.related(L or "", new) and not any(H.related(L, o) for o in old) and not any(self.leases.index(me) in c.not_about for c in line):
                    return "same"
                if again and news[-1].kind == "export" and any(f.kind != "export" for f in olds):
                    return "same"   # a piece of it, exported before the whole is saved
                return "other"   # 4. another name: another model, also with the same parts (every character has a Head and an UpperTorso)
        # 5. only the label and the parts tell
        old = [file_name(f.full) for f in olds]
        if again:   # handed out for the file of the one before only when somebody means that one: a guard and a baker have the same parts
            asked = me and me.asked in {f.path for f in olds}
            told_so = any(H.related(L or "", o) for o in old)
            return "same" if asked or told_so or not any(words(o) for o in old) or all(f.kind == "export" for f in olds) else "unsure"
        if elsewhere(L, told):
            about = me and (me.asked in {f.path for f in olds} or any(f.kind == "open" and self.leases.index(me) == f.lease for f in olds))
            return "other" if b.clean and not about else "unsure"
        if not olds:
            return "same" if L and not H.is_generic(L) else "unsure"
        named = any(names_it(L or "", o) for o in old)
        b.weak = named and any(c.last or c.how == "opened" for c in line)   # only the label vouches: enough for the time, not for the file alone
        return "same" if named else "unsure"

    # ---- question 1: whose time is it?
    def who(self):
        """Every chapter -> its model. Evaluated again after every fact; a chapter that was saved keeps its id."""
        for i, b in enumerate(self.chapters):
            a = self.chapters[i - 1] if i else None
            if b.kept:                                            # decided for good: something was saved since
                continue
            b.link = self.link_of(self.line(i), b) if a is not None else None
            b.id = b.sealed or self.decide(i, a, b)
            if a is not None and b.id != a.id:
                b.link = "other"
        was = None                                                # the link that b had before it was moved in this pass
        for i in range(len(self.chapters) - 1, 0, -1):            # tries that were never saved belong to what was saved or opened next ...
            a, b = self.chapters[i - 1], self.chapters[i]
            if a.kept:
                break
            if a.sealed or a.files or a.how != "built" or b.how == "user":
                was = None
                continue
            line = self.line(i - 1) if i > 1 and a.link != "other" else []
            saved = next((c for c in reversed(line) if c.sealed), None)
            again = saved and same_parts(a.names, saved.last) and not same_parts(a.names, b.names)   # ... unless they were the last thing once more
            if b.mark:                                            # begun by hand under its name, or with its parts
                mine = same_parts(a.names, b.names) or a.id == a.own and any(H.related(self.label(a.by[-1]) or "", n) for n in self.book.names(b.id))
            else:
                mine = not again if b.files or was in ("same", "unsure") else False
            if not mine:
                was = None
                continue
            was, a.id, a.link, b.link, b.weak = a.link, b.id, a.link and "other", "same", False
        for i, b in enumerate(self.chapters):                     # a label that names what the lease did before says nothing here
            a = self.chapters[i - 1] if i else None
            if b.kept or a is None:
                continue
            own = [file_name(f.full) for f in b.files] + self.book.names(b.id)
            b.not_about = {n for n in {*b.by, b.lease} - {None} if (n in a.not_about or (self.leases[n].at < b.start or self.leases[n].about or self.leases[n].asked in {f.path for f in a.files}) and b.link == "other" and any(H.related(self.label(n) or "", x) for x in [self.title(a.id, i + 1) or "", *(file_name(f.full) for f in a.files)]))
                           and not any(H.related(self.label(n) or "", x) for x in own if x)}
        return self.now and self.now.id

    def decide(self, i, a, b):
        if b.mark:                                                # its file says so ...
            f = next((f for f in b.files if f.kind == "open"), None)
            L = self.label(b.lease)
            if f and L and not b.back and not self.knows(b.mark, f.full) and elsewhere(L, self.book.names(b.mark)) and H.related(L, file_name(f.full)):
                b.forked = b.mark                                 # ... but label and file name agree that this copy is something else
                return self.book.owner(f.path) or b.sure or b.own
            return b.mark
        for f in reversed(b.files):                               # a file has one model
            owner = f.kind != "foreign" and f.kind != "export" and self.book.owner(f.path)
            if owner and not b.forked and self.connected(owner, f, b):
                return owner
        for p in reversed(self.chapters[:i]):                     # made again after something else
            if not b.forked and p is not a and p.id and not b.files and same_parts(b.made, p.names):
                return p.id
        guess = b.guess if not any(p.id == b.guess for p in self.chapters[:i]) else None   # what happened here says more than a guess
        near = a.id if a and b.link in ("same", "unsure") else None
        for m in (near, b.sure, guess) if b.link == "same" else (b.sure, near, guess):
            if m and not self.renamed(b, m):
                return m
        return b.own

    def one_more(self, mid, path, mine=()):
        """No file of the model is called like this one, whose own name says something (backup.blend does not): made from a base, for a set."""
        here = os.path.basename(os.path.dirname(path))        # called after the folder that both are in
        new, old = stem(path), [*(x for x in self.book.called(mid) if x != here), *names_beside(path, [f.full for c in self.chapters if c.id == mid for f in c.files if f.kind != "export" or f.lease not in mine])]
        old = [o for o in old if words(o)]
        of_base = lambda o: is_base(o) and not is_base(new) and words(new) - BASE > words(o) - BASE     # npc_base -> npc_guard
        return bool(words(new) and old) and not any(same_file_name(new, o) and not of_base(o) for o in old)

    def renamed(self, b, mid):
        """Found again by a label and by its parts, but its file has another name, and the label does not speak for that name: one more of a set."""
        L, new = self.label(b.by[-1] if b.by else b.lease) or "", [file_name(f.full) for f in b.files if f.kind not in ("foreign", "export") and words(file_name(f.full))]
        old = [n for n in [*self.book.called(mid), *(file_name(f.full) for c in self.chapters if c.id == mid and c is not b for f in c.files)] if words(n)]
        here = {os.path.basename(os.path.dirname(f.full)) for f in b.files}
        old = [n for n in old if n not in here]               # called after the folder that both are in
        return bool(new and old) and mid not in b.parts and not any(same_file_name(n, o) for n in new for o in old) and not any(H.related(L, n) for n in new)

    def connected(self, owner, f, b):
        """The same path is the same model, unless it is a place where everything is saved (out/model.blend)."""
        L, told = self.label(f.lease), self.book.names(owner)
        return bool(file_name(f.full)) or not elsewhere(L, told) or same_parts(b.names, self.book.parts(owner)) \
            or f.kind == "open" or self.leases[f.lease].asked == f.path

    def title(self, mid, upto=None):
        """The first one stays. A label that several models of this Blender share, and that is not its file's name, is the name of a set."""
        old = self.book.title(mid)
        if old:
            return old
        mine = [c for c in self.chapters[:upto] if c.id == mid]
        named = lambda cs, *kinds: [file_name(f.full) for c in cs for f in c.files if f.kind in kinds and file_name(f.full)]
        files = named(mine, "save", "open") or named(mine, "export")
        others = named([c for c in self.chapters[:upto] if c.id != mid], "save", "open", "export")
        for c in mine:
            for n in c.by:
                L = self.label(n)
                if H.is_generic(L) or not self.told(n, c) or c.how == "user":
                    continue
                shared = any(o.id != mid and any(H.work_name(self.label(m) or "") == H.work_name(L) for m in {*o.by, o.lease} - {None}) for o in self.chapters[:upto])
                if shared and files and (not any(H.related(L, f) for f in files) or any(H.related(L, f) for f in others)):
                    continue
                return H.title_of(L)
        return H.title_of(files[-1].replace("_", " ")).capitalize() if files else None

    # ---- question 2: what leads to the scene that is here now?
    def holds(self):
        """{files, labels} that hub_acquire may answer with this Blender, and the file that done=true compares with."""
        out, i = Obj(files={}, maybe={}, vouched={}, wrote={}, named={}, began=None, exported={}, labels=[], emptied=[], whole=None, changed=[0, False], base=None, last_file=None, not_in=None, free=True), len(self.chapters) - 1
        if i < 0:
            return out
        line = [self.chapters[i]]
        while i > 0 and self.chapters[i].link == "same":
            i -= 1
            line.insert(0, self.chapters[i])
        b = next((c for c in line if c.files and c.files[0].kind == "open" and c.first is not None), None)
        out.named = {f.full: self.label(f.lease) for c in line for f in c.files if self.all_of_it(f) and f.lease is not None and f.path in self.wrote}   # by which lease
        out.began = [b.files[0].path, b.files[0].mtime or 0] if b and b is line[0] else None
        out.wrote = {f.full: self.wrote[f.path] for c in line for f in c.files if f.kind in ("save", "open", "export") and f.path in self.wrote}
        out.exported = {f.path: [f.mtime, f.every] for c in line for f in c.files if f.kind == "export" and f.mtime is not None}
        if b and b is line[0] and not any(self.all_of_it(f) for c in line for f in c.files):
            # a copy taken from a file, nothing of it saved yet: when that was written, 2 = it has other parts now (worker.py looks closer), and when it was opened
            out.base = [b.files[0].path, b.files[0].mtime, 2 * (sorted(self.now.names) != b.first), b.files[0].at]
        if self.now.empty is not None:                            # emptied: it holds nothing of them, but this is where they were
            out.emptied = list(dict.fromkeys(self.label(n) for c in line for n in (*c.by, c.empty_by) if n is not None and self.told(n, c)))
            line = []
        for c in line:
            if c.weak:                                            # "golem r2" with none of the parts of golem.blend: said, not handed out
                out.maybe.update(out.files)
                out.vouched, out.files = {**out.vouched, **out.files}, {}
            for f in c.files:
                if (f.kind == "open" or self.all_of_it(f)) and f.mtime is not None:
                    if f.kind == "open" and not c.mark and not file_name(f.full) and c.moved:   # template.blend: what was built in it is not it
                        out.maybe[f.path] = f.mtime
                        continue
                    if f.kind == "open" or f.moved:   # what was saved under another name before is on disk as it was
                        out.files, out.vouched = {}, {}
                    out.files[f.path] = f.mtime
            for n in dict.fromkeys(([c.lease] if (c.inner or c.files and c.files[0].kind == "open") and c.lease is not None else []) + c.by):
                if self.told(n, c):
                    out.labels = [x for x in out.labels if x != self.label(n)] + [self.label(n)]
        c, i = self.now, len(self.chapters) - 1
        while i >= 0 and not out.last_file:                       # the file the agent has in mind: here an unsure link counts
            out.last_file = next((f for f in reversed(self.chapters[i].files) if f.kind in ("save", "open") and f.mtime is not None), None)
            if self.chapters[i].link == "other":
                break
            i -= 1
        if out.last_file and c.have and c.empty is None and out.last_file.path not in out.files:   # an unsure link: said, not handed out
            out.maybe[out.last_file.path] = out.last_file.mtime
        out.free = not c.have or c.empty is not None
        at, on_disk = c.changed_at if c.empty is None and c.changed_at else c.was_at, [f for f in c.files if f.kind in ("save", "open") and f.mtime is not None]
        out.changed = [max([at or 0, *(f.mtime for f in c.files if f.mtime is not None and (f.kind == "open" or self.all_of_it(f)))]), bool(at) and (c.empty is not None or c.changed_at is not None), at or 0]   # how new the work is, whether somebody did it here, and when
        if c.empty is not None and c.whole and on_disk:
            out.whole = on_disk[-1].full                          # nothing was lost with the scene
        else:
            whole = next((f for f in reversed(c.files) if self.all_of_it(f) and f.mtime is not None), None)
            f = out.last_file or whole                            # delivered only by exports
            without = lambda f, names: os.path.basename(f.full) + " (exported without " + re.sub(r"[/\\]", "_", ", ".join(names[:3])) + (", ..." if len(names) > 3 else "") + ")"
            if f and c.moved and (c.fresh or not whole or whole.path != f.path):   # exported there since: it has them
                out.not_in = os.path.basename(f.full)
                here = [n for n in c.out if n in c.names]
                if here and whole and whole.path == f.path:
                    out.not_in = without(f, here)
            newest = {f.path: f for x in self.chapters if x.id == c.id for f in x.files if f.mtime is not None}
            last = max((f.mtime for f in newest.values()), default=0)
            for f in newest.values():                             # an export took parts out of a file that had them, or the newest file has only little of the model
                here = [n for n in getattr(f, "lost", None) or getattr(f, "part", False) and f.mtime == last and f.rest or () if n in c.names]
                if here:
                    out.not_in = without(f, here)
        return out

    # ---- across a restart (keys.json)
    def dump(self):
        """The chapter that is here, and the one before it: all that the next process needs. JSON."""
        i = next((i for i in range(len(self.chapters) - 2, -1, -1) if self.chapters[i].sealed), 0)
        cs = self.chapters[i:][-8:]
        used = sorted({n for c in cs for n in (*c.by, c.lease, c.empty_by, *(f.lease for f in c.files)) if n is not None})
        at = {n: i for i, n in enumerate(used)}
        def flat(c):
            d = {k: v for k, v in c.__dict__.items() if k not in ("have", "anchor", "left", "known")}
            d["known"] = {c.have[u]: v for u, v in (getattr(c, "known", None) or {}).items() if u in c.have and v != [c.have[u]]}
            return dict(d, by=[at[n] for n in c.by], lease=at.get(c.lease), empty_by=at.get(c.empty_by), not_about=[at[n] for n in c.not_about if n in at], files=[dict(f.__dict__, lease=at.get(f.lease)) for f in c.files])
        return {"leases": [dict(self.leases[n].__dict__, company=False) for n in used], "chapters": [flat(c) for c in cs], "wrote": dict(list(self.wrote.items())[-40:])}

    def load(self, data, objs, saved_at):
        """Booted from an autosave made at `saved_at`: what happened after it did not happen, unless a file has it."""
        self.leases, self.wrote = [Obj(**d) for d in data["leases"]], dict(data.get("wrote") or {})
        for d in data["chapters"]:
            if d["start"] < saved_at:
                self.chapters.append(Obj(**dict(d, files=[Obj(**f) for f in d["files"]], not_about=set(d["not_about"]), have={}, anchor=set(), left=set())))
        c = self.now
        if c is None:
            return
        for x in self.chapters:                                   # a file with more than this scene leads to itself, not here
            x.files = [f for f in x.files if f.mtime is None or f.mtime <= saved_at or (c.changed_at or 0) <= saved_at]
        c.have, c.anchor, c.names = dict(objs), set(objs), list(objs.values()) or c.names
        known = getattr(c, "known", None) or {}
        c.known = {u: known.get(n, [n]) for u, n in objs.items()}
        c.changed_at = c.changed_at and min(c.changed_at, saved_at)
        self.who()


def key(path):
    return path_key(os.path.abspath(path))
