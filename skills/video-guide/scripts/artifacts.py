"""Scene artifact resolution and recording validity.

Artifacts are resolved only through the current config's exact scene directory
names. Folders left over from renamed or removed scenes are ignored, never read
and never deleted.
"""
import hashlib
import json
from pathlib import Path

import soundfile as sf

from guide_config import (DEFAULT_BROWSER, browser_settings, narration_text, scene_dir,
                          text_hash)
from pronunciation import check_field_names, speech_for, validate

RECORDER_VERSION = 3
_SETTING_KEYS = ("width", "height", "fps", "voice", "speed", "lang",
                 "lead_in_s", "pad_s", "tail_s", "max_loading_s", "max_load_s",
                 "max_overrun_s", "result_hold_s")


class ArtifactError(SystemExit):
    pass


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def planned_units(guide_dir, cfg):
    """Narration units in order: one per scene, or one per entry of a scene's `beats`.

    A beat is one sentence with the actions it describes; its audio starts when
    its own first target is ready. Ids and directories must be unique.
    """
    out, ids = [], set()
    check_field_names(cfg, "guide-config.json", ("pronunciation",))
    check_field_names(cfg.get("settings") or {}, "settings")
    guide_said = validate(cfg.get("pronunciation"), "pronunciation")
    for idx, scene in enumerate(cfg.get("scenes") or []):
        sid = scene.get("id", idx + 1)
        if str(sid) in ids:
            raise ArtifactError(f"ERROR: ambiguous scenes: id {sid} is used twice")
        ids.add(str(sid))
        base = scene_dir(guide_dir, scene, idx)
        check_field_names(scene, f"scene {sid}", ("pronunciation", "spoken"))
        beats = scene.get("beats")
        if beats and (scene.get("actions") or narration_text(scene) or scene.get("spoken")):
            raise ArtifactError(f"ERROR: scene {sid}: put narration and actions inside "
                                f"`beats`, not beside them")
        scene_said = validate(scene.get("pronunciation"), f"scene {sid} pronunciation")
        for n, part in enumerate(beats or [scene], 1):
            sdir = base.with_name(f"{base.name}--{n}") if beats else base
            check_field_names(part, sdir.name, ("pronunciation", "spoken"))
            for action in part.get("actions") or []:
                check_field_names(action, f"{sdir.name} {action.get('type')} action")
            spoken = part.get("spoken")
            if spoken is not None and not (isinstance(spoken, str) and spoken.strip()):
                raise ArtifactError(f"ERROR: {sdir.name}: `spoken` must be a non-empty string")
            out.append({"id": sid, "beat": n if beats else None, "dir": sdir,
                        "name": sdir.name, "text": narration_text(part),
                        "spoken": spoken.strip() if spoken else None,
                        "pronunciation": {**guide_said, **scene_said, **validate(
                            part.get("pronunciation"), f"{sdir.name} pronunciation")},
                        "actions": part.get("actions") or []})
    if not out:
        raise ArtifactError("ERROR: guide-config.json has no scenes")
    if len({u["dir"] for u in out}) != len(out):
        raise ArtifactError("ERROR: ambiguous scenes: two scenes share one directory name")
    return out


def incomplete_sentences(units):
    """Narration that would be spoken as a fragment, with a pause in mid-sentence."""
    return [f"{u['name']}: narration is not a complete sentence: {said!r}"
            for u in units for said in [u.get("spoken") or u["text"]]
            if said and said.rstrip()[-1] not in ".!?…"]


def orphan_dirs(guide_dir, cfg):
    root = Path(guide_dir) / "scenes"
    if not root.is_dir():
        return []
    used = {u["name"] for u in planned_units(guide_dir, cfg)}
    return sorted(p.name for p in root.iterdir() if p.is_dir() and p.name not in used)


def resolve_scenes(guide_dir, cfg):
    """Narration audio for every current unit, or an error naming what is wrong."""
    st = cfg["settings"]
    out = []
    for unit in planned_units(guide_dir, cfg):
        sid, sdir = unit["id"], unit["dir"]
        wav, meta_path = sdir / "narration.wav", sdir / "scene.json"
        label = f"scene {sid} ({sdir.name})"
        if not wav.is_file() or not meta_path.is_file():
            orphans = orphan_dirs(guide_dir, cfg)
            note = f" Ignored folders not in the config: {', '.join(orphans)}." if orphans else ""
            raise ArtifactError(f"ERROR: {label}: narration missing; run stage 1.{note}")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            raise ArtifactError(f"ERROR: {label}: scene.json is unreadable; run stage 1")
        # the shared entries the clip was made with, not whatever the dictionary says now
        shared = meta.get("shared_pronunciation") or {}
        speech = speech_for(unit, shared)[0]
        if meta.get("text_hash") != text_hash(speech, st):
            raise ArtifactError(
                f"ERROR: {label}: audio is stale (narration, pronunciation, voice, speed or "
                f"language changed); run stage 1")
        sha = file_sha256(wav)
        if meta.get("audio_sha256") not in (None, sha):
            raise ArtifactError(
                f"ERROR: {label}: narration.wav differs from the generated audio; "
                f"run stage 1")
        info = sf.info(str(wav))
        out.append({**unit, "wav": wav, "meta": meta, "audio_sha256": sha, "speech": speech,
                    "entries": {**shared, **unit["pronunciation"]},
                    "duration_s": round(info.frames / info.samplerate, 6)})
    return out


def _recorded_part(guide_dir, action):
    """An action as far as the recording depends on it.

    `focus` and `show_keys` only change how stage 3 draws, and `rehearse` only what
    a rehearsal checks. An upload also depends on what is in its files.
    """
    out = {k: v for k, v in action.items() if k not in ("focus", "rehearse", "show_keys")}
    if action.get("type") == "upload":
        names = action.get("files") or [action.get("file")]
        paths = [Path(guide_dir) / n for n in names if isinstance(n, str)]
        if paths:
            out["file_sha256"] = [file_sha256(p) if p.is_file() else None for p in paths]
    return out


def recording_inputs(guide_dir, cfg, scenes):
    """Everything a recording depends on. Stored with it and compared on reuse."""
    t = cfg.get("target") or {}
    target = {k: t.get(k) for k in ("type", "url", "path", "storage_state", "ready_selector",
                                    "busy_selector", "wait_for_network", "allow_write_urls")}
    if t.get("type") == "local_file":
        page = Path(t.get("path", "")).expanduser()
        page = page if page.is_absolute() else Path(guide_dir) / page
        target["page_sha256"] = file_sha256(page) if page.is_file() else None
    keys = ("id", "name", "text", "actions", "audio_sha256", "duration_s")
    # `text` here is what was spoken: a change to the captions alone keeps the recording.
    scenes = [{**s, "text": s["speech"],
               "actions": [_recorded_part(guide_dir, a) for a in s["actions"]]} for s in scenes]
    return json.loads(json.dumps({
        "recorder_version": RECORDER_VERSION,
        "browser": browser_settings(cfg),
        "target": target,
        "read_only": cfg.get("read_only", False),
        "settings": {k: cfg["settings"].get(k) for k in _SETTING_KEYS},
        "scenes": [{k: s[k] for k in keys} for s in scenes]}))


def diff_inputs(old, new):
    """Human-readable reasons why `old` recording inputs no longer match `new`."""
    reasons = []
    if old.get("recorder_version") != new["recorder_version"]:
        reasons.append("recorder version changed")
    if old.get("read_only") != new["read_only"]:
        reasons.append("read_only changed")
    before = old.get("browser") or DEFAULT_BROWSER  # older recordings used the default
    if before != new["browser"]:
        reasons.append(f"browser changed: {before} -> {new['browser']}")
    for section in ("target", "settings"):
        a, b = old.get(section) or {}, new[section]
        for k in sorted(set(a) | set(b)):
            if a.get(k) != b.get(k):
                reasons.append(f"{section}.{k} changed: {a.get(k)!r} -> {b.get(k)!r}")
    a, b = old.get("scenes") or [], new["scenes"]
    order_a, order_b = [s.get("name") for s in a], [s["name"] for s in b]
    if order_a != order_b:
        reasons.append(f"scene order or identity changed: {order_a} -> {order_b}")
    else:
        for x, y in zip(a, b):
            for k, what in (("id", "id"), ("text", "narration"), ("actions", "browser actions"),
                            ("audio_sha256", "audio file"), ("duration_s", "audio duration")):
                if x.get(k) != y[k]:
                    reasons.append(f"{y['name']}: {what} changed")
    return reasons


def check_recording(guide_dir, cfg):
    """(measurements, problems). The recording is usable only if problems == []."""
    art = Path(guide_dir) / "artifacts"
    recording, meas_path = art / "recording.webm", art / "measurements_stage2.json"
    if not recording.is_file():
        return None, [f"recording missing: {recording}; run stage 2"]
    try:
        meas = json.loads(meas_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, ["recording has no readable measurements_stage2.json"]
    if meas.get("status") != "ok":
        return meas, ["the recording attempt did not succeed"]
    if "inputs" not in meas or "end_marker_wall_s" not in meas or "plan" not in meas:
        return meas, ["recording was made by an older or custom recorder that did not "
                      "measure its video timeline"]
    if meas.get("recording_sha256") != file_sha256(recording):
        return meas, ["recording.webm is not the file that was measured"]
    try:
        scenes = resolve_scenes(guide_dir, cfg)
    except ArtifactError as e:
        return meas, [str(e).replace("ERROR: ", "")]
    return meas, diff_inputs(meas["inputs"], recording_inputs(guide_dir, cfg, scenes))
