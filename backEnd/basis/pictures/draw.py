"""Drawing helpers the step pictures share (EVAL_REPORT 170): a caption band with the step's
number, title and plain-words lines above the picture, colour keys, and the encoders.

Pillow's bundled font (``ImageFont.load_default(size=...)``), so a picture draws the same on a
laptop and in the worker's image. Pure and CPU-bound: callers run these on a thread.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Final

from PIL import Image, ImageDraw, ImageFont

Colour = tuple[int, int, int]

PAPER: Final[Colour] = (250, 250, 248)
INK: Final[Colour] = (25, 25, 25)
HEAD_INK: Final[Colour] = (15, 60, 45)
SOFT_INK: Final[Colour] = (70, 70, 70)
JPEG_QUALITY: Final = 85


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def captioned(
    picture: Image.Image,
    title: str,
    lines: Sequence[str] = (),
    keys: Sequence[tuple[Colour, str]] = (),
) -> Image.Image:
    """``picture`` under a band holding ``title``, the ``lines`` and a colour key per
    ``keys`` entry (a swatch and its meaning)."""
    width = picture.width
    title_px, line_px = 26, 19
    key_rows = 1 if keys else 0
    band = 18 + title_px + 10 + len(lines) * (line_px + 6) + key_rows * (line_px + 12) + 8
    out = Image.new("RGB", (width, band + picture.height), PAPER)
    draw = ImageDraw.Draw(out)
    draw.text((16, 14), title, font=font(title_px), fill=HEAD_INK)
    y = 18 + title_px + 10
    for line in lines:
        draw.text((16, y), line, font=font(line_px), fill=INK)
        y += line_px + 6
    if keys:
        x = 16
        y += 4
        for colour, meaning in keys:
            draw.rectangle((x, y + 2, x + 18, y + 20), fill=colour, outline=(120, 120, 120))
            draw.text((x + 26, y), meaning, font=font(line_px), fill=SOFT_INK)
            right = draw.textbbox((x + 26, y), meaning, font=font(line_px))[2]
            x = int(right) + 24
    out.paste(picture.convert("RGB"), (0, band))
    return out


def banner(picture: Image.Image, text: str) -> None:
    """A dark strip across the top of ``picture`` with ``text`` (what the step could not
    do), drawn in place."""
    draw = ImageDraw.Draw(picture)
    draw.rectangle((0, 0, picture.width, 44), fill=(20, 20, 24))
    draw.text((14, 10), text[:110], font=font(20), fill=(255, 210, 90))


def label(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int = 20) -> None:
    """White text with a black edge, readable on any picture."""
    draw.text(
        xy, text, font=font(size), fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0)
    )


def jpeg(image: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def sheet(pictures: Sequence[Image.Image], title: str, columns: int = 2) -> Image.Image:
    """The pictures side by side, ``columns`` a row, under ``title``: the step-by-step walk
    the founder reads (each picture keeps its own caption)."""
    if not pictures:
        raise ValueError("a sheet needs at least one picture")
    cell_w = max(p.width for p in pictures)
    rows = (len(pictures) + columns - 1) // columns
    row_h = [max(p.height for p in pictures[r * columns : (r + 1) * columns]) for r in range(rows)]
    gap, head = 24, 70
    out = Image.new(
        "RGB",
        (gap + columns * (cell_w + gap), head + sum(row_h) + gap * rows),
        PAPER,
    )
    draw = ImageDraw.Draw(out)
    draw.text((gap, 20), title, font=font(30), fill=INK)
    y = head
    for r in range(rows):
        for c in range(columns):
            index = r * columns + c
            if index < len(pictures):
                out.paste(pictures[index].convert("RGB"), (gap + c * (cell_w + gap), y))
        y += row_h[r] + gap
    return out
