import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4

from automation_seed import benchmark
from automation_seed.catalog import load_catalog
from automation_seed.dotcar import Table, dump_lua, parse
from automation_seed.generator import Generated, generate
from test_catalog import make_database


class OfflineBenchmarkTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.catalog = load_catalog(make_database(Path(scratch.name) / "stock.db"))

    def test_seed_corpora_are_distinct_and_validated(self):
        offline = benchmark.benchmark_seeds(25)
        self.assertEqual(len(offline), 25)
        self.assertEqual(len(set(offline)), 25)
        live = benchmark.live_benchmark_seeds(12)
        self.assertEqual(len(live), 12)
        self.assertEqual(len(set(live)), 12)
        with self.assertRaises(ValueError):
            benchmark.benchmark_seeds(0)
        with self.assertRaises(ValueError):
            benchmark.live_benchmark_seeds(0)

    def test_gate_f_offline_metrics_schema_and_determinism(self):
        result = benchmark.run_diversity_benchmark(self.catalog, "25030173", count=12, repeat_count=3)
        self.assertEqual(result["attempted"], 12)
        self.assertEqual(result["completed"], 12)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["repaired"], 0)
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(result["repeat_summary"], {"checked": 3, "passed": 3, "all_passed": True})

        for key in (
            "unique_body_families", "unique_body_variants", "unique_engine_architectures",
            "unique_aspirations", "unique_drivetrains", "unique_gearboxes", "unique_chassis_types",
        ):
            self.assertGreaterEqual(result["diversity"][key], 1)

        self.assertEqual(
            result["novelty"]["novel_mechanical_combinations"] + result["novelty"]["stock_matching_combinations"],
            result["completed"],
        )
        self.assertEqual(result["fixtures"]["total_fixtures"], 0)
        self.assertEqual(result["fixtures"]["nonzero_fixture_rate"], 0.0)
        self.assertEqual(result["morphs"]["bones_varied"], 0)
        self.assertEqual(result["repairs"]["repair_frequency"], 0.0)
        self.assertGreater(result["property_provenance"]["total_generated_properties"], 0)
        self.assertGreater(result["property_provenance"]["total_inherited_properties"], 0)

    def test_measures_novelty_fixtures_morphs_repairs_and_provenance(self):
        def _make_fixture(asset: bytes, pos, rot, scale, mirrored: bool, category: bytes) -> Table:
            return Table([
                (1.0, asset),
                (2.0, pos[0]), (3.0, pos[1]), (4.0, pos[2]),
                (5.0, rot[0]), (6.0, rot[1]), (7.0, rot[2]),
                (8.0, scale[0]), (9.0, scale[1]), (10.0, scale[2]),
                (11.0, mirrored),
                (14.0, category),
            ])

        def _make_bone_vec(x: float, y: float, z: float) -> Table:
            return Table([(1.0, x), (2.0, y), (3.0, z)])

        real_generate = generate

        def fake_generate(seed, catalog, *, job_id, build_id, palette_path=None, edge=True, attempt=0):
            base = real_generate(seed, catalog, job_id=job_id, build_id=build_id, palette_path=palette_path, edge=edge)
            root = parse(base.data)
            trim = root.table("Trim")
            report = dict(base.report)
            components = dict(report["components"])

            if seed == "novel-seed":
                trim.set("DriveType", b"DriveType_AWD_Custom")
                components["drivetrain"] = "DriveType_AWD_Custom"
                trim.set("Fixtures", Table([
                    (1.0, _make_fixture(b"A" * 32, (10.0, 20.0, 30.0), (0.0, 15.0, 0.0), (2.5, 1.0, 0.4), False, b"EFixtureType::EFT_HEADLIGHT")),
                    (2.0, _make_fixture(b"B" * 32, (-10.0, -20.0, 30.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), True, b"EFixtureType::EFT_SPOILER")),
                ]))
                trim.set("Bones", Table([
                    (b"hood", _make_bone_vec(-19.87, 235.0, 62.0)),
                    (b"roof", _make_bone_vec(-19.87, 10.0, 120.0)),
                ]))
                report["body_morphs"] = {"bones_modified": 2, "extreme_morph_count": 1, "modified_bones": ["Trim.hood", "Trim.roof"]}
                report["compatibility"] = {"repairs": [{"category": "packaging_incompatibility", "attempt": 1}]}
                report["provenance"] = {
                    "inherited_count": 2, "generated_count": 18,
                    "structural_inherited_count": 2, "structural_generated_count": 7,
                }
            else:
                trim.set("Bones", Table([
                    (b"hood", _make_bone_vec(-19.87, 194.7, 47.7)),
                    (b"roof", _make_bone_vec(-19.87, 10.0, 120.0)),
                ]))
                report["provenance"] = {
                    "inherited_count": 8, "generated_count": 12,
                    "structural_inherited_count": 8, "structural_generated_count": 1,
                }

            report["components"] = components
            data = dump_lua(root)
            return Generated(data, base.fingerprint, base.trim_uid, base.variant_uid, base.label, report)

        with patch.object(benchmark, "generate", side_effect=fake_generate):
            result = benchmark.run_diversity_benchmark(
                self.catalog, "25030173", seeds=("novel-seed", "stock-seed"), repeat_count=1
            )

        self.assertEqual(result["completed"], 2)
        self.assertEqual(result["novelty"]["novel_mechanical_combinations"], 1)
        self.assertEqual(result["novelty"]["stock_matching_combinations"], 1)
        self.assertEqual(result["novelty"]["novel_combination_rate"], 0.5)

        fx = result["fixtures"]
        self.assertEqual(fx["total_fixtures"], 2)
        self.assertEqual(fx["nonzero_fixture_designs"], 1)
        self.assertEqual(fx["nonzero_fixture_rate"], 0.5)
        self.assertEqual(fx["distinct_fixture_assets"], 2)
        self.assertEqual(fx["distinct_fixture_categories"], 2)
        self.assertEqual(fx["mirrored_fixture_count"], 1)
        self.assertEqual(fx["unmirrored_fixture_count"], 1)
        self.assertEqual(fx["asymmetric_fixture_designs"], 1)
        self.assertEqual(fx["nonzero_rotation_count"], 1)
        self.assertEqual(fx["non_unit_scale_count"], 1)
        self.assertEqual(fx["extreme_scale_count"], 1)

        morphs = result["morphs"]
        self.assertEqual(morphs["designs_with_bones"], 2)
        self.assertEqual(morphs["designs_with_modified_morphs"], 1)
        self.assertEqual(morphs["bones_varied"], 2)
        self.assertEqual(morphs["extreme_morph_count"], 1)
        self.assertEqual(morphs["designs_with_extreme_morphs"], 1)

        self.assertEqual(result["repaired"], 1)
        self.assertEqual(result["repairs"]["repairs_attempted"], 1)
        self.assertEqual(result["repairs"]["repair_frequency"], 0.5)
        self.assertEqual(result["repairs"]["categories"], {"packaging_incompatibility": 1})

        prov = result["property_provenance"]
        self.assertEqual(prov["total_inherited_properties"], 10)
        self.assertEqual(prov["total_generated_properties"], 30)
        self.assertEqual(prov["generated_property_ratio"], 0.75)

    def test_records_offline_failures_without_hiding_them(self):
        real_generate = generate

        def flaky_generate(seed, catalog, *, job_id, build_id, palette_path=None, edge=True, attempt=0):
            if seed == "bad-seed":
                raise ValueError("simulated failure")
            return real_generate(seed, catalog, job_id=job_id, build_id=build_id, palette_path=palette_path, edge=edge)

        with patch.object(benchmark, "generate", side_effect=flaky_generate):
            result = benchmark.run_diversity_benchmark(
                self.catalog, "25030173", seeds=("good-seed", "bad-seed"), repeat_count=0
            )
        self.assertEqual(result["attempted"], 2)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(len(result["failures"]), 1)
        self.assertEqual(result["failures"][0]["error_type"], "ValueError")

    def test_detects_extreme_3d_vector_bones_without_report_metadata(self):
        real_generate = generate

        def vec_generate(seed, catalog, *, job_id, build_id, palette_path=None, edge=True, attempt=0):
            base = real_generate(seed, catalog, job_id=job_id, build_id=build_id, palette_path=palette_path, edge=edge)
            root = parse(base.data)
            trim = root.table("Trim")
            if seed == "extreme-world":
                trim.set("Bones", Table([(b"hood", Table([(1.0, -20.0), (2.0, 260.0), (3.0, 90.0)]))]))
            else:
                trim.set("Bones", Table([(b"hood", Table([(1.0, -20.0), (2.0, 195.0), (3.0, 48.0)]))]))
            return Generated(dump_lua(root), base.fingerprint, base.trim_uid, base.variant_uid, base.label, base.report)

        with patch.object(benchmark, "generate", side_effect=vec_generate):
            result = benchmark.run_diversity_benchmark(
                self.catalog, "25030173", seeds=("normal-a", "normal-b", "extreme-world"), repeat_count=0
            )
        self.assertEqual(result["morphs"]["bones_varied"], 1)
        self.assertGreaterEqual(result["morphs"]["extreme_morph_count"], 1)
        self.assertGreaterEqual(result["morphs"]["designs_with_extreme_morphs"], 1)


class LiveBenchmarkTests(unittest.TestCase):
    def test_extract_stage_timings_from_cumulative_job_markers(self):
        timings = benchmark.extract_stage_timings({
            "construction_seconds": 0.12,
            "native_through_importing_seconds": 4.5,
            "native_through_calculating_seconds": 10.0,
            "native_through_exporting_seconds": 18.25,
            "native_and_validation_seconds": 19.0,
        })
        self.assertEqual(timings["construction_seconds"], 0.12)
        self.assertEqual(timings["import_seconds"], 4.5)
        self.assertEqual(timings["calculation_seconds"], 5.5)
        self.assertEqual(timings["export_seconds"], 8.25)
        self.assertEqual(timings["validation_seconds"], 0.75)

    def test_run_live_benchmark_records_all_outcomes_timings_repeats_and_process_metrics(self):
        seeds = tuple(f"live-{i}" for i in range(10))
        counter = {"n": 0}

        def fake_runner(seed: str, edge: bool) -> dict:
            counter["n"] += 1
            job_id = str(uuid4())
            if seed == "live-7":
                return {
                    "job_id": job_id,
                    "status": "failed",
                    "phase": "exporting",
                    "error": {"code": "export_failure", "message": "timeout"},
                    "timings": {"construction_seconds": 0.1, "import_seconds": 3.0},
                }
            if seed == "live-8":
                return {
                    "job_id": job_id,
                    "status": "skipped",
                    "phase": "skipped",
                    "skip_reason": "unsupported_era_test",
                    "timings": {},
                }
            if seed == "live-9":
                raise RuntimeError("unexpected crash")
            repairs = [{"category": "invalid_gearbox"}] if seed == "live-3" else []
            return {
                "job_id": job_id,
                "status": "complete",
                "phase": "validated",
                "fingerprint": f"fp-{seed}",
                "design": {"repairs": repairs},
                "timings": {
                    "construction_seconds": 0.15,
                    "native_through_importing_seconds": 3.0,
                    "native_through_calculating_seconds": 8.0,
                    "native_through_exporting_seconds": 14.0,
                    "native_and_validation_seconds": 15.0,
                },
                "native_results": {
                    "imported": True,
                    "calculated": True,
                    "peak_power_kw": 125.0,
                    "peak_torque_nm": 240.0,
                    "max_rpm": 6800.0,
                    "weight_kg": 1150.0,
                },
                "zip_validation": {"valid": True},
            }

        sample_idx = {"i": 0}

        def fake_sampler() -> dict:
            sample_idx["i"] += 1
            i = sample_idx["i"]
            return {
                "process_name": "AutomationGame-Win64-Shipping.exe",
                "pids": [4242],
                "working_set_bytes": 1_000_000_000 + i * 10_000_000,
                "peak_working_set_bytes": 1_200_000_000 + i * 10_000_000,
                "cpu_seconds": 10.0 + i * 2.5,
            }

        result = benchmark.run_live_benchmark(
            runner=fake_runner,
            seeds=seeds,
            repeat_count=3,
            build_id="25030173",
            process_sampler=fake_sampler,
        )

        self.assertEqual(result["attempted"], 10)
        self.assertEqual(result["completed"], 7)
        self.assertEqual(result["failed"], 2)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["repaired"], 1)
        self.assertEqual(len(result["records"]), 10)
        self.assertEqual(len(result["failures"]), 2)
        self.assertEqual(len(result["skipped_records"]), 1)
        self.assertEqual(result["repairs"]["categories"], {"invalid_gearbox": 1})

        for stage in ("construction_seconds", "import_seconds", "calculation_seconds", "export_seconds", "validation_seconds", "total_seconds"):
            self.assertIn(stage, result["stage_timings"])
            self.assertIn("median", result["stage_timings"][stage])

        proc = result["automation_process_metrics"]
        self.assertEqual(proc["samples_collected"], 14)  # 1 initial + 10 seeds + 3 repeats
        self.assertGreater(proc["cpu_seconds_delta"], 0)
        self.assertIsNotNone(proc["max_peak_working_set_bytes"])

        self.assertEqual(result["repeat_summary"], {"checked": 3, "passed": 3, "all_passed": True})
        for chk in result["repeat_checks"]:
            self.assertTrue(chk["both_completed"])
            self.assertTrue(chk["independent_job_identity"])
            self.assertTrue(chk["same_canonical_fingerprint"])
            self.assertTrue(chk["native_results_match"])

    def test_run_live_benchmark_fails_repeat_on_native_divergence_and_handles_pid_restart(self):
        calls = {"n": 0}

        def diverging_runner(seed: str, edge: bool) -> dict:
            calls["n"] += 1
            return {
                "job_id": str(uuid4()),
                "status": "complete",
                "phase": "validated",
                "fingerprint": f"fp-{seed}",
                "timings": {"construction_seconds": 0.1},
                "native_results": {
                    "imported": True,
                    "calculated": True,
                    "peak_power_kw": 100.0 if calls["n"] <= 2 else 150.0,
                    "weight_kg": 1000.0,
                },
            }

        # PID 100 runs 10s -> 16s (+6s), then restarts as PID 200 running 2s -> 5s (+3s) => delta 9.0s, 1 restart.
        samples = iter([
            {"pids": [100], "working_set_bytes": 1000, "peak_working_set_bytes": 1200, "cpu_seconds": 10.0},
            {"pids": [100], "working_set_bytes": 1100, "peak_working_set_bytes": 1300, "cpu_seconds": 16.0},
            {"pids": [200], "working_set_bytes": 900, "peak_working_set_bytes": 1000, "cpu_seconds": 2.0},
            {"pids": [200], "working_set_bytes": 950, "peak_working_set_bytes": 1050, "cpu_seconds": 5.0},
        ])

        result = benchmark.run_live_benchmark(
            runner=diverging_runner,
            seeds=("s1", "s2"),
            repeat_count=1,
            build_id="25030173",
            process_sampler=lambda: next(samples),
        )
        self.assertFalse(result["repeat_checks"][0]["native_results_match"])
        self.assertFalse(result["repeat_summary"]["all_passed"])
        self.assertEqual(result["repeat_summary"]["passed"], 0)
        proc = result["automation_process_metrics"]
        self.assertEqual(proc["pid_restarts"], 1)
        self.assertEqual(proc["pids_seen"], [100, 200])
        self.assertEqual(proc["cpu_seconds_delta"], 9.0)

    def test_run_live_benchmark_validates_arguments(self):
        with self.assertRaises(ValueError):
            benchmark.run_live_benchmark()
        with self.assertRaises(ValueError):
            benchmark.run_live_benchmark(runner=lambda s, e: {}, service=object())
        with self.assertRaises(ValueError):
            benchmark.run_live_benchmark(runner=lambda s, e: {}, seeds=("dup", "dup"))


if __name__ == "__main__":
    unittest.main()
