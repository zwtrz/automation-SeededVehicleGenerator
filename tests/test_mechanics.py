import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from automation_seed.benchmark import run_diversity_benchmark
from automation_seed.catalog import build_design, load_catalog
from automation_seed.dotcar import Table, parse
from automation_seed.generation_profiles import BASELINE_PROFILE, MECHANICAL_PROFILE, hooks_for_profile
from automation_seed.generator import generate
from automation_seed.mechanics import vary_mechanics
from automation_seed.rng import root_seed
from test_catalog import make_database, table_bytes, uid


_JOB = UUID("217448c7-9114-4668-9864-b5fb5d3ca49e")
_IDS = {kind: uid(number) for number, kind in enumerate(("Model", "Trim", "Family", "Variant"), 100)}
_DISPLACEMENT = 80 * 80 * 90 * 4 * 3.14159265 / 4e6


def table(**values):
    output = Table()
    for key, value in values.items():
        output.set(key, value)
    return output


class MechanicalVariationTests(unittest.TestCase):
    def test_displacement_tracks_variant_sizes_without_growing_family(self):
        design = table(
            Family=table(BlockConfig="EngBlock_Inl4_Name", Bore=80, Stroke=90),
            Variant=table(Bore=80, Stroke=90, Capacity=_DISPLACEMENT),
            Trim=table(),
        )
        changes = vary_mechanics(design, root_seed("engine dimensions"), 0, True)
        family, variant = design.table("Family"), design.table("Variant")
        self.assertEqual((family.get("Bore"), family.get("Stroke")), (80, 90))
        bore, stroke = variant.get("Bore"), variant.get("Stroke")
        self.assertTrue(68 <= bore <= 80)
        self.assertTrue(81 <= stroke <= 90)
        self.assertAlmostEqual(variant.get("Capacity"), bore * bore * stroke * 4 * 3.14159265 / 4e6)
        self.assertEqual(changes["engine_geometry"]["Capacity"], variant.get("Capacity"))

    def test_two_axles_keep_independent_clearance_and_original_rolling_radius(self):
        width, rim, diameter = 195, 18, 790
        axle = table(
            Inside=105, Outside=90, MaxInside=150, MaxOutside=140,
            Width=width, Rim=rim, Profile=85, ProfileCalc=(diameter - 25.4 * rim) * 50 / width,
            OverallDiameter=diameter,
        )
        trim = table(
            FrontTyreWidth=width, RearTyreWidth=width, FrontRimDiameter=rim, RearRimDiameter=rim,
            FrontOverallDiameter=diameter, RearOverallDiameter=diameter,
            TyreDetails=table(MinProfile=65, Front=axle, Rear=axle.clone()),
        )
        design = table(Family=table(), Variant=table(), Trim=trim)
        changes = vary_mechanics(design, root_seed("widths"), 0, True)
        self.assertIn("wheel_dimensions", changes)
        for name in ("Front", "Rear"):
            wheel = trim.table("TyreDetails").table(name)
            new_width = trim.get(name + "TyreWidth")
            self.assertEqual(wheel.get("Width"), new_width)
            self.assertEqual(wheel.get("Inside") + wheel.get("Outside"), new_width)
            self.assertEqual(wheel.get("Inside") - wheel.get("Outside"), 15)
            self.assertLessEqual(wheel.get("Inside"), wheel.get("MaxInside"))
            self.assertLessEqual(wheel.get("Outside"), wheel.get("MaxOutside"))
            self.assertAlmostEqual(wheel.get("ProfileCalc"), (diameter - 25.4 * rim) * 50 / new_width)
            self.assertGreaterEqual(wheel.get("Profile"), 65)
            self.assertEqual(trim.get(name + "OverallDiameter"), diameter)
            self.assertEqual(trim.get(name + "RimDiameter"), rim)

    def test_missing_mismatched_fields_do_not_get_guessed(self):
        variant = table(Bore=80, Stroke=90, Capacity=55)
        trim = table(DriveType="DriveType_FLongRWD_Name", PowerDistribution=0)
        design = table(Family=table(BlockConfig="EngBlock_Inl4_Name", Bore=80, Stroke=90), Variant=variant, Trim=trim)
        self.assertEqual(vary_mechanics(design, root_seed("layout"), 0, False), {})
        self.assertEqual(variant.get("Capacity"), 55)
        self.assertEqual(trim.get("PowerDistribution"), 0)


class MechanicalProfileTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = make_database(Path(scratch.name) / "stock.db")
        with closing(sqlite3.connect(path)) as db, db:
            for name, kind in {
                "Differential": "TEXT", "GearboxRatios": "TEXT", "AdvancedGearing": "BLOB", "FrontCamber": "REAL",
            }.items():
                db.execute(f"ALTER TABLE Trims ADD COLUMN {name} {kind}")
            db.execute(
                "UPDATE Trims SET Differential='Stock', GearboxRatios='Five', AdvancedGearing=?, FrontCamber=-0.5",
                (table_bytes(IsAdvancedGearingEnabled=False),),
            )
            db.execute("UPDATE Trims SET Differential='Alternative', GearboxRatios='Four' WHERE UID=?", (uid(3),))
            db.execute("UPDATE Trims SET Differential='Future', InternalDays=2020 WHERE UID=?", (uid(4),))
        self.catalog = load_catalog(path)

    def test_presets_respect_era_and_explicit_gearing(self):
        source = self.catalog.find_design(uid(2))
        differentials = set()
        for index in range(20):
            built = build_design(self.catalog, source, ids=_IDS, version=2608310000)
            trim = built.table("Trim")
            trim.table("AdvancedGearing").set("IsAdvancedGearingEnabled", True)
            vary_mechanics(built, root_seed(f"more parts {index}"), 0, True, catalog=self.catalog)
            differentials.add(trim.get("Differential"))
            self.assertEqual(trim.get("GearboxRatios"), b"Five")
        self.assertEqual(differentials, {b"Stock", b"Alternative"})

    def test_opt_in_profile_reaches_real_serialized_output_and_keeps_baseline(self):
        kwargs = {"job_id": _JOB, "build_id": "test"}
        base = generate("profile smoke", self.catalog, **kwargs)
        explicit = generate("profile smoke", self.catalog, **kwargs, hooks=hooks_for_profile(BASELINE_PROFILE))
        self.assertEqual((base.data, base.fingerprint), (explicit.data, explicit.fingerprint))
        hooks = hooks_for_profile(MECHANICAL_PROFILE)
        altered = generate("profile smoke", self.catalog, **kwargs, hooks=hooks)
        repeated = generate("profile smoke", self.catalog, **kwargs, hooks=hooks)
        self.assertNotEqual(altered.fingerprint, base.fingerprint)
        self.assertEqual((altered.data, altered.fingerprint), (repeated.data, repeated.fingerprint))
        report = altered.report["mechanical_composition"]
        self.assertEqual(report["profile"], MECHANICAL_PROFILE)
        self.assertEqual(report["validation"], "offline")
        trim = parse(altered.data).table("Trim")
        self.assertEqual(trim.get("FrontCamber"), report["edits"]["alignment"]["FrontCamber"])
        with self.assertRaisesRegex(ValueError, "Unknown generation profile"):
            hooks_for_profile("unregistered")

    def test_benchmark_reuses_profile_in_independent_repeat_runs(self):
        result = run_diversity_benchmark(self.catalog, "test", count=4, profile=MECHANICAL_PROFILE)
        self.assertEqual(result["generation_profile"], MECHANICAL_PROFILE)
        self.assertEqual(result["completed"], 4)
        self.assertEqual(result["repeat_summary"]["passed"], 3)
        self.assertEqual(result["mechanical_subsystem_design_counts"]["alignment"], 4)


if __name__ == "__main__":
    unittest.main()
