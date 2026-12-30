"""Create the shared video-guide runtime: venv, pinned packages, browser, models.

  python scripts/setup_runtime.py            (any Python 3.8+ may start it)

Installs into $VIDEO_GUIDE_HOME (default ~/.video-guide) or --home. FFmpeg comes
with the imageio-ffmpeg package. Safe to run again: what is already there is
kept, and an existing model file or environment is never deleted or overwritten.
"""
import argparse
import hashlib
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True  # keep the skill folder clean: it gets copied
from runtime import (MODEL_BASE, MODELS, PYTHON_VERSION, REQUIREMENTS,  # noqa: E402
                     runtime_home, venv_python)

WANTED = "%d.%d" % PYTHON_VERSION


def version_of(command):
    try:
        r = subprocess.run([*command, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                           capture_output=True, text=True, timeout=60)
    except OSError:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def find_python(given=None):
    if given:
        candidates = [[given]]
    else:
        candidates = [[sys.executable], [f"python{WANTED}"]]
        if os.name == "nt":
            candidates.insert(1, ["py", f"-{WANTED}"])
    for command in candidates:
        if version_of(command) == WANTED:
            return command
    raise SystemExit(f"ERROR: Python {WANTED} was not found. Install it from python.org (or your "
                     f"package manager), then run this again, or pass --python PATH.")


def run(command):
    print(f"[setup] $ {' '.join(map(str, command))}", flush=True)
    if subprocess.run([str(x) for x in command]).returncode != 0:
        raise SystemExit("ERROR: setup stopped at the command above")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, path, cafile=None):
    """Verified HTTPS: the system's certificates first, then the certifi bundle.

    A fresh Windows machine or a python.org macOS install can lack the needed
    root certificate, which pip does not notice because it brings its own.
    """
    for bundle in [None, cafile] if cafile else [None]:
        try:
            with urllib.request.urlopen(url, context=ssl.create_default_context(cafile=bundle),
                                        timeout=60) as response, open(path, "wb") as out:
                shutil.copyfileobj(response, out, 1 << 20)
            return
        except urllib.error.URLError as e:
            if not isinstance(e.reason, ssl.SSLCertVerificationError) or bundle == cafile:
                raise SystemExit(f"ERROR: could not download {url}: {e.reason}")


def fetch_model(folder, name, size, digest, cafile=None):
    target = folder / name
    if target.is_file():
        same = sha256(target) == digest
        print(f"[setup] {name}: already present" +
              ("" if same else " (differs from the published file; kept as it is)"))
        return
    part = folder / (name + ".part")
    print(f"[setup] downloading {name} ({size / 1e6:.0f} MB)", flush=True)
    download(MODEL_BASE + name, part, cafile)
    if sha256(part) != digest:
        part.unlink()
        raise SystemExit(f"ERROR: {name} failed its checksum; nothing was installed. Try again.")
    part.replace(target)


def main():
    p = argparse.ArgumentParser(description="Set up the video-guide runtime")
    p.add_argument("--home", default=None, help="runtime folder (default: ~/.video-guide)")
    p.add_argument("--python", default=None, help=f"path of a Python {WANTED} interpreter")
    p.add_argument("--with-deps", action="store_true",
                   help="Linux: also install the system libraries Chromium needs (uses sudo)")
    p.add_argument("--skip-browser", action="store_true", help="Chromium is already installed")
    p.add_argument("--skip-models", action="store_true", help="copy the model files yourself")
    args = p.parse_args()
    home = Path(args.home).expanduser().resolve() if args.home else runtime_home()
    py = venv_python(home)
    print(f"[setup] runtime: {home}")

    if not py.is_file():
        base = find_python(args.python)
        home.mkdir(parents=True, exist_ok=True)
        run([*base, "-m", "venv", home / ".venv"])
    elif version_of([str(py)]) != WANTED:
        raise SystemExit(f"ERROR: {home / '.venv'} is not a Python {WANTED} environment. "
                         f"Use another --home, or remove it yourself.")
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-r", REQUIREMENTS,
         "-c", REQUIREMENTS.with_name("constraints.txt")])
    if not args.skip_browser:
        run([py, "-m", "playwright", "install", *(["--with-deps"] if args.with_deps else []),
             "chromium"])
    if not args.skip_models:
        folder = home / "models"
        folder.mkdir(parents=True, exist_ok=True)
        cafile = subprocess.run([str(py), "-c", "import certifi; print(certifi.where())"],
                                capture_output=True, text=True).stdout.strip() or None
        for name, (size, digest) in MODELS.items():
            fetch_model(folder, name, size, digest, cafile)

    print("[setup] checking the runtime")
    env = {**os.environ, "VIDEO_GUIDE_HOME": str(home)}
    code = subprocess.run([str(py), str(Path(__file__).with_name("runtime.py"))], env=env).returncode
    print("[setup] ready" if code == 0 else "[setup] NOT ready: see errors above")
    if code == 0 and home != Path.home() / ".video-guide":
        print(f"[setup] set VIDEO_GUIDE_HOME={home} wherever you run the pipeline")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
