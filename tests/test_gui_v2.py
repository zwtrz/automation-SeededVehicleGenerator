"""Comprehensive automated tests for the redesigned Playable V2 desktop GUI."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from automation_seed.generation_profiles import PLAYABLE_PROFILE
from automation_seed.gui import VehicleGeneratorWindow, friendly_status_message
from automation_seed.ui_prefs import (
    PREFS_FILENAME,
    UiPrefs,
    load_prefs,
    prefs_path,
    save_prefs,
)


class _BaselineFakeService:
    """Mimics baseline JobService.start (no generation_options kwarg)."""

    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.profile = workspace / "automation"
        self.start_calls: list[dict] = []
        self.export_calls: list[dict] = []
        self.report_calls: list[dict] = []
        self.play_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.next_start_result: dict = {
            "job_id": "job-1",
            "status": "complete",
            "phase": "validated",
            "beamng_zip": str(workspace / "vehicle.zip"),
        }

    def start(
        self,
        seed: str,
        *,
        edge_biased: bool = True,
        export: bool = False,
        auto_launch: bool = False,
        runtime_validation: bool = False,
        generation_profile: str = PLAYABLE_PROFILE,
        candidate_index: int = 0,
    ) -> dict:
        self.start_calls.append(
            {
                "seed": seed,
                "export": export,
                "auto_launch": auto_launch,
                "runtime_validation": runtime_validation,
                "generation_profile": generation_profile,
                "thread": threading.current_thread().name,
            }
        )
        return dict(self.next_start_result)

    def status(self, job_id: str) -> dict:
        return {"job_id": job_id, "status": "complete", "phase": "validated"}

    def request_export(
        self, job_id: str, *, auto_launch: bool | None = None, runtime_validation: bool | None = None
    ) -> dict:
        self.export_calls.append(
            {"job_id": job_id, "auto_launch": auto_launch, "runtime_validation": runtime_validation}
        )
        return {
            "job_id": job_id,
            "status": "running",
            "phase": "exporting",
            "vehicle_file": str(self.workspace / "vehicle.car"),
        }

    def report(self, job_id: str, *, reveal: bool = False) -> dict:
        self.report_calls.append({"job_id": job_id, "reveal": reveal})
        return {"job_id": job_id, "design": {"body": "secret-coupe"}, "revealed": reveal}

    def play(self, job_id: str) -> dict:
        self.play_calls.append(job_id)
        return {"pid": 12345, "model": "demo_car"}

    def cancel(self, job_id: str) -> dict:
        self.cancel_calls.append(job_id)
        return {"job_id": job_id, "status": "cancelled", "phase": "cancelled"}


class _V2FakeService(_BaselineFakeService):
    """Mimics Playable V2 JobService.start accepting generation_options."""

    def start(
        self,
        seed: str,
        *,
        edge_biased: bool = True,
        export: bool = False,
        auto_launch: bool = False,
        runtime_validation: bool = False,
        generation_profile: str = PLAYABLE_PROFILE,
        candidate_index: int = 0,
        generation_options: dict | None = None,
        gearing_version: str | None = None,
        replay: dict | None = None,
    ) -> dict:
        res = super().start(
            seed,
            edge_biased=edge_biased,
            export=export,
            auto_launch=auto_launch,
            runtime_validation=runtime_validation,
            generation_profile=generation_profile,
            candidate_index=candidate_index,
        )
        self.start_calls[-1]["generation_options"] = generation_options
        self.start_calls[-1]["gearing_version"] = gearing_version
        self.start_calls[-1]["replay"] = replay
        return res


def _pump_until(root: tk.Tk, predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return
        time.sleep(0.015)
    root.update()
    if not predicate():
        raise AssertionError("Timed out waiting for Tk condition")


class UiPrefsTests(unittest.TestCase):
    def test_missing_file_returns_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = load_prefs(Path(tmp))
            self.assertEqual(prefs.theme, "dark")
            self.assertEqual(prefs.mode, "Verified")
            self.assertTrue(prefs.blind_mode)
            self.assertTrue(prefs.auto_launch)
            self.assertTrue(prefs.interior_enabled)
            self.assertTrue(prefs.morphs_enabled)
            self.assertEqual(prefs.style_family, "auto")
            self.assertEqual(prefs.steering_side, "random")
            self.assertEqual(prefs.accessory_density, "normal")
            self.assertEqual(prefs.max_attempts, 4)
            self.assertEqual(prefs.generation_profile, "playable-v2")

    def test_round_trip_atomic_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            original = UiPrefs(
                theme="light",
                mode="Play",
                auto_launch=False,
                blind_mode=False,
                generation_profile=PLAYABLE_PROFILE,
                style_family="rally",
                interior_enabled=False,
                steering_side="rhd",
                accessory_density="loaded",
                morphs_enabled=False,
                max_attempts=7,
                window_geometry="+120+80",
                manufacturer="Société Nébuleuse",
            )
            saved = save_prefs(ws, original)
            self.assertEqual(saved, ws / PREFS_FILENAME)
            # No leftover temp files
            self.assertEqual([p.name for p in ws.iterdir()], [PREFS_FILENAME])
            loaded = load_prefs(ws)
            self.assertEqual(loaded, original)
            self.assertEqual(loaded.manufacturer, "Société Nébuleuse")
            self.assertEqual(
                loaded.generation_options(),
                {
                    "style_family": "rally",
                    "accessory_density": "loaded",
                    "interior_enabled": False,
                    "steering_side": "rhd",
                    "morphs_enabled": False,
                    "max_attempts": 7,
                },
            )

    def test_corrupt_json_and_invalid_values_fallback_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            prefs_path(ws).write_text("{not valid json", encoding="utf-8")
            self.assertEqual(load_prefs(ws), UiPrefs())

            prefs_path(ws).write_text(
                json.dumps(
                    {
                        "theme": "neon-rainbow",
                        "mode": "Turbo",
                        "max_attempts": 999,
                        "style_family": "invalid",
                        "steering_side": "center",
                        "accessory_density": "extreme",
                        "blind_mode": "yes",
                        "window_geometry": "bad-geom",
                        "seed": "must-be-ignored",
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_prefs(ws)
            self.assertEqual(loaded.theme, "dark")
            self.assertEqual(loaded.mode, "Verified")
            self.assertEqual(loaded.max_attempts, 8)
            self.assertEqual(loaded.style_family, "auto")
            self.assertEqual(loaded.steering_side, "random")
            self.assertEqual(loaded.accessory_density, "normal")
            self.assertTrue(loaded.blind_mode)
            self.assertIsNone(loaded.window_geometry)
            self.assertNotIn("seed", loaded.to_dict())
            self.assertEqual(loaded.manufacturer, "")

    def test_manufacturer_preference_load_trims_display_text_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            prefs_path(ws).write_text(
                json.dumps({"manufacturer": "  Société Nébuleuse  "}), encoding="utf-8"
            )
            self.assertEqual(load_prefs(ws).manufacturer, "Société Nébuleuse")


class FriendlyStatusMappingTests(unittest.TestCase):
    def test_all_real_phases_map_cleanly_without_fake_percentages(self):
        cases = [
            ({"status": "queued", "phase": "queued"}, "Preparing your mystery car...", "active"),
            ({"status": "running", "phase": "generating"}, "Designing the exterior...", "active"),
            ({"status": "running", "phase": "building_interior"}, "Building the interior...", "active"),
            ({"status": "running", "phase": "calculating"}, "Calculating vehicle...", "active"),
            ({"status": "running", "phase": "exporting"}, "Exporting to BeamNG...", "active"),
            ({"status": "running", "phase": "runtime_validating"}, "Checking that it actually drives...", "active"),
            (
                {"status": "running", "phase": "generating", "candidate_index": 2},
                "Trying another configuration...",
                "active",
            ),
            (
                {"status": "complete", "phase": "runtime_validated", "beamng_zip": "car.zip"},
                "Your car is ready!",
                "ready",
            ),
            (
                {"status": "paused", "phase": "importing", "error": {"code": "native_stage", "message": "Lost focus"}},
                "Automation paused or lost focus. Click Resume to continue.",
                "paused",
            ),
            (
                {"status": "failed", "phase": "candidates_exhausted"},
                "Couldn't find a drivable build for this seed. Try another seed.",
                "error",
            ),
        ]
        for payload, expected_msg, expected_tone in cases:
            msg, tone = friendly_status_message(payload)
            self.assertEqual(msg, expected_msg, msg=f"payload={payload}")
            self.assertEqual(tone, expected_tone, msg=f"payload={payload}")
            self.assertNotIn("%", msg)


class DesktopGuiTests(unittest.TestCase):
    def test_inspired_manufacturer_is_trimmed_and_restored_across_windows(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            win.manufacturer_input.set("  Société Nébuleuse  ")
            win._persist_prefs()
            saved = json.loads(prefs_path(self.workspace).read_text(encoding="utf-8"))
            self.assertEqual(saved["manufacturer"], "Société Nébuleuse")
            self.assertEqual(load_prefs(self.workspace).manufacturer, "Société Nébuleuse")
        finally:
            win.close()

        second_root = tk.Tk()
        second_root.withdraw()
        second_win = VehicleGeneratorWindow(second_root, _V2FakeService(self.workspace))
        try:
            self.assertEqual(second_win.input_mode.get(), "Seed")
            self.assertEqual(second_win.brand_row.winfo_manager(), "")
            self.assertEqual(second_win.manufacturer_input.get(), "Société Nébuleuse")
            second_win.input_mode.set("Inspired")
            second_win._update_manufacturer_visibility()
            self.assertEqual(second_win.brand_row.winfo_manager(), "pack")
            self.assertEqual(second_win.manufacturer_input.get(), "Société Nébuleuse")
        finally:
            second_win.close()

    def test_auto_install_only_after_success_and_remember_choice(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            self.assertFalse(win.auto_install.get())
            win.auto_install.set(True)
            win.generation_profile.set("Playable V3 — Experimental")
            win._persist_prefs()
            self.assertTrue(load_prefs(self.workspace).auto_install)
            self.assertEqual(win.snapshot_prefs().generation_profile, "playable-v3")
            with mock.patch.object(win, "install_zip") as install:
                win.show_status(dict(service.next_start_result, status="failed"))
                self.assertEqual(win.install_button.cget("state"), "disabled")
                install.assert_not_called()
                win.show_status(service.next_start_result)
                install.assert_called_once_with(automatic=True)
                self.assertEqual(win.save_button.cget("state"), "normal")
        finally:
            win.close()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._tmp.cleanup()

    def test_default_state_collapsed_advanced_and_blind_mode_on(self):
        service = _BaselineFakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            self.assertFalse(win.advanced_open)
            self.assertFalse(win.details_open)
            self.assertTrue(win.blind.get())
            self.assertEqual(win.generation_profile.get(), "playable-v2")
            self.assertIn("playable-v2", tuple(win._adv_combos[0]["values"]))
            self.assertEqual(win.play_button.cget("state"), "disabled")
            self.assertEqual(win.seed_input.get_seed(), "")

            # Toggle advanced open and closed
            win.toggle_advanced()
            self.assertTrue(win.advanced_open)
            self.assertEqual(win.advanced_button.cget("text"), "▾ Advanced")
            win.toggle_advanced()
            self.assertFalse(win.advanced_open)
            self.assertEqual(win.advanced_button.cget("text"), "▸ Advanced")
        finally:
            win.close()

    def test_non_blocking_executor_and_baseline_service_does_not_receive_generation_options(self):
        service = _BaselineFakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            win.seed_input.set_seed("midnight-express")
            win.generate(export=True)
            _pump_until(self.root, lambda: not win.in_flight and win.job_id == "job-1")

            self.assertEqual(len(service.start_calls), 1)
            call = service.start_calls[0]
            self.assertEqual(call["seed"], "midnight-express")
            self.assertTrue(call["export"])
            self.assertTrue(call["thread"].startswith("gui-job"))
            self.assertNotIn("generation_options", call)

            # Blind mode stays ON: report(reveal=True) must NOT be called automatically
            self.assertEqual(service.report_calls, [])
            self.assertFalse(win.revealed)
            self.assertEqual(win.status_text.get(), "Your car is ready!")
            self.assertEqual(win.play_button.cget("state"), "normal")
        finally:
            win.close()

    def test_v2_service_receives_generation_options_payload(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            win.generation_profile.set("playable-v2")
            win.style_family_label.set("Unrestricted (Cursed)")
            win.accessory_density_label.set("Loaded")
            win.interior_enabled.set(False)
            win.steering_side_label.set("RHD (Right)")
            win.morphs_enabled.set(False)
            win.max_attempts.set("6")
            win.seed_input.set_seed("cursed-seed")

            win.generate(export=True)
            _pump_until(self.root, lambda: not win.in_flight and win.job_id == "job-1")

            self.assertEqual(
                service.start_calls[0]["generation_options"],
                {
                    "style_family": "cursed",
                    "accessory_density": "loaded",
                    "interior_enabled": False,
                    "steering_side": "rhd",
                    "morphs_enabled": False,
                    "max_attempts": 6,
                    "brand_dna_revision": "brand-dna-v3",
                },
            )
        finally:
            win.close()

    def test_inspired_manufacturer_field_is_conditional_and_passed_without_seed_leak(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            self.assertEqual(win.brand_row.winfo_manager(), "")
            win.input_mode.set("Inspired")
            win._update_manufacturer_visibility()
            self.assertEqual(win.brand_row.winfo_manager(), "pack")
            win.generation_profile.set("playable-v3")
            win.assembly.set("Touring 2")
            win.manufacturer_input.set("  Société Nébuleuse  ")
            win.seed_input.set_seed("a strange pickup")
            win.generate(export=False)
            _pump_until(self.root, lambda: not win.in_flight and len(service.start_calls) == 1)

            options = service.start_calls[0]["generation_options"]
            self.assertEqual(options["input_mode"], "inspired-v5")
            self.assertEqual(options["manufacturer"], "Société Nébuleuse")
            self.assertEqual(options["brand_dna_revision"], "brand-dna-v3")

            win.input_mode.set("Seed")
            win._update_manufacturer_visibility()
            self.assertEqual(win.brand_row.winfo_manager(), "")
            win.seed_input.set_seed("Société Nébuleuse")
            win.generate(export=False)
            _pump_until(self.root, lambda: not win.in_flight and len(service.start_calls) == 2)
            seed_options = service.start_calls[1]["generation_options"]
            self.assertNotIn("manufacturer", seed_options)
            self.assertNotIn("input_mode", seed_options)
        finally:
            win.close()

    def test_inspired_manufacturer_validation_stops_before_starting_job(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            win.generation_profile.set("playable-v3")
            win.input_mode.set("Inspired")
            win.manufacturer_input.set("broken\nmanufacturer")
            win.generate(export=False)
            self.assertEqual(service.start_calls, [])
            self.assertEqual(win.status_tone, "error")
            self.assertIn("control", win.status_text.get().lower())
        finally:
            win.close()

    def test_replay_ignores_current_inspired_manufacturer_and_uses_recorded_options(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        replay = {
            "seed": "exact old seed",
            "profile": "playable-v2",
            "options": {"max_attempts": 3},
            "edge": False,
            "attempt": 0,
            "gearing": "optimized-v2",
        }
        try:
            win.input_mode.set("Inspired")
            win.manufacturer_input.set("invalid\nmanufacturer")
            win.generation_profile.set("playable-v3")
            win.assembly.set("Touring 2")
            win.gearing.set("Automatic")
            win.generate(export=False, replay=replay)
            _pump_until(self.root, lambda: not win.in_flight and len(service.start_calls) == 1)

            call = service.start_calls[0]
            self.assertEqual(call["seed"], "exact old seed")
            self.assertEqual(call["generation_profile"], "playable-v2")
            self.assertEqual(call["generation_options"], {"max_attempts": 3})
            self.assertEqual(call["gearing_version"], "optimized-v2")
            self.assertEqual(call["replay"], replay)
        finally:
            win.close()

    def test_non_v2_profiles_do_not_receive_generation_options(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            for idx, profile in enumerate((PLAYABLE_PROFILE, "baseline"), start=1):
                win.generation_profile.set(profile)
                win.seed_input.set_seed(f"seed-{profile}")
                win.generate(export=True)
                _pump_until(self.root, lambda n=idx: not win.in_flight and len(service.start_calls) == n)
                call = service.start_calls[-1]
                self.assertEqual(call["generation_profile"], profile)
                self.assertIsNone(call["generation_options"])
        finally:
            win.close()

    def test_focus_recovery_paused_state_enables_resume(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            win.show_status(
                {
                    "job_id": "job-paused",
                    "status": "paused",
                    "phase": "importing",
                    "vehicle_file": str(self.workspace / "vehicle.car"),
                    "error": {"code": "native_stage", "message": "Automation window lost focus."},
                }
            )
            self.assertTrue(win.is_paused)
            self.assertEqual(win.status_tone, "paused")
            self.assertIn("Resume", win.status_text.get())
            self.assertEqual(win.resume_button.cget("state"), "normal")
            self.assertEqual(win.play_button.cget("state"), "disabled")

            win.resume_current()
            _pump_until(self.root, lambda: len(service.export_calls) == 1)
            self.assertEqual(service.export_calls[0]["job_id"], "job-paused")
        finally:
            win.close()

    def test_play_button_enablement_and_explicit_reveal(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            # .car only -> Play remains disabled
            win.show_status(
                {
                    "job_id": "job-car",
                    "status": "complete",
                    "phase": "serialized",
                    "vehicle_file": str(self.workspace / "vehicle.car"),
                }
            )
            self.assertEqual(win.play_button.cget("state"), "disabled")

            # .zip ready -> Play enabled, blind mode still hides design
            win.show_status(
                {
                    "job_id": "job-zip",
                    "status": "complete",
                    "phase": "runtime_validated",
                    "beamng_zip": str(self.workspace / "vehicle.zip"),
                }
            )
            self.assertEqual(win.play_button.cget("state"), "normal")
            self.assertEqual(service.report_calls, [])

            # Click Play
            win.play_current()
            _pump_until(self.root, lambda: not win.in_flight and len(service.play_calls) == 1)
            self.assertEqual(service.play_calls, ["job-zip"])

            # Explicit Reveal fetches report and opens Details
            win.reveal()
            _pump_until(self.root, lambda: win.revealed)
            self.assertEqual(service.report_calls, [{"job_id": "job-zip", "reveal": True}])
            self.assertTrue(win.details_open)
            self.assertIn("secret-coupe", win.details_text.get("1.0", "end"))
        finally:
            win.close()

    def test_light_dark_toggle_persists_and_copy_info_works(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        try:
            self.assertEqual(win.theme_name, "dark")
            win.toggle_theme()
            self.assertEqual(win.theme_name, "light")
            self.assertEqual(load_prefs(self.workspace).theme, "light")

            win.seed_input.set_seed("alpha-seed")
            win.copy_reproduction_info()
            clip = self.root.clipboard_get()
            parsed = json.loads(clip)
            self.assertEqual(parsed["seed"], "alpha-seed")
            self.assertIn("generation_options", parsed)
        finally:
            win.close()

    def test_clean_shutdown_cancels_timers_and_saves_prefs(self):
        service = _V2FakeService(self.workspace)
        win = VehicleGeneratorWindow(self.root, service)
        win.play_mode.set("Fast")
        win.close()
        self.assertTrue(win.closing)
        self.assertIsNone(win.drain_timer)
        self.assertIsNone(win.poll_timer)
        self.assertEqual(load_prefs(self.workspace).mode, "Fast")


if __name__ == "__main__":
    unittest.main()
