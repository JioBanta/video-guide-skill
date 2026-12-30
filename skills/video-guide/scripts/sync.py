"""Video-timeline sync: on-screen markers and frame analysis.

Playwright starts recording when the page is created, at a moment the client
cannot observe. So the timeline is measured from the video itself: a solid
full-screen marker is shown and removed just before timeline zero, and shown
again after the timeline ends. Both markers fall outside the final MP4.
"""
import subprocess

import imageio_ffmpeg
import numpy as np

MARKER_HOLD_S = 0.5
MIN_MARKER_S = 0.25

_NEXT_PAINT = "await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"

# A manual popover sits in the top layer, above app modals and any z-index.
_SHOW_MARKER = """async () => {
  const m = document.createElement('vg-sync-marker');
  m.setAttribute('popover', 'manual');
  const css = {position: 'fixed', inset: '0', width: '100vw', height: '100vh',
    'max-width': 'none', 'max-height': 'none', margin: '0', padding: '0', border: '0',
    background: '#ff00ff', display: 'block', opacity: '1', visibility: 'visible',
    'z-index': '2147483647', 'pointer-events': 'none', transition: 'none',
    animation: 'none', transform: 'none', filter: 'none'};
  for (const [k, v] of Object.entries(css)) m.style.setProperty(k, v, 'important');
  document.documentElement.appendChild(m);
  if (m.showPopover) m.showPopover();
  %s
}""" % _NEXT_PAINT

_HIDE_MARKER = """async () => {
  document.querySelectorAll('vg-sync-marker').forEach(m => m.remove());
  %s
}""" % _NEXT_PAINT


def show_marker(page):
    page.evaluate(_SHOW_MARKER)


def hide_marker(page):
    page.evaluate(_HIDE_MARKER)


def iter_frames(path, fps, size, pix_fmt="rgb24"):
    """Yield frames of `path` resampled to a constant `fps`, scaled to `size`."""
    w, h = size
    channels = 3 if pix_fmt == "rgb24" else 1
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(path), "-an", "-sn",
           "-vf", f"fps={int(fps)},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    n = w * h * channels
    try:
        while True:
            buf = proc.stdout.read(n)
            if len(buf) < n:
                break
            yield np.frombuffer(buf, np.uint8).reshape(h, w, channels)
    finally:
        proc.stdout.close()
        proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode {path} (rc={proc.returncode})")


def marker_runs(path, fps):
    """Return ([(first_frame, end_frame_exclusive), ...], total_frames)."""
    runs, start, i = [], None, -1
    for i, f in enumerate(iter_frames(path, fps, (64, 36))):
        r, g, b = f[..., 0], f[..., 1], f[..., 2]
        marked = float(((r > 180) & (g < 90) & (b > 180)).mean()) > 0.5
        if marked and start is None:
            start = i
        elif not marked and start is not None:
            runs.append((start, i))
            start = None
    total = i + 1
    if start is not None:
        runs.append((start, total))
    return runs, total


def measure_timeline(path, fps, end_marker_wall_s):
    """Locate timeline zero in the video and measure drift against the action clock."""
    runs, total = marker_runs(path, fps)
    runs = [r for r in runs if (r[1] - r[0]) / fps >= MIN_MARKER_S]
    if len(runs) != 2:
        raise RuntimeError(
            f"expected a start and an end sync marker in {path}, found {len(runs)}; "
            f"the timeline cannot be verified (did the page reload or cover the marker?)")
    offset = runs[0][1]
    video_span = (runs[1][0] - offset) / fps
    return {"offset_frames": offset, "video_offset_s": round(offset / fps, 3),
            "video_span_s": round(video_span, 3), "total_frames": total,
            "clock_drift_s": round(video_span - end_marker_wall_s, 3)}


def best_lag(final, source, offset, max_lag):
    """Lag (frames) at which final[i] best matches source[offset + i + lag].

    Returns (lag, measurable). measurable is False when the picture never changes
    enough for one lag to beat another.
    """
    errors = {}
    for lag in range(-max_lag, max_lag + 1):
        start = offset + lag
        skip = max(0, -start)
        n = min(len(final) - skip, len(source) - start - skip)
        if n < len(final) // 2:
            continue
        a = final[skip:skip + n].astype(np.int16)
        b = source[start + skip:start + skip + n].astype(np.int16)
        errors[lag] = float(np.abs(a - b).mean())
    if 0 not in errors:
        return None, False
    best = min(errors, key=errors.get)
    measurable = max(errors.values()) - errors[best] > 0.05
    if errors[0] <= errors[best] + 0.01:
        best = 0
    return best, measurable


def changed_frames(frames):
    """Boolean per frame: the picture differs visibly from the previous frame."""
    out = np.zeros(len(frames), dtype=bool)
    for i in range(1, len(frames)):
        diff = np.abs(frames[i].astype(np.int16) - frames[i - 1].astype(np.int16))
        out[i] = int((diff > 24).sum()) >= 6
    return out


def decode_audio(path, sample_rate):
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(path), "-vn",
           "-ac", "1", "-ar", str(int(sample_rate)), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode audio of {path}")
    return np.frombuffer(r.stdout, np.float32)


def audio_lag_s(decoded, reference, sample_rate, max_lag_s=2.0):
    """Offset of `decoded` against `reference` (positive = decoded is late)."""
    size = 1
    while size < len(decoded) + len(reference):
        size *= 2
    corr = np.fft.irfft(np.fft.rfft(decoded, size) * np.conj(np.fft.rfft(reference, size)), size)
    m = int(max_lag_s * sample_rate)
    window = np.concatenate([corr[-m:], corr[:m + 1]])
    return (int(np.argmax(window)) - m) / sample_rate
