"""Per-guide configuration: loading, defaults, scene naming, approval gate."""
import hashlib
import json
import re
from pathlib import Path

DEFAULT_SETTINGS = {
    "width": 1920,
    "height": 1080,
    "fps": 15,
    "voice": "af_sarah",
    "speed": 1.0,
    "lang": "en-us",
    "lead_in_s": 0.5,
    "pad_s": 0.4,
    "tail_s": 0.5,
    "crf": 20,
    "preset": "veryfast",
    "subtitles": False,
    "max_loading_s": 2.0,   # longer stretches of unchanging loading screen are cut
    "max_load_s": 45.0,     # a single wait longer than this fails
    "max_overrun_s": 6.0,   # a beat may run this much longer than its narration
    "result_hold_s": 2.0,   # the verified final result stays on screen this long
}


DEFAULT_BROWSER = {"engine": "chromium", "channel": None, "headless": True}
ENGINES = ("chromium", "firefox", "webkit")


def browser_settings(cfg):
    """The guide's `browser` block over the defaults, with typos refused."""
    given = cfg.get("browser") or {}
    unknown = set(given) - set(DEFAULT_BROWSER)
    if unknown:
        raise SystemExit(f"ERROR: unknown browser setting: {sorted(unknown)}")
    out = {**DEFAULT_BROWSER, **given}
    if out["engine"] not in ENGINES:
        raise SystemExit(f"ERROR: browser.engine must be one of {', '.join(ENGINES)}")
    if out["channel"] and out["engine"] != "chromium":
        raise SystemExit("ERROR: browser.channel applies to the chromium engine only")
    if not isinstance(out["headless"], bool):
        raise SystemExit("ERROR: browser.headless must be true or false")
    return out


def load_config(guide_dir, config_path=None):
    """Load guide-config.json (or explicit path); merge settings over defaults."""
    guide_dir = Path(guide_dir)
    path = Path(config_path) if config_path else guide_dir / "guide-config.json"
    if not path.is_file():
        raise SystemExit(f"ERROR: guide config not found: {path}")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    merged = dict(DEFAULT_SETTINGS)
    merged.update(cfg.get("settings") or {})
    cfg["settings"] = merged
    cfg["_config_path"] = str(path)
    return cfg


def require_approved(cfg, stage):
    approval = cfg.get("approval") or {}
    if approval.get("storyboard_approved") is not True:
        raise SystemExit(
            f"ERROR: storyboard is not approved (approval.storyboard_approved != true); "
            f"stage '{stage}' refused. Present storyboard.md to the user, record approval "
            f"in guide-config.json, then re-run.")


def slugify(text, max_len=48):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).strip().lower()).strip("-")
    return (s[:max_len].rstrip("-") or "scene")


def narration_text(scene):
    return str(scene.get("narration") or scene.get("text") or "").strip()


def scene_slug(scene, index):
    if scene.get("slug"):
        return slugify(scene["slug"])
    base = scene.get("purpose") or scene.get("title") or scene.get("name") or ""
    if not base:
        # what is voiced, so rewording only the captions of a `spoken` scene keeps it
        words = str(scene.get("spoken") or narration_text(scene)).split()
        base = " ".join(words[:5])
    return slugify(base)


def scene_dir_name(scene, index):
    """Numbered, descriptively named scene directory, e.g. 02-enable-dark-mode."""
    sid = scene.get("id", index + 1)
    try:
        sid = int(sid)
    except (TypeError, ValueError):
        sid = index + 1
    return f"{sid:02d}-{scene_slug(scene, index)}"


def scene_dir(guide_dir, scene, index):
    return Path(guide_dir) / "scenes" / scene_dir_name(scene, index)


def text_hash(text, settings):
    payload = "|".join([
        text,
        str(settings.get("voice")),
        str(settings.get("speed")),
        str(settings.get("lang")),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

