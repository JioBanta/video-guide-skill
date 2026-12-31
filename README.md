# video-guide

An agent skill that turns "show how this feature works" into a narrated MP4.
The agent reads your project, proposes a storyboard, and after you approve it,
records your **dev or test** app in a real browser with a synthetic voice,
pointer, zoom, highlights and subtitles. Everything runs on your machine: no
paid API and no cloud service.

1. **Storyboard**: scenes, narration and browser actions, for your approval.
2. **Narration**: Kokoro text-to-speech on the CPU.
3. **Rehearsal**: checks selectors, sign-in, load times and timing without writing.
4. **Recording**: Playwright waits for the app to be ready before every action.
5. **Assembly**: FFmpeg builds the video and verifies the timing before it saves it.

## Requirements

- Python **3.11** (the only tested version)
- About 1.5 GB of disk space, and internet access during setup only
- A coding agent that loads skills (built for [OpenCode](https://opencode.ai)), or just a terminal

## Install

Run these from the root of this repository.

### 1. Create the runtime

Windows (PowerShell):

```powershell
py -3.11 skills\video-guide\scripts\setup_runtime.py
```

macOS:

```bash
python3.11 skills/video-guide/scripts/setup_runtime.py
```

Linux:

```bash
python3.11 skills/video-guide/scripts/setup_runtime.py --with-deps   # uses sudo for Chromium's system libraries
```

This creates `~/.video-guide` with its own virtual environment, installs the
pinned packages (FFmpeg comes with `imageio-ffmpeg`), installs Playwright's
Chromium, downloads the two Kokoro model files (354 MB, checksum verified) and
checks the result. Running it again is safe.

| Option | Effect |
|---|---|
| `--home DIR` | install somewhere else; then set `VIDEO_GUIDE_HOME=DIR` |
| `--python PATH` | use a specific Python 3.11 |
| `--skip-browser`, `--skip-models` | you already have them |

Behind a proxy, set `HTTPS_PROXY`. Offline, put `kokoro-v1.0.onnx` and
`voices-v1.0.bin` (from the
[model-files-v1.0 release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0))
in `~/.video-guide/models/` and use `--skip-models`.

### 2. Install the skill

Windows (PowerShell):

```powershell
$oc = "$HOME\.config\opencode"
if (Test-Path "$oc\skills\video-guide") { throw "A video-guide skill is already installed; move it first." }
New-Item -ItemType Directory -Force "$oc\skills", "$oc\commands" | Out-Null
Copy-Item -Recurse skills\video-guide "$oc\skills\"
Copy-Item commands\video-guide.md "$oc\commands\"
```

macOS and Linux:

```bash
oc="$HOME/.config/opencode"
test -e "$oc/skills/video-guide" && echo "Already installed; move it first." || {
  mkdir -p "$oc/skills" "$oc/commands"
  cp -r skills/video-guide "$oc/skills/"
  cp commands/video-guide.md "$oc/commands/"
}
```

Other agents that read `SKILL.md` folders (for Claude Code,
`~/.claude/skills/video-guide/`) need only the skill folder. Those have not been
tested.

## Try it: the offline demonstration

A fictional stock app in one HTML file. No server, account or network needed.

Windows (PowerShell):

```powershell
$skill = "$PWD\skills\video-guide"
$py = "$HOME\.video-guide\.venv\Scripts\python.exe"
New-Item -ItemType Directory -Force demo\guides\presentation-demo | Out-Null
Copy-Item "$skill\templates\presentation-demo.html" demo\guides\presentation-demo\
Copy-Item "$skill\templates\presentation-demo.config.json" demo\guides\presentation-demo\guide-config.json
Set-Location demo
& $py "$skill\scripts\run_guide.py" --slug presentation-demo
Set-Location ..
```

macOS and Linux:

```bash
skill="$PWD/skills/video-guide"
py="$HOME/.video-guide/.venv/bin/python"
mkdir -p demo/guides/presentation-demo
cp "$skill/templates/presentation-demo.html" demo/guides/presentation-demo/
cp "$skill/templates/presentation-demo.config.json" demo/guides/presentation-demo/guide-config.json
(cd demo && "$py" "$skill/scripts/run_guide.py" --slug presentation-demo)
```

The video is `demo/guides/presentation-demo/presentation-demo.mp4`, with a
matching `.srt`.

## Use it on your project

Start your app in a dev or test environment, then ask the agent:

```
/video-guide Stock transfers
/video-guide Create a two-minute walkthrough of adding a product
```

It replies with a storyboard and waits. Nothing is narrated or recorded until you
approve. Output goes to `guides/<name>/` in your project; add
`skills/video-guide/templates/gitignore.snippet` to your `.gitignore` if you do
not want generated media committed.

By hand, with `$PY` the runtime's Python and `$SKILL` the skill folder:

| Command | Does |
|---|---|
| `"$PY" "$SKILL/scripts/run_guide.py" --check-runtime` | diagnose the installation |
| `... --slug NAME --stages 1` | narration only |
| `... --slug NAME --rehearse` | rehearse without writing or recording |
| `... --slug NAME` | narrate, record, assemble |
| `... --slug NAME --stages 3 --force` | change effects without recording again |
| `... --slug NAME --stages 1,2,3 --recover` | re-check a failed take without recording again |

The full reference, including the guide file format, is in
[`skills/video-guide/SKILL.md`](skills/video-guide/SKILL.md).

### Pronunciation

Captions show the narration as written; only the voice gets substitutions. Put
terms in the guide (`"pronunciation": {"SKU": "skew"}`), or in
`~/.video-guide/pronunciation.json` to use them in every guide
([example](skills/video-guide/templates/pronunciation.example.json)).

### Keys, uploads, dragging and checkboxes

Storyboards can `press` shortcuts, `upload` test files, `drag` and `check`.
Presentation videos show each shortcut as on-screen key caps. See
[the actions demonstration](skills/video-guide/templates/actions-demo.config.json).

### Browser

Add to `guide-config.json` if the default headless Chromium is not enough:

```json
"browser": { "channel": "chromium" }
```

Use it for **PDF previews** (the default headless browser shows them blank).
`channel` can also be `chrome` or `msedge`; `headless: false` shows the window;
`engine` can be `firefox` or `webkit` after
`<runtime python> -m playwright install firefox` (both record, but neither shows
PDF previews).

### Rehearsing what happens after "Save"

Rehearsal never writes, so it stops at the first action that could, and lists the
actions it did not reach. To check those screens, point a scenario at a record
that already exists:

```json
"rehearsal": { "scenarios": [ {
  "name": "after-save", "authorized": true,
  "url": "http://localhost:3000/items",
  "scenes": [3, 4],
  "replace": { "DEMO New Item": "DEMO Existing Item" }
} ] }
```

### When a take fails

The video and its timing data are kept. If every step succeeded and only the
timing rules failed, rewrite the sentence it names and run with `--recover`: the
same checks are applied to the same video, and nothing is clicked or saved again.
A take in which a step or an outcome check failed must be recorded again.

## Safety

- Record only dev or test environments with fictional data. Videos and
  screenshots show whatever is on screen.
- Rehearsal stops before anything that could write; mark an action
  `"mutates": false` only if it cannot change data. Blocking write requests is a
  second line of defence, not the guarantee.
- A take that saved data is never repeated automatically.
- Sign-in uses a session file you create (`target.storage_state`). Keep it out of
  git (the recorder refuses one that git would commit) and delete it afterwards.
  Never put passwords in a guide file.

## Troubleshooting

| Problem | Fix |
|---|---|
| `check failed` / `no virtual environment` | run `setup_runtime.py`, or set `VIDEO_GUIDE_HOME` to your runtime |
| `Python 3.11 was not found` | install 3.11, or pass `--python PATH` |
| `Chromium does not start` on Linux | `setup_runtime.py --with-deps` |
| `could not start the browser 'chrome'` | install Chrome, or use `"channel": "chromium"` |
| PDF preview is blank in the video | `"browser": {"channel": "chromium"}` |
| `authentication: the app redirected` | the session file is missing or expired |
| `not ready after 45s` | check the selector; for pages that poll, set `target.wait_for_network: false` |
| `starts N s after its sentence ended` | give that action its own sentence (a new beat) |
| `an earlier take may have changed data` | restore the data, then `--confirm-data-reset` |
| Download fails a checksum | run setup again |

## Platform support

| Platform | Status |
|---|---|
| Windows 11 | **Tested**: install into an empty user profile, offline demonstration, test suites |
| macOS, Apple silicon | **Not tested.** The pinned packages resolve; nothing has been run there |
| macOS, Intel | **Does not install**: the pinned `onnxruntime` has no build for it |
| Linux, x86_64 and arm64 | **Not tested.** The pinned packages resolve; nothing has been run there |

Reports from macOS and Linux are welcome.

## Tests

```bash
"$PY" -B -m unittest discover -s skills/video-guide/tests
```

No models or application needed; they record local pages and take a few minutes.

## Licence

MIT, see [`LICENSE`](LICENSE). The tools it installs have their own licences,
some of them GPL: see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
