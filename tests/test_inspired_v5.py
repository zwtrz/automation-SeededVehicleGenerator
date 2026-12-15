"""Catalog category matching, brand independence and offline bounded power plans."""
import unittest

from automation_seed.brand_identity import REVISION_V3, resolve_identity
from automation_seed.inspired import (
    choose_v5,
    interpret_v2,
    interpret_v3,
    tune_power_v5,
)
from automation_seed.rng import root_seed


class DescriptionTests(unittest.TestCase):
    def test_exact_terms_and_ambiguity(self):
        for seed, key in (("supercar", "supercar"), ("superesportivo", "supercar"),
                          ("pickup", "pickup"), ("picape", "pickup"),
                          ("utilitário", "utility"), ("sport utility vehicle", "suv"),
                          ("carro econômico", "economy"), ("station wagon", "wagon")):
            self.assertEqual(interpret_v3(seed)["vehicle_class"], key)
            self.assertNotIn("vehicle_class", interpret_v2(seed))
        for text in ("qupid fuscar supercarpet", "abcPICKUPq 4x40 i499", "!?🤖"):
            self.assertEqual(set(interpret_v3(text)), {"parser", "data", "conflicts", "truncated"})
        conflict = interpret_v3("pickup supercar AWD rwd V8 i4 aspirado turbo 70 hp 80 cv")
        fields = {"vehicle_class", "drive", "layout", "turbo", "power"}
        self.assertEqual(set(conflict["conflicts"]), fields)
        self.assertFalse(fields & conflict.keys())
        self.assertEqual(interpret_v3("fusca picape")["reference"], "beetle")

    def test_engine_and_drive_in_both_languages(self):
        for text in ("4 cilindros em linha sem turbo tração dianteira", "inline-4 naturally aspirated FWD"):
            intent = interpret_v3(text)
            self.assertEqual((intent["layout"], intent["turbo"], intent["drive"]), ("Inl4", False, "FWD"))
        self.assertEqual(interpret_v3("V-8 twin turbo tração integral")["drive"], "AWD")
        self.assertEqual(interpret_v3("boxer 6")["layout"], "Box6")
        self.assertNotIn("manufacturer", interpret_v3("Renault Kwid"))


class CatalogSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from automation_seed.jobs import JobError, JobService
        service = JobService()
        cls.addClassCleanup(service.pool.shutdown, wait=True)
        try:
            build, cls.catalog = service._source()
        except JobError as exc:
            raise unittest.SkipTest(str(exc))
        if str(build) != "25030173":
            raise unittest.SkipTest("Pinned to catalog build 25030173")

    def select(self, seed, manufacturer=None):
        root = root_seed(seed)
        brand = resolve_identity(root, manufacturer, brand_dna_revision=REVISION_V3)
        intent = interpret_v3(seed)
        result = choose_v5(self.catalog, intent, root, 0, self.catalog.designs[0],
                           brand_tendencies=brand["engineering_tendencies"])
        return intent, result, brand

    def test_catalog_classes_and_complete_assemblies(self):
        for seed, category, body in (("supercar V12 AWD", "SUPER", "coupe"),
                                     ("pickup 4x4 V8", "PICKUP", "truck"),
                                     ("picape", "PICKUP", "truck"),
                                     ("utility", "FAMILY_UTILITY", "suv"),
                                     ("carro econômico", "CITY_ECO", "hatchback")):
            intent, (structure, engine, swap), _ = self.select(seed)
            self.assertEqual(intent["body_class"], body)
            self.assertTrue(intent["catalog_category"].startswith(category))
            self.assertNotIn("unmet_powertrain_constraints", intent)
            self.assertIs(structure, engine)
            self.assertIsNone(swap)

    def test_manufacturer_is_independent_of_class_and_explicit_constraints(self):
        _, compact, first = self.select("compact", "Nuvòra Motors")
        b, supercar, second = self.select("supercar V12 AWD", "NUVÒRA MOTORS")
        c, _, third = self.select("supercar V12 AWD", "Gear Garden")
        self.assertEqual(first["mark_hash"], second["mark_hash"])
        self.assertNotEqual(first["model_name"], second["model_name"])
        self.assertNotEqual(second["mark_hash"], third["mark_hash"])
        self.assertNotEqual(compact[0].body_variant_uid, supercar[0].body_variant_uid)
        self.assertNotEqual(compact[1].variant_uid, supercar[1].variant_uid)
        for intent in (b, c):
            self.assertIn("_V12_", intent["selected_engine_layout"])
            self.assertIn("AWD", intent["selected_drivetrain"])
        self.assertEqual(self.select("zXq !!!"), self.select("zXq !!!", "   "))
        variants = {self.select(f"pickup zXq{index}", "Nuvòra Motors")[1][0].trim_uid for index in range(6)}
        self.assertGreater(len(variants), 1)

    def test_power_comparison_and_bounded_plan(self):
        intent, _, _ = self.select("fusca 1000 cv")
        plan = intent["power_plan"]
        self.assertAlmostEqual(plan["target_kw"], 735.50, places=2)
        self.assertAlmostEqual(plan["source_kw"], 385.90, places=2)
        self.assertIsNone(plan["realized_kw"])
        self.assertEqual(plan["predicted_kw"], plan["source_kw"])
        self.assertEqual(plan["family_limits_mm"], {"Bore": 95.5, "Stroke": 97.0})
        self.assertEqual(plan["baseline_edits"], {"IntakeSize": .55, "SpringStiffnessSetting": .35})
        observed = plan["catalog_control_ranges"]
        self.assertGreater(observed["observations"], 1)
        for field, value in plan["baseline_edits"].items():
            low, high = observed[field]
            self.assertLessEqual(low, value)
            self.assertLessEqual(value, high)
        self.assertEqual(len(plan["offline_probes"]), 2)
        bounded, locked = intent["shape_power_comparison"]
        self.assertLess(bounded["relative_source_error"], locked["relative_source_error"])
        self.assertLess(locked["shape_score"], bounded["shape_score"])
        self.assertLessEqual(bounded["shape_score"] - locked["shape_score"], .34)
        self.assertEqual(plan["engine_variant"], bounded["engine_variant"])

    def test_flow_v4_stages_only_native_observed_comparable_controls(self):
        from uuid import UUID

        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate
        from automation_seed.dotcar import parse

        options = {
            "assembly": "touring-2", "input_mode": "inspired-v5",
            "power_tuning_revision": "flow-v4", "body_shape_revision": "native-shape-v6",
        }
        build = "25030173"
        first = generate(
            "fusca de 1000 cavalos", self.catalog, job_id=UUID(int=55), build_id=build,
            hooks=hooks_for_profile("playable-v3"), generation_options=options,
        )
        repeat = generate(
            "fusca de 1000 cavalos", self.catalog, job_id=UUID(int=55), build_id=build,
            hooks=hooks_for_profile("playable-v3"), generation_options=options,
        )
        self.assertEqual(first.data, repeat.data)
        self.assertEqual(first.report["morphs"]["revision"], "native-shape-v6")
        self.assertEqual(first.report["morphs"]["anchor_response_calibration"]["revision"],
                         "native-shape-response-v1")
        intent = first.report["inspired"]
        reference = intent["power_plan"]["native_control_reference"]
        self.assertEqual(reference["status"], "staged_for_native_recalculation")
        self.assertEqual(reference["scope"], "same_layout_aspiration_fuel_capacity_window")
        self.assertEqual(reference["reference_family_uid"], "CE2D6D2D4A5FE67003399E93BA71193F")
        self.assertEqual(reference["reference_variant_uid"], "752F55BA4872F18276B8DFBF3369FDD4")
        self.assertAlmostEqual(reference["reference_native_peak_power_kw"], 499.43925317573394)
        self.assertAlmostEqual(reference["reference_native_mttf"], 58.64341402343102)
        self.assertEqual(reference["applied_controls"], {
            "CamProfileSetting": 0.5664988180805438, "RPMLimit": 7400.0,
        })
        self.assertIsNone(reference["selected_engine_realized_power_kw"])
        self.assertTrue(reference["native_recalculation_required"])
        variant = parse(first.data).table("Variant")
        self.assertAlmostEqual(variant.get("CamProfileSetting"), 0.5664988180805438)
        self.assertEqual(variant.get("RPMLimit"), 7400.0)

    def test_current_kwid_retains_near_target_donor(self):
        intent, _, _ = self.select("Renault Kwid 80 cv")
        plan = intent["power_plan"]
        self.assertAlmostEqual(plan["target_kw"], 58.84, places=2)
        self.assertAlmostEqual(plan["source_kw"], 59.80, places=2)
        self.assertEqual(intent["source_mm"], [3721, 1475, 1325, 2360])
        self.assertEqual(plan["baseline_edits"], {})
        self.assertEqual(plan["offline_probes"], [])
        self.assertEqual(tune_power_v5(None, None, plan["target_kw"], plan["source_kw"]), {})

    def test_flow_v5_changes_only_the_observed_exhaust_package(self):
        from uuid import UUID

        from automation_seed.dotcar import dump_lua, parse
        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate

        def vehicle(flow, seed="fusca de 1000 cavalos"):
            return generate(
                seed, self.catalog, job_id=UUID(int=55), build_id="25030173",
                hooks=hooks_for_profile("playable-v3"), generation_options={
                    "assembly": "touring-2", "input_mode": "inspired-v5",
                    "body_shape_revision": "native-shape-v6", "gearing": "optimized-v2",
                    "power_tuning_revision": flow,
                },
            )

        control = vehicle("flow-v3")
        tuned = vehicle("flow-v5")
        self.assertEqual(tuned.data, vehicle("flow-v5").data)
        self.assertEqual(tuned.report["sources"], control.report["sources"])
        plan = tuned.report["inspired"]["power_plan"]
        self.assertIsNone(plan["realized_kw"])
        self.assertEqual(plan["native_status"], "pending")
        probe = plan["native_exhaust_probe"]
        self.assertEqual(probe["control_revision"], "flow-v3")
        self.assertEqual(probe["reference_variant_uid"], "752F55BA4872F18276B8DFBF3369FDD4")
        self.assertEqual(probe["applied_controls"], {
            "Headers": "Header_LongTube_Name", "HeaderSize": .50,
            "Muffler1": "Muffler_None_Name", "Muffler2": "Muffler_Straight_Name",
        })
        control_doc, tuned_doc = parse(control.data), parse(tuned.data)
        control_variant, tuned_variant = control_doc.table("Variant"), tuned_doc.table("Variant")
        self.assertEqual(tuned_variant.get("RPMLimit"), 5700.0)
        for field, applied in probe["applied_controls"].items():
            self.assertEqual(tuned_variant.get(field), applied.encode() if isinstance(applied, str) else applied)
            tuned_variant.set(field, control_variant.get(field))
        self.assertEqual(dump_lua(tuned_doc), dump_lua(control_doc))

        kwid = "Renault Kwid 80 cv"
        near_target = vehicle("flow-v5", kwid)
        self.assertNotIn("native_exhaust_probe", near_target.report["inspired"]["power_plan"])
        self.assertEqual(near_target.data, vehicle("flow-v3", kwid).data)

    def test_serialized_baseline_and_literal_seed_mode(self):
        from uuid import UUID

        from automation_seed.dotcar import parse
        from automation_seed.generator import GenerationHooks, generate

        def vehicle(**options):
            return generate(
                "fusca 1000 cv", self.catalog, job_id=UUID(int=1), build_id="25030173",
                hooks=GenerationHooks(compose_mechanics=lambda ctx: {}),
                generation_options={"assembly": "touring-2", "brand_dna_revision": REVISION_V3, **options},
            )

        self.assertNotIn("inspired", vehicle().report)
        fresh = vehicle(input_mode="inspired-v5", manufacturer="Nuvòra")
        self.assertEqual(fresh.fingerprint, vehicle(input_mode="inspired-v5", manufacturer="Nuvòra").fingerprint)
        plan = fresh.report["inspired"]["power_plan"]
        variant = parse(fresh.data).table("Variant")
        for key, value in plan["baseline_edits"].items():
            self.assertAlmostEqual(variant.get(key), value)
        for key in ("Bore", "Stroke", "Capacity", "RPMLimit"):
            self.assertAlmostEqual(variant.get(key), plan["original_controls"][key])
        self.assertNotIn("power_plan", vehicle(input_mode="inspired-v4").report["inspired"])
