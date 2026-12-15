import unittest
import sqlite3
import tempfile
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from automation_seed.native import (
    Target,
    NativeInterrupted,
    _activate_export,
    _export_activity,
    _open_calculated_trim,
    _compact,
    _export_gate_state,
    _is_designer_summary,
    _matches_label,
    _Window,
    evidence,
)


class CalculatedTrimScreenTests(unittest.TestCase):
    def test_generated_card_resamples_without_relaxing_identity_or_region(self):
        area = (378, 169, 584, 200)
        label = "Mystb247a3af54f8"
        ui = object.__new__(_Window)
        ui.read = AsyncMock(side_effect=[
            [Target(label, 505, 134), Target("Mystb247a3af54f3 - Car", 480, 185)],
            [Target(label + " - Car", 480, 185)],
        ])
        result = asyncio.run(ui.wait(label, timeout=2, area=area, crop=True, scale=3))
        self.assertEqual(result.y, 185)
        self.assertEqual([(c.args[0], c.kwargs["scale"]) for c in ui.read.call_args_list],
                         [(area, 3), (area, 2)])

    def test_exporter_title_and_identity_must_match_in_same_capture(self):
        ui = object.__new__(_Window)
        label = "Mystb247a3af54f8"
        title = Target("Car Exporter", 1150, 91)
        car = Target(label + " Car", 1140, 208)
        ui.read = AsyncMock(side_effect=[[title], [car], [title,car]])
        self.assertTrue(asyncio.run(ui.is_exporter_for(label)))
        self.assertEqual(ui.read.await_count, 3)
        ui.read = AsyncMock(side_effect=[[title], [car], [title, Target("Another Car", 1140, 208)]])
        self.assertFalse(asyncio.run(ui.is_exporter_for(label)))

    def test_already_calculated_vehicle_is_opened_in_car_designer(self):
        class FakeUI:
            def __init__(self):
                self.clicks = []
                self.waits = []

            async def car_manager(self, **kwargs):
                return None

            def search(self, label):
                return None

            def click(self, x, y):
                self.clicks.append((x, y))

            async def wait(self, text, **kwargs):
                self.waits.append((text, kwargs))
                return Target(text, 500, 24)

        ui = FakeUI()
        updates = []
        with patch("automation_seed.native.evidence", return_value={"calculated": True}), \
                patch("automation_seed.native.asyncio.sleep", new=AsyncMock()):
            point = asyncio.run(_open_calculated_trim(
                ui, Path("unused-profile"), "Myst123456789abc", "trim", "variant", updates.append,
            ))

        self.assertIn((630, 710), ui.clicks)
        self.assertEqual(point, (1113, 638))
        self.assertEqual(ui.waits[-1][0], "Export")
        self.assertEqual(ui.waits[-2][0], "Myst123456789abc")
        self.assertEqual(ui.waits[-2][1]["area"], (250, 0, 800, 55))
        self.assertEqual(updates, ["imported", "calculated"])


class DesignerSummaryRecognitionTests(unittest.TestCase):
    def test_recognizes_summary_without_generated_label(self):
        self.assertTrue(_is_designer_summary([
            Target("Car Engine Suggestions", 675, 118),
            Target("Mystf23059889bef", 500, 16),
        ]))

    def test_ignores_other_screens(self):
        self.assertFalse(_is_designer_summary([
            Target("Car Manager", 640, 104),
            Target("Engine Suggestions", 100, 330),
        ]))

    def test_rejects_unexpected_header_position(self):
        self.assertFalse(_is_designer_summary([Target("Car Engine Suggestions", 675, 182)]))


class GeneratedLabelMatchingTests(unittest.TestCase):
    def test_allows_an_initial_missed_by_ocr(self):
        self.assertTrue(_matches_label("myst047a0545406f", _compact("yst047a0545406f-car")))

    def test_keeps_hex_confusion_bounded_to_the_generated_suffix(self):
        self.assertTrue(_matches_label("myst19e7569961fb", _compact("myst19e7S69961fb-car")))
        self.assertFalse(_matches_label("myst19e7569961fb", _compact("other19e7S69961fb-car")))


class ExportGateRecognitionTests(unittest.TestCase):
    def test_recognizes_disabled_exporter_tooltip_as_completion_block(self):
        self.assertEqual(
            _export_gate_state(
                [Target("Complete the car & engine to export", 640, 640)],
                "mystbff6c9f72a2f",
            ),
            ("blocked", "Complete the car & engine to export"),
        )

    def test_requires_the_selected_vehicle_in_the_open_exporter(self):
        self.assertEqual(
            _export_gate_state(
                [
                    Target("Car Exporter", 1150, 96),
                    Target("myst19e7569961fb Car", 1150, 210),
                ],
                "myst19e7569961fb",
            ),
            ("available", None),
        )

    def test_calculation_screen_alone_does_not_prove_export_readiness(self):
        self.assertEqual(
            _export_gate_state([Target("Car Engine Suggestions", 670, 118)], "myst123456789abc"),
            ("unknown", None),
        )


class ExportRecoveryTests(unittest.TestCase):
    label = "Mystb247a3af54f8"
    designer = (1113, 638)
    final = (1181, 608)
    caption = (1142, 235)
    exporter = [Target("Car Exporter", 1150, 92), Target(label + " Car", 1140, 208)]
    summary = [Target("Car Engine Suggestions", 675, 118), Target("Export", 1145, 600)]
    progress = [Target("Export Status", 640, 290)]

    def setUp(self):
        self.ui = object.__new__(_Window)
        self.ui.guard = Mock()
        self.ui.park_cursor = Mock()
        self.ui.click = Mock()
        self.ui.is_exporter_for = AsyncMock(return_value=False)
        self.clock = 0
        self.activity = (False, None)
        self.selected = self.label
        self.frame = self.exporter

        async def read(area=None, **kwargs):
            if not area:
                return self.frame
            return {
                0: [Target(self.selected, 500, 24)],
                169: [Target(self.selected, 470, 184)],
                222: [Target("Mod Name", *self.caption)],
                245: [Target("Camso " + self.selected + " Car", 1140, 258)],
                575: [Target("Export Car", *self.final)],
            }[area[1]]

        self.ui.read = read

    def activate(self, entry=None):
        async def advance(seconds):
            self.clock += seconds

        with patch("automation_seed.native.asyncio.sleep", new=advance), \
                patch("automation_seed.native.monotonic", side_effect=lambda: self.clock), \
                patch("automation_seed.native._export_activity", side_effect=lambda path: self.activity):
            return asyncio.run(_activate_export(self.ui, self.label, Path("expected.zip"), entry))

    def clicks(self):
        return [call.args for call in self.ui.click.call_args_list]

    def test_entry_reacquires_selected_car_and_neutral_heading(self):
        for frame, entry, title in [(self.summary, self.designer, (675, 118)),
                                    ([Target("Car Manager", 640, 103)], (835, 657), (640, 103))]:
            self.frame = frame
            self.ui.click.reset_mock()

            def click(*point, before_press):
                before_press()
                if self.ui.click.call_count == 3:
                    self.frame = self.exporter

            self.ui.click.side_effect = click
            self.assertEqual(self.activate(entry).state, "available")
            self.assertEqual(self.clicks(), [entry, title, entry])

    def test_already_open_or_disabled_never_clicks(self):
        self.assertEqual(self.activate(self.designer).state, "available")
        self.frame = [Target("Complete the car and engine to export", 640, 640)]
        self.assertEqual(self.activate(self.designer).state, "blocked")
        self.ui.click.assert_not_called()

    def test_final_click_recovers_once_then_latches_progress(self):
        def click(*point, before_press):
            if self.ui.click.call_count == 3:
                self.frame = self.progress

        self.ui.click.side_effect = click
        self.assertEqual(self.activate().state, "started")
        self.assertEqual(self.clicks(), [self.final, self.caption, self.final])
        self.assertGreater(self.clock, 4)

    def test_bounded_ignored_clicks_pause_same_car(self):
        with self.assertRaisesRegex(NativeInterrupted, "3 clicks"):
            self.activate()
        self.assertEqual(self.clicks(), [self.final, self.caption, self.final, self.caption, self.final])

    def test_wrong_tab_modal_or_wrong_vehicle_never_clicks(self):
        for frame in ([Target("Engine Suggestions", 640, 118)],
                      self.summary + [Target("Confirm", 700, 460)], self.summary):
            self.frame = frame
            self.selected = "Mystb247a3af54f9"
            with self.assertRaises(NativeInterrupted):
                self.activate(self.designer)
        self.ui.click.assert_not_called()

    def test_changed_id_after_neutral_cannot_retrigger(self):
        def click(*point, before_press):
            if point == self.caption:
                self.frame = [self.exporter[0], Target("Mystb247a3af54f9 Car", 1140, 208)]

        self.ui.click.side_effect = click
        with self.assertRaises(NativeInterrupted):
            self.activate()
        self.assertEqual(self.clicks(), [self.final, self.caption])

    def test_log_or_temp_file_precedes_progress_dialog(self):
        for change in ((False, (1, 100, 42)), (True, None)):
            self.activity = (False, None)
            self.ui.click.reset_mock()
            self.ui.click.side_effect = lambda *a, **kw: setattr(self, "activity", change)
            self.assertEqual(self.activate().state, "started")
            self.assertEqual(self.clicks(), [self.final])

    def test_collision_checks_are_specific_to_expected_output(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", LOCALAPPDATA=tmp):
            output = Path(tmp) / "expected.zip"
            (Path(tmp) / "other.zip.tmp").touch()
            self.assertFalse(_export_activity(output)[0])
            output.with_suffix(".zip.tmp").touch()
            self.assertTrue(_export_activity(output)[0])

    def test_loss_of_focus_during_neutral_stops_retry(self):
        self.ui.click.side_effect = [None, NativeInterrupted("focus")]
        with self.assertRaisesRegex(NativeInterrupted, "focus"):
            self.activate()
        self.assertEqual(self.clicks(), [self.final, self.caption])


class PointerGuardTests(unittest.TestCase):
    def test_rechecks_window_pid_escape_and_cancellation_after_move(self):
        for change in ("hwnd", "pid", "cancel", "escape", "overlay", "cursor"):
            ui = object.__new__(_Window)
            ui.gui, ui.api, ui.con = Mock(), Mock(), Mock()
            ui.hwnd, ui.pid = 11, 22
            ui.gui.GetForegroundWindow.return_value = ui.gui.WindowFromPoint.return_value = 11
            ui.window_pid = Mock(return_value=(0, 22))
            ui.cancel = Mock(return_value=False)
            ui.api.GetAsyncKeyState.return_value = 0
            ui.gui.GetClientRect.return_value = 0, 0, 1280, 800
            ui.gui.ClientToScreen.side_effect = lambda hwnd, p: (p[0] + 50, p[1] + 60)
            ui.api.GetCursorPos.return_value = (150, 160)

            def move(point):
                self.assertEqual(point, (150, 160))
                if change == "hwnd":
                    ui.gui.GetForegroundWindow.return_value = 12
                elif change == "pid":
                    ui.window_pid.return_value = (0, 23)
                elif change == "cancel":
                    ui.cancel.return_value = True
                elif change == "escape":
                    ui.api.GetAsyncKeyState.return_value = -1
                elif change == "overlay":
                    ui.gui.WindowFromPoint.return_value = 12
                else:
                    ui.api.GetCursorPos.return_value = (151, 160)

            ui.api.SetCursorPos.side_effect = move
            with patch("automation_seed.native.sleep"), self.assertRaises(NativeInterrupted):
                ui.click(100, 100)
            ui.api.mouse_event.assert_not_called()


class NativeResultEvidenceTests(unittest.TestCase):
    def test_numeric_calculation_rows_do_not_imply_valid_reliability(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            user_data = profile / "Saved/UserData"
            user_data.mkdir(parents=True)
            db = user_data / "Sandbox_241218.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                "CREATE TABLE Trims (UID TEXT, VUID TEXT);"
                "CREATE TABLE EngineResults (UID TEXT, PeakPower REAL, PeakTorque REAL, "
                "MaxRPM REAL, ReliabilityPostEngineering REAL, MTTF REAL);"
                "CREATE TABLE TrimResults (UID TEXT, Weight REAL, Reliability REAL, HundredTime REAL);"
            )
            conn.execute("INSERT INTO Trims VALUES (?, ?)", ("trim", "variant"))
            conn.execute(
                "INSERT INTO EngineResults VALUES (?, ?, ?, ?, ?, ?)",
                ("variant", 75.0, 190.0, 6400.0, 0.0, 0.0),
            )
            conn.execute(
                "INSERT INTO TrimResults VALUES (?, ?, ?, ?)",
                ("trim", 1272.0, 0.0, None),
            )
            conn.commit()
            conn.close()
            observed = evidence(profile, "trim", "variant")
        self.assertTrue(observed["calculated"])
        self.assertFalse(observed["engine_result_valid"])
        self.assertFalse(observed["vehicle_result_valid"])
        self.assertEqual(observed["engine_mttf"], 0.0)
        self.assertIsNone(observed["hundred_time_s"])


if __name__ == "__main__":
    unittest.main()
