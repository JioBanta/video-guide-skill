"""Stage 3 (separate process): narration track + FFmpeg encode + verification.

Output: <guide-dir>/<guide-slug>.mp4 (H.264/AAC). Intermediates in artifacts/.
Optional subtitles: settings.subtitles=true embeds an SRT from scene windows.
The recording is cut at timeline zero as measured from its own sync markers,
loses the unchanging loading frames listed in the stage 2 plan, and ends at the
planned length (no -shortest). Narration clips are placed where each scene or
beat actually starts; they are never stretched or trimmed. The MP4 is encoded to a temp file and
moved into place only if the timing checks pass; otherwise it is kept as
artifacts/<slug>.rejected.mp4 and any earlier final MP4 is left alone.
Requires --force to overwrite.
"""
import argparse
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import soundfile as sf

from artifacts import check_recording, resolve_scenes
from guide_config import load_config
from presentation import resolve
from measure import PeakSampler
from runtime import safe_console
from stage2_record import LAG_TOLERANCE_S, VISIBLE
from sync import (audio_lag_s, best_lag, changed_frames, decode_audio, iter_frames,
                  marker_runs, measure_timeline)
from timing import picture_changed, srt_timestamp

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def probe(path):
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)],
                       capture_output=True, text=True)
    err = r.stderr
    info = {"file": str(path)}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if m:
        info["duration_s"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60
                                    + float(m.group(3)), 3)
    info["streams"] = [ln.strip() for ln in err.splitlines() if ln.strip().startswith("Stream")]
    return info


def sync_table(scenes, plan, changed, fps):
    """Each action on the final timeline, against the sentence that describes it."""
    cuts = plan["cuts_frames"]
    by_name = {s["name"]: (b["start_s"], b["start_s"] + b["duration_s"])
               for s, b in zip(scenes, plan["beats"])}
    sync, cut_actions = [], []
    for a in plan["actions"]:
        start, end = by_name[a["unit"]]
        v_start, v_end = a["final_start_s"], a["final_end_s"]
        visible = a["type"] in VISIBLE
        inside = not visible or (start - 0.1 <= v_start <= end + LAG_TOLERANCE_S)
        first, stop = max(int(v_start * fps) - 2, 0), int((v_end + 1.0) * fps) + 1
        hits = np.flatnonzero(changed[first:stop])
        raw_start, raw_end = a["start_s"] * fps, a["t_s"] * fps
        if visible and any(x + 1 < raw_end and raw_start + 1 < y for x, y in cuts):
            cut_actions.append(f"{a['unit']} {a['type']}")
        sync.append({**{k: v for k, v in a.items() if k != "boxes"}, "narration_window_s": [round(start, 2), round(end, 2)],
                     "observed_change_s": round((first + int(hits[0])) / fps, 2) if len(hits) else None,
                     "follows_narration": bool(inside),
                     "drift_s": round(v_start - start, 2) if v_start < start else
                     round(v_start - end, 2) if v_start > end else 0.0})
    return sync, cut_actions


def parse_args():
    p = argparse.ArgumentParser(description="Stage 3: assembly and verification")
    p.add_argument("--guide-dir", required=True)
    p.add_argument("--config", default=None)
    p.add_argument("--force", action="store_true", help="overwrite existing final MP4")
    return p.parse_args()


def main():
    safe_console()
    args = parse_args()
    guide_dir = Path(args.guide_dir)
    artifacts = guide_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    cfg = load_config(guide_dir, args.config)
    st = cfg["settings"]
    slug = guide_dir.name
    mp4 = guide_dir / f"{slug}.mp4"
    if mp4.exists() and not args.force:
        raise SystemExit(f"ERROR: final MP4 exists: {mp4} (use --force to overwrite)")

    t0 = time.monotonic()
    sampler = PeakSampler().start()

    # --- current scene audio; refuse a missing or stale recording ---
    scenes = resolve_scenes(guide_dir, cfg)
    s2, problems = check_recording(guide_dir, cfg)
    if problems:
        raise SystemExit("ERROR: recording rejected:\n  - " + "\n  - ".join(problems)
                         + "\nRe-record stage 2 with --force.")
    pres = resolve(cfg)
    if pres:
        from stage3_present import present
        return present(guide_dir, cfg, pres, scenes, s2, mp4, sampler, t0)
    plan = s2["plan"]
    beats = plan["beats"]
    parts, metas = [], []
    sr = None
    for scene in scenes:
        data, sr = sf.read(str(scene["wav"]))
        parts.append(np.asarray(data, dtype=np.float32).reshape(-1))
        metas.append(scene["meta"])
    fps = int(st["fps"])
    total_frames = plan["total_frames"]
    windows = [(b["start_s"], b["start_s"] + b["duration_s"]) for b in beats]

    # --- narration track in artifacts/ ---
    narration = np.zeros(int(round(total_frames / fps * sr)), dtype=np.float32)
    previous_end = 0
    for part, (start, _) in zip(parts, windows):
        a = int(round(start * sr))
        if a < previous_end or a + len(part) > len(narration):
            raise SystemExit("ERROR: narration clips overlap or run past the video; "
                             "re-record stage 2")
        narration[a:a + len(part)] = part
        previous_end = a + len(part)
    narration_path = artifacts / "narration.wav"
    sf.write(str(narration_path), narration, sr, subtype="PCM_16")
    narration_s = len(narration) / sr
    print(f"[stage3] narration.wav {narration_s:.2f}s ({len(parts)} clips)")

    # --- optional subtitles (from measured scene windows) ---
    srt_path = None
    if st.get("subtitles"):
        srt_path = artifacts / "subtitles.srt"
        lines = []
        for i, scene in enumerate(scenes):
            start, end = windows[i]
            lines.append(f"{i+1}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n"
                         f"{scene['text']}\n")
        srt_path.write_text("\n".join(lines), encoding="utf-8")
        print(f"[stage3] subtitles.srt written ({len(scenes)} cues)")

    recording = artifacts / "recording.webm"
    # Re-measured from the video here; the stored offset is not trusted.
    timeline = measure_timeline(recording, fps, s2["end_marker_wall_s"])
    offset = timeline["offset_frames"]
    cuts = plan["cuts_frames"]
    cut_frames = sum(b - a for a, b in cuts)
    covered_s = (timeline["total_frames"] - offset - cut_frames) / fps
    if covered_s < narration_s - 0.5 / fps:
        raise SystemExit(f"ERROR: recording has {covered_s:.2f}s after timeline zero but "
                         f"the plan needs {narration_s:.2f}s; refusing to truncate")
    keep = f"fps={fps},trim=start_frame={offset},setpts=PTS-STARTPTS"
    if cuts:
        removed = "+".join(f"between(n,{a},{b - 1})" for a, b in cuts)
        keep += f",select='not({removed})',setpts=N/({fps}*TB)"
    tmp_mp4 = artifacts / f"{slug}.tmp.mp4"
    cmd = [FFMPEG, "-y", "-i", str(recording), "-i", str(narration_path)]
    if srt_path:
        cmd += ["-i", str(srt_path)]
    cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    if srt_path:
        cmd += ["-map", "2:s:0"]
    cmd += ["-vf", f"{keep},format=yuv420p",
            "-c:v", "libx264", "-preset", str(st["preset"]), "-crf", str(st["crf"]),
            "-c:a", "aac", "-b:a", "128k"]
    if srt_path:
        cmd += ["-c:s", "mov_text"]
    cmd += ["-r", str(fps), "-t", f"{narration_s:.3f}", "-movflags", "+faststart", str(tmp_mp4)]

    t_enc = time.monotonic()
    r = subprocess.run(cmd, capture_output=True, text=True)
    encode_s = round(time.monotonic() - t_enc, 2)
    (artifacts / "ffmpeg_encode.log").write_text(r.stderr, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(f"ERROR: ffmpeg failed rc={r.returncode}; see artifacts/ffmpeg_encode.log")
    print(f"[stage3] encode done in {encode_s}s (cut {timeline['video_offset_s']}s pre-roll)")

    # --- QA frames: midpoint of the first and last narration, and the final picture ---
    qa = {}
    last = len(scenes) - 1
    for label, t in ((f"qa_scene01_first", sum(windows[0]) / 2),
                     (f"qa_scene{last+1:02d}_last", sum(windows[last]) / 2),
                     ("qa_final", narration_s - 2 / fps)):
        out = artifacts / f"{label}.png"
        subprocess.run([FFMPEG, "-y", "-ss", str(round(t, 2)), "-i", str(tmp_mp4),
                        "-frames:v", "1", str(out)], capture_output=True, text=True)
        qa[out.name] = {"at_s": round(t, 2), "exists": out.is_file()}

    # --- verification against the assembled file ---
    mp4_info = probe(tmp_mp4)
    rec_info = probe(recording)
    size = (160, 90)
    final = np.array(list(iter_frames(tmp_mp4, fps, size, "gray")))
    source = np.array(list(iter_frames(recording, fps, size, "gray")))
    kept = np.ones(len(source) - offset, dtype=bool)
    for a, b in cuts:
        kept[a:b] = False
    lag, lag_measurable = best_lag(final, source[offset:][kept], 0, max_lag=2 * fps)
    # Independent check that only unchanging frames were removed.
    changed_in_cut = [round((a) / fps, 2) for a, b in cuts
                      if any(picture_changed(source[offset + a - 1], source[offset + n], 80)
                             for n in range(a, b))]
    changed = changed_frames(final)
    marker_left = marker_runs(tmp_mp4, fps)[0]
    decoded = decode_audio(tmp_mp4, sr)
    a_lag = audio_lag_s(decoded, decode_audio(narration_path, sr), sr)
    video_s = len(final) / fps

    sync, cut_actions = sync_table(scenes, plan, changed, fps)
    sync_available = True
    checks = {
        "duration_in_expected_range": bool(abs(video_s - narration_s) <= 1.5 / fps),
        "narration_not_truncated": bool(len(decoded) / sr >= narration_s - 0.05),
        "recording_covers_narration": bool(covered_s >= narration_s),
        "clock_drift_within_250ms": bool(abs(timeline["clock_drift_s"]) <= 0.25),
        "no_preroll_or_marker_in_mp4": not marker_left,
        "video_aligned_with_recording": lag is not None and (not lag_measurable or abs(lag) <= 1),
        "audio_aligned_with_narration": bool(abs(a_lag) <= 0.05),
        "h264_and_aac_streams": any("h264" in s for s in mp4_info.get("streams", []))
        and any("aac" in s for s in mp4_info.get("streams", [])),
        "narration_follows_actions": all(s["follows_narration"] for s in sync),
        "only_unchanging_frames_cut": not changed_in_cut,
        "no_action_cut": not cut_actions,
    }
    if srt_path:
        checks["subtitle_stream_present"] = any("Subtitle" in s or "mov_text" in s
                                                or "tx3g" in s for s in mp4_info.get("streams", []))
    failed = [k for k, ok in checks.items() if not ok]
    # Reported, but not blocking.
    checks.update({
        "no_clipping": all(not m.get("clipping") for m in metas),
        "all_segments_audible": all((m.get("rms") or 0) > 0.01 for m in metas),
        "qa_frames_extracted": all(v["exists"] for v in qa.values()),
    })
    if failed:
        rejected = artifacts / f"{slug}.rejected.mp4"
        shutil.move(str(tmp_mp4), str(rejected))
        output = rejected
    else:
        shutil.move(str(tmp_mp4), str(mp4))
        output = mp4
    mp4_info["file"] = str(output)

    peak_mb = sampler.stop()
    wall = round(time.monotonic() - t0, 2)
    meas = {"stage": 3, "name": "assemble", "status": "failed" if failed else "ok",
            "failed_checks": failed, "timeline": timeline,
            "loading_cut_s": plan["cut_s"], "narration_starts_s": [b["start_s"] for b in beats],
            "video_s": round(video_s, 3), "video_lag_frames": lag,
            "video_lag_measurable": lag_measurable, "audio_lag_s": round(a_lag, 4),
            "wall_s": wall, "peak_rss_mb": peak_mb,
            "encode_s": encode_s, "narration_s": round(narration_s, 3),
            "expected_duration_s": plan["total_s"],
            "ffmpeg": FFMPEG, "mp4": str(output), "mp4_bytes": output.stat().st_size,
            "mp4_info": mp4_info, "recording_info": rec_info, "qa_frames": qa,
            "sync_available": sync_available, "sync": sync, "checks": checks,
            "manual_review_required": [
                "Listen to narration for pronunciation/naturalness",
                "Watch that each spoken step matches what is on screen (automated checks "
                "measure timing, not meaning)",
                "Play video to judge mouse-motion smoothness and action timing feel"]}
    (artifacts / "measurements_stage3.json").write_text(
        json.dumps(meas, indent=2), encoding="utf-8")
    print(f"[stage3] DONE wall={wall}s peak_rss={peak_mb}MB mp4={mp4_info.get('duration_s')}s")
    print(f"[stage3] checks={checks}")
    for s in sync:
        print(f"[stage3] sync {s['unit']:<24} {s['type']:<14} t={s['final_start_s']:.2f}s "
              f"narration={s['narration_window_s']} ok={s['follows_narration']} "
              f"visible_change={s['observed_change_s']}")
    if failed:
        print(f"[stage3] FAILED checks={failed}; final MP4 not written (see {output})")
        return 1
    print(f"[stage3] final MP4: {mp4}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
