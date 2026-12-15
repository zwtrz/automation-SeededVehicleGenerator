import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from automation_seed.brand_identity import resolve_identity
from automation_seed.branding_panels import ROLES, project_roles
from automation_seed.exterior import process_branding_zip


def identity(name="Cuid", seed=b"compact"):
    result = resolve_identity(hashlib.sha256(seed).digest(), name, brand_dna_revision="brand-dna-v3")
    result["trim_name"] = "Base"
    return result


def panel(y, bottom=0, top=120):
    a, b, c, d = (-80, y, bottom), (80, y, bottom), (80, y, top), (-80, y, top)
    return [(a, b, c), (c, d, a)] if y < 0 else [(a, c, b), (c, a, d)]


def shell(length=200):
    sides = [tuple((y, x, z) for x, y, z in tri) for side in (-80, 80) for tri in panel(side)]
    # Quarter turn with positive determinant, retaining outward normals.
    sides = [tuple((x, -y, z) for x, y, z in tri) for tri in sides]
    return [
        ("carpaint", panel(length) + sides),
        ("carpaint_hatch", panel(-length)),
        ("fixture_carpaint", panel(-length - 1, 0, 36)),
    ]


def split(points, placements):
    result = {}
    for placement in placements:
        n = 3 * placement["triangle_count"]
        result[placement["role"]], points = points[:n], points[n:]
    assert not points
    return result


class TestBrandingV5(unittest.TestCase):
    def test_letters_winding_and_separate_trim(self):
        brand = identity()
        points, placed, skipped = project_roles(shell(), brand)
        self.assertEqual(skipped, {})
        geometry = split(points, placed)
        self.assertEqual(set(geometry), set(ROLES))
        for role, pts in geometry.items():
            axis = 0 if role.startswith("side") else 1
            sign = 1 if role in ("front_emblem", "side_left") else -1
            for a, b, c in zip(pts[::3], pts[1::3], pts[2::3]):
                u, v = [tuple(y - x for x, y in zip(a, p)) for p in (b, c)]
                normal = u[axis - 2] * v[axis - 1] - u[axis - 1] * v[axis - 2]
                self.assertGreater(sign * normal, 0)
                self.assertAlmostEqual(sign * a[axis], (80 if axis == 0 else 200) + 0.18)
        # Decode the actual stroke cells in each letter, in reading order.
        expected = ("011100100100011", "101101101101111", "111010010010111", "110101101101110")
        for role in ("side_left", "side_right", "rear_wordmark"):
            pts = geometry[role]
            for letter in expected:
                count = 6 * letter.count("1")
                data, pts = pts[:count], pts[count:]
                axis = 1 if role.startswith("side") else 0
                direction = -1 if role == "side_right" else 1
                centers = [
                    (direction * (a[axis] + c[axis]) / 2, (a[2] + c[2]) / 2)
                    for a, c in zip(data[::6], data[2::6])
                ]
                rows = sorted({y for x, y in centers}, reverse=True)
                pitch = abs(data[1][axis] - data[0][axis])
                shear = (rows[0] - rows[-1]) / 4 * 0.16
                cols = [(x + rows.index(y) * shear, rows.index(y)) for x, y in centers]
                left = min(x for x, r in cols)
                bitmap = ["0"] * 15
                for x, row in cols:
                    bitmap[row * 3 + round((x - left) / pitch)] = "1"
                self.assertEqual("".join(bitmap), letter)
            self.assertFalse(pts)
        brand["trim_name"] = "Sport"
        other = split(*project_roles(shell(), brand)[:2])
        self.assertNotEqual(other["rear_trim"], geometry["rear_trim"])
        for role in ("side_left", "side_right", "rear_wordmark"):
            self.assertEqual(other[role], geometry[role])

    def test_shift_blocked_panel_or_skip_only_impossible_role(self):
        _, placed, skipped = project_roles(shell(), identity(), [("grille", panel(202, 0, 50))])
        self.assertFalse(skipped)
        front = next(p for p in placed if p["role"] == "front_emblem")
        self.assertGreater(front["center_cm"][2] - front["height_cm"] / 2, 50)
        _, placed, skipped = project_roles(shell(), identity(), [("glass", panel(202))])
        self.assertEqual(skipped, {"front_emblem": "no_clear_contiguous_painted_panel"})
        rear = next(p for p in placed if p["role"] == "rear_wordmark")
        self.assertEqual(rear["panel"], "carpaint_hatch")

    def test_brand_stability_unicode_and_blank(self):
        def emblem(length, seed):
            pts, places, _ = project_roles(shell(length), identity(seed=seed))
            return [(x, round(y - length, 4), z) for x, y, z in split(pts, places)["front_emblem"]]

        self.assertEqual(emblem(200, b"hatch"), emblem(240, b"sedan"))
        _, placed, skipped = project_roles(shell(), identity("車"))
        self.assertEqual(skipped["rear_wordmark"], "unsupported_or_long_text")
        side = next(p for p in placed if p["role"] == "side_left")
        self.assertEqual(side["fallback"], "manufacturer_emblem")
        self.assertTrue(identity("")["display_name"])

    def test_preserved_cuid_hatch(self):
        root = Path(
            os.getenv("LOCALAPPDATA", "."), "AutomationSeed", "jobs", "7be3be0b-b3ec-4d53-8d60-fddc2720090b"
        )
        source = root / "attempts/0/native.zip"
        if not source.is_file():
            self.skipTest("archived Cuid hatch unavailable")
        design = json.loads((root / "job.json").read_text(encoding="utf8"))["design"]
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "brand.zip"
            result = process_branding_zip(
                source,
                target,
                design["brand_identity"],
                paint=design["paint"],
                revision="brand-badge-geometry-v5",
                fixtures=design["fixtures"]["exterior"]["placements"],
            )
            self.assertEqual(result["status"], "geometry_added_render_pending", result)
            self.assertEqual(result["roles_added"], list(ROLES))
            self.assertEqual(result["rendered_roles"], [])
            self.assertEqual(result["output_sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertEqual(before, hashlib.sha256(source.read_bytes()).hexdigest())
            with zipfile.ZipFile(target) as out, zipfile.ZipFile(source) as raw:
                for name in raw.namelist():
                    if name.endswith((".pc", ".jbeam")):
                        self.assertEqual(out.read(name), raw.read(name))
                material = json.loads(out.read(result["materials_member"]))[result["material_name"]]
                self.assertEqual(material["mapTo"], result["material_name"])
                self.assertEqual(material["Stages"][0]["baseColorFactor"][-1], 1.0)
