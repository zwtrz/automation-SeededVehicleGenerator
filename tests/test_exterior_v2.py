"""Offline unit tests for Playable V2 fixture catalog, body bounds, and exterior placement."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from uuid import UUID

from automation_seed.dotcar import Table, dump_lua, parse, validate_numbers
from automation_seed.exterior import apply_exterior_v2, apply_v2_morphs, compute_body_bounds
from automation_seed.fixture_catalog import load_exterior_catalog
from automation_seed.generator import GenerationContext, SCHEMA_VERSION
from automation_seed.morphs import BoneRange, MorphProfile
from automation_seed.rng import root_seed
from automation_seed.styling import STYLE_FAMILIES
from automation_seed.styling import select_style

_GUID_RE = re.compile(r"^[0-9A-F]{32}$")
_MORPH_JSON = (Path(__file__).resolve().parents[1] / ".local" / "catalog" / "playable-morph.json")
_STOCK_COMP_CAR = (Path(__file__).resolve().parents[1] / ".local" / "catalog" / "stock-composition-experiment.car")
_CONTROL_CAR = (Path(__file__).resolve().parents[1] / ".local" / "catalog" / "control.car")


def _synthetic_design(
    *,
    body_type: str = "EBodyType::EBT_SEDAN",
    width: float = 176.0,
    length: float = 442.0,
    height: float = 136.0,
    front_axle_y: float = 134.0,
    rear_axle_y: float = -132.0,
    doors: int = 4,
    year: int = 1998,
    cab_over: bool = False,
    convertible: bool = False,
    trim_uid: str = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    body_uid: str = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
) -> Table:
    front_eng = Table([
        (1.0, Table([(1.0, 40.0), (2.0, front_axle_y - 45.0), (3.0, height * 0.54)], 3)),
        (2.0, Table([(1.0, 40.0), (2.0, front_axle_y + 42.0), (3.0, height * 0.50)], 3)),
        (3.0, Table([(1.0, 40.0), (2.0, front_axle_y + 42.0), (3.0, 0.0)], 3)),
        (4.0, Table([(1.0, 40.0), (2.0, front_axle_y - 45.0), (3.0, 0.0)], 3)),
    ], 4)
    rear_eng = Table([
        (1.0, Table([(1.0, 40.0), (2.0, rear_axle_y - 55.0), (3.0, height * 0.58)], 3)),
        (2.0, Table([(1.0, 40.0), (2.0, rear_axle_y + 30.0), (3.0, height * 0.58)], 3)),
        (3.0, Table([(1.0, 40.0), (2.0, rear_axle_y + 30.0), (3.0, 0.0)], 3)),
        (4.0, Table([(1.0, 40.0), (2.0, rear_axle_y - 55.0), (3.0, 0.0)], 3)),
    ], 4)
    bv = Table([
        (b"UID", body_uid.encode("ascii")),
        (b"ModID", b""),
        (b"BodyType", body_type.encode("ascii")),
        (b"BodyDimensions", Table([(b"x", width), (b"y", length), (b"z", height)])),
        (b"FrontAxleYPosition", front_axle_y),
        (b"RearAxleYPosition", rear_axle_y),
        (b"WheelBase", front_axle_y - rear_axle_y),
        (b"BaseFrontTrackWidth", width * 0.85),
        (b"BaseRearTrackWidth", width * 0.85),
        (b"HeightOffset", 0.0),
        (b"Doors", float(doors)),
        (b"Year", float(year)),
        (b"CabOver", cab_over),
        (b"ConvertableHard", convertible),
        (b"ConvertableSoft", False),
        (b"FrontEngineBounds", front_eng),
        (b"RearEngineBounds", rear_eng),
    ])
    trim = Table([
        (b"UID", trim_uid.encode("ascii")),
        (b"BodyVariant", bv),
        (b"Bones", Table([])),
        (b"Fixtures", Table([])),
        (b"PaintParameters", Table([(b"Slots", Table([])), (b"Paints", Table([]))])),
        (b"AestheticSettings", Table([(b"WindowTint", 0.5), (b"WindowTransparency", 0.1)])),
    ])
    return Table([(b"Version", float(SCHEMA_VERSION)), (b"Trim", trim)])


class _StubStructure:
    def __init__(self, body_variant_uid: str) -> None:
        self.body_variant_uid = body_variant_uid


def _make_ctx(
    design: Table,
    seed: str,
    *,
    attempt: int = 0,
    options: dict | None = None,
    body_uid: str = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
) -> GenerationContext:
    meta = {"generation_options": dict(options)} if options is not None else {}
    return GenerationContext(
        root=root_seed(seed),
        attempt=attempt,
        edge=True,
        catalog=None,  # type: ignore[arg-type]
        design=design,
        structure=_StubStructure(body_uid),
        engine=None,
        palette=None,
        metadata=meta,
    )


class FixtureCatalogTests(unittest.TestCase):
    def test_bundled_manifest_integrity_and_category_breadth(self) -> None:
        cat = load_exterior_catalog()
        self.assertGreaterEqual(len(cat.fixtures), 400)
        self.assertGreaterEqual(len(cat.rims), 40)

        required_roles = {
            "headlight",
            "taillight",
            "grille",
            "bumper",
            "door_handle",
            "mirror",
            "exhaust",
            "license_plate",
            "fuel_cap",
        }
        accessory_roles = {
            "front_lip",
            "rear_diffuser",
            "spoiler",
            "wing",
            "hood_scoop",
            "hood_vent",
            "side_vent",
            "fog_light",
            "roof_rail",
            "sunroof",
            "mud_flap",
            "fender_flare",
            "aerial",
            "tow_hook",
            "wiper",
        }
        available = set(cat.roles())
        self.assertTrue(required_roles.issubset(available), f"Missing required roles: {required_roles - available}")
        self.assertTrue(accessory_roles.issubset(available), f"Missing accessory roles: {accessory_roles - available}")

        seen = set()
        for fx in cat.fixtures:
            self.assertRegex(fx.guid, _GUID_RE)
            self.assertNotIn(fx.guid, seen)
            seen.add(fx.guid)
            self.assertTrue(fx.category.startswith("EFixtureType::"))
            self.assertTrue(all(v > 0.1 for v in fx.approx_size))
            # Empirical wire-format quality guards: no modular bases, inset recesses, or tiny end-caps
            low = fx.path.lower()
            self.assertNotIn("/base/", low)
            self.assertNotIn("plates_inset", low)
            if fx.role == "taillight":
                self.assertLessEqual(fx.approx_size[0], 65.0)
            elif fx.role == "bumper":
                self.assertGreaterEqual(fx.approx_size[0], 55.0)
            elif fx.role == "license_plate":
                self.assertGreaterEqual(fx.approx_size[0], 26.0)
                self.assertLessEqual(fx.approx_size[0], 60.0)
            elif fx.role == "grille":
                self.assertGreaterEqual(fx.approx_size[0], 28.0)
                self.assertLessEqual(fx.approx_size[0], 130.0)
        # Dual-mesh mirror FenderMirror02 uses max(ConformingMesh, AdditionalMesh) envelope
        fm02 = cat.by_guid("00A39D044D27E6F3EF50D5A475C3D08E")
        if fm02 is not None:
            self.assertGreaterEqual(fm02.approx_size[0], 7.0)
            self.assertGreaterEqual(fm02.approx_size[2], 8.0)
        for rim in cat.rims:
            self.assertRegex(rim.guid, _GUID_RE)


class BodyBoundsTests(unittest.TestCase):
    def test_bounds_invariants_across_all_body_classes(self) -> None:
        configs = [
            ("EBodyType::EBT_SEDAN", 178.0, 450.0, 136.0, 136.0, -134.0, 4, False, False),
            ("EBodyType::EBT_COUPE", 184.0, 430.0, 118.0, 130.0, -128.0, 2, False, False),
            ("EBodyType::EBT_HATCHBACK", 168.0, 392.0, 134.0, 125.0, -125.0, 5, False, False),
            ("EBodyType::EBT_WAGON", 178.0, 468.0, 140.0, 138.0, -136.0, 5, False, False),
            ("EBodyType::EBT_SUV", 192.0, 465.0, 168.0, 140.0, -140.0, 5, False, False),
            ("EBodyType::EBT_VAN", 190.0, 470.0, 182.0, 148.0, -142.0, 4, True, False),
            ("EBodyType::EBT_TRUCK", 196.0, 510.0, 170.0, 155.0, -155.0, 2, False, False),
            ("EBodyType::EBT_PEOPLEMOVER", 186.0, 460.0, 162.0, 142.0, -138.0, 5, False, False),
            ("EBodyType::EBT_COUPE", 172.0, 410.0, 116.0, 124.0, -124.0, 2, False, True),
        ]
        required_keys = {
            "units", "axes", "body_uid", "body_type", "body_class", "doors", "cab_over",
            "convertible", "year", "width", "length", "height", "half_width", "wheelbase",
            "front_axle_y", "rear_axle_y", "x_min", "x_max", "y_min", "y_max", "y_mid",
            "z_min", "z_max", "front_overhang", "rear_overhang", "cabin_y_front",
            "cabin_y_rear", "cabin_x_half", "floor_z", "beltline_z", "roof_z",
            "hood_y_front", "hood_y_rear", "hood_z", "trunk_y_front", "trunk_y_rear",
            "morphed", "bone_deltas",
        }
        for bt, w, l, h, fay, ray, doors, cab_over, conv in configs:
            doc = _synthetic_design(
                body_type=bt, width=w, length=l, height=h,
                front_axle_y=fay, rear_axle_y=ray, doors=doors, cab_over=cab_over, convertible=conv,
            )
            b = compute_body_bounds(doc.table("Trim"))
            self.assertTrue(required_keys.issubset(b.keys()))
            self.assertEqual(b["units"], "cm")
            self.assertEqual(b["axes"]["left"], "+X")
            self.assertEqual(b["axes"]["front"], "+Y")
            self.assertEqual(b["axes"]["up"], "+Z")
            self.assertGreater(b["y_max"], b["front_axle_y"])
            self.assertLess(b["y_min"], b["rear_axle_y"])
            self.assertGreater(b["cabin_y_front"], b["cabin_y_rear"])
            self.assertGreater(b["z_max"], b["roof_z"])
            self.assertGreater(b["roof_z"], b["beltline_z"])
            self.assertGreater(b["beltline_z"], b["floor_z"])
            self.assertGreater(b["floor_z"], b["z_min"])
            self.assertLess(b["cabin_x_half"], b["half_width"])
            self.assertFalse(b["morphed"])

    def test_bounds_reflect_morph_deltas(self) -> None:
        doc = _synthetic_design()
        trim = doc.table("Trim")
        base = compute_body_bounds(trim)
        morphed = compute_body_bounds(
            trim,
            morph_deltas={
                "rear_length": (0.0, -12.0, 0.0),
                "front_length": (0.0, 8.0, 0.0),
                "l_fender": (-6.0, 0.0, 0.0),
                "r_fender": (6.0, 0.0, 0.0),
                "roof_height": (0.0, 0.0, 5.0),
            },
        )
        self.assertTrue(morphed["morphed"])
        self.assertAlmostEqual(morphed["y_min"], base["y_min"] - 12.0, places=2)
        self.assertAlmostEqual(morphed["y_max"], base["y_max"] + 8.0, places=2)
        self.assertAlmostEqual(morphed["half_width"], base["half_width"] + 6.0, places=2)
        self.assertAlmostEqual(morphed["z_max"], base["z_max"] + 5.0, places=2)

    def test_hyphenated_native_controls_update_body_and_cabin_descriptors(self) -> None:
        trim = _synthetic_design().table("Trim")
        base = compute_body_bounds(trim)
        morphed = compute_body_bounds(trim, morph_deltas={
            "Front-End": (0.0, 4.0, 0.0),
            "Rear-End": (0.0, -4.0, 0.0),
            "Roof-Height": (0.0, 0.0, 5.0),
            "Rear-Pillar-Top": (0.0, 6.0, 0.0),
        })
        self.assertAlmostEqual(morphed["length"], base["length"] + 8.0, places=2)
        self.assertAlmostEqual(morphed["height"], base["height"] + 5.0, places=2)
        self.assertAlmostEqual(morphed["y_max"], base["y_max"] + 4.0, places=2)
        self.assertAlmostEqual(morphed["y_min"], base["y_min"] - 4.0, places=2)
        self.assertAlmostEqual(morphed["cabin_y_rear"], base["cabin_y_rear"] + 6.0, places=2)


class ExteriorV2PlacementTests(unittest.TestCase):
    def test_brand_style_bias_reaches_existing_exterior_selection(self) -> None:
        ctx = _make_ctx(_synthetic_design(), "brand-style-hook",
                        options={"style_family": "auto", "accessory_density": "normal"})
        ctx.metadata["brand_identity"] = {
            "visual_dna": {"preferred_style_family": "commercial", "style_family_multiplier": 1.55}
        }
        with patch("automation_seed.exterior.select_style", wraps=select_style) as chooser:
            report = apply_exterior_v2(ctx)

        self.assertEqual(report["status"], "applied")
        chooser.assert_called_once()
        self.assertEqual(chooser.call_args.kwargs["preferred_family"], "commercial")
        self.assertEqual(chooser.call_args.kwargs["preference_multiplier"], 1.55)

    def test_brand_dna_v2_palette_family_reaches_paint_and_style(self) -> None:
        from automation_seed.brand_identity import resolve_identity

        ctx = _make_ctx(
            _synthetic_design(), "brand-palette-hook",
            options={"brand_dna_revision": "brand-dna-v2", "style_family": "auto"},
        )
        identity = resolve_identity(ctx.root, "Nuvòra Motors")
        ctx.metadata["brand_identity"] = identity
        report = apply_exterior_v2(ctx)

        family = identity["visual_dna"]["palette_family"]
        self.assertEqual(report["status"], "applied")
        self.assertEqual(report["style"]["brand_palette_family"], family)
        self.assertEqual(report["paint"]["brand_palette"]["family"], family)
        self.assertEqual(ctx.metadata["style"]["brand_palette_family"], family)

    def test_brand_dna_v3_inherits_palette_preference_without_overriding_explicit_style(self) -> None:
        ctx = _make_ctx(
            _synthetic_design(), "brand-v3-palette-hook",
            options={"brand_dna_revision": "brand-dna-v3", "style_family": "sport"},
        )
        ctx.metadata["brand_identity"] = {
            "visual_dna": {
                "preferred_style_family": "luxury",
                "style_family_multiplier": 1.8,
                "palette_family": "restrained",
            }
        }
        report = apply_exterior_v2(ctx)

        self.assertEqual(report["status"], "applied")
        self.assertEqual(report["style"]["family"], "sport")
        self.assertEqual(report["style"]["brand_palette_family"], "restrained")
        self.assertEqual(report["paint"]["brand_palette"]["family"], "restrained")

    def test_same_brand_palette_stays_related_across_distinct_vehicle_seeds(self) -> None:
        from automation_seed.brand_identity import resolve_identity

        reports = []
        for seed in ("small hatch", "utility van"):
            ctx = _make_ctx(
                _synthetic_design(), seed,
                options={"brand_dna_revision": "brand-dna-v2", "style_family": "auto"},
            )
            ctx.metadata["brand_identity"] = resolve_identity(ctx.root, "Nuvòra Motors")
            reports.append(apply_exterior_v2(ctx))
        families = {row["paint"]["brand_palette"]["family"] for row in reports}
        body_colors = {json.dumps(row["paint"]["primary_hsv"], sort_keys=True) for row in reports}
        self.assertEqual(len(families), 1)
        self.assertEqual(len(body_colors), 2)

    def test_determinism_and_job_id_independent_report(self) -> None:
        d1 = _synthetic_design(trim_uid="11111111111111111111111111111111")
        d2 = _synthetic_design(trim_uid="22222222222222222222222222222222")
        ctx1 = _make_ctx(d1, "same-seed-v2")
        ctx2 = _make_ctx(d2, "same-seed-v2")
        r1 = apply_exterior_v2(ctx1)
        r2 = apply_exterior_v2(ctx2)
        self.assertEqual(r1, r2)
        self.assertEqual(ctx1.metadata["style"], ctx2.metadata["style"])
        self.assertEqual(ctx1.metadata["body_bounds"], ctx2.metadata["body_bounds"])

        # Instance GUIDs differ across distinct trim UIDs (as required by Automation)
        f1 = d1.table("Trim").table("Fixtures")
        f2 = d2.table("Trim").table("Fixtures")
        self.assertEqual(len(f1.entries), len(f2.entries))
        self.assertNotEqual(f1.entries[0][1].get(16), f2.entries[0][1].get(16))

    def test_body_relative_cosmetics_revision_is_opt_in_deterministic_and_bounded(self) -> None:
        cat = load_exterior_catalog()

        # An absent revision keeps the existing profile identical to explicit legacy.
        legacy_default = _make_ctx(_synthetic_design(), "cosmetic-legacy")
        legacy_named = _make_ctx(
            _synthetic_design(), "cosmetic-legacy",
            options={"exterior_cosmetics_revision": "legacy"},
        )
        report_default = apply_exterior_v2(legacy_default, catalog=cat)
        report_legacy = apply_exterior_v2(legacy_named, catalog=cat)
        self.assertEqual(report_default, report_legacy)
        self.assertNotIn("exterior_cosmetics_revision", report_default)

        options = {
            "style_family": "offroad",
            "accessory_density": "loaded",
            "exterior_cosmetics_revision": "body-relative-v1",
        }
        deterministic_a = _make_ctx(
            _synthetic_design(
                body_type="EBodyType::EBT_SUV", width=190.0, length=465.0,
                height=168.0, front_axle_y=140.0, rear_axle_y=-140.0,
                year=2018,
            ),
            "body-relative-cosmetics", options=options,
        )
        deterministic_b = _make_ctx(
            _synthetic_design(
                body_type="EBodyType::EBT_SUV", width=190.0, length=465.0,
                height=168.0, front_axle_y=140.0, rear_axle_y=-140.0,
                year=2018,
            ),
            "body-relative-cosmetics", options=options,
        )
        report_a = apply_exterior_v2(deterministic_a, catalog=cat)
        report_b = apply_exterior_v2(deterministic_b, catalog=cat)
        self.assertEqual(report_a, report_b)
        self.assertEqual(report_a["exterior_cosmetics_revision"], "body-relative-v1")
        self.assertEqual(deterministic_a.metadata["style"]["exterior_cosmetics_revision"], "body-relative-v1")

        exhaust_layouts = set()
        for seed_index in range(16):
            ctx = _make_ctx(
                _synthetic_design(
                    body_type="EBodyType::EBT_SUV", width=190.0, length=465.0,
                    height=168.0, front_axle_y=140.0, rear_axle_y=-140.0,
                    year=2018,
                ),
                f"body-relative-cosmetics-{seed_index}", options=options,
            )
            report = apply_exterior_v2(ctx, catalog=cat)
            bounds = ctx.metadata["body_bounds"]
            for placement in report["placements"]:
                asset = cat.by_guid(placement["asset_uid"])
                self.assertIsNotNone(asset)
                px, py, pz = placement["position"]

                if placement["role"] == "exhaust":
                    half_asset_width = asset.approx_size[0] * placement["scale"][0] / 2.0
                    self.assertLessEqual(abs(px) + half_asset_width, bounds["half_width"] + 1.0)
                    self.assertGreaterEqual(py, bounds["y_min"])
                    self.assertLess(py, bounds["rear_axle_y"])
                    self.assertGreaterEqual(pz, bounds["z_min"])
                    self.assertLess(pz, bounds["z_min"] + bounds["height"] * 0.2)
                    exhaust_layouts.add((placement["mirrored"], round(abs(px) / bounds["half_width"], 2)))
                elif placement["role"] == "utility_misc":
                    self.assertLessEqual(abs(px), bounds["half_width"])
                    self.assertGreaterEqual(py, bounds["y_min"] + 5.0)
                    self.assertLessEqual(py, bounds["rear_axle_y"] - 5.0)
                    self.assertGreaterEqual(pz, bounds["z_min"])
                    self.assertLess(pz, bounds["beltline_z"])
                elif placement["role"] == "aerial":
                    if placement["zone"] == "roof":
                        self.assertLessEqual(abs(px), bounds["cabin_x_half"])
                        self.assertGreaterEqual(py, bounds["cabin_y_rear"])
                        self.assertLessEqual(py, bounds["cabin_y_front"])
                        self.assertLessEqual(pz, bounds["roof_z"])
                    else:
                        self.assertGreaterEqual(py, bounds["y_min"] + 6.0)
                        self.assertLess(py, bounds["rear_axle_y"])
                        self.assertLessEqual(pz, bounds["beltline_z"] + 2.0)

        self.assertGreaterEqual(len(exhaust_layouts), 2)

    def test_semantic_zones_symmetry_and_wire_format_across_all_families(self) -> None:
        cat = load_exterior_catalog()
        for idx, fam in enumerate(STYLE_FAMILIES):
            doc = _synthetic_design(year=1960 + idx * 5)
            ctx = _make_ctx(doc, f"ext-family-{fam}", options={"style_family": fam, "accessory_density": "normal"})
            report = apply_exterior_v2(ctx)
            self.assertEqual(report["status"], "applied")

            # Required metadata contracts for @interior
            self.assertIn("style", ctx.metadata)
            self.assertIn("body_bounds", ctx.metadata)
            for k in ("family", "cursed", "era_hint", "interior_tone", "primary_hsv", "accent_hsv", "trim_finish"):
                self.assertIn(k, ctx.metadata["style"])

            # Essential exterior parts present
            roles = set(report["roles_placed"])
            for essential in ("headlight", "taillight", "grille", "mirror", "door_handle", "exhaust", "license_plate", "fuel_cap"):
                self.assertIn(essential, roles, f"Missing {essential} in family {fam}")

            # Verify paired functional fixtures are symmetric (mirrored=True) in non-cursed families
            bounds = ctx.metadata["body_bounds"]
            for p in report["placements"]:
                asset = cat.by_guid(p["asset_uid"])
                self.assertIsNotNone(asset, f"Unknown non-catalog GUID: {p['asset_uid']}")
                if p["role"] in ("headlight", "taillight", "mirror", "door_handle", "fog_light", "fender_flare", "mud_flap"):
                    self.assertTrue(p["mirrored"], f"Expected mirrored=True for {p['role']} in {fam}")
                px, py, pz = p["position"]
                _rx, _ry, rz = p["rotation"]
                if p["zone"].startswith("front_") and p["zone"] != "front_fenders":
                    self.assertGreater(py, bounds["front_axle_y"])
                    self.assertAlmostEqual(rz, 0.0, places=1)
                elif p["zone"].startswith("rear_") and p["zone"] != "rear_fenders":
                    self.assertLess(py, bounds["rear_axle_y"])
                    self.assertAlmostEqual(rz, -180.0, places=1)
                elif p["zone"] == "doors":
                    self.assertLessEqual(abs(px), bounds["half_width"] + 1.0)
                    self.assertGreaterEqual(abs(px), bounds["half_width"] * 0.72)
                    self.assertAlmostEqual(abs(rz), 90.0, places=1)

            # Check non-overlap between headlights and grille on front fascia
            grille = next(p for p in report["placements"] if p["role"] == "grille")
            hl = next(p for p in report["placements"] if p["role"] == "headlight")
            g_hw = cat.by_guid(grille["asset_uid"]).approx_size[0] * grille["scale"][0] / 2.0
            hl_hw = cat.by_guid(hl["asset_uid"]).approx_size[0] * hl["scale"][0] / 2.0
            self.assertGreater(abs(hl["position"][0]) - hl_hw, g_hw - 1.0, f"Headlight overlaps grille in {fam}")

            # Validate 29-field wire rows & Lua round-trip
            trim = doc.table("Trim")
            fixtures = trim.table("Fixtures")
            inst_ids = set()
            for i, (key, row) in enumerate(fixtures.entries, 1):
                self.assertEqual(key, float(i))
                self.assertEqual([k for k, _ in row.entries], [float(n) for n in range(1, 30)])
                self.assertFalse(row.get(22))  # 2D conforming exterior
                self.assertTrue(all(row.get(s) > 0 for s in (8, 9, 10)))
                inst = row.get(16)
                self.assertNotIn(inst, inst_ids)
                inst_ids.add(inst)

            validate_numbers(doc)
            reparsed = parse(dump_lua(doc))
            self.assertEqual(len(reparsed.table("Trim").table("Fixtures").entries), len(fixtures.entries))

    def test_accessory_density_ordering(self) -> None:
        totals = {"clean": 0, "normal": 0, "loaded": 0}
        for density in totals:
            for i in range(25):
                doc = _synthetic_design()
                ctx = _make_ctx(
                    doc, f"density-seed-{i}",
                    options={"style_family": "sport", "accessory_density": density},
                )
                report = apply_exterior_v2(ctx)
                totals[density] += report["fixture_count"]
        self.assertLess(totals["clean"], totals["normal"])
        self.assertLess(totals["normal"], totals["loaded"])

    def test_probe_2a_vintage_corner_setback_and_era_guards(self) -> None:
        # Mirrors the 1940 rounded-fender sedan from Probe 2A (body 0E782988409E70E79491B3B8CF157D0F):
        # Verify headlights/taillights inset onto curved fenders, mirrors inset onto narrow cowl,
        # no asymmetric wiper bar, no modern front_lip/spoiler on pre-1968 non-cursed body,
        # and grille stays cleanly inside the lower front fascia.
        doc = _synthetic_design(
            body_type="EBodyType::EBT_SEDAN",
            width=160.9, length=407.9, height=127.9,
            front_axle_y=132.5, rear_axle_y=-132.5, doors=4, year=1940,
        )
        ctx = _make_ctx(
            doc, "probe-2a-vintage-regression",
            options={"style_family": "sport", "accessory_density": "loaded"},
        )
        report = apply_exterior_v2(ctx)
        bounds = ctx.metadata["body_bounds"]
        roles = {p["role"] for p in report["placements"]}
        self.assertNotIn("wiper", roles)
        self.assertNotIn("front_lip", roles)
        self.assertNotIn("rear_diffuser", roles)
        self.assertNotIn("wing", roles)
        self.assertNotIn("spoiler", roles)

        hl = next(p for p in report["placements"] if p["role"] == "headlight")
        tl = next(p for p in report["placements"] if p["role"] == "taillight")
        gr = next(p for p in report["placements"] if p["role"] == "grille")
        mir = next(p for p in report["placements"] if p["role"] == "mirror")

        # Headlights & taillights pulled back onto the curved vintage fenders (not floating 22cm out!)
        self.assertLessEqual(hl["position"][1], bounds["y_max"] - 18.0)
        self.assertGreaterEqual(tl["position"][1], bounds["y_min"] + 12.0)
        self.assertLessEqual(tl["position"][2], bounds["z_min"] + bounds["height"] * 0.36)
        # Grille sits cleanly in front fascia (not climbing the sloped hood)
        self.assertLessEqual(gr["position"][2], bounds["z_min"] + bounds["height"] * 0.26)
        self.assertLessEqual(gr["scale"][2], 1.46)
        # Mirror tucked onto the tapered vintage door shoulder
        self.assertLessEqual(abs(mir["position"][0]), bounds["half_width"] * 0.82)

        # Verify Modern/Y2K Venom packs are NOT mis-tagged as 1940 vintage in the catalog
        cat = load_exterior_catalog()
        for fx in cat.fixtures:
            low = fx.path.lower()
            if "venom_modern" in low:
                self.assertGreaterEqual(fx.year or 0, 2015)
            elif "venom_y2k" in low:
                self.assertGreaterEqual(fx.year or 0, 1998)

    def test_cursed_mode_exterior(self) -> None:
        doc = _synthetic_design()
        ctx = _make_ctx(doc, "cursed-ext-seed", options={"style_family": "cursed", "accessory_density": "loaded"})
        report = apply_exterior_v2(ctx)
        self.assertEqual(report["status"], "applied")
        self.assertTrue(ctx.metadata["style"]["cursed"])
        self.assertGreaterEqual(report["fixture_count"], 10)
        self.assertGreaterEqual(doc.table("Trim").table("AestheticSettings").get("WindowTransparency"), 0.78)
        validate_numbers(doc)

    @unittest.skipUnless(_MORPH_JSON.is_file() and _STOCK_COMP_CAR.is_file(), "Requires local morph reference")
    def test_morph_plus_v2_exterior_compatibility(self) -> None:
        data = json.loads(_MORPH_JSON.read_text("utf-8"))
        profile = MorphProfile(
            data["body_uid"],
            data["source"],
            tuple((name, tuple(vec)) for name, vec in data["rest_positions"].items()),
            tuple(BoneRange(item["name"], tuple(item["minimum"]), tuple(item["maximum"]), item.get("mirror")) for item in data["ranges"]),
        )
        doc = parse(_STOCK_COMP_CAR.read_bytes())
        ctx = _make_ctx(
            doc,
            "morph-compat-seed-1",
            options={"morphs_enabled": True, "style_family": "sport"},
            body_uid=profile.body_uid,
        )
        morph_report = apply_v2_morphs(ctx, profile=profile)
        ctx.metadata["morphs"] = morph_report
        self.assertTrue(morph_report["applied"])

        ext_report = apply_exterior_v2(ctx)
        self.assertEqual(ext_report["status"], "applied")
        self.assertTrue(ext_report["morphed_body"])
        self.assertTrue(ctx.metadata["body_bounds"]["morphed"])
        self.assertGreaterEqual(ext_report["fixture_count"], 8)
        validate_numbers(doc)
        reparsed = parse(dump_lua(doc))
        self.assertGreaterEqual(len(reparsed.table("Trim").table("Fixtures").entries), 8)

        # Verify morphs_enabled=False disables morph cleanly
        doc_disabled = parse(_STOCK_COMP_CAR.read_bytes())
        ctx_disabled = _make_ctx(
            doc_disabled, "morph-compat-seed-1",
            options={"morphs_enabled": False}, body_uid=profile.body_uid,
        )
        m_dis = apply_v2_morphs(ctx_disabled, profile=profile)
        self.assertFalse(m_dis["applied"])
        self.assertEqual(m_dis["reason"], "morphs_disabled")

    @unittest.skipUnless(_CONTROL_CAR.is_file(), "Requires local control.car")
    def test_bounds_on_real_control_car(self) -> None:
        doc = parse(_CONTROL_CAR.read_bytes())
        b = compute_body_bounds(doc.table("Trim"))
        self.assertEqual(b["body_class"], "sedan")
        self.assertAlmostEqual(b["width"], 145.262, places=2)
        self.assertAlmostEqual(b["wheelbase"], 234.0, places=2)

    def test_stream_isolation_and_real_catalog_batch(self) -> None:
        from automation_seed.catalog import load_catalog
        from automation_seed.environment import discover
        from automation_seed.generator import GenerationHooks, generate
        from automation_seed.mechanics import vary_mechanics

        auto = (discover().get("automation") or {}).get("path")
        if not auto:
            self.skipTest("Requires installed Automation Competitors.db")
        db_path = Path(auto) / "UE427/AutomationGame/Content/GameData/Camso/tycoon/Competitors.db"
        if not db_path.is_file():
            self.skipTest("Competitors.db not found")

        stock = load_catalog(db_path)

        def compose(ctx: GenerationContext) -> dict:
            return {"edits": vary_mechanics(ctx.design, ctx.root, ctx.attempt, ctx.edge, catalog=ctx.catalog)}

        def make_ext_hook(family: str, density: str):
            def _run(ctx: GenerationContext) -> dict:
                ctx.metadata["generation_options"] = {"style_family": family, "accessory_density": density}
                return apply_exterior_v2(ctx)
            return _run

        job_id = UUID("12345678-1234-5678-1234-567812345678")
        mech_only = generate("stream-isolation-seed", stock, job_id=job_id, build_id="25030173",
                             hooks=GenerationHooks(compose_mechanics=compose))
        v2_sport = generate("stream-isolation-seed", stock, job_id=job_id, build_id="25030173",
                            hooks=GenerationHooks(compose_mechanics=compose, generate_fixtures=make_ext_hook("sport", "loaded")))
        v2_clean = generate("stream-isolation-seed", stock, job_id=job_id, build_id="25030173",
                            hooks=GenerationHooks(compose_mechanics=compose, generate_fixtures=make_ext_hook("minimalist", "clean")))

        # Mechanics & base structure MUST be 100% identical across all visual options
        for key in ("independent_edits", "components", "engine_displacement_l", "mechanical_composition", "sources", "era"):
            self.assertEqual(mech_only.report[key], v2_sport.report[key])
            self.assertEqual(mech_only.report[key], v2_clean.report[key])

        # Visual exterior batch across 12 diverse seeds on real Competitors.db bodies
        families_seen = set()
        body_classes_seen = set()
        for i in range(12):
            gen = generate(
                f"real-v2-batch-{i}",
                stock,
                job_id=UUID(f"00000000-0000-4000-8000-{i:012x}"),
                build_id="25030173",
                hooks=GenerationHooks(compose_mechanics=compose, generate_fixtures=apply_exterior_v2),
            )
            fx = gen.report["fixtures"]
            self.assertEqual(fx["status"], "applied")
            self.assertGreaterEqual(fx["fixture_count"], 8)
            self.assertGreaterEqual(fx["paint"]["window_transparency"], 0.78)
            families_seen.add(fx["style"]["family"])
            body_classes_seen.add(fx["body_class"])
            reparsed = parse(gen.data)
            self.assertGreaterEqual(len(reparsed.table("Trim").table("Fixtures").entries), 8)
        self.assertGreaterEqual(len(families_seen), 4)
        self.assertGreaterEqual(len(body_classes_seen), 3)


if __name__ == "__main__":
    unittest.main()
