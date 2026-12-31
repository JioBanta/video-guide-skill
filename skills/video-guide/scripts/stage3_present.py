"""Stage 3 for guides with a `presentation` block: compose, encode once, verify.

The clean recording and narration are only read, so changing presentation
settings means re-running this stage, not recording or synthesizing again.
"""
import json
import shutil
import subprocess
import time

import numpy as np
import soundfile as sf

from compose import Composer, build_cues, match_recording, render
from stage3_assemble import FFMPEG, probe, sync_table
from sync import (audio_lag_s, changed_frames, decode_audio, iter_frames, marker_runs,
                  measure_timeline)
from timing import picture_changed, srt_timestamp


def write_srt(path, cues):
    path.write_text("\n".join(
        f"{i}\n{srt_timestamp(c['start_s'])} --> {srt_timestamp(c['end_s'])}\n{c['text']}\n"
        for i, c in enumerate(cues, 1)), encoding="utf-8")


def qa_points(composer, cues, intro_s, demo_s, total_s):
    """Moments worth looking at, named for what they should show."""
    points = []
    if intro_s:
        points.append(("qa_intro", intro_s * 0.6))
    for i, w in enumerate(composer.windows, 1):
        kind = "zoom" if w["zoom"] else "highlight"
        points.append((f"qa_{kind}_{i}", intro_s + (w["arrive"] + w["end"]) / 2))
    if composer.clicks:
        points.append(("qa_click", intro_s + composer.clicks[0]["t"] + 0.15))
    for i, k in enumerate(composer.shortcuts, 1):
        points.append((f"qa_keys_{i}", intro_s + (k["start"] + min(k["end"], demo_s)) / 2))
    for i, t in enumerate(composer.transitions, 1):
        points.append((f"qa_transition_{i}", intro_s + t + 0.07))
    if cues:
        longest = max(cues, key=lambda c: len(c["text"]))
        points.append(("qa_subtitle", (longest["start_s"] + longest["end_s"]) / 2))
    points.append(("qa_final_result", intro_s + demo_s - 0.5))
    if total_s > intro_s + demo_s:
        points.append(("qa_outro", (intro_s + demo_s + total_s) / 2))
    return points


def present(guide_dir, cfg, pres, scenes, s2, mp4, sampler, began):
    artifacts = guide_dir / "artifacts"
    st, plan, slug = cfg["settings"], s2["plan"], guide_dir.name
    fps = int(st["fps"])
    if "track" not in plan:
        raise SystemExit("ERROR: this recording has no pointer or element data; re-record "
                         "stage 2 with --force to use presentation effects")
    recording = artifacts / "recording.webm"
    timeline = measure_timeline(recording, fps, s2["end_marker_wall_s"])
    offset, cuts, demo_n = timeline["offset_frames"], plan["cuts_frames"], plan["total_frames"]

    clips, sr = [], None
    for scene in scenes:
        data, sr = sf.read(str(scene["wav"]))
        clips.append(np.asarray(data, dtype=np.float32).reshape(-1))
    intro_n = int(round(float(pres["intro"]["seconds"]) * fps)) if pres["intro"]["enabled"] else 0
    outro_n = int(round(float(pres["outro"]["seconds"]) * fps)) if pres["outro"]["enabled"] else 0
    intro_s, demo_s = intro_n / fps, demo_n / fps
    total_s = (intro_n + demo_n + outro_n) / fps

    narration = np.zeros(int(round(total_s * sr)), dtype=np.float32)
    previous_end = 0
    for clip, beat in zip(clips, plan["beats"]):
        a = int(round((intro_s + beat["start_s"]) * sr))
        if a < previous_end or a + len(clip) > int(round((intro_s + demo_s) * sr)):
            raise SystemExit("ERROR: narration clips overlap or run past the video; "
                             "re-record stage 2")
        narration[a:a + len(clip)] = clip
        previous_end = a + len(clip)
    narration_path = artifacts / "narration.wav"
    sf.write(str(narration_path), narration, sr, subtype="PCM_16")

    width, height = int(st["width"]), int(st["height"])
    composer = Composer(cfg, pres, plan, scenes, width, height, fps)
    cues = build_cues(scenes, clips, plan, sr, intro_s, int(pres["subtitles"]["max_chars"]))
    srt = artifacts / "subtitles.srt"
    write_srt(srt, cues)

    tmp = artifacts / f"{slug}.tmp.mp4"
    started = time.monotonic()
    captions = [(c["start_s"] - intro_s, c["end_s"] - intro_s, c["text"]) for c in cues]
    reference = render(tmp, recording, narration_path, composer, captions, offset, intro_n,
                       outro_n, st)
    compose_s = round(time.monotonic() - started, 2)
    print(f"[stage3] composed {total_s:.2f}s (intro {intro_s}s, demo {demo_s:.2f}s, outro "
          f"{outro_n / fps}s) in {compose_s}s")

    qa = {}
    for stale in artifacts.glob("qa_*.png"):
        stale.unlink()
    for label, t in qa_points(composer, cues, intro_s, demo_s, total_s):
        out = artifacts / f"{label}.png"
        subprocess.run([FFMPEG, "-y", "-ss", f"{t:.2f}", "-i", str(tmp), "-frames:v", "1",
                        str(out)], capture_output=True)
        qa[out.name] = {"at_s": round(t, 2), "exists": out.is_file()}

    # --- verification ---
    info = probe(tmp)
    difference, lag, measurable = match_recording(tmp, reference, fps)
    source = np.array(list(iter_frames(recording, fps, (160, 90), "gray")))
    kept = np.ones(len(source) - offset, dtype=bool)
    for a, b in cuts:
        kept[a:b] = False
    changed = changed_frames(source[offset:][kept][:demo_n])
    changed_in_cut = [round(a / fps, 2) for a, b in cuts
                      if any(picture_changed(source[offset + a - 1], source[offset + n], 80)
                             for n in range(a, b))]
    sync, cut_actions = sync_table(scenes, plan, changed, fps)
    video_s = sum(1 for _ in iter_frames(tmp, fps, (64, 36))) / fps
    decoded = decode_audio(tmp, sr)
    a_lag = audio_lag_s(decoded, decode_audio(narration_path, sr), sr)
    speech_end = previous_end / sr
    spoken = {c["unit"] for c in cues}
    checks = {
        "duration_in_expected_range": abs(video_s - total_s) <= 1.5 / fps,
        "narration_not_truncated": len(decoded) / sr >= total_s - 0.05,
        "clock_drift_within_250ms": abs(timeline["clock_drift_s"]) <= 0.25,
        "no_preroll_or_marker_in_mp4": not marker_runs(tmp, fps)[0],
        "video_matches_recording": difference is not None and difference < 6.0,
        "video_aligned_with_recording": lag is not None and (not measurable or abs(lag) <= 1),
        "audio_aligned_with_narration": abs(a_lag) <= 0.05,
        "h264_and_aac_streams": any("h264" in x for x in info.get("streams", []))
        and any("aac" in x for x in info.get("streams", [])),
        "narration_follows_actions": all(x["follows_narration"] for x in sync),
        "only_unchanging_frames_cut": not changed_in_cut,
        "no_action_cut": not cut_actions,
        "subtitles_cover_narration_in_order": spoken == {s["name"] for s in scenes}
        and all(c["end_s"] > c["start_s"] >= intro_s for c in cues)
        and all(a["end_s"] <= b["start_s"] for a, b in zip(cues, cues[1:]))
        and (not cues or cues[-1]["end_s"] <= intro_s + demo_s + 0.35),
        "narration_ends_before_video_ends": speech_end <= intro_s + demo_s + 0.001,
        "zoom_targets_stay_in_view": not composer.zoomed_out_of_view,
    }
    checks = {k: bool(v) for k, v in checks.items()}
    failed = [k for k, ok in checks.items() if not ok]
    checks.update({
        "no_clipping": all(not s["meta"].get("clipping") for s in scenes),
        "all_segments_audible": all((s["meta"].get("rms") or 0) > 0.01 for s in scenes),
        "qa_frames_extracted": all(v["exists"] for v in qa.values()),
    })
    srt_out = None
    if failed:
        output = artifacts / f"{slug}.rejected.mp4"
        shutil.move(str(tmp), str(output))
    else:
        output = mp4
        shutil.move(str(tmp), str(mp4))
        if pres["subtitles"]["srt"]:
            srt_out = mp4.with_suffix(".srt")
            shutil.copy2(srt, srt_out)
    info["file"] = str(output)

    peak_mb = sampler.stop()
    wall = round(time.monotonic() - began, 2)
    fastest = max((len(c["text"].replace("\n", " ")) / (c["end_s"] - c["start_s"])
                   for c in cues), default=0)
    meas = {
        "stage": 3, "name": "assemble", "status": "failed" if failed else "ok",
        "failed_checks": failed, "checks": checks, "timeline": timeline,
        "wall_s": wall, "compose_encode_s": compose_s, "peak_rss_mb": peak_mb,
        "mp4": str(output), "mp4_bytes": output.stat().st_size, "mp4_info": info,
        "srt": str(srt_out) if srt_out else None,
        "duration_s": round(total_s, 3), "intro_s": intro_s, "demo_s": round(demo_s, 3),
        "outro_s": outro_n / fps, "loading_cut_s": plan["cut_s"],
        "video_difference_p95": difference, "video_lag_frames": lag,
        "video_lag_measurable": measurable, "audio_lag_s": round(a_lag, 4),
        "subtitles": cues, "fastest_subtitle_chars_per_s": round(fastest, 1),
        "focus": composer.windows, "focus_notes": composer.notes,
        "camera_keys": composer.keys, "transitions_s": composer.transitions,
        "shortcuts": composer.shortcuts,
        "sync": sync, "qa_frames": qa,
        "manual_review_required": [
            "Listen to narration for pronunciation and natural pacing",
            "Watch that each spoken step matches what is on screen (checks measure timing, "
            "not meaning)",
            "Judge whether zoom, highlight and pointer movement help rather than distract"],
    }
    (artifacts / "measurements_stage3.json").write_text(json.dumps(meas, indent=2),
                                                        encoding="utf-8")
    print(f"[stage3] DONE wall={wall}s peak_rss={peak_mb}MB mp4={video_s:.2f}s")
    print(f"[stage3] checks={checks}")
    for note in composer.notes:
        print(f"[stage3] note: {note}")
    if failed:
        print(f"[stage3] FAILED checks={failed}; final MP4 not written (see {output})")
        if failed == ["zoom_targets_stay_in_view"]:
            print("[stage3] only an optional effect failed and the recording is fine: set "
                  "presentation.zoom to false and re-run --stages 3 --force")
        return 1
    print(f"[stage3] final MP4: {mp4}")
    return 0
