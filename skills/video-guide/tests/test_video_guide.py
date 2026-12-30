"""Regression tests for timeline alignment, verification, reuse and scene identity.

Run with the shared runtime (no models needed; narration is synthetic):
  <runtime python> -B <skill>/tests/test_video_guide.py
"""
import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import artifacts  # noqa: E402
import compose  # noqa: E402
import presentation  # noqa: E402
import stage2_record  # noqa: E402
import stage3_assemble  # noqa: E402
import sync  # noqa: E402
import timing  # noqa: E402
from guide_config import load_config, scene_dir, text_hash  # noqa: E402

SR = 24000
FPS = 15


def write_config(guide, cfg):
    guide.mkdir(parents=True, exist_ok=True)
    (guide / "guide-config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return load_config(guide)


def raw_units(guide, cfg):
    """The config with one entry per narration unit, for fake_tts."""
    units = artifacts.planned_units(guide, cfg)
    return {**cfg, "units": [(u["dir"], u["text"]) for u in units]}


def fake_tts(guide, cfg, seconds=2.0):
    """What stage 1 writes, with noise instead of speech."""
    units = cfg.get("units") or [(scene_dir(guide, s, i), s["narration"])
                                 for i, s in enumerate(cfg["scenes"])]
    for idx, (sdir, text) in enumerate(units):
        sdir.mkdir(parents=True, exist_ok=True)
        wav = sdir / "narration.wav"
        rng = np.random.default_rng(idx + len(text))
        sf.write(str(wav), 0.2 * rng.standard_normal(int(SR * seconds)), SR, subtype="PCM_16")
        (sdir / "scene.json").write_text(json.dumps({
            "text_hash": text_hash(text, cfg["settings"]),
            "audio_sha256": artifacts.file_sha256(wav), "rms": 0.2}), encoding="utf-8")


def base_config(url="http://localhost:1/"):
    return {"approval": {"storyboard_approved": True},
            "target": {"type": "url", "url": url},
            "settings": {"width": 640, "height": 360},
            "scenes": [
                {"id": 1, "slug": "first", "narration": "one",
                 "actions": [{"type": "wait", "ms": 500}]},
                {"id": 2, "slug": "second", "narration": "two two",
                 "actions": [{"type": "wait", "ms": 300},
                             {"type": "assert_visible", "selector": "body"}]}]}


def run_script(name, *args):
    return subprocess.run([sys.executable, "-B", str(SCRIPTS / name), *map(str, args)],
                          capture_output=True, text=True, timeout=600)


class TempGuide(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.guide = Path(self._tmp.name) / "guide"

    def tearDown(self):
        self._tmp.cleanup()


class ReuseTests(TempGuide):
    def setUp(self):
        super().setUp()
        self.raw = base_config()
        cfg = write_config(self.guide, self.raw)
        fake_tts(self.guide, cfg)
        art = self.guide / "artifacts"
        art.mkdir()
        self.recording = art / "recording.webm"
        self.recording.write_bytes(b"stand-in recording")
        self.meas = art / "measurements_stage2.json"
        self.meas.write_text(json.dumps({
            "status": "ok", "end_marker_wall_s": 5.0, "plan": {},
            "recording_sha256": artifacts.file_sha256(self.recording),
            "inputs": artifacts.recording_inputs(
                self.guide, cfg, artifacts.resolve_scenes(self.guide, cfg))}), encoding="utf-8")

    def problems(self, edit=None, regenerate=True):
        raw = copy.deepcopy(self.raw)
        if edit:
            edit(raw)
        cfg = write_config(self.guide, raw)
        if edit and regenerate:
            fake_tts(self.guide, cfg)
        return " | ".join(artifacts.check_recording(self.guide, cfg)[1])

    def test_unchanged_inputs_are_reusable(self):
        self.assertEqual(self.problems(), "")

    def test_assembly_only_settings_keep_the_recording(self):
        self.assertEqual(self.problems(lambda c: c["settings"].update(crf=28, subtitles=True),
                                       regenerate=False), "")

    def test_presentation_settings_keep_the_recording(self):
        def edit(c):
            c["presentation"] = {"zoom": False}
            c["scenes"][0]["transition"] = "fade"
            c["scenes"][1]["actions"][1]["focus"] = "zoom+highlight"
        self.assertEqual(self.problems(edit, regenerate=False), "")

    def test_narration_change(self):
        edit = lambda c: c["scenes"][0].update(narration="changed")
        self.assertIn("narration changed", self.problems(edit))

    def test_narration_change_without_new_audio(self):
        edit = lambda c: c["scenes"][0].update(narration="changed")
        self.assertIn("audio is stale", self.problems(edit, regenerate=False))

    def test_voice_speed_and_pause_changes(self):
        for key, value in (("voice", "af_bella"), ("speed", 1.2), ("lead_in_s", 1.0),
                           ("pad_s", 1.0), ("tail_s", 1.0), ("fps", 25),
                           ("max_loading_s", 3), ("max_load_s", 9),
                           ("max_overrun_s", 2), ("result_hold_s", 4)):
            with self.subTest(key=key):
                self.assertIn(f"settings.{key} changed",
                              self.problems(lambda c: c["settings"].update({key: value})))

    def test_rename_reorder_and_identifier(self):
        self.assertIn("scene order or identity",
                      self.problems(lambda c: c["scenes"][0].update(slug="renamed")))
        self.assertIn("scene order or identity",
                      self.problems(lambda c: c["scenes"].reverse()))
        self.assertIn("scene order or identity",
                      self.problems(lambda c: c["scenes"][1].update(id=7)))
        self.assertIn("scene order or identity", self.problems(lambda c: c["scenes"].pop()))

    def test_browser_actions_and_target(self):
        self.assertIn("browser actions changed", self.problems(
            lambda c: c["scenes"][0]["actions"].append({"type": "wait", "ms": 1})))
        self.assertIn("target.url changed",
                      self.problems(lambda c: c["target"].update(url="http://localhost:2/")))

    def test_replaced_audio_and_tampered_recording(self):
        cfg = load_config(self.guide)
        fake_tts(self.guide, cfg, seconds=3.0)
        self.assertIn("audio file changed", self.problems())
        self.recording.write_bytes(b"something else")
        self.assertIn("not the file that was measured", self.problems())

    def test_recording_from_old_recorder(self):
        self.meas.write_text(json.dumps({"status": "ok", "config_hash": "x"}), encoding="utf-8")
        self.assertIn("older or custom recorder", self.problems())

    def test_edited_local_page(self):
        raw = base_config()
        raw["target"] = {"type": "local_file", "path": "page.html"}
        cfg = write_config(self.guide, raw)
        (self.guide / "page.html").write_text("a", encoding="utf-8")
        scenes = artifacts.resolve_scenes(self.guide, cfg)
        before = artifacts.recording_inputs(self.guide, cfg, scenes)
        (self.guide / "page.html").write_text("b", encoding="utf-8")
        after = artifacts.recording_inputs(self.guide, cfg, scenes)
        self.assertIn("target.page_sha256", " ".join(artifacts.diff_inputs(before, after)))

    def test_orchestrator_rejects_stale_and_accepts_valid(self):
        args = ("run_guide.py", "--guide-dir", self.guide, "--stages", "2", "--reuse-recording")
        ok = run_script(*args)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("stage 2 skipped", ok.stdout)
        raw = copy.deepcopy(self.raw)
        raw["settings"]["pad_s"] = 2.0
        write_config(self.guide, raw)
        before = self.meas.read_bytes()
        bad = run_script(*args)
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        self.assertIn("settings.pad_s changed", bad.stdout)
        self.assertEqual(self.recording.read_bytes(), b"stand-in recording")
        self.assertEqual(self.meas.read_bytes(), before)


class SceneIdentityTests(TempGuide):
    def setUp(self):
        super().setUp()
        self.raw = base_config()
        fake_tts(self.guide, write_config(self.guide, self.raw))

    def test_renamed_scene_never_reads_the_old_folder(self):
        raw = copy.deepcopy(self.raw)
        raw["scenes"][0]["slug"] = "zz-renamed"
        cfg = write_config(self.guide, raw)
        with self.assertRaises(SystemExit) as err:
            artifacts.resolve_scenes(self.guide, cfg)
        self.assertIn("01-zz-renamed", str(err.exception))
        self.assertIn("01-first", str(err.exception))
        fake_tts(self.guide, cfg, seconds=4.0)
        scenes = artifacts.resolve_scenes(self.guide, cfg)
        self.assertEqual((scenes[0]["name"], scenes[0]["duration_s"]), ("01-zz-renamed", 4.0))
        self.assertTrue((self.guide / "scenes" / "01-first" / "narration.wav").is_file())
        self.assertEqual(artifacts.orphan_dirs(self.guide, cfg), ["01-first"])

    def test_duplicate_ids_are_ambiguous(self):
        raw = copy.deepcopy(self.raw)
        raw["scenes"][1]["id"] = 1
        with self.assertRaises(SystemExit) as err:
            artifacts.resolve_scenes(self.guide, write_config(self.guide, raw))
        self.assertIn("ambiguous", str(err.exception))


class ApprovalTests(TempGuide):
    def test_stages_refuse_unapproved_storyboard(self):
        raw = base_config()
        raw["approval"]["storyboard_approved"] = False
        write_config(self.guide, raw)
        for script, *extra in (("stage1_tts.py",), ("stage2_record.py",),
                               ("stage2_record.py", "--rehearse")):
            with self.subTest(script=script, extra=extra):
                r = run_script(script, "--guide-dir", self.guide, *extra)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("not approved", r.stderr)
        self.assertFalse((self.guide / "scenes").exists())


class AlignmentMathTests(unittest.TestCase):
    def test_audio_lag_is_detected(self):
        ref = np.random.default_rng(1).standard_normal(SR * 3).astype(np.float32)
        late = np.concatenate([np.zeros(SR // 2, np.float32), ref])[:len(ref)]
        self.assertAlmostEqual(sync.audio_lag_s(ref, ref, SR), 0.0)
        self.assertAlmostEqual(sync.audio_lag_s(late, ref, SR), 0.5)

    def test_video_lag_is_detected(self):
        source = np.zeros((90, 4, 4), np.uint8)
        source[40:] = 200
        self.assertEqual(sync.best_lag(source[15:75], source, 15, 30), (0, True))
        self.assertEqual(sync.best_lag(source[20:80], source, 15, 30), (5, True))
        self.assertFalse(sync.best_lag(source[:20] * 0, source * 0, 15, 30)[1])


# The page answers slowly, then shows a red loading screen, then the button.
# Clicking turns it green and opens a modal dialog (browser top layer).
PAGE = b"""<html><body style="margin:0;background:#c00;height:100vh">
<script>setTimeout(()=>{document.body.style.background='#fff';
document.body.innerHTML='<button id=go style="margin:40px;font-size:40px">Go</button>'
+'<dialog id=d style="width:100px;height:60px">done</dialog>';
go.onclick=()=>{document.body.style.background='#0c0';d.showModal()}},3000)</script></body></html>"""


class SlowPage(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(2)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def corner_colours(video):
    return np.array([f[-6:, -6:].mean(axis=(0, 1)) for f in sync.iter_frames(video, FPS, (64, 36))])


def is_colour(frames, rgb):
    return (np.abs(frames - np.array(rgb)) < 60).all(axis=1)


class PipelineTests(unittest.TestCase):
    """Real Playwright recording and FFmpeg assembly against the slow page."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.guide = Path(cls._tmp.name) / "guide"
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowPage)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        raw = base_config(f"http://127.0.0.1:{server.server_port}/")
        raw["read_only"] = True
        raw["scenes"] = [{"id": 1, "slug": "a", "narration": "one", "actions": [
            {"type": "wait", "ms": 1000}, {"type": "click", "selector": "#go"},
            {"type": "assert_visible", "selector": "#d"}]}]
        cls.raw = raw
        cls.cfg = write_config(cls.guide, raw)
        fake_tts(cls.guide, cls.cfg, seconds=4.0)
        cls.art = cls.guide / "artifacts"
        cls.mp4 = cls.guide / "guide.mp4"
        for script in ("stage2_record.py", "stage3_assemble.py"):
            r = run_script(script, "--guide-dir", cls.guide)
            assert r.returncode == 0, r.stdout + r.stderr
        cls.s2 = json.loads((cls.art / "measurements_stage2.json").read_text(encoding="utf-8"))
        cls.s3 = json.loads((cls.art / "measurements_stage3.json").read_text(encoding="utf-8"))

    def test_preroll_is_excluded_and_result_is_on_time(self):
        frames = corner_colours(self.mp4)
        self.assertFalse(is_colour(frames, (204, 0, 0)).any(), "loading screen in final video")
        self.assertFalse(is_colour(frames, (255, 0, 255)).any(), "sync marker in final video")
        green = np.flatnonzero(is_colour(frames, (0, 190, 0)))
        self.assertTrue(len(green), "click result missing from final video")
        click = [a for a in self.s2["plan"]["actions"] if a["type"] == "click"][0]
        seen = green[0] / FPS
        self.assertGreaterEqual(seen, click["final_start_s"] - 0.2)
        self.assertLessEqual(seen, click["final_end_s"] + 0.3)
        self.assertEqual(green[-1], len(frames) - 1, "final result not held to the end")
        length = len(frames) / FPS
        self.assertGreaterEqual(length - seen, 2.0, "result not held")
        self.assertLess(length, 7.0)
        self.assertGreater(self.s2["video_offset_s"], 1.0)

    def test_checks_pass_and_record_observed_change(self):
        self.assertEqual(self.s3["failed_checks"], [])
        self.assertTrue(self.s3["video_lag_measurable"])
        click = [a for a in self.s3["sync"] if a["type"] == "click"][0]
        self.assertIsNotNone(click["observed_change_s"])
        self.assertIn("Watch that each spoken step", " ".join(self.s3["manual_review_required"]))

    def assemble_with(self, offset_error_frames=0, drift_s=0.0):
        def wrong(*args):
            t = sync.measure_timeline(*args)
            t["offset_frames"] += offset_error_frames
            t["clock_drift_s"] += drift_s
            return t
        argv = ["stage3", "--guide-dir", str(self.guide), "--force"]
        with mock.patch.object(stage3_assemble, "measure_timeline", wrong), \
                mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
            code = stage3_assemble.main()
        s3 = json.loads((self.art / "measurements_stage3.json").read_text(encoding="utf-8"))
        (self.art / "measurements_stage3.json").write_text(json.dumps(self.s3), encoding="utf-8")
        return code, s3["failed_checks"]

    def test_misalignment_fails_and_keeps_the_good_mp4(self):
        before = self.mp4.read_bytes()
        code, failed = self.assemble_with(offset_error_frames=-8)
        self.assertEqual(code, 1)
        self.assertIn("no_preroll_or_marker_in_mp4", failed)
        code, failed = self.assemble_with(drift_s=1.0)
        self.assertEqual((code, failed), (1, ["clock_drift_within_250ms"]))
        self.assertEqual(self.mp4.read_bytes(), before)
        self.assertTrue((self.art / "guide.rejected.mp4").is_file())

    def test_video_without_markers_cannot_be_verified(self):
        with self.assertRaises(RuntimeError):
            sync.measure_timeline(self.mp4, FPS, 5.0)

    def test_action_overrun_fails_without_replacing_the_recording(self):
        work = Path(self._tmp.name) / "overrun" / "guide"
        shutil.copytree(self.guide, work)
        raw = copy.deepcopy(self.raw)
        raw["scenes"][0]["actions"] = [{"type": "slow-step"},
                                       {"type": "assert_visible", "selector": "body"}]
        raw["settings"]["max_overrun_s"] = 1
        cfg = write_config(work, raw)
        good = (work / "artifacts" / "recording.webm").read_bytes()
        custom = lambda page, action, default: page.wait_for_timeout(6000)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stage2_record.record(work, cfg, force=True, exec_action=custom)
        self.assertEqual(code, 1)
        self.assertIn("longer than its narration", out.getvalue())
        self.assertEqual((work / "artifacts" / "recording.webm").read_bytes(), good)
        self.assertTrue((work / "artifacts" / "measurements_stage2.failed.json").is_file())

def serve(testcase_cleanup, page, login_redirect=False):
    """Local app: GET returns `page`; POSTs are counted so tests can prove none happened."""
    class App(BaseHTTPRequestHandler):
        posts = []

        def do_GET(self):
            if login_redirect and self.path != "/login":
                self.send_response(302)
                self.send_header("Location", "/login")
                self.end_headers()
                return
            if self.path.startswith("/slow"):
                time.sleep(float(self.path.split("=")[1]))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):
            App.posts.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    testcase_cleanup(server.server_close)
    testcase_cleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_port}/", App


class CutMathTests(unittest.TestCase):
    def test_only_unchanging_stretches_are_cut(self):
        frames = [np.zeros((90, 160), np.uint8) for _ in range(150)]
        for i in range(60, 68):  # a short message in the middle of a load
            frames[i] = frames[i].copy()
            frames[i][:20, :20] = 255
        cuts = timing.static_cuts(frames, [(0, 150)], FPS, 2.0)
        self.assertEqual(cuts, [(23, 53), (91, 143)])
        self.assertEqual(timing.remap(60, cuts), 30)
        self.assertEqual(timing.static_cuts(frames, [], FPS, 2.0), [])

    def test_late_actions_and_long_beats_are_reported(self):
        beats = [{"name": "a", "start_s": 0.0, "duration_s": 2.0, "done_s": 9.0}]
        actions = [{"unit": "a", "type": "click", "selector": "#x", "final_start_s": 4.0}]
        problems = stage2_record.timing_problems(beats, actions, {"max_overrun_s": 6})
        self.assertIn("longer than its narration", problems[0])
        self.assertIn("after its sentence ended", problems[1])

    def test_last_scene_needs_an_outcome_check(self):
        units = [{"name": "01-a", "actions": [{"type": "assert_visible", "selector": "#a"},
                                              {"type": "click", "selector": "#b"}]}]
        with self.assertRaises(SystemExit):
            stage2_record.check_workflow({}, units)


class SessionFileTests(TempGuide):
    def check(self, expires, ignore):
        self.guide.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.guide)], check=True)
        if ignore:
            (self.guide / ".gitignore").write_text("state.json\n", encoding="utf-8")
        (self.guide / "state.json").write_text(json.dumps(
            {"cookies": [{"name": "s", "expires": expires}]}), encoding="utf-8")
        return stage2_record.session_file({"target": {"storage_state": "state.json"}}, self.guide)

    def test_committable_session_file_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "not ignored by git"):
            self.check(time.time() + 999, ignore=False)

    def test_expired_session_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "expired"):
            self.check(1000, ignore=True)

    def test_valid_ignored_session_is_used(self):
        self.assertEqual(self.check(time.time() + 999, ignore=True).name, "state.json")


WRITER = b"""<html><body><button id=save onclick="fetch('/save',{method:'POST'})">Save</button>
<button class=dup>a</button><button class=dup>b</button><p id=ok>ready</p>
<button id=flash onclick="f.hidden=false;setTimeout(()=>f.remove(),900)">Flash</button>
<p id=f hidden>done</p></body></html>"""


class SafetyTests(TempGuide):
    def setup_app(self, actions, read_only=False, **server):
        url, app = serve(self.addCleanup, WRITER, **server)
        raw = base_config(url)
        if read_only:
            raw["read_only"] = True
        raw["scenes"] = [{"id": 1, "slug": "a", "narration": "one two three",
                          "actions": actions}]
        self.cfg = write_config(self.guide, raw)
        return app

    def rehearse(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = stage2_record.rehearse(self.guide, self.cfg)
        return code, json.loads(
            (self.guide / "artifacts" / "rehearsal.json").read_text(encoding="utf-8"))

    SAVE = [{"type": "hover", "selector": "#save"}, {"type": "click", "selector": "#save"},
            {"type": "assert_visible", "selector": "#ok"}]

    def test_rehearsal_stops_before_an_undeclared_click(self):
        app = self.setup_app(self.SAVE)
        code, report = self.rehearse()
        self.assertEqual((code, report["actions_rehearsed"], app.posts), (0, 1, []))
        self.assertIn("click #save", report["stopped_before_possible_write"])

    def test_wrongly_declared_write_is_blocked_and_reported(self):
        actions = copy.deepcopy(self.SAVE)
        actions[1]["mutates"] = False
        app = self.setup_app(actions)
        code, report = self.rehearse()
        self.assertEqual((code, app.posts), (1, []))
        self.assertIn("tried to write", report["failure"]["reason"])

    def test_missing_and_ambiguous_selectors_are_diagnosed(self):
        for selector, reason in (("#nope", "not visible"), (".dup", "ambiguous")):
            with self.subTest(selector=selector):
                self.setup_app([{"type": "assert_visible", "selector": "#ok"},
                                {"type": "assert_visible", "selector": selector,
                                 "timeout_ms": 6000}])
                code, report = self.rehearse()
                self.assertEqual(code, 1)
                self.assertIn(reason, report["failure"]["reason"])
                self.assertEqual(report["failure"]["selector"], selector)
                self.assertTrue((self.guide / "artifacts" / "rehearsal_failure.png").is_file())

    def test_sign_in_redirect_is_reported(self):
        self.setup_app([{"type": "assert_visible", "selector": "#ok"}], login_redirect=True)
        code, report = self.rehearse()
        self.assertEqual(code, 1)
        self.assertIn("authentication", report["failure"]["reason"])

    def record(self, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stage2_record.record(self.guide, self.cfg, force=True, **kw)
        return code, out.getvalue()

    def test_a_failed_writing_take_is_never_repeated_automatically(self):
        app = self.setup_app([
            {"type": "click", "selector": "#save", "mutates": True},
            {"type": "assert_visible", "selector": "#nope", "timeout_ms": 1500}])
        fake_tts(self.guide, self.cfg)
        code, out = self.record()
        self.assertEqual((code, len(app.posts)), (1, 1))
        self.assertIn("data may have changed", out)
        with self.assertRaisesRegex(SystemExit, "may have changed data"):
            self.record()
        self.assertEqual(len(app.posts), 1)
        self.record(data_reset=True)
        self.assertEqual(len(app.posts), 2)

    def test_result_that_disappears_is_not_accepted(self):
        self.setup_app([{"type": "click", "selector": "#flash"},
                        {"type": "assert_visible", "selector": "#f", "timeout_ms": 1500}],
                       read_only=True)
        fake_tts(self.guide, self.cfg)
        code, out = self.record()
        self.assertEqual(code, 1)
        self.assertIn("#f", out)
        self.assertFalse((self.guide / "artifacts" / "recording.webm").exists())


# Results re-render on every keystroke. Opening takes 12 s behind a spinner with a
# brief blue message halfway; then a green result appears.
SLOW_APP = b"""<html><body style="margin:0;background:#fff">
<input id=q style="margin:20px;font-size:30px"><div id=list></div><div id=area></div>
<script>q.oninput=()=>{list.innerHTML='<button id=open style="margin:20px;font-size:30px">Open</button>'};
list.onclick=()=>{list.innerHTML='';
area.innerHTML='<div class=animate-spin style="width:120px;height:120px;background:#f80;margin:auto"></div><div id=msg></div>';
fetch('/slow?s=12').then(()=>area.innerHTML='<div id=result style="height:200px;background:#0c0">ok</div>');
setTimeout(()=>msg.innerHTML='<div style="height:100px;background:#00f"></div>',5000);
setTimeout(()=>msg.innerHTML='',5700)}</script></body></html>"""


def share(video, rgb):
    """Fraction of each frame close to a colour."""
    return np.array([(np.abs(f.astype(int) - rgb).max(axis=2) < 60).mean()
                     for f in sync.iter_frames(video, FPS, (64, 36))])


class SlowAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.guide = Path(cls._tmp.name) / "guide"
        url, _ = serve(cls.addClassCleanup, SLOW_APP)
        raw = base_config(url)
        raw["read_only"] = True
        raw["scenes"] = [{"id": 1, "slug": "a", "beats": [
            {"narration": "search", "actions": [
                {"type": "hover", "selector": "#q"},
                {"type": "type", "selector": "#q", "text": "abc"}]},
            {"narration": "open it", "actions": [{"type": "click", "selector": "#open"}]},
            {"narration": "the result", "actions": [
                {"type": "assert_visible", "selector": "#result"},
                {"type": "hover", "selector": "#result"}]}]}]
        cls.cfg = write_config(cls.guide, raw)
        fake_tts(cls.guide, raw_units(cls.guide, cls.cfg), seconds=3.0)
        for script in ("stage2_record.py", "stage3_assemble.py"):
            r = run_script(script, "--guide-dir", cls.guide)
            assert r.returncode == 0, r.stdout + r.stderr
        art = cls.guide / "artifacts"
        cls.s2 = json.loads((art / "measurements_stage2.json").read_text(encoding="utf-8"))
        cls.s3 = json.loads((art / "measurements_stage3.json").read_text(encoding="utf-8"))
        cls.mp4 = cls.guide / "guide.mp4"
        # Sentence onsets as heard in the final file.
        audio = sync.decode_audio(cls.mp4, SR)
        loud = np.flatnonzero(np.abs(audio) > 0.05)
        cls.onsets = [loud[0] / SR] + [loud[i + 1] / SR for i in
                                       np.flatnonzero(np.diff(loud) > SR // 5)]

    def first(self, rgb):
        return np.flatnonzero(share(self.mp4, rgb) > 0.02)[0] / FPS

    def test_each_sentence_starts_with_its_own_action(self):
        self.assertEqual(len(self.onsets), 3)
        spinner, result = self.first((255, 136, 0)), self.first((0, 204, 0))
        self.assertTrue(self.onsets[1] <= spinner <= self.onsets[1] + 3.0 + 1.0, (self.onsets, spinner))
        self.assertGreaterEqual(self.onsets[2], result, "result described before it is visible")
        self.assertLess(self.onsets[2] - result, 2.5)

    def test_loading_is_cut_but_the_brief_message_and_spinner_remain(self):
        self.assertGreater(self.s2["plan"]["cut_s"], 5.0)
        self.assertGreaterEqual((share(self.mp4, (0, 0, 255)) > 0.02).sum(), 8)
        spinning = (share(self.mp4, (255, 136, 0)) > 0.02).sum() / FPS
        self.assertTrue(1.5 <= spinning <= 5.0, spinning)

    def test_independent_checks_pass(self):
        self.assertEqual(self.s3["failed_checks"], [])
        self.assertTrue(self.s3["video_lag_measurable"])

    def test_cutting_a_changing_frame_is_detected(self):
        real = json.loads((self.guide / "artifacts" / "measurements_stage2.json")
                          .read_text(encoding="utf-8"))
        total = real["plan"]["total_frames"]
        first_blue = int(self.first((0, 0, 255)) * FPS)
        raw_blue = first_blue + sum(b - a for a, b in real["plan"]["cuts_frames"][:1])
        bad = copy.deepcopy(real)
        bad["plan"]["cuts_frames"] = [[raw_blue - 3, raw_blue + 20]]
        bad["plan"]["total_frames"] = total - 40
        check = stage3_assemble.check_recording
        argv = ["stage3", "--guide-dir", str(self.guide), "--force"]
        before = self.mp4.read_bytes()
        with mock.patch.object(stage3_assemble, "check_recording",
                               lambda *a: (bad, check(*a)[1])), \
                mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = stage3_assemble.main()
            except SystemExit:
                code = 1
        self.assertEqual(code, 1)
        self.assertEqual(self.mp4.read_bytes(), before)


class PresentationSettingsTests(unittest.TestCase):
    def test_no_block_means_plain_output_and_empty_block_means_preset(self):
        self.assertIsNone(presentation.resolve({}))
        self.assertEqual(presentation.resolve({"presentation": {}}), presentation.DEFAULTS)

    def test_sections_can_be_overridden_or_switched_off(self):
        pres = presentation.resolve({"presentation": {"zoom": False, "intro": {"seconds": 1}}})
        self.assertFalse(pres["zoom"]["enabled"])
        self.assertEqual((pres["intro"]["seconds"], pres["intro"]["enabled"]), (1, True))
        self.assertTrue(presentation.DEFAULTS["zoom"]["enabled"], "defaults were mutated")

    def test_typos_are_refused(self):
        for block in ({"zooom": {}}, {"zoom": {"scale": 2}},
                      {"subtitles": {"placement": "top"}}):
            with self.assertRaises(SystemExit):
                presentation.resolve({"presentation": block})
        with self.assertRaises(SystemExit):
            presentation.focus_of({"focus": "spin"})


class SubtitleTests(unittest.TestCase):
    TEXT = ("Then enter the quantity, and choose its category. "
            "The new item appears at the bottom of the list, below every item you already had.")

    def test_cues_are_two_even_lines_and_keep_every_word(self):
        cues = presentation.wrap_cues(self.TEXT, 42)
        for cue in cues:
            lines = cue.split("\n")
            self.assertLessEqual(len(lines), 2)
            self.assertTrue(all(len(line) <= 42 for line in lines), cue)
            if len(lines) == 2:
                self.assertGreaterEqual(len(min(lines, key=len).split()), 2, "orphan word")
        self.assertEqual(" ".join(cues).split(), self.TEXT.split())
        self.assertTrue(cues[0].endswith("category."), "sentences were mixed")

    def test_cue_boundary_falls_in_the_spoken_pause(self):
        tone = lambda seconds: 0.3 * np.ones(int(SR * seconds), dtype=np.float32)
        clip = np.concatenate([tone(2.0), np.zeros(int(SR * 0.4), np.float32), tone(2.0)])
        (a, b), (c, d) = presentation.cue_times(clip, SR, ["x" * 30, "y" * 30])
        self.assertAlmostEqual(a, 0.0, delta=0.05)
        self.assertEqual(b, c)
        self.assertTrue(2.0 <= b <= 2.4, b)
        self.assertGreaterEqual(d, len(clip) / SR)


def synthetic_plan(boxes, click=(200, 120)):
    plan = {"total_frames": 75, "cuts_frames": [],
            "beats": [{"name": "01-a", "scene_id": 1, "start_s": 0.0, "duration_s": 4.0,
                       "done_s": 3.0}],
            "track": {"rest": [460, 260],
                      "moves": [{"t0": 0.4, "t1": 0.9, "x0": 460, "y0": 260,
                                 "x1": click[0], "y1": click[1]}],
                      "clicks": [{"t": 1.0, "x": click[0], "y": click[1]}]},
            "actions": [{"unit": "01-a", "type": "click", "selector": "#go", "probe": "#go",
                         "final_start_s": 0.4, "final_end_s": 1.2, "boxes": boxes}]}
    scenes = [{"name": "01-a", "actions": [
        {"type": "click", "selector": "#go", "focus": "zoom+highlight"}]}]
    return plan, scenes


BOX = [0.9, 180, 100, 40, 40, True]


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.pres = presentation.resolve({"presentation": {}})

    def test_camera_stays_inside_the_picture_and_keeps_the_target(self):
        for box in ([0, 0, 60, 30], [580, 330, 60, 30], [300, 160, 40, 40]):
            cx, cy, scale = presentation.camera_for(box, 640, 360, 1.5)
            half_w, half_h = 320 / scale, 180 / scale
            self.assertTrue(half_w <= cx <= 640 - half_w and half_h <= cy <= 360 - half_h)
            self.assertTrue(cx - half_w <= box[0] and box[0] + box[2] <= cx + half_w + 1e-6)
            self.assertTrue(cy - half_h <= box[1] and box[1] + box[3] <= cy + half_h + 1e-6)
        self.assertIsNone(presentation.camera_for([0, 0, 600, 300], 640, 360, 1.5))

    def windows(self, boxes):
        return presentation.focus_windows(*synthetic_plan(boxes), self.pres)

    def test_effect_ends_when_the_element_moves_or_disappears(self):
        for change in ([2.5, 180, 200, 40, 40, True], [2.5, 0, 0, 0, 0, False]):
            windows, notes = self.windows([BOX, change])
            self.assertEqual((windows[0]["end"], notes), (2.5, []))

    def test_effect_on_a_vanished_element_is_dropped_and_noted(self):
        windows, notes = self.windows([BOX, [1.0, 0, 0, 0, 0, False]])
        self.assertEqual(windows, [])
        self.assertIn("effect dropped", notes[0])

    def test_recording_without_tracking_for_the_focus_is_refused(self):
        plan, scenes = synthetic_plan([BOX])
        scenes[0]["actions"][0]["focus"] = {"zoom": True, "selector": "#other"}
        with self.assertRaises(SystemExit):
            presentation.focus_windows(plan, scenes, self.pres)

    def test_camera_eases_in_and_returns_home(self):
        keys, _ = presentation.camera_keys(self.windows([BOX])[0], 640, 360, self.pres)
        self.assertEqual([k[0] for k in keys], sorted(k[0] for k in keys))
        scales = [presentation.camera_at(keys, n / FPS)[2] for n in range(90)]
        self.assertEqual((scales[0], scales[-1]), (1.0, 1.0))
        self.assertAlmostEqual(max(scales), 1.5)
        self.assertLess(max(np.abs(np.diff(scales))), 0.2, "camera jumps")


class ComposerTests(unittest.TestCase):
    GREY = np.full((360, 640, 3), 128, np.uint8)

    def composer(self, block, **plan):
        plan, scenes = synthetic_plan([BOX], **plan)
        pres = presentation.resolve({"presentation": {"subtitles": False, **block}})
        return compose.Composer({"scenes": []}, pres, plan, scenes, 640, 360, FPS)

    def test_cursor_tip_sits_on_the_click_with_and_without_zoom(self):
        for zoom in (False, True):
            c = self.composer({"zoom": zoom, "highlight": False,
                               "cursor": {"click_ripple": False}})
            image, _, untouched = c.frame(self.GREY, 30, [])
            ys, xs = np.nonzero(np.abs(np.asarray(image, int) - 128).max(axis=2) > 40)
            scale = 1.5 if zoom else 1.0
            x0 = min(max(200 - 320 / scale, 0), 640 - 640 / scale)
            y0 = min(max(120 - 180 / scale, 0), 360 - 360 / scale)
            self.assertAlmostEqual(xs.min(), (200 - x0) * scale, delta=3)
            self.assertAlmostEqual(ys.min(), (120 - y0) * scale, delta=3)
            self.assertEqual(untouched, not zoom)

    def test_ripple_follows_the_click_and_fades_out(self):
        c = self.composer({"zoom": False, "highlight": False})
        width = lambda t: max(r[2] - r[0] for r in c.frame(self.GREY, int(t * FPS), [])[1])
        self.assertGreater(width(1.2), 35)
        self.assertLess(width(2.0), 35, "only the pointer should remain")

    def test_zoom_enlarges_what_was_at_the_target(self):
        source = self.GREY.copy()
        source[100:140, 180:220] = (255, 255, 255)
        c = self.composer({"cursor": False, "highlight": False})
        image = np.asarray(c.frame(source, 30, [])[0])
        self.assertAlmostEqual((image.min(axis=2) > 230).sum() / 1600, 2.25, delta=0.2)

    def test_disabled_effects_leave_the_picture_alone(self):
        c = self.composer({"cursor": False, "highlight": False, "zoom": False})
        image, drawn, untouched = c.frame(self.GREY, 17, [(0, 5, "text")])
        self.assertTrue(untouched and not drawn and (np.asarray(image) == 128).all())

    def test_subtitle_band_keeps_the_aspect_ratio(self):
        lay = compose.Layout(1920, 1080, presentation.resolve({"presentation": {}}))
        self.assertGreater(lay.band, 0)
        self.assertEqual(lay.pic_h + lay.band, 1080)
        self.assertAlmostEqual(lay.pic_w / lay.pic_h, 16 / 9, delta=0.003)


# A button below the fold, a second view, and a red dot wherever the browser got a click.
CLICK_PAGE = b"""<!doctype html><html><body style="margin:0;height:1200px;background:#fff">
<button id=go style="position:absolute;left:100px;top:700px;width:120px;height:40px;background:#00c;border:0"></button>
<button id=tab style="position:absolute;left:420px;top:700px;width:80px;height:40px;background:#888;border:0"></button>
<div id=ok style="display:none;position:absolute;left:100px;top:760px">saved</div>
<div id=view style="display:none;position:fixed;inset:0;background:#789">second view</div>
<script>go.onclick=()=>ok.style.display='block';tab.onclick=()=>view.style.display='block';
document.addEventListener('mousedown',e=>{const d=document.createElement('div');
d.style.cssText=`position:fixed;left:${e.clientX-4}px;top:${e.clientY-4}px;width:8px;height:8px;background:#f00;z-index:9;pointer-events:none`;
document.body.append(d)})</script></body></html>"""


def frames_of(video):
    return list(sync.iter_frames(video, FPS, (640, 360)))


class PresentationPipelineTests(unittest.TestCase):
    """One real recording, assembled with effects."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.guide = Path(cls._tmp.name) / "guide"
        url, _ = serve(cls.addClassCleanup, CLICK_PAGE)
        raw = base_config(url)
        raw["read_only"] = True
        raw["presentation"] = {"intro": {"seconds": 1.0}, "outro": {"seconds": 1.0},
                               "subtitles": {"font_size": 14}}
        raw["scenes"] = [
            {"id": 1, "slug": "a", "narration": "Press the blue button.", "actions": [
                {"type": "click", "selector": "#go", "focus": "zoom+highlight"},
                {"type": "assert_visible", "selector": "#ok"}]},
            {"id": 2, "slug": "b", "transition": "fade", "narration": "Open the second view.",
             "actions": [{"type": "click", "selector": "#tab"},
                         {"type": "assert_visible", "selector": "#view"}]}]
        cls.raw = raw
        cls.cfg = write_config(cls.guide, raw)
        fake_tts(cls.guide, cls.cfg, seconds=3.0)
        for script in ("stage2_record.py", "stage3_assemble.py"):
            r = run_script(script, "--guide-dir", cls.guide)
            assert r.returncode == 0, r.stdout + r.stderr
        cls.art = cls.guide / "artifacts"
        cls.plan = json.loads((cls.art / "measurements_stage2.json")
                              .read_text(encoding="utf-8"))["plan"]
        cls.s3 = json.loads((cls.art / "measurements_stage3.json").read_text(encoding="utf-8"))
        cls.final = frames_of(cls.guide / "guide.mp4")
        cls.source = frames_of(cls.art / "recording.webm")
        cls.offset = cls.s3["timeline"]["offset_frames"]

    def at(self, demo_s):
        return int(round((self.s3["intro_s"] + demo_s) * FPS))

    def test_checks_pass_without_dropped_effects(self):
        self.assertEqual(self.s3["failed_checks"], [])
        self.assertEqual(self.s3["focus_notes"], [])
        self.assertTrue(all(v["exists"] for v in self.s3["qa_frames"].values()))
        self.assertTrue((self.guide / "guide.srt").is_file())

    def test_intro_and_outro_are_part_of_the_timeline(self):
        total = 1.0 + self.plan["total_frames"] / FPS + 1.0
        self.assertAlmostEqual(len(self.final) / FPS, total, delta=1.5 / FPS)
        self.assertLess(self.final[2][:8, :8].mean(), 40, "no title card at the start")
        self.assertLess(self.final[-1].mean(), 40, "no fade to black at the end")
        self.assertGreater(self.final[self.at(0.3)][:8, 40:600].mean(), 200)
        audio = sync.decode_audio(self.guide / "guide.mp4", SR)
        first = np.flatnonzero(np.abs(audio) > 0.05)[0] / SR
        self.assertAlmostEqual(first, 1.0 + self.plan["beats"][0]["start_s"], delta=0.1)
        self.assertGreaterEqual(self.s3["subtitles"][0]["start_s"], 1.0)

    def test_click_positions_are_where_the_browser_got_them_after_scrolling(self):
        clicks = self.plan["track"]["clicks"]
        self.assertEqual(len(clicks), 2)
        for click in clicks:
            frame = self.source[self.offset + int((click["t"] + 0.4) * FPS)].astype(int)
            x, y = int(click["x"]), int(click["y"])
            near = frame[max(y - 15, 0):y + 15, max(x - 15, 0):x + 15]
            ys, xs = np.nonzero((np.abs(near - (255, 0, 0)).max(axis=2) < 90))
            self.assertTrue(len(xs), f"no dot near the recorded click {click}")
            self.assertAlmostEqual(xs.mean() + max(x - 15, 0), x, delta=3)
            self.assertAlmostEqual(ys.mean() + max(y - 15, 0), y, delta=3)

    def test_zoom_shows_the_focused_button_larger(self):
        window = self.s3["focus"][0]
        t = (window["arrive"] + window["end"]) / 2
        blue = lambda f: int((np.abs(f.astype(int) - (0, 0, 204)).max(axis=2) < 70).sum())
        k = compose.Layout(640, 360, presentation.resolve(self.raw)).k
        plain = blue(self.source[self.offset + int(t * FPS)]) * k * k
        self.assertGreater(blue(self.final[self.at(t)]), plain * 1.5)

    def test_scene_change_cross_fades(self):
        self.assertEqual(len(self.s3["transitions_s"]), 1)
        t = self.s3["transitions_s"][0]
        corner = lambda n: self.final[n][20:40, 40:80].mean()
        old, mid, new = corner(self.at(t) - 2), corner(self.at(t) + 2), corner(self.at(t) + 10)
        self.assertTrue(new + 15 < mid < old - 15, (old, mid, new))

    def test_presentation_changes_rebuild_from_the_same_recording_and_narration(self):
        work = Path(self._tmp.name) / "rebuild" / "guide"
        shutil.copytree(self.guide, work)
        kept = [work / "artifacts" / "recording.webm", *work.glob("scenes/*/narration.wav")]
        before = [artifacts.file_sha256(f) for f in kept]
        demo = self.plan["total_frames"] / FPS
        off = {k: False for k in ("cursor", "zoom", "highlight", "subtitles", "intro", "outro")}
        for block in (off, None):  # every effect off, then no presentation block at all
            raw = copy.deepcopy(self.raw)
            if block is None:
                del raw["presentation"]
            else:
                raw["presentation"] = block
            cfg = write_config(work, raw)
            self.assertEqual(artifacts.check_recording(work, cfg)[1], [])
            r = run_script("stage3_assemble.py", "--guide-dir", work, "--force")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertAlmostEqual(len(frames_of(work / "guide.mp4")) / FPS, demo, delta=1.5 / FPS)
        self.assertEqual([artifacts.file_sha256(f) for f in kept], before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
