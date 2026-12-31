"""Regression tests for the ten defects found in the review of the narration and
browser-action features. Each class is named after the defect it reproduces.

Run with the runtime's Python (no models needed):
  <runtime>/.venv/.../python -B tests/test_review_fixes.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from playwright.sync_api import sync_playwright

from test_narration import SpeakingGuide, one
from test_video_guide import (SCRIPTS, TempGuide, base_config, fake_tts, serve, write_config)
from test_actions import quiet, read

import artifacts
import compose
import presentation
import pronunciation
import run_guide
import stage2_record

FAILS = (Exception, SystemExit)


class PageTests(unittest.TestCase):
    """One built-in action on its own, in a 640x480 window."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls._tmp.name)
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls._tmp.cleanup()

    def load(self, html):
        self.page = self.browser.new_page(viewport={"width": 640, "height": 480})
        self.page.set_content(html)
        self.addCleanup(self.page.close)

    def do(self, kind, **fields):
        stage2_record.default_action(self.page, {"type": kind, **fields}, base=self.base)

    def text(self, selector):
        return self.page.locator(selector).text_content()


class AppTests(TempGuide):
    """A whole take against a small local app."""

    def app(self, page, actions, **top):
        url, app = serve(self.addCleanup, page)
        raw = base_config(url)
        raw["settings"]["max_load_s"] = 6
        raw.update(top)
        raw["scenes"] = [{"id": 1, "slug": "a", "narration": "Do the thing.", "actions": actions}]
        self.cfg = write_config(self.guide, raw)
        fake_tts(self.guide, self.cfg, seconds=4.0)
        return app

    def record(self, **kw):
        return quiet(stage2_record.record, self.guide, self.cfg, **kw)

    def reason(self):
        path = self.guide / "artifacts" / "measurements_stage2.failed.json"
        return read(path)["failure"]["reason"] if path.is_file() else ""


def seen(selector):
    return {"type": "assert_visible", "selector": selector}


def drag_page(gap, accepts=True, after="", above=False):
    """A draggable card and a drop zone `gap` pixels apart; `after` runs on the drop."""
    card = "<div id=c draggable=true style='width:60px;height:30px;background:#fc0'>c</div>"
    zone = "<div id=z style='width:100px;height:60px;background:#ddd'>zone</div>"
    space = f"<div style='height:{gap}px'></div>"
    over = "e => e.preventDefault()" if accepts else "e => {}"
    return (f"<body style='margin:0;background:#fff'>{zone + space + card if above else card + space + zone}"
            f"<div style='height:600px'></div><p id=log></p><p id=done hidden>Done</p><script>"
            f"const c = document.getElementById('c'), z = document.getElementById('z'), "
            f"done = document.getElementById('done'), log = document.getElementById('log');"
            f"c.ondragstart = e => {{ e.dataTransfer.setData('text', 'c'); log.textContent += 'start;'; }};"
            f"z.ondragover = {over};"
            f"z.ondrop = e => {{ e.preventDefault(); log.textContent += 'drop;'; "
            f"z.className = 'got'; {after} }};</script>")


# ------------------------------------------------------------------ 1: drag and scrolling

class Defect01DragNeedingScroll(PageTests):
    def test_target_below_the_window(self):
        for gap in (460, 900):
            with self.subTest(gap=gap):
                self.load(drag_page(gap))
                self.do("drag", selector="#c", to="#z")
                self.assertEqual(self.text("#log"), "start;drop;")

    def test_target_above_the_window(self):
        self.load(drag_page(900, above=True))
        self.do("drag", selector="#c", to="#z")
        self.assertEqual(self.text("#log"), "start;drop;")

    def test_expect_that_never_appears_fails_the_drag(self):
        self.load(drag_page(50, accepts=False))
        with self.assertRaisesRegex(FAILS, "did not appear"):
            self.do("drag", selector="#c", to="#z", expect="#z.got", timeout_ms=1500)

    def test_expect_already_true_is_refused_before_anything_is_dragged(self):
        self.load(drag_page(50))
        with self.assertRaisesRegex(FAILS, "already visible before"):
            self.do("drag", selector="#c", to="#z", expect="#z")
        self.assertEqual(self.text("#log"), "")

    def test_expect_waits_for_a_late_result(self):
        self.load(drag_page(50, after="setTimeout(() => done.hidden = false, 700);"))
        self.do("drag", selector="#c", to="#z", expect="#done")
        self.assertTrue(self.page.locator("#done").is_visible())


class Defect01DragInATake(AppTests):
    def test_a_drop_below_the_window_happens_in_the_recorded_take(self):
        self.app(drag_page(1500).encode(),
                 [{"type": "drag", "selector": "#c", "to": "#z"}, seen("#z.got")],
                 read_only=True)
        code, out = self.record()
        self.assertEqual(code, 0, out)

    def test_a_refused_drop_fails_a_take_that_asserts_the_result(self):
        self.app(drag_page(50, accepts=False).encode(),
                 [{"type": "drag", "selector": "#c", "to": "#z"}, seen("#z.got")],
                 read_only=True)
        self.assertEqual(self.record()[0], 1)

    def test_expect_url_is_given_time_after_a_drop(self):
        page = drag_page(50, after="setTimeout(() => history.pushState(0, '', '/moved'), 1500);")
        self.app(page.encode(), [{"type": "drag", "selector": "#c", "to": "#z",
                                  "expect_url": "/moved"}, seen("#z.got")], read_only=True)
        code, out = self.record()
        self.assertEqual(code, 0, out)


# ------------------------------------------------------------------ 2: console encoding

class Defect02PipedOutput(TempGuide):
    def test_narration_outside_the_console_encoding_does_not_crash_stage_1(self):
        driver = Path(self._tmp.name) / "drive.py"
        driver.write_text(
            "import sys, types, numpy as np\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "class Voice:\n"
            "    def __init__(self, *a): pass\n"
            "    def create(self, text, **kw): return np.zeros(24000, np.float32), 24000\n"
            "fake = types.ModuleType('kokoro_onnx'); fake.Kokoro = Voice\n"
            "sys.modules['kokoro_onnx'] = fake\n"
            "import stage1_tts\n"
            "sys.argv = ['stage1', '--guide-dir', sys.argv[2]]\n"
            "raise SystemExit(stage1_tts.main())\n", encoding="utf-8")
        write_config(self.guide, {**base_config(), "pronunciation": {"SKU": "skew"},
                                  "scenes": [one("Open Settings \u2192 SKU")]})  # no full stop
        env = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # a piped Windows console
        env.pop("PYTHONUTF8", None)
        env.pop(pronunciation.ENV_VAR, None)
        r = subprocess.run([sys.executable, "-B", str(driver), str(SCRIPTS), str(self.guide)],
                           capture_output=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr.decode("cp1252", "replace")[-800:])
        self.assertIn(b"spoken as", r.stdout)


# ------------------------------------------------------------------ 3: server-confirmed check

def switch_page(change):
    return ("<body style='margin:0;background:#fff'>"
            "<div role=switch aria-checked=false id=s style='width:40px;height:20px;background:#999'>"
            "</div><p id=clicks></p><script>const s = document.getElementById('s');"
            "const flip = () => s.setAttribute('aria-checked', "
            "s.getAttribute('aria-checked') !== 'true');"
            f"s.onclick = () => {{ document.getElementById('clicks').textContent += 'x'; {change} }};"
            "</script>")


class Defect03ServerConfirmedCheck(PageTests):
    def test_a_late_change_is_waited_for_with_one_click_each_way(self):
        self.load(switch_page("setTimeout(flip, 500);"))
        for wanted, clicks in ((True, "x"), (False, "xx")):
            self.do("check", selector="#s", checked=wanted)
            self.assertEqual(self.page.locator("#s").get_attribute("aria-checked"),
                             str(wanted).lower())
            self.assertEqual(self.text("#clicks"), clicks)

    def test_a_change_that_never_comes_fails_after_one_click(self):
        self.load(switch_page(""))
        with self.assertRaisesRegex(FAILS, "not clicked again"):
            self.do("check", selector="#s", timeout_ms=1500)
        self.assertEqual(self.text("#clicks"), "x")


class Defect03ServerConfirmedTake(AppTests):
    def test_the_take_passes_and_the_server_is_told_once(self):
        page = switch_page("fetch('/save', {method: 'POST'})"
                           ".then(() => setTimeout(flip, 800));")
        app = self.app(page.encode(), [{"type": "check", "selector": "#s"},
                                       seen("#s[aria-checked=true]")])
        code, out = self.record()
        self.assertEqual((code, app.posts), (0, ["/save"]), out)


# ------------------------------------------------------------------ 4 and 5: custom scripts

FORM = (b"<body style='margin:0;background:#fff'><p id=ok>ready</p>"
        b"<input id=file type=file hidden><p id=name></p>"
        b"<input type=checkbox id=box><div id=c draggable=true style='width:60px'>c</div>"
        b"<script>const $ = id => document.getElementById(id);"
        b"$('file').onchange = () => $('name').textContent = $('file').files[0].name;"
        b"$('box').onchange = () => fetch('/ticked', {method: 'POST'});</script>")

# the drop zone only exists once the drag has started
LATE_ZONE = (b"<body style='margin:0;background:#fff'>"
             b"<div id=c draggable=true style='width:60px;height:30px;background:#fc0'>c</div>"
             b"<script>const c = document.getElementById('c'); c.ondragstart = e => {"
             b" e.dataTransfer.setData('text', 'c'); setTimeout(() => { const z = "
             b"Object.assign(document.createElement('div'), {id: 'z', textContent: 'zone'});"
             b" z.style.cssText = 'margin-top:700px;width:100px;height:60px;background:#ddd';"
             b" z.ondragover = e => e.preventDefault();"
             b" z.ondrop = e => { e.preventDefault(); z.className = 'got'; };"
             b" document.body.append(z); }, 300); };</script>")


def delegating(page, action, default):
    default(page, action)


class Defect04CustomScripts(AppTests):
    def test_a_script_may_set_a_hidden_file_input_itself(self):
        self.app(FORM, [seen("#ok"), {"type": "upload", "selector": "#file", "file": "f.txt"},
                        seen("#name:has-text('f.txt')")], read_only=True)
        (self.guide / "f.txt").write_text("x")

        def mine(page, action, default):
            if action["type"] != "upload":
                return default(page, action)
            page.locator(action["selector"]).set_input_files(str(self.guide / action["file"]))

        code, out = self.record(exec_action=mine)
        self.assertEqual(code, 0, out)

    def test_a_script_may_drag_to_a_target_that_appears_during_the_drag(self):
        self.app(LATE_ZONE, [{"type": "drag", "selector": "#c", "to": "#z"}, seen("#z.got")],
                 read_only=True)

        def mine(page, action, default):  # the example in SKILL.md
            if action["type"] != "drag":
                return default(page, action)
            source, target = page.locator(action["selector"]), page.locator(action["to"])
            source.hover()
            page.mouse.down()
            box = source.bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2 + 10, box["y"] + box["height"] / 2 + 6,
                            steps=5)
            target.wait_for(state="visible", timeout=5000)
            target.scroll_into_view_if_needed()
            box = target.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            page.mouse.move(x, y, steps=20)
            page.mouse.move(x + 1, y)
            page.mouse.up()

        code, out = self.record(exec_action=mine)
        self.assertEqual(code, 0, out)

    def test_delegated_actions_still_wait_for_their_target(self):
        page = (b"<body style='background:#fff'><p id=ok>ready</p><script>setTimeout(() => "
                b"document.body.insertAdjacentHTML('beforeend', '<input type=checkbox id=late>'), "
                b"1500)</script>")
        self.app(page, [seen("#ok"), {"type": "check", "selector": "#late"},
                        seen("#late:checked")], read_only=True)
        code, out = self.record(exec_action=delegating)
        self.assertEqual(code, 0, out)


class Defect05DelegatedMistakes(AppTests):
    MISTAKES = (({"type": "check", "selector": "#box", "checked": "false"}, "true or false"),
                ({"type": "check", "selector": "#box", "chekced": False}, "unknown field"),
                ({"type": "drag", "selector": "#c"}, "needs `to`"))

    def test_the_mistake_is_named_and_nothing_is_ticked(self):
        for step, reason in self.MISTAKES:
            with self.subTest(reason=reason):
                app = self.app(FORM, [step, seen("#ok")])
                code, out = self.record(exec_action=delegating, data_reset=True, force=True)
                self.assertEqual(code, 1, out)
                self.assertIn(reason, self.reason())
                self.assertEqual(app.posts, [])

    def test_a_rehearsal_reports_the_mistake_before_any_take(self):
        self.app(FORM, [self.MISTAKES[0][0], seen("#ok")])
        quiet(stage2_record.rehearse, self.guide, self.cfg, exec_action=delegating)
        report = read(self.guide / "artifacts" / "rehearsal.json")
        self.assertIn("true or false", " ".join(report["warnings"]))


class Defect05DirectCalls(PageTests):
    def test_the_built_in_action_checks_its_own_input(self):
        for step, reason in Defect05DelegatedMistakes.MISTAKES:
            with self.subTest(reason=reason):
                self.load(FORM.decode())
                with self.assertRaisesRegex(FAILS, reason):
                    self.do(**{"kind": step["type"],
                               **{k: v for k, v in step.items() if k != "type"}})
                self.assertFalse(self.page.locator("#box").is_checked())

    def test_a_script_may_keep_its_own_notes_on_an_action(self):
        self.load(FORM.decode())
        self.do("check", selector="#box", _reason="kept by the script")
        self.assertTrue(self.page.locator("#box").is_checked())


# ------------------------------------------------------------------ 6: relative dictionary

class Defect06RelativeDictionaryPath(TempGuide):
    def test_stages_are_given_the_path_as_seen_from_where_the_user_ran(self):
        write_config(self.guide, base_config())
        (Path(self._tmp.name) / "team.json").write_text("{}", encoding="utf-8")
        given = []

        def stage(cmd, **kw):
            env = kw.get("env") or os.environ
            given.append((env[pronunciation.ENV_VAR], kw.get("cwd")))
            return subprocess.CompletedProcess(cmd, 1)

        back = os.getcwd()
        os.chdir(self._tmp.name)
        try:
            with mock.patch.dict(os.environ, {pronunciation.ENV_VAR: "team.json"}), \
                    mock.patch.object(run_guide, "check_runtime",
                                      return_value={"ok": True, "errors": []}), \
                    mock.patch.object(run_guide.subprocess, "run", stage), \
                    mock.patch.object(sys, "argv", ["run_guide", "--guide-dir", str(self.guide),
                                                    "--stages", "1"]):
                quiet(run_guide.main)
        finally:
            os.chdir(back)  # the temporary folder cannot be removed from inside it
        path, cwd = given[0]
        self.assertTrue((Path(cwd) / path).is_file(), f"{path!r} is not found from {cwd}")


# ------------------------------------------------------------------ 7: padded replacement

class Defect07PaddedReplacement(SpeakingGuide):
    def test_audio_is_reused_on_the_next_run(self):
        for n, said in enumerate((" skew", "skew ", " skew ")):
            with self.subTest(said=said):
                self.guide_with([one("SKU list, one SKU", slug=f"s{n}")],
                                pronunciation={"SKU": said})
                self.assertEqual(len(self.speak()[0]), 1)
                self.assertEqual(self.speak()[0], [])
                artifacts.resolve_scenes(self.guide, self.cfg)  # and stage 2 accepts it


# ------------------------------------------------------------------ 8: symbols on key caps

class Defect08KeySymbols(unittest.TestCase):
    def draw(self, shown):
        plan = {"total_frames": 60, "beats": [], "track": {"rest": [0, 0], "moves": [],
                "clicks": []}, "actions": [{"unit": "a", "type": "press", "final_start_s": 1.0}]}
        scenes = [{"name": "a", "actions": [{"type": "press", "key": "Meta+K",
                                             "show_keys": shown}]}]
        pres = presentation.resolve({"presentation": {"cursor": False, "subtitles": False}})
        composer = compose.Composer({"scenes": []}, pres, plan, scenes, 1280, 720, 15)
        return np.asarray(composer.frame(np.full((720, 1280, 3), 128, np.uint8), 24, [])[0])

    def test_mac_symbols_are_not_drawn_as_the_missing_glyph_box(self):
        missing = self.draw("\U000F0000+K")  # no font has this character
        for symbol in "\u2318\u21e7\u2325\u2303\u23ce\u21b5":
            with self.subTest(symbol=f"U+{ord(symbol):04X}"):
                image = self.draw(f"{symbol}+K")
                self.assertFalse(image.shape == missing.shape and (image == missing).all())

    def test_without_a_symbol_font_the_key_is_named(self):
        with mock.patch.object(compose, "_SYMBOL_FONTS", (), create=True):
            symbol, word = self.draw("\u2318+K"), self.draw("Cmd+K")
        if compose.load_font(22, True).getbbox("\u2318") != \
                compose.load_font(22, True).getbbox("\U000F0000"):
            self.skipTest("this system's text font draws the symbol itself")
        self.assertTrue((symbol == word).all())


# ------------------------------------------------------------------ 9: caption edits

class Defect09CaptionEditKeepsTheScene(SpeakingGuide):
    def test_a_spoken_scene_without_a_slug_keeps_its_audio_and_recording(self):
        scene = {k: v for k, v in one("Wait 5 s for the total.",
                                      spoken="Wait five seconds for the total.").items()
                 if k != "slug"}
        self.guide_with([scene])
        self.speak()
        before = self.inputs()
        self.raw["scenes"][0]["narration"] = "Please wait 5 s for the total."
        write_config(self.guide, self.raw)
        self.assertEqual(self.inputs(), before)

    def test_folders_of_other_unnamed_scenes_are_as_before(self):
        units = artifacts.planned_units(self.guide, {"scenes": [
            {"id": 1, "narration": "Add the item to the list now."}]})
        self.assertEqual(units[0]["name"], "01-add-the-item-to-the")


# ------------------------------------------------------------------ 10: indicator settings

class Defect10IndicatorSettings(TempGuide):
    def windows(self, shown):
        plan = {"actions": [{"unit": "a", "type": "press", "final_start_s": 1.0}]}
        scenes = [{"name": "a", "actions": [{"type": "press", "key": "Enter",
                                             "show_keys": shown}]}]
        return presentation.key_windows(plan, scenes, presentation.resolve({"presentation": {}}))

    def test_a_blank_label_is_refused_when_stage_3_draws(self):
        for shown in ("", "  ", "Ctrl+", 0, None):
            with self.subTest(shown=shown), self.assertRaisesRegex(SystemExit, "show_keys"):
                self.windows(shown)

    def test_a_blank_label_is_refused_before_a_custom_take(self):
        units = [{"name": "a", "actions": [{"type": "press", "key": "Enter", "show_keys": ""}]}]
        with self.assertRaisesRegex(SystemExit, "show_keys"):
            stage2_record.check_config({}, units, self.guide, custom=True)

    def test_seconds_must_be_a_positive_number(self):
        for seconds in ("2s", "2", 0, -1, True, None):
            with self.subTest(seconds=seconds), \
                    self.assertRaisesRegex(SystemExit, "keys.seconds"):
                presentation.resolve({"presentation": {"keys": {"seconds": seconds}}})
        presentation.resolve({"presentation": {"keys": {"seconds": 2}}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
