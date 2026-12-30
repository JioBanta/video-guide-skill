"""Narration timing: scene windows derived from measured audio durations."""


def scene_windows(durations, lead_in_s=0.5, pad_s=0.4, tail_s=0.5):
    """Return ([(start, end), ...] per scene, total narration duration)."""
    windows = []
    cursor = lead_in_s
    for d in durations:
        windows.append((cursor, cursor + d))
        cursor += d + pad_s
    total = cursor - pad_s + tail_s if durations else lead_in_s + tail_s
    return windows, total


CUT_TAIL_S = 0.5           # kept before the picture changes again
_PIXEL_DELTA, _PIXELS = 24, 40  # at 160x90: smaller differences count as unchanged


def picture_changed(a, b, pixels=_PIXELS):
    diff = a.astype("int16") - b.astype("int16")
    return int((abs(diff) > _PIXEL_DELTA).sum()) > pixels


def static_cuts(frames, spans, fps, max_loading_s):
    """Frame ranges [a, b) to remove: the middle of unchanging stretches inside loading spans.

    Any visible change (a response, a toast, new content) ends a stretch, so it
    is kept, with max_loading_s of the screen before it.
    """
    keep = max(int(max_loading_s * fps), int(CUT_TAIL_S * fps) + 1)
    tail = int(CUT_TAIL_S * fps)
    cuts = []
    for start, end in spans:
        i, end = max(start, 0), min(end, len(frames))
        while i < end:
            j = i + 1
            while j < end and not picture_changed(frames[i], frames[j]):
                j += 1
            if j - i > keep:
                cuts.append((i + keep - tail, j - tail))
            i = j
    return cuts


def remap(frame, cuts):
    """Frame number after the cuts are removed."""
    return frame - sum(min(max(frame - a, 0), b - a) for a, b in cuts)


def srt_timestamp(seconds):
    """Format seconds as SRT timestamp HH:MM:SS,mmm."""
    ms_total = int(round(seconds * 1000))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
