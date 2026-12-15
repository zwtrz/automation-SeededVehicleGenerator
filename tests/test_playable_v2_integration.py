"""End-to-end offline integration tests for Playable V2 wiring."""

from __future__ import annotations

from pathlib import Path
import tempfile
from time import sleep
import unittest
from uuid import UUID
import zipfile

from automation_seed.catalog import load_catalog
from automation_seed.dotcar import parse
from automation_seed.environment import discover
from automation_seed.generation_profiles import (
    BASELINE_PROFILE,
    GENERATION_PROFILES,
    PLAYABLE_PROFILE,
    PLAYABLE_V2_PROFILE,
    PLAYABLE_V3_PROFILE,
    hooks_for_profile,
)
from automation_seed.generator import generate
from automation_seed.gui import _accepts_generation_options
from automation_seed.jobs import JobError, JobService, normalize_generation_options
from automation_seed.paint import PROTECTED_SLOTS

_MORPH_PATH = (Path(__file__).resolve().parents[1] / ".local" / "catalog" / "playable-morph.json")
_PALETTE_PATH = (Path(__file__).resolve().parents[1] / ".local" / "catalog" / "control.car")


def _load_real_stock_catalog():
    auto = (discover().get("automation") or {}).get("path")
    if not auto:
        return None
    db_path = Path(auto) / "UE427/AutomationGame/Content/GameData/Camso/tycoon/Competitors.db"
    if not db_path.is_file():
        return None
    return load_catalog(db_path)


def _wait_job(service: JobService, job_id: str, timeout: float = 20.0) -> dict:
    for _ in range(int(timeout / 0.05)):
        st = service.status(job_id)
        if st["status"] not in {"queued", "running", "cancelling"}:
            return st
        sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


class PlayableV2WiringUnitTests(unittest.TestCase):
    def test_profile_registered_and_gui_detects_generation_options(self) -> None:
        self.assertIn(PLAYABLE_V2_PROFILE, GENERATION_PROFILES)
        self.assertIn(PLAYABLE_PROFILE, GENERATION_PROFILES)
        self.assertTrue(_accepts_generation_options(JobService.start))

        v1_hooks = hooks_for_profile(PLAYABLE_PROFILE)
        v2_hooks = hooks_for_profile(PLAYABLE_V2_PROFILE)
        self.assertIsNotNone(v1_hooks)
        self.assertIsNotNone(v2_hooks)
        self.assertFalse(v1_hooks.replace_legacy_paint)
        self.assertTrue(v2_hooks.replace_legacy_paint)

    def test_normalize_generation_options_validation(self) -> None:
        self.assertEqual(normalize_generation_options(None), {})
        norm = normalize_generation_options({
            "style_family": "CURSED",
            "accessory_density": "Loaded",
            "interior_enabled": False,
            "steering_side": "RHD",
            "morphs_enabled": True,
            "animate_steering_wheel": False,
            "max_attempts": 6,
        })
        self.assertEqual(norm, {
            "style_family": "cursed",
            "accessory_density": "loaded",
            "interior_enabled": False,
            "steering_side": "rhd",
            "morphs_enabled": True,
            "animate_steering_wheel": False,
            "max_attempts": 6,
        })

        self.assertEqual(
            normalize_generation_options({"assembly": "touring-2", "body_shape_revision": "native-shape-v1"}),
            {"assembly": "touring-2", "body_shape_revision": "native-shape-v1"},
        )
        self.assertEqual(
            normalize_generation_options({"assembly": "touring-2", "body_shape_revision": "native-shape-v2"}),
            {"assembly": "touring-2", "body_shape_revision": "native-shape-v2"},
        )
        self.assertEqual(
            normalize_generation_options({"assembly": "touring-2", "exterior_cosmetics_revision": "body-relative-v1"}),
            {"assembly": "touring-2", "exterior_cosmetics_revision": "body-relative-v1"},
        )
        self.assertEqual(
            normalize_generation_options({"input_mode": "inspired-v3", "brand_dna_revision": "brand-dna-v3"}),
            {"input_mode": "inspired-v3", "brand_dna_revision": "brand-dna-v3"},
        )
        self.assertEqual(
            normalize_generation_options({"input_mode": "inspired-v4", "brand_dna_revision": "brand-dna-v3"}),
            {"input_mode": "inspired-v4", "brand_dna_revision": "brand-dna-v3"},
        )
        self.assertEqual(
            normalize_generation_options({"cabin_fit_revision": "seat-scale-v1"}),
            {"cabin_fit_revision": "seat-scale-v1"},
        )
        self.assertEqual(
            normalize_generation_options({"input_mode": "inspired-v3", "manufacturer": "  Nuvòra  "}),
            {"input_mode": "inspired-v3", "manufacturer": "Nuvòra", "brand_dna_revision": "brand-dna-v3"},
        )
        self.assertEqual(
            normalize_generation_options({"brand_dna_revision": "brand-dna-v2"}),
            {"brand_dna_revision": "brand-dna-v2"},
        )
        self.assertEqual(
            normalize_generation_options({"brand_dna_revision": "brand-dna-v1"}),
            {"brand_dna_revision": "brand-dna-v1"},
        )
        with self.assertRaises(JobError):
            normalize_generation_options({"body_shape_revision": "unknown"})
        with self.assertRaises(JobError):
            normalize_generation_options({"cabin_fit_revision": "unknown"})

        with self.assertRaises(JobError) as ctx:
            normalize_generation_options({"unknown_key": 1})
        self.assertEqual(ctx.exception.code, "invalid_generation_options")

        with self.assertRaises(JobError):
            normalize_generation_options({"style_family": "not_a_family"})

        with self.assertRaises(JobError):
            normalize_generation_options({"max_attempts": 99})

        with self.assertRaises(JobError):
            normalize_generation_options({"interior_enabled": "yes"})
        with self.assertRaises(JobError):
            normalize_generation_options({"manufacturer": "No Seed Override"})
        with self.assertRaises(JobError):
            normalize_generation_options({"input_mode": "inspired-v3", "manufacturer": "Invalid\nName"})
        with self.assertRaises(JobError):
            normalize_generation_options({"brand_dna_revision": "unknown"})

    def test_v2_camera_audit_and_selective_patch_on_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "vehicle.zip"
            main_jbeam = (
                '{\n'
                '  "flexbodies": [\n'
                '    ["abc12_body0", ["CarBody"], [], {"pos":{"x":0, "y":0.0, "z":1.05}}]\n'
                '  ],\n'
                '  "camerasInternal": [\n'
                '    ["type", "x", "y", "z", "fov", "id1:", "id2:", "id3:", "id4:", "id5:", "id6:"],\n'
                '    ["dash", "$=0.35 + ($dashCamX or 0)", "$=0.10 + ($dashCamY or 0)", "$=1.90 + ($dashCamZ or 0)", 60, "a1","a2","a3","a4","a5","a6"]\n'
                '  ]\n'
                '}\n'
            )
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("vehicles/test_car/abc12/abc12_main.jbeam", main_jbeam)

            # RHD target at x=-34 cm -> BeamNG x=-0.34 m (deviated from +0.35 m -> should patch!)
            job = {
                "design": {
                    "fixtures": {
                        "driver_camera": {
                            "steering_side": "rhd",
                            "position_cm": [-34.0, -10.0, 86.0],
                            "fov": 62.0,
                        }
                    }
                }
            }
            audit = JobService._audit_and_patch_v2_export(zip_path, job)
            self.assertTrue(audit["patched"])
            self.assertEqual(audit["status"], "patched_driver_camera")
            self.assertAlmostEqual(audit["dash_cam_m"][0], -0.34, places=3)
            self.assertAlmostEqual(audit["dash_fov"], 62.0, places=1)

            # Second pass sees accurate camera -> no-op!
            audit2 = JobService._audit_and_patch_v2_export(zip_path, job)
            self.assertFalse(audit2["patched"])
            self.assertEqual(audit2["status"], "native_camera_accurate")

    def test_atomic_and_read_retry_transient_windows_permission_error(self) -> None:
        from unittest import mock
        from automation_seed import jobs as jobs_mod

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "test.json"
            real_replace = jobs_mod.os.replace
            replace_calls = {"n": 0}

            def flaky_replace(src, dst):
                replace_calls["n"] += 1
                if replace_calls["n"] <= 2:
                    raise PermissionError(13, "Access is denied")
                return real_replace(src, dst)

            with mock.patch.object(jobs_mod.os, "replace", side_effect=flaky_replace):
                jobs_mod._atomic(target, b'{"ok":true}')
            self.assertEqual(replace_calls["n"], 3)
            self.assertEqual(target.read_bytes(), b'{"ok":true}')

            service = JobService(workspace=Path(tmp))
            try:
                job_id = "44444444-4444-4444-8444-444444444444"
                job_dir = service.jobs / job_id
                job_dir.mkdir(parents=True, exist_ok=True)
                (job_dir / "job.json").write_text('{"job_id":"44444444-4444-4444-8444-444444444444"}', encoding="utf-8")

                real_read_text = Path.read_text
                read_calls = {"n": 0}

                def flaky_read_text(self_path, *args, **kwargs):
                    if self_path.name == "job.json":
                        read_calls["n"] += 1
                        if read_calls["n"] <= 2:
                            raise PermissionError(13, "Access is denied")
                    return real_read_text(self_path, *args, **kwargs)

                with mock.patch.object(Path, "read_text", autospec=True, side_effect=flaky_read_text):
                    _, data = service._read(job_id)
                self.assertEqual(read_calls["n"], 3)
                self.assertEqual(data["job_id"], job_id)
            finally:
                service.pool.shutdown(wait=True)

    def test_non_v2_profiles_ignore_generation_options_to_preserve_fingerprints(self) -> None:
        stock = _load_real_stock_catalog()
        if stock is None:
            self.skipTest("Requires installed Automation Competitors.db")
        with tempfile.TemporaryDirectory() as tmp:
            service = JobService(workspace=Path(tmp))
            try:
                plain = service.start("v1-guard-seed", generation_profile=PLAYABLE_PROFILE)
                plain_done = _wait_job(service, plain["job_id"])
                with_opts = service.start(
                    "v1-guard-seed",
                    generation_profile=PLAYABLE_PROFILE,
                    generation_options={"style_family": "sport", "steering_side": "rhd"},
                )
                opts_done = _wait_job(service, with_opts["job_id"])
                self.assertEqual(plain_done["status"], "complete")
                self.assertEqual(opts_done["status"], "complete")
                self.assertEqual(plain_done["fingerprint"], opts_done["fingerprint"])
                self.assertNotIn("generation_options", opts_done)
                rev = service.report(opts_done["job_id"], reveal=True)
                self.assertNotIn("generation_options", rev["design"])
            finally:
                service.pool.shutdown(wait=True)


class PlayableV2CatalogIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stock = _load_real_stock_catalog()
        if cls.stock is None:
            raise unittest.SkipTest("Requires installed Automation Competitors.db")

    def test_v2_generates_valid_cars_and_matches_v1_mechanics_identically(self) -> None:
        morph = _MORPH_PATH if _MORPH_PATH.is_file() else None
        palette = _PALETTE_PATH if _PALETTE_PATH.is_file() else None
        v1_hooks = hooks_for_profile(PLAYABLE_PROFILE, morph_path=morph)
        v2_hooks = hooks_for_profile(PLAYABLE_V2_PROFILE, morph_path=morph)

        for idx, seed in enumerate(("v2-int-sedan", "v2-int-hatch", "v2-int-van", "v2-int-sport")):
            job_a = UUID(f"10000000-0000-4000-8000-{idx:012x}")
            job_b = UUID(f"20000000-0000-4000-8000-{idx:012x}")

            g_v1 = generate(seed, self.stock, job_id=job_a, build_id="25030173",
                            palette_path=palette, hooks=v1_hooks)
            g_v2_a = generate(seed, self.stock, job_id=job_a, build_id="25030173",
                              palette_path=palette, hooks=v2_hooks)
            g_v2_b = generate(seed, self.stock, job_id=job_b, build_id="25030173",
                              palette_path=palette, hooks=v2_hooks)
            v3_hooks = hooks_for_profile("playable-v3", morph_path=morph)
            g_v3 = generate(seed, self.stock, job_id=job_a, build_id="25030173",
                            palette_path=palette, hooks=v3_hooks)
            repeat = generate(seed, self.stock, job_id=job_b, build_id="25030173",
                              palette_path=palette, hooks=v3_hooks)
            self.assertEqual(g_v3.fingerprint, repeat.fingerprint)
            interior = g_v3.report["fixtures"]["interior"]
            if interior["supported"]:
                roles = [p["role"] for p in interior["placements"]]
                self.assertEqual(roles.count("steering_wheel"), 1)
                self.assertNotIn("gauge_cluster", roles)

            # Exact determinism across independent job IDs
            self.assertEqual(g_v2_a.fingerprint, g_v2_b.fingerprint)
            self.assertEqual(g_v2_a.report, g_v2_b.report)

            # Stream isolation: mechanics & structure MUST match playable-v1 identically!
            for key in (
                "era",
                "sources",
                "components",
                "independent_edits",
                "engine_displacement_l",
                "mechanical_composition",
                "structural_selection",
            ):
                self.assertEqual(g_v1.report[key], g_v2_a.report[key], f"Diverged {key} on seed {seed}")
                self.assertEqual(g_v1.report[key], g_v3.report[key])

            # playable-v1 must NOT gain a generation_options key when none passed
            self.assertNotIn("generation_options", g_v1.report)

            # Validate V2 output structure: exterior + interior + clear glass + protected slots
            fx_rep = g_v2_a.report["fixtures"]
            self.assertEqual(fx_rep["method"], "playable_v2")
            self.assertGreaterEqual(fx_rep["exterior_fixture_count"], 8)
            self.assertIn("interior", fx_rep)
            if fx_rep["interior"].get("supported"):
                self.assertGreater(fx_rep["interior_fixture_count"], 0)
                self.assertIsNotNone(fx_rep["driver_camera"])

            doc = parse(g_v2_a.data)
            trim = doc.table("Trim")
            self.assertEqual(len(trim.table("Fixtures").entries), fx_rep["total_fixture_count"])
            self.assertGreaterEqual(trim.table("AestheticSettings").get("WindowTransparency"), 0.78)
            slots = {k.decode("ascii") for k, _ in trim.table("PaintParameters").table("Slots").entries}
            for prot in PROTECTED_SLOTS:
                if prot != "carpet":  # @interior may style carpet safely
                    self.assertNotIn(prot, slots)

    def test_job_service_options_roundtrip_and_reproduce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = JobService(workspace=Path(tmp))
            try:
                opts = {
                    "style_family": "cursed",
                    "steering_side": "rhd",
                    "accessory_density": "loaded",
                    "interior_enabled": True,
                    "morphs_enabled": False,
                    "max_attempts": 6,
                }
                started = service.start(
                    "job-service-v2-roundtrip",
                    generation_profile=PLAYABLE_V2_PROFILE,
                    generation_options=opts,
                )
                done = _wait_job(service, started["job_id"])
                self.assertEqual(done["status"], "complete")
                self.assertEqual(done["generation_profile"], PLAYABLE_V2_PROFILE)
                self.assertEqual(done["generation_options"], opts)

                revealed = service.report(done["job_id"], reveal=True)
                fx = revealed["design"]["fixtures"]
                self.assertTrue(fx["style"]["cursed"])
                self.assertEqual(fx["interior"]["steering_side"], "rhd")
                self.assertFalse(revealed["design"]["morphs"]["applied"])

                # Reproduce preserves generation_options and yields exact same fingerprint!
                repro = service.reproduce(done["job_id"])
                repro_done = _wait_job(service, repro["job_id"])
                self.assertEqual(repro_done["status"], "complete")
                self.assertEqual(repro_done["generation_options"], opts)
                self.assertEqual(repro_done["fingerprint"], done["fingerprint"])

                # interior_enabled=False works cleanly
                no_int = service.start(
                    "job-service-v2-no-interior",
                    generation_profile=PLAYABLE_V2_PROFILE,
                    generation_options={"interior_enabled": False, "steering_side": "lhd"},
                )
                no_int_done = _wait_job(service, no_int["job_id"])
                self.assertEqual(no_int_done["status"], "complete")
                no_int_rev = service.report(no_int_done["job_id"], reveal=True)
                self.assertEqual(no_int_rev["design"]["fixtures"]["interior"]["status"], "disabled")
                self.assertEqual(no_int_rev["design"]["fixtures"]["interior_fixture_count"], 0)

                touring = service.start(
                    "touring2-default-shape-revision",
                    generation_profile=PLAYABLE_V3_PROFILE,
                    generation_options={"assembly": "touring-2"},
                )
                touring_done = _wait_job(service, touring["job_id"])
                self.assertEqual(touring_done["status"], "complete")
                self.assertEqual(touring_done["generation_options"]["body_shape_revision"], "native-shape-v7")
                self.assertEqual(touring_done["generation_options"]["exterior_cosmetics_revision"], "body-relative-v5")
                self.assertEqual(touring_done["generation_options"]["cabin_fit_revision"], "split-v4")
                touring_replay = service.reproduce(touring["job_id"])
                touring_replay_done = _wait_job(service, touring_replay["job_id"])
                self.assertEqual(touring_replay_done["fingerprint"], touring_done["fingerprint"])
                self.assertEqual(touring_replay_done["generation_options"], touring_done["generation_options"])

                inspired = service.start(
                    "brand-v3-inspired-default",
                    generation_profile=PLAYABLE_V3_PROFILE,
                    generation_options={"input_mode": "inspired-v3", "assembly": "touring-2"},
                )
                inspired_done = _wait_job(service, inspired["job_id"])
                self.assertEqual(inspired_done["status"], "complete")
                self.assertEqual(inspired_done["generation_options"]["brand_dna_revision"], "brand-dna-v3")
                inspired_design = service.report(inspired_done["job_id"], reveal=True)["design"]
                self.assertIn("engineering_tendencies", inspired_design["brand_identity"])
                self.assertTrue(inspired_design["brand_identity"]["preference_contract"][
                    "applied_to_powertrain_selection"])
                self.assertIn("brand_engineering_preference", inspired_design["inspired"])

                fusca = service.start(
                    "fusca de 1000 cavalos",
                    generation_profile=PLAYABLE_V3_PROFILE,
                    generation_options={"input_mode": "inspired-v4", "assembly": "touring-2"},
                )
                fusca_done = _wait_job(service, fusca["job_id"])
                self.assertEqual(fusca_done["status"], "complete")
                self.assertEqual(fusca_done["generation_options"]["input_mode"], "inspired-v4")
                fusca_design = service.report(fusca["job_id"], reveal=True)["design"]
                self.assertEqual(fusca_design["inspired"]["selection_revision"],
                                 "bounded-shape-power-tradeoff-v1")
                self.assertLessEqual(fusca_design["inspired"]["shape_power_tradeoff"][
                    "shape_score_delta"], 0.34)
                self.assertEqual(fusca_design["inspired"]["native_power_status"], "pending")
                fusca_replay = service.reproduce(fusca["job_id"])
                fusca_replay_done = _wait_job(service, fusca_replay["job_id"])
                self.assertEqual(fusca_replay_done["fingerprint"], fusca_done["fingerprint"])
            finally:
                service.pool.shutdown(wait=True)

    def test_baseline_and_playable_v1_reproducibility_unchanged(self) -> None:
        job_id = UUID("33333333-3333-4333-8333-333333333333")
        palette = _PALETTE_PATH if _PALETTE_PATH.is_file() else None
        for prof in (BASELINE_PROFILE, PLAYABLE_PROFILE):
            hooks = hooks_for_profile(prof)
            g1 = generate("v1-compat-seed", self.stock, job_id=job_id, build_id="25030173",
                          palette_path=palette, hooks=hooks)
            g2 = generate("v1-compat-seed", self.stock, job_id=job_id, build_id="25030173",
                          palette_path=palette, hooks=hooks)
            self.assertEqual(g1.fingerprint, g2.fingerprint)
            self.assertEqual(g1.data, g2.data)
            self.assertNotIn("generation_options", g1.report)


if __name__ == "__main__":
    unittest.main()
