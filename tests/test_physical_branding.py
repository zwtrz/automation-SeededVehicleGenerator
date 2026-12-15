import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from automation_seed.brand_identity import resolve_identity
from automation_seed.exterior import (_badge_plan, _BrandSurfaceIndex, _fit_mark,
                                      _project_roles, process_branding_zip)
from automation_seed.jobs import _brand_export_stage, normalize_generation_options


def brand(name="Vértice", seed="one"):
    return resolve_identity(hashlib.sha256(seed.encode()).digest(), name,
                            brand_dna_revision="brand-dna-v3")


def panels():
    faces = []
    for side in (-1, 1):
        for x in range(-80, 80, 4):
            def point(u, z):
                return (u, side*(200-u*u/500), z)
            a,b,c,d = point(x,0), point(x+4,0), point(x+4,120), point(x,120)
            faces.extend([(a,b,c),(c,d,a)] if side < 0 else [(a,c,b),(c,a,d)])
    return [("carpaint", faces)]


class TestBranding(unittest.TestCase):
    def test_curved_shell_orientation_spacing_and_repeat(self):
        first = _project_roles(panels(), brand())
        self.assertEqual(first, _project_roles(panels(), brand()))
        points, placements, skipped = first
        self.assertEqual(len(placements), 5)
        self.assertIn("side_pair", skipped)
        start = 0
        for place in placements:
            self.assertLessEqual(place["max_chord_error_mm"], .45)
            sign = 1 if place["role"] == "front_emblem" else -1
            a,b,c = points[start:start+3]
            self.assertGreater((a[0]-b[0])*sign, 0)
            self.assertGreater(c[2], b[2])
            start += 3*place["triangle_count"]
        self.assertEqual(start, len(points))
        for i, a in enumerate(placements[1:], 1):
            for b in placements[i+1:]:
                self.assertTrue(any(abs(a["center_cm"][axis]-b["center_cm"][axis]) >
                                    (a[key]+b[key])/2 for axis,key in ((0,"width_cm"),(2,"height_cm"))))

    def test_rotated_panel_roundtrip(self):
        from automation_seed.cabin_audit import _scene_transform, _apply_matrix, _inverse_affine
        scene = '<COLLADA><node id="sample_body0"><translate>3 4 0</translate><rotate>0 0 1 90</rotate></node></COLLADA>'
        transform = _scene_transform(scene, "body0")
        inverse = _inverse_affine(transform)
        local = [(material, [tuple(_apply_matrix(p,inverse) for p in tri) for tri in tris])
                 for material,tris in panels()]
        world = [(material, [tuple(_apply_matrix(p,transform) for p in tri) for tri in tris])
                 for material,tris in local]
        vertices,placed,_ = _project_roles(world, brand())
        self.assertEqual(len(placed), 5)
        for point in vertices:
            restored = _apply_matrix(_apply_matrix(point,inverse),transform)
            self.assertLess(max(abs(x-y) for x,y in zip(restored,point)),1e-6)

    def test_occlusion_and_text(self):
        glass = [tuple((x,y*1.01,z) for x,y,z in t) for t in panels()[0][1]]
        index = _BrandSurfaceIndex(panels()+[("glass",glass)])
        self.assertIsNone(_fit_mark(index,next(_badge_plan(brand())),[]))
        blocked = _BrandSurfaceIndex(panels())
        bounds = [list(axis) for axis in blocked.bounds]
        blocked.add_obstacles([("plate", glass)])
        self.assertEqual(blocked.bounds,bounds)
        self.assertIsNone(_fit_mark(blocked,next(_badge_plan(brand())),[]))
        self.assertEqual(brand()["mark_hash"],brand(seed="two")["mark_hash"])
        self.assertNotEqual(brand()["mark_hash"],brand("Serra")["mark_hash"])
        self.assertFalse(list(_badge_plan(brand("車")))[2][5])
        wide = brand()
        wide["typography_tokens"].update(width="extended", weight="bold")
        narrow = brand()
        narrow["typography_tokens"].update(width="condensed", weight="book")
        self.assertNotEqual(_project_roles(panels(), wide)[0], _project_roles(panels(), narrow)[0])

    def test_archive_guards_and_fallback(self):
        self.assertEqual(normalize_generation_options({"assembly":"touring-2"}),{"assembly":"touring-2"})
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/"camera.zip"
            for members in (["../x"], ["a","A"], ["x\\y"], ["C:/escape"]):
                with zipfile.ZipFile(source,"w") as archive:
                    for member in members:
                        archive.writestr(member,b"x")
                before = source.read_bytes()
                result = _brand_export_stage(source, {"brand_identity":brand()})
                self.assertEqual(result["status"],"branding_skipped")
                self.assertEqual(source.read_bytes(),before)
                self.assertEqual(list(Path(folder).iterdir()),[source])

    def test_exhaust_envelopes(self):
        from automation_seed.exterior import _fit_outlets, _PlacedSpec
        from automation_seed.fixture_catalog import load_exterior_catalog
        from automation_seed.rng import Stream
        asset = load_exterior_catalog().query("exhaust")[0]
        tip = _PlacedSpec("exhaust", "rear_lower_bumper", asset, (0,0,0), (0,0,0),
                          (1,1,1), False, True)
        bounds = dict(half_width=85, z_min=-5, height=130, y_min=-215,
                      rear_axle_y=-115, year=2000)
        layouts = set()
        for i in range(64):
            stream = Stream(hashlib.sha256(bytes([i])).digest(),"tips",0)
            items = _fit_outlets([tip], bounds, stream)
            layouts.add(items[0].layout)
            for item in items:
                self.assertGreater(item.pos[2]-asset.approx_size[2]*item.scale[2]/2, -5)
            if len(items) == 2:
                axis = 2 if items[0].layout == "stacked" else 0
                self.assertGreater(abs(items[0].pos[axis]-items[1].pos[axis]),
                                   asset.approx_size[axis]*items[0].scale[axis])
        self.assertEqual(len(layouts),8)
        self.assertFalse(_fit_outlets([tip], dict(bounds,rear_axle_y=-205), stream))

    def test_archived_flexbody(self):
        source = Path(".local/jobs/26adcd8a-8286-4285-81e9-5d4d1635cfef/attempts/0/native.zip")
        if not source.is_file():
            self.skipTest("preserved native export unavailable")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/"out.zip"
            audit = process_branding_zip(source,target,brand())
            self.assertEqual(audit["status"],"geometry_added_render_pending",audit)
            self.assertTrue(audit["static"]["valid"])
            self.assertEqual(len(audit["roles_added"]),7)
            self.assertEqual(len(audit["fixture_obstacles"]),8)
            self.assertGreater(sum(audit["fixture_obstacles"].values()),0)
            self.assertEqual(audit["input_sha256"],hashlib.sha256(source.read_bytes()).hexdigest())
            with zipfile.ZipFile(target) as archive:
                self.assertIn(audit["mesh_name"].encode(),archive.read(audit["dae_member"]))
                mat = audit["material_name"]
                self.assertEqual(json.loads(archive.read(audit["materials_member"]))[mat]["mapTo"],mat)
            repeat = process_branding_zip(target,Path(directory)/"again.zip",brand())
            self.assertEqual(repeat["status"],"already_applied")
