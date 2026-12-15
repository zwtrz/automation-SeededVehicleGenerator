"""Native stage evidence and bounded desktop integration for build 25030173."""

import asyncio
from contextlib import closing
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from .child import launch_child
from time import monotonic, sleep

from .environment import AUTOMATION, steam_paths


class NativeError(RuntimeError):
    pass


class NativeVehicleIncomplete(NativeError):
    """The identified vehicle calculated but Automation rejected completion."""


class NativeInterrupted(NativeError):
    pass


def profile_ready(profile: Path) -> bool:
    log = profile / "Saved/Logs/AutomationGame.log"
    if not log.is_file():
        return False
    expected = (profile / "Saved/UserData").resolve().as_posix().casefold()
    with log.open("rb") as handle:
        prefix = handle.read(512 * 1024).decode("utf-8", "replace")
    return any(match.strip().casefold() == expected for match in
               re.findall(r"CamsoFileSystemLog: User Path: (.+)", prefix))


def evidence(profile: Path, trim_uid: str, variant_uid: str) -> dict:
    db = profile / "Saved/UserData/Sandbox_241218.db"
    if not db.is_file() or not any((trim_uid, variant_uid)):
        return {}
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as conn:
            trim = conn.execute("SELECT VUID FROM Trims WHERE UID=?", (trim_uid,)).fetchone()
            if not trim or trim[0] != variant_uid:
                return {}
            dimensions = {}
            try:
                from .dotcar import parse
                length, width, height, body = conn.execute(
                    "SELECT FootPrintLength, FootPrintWidth, Height, CAST(BodyVariant AS BLOB) FROM Trims WHERE UID=?",
                    (trim_uid,),
                ).fetchone()
                measures = (length, width, height, parse(body).get("WheelBase"))
                if all(isinstance(n, (float, int)) and math.isfinite(n) and n > 0 for n in measures):
                    dimensions["sandbox_dimensions_mm"] = dict(zip(
                        ("length", "width", "height", "wheelbase"), (round(n*10, 1) for n in measures)
                    ))
            except (sqlite3.OperationalError, ValueError, TypeError):
                # Older schemas may lack footprint columns. Preserve calculation evidence.
                pass
            result = conn.execute(
                "SELECT PeakPower, PeakTorque, MaxRPM, ReliabilityPostEngineering, MTTF "
                "FROM EngineResults WHERE UID=?",
                (variant_uid,),
            ).fetchone()
            physics = conn.execute(
                "SELECT Weight, Reliability, HundredTime FROM TrimResults WHERE UID=?", (trim_uid,)
            ).fetchone()
    except sqlite3.OperationalError:
        return {}
    # Calculation rows can exist even when Automation's own post-engineering
    # reliability result is zero. Keep row presence separate from usable results.
    calculated = bool(result and physics and all(
        isinstance(v, (int, float)) and math.isfinite(v) and v > 0
        for v in (*result[:3], physics[0])
    ))
    engine_result_valid = bool(result and all(
        isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in result[3:5]
    ))
    vehicle_result_valid = bool(
        physics and isinstance(physics[1], (int, float))
        and math.isfinite(physics[1]) and physics[1] > 0
    )
    return {"imported": True, "calculated": calculated, **dimensions,
            "engine_result_valid": engine_result_valid,
            "vehicle_result_valid": vehicle_result_valid,
            **({"peak_power_kw": result[0], "peak_torque_nm": result[1],
                "max_rpm": result[2], "weight_kg": physics[0],
                "engine_reliability_post_engineering": result[3], "engine_mttf": result[4],
                "vehicle_reliability": physics[1], "hundred_time_s": physics[2]}
              if result and physics else {})}


def beam_mods() -> Path:
    local = Path(os.environ["LOCALAPPDATA"])
    override = os.environ.get("AUTOMATION_SEED_BEAM_MODS")
    if override:
        return Path(override).resolve()
    return local / "BeamNG/BeamNG.drive/current/mods"


def _game_processes() -> dict[int, str]:
    import pythoncom
    import win32com.client

    def inspect() -> dict[int, str]:
        wmi = win32com.client.GetObject("winmgmts:")
        processes = wmi.ExecQuery(
            "SELECT ProcessId, CommandLine FROM Win32_Process "
            "WHERE Name = 'AutomationGame-Win64-Shipping.exe'"
        )
        return {process.ProcessId: process.CommandLine or "" for process in processes}

    pythoncom.CoInitialize()
    try:
        return inspect()
    finally:
        pythoncom.CoUninitialize()


def _windows_for(profile: Path) -> list[int]:
    import win32api
    import win32gui
    import win32process

    prefix = "-userdir="
    wanted = {
        pid for pid, command in _game_processes().items() if command
        and any(arg.casefold().startswith(prefix) and Path(arg[len(prefix):]).resolve() == profile.resolve()
                for arg in win32api.CommandLineToArgv(command)[1:])
    }
    windows = []
    def visitor(window, _):
        if (win32gui.IsWindowVisible(window)
                and win32gui.GetWindowText(window).strip() == "Automation"
                and win32process.GetWindowThreadProcessId(window)[1] in wanted):
            windows.append(window)
        return True
    win32gui.EnumWindows(visitor, None)
    return windows


def game_status(profile: Path) -> dict:
    if os.name != "nt":
        return {"running": False, "profile_verified": False}
    windows = _windows_for(profile)
    return {"running": len(windows) == 1, "profile_verified": profile_ready(profile)}


def launch(profile: Path, executable: Path) -> int:
    if _game_processes():
        raise NativeError("Close the running Automation session before launching a new isolated profile.")
    steam = next((root / "steam.exe" for root in steam_paths() if (root / "steam.exe").is_file()), None)
    if steam is None or not executable.is_file():
        raise NativeError("The Steam client or Automation executable was not found.")
    profile.mkdir(parents=True, exist_ok=True)
    options = [str(steam), "-applaunch", AUTOMATION, f"-UserDir={profile}", "-windowed", "-ResX=1280", "-ResY=800"]
    return launch_child(options, cwd=steam.parent).pid


def ocr_available() -> bool:
    if os.name != "nt":
        return False
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    return OcrEngine.try_create_from_language(Language("en-US")) is not None


@dataclass(frozen=True)
class Target:
    text: str
    x: int
    y: int


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


_LABEL_OCR_FOLD = str.maketrans({"o": "0", "i": "1", "l": "1", "s": "5", "g": "6", "b": "8"})


def _matches_label(expected: str, actual: str) -> bool:
    if expected in actual:
        return True
    # Only the generated label's hex suffix can use OCR substitutions.
    match = re.fullmatch(r"(.*myst)([0-9a-f]{12})(.*)", expected)
    if match is None:
        return False
    prefix, identity, suffix = match.groups()
    normalized = identity.translate(_LABEL_OCR_FOLD)
    prefixes = (prefix, prefix[1:]) if prefix == "myst" else (prefix,)
    return any(candidate.translate(_LABEL_OCR_FOLD) == normalized
               for lead in prefixes
               for candidate in re.findall(re.escape(lead) + r"([a-z0-9]{12})" + re.escape(suffix), actual))


def _is_designer_summary(lines: list[Target]) -> bool:
    """Recognize the calculated Designer summary independently of OCR on its generated name."""
    return any(_compact(line.text) == "carenginesuggestions" and 90 < line.y < 150 for line in lines)


def _export_gate_state(lines: list[Target], label: str) -> tuple[str, str | None]:
    """Classify observed export readiness without inferring it from result rows."""
    compact_lines = [(_compact(line.text), line.text) for line in lines]
    for compact, original in compact_lines:
        if "complete" in compact and "engine" in compact and "export" in compact:
            return "blocked", original
    exporter = any("carexporter" in compact and line.y < 120 and line.x > 1038
                   for line, (compact, _) in zip(lines, compact_lines))
    vehicle_name = _compact(f"{label} Car")
    named = any(1038 < line.x < 1270 and 186 < line.y < 224 and _matches_label(vehicle_name, compact)
                for line, (compact, _) in zip(lines, compact_lines))
    if exporter and named:
        return "available", None
    return "unknown", None


class _Window:
    def __init__(self, profile: Path, cancel) -> None:
        import win32api
        import win32con
        import win32gui
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        handles = _windows_for(profile)
        if not profile_ready(profile) or len(handles) != 1:
            raise NativeError("Launch the verified isolated Automation profile before exporting.")
        self.hwnd = handles[0]
        import win32process
        self.window_pid = win32process.GetWindowThreadProcessId
        self.pid = self.window_pid(self.hwnd)[1]
        self.api, self.con, self.gui = win32api, win32con, win32gui
        self.cancel = cancel
        self.ocr = OcrEngine.try_create_from_language(Language("en-US"))
        if self.ocr is None:
            raise NativeError("Windows English (United States) OCR is unavailable.")

    async def await_foreground(self, *, timeout: float = 120.0) -> None:
        """Wait without stealing focus after the user explicitly requested native work."""
        deadline = monotonic() + timeout
        while self.gui.GetForegroundWindow() != self.hwnd:
            if self.cancel():
                raise NativeInterrupted("Native automation paused before input; cancellation was requested.")
            if monotonic() >= deadline:
                raise NativeInterrupted(
                    "Native export is queued. Bring the isolated Automation window forward, then resume."
                )
            await asyncio.sleep(0.25)

    def guard(self) -> None:
        if (self.gui.GetForegroundWindow() != self.hwnd
                or self.window_pid(self.hwnd)[1] != self.pid):
            raise NativeInterrupted("The isolated Automation window lost focus. Bring it forward before resuming.")
        if self.cancel() or self.api.GetAsyncKeyState(self.con.VK_ESCAPE) < 0:
            raise NativeInterrupted("Native automation paused by cancellation or Escape.")

    def bounds(self) -> tuple[int, int, int, int]:
        left, top, right, bottom = self.gui.GetClientRect(self.hwnd)
        x, y = self.gui.ClientToScreen(self.hwnd, (left, top))
        width, height = right - left, bottom - top
        if (width, height) != (1280, 800):
            raise NativeError(f"Native automation requires a 1280×800 Automation client area, found {width}×{height}.")
        if self.gui.ClientToScreen(self.hwnd, (right, bottom)) != (x + width, y + height):
            raise NativeInterrupted("Automation client coordinates changed scale.")
        return x, y, x + width, y + height

    async def read(self, area: tuple[int, int, int, int] | None = None, *, scale: int = 1) -> list[Target]:
        from PIL import Image, ImageGrab
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap

        self.guard()
        left, top, right, bottom = self.bounds()
        x, y = (area[0], area[1]) if area else (0, 0)
        capture = (left + x, top + y, left + area[2], top + area[3]) if area else (left, top, right, bottom)
        frame = ImageGrab.grab(bbox=capture, all_screens=True)
        if frame.size != (capture[2] - capture[0], capture[3] - capture[1]):
            raise NativeInterrupted("Automation screen capture differs from its client coordinates.")
        if scale != 1:
            frame = frame.resize((frame.width * scale, frame.height * scale), Image.Resampling.BICUBIC)
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            frame.convert("RGBA").tobytes("raw", "BGRA"), BitmapPixelFormat.BGRA8,
            frame.width, frame.height, BitmapAlphaMode.IGNORE,
        )
        try:
            result = await asyncio.wait_for(self.ocr.recognize_async(bitmap), timeout=5)
            self.guard()
            if self.bounds() != (left, top, right, bottom):
                raise NativeInterrupted("Automation moved during screen recognition.")
            lines = []
            for line in result.lines:
                words = line.words
                if not words:
                    continue
                first, last = words[0].bounding_rect, words[-1].bounding_rect
                lines.append(Target(line.text, x + round((first.x + last.x + last.width) / (2 * scale)),
                                    y + round((first.y + first.height / 2) / scale)))
            return lines
        finally:
            bitmap.close()

    async def wait(self, key: str, *, timeout: float, area=(0, 0, 1280, 800), crop: bool = False,
                   scale: int = 1) -> Target:
        match = _compact(key)
        limit = monotonic() + timeout
        # Re-reading the same small header at the same scale produces the
        # same OCR error. Vary its sampling while keeping the label and ROI.
        generated = crop and bool(re.fullmatch(r"(?:camso)?myst[0-9a-f]{12}(?:car)?", match))
        scales = tuple(dict.fromkeys((scale, 2, 3, 4, 1))) if generated else (
            (scale, 1) if crop and scale != 1 else (1,))
        while monotonic() < limit:
            for capture_scale in scales:
                if capture_scale != 1:
                    lines = await self.read(area, scale=capture_scale)
                else:
                    lines = await self.read(area if crop and (scale == 1 or generated) else None)
                for line in lines:
                    if (area[0] <= line.x <= area[2] and area[1] <= line.y <= area[3]
                            and _matches_label(match, _compact(line.text))):
                        return line
            await asyncio.sleep(0.5)
        raise NativeError(f"Timed out waiting for the Automation screen or control {key!r}.")

    async def is_exporter_for(self, label: str) -> bool:
        for scale in (2, 3, 4):
            lines = await self.read((1038, 75, 1270, 235), scale=scale)
            if (any(_compact(line.text) == "carexporter" and line.y < 120 for line in lines)
                    and any(186 < line.y < 224 and _matches_label(_compact(f"{label} Car"), _compact(line.text))
                            for line in lines)):
                return True
        return False

    async def car_manager(self, *, timeout: float = 40, recovery_label: str | None = None) -> None:
        limit = monotonic() + timeout
        opened = False
        closed_designer = False
        next_menu_click = 0.0
        while monotonic() < limit:
            lines = await self.read()
            # Only dismiss the two known dialogs produced by this transaction.
            if any(_compact(line.text) == "exportstatus" and 300 < line.x < 980 for line in lines):
                if any("exportfinished" in _compact(line.text) for line in lines):
                    confirm = next((line for line in lines if _compact(line.text) == "confirm"
                                    and 675 < line.x < 980 and 380 < line.y < 550), None)
                    if confirm:
                        self.click(confirm.x, confirm.y)
            elif any(_compact(line.text) == "carimport" and 300 < line.x < 925
                   for line in lines):
                # The pointer's glow can completely hide "Close" from OCR.
                # The centered import dialog has a stable button at this fixed resolution.
                self.click(822, 542)
                self.park_cursor()
            elif any("carmanager" in _compact(line.text) and 295 < line.x < 1050
                     and 75 < line.y < 135 for line in lines):
                return
            elif any("carexporter" in _compact(line.text) and line.x > 1038
                     and 75 < line.y < 120 for line in lines):
                back = next((line for line in lines if _compact(line.text) == "back"
                             and line.x > 1038 and 715 < line.y < 800), None)
                if back:
                    self.click(back.x, back.y)
            elif not closed_designer and _is_designer_summary(lines):
                # A previous run can stop on its calculated summary page. Its header is a
                # more stable identifier than OCR of the generated name and hex suffix.
                self.click(1265, 14)
                closed_designer = True
            elif not opened or monotonic() >= next_menu_click:
                designer = next((line for line in lines if "cardesigner" in _compact(line.text)
                                 and line.x < 240 and 300 < line.y < 410), None)
                if designer:
                    self.click(designer.x, designer.y)
                    opened = True
                    next_menu_click = monotonic() + 4
            await asyncio.sleep(0.5)
        raise NativeError("Timed out waiting for the Automation Car Manager.")

    def _move(self, x: int, y: int) -> None:
        self.guard()
        left, top, _, _ = self.bounds()
        point = (left + x, top + y)
        if (self.gui.ClientToScreen(self.hwnd, (x, y)) != point
                or self.gui.WindowFromPoint(point) != self.hwnd):
            raise NativeInterrupted("Another window covers the Automation control point.")
        if self.api.GetAsyncKeyState(self.con.VK_LBUTTON) < 0:
            raise NativeInterrupted("Left button is held. Release it before resuming Automation.")
        self.api.SetCursorPos(point)
        sleep(0.08)
        self.guard()
        if (self.api.GetCursorPos() != point or self.bounds()[:2] != (left, top)
                or self.gui.WindowFromPoint(point) != self.hwnd
                or self.api.GetAsyncKeyState(self.con.VK_LBUTTON) < 0):
            raise NativeInterrupted("Automation pointer, window or button state changed during movement.")

    def click(self, x: int, y: int, *, before_press=None) -> None:
        self._move(x, y)
        if before_press:
            before_press()
        self.guard()
        self.api.mouse_event(self.con.MOUSEEVENTF_LEFTDOWN, 0, 0)
        try:
            sleep(0.08)
        finally:
            self.api.mouse_event(self.con.MOUSEEVENTF_LEFTUP, 0, 0)
        self.guard()

    def park_cursor(self) -> None:
        self._move(654, 52)

    def search(self, label: str) -> None:
        self.replace_text(620, 134, label)

    def replace_text(self, x: int, y: int, value: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9 ]+", value):
            raise NativeError("The generated Automation control text contains unsupported characters.")
        self.click(x, y)
        sleep(0.15)
        up = self.con.KEYEVENTF_KEYUP
        self.guard()
        self.api.keybd_event(self.con.VK_CONTROL, 0, 0, 0)
        try:
            self._key(ord("A"))
        finally:
            self.api.keybd_event(self.con.VK_CONTROL, 0, up, 0)
        self._key(self.con.VK_BACK)
        for key in value.upper():
            self._key(ord(key))

    def _key(self, key: int) -> None:
        self.guard()
        self.api.keybd_event(key, 0, 0, 0)
        try:
            sleep(0.035)
        finally:
            self.api.keybd_event(key, 0, self.con.KEYEVENTF_KEYUP, 0)
        sleep(0.03)


async def _open_calculated_trim(ui: _Window, profile: Path, label: str, trim_uid: str, variant_uid: str, update) -> tuple[int, int]:
    await ui.car_manager(recovery_label=label)
    current = evidence(profile, trim_uid, variant_uid)
    if not current:
        await ui.wait("Engine Designer", timeout=20, area=(0, 300, 240, 475), crop=True)
        # Leaving and re-entering Car Manager runs the game's import scan.
        ui.click(140, 415)
        await ui.wait("Engine Manager", timeout=25, area=(240, 75, 1250, 130))
        await ui.wait("Car Designer", timeout=5, area=(0, 300, 240, 420), crop=True)
        ui.click(140, 360)
        # The import dialog also says "imported with warnings" on this build.
        # The database, rather than the dialog wording, determines import success.
        await ui.car_manager(timeout=60)
        if not evidence(profile, trim_uid, variant_uid):
            raise NativeError("Sandbox did not save the expected car and engine. Check the import dialog or game log.")
    update("imported")
    await ui.car_manager()
    ui.search(label)
    # The card title sits over the thumbnail and can be too small for OCR in a 220×36 crop.
    # Keep the filtered-result check, but give OCR the full card header and surrounding contrast.
    await ui.wait(label, timeout=45, area=(378, 169, 584, 200), crop=True, scale=3)
    ui.click(470, 241)
    await asyncio.sleep(0.75)
    if not evidence(profile, trim_uid, variant_uid).get("calculated"):
        ui.click(630, 710)
        # The tab label is tiny and adjacent to year tags; OCR needs a wider header strip.
        await ui.wait(label, timeout=55, area=(250, 0, 800, 55), crop=True, scale=2)
        limit = monotonic() + 35
        while not evidence(profile, trim_uid, variant_uid).get("calculated"):
            ui.guard()
            if monotonic() >= limit:
                raise NativeError("Native engine and trim result rows did not report finite calculated values.")
            await asyncio.sleep(0.4)
        ui.click(1265, 14)
        await ui.car_manager()
        ui.search(label)
        await ui.wait(label, timeout=45, area=(378, 169, 584, 200), crop=True, scale=3)
        ui.click(470, 241)
        export_point = (835, 657)  # selected trim in Car Manager
    else:
        # The selected thumbnail remains in Car Manager when the database
        # already has calculation rows. Open Car Designer explicitly before
        # drive_native clicks the exporter control; otherwise that click lands
        # on an unrelated Car Manager icon and is reported as an export-gate
        # failure even though the vehicle is natively complete.
        ui.click(630, 710)
        await ui.wait(label, timeout=55, area=(250, 0, 800, 55), crop=True, scale=2)
        if not evidence(profile, trim_uid, variant_uid).get("calculated"):
            raise NativeError("The calculated vehicle did not remain available after opening Car Designer.")
        await ui.wait("Export", timeout=20, area=(1080, 575, 1210, 614), crop=True, scale=2)
        export_point = (1113, 638)  # sharing icon below Export on Designer summary
    update("calculated")
    return export_point


def _export_notice(lines: list[Target]) -> str | None:
    center = [_compact(line.text) for line in lines if 300 < line.x < 980 and 180 < line.y < 590]
    if any("exportfinished" in text for text in center):
        return "finished"
    if any(text.startswith(("overwrite", "areyousure", "exportfailed"))
           for text in center):
        return "modal"
    if any(text.startswith(("exportstatus", "exporting", "exportprogress")) for text in center):
        return "started"
    if any(text in ("confirm", "cancel", "ok", "yes", "no", "close", "warning", "error")
           for text in center):
        return "modal"
    return None


def _export_activity(output: Path) -> tuple:
    # The exporter writes BeginExport before the progress UI or ZIP may be visible.
    # A log change suppresses retries. It never proves completion for this ID.
    log = Path(os.environ["LOCALAPPDATA"]) / "AutomationGame/Saved/Logs/BeamNGExporter.log"
    try:
        stat = log.stat()
        stamp = stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        stamp = None
    return (any(os.path.lexists(path) for path in
                (output, output.with_suffix(".tmp"), output.with_suffix(".zip.tmp"))), stamp)


@dataclass(frozen=True)
class _ExportScreen:
    state: str
    button: tuple[int, int] | None = None
    caption: tuple[int, int] | None = None
    reason: str | None = None


async def _export_screen(ui: _Window, label: str, entry: tuple[int, int] | None) -> _ExportScreen:
    lines = await ui.read()
    notice = _export_notice(lines)
    if notice:
        return _ExportScreen(notice)
    gate, reason = _export_gate_state(lines, label)
    if gate == "blocked":
        return _ExportScreen(gate, reason=reason)
    if gate == "available" or await ui.is_exporter_for(label):
        if entry:
            return _ExportScreen("available")
        # Use the same static Mod Name caption as the normal text-field defocus.
        caption = await ui.read((1046, 222, 1255, 246), scale=2)
        name = next((t for t in caption if _compact(t.text) == "modname"), None)
        if name:
            field = (1046, 245, 1255, 273)
            for scale in (3, 2, 4, 1):
                if any(_matches_label(_compact(f"Camso {label} Car"), _compact(t.text))
                       for t in await ui.read(field, scale=scale)):
                    break
            else:
                return _ExportScreen("unverified mod name")
            for scale in (2, 1, 3):
                button = next((t for t in await ui.read((1096, 575, 1268, 635), scale=scale)
                               if "exportcar" in _compact(t.text)), None)
                if button:
                    return _ExportScreen("ready", (button.x, button.y), (name.x, name.y))
            # Legacy layout fallback is only usable on the first attempt.
            if any("openfolder" in _compact(t.text)
                   for t in await ui.read((1096, 635, 1268, 679), scale=2)):
                return _ExportScreen("legacy", (1181, 608))
    elif entry:
        designer = entry == (1113, 638)
        # Only click the static page title on recovery, never the card or a design control.
        heading = "carenginesuggestions" if designer else "carmanager"
        title = next((t for t in lines if _compact(t.text) == heading
                      and 295 < t.x < 1050 and 75 < t.y < 150), None)
        if title:
            area = (250, 0, 800, 55) if designer else (378, 169, 584, 200)
            for scale in (3, 2, 4, 1):
                if any(_matches_label(_compact(label), _compact(t.text))
                       for t in await ui.read(area, scale=scale)):
                    break
            else:
                return _ExportScreen("unverified vehicle")
            if designer and not (any("export" in _compact(t.text) and 1080 < t.x < 1210
                                     and 575 < t.y < 614 for t in lines)
                                 or any("export" in _compact(t.text)
                                        for t in await ui.read((1080, 575, 1210, 614), scale=2))):
                return _ExportScreen("missing Export heading")
            return _ExportScreen("ready", entry, (title.x, title.y))
    return _ExportScreen("unrecognized screen")


async def _activate_export(ui: _Window, label: str, output: Path,
                           entry: tuple[int, int] | None = None) -> _ExportScreen:
    """Require an unchanged screen through a grace period and a fresh read after defocus."""
    baseline = _export_activity(output)
    if baseline[0]:
        raise NativeInterrupted("The expected native ZIP or temporary output already exists.")
    action = "Open exporter" if entry else "Export Car"

    def require_idle():
        if _export_activity(output) != baseline:
            raise NativeInterrupted(f"{action} paused because native exporter files changed during movement.")

    attempts = 0
    deadline = monotonic() + 15
    retry_at = 0.0
    neutral = False
    stable = 0
    while True:
        ui.guard()
        screen = await _export_screen(ui, label, entry)
        ui.guard()
        if _export_activity(output) != baseline:
            if not entry and attempts:
                return _ExportScreen("started")
            raise NativeInterrupted(f"{action} paused because native exporter files changed.")
        if screen.state in ("blocked", "available"):
            return screen
        if not entry and attempts and screen.state in ("started", "finished"):
            return screen
        now = monotonic()
        if screen.state in ("modal", "started", "finished") or now >= deadline:
            raise NativeInterrupted(f"{action} paused after {attempts} clicks. Last state was {screen.state}.")
        if screen.state != "ready" and not (screen.state == "legacy" and not attempts):
            stable = 0
        elif attempts and not neutral:
            stable += 1
            if now >= retry_at and stable >= 2:
                if attempts >= 3:
                    raise NativeInterrupted(f"{action} stayed ready after {attempts} clicks. Resume this vehicle.")
                ui.click(*screen.caption, before_press=require_idle)
                neutral = True
        else:
            ui.click(*screen.button, before_press=require_idle)
            attempts += 1
            neutral = False
            stable = 0
            retry_at = monotonic() + 4
            deadline = retry_at + 11
            # Leave time for the disabled tooltip to appear before moving away.
            await asyncio.sleep(0.85)
            notice = await ui.read()
            event = _export_notice(notice)
            if not entry and event in ("started", "finished"):
                return _ExportScreen(event)
            if event:
                raise NativeInterrupted(f"{action} paused after {attempts} clicks. Last state was {event}.")
            state, reason = _export_gate_state(notice, label)
            if state == "blocked" or (entry and state == "available"):
                return _ExportScreen(state, reason=reason)
            ui.park_cursor()
        await asyncio.sleep(0.35)


async def drive_native(
    profile: Path, *, label: str, trim_uid: str, variant_uid: str, export: bool,
    cancelled, update,
) -> Path | None:
    """Use text state guards and UID-keyed database checks before advancing."""
    ui = _Window(profile, cancelled)
    if ui.gui.GetForegroundWindow() != ui.hwnd:
        update("awaiting_desktop")
        await ui.await_foreground()
    if export:
        initial = await ui.read()
        if (_export_notice(initial) in ("modal", "started")
                and not any(_compact(t.text) == "carimport" for t in initial)):
            raise NativeInterrupted("Automation has a dialog or an export in progress. Resume after it finishes.")
    exporter_open = (export and evidence(profile, trim_uid, variant_uid).get("calculated")
                     and await ui.is_exporter_for(label))
    if exporter_open:
        update("imported")
        update("calculated")
        update("native_completion_verified")
        update("export_available")
    else:
        export_point = await _open_calculated_trim(ui, profile, label, trim_uid, variant_uid, update)
    if not export:
        return None
    model = f"{label.lower()}_car"
    output = beam_mods() / f"camso_{model}.zip"
    if output.exists():
        raise NativeError("The expected export already exists. Validate or recover it before exporting again.")
    if not exporter_open:
        result = await _activate_export(ui, label, output, export_point)
        gate, tooltip = result.state, result.reason
        if gate == "blocked":
            update("completion_blocked")
            results = evidence(profile, trim_uid, variant_uid)
            error = (NativeVehicleIncomplete if results.get("calculated") and all(
                results.get(key) == 0 for key in ("engine_reliability_post_engineering",
                                                "engine_mttf", "vehicle_reliability")
            ) else NativeError)
            raise error(
                f"Automation disabled export because native completion is missing: {tooltip}"
            )
        if gate != "available":
            raise NativeError(
                "The export control did not open and no native completion tooltip was observed; "
                "export availability remains unknown."
            )
        update("native_completion_verified")
        update("export_available")
    ui.park_cursor()
    await ui.wait(f"{label} Car", timeout=15, area=(1046, 193, 1255, 223), crop=True, scale=3)
    await ui.wait("BeamNG drive", timeout=5, area=(1040, 135, 1260, 175), crop=True)
    name_label = await ui.wait("Mod Name", timeout=5, area=(1046, 222, 1255, 246), crop=True, scale=2)
    ui.replace_text(1140, 258, f"Camso {label} Car")
    # The insertion caret can be read as part of the last letter.
    ui._key(ui.con.VK_TAB)
    ui.click(name_label.x, name_label.y)
    ui.park_cursor()
    await ui.wait(f"Camso {label} Car", timeout=8, area=(1046, 245, 1255, 273), crop=True, scale=3)
    update("exporting")
    result = await _activate_export(ui, label, output)
    if result.state == "blocked":
        raise NativeInterrupted(f"Export Car disabled. {result.reason}")
    done = await ui.wait("Export Finished", timeout=150, area=(300, 250, 980, 435))
    flush_limit = monotonic() + 5
    while not output.is_file() and monotonic() < flush_limit:
        ui.guard()
        await asyncio.sleep(0.2)
    if not output.is_file():
        raise NativeError("The exporter reported completion, but the expected ZIP path is missing.")
    confirm = await ui.wait("Confirm", timeout=10, area=(690, done.y, 980, 530))
    ui.click(confirm.x, confirm.y)
    back = await ui.wait("Back", timeout=10, area=(1038, 715, 1270, 799))
    ui.click(back.x, back.y)
    return output
