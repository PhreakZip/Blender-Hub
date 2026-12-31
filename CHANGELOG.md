# Changelog

## 0.18.0 — 2026-12-30
- **macOS on Apple Silicon:** the hub, Blender without its window, live windows, the app and the installer (`bash install.sh --claude-desktop --test`). The app is a window of its own, built on the Mac out of a text file of this repository: **Blender Hub** in `~/Applications`. Tested on GitHub's Apple Silicon Macs at every change.
- Nothing else changes on Windows. What the two systems do differently is in one file, `hub_system.py`.
- Notes and error messages with folders of a Mac or Linux (`/Users/...`, `~/...`) reach the app's page without the folder, as those of Windows did.

## 0.17.0 — 2026-12-26
- **3D previews for the models made before 0.15:** `python previews.py` opens the autosaves of every model of the history that has no 3D copy, several Blenders at a time and without a window, and keeps its last shape, triangles and parts. The `.blend` files are only read. 277 models took about two minutes.
- **The history loads at once:** the previews on the screen took up to 17 s with many finished models, now under a second. The browser put every piece on its disk before the page got it (up to 0.4 s each); and each card is drawn once, when all of it is there, not again for every piece of every card.
- **Live preview of heavy materials up to 28 times faster** (52 s to 1.9 s in the worst model): Blender's own list of the links of a socket reads the whole node tree each time; it is now read once per pass. Same result.
- *Vector Math* nodes are computed. A glow made of a colour times a mask was shown as a white part.
- A large floor no longer makes the model tiny: a preview, the first view and **F** frame what stands on it.

## 0.16.0 — 2026-12-26
- **The app shows the grid, the X and Y axes and Blender's view gizmo** (button *Grid* or G, remembered; on by default). The gizmo turns with the camera; its balls and numpad 1 / 3 / 7 (Ctrl: opposite) go to the straight views around the model, a drag on it orbits. The grid is hidden behind the model, never flickers with a base that lies on the floor, and fits a ring as well as a city. A still model still costs nothing.
- **Blender's grey (`#3f3f3f`) is the background** of the previews and of the Texture, No texture and Wireframe views; it was almost black. Rendered and Emissive keep theirs.
- Fixed: under a client from the Microsoft Store (Claude Desktop) the app said that the photo of a delivered model was no longer on disk, and an asset file that had been downloaded before was refused as unsafe.
- Fixed: a Blender that closed faster than its answer travelled was reported as an error by `hub_stop_worker` and `hub_release(done=true)`, although its work was saved.
- README rewritten for people who see the hub for the first time: pictures of the app, a quick start, how it works and which install switch covers which Claude. Details for readers who look for them are folded.

## 0.15.0 — 2026-12-25
Modeling without Blender's window, followed in one light app.
- **Blender Hub app** (`app/`): a bench with a live 3D preview per job and a model view with texture, no texture, wireframe, rendered and emissive modes, parts list, activity and a Roblox-style camera (right button + WASD). Updates arrive right after each command and cost no tokens. `BlenderHub.exe` is compiled on your machine by the installer; no binary in the repository, no new dependency.
- **With the app installed, background is the new default** of `hub_acquire` / `hub_start_worker`. A job takes ~230 MB of RAM and no video memory instead of ~2.4 GB + ~1.2 GB VRAM. The app is optional: without it (`install.ps1 -NoApp`, or removed with `-App -Uninstall`) each session opens a Blender window, as before. With it, windows on request: `gui=true` (the job stays in the app too), `install.ps1 -Windows` or `BLENDER_HUB_GUI_DEFAULT=1`; `0` = never a window unless asked. Entries with `BLENDER_HUB_GUI_DEFAULT=1` keep their windows; workers restarted from a 0.14 autosave do not.
- **The app installs and uninstalls like any other program:** an icon on the desktop and an entry in Windows' *Installed apps*. Uninstalled there, or with `-App -Uninstall`, the hub opens Blender windows again, also for work that went on without one until then.
- The installer keeps the variables you added to an existing entry (API keys, modules); `-FollowApp` takes back an earlier choice of windows. Uninstalling removes the shortcut and the app.
- **Shared render worker:** background sheets and screenshots are rendered by one extra Blender from a temporary copy, pixel-identical, so memory grows once instead of once per job. It leaves after 3 min; if it dies, another one or the job's own Blender finishes the sheet.
- **Rigs tested in motion without a script (experimental: unusual shapes can still be judged wrong):** `hub_measure(moves=["Arm x-30..60", "Drill spin", "Walk"])` poses the model in Blender and answers only what breaks: parts through each other (with depth, pose and place), ground, neighbours that come apart, skin, weights, and the clear range of every move. `sheet=true` adds one small image. The scene comes back exactly as it was, and the user sees the poses live in the app.
- `hub_screenshot` and `hub_view` work without a window.
- `hub_turntable(timeline=N)` looks from the side where the motion shows and fills the picture (same tokens).
- Pictures are taken in a temporary scene that holds only what should be seen, so the job's scene, collections and selection are not touched. Fixed with it: hidden targets, instances of hidden objects and collections (nested ones, curves and text too), hidden sources drawn in their own place, boolean cutters inside a kit. `hub_turntable` and `hub_view` accept models built only from instances. Wireframe of 10,000 instances in ~2 s. `isolate=false` shows the rest of the scene as it is seen (closed eyes stay closed).
- `hub_save` and `hub_export_collection` keep images that exist only in memory next to the file and say so; `hub_merge` puts them back.
- `install.ps1 -Module "K=a.py","L=b.py"` works when started with `-File`.
- Background Blender no longer crashes on sculpt operators that need the undo stack (`sculpt.mesh_filter`, `sculpt.symmetrize`).
- Autosaves ~5 s after a change in the background too (20 kept), and they now include **images painted or generated in memory**, which a `.blend` alone does not store (each version is stored once). An autosave that fails is reported to the agent.
- Painted images also come along when a script links or appends from a file that keeps them beside it (`<file>.images`), and when a script opens such a file: they were black before, and saving over that file lost them.
- **One Blender per model, across reviews:** `hub_acquire` with the same label (review numbers do not count) or the same file goes on in the Blender that already has the work, instead of opening another one next to it, also after that Blender was restarted. One that was closed less than a day ago is opened again with its work. It also tells about open Blenders with work that nobody uses.
- **Work that goes from one agent to another:** with an exclusive lease, changes to what somebody left there are the task: one line, once, instead of a list of violations after every command. Deletions are always named, and the notice for the owner survives the closing of the Blender and is not given to a reviewer who uses the same token. `hub_export_collection` says which new parts stay out (`left_out`) and which ones the replaced file had and has no more (`no_longer_in_file`), also when they have other names now. `hub_merge` also brings objects that are in no collection.
- **Closed when approved:** `hub_release(done=true)` saves and closes the Blender, with or without a window, also after the lease ran out. A forgotten window now saves and closes after 1 h without a lease, a change or the user in it (`BLENDER_HUB_WINDOW_IDLE`, `0` = never). A Blender whose work cannot be saved stays open.
- **History:** the app has a page with every model the agents ever made (last shape in 3D, photo, date, agents, activity, creation time, reviews; search), a *Recent* section for what was finished while nobody looked, and a running clock with the number of reviews on the live ones. Time and reviews go on adding up when an old model is taken up again. A model is known by its files, also those a script or the user saves; several props made in one lease and saved to a file each get an entry each (files that differ only by a number are versions of one model). The hub records it by itself, also without the app. Files saved by the hub carry a small `hub_model` property for it.
- **The limit of Blenders follows the computer** instead of a fixed 10: RAM, processor and video memory, with room left for other programs. When the RAM is short at that moment, an idle worker is saved and recycled, or the agent is told. `BLENDER_HUB_MAX_WORKERS`, `BLENDER_HUB_MAX_WINDOWS` and `BLENDER_HUB_MIN_FREE_MB` still decide when set.
- Background workers exit after 2 h idle (was 30 min).
- Status replies, tool definitions and a typical session stay close to the 0.14 token budget (~11,900 vs ~11,770).
- Tests: `tests/test_app.py`; `tests/test_suite.py --part` runs independent parts side by side.

## 0.14.1 — 2026-12-10
- Window cap raised from 4 to 10 (`BLENDER_HUB_MAX_WINDOWS`), so each agent/model can keep its own window while several work in parallel. ~700 MB of RAM per window; the 1.5 GB free-RAM guard still applies.

## 0.14.0 — 2026-11-20
- Live window during long commands: the worker redraws the 3D view while a command runs, at safe points only — after each top-level `bpy.ops` call returns (renders included), on the agent's frame changes, on `link(ob)` and after every turntable view (the panel shows `turntable 5/12`) — so the user sees the model being built and reviewed instead of a frozen window. Never inside an operator, render/bake/composite job, file load or undo, or outside Object Mode (drawing inside the render callback crashed the Vulkan backend). Throttled (`BLENDER_HUB_LIVE_EVERY`, default 0.25 s, plus an adaptive gap on heavy scenes); the watchdog never interrupts a draw. `refresh()` in `hub_exec` for property-only loops. No tokens: nothing goes back to the agent.
- 163-check suite.

## 0.13.1 — 2026-11-20
- No more empty "python.exe" console window: the installer registers the hub with `pythonw.exe` (same stdio MCP, no console) after checking that it really answers over stdio (else `python.exe` with a warning). Every console child the hub starts runs with `CREATE_NO_WINDOW`: `taskkill`, and Blender itself in both modes (blender.exe is a console program; the Blender window is unaffected), so a window worker no longer gets an empty console either. Existing installs: change `python.exe` to `pythonw.exe` in the MCP entry, or run the installer again.

## 0.13.0 — 2026-11-20
Everything the standard Blender MCP addon offers, except AI generation (out of scope):
- `hub_turntable`: new `shading` modes `xray`, `wireframe` (wire copies of the evaluated meshes; originals only hidden from the render) and `cycles` (16 samples + denoise, the hub's light rig); `camera="scene"` renders through the scene camera with the render aspect; `timeline` (a count or a list of frames) makes an animation strip from one fixed view framing the whole motion, restoring the current frame, subframe and unkeyed edits of animated properties; it refuses scenes with unbaked simulations unless `force=true`. Workbench sheets get a temporary world when the scene has none (it was blank). The scene camera and timelines never reuse a sheet.
- `hub_screenshot`: `shading` for one capture (the user's viewport shading is restored) and `image` (`"Render Result"`, an image in the file or a file path; no window needed).
- New `hub_scene`: scene facts as text — location, world size, on ground / floating / below, rotation, scale, hierarchy, visibility, faces/bones/light power, materials, modifiers, animation, topology health (quads, tris, ngons, non-manifold, boundary, loose, poles), skin weights, and a scene settings line.
- New `hub_assets`: search and import from Poly Haven (CC0, no key), Sketchfab (search keyless, import with `SKETCHFAB_API_KEY`) and Poly Pizza (`POLYPIZZA_API_KEY`), with an optional thumbnail sheet. Imports land in the agent's collection with source, author and license as `asset_*` properties, scaled to `target_size`; textures build a PBR material on your own objects; HDRIs need an exclusive lease. Downloads are cached in the state folder.
- Token economy: the `token`, `agent_key` and `note` parameters are explained once in the server instructions instead of in every tool. Tool definitions + instructions ~3,130 tokens for 23 tools (0.12.0: ~2,840 for 21); typical session ~11,260 (+2.6%), still −21% against the standard addon at the same quality.
- 160-check suite (asset-library checks are reported as SKIPPED when offline).

## 0.12.0 — 2026-11-20
- `hub_turntable(shading="rendered")`: the same contact sheet rendered with EEVEE (16 samples), so materials, emissive and light can be reviewed before export. Same image size as the Workbench sheet, so the same token cost (~1,100 for 12 views). With isolation (default) it uses the hub's fixed world and key/fill sun lights, so every review is lit the same way.
- Reuse of an unchanged sheet works in rendered mode too, with a wider fingerprint (render, EEVEE incl. nested structs, view layer, display device, object visibility flags, texture space, pass index, object custom props). Materials that read images or other objects (Texture Coordinate object, non-geometry Attribute nodes) always re-render.
- Any turntable now neutralises, then restores, what would make the sheet differ from the model: compositor, sequencer, render border, pixel aspect, multiview, Freestyle, motion blur, simplify, background scene, view-layer material override and samples, look, exposure, gamma, curve mapping.
- Tool definitions +90 tokens (the new `shading` and `isolate` parameters); typical session ~10,970 tokens (+1%).

## 0.11.0 — 2026-11-20
- Token savings that keep quality identical:
  - An identical `hub_turntable` of an unchanged **self-contained mesh** answers `unchanged` with no image (~1,090 → ~70 tokens); the fingerprint covers the evaluated mesh, all modifier settings (render-only too), world matrix, mesh and object-linked materials and scene display settings. Curves/text/metaballs, particles, Geometry Nodes, modifiers that point at other objects, TEXTURE color, isolate=false and custom tag/out_dir always render; `force=true` always renders.
  - `hub_exec(script=<.py>, args={...})` runs a saved file: edit it between attempts instead of re-sending the code (`args` is now a reserved module name).
  - Replies carry the lease block only when it needs attention (expiring in < 5 min, or lost).

## 0.10.0 — 2026-11-20
- Token diet (typical session ~21.3k → ~11.1k tokens, measured by the new `tests/token_budget.py`):
  - `hub_screenshot` captures only the 3D viewport and scales it to `size` px (default 1024); `full=true` for the whole window.
  - `hub_turntable` no longer lists the 12 frame paths in its reply (the image is the answer).
  - `hub_list_workers` is short by default (`verbose=true` for everything).
  - Compact JSON replies, a shorter lease block, rounded `hub_measure` numbers, shorter tool descriptions and instructions.

## 0.9.0 — 2026-11-19
- The live panel shows what each agent is doing: its declared task (new `hub_note`), the current step (`note=` on `hub_exec` / `hub_turntable` / `hub_export_collection`), and — seen by the hub itself after every command — what changed in its collection (objects added / changed / removed) plus its object and face totals. Also in `hub_list_workers` (`agents_info`).

## 0.8.0 — 2026-11-19
- Live panel in every window (bottom-left of the 3D viewport): worker name, how many agents are working, and per agent whether it is running a command, active or idle, with its lease. Same lines in `hub_list_workers` (`overlay`); `BLENDER_HUB_OVERLAY=0` hides it.
- `label` is required on the MCP `hub_acquire` / `hub_lease`; a lease created without one is named after its first agent.
- `BLENDER_HUB_MODULES`: Python files preloaded into every `hub_exec` (as `NAME`), reloaded when changed; errors reported in `hub_list_workers` (`modules`). Installer: `--module NAME=PATH` / `-Module`.

## 0.7.0 — 2026-11-19
- Live by default: `hub_acquire` / `hub_start_worker` open a Blender window unless `gui=false` (one window per session). `BLENDER_HUB_GUI_DEFAULT=0` restores background as the default. The Python API keeps background as its default.
- MCP instructions and the `hub_acquire` description tell agents to release and ask the user before closing the window when done.
- Windows never idle-exit and are never recycled, so they count against the pool limit: new cap `BLENDER_HUB_MAX_WINDOWS` (4); limit errors list the open windows to close and suggest `gui=false`.
- The window mode survives recycle, `hub_kill_worker`, `hub_restart_worker` (also after the user closed the window: stored in `autosave/<name>/meta.json`) and `hub_restore_archive`; both tools accept `gui`.
- `gui` sent as a string (`"false"`) is parsed correctly.
- Installer: `--test` also checks that a Blender window can open (warns otherwise); new `--background` / `-Background` sets `BLENDER_HUB_GUI_DEFAULT=0`. A window boot failure now hints at `gui=false`.

## 0.6.3 — 2026-11-19 — first public release
- Pool of background Blender workers with leases (exclusive/shared), tokens and per-agent keys.
- Per-collection ownership with violation detection and owner notices.
- `hub_measure` (edge-sampled distance, ray-parity penetration) and `hub_turntable` (contact sheet image).
- Watchdog timeouts, safe kill/restart, rotating autosaves, verified archiving on recycle and name reuse, `hub_restore_archive`.
- Window mode (`gui=true`) to watch agents live, with `hub_view` and `hub_screenshot`.
- Installer for Claude Desktop, Claude Code and Cursor; 120-check test suite.
