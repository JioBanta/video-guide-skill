"""Stage 2 (separate process): readiness-driven Playwright recording and rehearsal.

Target and actions come from guide-config.json (never hardcoded app logic):
  target: {"type": "url", "url": "http://localhost:3000/..."}  (dev/test only)
       or {"type": "local_file", "path": "demo-page.html"}    (relative to guide dir)
  actions per scene or beat: click | hover | fill | type | select | press | upload |
                             drag | check | wait | scroll | navigate |
                             assert_visible | assert_hidden
Each action is {type, selector?, text?, value?, label?, url?, timeout_ms?,
mutates?, expect_url?}; press takes `key`, upload `file` or `files`, drag `to`
and check `checked` (actions.py). A drag may add `expect`, the selector that must
appear because of the drop.

Before every action the recorder waits until the app is ready (page_ready.py).
A beat's narration starts once its first target is ready, so speech follows the
screen instead of fixed windows. Unchanging loading time beyond max_loading_s is
cut in stage 3. The video clock is measured from sync markers in the recording.

--rehearse runs the same actions without video or narration pacing, only as far
as the workflow is declared read-only. `rehearsal.scenarios` in the config check
the screens after a save against existing records the user has authorized; no
write is performed there either.

A failed take keeps its recording and timing data. --recover re-checks a take
whose steps and outcome checks all succeeded, without opening a browser.

Guide-specific scripts must call record(..., exec_action=fn) instead of copying
this loop. fn(page, action, default) handles special actions and calls
default(page, action) for the rest. For press, upload, drag and check, the
readiness wait and the field checks happen inside `default`, so an action the
script handles itself is left alone.
"""
import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from actions import NEW_ACTIONS, check_action, check_show_keys, pressed_key, upload_files
from artifacts import (diff_inputs, file_sha256, incomplete_sentences, planned_units,
                       recording_inputs, resolve_scenes)
from guide_config import browser_settings, load_config, require_approved, slugify
from measure import PeakSampler
from page_ready import NotReady, Watcher
from presentation import ease, focus_of, resolve
from pronunciation import load_shared, speech_for
from runtime import safe_console
from sync import MARKER_HOLD_S, hide_marker, iter_frames, measure_timeline, show_marker
from timing import remap, static_cuts

LAG_TOLERANCE_S = 1.0   # a visible action may start this long after its sentence ends
MAX_DRIFT_S = 0.25
INTERACTIVE = ("click", "fill", "type", "select", "press", "upload", "drag", "check")
READ_ONLY = ("wait", "hover", "mouse_move", "scroll", "navigate",
             "assert_visible", "assert", "assert_hidden")
ASSERTS = ("assert_visible", "assert", "assert_hidden")
VISIBLE = INTERACTIVE + ("hover", "mouse_move", "scroll", "navigate")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
NARRATION_KEYS = ("text", "audio_sha256", "duration_s")
FAILED_TAKE = ("measurements_stage2.failed.json", "recording.rejected.webm", "failure.png")
SCENARIO_KEYS = {"name", "authorized", "scenes", "url", "path", "setup", "replace",
                 "ready_selector"}
# Only Chromium's PDF viewer draws an embedded preview into the recording; the
# headless shell has none, and Firefox and WebKit record a blank box.
_HAS_PDF = r"""() => [...document.querySelectorAll('iframe,embed,object')].some(e =>
  e.type === 'application/pdf' || /\.pdf([?#]|$)|^blob:/i.test(e.src || e.data || ''))"""
PDF_WARNING = ("an embedded PDF preview will be blank in this browser; set "
               '"browser": {"channel": "chromium"} in guide-config.json')


def parse_args():
    p = argparse.ArgumentParser(description="Stage 2: browser recording")
    p.add_argument("--guide-dir", required=True)
    p.add_argument("--config", default=None)
    p.add_argument("--force", action="store_true", help="overwrite existing recording")
    p.add_argument("--rehearse", action="store_true",
                   help="check selectors, sign-in, load times and fit without recording")
    p.add_argument("--confirm-data-reset", action="store_true",
                   help="the data changed by an earlier take has been restored")
    p.add_argument("--recover", action="store_true",
                   help="re-check the last failed take; no browser, no actions repeated")
    return p.parse_args()


def target_url(cfg, guide_dir):
    t = cfg.get("target") or {}
    kind = t.get("type", "url")
    if kind == "local_file":
        path = Path(t.get("path", "")).expanduser()
        if not path.is_absolute():
            path = Path(guide_dir) / path
        if not path.is_file():
            raise SystemExit(f"ERROR: local_file target not found: {path}")
        return path.resolve().as_uri()
    url = t.get("url")
    if not url:
        raise SystemExit("ERROR: target.url missing (use a dev/test URL, never production without approval)")
    return url


def session_file(cfg, guide_dir):
    """The storage_state path, checked: present, not expired, not committable."""
    storage = (cfg.get("target") or {}).get("storage_state")
    if not storage:
        return None
    path = Path(storage).expanduser()
    path = path if path.is_absolute() else Path(guide_dir) / path
    if not path.is_file():
        raise SystemExit(f"ERROR: authentication: session file missing: {path}")
    cookies = json.loads(path.read_text(encoding="utf-8")).get("cookies") or []
    if cookies and all(0 < c.get("expires", -1) < time.time() for c in cookies):
        raise SystemExit(f"ERROR: authentication: every cookie in {path} has expired")
    try:
        ignored = subprocess.run(["git", "-C", str(path.parent), "check-ignore", "-q", path.name],
                                 capture_output=True).returncode
    except FileNotFoundError:  # no git, so nothing to commit it with
        ignored = 0
    if ignored == 1:  # 0 ignored, 128 not a repository
        raise SystemExit(f"ERROR: session file is not ignored by git and could be committed: {path}")
    return path


def may_write(cfg, action):
    """True unless the action is declared, or by its type is, read-only."""
    if cfg.get("read_only") is True:
        return False
    if action.get("mutates") is not None:
        return bool(action["mutates"])
    return action.get("type") not in READ_ONLY


def check_workflow(cfg, units):
    actions = [a for u in units for a in u["actions"]]
    if cfg.get("read_only") is True and any(a.get("mutates") for a in actions):
        raise SystemExit("ERROR: read_only is true but an action is marked mutates: true")
    last = units[-1]["actions"]
    after = 0
    for i, a in enumerate(last):
        if a.get("type") in INTERACTIVE + ("navigate",) or may_write(cfg, a):
            after = i + 1
    if not any(a.get("type") in ASSERTS for a in last[after:]):
        raise SystemExit(f"ERROR: the last scene ({units[-1]['name']}) must end with an "
                         f"outcome check (assert_visible / assert_hidden) after its last action")


_CLICK_LISTENER = ("addEventListener('mousedown', e => window.__vgClick && "
                   "window.__vgClick(e.clientX, e.clientY), true)")
_BOX = """e => {
  const r = e.getBoundingClientRect();
  const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height),
          !!top && r.width > 0 && r.height > 0 && (e === top || e.contains(top) || top.contains(e))];
}"""


class Tracker:
    """What the video cannot tell us: pointer path, click points, target positions.

    Stored with the recording so stage 3 can draw effects without re-recording.
    The page only gets a passive mousedown listener.
    """

    def __init__(self, page, rel, smooth, width, height):
        self.page, self.rel, self.smooth = page, rel, smooth
        self.rest = (round(width * 0.72), round(height * 0.72))
        self.x, self.y = self.rest
        self.moves, self.clicks = [], []
        self.warnings = []
        self._watched = None
        self._sampled = 0.0
        page.expose_binding("__vgClick", self._clicked)
        page.add_init_script(_CLICK_LISTENER)

    def _clicked(self, _source, x, y):
        self.clicks.append({"t": self.rel(), "x": x, "y": y})

    def move(self, x, y):
        x0, y0 = self.x, self.y
        t0 = self.rel()
        if self.smooth:
            duration = min(max(((x - x0) ** 2 + (y - y0) ** 2) ** 0.5 / 1800, 0.3), 0.7)
            steps = max(int(duration * 25), 6)
            for i in range(1, steps + 1):
                k = ease(i / steps)
                self.page.mouse.move(x0 + (x - x0) * k, y0 + (y - y0) * k)
                self.page.wait_for_timeout(duration * 1000 / steps)
        else:
            self.page.mouse.move(x, y, steps=20)
        self.moves.append({"t0": t0, "t1": self.rel(), "x0": x0, "y0": y0, "x1": x, "y1": y})
        self.x, self.y = x, y
        self.sample(force=True)  # where the target is as the pointer arrives

    def dwell(self, seconds):
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            self.page.wait_for_timeout(min(left, 0.1) * 1000)
            self.sample()

    def watch(self, record, selector):
        record["probe"], record["boxes"] = selector, []
        self._watched = record

    def sample(self, force=False):
        """Note where the watched element is, only when that changes.

        This only feeds optional effects, so a failure here is noted, not raised.
        """
        try:
            self._sample(force)
        except Exception as e:
            note = f"effect tracking: {type(e).__name__}: {str(e).splitlines()[0][:100]}"
            if note not in self.warnings:
                self.warnings.append(note)

    def _sample(self, force):
        record = self._watched
        if not record or (not force and time.monotonic() - self._sampled < 0.08):
            return
        self._sampled = time.monotonic()
        value = [0, 0, 0, 0, False]
        try:
            found = self.page.locator(record["probe"])
            if found.count() == 1:
                value = found.evaluate(_BOX, timeout=300)
        except PlaywrightError:
            pass
        boxes = record["boxes"]
        if not boxes or boxes[-1][1:] != value:
            boxes.append([round(self.rel(), 3), *value])


def move_to(page, selector, pointer=None):
    target = page.locator(selector)
    target.scroll_into_view_if_needed(timeout=5000)  # before measuring, or the pointer misses
    box = target.bounding_box()
    if not box:  # remounted between the readiness check and now
        target.wait_for(state="visible", timeout=5000)
        box = target.bounding_box()
    assert box, f"element not visible: {selector}"
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if pointer:
        pointer.move(x, y)
    else:
        page.mouse.move(x, y, steps=20)
    return x, y


def pause(page, pointer, seconds):
    if pointer:
        pointer.dwell(seconds)
    else:
        page.wait_for_timeout(seconds * 1000)


def poll(page, pointer, holds, timeout_ms):
    """Poll, without acting, until `holds()` is true; False when the time is up."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            if holds():
                return True
        except PlaywrightError:  # navigating or remounting: look again
            pass
        if time.monotonic() >= deadline:
            return False
        pause(page, pointer, 0.1)


_IS_RADIO = """e => {
  const control = e.matches('input,[role]') ? e : e.closest('label')?.control ?? e;
  return control.type === 'radio' || /radio/.test(control.getAttribute('role') || '');
}"""


def set_checkbox(page, selector, wanted, pointer, timeout):
    """Click once if needed, then wait for the state; the click is never repeated."""
    control = page.locator(selector)
    state = "checked" if wanted else "unchecked"
    if control.is_checked(timeout=timeout) is wanted:
        return
    if not wanted and control.evaluate(_IS_RADIO, timeout=timeout):
        raise PlaywrightError(f"check: {selector} is a radio button; it cannot be unchecked")
    control.click(timeout=timeout)
    if not poll(page, pointer, lambda: control.is_checked(timeout=500) is wanted, timeout):
        raise NotReady(f"check: {selector} did not become {state} within {timeout / 1000:g}s of "
                       f"one click; it was not clicked again")


def drag_and_drop(page, action, selector, pointer, smooth, timeout):
    expect = action.get("expect")
    result = page.locator(expect).filter(visible=True) if expect else None
    if result and result.count():
        raise NotReady(f"drag: `expect` {expect!r} is already visible before the drag, so it "
                       f"cannot show that the drop worked")
    x, y = move_to(page, selector, pointer)
    page.locator(selector).hover(timeout=timeout)  # refuses a source that is covered
    pause(page, pointer, 0.5 if smooth else 0.2)
    page.mouse.down()
    # The drag has to start before anything scrolls: if the source moves away from
    # under a held button that has not moved yet, HTML drag-and-drop never begins.
    page.mouse.move(x + 10, y + 6, steps=5)
    x, y = move_to(page, action["to"], pointer)
    page.mouse.move(x + 1, y)  # a second move, so the target gets its dragover
    page.mouse.move(x, y)
    pause(page, pointer, 0.3)
    page.mouse.up()
    if result and not poll(page, pointer, result.count, timeout):
        raise NotReady(f"drag: `expect` {expect!r} did not appear within {timeout / 1000:g}s of "
                       f"the drop; the drag was not repeated")


def default_action(page, action, pointer=None, base="."):
    """Perform one action; `base` is the guide folder that upload paths start from."""
    kind = action.get("type")
    sel = action.get("selector") or action.get("target")
    timeout = int(action.get("timeout_ms", 10000))
    smooth = bool(pointer and pointer.smooth)
    if kind in NEW_ACTIONS:
        check_action(action, "action", base)
    if smooth and kind in ("fill", "type", "select"):
        move_to(page, sel, pointer)
    if kind == "click":
        move_to(page, sel, pointer)
        pause(page, pointer, 0.7 if smooth else 0.35)
        page.locator(sel).click(timeout=timeout)
    elif kind == "press":
        key = pressed_key(action["key"])
        if sel:
            page.locator(sel).press(key, timeout=timeout)
        else:  # to whatever has the focus
            page.keyboard.press(key)
        pause(page, pointer, 0.6 if smooth else 0.35)  # time to read the shortcut
    elif kind == "upload":
        files = upload_files(action, base)
        move_to(page, sel, pointer)
        pause(page, pointer, 0.7 if smooth else 0.35)
        with page.expect_file_chooser(timeout=timeout) as chooser:
            page.locator(sel).click(timeout=timeout)
        chooser.value.set_files(files)
    elif kind == "drag":
        drag_and_drop(page, action, sel, pointer, smooth, timeout)
    elif kind == "check":
        move_to(page, sel, pointer)
        pause(page, pointer, 0.7 if smooth else 0.35)
        set_checkbox(page, sel, action.get("checked", True), pointer, timeout)
    elif kind in ("hover", "mouse_move"):
        move_to(page, sel, pointer)
        page.locator(sel).hover(timeout=timeout)
        page.wait_for_timeout(350)
    elif kind == "fill":
        page.locator(sel).click(timeout=timeout)
        page.locator(sel).fill(str(action.get("text", "")), timeout=timeout)
    elif kind == "type":
        page.locator(sel).click(timeout=timeout)
        page.locator(sel).press_sequentially(
            str(action.get("text", "")), delay=int(action.get("delay_ms", 120)))
    elif kind == "select":
        if action.get("label") is not None:
            page.locator(sel).select_option(label=str(action["label"]), timeout=timeout)
        elif action.get("value") is not None:
            page.locator(sel).select_option(value=str(action["value"]), timeout=timeout)
        else:
            raise SystemExit(f"ERROR: select action needs label or value: {action}")
    elif kind == "wait":
        ms = action.get("ms")
        seconds = int(ms) / 1000 if ms is not None else float(action.get("s") or 0)
        if pointer:
            pointer.dwell(seconds)
        else:
            page.wait_for_timeout(seconds * 1000)
    elif kind in ASSERTS:
        pass  # the readiness wait before the action is the assertion
    elif kind == "scroll":
        page.locator(sel).scroll_into_view_if_needed(timeout=timeout)
        page.wait_for_timeout(300)
    elif kind == "navigate":
        for attempt in (1, 2):  # a GET: safe to repeat once
            try:
                page.goto(str(action.get("url")), timeout=timeout,
                          wait_until="domcontentloaded")
                return
            except Exception as e:
                if attempt == 2 or "ERR_ABORTED" not in str(e):
                    raise
                page.wait_for_timeout(1000)
    else:
        raise SystemExit(f"ERROR: unsupported action type '{kind}'")


class Run:
    """One pass through the workflow, recorded (paced to narration) or rehearsed."""

    def __init__(self, guide_dir, cfg, units, page, exec_action, rehearse):
        self.guide_dir, self.cfg, self.units, self.page = Path(guide_dir), cfg, units, page
        self.st = cfg["settings"]
        self.target = cfg.get("target") or {}
        self.exec_action, self.rehearse = exec_action, rehearse
        self.watcher = Watcher(page, self.target)
        pres = resolve(cfg)
        self.tracker = Tracker(page, lambda: self.rel(),
                               bool(pres and pres["cursor"]["enabled"]) and not rehearse,
                               int(self.st["width"]), int(self.st["height"]))
        self.watcher.on_poll = self.tracker.sample
        self.blocked_writes = []
        self.actions, self.beats, self.spans = [], [], []
        self.zero = time.monotonic()
        self.estimated_cut = 0.0  # upper bound on what stage 3 will remove
        self.where = None         # (unit, action) for diagnostics
        self.stopped_before = None
        self.wrote = False
        self.warnings = []
        self.shot_prefix = "rehearsal_"

    def rel(self):
        return time.monotonic() - self.zero

    def final_now(self):
        return self.rel() - self.estimated_cut

    def wait_until(self, final_t):
        while not self.rehearse and (remaining := final_t - self.final_now()) > 0:
            self.page.wait_for_timeout(min(remaining, 0.1) * 1000)
            self.tracker.sample()

    def ready(self, selector=None, since=None, **kw):
        start = self.rel() if since is None else since
        limit = kw.pop("timeout_s", None) or float(self.st["max_load_s"])
        self.watcher.wait(selector, timeout_s=limit, **kw)
        self.check_page()
        end = self.rel()
        if end - start > 1.0:
            self.spans.append((start, end))
            self.estimated_cut += max(0.0, end - start - float(self.st["max_loading_s"]))

    def check_preview(self):
        try:
            viewer = self.page.evaluate("navigator.pdfViewerEnabled !== false")
            blank = self.page.evaluate(_HAS_PDF) and \
                not (viewer and browser_settings(self.cfg)["engine"] == "chromium")
        except PlaywrightError:
            return
        if blank and PDF_WARNING not in self.warnings:
            self.warnings.append(PDF_WARNING)

    def check_page(self):
        if self.blocked_writes:
            raise NotReady(f"a read-only run tried to write: {self.blocked_writes[0]}")
        path = urlsplit(self.page.url).path.lower()
        wanted = urlsplit(str(self.target.get("url", ""))).path.lower()
        for word in ("login", "signin", "sign-in"):
            if word in path and word not in wanted:
                raise NotReady(f"authentication: the app redirected to {path}; the session is "
                               f"missing or expired")

    def first_target(self, unit):
        for action in unit["actions"]:
            if action.get("type") != "wait":
                return None if action.get("type") in ("navigate", "assert_hidden") \
                    else action.get("selector") or action.get("target")
        return None

    def note_unchanged(self, selector, wanted):
        """A control already in the wanted state is left alone, so nothing is shown."""
        try:
            same = self.page.locator(selector).is_checked(timeout=1000) is wanted
        except PlaywrightError:  # not a checkable control: the action itself will say so
            return
        note = f"{selector} is already {'checked' if wanted else 'unchecked'}; check changes nothing"
        if same and note not in self.warnings:
            self.warnings.append(note)

    def await_target(self, action):
        """The readiness wait that comes before an action."""
        kind = action.get("type")
        sel = action.get("selector") or action.get("target")
        timeout_s = action.get("timeout_ms", 0) / 1000 or None
        if kind in ASSERTS:
            self.ready(sel, hidden=kind == "assert_hidden", timeout_s=timeout_s)
        elif kind in INTERACTIVE or kind in ("hover", "mouse_move", "scroll"):
            self.ready(sel, enabled=kind in INTERACTIVE, timeout_s=timeout_s)
        if kind == "drag" and action.get("to"):
            self.ready(action["to"], timeout_s=timeout_s)
        if kind == "check":
            self.note_unchanged(sel, action.get("checked", True))

    def delegated(self, page, action, **options):
        """`default` as a guide-specific script gets it.

        Until the script hands an action over, its type name says nothing about what
        it does, so what the built-in one needs is checked only here.
        """
        if action.get("type") in NEW_ACTIONS:
            try:
                check_action(action, self.where[0]["name"], options.get("base", self.guide_dir))
            except SystemExit as e:  # fail this step, with its scene, like any other
                raise NotReady(str(e))
            self.await_target(action)
            self.began = self.began or self.rel()  # the wait is not part of the action
        default_action(page, action, **{"pointer": self.tracker, "base": self.guide_dir,
                                        **options})

    def step(self, i, action):
        kind = action.get("type")
        sel = action.get("selector") or action.get("target")
        self.where = (self.units[i], action)
        if not (self.exec_action and kind in NEW_ACTIONS):
            self.await_target(action)
        writes = may_write(self.cfg, action)
        if writes and not self.rehearse:
            self.wrote = True  # recorded before acting, in case the process dies
            (self.guide_dir / "artifacts" / "mutation_pending.json").write_text(json.dumps(
                {"scene": self.units[i]["name"], "action": action,
                 "at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2), encoding="utf-8")
        record = {"scene": i + 1, "unit": self.units[i]["name"], "type": kind, "selector": sel}
        focus = focus_of(action)
        probe = focus["selector"] if focus else \
            (sel if kind not in ("wait", "navigate", "assert_hidden") else None)
        if probe:
            self.tracker.watch(record, probe)
        start, self.began = self.rel(), None
        if self.exec_action:
            self.exec_action(self.page, action, self.delegated)
        else:
            default_action(self.page, action, pointer=self.tracker, base=self.guide_dir)
        start = self.began or start
        end = self.rel()
        self.tracker.sample(force=True)
        if kind == "navigate":  # the page load is waiting time, not the action
            end = start
            self.ready(None, since=start)
        if action.get("expect_url"):
            self.ready(None)
            if kind == "drag":  # a drop may move the page on some time later
                poll(self.page, self.tracker, lambda: action["expect_url"] in self.page.url,
                     int(action.get("timeout_ms", 10000)))
            if action["expect_url"] not in self.page.url:
                raise NotReady(f"unexpected navigation: URL is {self.page.url}, expected it to "
                               f"contain {action['expect_url']!r}")
        record.update(start_s=round(start, 2), t_s=round(end, 2))
        self.actions.append(record)
        print(f"[stage2] {end:6.2f}s {self.units[i]['name']} {kind} {sel or ''}", flush=True)

    def outcome_checks(self):
        """Assertions of the last beat made after its last action; they must still hold."""
        checks = []
        for a in self.units[-1]["actions"]:
            if a.get("type") in ASSERTS:
                checks.append(a)
            elif a.get("type") not in ("wait", "hover", "mouse_move", "scroll"):
                checks = []
        return checks

    def verify_outcome(self):
        for a in self.outcome_checks():
            self.where = (self.units[-1], a)
            self.ready(a.get("selector"), hidden=a.get("type") == "assert_hidden", timeout_s=10)

    def run(self):
        st = self.st
        earliest = float(st["lead_in_s"])
        for i, unit in enumerate(self.units):
            self.where = (unit, {"type": "scene start", "selector": self.first_target(unit)})
            if self.first_target(unit):
                self.ready(self.first_target(unit))
            start = max(earliest, self.final_now())
            self.wait_until(start)
            beat = {"name": unit["name"], "scene_id": unit["id"], "text": unit["text"],
                    "duration_s": unit["duration_s"], "raw_start_s": self.rel()}
            self.beats.append(beat)
            for action in unit["actions"]:
                if self.rehearse and may_write(self.cfg, action):
                    self.stopped_before = f"{unit['name']}: {action.get('type')} " \
                                          f"{action.get('selector') or ''}"
                    return
                self.step(i, action)
            self.where = (unit, {"type": "settle after the scene", "selector": None})
            self.ready(None)  # the response is on screen before the next sentence
            self.check_preview()
            beat["raw_done_s"] = self.rel()
            if self.rehearse:  # for checking that the data shown supports the narration
                self.page.screenshot(path=str(self.guide_dir / "artifacts" /
                                              f"{self.shot_prefix}{unit['name']}.png"))
            settled = self.final_now()
            earliest = start + unit["duration_s"] + float(st["pad_s"])
        self.verify_outcome()
        # until the last sentence ends and the settled result has been on screen long enough
        self.wait_until(max(start + unit["duration_s"],
                            settled + float(st["result_hold_s"])) + float(st["tail_s"]))
        self.verify_outcome()


def build_plan(video, timeline, run, end_marker_wall, st):
    """Convert wall-clock beats and actions to the final video's timeline."""
    fps = int(st["fps"])
    offset = timeline["offset_frames"]
    scale = timeline["video_span_s"] / end_marker_wall
    frame = lambda t: int(round(t * scale * fps))
    end = frame(end_marker_wall)
    frames = []
    for i, f in enumerate(iter_frames(video, fps, (160, 90), "gray")):
        if i >= offset + end:
            break
        if i >= offset:
            frames.append(f.copy())
    cuts = static_cuts(frames, [(frame(a), frame(b)) for a, b in run.spans], fps,
                       float(st["max_loading_s"]))
    final = lambda t: remap(frame(t), cuts) / fps
    total_frames = remap(end, cuts)
    beats = [{"name": b["name"], "scene_id": b["scene_id"], "text": b["text"],
              "duration_s": b["duration_s"], "start_s": round(final(b["raw_start_s"]), 3),
              "done_s": round(final(b["raw_done_s"]), 3)} for b in run.beats]
    at = lambda t: round(final(t), 3)
    actions = [{**a, "final_start_s": at(a["start_s"]), "final_end_s": at(a["t_s"]),
                **({"boxes": [[at(s[0]), *s[1:]] for s in a["boxes"]]} if "boxes" in a else {})}
               for a in run.actions]
    track = {"rest": list(run.tracker.rest),
             "moves": [{**m, "t0": at(m["t0"]), "t1": at(m["t1"])} for m in run.tracker.moves],
             "clicks": [{**c, "t": at(c["t"])} for c in run.tracker.clicks]}
    return {"cuts_frames": cuts, "total_frames": total_frames, "track": track,
            "total_s": round(total_frames / fps, 3), "beats": beats, "actions": actions,
            "loading_spans_s": [[round(a, 2), round(b, 2)] for a, b in run.spans],
            "cut_s": round(sum(b - a for a, b in cuts) / fps, 3)}


def timing_problems(beats, actions, st):
    """Speech and screen must stay together; say exactly where they do not."""
    problems = []
    by_name = {b["name"]: b for b in beats}
    for b in beats:
        extra = b["done_s"] - (b["start_s"] + b["duration_s"])
        if extra > float(st["max_overrun_s"]):
            problems.append(f"{b['name']}: finished {extra:.1f}s longer than its narration "
                            f"(limit {st['max_overrun_s']}s); split it into beats or narrate more")
    for a in actions:
        b = by_name.get(a["unit"])
        if not b or a["type"] not in VISIBLE:
            continue
        lag = a["final_start_s"] - (b["start_s"] + b["duration_s"])
        if lag > LAG_TOLERANCE_S:
            problems.append(f"{a['unit']}: {a['type']} {a['selector'] or ''} starts {lag:.1f}s "
                            f"after its sentence ended; move it to a new beat with its own words")
    return problems


def open_page(browser, cfg, guide_dir, session, video_dir, rehearse):
    st = cfg["settings"]
    size = {"width": int(st["width"]), "height": int(st["height"])}
    kwargs = {"viewport": size}
    if video_dir:
        kwargs.update(record_video_dir=str(video_dir), record_video_size=size,
                      record_video_fps=int(st["fps"]))
    if session:
        kwargs["storage_state"] = str(session)
    context = browser.new_context(**kwargs)
    blocked = []
    if rehearse or cfg.get("read_only") is True:
        # A second line of defence; safety comes from the declared read-only actions.
        allowed = ["/__nextjs"] + list((cfg.get("target") or {}).get("allow_write_urls") or [])

        def guard(route):
            request = route.request
            if request.method in WRITE_METHODS and not any(a in request.url for a in allowed):
                blocked.append(f"{request.method} {request.url[:120]}")
                route.abort()
            else:
                route.continue_()
        context.route("**/*", guard)
    return context, context.new_page(), blocked


def load_first_page(run, url):
    """Open the target and wait until the first scene can begin (before timeline zero)."""
    cfg, target = run.cfg, run.target
    run.where = (run.units[0], {"type": "page load", "selector": None})
    run.page.goto(url, timeout=60000, wait_until="domcontentloaded")
    gate = target.get("ready_selector") or run.first_target(run.units[0])
    ready_s = int(target.get("ready_timeout_ms", 60000)) / 1000
    run.check_page()
    run.where = (run.units[0], {"type": "page load", "selector": gate})
    run.watcher.wait(gate, timeout_s=ready_s)
    run.check_page()
    return gate


def describe_failure(run, error):
    unit, action = run.where or (None, {})
    return {"scene": unit and unit["name"], "action": action.get("type"),
            "selector": action.get("selector"),
            "reason": str(error).split("\nCall log")[0][:400],
            "url": run.page.url, "actions_completed": len(run.actions),
            "data_may_have_changed": run.wrote}


def print_failure(failure):
    print(f"[stage2] FAILED at scene '{failure['scene']}', {failure['action']} "
          f"{failure['selector'] or ''}\n[stage2]   reason: {failure['reason']}\n"
          f"[stage2]   url: {failure['url']}")
    if failure["data_may_have_changed"]:
        print("[stage2]   data may have changed: restore it, then re-run with "
              "--confirm-data-reset. Nothing is retried automatically.")


def check_config(cfg, units, guide_dir, custom=False):
    """Settings mistakes are refused before a browser can change anything.

    With a guide-specific record script (`custom`) a press, upload, drag or check
    may mean something else, so a mistake in its fields is returned as a warning
    here and refused if the script hands that action to the built-in one.
    """
    resolve(cfg)
    browser_settings(cfg)
    notes = []
    for u in units:
        for a in u["actions"]:
            where = u.get("name", "setup")
            focus_of(a)
            if a.get("type") == "press":
                check_show_keys(a, where)  # stage 3 reads it, whoever pressed the key
            try:
                check_action(a, where, guide_dir)
            except SystemExit as e:
                if not custom:
                    raise
                note = f"{str(e).removeprefix('ERROR: ')} (matters only if your record script " \
                       f"hands this action to the built-in one)"
                if note not in notes:
                    notes.append(note)
    return notes


def launch_browser(p, cfg):
    s = browser_settings(cfg)
    kwargs = {"headless": s["headless"]}
    if s["channel"]:
        kwargs["channel"] = s["channel"]
    try:
        return getattr(p, s["engine"]).launch(**kwargs)
    except PlaywrightError as e:
        name = s["channel"] or s["engine"]
        raise SystemExit(f"ERROR: could not start the browser '{name}': "
                         f"{str(e).splitlines()[0][:200]}. Install it (playwright install "
                         f"{name}) or change `browser` in guide-config.json.")


def _replaced(value, replace):
    """`value` with the scenario's fixture names substituted in every string."""
    if isinstance(value, str):
        for old, new in replace.items():
            value = value.replace(old, str(new))
        return value
    if isinstance(value, dict):
        return {k: _replaced(v, replace) for k, v in value.items()}
    if isinstance(value, list):
        return [_replaced(v, replace) for v in value]
    return value


def plan_scenarios(guide_dir, cfg, units, url):
    """The authorized post-save checks, validated. Writing actions are left out."""
    block = cfg.get("rehearsal") or {}
    if set(block) - {"scenarios"}:
        raise SystemExit(f"ERROR: unknown rehearsal setting: {sorted(set(block) - {'scenarios'})}")
    origin = lambda u: urlsplit(u)[:2]
    local = (cfg.get("target") or {}).get("type") == "local_file"
    known = {u["id"] for u in units}
    out, names = [], set()
    for spec in block.get("scenarios") or []:
        name = slugify(spec.get("name") or "")
        where = f"rehearsal scenario '{name}'"
        if set(spec) - SCENARIO_KEYS:
            raise SystemExit(f"ERROR: {where}: unknown setting {sorted(set(spec) - SCENARIO_KEYS)}")
        if not spec.get("name") or name in names:
            raise SystemExit("ERROR: every rehearsal scenario needs its own name")
        names.add(name)
        if spec.get("authorized") is not True:
            raise SystemExit(f"ERROR: {where} is not authorized. Tell the user which existing "
                             f"records it opens, then set \"authorized\": true.")
        wanted = spec.get("scenes") or []
        if not wanted or set(wanted) - known:
            raise SystemExit(f"ERROR: {where}: `scenes` must list existing scene ids")
        replace = spec.get("replace") or {}
        setup = _replaced(spec.get("setup") or [], replace)
        if any(may_write(cfg, a) for a in setup):
            raise SystemExit(f"ERROR: {where}: setup actions must be read-only "
                             f"(mark them mutates: false only if they cannot change data)")
        if local:
            start = target_url({"target": {"type": "local_file",
                                           "path": spec.get("path") or cfg["target"]["path"]}},
                               guide_dir)
        else:
            start = spec.get("url") or url
            if origin(start) != origin(url):
                raise SystemExit(f"ERROR: {where}: url must be on the same server as target.url")
        selected = []
        for u in units:
            if u["id"] not in wanted:
                continue
            keep = [(n, a) for n, a in enumerate(u["actions"])
                    if not may_write(cfg, a) and a.get("rehearse") is not False]
            selected.append({**u, "actions": _replaced([a for _, a in keep], replace),
                             "indexes": [n for n, _ in keep]})
        out.append({"name": name, "url": start, "units": selected, "setup": setup,
                    "ready_selector": spec.get("ready_selector")})
    return out


def rehearsal_pass(browser, guide_dir, cfg, units, url, session, exec_action,
                   prefix="rehearsal_", setup=(), ready_selector=None):
    """One write-free run through `units`; returns (run, result for the report)."""
    artifacts = guide_dir / "artifacts"
    if ready_selector:
        cfg = {**cfg, "target": {**cfg["target"], "ready_selector": ready_selector}}
    context, page, blocked = open_page(browser, cfg, guide_dir, session, None, True)
    run = Run(guide_dir, cfg, units, page, exec_action, True)
    run.blocked_writes, run.shot_prefix = blocked, prefix
    result = {}
    began = time.monotonic()
    try:
        load_first_page(run, url)
        result["first_page_ready_s"] = round(time.monotonic() - began, 1)
        for action in setup:
            run.step(0, action)
        run.actions.clear()
        run.spans.clear()
        run.estimated_cut = 0.0
        run.zero = time.monotonic()
        run.run()
    except Exception as e:
        result["failure"] = describe_failure(run, e)
        page.screenshot(path=str(artifacts / f"{prefix}failure.png"))
        print_failure(result["failure"])
    finally:
        context.close()
    cut = float(cfg["settings"]["max_loading_s"])
    shrink = lambda t: t - sum(max(0.0, min(t, b) - a - cut) for a, b in run.spans)
    beats = [{**b, "start_s": shrink(b["raw_start_s"]), "done_s": shrink(b["raw_done_s"])}
             for b in run.beats if "raw_done_s" in b]
    actions = [{**a, "final_start_s": shrink(a["start_s"])} for a in run.actions]
    result["problems"] = [result["failure"]["reason"]] if "failure" in result else []
    result["problems"] += timing_problems(beats, actions, cfg["settings"])
    result.update({
        "actions_rehearsed": len(run.actions),
        "slow_loads_s": [round(b - a, 1) for a, b in run.spans],
        "scenes": [{"name": b["name"], "narration_s": b["duration_s"],
                    "actions_s": round(b["done_s"] - b["start_s"], 1)} for b in beats]})
    return run, result


def rehearse(guide_dir, cfg, exec_action=None):
    safe_console()
    guide_dir = Path(guide_dir)
    artifacts = guide_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    require_approved(cfg, "rehearse")
    units = planned_units(guide_dir, cfg)
    check_workflow(cfg, units)
    try:
        units = resolve_scenes(guide_dir, cfg)
        estimated = False
    except SystemExit:  # no narration yet: assume 2.5 words per second
        shared = load_shared()
        units = [{**u, "duration_s": round(len(speech_for(u, shared)[0].split()) / 2.5, 2)}
                 for u in units]
        estimated = True
    url, session = target_url(cfg, guide_dir), session_file(cfg, guide_dir)
    notes = check_config(cfg, units, guide_dir, custom=bool(exec_action))
    scenarios = plan_scenarios(guide_dir, cfg, units, url)
    for sc in scenarios:  # `replace` may have changed their fields
        check_config(cfg, [*sc["units"], {"name": sc["name"], "actions": sc["setup"]}],
                     guide_dir, custom=bool(exec_action))
    with sync_playwright() as p:
        browser = launch_browser(p, cfg)
        try:
            run, main_pass = rehearsal_pass(browser, guide_dir, cfg, units, url, session,
                                            exec_action)
            warnings = list(run.warnings)
            covered = set([(u["name"], n) for u in units
                           for n in range(len(u["actions"]))][:len(run.actions)])
            extra = []
            for sc in scenarios:
                print(f"[rehearse] scenario {sc['name']}: {sc['url']}")
                sc_run, result = rehearsal_pass(
                    browser, guide_dir, cfg, sc["units"], sc["url"], session, exec_action,
                    f"rehearsal_{sc['name']}_", sc["setup"], sc["ready_selector"])
                covered |= set([(u["name"], n) for u in sc["units"]
                                for n in u["indexes"]][:len(sc_run.actions)])
                warnings += [w for w in sc_run.warnings if w not in warnings]
                extra.append({"name": sc["name"], **result})
        finally:
            browser.close()

    missing = [f"{u['name']}: {a.get('type')} {a.get('selector') or ''}".rstrip()
               for u in units for n, a in enumerate(u["actions"])
               if (u["name"], n) not in covered and not may_write(cfg, a)]
    problems = main_pass["problems"] + [f"scenario {r['name']}: {p}"
                                        for r in extra for p in r["problems"]]
    report = {**main_pass, "status": "problems" if problems else "ok",
              "narration_estimated": estimated, "problems": problems,
              "warnings": incomplete_sentences(units) + notes + warnings,
              "actions_total": sum(len(u["actions"]) for u in units),
              "stopped_before_possible_write": run.stopped_before,
              "scenarios": extra, "not_rehearsed": missing}
    (artifacts / "rehearsal.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[rehearse] {report['status']}: {report['actions_rehearsed']}/"
          f"{report['actions_total']} actions, slow loads {report['slow_loads_s']}")
    for s in report["scenes"]:
        print(f"[rehearse]   {s['name']}: narration {s['narration_s']}s, actions {s['actions_s']}s")
    for r in extra:
        print(f"[rehearse]   scenario {r['name']}: {r['actions_rehearsed']} actions checked, "
              f"{len(r['problems'])} problem(s)")
    if run.stopped_before:
        print(f"[rehearse] stopped before a possible write: {run.stopped_before} "
              f"(mark it mutates: false only if it cannot change data)")
    if missing:
        print(f"[rehearse] NOT REHEARSED ({len(missing)} read-only action(s) after a write); "
              f"add an authorized rehearsal scenario to check them:")
        for line in missing:
            print(f"[rehearse]   - {line}")
    for problem in report["problems"]:
        print(f"[rehearse]   PROBLEM: {problem}")
    for warning in report["warnings"]:
        print(f"[rehearse]   WARNING: {warning}")
    return 1 if report["problems"] else 0


def take_data(run, end_marker_wall, completed):
    """Everything the recorder observed, so a failed take can be examined or recovered."""
    tracker = run.tracker
    return {"completed": completed, "end_marker_wall_s": end_marker_wall, "beats": run.beats,
            "actions": run.actions, "spans": run.spans,
            "track": {"rest": list(tracker.rest), "moves": tracker.moves,
                      "clicks": tracker.clicks},
            "data_may_have_changed": run.wrote}


def archive_failed_take(artifacts):
    """Move the previous failed take aside, so a new attempt never overwrites it."""
    if not (artifacts / FAILED_TAKE[0]).exists():
        return
    number = 1
    while (folder := artifacts / "failed_takes" / f"{number:02d}").exists():
        number += 1
    folder.mkdir(parents=True)
    for name in FAILED_TAKE:
        if (artifacts / name).exists():
            shutil.move(str(artifacts / name), str(folder / name))


def effect_warnings(run):
    """Optional effects that stage 3 will have to drop; never a reason to fail a take."""
    notes = list(run.tracker.warnings)
    wanted = {(u["name"], f["selector"]) for u in run.units
              for f in map(focus_of, u["actions"]) if f}
    for a in run.actions:
        if (a["unit"], a.get("probe")) in wanted and not any(b[-1] for b in a.get("boxes") or []):
            notes.append(f"{a['unit']}: focus target {a['probe']} was never visible; "
                         f"no zoom or highlight there")
    return notes


def pacing_problems(plan, st):
    """The spacing the recorder paced for, checked again for revised narration."""
    problems, beats = [], plan["beats"]
    for one, two in zip(beats, beats[1:]):
        short = one["start_s"] + one["duration_s"] + float(st["pad_s"]) - two["start_s"]
        if short > 0.1:
            problems.append(f"{one['name']}: its sentence now runs into the next one; "
                            f"shorten it by {short:.1f}s")
    last = beats[-1]
    short = last["start_s"] + last["duration_s"] + float(st["tail_s"]) - plan["total_s"]
    if short > 0.1:
        problems.append(f"{last['name']}: the video ends before its sentence does; "
                        f"shorten it by {short:.1f}s")
    return problems


def recover(guide_dir, cfg, force=False):
    """Re-run the post-processing checks on a completed take that failed them.

    No browser is opened and no action is repeated. Only the narration may differ
    from the take; every threshold and check is the one the recorder applies.
    """
    guide_dir = Path(guide_dir)
    artifacts = guide_dir / "artifacts"
    require_approved(cfg, "record")
    st = cfg["settings"]
    failed, rejected = artifacts / FAILED_TAKE[0], artifacts / FAILED_TAKE[1]
    recording = artifacts / "recording.webm"
    if not failed.is_file() or not rejected.is_file():
        raise SystemExit("ERROR: there is no failed take to recover")
    meas = json.loads(failed.read_text(encoding="utf-8"))
    take = meas.get("take")
    if not take or not take.get("completed"):
        raise SystemExit(f"ERROR: this take cannot be recovered: its steps or outcome checks did "
                         f"not all succeed ({meas.get('error')}). Fix the cause and record again.")
    if meas.get("recording_sha256") != file_sha256(rejected):
        raise SystemExit("ERROR: recording.rejected.webm is not the video of this take")
    if recording.exists() and not force:
        raise SystemExit(f"ERROR: recording exists: {recording} (add --force to replace it)")

    units = resolve_scenes(guide_dir, cfg)  # the current narration and its audio
    check_workflow(cfg, units)
    check_config(cfg, units, guide_dir, custom=True)  # nothing is performed here
    inputs = recording_inputs(guide_dir, cfg, units)
    old = {s["name"]: s for s in meas["inputs"]["scenes"]}
    same_narration = {**inputs, "scenes": [
        {**s, **{k: old[s["name"]][k] for k in NARRATION_KEYS}} if s["name"] in old else s
        for s in inputs["scenes"]]}
    changes = diff_inputs(meas["inputs"], same_narration)
    if changes:
        raise SystemExit("ERROR: only narration may change when recovering a take:\n  - "
                         + "\n  - ".join(changes))

    by_name = {u["name"]: u for u in units}
    beats = [{**b, "text": by_name[b["name"]]["text"],
              "duration_s": by_name[b["name"]]["duration_s"]} for b in take["beats"]]
    run = SimpleNamespace(beats=beats, actions=take["actions"], spans=take["spans"],
                          tracker=SimpleNamespace(**take["track"]))
    end_wall = take["end_marker_wall_s"]
    timeline = measure_timeline(rejected, int(st["fps"]), end_wall)
    if abs(timeline["clock_drift_s"]) > MAX_DRIFT_S:
        print(f"[recover] NOT recovered: video timeline drifts {timeline['clock_drift_s']}s "
              f"from the action clock; record again")
        return 1
    plan = build_plan(rejected, timeline, run, end_wall, st)
    problems = timing_problems(plan["beats"], plan["actions"], st) + pacing_problems(plan, st)
    if problems:
        print("[recover] NOT recovered; the take and its data are unchanged:")
        for problem in problems:
            print(f"[recover]   - {problem}")
        ends = [b["start_s"] - float(st["pad_s"]) for b in plan["beats"][1:]]
        ends.append(plan["total_s"] - float(st["tail_s"]))
        print("[recover] how much longer each sentence could be in this recording:")
        for beat, end in zip(plan["beats"], ends):
            print(f"[recover]   {beat['name']}: {beat['duration_s']:.1f}s now, "
                  f"{max(end - beat['start_s'] - beat['duration_s'], 0):.1f}s spare")
        return 1

    shutil.copy2(rejected, recording)
    meas.pop("take")
    meas.update(timeline)
    meas.update({"status": "ok", "recovered_from": {"error": meas.get("error")},
                 "error": None, "failure": None, "inputs": inputs, "plan": plan,
                 "end_marker_wall_s": round(end_wall, 3), "recording_file": str(recording),
                 "recording_bytes": recording.stat().st_size,
                 "recording_sha256": file_sha256(recording), "actions": take["actions"]})
    meas.pop("failure_class", None)
    meas.pop("recoverable", None)
    (artifacts / "measurements_stage2.json").write_text(json.dumps(meas, indent=2),
                                                        encoding="utf-8")
    print(f"[recover] recovered without recording: final={plan['total_s']}s -> {recording}")
    print("[recover] run stage 3 next; all of its checks still apply")
    return 0


def record(guide_dir, cfg, force=False, exec_action=None, data_reset=False):
    safe_console()
    guide_dir = Path(guide_dir)
    artifacts = guide_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    recording = artifacts / "recording.webm"
    require_approved(cfg, "record")
    st = cfg["settings"]
    if recording.exists() and not force:
        raise SystemExit(f"ERROR: recording exists: {recording} (use --force to re-record, "
                         f"or orchestrator --reuse-recording)")
    pending = artifacts / "mutation_pending.json"
    if pending.exists() and not data_reset:
        raise SystemExit(
            f"ERROR: an earlier take may have changed data ({pending}). Restore it, then "
            f"re-run with --confirm-data-reset. Actions are never repeated automatically.")

    # Exact current scene folders; durations measured from their audio.
    units = resolve_scenes(guide_dir, cfg)
    check_workflow(cfg, units)
    # nothing below may fail on a setting after a write
    notes = check_config(cfg, units, guide_dir, custom=bool(exec_action))
    url, session = target_url(cfg, guide_dir), session_file(cfg, guide_dir)
    inputs = recording_inputs(guide_dir, cfg, units)
    pending.unlink(missing_ok=True)
    archive_failed_take(artifacts)
    print(f"[stage2] target={url} scenes={[u['name'] for u in units]}")

    t_wall0 = time.monotonic()
    sampler = PeakSampler().start()
    raw_dir = artifacts / "rec_raw"
    if raw_dir.exists():
        shutil.rmtree(raw_dir)
    raw_dir.mkdir(parents=True)
    run = error = failure = gate = plan = end_marker_wall = browser_version = None
    completed = False
    timeline = {}
    try:
        with sync_playwright() as p:
            browser = launch_browser(p, cfg)
            browser_version = browser.version
            context, page, blocked = open_page(browser, cfg, guide_dir, session, raw_dir, False)
            try:
                run = Run(guide_dir, cfg, units, page, exec_action, False)
                run.blocked_writes = blocked
                run.warnings += notes
                gate = load_first_page(run, url)
                if run.tracker.smooth:
                    page.mouse.move(*run.tracker.rest)
                show_marker(page)
                page.wait_for_timeout(MARKER_HOLD_S * 1000)
                hide_marker(page)
                run.zero = time.monotonic()  # timeline zero
                run.run()
                end_marker_wall = run.rel()
                show_marker(page)
                page.wait_for_timeout(MARKER_HOLD_S * 1000)
                completed = True  # every step and outcome check succeeded
            except Exception as e:
                if run:
                    failure = describe_failure(run, e)
                    page.screenshot(path=str(artifacts / "failure.png"))
                raise
            finally:
                context.close()
            browser.close()

        webms = sorted(raw_dir.glob("*.webm"))
        if len(webms) != 1:
            raise RuntimeError(f"expected exactly 1 recording, found {webms}")
        timeline = measure_timeline(webms[0], int(st["fps"]), end_marker_wall)
        if abs(timeline["clock_drift_s"]) > MAX_DRIFT_S:
            raise RuntimeError(
                f"video timeline drifts {timeline['clock_drift_s']}s from the action clock")
        plan = build_plan(webms[0], timeline, run, end_marker_wall, st)
        problems = timing_problems(plan["beats"], plan["actions"], st)
        if problems:
            raise RuntimeError("timing: " + "; ".join(problems))
    except BaseException as e:  # write failure record, then fail fast
        error = f"{type(e).__name__}: {e}".split("\nCall log")[0]
        if failure:
            print_failure(failure)
        else:
            print(f"[stage2] FAILED: {error}")

    peak_mb = sampler.stop()
    wall = round(time.monotonic() - t_wall0, 2)
    meas = {"stage": 2, "name": "record", "status": "failed" if error else "ok",
            "error": error, "failure": failure, "wall_s": wall, "peak_rss_mb": peak_mb,
            "browser_version": browser_version,
            "viewport": [st["width"], st["height"]], "fps": st["fps"],
            "target": url, "ready_selector": gate, "inputs": inputs,
            "actions": run.actions if run else [],
            "effect_warnings": effect_warnings(run) if run else [],
            "page_warnings": run.warnings if run else []}
    for note in meas["effect_warnings"] + meas["page_warnings"]:
        print(f"[stage2] WARNING: {note}")
    if error:
        # A failed attempt must not replace an earlier good recording or its data.
        rejected = artifacts / "recording.rejected.webm"
        for webm in raw_dir.glob("*.webm"):
            shutil.copy2(webm, rejected)
        recoverable = completed and rejected.is_file()
        meas["failure_class"] = "critical" if not completed else \
            "timing" if "timing:" in error else "post_processing"
        meas["recoverable"] = recoverable
        if rejected.is_file():
            meas["recording_sha256"] = file_sha256(rejected)
        if run:
            meas["take"] = take_data(run, end_marker_wall, completed)
        (artifacts / "measurements_stage2.failed.json").write_text(
            json.dumps(meas, indent=2), encoding="utf-8")
        if recoverable:
            print("[stage2] every step and outcome check succeeded, so this take is kept and "
                  "can be re-checked without recording again: see --recover")
        return 1

    shutil.copy2(webms[0], recording)
    shutil.rmtree(raw_dir)
    meas.update(timeline)
    meas["plan"] = plan
    meas["end_marker_wall_s"] = round(end_marker_wall, 3)
    meas["recording_file"] = str(recording)
    meas["recording_bytes"] = recording.stat().st_size
    meas["recording_sha256"] = file_sha256(recording)
    (artifacts / "measurements_stage2.json").write_text(
        json.dumps(meas, indent=2), encoding="utf-8")
    print(f"[stage2] DONE wall={wall}s pre-roll={timeline['video_offset_s']}s "
          f"drift={timeline['clock_drift_s']}s loading cut={plan['cut_s']}s "
          f"final={plan['total_s']}s -> {recording}")
    if run.wrote:
        print("[stage2] this take may have changed data; restore it before any re-record")
    return 0


def main():
    safe_console()
    args = parse_args()
    cfg = load_config(args.guide_dir, args.config)
    if args.recover:
        return recover(args.guide_dir, cfg, force=args.force)
    if args.rehearse:
        return rehearse(args.guide_dir, cfg)
    return record(args.guide_dir, cfg, force=args.force, data_reset=args.confirm_data_reset)


if __name__ == "__main__":
    raise SystemExit(main())
