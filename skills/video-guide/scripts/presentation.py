"""Presentation settings and timeline maths (no drawing here).

A config without a `presentation` block keeps the plain output. `"presentation": {}`
enables the professional preset; any section can be overridden or set to false.
"""
import copy
import re

import numpy as np

from actions import check_show_keys, split_keys

DEFAULTS = {
    "cursor": {"enabled": True, "click_ripple": True, "size": 1.0},
    "zoom": {"enabled": True, "max_scale": 1.5, "ease_s": 0.5},
    "highlight": {"enabled": True},
    "keys": {"enabled": True, "seconds": 1.6},
    "subtitles": {"enabled": True, "placement": "band", "srt": True, "max_chars": 42,
                  "font_size": 38},
    "intro": {"enabled": True, "seconds": 2.5, "company": None},
    "outro": {"enabled": True, "seconds": 2.0, "text": None},
    "fade_s": 0.4,
    "transition_s": 0.3,
}
MIN_ZOOM = 1.15          # a smaller zoom is not worth the movement
MIN_FOCUS_S = 0.9        # a shorter zoom would only flicker
MERGE_GAP_S = 1.0        # closer focuses pan instead of zooming out and in
MOVE_TOLERANCE_PX = 12


def resolve(cfg):
    """Merged settings, or None when the guide has no presentation block."""
    given = cfg.get("presentation")
    if given is None:
        return None
    out = copy.deepcopy(DEFAULTS)
    for key, value in given.items():
        if key not in out:
            raise SystemExit(f"ERROR: unknown presentation setting: {key}")
        if isinstance(out[key], dict):
            if value is False or value is True:
                out[key]["enabled"] = value
                continue
            unknown = set(value) - set(out[key]) - {"font"}
            if unknown:
                raise SystemExit(f"ERROR: unknown presentation.{key} setting: {sorted(unknown)}")
            out[key].update(value)
        else:
            out[key] = value
    if out["subtitles"]["placement"] not in ("band", "overlay"):
        raise SystemExit("ERROR: presentation.subtitles.placement must be band or overlay")
    seconds = out["keys"]["seconds"]
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not seconds > 0:
        raise SystemExit(f"ERROR: presentation.keys.seconds must be a number above 0, without "
                         f"quotes; not {seconds!r}")
    return out


def focus_of(action):
    """The storyboard's focus request for an action, or None."""
    focus = action.get("focus")
    if not focus:
        return None
    if isinstance(focus, str):
        words = focus.split("+")
        if set(words) - {"zoom", "highlight"}:
            raise SystemExit(f"ERROR: focus must be zoom, highlight or zoom+highlight: {focus}")
        focus = {w: True for w in words}
    return {"zoom": bool(focus.get("zoom")), "highlight": bool(focus.get("highlight")),
            "selector": focus.get("selector") or action.get("selector")}


def ease(k):
    k = min(max(k, 0.0), 1.0)
    return k * k * (3 - 2 * k)


# ---------------------------------------------------------------- keyboard shortcuts

_KEY_NAMES = {"Control": "Ctrl", "ControlOrMeta": "Ctrl", "Escape": "Esc", "Delete": "Del",
              "ArrowUp": "↑", "ArrowDown": "↓", "ArrowLeft": "←", "ArrowRight": "→",
              "PageUp": "Page Up", "PageDown": "Page Down", "CapsLock": "Caps Lock",
              "ContextMenu": "Menu", " ": "Space"}


def key_caps(combination):
    """The labels on the keys of a `press` combination."""
    caps = []
    for key in split_keys(combination):
        if key.startswith(("Key", "Digit")) and len(key) > 3:
            key = key[-1]
        caps.append(_KEY_NAMES.get(key, key.upper() if len(key) == 1 else key))
    return caps


def key_windows(plan, scenes, pres):
    """When to show which shortcut, on the demo timeline, from the `press` actions."""
    if not pres["keys"]["enabled"]:
        return []
    units = {s["name"]: s for s in scenes}
    seen, windows = {}, []
    for a in plan["actions"]:
        n = seen[a["unit"]] = seen.get(a["unit"], -1) + 1
        action = units[a["unit"]]["actions"][n]
        if action.get("type") != "press":
            continue
        check_show_keys(action, a["unit"])
        shown = action.get("show_keys", True)
        if shown is False or not isinstance(action.get("key"), str):
            continue
        start = a["final_start_s"]
        windows.append({"start": start, "end": round(start + float(pres["keys"]["seconds"]), 3),
                        "caps": split_keys(shown) if isinstance(shown, str)
                        else key_caps(action["key"])})
    for one, two in zip(windows, windows[1:]):
        one["end"] = min(one["end"], two["start"])
    return windows


# ---------------------------------------------------------------- subtitles

def _two_lines(words, max_chars):
    """One line if it fits, else the most even two lines, preferring a break at punctuation."""
    text = " ".join(words)
    if len(text) <= max_chars:
        return text
    splits = []
    for i in range(1, len(words)):
        one, two = " ".join(words[:i]), " ".join(words[i:])
        if len(one) <= max_chars and len(two) <= max_chars:
            splits.append((max(len(one), len(two)) - (8 if one[-1] in ",;:" else 0),
                           f"{one}\n{two}"))
    return min(splits)[1] if splits else None


def wrap_cues(text, max_chars):
    """Narration as cues of at most two lines; no sentence is mixed with the next."""
    cues = []
    for sentence in re.split(r"(?<=[.!?…])\s+", " ".join(text.split())):
        words = sentence.split()
        while words:
            take = len(words)
            while take > 1 and _two_lines(words[:take], max_chars) is None:
                take -= 1
            if take < len(words):  # break the cue at punctuation when that is close
                for i in range(take, max(take // 2, 1), -1):
                    if words[i - 1][-1] in ",;:":
                        take = i
                        break
            cues.append(_two_lines(words[:take], max_chars) or words[0])
            words = words[take:]
    return cues


def cue_times(samples, rate, cues, weights=None):
    """(start, end) of each cue within a narration clip, snapped to its pauses.

    `weights` is how long each cue takes to say, when that differs from how long it
    is to read.
    """
    weights = weights or [len(c) for c in cues]
    loud = np.flatnonzero(np.abs(samples) > 0.02)
    if not len(loud):
        first, last, pauses = 0.0, len(samples) / rate, []
    else:
        first, last = loud[0] / rate, loud[-1] / rate
        pauses = [(loud[i] + loud[i + 1]) / 2 / rate
                  for i in np.flatnonzero(np.diff(loud) > 0.12 * rate)]
    total = sum(weights) or 1
    bounds, done = [first], 0
    for weight in weights[:-1]:
        done += weight
        guess = first + (last - first) * done / total
        near = [p for p in pauses if abs(p - guess) <= 0.7 and p > bounds[-1] + 0.5]
        bounds.append(min(near, key=lambda p: abs(p - guess)) if near else guess)
    bounds.append(last + 0.3)
    return list(zip(bounds[:-1], bounds[1:]))


# ---------------------------------------------------------------- pointer

def pointer_path(moves, clicks, rest):
    """Moves to draw: recorded ones, plus a glide wherever a click landed elsewhere."""
    path, here = [], rest
    events = sorted([("move", m["t1"], m) for m in moves] + [("click", c["t"], c) for c in clicks],
                    key=lambda e: e[1])
    for kind, t, e in events:
        if kind == "move":
            t0 = min(e["t0"], e["t1"] - 0.3)
            goal = (e["x1"], e["y1"])
        else:
            t0, goal = t - 0.45, (e["x"], e["y"])
            if abs(goal[0] - here[0]) < 3 and abs(goal[1] - here[1]) < 3:
                continue
        t0 = max(t0, path[-1][1] if path else 0.0)
        path.append((t0, max(t, t0), here, goal))
        here = goal
    return path


def pointer_at(path, t, rest):
    here = rest
    for t0, t1, start, goal in path:
        if t < t0:
            break
        k = 1.0 if t1 <= t0 else ease((t - t0) / (t1 - t0))
        here = (start[0] + (goal[0] - start[0]) * k, start[1] + (goal[1] - start[1]) * k)
    return here


# ---------------------------------------------------------------- focus and camera

def camera_for(box, width, height, max_scale):
    """(centre x, centre y, scale) that keeps the box and its surroundings in view."""
    x, y, w, h = box
    pad_x, pad_y = max(w * 0.25, 120), max(h * 0.25, 90)
    scale = min(max_scale, width / (w + 2 * pad_x), height / (h + 2 * pad_y))
    if scale < MIN_ZOOM:
        return None
    half_w, half_h = width / scale / 2, height / scale / 2
    return (min(max(x + w / 2, half_w), width - half_w),
            min(max(y + h / 2, half_h), height - half_h), scale)


def focus_windows(plan, scenes, pres):
    """Highlight and zoom windows on the demo timeline, plus notes on dropped ones.

    A window ends before its element moves, disappears or is covered, so an
    effect never points at something that is no longer there.
    """
    actions = plan["actions"]
    units = {s["name"]: s for s in scenes}
    beats = {b["name"]: b for b in plan["beats"]}
    seen, windows, notes = {}, [], []
    for i, a in enumerate(actions):
        n = seen[a["unit"]] = seen.get(a["unit"], -1) + 1
        focus = focus_of(units[a["unit"]]["actions"][n])
        if not focus:
            continue
        label = f"{a['unit']} {a['type']} {focus['selector']}"
        if a.get("probe") != focus["selector"]:
            raise SystemExit(f"ERROR: {label}: this element was not tracked while recording; "
                             f"re-record stage 2 with --force")
        move = next((m for m in plan["track"]["moves"]
                     if a["final_start_s"] - 0.05 <= m["t1"] <= a["final_end_s"] + 0.05), None)
        arrive = move["t1"] if move else a["final_end_s"]
        # follow the element through later actions on it, up to the next other element
        samples, later = list(a.get("boxes") or []), None
        for b in actions[i + 1:]:
            if not b.get("probe"):
                continue
            if b["probe"] != focus["selector"]:
                later = b
                break
            samples += b.get("boxes") or []
        ref = next((s for s in samples if s[0] >= arrive - 0.05 and s[5]), None) or \
            next((s for s in reversed(samples) if s[0] <= arrive + 0.05 and s[5]), None)
        if not ref:
            notes.append(f"{label}: no visible position recorded; effect dropped")
            continue
        box = ref[1:5]
        beat = beats[a["unit"]]
        start = a["final_start_s"] if move else a["final_end_s"]
        if focus["selector"] != a.get("selector"):  # e.g. a dialog the action opens
            start = arrive = ref[0]
        end = beat["start_s"] + beat["duration_s"] + 0.3
        if later:
            end = min(end, later["final_start_s"] + 0.3)
        for s in samples:
            moved = max(abs(s[1 + k] - box[k]) for k in range(4)) > MOVE_TOLERANCE_PX
            if s[0] > ref[0] and (moved or not s[5]):
                end = min(end, s[0])
                break
        if end - start < MIN_FOCUS_S:
            notes.append(f"{label}: on screen too briefly ({max(end - start, 0):.1f}s); "
                         f"effect dropped")
            continue
        windows.append({"label": label, "start": start, "end": end, "box": box,
                        "arrive": max(arrive, start), "zoom": focus["zoom"],
                        "highlight": focus["highlight"]})
    return windows, notes


def camera_keys(windows, width, height, pres):
    """Keyframes [(t, (cx, cy, scale))] and notes for targets too large to zoom."""
    home = (width / 2, height / 2, 1.0)
    zoom, keys, notes = pres["zoom"], [(0.0, home)], []
    if not zoom["enabled"]:
        return keys, notes
    shots = []
    for w in windows:
        if not w["zoom"]:
            continue
        cam = camera_for(w["box"], width, height, float(zoom["max_scale"]))
        if cam:
            shots.append((w["start"], w["end"], cam))
        else:
            notes.append(f"{w['label']}: target too large to zoom")
    for n, (start, end, cam) in enumerate(shots):
        ramp = min(float(zoom["ease_s"]), (end - start) * 0.35)
        previous = shots[n - 1] if n else None
        following = shots[n + 1] if n + 1 < len(shots) else None
        if not previous or start - previous[1] >= MERGE_GAP_S:
            keys.append((start, home))
        keys.append((start + ramp, cam))
        if following and following[0] - end < MERGE_GAP_S:
            keys.append((max(following[0], start + ramp), cam))  # pan from here
        else:
            keys += [(end - ramp, cam), (end, home)]
    return keys, notes


def camera_at(keys, t):
    previous = keys[0]
    for key in keys[1:]:
        if t < key[0]:
            span = key[0] - previous[0]
            k = ease((t - previous[0]) / span) if span > 0 else 1.0
            return tuple(a + (b - a) * k for a, b in zip(previous[1], key[1]))
        previous = key
    return previous[1]
