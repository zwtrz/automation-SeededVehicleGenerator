import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from automation_seed.beam_runtime import (
    DEFAULT_EXTENSION_NAME,
    DEFAULT_LEVEL,
    RUNTIME_STATUS_BLOCKED_GAME_ABSENT,
    RUNTIME_STATUS_FAILED,
    RUNTIME_STATUS_PASSED,
    RuntimeExecutionResult,
    RuntimeThresholds,
    RuntimeValidationConfig,
    build_launch_command,
    enablement_command_for,
    evaluate_runtime_telemetry,
    main as runtime_main,
    prepare_isolated_userpath,
    render_validation_extension,
    validate_beamng_runtime,
)
from automation_seed.environment import discover_beamng


_VALID_JBEAM = """{
  "synthetic": {
    "slotType": "main",
    "nodes": [["id", "posX", "posY", "posZ"], ["a", 0, 0, 0], ["b", 1, 0, 0]],
    "beams": [["id1:", "id2:"], ["a", "b"]],
    "flexbodies": [["mesh"], ["chassis"]],
    "powertrain": [["type", "name", "inputName"], ["camsoEngine", "mainEngine", "dummy"]],
    "mainEngine": {"idleRPM": 850, "maxRPM": 6500, "torque": [["rpm", "torque"], [1000, 120], [4000, 180]]}
  }
}"""
_VALID_DAE = """<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema">
  <library_geometries>
    <geometry id="chassis"><mesh><triangles count="1"/></mesh></geometry>
  </library_geometries>
</COLLADA>"""


def _write_vehicle_zip(path: Path, *, jbeam: str = _VALID_JBEAM, dae: str = _VALID_DAE) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("vehicles/synthetic/synthetic.jbeam", jbeam)
        archive.writestr("vehicles/synthetic/chassis.dae", dae)
    return path


def _healthy_telemetry(**overrides) -> dict:
    base = {
        "schema_version": 1,
        "expected_model": "synthetic",
        "spawned": True,
        "spawned_model": "synthetic",
        "powertrain_initialized": True,
        "powertrain_device_count": 8,
        "engine_present": True,
        "engine_type": "camsoEngine",
        "engine_running": True,
        "engine_running_during_idle": True,
        "engine_disabled": False,
        "idle_rpm_mean": 920.0,
        "idle_rpm_min": 880.0,
        "idle_rpm_max": 960.0,
        "peak_drive_rpm": 4300.0,
        "peak_speed_any_phase_mps": 9.4,
        "peak_speed_any_phase_phase": "drive",
        "peak_speed_any_phase_wall_seconds": 10.0,
        "peak_speed_any_phase_phase_seconds": 2.0,
        "speed_anomaly_threshold_mps": 250.0,
        "speed_anomaly_count": 0,
        "top_speed_samples": [],
        "max_throttle_observed": 0.85,
        "max_displacement_m": 24.5,
        "peak_speed_mps": 9.2,
        "peak_wheelspeed_mps": 9.4,
        "max_position_magnitude_m": 120.0,
        "finite_physics": True,
        "nonfinite_reason": None,
        "instability_detected": False,
        "ve_telemetry_samples": 40,
        "ge_samples": 300,
        "wall_elapsed_seconds": 14.2,
        "final_phase": "completed",
        "timed_out": False,
        "error": None,
    }
    base.update(overrides)
    return base


class BeamDiscoveryTests(unittest.TestCase):
    def test_stale_ini_without_executable_does_not_false_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ini_dir = root / "BeamNG"
            ini_dir.mkdir()
            missing_install = root / "MissingBeamNG"
            (ini_dir / "BeamNG.drive.ini").write_text(
                f"version = 0.40.0.0\ninstallPath = {missing_install}\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AUTOMATION_SEED_BEAMNG_DIR": ""}):
                found = discover_beamng(
                    [],
                    local_app_data=root,
                    include_registry=False,
                    include_drive_scan=False,
                )
            self.assertIsNone(found)

    def test_discovers_beamng_from_ini_and_prefers_bin64_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "BeamNG.drive"
            (install / "Bin64").mkdir(parents=True)
            direct_exe = install / "Bin64/BeamNG.drive.x64.exe"
            launcher_exe = install / "BeamNG.drive.exe"
            direct_exe.write_bytes(b"MZ" + b"\x00" * 64)
            launcher_exe.write_bytes(b"MZ" + b"\x00" * 64)

            ini_dir = root / "local/BeamNG"
            ini_dir.mkdir(parents=True)
            (ini_dir / "BeamNG.drive.ini").write_text(
                f"version = 0.40.0.0\ninstallPath = {install}\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AUTOMATION_SEED_BEAMNG_DIR": ""}):
                found = discover_beamng(
                    [],
                    local_app_data=root / "local",
                    include_registry=False,
                    include_drive_scan=False,
                )
            self.assertIsNotNone(found)
            self.assertEqual(found["source"], "beamng_ini")
            self.assertEqual(Path(found["executable"]), direct_exe)
            self.assertEqual(Path(found["launcher"]), launcher_exe)
            self.assertEqual(found["version"], "0.40.0.0")

    def test_discovers_beamng_from_steam_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "SteamLibrary"
            install = lib / "steamapps/common/BeamNG.drive"
            install.mkdir(parents=True)
            exe = install / "BeamNG.drive.exe"
            exe.write_bytes(b"MZ" + b"\x00" * 64)
            (lib / "steamapps/appmanifest_284160.acf").write_text(
                '"AppState"\n{\n  "installdir" "BeamNG.drive"\n  "buildid" "9999999"\n}\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"AUTOMATION_SEED_BEAMNG_DIR": ""}):
                found = discover_beamng(
                    [lib],
                    local_app_data=Path(tmp) / "empty_local",
                    include_registry=False,
                    include_drive_scan=False,
                )
            self.assertIsNotNone(found)
            self.assertEqual(found["source"], "steam_manifest")
            self.assertEqual(found["build_id"], "9999999")
            self.assertEqual(Path(found["executable"]), exe)


class BeamRuntimeUnitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.zip_path = _write_vehicle_zip(self.root / "synthetic.zip")
        self.fake_install = self.root / "BeamNG.drive"
        (self.fake_install / "Bin64").mkdir(parents=True)
        self.fake_exe = self.fake_install / "Bin64/BeamNG.drive.x64.exe"
        self.fake_exe.write_bytes(b"MZ")

    def test_build_launch_command_uses_isolated_userpath_and_flags(self):
        userpath = self.root / "isolated_user"
        cmd = build_launch_command(
            self.fake_exe,
            userpath=userpath,
            model="synthetic",
            level=DEFAULT_LEVEL,
            extension_name=DEFAULT_EXTENSION_NAME,
            extra_args=("-console",),
        )
        self.assertEqual(
            cmd,
            [
                str(self.fake_exe),
                "-userpath",
                str(userpath),
                "-nolauncher",
                "-level",
                "smallgrid",
                "-vehicle",
                "synthetic",
                "-onLevelLoad_ext",
                "automationSeedValidator",
                "-console",
            ],
        )

    def test_build_launch_command_rejects_unsafe_extension_name(self):
        with self.assertRaises(ValueError):
            build_launch_command(
                self.fake_exe,
                userpath=self.root / "u",
                model="synthetic",
                extension_name="bad;ext",
            )

    def test_render_validation_extension_contains_all_checks_and_escapes_model(self):
        cfg = RuntimeValidationConfig(
            extension_name="customValidator",
            idle_seconds=3.0,
            drive_seconds=7.0,
            throttle_target=0.9,
        )
        lua = render_validation_extension(expected_model='car_"quoted"', config=cfg)
        self.assertIn('local EXPECTED_MODEL = "car_\\"quoted\\""', lua)
        self.assertIn("extensions.customValidator.onVehicleTelemetry", lua)
        self.assertIn("be:getPlayerVehicle(0)", lua)
        self.assertIn("powertrain.getDevices", lua)
        self.assertIn("setEngineIgnition", lua)
        self.assertIn("setGearboxMode", lua)
        self.assertIn("jsonWriteFile", lua)
        self.assertIn("shutdown(0)", lua)
        self.assertIn("peak_speed_any_phase_phase", lua)
        self.assertIn("peak_speed_any_phase_wall_seconds", lua)
        self.assertIn("speed_anomaly_count", lua)
        self.assertIn("top_speed_samples", lua)
        self.assertIn("TOP_SPEED_SAMPLE_LIMIT = 10", lua)
        self.assertIn("local IDLE_SEC = 3.000", lua)
        self.assertIn("local DRIVE_SEC = 7.000", lua)

    def test_render_validation_extension_rejects_control_characters(self):
        with self.assertRaises(ValueError):
            render_validation_extension(expected_model="bad\nmodel")

    def test_prepare_isolated_userpath_stages_mod_and_extension(self):
        userpath = self.root / "isolated"
        staged = prepare_isolated_userpath(
            userpath, zip_path=self.zip_path, expected_model="synthetic"
        )
        self.assertTrue(staged["staged_zip"].is_file())
        self.assertEqual(staged["staged_zip"], userpath / "current/mods/camso_synthetic.zip")
        self.assertTrue(staged["extension_path"].is_file())
        self.assertEqual(
            staged["extension_path"],
            userpath / "current/lua/ge/extensions/automationSeedValidator.lua",
        )
        self.assertIn("EXPECTED_MODEL", staged["extension_path"].read_text("utf-8"))

    def test_slow_horrible_car_passes_runtime_thresholds(self):
        slow_car = _healthy_telemetry(
            idle_rpm_mean=260.0,
            idle_rpm_min=180.0,
            peak_drive_rpm=420.0,
            max_displacement_m=1.8,
            peak_speed_mps=0.65,
        )
        passed, checks, failures, _ = evaluate_runtime_telemetry(
            slow_car,
            expected_model="synthetic",
            process_exit_code=0,
            process_timed_out=False,
        )
        self.assertTrue(passed, failures)
        self.assertTrue(all(checks.values()), checks)

    def test_spawn_settling_speed_spike_is_retained_but_not_used_as_drive_speed(self):
        telemetry = _healthy_telemetry(
            peak_speed_mps=9.68,
            peak_speed_any_phase_mps=7402.35,
            peak_speed_any_phase_phase="wait_spawn",
            peak_speed_any_phase_wall_seconds=1.62,
            peak_speed_any_phase_phase_seconds=1.62,
            speed_anomaly_count=1,
            top_speed_samples=[
                {"phase": "wait_spawn", "wall_seconds": 1.62, "phase_seconds": 1.62,
                 "speed_mps": 7402.35},
                {"phase": "drive", "wall_seconds": 9.2, "phase_seconds": 1.8,
                 "speed_mps": 9.68},
            ],
        )
        passed, checks, failures, warnings = evaluate_runtime_telemetry(
            telemetry,
            expected_model="synthetic",
            process_exit_code=0,
            process_timed_out=False,
        )
        self.assertTrue(passed, failures)
        self.assertTrue(checks["finite_physics"])
        self.assertTrue(any("phase=wait_spawn" in warning for warning in warnings))
        self.assertTrue(any("7402.350" in warning for warning in warnings))
        self.assertEqual(telemetry["top_speed_samples"][0]["speed_mps"], 7402.35)

    def test_same_anomaly_during_powered_drive_fails_drive_phase_bounds(self):
        telemetry = _healthy_telemetry(
            peak_speed_mps=7402.35,
            peak_speed_any_phase_mps=7402.35,
            peak_speed_any_phase_phase="drive",
            peak_speed_any_phase_wall_seconds=8.0,
            speed_anomaly_count=1,
        )
        passed, checks, failures, warnings = evaluate_runtime_telemetry(
            telemetry,
            expected_model="synthetic",
            process_exit_code=0,
            process_timed_out=False,
        )
        self.assertFalse(passed)
        self.assertFalse(checks["finite_physics"])
        self.assertTrue(any("phase=drive" in warning for warning in warnings))
        self.assertTrue(any("plausible bounds" in failure for failure in failures))

    def test_electric_vehicle_passes_with_zero_idle_rpm(self):
        ev = _healthy_telemetry(
            engine_type="electricMotor",
            engine_running=False,
            engine_running_during_idle=False,
            idle_rpm_mean=0.0,
            idle_rpm_min=0.0,
            peak_drive_rpm=3200.0,
            max_displacement_m=12.0,
            peak_speed_mps=6.5,
        )
        passed, checks, failures, _ = evaluate_runtime_telemetry(
            ev,
            expected_model="synthetic",
            process_exit_code=0,
            process_timed_out=False,
        )
        self.assertTrue(passed, failures)
        self.assertTrue(checks["engine_startup"])
        self.assertTrue(checks["stable_idle"])

    def test_unstartable_immobile_and_broken_physics_cars_fail(self):
        cases = [
            (
                "unstartable",
                _healthy_telemetry(
                    engine_running=False,
                    engine_running_during_idle=False,
                    idle_rpm_mean=0.0,
                    idle_rpm_min=0.0,
                    peak_drive_rpm=0.0,
                    max_displacement_m=0.0,
                    peak_speed_mps=0.0,
                ),
                "engine_startup",
            ),
            (
                "engine_broken",
                _healthy_telemetry(engine_disabled=True),
                "engine_startup",
            ),
            (
                "immobile_revs_only",
                _healthy_telemetry(max_displacement_m=0.1, peak_speed_mps=0.05),
                "self_propelled_movement",
            ),
            (
                "no_throttle_response",
                _healthy_telemetry(
                    max_throttle_observed=0.0,
                    peak_drive_rpm=920.0,
                    peak_speed_mps=0.0,
                    max_displacement_m=0.0,
                ),
                "throttle_response",
            ),
            (
                "nonfinite_physics",
                _healthy_telemetry(finite_physics=False, nonfinite_reason="position_nonfinite"),
                "finite_physics",
            ),
            (
                "instability_detected",
                _healthy_telemetry(instability_detected=True),
                "finite_physics",
            ),
            (
                "physics_explosion_speed",
                _healthy_telemetry(peak_speed_mps=999.0),
                "finite_physics",
            ),
            (
                "wrong_model",
                _healthy_telemetry(spawned_model="pickup"),
                "model_match",
            ),
            (
                "lua_error",
                _healthy_telemetry(error="vehicle_lost"),
                "responsive_process",
            ),
        ]
        for label, telemetry, expected_failed_check in cases:
            with self.subTest(case=label):
                passed, checks, failures, _ = evaluate_runtime_telemetry(
                    telemetry,
                    expected_model="synthetic",
                    process_exit_code=0,
                    process_timed_out=False,
                )
                self.assertFalse(passed)
                self.assertFalse(checks[expected_failed_check], checks)
                self.assertTrue(failures)

    def test_timeout_or_missing_telemetry_fails_responsiveness(self):
        passed, checks, failures, _ = evaluate_runtime_telemetry(
            None,
            expected_model="synthetic",
            process_exit_code=-1,
            process_timed_out=True,
        )
        self.assertFalse(passed)
        self.assertFalse(checks["responsive_process"])
        self.assertTrue(any("timed out" in msg for msg in failures))

    def test_blocked_state_when_beamng_is_absent(self):
        report = validate_beamng_runtime(self.zip_path, beamng_info={})
        self.assertTrue(report.static_valid)
        self.assertFalse(report.runtime_executed)
        self.assertFalse(report.runtime_validated)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_BLOCKED_GAME_ABSENT)
        self.assertIsNone(report.beamng_executable)
        self.assertIn("steam://install/284160", report.enablement_command)
        self.assertIn("python -m automation_seed.beam_runtime", report.enablement_command)
        self.assertEqual(
            report.enablement_command,
            enablement_command_for(self.zip_path, model="synthetic"),
        )

    def test_invalid_zip_short_circuits_before_launching_beamng(self):
        bad_zip = self.root / "bad.zip"
        bad_zip.write_bytes(b"PK")
        called = False

        def unexpected_runner(*_args):
            nonlocal called
            called = True
            raise AssertionError("Runner must not execute on invalid ZIP")

        report = validate_beamng_runtime(
            bad_zip,
            beamng_info={"executable": str(self.fake_exe)},
            runner=unexpected_runner,
        )
        self.assertFalse(called)
        self.assertFalse(report.static_valid)
        self.assertFalse(report.runtime_executed)
        self.assertFalse(report.runtime_validated)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_FAILED)

    def test_runtime_pass_and_cleanup_with_injected_runner(self):
        observed: dict[str, object] = {}

        def fake_runner(command, userpath, config):
            observed["command"] = list(command)
            observed["userpath"] = userpath
            profile = userpath / "current"
            observed["mod_exists"] = (profile / "mods/camso_synthetic.zip").is_file()
            observed["ext_exists"] = (
                profile / f"lua/ge/extensions/{config.extension_name}.lua"
            ).is_file()
            return RuntimeExecutionResult(
                exit_code=0,
                timed_out=False,
                duration_seconds=4.2,
                telemetry=_healthy_telemetry(),
            )

        report = validate_beamng_runtime(
            self.zip_path,
            beamng_info={"executable": str(self.fake_exe)},
            runner=fake_runner,
        )
        self.assertTrue(report.static_valid)
        self.assertTrue(report.runtime_executed)
        self.assertTrue(report.runtime_validated)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_PASSED)
        self.assertTrue(observed["mod_exists"])
        self.assertTrue(observed["ext_exists"])
        # Temporary isolated userpath must be cleaned up by default.
        self.assertFalse(Path(observed["userpath"]).exists())

    def test_keep_userpath_preserves_isolated_directory(self):
        def fake_runner(command, userpath, config):
            return RuntimeExecutionResult(
                exit_code=0,
                timed_out=False,
                duration_seconds=1.0,
                telemetry=_healthy_telemetry(),
            )

        report = validate_beamng_runtime(
            self.zip_path,
            config=RuntimeValidationConfig(keep_userpath=True),
            beamng_info={"executable": str(self.fake_exe)},
            runner=fake_runner,
        )
        kept = Path(report.isolated_userpath)
        self.addCleanup(lambda: kept.parent.exists() and __import__("shutil").rmtree(kept.parent, ignore_errors=True))
        self.assertTrue(kept.is_dir())
        self.assertTrue((kept / "current/mods/camso_synthetic.zip").is_file())

    def test_real_subprocess_runner_parses_nested_json_result(self):
        helper = self.root / "fake_beamng.py"
        helper.write_text(
            "import json, pathlib, sys\n"
            "idx = sys.argv.index('-userpath') + 1\n"
            "up = pathlib.Path(sys.argv[idx]) / '0.40'\n"
            "up.mkdir(parents=True, exist_ok=True)\n"
            "payload = " + repr(_healthy_telemetry()) + "\n"
            "(up / 'automation_seed_validation_result.json').write_text(json.dumps(payload), encoding='utf-8')\n",
            encoding="utf-8",
        )
        # Use Python itself as the executable via extra_args/monkeypatched build_launch_command.
        with mock.patch(
            "automation_seed.beam_runtime.build_launch_command",
            side_effect=lambda _exe, *, userpath, model, level, extension_name, extra_args=(): [
                sys.executable,
                str(helper),
                "-userpath",
                str(userpath),
                "-vehicle",
                model,
            ],
        ):
            report = validate_beamng_runtime(
                self.zip_path,
                config=RuntimeValidationConfig(timeout_seconds=15.0),
                beamng_info={"executable": str(self.fake_exe)},
            )
        self.assertTrue(report.static_valid)
        self.assertTrue(report.runtime_executed)
        self.assertTrue(report.runtime_validated, report.failure_reasons)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_PASSED)
        self.assertEqual(report.process_exit_code, 0)
        self.assertTrue(report.process_responsive)

    def test_runtime_failure_separates_static_valid_from_runtime_validated(self):
        def failing_runner(command, userpath, config):
            return RuntimeExecutionResult(
                exit_code=0,
                timed_out=False,
                duration_seconds=3.1,
                telemetry=_healthy_telemetry(max_displacement_m=0.0, peak_speed_mps=0.0),
            )

        report = validate_beamng_runtime(
            self.zip_path,
            beamng_info={"executable": str(self.fake_exe)},
            runner=failing_runner,
        )
        self.assertTrue(report.static_valid)
        self.assertTrue(report.runtime_executed)
        self.assertFalse(report.runtime_validated)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_FAILED)
        self.assertFalse(report.checks["self_propelled_movement"])
        self.assertTrue(report.failure_reasons)

    def test_real_subprocess_runner_terminates_hung_process_on_timeout(self):
        helper = self.root / "hang_beamng.py"
        helper.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        with mock.patch(
            "automation_seed.beam_runtime.build_launch_command",
            side_effect=lambda _exe, *, userpath, model, level, extension_name, extra_args=(): [
                sys.executable,
                str(helper),
            ],
        ):
            report = validate_beamng_runtime(
                self.zip_path,
                config=RuntimeValidationConfig(timeout_seconds=0.8),
                beamng_info={"executable": str(self.fake_exe)},
            )
        self.assertTrue(report.static_valid)
        self.assertTrue(report.runtime_executed)
        self.assertFalse(report.runtime_validated)
        self.assertEqual(report.runtime_status, RUNTIME_STATUS_FAILED)
        self.assertFalse(report.process_responsive)
        self.assertTrue(any("timed out" in msg for msg in report.failure_reasons))

    def test_cli_returns_exit_code_2_when_game_absent(self):
        buf = io.StringIO()
        with mock.patch("automation_seed.beam_runtime.discover_beamng", return_value=None):
            with contextlib.redirect_stdout(buf):
                code = runtime_main([str(self.zip_path)])
        self.assertEqual(code, 2)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["static_valid"])
        self.assertFalse(payload["runtime_validated"])
        self.assertEqual(payload["runtime_status"], RUNTIME_STATUS_BLOCKED_GAME_ABSENT)
        self.assertIn("steam://install/284160", payload["enablement_command"])
