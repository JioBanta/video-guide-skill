"""Tests for the press, upload, drag and check actions and the shortcut indicator.

Run with the runtime's Python (no models needed; narration is synthetic):
  <runtime>/.venv/.../python -B tests/test_actions.py
"""
import contextlib
import copy
import io
import json
import shutil
import unittest
from pathlib import Path

import numpy as np
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from test_video_guide import (FPS, TempGuide, base_config, fake_tts, raw_units, run_script,
                              serve, write_config)

import actions
import artifacts
import compose
import presentation
import stage2_record
import sync
from guide_config import load_config

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

# Every handler writes what it received into the page.
PAGE = b"""<!doctype html><html><body style="margin:0;background:#fff;font:16px sans-serif">
<input id=search><p id=keys></p>
<button id=pick>Import</button><input id=hidden-file type=file multiple hidden>
<input id=direct type=file><button id=nochooser>No chooser</button><p id=files></p>
<div id=card draggable=true style="width:90px;height:40px;background:#fc0">Card</div>
<div id=zone style="width:200px;height:90px;background:#ddd;margin-top:20px">Zone</div>
<div id=track style="position:relative;width:300px;height:30px;background:#eee;margin-top:20px">
<div id=knob style="position:absolute;left:0;width:30px;height:30px;background:#06c"></div></div>
<div id=slot style="position:absolute;left:250px;top:600px;width:40px;height:40px"></div>
<input type=checkbox id=box><label id=styled><input type=checkbox id=unseen style="display:none">Styled</label>
<input type=radio name=r id=r1><input type=radio name=r id=r2 checked>
<div role=switch aria-checked=false id=switch style="width:40px;height:20px;background:#999"></div>
<p id=changes></p>
<script>
const $ = id => document.getElementById(id);
document.addEventListener('keydown', e => { if (['Control','Shift','Alt','Meta'].includes(e.key)) return;
  $('keys').textContent += (e.ctrlKey?'ctrl+':'') + (e.shiftKey?'shift+':'') + e.key + '@' + (e.target.id||'body') + ';'; });
$('pick').onclick = () => $('hidden-file').click();
const names = async e => { for (const f of e.target.files) $('files').textContent += f.name + '=' + await f.text() + ';'; };
$('hidden-file').onchange = names; $('direct').onchange = names;
$('card').ondragstart = e => e.dataTransfer.setData('text', 'card');
$('zone').ondragover = e => e.preventDefault();
$('zone').ondrop = e => { e.preventDefault(); $('zone').textContent = 'got ' + e.dataTransfer.getData('text'); };
let held = false;
$('knob').onmousedown = () => held = true;
document.onmousemove = e => { if (held) $('knob').style.left = Math.max(0, e.clientX - $('track').offsetLeft - 15) + 'px'; };
document.onmouseup = () => held = false;
$('switch').onclick = () => $('switch').setAttribute('aria-checked', $('switch').getAttribute('aria-checked') !== 'true');
document.addEventListener('change', e => { if (e.target.type !== 'file') $('changes').textContent += e.target.id + ';'; });
</script></body></html>"""


def quiet(function, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **kw)
    return result, out.getvalue()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ActionTests(unittest.TestCase):
    """Each action on its own, in a real browser."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        cls._tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls._tmp.name)
        (cls.base / "one.csv").write_text("first", encoding="utf-8")
        (cls.base / "two.csv").write_text("second", encoding="utf-8")
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls._tmp.cleanup()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 640, "height": 480})
        self.page.set_content(PAGE.decode())
        self.addCleanup(self.page.close)

    def do(self, kind, **fields):
        stage2_record.default_action(self.page, {"type": kind, **fields}, base=self.base)

    def text(self, selector):
        return self.page.locator(selector).text_content()

    def test_press_a_combination_on_the_page_and_a_key_on_an_element(self):
        self.do("press", key="Control+K")
        self.do("press", key="Enter", selector="#search")
        self.do("press", key="Escape")  # still in the field
        self.do("press", key="Control+Shift+p")  # Shift held: a capital, as typed
        self.assertEqual(self.text("#keys"),
                         "ctrl+k@body;Enter@search;Escape@search;ctrl+shift+P@search;")

    def test_letter_case_follows_shift_in_combinations_only(self):
        for given, sent in (("Control+K", "Control+k"), ("Control+Shift+p", "Control+Shift+P"),
                            ("A", "A"), ("Control++", "Control++"), ("Alt+ArrowUp", "Alt+ArrowUp")):
            self.assertEqual(actions.pressed_key(given), sent)

    def test_upload_through_a_button_that_opens_the_file_picker(self):
        self.do("upload", selector="#pick", files=["one.csv", "two.csv"])
        self.page.wait_for_function("files.textContent.includes('second')")
        self.assertEqual(self.text("#files"), "one.csv=first;two.csv=second;")

    def test_upload_to_a_visible_file_input(self):
        self.do("upload", selector="#direct", file="one.csv")
        self.page.wait_for_function("files.textContent.includes('first')")

    def test_upload_where_no_file_picker_opens_fails(self):
        with self.assertRaisesRegex(PlaywrightError, "filechooser"):
            self.do("upload", selector="#nochooser", file="one.csv", timeout_ms=1500)

    def test_drag_and_drop_with_the_html_drag_events(self):
        self.do("drag", selector="#card", to="#zone")
        self.assertEqual(self.text("#zone"), "got card")

    def test_drag_of_a_mouse_driven_control_and_below_the_fold(self):
        self.do("drag", selector="#knob", to="#slot")
        self.assertGreater(self.page.evaluate("parseFloat(knob.style.left)"), 150)
        self.assertGreater(self.page.evaluate("scrollY"), 0, "destination was not scrolled to")

    def test_drag_to_a_missing_destination_fails(self):
        with self.assertRaises((PlaywrightError, AssertionError)):
            self.do("drag", selector="#card", to="#nowhere", timeout_ms=1000)

    def test_check_and_uncheck(self):
        box = self.page.locator("#box")
        self.do("check", selector="#box")
        self.assertTrue(box.is_checked())
        self.do("check", selector="#box")  # already there: nothing is clicked
        self.do("check", selector="#box", checked=False)
        self.assertFalse(box.is_checked())
        self.assertEqual(self.text("#changes"), "box;box;")

    def test_check_a_styled_checkbox_a_radio_and_a_switch(self):
        self.do("check", selector="#styled")
        self.assertTrue(self.page.locator("#unseen").is_checked())
        self.do("check", selector="#r1")
        self.assertTrue(self.page.locator("#r1").is_checked())
        self.do("check", selector="#switch")
        self.assertEqual(self.page.locator("#switch").get_attribute("aria-checked"), "true")

    def test_check_refuses_what_cannot_be_done(self):
        with self.assertRaisesRegex(PlaywrightError, "(?i)radio"):
            self.do("check", selector="#r2", checked=False, timeout_ms=1500)
        with self.assertRaisesRegex(PlaywrightError, "(?i)not a checkbox"):
            self.do("check", selector="#search", timeout_ms=1500)


class ValidationTests(TempGuide):
    def setUp(self):
        super().setUp()
        self.guide.mkdir(parents=True)
        (self.guide / "a.csv").write_text("a", encoding="utf-8")
        (self.guide.parent / "outside.csv").write_text("x", encoding="utf-8")

    def test_mistakes_are_named(self):
        for action, reason in (
                ({"type": "press"}, "needs `key`"),
                ({"type": "press", "key": ""}, "needs `key`"),
                ({"type": "press", "key": "Ctrl+K"}, "unknown key"),
                ({"type": "press", "key": "Control+Entr"}, "unknown key"),
                ({"type": "press", "key": "K+Control"}, "unknown key"),
                ({"type": "press", "key": "Enter", "show_keys": 0}, "`show_keys`"),
                ({"type": "press", "key": "Enter", "selectr": "#a"}, "unknown field"),
                ({"type": "upload", "file": "a.csv"}, "needs a `selector`"),
                ({"type": "upload", "selector": "#a"}, "either `file` or `files`"),
                ({"type": "upload", "selector": "#a", "file": "a.csv", "files": ["a.csv"]},
                 "either `file` or `files`"),
                ({"type": "upload", "selector": "#a", "files": []}, "list of paths"),
                ({"type": "upload", "selector": "#a", "files": "a.csv"}, "list of paths"),
                ({"type": "upload", "selector": "#a", "file": "no.csv"}, "file not found"),
                ({"type": "upload", "selector": "#a", "file": "../outside.csv"}, "outside"),
                ({"type": "upload", "selector": "#a",
                  "file": str(self.guide.parent / "outside.csv")}, "outside"),
                ({"type": "drag", "selector": "#a"}, "needs `to`"),
                ({"type": "drag", "to": "#b"}, "needs a `selector`"),
                ({"type": "check"}, "needs a `selector`"),
                ({"type": "check", "selector": "#a", "checked": "false"}, "true or false"),
                ({"type": "check", "selector": "#a", "chekced": False}, "unknown field")):
            with self.subTest(action=action), self.assertRaisesRegex(SystemExit, reason):
                actions.check_action(action, "scene", self.guide)

    def test_valid_actions_and_older_types_pass(self):
        for action in ({"type": "press", "key": "Control++"}, {"type": "press", "key": "?"},
                       {"type": "press", "key": "ControlOrMeta+KeyS", "show_keys": "Ctrl+S"},
                       {"type": "upload", "selector": "#a", "file": "a.csv", "mutates": False},
                       {"type": "drag", "target": "#a", "to": "#b", "focus": "highlight"},
                       {"type": "check", "selector": "#a", "checked": False},
                       {"type": "click", "selector": "#a", "anything": "is still allowed"},
                       {"type": "my-custom-step"}):
            with self.subTest(action=action):
                actions.check_action(action, "scene", self.guide)


class SafetyTests(TempGuide):
    STEPS = [{"type": "press", "key": "Control+K"},
             {"type": "upload", "selector": "#pick", "file": "one.csv"},
             {"type": "drag", "selector": "#card", "to": "#zone"},
             {"type": "check", "selector": "#box"}]

    def setup_app(self, steps, read_only=False):
        url, self.app = serve(self.addCleanup, PAGE)
        raw = base_config(url)
        if read_only:
            raw["read_only"] = True
        raw["scenes"] = [{"id": 1, "slug": "a", "narration": " ".join(["word"] * 30) + ".",
                          "actions": [*steps, {"type": "assert_visible", "selector": "#zone"}]}]
        self.cfg = write_config(self.guide, raw)
        (self.guide / "one.csv").write_text("first", encoding="utf-8")
        return raw

    def rehearse(self):
        code, _ = quiet(stage2_record.rehearse, self.guide, self.cfg)
        return code, read(self.guide / "artifacts" / "rehearsal.json")

    def test_rehearsal_stops_before_each_new_action_unless_declared_harmless(self):
        for step in self.STEPS:
            with self.subTest(type=step["type"]):
                self.setup_app([step])
                code, report = self.rehearse()
                self.assertEqual((code, report["actions_rehearsed"]), (0, 0))
                self.assertIn(step["type"], report["stopped_before_possible_write"])

    def test_declared_harmless_actions_are_rehearsed(self):
        self.setup_app([{**s, "mutates": False} for s in self.STEPS])
        code, report = self.rehearse()
        self.assertEqual((code, report["actions_rehearsed"]), (0, 5), report["problems"])

    def test_a_mistake_in_a_later_action_is_refused_before_an_earlier_write(self):
        self.setup_app([{"type": "check", "selector": "#box", "mutates": True},
                        {"type": "drag", "selector": "#card"}])
        fake_tts(self.guide, self.cfg)
        for run in (stage2_record.record, stage2_record.rehearse):
            with self.assertRaisesRegex(SystemExit, "needs `to`"):
                quiet(run, self.guide, self.cfg)
        self.assertFalse((self.guide / "artifacts" / "mutation_pending.json").exists())

    def test_an_action_that_cannot_be_done_fails_the_take_with_the_reason(self):
        self.setup_app([{"type": "upload", "selector": "#nochooser", "file": "one.csv",
                         "timeout_ms": 1500}], read_only=True)
        fake_tts(self.guide, self.cfg)
        code, out = quiet(stage2_record.record, self.guide, self.cfg)
        self.assertEqual(code, 1)
        self.assertIn("filechooser", out)
        meas = read(self.guide / "artifacts" / "measurements_stage2.failed.json")
        self.assertEqual((meas["failure"]["action"], meas["failure_class"]), ("upload", "critical"))

    def test_a_check_that_changes_nothing_is_warned_about(self):
        self.setup_app([{"type": "check", "selector": "#r2"}], read_only=True)
        _, report = self.rehearse()
        self.assertIn("#r2 is already checked", " ".join(report["warnings"]))

    def test_a_guide_specific_script_may_give_these_names_its_own_meaning(self):
        self.setup_app([{"type": "upload", "path": "x", "chunks": 3}], read_only=True)
        fake_tts(self.guide, self.cfg)
        mine = lambda page, action, default: None if action["type"] == "upload" \
            else default(page, action)
        code, out = quiet(stage2_record.record, self.guide, self.cfg, exec_action=mine)
        self.assertEqual(code, 0, out)

    def test_uploaded_file_content_is_part_of_the_recording(self):
        raw = self.setup_app([self.STEPS[1], {"type": "press", "key": "Enter"}], read_only=True)
        fake_tts(self.guide, self.cfg)

        def inputs():
            cfg = load_config(self.guide)
            return artifacts.recording_inputs(self.guide, cfg,
                                              artifacts.resolve_scenes(self.guide, cfg))

        before = inputs()
        raw["scenes"][0]["actions"][1]["show_keys"] = "Return"
        write_config(self.guide, raw)
        self.assertEqual(artifacts.diff_inputs(before, inputs()), [], "label is stage 3 only")
        (self.guide / "one.csv").write_text("changed", encoding="utf-8")
        self.assertIn("browser actions changed", " ".join(artifacts.diff_inputs(before, inputs())))


class ShortcutTests(unittest.TestCase):
    def test_key_labels(self):
        for given, caps in (("Control+Shift+P", ["Ctrl", "Shift", "P"]), ("Escape", ["Esc"]),
                            ("ArrowDown", ["↓"]), ("ControlOrMeta+KeyS", ["Ctrl", "S"]),
                            ("Control++", ["Ctrl", "+"]), ("Alt+Digit2", ["Alt", "2"]),
                            ("F5", ["F5"]), ("Space", ["Space"])):
            with self.subTest(given=given):
                self.assertEqual(presentation.key_caps(given), caps)

    def windows(self, *steps, pres=None):
        records = [{"unit": "a", "type": s["type"], "final_start_s": t, "final_end_s": t + 0.6}
                   for t, s in steps]
        return presentation.key_windows(
            {"actions": records}, [{"name": "a", "actions": [s for _, s in steps]}],
            presentation.resolve({"presentation": pres or {}}))

    def test_only_presses_are_shown_and_the_next_one_replaces_the_last(self):
        found = self.windows((1.0, {"type": "press", "key": "Control+K"}),
                             (2.0, {"type": "click", "selector": "#a"}),
                             (2.2, {"type": "press", "key": "Enter", "show_keys": "⌘+Return"}),
                             (9.0, {"type": "press", "key": "a", "show_keys": False}))
        self.assertEqual([(w["start"], w["end"], w["caps"]) for w in found],
                         [(1.0, 2.2, ["Ctrl", "K"]), (2.2, 3.8, ["⌘", "Return"])])

    def test_indicator_can_be_switched_off_or_timed(self):
        step = (1.0, {"type": "press", "key": "Enter"})
        self.assertEqual(self.windows(step, pres={"keys": False}), [])
        self.assertEqual(self.windows(step, pres={"keys": {"seconds": 3}})[0]["end"], 4.0)
        with self.assertRaisesRegex(SystemExit, "unknown presentation.keys"):
            self.windows(step, pres={"keys": {"secs": 3}})

    def compose_at(self, seconds, highlight_low=False):
        plan = {"total_frames": 60, "beats": [], "track": {"rest": [0, 0], "moves": [],
                "clicks": []}, "actions": [{"unit": "a", "type": "press", "final_start_s": 1.0,
                                            "final_end_s": 1.5}]}
        scenes = [{"name": "a", "actions": [{"type": "press", "key": "Control+K"}]}]
        pres = presentation.resolve({"presentation": {"cursor": False, "subtitles": False}})
        composer = compose.Composer({"scenes": []}, pres, plan, scenes, 640, 360, FPS)
        if highlight_low:
            composer.windows = [{"box": [200, 290, 240, 60], "arrive": 0, "end": 4,
                                 "highlight": True, "zoom": False}]
        grey = np.full((360, 640, 3), 128, np.uint8)
        return composer.frame(grey, int(seconds * FPS), [])

    def test_drawn_only_while_due_and_out_of_the_way_of_a_highlight(self):
        for seconds, shown in ((0.5, False), (1.5, True), (3.5, False)):
            image, drawn, _ = self.compose_at(seconds)
            self.assertEqual(bool(drawn), shown, seconds)
            self.assertEqual((np.asarray(image) == 128).all(), not shown)
        rect = self.compose_at(1.5)[1][0]
        self.assertGreater(rect[1], 180, "normally near the bottom")
        high = self.compose_at(1.5, highlight_low=True)[1]
        self.assertLess(high[-1][3], high[0][1], "indicator overlaps the highlight")


# Four controls and a marker for each result, in colours that survive encoding.
BOARD = b"""<!doctype html><html><body style="margin:0;background:#fff;height:100vh">
<button id=pick style="position:absolute;left:30px;top:30px;width:90px;height:30px">Import</button>
<input id=file type=file hidden>
<div id=card draggable=true style="position:absolute;left:30px;top:100px;width:70px;height:30px;background:#fc0">Card</div>
<div id=zone style="position:absolute;left:200px;top:90px;width:140px;height:60px;background:#ddd"></div>
<label style="position:absolute;left:30px;top:180px"><input type=checkbox id=box> Fragile</label>
<div id=found hidden style="position:absolute;left:400px;top:30px">Search open</div>
<div id=imported hidden style="position:absolute;left:400px;top:60px">Imported</div>
<div id=dropped hidden style="position:absolute;left:400px;top:90px">Dropped</div>
<div id=ticked hidden style="position:absolute;left:400px;top:120px">Ticked</div>
<script>
document.onkeydown = e => { if (e.ctrlKey && e.key === 'k') { e.preventDefault(); found.hidden = false; } };
pick.onclick = () => file.click(); file.onchange = () => imported.hidden = false;
card.ondragstart = e => e.dataTransfer.setData('text', 'x');
zone.ondragover = e => e.preventDefault(); zone.ondrop = () => dropped.hidden = false;
box.onchange = () => ticked.hidden = !box.checked;
</script></body></html>"""


class ActionPipelineTests(unittest.TestCase):
    """All four actions recorded once, then assembled with and without the indicator."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.guide = Path(cls._tmp.name) / "guide"
        url, _ = serve(cls.addClassCleanup, BOARD)
        raw = base_config(url)
        raw["read_only"] = True
        raw["presentation"] = {"intro": False, "outro": False, "subtitles": {"font_size": 14}}
        seen = lambda selector: {"type": "assert_visible", "selector": selector}
        raw["scenes"] = [{"id": 1, "slug": "a", "beats": [
            {"narration": "Press Control K.", "actions": [
                {"type": "press", "key": "Control+K"}, seen("#found")]},
            {"narration": "Import the file.", "actions": [
                {"type": "upload", "selector": "#pick", "file": "items.csv"}, seen("#imported")]},
            {"narration": "Drag the card.", "actions": [
                {"type": "drag", "selector": "#card", "to": "#zone"}, seen("#dropped")]},
            {"narration": "Tick the box.", "actions": [
                {"type": "check", "selector": "#box", "focus": "highlight"}, seen("#ticked")]}]}]
        cls.raw = raw
        cls.cfg = write_config(cls.guide, raw)
        (cls.guide / "items.csv").write_text("a,b\n", encoding="utf-8")
        fake_tts(cls.guide, raw_units(cls.guide, cls.cfg), seconds=3.0)
        for script in ("stage2_record.py", "stage3_assemble.py"):
            r = run_script(script, "--guide-dir", cls.guide)
            assert r.returncode == 0, r.stdout + r.stderr
        art = cls.guide / "artifacts"
        cls.s2 = read(art / "measurements_stage2.json")
        cls.s3 = read(art / "measurements_stage3.json")

    def frame(self, video, seconds):
        for i, f in enumerate(sync.iter_frames(video, FPS, (640, 360))):
            if i == int(seconds * FPS):
                return f.astype(int)
        raise AssertionError(f"no frame at {seconds}")

    def dark_at_badge(self, image):
        """Share of dark pixels where the indicator sits, on a white page."""
        lay = compose.Layout(640, 360, presentation.resolve(self.raw))
        return (image[lay.pic_h - 34:lay.pic_h - 14, 260:380].max(axis=2) < 70).mean()

    def test_checks_pass_and_every_action_is_in_the_sync_table(self):
        self.assertEqual(self.s3["failed_checks"], [])
        self.assertEqual([a["type"] for a in self.s3["sync"] if a["type"] != "assert_visible"],
                         ["press", "upload", "drag", "check"])
        self.assertEqual(self.s3["focus_notes"], [])
        self.assertTrue(all(v["exists"] for v in self.s3["qa_frames"].values()))
        self.assertIn("qa_keys_1.png", self.s3["qa_frames"])

    def test_the_pointer_follows_the_drag(self):
        moves = self.s2["plan"]["track"]["moves"]
        self.assertTrue(any(m["x0"] < 110 and m["x1"] > 200 for m in moves), moves)

    def test_indicator_is_drawn_in_stage_3_only(self):
        window = self.s3["shortcuts"][0]
        self.assertEqual(window["caps"], ["Ctrl", "K"])
        t = window["start"] + 0.6
        self.assertGreater(self.dark_at_badge(self.frame(self.guide / "guide.mp4", t)), 0.15)
        offset = self.s3["timeline"]["offset_frames"] / FPS
        clean = self.frame(self.guide / "artifacts" / "recording.webm", offset + t)
        self.assertLess(self.dark_at_badge(clean), 0.05, "indicator is in the recording")

    def test_switching_the_indicator_off_needs_no_new_recording(self):
        work = Path(self._tmp.name) / "off" / "guide"
        shutil.copytree(self.guide, work)
        raw = copy.deepcopy(self.raw)
        raw["presentation"]["keys"] = False
        cfg = write_config(work, raw)
        self.assertEqual(artifacts.check_recording(work, cfg)[1], [])
        r = run_script("stage3_assemble.py", "--guide-dir", work, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        t = self.s3["shortcuts"][0]["start"] + 0.6
        self.assertLess(self.dark_at_badge(self.frame(work / "guide.mp4", t)), 0.05)


class TemplateTests(TempGuide):
    def test_every_template_config_is_still_accepted(self):
        configs = sorted(TEMPLATES.glob("*.config.json")) + [TEMPLATES / "guide-config.example.json"]
        for path in configs:
            with self.subTest(template=path.name):
                guide = Path(self._tmp.name) / path.stem
                guide.mkdir(exist_ok=True)
                for extra in TEMPLATES.glob("*.csv"):
                    shutil.copy(extra, guide)
                raw = read(path)
                units = artifacts.planned_units(guide, raw)
                raw["settings"] = {**{"width": 1920, "height": 1080}, **raw.get("settings", {})}
                stage2_record.check_config(raw, units, guide)


if __name__ == "__main__":
    unittest.main(verbosity=2)
