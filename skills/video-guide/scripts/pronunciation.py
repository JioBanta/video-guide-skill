"""What the voice is given, as opposed to what the viewer reads.

`narration` is the approved wording and the only text ever shown. The voice gets
it, or a scene's or beat's `spoken` text, with pronunciation entries substituted.
Entries come from a shared dictionary, the guide, the scene and the beat; a later
one wins for the same term.

The shared entries used for a clip are stored with it (scene.json), so editing the
shared dictionary never makes an existing guide stale by itself: stage 1 picks the
change up the next time it runs.
"""
import json
import os
import re
from pathlib import Path

from runtime import runtime_home

FILE_NAME = "pronunciation.json"
ENV_VAR = "VIDEO_GUIDE_PRONUNCIATION"


def validate(entries, where):
    """A {"written": "spoken"} object; `_note` is a comment, as in guide configs."""
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        raise SystemExit(f'ERROR: {where}: must be an object of "written": "spoken" pairs')
    out = {}
    for term, said in entries.items():
        if term == "_note":
            continue
        if not term or term != term.strip():
            raise SystemExit(f"ERROR: {where}: a term is empty or has spaces around it: {term!r}")
        if not isinstance(said, str) or not said.strip():
            raise SystemExit(f"ERROR: {where}: the replacement for {term!r} must be a "
                             f"non-empty string")
        out[term] = said
    return out


def _distance(a, b):
    """Edits between two words, a swap of neighbouring letters counting as one."""
    rows = [list(range(len(b) + 1))]
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            best = min(rows[i - 1][j] + 1, row[j - 1] + 1, rows[i - 1][j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                best = min(best, rows[i - 2][j - 2] + 1)
            row.append(best)
        rows.append(row)
    return rows[-1][-1]


def check_field_names(block, where, allowed=()):
    """Refuse a key that is, or nearly is, one of ours but would be silently ignored.

    Other keys (purpose, test_data and so on) stay free; `_` marks a comment.
    """
    for key in block:
        if key in allowed or str(key).startswith("_"):
            continue
        for field, slack in (("pronunciation", 2), ("spoken", 1)):
            if _distance(str(key).lower(), field) <= slack:
                hint = f"has no effect there; `{field}` belongs on a " \
                       f"{'guide, scene or beat' if field == 'pronunciation' else 'scene or beat'}" \
                    if key == field else f"is not a field; did you mean `{field}`?"
                raise SystemExit(f"ERROR: {where}: `{key}` {hint}")


def shared_path():
    given = os.environ.get(ENV_VAR)
    return Path(given).expanduser() if given else runtime_home() / FILE_NAME


def load_shared():
    """The dictionary every guide on this machine uses; none is not an error."""
    path = shared_path()
    if not path.is_file():
        if os.environ.get(ENV_VAR):
            raise SystemExit(f"ERROR: {ENV_VAR} names a missing file: {path}")
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # Notepad adds a BOM
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"ERROR: {path} is not valid UTF-8 JSON: {e}")
    return validate(data, str(path))


def substitute(text, entries):
    """(text with whole terms replaced, the terms that matched). Case-sensitive.

    One pass, longest term first, so a replacement is never substituted again.
    """
    if not entries:
        return text, set()
    terms = sorted(entries, key=len, reverse=True)
    pattern = r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)"
    used = set()

    def swap(match):
        used.add(match[0])
        return entries[match[0]]

    return re.sub(pattern, swap, text), used


def speech_for(unit, shared):
    """(what the voice is given for a narration unit, the shared entries it used)."""
    local = unit["pronunciation"]
    said, used = substitute(unit["spoken"] or unit["text"], {**shared, **local})
    # narration.txt is read back trimmed, so anything else would look changed every run
    return said.strip(), {t: shared[t] for t in sorted(used) if t not in local}
