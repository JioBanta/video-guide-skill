"""Stage 1 (separate process): Kokoro CPU narration -> per-scene WAVs.

Per-scene artifacts: scenes/<NN>-<slug>/{narration.txt, narration.wav, scene.json}.
A scene is re-synthesized only when the text given to the voice, or voice/speed/
lang, changed (or --force, or --only-scene selects it); otherwise the existing WAV
is reused (resumability). That text is the narration after pronunciation
substitutions (pronunciation.py); captions keep the narration as written.
Requires storyboard approval in guide-config.json.
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("OMP_NUM_THREADS", "2")  # before onnxruntime import; best-effort

import numpy as np
import soundfile as sf

from artifacts import file_sha256, incomplete_sentences, planned_units
from guide_config import load_config, require_approved, text_hash
from measure import PeakSampler
from pronunciation import load_shared, speech_for
from runtime import model_paths, safe_console
from timing import scene_windows


def parse_args():
    p = argparse.ArgumentParser(description="Stage 1: narration generation")
    p.add_argument("--guide-dir", required=True)
    p.add_argument("--config", default=None)
    p.add_argument("--only-scene", default=None,
                   help="comma-separated scene ids to regenerate, e.g. 2 or 1,3")
    p.add_argument("--force", action="store_true", help="re-synthesize selected/all scenes")
    return p.parse_args()


def main():
    safe_console()
    args = parse_args()
    t0 = time.monotonic()
    sampler = PeakSampler().start()
    cfg = load_config(args.guide_dir, args.config)
    require_approved(cfg, "tts")
    st = cfg["settings"]
    scenes = cfg.get("scenes") or []
    if not scenes:
        raise SystemExit("ERROR: guide-config.json has no scenes")
    only = None
    if args.only_scene:
        only = {int(x) for x in args.only_scene.split(",") if x.strip()}
    print(f"[stage1] python {sys.version.split()[0]} guide={args.guide_dir} "
          f"voice={st['voice']} speed={st['speed']}")

    units = planned_units(args.guide_dir, cfg)
    for warning in incomplete_sentences(units):
        print(f"[stage1] WARNING: {warning}")
    shared = load_shared()
    model_path, voices_path = model_paths()
    results = []
    durations = []
    synth_total = 0.0
    audio_total = 0.0
    kokoro = None

    for unit in units:
        sid = int(unit["id"])
        caption = unit["text"]
        if not caption:
            raise SystemExit(f"ERROR: scene {sid} ({unit['name']}) has no narration text")
        sdir = unit["dir"]
        sdir.mkdir(parents=True, exist_ok=True)
        txt_path = sdir / "narration.txt"
        wav_path = sdir / "narration.wav"
        meta_path = sdir / "scene.json"

        old_text = txt_path.read_text(encoding="utf-8").strip() if txt_path.exists() else None
        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                meta = {}
        selected = only is None or sid in only
        # a clip that was not selected keeps the shared entries it was made with
        speech, used = speech_for(unit, shared if selected
                                  else meta.get("shared_pronunciation") or {})
        digest = text_hash(speech, st)
        needs = (args.force and selected) or not wav_path.exists() \
            or meta.get("text_hash") != digest or old_text != speech \
            or meta.get("audio_sha256") not in (None, file_sha256(wav_path))
        if needs and not selected and only is not None:
            raise SystemExit(
                f"ERROR: scene {sid} audio missing/stale but not selected; "
                f"run full stage 1 or include it in --only-scene")
        if needs and not selected:
            raise SystemExit(f"ERROR: scene {sid} audio missing/stale; run stage 1")

        synth_s = 0.0
        cached = not needs
        if needs and meta.get("text_hash") not in (None, digest) and meta.get("text_hash") == \
                text_hash(speech_for(unit, meta.get("shared_pronunciation") or {})[0], st):
            print(f"[stage1] scene {sid} ({unit['name']}): the shared pronunciation dictionary "
                  f"changed how this is spoken; a recording made with the old audio must be redone")
        if unit["spoken"] and old_text == speech and meta.get("caption_text") not in (None, caption):
            print(f"[stage1] WARNING: {unit['name']}: the narration changed but `spoken` did not; "
                  f"check that the captions and the voice still say the same")
        if speech != caption:
            print(f"[stage1] scene {sid} ({unit['name']}): spoken as {speech!r}")
        if needs:
            if kokoro is None:
                import onnxruntime as ort
                assert "CPUExecutionProvider" in ort.get_available_providers(), \
                    "CPUExecutionProvider not available in onnxruntime"
                from kokoro_onnx import Kokoro
                t_load = time.monotonic()
                kokoro = Kokoro(str(model_path), str(voices_path))
                print(f"[stage1] Kokoro loaded in {time.monotonic()-t_load:.1f}s "
                      f"(CPU) model={model_path.name}")
            t = time.monotonic()
            samples, sr = kokoro.create(speech, voice=st["voice"],
                                        speed=float(st["speed"]), lang=st["lang"])
            synth_s = time.monotonic() - t
            synth_total += synth_s
            x = np.asarray(samples, dtype=np.float32).reshape(-1)
            sf.write(str(wav_path), x, sr, subtype="PCM_16")
            rms = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
            peak = float(np.max(np.abs(x))) if len(x) else 0.0
            meta = {"id": sid, "text_hash": digest, "voice": st["voice"],
                    "speed": st["speed"], "lang": st["lang"], "sample_rate": sr,
                    "rms": round(rms, 4), "peak": round(peak, 4),
                    "clipping": bool(peak >= 0.999), "synth_s": round(synth_s, 2),
                    "cached": False}
            print(f"[stage1] scene {sid}: synthesized in {synth_s:.1f}s rms={rms:.3f} peak={peak:.3f}")
        txt_path.write_text(speech + "\n", encoding="utf-8")

        info = sf.info(str(wav_path))
        dur = info.frames / info.samplerate
        durations.append(dur)
        audio_total += dur
        meta.update({"id": sid, "scene_dir": sdir.name, "duration_s": round(dur, 3),
                     "audio_sha256": file_sha256(wav_path),
                     "narration_file": "narration.wav", "text_file": "narration.txt",
                     "caption_text": caption, "spoken_text": speech,
                     "shared_pronunciation": used,
                     "cached": cached})
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        results.append(meta)

    windows, total = scene_windows(durations, st["lead_in_s"], st["pad_s"], st["tail_s"])
    artifacts = os.path.join(args.guide_dir, "artifacts")
    os.makedirs(artifacts, exist_ok=True)
    out = {"stage": 1, "name": "tts", "voice": st["voice"], "speed": st["speed"],
           "synth_total_s": round(synth_total, 2), "audio_total_s": round(audio_total, 3),
           "rtf": round(synth_total / audio_total, 3) if audio_total and synth_total else None,
           "predicted_duration_s": round(total, 3),
           "scene_windows_s": [[round(a, 3), round(b, 3)] for a, b in windows],
           "scenes": results}
    with open(os.path.join(artifacts, "measurements_stage1.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    peak_mb = sampler.stop()
    wall = round(time.monotonic() - t0, 2)
    out.update({"wall_s": wall, "peak_rss_mb": peak_mb})
    with open(os.path.join(artifacts, "measurements_stage1.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"[stage1] DONE wall={wall}s peak_rss={peak_mb}MB audio={audio_total:.2f}s "
          f"predicted_total={total:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
