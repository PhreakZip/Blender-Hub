# Blender Hub — architecture, guarantees and limits

## Why
A typical Blender MCP add-on gives one AI client one Blender. Its command queue runs on Blender's main thread, so a Blender executes one command at a time, and nothing tracks who owns what. With several agents that means:
- no real parallelism (one Blender),
- silent overwrites when two agents touch the same scene,
- no identity, no reservation, no recovery when an agent disappears.

Measured on Blender 5.3 (20 cores, 32 GB): a modeling step takes ~15–70 ms while an agent thinks 10–60 s between steps, so **Blender CPU is not the bottleneck**. The value of the hub is isolation, ownership, recovery and two tools that remove whole rounds of agent conversation: `hub_measure` (fit parts without asking the other agent for coordinates) and `hub_turntable` (12-angle review in one call and one image).

## Processes
```
MCP client (Claude Desktop/Code, Cursor...) --stdio--> hub.py (MCP server, stateless)
                                                       |  TCP 127.0.0.1, one JSON line per request
                        +------------------------------+-------------------------------+
                        v                              v                               v
          worker "w0" (blender -b, port 9881)  worker "w1" (shared scene)     "_render" (shared render worker)
                        ^                              ^
                        +---- live model (blobs) ------+---- app/server.py <--HTTP 127.0.0.1-- app window (Edge, WebGL2)
```
- **`worker.py`** runs inside Blender. A network thread accepts connections and answers `ping` / `status` / `check_token` itself (never blocked by a long job). Everything that touches `bpy` goes through a queue served on Blender's main thread: a blocking loop in background mode, or a `bpy.app.timers` tick (≤ 30 ms of queue per tick) in window mode.
- **`hub.py`** is both a library and an MCP stdio server. It holds no session state: identity is the lease token passed by the agent, so several conversations sharing one MCP process stay separate and a server restart locks nobody out. The worker registry lives in `%LOCALAPPDATA%\blender-hub\registry.json`, written atomically under an `msvcrt` lock.

## Identity and leases
- Every request carries the worker's **secret** (from the registry). Keys starting with `_` from outside are dropped.
- `lease` returns a **token**. `exclusive` = alone; `shared` = several participants, each with its own TTL. A token with a request queued or running never expires mid-job; each command renews it. Expired tokens get an explicit `your lease expired`.
- The first use of an **agent** name returns an **`agent_key`** (only its hash is stored, persisted next to the autosaves). Resuming the name after the lease ended requires the key. A lost key can be renewed by the token that still uses the agent (`hub_agent_key`) or reissued by an exclusive lease; reissues are recorded and shown to the old key's holder.

## Ownership and violation detection
- Each agent works in `Agent_<name>` (`hub_owner` custom property). Whatever came from the opened `.blend` is owned by `"base"` (exclusive leases own it).
- Before and after each scene-changing command the worker hashes everything owned by others: per-channel transforms (animated channels excluded, NLA included), mesh topology and all generic attributes (UV, colors, creases… not selection), vertex groups and weights, shape keys, pose bones, curves, modifiers (including Geometry Nodes inputs on 4.x and 5.x), constraints, custom properties, materials with every node, node group and color ramp, and collections (owner, link in scene, contents, visibility).
- A difference becomes a `violation` in the response and a `notice` delivered to the owner on their next call. There is **no undo** in background Blender: the rotating autosaves are the way back.
- Cost: ≈ 45 ms per command with 20k vertices owned by others, ≈ 160 ms with 150k.

## Watchdog and stuck workers
- `hub_exec` has a timeout enforced by a watchdog thread that raises an async exception in the main thread **only while the agent's code is on the stack** (generation counter + frame check), re-sent every second if the code swallows it. No per-line tracing cost.
- C-level calls (a huge boolean, `time.sleep`) cannot be interrupted. `hub_kill_worker` kills the process (after verifying it is really that `blender.exe` by image name and creation time) when the caller holds the only lease, or when the running job is past its own deadline + grace. The worker comes back from its newest autosave.

## Pool, lifecycle and archives
- `hub_acquire` reuses a worker with no lease, no owned collections and the same `gui` mode, or starts a new one within the limit and the free-RAM floor.
- Background workers exit after 2 h with no lease and no command, saving first. Autosaves run ~5 s after a change (at most a fifth of the time on slow saves) and rotate (20 kept). Pixels that only exist in memory (painted or generated images, or files deleted or overwritten after loading) are written first, each version once, to `images/<content hash>.npy`; `<file>.blend.images.json` lists what that autosave needs. A failed autosave, also when only an image could not be written, is retried with a growing pause and reported to the agent as a `warning`. `hub_save` keeps such images in `<file>.images/` next to the file, for the next worker that opens it.
- When the pool is full, the idle worker unused for the longest is **recycled**. Windows are never recycled. Its autosaves and keys move to `autosave/<name>-<date>/` and a record goes to `recycled.json`. The same archiving happens whenever a worker name is reused after an idle exit or a crash.
- Archiving is verified. It tries a rename with retries, then a copy whose `.blend` list is compared to the original. If neither works, the worker is not recycled and no worker starts under that name.
- A returning agent with an old token gets `was RECYCLED at ... archived in ...`, and `hub_restore_archive` brings the work back with its keys.

## Shared render worker
- A Blender process never gives back the memory of its first GPU render (~2 GB after an EEVEE sheet), so background workers do not render: `render_begin` validates the request, saves a copy of the scene (plus unsaved images) into `jobs/<id>/`, the `_render` worker opens it and runs the same `_turntable_render`, and `render_commit` stores the result in the owner, which keeps the unchanged-sheet cache.
- `_local_reason` lists what a file copy would not reproduce exactly (window workers, Cycles, several scenes or view layers, unbaked simulations, unkeyed edits on animated values, NLA, scripted drivers, handlers registered by scripts, linked libraries, missing fonts, tiled or movie images with unsaved pixels). Those render in the owner, as does everything when the render worker fails twice.
- Every picture is taken in a copy of the scene that holds only the targets (with `isolate=false` or `hub_screenshot`, what is visible): settings are forced there, hidden targets are linked there, and what is only the source of an instance is not there, so it is drawn by its instances alone. The copy is removed afterwards; only object flags, unkeyed edits and the frame of animated objects have to be put back. A copied scene would start an unbaked rigid body world or emitter again, so what those moved, and what follows it, is drawn as still copies placed where the job's own scene has them (thousands of particles as one object that instances them); everything else is linked as it is. A hidden object whose simulated state is not known is named in `warning`. In a timeline, drivers that read the scene read the copy, and with script handlers both scenes play. A target asked for by collection leaves out cutters shown as wire, hidden objects that are instanced elsewhere in it, and the hidden helpers of a part (cutter, deform cage, dense model it is wrapped to), told by being more hidden than the part. Blender forgets closed eyes when their collection is excluded: a cutter with a material (or without, when the part it cuts has none either) is then drawn, and one that is left out is named too, both in `warning`. A kit is drawn as renders draw it, also where it is hidden only in the viewport. Without a target, only what is seen is drawn (in a timeline also what appears later); if nothing is seen, everything is, and `warning` says so.
- The render worker only accepts render jobs, with its own secret, is not listed in the pool, and exits after 180 s idle. A sheet waiting in its queue never gets it killed; only a sheet past its own time limit does.

## Live model and app
- `live_export.py` turns the evaluated scene into a manifest (nodes, matrices, materials) plus content-addressed blobs: geometry (`g_…`) and images (`t_…`). Only new blobs travel, each one once; the app keeps them on disk. A command that changes nothing publishes nothing.
- It runs on Blender's main thread after the command's reply was sent, or inside `refresh()`, and only while the app watches (a 35 s lease renewed by its long poll). An error there is recorded and shown in the app; it never reaches the agent's command.
- Every node has a unique id (instances include their instancer), invalid numbers are replaced and the object is named in the app, and images painted twice within a second are read again. Limits: 1 M triangles per mesh, 2 M for all different meshes, 8 M and 6,000 nodes with instances; what is left out is listed in the app.
- Materials: the Principled inputs are followed back to an image, a constant, a vertex color or a simple tint/mix, with the UV map or attribute each slot names. Where an input is more than that over images (a mask through a ramp or math, a mix inside a mix, hue, levels, channels), `live_paint.py` computes it with numpy, node by node, into one picture of at most 1024 px. It works in strips of 48 rows and starts no new picture after 0.3 s, so a command waits a few hundredths of a second (a few tenths with 4K images packed in the .blend, which are read again to see whether they changed; EXR and 16-bit TIFF files take longer the first time, each about 0.2 s at 1K, 0.8 s at 2K and 2 s at 4K); the rest follows in the next passes, and until then the material keeps the picture it had. A picture is kept until something it depends on changes. Files are decoded aside (`imbuf`), so the images of the .blend stay loaded or not loaded, as they were. What needs the surface or a pattern (noise, ambient occlusion, fresnel, curves, groups) counts as its usual or mean value and is marked `approx`; so is a tree with vertex colors, two UV maps, an image set to *Clip*, or images that repeat in ways no single tile holds, which falls back to its nearest image or color. `cover` is what a glow mixed over a surface hides of it.
- `app/server.py` (standard library only) is one process per state folder: it polls the registry, relays blobs and keeps finished jobs. It exits within about 40 s after its window closes and keeps its address, so a window that outlived it reconnects. The page is static files with a strict CSP and no external requests.
- A client installed from the Microsoft Store virtualises `%LOCALAPPDATA%` for its children, so the hub writes the real state path to `app/launcher.json` for `BlenderHub.exe`, which the user starts from outside.

## Window mode
- Optional for the MCP tools (`gui=true`, or `BLENDER_HUB_GUI_DEFAULT=1`): each session gets its own Blender window. The Python API defaults to background. Windows never idle-exit and are never recycled, so they have their own cap (`BLENDER_HUB_MAX_WINDOWS`, 10); the mode is stored in `autosave/<name>/meta.json` so restart, kill and restore keep it (modes written before 0.15, when every session got a window, are ignored).
- The UI is protected in four ways:
  - the user's Edit/Sculpt mode is exited before agent commands;
  - an autosave runs ~5 s after any change, including manual edits, but not during playback or selection-only changes;
  - closing through the hub skips the "Save?" prompt, while the window's X keeps it;
  - the user's selection is restored after `hub_view`.

## Live panel and modules
- Window workers register a `POST_PIXEL` draw handler on every 3D view that prints `_overlay_lines()` (the same data the network thread returns in `status.overlay`): leases, the agents bound to them, the running command and each agent's last activity. The timer tick redraws the 3D views once a second so the clocks move.
- What each agent is doing lives in `AGENT_INFO` (memory only): `task` from `hub_note`, `step` from `note=` on agent-bound commands, and, for exec/claim, `last_change` + `stats` computed by comparing a cheap signature of the agent's own collection (type, vertex/face counts, `matrix_basis`, data name, modifier count) before and after the command.
- `BLENDER_HUB_MODULES` files are executed into their own dicts and injected into each `hub_exec` namespace by name; they are re-executed when the file's mtime changes.

## Measure
- Samples are vertices plus points along every edge (spacing `tol`, default 0.02, widened before allocating for huge meshes), from both sides, against the other object's BVH.
- Penetration candidates are confirmed by 3-direction ray parity on a random sample; open meshes report `manifold: false`.
- `delta_a_to_b` (point on B − point on A) is `None` when the objects penetrate.

### A rig in motion (`moves`)
`rig_test.py`, loaded on first use, runs in the job's own Blender.
- **Parts** are the faces each bone carries. Loose parts whose weights are all 1 are solids: their shape is built once, and a pose is judged once per *relative* placement of two solids, however many poses repeat it. Skin shared by two bones is a part `A~B`, tested against everything except A and B; two skins that share a bone (both thighs and the hips) are tested without the faces around their common edge. Faces of one bone are never tested against each other.
- **Depth** is the larger of (a) per flat face the contact lies on, the smaller of how far edges go in and how wide the mark is in that plane (so a beam lying 0.003 inside a plate is 0.003 deep, and a rod through a thin sheet as deep as the rod is wide), and (b) how far vertices are inside a closed piece. A piece entirely inside another counts, unless it was already inside at rest. A crossing must also survive one of the parts being made thinner by the tolerance: faces that only slide in one plane do not (`light`).
- **Fits:** what touches at rest is remembered per pair of loose parts, with its depth and its zone in both parts. It counts only when it gets deeper by more than twice the tolerance (0.3% of the model's size) or appears outside that zone. Neighbours (parent and child, or bones that meet at a joint of a flat export rig) may sink into each other a little, around the axis they turn about, as far as the inner corner of two blocks reaches at that angle (`joint`); what a move along that axis pushes in, or a part that was in the open and is now whole in the other one, is a crossing (the head of a screw). A sunk lever leans freely only about a pivot at the surface it goes through: with a pivot above it, its foot ploughs through the other part. "Neighbours that touch" is measured, so a gap of a few percent gives the same answer as none.
- **Housed:** a loose part that is mostly inside another one at rest (a rod in its cylinder, a lever under a canopy, anything in a room) is judged only by what comes through the surface.
- **Holes:** where a part goes through the surface of another one at rest, it has a hole: the space it filled there, just below the surface. While the part slides along that hole, contact where it already was is not counted and contact anywhere else is, so the bar of a handle with two legs does not follow them in. When it comes out, what was inside at rest may be wider than the hole (a spike); when it also turns, the hole is as wide as its farthest mark. A twisted bar or a drill fits its hole at another angle too, when all of the section does. A rod that leans may slide along itself or square to the face it goes through. Closed solids of one mesh that share a face (the bands of a rod) are one part; those that only overlap or touch are judged each for itself. What went in without fitting (a head, a cap, a floor plate) is a crossing even when nothing touches the surface any more. A part that shows nothing outside has one hole: the surface it is level with, or the end that is nearest along its way; one that shows on one side and is level on the other comes out of both. The rule needs one whole end inside; going deeper is told in `slides`.
- **Past an edge:** a part that moves without turning and meets a side of the other one that it did not touch at rest is told in `past_edge`, not as a fault.
- **Hidden:** a crossing whose every point lies inside a third solid is told in `hidden`, not as a fault, when that solid touches one of the two at rest or one of them goes through its surface. Every loose solid counts for itself, those of the same mesh too (a door frame of three boxes). A place on the very surface of what covers it is hidden only when nothing is open around it. A shell with both parts inside, or with one inside that does not touch it, or most of it and it only comes out where it is sunk in the other (a room, a canopy, a helmet), hides nothing, and neither does a see-through material. What was in the open at rest and went in whole (a head on its stem, a key cap, a hand: every corner of it is inside now) is never hidden, except neighbours where the turn about their joint took it in (bolts on the inside of an elbow): then the joint may also have shifted a little, by less than the part is thick.
- **Hinges:** when neighbours that touched come apart, it is `opens` if they turn about a pivot no farther from each than half its thickness or a tenth of its width, and otherwise the fault `open`.
- **Reach:** meshes that are not attached to the rig are tested when they lie within 1.2 times the model's size (plus the shift asked for). If the model gets farther than that, or reaches a mesh too heavy to test, `cut` says so.
- **Sampling:** 5 points per range (every key and mid-key of an action), more where the fastest vertex moves over 2% of the model per step, then bisection to 0.5° for the clear range. A spin turns only the spinning parts. A coarse picture of both parts around the axis (32 cells of radius, 1° of angle) says at which angles they can touch; those are tested exactly, worst first, and between whole degrees when both parts are thin. A collision narrower than the step of a range can still be missed. Limits: 400 poses, 60 s; what was cut is in `cut`, and `ok` is then false.
- **State:** bone and object channels, action, slot, NLA and frame are saved, restored in a `finally` and compared; a difference is an error, never silent. NLA tweak mode is refused; playing an action is refused with unbaked simulations.
- **Floor:** in a range it is kept apart from the crossings, because the whole model could be raised; in an action or a single pose it is a fault.
- The picture is drawn by the shared render worker from the posed vertices alone.

## Known limits (by design)
- Scene-wide settings (units, world, frame range) are shared without ownership.
- Any session can restore an archive or, with an exclusive lease, reissue the key of an agent with no live token — broad on purpose (recover work of an agent that vanished), and always recorded. Lease labels are informative, not authentication.
- Kill-by-time deadlines: `exec` uses its own `timeout`, turntable 1800 s, every other command a fixed 600 s.
- A single autosave copy taking more than 180 s could lose the name reservation.
- The window cap is checked before a window boots but not atomically with it: two sessions opening windows at the same instant can exceed it by one.
- Windows only.
