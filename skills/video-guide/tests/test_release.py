"""Tests for failed-take recovery, rehearsal scenarios, browser settings and setup.

Run with the runtime's Python (no models needed; narration is synthetic):
  <runtime>/.venv/.../python -B tests/test_release.py
"""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_video_guide import (TempGuide, base_config, fake_tts, run_script, serve,
                              write_config)

import artifacts
import guide_config
import runtime
import setup_runtime
import stage2_record

APP = b"""<html><body><h1 id=title>Items</h1>
<button id=save onclick="fetch('/save',{method:'POST'}).then(()=>done.hidden=false)">Save</button>
<p id=done hidden>Saved New item</p>
<button id=old onclick="detail.hidden=false">Open Old item</button>
<div id=detail hidden><p id=old-name>Old item</p><button id=print>Print</button></div>
</body></html>"""


def quiet(function, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **kw)
    return result, out.getvalue()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class AppGuide(TempGuide):
    def setup_app(self, scenes, page=APP, **extra):
        url, app = serve(self.addCleanup, page)
        raw = base_config(url)
        raw["scenes"] = scenes
        raw.update(extra)
        self.raw, self.url, self.art = raw, url, self.guide / "artifacts"
        self.cfg = write_config(self.guide, raw)
        return app

    def record(self, **kw):
        return quiet(stage2_record.record, self.guide, self.cfg, force=True, **kw)


SAVE = {"type": "click", "selector": "#save", "mutates": True}


def scene(sid, narration, actions):
    return {"id": sid, "slug": f"s{sid}", "narration": narration, "actions": actions}


class RecoveryTests(AppGuide):
    def timing_failure(self):
        """A take whose steps all succeed, with a hover long after its sentence."""
        app = self.setup_app([
            scene(1, "Save it.", [SAVE, {"type": "wait", "ms": 3000},
                                  {"type": "hover", "selector": "#title"}]),
            scene(2, "Done.", [{"type": "assert_visible", "selector": "#done"}])])
        fake_tts(self.guide, self.cfg, seconds=1.0)
        code, out = self.record()
        self.assertEqual(code, 1, out)
        return app, read(self.art / "measurements_stage2.failed.json")

    def narrate_again(self, index, text, seconds):
        self.raw["scenes"][index]["narration"] = text
        self.cfg = write_config(self.guide, self.raw)
        unit = artifacts.planned_units(self.guide, self.cfg)[index]
        fake_tts(self.guide, {**self.cfg, "units": [(unit["dir"], text)]}, seconds)

    def recover(self, **kw):
        return quiet(stage2_record.recover, self.guide, self.cfg, **kw)

    def test_timing_failure_is_kept_and_recovered_without_repeating_the_save(self):
        app, meas = self.timing_failure()
        self.assertEqual((meas["failure_class"], meas["recoverable"]), ("timing", True))
        take = meas["take"]
        self.assertTrue(take["completed"] and take["data_may_have_changed"])
        self.assertEqual(len(take["track"]["clicks"]), 1)
        self.assertTrue(take["track"]["moves"] and take["end_marker_wall_s"])
        self.assertEqual(len(app.posts), 1)

        code, out = self.recover()  # nothing changed, so it must still fail
        self.assertEqual(code, 1)
        self.assertIn("after its sentence ended", out)
        self.assertIn("spare", out)
        self.assertFalse((self.art / "recording.webm").exists())

        self.narrate_again(0, "Save the item, then look back at the title above.", 4.5)
        code, out = self.recover()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(app.posts), 1, "recovery repeated a write")
        self.assertTrue((self.art / "mutation_pending.json").exists())
        self.assertEqual(artifacts.check_recording(self.guide, self.cfg)[1], [])
        r = run_script("stage3_assemble.py", "--guide-dir", self.guide)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_recovery_cannot_loosen_checks_or_change_the_workflow(self):
        self.timing_failure()
        for change in (lambda raw: raw["settings"].update(max_overrun_s=60),
                       lambda raw: raw["scenes"][0]["actions"].pop()):
            raw = copy.deepcopy(self.raw)
            change(raw)
            self.cfg = write_config(self.guide, raw)
            fake_tts(self.guide, self.cfg, seconds=1.0)
            with self.assertRaisesRegex(SystemExit, "only narration may change"):
                self.recover()
        self.cfg = write_config(self.guide, self.raw)
        with open(self.art / "recording.rejected.webm", "ab") as f:
            f.write(b"x")
        with self.assertRaisesRegex(SystemExit, "not the video of this take"):
            self.recover()

    def test_a_sentence_that_no_longer_fits_is_refused(self):
        self.timing_failure()
        self.narrate_again(0, "A far longer sentence than the recording has room for.", 20.0)
        code, out = self.recover()
        self.assertEqual(code, 1)
        self.assertIn("runs into the next one", out)

    def test_a_take_with_a_failed_step_is_preserved_but_not_recoverable(self):
        app = self.setup_app([scene(1, "Save it.", [
            SAVE, {"type": "assert_visible", "selector": "#nope", "timeout_ms": 1500}])])
        fake_tts(self.guide, self.cfg)
        self.assertEqual(self.record()[0], 1)
        meas = read(self.art / "measurements_stage2.failed.json")
        self.assertEqual((meas["failure_class"], meas["recoverable"]), ("critical", False))
        self.assertEqual(len(meas["take"]["actions"]), 1)
        with self.assertRaisesRegex(SystemExit, "cannot be recovered"):
            self.recover()
        self.record(data_reset=True)  # the next attempt keeps the earlier one
        self.assertTrue((self.art / "failed_takes" / "01" /
                         "measurements_stage2.failed.json").is_file())
        self.assertTrue((self.art / "failed_takes" / "01" / "recording.rejected.webm").is_file())
        self.assertEqual(len(app.posts), 2)

    def test_an_effect_problem_never_fails_a_take(self):
        self.setup_app([scene(1, "Look at the title.", [
            {"type": "hover", "selector": "#title",
             "focus": {"zoom": True, "selector": "#absent"}},
            {"type": "assert_visible", "selector": "#title"}])])
        fake_tts(self.guide, self.cfg)
        with mock.patch.object(stage2_record.Tracker, "_sample", side_effect=ValueError("boom")):
            code, out = self.record()
        self.assertEqual(code, 0, out)
        notes = " ".join(read(self.art / "measurements_stage2.json")["effect_warnings"])
        self.assertIn("boom", notes)
        self.assertIn("#absent was never visible", notes)

    def test_a_misspelt_effect_is_refused_before_anything_is_written(self):
        app = self.setup_app([scene(1, "Save it.", [
            SAVE, {"type": "assert_visible", "selector": "#done", "focus": "zom"}])])
        fake_tts(self.guide, self.cfg)
        with self.assertRaisesRegex(SystemExit, "focus must be"):
            self.record()
        self.assertEqual(app.posts, [])


class ScenarioTests(AppGuide):
    AFTER = scene(2, "Your new item is now listed, ready to print.", [
        {"type": "click", "selector": "#old", "mutates": False},
        {"type": "assert_visible", "selector": "#done", "rehearse": False},
        {"type": "assert_visible", "selector": "text=New item >> nth=-1"}])

    def rehearse(self, scenarios=None, after=None, **app):
        extra = {} if scenarios is None else {"rehearsal": {"scenarios": scenarios}}
        app = self.setup_app([scene(1, "Press save.", [SAVE]), after or self.AFTER],
                             **app, **extra)
        code, _ = quiet(stage2_record.rehearse, self.guide, self.cfg)
        return app, code, read(self.art / "rehearsal.json")

    def scenario(self, **extra):
        return {"name": "after save", "authorized": True, "scenes": [2],
                "replace": {"New item": "Old item"}, **extra}

    def test_actions_after_a_save_are_reported_as_not_rehearsed(self):
        app, code, report = self.rehearse()
        self.assertEqual((code, app.posts, len(report["not_rehearsed"])), (0, [], 3))

    def test_scenario_checks_the_screens_after_a_save_without_writing(self):
        app, code, report = self.rehearse([self.scenario()])
        self.assertEqual(code, 0, report["problems"])
        self.assertEqual(app.posts, [])
        self.assertEqual(report["scenarios"][0]["actions_rehearsed"], 2)
        self.assertEqual(report["not_rehearsed"], ["02-s2: assert_visible #done"])

    def test_scenario_finds_a_post_save_timing_problem(self):
        late = scene(2, "Open it.", [{"type": "click", "selector": "#old", "mutates": False},
                                     {"type": "wait", "ms": 3000},
                                     {"type": "hover", "selector": "#print"},
                                     {"type": "assert_visible", "selector": "#old-name"}])
        _, code, report = self.rehearse([self.scenario()], after=late)
        self.assertEqual(code, 1)
        self.assertIn("after its sentence ended", " ".join(report["problems"]))

    def test_a_write_declared_read_only_is_blocked_in_a_scenario(self):
        wrong = scene(2, "Press save once more now.", [
            {"type": "click", "selector": "#save", "mutates": False},
            {"type": "assert_visible", "selector": "#title"}])
        app = self.setup_app([scene(1, "Start.", [SAVE]), wrong],
                             rehearsal={"scenarios": [self.scenario()]})
        code, _ = quiet(stage2_record.rehearse, self.guide, self.cfg)
        self.assertEqual((code, app.posts), (1, []))

    def test_unsafe_scenarios_are_refused(self):
        for bad, reason in (({"authorized": False}, "not authorized"),
                            ({"url": "http://example.com/"}, "same server"),
                            ({"setup": [SAVE]}, "read-only"),
                            ({"scenes": [9]}, "existing scene ids"),
                            ({"replcae": {}}, "unknown setting")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(SystemExit, reason):
                    self.rehearse([self.scenario(**bad)])

    def test_rehearse_flag_does_not_invalidate_a_recording(self):
        self.setup_app([self.AFTER])
        units = artifacts.planned_units(self.guide, self.cfg)
        fake_tts(self.guide, self.cfg)
        units = artifacts.resolve_scenes(self.guide, self.cfg)
        plain = copy.deepcopy(units)
        del plain[0]["actions"][1]["rehearse"]
        self.assertEqual(artifacts.recording_inputs(self.guide, self.cfg, units),
                         artifacts.recording_inputs(self.guide, self.cfg, plain))


class BrowserTests(AppGuide):
    def test_settings_are_validated(self):
        self.assertEqual(guide_config.browser_settings({}), guide_config.DEFAULT_BROWSER)
        for block, reason in (({"chanel": "chrome"}, "unknown browser setting"),
                              ({"engine": "opera"}, "engine must be"),
                              ({"engine": "firefox", "channel": "chrome"}, "chromium engine only"),
                              ({"headless": "no"}, "true or false")):
            with self.assertRaisesRegex(SystemExit, reason):
                guide_config.browser_settings({"browser": block})

    def test_a_different_browser_needs_a_new_recording(self):
        self.setup_app([scene(1, "Look.", [{"type": "assert_visible", "selector": "#title"}])])
        fake_tts(self.guide, self.cfg)
        units = artifacts.resolve_scenes(self.guide, self.cfg)
        now = artifacts.recording_inputs(self.guide, self.cfg, units)
        older = {k: v for k, v in now.items() if k != "browser"}
        self.assertEqual(artifacts.diff_inputs(older, now), [])
        other = artifacts.recording_inputs(
            self.guide, {**self.cfg, "browser": {"channel": "chromium"}}, units)
        self.assertIn("browser changed", artifacts.diff_inputs(now, other)[0])

    def test_missing_browser_channel_is_explained(self):
        self.setup_app([scene(1, "Look.", [{"type": "assert_visible", "selector": "#title"}])],
                       browser={"channel": "no-such-channel"})
        with self.assertRaisesRegex(SystemExit, "could not start the browser"):
            quiet(stage2_record.rehearse, self.guide, self.cfg)

    def test_blank_pdf_preview_is_warned_about(self):
        page = b"<html><body><h1 id=title>x</h1><embed type='application/pdf' src='a.pdf'>"
        self.setup_app([scene(1, "Look.", [{"type": "assert_visible", "selector": "#title"}])],
                       page=page)
        quiet(stage2_record.rehearse, self.guide, self.cfg)
        self.assertIn(stage2_record.PDF_WARNING,
                      read(self.art / "rehearsal.json")["warnings"])


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def test_default_home_and_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VIDEO_GUIDE_HOME", None)
            self.assertEqual(runtime.runtime_home(), Path.home() / ".video-guide")
            os.environ["VIDEO_GUIDE_HOME"] = str(self.home)
            self.assertEqual(runtime.runtime_home(), self.home.resolve())

    def test_an_empty_runtime_is_diagnosed_with_the_fix(self):
        with mock.patch.dict(os.environ, {"VIDEO_GUIDE_HOME": str(self.home)}):
            info = runtime.check_runtime()
        self.assertFalse(info["ok"])
        self.assertTrue(all("setup_runtime.py" in e for e in info["errors"]), info["errors"])
        self.assertEqual(len(info["errors"]), 3)

    def test_every_direct_dependency_is_pinned(self):
        self.assertIn("playwright", runtime.pinned_requirements())
        lines = [ln for ln in runtime.REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                 if ln and not ln.startswith("#")]
        self.assertEqual(len(lines), len(runtime.pinned_requirements()))

    def download(self, content):
        return mock.patch.object(setup_runtime.urllib.request, "urlopen",
                                 lambda url, **kw: io.BytesIO(content))

    def test_a_corrupt_download_is_not_installed(self):
        with self.download(b"bad"), self.assertRaisesRegex(SystemExit, "checksum"):
            quiet(setup_runtime.fetch_model, self.home, "m.bin", 3, "0" * 64)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_an_unknown_certificate_is_retried_with_certifi_never_unverified(self):
        refused = setup_runtime.urllib.error.URLError(
            setup_runtime.ssl.SSLCertVerificationError("expired"))
        contexts = []

        def urlopen(url, context, timeout):
            contexts.append(context)
            if len(contexts) == 1:
                raise refused
            return io.BytesIO(b"ok")

        import certifi
        with mock.patch.object(setup_runtime.urllib.request, "urlopen", urlopen):
            setup_runtime.download("https://x/", self.home / "f", certifi.where())
        self.assertEqual((self.home / "f").read_bytes(), b"ok")
        self.assertTrue(all(c.verify_mode == setup_runtime.ssl.CERT_REQUIRED for c in contexts))
        with mock.patch.object(setup_runtime.urllib.request, "urlopen",
                               mock.Mock(side_effect=refused)), \
                self.assertRaisesRegex(SystemExit, "could not download"):
            setup_runtime.download("https://x/", self.home / "g", certifi.where())

    def test_an_existing_model_file_is_never_overwritten(self):
        (self.home / "m.bin").write_bytes(b"mine")
        with self.download(b"new"):
            _, out = quiet(setup_runtime.fetch_model, self.home, "m.bin", 3, "0" * 64)
        self.assertEqual((self.home / "m.bin").read_bytes(), b"mine")
        self.assertIn("kept", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
