import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import UUID

from automation_seed.benchmark import benchmark_seeds, run_diversity_benchmark
from automation_seed.catalog import load_catalog
from automation_seed.dotcar import parse
from automation_seed.generation_profiles import PLAYABLE_PROFILE
from automation_seed.generator import GenerationContext, GenerationHooks, generate
from automation_seed.jobs import JobService
from automation_seed.native import NativeError, NativeInterrupted, NativeVehicleIncomplete
from automation_seed.rng import Stream, root_seed
from test_catalog import make_database


_JOB = UUID("3c30774d-31e2-4994-b4b4-0c61a079dd87")


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.catalog = load_catalog(make_database(Path(scratch.name) / "stock.db"))

    def test_seed_uses_exact_utf8_and_distinguishes_normalisation(self):
        for seed in benchmark_seeds(10):
            self.assertEqual(root_seed(seed), hashlib.sha256(seed.encode("utf-8")).digest())
        self.assertNotEqual(root_seed("é"), root_seed("e\u0301"))
        self.assertNotEqual(root_seed("banana"), root_seed("banana "))

    def test_generate_uses_fresh_consistent_ids(self):
        result = generate("雪", self.catalog, job_id=_JOB, build_id="test")
        root = parse(result.data)
        trim = root.table("Trim")
        self.assertEqual(trim.get("UID"), result.trim_uid.encode())
        self.assertEqual(trim.get("MUID"), root.table("Model").get("UID"))
        self.assertEqual(trim.get("VUID"), result.variant_uid.encode())
        self.assertEqual(root.table("Variant").get("FUID"), root.table("Family").get("UID"))
        self.assertEqual(result.report["seed_sha256"], root_seed("雪").hex())
        self.assertEqual(result.report["catalog_fingerprint"], self.catalog.fingerprint)
        self.assertNotIn("雪".encode(), result.data)

    def test_benchmark_covers_seed_corpus_and_three_independent_repeats(self):
        result = run_diversity_benchmark(self.catalog, "test", count=10)
        self.assertEqual(result["attempted"], 10)
        self.assertEqual(result["completed"], 10)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["distinct_design_fingerprints"], 10)
        self.assertEqual(len(result["repeat_checks"]), 3)
        for repeat in result["repeat_checks"]:
            for field in (
                "independent_job_identity", "same_canonical_fingerprint",
                "same_canonical_payload", "same_job_byte_roundtrip",
            ):
                self.assertTrue(repeat[field], field)

    def test_generation_hooks_preserve_determinism_and_order(self):
        baseline = generate("hook-seed", self.catalog, job_id=_JOB, build_id="test")
        empty_hooks = generate("hook-seed", self.catalog, job_id=_JOB, build_id="test", hooks=GenerationHooks())
        self.assertEqual(baseline.fingerprint, empty_hooks.fingerprint)
        self.assertEqual(baseline.data, empty_hooks.data)

        order: list[str] = []

        def mech(ctx: GenerationContext) -> dict:
            order.append("mech")
            ctx.design.table("Model").set("Chassis", b"Chassis_SpaceFrame_Name")
            ctx.design.table("Trim").set("DriveType", b"DriveType_AWD_Name")
            ctx.design.table("Variant").set("AspirationType", b"Aspiration_Turbo_Name")
            return {
                "roll": Stream(ctx.root, "test-mech", ctx.attempt).integer(1, 100),
                "engine_swapped": True,
            }

        def morphs(ctx: GenerationContext) -> dict:
            order.append("morphs")
            return {"bone_delta": Stream(ctx.root, "test-morphs", ctx.attempt).integer(-50, 50)}

        def fixtures(ctx: GenerationContext) -> dict:
            order.append("fixtures")
            return {"saw_morphs": "morphs" in ctx.metadata, "count": 2}

        def repair(ctx: GenerationContext) -> dict:
            order.append("repair")
            return {
                "valid": True,
                "repairs": [{"category": "packaging_incompatibility", "attempt": 1, "field": "Bore"}],
            }

        hooks = GenerationHooks(
            compose_mechanics=mech,
            apply_morphs=morphs,
            generate_fixtures=fixtures,
            check_and_repair=repair,
        )
        first = generate("hook-seed", self.catalog, job_id=_JOB, build_id="test", hooks=hooks)
        second = generate(
            "hook-seed", self.catalog, job_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
            build_id="test", hooks=hooks,
        )
        self.assertEqual(order[:4], ["mech", "morphs", "fixtures", "repair"])
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertNotEqual(first.fingerprint, baseline.fingerprint)
        self.assertEqual(first.report["components"]["chassis"], "Chassis_SpaceFrame_Name")
        self.assertEqual(first.report["components"]["drivetrain"], "DriveType_AWD_Name")
        self.assertEqual(first.report["components"]["aspiration"], "Aspiration_Turbo_Name")
        self.assertTrue(first.report["sources"]["engine_swapped"])
        self.assertIn("morphs", first.report)
        self.assertEqual(len(first.report["repairs"]), 1)
        self.assertTrue(first.report["fixtures"]["saw_morphs"])
        self.assertEqual(len(first.repairs), 1)
        self.assertEqual(first.repairs[0]["category"], "packaging_incompatibility")
        self.assertEqual(first.report["independent_edits"], baseline.report["independent_edits"])

    def test_joint_fit_diagnostics_do_not_change_unchanged_candidate_fingerprint(self):
        base = {"interior": {"joint_fit": "adjusted", "placements": []}}
        with_evidence = {"interior": {**base["interior"], "joint_fit_evidence": {
            "support_coverage_fraction": .93, "headroom_cm": 32.4,
        }}}
        plain = generate("fit-evidence", self.catalog, job_id=_JOB, build_id="test",
                         hooks=GenerationHooks(generate_fixtures=lambda _ctx: base))
        audited = generate("fit-evidence", self.catalog, job_id=_JOB, build_id="test",
                           hooks=GenerationHooks(generate_fixtures=lambda _ctx: with_evidence))
        self.assertEqual(plain.data, audited.data)
        self.assertEqual(plain.fingerprint, audited.fingerprint)
        self.assertIn("joint_fit_evidence", audited.report["fixtures"]["interior"])

    def test_versioned_brand_identity_is_reported_and_stays_stable_across_retries(self):
        def observe_brand(ctx):
            identity = ctx.metadata["brand_identity"]
            return {"brand_id": identity["brand_id"], "mark_hash": identity["mark_hash"]}

        hooks = GenerationHooks(generate_fixtures=observe_brand)
        options = {"brand_dna_revision": "brand-dna-v1"}
        first = generate("opaque Seed text", self.catalog, job_id=_JOB, build_id="test",
                         attempt=0, hooks=hooks, generation_options=options)
        retry = generate("opaque Seed text", self.catalog, job_id=_JOB, build_id="test",
                         attempt=1, hooks=hooks, generation_options=options)

        first_identity = first.report["brand_identity"]
        retry_identity = retry.report["brand_identity"]
        self.assertEqual(first_identity["display_name"], retry_identity["display_name"])
        self.assertEqual(first_identity["brand_id"], retry_identity["brand_id"])
        self.assertEqual(first_identity["mark_hash"], retry_identity["mark_hash"])
        self.assertEqual(first_identity["model_name"], retry_identity["model_name"])
        self.assertEqual(first.report["fixtures"]["brand_id"], first_identity["brand_id"])
        self.assertEqual(first.report["generation_options"]["brand_dna_revision"], "brand-dna-v1")

    def test_brand_dna_v2_is_explicit_and_does_not_relabel_legacy_v1(self):
        hooks = GenerationHooks(generate_fixtures=lambda ctx: {
            "observed_brand_revision": ctx.metadata["brand_identity"].get("brand_dna_revision", "legacy-v1"),
        })
        legacy = generate("brand-version-seed", self.catalog, job_id=_JOB, build_id="test",
                          hooks=hooks, generation_options={"brand_dna_revision": "brand-dna-v1"})
        revised = generate("brand-version-seed", self.catalog, job_id=_JOB, build_id="test",
                           hooks=hooks, generation_options={"brand_dna_revision": "brand-dna-v2"})
        self.assertNotIn("brand_dna_revision", legacy.report["brand_identity"])
        self.assertEqual(legacy.report["fixtures"]["observed_brand_revision"], "legacy-v1")
        self.assertEqual(revised.report["brand_identity"]["brand_dna_revision"], "brand-dna-v2")
        self.assertIn("palette_family", revised.report["brand_identity"]["implemented_biases"])
        self.assertEqual(revised.report["fixtures"]["observed_brand_revision"], "brand-dna-v2")

    def test_seed_brand_dna_v3_is_seeded_and_does_not_interpret_description_words(self):
        options = {"brand_dna_revision": "brand-dna-v3"}
        first = generate("fusca de 1000 cavalos", self.catalog, job_id=_JOB, build_id="test",
                         generation_options=options)
        repeated = generate("fusca de 1000 cavalos", self.catalog, job_id=_JOB, build_id="test",
                            generation_options=options)
        other_seed = generate("different entropy", self.catalog, job_id=_JOB, build_id="test",
                              generation_options=options)
        other_repeat = generate("different entropy", self.catalog, job_id=_JOB, build_id="test",
                                generation_options=options)

        identity = first.report["brand_identity"]
        self.assertEqual(identity["brand_dna_revision"], "brand-dna-v3")
        self.assertEqual(identity["display_name"], repeated.report["brand_identity"]["display_name"])
        self.assertEqual(identity["wordmark_tokens"], repeated.report["brand_identity"]["wordmark_tokens"])
        self.assertEqual(other_seed.report["seed_sha256"], other_repeat.report["seed_sha256"])
        self.assertEqual(other_seed.report["brand_identity"], other_repeat.report["brand_identity"])
        self.assertNotIn("inspired_intent", first.report)


class JobServiceTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.db_path = make_database(self.root / "Competitors.db")
        self.catalog = load_catalog(self.db_path)

    def _wait(self, service: JobService, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = service.status(job_id)
            if status["status"] not in {"queued", "running", "cancelling"}:
                return status
            time.sleep(0.02)
        self.fail(f"Job {job_id} did not settle: {service.status(job_id)}")

    def test_blind_report_and_repair_summary_hide_design_details(self):
        hooks = GenerationHooks(
            check_and_repair=lambda ctx: {
                "repairs": [{"category": "invalid_gearbox", "detail": "secret-ratio-fix"}],
            }
        )
        service = JobService(self.root / "ws", hooks=hooks)
        self.addCleanup(service.pool.shutdown, wait=True)
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch("automation_seed.jobs.discover", return_value={"automation": None, "beamng": None}):
            started = service.start("my-secret-seed")
            settled = self._wait(service, started["job_id"])
            self.assertEqual(settled["status"], "complete")
            self.assertEqual(settled["stage_summary"]["offline_generation"], "complete")
            self.assertEqual(settled["stage_summary"]["native_export"], "not_requested")
            self.assertEqual(settled["runtime_validation_status"], "not_requested")
            self.assertEqual(settled["repair_summary"], {
                "count": 1, "repaired": True, "categories": ["invalid_gearbox"],
            })
            blind = service.report(started["job_id"], reveal=False)
            self.assertNotIn("design", blind)
            self.assertNotIn("seed", blind)
            self.assertNotIn("repairs", blind)
            self.assertNotIn("secret-ratio-fix", str(blind))
            self.assertEqual(blind["zip_filename"], "my-secret-seed.zip")
            self.assertTrue(blind["blind_mode"]["design_hidden"])
            self.assertFalse(blind["blind_mode"]["native_foreground_exposure"])

            revealed = service.report(started["job_id"], reveal=True)
            self.assertIn("design", revealed)
            self.assertEqual(len(revealed["repairs"]), 1)
            self.assertFalse(revealed["blind_mode"]["design_hidden"])

    def test_brand_identity_is_hidden_until_reveal_and_pinned_in_as1_replay(self):
        from automation_seed.replay import decode

        service = JobService(self.root / "brand-replay")
        self.addCleanup(service.pool.shutdown, wait=True)
        options = {"brand_dna_revision": "brand-dna-v1"}
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch("automation_seed.jobs.discover", return_value={"automation": None, "beamng": None}), \
             patch("automation_seed.jobs.hooks_for_profile", return_value=None):
            started = service.start("fusca de 1000 cavalos", generation_profile="playable-v2",
                                    generation_options=options)
            done = self._wait(service, started["job_id"])
            self.assertEqual(done["status"], "complete")
            hidden = service.report(done["job_id"], reveal=False)
            self.assertNotIn("design", hidden)
            self.assertNotIn("brand_identity", str(hidden))
            revealed = service.report(done["job_id"], reveal=True)
            self.assertIn("brand_identity", revealed["design"])
            self.assertNotIn("inspired", revealed["design"])

            saved = decode(service.replay_code(done["job_id"]))
            self.assertEqual(saved["options"], options)
            replayed = service.reproduce(done["job_id"])
            replayed_done = self._wait(service, replayed["job_id"])
            self.assertEqual(replayed_done["fingerprint"], done["fingerprint"])
            self.assertEqual(replayed_done["generation_options"], options)

    def test_replay_mismatch_and_native_rejection_never_substitute_an_attempt(self):
        from automation_seed.replay import decode
        service = JobService(self.root / "replay")
        self.addCleanup(service.pool.shutdown, wait=True)
        with (patch.object(service, "_source", return_value=("25030173", self.catalog)),
              patch("automation_seed.jobs.hooks_for_profile", return_value=None),
              patch.object(service, "_native_run", side_effect=NativeVehicleIncomplete("completion gate")) as run):
            opts = {"assembly":"touring-2", "gearing":"optimized"}
            args = dict(generation_profile="playable-v3", candidate_index=1, generation_options=opts)
            original = service.start("", **args)
            self.assertEqual(self._wait(service, original["job_id"])["status"], "complete")
            saved = decode(service.replay_code(original["job_id"]))
            self.assertEqual(saved["gearing"], "optimized-v2")
            self.assertEqual(saved["seed"], "")
            mismatch = service.start("", **args, replay=dict(saved, catalog="other"), export=True)
            bad = self._wait(service, mismatch["job_id"])
            self.assertEqual(bad["error"]["code"], "replay_mismatch")
            run.assert_not_called()
            replay = service.start("", **{**args, "generation_options": saved["options"]},
                                   replay=saved, export=True)
            result = self._wait(service, replay["job_id"])
            self.assertEqual(result["phase"], "replay_rejected")
            self.assertEqual(result["candidate_index"], 1)
            self.assertEqual(result["fingerprint"], saved["candidate"])
            run.assert_called_once()

    def test_historical_sparse_replay_options_are_not_expanded_with_new_defaults(self):
        from automation_seed.replay import record

        service = JobService(self.root / "sparse-replay")
        self.addCleanup(service.pool.shutdown, wait=True)
        seed = "historical sparse options"
        # This historical Touring 2 job predates the cabin-fit default and
        # used optimized-v1; exact reproduction must not adopt either newer default.
        options = {"assembly": "touring-2", "gearing": "optimized"}
        generated = generate(seed, self.catalog, job_id=_JOB, build_id="25030173", attempt=1,
                             generation_options=options)
        saved = record({
            "seed": seed, "generation_profile": "playable-v2", "generation_options": options,
            "edge_biased": True, "candidate_index": 1, "gearing_version": "optimized-v1",
            "design": generated.report, "fingerprint": generated.fingerprint,
        })
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch("automation_seed.jobs.hooks_for_profile", return_value=None):
            started = service.start(seed, generation_profile="playable-v2", candidate_index=1,
                                    generation_options=options, gearing_version="optimized-v1", replay=saved)
            result = self._wait(service, started["job_id"])
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["fingerprint"], generated.fingerprint)
            manifest = service._read(started["job_id"])[1]
            self.assertEqual(manifest["generation_options"], options)
            self.assertEqual(manifest["gearing_version"], "optimized-v1")
            reproduced = self._wait(service, service.reproduce(started["job_id"])["job_id"])
            self.assertEqual(reproduced["status"], "complete", reproduced)
            self.assertEqual(reproduced["fingerprint"], generated.fingerprint)
            self.assertEqual(reproduced["generation_options"], options)
            self.assertEqual(service._read(reproduced["job_id"])[1]["gearing_version"], "optimized-v1")

    def test_inspired_v3_as1_replay_uses_pinned_options_and_candidate(self):
        from automation_seed.replay import record

        service = JobService(self.root / "inspired-v3-replay")
        self.addCleanup(service.pool.shutdown, wait=True)
        options = {
            "style_family": "auto", "steering_side": "random", "accessory_density": "normal",
            "interior_enabled": True, "morphs_enabled": True, "max_attempts": 4,
            "assembly": "touring-2", "gearing": "optimized", "input_mode": "inspired-v3",
        }
        seed = "fusca de 1000 cavalos"
        generated = generate(seed, self.catalog, job_id=_JOB, build_id="25030173",
                             generation_options=options)
        saved = record({
            "seed": seed, "generation_profile": "playable-v3", "generation_options": options,
            "edge_biased": True, "candidate_index": 0, "gearing_version": "optimized-v2",
            "design": generated.report, "fingerprint": generated.fingerprint,
        })
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch("automation_seed.jobs.hooks_for_profile", return_value=None):
            started = service.start(seed, generation_profile="playable-v3", candidate_index=0,
                                    generation_options=options, gearing_version="optimized-v2", replay=saved)
            result = self._wait(service, started["job_id"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["fingerprint"], generated.fingerprint)

    def test_runtime_validation_requires_a_native_export(self):
        service = JobService(self.root / "runtime-guard")
        self.addCleanup(service.pool.shutdown, wait=True)
        with self.assertRaises(Exception) as caught:
            service.start("runtime-seed", runtime_validation=True)
        self.assertEqual(getattr(caught.exception, "code", None), "runtime_requires_export")

    def test_playable_regeneration_advances_on_completion_failure_and_reuses_candidate_after_ui_pause(self):
        service = JobService(self.root / "playable")
        self.addCleanup(service.pool.shutdown, wait=True)
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch("automation_seed.jobs.discover", return_value={"automation": None, "beamng": None}), \
             patch("automation_seed.jobs.hooks_for_profile", return_value=None), \
             patch.object(service, "_native_run", side_effect=[
                 NativeVehicleIncomplete("completion gate"), NativeError("OCR timeout"), NativeError("OCR timeout")
             ]):
            job = service.start("retry-input", export=True, generation_profile=PLAYABLE_PROFILE)
            job_id = job["job_id"]
            paused = self._wait(service, job_id)
            # The manifest becomes paused just before the worker releases its
            # lock; wait for that transaction before exercising resume.
            service.process_jobs[job_id].result(timeout=5)
            self.assertEqual((paused["status"], paused["candidate_index"]), ("paused", 1))
            report = service.report(job_id, reveal=True)
            self.assertEqual([item["index"] for item in report["rejected_candidates"]], [0])
            rejected = service.jobs / job_id / "attempts/0"
            self.assertTrue((rejected / "vehicle.car").exists())
            self.assertTrue((rejected / "rejected.json").exists())
            service.resume(job_id)
            resumed = self._wait(service, job_id)
            self.assertEqual(resumed["fingerprint"], paused["fingerprint"])
            self.assertEqual(resumed["candidate_index"], 1)
            clone = self._wait(service, service.reproduce(job_id)["job_id"])
            self.assertEqual(clone["fingerprint"], paused["fingerprint"])
            self.assertNotEqual(clone["vehicle_file"], paused["vehicle_file"])

    def test_export_job_runs_isolated_runtime_validation_and_records_telemetry(self):
        service = JobService(self.root / "runtime-job")
        self.addCleanup(service.pool.shutdown, wait=True)
        directory = service.jobs / str(_JOB)
        directory.mkdir()
        (directory / "vehicle.zip").write_bytes(b"synthetic validated archive")
        job = {
            "job_id": str(_JOB),
            "label": "myst123456789abc",
            "trim_uid": "trim",
            "variant_uid": "engine",
            "export_requested": True,
            "runtime_validation_requested": True,
            "status": "running",
            "phase": "validating",
            "timings": {},
            "stages": {"native_export": True},
        }

        class StaticReport:
            valid = True
            sha256 = "a" * 64
            errors = ()
            warnings = ()
            members = 3

            def to_dict(self):
                return {"valid": True, "sha256": self.sha256}

        class RuntimeReport:
            def to_dict(self):
                return {
                    "runtime_status": "passed",
                    "runtime_validated": True,
                    "failure_reasons": [],
                    "warnings": [],
                    "checks": {"spawn": True, "engine_startup": True, "self_propelled_movement": True},
                    "telemetry": {"max_displacement_m": 12.5, "peak_speed_any_phase_mps": 7402.0},
                    "isolated_userpath": "runtime-attempt",
                    "duration_seconds": 28.4,
                    "process_exit_code": 0,
                    "process_responsive": True,
                    "static_report": {"sha256": "a" * 64},
                }

        service._write(directory, job)
        with patch("automation_seed.jobs.validate_beamng_export", return_value=StaticReport()), \
             patch("automation_seed.jobs.validate_beamng_runtime", return_value=RuntimeReport()) as run_runtime, \
             patch("automation_seed.jobs.native.evidence", return_value={}), \
             patch("automation_seed.jobs.native.beam_mods", return_value=self.root / "mods"):
            service._native_run(directory, job, lambda: False)

        settled = service._read(str(_JOB))[1]
        self.assertEqual(settled["status"], "complete")
        self.assertEqual(settled["phase"], "runtime_validated")
        self.assertTrue(settled["stages"]["static_validation"])
        self.assertTrue(settled["stages"]["runtime_validation"])
        self.assertEqual(settled["runtime_validation"]["telemetry"]["peak_speed_any_phase_mps"], 7402.0)
        self.assertEqual(settled["runtime_validation"]["checks"]["spawn"], True)
        self.assertEqual(settled["runtime_validation"]["attempt"], 1)
        self.assertEqual(run_runtime.call_args.kwargs["expected_model"], "myst123456789abc_car")
        self.assertIn("beamng-runtime\\attempt-1", str(run_runtime.call_args.kwargs["config"].userpath))

    def test_runtime_failure_keeps_export_artifact_and_structured_failure_reasons(self):
        service = JobService(self.root / "runtime-failure")
        self.addCleanup(service.pool.shutdown, wait=True)
        directory = service.jobs / str(_JOB)
        directory.mkdir()
        (directory / "vehicle.zip").write_bytes(b"synthetic validated archive")
        job = {
            "job_id": str(_JOB), "label": "myst123456789abc", "trim_uid": "trim",
            "variant_uid": "engine", "export_requested": True,
            "runtime_validation_requested": True, "status": "running", "phase": "validating",
            "timings": {}, "stages": {"native_export": True},
        }

        class StaticReport:
            valid = True
            sha256 = "b" * 64
            errors = ()
            warnings = ()

            def to_dict(self):
                return {"valid": True, "sha256": self.sha256}

        class RuntimeReport:
            def to_dict(self):
                return {
                    "runtime_status": "failed", "runtime_validated": False,
                    "failure_reasons": ["engine did not start"], "warnings": [],
                    "checks": {"spawn": True, "engine_startup": False},
                    "telemetry": {"engine_running": False}, "isolated_userpath": "runtime-attempt",
                    "duration_seconds": 8.0, "process_exit_code": 0, "process_responsive": True,
                    "static_report": {"sha256": "b" * 64},
                }

        service._write(directory, job)
        with patch("automation_seed.jobs.validate_beamng_export", return_value=StaticReport()), \
             patch("automation_seed.jobs.validate_beamng_runtime", return_value=RuntimeReport()), \
             patch("automation_seed.jobs.native.evidence", return_value={}), \
             patch("automation_seed.jobs.native.beam_mods", return_value=self.root / "mods"):
            service._native_run(directory, job, lambda: False)

        settled = service._read(str(_JOB))[1]
        self.assertEqual(settled["status"], "failed")
        self.assertEqual(settled["phase"], "runtime_failed")
        self.assertTrue((directory / "vehicle.zip").is_file())
        self.assertEqual(settled["runtime_validation"]["failure_reasons"], ["engine did not start"])

    def test_auto_launch_waits_for_ready_and_supports_cancellation(self):
        service = JobService(self.root / "ws", launch_timeout=1.0, poll_interval=0.01)
        self.addCleanup(service.pool.shutdown, wait=True)
        fake_env = {
            "automation": {"build_id": "25030173", "executable": str(self.root / "Automation.exe")},
            "beamng": None,
        }
        launched = []
        status_calls = {"n": 0}

        def fake_game_status():
            status_calls["n"] += 1
            if status_calls["n"] >= 3:
                return {"running": True, "profile_verified": True, "beamng_installed": False}
            return {"running": False, "profile_verified": False, "beamng_installed": False}

        def fake_launch(profile, exe):
            launched.append((profile, exe))
            return 4242

        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch.object(service, "game_status", side_effect=fake_game_status), \
             patch("automation_seed.jobs.discover", return_value=fake_env), \
             patch("automation_seed.jobs.native.launch", side_effect=fake_launch), \
             patch("automation_seed.jobs.native.evidence", return_value={}), \
             patch("automation_seed.jobs.native.beam_mods", return_value=self.root / "mods"), \
             patch("automation_seed.jobs.begin_export_guard") as mock_guard, \
             patch("automation_seed.jobs.native.drive_native", side_effect=NativeInterrupted("stop-after-launch")):
            (self.root / "mods").mkdir()
            (service.profile / "Saved/UserData/CarSaveImport").mkdir(parents=True)
            mock_guard.return_value.finish.return_value = {"manifest": {}}
            started = service.start("launch-seed", export=True, auto_launch=True)
            settled = self._wait(service, started["job_id"])
            self.assertEqual(len(launched), 1)
            self.assertIn("automation_launch_seconds", settled["timings"])
            blind = service.report(started["job_id"], reveal=False)
            self.assertTrue(blind["blind_mode"]["native_foreground_exposure"])

    def test_auto_launch_timeout_pauses_cleanly_for_resume(self):
        service = JobService(self.root / "ws", launch_timeout=0.05, poll_interval=0.01)
        self.addCleanup(service.pool.shutdown, wait=True)
        fake_env = {
            "automation": {"build_id": "25030173", "executable": str(self.root / "Automation.exe")},
            "beamng": None,
        }
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch.object(service, "game_status", return_value={"running": False, "profile_verified": False, "beamng_installed": False}), \
             patch("automation_seed.jobs.discover", return_value=fake_env), \
             patch("automation_seed.jobs.native.launch", return_value=1111), \
             patch("automation_seed.jobs.native.evidence", return_value={}), \
             patch("automation_seed.jobs.native.beam_mods", return_value=self.root / "mods"):
            started = service.start("timeout-seed", export=True, auto_launch=True)
            settled = self._wait(service, started["job_id"])
            self.assertEqual(settled["status"], "paused")
            self.assertEqual(settled["error"]["code"], "launch_timeout")
            self.assertEqual(settled["stage_summary"]["offline_generation"], "complete")
            self.assertEqual(settled["stage_summary"]["native_import"], "paused")
            self.assertTrue(Path(settled["vehicle_file"]).is_file())

    def test_auto_launch_cancellation_and_game_closed_default(self):
        service = JobService(self.root / "ws2", launch_timeout=2.0, poll_interval=0.01)
        self.addCleanup(service.pool.shutdown, wait=True)
        fake_env = {
            "automation": {"build_id": "25030173", "executable": str(self.root / "Automation.exe")},
            "beamng": None,
        }
        with patch.object(service, "_source", return_value=("25030173", self.catalog)), \
             patch.object(service, "game_status", return_value={"running": False, "profile_verified": False, "beamng_installed": False}), \
             patch("automation_seed.jobs.discover", return_value=fake_env), \
             patch("automation_seed.jobs.native.launch", return_value=2222), \
             patch("automation_seed.jobs.native.evidence", return_value={}), \
             patch("automation_seed.jobs.native.beam_mods", return_value=self.root / "mods"):
            # Default auto_launch=False pauses on game_closed.
            closed = service.start("closed-seed", export=True)
            paused = self._wait(service, closed["job_id"])
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["error"]["code"], "game_closed")

            # Explicit cancellation while waiting for auto_launch settles cleanly.
            started = service.start("cancel-launch-seed", export=True, auto_launch=True)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if service.status(started["job_id"]).get("phase") == "launching_automation":
                    break
                time.sleep(0.01)
            service.cancel(started["job_id"])
            cancelled = self._wait(service, started["job_id"])
            self.assertEqual(cancelled["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
