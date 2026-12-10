"""Load real font faces and draw the exact text chosen for each group."""

from functools import lru_cache
from pathlib import Path
import unicodedata

from PIL import Image, ImageDraw, ImageFont

from geometry import SUPERSAMPLE, affine_quad, check_size, project

FONT_CANDIDATES = {
    "bold": (
        ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2, None),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2, None),
        ("C:/Windows/Fonts/msyhbd.ttc", 0, None),
    ),
    "thin": (
        ("/System/Library/Fonts/STHeiti Light.ttc", 1, None),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Light.ttc", 2, None),
        ("C:/Windows/Fonts/msyhl.ttc", 0, None),
    ),
}


@lru_cache(maxsize=16)
def font_at(spec, size):
    path, index, weight = spec
    font = ImageFont.truetype(str(path), size, index=index)
    if weight is not None:
        try:
            axes = font.get_variation_axes()
            axis = next(i for i, item in enumerate(axes) if item["name"] == b"Weight")
        except (OSError, StopIteration) as error:
            raise ValueError(f"{path} does not expose a variable Weight axis") from error
        if not axes[axis]["minimum"] <= weight <= axes[axis]["maximum"]:
            raise ValueError(f"weight {weight} is outside the range of {path}")
        values = [item["default"] for item in axes]
        values[axis] = weight
        font.set_variation_by_axes(values)
    return font


def face_for(text, weight, overrides, samples):
    specs = (overrides[weight],) if weight in overrides else FONT_CANDIDATES[weight]
    first_missing = ()
    for spec in specs:
        if not Path(spec[0]).is_file():
            continue
        font = font_at(spec, samples)
        missing_mark = bytes(font.getmask("\U0010FFFF"))
        missing = [char for char in dict.fromkeys(text) if not char.isspace()
                   and bytes(font.getmask(char)) == missing_mark]
        if not missing:
            return font
        first_missing = missing
    option = f"--{weight}-font"
    if first_missing:
        raise ValueError(f"font missing glyph(s) {''.join(first_missing)!r}; use {option}")
    raise ValueError(f"no {weight} CJK face found; use {option}")


def draw_mask(text, font):
    left, top, right, bottom = font.getbbox(text)
    width, height = max(1, right - left), max(1, bottom - top)
    check_size(width, height)
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).text((-left, -top), text, fill=255, font=font)
    box = mask.getbbox()
    return mask.crop(box) if box else None


def join_glyphs(text_masks, group, ink_height):
    vertical = group.get("direction") == "vertical"
    tracking = group.get("tracking", 0.12 if vertical else 0.04) * ink_height
    transforms = group.get("glyphs", [{} for _ in text_masks])
    position = 0.0
    pieces = []
    for mask, transform in zip(text_masks, transforms):
        if mask is None:
            position += ink_height * 0.33 + tracking
            continue
        width, height = mask.size
        scale = transform.get("scale", (1, 1))
        advance = (height * scale[1] if vertical else width * scale[0])
        center = (0, position + advance / 2) if vertical else (position + advance / 2, 0)
        offset_x, offset_y = transform.get("offset", (0, 0))
        center = center[0] + offset_x * ink_height, center[1] + offset_y * ink_height
        quad = affine_quad(width, height, center, scale, transform.get("rotation", 0),
                           transform.get("shear_x", 0))
        tile, (x, y) = project(mask, quad, samples=1)
        pieces.append((tile, x, y))
        position += advance + tracking
    left = min(x for _, x, _ in pieces)
    top = min(y for _, _, y in pieces)
    right = max(x + tile.width for tile, x, _ in pieces)
    bottom = max(y + tile.height for tile, _, y in pieces)
    check_size(right - left, bottom - top)
    ink = Image.new("L", (right - left, bottom - top))
    for tile, x, y in pieces:
        ink.paste(255, (x - left, y - top), tile)
    return ink.crop(ink.getbbox())


def group_ink(group, short_edge, overrides):
    text = group["text"]
    if not text.strip():
        raise ValueError("a text group must contain visible text")
    if any(unicodedata.category(char) == "Cc" for char in text):
        raise ValueError("control characters are not allowed in a text group")
    independent = "glyphs" in group or "tracking" in group or group.get("direction") == "vertical"
    if independent and any(unicodedata.category(char)[0] == "M" or char == "\u200d" for char in text):
        raise ValueError("per-glyph layout requires standalone characters")
    if "glyphs" in group and len(group["glyphs"]) != len(text):
        raise ValueError("glyphs must match the number of characters, including spaces")

    ink_height = max(3, round(short_edge * group["size"] * SUPERSAMPLE))
    font = face_for(text, group["weight"], overrides, ink_height)
    units = list(text) if independent else [text]
    masks = [draw_mask(unit, font) for unit in units]
    reference_height = max((mask.height for mask in masks if mask), default=0)
    if not reference_height:
        raise ValueError("font produced no ink")
    ratio = ink_height / reference_height
    for index, mask in enumerate(masks):
        if mask is None:
            continue
        width, height = max(1, round(mask.width * ratio)), max(1, round(mask.height * ratio))
        check_size(width, height)
        masks[index] = mask.resize((width, height), Image.Resampling.LANCZOS)
    ink = join_glyphs(masks, group, ink_height) if independent else masks[0]
    return ink, font.getname()
