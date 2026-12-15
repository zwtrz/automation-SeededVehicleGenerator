import unittest
from automation_seed.inspired import _body_shape_score, interpret, interpret_v2
from automation_seed.optimizer import search


class TouringTests(unittest.TestCase):
    def test_local_intent(self):
        self.assertEqual(interpret("Fúsca de 1000 cavalos")["power_kw"],735.5)
        self.assertEqual(interpret("VW Käfer")["reference"],"beetle")
        self.assertEqual(interpret("renault kwid fudido")["style"],"cursed")
        self.assertEqual(interpret("uno com motor v12")["layout"],"V12")
        self.assertEqual(interpret("carro de velho tunado")["style"],"street_tuner")
        self.assertTrue(interpret("geladeira com turbo")["turbo"])
        self.assertEqual(interpret("da fipe 200 mil retardado")["price"],"unsupported")
        self.assertEqual(interpret("1,5 kw")["power_kw"],1.5)
        self.assertEqual(interpret("uno kwid 100 hp 300 cv")["conflicts"],["model","power"])
        for seed in ("", "asdjkh123", "🚗", "renault"):
            self.assertNotIn("reference",interpret(seed))

    def test_inspired_v2_aliases_disambiguation_and_units(self):
        self.assertEqual(interpret_v2("Renault kwidd")["reference"], "kwid")
        self.assertNotIn("reference", interpret_v2("modern Beetle"))
        self.assertEqual(interpret_v2("modern Beetle")["unsupported_reference"], "modern_beetle")
        self.assertEqual(interpret_v2("Fúsca de 1000 cavalos")["power_kw"], 735.49875)
        self.assertEqual(interpret_v2("VW Käfer")["reference"], "beetle")
        self.assertNotIn("reference", interpret_v2("unolette"))

    def test_body_shape_objective_has_no_engine_power_input(self):
        dimensions = (4070, 1540, 1500, 2400)
        self.assertEqual(_body_shape_score("sedan", dimensions, "sedan", 1969, 1969, dimensions), 0.0)

    def test_brand_engine_preferences_are_small_catalog_tiebreakers(self):
        from types import SimpleNamespace
        from automation_seed.inspired import _brand_engine_preference_penalty

        preferred = SimpleNamespace(
            engine_layout="EngBlock_V6_Name", aspiration="Aspiration_Turbo_Name",
            source_power=100.0, displacement=3.0,
        )
        mismatch = SimpleNamespace(
            engine_layout="EngBlock_Inl5_Name", aspiration="Aspiration_Supercharger_Name",
            source_power=20.0, displacement=1.0,
        )
        tendencies = {
            "preferred_engine_layout": "EngBlock_V",
            "preferred_aspiration": "Aspiration_Turbo_Name",
            "target_character": "performance", "preference_strength": 0.85,
        }
        match_penalty = _brand_engine_preference_penalty(
            preferred, tendencies, power_ceiling=100.0,
            min_displacement=1.0, max_displacement=3.0,
        )
        mismatch_penalty = _brand_engine_preference_penalty(
            mismatch, tendencies, power_ceiling=100.0,
            min_displacement=1.0, max_displacement=3.0,
        )
        self.assertEqual(match_penalty, 0.0)
        self.assertGreater(mismatch_penalty, 0.0)
        self.assertLessEqual(mismatch_penalty, 0.06)

    def test_power_tuning_keeps_block_limits(self):
        from automation_seed.mechanics import tune_power
        from automation_seed.dotcar import Table
        family = Table([(b"Bore", 82.), (b"Stroke", 90.)])
        variant = Table([(b"Bore", 80.), (b"Stroke", 90.), (b"Capacity", 2.), (b"IntakeSize", .74)])
        edits = tune_power(family, variant, 735., 150.)
        self.assertEqual(edits["Bore"], 82.)
        self.assertAlmostEqual(edits["Capacity"], 2*(82/80)**2)
        self.assertEqual(variant.get("IntakeSize"), .75)

    def test_touring_2_joint_fit_and_replay(self):
        from automation_seed.jobs import JobService, JobError
        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate
        from uuid import UUID
        service = JobService()
        try:
            build, catalog = service._source()
        except JobError as err:
            self.skipTest(str(err))
        finally:
            service.pool.shutdown()
        def build_car(seed, assembly):
            opts = {"assembly": assembly}
            if "cavalos" in seed:
                opts["input_mode"] = "inspired-v2"
            return generate(seed, catalog, job_id=UUID(int=1), build_id=build,
                            hooks=hooks_for_profile("playable-v3"), generation_options=opts)
        if str(build) != "25030173":
            self.skipTest("requires archived build")
        original = build_car("viadinho", "touring-1")
        car = build_car("viadinho", "touring-2")
        self.assertEqual(car.data, build_car("viadinho", "touring-2").data)
        before, after = [v.report["fixtures"]["interior"] for v in (original, car)]
        self.assertEqual(after["joint_fit"], "adjusted")
        def positions(report):
            return {p["role"]:p["position"] for p in report["placements"]}
        a,b = positions(before),positions(after)
        for role in ("driver_seat","steering_wheel","steering_column","driver_camera"):
            self.assertAlmostEqual(abs(b[role][0])-abs(a[role][0]), 8)
            self.assertAlmostEqual(b[role][2]-a[role][2], 3)
        fit = after["joint_fit_evidence"]
        self.assertGreaterEqual(fit["support_coverage_fraction"], .75)
        self.assertGreaterEqual(fit["measured_minimum_support_gap_cm"], -2.0)
        self.assertGreaterEqual(fit["measured_headroom_cm"], 10.0)
        self.assertGreaterEqual(fit["cabin_envelope_side_clearance_cm"], 2.0)
        self.assertAlmostEqual(fit["wheel_to_seat_centerline_cm"], 0.0, places=3)
        self.assertAlmostEqual(fit["camera_to_seat_centerline_cm"], 0.0, places=3)
        self.assertTrue(fit["plan_animation_config_preserved"])
        self.assertNotIn("rear_seat", b)
        self.assertEqual(b["passenger_seat"][0], -b["driver_seat"][0])
        for p in car.report["fixtures"]["exterior"]["placements"]:
            if p["role"] in ("headlight","taillight"):
                self.assertNotEqual(p["rotation"][2] % 180, 0)
        tail_car = build_car("Longtail 353", "touring-2")
        tail = tail_car.report["morphs"]
        self.assertTrue(10 <= abs(tail["deltas"]["rear_length"][1]) <= 20)
        base_tail = generate(
            "Longtail 353", catalog, job_id=UUID(int=1), build_id=build,
            hooks=hooks_for_profile("playable-v3"),
            generation_options={"assembly": "touring-2", "morphs_enabled": False},
        )
        morphed_lamps = sorted(
            p["position"][1] for p in tail_car.report["fixtures"]["exterior"]["placements"]
            if p["role"] == "taillight"
        )
        base_lamps = sorted(
            p["position"][1] for p in base_tail.report["fixtures"]["exterior"]["placements"]
            if p["role"] == "taillight"
        )
        self.assertEqual(len(morphed_lamps), len(base_lamps))
        for morphed, base in zip(morphed_lamps, base_lamps, strict=True):
            self.assertAlmostEqual(morphed - base, tail["deltas"]["rear_length"][1], places=2)
        old, new = [build_car("fusca de 1000 cavalos", v).report["inspired"]
                    for v in ("touring-1","touring-2")]
        self.assertGreater(new["selected_source_power_kw"], old["selected_source_power_kw"])
        self.assertEqual(new["body_class"], "sedan")
        self.assertEqual(new["native_power_status"], "pending")

    def test_touring_2_scaled_seats_fit_native_export_geometry(self):
        from automation_seed.jobs import JobService, JobError
        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate
        from uuid import UUID
        service = JobService()
        try:
            build, catalog = service._source()
        except JobError as err:
            self.skipTest(str(err))
        finally:
            service.pool.shutdown()
        if str(build) != "25030173":
            self.skipTest("requires archived build")

        job_id = UUID("1603e55f-829a-4f63-8c8d-1878813bb689")

        def build_candidate(revision):
            return generate(
                "2009 renault bosta", catalog, job_id=job_id, build_id=build,
                hooks=hooks_for_profile("playable-v2"), attempt=1,
                generation_options={
                    "assembly": "touring-2", "cabin_fit_revision": revision,
                    "steering_side": "lhd", "animate_steering_wheel": True,
                },
            )

        baseline = build_candidate("joint-v1")
        fitted = build_candidate("seat-scale-v1")
        self.assertEqual(fitted.data, build_candidate("seat-scale-v1").data)
        self.assertEqual(fitted.report["components"]["body_variant"], "92F9E9144B31A29DBD7843A84ED01404")
        before = baseline.report["fixtures"]["interior"]
        after = fitted.report["fixtures"]["interior"]
        self.assertEqual(before["joint_fit"], "original")
        self.assertEqual(after["joint_fit"], "adjusted")
        before_places = {p["role"]: p for p in before["placements"]}
        after_places = {p["role"]: p for p in after["placements"]}
        self.assertEqual(after_places["driver_seat"]["position"], [36.0, -17.0, -4.85])
        self.assertEqual(after_places["passenger_seat"]["position"], [-36.0, -17.0, -4.85])
        self.assertAlmostEqual(
            after_places["driver_seat"]["scale"][0],
            before_places["driver_seat"]["scale"][0] * 0.72, places=4,
        )
        for role in ("steering_wheel", "steering_column", "gauge_cluster", "driver_camera"):
            self.assertAlmostEqual(after_places[role]["position"][0] - before_places[role]["position"][0], 7.0)
            self.assertAlmostEqual(after_places[role]["position"][2] - before_places[role]["position"][2], -11.0)
        self.assertEqual(after_places["dashboard"]["position"], before_places["dashboard"]["position"])
        self.assertEqual(after["steering_animation"]["directive"], before["steering_animation"]["directive"])
        self.assertIsNotNone(after["steering_animation"]["directive"])

        evidence = after["joint_fit_evidence"]
        self.assertEqual(evidence["fit_revision"], "seat-scale-v1")
        self.assertEqual(evidence["seat_scale_x_factor"], 0.72)
        self.assertEqual(evidence["paired_support_evidence"]["driver"]["samples"], 40)
        self.assertEqual(evidence["paired_support_evidence"]["passenger"]["samples"], 37)
        self.assertEqual(evidence["support_source_evidence"]["native_export_sha256"],
                         "6ed3e57a56a6b7f19d4928078b419ad7dc020e9a4bfd14cd19fde72af399a2b3")
        self.assertEqual(evidence["support_coverage_fraction"], 1.0)
        self.assertGreaterEqual(evidence["measured_minimum_support_gap_cm"], 0.0)
        self.assertLessEqual(evidence["measured_median_support_gap_cm"], 4.0)
        self.assertGreaterEqual(evidence["cabin_envelope_side_clearance_cm"], 2.0)
        self.assertGreaterEqual(evidence["measured_headroom_cm"], 10.0)
        self.assertEqual(evidence["console_lateral_clearance_cm"], None)
        self.assertTrue(evidence["plan_animation_config_preserved"])

    def test_inspired_v3_locks_reference_shape_and_reports_power_ceiling(self):
        from automation_seed.jobs import JobService, JobError
        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate
        from uuid import UUID
        service = JobService()
        try:
            build, catalog = service._source()
        except JobError as err:
            self.skipTest(str(err))
        finally:
            service.pool.shutdown()
        if str(build) != "25030173":
            self.skipTest("requires archived build")

        def make(input_mode, shape_revision=None):
            options = {"assembly": "touring-2", "input_mode": input_mode}
            if shape_revision:
                options["body_shape_revision"] = shape_revision
            return generate("fusca de 1000 cavalos", catalog, job_id=UUID(int=1),
                            build_id=build, hooks=hooks_for_profile("playable-v3"),
                            generation_options=options)

        legacy = make("inspired-v2")
        refined = make("inspired-v3")
        self.assertEqual(refined.data, make("inspired-v3").data)
        old, new = legacy.report["inspired"], refined.report["inspired"]
        self.assertLess(new["body_shape_score"], old["body_shape_score"])
        self.assertTrue(new["reference_shape_locked"])
        self.assertEqual(new["selection_policy"], "inspired-v3-shape-locked")
        self.assertEqual(new["selection_revision"], "shape-locked-compatible-power-v1")
        self.assertEqual(refined.report["components"]["body_variant"], "B34CCAAC4EC58AD32E5E70B3BAA7D6B1")
        self.assertGreater(new["compatible_catalog_source_power_ceiling_kw"], 0)
        self.assertTrue(new["target_above_compatible_catalog_source_ceiling"])
        self.assertGreater(new["requested_minus_catalog_source_ceiling_kw"], 0)
        self.assertEqual(new["native_power_status"], "pending")

        brand_options = {"assembly": "touring-2", "input_mode": "inspired-v3",
                         "brand_dna_revision": "brand-dna-v3", "manufacturer": "Nuvora Motors"}
        branded = generate("fusca de 1000 cavalos", catalog, job_id=UUID(int=1),
                           build_id=build, hooks=hooks_for_profile("playable-v3"),
                           generation_options=brand_options)
        branded_repeat = generate("fusca de 1000 cavalos", catalog, job_id=UUID(int=1),
                                  build_id=build, hooks=hooks_for_profile("playable-v3"),
                                  generation_options=brand_options)
        self.assertEqual(branded.data, branded_repeat.data)
        self.assertEqual(branded.report["components"]["body_variant"], "B34CCAAC4EC58AD32E5E70B3BAA7D6B1")
        self.assertEqual(branded.report["inspired"]["power_kw"], new["power_kw"])
        self.assertIn("brand_engineering_preference", branded.report["inspired"])
        self.assertEqual(branded.report["brand_identity"]["brand_dna_revision"], "brand-dna-v3")
        self.assertTrue(branded.report["brand_identity"]["preference_contract"][
            "applied_to_powertrain_selection"])
        self.assertTrue(branded.report["inspired"]["brand_engineering_preference"][
            "native_compatibility_override"])

        shaped = make("inspired-v3", "native-shape-v1")
        shaped_repeat = generate(
            "fusca de 1000 cavalos", catalog, job_id=UUID(int=1),
            build_id=build, hooks=hooks_for_profile("playable-v3"),
            generation_options={"assembly": "touring-2", "input_mode": "inspired-v3",
                                "body_shape_revision": "native-shape-v1"},
        )
        self.assertEqual(shaped.data, shaped_repeat.data)
        self.assertEqual(shaped.report["components"]["body_variant"], "B34CCAAC4EC58AD32E5E70B3BAA7D6B1")
        morph = shaped.report["morphs"]
        self.assertEqual(morph["revision"], "native-shape-v1")
        self.assertEqual(morph["method"], "bounded_reference_fit")
        self.assertEqual(morph["shape_fit"]["predicted_dimensions_mm"][0], 4070.0)
        self.assertEqual(morph["shape_fit"]["native_render_confirmation"], False)
        self.assertAlmostEqual(morph["deltas"]["front-end"][1], 3.85)
        self.assertAlmostEqual(morph["deltas"]["rear-end"][1], -3.85)
        base_anchors = {p["role"]: p["position"] for p in
                        refined.report["fixtures"]["exterior"]["placements"]}
        shaped_anchors = {p["role"]: p["position"] for p in
                          shaped.report["fixtures"]["exterior"]["placements"]}
        self.assertAlmostEqual(shaped_anchors["headlight"][1] - base_anchors["headlight"][1], 3.85)
        self.assertAlmostEqual(shaped_anchors["taillight"][1] - base_anchors["taillight"][1], -3.85)

        kwid = generate(
            "Renault kwidd 80 cv", catalog, job_id=UUID("30000000-0000-4000-8000-000000000001"),
            build_id=build, hooks=hooks_for_profile("playable-v3"),
            generation_options={"assembly": "touring-2", "input_mode": "inspired-v3",
                                "body_shape_revision": "native-shape-v1"},
        )
        self.assertEqual(kwid.report["components"]["body_variant"], "8EB6711D4FD71FA5F681FF946AD68CA5")
        kwid_fit = kwid.report["morphs"]["shape_fit"]
        self.assertEqual(kwid_fit["predicted_dimensions_mm"], [3731.0, 1475.0, 1445.0, 2360.0])
        self.assertEqual(kwid.report["morphs"]["deltas"]["roof_height"][2], 12.0)

        kwid_v2 = generate(
            "Renault kwidd 80 cv", catalog,
            job_id=UUID("30000000-0000-4000-8000-000000000001"),
            build_id=build, hooks=hooks_for_profile("playable-v3"),
            generation_options={"assembly": "touring-2", "input_mode": "inspired-v3",
                                "body_shape_revision": "native-shape-v2"},
        )
        self.assertEqual(kwid_v2.data, generate(
            "Renault kwidd 80 cv", catalog,
            job_id=UUID("30000000-0000-4000-8000-000000000001"),
            build_id=build, hooks=hooks_for_profile("playable-v3"),
            generation_options={"assembly": "touring-2", "input_mode": "inspired-v3",
                                "body_shape_revision": "native-shape-v2"},
        ).data)
        self.assertEqual(kwid_v2.report["morphs"]["revision"], "native-shape-v2")
        self.assertEqual(kwid_v2.report["morphs"]["deltas"]["roof_height"][2], 15.6)
        self.assertEqual(kwid_v2.report["morphs"]["shape_fit"]["predicted_dimensions_mm"],
                         [3731.0, 1475.0, 1481.0, 2360.0])
        self.assertEqual(kwid_v2.report["morphs"]["shape_fit"]["native_render_confirmation"], False)

    def test_native_shape_profiles_keep_unmodeled_kwid_dimensions_explicit(self):
        from automation_seed.body_shape import reference_shape_displacements
        from automation_seed.generation_profiles import _load_native_shape_profiles

        profiles = _load_native_shape_profiles()
        self.assertEqual(set(profiles), {
            "B34CCAAC4EC58AD32E5E70B3BAA7D6B1", "8EB6711D4FD71FA5F681FF946AD68CA5",
        })
        kwid = reference_shape_displacements(profiles["8EB6711D4FD71FA5F681FF946AD68CA5"], {
            "reference": "kwid", "source_mm": [3721, 1475, 1325, 2360],
            "target_mm": [3731, 1579, 1481, 2423],
        })
        self.assertEqual(kwid["predicted_dimensions_mm"], [3731.0, 1475.0, 1445.0, 2360.0])
        self.assertEqual(kwid["unmodeled_axes"], ["width", "wheelbase"])
        self.assertEqual(kwid["native_render_confirmation"], False)
        self.assertEqual(kwid["requested_deltas_cm"]["roof_height"], [0.0, 0.0, 12.0])

    def test_deterministic_search_includes_stock(self):
        args = ([4.14,1.13,.59],[(.1,17)]*3,{i:90 for i in range(0,6400,100)},1200,4.4,.335,704,.175)
        ratios, audit = search(*args)
        self.assertEqual((ratios,audit),search(*args))
        self.assertGreaterEqual(audit["proposed_estimate"][0],audit["baseline_estimate"][0])
        self.assertTrue(ratios[0]>ratios[1]>ratios[2]>0)

    def test_refined_inspired_cli_defaults_to_animated_playable_v3(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import Mock, patch
        from automation_seed.cli import main

        service = Mock()
        service.start.return_value = {"job_id": "offline-cli", "status": "complete"}
        with patch("sys.argv", ["automation-seed", "generate", "--seed", "fusca de 1000 cavalos",
                                "--inspired-refined"]), \
             patch("automation_seed.cli.JobService", return_value=service), \
             patch("automation_seed.cli._wait", side_effect=lambda _service, result: result), \
             redirect_stdout(StringIO()):
            main()
        options = service.start.call_args.kwargs
        self.assertEqual(options["generation_profile"], "playable-v3")
        self.assertEqual(options["generation_options"]["input_mode"], "inspired-v5")
        self.assertEqual(options["generation_options"]["assembly"], "touring-2")

    def test_cli_brand_dna_opt_in_and_inspired_manufacturer(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import Mock, patch
        from automation_seed.cli import main

        service = Mock()
        service.start.return_value = {"job_id": "offline-cli", "status": "complete"}
        with patch("sys.argv", ["automation-seed", "generate", "--seed", "ordinary Seed text", "--brand-dna"]), \
             patch("automation_seed.cli.JobService", return_value=service), \
             patch("automation_seed.cli._wait", side_effect=lambda _service, result: result), \
             redirect_stdout(StringIO()):
            main()
        options = service.start.call_args.kwargs
        self.assertEqual(options["generation_profile"], "playable-v2")
        self.assertEqual(options["generation_options"]["brand_dna_revision"], "brand-dna-v3")
        self.assertNotIn("manufacturer", options["generation_options"])

        service.reset_mock()
        service.start.return_value = {"job_id": "offline-cli", "status": "complete"}
        with patch("sys.argv", ["automation-seed", "generate", "--seed", "small hatch", "--inspired-refined",
                                "--manufacturer", "Société Nébuleuse"]), \
             patch("automation_seed.cli.JobService", return_value=service), \
             patch("automation_seed.cli._wait", side_effect=lambda _service, result: result), \
             redirect_stdout(StringIO()):
            main()
        options = service.start.call_args.kwargs
        self.assertEqual(options["generation_options"]["manufacturer"], "Société Nébuleuse")
        self.assertEqual(options["generation_options"]["brand_dna_revision"], "brand-dna-v3")
