"""Tests for spoken text versus captions and the pronunciation dictionary.

Run with the runtime's Python (no models needed; Kokoro is replaced by a stand-in
that records the text it is given):
  <runtime>/.venv/.../python -B tests/test_narration.py
"""
import contextlib
import copy
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from test_video_guide import (SR, TempGuide, base_config, run_script, serve, write_config)

import artifacts
import compose
import presentation
import pronunciation
import stage1_tts
from guide_config import load_config, text_hash

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


def quiet(function, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **kw)
    return result, out.getvalue()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class SpeakingGuide(TempGuide):
    """A guide with its own shared dictionary and a stand-in voice."""

    def setUp(self):
        super().setUp()
        self.dictionary = Path(self._tmp.name) / "pronunciation.json"
        self.share({})
        env = mock.patch.dict(os.environ, {pronunciation.ENV_VAR: str(self.dictionary)})
        env.start()
        self.addCleanup(env.stop)

    def share(self, entries):
        self.dictionary.write_text(json.dumps(entries), encoding="utf-8")

    def guide_with(self, scenes, **extra):
        self.raw = {**base_config(), "scenes": scenes, **extra}
        self.cfg = write_config(self.guide, self.raw)
        return self.cfg

    def speak(self, *extra):
        """Run stage 1; returns (texts the voice was given, output)."""
        said = []

        class Voice:
            def __init__(self, *paths):
                pass

            def create(self, text, voice, speed, lang):
                said.append(text)
                noise = np.random.default_rng(len(text)).standard_normal(SR * 2)
                return (0.2 * noise).astype(np.float32), SR

        fake = types.ModuleType("kokoro_onnx")
        fake.Kokoro = Voice
        argv = ["stage1", "--guide-dir", str(self.guide), *extra]
        with mock.patch.dict(sys.modules, {"kokoro_onnx": fake}), \
                mock.patch.object(sys, "argv", argv):
            code, out = quiet(stage1_tts.main)
        self.assertEqual(code, 0, out)
        return said, out

    def inputs(self):
        cfg = load_config(self.guide)
        return artifacts.recording_inputs(self.guide, cfg, artifacts.resolve_scenes(self.guide, cfg))


def one(narration, **extra):
    return {"id": 1, "slug": "a", "narration": narration,
            "actions": [{"type": "assert_visible", "selector": "body"}], **extra}


class SubstitutionTests(unittest.TestCase):
    def said(self, text, entries):
        return pronunciation.substitute(text, entries)[0]

    def test_whole_terms_only_and_case_matters(self):
        entries = {"SKU": "skew", "US": "U S"}
        self.assertEqual(self.said("SKU, SKUs, MSKU and SKU's; tell us: US.", entries),
                         "skew, SKUs, MSKU and skew's; tell us: U S.")

    def test_longest_term_wins_and_nothing_is_substituted_twice(self):
        entries = {"SQL": "sequel", "SQL Server": "sequel server", "sequel": "WRONG"}
        self.assertEqual(self.said("SQL Server runs SQL.", entries),
                         "sequel server runs sequel.")

    def test_terms_with_punctuation(self):
        entries = {"C#": "C sharp", ".NET": "dot net", "CI/CD": "C I C D", "(beta)": "beta"}
        self.assertEqual(self.said("C# on .NET, not ASP.NET, with CI/CD (beta).", entries),
                         "C sharp on dot net, not ASP.NET, with C I C D beta.")

    def test_no_entries_leaves_the_text_alone(self):
        self.assertEqual(pronunciation.substitute("a  b\n c", {}), ("a  b\n c", set()))

    def test_invalid_dictionaries_are_refused(self):
        for bad, reason in ((["SKU"], "must be an object"), ({"": "x"}, "empty or has spaces"),
                            ({" SKU": "x"}, "empty or has spaces"),
                            ({"SKU": ""}, "non-empty string"), ({"SKU": "  "}, "non-empty string"),
                            ({"SKU": 1}, "non-empty string"), ({"SKU": None}, "non-empty string")):
            with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, reason):
                pronunciation.validate(bad, "here")
        self.assertEqual(pronunciation.validate({"_note": "why", "a": "b"}, "here"), {"a": "b"})


class SharedDictionaryTests(SpeakingGuide):
    def test_broken_or_missing_files_are_explained(self):
        self.dictionary.write_text("{nope", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "not valid UTF-8 JSON"):
            pronunciation.load_shared()
        self.dictionary.unlink()
        with self.assertRaisesRegex(SystemExit, "names a missing file"):
            pronunciation.load_shared()

    def test_byte_order_mark_is_accepted(self):
        self.dictionary.write_text('{"SKU": "skew"}', encoding="utf-8-sig")
        self.assertEqual(pronunciation.load_shared(), {"SKU": "skew"})

    def test_default_location_is_the_runtime_home_and_may_be_absent(self):
        with mock.patch.dict(os.environ, {"VIDEO_GUIDE_HOME": self._tmp.name}):
            del os.environ[pronunciation.ENV_VAR]
            self.assertEqual(pronunciation.shared_path(),
                             Path(self._tmp.name).resolve() / "pronunciation.json")
            self.dictionary.unlink()
            self.assertEqual(pronunciation.load_shared(), {})


class NarrationTests(SpeakingGuide):
    def test_the_voice_gets_substitutions_and_the_captions_do_not(self):
        cfg = self.guide_with([one("Add the SKU.")], pronunciation={"SKU": "skew"})
        said, out = self.speak()
        self.assertEqual(said, ["Add the skew."])
        self.assertIn("spoken as 'Add the skew.'", out)
        unit = artifacts.resolve_scenes(self.guide, cfg)[0]
        self.assertEqual((unit["text"], unit["speech"]), ("Add the SKU.", "Add the skew."))
        folder = self.guide / "scenes" / "01-a"
        self.assertEqual((folder / "narration.txt").read_text(encoding="utf-8").strip(),
                         "Add the skew.")
        meta = read(folder / "scene.json")
        self.assertEqual((meta["caption_text"], meta["spoken_text"]),
                         ("Add the SKU.", "Add the skew."))

    def test_later_layers_win_and_spoken_replaces_the_narration(self):
        self.share({"A": "shared", "B": "shared", "C": "shared", "D": "shared"})
        self.guide_with(
            [{"id": 1, "slug": "a", "pronunciation": {"C": "scene", "D": "scene"}, "beats": [
                {"narration": "A B C D.", "pronunciation": {"D": "beat"}},
                {"narration": "Shown words.", "spoken": "Said A instead."},
                {"narration": "A.", "pronunciation": {"A": "A"}}]}],
            pronunciation={"B": "guide", "C": "guide", "D": "guide"})
        said, _ = self.speak()
        self.assertEqual(said, ["shared guide scene beat.", "Said shared instead.", "A."])

    def test_a_guide_without_the_new_fields_is_unchanged(self):
        cfg = self.guide_with([one("Add the SKU.")])
        said, _ = self.speak()
        self.assertEqual(said, ["Add the SKU."])
        meta = read(self.guide / "scenes" / "01-a" / "scene.json")
        self.assertEqual(meta["text_hash"], text_hash("Add the SKU.", cfg["settings"]))
        self.assertEqual(self.inputs()["scenes"][0]["text"], "Add the SKU.")
        self.assertEqual(self.speak()[0], [], "unchanged narration was synthesized again")

    def test_audio_made_before_this_feature_stays_valid_whatever_is_shared(self):
        cfg = self.guide_with([one("Add the SKU.")])
        self.speak()
        meta_path = self.guide / "scenes" / "01-a" / "scene.json"
        meta = read(meta_path)
        for key in ("caption_text", "spoken_text", "shared_pronunciation"):
            del meta[key]  # exactly what an older stage 1 wrote
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        self.share({"SKU": "skew"})
        self.assertEqual(artifacts.resolve_scenes(self.guide, cfg)[0]["speech"], "Add the SKU.")

    def test_editing_the_shared_dictionary_only_takes_effect_in_stage_1(self):
        self.guide_with([one("Add the SKU.")])
        self.speak()
        before = self.inputs()
        self.share({"SKU": "skew", "unused": "x"})
        self.assertEqual(self.inputs(), before, "stages 2 and 3 must not be affected")
        said, out = self.speak()
        self.assertEqual(said, ["Add the skew."])
        self.assertIn("shared pronunciation dictionary changed", out)
        self.assertEqual(read(self.guide / "scenes" / "01-a" / "scene.json")
                         ["shared_pronunciation"], {"SKU": "skew"})
        self.assertNotEqual(self.inputs(), before)
        self.share({})  # removing it again is also left to stage 1
        self.assertEqual(self.inputs()["scenes"][0]["text"], "Add the skew.")

    def test_regenerating_one_scene_leaves_the_others_on_their_own_entries(self):
        self.guide_with([one("First SKU."), {**one("Second SKU."), "id": 2, "slug": "b"}])
        self.speak()
        self.share({"SKU": "skew"})
        said, _ = self.speak("--only-scene", "2", "--force")
        self.assertEqual(said, ["Second skew."])
        self.assertEqual([s["text"] for s in self.inputs()["scenes"]],
                         ["First SKU.", "Second skew."])

    def test_a_guide_dictionary_change_makes_the_audio_stale(self):
        self.guide_with([one("Add the SKU.")])
        self.speak()
        self.raw["pronunciation"] = {"SKU": "skew"}
        cfg = write_config(self.guide, self.raw)
        with self.assertRaisesRegex(SystemExit, "stale .*pronunciation"):
            artifacts.resolve_scenes(self.guide, cfg)

    def test_captions_alone_can_change_without_new_audio_or_recording(self):
        self.guide_with([one("Wait 5 s.", spoken="Wait five seconds.")])
        self.speak()
        before = self.inputs()
        self.raw["scenes"][0]["narration"] = "Please wait 5 s."
        write_config(self.guide, self.raw)
        self.assertEqual(self.inputs(), before)
        said, out = self.speak()
        self.assertEqual(said, [])
        self.assertIn("narration changed but `spoken` did not", out)
        self.assertNotIn("narration changed but", self.speak()[1], "warned twice")

    def test_bad_input_is_refused_before_any_audio_is_made(self):
        for scene, extra, reason in (
                (one("A.", spoken=""), {}, "`spoken` must be"),
                (one("A.", spoken="  "), {}, "`spoken` must be"),
                (one("A.", spoken=3), {}, "`spoken` must be"),
                (one("A.", pronunciation=["A"]), {}, "must be an object"),
                (one("A."), {"pronunciation": {"A": ""}}, "non-empty string"),
                ({"id": 1, "slug": "a", "spoken": "x", "beats": [{"narration": "A."}]}, {},
                 "beside them")):
            with self.subTest(reason=reason, scene=scene):
                self.guide_with([scene], **extra)
                with self.assertRaisesRegex(SystemExit, reason):
                    self.speak()
                self.assertFalse((self.guide / "scenes").exists())

    def test_a_sentence_check_looks_at_what_is_spoken(self):
        units = [{"name": "a", "text": "Shown.", "spoken": "said without an end"},
                 {"name": "b", "text": "Shown.", "spoken": None}]
        self.assertEqual(len(artifacts.incomplete_sentences(units)), 1)


class MisspelledFieldTests(SpeakingGuide):
    def test_near_misses_are_refused_at_every_level_before_any_audio(self):
        action = {"type": "assert_visible", "selector": "body"}
        cases = [(one("A.", **{key: {"A": "a"}}), {}, "did you mean `pronunciation`")
                 for key in ("pronounciation", "pronuncation", "pronunciations",
                             "Pronunciation", "pronunication")]
        cases += [(one("A.", **{key: "x"}), {}, "did you mean `spoken`")
                  for key in ("spokne", "Spoken", "spoke", "spokin")]
        cases += [
            (one("A."), {"pronounciation": {}}, "did you mean `pronunciation`"),
            (one("A."), {"spoken": "x"}, "belongs on a scene or beat"),
            (one("A."), {"settings": {"pronunciation": {}}}, "belongs on a guide"),
            ({"id": 1, "slug": "a", "beats": [{"narration": "A.", "spokne": "x"}]}, {},
             "did you mean `spoken`"),
            (one("A.", actions=[{**action, "spoken": "x"}]), {}, "has no effect there")]
        for scene, extra, reason in cases:
            with self.subTest(scene=scene, extra=extra):
                self.guide_with([scene], **extra)
                with self.assertRaisesRegex(SystemExit, reason):
                    self.speak()
                self.assertFalse((self.guide / "scenes").exists())

    def test_other_annotation_keys_stay_free(self):
        keys = ("purpose", "test_data", "permissions", "expected_outcome", "token", "broken",
                "open", "speaker", "pronunciation_note", "_spoken", "notes", "description")
        self.guide_with([one("A.", **{k: "x" for k in keys})], **{"_note": "x", "author": "x"})
        self.assertEqual(self.speak()[0], ["A."])


class CueTests(unittest.TestCase):
    CLIP = 0.3 * np.ones(SR * 4, dtype=np.float32)  # no pauses to snap to

    def cues(self, **scene):
        scene = {"name": "a", "text": "Add SKU. Then save it.", "spoken": None, **scene}
        plan = {"beats": [{"start_s": 0.0}]}
        return compose.build_cues([scene], [self.CLIP], plan, SR, 0.0, 42)

    def test_captions_show_the_written_words(self):
        cues = self.cues(entries={"SKU": "stock keeping unit"})
        self.assertEqual([c["text"] for c in cues], ["Add SKU.", "Then save it."])

    def test_cue_timing_follows_how_long_the_words_take_to_say(self):
        plain, longer = self.cues(entries={}), self.cues(entries={"SKU": "stock keeping unit"})
        self.assertGreater(longer[0]["end_s"], plain[0]["end_s"] + 0.5)
        self.assertEqual(plain, self.cues(), "no dictionary must time cues as before")

    def test_default_weights_are_the_cue_lengths(self):
        cues = ["a" * 10, "b" * 30]
        self.assertEqual(presentation.cue_times(self.CLIP, SR, cues),
                         presentation.cue_times(self.CLIP, SR, cues, [10, 30]))


PAGE = b"""<!doctype html><html><body style="margin:0;background:#fff">
<h1 id=title>SKU list</h1></body></html>"""


class NarrationPipelineTests(SpeakingGuide):
    """Stage 1 with the stand-in voice, then a real recording and assembly."""

    def test_neither_subtitle_output_contains_substitutions(self):
        url, _ = serve(self.addCleanup, PAGE)
        self.guide_with(
            [one("This is the SKU list.", actions=[{"type": "assert_visible",
                                                     "selector": "#title"}])],
            target={"type": "url", "url": url}, read_only=True,
            pronunciation={"SKU": "skew"}, settings={"width": 640, "height": 360,
                                                     "subtitles": True})
        self.speak()
        for script in ("stage2_record.py", "stage3_assemble.py"):
            r = run_script(script, "--guide-dir", self.guide)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        srt = self.guide / "artifacts" / "subtitles.srt"
        self.assertIn("This is the SKU list.", srt.read_text(encoding="utf-8"))
        self.assertNotIn("skew", srt.read_text(encoding="utf-8"))

        self.raw["presentation"] = {"subtitles": {"font_size": 14}}
        write_config(self.guide, self.raw)
        r = run_script("stage3_assemble.py", "--guide-dir", self.guide, "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = (self.guide / "guide.srt").read_text(encoding="utf-8")
        self.assertIn("This is the SKU list.", text)
        self.assertNotIn("skew", text)


class TemplateTests(TempGuide):
    def test_the_example_dictionary_and_demo_config_are_valid(self):
        entries = pronunciation.validate(read(TEMPLATES / "pronunciation.example.json"), "example")
        self.assertTrue(entries)
        raw = read(TEMPLATES / "pronunciation-demo.config.json")
        units = artifacts.planned_units(self.guide, raw)
        said = [pronunciation.speech_for(u, {})[0] for u in units]
        self.assertTrue(any(s != u["text"] for s, u in zip(said, units)))
        self.assertEqual(artifacts.incomplete_sentences(units), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
