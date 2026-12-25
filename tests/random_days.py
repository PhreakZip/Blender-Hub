"""Random days of work against a reference that knows the truth. python -B random_days.py [seeds] [first seed] [crash] [noise|reopen|unsaved|open ...]

The plain run leaves out four things, each because the facts are ambiguous or the check would be. Name one to put it back:
  noise    two studio objects (floor and Camera_rig) may come with a prop, not only the floor
  reopen   an agent opens its file again WITHOUT saving first
  unsaved  a lease under one prop's name may end with ANOTHER prop unsaved
  open     time is compared also while some chapter is still unsaved
  rig      the parts of every prop have the same names, like those of characters
  handout  the other way round: compare ONLY what is handed out, so that an error of time does not end the day before it
After a crash only the hand-out is compared, never the time."""
import collections, random, sys
HARD = {a for a in sys.argv[1:] if a in ("noise", "reopen", "unsaved", "open", "handout", "rig")}
from world import World, DAY, H, I  # noqa: F401
from which_model import P
NAMES = "Anchor Barrel Cabin Dragon Engine Forge Goblin Harp Island Jetty Kettle Ladder".split()

def run(seed, steps=14, trace=False, crash=False):
    R, w, log, bad = random.Random(seed), World(), [], []
    if "rig" in HARD: w.shown = lambda name: name.split("_", 1)[-1]
    parts = {n: [f"{n.lower()}_{x}" for x in ("top", "mid", "low", "eye")[:R.randint(1, 4)]] for n in NAMES}
    file = {n: P(n.lower() + (".blend" if R.random() < .7 else "/model.blend")) for n in NAMES}
    saved, spans, crashed = set(), {n: [] for n in NAMES}, False
    def say(*a): log.append(a)
    def of(objs):
        m = {n for n in NAMES for o in objs if o.startswith(n.lower() + "_")}
        return m
    for _ in range(steps):
        n = R.choice(NAMES)
        how = R.choice(["name", "set", "file", "task"]) if n in saved else R.choice(["name", "set"])
        label = {"name": n + R.choice(["", " r2", " (review 3)"]), "set": R.choice(["Props for the harbour", "Village pieces"]), "file": n + " r4", "task": R.choice(["Fix the colours", "Better proportions"])}[how]
        blend = file[n] if how in ("file", "task") else None
        b, s = w.acq(label, blend)
        there = of(b.objs.values())
        say("acq", label, blend and "by file", b.name, sorted(there))
        if blend and there != {n}: bad.append(("WRONG SCENE by file", n, there))
        if how == "name" and there and there != {n}: bad.append(("WRONG SCENE by label", n, there))
        cur, t = (next(iter(there)) if there else None), w.t
        def do(m, minutes, *st):
            nonlocal t, cur
            s.ex(minutes, *st); spans[m].append((t, w.t)); t = w.t; cur = m
        def build(m, save):
            studio = b.objs and R.random() < .3
            gone = [("rm", [o for o in b.objs.values() if not o.startswith("floor")])] if studio else [("clear",)]
            extra = [] if any(o.startswith("floor") for o in b.objs.values()) and studio else ["floor", "Camera_rig"][:R.choice([0, 0, 3] if "noise" in HARD else [0, 0, 1])]
            more = [f"{m.lower()}_new{R.randint(0, 99)}" for _ in range(R.choice([0, 0, 1]))]
            do(m, R.randint(1, 4), *gone, ("build", parts[m] + more + extra), *([("save", file[m])] if save else []))
            if save: saved.add(m)
            say("build", m, "saved" if save else "", "studio" if studio else "")
        def save():
            nonlocal t
            if R.random() < .5: s.hub_save(file[cur], 0)
            else: s.ex(0, ("save", file[cur]))
            spans[cur].append((t, w.t)); t = w.t; saved.add(cur); say("save", cur)
        if cur is None: build(n, R.random() < .4)
        for _ in range(R.randint(1, 6)):
            if R.random() < .4: b.auto = (w.t, list(b.objs.values())); w.t += 1e-3
            a = R.random()
            if a < .35: do(cur, R.randint(1, 5), ("move",)); say("move", cur)
            elif a < .5: build(cur, R.random() < .5)
            elif a < .65: save()
            elif a < .9:                                            # the next prop: what is here was saved
                save(); m = R.choice([x for x in NAMES if x != cur])
                if m in saved and R.random() < .4: do(m, 2, ("open", file[m]), ("move",)); say("open", m)
                else: build(m, R.random() < .5)
            elif cur in saved: "reopen" not in HARD and (len(parts[cur]) < 2 or cur != n) and save(); do(cur, 1, ("open", file[cur])); say("reopen", cur)
        if R.random() < .75 or cur not in saved or "unsaved" not in HARD and (how in ("name", "file") or "rig" in HARD) and cur != n: save()        # unsaved under the name of another prop: nobody can tell
        s.rel(R.random() < .3); say("rel", b.alive)
        # what every file leads to now
        for m in saved:
            how2, objs = w.ask("", file[m])
            if of(objs) != {m}: bad.append(("FILE LEADS TO", m, how2, of(objs)))
        if crash and b.alive and b.auto and R.random() < .3: b.restart(crash=True); crashed = True; say("CRASH", b.name, b.objs.values())
        elif b.alive and R.random() < .2: b.restart(); say("restart", b.name)
        if R.random() < .3: w.t += R.choice([60, 2 * DAY])
        open_ = any(c.link == "unsure" and not c.sealed for x in w.boxes for c in x.log.chapters) or any(x.log.now and not x.log.now.sealed for x in w.boxes)
        if (not open_ or "open" in HARD) and not crashed and "handout" not in HARD:
            got = {}
            who = {w.owner(file[m]): m for m in saved}       # by its file: the only prop of a set keeps the name of the set
            for i, e in w.book().items(): got.setdefault(who.get(i) or e["title"], []).append(e["s"])
            for m in NAMES:
                want = H.length(spans[m])
                g = got.pop(m, [])
                if spans[m] and (len(g) != 1 or abs(g[0] - want) > .2): bad.append(("TIME", m, "want", round(want, 1), "got", g))
            if got: bad.append(("EXTRA", got))
        if bad: break
    if bad and trace:
        print("seed", seed, *bad, sep="\n   "); [print("      ", *x) for x in log[-24:]]
    return bad

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    crash, first = "crash" in sys.argv, int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
    fails = {s: b[0][0] for s in range(first, first + n) for b in [run(s, crash=crash)] if b}
    print(n, "seeds from", first, sorted(HARD), "crash" * crash, "->", len(fails), "wrong", dict(collections.Counter(fails.values())), list(fails)[:8])
    if fails and "-v" in sys.argv: run(next(iter(fails)), trace=True, crash=crash)
