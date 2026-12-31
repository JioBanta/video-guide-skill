"""Stage 3 with presentation effects: one pass from the recording to the final MP4.

Frames are decoded from the clean recording, composed with Pillow (zoom,
highlight, pointer, ripple, captions, fades, title cards) and encoded once.
"""
import subprocess
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from presentation import (camera_at, camera_keys, cue_times, ease, focus_windows,
                          key_windows, pointer_at, pointer_path, wrap_cues)
from pronunciation import substitute
from sync import iter_frames

ACCENT = (47, 128, 237)
DARK = (17, 19, 24)
MUTED = (168, 176, 190)
RIPPLE_S = 0.45
CHANGE_SHARE = 0.2       # of the picture, for a scene transition to apply
CHANGE_DELTA = 8         # light interfaces differ by little between views
CHECK_SIZE = (320, 180)
_ARROW = [(0, 0), (0, 27), (6.5, 21), (11, 31), (16, 29), (11.5, 19.5), (20, 19.5)]


# Bare file names: Pillow looks them up in the system's font folders.
_FONTS = {False: ("segoeui.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
          True: ("seguisb.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf",
                 "LiberationSans-Bold.ttf")}


def load_font(size, bold=False, path=None):
    for candidate in (path, *_FONTS[bold]):
        if candidate:
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


# For key labels: text fonts often lack the symbols a Mac keyboard shows.
_SYMBOL_FONTS = ("seguisym.ttf", "Apple Symbols.ttf", "DejaVuSans.ttf")
_SYMBOL_NAMES = {"\u2318": "Cmd", "\u21e7": "Shift", "\u2325": "Option", "\u2303": "Ctrl",
                 "\u23ce": "Enter", "\u21b5": "Enter", "\u232b": "Backspace", "\u21e5": "Tab",
                 "\u238b": "Esc"}


def draws(font, text):
    """Whether the font has every character, not just a box for the missing ones."""
    try:
        box = bytes(font.getmask("\U000f0000"))  # no font has this one
        return all(c.isspace() or bytes(font.getmask(c)) != box for c in text)
    except (AttributeError, TypeError):  # Pillow's built-in bitmap font
        return True


def key_cap(label, font):
    """(text, font) that a key label can be drawn with."""
    if draws(font, label):
        return label, font
    for name in _SYMBOL_FONTS:
        try:
            other = ImageFont.truetype(name, font.size)
        except OSError:
            continue
        if draws(other, label):
            return label, other
    for symbol, name in _SYMBOL_NAMES.items():
        label = label.replace(symbol, name)
    return label, font


def arrow_sprite(scale):
    big = 4
    w, h = int(24 * scale) + 4, int(35 * scale) + 4
    im = Image.new("RGBA", (w * big, h * big), (0, 0, 0, 0))
    pts = [((x * scale + 2) * big, (y * scale + 2) * big) for x, y in _ARROW]
    d = ImageDraw.Draw(im)
    d.polygon(pts, fill=(255, 255, 255, 255))
    d.line(pts + pts[:1], fill=(20, 22, 28, 255), width=int(1.8 * big), joint="curve")
    return im.resize((w, h), Image.Resampling.LANCZOS)


class Layout:
    """Where the application picture sits, preserving its aspect ratio."""

    def __init__(self, width, height, pres):
        sub = pres["subtitles"]
        self.width, self.height = width, height
        self.band = 0
        if sub["enabled"] and sub["placement"] == "band":
            self.band = max(int(round(height * 0.1)), int(sub["font_size"] * 2.6)) // 2 * 2
        self.pic_h = height - self.band
        self.pic_w = int(round(width * self.pic_h / height)) // 2 * 2
        self.x = (width - self.pic_w) // 2
        self.k = self.pic_h / height

    def view(self, frame, camera):
        """The picture for one camera position, resampled once."""
        cx, cy, scale = camera
        if scale <= 1.001:
            picture = frame if not self.band else \
                frame.resize((self.pic_w, self.pic_h), Image.Resampling.BICUBIC)
            origin = (0.0, 0.0, 1.0)
        else:
            w, h = self.width / scale, self.height / scale
            x0 = min(max(cx - w / 2, 0.0), self.width - w)
            y0 = min(max(cy - h / 2, 0.0), self.height - h)
            picture = frame.resize((self.pic_w, self.pic_h), Image.Resampling.BICUBIC,
                                   box=(x0, y0, x0 + w, y0 + h))
            origin = (x0, y0, scale)
        if self.band:
            canvas = Image.new("RGB", (self.width, self.height), DARK)
            canvas.paste(picture, (self.x, 0))
        else:
            canvas = picture.copy()
        return canvas, origin

    def point(self, x, y, origin):
        x0, y0, scale = origin
        return (self.x + (x - x0) * scale * self.k, (y - y0) * scale * self.k)

    def clip(self, rect):
        return (max(rect[0], self.x), max(rect[1], 0),
                min(rect[2], self.x + self.pic_w), min(rect[3], self.pic_h))


def title_card(width, height, title, lines, font=None):
    im = Image.new("RGB", (width, height), DARK)
    d = ImageDraw.Draw(im)
    big = load_font(int(height * 0.067), True, font)
    small = load_font(int(height * 0.031), False, font)
    wrapped = wrap_cues(title, 34)
    text = "\n".join(wrapped) if wrapped else title
    d.multiline_text((width / 2, height * 0.46), text, font=big, fill=(245, 247, 250),
                     anchor="mm", align="center", spacing=16)
    bar_y = height * 0.46 + int(height * 0.067) * (0.55 * (text.count("\n") + 1)) + 34
    d.rounded_rectangle((width / 2 - 60, bar_y, width / 2 + 60, bar_y + 6), 3, fill=ACCENT)
    for i, line in enumerate(x for x in lines if x):
        d.text((width / 2, bar_y + 56 + i * 48), line, font=small, fill=MUTED, anchor="mm")
    return im


def build_cues(scenes, clips, plan, rate, offset_s, max_chars):
    """Cues on the final timeline, generated from the approved narration."""
    cues = []
    for scene, samples, beat in zip(scenes, clips, plan["beats"]):
        texts = wrap_cues(scene["text"], max_chars)
        said = None  # a `spoken` override has no word-for-word match with the captions
        if not scene.get("spoken"):
            said = [len(substitute(t, scene.get("entries"))[0]) for t in texts]
        for text, (a, b) in zip(texts, cue_times(samples, rate, texts, said)):
            start = offset_s + beat["start_s"] + a
            cues.append({"unit": scene["name"], "text": text, "start_s": round(start, 3),
                         "end_s": round(offset_s + beat["start_s"] + b, 3)})
    for one, two in zip(cues, cues[1:]):
        one["end_s"] = min(one["end_s"], two["start_s"])
    return cues


class Composer:
    def __init__(self, cfg, pres, plan, scenes, width, height, fps):
        self.cfg, self.pres, self.plan, self.fps = cfg, pres, plan, fps
        self.layout = Layout(width, height, pres)
        self.windows, self.notes = focus_windows(plan, scenes, pres)
        self.keys, more = camera_keys(self.windows, width, height, pres)
        self.notes += more
        track = plan["track"]
        self.rest = tuple(track["rest"])
        self.path = pointer_path(track["moves"], track["clicks"], self.rest)
        self.clicks = track["clicks"]
        self.shortcuts = key_windows(plan, scenes, pres)
        self.key_font = load_font(max(int(height * 0.031), 10), True,
                                  pres["subtitles"].get("font"))
        self.caps = {label: key_cap(label, self.key_font)
                     for window in self.shortcuts for label in window["caps"]}
        self.notes += [f"key label {label!r} has a character no font here can draw"
                       for label, (text, font) in self.caps.items() if not draws(font, text)]
        self.arrow = arrow_sprite(float(pres["cursor"]["size"]))
        sub = pres["subtitles"]
        self.font = load_font(int(sub["font_size"]), True, sub.get("font"))
        self.zoomed_out_of_view = []
        # scenes that asked for a soft transition: (first second, last second)
        self.fades = []
        wanted = {s.get("id", i + 1) for i, s in enumerate(cfg.get("scenes") or [])
                  if s.get("transition") == "fade"}
        for sid in wanted:
            beats = [b for b in plan["beats"] if b["scene_id"] == sid]
            if beats:
                self.fades.append([beats[0]["start_s"] - 0.5, beats[-1]["done_s"] + 0.5])
        self.transitions = []
        self._previous = self._previous_small = self._blend = None

    def _transition(self, frame, t):
        small = np.asarray(frame.resize((160, 90), Image.Resampling.BILINEAR)
                           .convert("L"), np.int16)
        steps = int(round(float(self.pres["transition_s"]) * self.fps))
        if self._previous is not None and steps:
            window = next((f for f in self.fades if f[0] <= t <= f[1]), None)
            if window and (np.abs(small - self._previous_small) > CHANGE_DELTA).mean() > CHANGE_SHARE:
                self._blend = [self._previous, 0, steps]
                self.fades.remove(window)
                self.transitions.append(round(t, 2))
        self._previous, self._previous_small = frame, small
        if not self._blend:
            return frame, False
        old, n, total = self._blend
        self._blend = None if n + 1 >= total else [old, n + 1, total]
        return Image.blend(old, frame, (n + 1) / (total + 1)), True

    def frame(self, array, n, captions):
        """(composed image, rectangles drawn on the picture, untouched view?)."""
        t = n / self.fps
        source = Image.fromarray(array)
        source, blended = self._transition(source, t)
        camera = camera_at(self.keys, t)
        canvas, origin = self.layout.view(source, camera)
        d = ImageDraw.Draw(canvas, "RGBA")
        drawn = []
        for w in self.windows:
            if not (w["highlight"] and self.pres["highlight"]["enabled"]
                    and w["arrive"] <= t <= w["end"]):
                continue
            alpha = ease(min(t - w["arrive"], w["end"] - t) / 0.2)
            x, y, bw, bh = w["box"]
            a = self.layout.point(x - 6, y - 6, origin)
            b = self.layout.point(x + bw + 6, y + bh + 6, origin)
            rect = self.layout.clip((*a, *b))
            if rect[2] > rect[0] and rect[3] > rect[1]:
                d.rounded_rectangle(rect, 10, outline=ACCENT + (int(235 * alpha),), width=4)
                drawn.append(rect)
        if camera[2] > 1.001:
            for w in self.windows:
                if w["zoom"] and w["arrive"] + 0.2 <= t <= w["end"] - 0.5:
                    x, y, bw, bh = w["box"]
                    px, py = self.layout.point(x + bw / 2, y + bh / 2, origin)
                    if not (self.layout.x <= px <= self.layout.x + self.layout.pic_w
                            and 0 <= py <= self.layout.pic_h):
                        self.zoomed_out_of_view.append(w["label"])
        if self.pres["cursor"]["enabled"]:
            if self.pres["cursor"]["click_ripple"]:
                for c in self.clicks:
                    age = t - c["t"]
                    if 0 <= age < RIPPLE_S:
                        px, py = self.layout.point(c["x"], c["y"], origin)
                        r = 8 + 28 * ease(age / RIPPLE_S)
                        fade = 1 - age / RIPPLE_S
                        d.ellipse((px - r, py - r, px + r, py + r), width=4,
                                  outline=ACCENT + (int(230 * fade),),
                                  fill=ACCENT + (int(60 * fade),))
                        drawn.append((px - r, py - r, px + r, py + r))
            px, py = self.layout.point(*pointer_at(self.path, t, self.rest), origin)
            if self.layout.x <= px < self.layout.x + self.layout.pic_w and 0 <= py < self.layout.pic_h:
                spot = (int(round(px)) - 2, int(round(py)) - 2)
                canvas.paste(self.arrow, spot, self.arrow)
                drawn.append((spot[0], spot[1], spot[0] + self.arrow.width,
                              spot[1] + self.arrow.height))
        cue = next((c for c in captions if c[0] <= t < c[1]), None)
        if cue and self.pres["subtitles"]["enabled"]:
            drawn += self._caption(d, cue[2], drawn)
        drawn += self._shortcut(d, t, drawn)
        return canvas, drawn, camera[2] <= 1.001 and not blended

    def _shortcut(self, d, t, busy):
        """Key caps for the latest `press`, where they hide nothing else drawn."""
        keys = next((k for k in self.shortcuts if k["start"] <= t < k["end"]), None)
        if not keys:
            return []
        alpha = ease(min(t - keys["start"] + 1 / self.fps, keys["end"] - t) / 0.15)
        shade = lambda colour, full=255: colour + (int(full * alpha),)
        lay = self.layout
        unit = lay.height / 1080
        cap_h, pad, gap = 64 * unit, 16 * unit, 40 * unit
        caps = [self.caps[label] for label in keys["caps"]]
        widths = [max(d.textlength(c, font=f) + 36 * unit, cap_h) for c, f in caps]
        width = sum(widths) + gap * (len(widths) - 1) + 2 * pad
        height = cap_h + 2 * pad
        x0 = lay.width / 2 - width / 2
        low, high = lay.pic_h - 32 * unit - height, 32 * unit
        places = [(x0, y, x0 + width, y + height)
                  for y in (low, low - height - pad, high, high + height + pad)]
        clear = lambda r: all(r[2] <= b[0] or r[0] >= b[2] or r[3] <= b[1] or r[1] >= b[3]
                              for b in busy)
        rect = next((r for r in places if clear(r)), places[0])
        d.rounded_rectangle(rect, 18 * unit, fill=shade(DARK, 230))
        x, middle = x0 + pad, rect[1] + height / 2
        for i, ((label, font), w) in enumerate(zip(caps, widths)):
            if i:
                d.text((x - gap / 2, middle), "+", font=self.key_font, fill=shade(MUTED),
                       anchor="mm")
            d.rounded_rectangle((x, middle - cap_h / 2, x + w, middle + cap_h / 2), 10 * unit,
                                fill=shade((245, 247, 250)))
            d.text((x + w / 2, middle), label, font=font, fill=shade(DARK), anchor="mm")
            x += w + gap
        return [rect]

    def _caption(self, d, text, busy):
        lay = self.layout
        box = d.multiline_textbbox((0, 0), text, font=self.font, align="center", spacing=4)
        w, h = box[2] - box[0], box[3] - box[1]
        if lay.band:
            cy = lay.pic_h + lay.band / 2
        else:  # over the picture: move to the top if something is happening below
            cy = lay.height - h / 2 - 48
            if any(r[3] > lay.height - h - 90 for r in busy):
                cy = h / 2 + 48
        rect = (lay.width / 2 - w / 2 - 24, cy - h / 2 - 14,
                lay.width / 2 + w / 2 + 24, cy + h / 2 + 14)
        if not lay.band:
            d.rounded_rectangle(rect, 12, fill=DARK + (222,))
        d.multiline_text((lay.width / 2, cy), text, font=self.font, fill=(255, 255, 255),
                         anchor="mm", align="center", spacing=4)
        return [] if lay.band else [rect]


def recording_frames(recording, fps, size, offset, cuts, count):
    """Frames of the recording on the demo timeline: pre-roll and cut loading removed."""
    removed = set()
    for a, b in cuts:
        removed.update(range(a, b))
    given = 0
    for i, frame in enumerate(iter_frames(recording, fps, size)):
        r = i - offset
        if r < 0 or r in removed:
            continue
        yield frame
        given += 1
        if given >= count:
            break
    if given < count:
        raise SystemExit(f"ERROR: recording has {given} usable frames but the plan needs "
                         f"{count}; refusing to truncate")


def _thumb(image):
    return np.asarray(image.convert("L").resize(CHECK_SIZE, Image.Resampling.BILINEAR), np.uint8)


def _mask(rects, width, height):
    keep = np.ones((CHECK_SIZE[1], CHECK_SIZE[0]), dtype=bool)
    kx, ky = CHECK_SIZE[0] / width, CHECK_SIZE[1] / height
    for x0, y0, x1, y1 in rects:
        keep[max(int(y0 * ky) - 2, 0):int(y1 * ky) + 3, max(int(x0 * kx) - 2, 0):int(x1 * kx) + 3] = False
    return keep


def render(out_path, recording, narration_wav, composer, captions, offset, intro_n, outro_n,
           st):
    """Encode intro + demo + outro in one pass. Returns reference data for verification."""
    pres, fps, lay = composer.pres, composer.fps, composer.layout
    width, height = lay.width, lay.height
    demo_n = composer.plan["total_frames"]
    total_n = intro_n + demo_n + outro_n
    title = composer.cfg.get("title") or "Feature guide"
    font = pres["subtitles"].get("font")
    fade_n = int(round(float(pres["fade_s"]) * fps))
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo",
           "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
           "-i", str(narration_wav), "-map", "0:v:0", "-map", "1:a:0",
           "-vf", "format=yuv420p", "-c:v", "libx264", "-preset", str(st["preset"]),
           "-crf", str(st["crf"]), "-c:a", "aac", "-b:a", "128k",
           "-t", f"{total_n / fps:.3f}", "-movflags", "+faststart", str(out_path)]
    log = Path(narration_wav).with_name("ffmpeg_encode.log")
    reference = []  # (frame number, thumbnail of the recording as placed, mask)
    with open(log, "wb") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err)
        try:
            write = lambda im: proc.stdin.write(im.tobytes())
            frames = recording_frames(recording, fps, (width, height), offset,
                                      composer.plan["cuts_frames"], demo_n)
            intro = title_card(width, height, title, [pres["intro"]["company"]], font)
            black = Image.new("RGB", (width, height), DARK)
            last = None
            for n, array in enumerate(frames):
                image, drawn, untouched = composer.frame(array, n, captions)
                if n == 0:
                    for i in range(intro_n):  # the card fades into the first demo frame
                        left = intro_n - i
                        card = Image.blend(black, intro, ease((i + 1) / max(fade_n, 1)))
                        if left <= fade_n:
                            card = Image.blend(card, image, (fade_n - left + 1) / (fade_n + 1))
                        write(card)
                if not intro_n and n < fade_n:
                    image = Image.blend(black, image, (n + 1) / (fade_n + 1))
                    untouched = False
                if not outro_n and n >= demo_n - fade_n:
                    image = Image.blend(image, black, (n - (demo_n - fade_n) + 1) / (fade_n + 1))
                    untouched = False
                if untouched:
                    placed, _ = lay.view(Image.fromarray(array), (width / 2, height / 2, 1.0))
                    captions_area = [(0, lay.pic_h, width, height)] if lay.band else []
                    reference.append((intro_n + n, _thumb(placed),
                                      _mask(drawn + captions_area, width, height)))
                write(image)
                last = image
            if outro_n:
                outro = title_card(width, height, pres["outro"]["text"] or title,
                                   [pres["intro"]["company"]], font)
                for i in range(outro_n):
                    card = outro
                    if i < fade_n:
                        card = Image.blend(last, outro, (i + 1) / (fade_n + 1))
                    if i >= outro_n - fade_n:
                        card = Image.blend(card, black, (i - (outro_n - fade_n) + 1) / (fade_n + 1))
                    write(card)
            proc.stdin.close()
            if proc.wait() != 0:
                raise SystemExit(f"ERROR: ffmpeg failed; see {log}")
        finally:
            if proc.poll() is None:
                proc.kill()
    return reference


def match_recording(final_video, reference, fps):
    """Compare untouched picture areas of the MP4 with the recording.

    Returns (95th percentile difference, best lag in frames, lag measurable).
    """
    wanted = {n for n, _, _ in reference}
    wanted |= {n + lag for n in wanted for lag in range(-3, 4)}
    final = {i: f[..., 0].astype(np.int16) for i, f in
             enumerate(iter_frames(final_video, fps, CHECK_SIZE, "gray")) if i in wanted}
    errors = {}
    for lag in range(-3, 4):
        errors[lag] = [float(np.abs(final[n + lag] - thumb.astype(np.int16))[keep].mean())
                       for n, thumb, keep in reference if n + lag in final and keep.any()]
    if not errors[0]:
        return None, None, False
    means = {lag: float(np.mean(v)) for lag, v in errors.items() if v}
    best = min(means, key=means.get)
    if means[0] <= means[best] + 0.02:
        best = 0
    return (float(np.percentile(errors[0], 95)), best,
            max(means.values()) - means[best] > 0.05)
