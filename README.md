# Blender Hub

**Several AI agents modeling in Blender at the same time, and one window where you watch them all.**

*AI assistant? Go to the [install procedure](#for-ai-assistants-install-procedure) or to [how to use the tools](#for-ai-assistants-how-to-use-the-tools).*

![The Blender Hub app: three models being built at once by four AI agents, then one of them opened, turned around and shown in the wireframe and emissive views](docs/images/bench-live.gif)

*Three jobs, four agents. Each card is a live 3D model: click one to walk around it while it is being built.*

Blender Hub is an MCP server for Claude (Desktop and Code), Cursor and any other MCP client. Each agent gets its own Blender, or several share one scene, each in its own collection.

- **No Blender windows needed.** Jobs run in the background, at about 230 MB of RAM each. The app shows them live and costs no tokens.
- **Agents don't overwrite each other silently.** A change to someone else's work is reported to both.
- **Work is kept.** Autosaves, archives and a history of every model.

Windows 10/11 or a Mac with Apple Silicon (new, see [macOS](#macos)), Python, Blender 4.2+, no pip packages. The app is optional: without it, or when you ask for one, a job opens a normal Blender window.

## Quick start
In a folder you will keep, on **Windows**:
```powershell
git clone https://github.com/PhreakZip/Blender-Hub.git
cd Blender-Hub
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Test
```
On a **Mac**:
```bash
git clone https://github.com/PhreakZip/Blender-Hub.git ~/Blender-Hub
cd ~/Blender-Hub
bash install.sh --claude-desktop --test
```
Quit Claude Desktop completely (Windows: tray icon → Quit; Mac: Cmd+Q), open it again and ask:

> Use Blender Hub to model a small lighthouse.

Other clients and options: [Install](#install-humans).

## How it works
![How it works: agent-1, agent-2 and agent-3 talk to Blender Hub over MCP. The hub gives agent-1 a Blender of its own, and agent-2 and agent-3 one Blender with a shared scene. Both Blenders send live 3D to BlenderHub.exe, where you watch](docs/images/how-it-works.svg)

1. An agent asks for a Blender and gets one of its own.
2. It models with Python and says what each step does.
3. The app shows the result right after each command.
4. The agent reviews its work from 12 angles in one image, then saves.

## What you see
![Model page of the app: a lighthouse in 3D with the view buttons above it, and on the right the current step, the latest Blender photo, the parts list and the activity](docs/images/model-view.png)

*One model. Left: live 3D. Right: the current step, the latest Blender photo, the parts and the activity. Parts added by the last command are green.*

![The same lighthouse in the five views of the app: Texture, No texture, Wireframe, Rendered and Emissive](docs/images/view-modes.png)

*The five views: Texture, No texture, Wireframe, Rendered, Emissive.*

More about the bench, the history and the camera: [The app](#the-app-blenderhubexe).

## Compared with a single Blender add-on
| | Single Blender add-on (typical MCP setup) | Blender Hub |
|---|---|---|
| Agents in parallel | 1 Blender, one command at a time | Pool of Blenders as large as your computer allows (configurable), one per agent |
| Two agents, one scene | They can overwrite each other silently | Each agent owns a collection; touching someone else's work is reported to both |
| Review renders | One viewport capture per call | `hub_turntable`: 12 views + one contact sheet in ~1 s, in solid, x-ray, wireframe, EEVEE or Cycles, from the orbit or the scene camera, or as an animation strip, all at the same token cost |
| Fitting parts together | Guess coordinates | `hub_measure`: distance, intersection, penetration and the exact move to make them touch |
| Crash / forgotten agent | Work lost | Rotating autosaves, archives, `hub_restart_worker`, `hub_restore_archive` |
| Watch live | Yes (one window) | Yes: the [Blender Hub app](#the-app-blenderhubexe) shows all jobs at once, updated right after each command, at ~275 MB in total instead of ~2.4 GB per Blender window |
| What was made before | Files, if they were saved | Every model with its creation time, reviews, date, agents, photo and a 3D copy, in the app's history |

<details>
<summary>More differences</summary>

| | Single Blender add-on (typical MCP setup) | Blender Hub |
|---|---|---|
| Identity | None | Lease token per session + `agent_key` per agent |
| Testing a rig in motion | Every agent writes its own script, and re-sends it at each version | `hub_measure(moves=["Arm x-30..60", "Drill spin"])`: Blender poses the model, the answer lists only what breaks (experimental) |
| Shared helper code | Pasted into every call | `BLENDER_HUB_MODULES`: your kit is preloaded in every `hub_exec` and reloaded when the file changes |
| Scene facts and asset libraries | Yes | Yes: `hub_scene` (text) and `hub_assets` (Poly Haven, Sketchfab, Poly Pizza), imports owned by the agent |

</details>

---

## Contents
- [Requirements](#requirements)
- [Install (humans)](#install-humans) · [macOS](#macos) · [Updating](#updating)
- [For AI assistants: install procedure](#for-ai-assistants-install-procedure)
- [For AI assistants: how to use the tools](#for-ai-assistants-how-to-use-the-tools)
- [Tool reference](#tool-reference)
- [The app](#the-app-blenderhubexe)
- [Window mode (optional)](#window-mode-optional)
- [Shared modules](#shared-modules-your-kit-in-every-hub_exec)
- [Configuration](#configuration)
- [Recovery](#recovery)
- [Testing](#testing)
- [Token budget](#token-budget)
- [Design and limits](#design-and-limits)
- [Security](#security)

## Requirements
- **Windows 10/11**, or **macOS on Apple Silicon** (M1 or newer; Intel Macs are not tested).
- **Python 3.10+** on PATH (`py -3` or `python`); on a Mac 3.9+: Homebrew's, the one from python.org or Apple's (`xcode-select --install`). No pip packages.
- **Blender 4.2+** (tested on 5.3). Auto-detected from Program Files, Steam, PATH or the `.blend` file association, on a Mac from the Applications folders, Steam or Spotlight; or set `BLENDER_EXE`.
- RAM: about **230 MB per worker** and no video memory; one shared render worker (~2 GB RAM, ~1.1 GB VRAM after an EEVEE sheet) that closes itself after 3 minutes without photos; ~275 MB for the app window. A Blender *window* costs ~2.4 GB + ~1.2 GB VRAM each. How many Blenders may run together follows from your computer, and a tenth of the RAM (1.5 GB at least) always stays free (see [Configuration](#configuration)).
- For the app: Microsoft Edge (part of Windows) with WebGL2; on a Mac nothing. The agents do not need it.
- For `solid`/`rendered` sheets: a GPU/OpenGL session (`cycles` works without one).

## Install (humans)
```powershell
git clone https://github.com/PhreakZip/Blender-Hub.git
cd Blender-Hub
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Test
```
Then **quit Claude Desktop completely** (tray icon → Quit) and open it again. The tools appear as `hub_*`.

`-ClaudeDesktop` covers the chat and the **Code** tab of Claude Desktop. `claude` in a terminal does not read that configuration: use `-ClaudeCode` for it.

Keep the cloned folder where it is: the config points to it. Every config file is backed up before it is written (`<file>.bak-blender-hub-<timestamp>`).

Other clients:
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeCode      # claude mcp add (user scope)
powershell -ExecutionPolicy Bypass -File install.ps1 -Cursor          # ~/.cursor/mcp.json
powershell -ExecutionPolicy Bypass -File install.ps1 -Print           # just print the JSON entry
powershell -ExecutionPolicy Bypass -File install.ps1 -App                      # only (re)build the app, its desktop icon and its entry in Windows
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Windows      # always a Blender window per session, also with the app
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -NoApp        # without the app: each session opens a Blender window
powershell -ExecutionPolicy Bypass -File install.ps1 -App -Uninstall           # remove only the app: back to Blender windows
```
Manual entry (any MCP client that uses `mcpServers`):
```json
{
  "mcpServers": {
    "blender-hub": {
      "command": "C:\\Path\\To\\pythonw.exe",
      "args": ["C:\\Path\\To\\Blender-Hub\\hub.py"],
      "env": {
        "BLENDER_EXE": "C:\\Program Files\\Blender Foundation\\Blender 5.3\\blender.exe"
      }
    }
  }
}
```
Use **`pythonw.exe`** (next to `python.exe`): it talks MCP over stdio exactly the same, but never opens a console. With `python.exe` some clients (Claude Desktop among them) sometimes show an empty black "python.exe" window for the hub. The installer picks `pythonw.exe` when it exists and answers over stdio (otherwise it registers `python.exe` and warns).

**The app is optional.** The hub does all the work; the app only shows it. With the app, Blender runs without its window and you watch every job in the app. Without it, each session opens a Blender window. You can also ask your agent for a window in the prompt at any time (`gui=true`): the job stays in the app too. `BLENDER_HUB_GUI_DEFAULT` decides for both cases: `1` = always a window, `0` = never unless asked.

Unless you pass `-NoApp`, the installer also builds `app\BlenderHub.exe` on your machine with the C# compiler that ships with Windows (no binary is downloaded or stored in this repository) and puts the **Blender Hub** icon on the desktop.

<details>
<summary>Uninstall: only the app, or everything</summary>

**Uninstall only the app** like any other program: Windows *Settings > Apps > Installed apps > Blender Hub > Uninstall* (or `powershell -ExecutionPolicy Bypass -File install.ps1 -App -Uninstall`). Models, history and `.blend` files stay, the hub goes on working, and from then on each job opens a Blender window again. `powershell -ExecutionPolicy Bypass -File install.ps1 -App` brings the app back. When the installer was started from inside Claude Desktop from the Microsoft Store (by an agent, for example), Windows does not see the entry until you open **Blender Hub** once from the desktop.

Uninstall everything: `powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Uninstall` (or `-ClaudeCode` / `-Cursor`; add `-Config "<path>"` if several Claude Desktop configs exist). Uninstalling also removes the desktop icon, `BlenderHub.exe` and `launcher.json` (add `-NoApp` to keep them, e.g. when another client still uses the hub); autosaves and archives stay in the state folder.

</details>

### macOS
The same hub, tools and app. Every command is `bash install.sh` with the options in lower case: `-ClaudeDesktop` is `--claude-desktop`, `-NoApp` is `--no-app`.
```bash
bash install.sh --claude-desktop --test      # smoke test, then register; builds the app too
bash install.sh --claude-code                # claude mcp add (user scope)
bash install.sh --cursor                     # ~/.cursor/mcp.json
bash install.sh --check                      # only checks Python and Blender
bash install.sh --app                        # only (re)build the app
bash install.sh --claude-desktop --no-app    # without the app: a Blender window per session
bash install.sh --app --uninstall            # remove only the app, or move it to the Trash
bash install.sh --claude-desktop --uninstall # remove everything but your work
```
- **Clone into a folder such as `~/Blender-Hub`**, not Desktop, Documents, Downloads or iCloud: macOS asks each program for permission to read those.
- **The app** is **Blender Hub** in `~/Applications` (also in Spotlight): a window of its own, not a browser tab. It is built on your Mac with a tool of macOS from a text file of this repository and signed for this Mac only. Nothing is downloaded, so there is no warning about an unknown developer.
- **Other commands of this page:** `python3` instead of `python`, and `/` instead of `\`: `python3 previews.py`, `python3 tests/test_app.py system`.
- **The state folder** is `~/Library/Application Support/blender-hub`.
- **Memory:** a Mac has no video memory of its own, so a Blender window counts with about 3.7 GB.
- **How it was tested:** on the Apple Silicon Macs of GitHub, at every change ([macOS workflow](.github/workflows/mac.yml)), not yet on a Mac in daily use. If something is wrong, please open an issue with the text of the installer.

### Updating
1. Finish or save open work (`hub_save`): Blenders that are already open keep the old version until they close, and the app shows no live preview for them.
2. `git pull` in the cloned folder.
3. From 0.14 or older: remove `"BLENDER_HUB_GUI_DEFAULT": "1"` from the client's entry unless you want windows (`powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -FollowApp -Yes` takes it out and installs the app; add `-NoApp` to go on without it; `-ClaudeCode` or `-Cursor` for those clients). Without that variable a job opens a window only while the app is not installed. The installer keeps every other variable you added to the entry, such as API keys.
4. If you skipped step 3 and want the app: `powershell -ExecutionPolicy Bypass -File install.ps1 -App`. Without it, sessions keep opening Blender windows.
5. Quit the client completely and open it again: it keeps the old server in memory until then.

---

## For AI assistants: install procedure
Follow these steps exactly. Stop and tell the user if a step fails; do not improvise workarounds that change system settings.

**On a Mac** the steps are the same with other commands: `bash install.sh` instead of `powershell -ExecutionPolicy Bypass -File install.ps1`, and the options in lower case (`-ClaudeDesktop -Test -Yes` is `--claude-desktop --test --yes`). Clone into a folder such as `~/Blender-Hub`, never into Desktop, Documents or Downloads. Blender is `/Applications/Blender.app` (`--blender` takes the `.app`), a client is quit with Cmd+Q, and `[ OK ] app ready` means **Blender Hub** in `~/Applications`. What follows about the Microsoft Store does not apply.

0. **Clone into a permanent folder and run everything from inside it.** The client config stores absolute paths to this folder's `hub.py` and to the Python that ran the installer; moving or deleting either breaks the server (re-run the installer after a move).
   ```powershell
   git clone https://github.com/PhreakZip/Blender-Hub.git
   cd Blender-Hub
   ```
1. **Check the environment** (changes nothing):
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1 -Check
   ```
   Expect `[ OK ] Windows + Python ...` and `[ OK ] Blender X.Y at <path>`. If Blender is not found, ask the user for the full path to `blender.exe` (not `blender-launcher.exe`) and add `-Blender "<path>"` to every command below.
2. **Ask the user which client to register**: Claude Desktop, including its Code tab (`-ClaudeDesktop`), Claude Code in a terminal (`-ClaudeCode`) or Cursor (`-Cursor`). Editing a client's config is the user's decision; do not pick one silently. Ask also whether they want **the app** (recommended: Blender without its window, ~2 GB less RAM per job, all jobs in one place) or a Blender window per session; for windows add `-NoApp` to the command of step 3. For Claude Desktop, ask the user to **quit it first** (tray icon → Quit): it may rewrite its config file while running.
3. **Smoke-test and register** in one command (the test runs first; nothing is registered if it fails):
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Test -Yes
   powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeCode -Test -Yes
   powershell -ExecutionPolicy Bypass -File install.ps1 -Cursor -Test -Yes
   ```
   - `[ OK ] smoke test passed` means a background Blender started, ran code, measured, rendered and stopped; `[ OK ] app ready` means `BlenderHub.exe` and its desktop icon exist (not with `-NoApp`). If it also says that the installer runs inside a Microsoft Store app, tell the user to open **Blender Hub** once from the desktop: Windows then lists it under Installed apps.
   - `[WARN] a Blender WINDOW could not be opened here` (only with `-Windows` or `-NoApp`): re-run without them, so that agents work without windows and the user watches in the app.
   - `several Claude Desktop configs found`: show the list to the user and re-run with `-Config "<chosen path>"`.
   - `is not valid JSON` / `is not a JSON object`: the client's config is broken; show the user the path, nothing was changed.
4. **Restart the client** — new MCP servers load only at startup:
   - Claude Desktop: tray icon → Quit, open it again, then confirm the `blender-hub` entry is still in the config file.
   - Claude Code (terminal): start a new session; `claude mcp list` (or `/mcp`) must show `blender-hub`.
   - Cursor: restart or reload the window, then enable `blender-hub` in Settings → MCP.
5. **Verify after restart:**
   1. `hub_list_workers()` → `{}` on a fresh install.
   2. `hub_acquire(mode="exclusive", label="install-check")` → note `worker` and `token`.
   3. `hub_exec(worker=<worker>, token=<token>, agent="install-check", code="result = bpy.app.version_string")` → the Blender version.
   4. `hub_release(worker=<worker>, token=<token>)`.

**Updating an existing install:** follow [Updating](#updating); ask the user before quitting their client.

Ports: workers use **9881-10081**, the shared render worker 10082-10101 and the app 10102-10113 (installer smoke test 9961+, tests 9101+) and never **9876**, the usual Blender MCP add-on port, so both can be installed side by side. Nothing to configure.

Uninstall (works even if Blender was removed; add `-Config "<path>"` if several Claude Desktop configs exist):
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Uninstall -Yes
```

## For AI assistants: how to use the tools
### The workflow
```
hub_acquire(mode="exclusive" | "shared", label="what you are doing")   # label is required: it is shown live
      -> {worker, token}                       # background Blender the user watches in the app; keep BOTH for the whole task
hub_note(worker, token, agent="YourName", task="house 3 roof: eaves and gutters")   # what you are working on
      -> the FIRST call that names your agent (hub_note, hub_exec, ...) returns agent_key: keep it (needed to resume)
hub_exec(worker, token, agent="YourName", code="...", note="modeling the left gutter")  # what this step does
hub_turntable(worker, token, agent="YourName", collection="Agent_YourName")
hub_measure(worker, token, a=..., b=...)  /  hub_view / hub_screenshot
hub_measure(worker, token, moves=["Arm x-30..60", "Drill spin"])   # rigged model: what breaks when it moves
hub_export_collection(worker, token, agent="YourName", collection="Agent_YourName", path="C:\\...\\part.blend")
      -> only that collection. A model that others made too: hub_save(path=...) writes all of it
hub_release(worker, token, done=True)   # approved: saves and closes its Blender (without done: the next review goes on in it)
```

### Rules that matter
- **Always pass `token`**, and pass the **same `agent` name** to `hub_note`, `hub_exec`, `hub_turntable` and `hub_export_collection` for the whole task (they create/bind your agent; add `agent_key` when resuming). Store `worker`, `token` and `agent_key` somewhere you will not lose them (e.g. your notes/plan). If your context gets summarized, you need them to continue.
- **Say what you are doing:** `hub_note(task=...)` when you start (and when the task changes), and `note=...` on each `hub_exec`. The user reads these lines live in the app, next to the model.
- **Always give a `label`** (what you are doing, e.g. `"castle walls v2"`): it identifies your session in the app, in `hub_list_workers` and in the window's live panel (`gui=true`). A lease created without one (Python API) takes the name of its first agent.
- **Leases:** `hub_lease` / `hub_acquire` default to `mode="exclusive"` — pass `mode="shared"` to join a shared scene. A lease lasts `ttl` seconds (default 900, max 3600) and every call renews it; an agent idle for longer loses it.
- **`hub_exec` runs Python inside Blender** with `bpy`, `bmesh`, `mathutils`, `np`, `math` available, plus:
  - `coll` — your collection `Agent_<agent>`; `bpy.ops` that create objects put them there automatically;
  - `link(ob)` — link an object made with `bpy.data.objects.new` into your collection;
  - `result = ...` — whatever you assign is returned as JSON (it must be JSON-serializable); `print()` output is returned as `stdout` (last 4000 characters).
- **Read every response**:
  - `violations` — you changed something owned by another agent (or by the file, owner `"base"`). Undo it unless the user asked for it. With an exclusive lease, changes to what somebody left there are taken as your task: one line in `warning`, once, and one notice for them. What you delete of theirs is named every time: undo it if it was not meant (what is there again is not reported to them as deleted).
  - `notices` — someone changed *your* objects. Re-check them before continuing.
  - `warning` — e.g. you were taken out of the user's Edit Mode, or a key was reissued.
  - `lease.expires_in` — seconds left; every call renews it.
- **Shared scene etiquette:** read anything, change only your own collection. To fit your part against another agent's part, call `hub_measure(a=<their object>, b=<yours>)` and move **your** object by `-delta_a_to_b`. Do not move theirs. `delta_a_to_b` is `null` when the objects already penetrate (`penetrating: true`): move yours apart first.
- **Exclusive** = you alone (the `"base"` objects from an opened `.blend` are yours too). **Shared** = several leases; nobody can upgrade to exclusive while others are inside.
- **Timeouts:** `hub_exec` has `timeout` (default 120 s, max 1800). Long C-level calls cannot be interrupted; if a worker is stuck, use `hub_kill_worker` (allowed only for the sole lease holder or after the job's own deadline + 60 s).
- **Reviewing your work:** `hub_turntable(worker, token, agent="<you>", collection="Agent_<you>", views=12)` returns one contact-sheet image with 12 angles (low to high). Use it instead of many single captures. An animation is reviewed the same way, no video needed: `timeline=12` puts 12 frames in one image, from the side where the motion shows. Add `shading="rendered"` when materials, emissive or lighting matter (EEVEE, the hub's fixed lights): same image size, so same tokens, just slower to render.
- **Testing a rig (experimental):** for a model that will be animated, start with this: it costs far fewer tokens than a posing script of your own. It can be wrong in unusual shapes: look at `sheet=true` before you change a model because of a surprising answer. It does not cover everything: for what it does not tell (does the hand reach the handle, a distance in one pose), write your own script with `hub_exec`, only for that part. `hub_measure(worker, token, moves=[...])` poses the model (constraints, IK and drivers included), refines where things move fast, finds the exact limit of each range and puts the scene back exactly as it was. One test per item:
  - `"Arm x-30..60"`: turn a bone (or an object, e.g. an Empty) about the **world** axis X as seen at rest, in degrees; `"Arm z40, Elbow x90"`: one pose of two bones; `"Slide mz0..0.5"`: shift; `"Walk"`: every key and in-between of an action.
  - `"Drill spin"`: a full turn inside every other pose, tested at the angles where something can touch; `"Drill spin(0,0,1)"` when the axis cannot be told from the shape. Gears that turn together: animate them and test the action.
  - `[]`: the same moves again after a fix (or every action, the first time). `sheet=true` adds one small image of the worst moments, the two parts in orange and blue.
  - The answer: `cross` (parts through each other: depth, worst pose, how many poses, where **on the model at rest**), `open` (neighbours whose joint came apart), `ground` (only for a model that stands on z=0: a fault in an action or a single pose; in a range it is only told, as in `Leg y-60..60 all (floor at Leg y3)`, because the body could be raised), `skin` (stretched or crushed), `weights`, `idle` (a bone that moves nothing), `held` (a constraint did not let it get there), `light` (faces that touch without depth), `note` (weights Roblox changes on import, faces pinched inside a bend), `opens` (a jaw or lid that opens as it turns about a pivot on both parts), `slides` (a part that goes deeper into the one it already sat in, by the same hole: right for a piston, a spike or a button, wrong for a leg pushed into a body; a wider head, cap, handle or plate that follows it in, or a tapered part pressed deeper than its hole, is a `cross`), `past_edge` (a part that sits in another one was moved past an edge of it: fine for a slide that overhangs, the end of the way for a knob), `hidden` (a crossing nobody can see, inside a third solid: a telescopic mast, a barrel behind its mantlet), `clear` (the range without trouble). Parts that touch at rest are fits and are not counted unless they go deeper or meet somewhere else; `joint` lists neighbours that sink a little at their joint, as the blocks of a blocky elbow do. A part inside another one at rest (a piston rod, a magazine, a lever under a canopy) counts only where it comes through the wall somewhere else than the hole it already had. To count as sliding in a hole, one end must be inside at rest by about 1.2% of the model's size (and 4% of its own length); for a door that starts just inside its wall, `note` says how much is missing. Meshes that are not attached are tested too, as far as the parts can reach. `ok: true` means none of the faults was found in the poses tested; `cut` says what was not tested.
- **Live by default:** the user follows the model in the app, or in a Blender window if the app is not installed; nothing extra to call and no tokens spent. `hub_view(collection=...)` sets what `hub_screenshot` frames (and what the app's *Follow* button follows). Pass `gui=true` only when the user asks for a real Blender window; the app shows that job too. For a job that already runs without one: `hub_stop_worker(name, token)` (the work is saved), `hub_restart_worker(name, gui=true)`, then `hub_lease` and `hub_note` again.
- **One Blender per model, also across reviews:** the next review goes on where the last one stopped, in the same Blender. Keep it while you wait for a review, or hand `worker` + `token` to the reviewer. After a `hub_release`, `hub_acquire` with the **same label** (review numbers such as `r2` at its end do not count; `v2` does) or the same `blend` returns that Blender (`continues`: last label, agents, objects); use the same `agent` name to change its objects. A Blender that went on to another model (emptied for other work, saved under the name of another one, or another file opened) answers only to that one; save each prop before you build the next. Name the model in the label: ones like `test` or `model` find nothing. If that Blender was closed less than a day ago it is opened again (`reopened`), at the limit in the place of an idle one; `same_work_closed` tells how to open older work. When its scene was cleared, by a script that failed halfway for example, or only its camera and lights are left, `continues` has `emptied`: the file that still has the model. The newest work wins: a copy that a reviewer opened, and where at most something was hidden, moved or a camera added, is not handed out instead of the work of somebody who went on meanwhile; `newer` names other work on the same model that is not in what you got, or another model that somebody made under the same name, or apart from this one (a reviewer who imports the exported `.fbx` into an empty Blender does not take the place of the builder); it says how to open it, also when somebody is at work there and its file is up to date. `file_changed` says that somebody, you for example, saved the `.blend` outside the hub since: `hub_acquire(blend=...)` opens that version. A save or export that replaces it keeps it beside the new one as `<name>.changed-<date>.blend` and says so. `free_with_work` lists other open Blenders that nobody uses, `same_work_open_in` one that somebody still holds with this work. When nothing is called like the label, the name of the work's own file counts (`lighthouse.blend` for "Lighthouse r2"); work whose whole name is in the label ("fix the stone well") and a file whose Blender went on to something else are only named: in `free_with_work` while that Blender is open, in `same_work_closed` when it is closed. In the history a name with words added ("axe", "ruby axe") is the same model; `hub_acquire("ruby axe")` gives an empty Blender, and `hub_acquire("axe")` may give the variant, when that is the newest work: `file` in the answer then names the file of the original. Open either one by `blend`. For a second, empty Blender use another label.
- **When the model is approved** and nobody will edit it any more: `hub_release(done=true)` saves the work and closes its Blender, with or without a window, also when your lease ended meanwhile (not while another session works there or after it changed the scene, nor if the work could not be saved). The answer says where the work was `saved` (that path stays good), and `not_in` when your own `.blend` is older: `hub_save` (or export again) before `done` if that file is the deliverable. `left_out` in the answer of `hub_export_collection` names objects that do not go into the file: the first time everything that stays out, later what is new (yours go to `Agent_<you>`), and every time everything when most of the scene stays out; not a floor, what is hidden from renders or what is drawn as wire. Nothing is said when less than half of the scene goes into a file that is not called like the model: that is a part of it. When what goes in takes the same space as all the rest (the parts joined, a low poly, a body without its armor) `left_out` comes without a warning: you know which it is. `no_longer_in_file` names parts that the replaced file had and that are still in the scene: the file has lost them. Export the collection that has all parts of that file, or `hub_save` to the same path, which writes the whole scene, so not for one piece of a kit. `not_in` repeats both, but for the list of a first export with most of the model (saved and not changed since says nothing; exporting or rendering after the save is no change, also through a temporary copy with a mesh of its own, `t.data = o.data.copy()`, that is deleted again). The same label or `blend` opens it again within a day; later, `same_work_closed` says how. Between reviews use plain `hub_release`. What is forgotten closes by itself after saving: a background worker after 2 h, a window after 1 h without a lease, a change or the user in it.
- **Save tokens:** review with one `hub_turntable` instead of several screenshots, call `hub_screenshot` only when you need to see what the user sees, use the user's preloaded kit if there is one (see [Shared modules](#shared-modules-your-kit-in-every-hub_exec)) and `script=` for long builds, and keep `result` small (return counts and names, not whole meshes). A turntable of an unchanged model answers `unchanged` without an image: the earlier sheet still holds; pass `force=true` if it is no longer in your context.
- **Errors are actionable**: `your lease expired` → `hub_lease(worker, mode=<your original mode>, label=...)` for a new token, then pass `agent_key` in your next `hub_exec` / `hub_turntable` / `hub_export_collection`; if the error names another job that has the Blender now, or says that your lease is over, `hub_acquire` with your label instead (`holds` in the answer of `hub_lease` names work that is not under your label); `requires a valid lease token ... was RECYCLED ...` → `hub_restore_archive(archive)`; `already exists: resuming it requires its agent_key` → use your key, or `hub_agent_key` with a token that still uses the agent.
- Never stop or kill a worker another session is using; the hub refuses, so do not try to work around it.

### Typical multi-agent setup
1. A lead agent acquires one **shared** worker (the user watches everyone build in the app) and shares `worker` with the other agents.
2. Every agent calls `hub_lease(worker, mode="shared", label=...)` to get its own token, then works only in `Agent_<name>`.
3. Parts are fitted with `hub_measure`; each agent reviews its part with `hub_turntable`.
4. To produce a final file: every agent `hub_export_collection(...)` → the lead acquires an **exclusive** worker under a label of its own ("mine entrance assembly": the label of the job leads back to the shared one, which has all the parts already) → `hub_merge(paths=[...])` → `hub_save(path)`. Or the lead goes on in the shared one, without a merge.

For fully independent tasks (10 different assets), give each agent its own **exclusive** `hub_acquire`; they run truly in parallel.

## Tool reference
| Tool | Purpose |
|---|---|
| `hub_acquire` | Get a free worker from the pool (or start one) and lease it. Args: `mode`, `label`, `blend`, `ttl`, `gui` (true = a real Blender window). Returns `worker`, `token`; `continues` when it is the Blender (or the saved work) of the same label or file. |
| `hub_lease` | Join a specific worker (e.g. a shared scene). Default `mode` is `exclusive`; pass `shared` to join others. Returns a token. |
| `hub_renew` / `hub_release` | Renew / release only your own lease. `done=true`: the model is approved, save and close its Blender. |
| `hub_exec` | Run Python in Blender as `agent` (required): `code`, or `script` (absolute path to a saved `.py`, BOM ok, `__file__` set; not both) with `args` (a dict, available as `args`). Also `timeout`, `agent_key`, `note` (what this step does, shown live). |
| `hub_note` | Declare the task you are working on (`task`); shown live in the app, in `hub_list_workers` and in the window's panel (`gui=true`). |
| `hub_measure` | `a`, `b`: min distance, intersecting faces, penetration (ray-parity), manifold flags and `delta_a_to_b` between two objects; `tol` = edge sample spacing. Or `moves`: a rig tested in motion; `sheet` adds an image of the worst. |
| `hub_turntable` | N renders around the target + a contact sheet returned as an image. `agent` required; `views` 1–48 (default 12), `size` 64–1024 (default 256). `shading`: `solid` (Workbench, default: form and color), `xray` (see-through), `wireframe` (wire copies of the evaluated meshes; the originals are only hidden from the render), `rendered` (EEVEE, 16 samples) or `cycles` (16 samples + denoise): the last two show materials, emissive and light, ignore `color`, and with `isolate` (default) use the hub's own fixed world and two sun lights, otherwise the scene's, or the hub's if the scene has none. EEVEE needs a Blender that can use the GPU; if it fails, the error says to use `solid`. `camera="scene"`: render through the scene camera (tiles keep the render aspect). `timeline`: a count (2–48, spread over the frame range) or a list of frames: an animation strip, one fixed three-quarter view framing the whole motion (or the scene camera); the current frame (and subframe) and any unkeyed edits to animated properties (custom properties and NLA included) are restored after; a scene with unbaked simulations (rigid body, cloth, soft body, particles, fluid, Geometry Nodes simulation) is refused, since jumping frames resets their caches, unless `force=true` (the reply then warns). During any turntable the compositor, sequencer, render border, Freestyle, motion blur, simplify, background scene, view-layer material override, look, exposure and gamma are neutralised and then restored, so the sheet shows the model itself. An identical turntable of an unchanged model answers `unchanged` without an image; in rendered/cycles mode, materials that read images or other objects always re-render; the scene camera and timelines never reuse; `force=true` renders anyway. |
| `hub_scene` | Scene facts as text (no image): a header (object counts, active, selection, mode), optional `settings` line (file, engine, frame range, resolution, camera, HDRI, unit scale), then one line per object with `fields`: location, size (world bbox), ground (on ground / floating / below by), rotation, scale, parent, children, hidden, details (faces, bones, light power), materials, modifiers, animation, topology (quads, tris, ngons, non-manifold, boundary, loose, poles), weights (vertices no deform bone moves, deform bones without a group). `query` filters names, `root` lists a hierarchy, `limit` 20. |
| `hub_assets` | `action="search"`: `query` in `source` `polyhaven` (CC0 HDRIs, textures, models; ranked by name, tags and categories), `sketchfab` (downloadable models) or `polypizza` (low poly); `filters`: `type` (hdris/textures/models), `category` and `min_size_m` for Poly Haven; `category`, `licence` (`CC0`/`CC-BY`) and `animated` for Sketchfab and Poly Pizza; results capped at 24; `previews=N` (max 6) adds one thumbnail image. `action="import"` with `asset_id` (Poly Haven's `type` is looked up when omitted): models land in `Agent_<agent>` with their source, author and license as `asset_*` custom properties, scaled to `target_size` metres (required for Sketchfab); Poly Haven textures build a PBR material (`apply_to`: your objects); HDRIs set the world (exclusive lease). `resolution` 1k–8k (default 2k). Downloads (https only; API keys never follow a redirect to another host; zips checked for paths leaving their folder and for size) are cached in the state folder and happen outside Blender's main thread, so the window and other agents never wait on the network. Selection, active object and active collection are restored after an import. Sketchfab import needs `SKETCHFAB_API_KEY`, Poly Pizza needs `POLYPIZZA_API_KEY` (in the MCP entry's env). |
| `hub_view` | Frame a collection/objects: the next `hub_screenshot` looks there, and so does the app with *Follow* on. In window mode it moves the user's viewport (keeping the selection). |
| `hub_screenshot` | One picture of the scene, longest side `size` px (1024, 16:9), framed by the last `hub_view`; `shading` (`solid`/`material`/`rendered`/`wireframe`). In window mode: the user's 3D viewport as it is, or the whole window with `full=true` (their shading is restored). `image`: `"Render Result"`, an image in the file or an image file path instead of the scene. Returned as an image. |
| `hub_export_collection` | Save your collection to a `.blend`. `agent` required. Images that exist only in memory are kept next to it, and `hub_merge` puts them back: move both together. |
| `hub_merge` | Append collections from several `.blend` files (exclusive lease). Warns when one of them is in the scene already. Objects that are in no collection come in one that is called like the file; cameras of that kind stay out. |
| `hub_save` | Save the worker's file (copy by default; in-place needs exclusive). |
| `hub_agent_key` | Get a new `agent_key` for an agent your token is currently using. |
| `hub_list_workers` | Short status of all workers (leases, agents and what they do, busy, RAM; without a lease: whose `work` is in it, or `free`); `verbose=true` for everything (owners, modules, overlay, autosave). Never blocks on long jobs. |
| `hub_start_worker` / `hub_stop_worker` / `hub_restart_worker` | Lifecycle (stop refuses while other sessions hold leases; restart loads the newest autosave and keeps the window mode, also after the user closed the window; without the app it always opens a window, unless `gui=false`). |
| `hub_kill_worker` | Kill a stuck worker and restart it from its autosave (sole lease holder, or job overdue). |
| `hub_list_archives` / `hub_restore_archive` | Work archived when it was approved, or when a worker was recycled or its name reused, newest first (`name`: of the worker or of the work); restore it into a new worker with its agent keys. `hub_acquire` with its label is the usual way back. |

## The app (BlenderHub.exe)
Optional (see [Install](#install-humans)). Opens by itself when an agent starts working (without taking the keyboard from you), or from the **Blender Hub** desktop shortcut; on a Mac from `~/Applications` or Spotlight. Close it whenever you like: the agents go on, and it does not reopen on its own for 8 hours.

- **Bench:** one card per job in progress with a live 3D preview, the current step, triangles, parts, the running creation time and the number of reviews. Below, **Recent**: what was finished while you were not looking, marked *New* until you open it. What you did not open yet stays for a week; what you did, for a day.
- **History:** every model the agents ever made, newest first, with search by model, agent or file name. Each keeps its last shape in 3D, latest photo, agents, activity, creation date, total creation time and reviews. *Delete from history* removes the record, never a `.blend`. Models made before 0.15 are listed with what is known of them (date, agent and photo; not their time); `python previews.py` gives them their 3D shape from their autosaves.
- **Model:** click a card. Views: *Texture* (and *Unlit*), *No texture*, *Wireframe* (and *See through*), *Rendered* (Blender's materials under the hub's review light) and *Emissive*. List of parts (new ones green, changed ones amber; hide, isolate, frame), activity log with what each command changed, and the latest photo the agent took.
- **Grid, axes and view gizmo,** as in Blender, on Blender's grey background: button *Grid* or **G**. The spacing follows the zoom (powers of ten). Click a ball of the gizmo to look from that side, click it again for the opposite one, drag it to orbit; **numpad 1 / 3 / 7** are front, right and top, with **Ctrl** the opposite. The view stays in perspective. *Rendered* keeps the grey of the hub's sheets and *Emissive* a black background, to compare and to judge the glow.
- **Camera:** right button turns, **WASD** flies, **Q/E** down/up, **Shift** slow, wheel zooms, middle button pans, **Alt + left button** orbits, **F** frames, **1** to **5** change the view.
- English and Portuguese.

![History page of the app: finished models with their agents, dates, creation time and reviews](docs/images/history.png)

*The history: every model with its agents, date, size, creation time and reviews.*

**Creation time** is the time agents worked on the model, added up over every session, agent and review, also when somebody takes an old model up again a month later. Agents working on it at the same time count once, and it stops when nobody does anything for 5 minutes. **Reviews** counts the times a delivered model was worked on again or photographed by another agent; a review number in the label (`castle r3`) counts as that number. The hub records both by itself, also while the app is closed or not installed, and it costs no tokens.

<details>
<summary>How does it know the model again?</summary>

How does it know the model again? Files the hub saves carry a small custom property, `hub_model` (a random id, the creation date, the time and the number of reviews; no names or paths), on the scene or the exported collection. A renamed copy is the same model, and so is whatever is saved to the model's own file; a copy whose label **and** file name both say something else becomes a new one (until it is saved back to the file it came from: then it was a step on the way); a model rebuilt by its script under the same label goes on as that model. Several models built one after the other in one lease get an entry each when each is saved to a `.blend` of its own (or exported to one with `hub_export_collection`), also characters made of parts with the same names, or from one base file that is opened again for each (call it `..._base`, `..._rig` or `..._template` when the same lease makes it); files that differ only by a number, such as `rock_1` and `rock_2` or `rock1` and `rock2`, count as versions of one model: give each variant its own label and lease. An exported part that is put into another model leaves its own entry as it is; if it was made for that model (same name, or begun within a day and not used in another one before), the work on it counts there too. A part opened by its file is an entry of its own, also under the name of the whole.

</details>

<details>
<summary>How it stays light, and why quality is the same</summary>

How it stays light: a worker extracts its geometry only while someone looks, sends only what changed (an update of a 320k-triangle scene takes ~0.16 s; a material that mixes several images is painted once, ~0.15 s per 1K picture, and gives way to commands), and the app draws with its own small WebGL renderer, stopping when nothing moves. It costs **no tokens**. The view is for following the work; the agent's own sheets (EEVEE/Cycles, shown in the side panel) remain the reference for final quality. Procedural node materials are shown approximated and say so.

Quality is not affected: it is the same Blender. Sheets rendered by the shared render worker are **pixel-identical** to those of the job's own Blender (checked by `tests/test_app.py`); what cannot travel through a file copy exactly (unbaked simulations, unkeyed edits on animated values, scripted drivers, Python handlers, linked libraries, several scenes) is rendered by the job's own Blender instead.

</details>

| Measured on Blender 5.3 (RTX 3070) | Blender windows (0.14) | Without windows (0.15) |
|---|---|---|
| one idle job | 2.4 GB RAM, 1.26 GB VRAM | 0.23 GB RAM, 0 VRAM |
| 5 jobs after rendering, app included | ~12 GB RAM, ~6.3 GB VRAM (5 × one window) | **3.4 GB RAM, 1.2 GB VRAM** (~1.4 GB RAM once the render worker leaves) |
| time to start | 7.6 s | 4.9 s |
| typical session | ~11,770 tokens | ~11,900 tokens (with the new motion test and the rule of one Blender per model) |
| motion test of a 30-bone robot, 110 poses | a script of ~3,600 tokens per model | **~480 tokens** (call + answer), ~20 s |

## Window mode (optional)
Without the app, or with `gui=true`, `install.ps1 -Windows` or `BLENDER_HUB_GUI_DEFAULT=1`, the worker is a normal Blender window:
```powershell
python examples\demo_live.py          # opens a Blender window; two agents build a small scene
python examples\demo_live.py --close  # close it
```
The demo uses your real pool: its worker `live` takes one slot of the limit until you close it.
<details>
<summary>Window mode in detail: safety, live redraws and the panel</summary>

Commands are served by a timer (≤ 30 ms per tick), so the UI stays responsive and you can orbit while agents work. Extra safety in window mode:
- your Edit/Sculpt mode is exited before an agent command (otherwise leaving Edit Mode would overwrite the agent's mesh change);
- autosave ~5 s after any change, including your own manual edits (not during animation playback); 20 autosaves kept;
- closing with the window's X asks "Save?" as usual; pool recycling never closes a window.

**Live while a command runs.** Blender only redraws between commands, so a long `hub_exec` or a turntable would show nothing until it ends. The worker therefore redraws the 3D view during the command, only at safe points: after each top-level `bpy.ops` call returns (renders included), on the agent's own frame changes, when `link(ob)` adds an object, and after every turntable view (the panel shows `turntable 5/12`). Never inside an operator, a render, bake or composite job, a file load or undo, or outside Object Mode (drawing there can crash Blender: drawing from inside a render crashes the Vulkan backend). Throttled to at least `BLENDER_HUB_LIVE_EVERY` s apart (0.25; `0` turns it off) and to about a quarter of the time (the gap grows with the draw's own cost on big scenes); turntable draws are skipped while a viewport is in Material Preview / Rendered (it would start its own GPU render). Scripts that only set properties can call `refresh()` in `hub_exec`. Redraw time counts against the `hub_exec` timeout. This costs no tokens: nothing is sent back to the agent.

In window mode **you own everything**: your manual edits are not reported as violations.

**Live panel.** Every window shows, at the bottom-left of the 3D viewport (like Blender's own statistics overlay), how many agents are working in that Blender and who they are, updated every second:
```
Blender Hub  w1  |  2 agents working
roof  ·  house 3 roof: eaves and gutters  ·  running exec 3s  ·  lease 'house 3' shared       (green: running now)
      step: modeling the left gutter (3s ago)  ·  last: +2 (gutter_l, gutter_r) 40s ago  ·  14 objects, 8,240 faces
wall  ·  active, last command 12s ago  ·  lease 'garden wall' shared                          (white: active in the last minute; grey when idle)
      last: +1 (brick_17) 12s ago  ·  17 objects, 102 faces
```
- **Task** (`hub_note(task=...)`) and **step** (`note=` on `hub_exec` / `hub_turntable` / `hub_export_collection`) are what the agent says it is doing.
- **last** and the totals are seen by the hub itself after every command (objects added, `~` changed, `-` removed in the agent's collection), so you see what an agent did even if it never writes a note. It is approximate: `~` compares counts, transform, mesh and modifiers, so an edit that keeps vertex/face counts (or only changes a material) shows no `~`. Kept in memory only (reset when the worker restarts).
- At most 8 agents are listed (running first, then the most recent); the rest are summarized as `+N more`.

The same lines are in `hub_list_workers` (`overlay`, plus `agents_info` as data). Turn the panel off with `BLENDER_HUB_OVERLAY=0`.

</details>

## Shared modules (your kit in every hub_exec)
Point `BLENDER_HUB_MODULES` at Python files and every worker loads them into the `hub_exec` namespace — no more pasting a 2000-line helper kit into each call:
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -ClaudeDesktop -Module "K=C:\path\to\my_kit.py" -Test -Yes
```
- Format of the env var: `NAME=PATH` entries separated by `;` (`NAME` defaults to the file stem; ASCII letters, digits and `_`; `bpy`, `bmesh`, `mathutils`, `np`, `math`, `agent`, `coll`, `link`, `result`, `args`, `refresh` are reserved). Installer: repeat `--module NAME=PATH` for `install.py`, or give a comma list to `install.ps1 -Module "K=a.py","L=b.py"`. Each file is executed into its own dict, exactly like `K = {}; exec(open(path).read(), K)`, so code written for that pattern works unchanged: `K["Builder"](...)`.
- A changed file is reloaded on the next `hub_exec` (loading has a 60 s watchdog); a broken file, an invalid or a reserved name is reported in `hub_list_workers` (`modules`) and never blocks `hub_exec`.
- Every agent gets **its own instance** of each module (executed once per agent and file version): `K` is the kit functions' own globals, so `K["SCALE"] = 2; K["build"]()` works as in the plain pattern, and nothing an agent sets in its `K` reaches other agents. Modules must not change the scene when they are loaded.

## Configuration
Environment variables (set them in the MCP entry's `env`):

| Variable | Default | Meaning |
|---|---|---|
| `BLENDER_EXE` | auto-detect | Blender executable |
| `BLENDER_HUB_STATE` | `%LOCALAPPDATA%\blender-hub`; Mac: `~/Library/Application Support/blender-hub` | registry, logs, autosaves, archives, renders, history (3D copies of 2 GB at most in all: the models that rested longest lose theirs, not their record) |
| `BLENDER_HUB_MAX_WINDOWS` | from the computer | cap on open windows: what fits in three quarters of the RAM (~2.4 GB each) and four fifths of the video memory (~1.3 GB each) |
| `BLENDER_HUB_WINDOW_IDLE` | `3600` | a window saves and closes after N s with no lease, no command, no change by hand and not in front; `0` = never |
| `BLENDER_HUB_MODULES` | — | `NAME=PATH;...` Python files preloaded into every `hub_exec` (see Shared modules) |
| `BLENDER_HUB_OVERLAY` | `1` | live panel in windows (who is working); `0` hides it |
| `BLENDER_HUB_GUI_DEFAULT` | not set | not set: MCP tools open a Blender window only if the app is not installed; `1`: always unless `gui=false`; `0`: never unless `gui=true` (the Python API always defaults to background) |
| `BLENDER_HUB_APP` | `1` | open the app when an agent starts working; `0` = only from the shortcut |
| `BLENDER_HUB_SHARED_RENDER` | `1` | background jobs send their sheets to one shared render worker; `0` = each renders in its own process |
| `BLENDER_HUB_RENDER_IDLE` | `180` | seconds without a sheet until the shared render worker leaves |
| `BLENDER_HUB_PORT_BASE` | `9881` | first worker port (9876 is always skipped) |
| `BLENDER_HUB_MAX_WORKERS` | from the computer | pool limit: what fits in three quarters of the RAM (~0.7 GB set aside per job, more than an idle one uses; at least 4 GB stay for the rest), at most the processor threads minus 2. E.g. 32 GB and 20 threads: 18 |
| `BLENDER_HUB_MIN_FREE_MB` | a tenth of the RAM, 1500 at least | RAM that stays free: below it no other Blender starts (an idle one is saved and closed to make room) |
| `BLENDER_HUB_IDLE` | `7200` | background worker exits after N s with no lease and no command |
| `BLENDER_HUB_AUTOSAVE` | `5` | seconds after a change until the autosave (longer on files that take long to save); images painted in memory are saved too |
| `BLENDER_HUB_LIVE_EVERY` | `0.25` | window mode: seconds between redraws while a command runs; `0` = only between commands |
| `BLENDER_HUB_KILL_GRACE` | `60` | `hub_kill_worker` by time: seconds past the job's own deadline |
| `SKETCHFAB_API_KEY` | — | `hub_assets` import from Sketchfab (search works without it) |
| `POLYPIZZA_API_KEY` | — | `hub_assets` search and import from Poly Pizza |

## Recovery
- **Worker crashed or exited idle:** `hub_restart_worker(name)` loads its newest autosave and keeps the agent keys.
- **Pool was full and your worker got recycled / its name reused:** your error message says `RECYCLED` and where the work went; `hub_list_archives` lists archives; `hub_restore_archive(archive)` brings it back as `<archive>-r`.
- **Lost `agent_key`:** `hub_agent_key` with the token that still uses the agent, or an exclusive lease reissues it (recorded; the old key's owner is told who and when).
- Archiving never deletes work: if a folder cannot be moved (open file handles), it is copied and verified; if that fails, the worker is not recycled.

## Testing
```powershell
python tests\test_suite.py --max-workers 10 --jobs 20    # add --part core|life|window|mcp to run the parts side by side
python tests\test_app.py                                  # or render | robust | safe | live | export | server | rig | joints | photo | scatter | sources | kits | images | paint | reviews | again | closed | which | record | history | models | files | sets | mixups | newest | apart | rounds | between | rush | beside | handover | notices | saveback | pictures | names | previews | system | macapp
```
<details>
<summary>What the tests cover</summary>

`test_app.py` covers working without a window: shared sheets identical to local ones, the render worker killed halfway, unsaved images across a crash, in `hub_save` and through export and merge, hidden and instanced objects, the live model, materials against Blender's own render, the app's server, the history (clock, reviews, parts, crashes), which model is which (`which_model.py`: 135 cases, `random_days.py`: days of made-up work, both without Blender; `sets`, `files`, `mixups`, `newest`, `apart`, `rounds`, `beside`, `handover`, `notices`, `saveback`, `names` and, with several sessions at the same instant, `between` and `rush` with it), Blenders reused, closed and opened again, and the motion test (known angles and depths, more than 90 machines and bodies with a known answer, exact restoration of the scene). `test_suite.py` uses its own state folder and ports **9981+**, so it never touches real workers or your Blender. It starts up to 10 Blenders (needs ~3 GB of RAM besides what always stays free, a tenth of the total), briefly opens a few visible Blender windows (window-mode checks), and takes 4 to 8 minutes in one piece. 168 checks: pool, identity, leases, 18 kinds of cross-agent changes, false-alarm cases, watchdog, kill, autosave/restore, measure accuracy, turntable (solid, x-ray, wireframe, EEVEE, Cycles, scene camera, timeline), image capture, scene facts, asset libraries (skipped offline), window mode, MCP stdio protocol. Results go to `tests/results/`.

</details>

## Token budget
Images cost tokens by pixel count and stay in the conversation, so the hub keeps them small; text replies are compact JSON. Measured with `python tests/token_budget.py` (a typical modeling session: 1 acquire, 1 note, 25 exec, 4 turntables, 4 screenshots, 2 status calls; each reply counted once — images stay in the conversation, so their real cumulative cost is higher, which makes the image savings matter more). Version 0.15.0: **~11,900 tokens**.

<details>
<summary>Measurements per tool, and compared with the standard Blender MCP add-on</summary>

| | 0.9.0 | 0.10.0 | 0.11.0 → 0.13.0 |
|---|---|---|---|
| `hub_screenshot` (viewport only, ≤ 1024 px instead of the 1920×1009 window) | ~2,650 | ~850 | ~830 |
| `hub_turntable` (no list of frame paths in the reply) | ~1,480 | ~1,100 | ~1,090 (repeat of an unchanged model: ~70; 0.12.0 `rendered`: ~1,100, same as solid) |
| `hub_list_workers` (short by default) | ~300 per worker | ~50 per worker | ~50 per worker |
| `hub_exec` reply | ~40 | ~22 | ~10 |
| tool definitions + instructions | ~3,100 | ~2,560 | ~2,750 → ~3,130 (23 tools) |
| **typical session** | **~21,300** | **~11,100** | **~10,900 → ~11,260 (−47% vs 0.9.0)** |

### Compared with the standard Blender MCP addon
The same session, measured the same way against the standard addon (`mcp-for-blender` 2.3.1, installed as `blender-mcp`, with its Blender addon) on a throwaway Blender 5.3 window. Call mapping: `execute_blender_code` for `hub_exec`, `look(mode="angles")` for `hub_turntable` (at most 6 views per image, so 12 angles take two images), `look(max_size=...)` for `hub_screenshot`, and `get_scene_info` for `hub_list_workers` (different calls with different content, used as the status check of each). The hub session also includes `hub_acquire`, `hub_note` and `hub_release` (~67 tokens), which have no addon counterpart.

| | Standard addon | Blender Hub 0.13.0 | Difference |
|---|---|---|---|
| tool definitions + instructions (sent with every request) | ~6,070 (10 tools) | ~3,130 (23 tools) | **−48%** |
| review in 12 angles | ~1,150 (2 images of 6) | ~1,090 (1 sheet) | −5% |
| repeated review of an unchanged model | ~1,150 | ~70 | **−94%** |
| viewport capture at 1024 px | ~810 | ~830 | +3% |
| `exec` reply | ~8 | ~10 | +2 tokens |
| **typical session, same quality** (12 angles, 1024 px captures) | **~14,300** | **~11,260** | **−21%** |
| typical session, addon at its defaults (4 angles, 768 px captures; the hub still shows 12 angles at 1024 px) | ~11,700 | ~11,260 | −4%, with the hub showing more |

Feature parity (0.13.0): everything the addon offers except AI 3D/world generation, which is out of scope (the hub is for agents that model): scene facts, viewport/camera/angles/animation views in solid, x-ray, wireframe, material, EEVEE and Cycles, images such as the Render Result, and the Poly Haven, Sketchfab and Poly Pizza libraries.

Not in the session totals: repeated reviews (every review is counted as a new image there), the code an agent no longer re-sends when using `script=`, and parallel agents (the addon talks to one Blender on one port; the hub runs as many as the computer allows, configurable with `BLENDER_HUB_MAX_WORKERS`).

0.11.0 adds savings that do not touch quality (same views, same resolution, same review):
- **Repeated turntable of an unchanged model**: ~1,090 → ~70 tokens. Reuse happens only when every target is a **self-contained mesh** (no particle hair, no Geometry Nodes, no modifier pointing at another object or collection) and nothing it draws changed: its evaluated mesh and attributes, every modifier setting (render-only ones included), world matrix, mesh and object-linked materials with all their nodes, and the scene display settings. Anything else — curves, text, metaballs, booleans with outside cutters, `color="TEXTURE"`, `isolate=false`, a custom `tag`/`out_dir` — always renders. `force=true` always renders (use it if the earlier image is no longer in your context).
- **`hub_exec(script=..., args=...)`**: keep a build script in a file and edit only what changes between attempts instead of re-sending hundreds of lines of code each time (the code an agent writes usually costs more than any reply).
- **Replies without the lease block** while the lease is healthy (it appears when it expires in < 5 min or is lost): `hub_exec` replies ~22 → ~10 tokens.

</details>

Tips for agents: review with one `hub_turntable` instead of several screenshots, call `hub_screenshot` only when you need to see what the user sees, use the preloaded kit (`K`) and `script=` for long builds, and keep `result` small (return counts and names, not whole meshes).

## Design and limits
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design, the guarantees and the known limits (no undo in background Blender, C calls cannot be interrupted, scene-wide settings are shared, detection cost ≈ 45 ms per command with 20k vertices owned by others).

## Security
- The app's server listens on **127.0.0.1 only**, needs a random key (kept in the state folder, so that a window left open works again after a restart), checks `Host` and `Origin`, and can only read: it has no endpoint that runs anything in Blender. The only things it changes are the app's own: what was seen, and records you delete from the history. Worker secrets, lease tokens, agent keys and folders never reach the page (a path in a note or an error is cut down to its last name).
- Workers listen on **127.0.0.1 only** and require a per-worker secret (kept in the state folder; on a Mac never on a command line, which other accounts could read); leases require tokens. This separates sessions; it is **not** a sandbox.
- `hub_exec` runs **arbitrary Python** inside Blender with your user's permissions — the same trust level as any Blender MCP add-on. Only connect AI clients you trust.

## License
[MIT](LICENSE)
