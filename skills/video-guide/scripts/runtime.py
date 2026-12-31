"""Shared-runtime resolution and pre-flight diagnostics.

One runtime (a Python 3.11 venv and the Kokoro model files) serves every project.
It lives at $VIDEO_GUIDE_HOME, default ~/.video-guide, and is created by
setup_runtime.py. Browsers are in Playwright's own cache (PLAYWRIGHT_BROWSERS_PATH
is honoured by Playwright). Nothing here depends on the current directory.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

PYTHON_VERSION = (3, 11)  # the only version the pipeline has been tested on
MODEL_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODELS = {  # name: (bytes, sha256) of the files published at MODEL_BASE
    "kokoro-v1.0.onnx": (325532387, "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"),
    "voices-v1.0.bin": (28214398, "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
}
MODEL_NAME, VOICES_NAME = MODELS
REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"
SETUP = "python scripts/setup_runtime.py"

# Run inside the runtime's interpreter: what it can actually import and start.
_PROBE = """
import importlib.metadata as m, json, subprocess, sys
out = {"python": list(sys.version_info[:3]), "packages": {}, "problems": {}}
for name in sys.argv[1:]:
    try:
        out["packages"][name] = m.version(name)
    except m.PackageNotFoundError:
        out["packages"][name] = None
try:
    import imageio_ffmpeg
    out["ffmpeg_exe"] = imageio_ffmpeg.get_ffmpeg_exe()
    out["encoders"] = subprocess.run([out["ffmpeg_exe"], "-hide_banner", "-encoders"],
                                     capture_output=True, text=True, timeout=120).stdout
except Exception as e:
    out["problems"]["ffmpeg"] = str(e)[:300]
try:
    import kokoro_onnx
except Exception as e:
    out["problems"]["kokoro"] = str(e)[:300]
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        out["chromium"] = browser.version
        browser.close()
except Exception as e:
    out["problems"]["browser"] = str(e).split("\\n")[0][:300]
print(json.dumps(out))
"""


def safe_console():
    """Printing narration or a selector must not end a run.

    A piped Windows console is cp1252; what it cannot encode is shown escaped.
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")


def runtime_home() -> Path:
    env = os.environ.get("VIDEO_GUIDE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return Path.home() / ".video-guide"


def venv_python(home=None) -> Path:
    home = Path(home) if home else runtime_home()
    if os.name == "nt":
        return home / ".venv" / "Scripts" / "python.exe"
    return home / ".venv" / "bin" / "python"


def model_paths(home=None):
    home = Path(home) if home else runtime_home()
    return home / "models" / MODEL_NAME, home / "models" / VOICES_NAME


def pinned_requirements():
    pins = {}
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        if "==" in line and not line.lstrip().startswith("#"):
            name, version = line.split("==", 1)
            pins[name.strip()] = version.split("#")[0].strip()
    return pins


def check_runtime() -> dict:
    """errors stop a run; warnings are differences from the tested setup."""
    home = runtime_home()
    py = venv_python(home)
    info = {"runtime_home": str(home), "python": str(py), "platform": sys.platform,
            "checks": {}, "errors": [], "warnings": []}
    c, errors, warnings = info["checks"], info["errors"], info["warnings"]

    for path in model_paths(home):
        size = path.stat().st_size if path.is_file() else 0
        c[path.name] = size
        if not size:
            errors.append(f"model file missing: {path}. Fix: {SETUP}")
        elif size != MODELS[path.name][0]:
            warnings.append(f"{path.name} is not the published file ({size} bytes, expected "
                            f"{MODELS[path.name][0]}); narration may still work")

    if not py.is_file():
        errors.append(f"no virtual environment at {py}. Fix: {SETUP} "
                      f"(or set VIDEO_GUIDE_HOME to an existing runtime)")
    else:
        pins = pinned_requirements()
        try:
            r = subprocess.run([str(py), "-I", "-c", _PROBE, *pins], capture_output=True,
                               text=True, timeout=180)
            probe = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            errors.append(f"the runtime's Python could not be probed: {str(e)[:200]}")
        else:
            c["python_version"] = ".".join(map(str, probe["python"]))
            c["packages"] = probe["packages"]
            c["ffmpeg_exe"] = probe.get("ffmpeg_exe")
            c["chromium"] = probe.get("chromium")
            if tuple(probe["python"][:2]) != PYTHON_VERSION:
                errors.append(f"Python {c['python_version']} in the runtime; "
                              f"3.11 is required")
            for name, version in pins.items():
                found = probe["packages"].get(name)
                if found is None:
                    errors.append(f"package not installed: {name}. Fix: {SETUP}")
                elif found != version:
                    warnings.append(f"{name} {found} is installed; {version} is tested")
            for encoder in ("libx264", "aac"):
                c[f"ffmpeg_has_{encoder}"] = f" {encoder} " in probe.get("encoders", "")
                if not c[f"ffmpeg_has_{encoder}"]:
                    errors.append(f"FFmpeg cannot encode {encoder} "
                                  f"({probe['problems'].get('ffmpeg', c['ffmpeg_exe'])})")
            if "kokoro" in probe["problems"]:
                errors.append(f"kokoro-onnx does not import: {probe['problems']['kokoro']}")
            if "browser" in probe["problems"]:
                errors.append(f"Chromium does not start: {probe['problems']['browser']}. Fix: "
                              f"{SETUP} (Linux also needs --with-deps)")
    info["ok"] = not errors
    return info


def main():
    info = check_runtime()
    print(json.dumps(info, indent=2))
    return 0 if info["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
