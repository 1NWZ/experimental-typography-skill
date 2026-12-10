"""Geometry, fidelity and batch regression tests using generated fixtures."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from jsonschema import Draft202012Validator
import numpy as np
from PIL import Image, ImageCms, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from geometry import corners, inverse_projective, warp_local
from render import composite, read_json


GROUPS = [
    {"text": "风", "weight": "bold", "color": "#184FE4", "size": 0.13,
     "quad": [[0.12, 0.2], [0.34, 0.16], [0.37, 0.31], [0.14, 0.38]],
     "guide": {"feature": "树冠上沿", "points": [[0.37, 0.31], [0.14, 0.38]], "edge": "bottom"}},
    {"text": "浮光", "weight": "thin", "color": "#9DC44D", "size": 0.11,
     "anchor": [0.74, 0.7], "scale": [0.38, 1.43], "direction": "vertical",
     "glyphs": [{}, {"rotation": -17, "offset": [0.08, 0.04]}],
     "warp": [{"center": [0.43, 0.44], "radius": 0.3, "offset": [0.09, -0.11]}]},
]


def custom_fonts():
    return {weight: Path(os.environ[key])
            for weight in ("bold", "thin")
            if (key := f"ET_{weight.upper()}_FONT") in os.environ}


def layout_for(entries):
    return {"version": "4.0", "photos": [
        {"source_id": entry["id"], "source_sha256": entry["sha256"],
         "design_note": "斜向左上，主体中部留空", "groups": deepcopy(GROUPS)}
        for entry in entries
    ]}


class GeometryTests(unittest.TestCase):
    def test_true_perspective_pins_four_corners(self):
        source = corners(120, 94)
        target = np.array([[20., 11.], [211., 68.], [179., 197.], [62., 145.]])
        inverse = np.array(inverse_projective(source, target))
        self.assertGreater(np.linalg.norm(inverse[-2:]), 0.001)
        positions = np.column_stack((target, np.ones(4)))
        mapped = (positions @ inverse[:6].reshape(2, 3).T
                  / (1 + target @ inverse[-2:])[:, None])
        np.testing.assert_allclose(mapped, source, atol=1e-7)
        with self.assertRaisesRegex(ValueError, "strictly convex"):
            inverse_projective(source, target[[0, 2, 1, 3]])

    def test_local_warp_moves_interior_with_pinned_edges(self):
        mask = Image.new("L", (200, 180))
        draw = ImageDraw.Draw(mask)
        draw.rectangle((2, 60, 198, 64), fill=255)
        warped = warp_local(mask, [{"center": [0.51, 0.3], "radius": 0.28,
                                    "offset": [0, 0.14]}])
        pixels = np.asarray(warped)
        self.assertLess(np.argmax(pixels[:, 7]), 67)
        self.assertGreater(np.argmax(pixels[:, 102]), 74)
        with self.assertRaisesRegex(ValueError, "nonzero"):
            warp_local(mask, [{"center": [0.5, 0.5], "radius": 0.28, "offset": [0, 0]}])


class LayoutTests(unittest.TestCase):
    def test_schema_constraints_and_review_plan(self):
        for name in ("layout", "sources"):
            schema = json.loads((ROOT / "references" / f"{name}.schema.json").read_text())
            Draft202012Validator.check_schema(schema)
        case = read_json(ROOT / "examples" / "review-layout.json", "layout")
        self.assertEqual(len(case["photos"]), 5)
        still_life = read_json(ROOT / "examples" / "melon-layout.json", "layout")["photos"][0]
        self.assertTrue(all("guide" in group for group in still_life["groups"]))
        schema = json.loads((ROOT / "references" / "layout.schema.json").read_text())
        validator = Draft202012Validator(schema)
        plan = layout_for([{"id": "001", "sha256": "a" * 64}])
        validator.validate(plan)
        groups = plan["photos"][0]["groups"]
        groups[1].update(weight="bold", text="树")
        self.assertFalse(validator.is_valid(plan))
        groups[1]["weight"] = "thin"
        groups[1].pop("warp")
        groups[0].pop("quad")
        groups[0]["anchor"] = [0.2, 0.3]
        self.assertFalse(validator.is_valid(plan))
        groups[0]["shear_x"] = 17
        self.assertTrue(validator.is_valid(plan))
        groups.extend(deepcopy([groups[1]] * 3))
        self.assertFalse(validator.is_valid(plan))

    def test_rgba_and_profile_preserved_outside_text(self):
        rng = np.random.default_rng(4)
        source = Image.fromarray(rng.integers(0, 256, (240, 320, 4), dtype=np.uint8))
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        source.info["icc_profile"] = profile
        fonts = {weight: (path, 0, None) for weight, path in custom_fonts().items()}
        result, icc, ink, summary = composite(source, {"groups": GROUPS}, fonts)
        self.assertEqual(result.mode, source.mode)
        self.assertEqual(result.size, source.size)
        self.assertEqual(icc, profile)
        painted = np.asarray(ink) > 0
        before, after = np.asarray(source), np.asarray(result)
        np.testing.assert_array_equal(before[~painted], after[~painted])
        self.assertTrue(np.any(before[painted] != after[painted]))
        self.assertEqual(len(summary["groups"]), 2)
        self.assertEqual(summary["groups"][0]["guide"],
                         {"feature": "树冠上沿", "edge": "bottom", "angle_degrees": 0.0})
        for entry in summary["groups"]:
            left, top, right, bottom = entry["bounds"]
            self.assertEqual(entry["span_fraction"],
                             (round((right - left) / source.width, 4),
                              round((bottom - top) / source.height, 4)))
            self.assertEqual(len(entry["font_face"]), 2)
            self.assertTrue(all(entry["font_face"]))
        with self.assertRaisesRegex(ValueError, "protected subject"):
            composite(source, {"groups": GROUPS,
                               "keep_clear": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}, fonts)
        bad_bold = deepcopy(GROUPS)
        bad_bold[0]["text"] = "A"
        with self.assertRaisesRegex(ValueError, "one Han character"):
            composite(source, {"groups": bad_bold}, fonts)


class BatchTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "render.py"), *map(str, args)],
                              capture_output=True, text=True, check=False)

    def test_bound_batch_rejects_reused_layout_and_modified_photo(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            images = [folder / name for name in ("01 甲.png", "02 乙.png", "03 丙.png")]
            exif = Image.Exif()
            exif[274] = 6
            for number, photo in enumerate(images):
                Image.new("RGB", (300, 190), (80 + 45 * number, 126, 172)).save(photo, exif=exif)

            manifest = folder / "sources.json"
            bound = self.cli("bind", *images, "-o", manifest)
            self.assertEqual(bound.returncode, 0, bound.stderr)
            entries = read_json(manifest, "sources")["sources"]
            self.assertEqual([entry["id"] for entry in entries], ["001", "002", "003"])
            self.assertEqual((entries[0]["width"], entries[0]["height"]), (190, 300))

            plan_path = folder / "layout.json"
            plan = layout_for(entries)
            plan["photos"][1]["source_sha256"] = entries[0]["sha256"]
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            Image.new("RGB", (300, 190), (4, 5, 6)).save(images[2], exif=exif)

            output = folder / "rendered"
            options = [option for weight, path in custom_fonts().items()
                       for option in (f"--{weight}-font", str(path))]
            rendered = self.cli("render", manifest, plan_path, *options, "-o", output)
            self.assertEqual(rendered.returncode, 1, rendered.stderr)
            self.assertIn("different bound source", rendered.stderr)
            self.assertIn("source SHA-256 changed", rendered.stderr)
            outputs = list(output.glob("*.png"))
            self.assertEqual([item.name for item in outputs], ["001.png"])
            report = json.loads(rendered.stdout)
            self.assertEqual(report["id"], "001")
            for entry in report["groups"]:
                self.assertEqual(len(entry["font_face"]), 2)
                self.assertTrue(all(0 < span <= 1 for span in entry["span_fraction"]))
            with Image.open(outputs[0]) as result:
                self.assertEqual(result.size, (190, 300))
                self.assertEqual(result.getpixel((0, 0)), (80, 126, 172))
                self.assertIsNone(result.getexif().get(274))
            before = outputs[0].read_bytes()
            retried = self.cli("render", manifest, plan_path, *options, "-o", output, "--only", "001")
            self.assertEqual(retried.returncode, 1)
            self.assertEqual(outputs[0].read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
