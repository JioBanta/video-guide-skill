---
name: video-guide
description: Create instructional software feature-guide videos with synchronized AI narration. Use when the user asks to make, record, or generate a feature walkthrough, tutorial, demo, or how-to video (e.g. /video-guide Packaging, /video-guide Monthly Performance Report, /video-guide Create a two-minute walkthrough of stock transfers). Produces a storyboard for approval, Kokoro narration, a Playwright browser recording, and an H.264/AAC MP4 using the shared local runtime.
---

# Video Guide

Produce an instructional feature video for the current project: storyboard → Kokoro narration → Playwright recording → FFmpeg MP4, each stage a separate sequential process. Reuse the single shared runtime; never reinstall or duplicate it per project.

## Shared runtime and paths

- Runtime home: `VIDEO_GUIDE_HOME`, default `~/.video-guide` (Python 3.11 venv in `.venv`, Kokoro model files in `models/`). One runtime serves every project; never create one per project.
- Scripts are in this skill's `scripts/` folder (`run_guide.py`, the `stage*.py` files and their helpers). `SKILL` below means the folder that holds this file.
- Diagnostics first, always: `"$PY" "$SKILL/scripts/run_guide.py" --check-runtime`. If it reports errors, stop and report them. `scripts/setup_runtime.py` creates or completes the runtime (it downloads about 1 GB), so run it only with the user's approval. Warnings are differences from the tested versions; mention them and continue.

PowerShell:

```powershell
$Runtime = if ($env:VIDEO_GUIDE_HOME) { $env:VIDEO_GUIDE_HOME } else { Join-Path $HOME ".video-guide" }
$PY = Join-Path $Runtime ".venv\Scripts\python.exe"
$SKILL = "<folder that holds this SKILL.md>"
& $PY "$SKILL\scripts\run_guide.py" --check-runtime
```

bash or zsh (on Windows the interpreter is `.venv/Scripts/python.exe`):

```bash
PY="${VIDEO_GUIDE_HOME:-$HOME/.video-guide}/.venv/bin/python"
SKILL="<folder that holds this SKILL.md>"
"$PY" "$SKILL/scripts/run_guide.py" --check-runtime
```

The commands below are written for bash; in PowerShell start them with `& $PY`.

## Guide directory layout (relative to current project)

Default root is `<cwd>/guides/`; override with `--output-root <dir>` or `$env:VIDEO_GUIDE_OUTPUT_ROOT` (both replace the `guides` base; the guide slug is appended).

```
guides/<guide-slug>/
  storyboard.md                 <- approved plan (human-readable source of truth)
  guide-config.json             <- machine config: target, settings, scenes, approval
  <guide-slug>.mp4              <- final deliverable
  scenes/<NN>-<scene-slug>/     <- per scene: narration.txt (as spoken), narration.wav, scene.json
  artifacts/                    <- recording.webm, narration.wav (combined), subtitles.srt,
                                   qa_*.png, ffmpeg_encode.log, measurements*.json
```

Slugify the guide name from `$ARGUMENTS` (lowercase hyphenated). Show the resolved guide path in the storyboard presentation. Never overwrite an existing guide directory or final MP4 without explicit user instruction (`--force`).

Git hygiene: recommend (never auto-apply) the rules in `templates/gitignore.snippet` — generated media/intermediates ignored, storyboards/configs optionally tracked. Adding ignore rules to a project requires separate user approval.

## Default production settings (configurable in guide-config.json `settings`)

1920×1080 · 15 fps · voice `af_sarah` · speed 1.0 · Kokoro CPU FP32 · H.264 (libx264 `veryfast`, CRF 20) · AAC 128k · plain output unless the guide has a `presentation` block (new guides from the template do). Timing: 0.5 s lead-in, at least 0.4 s between sentences, 0.5 s tail. Readiness: `max_loading_s` 2, `max_load_s` 45, `max_overrun_s` 6, `result_hold_s` 2.

## Workflow

### Stage 1 — Feature discovery (read-only)

Investigate the requested feature from documentation, source code, and (if a safe dev/test instance is available) browser inspection. Establish business purpose, audience, supported workflows, business rules, permissions, and required test data. **Verify actual behaviour; never invent functionality.** Choose one representative end-to-end workflow. Do not record production systems or confidential data without explicit authorisation. If environment, credentials, business rules, or permitted operations are uncertain, stop and ask.

### Stage 2 — Storyboard (approval gate)

Create `guides/<slug>/storyboard.md` (template: `templates/storyboard.example.md`) and `guide-config.json` (template: `templates/guide-config.example.json`). Per scene: purpose, narration text, browser actions (generic types below), expected behaviour, estimated duration, test data (fictional), permissions. Present the storyboard to the user and **wait for approval before any narration or recording**. On approval set `approval.storyboard_approved: true` in the config — the stage scripts refuse to run without it.

Generic recording actions (guide-config `actions`): `click`, `hover`, `fill`, `type` (sequential typing, `delay_ms`), `select` (`label` or `value`), `press`, `upload`, `drag`, `check` (below), `wait` (`ms`/`s`, a deliberate instructional pause only), `assert_visible`, `assert_hidden`, `scroll`, `navigate` (`url`). Any action may add `expect_url` (substring the URL must contain afterwards). Selectors belong in the guide config and must match exactly one element.

**Keys, files, dragging and checkboxes.**

```json
{ "type": "press",  "key": "Control+K" },
{ "type": "press",  "key": "Enter", "selector": "#query" },
{ "type": "upload", "selector": "#import-button", "file": "items.csv" },
{ "type": "drag",   "selector": "#order-1042", "to": "#packed", "expect": "#packed #order-1042" },
{ "type": "check",  "selector": "#fragile" },
{ "type": "check",  "selector": "#notify", "checked": false }
```

- `press`: one key or combination in Playwright's names (`Enter`, `Escape`, `ArrowDown`, `F2`, `Control+Shift+P`; `Ctrl` is not a name). `ControlOrMeta` follows the recording machine. In a combination the letter's case follows Shift, as on a keyboard. With `selector` that element gets the focus first; without it, whatever has the focus gets the key. Browser shortcuts (new tab, print, zoom) are not part of the page and do nothing in the recording.
- `upload`: `selector` is the visible button, label or file input that opens the file picker; `file` or `files` are fictional test files **inside the guide folder** (anything outside is refused). The picker window itself is not recorded. Changing a file needs a new recording. Drop-only areas and apps that use `showOpenFilePicker` are not supported.
- `drag`: drags `selector` onto `to`, with HTML drag-and-drop or mouse events; either may be outside the window. A drop that misses or is refused raises no error of its own, so **always give it a postcondition**: `"expect": "<selector>"`, or an assertion right after it. `expect` must appear because of the drop: the take fails if it is already visible beforehand, or is not visible within `timeout_ms` (default 10000) afterwards. The drag is never repeated. An assertion or `expect_url` that was already true before the drag proves nothing. The recording does not show the browser's drag image: with HTML drag-and-drop the item stays put until it is dropped, so say what is moving, and consider highlighting the target (`"focus": {"highlight": true, "selector": "#packed"}`). A drag takes about 2 s; give its sentence enough words.
- `check`: sets a checkbox, radio button or switch to `checked` (default `true`). Point at the visible control (its label when the input is hidden). It clicks once, then waits up to `timeout_ms` (default 10000) for the state, so a control that changes only after the server replies works; raise `timeout_ms` for a slow one. It never clicks again. A control already in that state is not clicked, and you are warned. A radio button cannot be unchecked. For a control that disappears or is replaced by something else when clicked, use `click` and assert the result; for one that changes at once and reverts if the server refuses, add an assertion of what the server's success shows.
- All four are treated as writes unless marked `"mutates": false`, and are validated before the browser opens. Keys starting with `_` are notes and are ignored.

**Drop areas that appear only during the drag are not supported** by the built-in `drag`: the recorder waits for `to` before it starts. A guide-specific record script can do it (the drawn pointer does not follow this drag, and `expect` is not checked, so assert the result):

```python
def perform(page, action, default):
    if action["type"] != "drag":
        return default(page, action)
    source, target = page.locator(action["selector"]), page.locator(action["to"])
    source.hover()
    page.mouse.down()
    box = source.bounding_box()  # move a little first, so that the drag starts
    page.mouse.move(box["x"] + box["width"] / 2 + 10, box["y"] + box["height"] / 2 + 6, steps=5)
    target.wait_for(state="visible", timeout=5000)
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y, steps=20)
    page.mouse.move(x + 1, y)
    page.mouse.up()
```

**Beats.** A scene is either `narration` + `actions`, or `beats: [{narration, actions}, ...]`. Give each distinct action or response its own beat with its own sentence: a beat's audio starts only when its first target is ready, so a sentence about a result belongs in a beat that begins with `assert_visible` of that result. Do not pad narration to cover loading time.

**Narration.** Complete sentences, one idea each, in the second person and in the app's own words. Names, numbers and results spoken must be the ones on screen: check them against the rehearsal screenshots (`artifacts/rehearsal_*.png`) before recording. Say what the step is for, not only what to press. Never misspell narration to steer the voice (it is also the caption); use pronunciation entries or `spoken`, below. Stage 1 and rehearsal warn about sentences without closing punctuation.

**Captions and pronunciation.** `narration` is the approved wording and the only text shown: captions and `.srt` use it unchanged. The voice gets the same text with pronunciation entries substituted, so fix a mispronunciation there:

```json
{
  "pronunciation": { "SKU": "skew", "SKUs": "skews" },
  "scenes": [
    { "id": 1, "pronunciation": { "SKU": "S K U" }, "narration": "SKU is short for stock keeping unit." },
    { "id": 2, "narration": "Allow about 5 s.", "spoken": "Allow about five seconds." }
  ]
}
```

- Layers, later wins for the same term: the shared dictionary, the guide's `pronunciation`, the scene's, the beat's. `{"SKU": "SKU"}` switches an earlier entry off.
- Terms are case-sensitive whole words or phrases, so list plurals and capitals separately. The longest term wins and a replacement is never substituted again.
- Shared dictionary: `pronunciation.json` in the runtime home, used by every guide on the machine (example: `templates/pronunciation.example.json`). `VIDEO_GUIDE_PRONUNCIATION=<file>` uses another file, for example one a team tracks in git (a relative path starts from the folder you run the command in). It is the user's file: propose entries and change it only with their approval. Put terms that must travel with a project in the guide.
- `spoken` (scene or beat) replaces the narration as voice input, when substitution is not enough. It must say the same thing as the narration; show both in the storyboard. Pronunciation entries apply to it too.
- Editing the shared dictionary never invalidates an existing guide by itself: stages 2 and 3 use the entries each clip was made with, and the next stage 1 run picks up the change. New audio means a new recording. Changing only the narration of a `spoken` scene or beat needs neither: `--stages 3 --force`. (A scene with no `slug`, `purpose`, `title` or `name` takes its folder name from `spoken`, so editing the captions does not move it.)
- A misspelled or misplaced `pronunciation` or `spoken` field (`pronounciation`, `spokne`, `spoken` inside an action) is refused. Other annotation keys are free.
- Stage 1 prints `spoken as ...` wherever the voice input differs from the caption. Add entries for what has actually been heard or checked, then have the user listen.

**Focus and transitions (presentation guides only).** Add `"focus": "zoom"`, `"highlight"` or `"zoom+highlight"` to the few actions the viewer must not miss, at most about one per beat. `"focus": {"zoom": true, "selector": "#dialog"}` points at something other than the action's own target, such as the dialog a click opens. Add `"transition": "fade"` to a scene that moves to a different view; it applies to the first large change of the picture in that scene and is skipped if there is none.

**Read-only and writes.** Set top-level `"read_only": true` for workflows that change nothing (writes are then also blocked in the browser). Otherwise mark every `click`/`fill`/`type`/`select`/`press`/`upload`/`drag`/`check` with `"mutates": false` (cannot change data) or `true`; unmarked ones are treated as writes. Base this on the source code, never on guesswork. Writing workflows need an authorised test environment and a restore plan agreed with the user before the first take.

**Final result.** The last scene or beat must end with `assert_visible`/`assert_hidden` after its last action. The assertion is re-checked before the video ends and the result is held for `result_hold_s`.

For flows generic actions cannot express, write a guide-specific record script inside the guide's `artifacts/` that calls `stage2_record.record(guide_dir, cfg, force=..., exec_action=fn)`, where `fn(page, action, default)` handles the special action and calls `default(page, action)` for the rest. Do not copy the recording loop (stage 3 rejects recordings without a plan). For `press`, `upload`, `drag` and `check`, the readiness wait and field checks happen inside `default`: an action the script handles itself may use any fields (apart from `show_keys` on a `press`, which stage 3 reads) and gets no wait, so it must wait for what it needs. A field that would be wrong for the built-in action is listed as a warning before the run, and fails the step if the script hands it to `default`. Show the script to the user before recording.

Target: `{"type":"url","url":"http://localhost:<dev-port>/..."}` for dev/test only, or `{"type":"local_file","path":"demo-page.html"}` for offline pages. Optional `target.storage_state` (user-supplied session file). Never embed passwords in config or scripts; never modify application source merely to facilitate recording.

`target.storage_state` must exist, be unexpired and, inside a git repository, be ignored by git (otherwise the run is refused). Reference an existing session file in place rather than copying it, and delete any temporary session file after testing.

Page readiness is automatic: before every action the recorder waits until no loading indicator is visible, no document/fetch request is pending, and the target is visible, enabled and still. Options under `target`: `busy_selector` (default covers `aria-busy`, skeleton, spinner and progressbar elements; `""` disables), `wait_for_network` (`false` for pages that poll constantly), `ready_selector` and `ready_timeout_ms` (first page load), `allow_write_urls` (POSTs a read-only app needs in order to read). Prefer a production build of the app over a dev server when one is available: dev mode compiles slowly and shows its own indicator in the video.

**Browser.** The default is Playwright's headless Chromium. An optional top-level block changes it:

```json
"browser": { "engine": "chromium", "channel": "chromium", "headless": true }
```

`channel` is `chromium` (the full browser build, which includes a PDF viewer), `chrome` or `msedge` (installed browsers); `engine` may be `firefox` or `webkit` after `playwright install <engine>` (both record, but neither shows PDF previews). **If the workflow shows a PDF preview, set `"channel": "chromium"`** — the default headless browser has no PDF viewer and records a blank box (rehearsal and recording warn about this). No custom recording script is needed. Changing the browser needs a new recording.

### Stage 3 — Narration (stage1_tts.py)

Per-scene WAVs under `scenes/<NN>-<slug>/` with measured durations. Regenerate one scene without touching others:

```bash
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug> --stages 1 --only-scene 2
```

Reuse is automatic when the spoken text, voice, speed, lang and the WAV itself are unchanged (hashes in `scene.json`, which also records `caption_text`, `spoken_text` and the shared entries used). Use `--force` to re-synthesize; re-synthesized audio is not bit-identical, so it also invalidates the recording.

Only the exact scene folders named by the current config are read. Folders left by renamed or removed scenes are ignored and kept. Give each scene an explicit `slug` so editing narration does not rename its folder; scene ids must be unique.

### Stage 4 — Rehearsal, then recording (stage2_record.py)

Rehearse first. It uses the same actions with no video, checks sign-in, selectors, load times and narration fit, and stops before the first possible write:

```bash
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug> --rehearse
```

**Screens after a save.** The main pass cannot go past the first possible write, so it lists what it `not_rehearsed`. Check those screens against records that already exist, with scenarios the user has agreed to:

```json
"rehearsal": { "scenarios": [ {
  "name": "after-save",
  "authorized": true,
  "url": "http://localhost:3000/items",
  "setup": [],
  "scenes": [3, 4],
  "replace": { "DEMO New Item": "DEMO Existing Item" }
} ] }
```

A scenario opens `url` (same server as the target; `path` for local pages), runs the read-only `setup` actions, then the listed scenes with `replace` applied to selectors, URLs and texts. Actions that may write are left out, never performed, and write requests are blocked. Mark an action `"rehearse": false` when it only makes sense right after a real save (a toast, for example). Set `authorized: true` only after telling the user which existing records it opens. A scenario does not measure how long the save itself takes.

Then record. A take fails (keeping any earlier good recording) if a target never becomes ready, a beat runs more than `max_overrun_s` past its sentence, a visible action starts more than 1 s after its sentence ends, or the outcome check does not hold. Read `artifacts/measurements_stage2.failed.json` and `failure.png`, fix the cause, and try once more; do not loop. **Actions are never repeated automatically** (only an aborted page navigation is retried once). After a take that may have written data, restore it, then pass `--confirm-data-reset`. A single scene cannot be re-recorded alone, because later scenes depend on earlier state.

**When a take fails**, its video, timing, pointer and element data are kept (`measurements_stage2.failed.json`, `recording.rejected.webm`; earlier attempts move to `artifacts/failed_takes/`). `failure_class` is `critical` (a step or outcome check failed: the video does not show the workflow, so it must be recorded again), or `timing` / `post_processing` (everything on screen succeeded). Only the latter can be recovered, without opening a browser or repeating any action. For a timing failure, revise the narration of the beats named (with the user's approval, still describing what is on screen), then:

```bash
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug> --stages 1,2,3 --recover
```

Recovery applies the recorder's own checks to the existing video. It refuses any change other than narration, including looser thresholds, and prints how much longer each sentence could be. Give scenes an explicit `slug`, or editing the narration renames the scene. Problems with optional effects (pointer tracking, zoom, highlight) are warnings in `effect_warnings` and never fail a take.

`--reuse-recording` reuses only a recording whose narration, audio, settings, scene order/ids, actions, target (including a local page's content) and file hash all still match; otherwise it prints why and stops (`--force` re-records). Changes inside a running app cannot be detected.

### Stage 5 — Assembly (stage3_assemble.py)

The recorder flashes a full-screen magenta marker before timeline zero and after the end; stage 3 measures the timeline from those frames. It removes the pre-roll and the middle of loading stretches longer than `max_loading_s` **in which the picture does not change** (so responses and brief messages survive), places each sentence where its beat starts, and never stretches or trims narration. The MP4 replaces `<slug>.mp4` only if all timing checks pass; otherwise it is kept as `artifacts/<slug>.rejected.mp4`. Overwrite requires `--force`. Recordings from older versions must be re-recorded.

### Presentation effects (`presentation` block)

Without the block, output is the plain recording and `settings.subtitles` controls burned-in captions. `"presentation": {}` enables the professional preset below (`settings.subtitles` is then ignored). Override single values, or set a section to `false`.

```json
"presentation": {
  "cursor":    { "enabled": true, "click_ripple": true, "size": 1.0 },
  "zoom":      { "enabled": true, "max_scale": 1.5, "ease_s": 0.5 },
  "highlight": { "enabled": true },
  "keys":      { "enabled": true, "seconds": 1.6 },
  "subtitles": { "enabled": true, "placement": "band", "srt": true, "max_chars": 42, "font_size": 38 },
  "intro":     { "enabled": true, "seconds": 2.5, "company": null },
  "outro":     { "enabled": true, "seconds": 2.0, "text": null },
  "fade_s": 0.4,
  "transition_s": 0.3
}
```

- `placement: "band"` scales the app, keeping its aspect ratio, above a caption strip so captions never cover it. `"overlay"` keeps full size and moves a caption to the top when it would cover the pointer or highlight.
- `keys` shows each `press` as key caps near the bottom of the picture (moved if it would cover the pointer or a highlight) until the next one. It is drawn in stage 3, never recorded. On an action, `"show_keys": false` hides it and `"show_keys": "⌘+K"` changes the label, for example for a Mac audience (`+` separates the caps; no cap may be blank). The symbols `⌘ ⇧ ⌥ ⌃ ⏎ ↵ ⌫ ⇥ ⎋` are drawn with a symbol font, or as their names (`Cmd`, `Shift`, ...) on a machine that has none; check `qa_keys_*.png`. `keys.seconds` is a number above 0. Plain output shows nothing, so the narration must name the keys.
- The intro shows the config `title` (and `company`); the outro shows `outro.text` or the title. Both are part of the timeline, so narration and subtitles are offset by the intro. A matching `<slug>.srt` is written beside the MP4.
- The recording stays clean: the pointer, ripple, zoom and highlight are drawn in stage 3 from positions the browser reported while recording. **Changing presentation settings, `focus` or `transition` never needs a new recording or new narration:** `run_guide.py --slug <slug> --stages 3 --force`.
- Exceptions: a recording made before this feature, or a `focus` with a new custom `selector`, needs `--stages 2,3 --force`. Pointer movement is only smooth in takes recorded with the cursor enabled.
- An effect is dropped, with a `note:` in the output and `focus_notes`, when its target is not visible long enough; a target too large to zoom is only highlighted. Read these notes.
- Assembly takes noticeably longer than plain output (each frame is composed), and needs several hundred MB of memory.
- After assembly, look at `artifacts/qa_*.png` (intro, each focus, click, shortcut, transition, longest caption, final result, outro).

**Clean recordings.** Use fictional data, close notifications and banners through normal storyboard actions, and record a production build so no developer overlay appears. Never inject styles or scripts to hide elements, warnings or defects; report them instead.

### Stage 6 — Quality verification

Report from `artifacts/measurements.json`: resolution/duration/codecs, audio completeness (no clipping, audible RMS, not truncated), timing checks (`failed_checks`, measured pre-roll and `clock_drift_s`, audio/video lag), narration↔action sync table (+drift, `observed_change_s`: first visible change near the action, empty when the change is too small to detect), loading time cut, expected browser outcomes (assertions/QA frames in `artifacts/qa_*.png`), per-stage wall time and peak RSS, and cleanup (stage processes exited). **Always flag as requiring manual playback:** voice pronunciation/naturalness, subjective motion smoothness, and whether each spoken step matches what is on screen — automated checks measure timing, not meaning.

Full pipeline (stages run as separate processes, fail-fast):

```bash
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug>
# resumable examples:
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug> --stages 3 --force
"$PY" "$SKILL/scripts/run_guide.py" --slug <slug> --stages 2,3 --reuse-recording --force
```

Presentation example (offline): copy `templates/presentation-demo.html` and `templates/presentation-demo.config.json` (as `guide-config.json`) into a new `guides/presentation-demo/`. For pronunciation and `spoken`, use `templates/pronunciation-demo.config.json` with the same page in `guides/pronunciation-demo/`.

Keys, upload, drag and check (offline): copy `templates/actions-demo.html`, `templates/actions-demo-items.csv` and `templates/actions-demo.config.json` (as `guide-config.json`) into a new `guides/actions-demo/`.

Regression tests (no models or app needed): `"$PY" -B -m unittest discover -s "$SKILL/tests"`.

Offline regression fixture: copy `templates/demo-page.html` and `templates/offline-demo.config.json` (as `guide-config.json`) into a new `guides/offline-demo/` and run the full pipeline — no app, server, or network needed.

## Safety rules (non-negotiable)

- Discovery read-only; recording only against verified dev/test environments with fictional data.
- Never record production or confidential customer data without explicit authorisation.
- Rehearsal never writes. A rehearsal scenario needs the user's agreement before `authorized` is set.
- Never assume permission for destructive or financially consequential transactions; stop and clarify when operations, credentials, or business rules are uncertain.
- Do not commit, push, deploy, or modify application source for recording. Do not stop unrelated processes/services. Keep artifacts under `guides/`, separate from source files.
- Local Kokoro/Playwright/FFmpeg only — no paid APIs or external model providers. Use the currently selected agent/model; the `/video-guide` command intentionally pins neither.

## Known limitations

Plain (no `presentation`) output shows no mouse pointer, so its narration should not say "point" or rely on the pointer; the drawn pointer in presentation output is always an arrow; the file picker and drag images are not recorded; the built-in drag cannot use a drop area that appears only once the drag starts; 1.5× zoom enlarges recorded pixels, so small text is slightly soft; 15 fps motion is visibly stepped; pronunciation needs human playback review; complex flows (wizards, drop-only uploads, auth) may need a guide-specific record script; defaults are sized for a modest CPU-only machine — raise fps/quality only on request.
