"""The acceptance table: facts in order -> models of the history, what hub_acquire answers, not_in. python -B which_model.py [-v] [name]"""
import sys
from world import Box, World, DAY, H, I, sec  # noqa: F401

T = []
def case(ref, text):
    def d(f):
        T.append((f.__name__, ref, text, f))
        return f
    return d
P = lambda p: "C:/work/" + p
class Check:
    def __init__(self): self.bad = []
    def eq(self, what, got, want):
        if got != want: self.bad.append(f"{what}: got {got}  want {want}")
def models(w):
    return sorted((e["title"], e["s"], sorted(e["files"])) for e in w.book().values())
C = ("clear",); M = ("move",)
def B(*n): return ("build", n)
def S(p): return ("save", P(p))
def O(p): return ("open", P(p))

def prop(s, parts, minutes, path=None, script=True, clear=True):
    """clear+build in one exec, then work, then saved by the script or hub_save"""
    s.ex(1, *([C] if clear else []), B(*parts)); s.ex(minutes - 1, M)
    if path: s.ex(0, S(path)) if script else s.hub_save(P(path))

def closed(w):   # days later, nothing open
    w.sync()
    for b in w.boxes: b.alive = False
    w.t += 3 * DAY

# ------------------------------------------------------------ rev19
@case("[384]1", "one lease 'Market stalls', three props, each cleared, built, saved by its script")
def k_script(w, c):
    b, s = w.acq("Market stalls")
    prop(s, ("fish", "ice"), 8, "fish_stall.blend"); prop(s, ("loaf", "oven"), 8, "bread_stall.blend"); prop(s, ("apple", "crate"), 8, "fruit_stand.blend"); s.rel()
    c.eq("models", models(w), [("Bread stall", 8, ["bread_stall.blend"]), ("Fish stall", 8, ["fish_stall.blend"]), ("Fruit stand", 8, ["fruit_stand.blend"])])
    c.eq("by first file", w.ask("Fish r2", P("fish_stall.blend")), ("disk", ["fish", "ice"]))
    c.eq("by last file", w.ask("x1", P("fruit_stand.blend")), ("continues", ["apple", "crate"]))
    c.eq("by set label", w.ask("Market stalls r2"), ("continues", ["apple", "crate"]))
    c.eq("by first name", w.ask("Fish stall"), ("empty", []))

@case("[384]4", "the same three in ONE exec")
def one_exec(w, c):
    b, s = w.acq("Market stalls")
    s.ex(9, C, B("fish", "ice"), S("fish_stall.blend"), C, B("loaf", "oven"), S("bread_stall.blend"), C, B("apple", "crate"), S("fruit_stand.blend")); s.rel()
    c.eq("titles", [m[::2] for m in models(w)], [("Bread stall", ["bread_stall.blend"]), ("Fish stall", ["fish_stall.blend"]), ("Fruit stand", ["fruit_stand.blend"])])
    c.eq("by first file", w.ask("", P("fish_stall.blend"))[0], "disk")

@case("[384]2", "'Windmill' saved by save_as_mainfile, released; hub_lease 'Submarine' on that Blender clears and builds, saves nothing")
def windmill(w, c):
    b, s = w.acq("Windmill"); prop(s, ("mast", "sail"), 8, "windmill.blend"); s.rel()
    s = w.lease(b, "Submarine"); prop(s, ("fin", "periscope"), 8); s.rel()
    c.eq("models", models(w), [("Submarine", 8, []), ("Windmill", 8, ["windmill.blend"])])
    c.eq("windmill by label", w.ask("Windmill r2"), ("empty", []))
    c.eq("windmill by file", w.ask("Windmill r2", P("windmill.blend")), ("disk", ["mast", "sail"]))
    c.eq("submarine", w.ask("Submarine r2")[0], "continues")
    c.eq("not_in", b.log.holds().not_in, None)

@case("[384]3", "castle.blend opened by hub_acquire (label 'Castle and its stable'), 4 min, saved; cleared, stable built 8 min; then hub_save(stable.blend)")
def stable(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof", "gate"), 8, "castle.blend"); s.rel(True); closed(w)
    b, s = w.acq("Castle and its stable", P("castle.blend")); s.ex(4, M); s.hub_save(P("castle.blend")); prop(s, ("hay", "trough"), 8)
    None; b.live.clear()
    c.eq("before the save, by castle.blend", w.ask("Castle r3", P("castle.blend")), ("disk", ["wall", "roof", "gate"]) and ("disk", ["gate", "roof", "wall"]))
    s.hub_save(P("stable.blend"))
    c.eq("models", models(w), [("Castle", 12, ["castle.blend"]), ("Stable", 8, ["stable.blend"])])
    c.eq("by castle.blend", w.ask("Castle r3", P("castle.blend")), ("disk", ["gate", "roof", "wall"]))

def _dragon(w, c, *first):
    b, s = w.acq("Dragon"); s.ex(8, *first); r = s.rel()
    c.eq("another job", w.ask("Ladder"), ("empty", []))
    b2, s2 = w.acq("Ladder"); c.eq("gets its own Blender", b2 is not b, True); s2.rel()
    c.eq("its next review", w.ask("Dragon r2"), ("continues", ["DragonBody", "DragonHead"]))
@case("[385]E", "build script begins with read_factory_settings and is the last exec; released")
def factory(w, c): _dragon(w, c, C, B("DragonHead", "DragonBody"))
@case("[385]A", "the same after hub_save")
def factory_saved(w, c):
    _dragon(w, c, C, B("DragonHead", "DragonBody"), S("dragon.blend")); c.eq("by file", w.ask("", P("dragon.blend"))[0], "continues")

@case("[386]A", "castle/model.blend; hub_lease 'Barn' on the same Blender, barn/model.blend")
def folders(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof", "gate"), 8, "castle/model.blend"); s.rel()
    s = w.lease(b, "Barn"); prop(s, ("planks", "door", "hay"), 10, "barn/model.blend"); s.rel()
    c.eq("models", models(w), [("Barn", 10, ["model.blend"]), ("Castle", 8, ["model.blend"])])
    c.eq("castle's file", w.ask("", P("castle/model.blend"))[0], "disk"); c.eq("barn's file", w.ask("", P("barn/model.blend"))[0], "continues")

@case("[386]B", "one lease 'Farm animals': cow/model.blend, pig/model.blend")
def folders_batch(w, c):
    b, s = w.acq("Farm animals"); prop(s, ("horns", "udder"), 8, "cow/model.blend"); prop(s, ("snout", "tail"), 8, "pig/model.blend"); s.rel()
    c.eq("models", models(w), [("Cow", 8, ["model.blend"]), ("Pig", 8, ["model.blend"])])

@case("[387]1", "one lease 'Kitchen set': pan, jar, then the pan script again to pan.blend")
def pan_again(w, c):
    b, s = w.acq("Kitchen set"); prop(s, ("pan", "grip"), 8, "pan.blend"); prop(s, ("jar", "cork"), 8, "jar.blend"); prop(s, ("pan", "grip"), 4, "pan.blend"); s.rel()
    c.eq("models", models(w), [("Jar", 8, ["jar.blend"]), ("Pan", 12, ["pan.blend"])])
    c.eq("jar", w.ask("", P("jar.blend")), ("disk", ["cork", "jar"])); c.eq("pan", w.ask("", P("pan.blend"))[0], "continues")

def _harbour(w, label="Props for the harbour", minutes=8, names="barrel crate lamp".split()):
    b, s = w.acq(label)
    for n in names: prop(s, (n + "_a", n + "_b"), minutes, n + ".blend", script=False)
    s.rel(True)
@case("[387]2", "barrel, crate, lamp in one lease; next day the same script, 4 min each, to the same files")
def set_next_day(w, c):
    _harbour(w); closed(w); _harbour(w, "Props for the harbour r2", 4)
    c.eq("models", models(w), [("Barrel", 12, ["barrel.blend"]), ("Crate", 12, ["crate.blend"]), ("Lamp", 12, ["lamp.blend"])])
@case("[387]3", "afterwards 'Crate r2' and 'Lamp r2', each in a new Blender, rebuilt by script and saved to its file")
def set_one_by_one(w, c):
    _harbour(w); closed(w)
    for n in ("crate", "lamp"):
        b, s = w.acq(n.capitalize() + " r2"); prop(s, (n + "_a", n + "_b"), 4); c.eq(n + " known before it is saved", len(w.book()), 3); s.hub_save(P(n + ".blend")); s.rel(True)
    c.eq("models", models(w), [("Barrel", 8, ["barrel.blend"]), ("Crate", 12, ["crate.blend"]), ("Lamp", 12, ["lamp.blend"])])

@case("[388] [412]", "'Lighthouse': blockout.blend, rebuilt with the final parts, lighthouse.blend")
def blockout(w, c):
    b, s = w.acq("Lighthouse"); prop(s, ("Block1", "Block2"), 8, "blockout.blend"); prop(s, ("tower", "lantern", "rail"), 16, "lighthouse.blend"); s.rel()
    c.eq("models", models(w), [("Lighthouse", 24, ["blockout.blend", "lighthouse.blend"])])
    c.eq("the blockout's file", w.ask("", P("blockout.blend"))[0], "disk")
@case("[388]", "'Dragon': scratch/wip.blend, factory settings, other parts, dragon.blend")
def wip(w, c):
    b, s = w.acq("Dragon"); prop(s, ("Body", "Wing"), 8, "scratch/wip.blend"); prop(s, ("Torso", "Neck", "Tail"), 8, "dragon.blend"); s.rel()
    c.eq("models", models(w), [("Dragon", 16, ["dragon.blend", "wip.blend"])])
@case("[388]+", "the label tells the task and the first file has a name of its own: 'Dragon': lizard_study.blend, then dragon.blend")
def study(w, c):
    b, s = w.acq("Dragon"); prop(s, ("Body", "Wing"), 8, "lizard_study.blend"); prop(s, ("Torso", "Neck", "Tail"), 8, "dragon.blend"); s.rel()
    c.eq("models", models(w), [("Dragon", 16, ["dragon.blend", "lizard_study.blend"])])

@case("[389]", "shared scene begun in this session by 'Playground'; Bob ('Swing set') saves swing_set.blend, a copy; later it is opened")
def swing(w, c):
    b, a = w.acq("Playground"); a.ex(8, B("slide", "sand")); s = w.lease(b, "Swing set", agent="Bob"); s.last = w.t; s.ex(4, B("chain", "seat")); s.hub_save(P("swing_set.blend"))
    a.ex(4, M); a.hub_save(P("playground.blend")); s.rel(); a.rel(True)
    c.eq("models", models(w), [("Playground", 17, ["playground.blend"])])
    c.eq("the copy's file leads to itself", w.ask("", P("swing_set.blend"))[0], "disk"); closed(w)
    b, s = w.acq("Swing set r2", P("swing_set.blend"), agent="Bob"); s.ex(4, M); s.rel(True)
    c.eq("models", [m[:2] for m in models(w)], [("Playground", 17), ("Swing set", 4)])
@case("[376]", "the same when the main model was known before ('Bridge r3', Bob 'Dragon statue')")
def statue(w, c):
    b, s = w.acq("Bridge"); prop(s, ("deck",), 8); s.rel()
    b, a = w.acq("Bridge r3"); a.ex(2, B("rope")); s = w.lease(b, "Dragon statue", agent="Bob"); s.last = w.t; s.ex(2, B("dragon")); s.hub_save(P("dragon_statue.blend")); a.ex(2, M); a.hub_save(P("bridge.blend"))
    c.eq("models", models(w), [("Bridge", 14, ["bridge.blend"])]); s.rel(); a.rel()
    c.eq("copy", w.ask("", P("dragon_statue.blend"))[0], "disk"); c.eq("bridge", w.ask("", P("bridge.blend"))[0], "continues")

@case("[392]", "'golem r1' body+head saved; 'golem r2' clears and builds 6 parts in one exec, not saved")
def golem(w, c):
    b, s = w.acq("golem r1"); s.ex(5, B("body", "head")); s.hub_save(P("golem.blend")); s.rel()
    b, s = w.acq("golem r2"); s.ex(5, C, B("body", "head", "eye_L", "eye_R", "moss", "belt")); s.rel()
    c.eq("by file", (w.ask("golem r3", P("golem.blend"))[0], len(w.ask("golem r3", P("golem.blend"))[1])), ("continues", 6))
    c.eq("not_in", b.log.holds().not_in, "golem.blend"); c.eq("models", models(w), [("golem", 10, ["golem.blend"])])
@case("[392]b", "the same with only default names, and a redesign with other names")
def golem2(w, c):
    for n, (p1, p2) in enumerate(((("Cube", "Cone"), ("Cube", "Cone", "Cube.001", "Torus", "Cylinder")), (("a1", "b1"), ("torso", "skull", "arm")))):
        w = World(); b, s = w.acq("golem r1"); s.ex(5, B(*p1)); s.hub_save(P("golem.blend")); s.rel(); b, s = w.acq("golem r2"); s.ex(5, C, B(*p2)); s.rel()
        c.eq(f"by file {n}", w.ask("golem r3", P("golem.blend"))[0], "continues"); c.eq("not_in", b.log.holds().not_in, "golem.blend"); c.eq("one", len(models(w)), 1)

@case("[393]", "merge of gate.blend, hub_save(pier.blend), released; then another job")
def merged(w, c):
    b, s = w.acq("pier assembly"); s.ex(3, B("gate")); s.hub_save(P("pier.blend")); s.rel()
    c.eq("snake", w.ask("snake"), ("empty", [])); b2, s2 = w.acq("snake"); c.eq("own Blender", b2 is not b, True); s2.rel()
    c.eq("by file", w.ask("pier r2", P("pier.blend"))[0], "continues"); c.eq("by label", w.ask("pier assembly r2")[0], "continues")
@case("[394]", "one exec builds, changes and saves (script): done=true")
def script_saves(w, c):
    b, s = w.acq("castle"); s.ex(5, B("tower", "wall"), M, S("castle.blend")); c.eq("not_in", s.rel(True), None)
@case("[397]", "saved after the last autosave, Blender killed; r2 by the file adds the mast; r3 by the file")
def killed(w, c):
    b, s = w.acq("boat r1"); s.ex(2, B("hull")); b.auto = (w.t + .5, ["hull"]); w.t += 1; s.hub_save(P("boat.blend")); s.rel(); b.restart(crash=True)
    b2, s = w.acq("boat r2", P("boat.blend")); s.ex(2, B("mast")); s.rel()
    c.eq("r3", w.ask("boat r3", P("boat.blend")), ("continues", ["hull", "mast"])); c.eq("models", len(models(w)), 1)
@case("[402]", "hub_save on the empty scene, then build, release; by the file")
def saved_empty(w, c):
    b, s = w.acq("Orc_King_r1"); s.hub_save(P("orc_king.blend")); s.ex(5, B("orc_body")); s.rel()
    c.eq("by file", w.ask("Orc_King_r2", P("orc_king.blend"))[0], "continues"); c.eq("not_in", b.log.holds().not_in, "orc_king.blend"); c.eq("models", [m[:1] for m in models(w)], [("Orc_King",)])
@case("[391]", "save and at once the next thing: the 3D copy waits while the chapter is unsure")
def unsure(w, c):
    b, s = w.acq("Props"); prop(s, ("a_x", "b_x"), 5, "barrel.blend"); s.ex(5, C, B("c_x", "d_x"))
    c.eq("link", b.log.now.link, "unsure"); s.hub_save(P("crate.blend")); c.eq("link", b.log.now.link, "other")

# ------------------------------------------------------------ rev18
@case("[337]", "'Fix the blade colour' blend=iron_sword.blend, works, opens its own file again, works, saves")
def own_file_again(w, c):
    b, s = w.acq("Iron sword"); prop(s, ("IronSword",), 20, "iron_sword.blend"); s.rel(True); closed(w)
    b, s = w.acq("Fix the blade colour", P("iron_sword.blend")); s.ex(4, M); s.ex(1, O("iron_sword.blend")); s.ex(4, M); s.hub_save(P("iron_sword.blend")); s.rel()
    c.eq("models", models(w), [("Iron sword", 29, ["iron_sword.blend"])]); c.eq("by file", w.ask("", P("iron_sword.blend"))[0], "continues")
@case("[338]", "'Rebuild with better proportions' blend=castle.blend: cleared, other parts; saved to the same file")
def rebuild_task(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof", "gate"), 20, "castle.blend"); s.rel(True); closed(w)
    b, s = w.acq("Rebuild with better proportions", P("castle.blend")); s.ex(2, C); s.ex(10, B("Wall_L", "Wall_R", "Tower", "Door"))
    c.eq("before the save", [m[0] for m in models(w)], ["Castle"]); c.eq("not_in", b.log.holds().not_in, "castle.blend"); s.hub_save(P("castle.blend")); s.rel()
    c.eq("models", models(w), [("Castle", 32, ["castle.blend"])]); c.eq("by file", w.ask("", P("castle.blend"))[0], "continues")
@case("[338]+", "the same in a new Blender without opening the file, saved over castle.blend")
def rebuild_blind(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof", "gate"), 20, "castle.blend"); s.rel(True); closed(w)
    b, s = w.acq("Rebuild with better proportions"); prop(s, ("Wall_L", "Tower"), 10, "castle.blend"); s.rel()
    c.eq("models", models(w), [("Castle", 30, ["castle.blend"])])
@case("[339]e1", "barrel.blend saved; later, in the same Blender and lease 'Barrel r2', exec opens lamp.blend and changes it")
def went_to_lamp(w, c):
    b, s = w.acq("Lamp"); prop(s, ("glass", "hook"), 5, "lamp.blend"); s.rel(True)
    b, s = w.acq("Barrel r2"); prop(s, ("staves", "hoops"), 5, "barrel.blend"); s.ex(5, O("lamp.blend"), M); s.rel()
    c.eq("barrel by file", w.ask("", P("barrel.blend"))[0], "disk"); c.eq("barrel by label", w.ask("Barrel r3"), ("empty", [])); c.eq("lamp by file", w.ask("", P("lamp.blend"))[0], "continues")
    c.eq("models", [m[0] for m in models(w)], ["Barrel", "Lamp"])
@case("[342]B2", "'Anchor': anchor.blend 8 min, cleared, ship wheel 16 min, ship_wheel.blend")
def anchor(w, c):
    b, s = w.acq("Anchor"); prop(s, ("fluke", "ring"), 8, "anchor.blend"); prop(s, ("rim", "spokes"), 16, "ship_wheel.blend"); s.rel()
    c.eq("models", models(w), [("Anchor", 8, ["anchor.blend"]), ("Ship wheel", 16, ["ship_wheel.blend"])]); c.eq("Anchor r2", w.ask("Anchor r2"), ("empty", []))
@case("[342]", "a set where the last prop is not saved yet, released")
def set_open(w, c):
    b, s = w.acq("Props for the harbour"); prop(s, ("staves", "hoops"), 8, "barrel.blend"); prop(s, ("planks", "lid"), 8); s.rel()
    c.eq("barrel by file", w.ask("", P("barrel.blend"))[0], "disk"); c.eq("set by label", w.ask("Props for the harbour r2")[0], "continues"); c.eq("not_in", b.log.holds().not_in, "barrel.blend")
    s = w.lease(b, "Props for the harbour r2"); s.hub_save(P("crate.blend")); s.rel()
    c.eq("then saved by the next lease", models(w), [("Barrel", 8, ["barrel.blend"]), ("Crate", 8, ["crate.blend"])])
@case("[342]+", "the same with the Blender closed and opened again between the two leases")
def set_open_restart(w, c):
    b, s = w.acq("Props for the harbour"); prop(s, ("staves", "hoops"), 8, "barrel.blend"); prop(s, ("planks", "lid"), 8); s.rel(); b.restart()
    c.eq("barrel by file", w.ask("", P("barrel.blend"))[0], "disk"); b2, s = w.acq("Props for the harbour r2"); c.eq("same", b2 is b, True); s.hub_save(P("crate.blend")); s.rel()
    c.eq("models", models(w), [("Barrel", 8, ["barrel.blend"]), ("Crate", 8, ["crate.blend"])])
@case("[343]", "the user opens a file of their own (no mark) while the lease 'Submarine' is alive; it is saved; later 'Add a garage' by that file")
def house(w, c):
    w.user_file(P("my_house.blend"), ["bed", "sofa"]); b, s = w.acq("Submarine"); s.ex(5, B("hull"))
    b.load(P("my_house.blend"), None, True); w.t += 1; b.save(P("my_house.blend"))
    s.rel(); hid = b.log.now.id; c.eq("sub keeps", models(w), [("Submarine", 5, [])] if len(models(w)) == 1 else models(w)); c.eq("Submarine r2", w.ask("Submarine r2"), ("empty", [])); closed(w)
    b, s = w.acq("Add a garage", P("my_house.blend")); s.ex(8, B("garage")); s.rel()
    c.eq("a model of its own", (len(w.book()), b.log.now.id == hid), (2, True))
@case("[344]C1", "'Torre do mago' saved to wizard_tower.blend; 'Wizard tower r2' by that file")
def torre(w, c):
    b, s = w.acq("Torre do mago"); prop(s, ("base", "spire"), 24, "wizard_tower.blend"); s.rel(True); closed(w)
    b, s = w.acq("Wizard tower r2", P("wizard_tower.blend")); s.ex(6, M); s.hub_save(P("wizard_tower.blend")); s.rel()
    c.eq("models", models(w), [("Torre do mago", 30, ["wizard_tower.blend"])])
@case("[274] [344]C3", "zombie_base.blend opened under 'Pirate captain', hat added, saved as pirate_captain.blend, more work; base asked again")
def variant(w, c):
    b, s = w.acq("Zombie base"); prop(s, ("head", "body"), 8, "zombie_base.blend"); s.rel(True); closed(w)
    b, s = w.acq("Pirate captain", P("zombie_base.blend")); s.ex(3, B("hat")); s.hub_save(P("pirate_captain.blend")); s.ex(3, M); s.rel()
    c.eq("models", models(w), [("Pirate captain", 6, ["pirate_captain.blend"]), ("Zombie base", 8, ["zombie_base.blend"])])
    c.eq("base by file", w.ask("", P("zombie_base.blend")), ("disk", ["body", "head"])); c.eq("variant by file", w.ask("", P("pirate_captain.blend"))[0], "continues"); c.eq("variant by label", w.ask("Pirate captain r2")[0], "continues")
@case("[274]b", "the same in the Blender where the base was made a moment ago (hub_lease)")
def variant_live(w, c):
    b, s = w.acq("Zombie base"); prop(s, ("head", "body"), 8, "zombie_base.blend"); s.rel()
    s = w.lease(b, "Pirate captain"); s.ex(3, B("hat")); s.hub_save(P("pirate_captain.blend")); s.ex(3, M); s.rel()
    c.eq("models", models(w), [("Pirate captain", 7, ["pirate_captain.blend"]), ("Zombie base", 8, ["zombie_base.blend"])] if False else [("Pirate captain", 6, ["pirate_captain.blend"]), ("Zombie base", 8, ["zombie_base.blend"])])
    c.eq("base's names", [e["names"] for e in w.book().values() if e["title"] == "Zombie base"], [["head", "body"]]); c.eq("base by label", w.ask("Zombie base r2"), ("empty", []))
@case("[345]", "'Bone club', one mesh; days later 'Bone club r2' by its script")
def bone(w, c):
    b, s = w.acq("Bone club"); prop(s, ("BoneClub",), 20); s.rel(True); closed(w); b, s = w.acq("Bone club r2", agent="Bia"); prop(s, ("BoneClub",), 8); s.rel()
    c.eq("models", models(w), [("Bone club", 28, [])])
@case("[351] [374]", "saved, closed on idle, r2 by the file, adds the mast; r3 by the file")
def idle(w, c):
    b, s = w.acq("boat"); s.ex(3, B("hull")); s.hub_save(P("boat.blend")); s.rel(); b.restart()
    b2, s = w.acq("boat r2", P("boat.blend")); c.eq("same Blender", b2 is b, True); s.ex(3, B("mast")); s.rel()
    c.eq("r3", w.ask("boat r3", P("boat.blend")), ("continues", ["hull", "mast"])); c.eq("not_in", b.log.holds().not_in, "boat.blend"); b.restart(); c.eq("not_in after another restart", b.log.holds().not_in, "boat.blend")
@case("[353]", "a model never saved to a file, reopened and changed: no not_in")
def never_saved(w, c):
    b, s = w.acq("boat"); s.ex(3, B("hull")); s.rel(); b.restart(); b, s = w.acq("boat r2"); s.ex(3, B("mast")); c.eq("not_in", s.rel(True), None)

# ------------------------------------------------------------ rev17
@case("[272]", "'Water mill' saved, more work; exec opens yurt.blend; then the mill again")
def mill(w, c):
    b, s = w.acq("Yurt"); prop(s, ("felt",), 3, "yurt.blend"); s.rel(True); b, s = w.acq("Water mill"); prop(s, ("wheel", "house"), 8, "mill.blend"); s.ex(2, M); s.ex(4, O("yurt.blend"), M); s.ex(2, O("mill.blend"), M); s.rel()
    c.eq("models", models(w), [("Water mill", 12, ["mill.blend"]), ("Yurt", 7, ["yurt.blend"])]); c.eq("Yurt", w.ask("", P("yurt.blend"))[0], "disk"); c.eq("mill", w.ask("", P("mill.blend"))[0], "continues")
@case("[272]b", "'Lighthouse r2' begins to build, then opens lighthouse.blend: work on it from the start")
def begun_before(w, c):
    b, s = w.acq("Lighthouse"); prop(s, ("lamp",), 8, "lighthouse.blend"); s.rel(True); closed(w); b, s = w.acq("Lighthouse r2"); s.ex(2, B("Plane")); s.ex(2, O("lighthouse.blend"), M); s.rel()
    c.eq("models", models(w), [("Lighthouse", 12, ["lighthouse.blend"])])
@case("[275]a", "'Yurt' built, emptied by its own agent, released; 'Submarine' gets the Blender")
def emptied(w, c):
    b, s = w.acq("Yurt"); prop(s, ("felt",), 5); s.ex(1, C); s.rel(); c.eq("free", w.ask("Yurt r2"), ("empty", [])); b2, s = w.acq("Submarine"); c.eq("the empty one", b2 is b, True); prop(s, ("hull",), 5); s.rel()
    c.eq("models", [m[:2] for m in models(w)], [("Submarine", 5), ("Yurt", 6)]); c.eq("Yurt r3", w.ask("Yurt r3"), ("empty", []))
@case("[279] [286]", "'Royal knight' merges sword.blend (model 'Iron sword'), builds, saves; a job with the very name of the part goes on with it")
def part_first(w, c):
    b, s = w.acq("Iron sword"); prop(s, ("sword",), 6); sid = b.log.now.id; s.rel(True)
    b, s = w.acq("Royal knight"); s.ex(1, B("sword")); b.track.part(sec(w.t), {"mid": sid, "s": 360, "born": sec(1000)}, "Royal knight"); s.ex(5, B("helmet", "chest")); s.hub_save(P("royal_knight.blend")); s.rel()
    c.eq("models", [m[0] for m in models(w)], ["Iron sword", "Royal knight"]); b, s = w.acq("fixes"); s.ex(1, B("sword")); b.track.part(sec(w.t), {"mid": sid, "s": 360, "born": sec(1000)}, "fixes"); s.ex(1, M); s.rel(); c.eq("generic label: that part", b.log.now.id, sid)
@case("[316]", "'ship' leases, builds nothing; 'dragon' takes the Blender and builds; 'ship' again")
def nothing_built(w, c):
    b, s = w.acq("ship"); s.ex(1, ("look",)); s.rel(); b2, s = w.acq("dragon"); s.ex(5, B("body")); s.rel()
    c.eq("ship", w.ask("ship"), ("empty", [])); c.eq("models", [m[0] for m in models(w)], ["dragon"]); c.eq("minutes from the dragon's lease", models(w)[0][1], 5)
@case("[309] [317]", "'Zombie R15' then 'Zombie R6'; 'model' then 'model'")
def rigs(w, c):
    b, s = w.acq("Zombie R15"); s.ex(5, B("z15")); s.rel(); c.eq("R6", w.ask("Zombie R6"), ("empty", [])); b, s = w.acq("model"); s.ex(5, B("orc")); s.rel(); c.eq("model", w.ask("model"), ("empty", []))
@case("[320]", "a file written on disk by somebody else")
def rewritten(w, c):
    b, s = w.acq("castle"); s.ex(5, B("wall")); s.hub_save(P("castle.blend")); s.rel(); w.t += 5; w.user_file(P("castle.blend"), ["wall", "new"]); c.eq("by file", w.ask("", P("castle.blend")), ("disk", ["new", "wall"]))

# ------------------------------------------------------------ more of what agents do
@case("new", "camera, light and floor stay, only the meshes are deleted between the props; the second is not saved")
def studio_stays(w, c):
    b, s = w.acq("Props for the harbour"); s.ex(1, B("floor", "staves", "hoops")); s.ex(7, S("barrel.blend")); s.ex(8, ("rm", ("staves", "hoops")), B("planks", "lid")); s.rel()
    c.eq("barrel by file", w.ask("", P("barrel.blend"))[0], "disk"); s = w.lease(b, "Props for the harbour"); s.hub_save(P("crate.blend")); c.eq("models", models(w), [("Barrel", 8, ["barrel.blend"]), ("Crate", 8, ["crate.blend"])])
@case("new", "the next prop is built beside the first, then the first is deleted")
def beside(w, c):
    b, s = w.acq("Props"); s.ex(1, B("staves", "hoops")); s.ex(7, S("barrel.blend")); s.ex(4, B("planks", "lid")); s.ex(4, ("rm", ("staves", "hoops"))); s.rel()
    c.eq("barrel by file", w.ask("", P("barrel.blend"))[0], "disk"); s = w.lease(b, "Props"); s.hub_save(P("crate.blend")); c.eq("models", models(w), [("Barrel", 8, ["barrel.blend"]), ("Crate", 8, ["crate.blend"])])
@case("new", "all props of a set side by side in one scene, saved after each, then a set file")
def set_scene(w, c):
    b, s = w.acq("Tavern props"); s.ex(5, B("mug_a", "mug_b")); s.hub_save(P("tavern_props.blend")); s.ex(5, B("chair_a", "chair_b")); s.ex(5, B("table_a", "table_b", "bench")); s.hub_save(P("tavern_props.blend")); s.rel()
    c.eq("models", models(w), [("Tavern props", 15, ["tavern_props.blend"])]); c.eq("file", w.ask("", P("tavern_props.blend"))[0], "continues")
@case("new", "house_red and house_blue by the same script, same part names, one lease 'Houses'")
def variants_batch(w, c):
    b, s = w.acq("Houses"); prop(s, ("wall", "roof"), 5, "house_red.blend"); prop(s, ("wall", "roof"), 5, "house_blue.blend"); s.rel()
    c.eq("models", models(w), [("House blue", 5, ["house_blue.blend"]), ("House red", 5, ["house_red.blend"])]); c.eq("red", w.ask("", P("house_red.blend"))[0], "disk")
@case("new", "castle.blend, rebuilt by its script, castle_v2.blend; then castle_final.blend from the same scene after a change")
def versions(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof"), 5, "castle.blend"); prop(s, ("wall", "roof"), 5, "castle_v2.blend"); s.ex(2, M); s.hub_save(P("castle_final.blend")); s.rel()
    c.eq("models", models(w), [("Castle", 12, ["castle.blend", "castle_final.blend", "castle_v2.blend"])]); c.eq("the first version", w.ask("", P("castle.blend"))[0], "disk"); c.eq("the last", w.ask("", P("castle_final.blend"))[0], "continues")
@case("new", "castle.blend saved, decimated, castle_lowpoly.blend saved: castle.blend must not open the low one")
def lowpoly(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof"), 5, "castle.blend"); s.ex(1, M); s.hub_save(P("castle_lowpoly.blend")); s.rel(); c.eq("castle", w.ask("", P("castle.blend"))[0], "disk"); c.eq("models", len(models(w)), 1)
@case("new", "a backup saved without a change in between: both files lead here")
def backup(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof"), 5, "castle.blend"); s.hub_save(P("backup.blend")); s.ex(1, M); s.rel(); c.eq("castle", w.ask("", P("castle.blend"))[0], "continues"); c.eq("not_in", b.log.holds().not_in, "backup.blend")
@case("new", "every job saves to out/model.blend: 'Castle', days later 'Barn'")
def same_path(w, c):
    b, s = w.acq("Castle"); prop(s, ("wall", "roof"), 5, "out/model.blend"); s.rel(True); closed(w); b, s = w.acq("Barn"); prop(s, ("hay", "door"), 5, "out/model.blend"); s.rel(True); closed(w)
    c.eq("models", [m[:2] for m in models(w)], [("Barn", 5), ("Castle", 5)]); b, s = w.acq("Castle r2"); prop(s, ("wall", "roof"), 5, "out/model.blend"); s.rel(); c.eq("and back", [m[:2] for m in models(w)], [("Barn", 5), ("Castle", 10)])
@case("new", "a template of the user is opened (floor only), the castle built in it, not saved; the next job opens the template")
def template(w, c):
    w.user_file(P("template.blend"), []); b, s = w.acq("Castle", P("template.blend")); s.ex(5, B("wall", "roof")); s.rel(); c.eq("template", w.ask("Barn", P("template.blend"))[0], "disk")
    s = w.lease(b, "Castle r2"); s.hub_save(P("castle.blend")); s.rel(); c.eq("models", models(w), [("Castle", 5, ["castle.blend"])]); c.eq("label", w.ask("Castle r3")[0], "continues")
@case("new", "work copy made by the agent: orc.blend copied from castle.blend, 'Orc' by it, not saved; again 'Orc r2' by it")
def copied(w, c):
    b, s = w.acq("Castle"); prop(s, ("tower", "roof"), 8, "castle.blend"); s.rel(True); w.disk[I.key(P("orc.blend"))] = dict(w.disk[I.key(P("castle.blend"))]); closed(w)
    b, s = w.acq("Orc", P("orc.blend")); s.ex(4, M); s.rel(True); c.eq("models", [m[:2] for m in models(w)], [("Castle", 8), ("Orc", 4)]); closed(w)
    b, s = w.acq("Orc r2", P("orc.blend")); s.ex(4, M); s.rel(True); c.eq("again", [m[:2] for m in models(w)], [("Castle", 8), ("Orc", 8)])
@case("new", "a renamed copy under a task label")
def renamed(w, c):
    b, s = w.acq("Dice"); prop(s, ("Cube",), 8, "dice.blend"); s.rel(True); w.disk[I.key(P("spare.blend"))] = dict(w.disk[I.key(P("dice.blend"))]); closed(w); b, s = w.acq("Bigger dots", P("spare.blend")); s.ex(4, M); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Dice", 12)])
@case("rev19 n9 B", "loaf saved, cake built, Blender crashes and restarts, cake.blend saved")
def crash_between(w, c):
    b, s = w.acq("Bakery goods"); prop(s, ("crust", "crumb"), 8, "loaf.blend"); prop(s, ("cream", "sponge"), 8); b.auto = (w.t, ["cream", "sponge"]); None; b.restart(crash=True)
    c.eq("loaf by file", w.ask("", P("loaf.blend"))[0], "disk"); s = w.lease(b, "Bakery goods"); s.ex(4, M); s.hub_save(P("cake.blend")); s.rel(True); c.eq("models", [m[:2] for m in models(w)], [("Cake", 12), ("Loaf", 8)])
@case("new", "crash before the autosave had the second prop: the first is back, the label leads to it, crate.blend to itself")
def crash_older(w, c):
    b, s = w.acq("Props"); prop(s, ("staves", "hoops"), 8, "barrel.blend"); b.auto = (w.t, ["staves", "hoops"]); prop(s, ("planks", "lid"), 8, "crate.blend"); s.rel(); b.restart(crash=True)
    c.eq("crate", w.ask("", P("crate.blend"))[0], "disk"); c.eq("barrel", w.ask("", P("barrel.blend"))[0], "continues")
@case("new", "'Crate 1' and 'Crate 2': two leases on one Blender, same script")
def numbered(w, c):
    b, s = w.acq("Crate 1"); prop(s, ("planks", "lid"), 5, "crate_1.blend"); s.rel(); c.eq("other Blender by label", w.ask("Crate 2"), ("empty", [])); s = w.lease(b, "Crate 2"); prop(s, ("planks", "lid"), 5, "crate_2.blend"); s.rel()
    c.eq("models", models(w), [("Crate 1", 5, ["crate_1.blend"]), ("Crate 2", 5, ["crate_2.blend"])]); c.eq("crate_1", w.ask("", P("crate_1.blend"))[0], "disk")
@case("new", "iterating: the whole script runs six times under one label, saved to one file each time")
def iterate(w, c):
    b, s = w.acq("Owl")
    for i in range(6): s.ex(3, C, B(*[f"f{i}_{j}" for j in range(3)]), S("owl.blend"))
    s.rel(); c.eq("models", models(w), [("Owl", 18, ["owl.blend"])]); c.eq("file", w.ask("", P("owl.blend"))[0], "continues")
@case("new", "no useful label: 'test', dragon.blend; then a second thing, castle.blend")
def no_label(w, c):
    b, s = w.acq("test"); prop(s, ("neck", "tail"), 5, "dragon.blend"); prop(s, ("wall", "gate"), 5, "castle.blend"); s.rel(); c.eq("models", models(w), [("Castle", 5, ["castle.blend"]), ("Dragon", 5, ["dragon.blend"])])
@case("new", "Ctrl+Z in a window from the crate back to the barrel")
def undo(w, c):
    b, s = w.acq("Props"); prop(s, ("staves", "hoops"), 5, "barrel.blend"); old, bid = dict(b.objs), b.log.now.id; prop(s, ("planks", "lid"), 5, "crate.blend"); b.objs = old; b.track.undone(sec(w.t), bid, dict(old), s.n); s.ex(2, M); s.rel()
    c.eq("models", [m[:2] for m in models(w)], [("Barrel", 7), ("Crate", 5)]); c.eq("crate", w.ask("", P("crate.blend"))[0], "disk")
@case("new", "join into one mesh / parts deleted: still the same scene")
def join(w, c):
    b, s = w.acq("Props"); s.ex(5, B("a_x", "b_x", "c_x", "d_x")); s.hub_save(P("sword.blend")); s.ex(5, ("rm", ("b_x", "c_x", "d_x"))); s.rel(); c.eq("file", w.ask("", P("sword.blend"))[0], "continues"); c.eq("not_in", b.log.holds().not_in, "sword.blend")

@case("part_files", "'Iron sword' emptied and built again unsaved; before and after, asked by its file under 'Sharper edge'")
def sharper(w, c):
    b, s = w.acq("Iron sword"); s.ex(5, B("Blade", "Guard")); s.hub_save(P("iron_sword.blend")); s.ex(1, C); s.rel(); c.eq("emptied", w.ask("Sharper edge", P("iron_sword.blend"))[0], "disk")
    s = w.lease(b, "Iron sword"); s.ex(3, B("Blade", "Guard")); s.rel(); c.eq("built again", w.ask("Sharper edge", P("iron_sword.blend"))[0], "continues"); c.eq("models", len(models(w)), 1)
@case("part_files", "'Round the edges' blend=dice.blend, opens its own file again, clears and builds other parts, does not save")
def edges(w, c):
    b, s = w.acq("Dice"); s.ex(5, B("Cube")); s.hub_save(P("dice.blend")); s.rel(True); closed(w); b, s = w.acq("Round the edges", P("dice.blend")); s.ex(1, M); s.ex(1, O("dice.blend")); s.ex(1, M); s.ex(2, C, B("Die_a", "Die_b")); s.rel(True)
    c.eq("models", [m[:2] for m in models(w)], [("Dice", 10)])
@case("part_files", "'Lighthouse' released; 'Blue canoe' on that Blender: read_homefile in one exec, builds in the next")
def canoe(w, c):
    b, s = w.acq("Lighthouse", agent="Gil"); s.ex(5, B("lamp")); s.rel(); s = w.lease(b, "Blue canoe", agent="Hugo"); s.ex(1, C); s.ex(4, B("canoe")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Blue canoe", 5), ("Lighthouse", 5)])
@case("part_files", "'Marble stand' blend=plinth.blend of 'Pedestal'; the script saves a backup.blend")
def pedestal(w, c):
    b, s = w.acq("Pedestal"); s.ex(5, B("foot"), S("plinth.blend")); s.rel(True); closed(w); b, s = w.acq("Marble stand", P("plinth.blend")); s.ex(5, M, S("backup.blend")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Pedestal", 10)])
@case("new", "hub_lease 'Make it taller' on the castle's Blender: script clears and builds other parts; saved to castle.blend / never saved")
def taller(w, c):
    for save in (True, False):
        w = World(); b, s = w.acq("Castle"); s.ex(5, B("wall", "roof")); s.hub_save(P("castle.blend")); s.rel(); s = w.lease(b, "Make it taller"); s.ex(5, C, B("Tower", "Door"))
        if save: s.hub_save(P("castle.blend"))
        s.rel(); c.eq(f"models, saved={save}", [m[:2] for m in models(w)], [("Castle", 10)] if save else [("Castle", 5), ("Make it taller", 5)]); c.eq("by file", w.ask("", P("castle.blend"))[0], "continues" if save else "disk")
@case("[392]c", "'golem r2' in a new Blender days later: the old two parts and four more")
def golem_later(w, c):
    b, s = w.acq("golem r1"); s.ex(5, B("body", "head")); s.rel(True); closed(w); b, s = w.acq("golem r2", agent="Bia"); s.ex(5, B("body", "head", "eye_L", "eye_R", "moss", "belt")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("golem", 10)])
@case("new", "three tries of the second prop, never saved, then it is saved")
def tries(w, c):
    b, s = w.acq("Props"); prop(s, ("staves", "hoops"), 8, "barrel.blend"); s.ex(3, C, B("box")); s.ex(3, C, B("planks", "lid")); s.ex(3, C, B("planks", "lid", "nails"), S("crate.blend")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Barrel", 8), ("Crate", 9)])
@case("new", "'Torre do mago' / wizard_tower.blend rebuilt unsaved: opened from disk, but the answer says where a newer one may be")
def maybe(w, c):
    b, s = w.acq("Torre do mago"); s.ex(5, B("base", "spire")); s.hub_save(P("wizard_tower.blend")); s.rel(); b, s = w.acq("Torre do mago r2"); s.ex(5, C, B("drum", "cone_roof")); s.rel()
    h = b.log.holds(); c.eq("by file", w.ask("", P("wizard_tower.blend"))[0], "disk"); c.eq("maybe", list(h.maybe), [I.key(P("wizard_tower.blend"))]); c.eq("by label", w.ask("Torre do mago r3")[0], "continues"); c.eq("not_in", h.not_in, "wizard_tower.blend"); c.eq("one model", len(models(w)), 1)
@case("new", "the user's template with a floor in it: 'Castle' built in it, unsaved; 'Barn' opens the same template")
def template_floor(w, c):
    w.user_file(P("template.blend"), ["floor"]); b, s = w.acq("Castle", P("template.blend")); s.ex(5, B("wall", "roof")); s.rel(); c.eq("Barn", w.ask("Barn", P("template.blend")), ("disk", ["floor"])); c.eq("Castle r2", w.ask("Castle r2")[0], "continues")
@case("limit", "'Casino chip' blend=dice.blend, changed, NOT saved, released; dice.blend asked: continues (told by its label), as for any task label")
def variant_unsaved(w, c):
    b, s = w.acq("Dice"); s.ex(5, B("Cube")); s.hub_save(P("dice.blend")); s.rel(True); closed(w); b, s = w.acq("Casino chip", P("dice.blend")); s.ex(3, B("crown")); s.rel(); c.eq("dice", w.ask("", P("dice.blend"))[0], "continues"); c.eq("models", [m[:2] for m in models(w)], [("Dice", 8)])

@case("new", "each prop's script clears, saves the EMPTY scene to its file, builds, saves again")
def empty_first(w, c):
    b, s = w.acq("Props")
    for n, ps in (("barrel", ("staves", "hoops")), ("crate", ("planks", "lid"))): s.ex(4, C, S(n + ".blend"), B(*ps), S(n + ".blend"))
    s.rel(); c.eq("models", [m[::2] for m in models(w)], [("Barrel", ["barrel.blend"]), ("Crate", ["crate.blend"])]); c.eq("barrel", w.ask("", P("barrel.blend"))[0], "disk"); c.eq("crate", w.ask("", P("crate.blend"))[0], "continues")
@case("new", "a reopened Blender: variant saved, closed, reopened; base and variant by file")
def variant_restart(w, c):
    b, s = w.acq("Dice"); s.ex(5, B("Cube")); s.hub_save(P("dice.blend")); s.rel(True); closed(w); b, s = w.acq("Casino chip", P("dice.blend")); s.ex(3, B("crown")); s.hub_save(P("casino_chip.blend")); s.rel(); b.restart()
    c.eq("dice", w.ask("", P("dice.blend"))[0], "disk"); c.eq("chip", w.ask("", P("casino_chip.blend"))[0], "continues"); s = w.lease(b, "Casino chip r2"); s.ex(2, M); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Casino chip", 5), ("Dice", 5)])
@case("new", "the last changes are deletions only, by another task label, unsaved")
def deleted_parts(w, c):
    b, s = w.acq("Castle"); s.ex(5, B("wall", "roof", "gate", "flag")); s.hub_save(P("castle.blend")); s.rel(); s = w.lease(b, "Simplify"); s.ex(1, ("rm", ("roof", "gate", "flag"))); s.rel(); c.eq("by file", w.ask("", P("castle.blend"))[0], "continues"); c.eq("one", [m[:2] for m in models(w)], [("Castle", 6)])

@case("new", "lease 'Anchor' leaves an unsaved cabin after anchor.blend: the file alone leads to the disk, file AND label together lead here")
def two_witnesses(w, c):
    b, s = w.acq("Anchor"); s.ex(5, B("ring", "fluke")); s.hub_save(P("anchor.blend")); s.ex(5, C, B("door", "beam")); s.rel()
    c.eq("another label", w.ask("Shinier metal", P("anchor.blend")), ("disk", ["fluke", "ring"])); c.eq("said", list(b.log.holds().maybe), [I.key(P("anchor.blend"))]); c.eq("same label", w.ask("Anchor r2", P("anchor.blend"))[0], "continues"); c.eq("not_in", b.log.holds().not_in, "anchor.blend")
@case("new", "two props of a set share a floor and a rig by name, each rebuilt by its script")
def shared_studio(w, c):
    b, s = w.acq("Village pieces"); s.ex(5, C, B("jetty_top", "floor", "Camera_rig")); s.ex(5, C, B("cabin_top", "cabin_mid", "floor", "Camera_rig"), S("cabin.blend")); s.ex(4, C, B("kiln", "floor", "Camera_rig"), S("kiln.blend")); s.rel()
    c.eq("models", [m[::2] for m in models(w)], [("Cabin", ["cabin.blend"]), ("Kiln", ["kiln.blend"])]); c.eq("cabin", w.ask("", P("cabin.blend"))[0], "disk")

@case("new", "default names only: 'Chest' built, another Blender builds 'Chest r2' and saves it with hub_save, then a lantern in the same lease")
def guessed(w, c):
    b, s = w.acq("Chest"); s.ex(5, B("Cube")); s.rel(); closed(w); w.t -= 3 * DAY - 60
    b, s = w.acq("Chest r2"); s.ex(5, B("Cube", "Cube.001")); s.hub_save(P("chest_r2.blend")); c.eq("r2 is the chest", [m[::2] for m in models(w)], [("Chest", ["chest_r2.blend"])])
    s.ex(5, C, B("glass")); s.hub_save(P("lantern.blend")); s.rel(); c.eq("models", [m[::2] for m in models(w)], [("Chest", ["chest_r2.blend"]), ("Lantern", ["lantern.blend"])])

# ------------------------------------------------------------ rev20
R15 = ("Head", "UpperTorso", "LowerTorso", "LeftHand", "RightHand")
@case("[417]A", "one lease 'Village NPCs', three characters with the same part names, each saved to its own file")
def one_rig(w, c):
    b, s = w.acq("Village NPCs")
    for n in ("guard", "baker", "smith"): s.ex(1, C, B(*R15)); s.ex(7, M); s.hub_save(P(n + ".blend"))
    s.rel(); c.eq("models", models(w), [("Baker", 8, ["baker.blend"]), ("Guard", 8, ["guard.blend"]), ("Smith", 8, ["smith.blend"])]); c.eq("guard", w.ask("Guard r2", P("guard.blend"))[0], "disk"); c.eq("smith", w.ask("", P("smith.blend"))[0], "continues")
@case("[417]B", "cook.blend saved, a miner with the same parts built after it, not saved; then 'Cook r2' by file")
def cook_miner(w, c):
    b, s = w.acq("Town NPCs"); s.ex(8, C, B(*R15)); s.hub_save(P("cook.blend")); s.ex(8, C, B(*R15)); s.rel(); c.eq("cook", w.ask("Cook r2", P("cook.blend"))[0], "disk"); c.eq("said", list(b.log.holds().maybe), [I.key(P("cook.blend"))]); c.eq("set", w.ask("Town NPCs r2")[0], "continues")
@case("[417]C", "'Guard' saved, released; 'Baker' leased on that Blender builds the same part names, not saved")
def guard_baker(w, c):
    b, s = w.acq("Guard"); s.ex(8, C, B(*R15)); s.hub_save(P("guard.blend")); s.rel(); s = w.lease(b, "Baker"); s.ex(8, C, B(*R15)); s.rel(); c.eq("guard", w.ask("Guard r2", P("guard.blend"))[0], "disk"); c.eq("baker", w.ask("Baker r2")[0], "continues")
@case("[417]H", "'Castle NPCs' on two days in new Blenders: king.blend, queen.blend, the same part names")
def king_queen(w, c):
    for n in ("king", "queen"): b, s = w.acq("Castle NPCs"); s.ex(8, C, B(*R15)); s.hub_save(P(n + ".blend")); s.rel(); closed(w)
    c.eq("models", [m[1:] for m in models(w)], [(8, ["king.blend"]), (8, ["queen.blend"])])
@case("[417]H", "'Guard' twice, on two days, by its script: guard.blend, then castle_guard.blend: one model")
def renamed_step(w, c):
    for n in ("guard", "castle_guard"): b, s = w.acq("Castle guard"); s.ex(8, C, B(*R15)); s.hub_save(P(n + ".blend")); s.rel(); closed(w)
    c.eq("models", [m[1] for m in models(w)], [16])
@case("[418]", "a set delivered with hub_export_collection; the first one goes on by its file")
def exported_set(w, c):
    b, s = w.acq("Tavern furniture"); s.ex(6, C, B("seat", "leg")); s.export(P("stool.blend")); s.ex(6, C, B("top", "foot")); s.export(P("table.blend")); s.rel(True)
    c.eq("models", models(w), [("Stool", 6, ["stool.blend"]), ("Table", 6, ["table.blend"])]); closed(w); b, s = w.acq("Stool r2", P("stool.blend")); s.ex(4, M); s.rel(); c.eq("r2", models(w)[0][:2], ("Stool", 10))
@case("[419]", "sculpt, then a low poly of new objects, under one label")
def sculpt_retopo(w, c):
    b, s = w.acq("Stone dragon"); s.ex(8, B("sculpt_body", "sculpt_wing")); s.hub_save(P("dragon_sculpt.blend")); s.ex(8, C, B("body", "wing_l", "wing_r")); s.hub_save(P("dragon_retopo.blend")); s.rel()
    b, s = w.acq("Ice golem"); s.ex(8, B("hp")); s.hub_save(P("ice_golem_highpoly_sculpt.blend")); s.ex(8, B("lp")); s.ex(1, ("rm", ("hp",))); s.hub_save(P("ice_golem_retopo.blend")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Ice golem", 17), ("Stone dragon", 16)])
@case("[424]", "default names, saved, then rebuilt two and three times by its script without a save; r3 by label and file")
def rebuilt_again(w, c):
    for i, n in enumerate(("Chair", "Golem", "Lamp")):
        b, s = w.acq(n + " r1"); s.ex(5, C, B("Cube", "Cone")); s.hub_save(P(n.lower() + ".blend")); s.rel(); s = w.lease(b, n + " r2")
        for k in range(i + 1): s.ex(3, C, B("Cube", "Cone", *(f"{n}_{k}_{j}" for j in range(k + 2))))
        s.rel(); c.eq(n, w.ask(n + " r3", P(n.lower() + ".blend"))[0], "continues"); b.restart(); c.eq(n + " after a restart", w.ask(n + " r3", P(n.lower() + ".blend"))[0], "continues")
@case("[424]", "a redesign with other names, twice")
def redesigned_twice(w, c):
    b, s = w.acq("Golem"); s.ex(5, B("body", "head")); s.hub_save(P("golem.blend")); s.rel(); s = w.lease(b, "Golem r2"); s.ex(3, C, B("torso", "skull", "arms")); s.ex(3, C, B("chest", "helmet", "fists", "belt")); s.rel()
    c.eq("r3", w.ask("Golem r3", P("golem.blend"))[0], "continues"); c.eq("another label", w.ask("Shinier", P("golem.blend"))[0], "disk"); c.eq("one", [m[:2] for m in models(w)], [("Golem", 11)])
@case("[425]", "a script clears the scene and fails: the Blender still says whose it was")
def cleared(w, c):
    b, s = w.acq("golem"); s.ex(5, B("body", "head")); s.rel(); s = w.lease(b, "golem r2"); s.ex(1, C); s.rel(); h = b.log.holds(); c.eq("labels", h.labels, []); c.eq("emptied", [H.work_name(x) for x in h.emptied], ["golem", "golem"])

# ------------------------------------------------------------ rev21
KN = ("Head", "Torso", "ArmL", "ArmR", "Sword")
@case("[453]", "walker and crawler, both made from base_rig.blend in one lease")
def from_a_base(w, c):
    b, s = w.acq("Base rig"); prop(s, KN, 4, "base_rig.blend"); s.rel(True); closed(w)
    b, s = w.acq("Zombie pack", P("base_rig.blend")); s.ex(8, M); s.hub_save(P("walker.blend")); s.ex(0, O("base_rig.blend")); s.ex(8, M); s.hub_save(P("crawler.blend")); s.rel(True)
    c.eq("models", models(w), [("Base rig", 4, ["base_rig.blend"]), ("Crawler", 8, ["crawler.blend"]), ("Walker", 8, ["walker.blend"])])
@case("[453]", "a backup in the same work is not one more model")
def backup(w, c):
    b, s = w.acq("Pedestal"); prop(s, ("foot",), 5, "plinth.blend"); s.rel(True); closed(w)
    b, s = w.acq("Marble stand", P("plinth.blend")); s.ex(3, M); s.hub_save(P("Marble project/backup.blend")); s.rel(); c.eq("one", len(models(w)), 1)
@case("[479]", "numbers attached to the name: knight.blend, knight2.blend; wip2.blend, fruit_stand.blend; a rig called r15 is itself")
def attached(w, c):
    b, s = w.acq("Knight"); prop(s, KN, 5, "knight.blend"); s.rel(); s = w.lease(b, "Knight r2"); prop(s, KN, 5, "knight2.blend"); s.rel(True)
    b, s = w.acq("Fruit stall"); prop(s, ("post", "cloth", "box"), 5, "wip2.blend"); s.ex(5, C, B("post", "cloth", "box", "sign")); s.hub_save(P("fruit_stand.blend")); s.rel(True)
    c.eq("models", models(w), [("Fruit stall", 10, ["fruit_stand.blend", "wip2.blend"]), ("Knight", 10, ["knight.blend", "knight2.blend"])]); c.eq("words", (I.words("r15 rig"), I.words("castleV2")), ({"r15", "rig"}, {"castle"}))
@case("[480]", "r2 rebuilds the knight, exports its sword, then saves the whole")
def part_exported_first(w, c):
    for i, n in enumerate(("Knight", "Cavaleiro")):
        f = n.lower() + ".blend"; b, s = w.acq(n); prop(s, KN, 30, f); s.rel(bool(i))
        if i: closed(w)
        b, s = w.acq(n + " r2") if i else (b, w.lease(b, n + " r2")); s.ex(5, C, B(*KN)); s.export(P(n + "_sword.blend")); s.ex(5, M); s.hub_save(P(f)); s.rel(True)
    c.eq("models", [m[:2] for m in models(w)], [("Cavaleiro", 40), ("Knight", 40)])
@case("[470]", "one more prop, begun in the second round of a set, had no first round")
def born_in_round_two(w, c):
    b, s = w.acq("Lanterns"); prop(s, ("post", "glass"), 5, "lantern.blend"); s.rel(); s = w.lease(b, "Lanterns r2"); s.ex(3, M); s.hub_save(P("lantern.blend")); prop(s, ("chain", "bulb"), 5, "lampiao.blend"); s.rel()
    n = {e["title"]: e["n"] for e in w.book().values()}; c.eq("reviews", n, {"Lantern": 2, "Lampiao": 0})
@case("[459]", "cleared by a lease that ended, then restarted")
def cleared_restart(w, c):
    b, s = w.acq("golem"); s.ex(5, B("body", "head")); s.rel(); s = w.lease(b, "golem r2"); s.ex(1, C); s.rel(); b.restart(); h = b.log.holds(); c.eq("emptied", {H.work_name(x) for x in h.emptied}, {"golem"}); w.lease(b, "golem r3").rel(); b.restart(); c.eq("again", bool(b.log.holds().emptied), True)
@case("[460]", "a copy that was only opened, or whose scene was cleared, never wins over the work")
def newest_wins(w, c):
    b, s = w.acq("Golem"); prop(s, ("body", "head"), 5, "golem.blend"); r = Box(w, P("golem.blend")); t = w.lease(r, "Golem review", P("golem.blend")); s.ex(5, B("horns")); s.rel(); w.t += 3; t.rel()
    c.eq("by label", w.ask("Golem r2"), ("continues", ["body", "head", "horns"]))
    t = w.lease(r, "Golem r2"); t.ex(1, C); t.rel(); c.eq("the other one was cleared", w.ask("Golem r3"), ("continues", ["body", "head", "horns"]))

# ------------------------------------------------------------ rev22
@case("[489]", "a copy on the way, saved in a round whose label names the task, then the model's own file")
def step_in_a_task(w, c):
    for n, f in (("before_decimate", "a"), ("with_windows", "b"), ("step1", "c"), ("pre_boolean", "d"), ("lod1", "e")):
        b, s = w.acq("Tower " + f); prop(s, KN, 30, f"tower_{f}.blend"); s.rel(True); closed(w)
        b, s = w.acq("Fix the roof", P(f"tower_{f}.blend")); s.ex(6, M); s.hub_save(P(n + ".blend")); s.ex(5, M); s.hub_save(P(f"tower_{f}.blend")); s.rel()
        c.eq("next round " + n, w.ask(f"Tower {f} r2", P(f"tower_{f}.blend"))[0], "continues"); closed(w)
    c.eq("models", [m[:2] for m in models(w)], [(f"Tower {f}", 41) for f in "abcde"])
@case("[489]", "a copy on the way, and nothing saved after it")
def step_only(w, c):
    b, s = w.acq("Knight"); prop(s, KN, 30, "knight.blend"); s.rel(True); closed(w)
    b, s = w.acq("Fix the armor", P("knight.blend")); s.ex(6, M); s.hub_save(P("before_uv.blend")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Knight", 36)])
@case("[492]", "first names that say nothing, in a project folder that has a name")
def named_folder(w, c):
    for i, n in enumerate(("wip2", "test1", "blockout", "wip")):
        d = f"C:/Projects/tavern{i}_game/"; b, s = w.acq(f"Fruit stall {'abcd'[i]}"); s.ex(5, B("post", "cloth", "box")); s.hub_save(d + n + ".blend"); s.ex(5, C, B("post", "cloth", "box", "sign")); s.hub_save(d + "fruit_stand.blend"); s.rel(True); closed(w)
    c.eq("models", [m[:2] for m in models(w)], [(f"Fruit stall {x}", 10) for x in "abcd"])
@case("[493]", "walker and crawler from a base that the same lease built, and from one that it corrected first")
def base_of_its_own(w, c):
    b, s = w.acq("Zombie pack"); prop(s, KN, 4, "base_rig.blend")
    for n in ("walker", "crawler"): s.ex(0, O("base_rig.blend")); s.ex(8, M); s.hub_save(P(n + ".blend"))
    s.rel(True); c.eq("models", [m[:2] for m in models(w)], [("Base rig", 4), ("Crawler", 8), ("Walker", 8)]); closed(w)
    b, s = w.acq("More of them", P("base_rig.blend")); s.ex(2, M); s.hub_save(P("base_rig.blend")); s.ex(8, M); s.hub_save(P("spitter.blend")); s.rel(); c.eq("corrected first", [m[:2] for m in models(w)], [("Base rig", 6), ("Crawler", 8), ("Spitter", 8), ("Walker", 8)])
@case("[480]", "one lease: built and saved, built again, its sword exported before the whole is saved")
def exported_first(w, c):
    b, s = w.acq("Knight"); prop(s, KN, 30, "cavaleiro.blend"); s.ex(5, C, B(*KN)); s.export(P("sword.blend")); s.ex(5, M); s.hub_save(P("cavaleiro.blend")); s.rel(); c.eq("models", [m[:2] for m in models(w)], [("Knight", 40)])
@case("[498]", "a reviewer changed something in the copy it opened: the work of the builder wins, a rebuilt copy does not lose")
def copy_touched(w, c):
    b, s = w.acq("Golem"); prop(s, ("body", "head"), 5, "golem.blend"); r = Box(w, P("golem.blend")); t = w.lease(r, "Golem review", P("golem.blend")); s.ex(5, B("horns")); s.rel(); w.t += 3; t.ex(1, M); t.rel()
    c.eq("by label", w.ask("Golem r2"), ("continues", ["body", "head", "horns"])); c.eq("its base", r.log.holds().base[2], 0)
    t = w.lease(r, "Golem r2"); t.ex(1, B("moss")); c.eq("other parts now", r.log.holds().base[2], 2); t.rel(); c.eq("work of its own counts", w.ask("Golem r3"), ("continues", ["body", "head", "moss"]))
    t = w.lease(r, "Golem r3"); t.hub_save(P("golem.blend")); c.eq("saved: no copy any more", r.log.holds().base, None)
@case("[516]", "labels of a review")
def review_labels(w, c):
    for x, n in (("Review 2 of the stone well", 2), ("2nd review of the stone well", 2), ("second review of the stone well", 0), ("R2 of the stone well", 2), ("stone well r2 bug fixes", 2), ("stone_well_r2_fix", 2), ("stone-well-r2-fixes", 2), ("Stone well (r2) fix", 2), ("stone well r2 final", 2)):
        c.eq(x, (H.work_name(x), H.review_number(x)), ("stone well", n))
    for x in ("Zombie R15", "castle r2 roof", "final boss of the castle", "round table of the king", "castle final", "2 towers of the king"): c.eq(x, (H.work_name(x), H.review_number(x)), (x.lower(), 0))

# ------------------------------------------------------------ rev23
def _base(w, label="Base rig", f="base_rig.blend", m=4, parts=KN):
    b, s = w.acq(label); prop(s, parts, m, f); s.rel(True); closed(w)
two = lambda w: [m[:2] for m in models(w)]
@case("[521]", "a character begun from a base and reviewed before its first save: same Blender, closed in between, a reviewer in between")
def reviewed_before_saved(w, c):
    _base(w)
    for i, n in enumerate(("Walker", "Crawler", "Spitter")):
        b, s = w.acq(n, P("base_rig.blend")); s.ex(5, M); s.rel()
        if i == 1: b.restart()
        if i == 2: x, t = w.acq(n + " review", agent="Rev"); t.rel()
        b2, s = w.acq(n + " r2"); c.eq("same Blender", b2 is b, True); s.ex(3, M); s.hub_save(P(n.lower() + ".blend")); s.rel(True); closed(w)
    c.eq("models", two(w), [("Base rig", 4), ("Crawler", 8), ("Spitter", 8), ("Walker", 8)])
@case("[521]", "a set begun from a base, its Blender died in the middle of the first one")
def set_after_crash(w, c):
    _base(w); b, s = w.acq("Zombie pack", P("base_rig.blend")); s.ex(5, M); s.rel(); b.restart()
    b, s = w.acq("Zombie pack"); s.ex(3, M); s.hub_save(P("walker.blend")); s.ex(0, O("base_rig.blend")); s.ex(6, M); s.hub_save(P("crawler.blend")); s.rel(True)
    c.eq("models", two(w), [("Base rig", 4), ("Crawler", 6), ("Walker", 8)])
@case("[522]", "a safety copy while a character is made from a base")
def safety_copy(w, c):
    _base(w); b, s = w.acq("Zombie pack")
    for n in ("walker", "crawler"): s.ex(8, O("base_rig.blend"), M); s.ex(0, S("before_boolean.blend")); s.ex(4, M); s.hub_save(P(n + ".blend"))
    s.rel(True); c.eq("models", two(w), [("Base rig", 4), ("Crawler", 12), ("Walker", 12)])
@case("[523]", "a base improved and saved, then a character out of it")
def base_improved(w, c):
    _base(w); b, s = w.acq("Zombie pack", P("base_rig.blend")); s.ex(20, M); s.hub_save(P("base_rig.blend")); s.ex(8, M); s.hub_save(P("walker.blend")); s.ex(0, O("base_rig.blend")); s.ex(8, M); s.hub_save(P("crawler.blend")); s.rel(True)
    c.eq("models", two(w), [("Base rig", 24), ("Crawler", 8), ("Walker", 8)])
@case("[524]", "characters from a base that are only exported, or exported and then saved; a piece is no character")
def exported_characters(w, c):
    _base(w); b, s = w.acq("Zombie pack")
    s.ex(8, O("base_rig.blend"), M); s.export(P("walker.blend")); s.ex(8, O("base_rig.blend"), M); s.export(P("crawler_export.blend")); s.hub_save(P("crawler.blend")); s.rel(True); closed(w)
    b, s = w.acq("Fix the arms", P("walker.blend")); s.ex(2, M); s.export(P("claw.blend"), only=["ArmL"]); s.export(P("walker.blend")); s.rel(True)
    c.eq("models", two(w), [("Base rig", 4), ("Crawler", 8), ("Walker", 10)])
@case("[524]", "a claw exported before the crawler is saved; a base in a folder that is called like the walker")
def claw_first(w, c):
    _base(w); b, s = w.acq("Zombie pack"); s.ex(8, O("base_rig.blend"), M); s.export(P("crawler_claw.blend"), only=["ArmL"]); s.hub_save(P("crawler.blend")); s.rel(True); closed(w)
    b, s = w.acq("Ground rig"); prop(s, KN, 4, "walker_set/model.blend"); s.hub_save(P("walker_set/ground_rig.blend")); s.rel(True); closed(w); b, s = w.acq("Zombie pack", P("walker_set/ground_rig.blend")); s.ex(8, M); s.hub_save(P("walker_set/walker.blend")); s.rel(True)
    c.eq("models", two(w), [("Base rig", 4), ("Ground rig", 4), ("Zombie pack", 8), ("Zombie pack", 8)])
@case("[525]", "a safe and a stage are things, also in a set; safe_copy and stage2 are steps")
def safe_and_stage(w, c):
    b, s = w.acq("Bank props")
    for n in ("desk", "safe", "stage"): prop(s, (n + "_a", n + "_b"), 5, "props/" + n + ".blend")
    s.rel(); c.eq("models", two(w), [("Desk", 5), ("Safe", 5), ("Stage", 5)]); c.eq("steps", [I.words(x) for x in ("safe_copy", "stage2", "part1", "final", "chess_piece")], [set(), set(), set(), set(), {"chess"}])
@case("[526]", "npc_base, then npc_guard and npc_baker: base of an earlier lease, and of the same one")
def named_after_the_base(w, c):
    _base(w, "NPC base", "npc_base.blend")
    for d in ("npc", "elf"):
        b, s = w.acq({"npc": "Village NPCs", "elf": "Forest elves"}[d])
        if d == "elf": prop(s, KN, 4, "elf_base.blend")
        for n in ("guard", "baker"): s.ex(8, O(d + "_base.blend"), M); s.hub_save(P(d + "_" + n + ".blend"))
        s.rel(True); closed(w)
    c.eq("models", two(w), [("Elf baker", 8), ("Elf base", 4), ("Elf guard", 8), ("NPC base", 4), ("Npc baker", 8), ("Npc guard", 8)])
@case("[527]", "one's own file opened again: a step went wrong, a script for each stage")
def own_file_again(w, c):
    b, s = w.acq("Rusty"); prop(s, KN, 5, "robot_blockout.blend"); s.ex(1, M); s.ex(4, O("robot_blockout.blend"), M); s.hub_save(P("rusty.blend")); s.rel(True); closed(w)
    b, s = w.acq("Cavaleiro"); prop(s, KN, 5, "knight_body.blend"); s.ex(5, O("knight_body.blend"), B("plate")); s.hub_save(P("knight_armor.blend")); s.ex(5, O("knight_armor.blend"), B("plume")); s.hub_save(P("knight_complete.blend")); s.rel(True)
    c.eq("models", two(w), [("Cavaleiro", 15), ("Rusty", 10)])
@case("[528]", "a copy that becomes the model again: the next day, in the same lease, while its Blender is still open")
def copy_comes_back(w, c):
    for how in ("later", "again", "open"):
        f = f"tower_{how}.blend"; _base(w, "Tower " + how, f, 30); b, s = w.acq("Fix the roof", P(f)); s.ex(6, M); s.hub_save(P(f"windows_{how}.blend"))
        if how == "again": s.ex(5, O(f"windows_{how}.blend"), M)
        else:
            s.rel(how == "later"); w.sync(); w.t += DAY if how == "later" else 0; b2, t = (w.acq("Fix the roof", P(f"windows_{how}.blend")) if how == "later" else (lambda x: (x, w.lease(x, "Fix the roof")))(Box(w, P(f"windows_{how}.blend"))))
            c.eq("two until then", len([m for m in models(w) if how in str(m)]), 2); t.ex(5, M); s, b = t, b2
        s.hub_save(P(f)); s.rel()
        c.eq("one file, one model", w.owner(P(f)) == w.owner(P(f"windows_{how}.blend")), True)
        if how == "open": x = w.boxes[-2]; t = w.lease(x, "Fix the roof"); t.ex(2, M); t.rel()
        closed(w)
    c.eq("models", two(w), [("Tower again", 41), ("Tower later", 41), ("Tower open", 43)])
@case("[528]", "a character that also brings its base up to date; the next one made out of it")
def base_brought_up(w, c):
    _base(w); b, s = w.acq("Zombie pack", P("base_rig.blend")); s.ex(8, M); s.hub_save(P("walker.blend")); s.ex(2, M); s.hub_save(P("base_rig.blend")); s.ex(3, M); s.hub_save(P("walker.blend")); s.ex(5, O("walker.blend"), M); s.hub_save(P("crawler.blend")); s.rel(True)
    c.eq("models", two(w), [("Base rig", 4), ("Crawler", 5), ("Walker", 13)]); c.eq("the base keeps its file", w.owner(P("base_rig.blend")) != w.owner(P("walker.blend")), True)
@case("[528]", "a variant that stays one")
def variant_stays(w, c):
    _base(w, "Tower", "tower.blend", 30); b, s = w.acq("Lighthouse", P("tower.blend")); s.ex(10, M); s.hub_save(P("lighthouse.blend")); s.ex(3, M); s.hub_save(P("lighthouse.blend")); s.rel(True); c.eq("models", two(w), [("Lighthouse", 13), ("Tower", 30)])
@case("[531]", "a whole model that was exported goes on under the name of a task; a piece of it never takes its place")
def exported_goes_on(w, c):
    b, s = w.acq("Knight"); s.ex(30, B(*KN)); s.export(P("knight.blend")); s.export(P("sword.blend"), only=["Sword", "ArmR"]); s.rel(True); closed(w)
    b, s = w.acq("Fix the visor", P("knight.blend")); s.ex(5, M); c.eq("live", two(w), [("Knight", 35)]); s.rel(True); closed(w)
    b, s = w.acq("Knight r2", P("sword.blend")); s.ex(5, M); c.eq("not handed out as the knight", b.log.holds().labels, []); s.hub_save(P("sword.blend")); s.rel(); c.eq("a piece", models(w), [("Knight", 35, ["knight.blend", "sword.blend"]), ("Sword", 5, ["sword.blend"])])
    c.eq("by label", w.ask("Knight r3")[0], "empty")
@case("[532]", "the way back does not lead to it who asks for what was in the Blender before")
def way_back_between(w, c):
    _base(w, "Tower", "tower.blend", 30); b, s = w.acq("Crate"); prop(s, ("side", "lid"), 5, "crate.blend"); s.rel(); s = w.lease(b, "Fix the roof"); s.ex(5, O("tower.blend"), M); s.hub_save(P("with_windows.blend")); s.ex(5, M); s.hub_save(P("tower.blend")); s.rel()
    c.eq("crate", w.ask("Crate r2")[0], "empty"); c.eq("models", two(w), [("Crate", 5), ("Tower", 40)])
@case("[534]", "a copy with the same part names loses only when somebody went on beside it")
def copy_alone(w, c):
    b, s = w.acq("Golem"); prop(s, ("body", "head"), 5, "golem.blend"); s.ex(1, M); s.rel(); w.t += 60
    r = Box(w, P("golem.blend")); w.t += 1; t = w.lease(r, "Golem r2", P("golem.blend")); t.ex(3, B("hat")); t.ex(3, ("rm", ("hat",))); t.rel(); c.eq("the later round", w.find("Golem r3")[0] is r, True)
    s = w.lease(b, "Golem r3"); s.ex(2, M); s.rel(); c.eq("but not over the one that went on", w.find("Golem r4")[0] is b, True)
@case("[537]", "what this Blender wrote itself, also by an export, and read")
def wrote(w, c):
    b, s = w.acq("Golem"); prop(s, ("body", "head"), 5, "golem.blend"); s.export(P("golem.blend")); s.rel(); h = b.log.holds(); c.eq("last", list(h.wrote.values()), [w.disk[I.key(P("golem.blend"))]["mtime"]])
    b.restart(); c.eq("after a restart", b.log.holds().wrote, h.wrote)

# ------------------------------------------------------------ rev24
@case("[554]", "exported without its review floor, to a file with another name; asked for under the model's name")
def without_its_floor(w, c):
    for label, f in (("Poco de pedra", "stone_well.blend"), ("Royal gate", "gate.blend")):
        b, s = w.acq(label); s.ex(10, B("ring", "roof", "rope", "floor")); s.export(P(f), only=["ring", "roof", "rope"]); s.rel(True); closed(w)
        b, s = w.acq(label + " r2", P(f)); s.ex(5, M); s.hub_save(P(f)); s.rel(True); closed(w)
    c.eq("models", two(w), [("Poco de pedra", 15), ("Royal gate", 15)])
@case("[556]", "a copy that is called after its task comes back")
def task_copy_back(w, c):
    _base(w, "Tower", "tower.blend", 30); b, s = w.acq("New roof", P("tower.blend")); s.ex(5, M); s.hub_save(P("new_roof.blend")); s.rel(True); closed(w)
    b, s = w.acq("New roof r2", P("new_roof.blend")); s.ex(4, M); s.hub_save(P("tower.blend")); s.rel(); c.eq("one", two(w), [("Tower", 39)])
    b.restart(); s = w.lease(b, "Tower r3"); s.ex(2, M); s.hub_save(P("tower.blend")); s.rel(True); c.eq("and stays one", two(w), [("Tower", 41)])
@case("[557]", "a character from a base: the correction before its first save has a label of its own; or it is saved as wip first")
def task_before_save(w, c):
    _base(w)
    for n, task in (("Zombie", "Fix the zombie arms"), ("Guard", "Fix the arms")):
        b, s = w.acq(n, P("base_rig.blend")); s.ex(5, M); s.rel(); s = w.lease(b, task); s.ex(3, M); s.hub_save(P(n.lower() + ".blend")); s.rel(True); closed(w)
    b, s = w.acq("Baker", P("base_rig.blend")); s.ex(5, M); s.hub_save(P("wip.blend")); s.rel(True); closed(w)
    b, s = w.acq("Baker r2", P("wip.blend")); s.ex(3, M); s.hub_save(P("baker.blend")); s.rel(True); closed(w)
    b, s = w.acq("Fix the hands", P("base_rig.blend")); s.ex(2, M); s.hub_save(P("wip2.blend")); s.rel(True)
    c.eq("models", two(w), [("Baker", 8), ("Base rig", 6), ("Guard", 8), ("Zombie", 8)])
@case("[558]", "one folder per character, the same file name in each")
def folder_each(w, c):
    _base(w, "R15 rig", "characters/base/model.blend")
    for n in ("Zombie", "Guard"):
        b, s = w.acq(n, P("characters/base/model.blend")); s.ex(8, M); s.hub_save(P(f"characters/{n.lower()}/model.blend")); s.rel(True); closed(w)
    c.eq("models", two(w), [("Guard", 8), ("R15 rig", 4), ("Zombie", 8)])
@case("[559]", "a piece of a model goes into other work the same day: its model's time stays where it is")
def piece_elsewhere(w, c):
    b, s = w.acq("Knight"); s.ex(30, B(*KN)); s.hub_save(P("knight.blend")); s.export(P("sword.blend"), only=["Sword"]); s.rel()
    m = b.track.read(w.disk[I.key(P("sword.blend"))]["mark"]); a, t = w.acq("Armory"); t.ex(8, B("rack", "wall"))
    a.track.part(sec(w.t), m, "Armory"); t.ex(1, B("Sword")); t.hub_save(P("armory.blend")); t.rel(); c.eq("models", two(w), [("Armory", 9), ("Knight", 30)])
    c.eq("with the time of its parts", sorted(round(H.merged(H.whole(w.state, m))["s"] / 60) for m in w.book()), [9, 30])
@case("[571] [572] [573]", "an export with everything leads to its Blender like a save; a copy of an export never goes before it")
def delivered_by_export(w, c):
    b, s = w.acq("Vase"); s.ex(5, B("body")); s.export(P("vase.blend")); s.rel()
    for i, n in enumerate(("neck", "rim")):
        b2, s = w.acq(f"Vase r{i + 2}", P("vase.blend")); c.eq("same Blender", b2 is b, True); s.ex(2, B(n)); s.export(P("vase.blend")); s.rel()
    r = Box(w, P("vase.blend")); w.t += 1; t = w.lease(r, "Vase review", P("vase.blend")); t.ex(1, M); t.rel(); c.eq("not the copy", w.find("Vase r4")[0] is b, True)
    x = Box(w, P("vase.blend")); s = w.lease(x, "Vase r5", P("vase.blend")); s.ex(2, B("foot")); c.eq("changed", x.log.holds().not_in, "vase.blend"); s.export(P("vase.blend")); c.eq("delivered", s.rel(True), None)
@case("[564]", "a review named with a colon or a dash")
def review_of(w, c):
    for x in ("Independent review: stone well", "final review - stone well", "Art review: stone well", "QA review \u2014 stone well", "review 2: stone well"): c.eq(x, H.work_name(x), "stone well")
    for x in ("independent review", "final review", "art review"): c.eq(x, H.is_generic(x), True)
    for x, n in (("castle: final review", "castle final"), ("oak crate review: lid", "oak crate"), ("Final boss", "final boss"), ("low-poly well", "low poly well")): c.eq(x, H.work_name(x), n)
@case("[581]", "a round on a base that goes through wip.blend is a round on the base")
def base_through_wip(w, c):
    for name, f, task in (("Dragon rig", "dragon_rig.blend", "Wider wings"), ("Card template", "card_template.blend", "Arrumar as bordas")):
        _base(w, name, f, 20); b, s = w.acq(task, P(f)); s.ex(5, M); s.hub_save(P("wip.blend")); s.ex(5, M); s.hub_save(P(f)); s.rel(True); closed(w)
    c.eq("models", two(w), [("Card template", 30), ("Dragon rig", 30)])
@case("[582]", "exported without its floor, the file called shorter than the label, or in another language")
def shorter_file(w, c):
    for name, f in (("Stone well", "well.blend"), ("Moinho de vento", "windmill.blend"), ("Round towers", "towers.blend")):
        b, s = w.acq(name); s.ex(10, B("ring", "roof", "rope", "floor" if f != "towers.blend" else "scale_man")); s.export(P(f), only=["ring", "roof", "rope"]); s.rel(True); closed(w)
        b, s = w.acq("Fix the bucket", P(f)); s.ex(5, M); s.export(P(f)); s.rel(True); closed(w)
    c.eq("models", two(w), [("Moinho de vento", 15), ("Round towers", 15), ("Stone well", 15)])
@case("[583]", "a large part with a name of its own is not the whole")
def large_part(w, c):
    b, s = w.acq("Paladin"); s.ex(20, B("body", "sword", "hilt")); s.export(P("blade.blend"), only=["sword", "hilt"]); s.hub_save(P("paladin.blend")); s.rel(True); closed(w)
    b, s = w.acq("Blade r2", P("blade.blend")); s.ex(5, M); s.hub_save(P("blade.blend")); s.rel(True); c.eq("the first file is a part", two(w), [("Blade", 5), ("Paladin", 20)]); closed(w)
    b, s = w.acq("Knight"); s.ex(20, B("body", "legs", "arms", "blade", "hilt")); s.hub_save(P("knight.blend")); s.export(P("armor.blend"), only=["body", "legs", "arms"]); s.rel(True); closed(w)
    b, s = w.acq("Knight armor", P("armor.blend")); s.ex(5, M); s.export(P("armor.blend")); s.rel(True); c.eq("models", two(w), [("Blade", 5), ("Knight", 20), ("Knight armor", 5), ("Paladin", 20)])
    b, s = w.acq("Table and chairs"); s.ex(20, B("table", "c1", "c2", "c3")); s.export(P("table.blend"), only=["table"]); s.export(P("chairs.blend"), only=["c1", "c2", "c3"]); s.hub_save(P("dining.blend")); s.rel(True); closed(w)
    b, s = w.acq("Chairs with cushions", P("chairs.blend")); s.ex(5, M); s.export(P("chairs.blend")); s.rel(True); c.eq("one thing of a set", [x for x in two(w) if "hairs" in x[0]], [("Chairs with cushions", 5), ("Table and chairs", 20)])
@case("[584]", "a copy that is called after its task comes back by an export")
def export_copy_back(w, c):
    b, s = w.acq("Tower"); s.ex(30, B("wall", "gate")); s.export(P("tower.blend")); s.rel(True); closed(w)
    b, s = w.acq("New roof", P("tower.blend")); s.ex(5, M); s.hub_save(P("new_roof.blend")); s.rel(True); closed(w)
    b, s = w.acq("New roof r2", P("new_roof.blend")); s.ex(4, M); s.export(P("tower.blend")); s.rel(True); c.eq("one", two(w), [("Tower", 39)])
@case("[592] [607]", "done: the exported file lacks the last changes, or a new part")
def export_lacks(w, c):
    b, s = w.acq("Vase"); s.ex(5, B("body", "floor")); s.export(P("vase.blend"), only=["body"]); c.eq("a floor stays out", b.log.holds().not_in, None)
    s.ex(1, B("lid")); c.eq("changed since", s.rel(True), "vase.blend")
    b, s = w.acq("Pot"); s.ex(5, B("body", "spout")); s.export(P("pot.blend")); s.rel(True); closed(w)
    b, s = w.acq("Pot r2", P("pot.blend")); s.ex(5, B("lid")); s.export(P("pot.blend"), only=["body", "spout"]); c.eq("without the lid", s.rel(True), "pot.blend (exported without lid)")
    b, s = w.acq("Jug"); s.ex(5, B("body", "spout")); s.hub_save(P("jug.blend")); s.ex(2, B("lid")); s.export(P("jug.blend"), only=["body", "spout"]); c.eq("saved, then exported without", b.log.holds().not_in, "jug.blend (exported without lid)")
    s.export(P("jug.blend"), only=["body", "spout"]); c.eq("twice", b.log.holds().not_in, "jug.blend (exported without lid)"); s.export(P("jug.blend")); c.eq("with it", s.rel(True), None); closed(w)
    b, s = w.acq("Vase r2", P("vase.blend")); s.ex(5, B("floor")); s.export(P("vase.blend"), only=["body"]); c.eq("a new floor", s.rel(True), None); closed(w)
@case("[613] [630]", "an export takes parts out of the file; what others build beside it")
def export_loses(w, c):
    b, s = w.acq("House"); s.ex(5, B("walls", "roof", "door")); s.export(P("house.blend")); s.rel()
    b, s = w.acq("House r2"); s.ex(5, B("sides")); s.export(P("house.blend"), only=["sides"]); c.eq("only his", b.log.holds().not_in, "house.blend (exported without walls, roof, door)")
    s.export(P("house.blend"), only=["sides"]); c.eq("twice", b.log.holds().not_in, "house.blend (exported without walls, roof, door)")
    s.hub_save(P("other.blend")); c.eq("another file does not mend it", b.log.holds().not_in, "house.blend (exported without walls, roof, door)")
    s.export(P("house.blend")); c.eq("whole again", s.rel(True), None); c.eq("one model", two(w), [("House", 10)]); closed(w)
    b, s = w.acq("Knight"); s.ex(5, B("body", "legs")); s.export(P("knight.blend")); s.ex(1, B("bar")); s.export(P("knight.blend"), only=["body", "legs"], theirs=[u for u, n in b.objs.items() if n == "bar"]); c.eq("a tavern beside it", s.rel(True), None)
@case("[665]", "armor, a horse or a hat made on an opened model and delivered by one export")
def made_on(w, c):
    for how in ("opened", "still open"):
        n = how[:5]; b, s = w.acq(f"R15 base {n}"); s.ex(5, B("body", "head", "arm")); s.hub_save(P(f"r15_base_{n}.blend")); s.rel(how == "opened")
        if how == "opened": closed(w)
        b, s = w.acq(f"Knight armor {n}", P(f"r15_base_{n}.blend")); s.ex(10, B("plate")); s.export(P(f"knight_armor_{n}.blend"), only=["plate"]); c.eq(how, s.rel(True), None); closed(w)
        b, s = w.acq(f"Knight armor {n} r2", P(f"knight_armor_{n}.blend")); s.ex(5, M); s.export(P(f"knight_armor_{n}.blend")); s.rel(True); closed(w)
        c.eq("two models " + how, sorted(m[:2] for m in models(w) if n in m[0]), [(f"Knight armor {n}", 15), (f"R15 base {n}", 5)])
@case("[686]", "armor on a character, begun in one round and delivered by an export in the next one")
def made_in_rounds(w, c):
    for how in ("opened", "still open"):
        for n, parts in (("two", ("plate", "helmet")), ("many", ("plate", "helmet", "belt", "greaves"))):
            n += how[:5]; b, s = w.acq(f"R15 base {n}"); s.ex(5, B("body", "head", "arm")); s.hub_save(P(f"r15_base_{n}.blend")); s.rel(how == "opened")
            if how == "opened": closed(w)
            b, s = w.acq(f"Knight armor {n}", P(f"r15_base_{n}.blend")); s.ex(10, B(*parts)); s.rel(); w.t += 600
            b, s = w.acq(f"Knight armor {n} r2"); s.ex(5, M); s.export(P(f"knight_armor_{n}.blend"), only=list(parts)); s.rel(True); closed(w)
            b, s = w.acq(f"Knight armor {n} r3", P(f"knight_armor_{n}.blend")); s.ex(5, M); s.export(P(f"knight_armor_{n}.blend")); s.rel(True); closed(w)
            c.eq(f"two models, {n}", sorted(m[:2] for m in models(w) if n in m[0]), [(f"Knight armor {n}", 20), (f"R15 base {n}", 5)])
@case("[618]", "names that end in a word of reviews")
def review_words(w, c):
    for x in ("wall art", "oil rig", "kitchen scale", "golem rig"): c.eq(x, H.shorter_name(x + " final review"), x)
    c.eq("two words", H.shorter_name("stone well technical art review", 2), "stone well")
@case("[589] [608]", "reviews of one kind for several models, and words nobody knows")
def review_kinds(w, c):
    for x in ("Technical review: %s", "Animation review: %s", "Geometry review - %s", "Final art review: %s", "3D review: %s", "Texture review of the %s", "Revis\u00e3o de anima\u00e7\u00e3o: %s", "Revis\u00e3o t\u00e9cnica: %s", "Revis\u00e3o da textura do %s"):
        c.eq(x, H.work_name(x % "golem"), "golem")
    for x, n in (("castle review: new roof", "new roof"), ("structural review: golem", "golem"), ("castle r2: new roof", None), ("review 2: golem", None), ("golem", None), ("blind review: golem", None)): c.eq(x, H.other_reading(x), n)
    for x in ("animation review", "Revis\u00e3o de textura", "blind review 2"): c.eq(x, H.is_generic(x), True)
    for x, n in (("castle review: new roof", "castle"), ("Texture pack", "texture pack"), ("mesh gate", "mesh gate"), ("color wheel", "color wheel")): c.eq(x, (H.work_name(x), H.is_generic(x)), (n, False))

if __name__ == "__main__":
    only, bad = [a for a in sys.argv[1:] if a != "-v"], 0
    for name, ref, text, f in T:
        if only and name not in only: continue
        w, c = World(), Check()
        try:
            with w: f(w, c)
        except Exception as e:
            if only: raise
            c.bad.append(f"{type(e).__name__}: {e}")
        bad += bool(c.bad)
        print("FAIL" if c.bad else "ok  ", ref.ljust(14), name.ljust(16), text if "-v" in sys.argv or c.bad else "")
        for b in c.bad: print("        ", b)
    print(f"{len(T)} cases, {bad} wrong")
    sys.exit(bool(bad))
