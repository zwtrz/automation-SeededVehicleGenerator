import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from PIL import Image

from automation_seed.beam_runtime import LIGHT_VALIDATION_ARGS
from automation_seed.visual_eval import (
    ContactSheetVehicleEntry,
    STANDARD_VIEWS,
    VisualCaptureConfig,
    VisualCaptureExecutionResult,
    build_contact_sheet,
    capture_vehicle_views,
    inspect_vehicle_zip,
    main as visual_main,
    prepare_visual_userpath,
    render_visual_eval_extension,
)


_SYNTHETIC_JBEAM = """{
  "synth_car": {
    "slotType": "main",
    "camerasInternal": [
      ["type", "x", "y", "z", "fov", "id1:", "id2:", "id3:", "id4:", "id5:", "id6:"],
      {"cockpitCamera": true, "rightHandCamera": false},
      ["dash", "$=0.38 + ($dashCamX or 0)", "$=0.05 + ($dashCamY or 0)", "$=1.18 + ($dashCamZ or 0)", 60, "a1", "a2", "a3", "a4", "a5", "a6", {"cockpitCamera": true}]
    ],
    "props": [
      ["func", "mesh", "idRef:", "idX:", "idY:", "baseRotation", "rotation", "translation", "min", "max", "offset", "multiplier"],
      ["steering", "synth_steering_wheel", "a1", "a2", "a3", {"x": -18, "y": 0, "z": 0}, {"x": 0, "y": 1, "z": 0}, {"x": 0, "y": 0, "z": 0}, -450, 450, 0, 1]
    ],
    "nodes": [["id", "posX", "posY", "posZ"], ["a1", 0, 0, 0], ["a2", 1, 0, 0]],
    "beams": [["id1:", "id2:"], ["a1", "a2"]],
    "flexbodies": [
      ["mesh", "[group]:", "nonFlexMaterials"],
      ["synth_body0", ["CarBody"], []],
      ["synth_efixturetype__eft_headlight01", ["CarBody"], []]
    ],
    "powertrain": [["type", "name", "inputName"], ["camsoEngine", "mainEngine", "dummy"]]
  }
}"""

_SYNTHETIC_DAE = """<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema">
  <library_geometries>
    <geometry id="synth_body0-lib"><mesh><triangles count="1"/></mesh></geometry>
    <geometry id="synth_efixturetype__eft_headlight01-lib"><mesh><triangles count="1"/></mesh></geometry>
    <geometry id="synth_interior_dash-lib"><mesh><triangles count="1"/></mesh></geometry>
    <geometry id="synth_steering_wheel-lib"><mesh><triangles count="1"/></mesh></geometry>
  </library_geometries>
  <library_visual_scenes>
    <visual_scene id="Scene">
      <node id="synth_body0" name="synth_body0"><instance_geometry url="#synth_body0-lib"/></node>
      <node id="synth_efixturetype__eft_headlight01" name="synth_efixturetype__eft_headlight01"><instance_geometry url="#synth_efixturetype__eft_headlight01-lib"/></node>
      <node id="synth_interior_dash" name="synth_interior_dash"><instance_geometry url="#synth_interior_dash-lib"/></node>
      <node id="synth_steering_wheel" name="synth_steering_wheel"><instance_geometry url="#synth_steering_wheel-lib"/></node>
    </visual_scene>
  </library_visual_scenes>
</COLLADA>"""


def _materials_json(*, glass_translucent: bool = True, glass_opacity: float = 0.88) -> str:
    return json.dumps(
        {
            "material_0_m_carpaint_synth": {
                "name": "material_0_m_carpaint_synth",
                "mapTo": "material_0_m_carpaint_synth",
                "translucent": False,
                "alphaRef": 255,
                "Stages": [
                    {
                        "diffuseColor": [0.2, 0.45, 0.78, 1.0],
                        "metallicFactor": 0.8,
                        "roughnessFactor": 0.25,
                        "clearCoatFactor": 1.0,
                    }
                ],
            },
            "material_1_carwindows_transparent_synth": {
                "name": "material_1_carwindows_transparent_synth",
                "mapTo": "material_1_carwindows_transparent_synth",
                "translucent": glass_translucent,
                "alphaRef": 1,
                "Stages": [
                    {
                        "diffuseColor": [0.02, 0.06, 0.05, glass_opacity],
                        "opacityFactor": glass_opacity,
                    }
                ],
            },
        }
    )


def _write_synthetic_zip(
    path: Path,
    *,
    jbeam: str = _SYNTHETIC_JBEAM,
    dae: str = _SYNTHETIC_DAE,
    materials: str | None = None,
) -> Path:
    mats = _materials_json() if materials is None else materials
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("vehicles/synth_car/synth_main.jbeam", jbeam)
        archive.writestr("vehicles/synth_car/synth_body.dae", dae)
        archive.writestr("vehicles/synth_car/synth.materials.json", mats)
    return path


def _make_fake_beamng(root: Path) -> dict:
    install = root / "BeamNG.drive"
    (install / "Bin64").mkdir(parents=True, exist_ok=True)
    exe = install / "Bin64/BeamNG.drive.x64.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 64)
    return {"path": str(install), "executable": str(exe)}


def _write_dummy_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 180), color).save(path, format="PNG")
    return path


class VisualEvalInspectionTests(unittest.TestCase):
    def test_beam_runtime_light_validation_args_remain_untouched(self):
        self.assertEqual(
            LIGHT_VALIDATION_ARGS,
            ("-headless", "-nosfx", "-batch", "-dont-grab-window-focus"),
        )

    def test_inspect_vehicle_zip_extracts_fixtures_materials_driver_cam_and_steering_prop(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = _write_synthetic_zip(Path(tmp) / "synth.zip")
            report = inspect_vehicle_zip(zip_path)

        self.assertTrue(report.valid_zip)
        self.assertEqual(report.model, "synth_car")
        self.assertIn("synth_efixturetype__eft_headlight01", report.fixture_meshes)
        self.assertIn("synth_interior_dash", report.interior_meshes)
        self.assertIn("synth_steering_wheel", report.steering_wheel_meshes)
        self.assertTrue(report.has_transparent_glass)
        self.assertEqual(len(report.glass_materials), 1)
        self.assertAlmostEqual(report.glass_materials[0]["opacity_factor"], 0.88)
        self.assertEqual(len(report.paint_materials), 1)
        self.assertTrue(report.has_driver_camera)
        self.assertEqual(report.driver_camera["type"], "dash")
        self.assertAlmostEqual(report.driver_camera["x_numeric"], 0.38)
        self.assertAlmostEqual(report.driver_camera["y_numeric"], 0.05)
        self.assertAlmostEqual(report.driver_camera["z_numeric"], 1.18)
        self.assertTrue(report.has_steering_wheel_binding)
        self.assertEqual(report.steering_wheel_props[0]["func"], "steering")
        self.assertEqual(report.steering_wheel_props[0]["mesh"], "synth_steering_wheel")

    def test_inspect_vehicle_zip_flags_opaque_glass(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = _write_synthetic_zip(
                Path(tmp) / "opaque.zip",
                materials=_materials_json(glass_translucent=False, glass_opacity=1.0),
            )
            report = inspect_vehicle_zip(zip_path)

        self.assertTrue(report.valid_zip)
        self.assertFalse(report.has_transparent_glass)
        self.assertEqual(len(report.glass_materials), 1)
        self.assertFalse(report.glass_materials[0]["is_transparent"])

    def test_inspect_vehicle_zip_missing_file_returns_invalid(self):
        report = inspect_vehicle_zip(Path("D:/nonexistent_dir_visual_eval/missing.zip"))
        self.assertFalse(report.valid_zip)
        self.assertTrue(report.errors)


class VisualEvalExtensionAndUserpathTests(unittest.TestCase):
    def test_render_extension_includes_driver_and_optional_steering(self):
        with_steer = render_visual_eval_extension(
            expected_model="synth_car", has_steering_wheel=True
        )
        self.assertIn('local EXPECTED_MODEL = "synth_car"', with_steer)
        self.assertIn("core_camera.setByName", with_steer)
        self.assertIn("screenshot.doScreenshot", with_steer)
        self.assertIn("input.event('steering'", with_steer)
        self.assertIn("local CAPTURE_STEERING_FRAME = true", with_steer)
        self.assertIn("core_vehicles.getModel", with_steer)
        self.assertIn("selector.name = (entry.model or {}).Name", with_steer)
        self.assertIn("selector.configurations", with_steer)

        no_steer = render_visual_eval_extension(
            expected_model="synth_car", has_steering_wheel=False
        )
        self.assertIn("local CAPTURE_STEERING_FRAME = false", no_steer)

    def test_prepare_visual_userpath_writes_windowed_settings_mod_and_lua(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = _write_synthetic_zip(root / "synth.zip")
            userpath = root / "isolated_userpath"
            cfg = VisualCaptureConfig(width=1280, height=720, graphics_quality="Normal")
            staged = prepare_visual_userpath(
                userpath,
                zip_path=zip_path,
                expected_model="synth_car",
                config=cfg,
                has_steering_wheel=True,
            )

            settings = json.loads(staged["settings_path"].read_text("utf-8"))
            self.assertEqual(settings["GraphicDisplayModes"], "Window")
            self.assertEqual(settings["GraphicDisplayResolutions"], "1280 720")
            self.assertEqual(settings["screenshotFormat"], "png")
            self.assertTrue(staged["staged_zip"].is_file())
            self.assertEqual(staged["staged_zip"].parent, userpath / "current/mods")
            self.assertTrue(staged["extension_path"].is_file())
            self.assertIn("current\\lua\\ge\\extensions", str(staged["extension_path"]))


class VisualCaptureWorkflowTests(unittest.TestCase):
    def test_capture_vehicle_views_blocked_when_beamng_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = _write_synthetic_zip(root / "synth.zip")
            report = capture_vehicle_views(
                zip_path,
                root / "out",
                beamng_info={},
            )

        self.assertFalse(report.captured)
        self.assertEqual(report.status, "blocked_game_absent")

    def test_capture_vehicle_views_collects_shots_and_manifest_without_headless_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = _write_synthetic_zip(root / "synth.zip")
            out_dir = root / "out"
            beamng_info = _make_fake_beamng(root)
            seen_commands: list[list[str]] = []

            def fake_runner(command: list[str], userpath: Path, config: VisualCaptureConfig):
                seen_commands.append(command)
                shots_dir = userpath / "current" / config.shots_subdir
                colors = {
                    "front_3q": (200, 60, 60),
                    "rear_3q": (60, 200, 60),
                    "side_profile": (60, 60, 200),
                    "driver": (200, 200, 60),
                    "driver_steered": (200, 120, 200),
                }
                shot_records = []
                for name, rgb in colors.items():
                    _write_dummy_png(shots_dir / f"{name}.png", rgb)
                    shot_records.append(
                        {
                            "name": name,
                            "mode": "driver" if name.startswith("driver") else "free",
                            "rel_path": f"{config.shots_subdir}/{name}.png",
                            "captured": True,
                            "active_cam": "driver" if name.startswith("driver") else "free",
                            "camera_pos": [1.0, 2.0, 1.5],
                            "camera_rot": [0.0, 0.0, 0.0, 1.0],
                            "fov_deg": 60.0 if name.startswith("driver") else 38.0,
                            "error": None,
                        }
                    )
                manifest = {
                    "schema_version": 1,
                    "expected_model": "synth_car",
                    "spawned": True,
                    "spawned_model": "synth_car",
                    "shots": shot_records,
                    "error": None,
                }
                manifest_path = userpath / "current" / config.manifest_filename
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                return VisualCaptureExecutionResult(
                    exit_code=0,
                    timed_out=False,
                    duration_seconds=2.5,
                    manifest=manifest,
                    manifest_path=str(manifest_path),
                )

            report = capture_vehicle_views(
                zip_path,
                out_dir,
                beamng_info=beamng_info,
                runner=fake_runner,
            )

            self.assertTrue(report.captured)
            self.assertEqual(report.status, "passed")
            self.assertEqual(len(seen_commands), 1)
            cmd = seen_commands[0]
            self.assertNotIn("-headless", cmd)
            self.assertNotIn("-batch", cmd)
            self.assertIn("-dont-grab-window-focus", cmd)
            for view in (*STANDARD_VIEWS, "driver_steered"):
                self.assertIn(view, report.shots)
                self.assertTrue(Path(report.shots[view]).is_file())
            self.assertTrue((out_dir / VisualCaptureConfig().manifest_filename).is_file())
            # Temporary userpath should be cleaned up when keep_userpath is False.
            self.assertFalse(Path(report.isolated_userpath).exists())

    def test_capture_vehicle_views_fails_if_required_shot_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = _write_synthetic_zip(root / "synth.zip")
            beamng_info = _make_fake_beamng(root)

            def incomplete_runner(command: list[str], userpath: Path, config: VisualCaptureConfig):
                shots_dir = userpath / "current" / config.shots_subdir
                _write_dummy_png(shots_dir / "front_3q.png", (100, 100, 100))
                manifest = {
                    "shots": [
                        {"name": "front_3q", "rel_path": f"{config.shots_subdir}/front_3q.png", "captured": True}
                    ]
                }
                return VisualCaptureExecutionResult(0, False, 1.0, manifest)

            report = capture_vehicle_views(
                zip_path,
                root / "out",
                beamng_info=beamng_info,
                runner=incomplete_runner,
            )

        self.assertFalse(report.captured)
        self.assertEqual(report.status, "failed")
        self.assertTrue(any("driver" in reason for reason in report.failure_reasons))


class ContactSheetTests(unittest.TestCase):
    def test_build_contact_sheet_renders_batch_and_missing_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shots_a = {
                "front_3q": _write_dummy_png(root / "a_f3q.png", (210, 80, 60)),
                "rear_3q": _write_dummy_png(root / "a_r3q.png", (80, 210, 60)),
                "side_profile": _write_dummy_png(root / "a_side.png", (60, 80, 210)),
                "driver": _write_dummy_png(root / "a_drv.png", (210, 210, 60)),
                "driver_steered": _write_dummy_png(root / "a_drv_s.png", (180, 90, 210)),
            }
            shots_b = {
                "front_3q": _write_dummy_png(root / "b_f3q.png", (90, 150, 200)),
                "rear_3q": _write_dummy_png(root / "b_r3q.png", (90, 200, 150)),
                "side_profile": _write_dummy_png(root / "b_side.png", (200, 150, 90)),
                "driver": root / "missing_driver.png",
            }
            entries = [
                ContactSheetVehicleEntry(
                    shots=shots_a,
                    seed="seed-alpha",
                    job_id="job-001",
                    body_type="sedan",
                    style_family="modern_gt",
                    steering_side="LHD",
                    model="synth_a",
                ),
                ContactSheetVehicleEntry(
                    shots=shots_b,
                    seed="seed-beta",
                    job_id="job-002",
                    body_type="van",
                    style_family="utility",
                    steering_side="RHD",
                    model="synth_b",
                ),
            ]
            out_png = build_contact_sheet(entries, root / "sheet.png", tile_size=(320, 180))
            self.assertTrue(out_png.is_file())
            with Image.open(out_png) as img:
                self.assertEqual(img.format, "PNG")
                # 5 columns because entry A has driver_steered
                self.assertGreater(img.width, 320 * 5)
                self.assertGreater(img.height, 180 * 2)


class VisualEvalCliTests(unittest.TestCase):
    def test_cli_inspect_prints_json_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = _write_synthetic_zip(Path(tmp) / "synth.zip")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = visual_main(["inspect", str(zip_path)])
            self.assertEqual(rc, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["model"], "synth_car")
            self.assertTrue(payload["has_driver_camera"])
            self.assertTrue(payload["has_steering_wheel_binding"])


if __name__ == "__main__":
    unittest.main()
