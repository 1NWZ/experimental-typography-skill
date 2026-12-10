#!/usr/bin/env python3
"""Bind an ordered image batch and composite a V4 layout to lossless PNGs."""

import argparse
import hashlib
from io import BytesIO
import json
from math import atan2, degrees
import os
from pathlib import Path
import sys
from tempfile import mkstemp
import unicodedata

from jsonschema import Draft202012Validator
import numpy as np
from PIL import Image, ImageChops, ImageCms, ImageDraw, ImageOps

from geometry import SUPERSAMPLE, affine_quad, project, warp_local
from glyphs import group_ink

VERSION = "4.0"
REFERENCES = Path(__file__).resolve().parents[1] / "references"


def reject_constant(token):
    raise ValueError(f"invalid JSON number: {token}")


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def read_json(path, schema):
    data = json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant,
                      object_pairs_hook=unique_fields)
    validator = Draft202012Validator(json.loads(
        (REFERENCES / f"{schema}.schema.json").read_text(encoding="utf-8")))
    errors = sorted(validator.iter_errors(data), key=lambda error: error.json_path)
    if errors:
        detail = "\n".join(f"{error.json_path}: {error.message}" for error in errors[:8])
        raise ValueError(f"{path.name} does not match {schema}.schema.json\n{detail}")
    return data


def open_source(path, expected_hash=None):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_hash is not None and digest != expected_hash:
        raise ValueError(f"source SHA-256 changed: {path.name}; bind the intended file")
    with Image.open(BytesIO(raw)) as original:
        if getattr(original, "n_frames", 1) != 1:
            raise ValueError("source must be a single static photo")
        normalized = ImageOps.exif_transpose(original)
    return normalized, digest


def write_new(path, writer):
    """Publish a completed file without replacing any existing file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            writer(stream)
        os.link(temporary, path)
    finally:
        Path(temporary).unlink()


def log(value, stream=sys.stdout):
    print(json.dumps(value, ensure_ascii=False), file=stream, flush=True)


def bind(args):
    if not 1 <= len(args.images) <= 999:
        raise ValueError("bind expects 1–999 photos explicitly listed in upload order")
    sources = []
    for index, supplied_path in enumerate(args.images, start=1):
        path = supplied_path.resolve(strict=True)
        image, digest = open_source(path)
        sources.append({"id": f"{index:03d}", "path": str(path), "sha256": digest,
                        "width": image.width, "height": image.height})
    data = json.dumps({"version": VERSION, "sources": sources}, ensure_ascii=False, indent=2)
    write_new(args.output, lambda output: output.write((data + "\n").encode("utf-8")))
    log({"bound": len(sources), "manifest": str(args.output)})
    return 0


def prepare_photo(photo):
    """Retain native RGB(A) samples and profile. Normalize non-RGB inputs."""
    icc = photo.info.get("icc_profile")
    alpha = "A" in photo.getbands() or "transparency" in photo.info
    mode = "RGBA" if alpha else "RGB"
    if photo.mode in ("I", "F", "I;16", "I;16L", "I;16B", "I;16N", "RGBa", "La"):
        raise ValueError(f"convert source mode {photo.mode!r} to tagged RGB(A) PNG first")
    converter = None
    if icc:
        profile = ImageCms.getOpenProfile(BytesIO(icc))
        space = profile.profile.xcolor_space.strip()
        if space == "RGB":
            converter = ImageCms.buildTransformFromOpenProfiles(
                ImageCms.createProfile("sRGB"), profile, "RGB", "RGB")
        elif (space, photo.mode) in (("CMYK", "CMYK"), ("GRAY", "L"), ("GRAY", "LA")):
            srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
            source = photo.getchannel("L") if photo.mode == "LA" else photo
            base = ImageCms.profileToProfile(source, profile, srgb, outputMode="RGB")
            if alpha:
                base.putalpha(photo.convert("RGBA").getchannel("A"))
            return base, srgb.tobytes(), None
        else:
            raise ValueError(f"unsupported source mode/profile combination: {photo.mode}/{space}")
    elif photo.mode == "CMYK":
        raise ValueError("untagged CMYK source requires conversion to tagged RGB first")
    return photo.convert(mode), icc, converter


def protected_regions(size, polygons):
    if not polygons:
        return None
    region = Image.new("1", size)
    draw = ImageDraw.Draw(region)
    width, height = size
    for polygon in polygons:
        nodes = [(round(x * width), round(y * height)) for x, y in polygon]
        draw.polygon(nodes, fill=1)
    return region


def placement(size, group, mask):
    width, height = size
    if "quad" in group:
        target = np.array(group["quad"]) * (width, height)
        diagonal_shift = target[0] + target[2] - target[1] - target[3]
        if np.linalg.norm(diagonal_shift) < 1.0:
            raise ValueError("quad has parallel opposite sides; use anchor for an affine transform")
        return target
    cx, cy = np.array(group["anchor"]) * (width, height)
    return affine_quad(mask.width / SUPERSAMPLE, mask.height / SUPERSAMPLE, (cx, cy),
                       group.get("scale", (1, 1)), group.get("rotation", 0),
                       group.get("shear_x", 0))


def measure_guide(size, target, guide):
    start, end = np.array(guide["points"]) * size
    reference = end - start
    if not np.any(reference):
        raise ValueError("guide points must be distinct")
    side = ("top", "right", "bottom", "left").index(guide["edge"])
    edge = target[(side + 1) % 4] - target[side]
    cross = reference[0] * edge[1] - reference[1] * edge[0]
    angle = degrees(atan2(abs(cross), abs(reference @ edge)))
    return {"feature": guide["feature"], "edge": guide["edge"], "angle_degrees": round(angle, 1)}


def ink_patch(size, group, fonts):
    if group["weight"] == "bold":
        text = group["text"]
        name = unicodedata.name(text, "") if len(text) == 1 else ""
        if not name.startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")):
            raise ValueError("the bold group must be one Han character")
    mask, font_face = group_ink(group, min(size), fonts)
    if "warp" in group:
        mask = warp_local(mask, group["warp"])
    target = placement(size, group, mask)
    alpha, (x, y) = project(mask, target)
    box = max(0, x), max(0, y), min(size[0], x + alpha.width), min(size[1], y + alpha.height)
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("text group is outside the photo")
    clipped = alpha.crop((box[0] - x, box[1] - y, box[2] - x, box[3] - y))
    full_mass = int(np.asarray(alpha).sum())
    visible_mass = int(np.asarray(clipped).sum())
    if not visible_mass:
        raise ValueError("group has no visible ink")
    if visible_mass < 0.998 * full_mass and not group.get("allow_crop", False):
        raise ValueError("group clips at the photo edge; adjust geometry or allow_crop")

    opacity = group.get("opacity", 1)
    if opacity != 1:
        clipped = clipped.point([round(value * opacity) for value in range(256)])
    tight = clipped.getbbox()
    if not tight:
        raise ValueError("group has no ink at the requested opacity")
    bounds = tuple(value + origin for value, origin in zip(tight, box[:2] * 2))
    patch = clipped.crop(tight)
    summary = {
        "text": group["text"],
        "bounds": bounds,
        "visible_fraction": round(visible_mass / full_mass, 5),
        "font_face": font_face,
        "span_fraction": (round(patch.width / size[0], 4), round(patch.height / size[1], 4)),
    }
    custom_font = fonts.get(group["weight"])
    if custom_font and custom_font[2] is not None:
        summary["font_weight_axis"] = custom_font[2]
    if "guide" in group:
        summary["guide"] = measure_guide(size, target, group["guide"])
    return patch, bounds, summary


def composite(photo, design, fonts):
    base, icc, converter = prepare_photo(photo)
    canvas = base.convert("RGBA")
    protected = protected_regions(canvas.size, design.get("keep_clear"))
    all_ink = Image.new("L", canvas.size)
    summaries = []
    for index, group in enumerate(design["groups"], start=1):
        try:
            alpha, bounds, summary = ink_patch(canvas.size, group, fonts)
            if protected is not None:
                reserved = protected.crop(bounds).convert("L")
                if ImageChops.multiply(alpha, reserved).getbbox():
                    raise ValueError("ink overlaps a protected subject region")
        except (ValueError, OSError) as error:
            raise ValueError(f"group {index} {group['text']!r}: {error}") from error

        swatch = Image.new("RGB", (1, 1), group["color"])
        if converter is not None:
            swatch = ImageCms.applyTransform(swatch, converter)
        overlay = Image.new("RGBA", alpha.size, swatch.getpixel((0, 0)) + (255,))
        overlay.putalpha(alpha)
        canvas.paste(Image.alpha_composite(canvas.crop(bounds), overlay), bounds[:2])
        all_ink.paste(ImageChops.lighter(all_ink.crop(bounds), alpha), bounds[:2])
        summaries.append(summary)
    covered = int(np.asarray(all_ink).sum()) / (255 * base.width * base.height)
    result = canvas.convert(base.mode)
    result.info.clear()
    return result, icc, all_ink, {"ink_coverage": covered, "groups": summaries}


def chosen_fonts(args):
    fonts = {}
    for weight in ("thin", "bold"):
        path = getattr(args, f"{weight}_font")
        index = getattr(args, f"{weight}_index")
        axis = getattr(args, f"{weight}_axis")
        if path:
            fonts[weight] = (path.resolve(strict=True), index, axis)
        elif index or axis is not None:
            raise ValueError(f"--{weight}-index/axis require --{weight}-font")
    return fonts


def render(args):
    manifest = read_json(args.manifest, "sources")["sources"]
    plan = read_json(args.layout, "layout")["photos"]
    ids = [entry["id"] for entry in manifest]
    if len(ids) != len(set(ids)) or ids != [design["source_id"] for design in plan]:
        raise ValueError("layout IDs must match all manifest sources in the same upload order")
    selected = set(args.only or ids)
    if selected.difference(ids):
        raise ValueError("unknown --only source ID")
    fonts = chosen_fonts(args)
    failed = False
    for entry, design in zip(manifest, plan):
        source_id = entry["id"]
        if source_id not in selected:
            continue
        try:
            if entry["sha256"] != design["source_sha256"]:
                raise ValueError("layout belongs to a different bound source")
            path = args.manifest.parent / entry["path"]
            source, digest = open_source(path, entry["sha256"])
            if source.size != (entry["width"], entry["height"]):
                raise ValueError("source dimensions differ from the manifest")
            result, icc, _, summary = composite(source, design, fonts)
            dest = args.output_dir / f"{source_id}.png"
            write_new(dest, lambda output: result.save(output, format="PNG", icc_profile=icc))
            log({"id": source_id, "sha256": digest, "size": list(result.size),
                 "output": str(dest), **summary})
        except (OSError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError) as error:
            failed = True
            log({"id": source_id, "error": str(error)}, sys.stderr)
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    binder = commands.add_parser("bind", help="lock the explicit ordered input photos")
    binder.add_argument("images", type=Path, nargs="+")
    binder.add_argument("-o", "--output", type=Path, required=True)
    binder.set_defaults(command=bind)
    renderer = commands.add_parser("render", help="render layouts for a locked batch")
    renderer.add_argument("manifest", type=Path)
    renderer.add_argument("layout", type=Path)
    renderer.add_argument("-o", "--output-dir", type=Path, required=True)
    renderer.add_argument("--only", action="append", metavar="ID")
    for weight in ("thin", "bold"):
        renderer.add_argument(f"--{weight}-font", type=Path)
        renderer.add_argument(f"--{weight}-index", type=int, default=0)
        renderer.add_argument(f"--{weight}-axis", type=int, metavar="WEIGHT")
    renderer.set_defaults(command=render)
    args = parser.parse_args()
    try:
        return args.command(args)
    except (OSError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
