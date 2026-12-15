"""Comprehensive offline tests for interior catalog, LHD/RHD cockpit, and camera helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
import zipfile

from automation_seed.camera_postprocess import (
    automation_cm_to_beamng_m,
    inspect_exported_camera_and_props,
    patch_driver_camera_if_needed,
    rewrite_dash_camera_in_jbeam,
)
from automation_seed.dotcar import Table, dump_lua, parse, validate_numbers
from automation_seed.interior import (
    COCKPIT_TEMPLATES,
    SCHEMA_VERSION,
    build_interior_materials,
    choose_steering_side,
    estimate_cabin_bounds,
    generate_interior,
    plan_cockpit_layout,
)
from automation_seed.interior_catalog import (
    DRIVER_CAM_POSITIONER_UID,
    INTERIOR_CUSTOM_PAINT_BASE_UIDS,
    load_interior_catalog,
    validate_interior_catalog,
)
from automation_seed.rng import root_seed


@dataclass
class _StubContext:
    root: bytes
    attempt: int
    edge: bool
    design: Table
    metadata: dict[str, Any] = field(default_factory=dict)


def _make_stub_document(
    *,
    width: float = 172.0,
    length: float = 438.0,
    height: float = 128.0,
    front_axle_y: float = 135.0,
    rear_axle_y: float = -125.0,
    body_type: str = "EBodyType::EBT_SEDAN",
    year: int = 1994,
    doors: int = 4,
    cab_over: bool = False,
    second_row: str = "SeatOption_3_ShortName",
    window_transparency: float = 0.1,
    window_tint: float = 0.5,
) -> Table:
    dims = Table([(b"x", float(width)), (b"y", float(length)), (b"z", float(height))], 0)
    bv = Table([
        (b"UID", b"CDCC53F6450C96CA277E329B65BE5E64"),
        (b"ModID", b""),
        (b"BodyType", body_type.encode("ascii")),
        (b"BodyDimensions", dims),
        (b"FrontAxleYPosition", float(front_axle_y)),
        (b"RearAxleYPosition", float(rear_axle_y)),
        (b"WheelBase", float(front_axle_y - rear_axle_y)),
        (b"HeightOffset", 3.0),
        (b"Doors", float(doors)),
        (b"Year", float(year)),
        (b"CabOver", bool(cab_over)),
    ], 0)
    ext_paint_uid = b"462FEC5341FE9A7FB97220AAB55D1606"
    paint_slots = Table([
        (b"paint1", ext_paint_uid),
        (b"bonnet", ext_paint_uid),
        (b"bumper_front", ext_paint_uid),
    ], 0)
    ext_paint = Table([
        (1.0, b"Body Primary"),
        (2.0, Table([(b"CarBaseColor", Table([(b"Type", b"Color"), (b"Value", Table([(b"H", 200.0), (b"S", 0.5), (b"V", 0.6)], 0))], 0))], 0)),
        (3.0, b"F25184A14A687C6A9B0B9BB39136032F"),
    ], 3)
    paint_params = Table([
        (b"Slots", paint_slots),
        (b"Paints", Table([(ext_paint_uid, ext_paint)], 0)),
    ], 0)
    aes = Table([
        (b"WindowTint", float(window_tint)),
        (b"WindowTransparency", float(window_transparency)),
    ], 0)
    trim = Table([
        (b"UID", b"00A2C7B24A5614E2CABB10AC08BF2BB6"),
        (b"BodyVariant", bv),
        (b"Bones", Table([], 0)),
        (b"Fixtures", Table([], 0)),
        (b"PaintParameters", paint_params),
        (b"AestheticSettings", aes),
        (b"ConvertibleType", b"ConvertibleTypes_None_Name"),
        (b"SecondRowSeats", second_row.encode("ascii")),
        (b"FrontOverallDiameter", 600.0),
        (b"RideHeight", 24.0),
    ], 0)
    return Table([
        (b"Version", float(SCHEMA_VERSION)),
        (b"Trim", trim),
    ], 0)


_SAMPLE_MAIN_JBEAM = """{
"Camso_Main": {
    "flexbodies": [
        ["mesh", "[group]:", "nonFlexMaterials"],
        ["00a2c_body0", ["CarBody"], [], {"pos":{"x":0, "y":-0.00025, "z":1.06225}, "rot":{"x":0, "y":0, "z":180}, "scale":{"x":1, "y":1, "z":1}}],
    ],
    "camerasInternal":[
        ["type", "x", "y", "z", "fov", "id1:", "id2:", "id3:", "id4:", "id5:", "id6:"],
        ["hood", "$=-0 + ($hoodCamX or 0)", "$=-0.772726 + ($hoodCamY or 0)", "$=1.74873 + ($hoodCamZ or 0)", 60, "a53","a50","a22","a49","a45","a46",{"cockpitCamera":false}],
        ["dash", "$=0.280571 + ($dashCamX or 0)", "$=0.125999 + ($dashCamY or 0)", "$=1.89156 + ($dashCamZ or 0)", 60, "a45","a49","a46","a50","a40","a44",{"cockpitCamera":true}],
    ],
    "props": [
        ["steering", "00a2c_steering_wheel_mesh", "a45", "a49", "a46", {"x":0,"y":0,"z":0}, {"x":0,"y":1,"z":0}, {"x":0,"y":0,"z":0}, -1000, 1000, 0, 1],
    ],
    "nodes": [
        ["id", "posX", "posY", "posZ"],
        ["a14", 0.0, 0.0, 1.0],
    ],
    "beams": [
        ["id1:", "id2:"],
        ["a14", "a45"],
    ]
}
}
"""


def _build_sample_beamng_zip(path: Path) -> None:
    mats = {
        "material_2_carwindows_transparent_00a2c": {
            "Stages": [{"opacityFactor": 0.15, "diffuseColor": [0, 0.05, 0.05, 0.15]}],
            "translucent": True,
        }
    }
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("vehicles/testcar/00a2c/00a2c_main.jbeam", _SAMPLE_MAIN_JBEAM)
        zf.writestr("vehicles/testcar/00a2c.materials.json", json.dumps(mats))


class InteriorCatalogTests(unittest.TestCase):
    def test_interior_catalog_integrity_and_roles(self) -> None:
        cat = load_interior_catalog()
        self.assertEqual(validate_interior_catalog(cat), [])
        self.assertGreaterEqual(len(cat.assets), 40)

        # Driver camera positioner matches Automation's hardcoded FixtureData::GetDriverCamFixture GUID.
        cam_asset = cat.by_uid(DRIVER_CAM_POSITIONER_UID)
        self.assertIsNotNone(cam_asset)
        assert cam_asset is not None
        self.assertEqual(cam_asset.role, "camera_positioner")
        self.assertEqual(cam_asset.fixture_type, "EFixtureType::EFT_TRIM_MISC")

        # Gauge clusters & radios preserve native dial graphics (never override material slots).
        for role in ("gauge_cluster", "radio"):
            assets = cat.by_role(role)
            self.assertTrue(assets)
            for asset in assets:
                self.assertTrue(asset.preserve_native_graphics)
                self.assertEqual(asset.material_slots, ())

        # Animated steering wheels are centered and oriented with yaw=180 so rim faces driver.
        anim_wheels = [a for a in cat.by_role("steering_wheel") if a.supports_prop_animation]
        self.assertGreaterEqual(len(anim_wheels), 5)
        for wheel in anim_wheels:
            self.assertEqual(wheel.default_yaw, 180.0)
            self.assertLess(abs(wheel.center_offset[0]), 1.0)
            self.assertLess(abs(wheel.center_offset[2]), 1.0)

        for uid in INTERIOR_CUSTOM_PAINT_BASE_UIDS.values():
            self.assertEqual(len(uid), 32)
            self.assertEqual(uid, uid.upper())


class InteriorLayoutTests(unittest.TestCase):
    def test_seat_console_clearance_uses_full_three_dimensional_bounds(self) -> None:
        from automation_seed.interior import _aabb_clearance_cm

        seat_min, seat_max = (-30.0, -50.0, 0.0), (30.0, 0.0, 60.0)
        # Their X ranges overlap, but the console is five centimeters forward.
        self.assertAlmostEqual(
            _aabb_clearance_cm(seat_min, seat_max, (-10.0, 5.0, 10.0), (10.0, 20.0, 45.0)),
            5.0,
        )
        # Near-corner separation is the Euclidean distance across all open axes.
        self.assertAlmostEqual(
            _aabb_clearance_cm((0.0, 0.0, 0.0), (1.0, 1.0, 1.0), (4.0, 5.0, 1.0), (6.0, 7.0, 2.0)),
            5.0,
        )
        # Negative values represent true three-axis overlap and its shallow depth.
        self.assertAlmostEqual(
            _aabb_clearance_cm((0.0, 0.0, 0.0), (10.0, 10.0, 10.0),
                               (6.0, 2.0, 2.0), (12.0, 8.0, 8.0)),
            -4.0,
        )

    def test_adaptive_templates_and_strict_bounds_clamping(self) -> None:
        cases = (
            (
                "sedan",
                {"width": 178, "length": 458, "height": 133, "front_axle_y": 140, "rear_axle_y": -132, "body_type": "EBodyType::EBT_SEDAN", "year": 1998},
                {"family": "factory", "interior_tone": "charcoal"},
                "standard",
            ),
            (
                "compact_hatch",
                {"width": 146, "length": 368, "height": 114, "front_axle_y": 122, "rear_axle_y": -110, "body_type": "EBodyType::EBT_HATCHBACK", "year": 1988},
                {"family": "economy", "interior_tone": "charcoal"},
                "compact",
            ),
            (
                "sports_coupe",
                {"width": 188, "length": 442, "height": 115, "front_axle_y": 134, "rear_axle_y": -128, "body_type": "EBodyType::EBT_COUPE", "year": 2008, "second_row": "SeatOption_None_ShortName"},
                {"family": "sport", "interior_tone": "sport_dark_red"},
                "sports",
            ),
            (
                "van_utility",
                {"width": 192, "length": 484, "height": 168, "front_axle_y": 152, "rear_axle_y": -146, "body_type": "EBodyType::EBT_VAN", "year": 2004, "cab_over": True},
                {"family": "commercial", "interior_tone": "utility_grey"},
                "van_utility",
            ),
            (
                "classic_sedan",
                {"width": 166, "length": 438, "height": 128, "front_axle_y": 132, "rear_axle_y": -124, "body_type": "EBodyType::EBT_SEDAN", "year": 1966},
                {"family": "classic", "era_hint": "classic", "interior_tone": "tan_leather"},
                "classic",
            ),
        )
        for label, kwargs, style, expected_template in cases:
            with self.subTest(body=label):
                doc = _make_stub_document(**kwargs)
                root = root_seed(f"interior-template-{label}")
                ctx = _StubContext(root=root, attempt=0, edge=True, design=doc, metadata={"style": style})

                report = generate_interior(ctx)
                self.assertEqual(report["status"], "generated")
                self.assertTrue(report["supported"])
                self.assertEqual(report["template"], expected_template)
                self.assertIn(report["template"], COCKPIT_TEMPLATES)

                roles = {p["role"] for p in report["placements"]}
                for required in (
                    "floor",
                    "firewall",
                    "dashboard",
                    "gauge_cluster",
                    "steering_wheel",
                    "driver_seat",
                    "passenger_seat",
                    "pedals",
                    "driver_camera",
                ):
                    self.assertIn(required, roles, f"{label} missing {required}")

                cabin = estimate_cabin_bounds(doc.table("Trim"))
                for p in report["placements"]:
                    bmin, bmax = p["bbox_min"], p["bbox_max"]
                    self.assertGreaterEqual(bmin[0], -cabin.cabin_x_half - 0.5)
                    self.assertLessEqual(bmax[0], cabin.cabin_x_half + 0.5)
                    self.assertGreaterEqual(bmin[1], cabin.cabin_y_rear - 0.5)
                    self.assertLessEqual(bmax[1], cabin.cabin_y_front + 0.5)
                    self.assertGreaterEqual(bmin[2], cabin.floor_z - 3.0)
                    self.assertLessEqual(bmax[2], cabin.roof_z - 2.0)

                validate_numbers(doc)
                reparsed = parse(dump_lua(doc))
                fx_table = reparsed.table("Trim").table("Fixtures")
                self.assertEqual(len(fx_table.entries), report["fixture_count"])
                seen_inst = set()
                for _, row in fx_table.entries:
                    self.assertEqual(len(row.entries), 29)
                    self.assertIs(row.get(22), True)
                    self.assertIs(row.get(11), False)
                    self.assertNotIn(row.get(16), seen_inst)
                    seen_inst.add(row.get(16))

    def test_morphed_body_bounds_respected(self) -> None:
        doc = _make_stub_document(width=164, length=412, height=122)
        morphed_bounds = {
            "width": 160.0,
            "length": 408.0,
            "height": 120.0,
            "cabin_x_half": 62.0,
            "cabin_y_front": 62.0,
            "cabin_y_rear": -92.0,
            "floor_z": 14.0,
            "beltline_z": 64.0,
            "roof_z": 114.0,
            "morphed": True,
            "bone_deltas": {"RoofHeight": (0.0, 0.0, -4.0)},
        }
        ctx = _StubContext(
            root=root_seed("morphed-cabin-test"),
            attempt=0,
            edge=False,
            design=doc,
            metadata={"body_bounds": morphed_bounds, "style": {"family": "factory"}},
        )
        report = generate_interior(ctx)
        self.assertTrue(report["supported"])
        for p in report["placements"]:
            self.assertGreaterEqual(p["bbox_min"][0], -60.0)
            self.assertLessEqual(p["bbox_max"][0], 60.0)
            self.assertLessEqual(p["bbox_max"][2], 110.5)

    def test_lhd_rhd_symmetry_and_non_inverted_gauges(self) -> None:
        root = root_seed("symmetry-seed-42")
        plan_lhd = plan_cockpit_layout(
            _make_stub_document().table("Trim"),
            root=root,
            attempt=0,
            generation_options={"steering_side": "lhd"},
        )
        plan_rhd = plan_cockpit_layout(
            _make_stub_document().table("Trim"),
            root=root,
            attempt=0,
            generation_options={"steering_side": "rhd"},
        )

        self.assertEqual(plan_lhd.steering_side, "lhd")
        self.assertEqual(plan_rhd.steering_side, "rhd")
        by_l = {it.role: it for it in plan_lhd.items}
        by_r = {it.role: it for it in plan_rhd.items}

        for role in ("steering_wheel", "steering_column", "driver_seat", "pedals", "driver_camera"):
            lx, rx = by_l[role].position[0], by_r[role].position[0]
            self.assertGreater(lx, 15.0)
            self.assertLess(rx, -15.0)
            self.assertAlmostEqual(lx, -rx, places=2)

        self.assertLess(by_l["passenger_seat"].position[0], -15.0)
        self.assertGreater(by_r["passenger_seat"].position[0], 15.0)
        self.assertAlmostEqual(by_l["passenger_seat"].position[0], -by_r["passenger_seat"].position[0], places=2)

        # Gauge cluster translates cleanly WITHOUT mirroring and rotates yaw=180 so emissive
        # dials face -Y directly toward the driver, centered squarely behind steering wheel!
        gl, gr = by_l["gauge_cluster"], by_r["gauge_cluster"]
        self.assertFalse(gl.mirrored)
        self.assertFalse(gr.mirrored)
        self.assertGreater(gl.scale[0], 0.0)
        self.assertGreater(gr.scale[0], 0.0)
        self.assertEqual(gl.rotation[2], 180.0)
        self.assertEqual(gr.rotation[2], 180.0)
        gl_cx = (gl.world_bbox_min[0] + gl.world_bbox_max[0]) * 0.5
        gr_cx = (gr.world_bbox_min[0] + gr.world_bbox_max[0]) * 0.5
        self.assertLess(abs(gl_cx - by_l["steering_wheel"].position[0]), 0.5)
        self.assertLess(abs(gr_cx - by_r["steering_wheel"].position[0]), 0.5)

        # Cluster sits visibly above the steering wheel hub (through the upper rim window).
        gl_cz = (gl.world_bbox_min[2] + gl.world_bbox_max[2]) * 0.5
        self.assertGreater(gl_cz, by_l["steering_wheel"].position[2] + 3.0)

        # Steering wheel keeps identical upright orientation, realistic diameter, & negative pitch.
        wl, wr = by_l["steering_wheel"], by_r["steering_wheel"]
        self.assertFalse(wl.mirrored)
        self.assertFalse(wr.mirrored)
        self.assertEqual(wl.rotation, wr.rotation)
        self.assertEqual(wl.rotation[2], 180.0)
        self.assertLessEqual(wl.rotation[0], -10.0)
        self.assertGreaterEqual(wl.rotation[0], -32.0)
        wheel_width = wl.world_bbox_max[0] - wl.world_bbox_min[0]
        self.assertGreaterEqual(wheel_width, 28.0)
        self.assertLessEqual(wheel_width, 37.5)

        # Camera sits cleanly ABOVE the top of the steering wheel rim and spaciously behind it!
        assert plan_lhd.camera is not None and plan_rhd.camera is not None
        self.assertGreater(plan_lhd.camera.position_cm[2], wl.world_bbox_max[2] + 2.0)
        self.assertGreaterEqual(plan_lhd.camera.distance_behind_wheel_cm, 48.0)

        # Native DriverCam positioner sits at rot=(0,0,0) because F_BonnetCamPositionerFixture's
        # internal Arrow/SceneCaptureComponent2D carry RelativeRotation=(0,0,90) to face +Y forward.
        self.assertEqual(by_l["driver_camera"].rotation, (0.0, 0.0, 0.0))
        self.assertEqual(by_r["driver_camera"].rotation, (0.0, 0.0, 0.0))

        self.assertGreater(plan_lhd.camera.beamng_local_m[0], 0.15)
        self.assertLess(plan_rhd.camera.beamng_local_m[0], -0.15)
        self.assertAlmostEqual(plan_lhd.camera.beamng_local_m[0], -plan_rhd.camera.beamng_local_m[0], places=4)

    def test_auto_steering_side_produces_both_sides_deterministically(self) -> None:
        sides = [choose_steering_side(root_seed(f"fleet-{i}"), 0) for i in range(60)]
        self.assertIn("lhd", sides)
        self.assertIn("rhd", sides)
        self.assertEqual(sides, [choose_steering_side(root_seed(f"fleet-{i}"), 0) for i in range(60)])

    def test_driver_camera_clearance_and_real_export_z_frame(self) -> None:
        # 1) control.zip empirical reference:
        #    body0.pos = (0.0, -0.000249, 1.06225), Automation (+28.057, -12.625, +82.931) cm
        #    -> BeamNG (+0.280571, +0.125999, +1.89156) m
        beam_m = automation_cm_to_beamng_m((28.0571, -12.6248, 82.931), (0.0, -0.000249, 1.06225))
        self.assertAlmostEqual(beam_m[0], 0.280571, places=4)
        self.assertAlmostEqual(beam_m[1], 0.125999, places=4)
        self.assertAlmostEqual(beam_m[2], 1.89156, places=4)

        # 2) smoke-v1 (camso_myst19e7569961fb_car.zip) empirical reference:
        #    body0.pos = (0.0, 0.0, 0.920), nodes Z = [0.8706, 2.1172],
        #    exported dash = (+0.375788, +0.023754, +1.90852) m -> Automation (+37.579, -2.375, +98.852) cm!
        smoke_m = automation_cm_to_beamng_m((37.5788, -2.37539, 98.852), (0.0, 0.0, 0.920))
        self.assertAlmostEqual(smoke_m[0], 0.375788, places=4)
        self.assertAlmostEqual(smoke_m[1], 0.023754, places=4)
        self.assertAlmostEqual(smoke_m[2], 1.90852, places=4)

        plan = plan_cockpit_layout(_make_stub_document().table("Trim"), root=root_seed("cam-clearance"), attempt=0)
        assert plan.camera is not None
        self.assertGreaterEqual(plan.camera.clearance_below_roof_cm, 10.0)
        self.assertGreaterEqual(plan.camera.height_above_beltline_cm, 10.0)
        self.assertGreaterEqual(plan.camera.distance_behind_wheel_cm, 32.0)
        self.assertGreaterEqual(plan.camera.fov, 55.0)
        self.assertLessEqual(plan.camera.fov, 68.0)

    def test_determinism_and_stream_isolation(self) -> None:
        root = root_seed("det-iso-seed")
        d1, d2 = _make_stub_document(), _make_stub_document()
        c1 = _StubContext(root=root, attempt=0, edge=True, design=d1, metadata={"style": {"family": "luxury", "interior_tone": "cream_luxury"}})
        c2 = _StubContext(root=root, attempt=0, edge=True, design=d2, metadata={"style": {"family": "luxury", "interior_tone": "cream_luxury"}})
        self.assertEqual(generate_interior(c1), generate_interior(c2))
        self.assertEqual(dump_lua(d1), dump_lua(d2))

        _, m1 = build_interior_materials(_make_stub_document().table("Trim"), {"interior_tone": "tan_leather"}, root, 0, True)
        _, m2 = build_interior_materials(_make_stub_document().table("Trim"), {"interior_tone": "tan_leather"}, root, 0, True)
        self.assertEqual(m1, m2)

    def test_preserves_exterior_paint_slots_and_transparent_windows(self) -> None:
        doc_stock = _make_stub_document(window_transparency=0.1, window_tint=0.5)
        before_slots = dict(doc_stock.table("Trim").table("PaintParameters").table("Slots").entries)
        rep_a = generate_interior(
            _StubContext(root=root_seed("glass-a"), attempt=0, edge=True, design=doc_stock, metadata={"style": {"interior_tone": "tan_leather"}})
        )
        self.assertGreaterEqual(rep_a["window_settings"]["WindowTransparency"], 0.80)
        self.assertLessEqual(rep_a["window_settings"]["WindowTint"], 0.45)
        after_slots = dict(doc_stock.table("Trim").table("PaintParameters").table("Slots").entries)
        for k, v in before_slots.items():
            self.assertEqual(after_slots[k], v)

        doc_painted = _make_stub_document(window_transparency=0.86, window_tint=0.20)
        rep_b = generate_interior(
            _StubContext(root=root_seed("glass-b"), attempt=0, edge=True, design=doc_painted, metadata={"style": {"interior_tone": "charcoal"}})
        )
        self.assertAlmostEqual(rep_b["window_settings"]["WindowTransparency"], 0.86, places=4)
        self.assertAlmostEqual(rep_b["window_settings"]["WindowTint"], 0.20, places=4)

    def test_steering_wheel_prop_directive_and_disable_option(self) -> None:
        # Default: safe static steering wheel (animate_steering_wheel defaults to False).
        doc_default = _make_stub_document()
        rep_default = generate_interior(
            _StubContext(root=root_seed("prop-anim-test"), attempt=0, edge=True, design=doc_default)
        )
        self.assertFalse(rep_default["steering_animation"]["enabled"])
        self.assertIsNone(doc_default.table("Trim").get("Description"))

        # Explicit opt-in writes tilt-aligned ProcessProps.lua ~prop: directive.
        doc = _make_stub_document()
        rep = generate_interior(
            _StubContext(
                root=root_seed("prop-anim-test"),
                attempt=0,
                edge=True,
                design=doc,
                metadata={"generation_options": {"animate_steering_wheel": True}},
            )
        )
        anim = rep["steering_animation"]
        self.assertTrue(anim["enabled"])
        self.assertTrue(anim["directive"].startswith(f"~prop:{anim['fixture_zero_index']},steering,0,"))
        self.assertIn(anim["directive"], doc.table("Trim").get("Description").decode("utf-8"))

        # interior_enabled=False disables interior cleanly.
        doc_dis = _make_stub_document()
        rep_dis = generate_interior(
            _StubContext(
                root=root_seed("prop-anim-test"),
                attempt=0,
                edge=True,
                design=doc_dis,
                metadata={"generation_options": {"interior_enabled": False}},
            )
        )
        self.assertEqual(rep_dis["status"], "disabled")
        self.assertEqual(rep_dis["fixture_count"], 0)

    def test_unsupported_exotic_bodies_fallback_gracefully(self) -> None:
        exotic_cases = (
            {"body_type": "EBodyType::EBT_OPENWHEEL", "width": 160, "length": 410, "height": 95},
            {"body_type": "EBodyType::EBT_MICRO", "width": 98, "length": 250, "height": 115, "front_axle_y": 80, "rear_axle_y": -80},
            {"body_type": "EBodyType::EBT_SUPERCAR", "width": 195, "length": 440, "height": 80},
        )
        for kwargs in exotic_cases:
            with self.subTest(body=kwargs["body_type"]):
                doc = _make_stub_document(**kwargs)
                rep = generate_interior(_StubContext(root=root_seed("exotic-fallback"), attempt=0, edge=True, design=doc))
                self.assertFalse(rep["supported"])
                self.assertEqual(rep["status"], "unsupported_body_fallback")
                self.assertEqual(rep["fixture_count"], 0)
                self.assertIsNone(rep["driver_camera"])
                validate_numbers(doc)
                self.assertEqual(parse(dump_lua(doc)).table("Trim").table("Fixtures").entries, [])


class CameraPostprocessTests(unittest.TestCase):
    def test_inspect_and_selective_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            zip_path = tmp_dir / "test_vehicle.zip"
            _build_sample_beamng_zip(zip_path)

            info = inspect_exported_camera_and_props(zip_path)
            self.assertEqual(info.body0_pos_m, (0.0, -0.00025, 1.06225))
            self.assertEqual(info.dash_cam_m, (0.280571, 0.125999, 1.89156))
            self.assertEqual(info.dash_fov, 60.0)
            self.assertEqual(info.steering_prop_meshes, ("00a2c_steering_wheel_mesh",))
            self.assertAlmostEqual(info.window_opacity_factors["material_2_carwindows_transparent_00a2c"], 0.15)

            res_skip = patch_driver_camera_if_needed(zip_path, (28.0, -12.6, 83.0), tolerance_m=0.08)
            self.assertEqual(res_skip["status"], "native_camera_accurate")
            self.assertFalse(res_skip["patched"])

            out_zip = tmp_dir / "test_vehicle_rhd.zip"
            res_patch = patch_driver_camera_if_needed(
                zip_path, (-32.0, -14.0, 84.0), fov=62.0, tolerance_m=0.08, output_zip_path=out_zip
            )
            self.assertEqual(res_patch["status"], "patched_driver_camera")
            self.assertTrue(res_patch["patched"])

            after = inspect_exported_camera_and_props(out_zip)
            assert after.dash_cam_m is not None
            self.assertAlmostEqual(after.dash_cam_m[0], -0.32, places=4)
            self.assertAlmostEqual(after.dash_cam_m[1], 0.13975, places=4)
            self.assertAlmostEqual(after.dash_cam_m[2], 1.90225, places=4)
            self.assertEqual(after.dash_fov, 62.0)
            from automation_seed.camera_postprocess import recover_legacy_camera
            recovered = out_zip.with_name("recovered.zip")
            recover_legacy_camera(out_zip, recovered, {"patch_result": res_patch})
            self.assertEqual(inspect_exported_camera_and_props(recovered).dash_cam_m, info.dash_cam_m)
            with self.assertRaises(FileExistsError):
                recover_legacy_camera(out_zip, recovered, {"patch_result": res_patch})
            self.assertEqual(after.hood_cam_m, info.hood_cam_m)
            self.assertEqual(after.window_opacity_factors, info.window_opacity_factors)

            with zipfile.ZipFile(out_zip) as zf:
                txt = zf.read("vehicles/testcar/00a2c/00a2c_main.jbeam").decode("utf-8")
                self.assertIn('["a14", 0.0, 0.0, 1.0]', txt)
                self.assertIn('["a14", "a45"]', txt)
                self.assertIn("$dashCamX", txt)

    def test_scientific_notation_body0_does_not_bleed_into_later_flexbodies(self) -> None:
        cases = (
            (
                "e3ef9_body0",
                '["e3ef9_body0", ["CarBody"], [], {"pos":{"x":0, "y":9.89384e-05, "z":1.042}, "rot":{"x":0, "y":0, "z":180}, "scale":{"x":1, "y":1, "z":1}}],',
                (0.0, 9.89384e-05, 1.042),
                (30.0, -28.0, 86.0),
                (0.30, 0.280099, 1.902),
            ),
            (
                "686fd_body0",
                '["686fd_body0", ["CarBody"], [], {"pos":{"x":-3.05503e-07, "y":0, "z":0.985}, "rot":{"x":0, "y":0, "z":180}, "scale":{"x":1, "y":1, "z":1}}],',
                (-3.05503e-07, 0.0, 0.985),
                (-31.0, -25.0, 84.0),
                (-0.31, 0.25, 1.825),
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for label, body0_line, expected_body0, target_cm, dash_m in cases:
                with self.subTest(case=label):
                    jbeam = (
                        '{\n"Camso_Main": {\n'
                        '    "flexbodies": [\n'
                        '        ["mesh", "[group]:", "nonFlexMaterials"],\n'
                        f"        {body0_line}\n"
                        '        ["other_mirror0", ["mirror"], [], {"pos":{"x":-0.72, "y":2.13, "z":1.65}, "rot":{"x":0, "y":0, "z":0}, "scale":{"x":1, "y":1, "z":1}}],\n'
                        '    ],\n'
                        '    "camerasInternal":[\n'
                        '        ["type", "x", "y", "z", "fov", "id1:", "id2:", "id3:", "id4:", "id5:", "id6:"],\n'
                        f'        ["dash", "$={dash_m[0]} + ($dashCamX or 0)", "$={dash_m[1]} + ($dashCamY or 0)", "$={dash_m[2]} + ($dashCamZ or 0)", 60, "a45","a49","a46","a50","a40","a44",{{"cockpitCamera":true}}],\n'
                        '    ]\n'
                        '}\n}\n'
                    )
                    zp = tmp_dir / f"{label}.zip"
                    with zipfile.ZipFile(zp, "w") as zf:
                        zf.writestr(f"vehicles/{label}/main/{label}_main.jbeam", jbeam)

                    info = inspect_exported_camera_and_props(zp)
                    self.assertIsNotNone(info.body0_pos_m)
                    assert info.body0_pos_m is not None
                    for got, exp in zip(info.body0_pos_m, expected_body0):
                        self.assertAlmostEqual(got, exp, places=8)

                    res = patch_driver_camera_if_needed(zp, target_cm, tolerance_m=0.08)
                    self.assertEqual(res["status"], "native_camera_accurate")
                    self.assertFalse(res["patched"])

    def test_rewrite_dash_camera_validates_bounds(self) -> None:
        with self.assertRaises(ValueError):
            rewrite_dash_camera_in_jbeam(_SAMPLE_MAIN_JBEAM, (0.3, 0.1, 1.8), fov=120.0)
        with self.assertRaises(ValueError):
            rewrite_dash_camera_in_jbeam(_SAMPLE_MAIN_JBEAM, (float("nan"), 0.1, 1.8))


if __name__ == "__main__":
    unittest.main()
