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
- Background workers exit after 2 h with no lease and no command, saving first. Autosaves run ~5 s after a change (at most a fifth of the time on slow saves) and rotate (20 kept). `<file>.blend.images/` next to one holds the pixels of images that only exist in memory.
- When the pool is full, the idle worker unused for the longest is **recycled**. Windows are never recycled. Its autosaves and keys move to `autosave/<name>-<date>/` and a record goes to `recycled.json`. The same archiving happens whenever a worker name is reused after an idle exit or a crash.
- Archiving is verified. It tries a rename with retries, then a copy whose `.blend` list is compared to the original. If neither works, the worker is not recycled and no worker starts under that name.
- A returning agent with an old token gets `was RECYCLED at ... archived in ...`, and `hub_restore_archive` brings the work back with its keys.

## Shared render worker
- A Blender process never gives back the memory of its first GPU render (~2 GB after an EEVEE sheet), so background workers do not render: `render_begin` validates the request, saves a copy of the scene (plus unsaved images) into `jobs/<id>/`, the `_render` worker opens it and runs the same `_turntable_render`, and `render_commit` stores the result in the owner, which keeps the unchanged-sheet cache.
- `_local_reason` lists what a file copy would not reproduce exactly (window workers, Cycles, several scenes or view layers, unbaked simulations, unkeyed edits on animated values, NLA, scripted drivers, tiled or movie images with unsaved pixels). Those render in the owner, as does everything when the render worker fails twice.
- The render worker only accepts render jobs, with its own secret, is not listed in the pool, and exits after 180 s idle.

## Live model and app
- `live_export.py` turns the evaluated scene into a manifest (nodes, matrices, materials) plus content-addressed blobs: geometry (`g_…`) and images (`t_…`). Only new blobs travel, each one once; the app keeps them on disk. A command that changes nothing publishes nothing.
- It runs on Blender's main thread after the command's reply was sent, or inside `refresh()`, and only while the app watches (a 35 s lease renewed by its long poll). An error there is recorded and shown in the app; it never reaches the agent's command.
- Materials: the Principled inputs are followed back to an image, a constant, a vertex color or a simple tint/mix; anything else is averaged and marked `approx`.
- `app/server.py` (standard library only) is one process per state folder: it polls the registry, relays blobs and keeps finished jobs. It exits ~30 s after its window closes. The page is static files with a strict CSP and no external requests.
- A client installed from the Microsoft Store virtualises `%LOCALAPPDATA%` for its children, so the hub writes the real state path to `app/launcher.json` for `BlenderHub.exe`, which the user starts from outside.

## Window mode
- Optional for the MCP tools (`gui=true`, or `BLENDER_HUB_GUI_DEFAULT=1`): each session gets its own Blender window. The Python API defaults to background. Windows never idle-exit and are never recycled, so they have their own cap (`BLENDER_HUB_MAX_WINDOWS`, 10); the mode is stored in `autosave/<name>/meta.json` so restart, kill and restore keep it.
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

## Known limits (by design)
- Scene-wide settings (units, world, frame range) are shared without ownership.
- Any session can restore an archive or, with an exclusive lease, reissue the key of an agent with no live token — broad on purpose (recover work of an agent that vanished), and always recorded. Lease labels are informative, not authentication.
- Kill-by-time deadlines: `exec` uses its own `timeout`, turntable 1800 s, every other command a fixed 600 s.
- A single autosave copy taking more than 180 s could lose the name reservation.
- The window cap is checked before a window boots but not atomically with it: two sessions opening windows at the same instant can exceed it by one.
- Windows only.
