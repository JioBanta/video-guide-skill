"""What the press, upload, drag and check actions accept.

Checked before a browser opens, so a typo cannot surface after an earlier action
has already changed data. Older action types are deliberately not checked here.
"""
from pathlib import Path

NEW_ACTIONS = ("press", "upload", "drag", "check")
_COMMON = {"type", "selector", "target", "timeout_ms", "mutates", "expect_url", "focus",
           "rehearse"}
_FIELDS = {"press": {"key", "show_keys"}, "upload": {"file", "files"},
           "drag": {"to", "expect"}, "check": {"checked"}}
MODIFIERS = ("Control", "Shift", "Alt", "Meta", "ControlOrMeta")
_NAMED = set(MODIFIERS) - {"ControlOrMeta"} | {
    "Enter", "Tab", "Escape", "Backspace", "Delete", "Insert", "Space", "Home", "End", "PageUp",
    "PageDown", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "CapsLock", "ContextMenu",
    *(f"F{n}" for n in range(1, 13)), *(f"Key{c}" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    *(f"Digit{n}" for n in range(10))}


def split_keys(combination):
    """"Control+Shift+P" as its keys; like Playwright, "Control++" ends in "+"."""
    keys, key = [], ""
    for char in combination:
        if char == "+" and key:
            keys.append(key)
            key = ""
        else:
            key += char
    return keys + [key]


def pressed_key(combination):
    """The combination as a real keyboard would send it.

    Playwright sends a capital for "Control+K" without holding Shift, which apps
    listening for Ctrl+k ignore. With modifiers, the letter's case follows Shift.
    """
    *held, last = split_keys(combination)
    if held and len(last) == 1 and last.isalpha():
        last = last.upper() if "Shift" in held else last.lower()
    return "+".join([*held, last])


def _known_key(key):
    return key in _NAMED or (len(key) == 1 and " " <= key <= "~")


def check_show_keys(action, where):
    """A label that would draw blank key caps is refused."""
    shown = action.get("show_keys", True)
    if isinstance(shown, bool) or isinstance(shown, str) \
            and all(cap.strip() for cap in split_keys(shown)):
        return
    raise SystemExit(f"ERROR: {where}: `show_keys` must be true, false or the label to show, "
                     f"such as \"Cmd+K\"; not {shown!r}")


def upload_files(action, base, where="upload"):
    """The files to upload, as paths. They must be test data kept in the guide folder."""
    one, many = action.get("file"), action.get("files")
    if (one is None) == (many is None):
        raise SystemExit(f"ERROR: {where}: give either `file` or `files`")
    names = [one] if many is None else many
    if not isinstance(names, list) or not names \
            or not all(isinstance(n, str) and n.strip() for n in names):
        raise SystemExit(f"ERROR: {where}: `file` must be a path and `files` a list of paths")
    root, out = Path(base).resolve(), []
    for name in names:
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise SystemExit(f"ERROR: {where}: {name!r} is outside the guide folder; copy the "
                             f"fictional test file into it")
        if not path.is_file():
            raise SystemExit(f"ERROR: {where}: file not found: {path}")
        out.append(path)
    return out


def check_action(action, where, base):
    """Raise with the reason when a new action type cannot work as written.

    Keys starting with `_` are notes and are never refused.
    """
    kind = action.get("type")
    if kind not in NEW_ACTIONS:
        return
    where = f"{where}: {kind}"

    def fail(reason):
        raise SystemExit(f"ERROR: {where}: {reason}")

    unknown = {k for k in action if not k.startswith("_")} - _COMMON - _FIELDS[kind]
    if unknown:
        fail(f"unknown field {sorted(unknown)}")
    selector = action.get("selector") or action.get("target")
    if selector is not None and not (isinstance(selector, str) and selector.strip()):
        fail("`selector` must be a non-empty string")
    if kind != "press" and not selector:
        fail("needs a `selector`")
    if kind == "press":
        key = action.get("key")
        if not isinstance(key, str) or not key:
            fail('needs `key`, for example "Enter" or "Control+K"')
        *held, last = split_keys(key)
        if not all(k in MODIFIERS for k in held) or not (_known_key(last) or last == "ControlOrMeta"):
            fail(f"unknown key {key!r}; use Playwright names such as Enter, ArrowDown or "
                 f"Control+Shift+P")
        check_show_keys(action, where)
    elif kind == "upload":
        upload_files(action, base, where)
    elif kind == "drag":
        to = action.get("to")
        if not (isinstance(to, str) and to.strip()):
            fail("needs `to`, the selector to drop on")
        expect = action.get("expect")
        if "expect" in action and not (isinstance(expect, str) and expect.strip()):
            fail("`expect` must be the selector that the drop makes visible")
    elif kind == "check" and not isinstance(action.get("checked", True), bool):
        fail("`checked` must be true or false, without quotes")
