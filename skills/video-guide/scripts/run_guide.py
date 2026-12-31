"""Orchestrator: stages as SEPARATE sequential subprocesses (resources released
between stages), with runtime pre-flight, resumability and overwrite guards.

Guide location (first match wins):
  --guide-dir PATH | --output-root DIR + --slug SLUG | $VIDEO_GUIDE_OUTPUT_ROOT + --slug
  | <cwd>/guides/<slug>
Example (from any project directory):
  <runtime python> <skill>/scripts/run_guide.py --slug my-feature
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
from artifacts import check_recording  # noqa: E402
from guide_config import load_config  # noqa: E402
from pronunciation import ENV_VAR  # noqa: E402
from runtime import check_runtime, safe_console, venv_python  # noqa: E402

STAGES = {1: "stage1_tts.py", 2: "stage2_record.py", 3: "stage3_assemble.py"}


def resolve_guide_dir(args):
    if args.guide_dir:
        return Path(args.guide_dir)
    root = args.output_root or os.environ.get("VIDEO_GUIDE_OUTPUT_ROOT")
    base = Path(root) if root else Path.cwd() / "guides"
    if not args.slug:
        raise SystemExit("ERROR: provide --slug (or --guide-dir) so the guide path is unambiguous")
    return base / args.slug


def vm_snapshot():
    vm = psutil.virtual_memory()
    return {"available_mb": round(vm.available / (1024 * 1024), 1),
            "percent_used": round(vm.percent, 1)}


def parse_args():
    p = argparse.ArgumentParser(description="Video-guide pipeline orchestrator")
    p.add_argument("--guide-dir", default=None)
    p.add_argument("--slug", default=None, help="guide slug under <cwd>/guides (default base)")
    p.add_argument("--output-root", default=None,
                   help="override base dir that contains <slug> (replaces <cwd>/guides)")
    p.add_argument("--config", default=None)
    p.add_argument("--stages", default="1,2,3", help="comma list, e.g. 1,3")
    p.add_argument("--only-scene", default=None, help="stage 1: regenerate only these scenes")
    p.add_argument("--force", action="store_true",
                   help="stage1 re-synth; stage2 re-record; stage3 overwrite MP4")
    p.add_argument("--reuse-recording", action="store_true",
                   help="skip stage 2 if recording exists and config hash matches")
    p.add_argument("--rehearse", action="store_true",
                   help="run the read-only rehearsal (stage 2, no video) and exit")
    p.add_argument("--confirm-data-reset", action="store_true",
                   help="stage 2: data changed by an earlier take has been restored")
    p.add_argument("--recover", action="store_true",
                   help="stage 2: re-check the last failed take instead of recording")
    p.add_argument("--check-runtime", action="store_true",
                   help="print shared-runtime diagnostics and exit")
    return p.parse_args()


def main():
    safe_console()
    # stages run from the scripts folder, so a relative path has to be resolved here
    if os.environ.get(ENV_VAR):
        os.environ[ENV_VAR] = str(Path(os.environ[ENV_VAR]).expanduser().resolve())
    args = parse_args()
    scripts_dir = Path(__file__).resolve().parent
    py = str(venv_python())

    info = check_runtime()
    print("[run_guide] runtime check:", "OK" if info["ok"] else f"FAILED {info['errors']}")
    print(json.dumps(info, indent=2))
    if args.check_runtime:
        return 0 if info["ok"] else 2
    if not info["ok"]:
        print("[run_guide] shared runtime failed pre-flight; aborting before any stage")
        return 2

    guide_dir = resolve_guide_dir(args)
    cfg_path = args.config or str(guide_dir / "guide-config.json")
    print(f"[run_guide] guide_dir={guide_dir}")
    try:
        cfg = load_config(guide_dir, args.config)
        approval = (cfg.get("approval") or {}).get("storyboard_approved")
        print(f"[run_guide] storyboard_approved={approval}")
    except SystemExit as e:
        print(f"[run_guide] {e}")
        return 2

    try:
        wanted = [int(x) for x in args.stages.split(",") if x.strip()]
    except ValueError:
        print("[run_guide] ERROR: --stages must be comma-separated ints like 1,2,3")
        return 2
    wanted = [n for n in (1, 2, 3) if n in wanted]

    if args.rehearse:
        return subprocess.run([py, str(scripts_dir / STAGES[2]), "--guide-dir", str(guide_dir),
                               "--config", cfg_path, "--rehearse"],
                              cwd=str(scripts_dir)).returncode

    before = vm_snapshot()
    print(f"[run_guide] system RAM before: {before}")
    stage_walls = {}

    for n in wanted:
        script = scripts_dir / STAGES[n]
        cmd = [py, str(script), "--guide-dir", str(guide_dir), "--config", cfg_path]
        if n == 1 and args.only_scene:
            cmd += ["--only-scene", args.only_scene]
        reuse = n == 2 and args.reuse_recording and not args.recover \
            and (guide_dir / "artifacts" / "recording.webm").exists()
        if reuse:
            _, problems = check_recording(guide_dir, cfg)
            if not problems:
                print("[run_guide] stage 2 skipped: existing recording matches all inputs")
                stage_walls[STAGES[n]] = 0.0
                continue
            print("[run_guide] existing recording REJECTED:")
            for reason in problems:
                print(f"[run_guide]   - {reason}")
            if not args.force:
                print("[run_guide] nothing was overwritten; add --force to re-record")
                return 2
        if args.force:
            cmd += ["--force"]
        if n == 2 and args.confirm_data_reset:
            cmd += ["--confirm-data-reset"]
        if n == 2 and args.recover:
            cmd += ["--recover"]

        print(f"\n===== PROCESS: {script.name} =====", flush=True)
        t = time.monotonic()
        r = subprocess.run(cmd, cwd=str(scripts_dir))
        wall = round(time.monotonic() - t, 2)
        stage_walls[script.name] = wall
        print(f"===== {script.name} exit={r.returncode} wall={wall}s =====", flush=True)
        if r.returncode != 0:
            after = vm_snapshot()
            merged = {"status": "failed", "failed_stage": script.name,
                      "orchestrator_wall_s": stage_walls,
                      "system_ram_before": before, "system_ram_after": after}
            (guide_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            (guide_dir / "artifacts" / "measurements.json").write_text(
                json.dumps(merged, indent=2), encoding="utf-8")
            print("[run_guide] FAILED (fail-fast). See artifacts/measurements.json")
            return r.returncode

    after = vm_snapshot()
    print(f"\n[run_guide] system RAM after: {after}")
    artifacts = guide_dir / "artifacts"
    summary = {"status": "ok", "guide_dir": str(guide_dir),
               "orchestrator_wall_s": stage_walls,
               "system_ram_before": before, "system_ram_after": after,
               "runtime": info["runtime_home"], "stages": {}}
    for name in ("measurements_stage1.json", "measurements_stage2.json",
                 "measurements_stage3.json"):
        p = artifacts / name
        if p.exists():
            summary["stages"][name] = json.loads(p.read_text(encoding="utf-8"))
    summary["files"] = {}
    for p in sorted(guide_dir.rglob("*")):
        if p.is_file():
            summary["files"][str(p.relative_to(guide_dir))] = p.stat().st_size
    (artifacts / "measurements.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[run_guide] DONE. Final MP4: {guide_dir / (guide_dir.name + '.mp4')}")
    print(f"[run_guide] merged measurements: {artifacts / 'measurements.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
