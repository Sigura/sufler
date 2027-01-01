"""Pictures fitted to a vision provider's size, and the text of strips joined back together."""

from __future__ import annotations

import base64
import difflib
import io
import math

import numpy as np
from PIL import Image, ImageChops

MIN_FONT_PX = 10  # a picture is not shrunk so far that its smallest text drops under this
STRIP_OVERLAP = 0.1  # strips share a tenth of their height, so no line is only ever cut
MIN_STRIP_PX = 64
CONTENT_DIFF = 24  # how far a pixel's colour is from the background to count as content
CONTENT_MARGIN_PX = 16


def _png(image: Image.Image) -> str:
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return base64.b64encode(out.getvalue()).decode()


def _content(image: Image.Image) -> tuple[int, int, int, int] | None:
    """The box around what differs from the background (the colour most corners share), with
    CONTENT_MARGIN_PX around it; None for a picture of the background only."""
    width, height = image.size
    corners = [
        image.getpixel(xy)
        for xy in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1))
    ]
    background = max(corners, key=corners.count)
    differs = ImageChops.difference(image, Image.new("RGB", image.size, background)).convert("L")
    box = differs.point(lambda v: 255 if v > CONTENT_DIFF else 0).getbbox()
    if box is None:
        return None
    m = CONTENT_MARGIN_PX
    return max(0, box[0] - m), max(0, box[1] - m), min(width, box[2] + m), min(height, box[3] + m)


def image_pieces(png: str, max_pixels: int, min_font: float | None) -> list[str]:
    """The PNG (base64) to send a provider that takes at most `max_pixels`, cut to its content
    (an empty margin only costs pixels, and a model invents text for an empty picture): one
    picture shrunk to fit, or, when that would draw the smallest text (`min_font`, in the
    picture's pixels) under MIN_FONT_PX, horizontal strips at the scale that keeps it there, each
    within `max_pixels` and overlapping the next by STRIP_OVERLAP; a strip with nothing in it is
    left out. A picture that fits as it is goes unchanged."""
    with Image.open(io.BytesIO(base64.b64decode(png))) as opened:
        # Pillow clips 16-bit grey to white when it converts it: scale it to 8 bits first.
        if opened.mode.startswith("I"):
            grey = np.asarray(opened, dtype=np.uint32) >> 8
            image = Image.fromarray(grey.clip(0, 255).astype(np.uint8)).convert("RGB")
        else:
            image = opened.convert("RGB")
    box = _content(image)
    if box is None:
        return [png]
    whole = box == (0, 0, *image.size)
    image = image.crop(box)
    width, height = image.size
    scale = min(1.0, math.sqrt(max_pixels / (width * height)))
    if min_font and min_font * scale < MIN_FONT_PX:
        scale = min(1.0, MIN_FONT_PX / min_font)
    if scale == 1.0 and width * height <= max_pixels:
        return [png] if whole else [_png(image)]
    if scale < 1.0:
        size = (max(1, math.floor(width * scale)), max(1, math.floor(height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)
        width, height = size
    if width * MIN_STRIP_PX > max_pixels:
        # So wide that even the lowest strip is too big: the text has to shrink after all.
        size = (max_pixels // MIN_STRIP_PX, max(1, height * max_pixels // MIN_STRIP_PX // width))
        image = image.resize(size, Image.Resampling.LANCZOS)
        width, height = size
    if width * height <= max_pixels:
        return [_png(image)]
    strip = max_pixels // width
    step = max(1, int(strip * (1 - STRIP_OVERLAP)))
    pieces: list[str] = []
    top = 0
    while True:
        bottom = min(height, top + strip)
        piece = image.crop((0, top, width, bottom))
        if _content(piece) is not None:
            pieces.append(_png(piece))
        if bottom >= height:
            return pieces
        top += step


def _same_line(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, a.strip(), b.strip()).ratio() >= 0.8


def _join_two(a: list[str], b: list[str]) -> list[str]:
    # The overlap's lines end one strip and start the next; a line the cut went through may be
    # misread at either edge, so one such line on each side may be left out of the match.
    best = (0, 0, 0)
    for cut_a in (0, 1):
        for cut_b in (0, 1):
            for k in range(min(len(a) - cut_a, len(b) - cut_b), best[0], -1):
                tail = a[len(a) - cut_a - k : len(a) - cut_a]
                if all(_same_line(x, y) for x, y in zip(tail, b[cut_b : cut_b + k], strict=True)):
                    best = (k, cut_a, cut_b)
                    break
    k, cut_a, cut_b = best
    if not k:
        return a + b
    return a[: len(a) - cut_a] + b[cut_b + k :]


def join_strips(texts: list[str]) -> str:
    """The text of strips read one by one, with the lines of each overlap kept once."""
    lines: list[str] = []
    for text in texts:
        piece = text.strip("\n").splitlines()
        lines = _join_two(lines, piece) if lines else piece
    return "\n".join(lines)
