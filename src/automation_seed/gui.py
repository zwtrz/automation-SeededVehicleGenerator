"""Modern standalone Windows desktop interface for Automation Seed."""

from __future__ import annotations

import ctypes
import inspect
import json
import os
import secrets
import sys
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING, Any, Callable

from PIL import Image, ImageDraw, ImageTk

from .artifacts import JobArtifacts, beamng_user_folder
from .generation_profiles import GENERATION_PROFILES
from .ui_prefs import (
    ACCESSORY_DENSITIES,
    MAX_ATTEMPTS,
    MIN_ATTEMPTS,
    MODES,
    STEERING_SIDES,
    STYLE_FAMILIES,
    UiPrefs,
    default_generation_profile,
    load_prefs,
    save_prefs,
)

if TYPE_CHECKING:
    from .jobs import JobService


Report = dict[str, Any]
_RUNNING_STATES = frozenset({"queued", "running", "cancelling"})
_V3_LABEL = "Playable V3 — Experimental"
_PLACEHOLDER_TEXT = "Enter any word, phrase, or seed..."

_STYLE_LABELS: dict[str, str] = {
    "auto": "Auto",
    "economy": "Economy",
    "factory": "Factory",
    "luxury": "Luxury",
    "sport": "Sport",
    "street_tuner": "Street Tuner",
    "rally": "Rally",
    "offroad": "Off-Road",
    "commercial": "Commercial",
    "classic": "Classic",
    "experimental": "Experimental",
    "sleeper": "Sleeper",
    "minimalist": "Minimalist",
    "cursed": "Unrestricted (Cursed)",
}
_STYLE_FROM_LABEL: dict[str, str] = {label: key for key, label in _STYLE_LABELS.items()}

_STEERING_LABELS: dict[str, str] = {
    "random": "Random",
    "lhd": "LHD (Left)",
    "rhd": "RHD (Right)",
}
_STEERING_FROM_LABEL: dict[str, str] = {label: key for key, label in _STEERING_LABELS.items()}

_ACCESSORY_LABELS: dict[str, str] = {
    "normal": "Normal",
    "clean": "Clean",
    "loaded": "Loaded",
}
_ACCESSORY_FROM_LABEL: dict[str, str] = {label: key for key, label in _ACCESSORY_LABELS.items()}

_PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#14171D",
        "card": "#1C2029",
        "card_border": "#2A303D",
        "input_bg": "#12151B",
        "input_border": "#323A4A",
        "input_focus": "#4C8DFF",
        "fg": "#F3F5F9",
        "fg_muted": "#93A0B4",
        "fg_placeholder": "#626E82",
        "accent": "#3B82F6",
        "accent_hover": "#2563EB",
        "accent_press": "#1D4ED8",
        "accent_fg": "#FFFFFF",
        "success": "#16A34A",
        "success_hover": "#15803D",
        "success_press": "#166534",
        "success_fg": "#FFFFFF",
        "warning_bg": "#2B2214",
        "warning_border": "#61451A",
        "warning_fg": "#FBBF24",
        "warning_btn": "#D97706",
        "warning_btn_hover": "#B45309",
        "warning_btn_press": "#92400E",
        "danger_bg": "#2A181C",
        "danger_border": "#602832",
        "danger_fg": "#FCA5A5",
        "secondary_bg": "#252B37",
        "secondary_hover": "#2F3746",
        "secondary_press": "#3A4355",
        "secondary_border": "#374052",
        "secondary_fg": "#E6EAF2",
        "disabled_bg": "#1F242E",
        "disabled_fg": "#5A6578",
        "track_bg": "#272E3B",
        "toggle_off": "#3A4252",
        "toggle_on": "#3B82F6",
        "toggle_knob": "#FFFFFF",
        "log_bg": "#101318",
        "log_fg": "#CBD5E1",
        "divider": "#272D3A",
        "dot_idle": "#64748B",
        "dot_active": "#3B82F6",
        "dot_ready": "#22C55E",
        "dot_paused": "#F59E0B",
        "dot_error": "#EF4444",
    },
    "light": {
        "bg": "#F4F6FA",
        "card": "#FFFFFF",
        "card_border": "#E2E8F0",
        "input_bg": "#FFFFFF",
        "input_border": "#CBD5E1",
        "input_focus": "#2563EB",
        "fg": "#0F172A",
        "fg_muted": "#64748B",
        "fg_placeholder": "#94A3B8",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "accent_press": "#1E40AF",
        "accent_fg": "#FFFFFF",
        "success": "#16A34A",
        "success_hover": "#15803D",
        "success_press": "#166534",
        "success_fg": "#FFFFFF",
        "warning_bg": "#FFFBEB",
        "warning_border": "#FCD34D",
        "warning_fg": "#92400E",
        "warning_btn": "#D97706",
        "warning_btn_hover": "#B45309",
        "warning_btn_press": "#92400E",
        "danger_bg": "#FEF2F2",
        "danger_border": "#FECACA",
        "danger_fg": "#991B1B",
        "secondary_bg": "#EEF2F7",
        "secondary_hover": "#E2E8F0",
        "secondary_press": "#CBD5E1",
        "secondary_border": "#D5DCE6",
        "secondary_fg": "#1E293B",
        "disabled_bg": "#E5E9F0",
        "disabled_fg": "#94A3B8",
        "track_bg": "#E2E8F0",
        "toggle_off": "#CBD5E1",
        "toggle_on": "#2563EB",
        "toggle_knob": "#FFFFFF",
        "log_bg": "#F8FAFC",
        "log_fg": "#334155",
        "divider": "#E2E8F0",
        "dot_idle": "#94A3B8",
        "dot_active": "#2563EB",
        "dot_ready": "#16A34A",
        "dot_paused": "#D97706",
        "dot_error": "#DC2626",
    },
}


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _apply_windows_titlebar_theme(root: tk.Tk, dark: bool) -> None:
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        if not hwnd:
            hwnd = root.winfo_id()
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10)
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if res == 0:
                break
    except Exception:
        pass


def _accepts_generation_options(func: object) -> bool:
    """Return True if func accepts a `generation_options` keyword argument."""
    try:
        sig = inspect.signature(func)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.name == "generation_options" or param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def friendly_status_message(result: Report) -> tuple[str, str]:
    """Map a real JobService status payload to (human_message, tone).

    Tones: 'idle' | 'active' | 'ready' | 'paused' | 'error'
    Never fabricates progress percentages.
    """
    state = str(result.get("state") or result.get("status") or "").strip().casefold()
    phase = str(result.get("phase") or result.get("stage") or "").strip().casefold()
    candidate_index = result.get("candidate_index")
    retrying = isinstance(candidate_index, int) and candidate_index > 0
    error = result.get("error")
    error_code = str(error.get("code") or "").casefold() if isinstance(error, dict) else ""
    has_zip = bool(result.get("beamng_zip"))

    if state == "cancelling":
        return ("Stopping generation...", "active")
    if state == "cancelled":
        return ("Generation cancelled.", "idle")

    if state == "paused":
        if phase == "awaiting_desktop":
            return ("Still queued. Bring isolated Automation forward, then Resume.", "paused")
        if error_code == "game_closed":
            return ("Automation isn't open. Open the isolated profile or enable Auto-launch, then Resume.", "paused")
        if error_code == "busy":
            return ("Automation is busy with another task. Click Resume when ready.", "paused")
        if error_code in {"launch_timeout", "profile_unverified"}:
            return ("Automation didn't finish opening. Click Resume to try again.", "paused")
        return ("Automation paused or lost focus. Click Resume to continue.", "paused")

    if state == "failed":
        if phase == "candidates_exhausted" or error_code == "candidates_exhausted":
            return ("Couldn't find a drivable build for this seed. Try another seed.", "error")
        if phase == "runtime_failed":
            return ("Exported, but the BeamNG drive check failed. Open Details to inspect.", "error")
        if phase == "validation_failed":
            return ("Exported files didn't pass validation. Open Details to inspect.", "error")
        return ("Generation couldn't finish. Open Details for error info.", "error")

    if state == "complete":
        if has_zip or phase in {"runtime_validated", "validated", "runtime_blocked"}:
            return ("Your car is ready!", "ready")
        if phase == "serialized":
            return ("Your .car file is ready!", "ready")
        return ("Your car is ready!", "ready")

    if state in _RUNNING_STATES or phase:
        if retrying and phase in {"queued", "generating", "retrying", ""}:
            return ("Trying another configuration...", "active")
        phase_map = {
            "queued": "Preparing your mystery car...",
            "awaiting_desktop": "Switch to isolated Automation when ready; no input is being sent yet.",
            "generating": "Designing the exterior...",
            "designing_exterior": "Designing the exterior...",
            "exterior": "Designing the exterior...",
            "building_interior": "Building the interior...",
            "interior": "Building the interior...",
            "serialized": "Preparing to open Automation...",
            "launching_automation": "Opening Automation...",
            "importing": "Loading car into Automation...",
            "imported": "Calculating vehicle...",
            "calculating": "Calculating vehicle...",
            "calculated": "Exporting to BeamNG...",
            "native_completion_verified": "Exporting to BeamNG...",
            "export_available": "Exporting to BeamNG...",
            "exporting": "Exporting to BeamNG...",
            "validating": "Checking exported files...",
            "validated": "Checking that it actually drives...",
            "runtime_validating": "Checking that it actually drives...",
            "runtime_validated": "Your car is ready!",
        }
        if phase in phase_map:
            return (phase_map[phase], "ready" if phase == "runtime_validated" else "active")
        return ("Preparing your mystery car...", "active")

    return ("Enter a seed and click Generate to build a mystery car.", "idle")


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _rounded_rect_image(
    width: int,
    height: int,
    radius: int,
    fill: str,
    outline: str | None = None,
    outline_width: int = 1,
    scale: int = 4,
) -> Image.Image:
    w = max(2, int(width)) * scale
    h = max(2, int(height)) * scale
    r = min(max(0, int(radius)) * scale, min(w, h) // 2)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = (outline_width * scale) // 2 if outline else 0
    box = [pad, pad, w - 1 - pad, h - 1 - pad]
    draw.rounded_rectangle(
        box,
        radius=r,
        fill=_hex_to_rgba(fill),
        outline=_hex_to_rgba(outline) if outline else None,
        width=outline_width * scale if outline else 0,
    )
    return img.resize((max(2, int(width)), max(2, int(height))), Image.Resampling.LANCZOS)


def make_app_icon(size: int = 36, *, accent: str = "#3B82F6") -> Image.Image:
    """Draw a clean, minimalist geometric car badge icon using Pillow."""
    s = 4
    dim = size * s
    img = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r = int(dim * 0.26)
    draw.rounded_rectangle([0, 0, dim - 1, dim - 1], radius=r, fill=_hex_to_rgba(accent))

    # Minimalist coupe/hatch silhouette in crisp white
    white = (255, 255, 255, 255)
    body_top = int(dim * 0.48)
    body_bot = int(dim * 0.68)
    left = int(dim * 0.17)
    right = int(dim * 0.83)
    draw.rounded_rectangle(
        [left, body_top, right, body_bot],
        radius=int(dim * 0.08),
        fill=white,
    )
    # Cabin roof polygon
    roof = [
        (int(dim * 0.29), body_top + int(dim * 0.02)),
        (int(dim * 0.39), int(dim * 0.31)),
        (int(dim * 0.63), int(dim * 0.31)),
        (int(dim * 0.74), body_top + int(dim * 0.02)),
    ]
    draw.polygon(roof, fill=white)
    # Window cutout in accent color
    win = [
        (int(dim * 0.35), body_top),
        (int(dim * 0.42), int(dim * 0.365)),
        (int(dim * 0.60), int(dim * 0.365)),
        (int(dim * 0.68), body_top),
    ]
    draw.polygon(win, fill=_hex_to_rgba(accent))
    # Wheels
    wr = int(dim * 0.095)
    wy = int(dim * 0.68)
    for wx in (int(dim * 0.32), int(dim * 0.68)):
        draw.ellipse([wx - wr - s, wy - wr - s, wx + wr + s, wy + wr + s], fill=_hex_to_rgba(accent))
        draw.ellipse([wx - wr + s, wy - wr + s, wx + wr - s, wy + wr - s], fill=white)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def make_dice_icon(size: int = 18, *, color: str = "#E6EAF2") -> Image.Image:
    s = 4
    dim = size * s
    img = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    rgba = _hex_to_rgba(color)
    pad = int(dim * 0.1)
    draw.rounded_rectangle(
        [pad, pad, dim - 1 - pad, dim - 1 - pad],
        radius=int(dim * 0.2),
        outline=rgba,
        width=max(2, int(dim * 0.085)),
    )
    pr = max(2, int(dim * 0.075))
    c1, c2, c3 = int(dim * 0.33), int(dim * 0.50), int(dim * 0.67)
    for px, py in ((c1, c1), (c3, c1), (c2, c2), (c1, c3), (c3, c3)):
        draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=rgba)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def make_theme_icon(size: int = 16, *, to_light: bool, color: str) -> Image.Image:
    s = 4
    dim = size * s
    img = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    rgba = _hex_to_rgba(color)
    cx = cy = dim // 2
    if to_light:
        # Sun icon
        r = int(dim * 0.20)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=rgba)
        import math

        r1, r2 = int(dim * 0.30), int(dim * 0.42)
        w = max(2, int(dim * 0.075))
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = cx + int(math.cos(rad) * r1)
            y1 = cy + int(math.sin(rad) * r1)
            x2 = cx + int(math.cos(rad) * r2)
            y2 = cy + int(math.sin(rad) * r2)
            draw.line([x1, y1, x2, y2], fill=rgba, width=w)
    else:
        # Crescent moon icon
        r = int(dim * 0.35)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=rgba)
        off_x = int(dim * 0.16)
        off_y = -int(dim * 0.12)
        r2 = int(dim * 0.30)
        draw.ellipse(
            [cx + off_x - r2, cy + off_y - r2, cx + off_x + r2, cy + off_y + r2],
            fill=(0, 0, 0, 0),
        )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def make_play_icon(size: int = 15, *, color: str = "#FFFFFF") -> Image.Image:
    s = 4
    dim = size * s
    img = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pts = [
        (int(dim * 0.24), int(dim * 0.16)),
        (int(dim * 0.84), int(dim * 0.50)),
        (int(dim * 0.24), int(dim * 0.84)),
    ]
    draw.polygon(pts, fill=_hex_to_rgba(color))
    return img.resize((size, size), Image.Resampling.LANCZOS)


class RoundedButton(tk.Canvas):
    """Crisp Pillow-rendered rounded button with hover/press/disabled states."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        text: str = "",
        command: Callable[[], None] | None = None,
        variant: str = "primary",
        height: int = 40,
        width: int | None = None,
        radius: int = 10,
        font: tuple[str, int, str] | tuple[str, int] = ("Segoe UI", 10, "bold"),
        icon_factory: Callable[[str], Image.Image] | None = None,
        palette: dict[str, str] | None = None,
    ) -> None:
        self._palette = palette or _PALETTES["dark"]
        self._text = text
        self._command = command
        self._variant = variant
        self._height = height
        self._fixed_width = width
        self._radius = radius
        self._font = font
        self._icon_factory = icon_factory
        self._state = "normal"
        self._hovered = False
        self._pressed = False
        self._bg_photo: ImageTk.PhotoImage | None = None
        self._icon_photo: ImageTk.PhotoImage | None = None

        super().__init__(
            parent,
            width=width or 120,
            height=height,
            highlightthickness=0,
            bd=0,
            bg=self._parent_bg(parent),
            cursor="hand2",
        )
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    @staticmethod
    def _parent_bg(parent: tk.Widget) -> str:
        try:
            return str(parent.cget("bg"))
        except tk.TclError:
            return "#14171D"

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self._redraw()

    def set_variant(self, variant: str) -> None:
        if variant != self._variant:
            self._variant = variant
            self._redraw()

    def set_icon_factory(self, factory: Callable[[str], Image.Image] | None) -> None:
        self._icon_factory = factory
        self._redraw()

    def set_state(self, state: str) -> None:
        normalized = "disabled" if state == "disabled" else "normal"
        if normalized != self._state:
            self._state = normalized
            if normalized == "disabled":
                self._hovered = False
                self._pressed = False
            super().configure(cursor="arrow" if normalized == "disabled" else "hand2")
            self._redraw()

    def cget(self, key: str) -> Any:
        if key == "state":
            return self._state
        if key == "text":
            return self._text
        return super().cget(key)

    def configure(self, cnf: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        if cnf:
            kwargs.update(cnf)
        if "state" in kwargs:
            self.set_state(str(kwargs.pop("state")))
        if "text" in kwargs:
            self.set_text(str(kwargs.pop("text")))
        if kwargs:
            return super().configure(**kwargs)
        return None

    config = configure

    def apply_theme(self, palette: dict[str, str], parent_bg: str | None = None) -> None:
        self._palette = palette
        if parent_bg is not None:
            super().configure(bg=parent_bg)
        self._redraw()

    def _colors(self) -> tuple[str, str | None, str]:
        p = self._palette
        if self._state == "disabled":
            if self._variant == "ghost":
                return (str(super().cget("bg")), None, p["disabled_fg"])
            return (p["disabled_bg"], None, p["disabled_fg"])

        if self._variant == "primary":
            bg = p["accent_press"] if self._pressed else (p["accent_hover"] if self._hovered else p["accent"])
            return (bg, None, p["accent_fg"])
        if self._variant == "success":
            bg = p["success_press"] if self._pressed else (p["success_hover"] if self._hovered else p["success"])
            return (bg, None, p["success_fg"])
        if self._variant == "warning":
            bg = (
                p["warning_btn_press"]
                if self._pressed
                else (p["warning_btn_hover"] if self._hovered else p["warning_btn"])
            )
            return (bg, None, "#FFFFFF")
        if self._variant == "ghost":
            bg = (
                p["secondary_press"]
                if self._pressed
                else (p["secondary_hover"] if self._hovered else str(super().cget("bg")))
            )
            return (bg, None, p["fg_muted"] if not self._hovered else p["fg"])
        # secondary
        bg = (
            p["secondary_press"]
            if self._pressed
            else (p["secondary_hover"] if self._hovered else p["secondary_bg"])
        )
        return (bg, p["secondary_border"], p["secondary_fg"])

    def _redraw(self) -> None:
        w = self._fixed_width or self.winfo_width()
        h = self._height
        if w < 10:
            w = self._fixed_width or int(self.winfo_reqwidth()) or 120
        self.delete("all")
        fill, outline, fg = self._colors()
        if not (self._variant == "ghost" and not self._hovered and not self._pressed):
            bg_img = _rounded_rect_image(w, h, self._radius, fill, outline=outline, outline_width=1)
            self._bg_photo = ImageTk.PhotoImage(bg_img)
            self.create_image(0, 0, anchor="nw", image=self._bg_photo)
        else:
            self._bg_photo = None

        cx = w // 2
        cy = h // 2
        if self._icon_factory is not None:
            icon_img = self._icon_factory(fg)
            self._icon_photo = ImageTk.PhotoImage(icon_img)
            if self._text:
                gap = 7
                icon_w = icon_img.width
                # Measure approximate text width cleanly via temporary canvas item
                tmp = self.create_text(0, -100, text=self._text, font=self._font)
                bbox = self.bbox(tmp)
                self.delete(tmp)
                text_w = (bbox[2] - bbox[0]) if bbox else len(self._text) * 7
                total_w = icon_w + gap + text_w
                start_x = (w - total_w) // 2
                self.create_image(start_x + icon_w // 2, cy, anchor="center", image=self._icon_photo)
                self.create_text(
                    start_x + icon_w + gap,
                    cy,
                    anchor="w",
                    text=self._text,
                    fill=fg,
                    font=self._font,
                )
            else:
                self.create_image(cx, cy, anchor="center", image=self._icon_photo)
        elif self._text:
            self.create_text(cx, cy, anchor="center", text=self._text, fill=fg, font=self._font)

    def _on_enter(self, _event: tk.Event[tk.Misc]) -> None:
        if self._state == "normal":
            self._hovered = True
            self._redraw()

    def _on_leave(self, _event: tk.Event[tk.Misc]) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _event: tk.Event[tk.Misc]) -> None:
        if self._state == "normal":
            self._pressed = True
            self._redraw()

    def _on_release(self, event: tk.Event[tk.Misc]) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and self._state == "normal" and self._command is not None:
            if 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
                self._command()

    def invoke(self) -> None:
        if self._state == "normal" and self._command is not None:
            self._command()


class ToggleSwitch(tk.Canvas):
    """Compact modern pill toggle switch bound to a tk.BooleanVar."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        variable: tk.BooleanVar,
        command: Callable[[], None] | None = None,
        palette: dict[str, str] | None = None,
    ) -> None:
        self._var = variable
        self._command = command
        self._palette = palette or _PALETTES["dark"]
        self._photo: ImageTk.PhotoImage | None = None
        super().__init__(
            parent,
            width=38,
            height=22,
            highlightthickness=0,
            bd=0,
            bg=str(parent.cget("bg")),
            cursor="hand2",
        )
        self.bind("<ButtonRelease-1>", self._toggle)
        self._trace_id = self._var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _toggle(self, _event: tk.Event[tk.Misc]) -> None:
        self._var.set(not bool(self._var.get()))
        if self._command is not None:
            self._command()

    def apply_theme(self, palette: dict[str, str], parent_bg: str) -> None:
        self._palette = palette
        super().configure(bg=parent_bg)
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w, h, s = 38, 22, 4
        img = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        on = bool(self._var.get())
        track = self._palette["toggle_on"] if on else self._palette["toggle_off"]
        draw.rounded_rectangle([0, 0, w * s - 1, h * s - 1], radius=(h * s) // 2, fill=_hex_to_rgba(track))
        pad = 3 * s
        d = h * s - 2 * pad
        x0 = (w * s - pad - d) if on else pad
        draw.ellipse([x0, pad, x0 + d, pad + d], fill=_hex_to_rgba(self._palette["toggle_knob"]))
        self._photo = ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.LANCZOS))
        self.create_image(0, 0, anchor="nw", image=self._photo)


class IndeterminateProgress(tk.Canvas):
    """Smooth rounded-pill indeterminate activity bar (never fakes percentages)."""

    def __init__(self, parent: tk.Widget, *, palette: dict[str, str], height: int = 6) -> None:
        self._palette = palette
        self._height = height
        self._running = False
        self._phase = 0.0
        self._timer: str | None = None
        super().__init__(
            parent,
            height=height,
            highlightthickness=0,
            bd=0,
            bg=str(parent.cget("bg")),
        )
        self.bind("<Configure>", lambda _e: self._draw())

    def apply_theme(self, palette: dict[str, str], parent_bg: str) -> None:
        self._palette = palette
        super().configure(bg=parent_bg)
        self._draw()

    def start(self) -> None:
        if not self._running:
            self._running = True
            self._tick()

    def stop(self) -> None:
        self._running = False
        if self._timer is not None:
            try:
                self.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None
        self._draw()

    def _tick(self) -> None:
        if not self._running:
            return
        self._phase = (self._phase + 0.032) % 1.0
        self._draw()
        self._timer = self.after(24, self._tick)

    def _draw(self) -> None:
        self.delete("all")
        w = max(40, self.winfo_width())
        h = self._height
        r = h // 2
        self._draw_pill(0, 0, w, h, r, self._palette["track_bg"])
        if self._running:
            seg_w = max(36, int(w * 0.28))
            travel = w + seg_w
            x0 = int(self._phase * travel) - seg_w
            x1 = x0 + seg_w
            cx0 = max(0, x0)
            cx1 = min(w, x1)
            if cx1 > cx0 + 2:
                self._draw_pill(cx0, 0, cx1, h, r, self._palette["accent"])

    def _draw_pill(self, x0: int, y0: int, x1: int, y1: int, r: int, color: str) -> None:
        d = min(y1 - y0, x1 - x0)
        if d <= 0:
            return
        self.create_oval(x0, y0, x0 + d, y1, fill=color, outline="")
        self.create_oval(x1 - d, y0, x1, y1, fill=color, outline="")
        if x1 - x0 > d:
            self.create_rectangle(x0 + d // 2, y0, x1 - d // 2, y1, fill=color, outline="")


class RoundedSeedInput(tk.Frame):
    """Inviting rounded single-line seed input with placeholder and focus ring."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        palette: dict[str, str],
        on_submit: Callable[[], None] | None = None,
    ) -> None:
        self._palette = palette
        self._focused = False
        self._showing_placeholder = True
        self._bg_photo: ImageTk.PhotoImage | None = None
        super().__init__(parent, bg=str(parent.cget("bg")), height=44)
        self.pack_propagate(False)

        self._canvas = tk.Canvas(self, height=44, highlightthickness=0, bd=0, bg=str(parent.cget("bg")))
        self._canvas.pack(fill="both", expand=True)

        self.entry = tk.Entry(
            self._canvas,
            bd=0,
            highlightthickness=0,
            font=("Segoe UI", 11),
            relief="flat",
            bg=palette["input_bg"],
            fg=palette["fg_placeholder"],
            insertbackground=palette["fg"],
        )
        self.entry.insert(0, _PLACEHOLDER_TEXT)
        self._win_id = self._canvas.create_window(14, 22, anchor="w", window=self.entry)

        self._canvas.bind("<Configure>", self._on_resize)
        self._canvas.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        if on_submit is not None:
            self.entry.bind("<Return>", lambda _e: on_submit())

    def _on_resize(self, event: tk.Event[tk.Misc]) -> None:
        w = max(60, event.width)
        h = max(36, event.height)
        self._canvas.itemconfigure(self._win_id, width=max(40, w - 28))
        self._canvas.coords(self._win_id, 14, h // 2)
        self._redraw_border(w, h)

    def _redraw_border(self, w: int | None = None, h: int | None = None) -> None:
        cw = w or max(60, self._canvas.winfo_width())
        ch = h or max(36, self._canvas.winfo_height())
        border = self._palette["input_focus"] if self._focused else self._palette["input_border"]
        bw = 2 if self._focused else 1
        img = _rounded_rect_image(cw, ch, 10, self._palette["input_bg"], outline=border, outline_width=bw)
        self._bg_photo = ImageTk.PhotoImage(img)
        self._canvas.delete("bg_rect")
        self._canvas.create_image(0, 0, anchor="nw", image=self._bg_photo, tags="bg_rect")
        self._canvas.tag_lower("bg_rect")

    def _on_focus_in(self, _event: tk.Event[tk.Misc]) -> None:
        self._focused = True
        if self._showing_placeholder:
            self.entry.delete(0, "end")
            self.entry.configure(fg=self._palette["fg"])
            self._showing_placeholder = False
        self._redraw_border()

    def _on_focus_out(self, _event: tk.Event[tk.Misc]) -> None:
        self._focused = False
        if not self.entry.get():
            self._showing_placeholder = True
            self.entry.insert(0, _PLACEHOLDER_TEXT)
            self.entry.configure(fg=self._palette["fg_placeholder"])
        self._redraw_border()

    def get_seed(self) -> str:
        if self._showing_placeholder:
            return ""
        return self.entry.get()

    def set_seed(self, value: str) -> None:
        self.entry.delete(0, "end")
        if value:
            self._showing_placeholder = False
            self.entry.insert(0, value)
            self.entry.configure(fg=self._palette["fg"])
        else:
            if not self._focused:
                self._showing_placeholder = True
                self.entry.insert(0, _PLACEHOLDER_TEXT)
                self.entry.configure(fg=self._palette["fg_placeholder"])
            else:
                self._showing_placeholder = False
                self.entry.configure(fg=self._palette["fg"])

    def apply_theme(self, palette: dict[str, str], parent_bg: str) -> None:
        self._palette = palette
        super().configure(bg=parent_bg)
        self._canvas.configure(bg=parent_bg)
        fg = palette["fg_placeholder"] if self._showing_placeholder else palette["fg"]
        self.entry.configure(bg=palette["input_bg"], fg=fg, insertbackground=palette["fg"])
        self._redraw_border()


class VehicleGeneratorWindow:
    """Compact, modern native Windows desktop app for Automation Seed."""

    DEFAULT_WIDTH = 468

    def __init__(self, root: tk.Tk, service: JobService):
        self.root = root
        self.service = service
        self.archives = JobArtifacts(service)
        self.workspace: Path = Path(getattr(service, "workspace", Path.cwd()))
        self.prefs = load_prefs(self.workspace)
        self.theme_name = self.prefs.theme
        self.palette = _PALETTES[self.theme_name]

        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gui-job")
        self.completed: SimpleQueue[tuple[Future[Report], Callable[[Report], None]]] = SimpleQueue()

        self.job_id: str | None = None
        self.artifact: Path | None = None
        self.last_seed: str = ""
        self.last_report: Report | None = None
        self.revealed_report: Report | None = None
        self.can_export = False
        self.is_paused = False
        self.play_when_ready = False
        self.active = False
        self.closing = False
        self.revealed = False
        self.in_flight = False
        self.advanced_open = False
        self.details_open = False
        self.status_tone = "idle"
        self.poll_timer: str | None = None
        self.drain_timer: str | None = None
        self.copy_reset_timer: str | None = None

        self._app_icon_photo: ImageTk.PhotoImage | None = None
        self._header_icon_photo: ImageTk.PhotoImage | None = None
        self._dot_photo: ImageTk.PhotoImage | None = None

        self._style = ttk.Style(root)
        self._configure_root()
        self._init_vars()
        self._build_ui()
        self._apply_theme()
        self.update_actions()
        self._fit_window_height(initial=True)

        self.drain_timer = root.after(50, self.drain_completions)

    def _configure_root(self) -> None:
        self.root.title("Automation Seed")
        self.root.minsize(430, 320)
        self.root.resizable(True, False)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        try:
            icon_img = make_app_icon(32, accent=self.palette["accent"])
            self._app_icon_photo = ImageTk.PhotoImage(icon_img)
            self.root.iconphoto(True, self._app_icon_photo)
        except tk.TclError:
            pass

    def _init_vars(self) -> None:
        self.blind = tk.BooleanVar(self.root, value=self.prefs.blind_mode)
        self.auto_launch = tk.BooleanVar(self.root, value=self.prefs.auto_launch)
        self.auto_install = tk.BooleanVar(self.root, value=self.prefs.auto_install)
        self.install_folder = self.prefs.install_folder
        self.interior_enabled = tk.BooleanVar(self.root, value=self.prefs.interior_enabled)
        self.morphs_enabled = tk.BooleanVar(self.root, value=self.prefs.morphs_enabled)
        self.play_mode = tk.StringVar(self.root, value=self.prefs.mode)
        self.input_mode = tk.StringVar(self.root, value="Seed")
        self.manufacturer_input = tk.StringVar(self.root, value=self.prefs.manufacturer)
        self.assembly = tk.StringVar(self.root, value="Original")
        self.gearing = tk.StringVar(self.root, value="Profile")
        profile = self.prefs.generation_profile
        self.generation_profile = tk.StringVar(self.root, value=_V3_LABEL if profile == "playable-v3" else profile)
        self.style_family_label = tk.StringVar(
            self.root, value=_STYLE_LABELS.get(self.prefs.style_family, "Auto")
        )
        self.steering_side_label = tk.StringVar(
            self.root, value=_STEERING_LABELS.get(self.prefs.steering_side, "Random")
        )
        self.accessory_density_label = tk.StringVar(
            self.root, value=_ACCESSORY_LABELS.get(self.prefs.accessory_density, "Normal")
        )
        self.max_attempts = tk.StringVar(self.root, value=str(self.prefs.max_attempts))
        self.status_text = tk.StringVar(
            self.root, value="Enter a seed and click Generate to build a mystery car."
        )
        self.status_hint = tk.StringVar(self.root, value="")

    def _build_ui(self) -> None:
        p = self.palette
        self.root.configure(bg=p["bg"])

        self.outer = tk.Frame(self.root, bg=p["bg"], padx=20, pady=18)
        self.outer.pack(fill="both", expand=True)

        # --- 1. Header ---
        self.header = tk.Frame(self.outer, bg=p["bg"])
        self.header.pack(fill="x", pady=(0, 16))

        self.icon_label = tk.Label(self.header, bg=p["bg"], bd=0)
        self.icon_label.pack(side="left", padx=(0, 12))

        title_box = tk.Frame(self.header, bg=p["bg"])
        title_box.pack(side="left", fill="x", expand=True)
        self._title_box = title_box
        self.title_label = tk.Label(
            title_box,
            text="Automation Seed",
            font=("Segoe UI", 14, "bold"),
            fg=p["fg"],
            bg=p["bg"],
            anchor="w",
        )
        self.title_label.pack(anchor="w")
        self.subtitle_label = tk.Label(
            title_box,
            text="Seeded mystery cars for BeamNG",
            font=("Segoe UI", 9),
            fg=p["fg_muted"],
            bg=p["bg"],
            anchor="w",
        )
        self.subtitle_label.pack(anchor="w")

        self.theme_button = RoundedButton(
            self.header,
            text="",
            command=self.toggle_theme,
            variant="secondary",
            width=34,
            height=34,
            radius=9,
            icon_factory=lambda fg: make_theme_icon(16, to_light=(self.theme_name == "dark"), color=fg),
            palette=p,
        )
        self.theme_button.pack(side="right")

        # --- 2. Seed Input Row ---
        self.seed_row = tk.Frame(self.outer, bg=p["bg"])
        self.seed_row.pack(fill="x", pady=(0, 12))

        self.input_mode_combo = ttk.Combobox(
            self.seed_row, textvariable=self.input_mode, values=("Seed", "Inspired"),
            state="readonly", width=9, style="App.TCombobox",
        )
        self.input_mode_combo.pack(side="left", padx=(0, 6))
        self.input_mode_combo.bind("<<ComboboxSelected>>", self._update_manufacturer_visibility)
        self.seed_input = RoundedSeedInput(
            self.seed_row, palette=p, on_submit=lambda: self.generate(export=True)
        )
        self.seed_input.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.random_button = RoundedButton(
            self.seed_row,
            text="",
            command=self.random_seed,
            variant="secondary",
            width=44,
            height=44,
            radius=10,
            icon_factory=lambda fg: make_dice_icon(20, color=fg),
            palette=p,
        )
        self.random_button.pack(side="right")

        # Brand input is intentionally scoped to Inspired. It stays out of
        # Seed options so the exact seed text remains entropy only.
        self.brand_row = tk.Frame(self.outer, bg=p["bg"])
        self.brand_label = tk.Label(
            self.brand_row, text="Manufacturer (optional)", font=("Segoe UI", 8),
            fg=p["fg_muted"], bg=p["bg"], anchor="w",
        )
        self.brand_label.pack(fill="x", pady=(0, 2))
        self.brand_entry = tk.Entry(
            self.brand_row, textvariable=self.manufacturer_input, font=("Segoe UI", 10),
            relief="flat", bd=0, highlightthickness=1,
        )
        self.brand_entry.bind("<FocusOut>", lambda _event: self._persist_prefs())
        self.brand_entry.pack(fill="x", ipady=6)
        self.brand_hint = tk.Label(
            self.brand_row, text="Leave empty for a generated manufacturer",
            font=("Segoe UI", 8), fg=p["fg_muted"], bg=p["bg"], anchor="w",
        )
        self.brand_hint.pack(fill="x", pady=(3, 0))
        self.brand_row.pack_forget()

        # --- 3. Primary Generate Button ---
        self.export_button = RoundedButton(
            self.outer,
            text="Generate vehicle",
            command=lambda: self.generate(export=True),
            variant="primary",
            height=44,
            radius=10,
            font=("Segoe UI", 10, "bold"),
            palette=p,
        )
        self.export_button.pack(fill="x", pady=(0, 14))

        # --- 4. Status Card ---
        self.status_card = tk.Frame(
            self.outer,
            bg=p["card"],
            highlightbackground=p["card_border"],
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        self.status_card.pack(fill="x", pady=(0, 10))

        self.status_top = tk.Frame(self.status_card, bg=p["card"])
        self.status_top.pack(fill="x")

        self.status_dot = tk.Canvas(
            self.status_top, width=10, height=10, highlightthickness=0, bd=0, bg=p["card"]
        )
        self.status_dot.pack(side="left", padx=(0, 9), pady=(2, 0))

        self.status_label = tk.Label(
            self.status_top,
            textvariable=self.status_text,
            font=("Segoe UI", 9, "bold"),
            fg=p["fg"],
            bg=p["card"],
            anchor="w",
            justify="left",
            wraplength=370,
        )
        self.status_label.pack(side="left", fill="x", expand=True)

        self.progress = IndeterminateProgress(self.status_card, palette=p, height=6)
        # Packed only while active

        self.status_actions = tk.Frame(self.status_card, bg=p["card"])
        # Packed only when cancel / resume / details are relevant

        self.resume_button = RoundedButton(
            self.status_actions,
            text="Resume",
            command=self.resume_current,
            variant="warning",
            width=88,
            height=30,
            radius=8,
            font=("Segoe UI", 9, "bold"),
            palette=p,
        )
        self.cancel_button = RoundedButton(
            self.status_actions,
            text="Cancel",
            command=self.cancel,
            variant="secondary",
            width=76,
            height=30,
            radius=8,
            font=("Segoe UI", 9),
            palette=p,
        )
        self.details_toggle = RoundedButton(
            self.status_top,
            text="▸ Details",
            command=self.toggle_details,
            variant="ghost",
            width=76,
            height=26,
            radius=7,
            font=("Segoe UI", 9),
            palette=p,
        )

        self.details_frame = tk.Frame(self.status_card, bg=p["card"])
        self.details_text = tk.Text(
            self.details_frame,
            height=7,
            wrap="word",
            state="disabled",
            bd=0,
            highlightthickness=1,
            font=("Consolas", 8),
            padx=8,
            pady=6,
        )
        self.details_scroll = ttk.Scrollbar(self.details_frame, command=self.details_text.yview)
        self.details_text.configure(yscrollcommand=self.details_scroll.set)
        self.details_text.pack(side="left", fill="both", expand=True)
        self.details_scroll.pack(side="right", fill="y")

        # --- 5. Ready / Play Section ---
        self.ready_frame = tk.Frame(self.outer, bg=p["bg"])
        # Packed prominently when a vehicle is ready!

        self.play_button = RoundedButton(
            self.ready_frame,
            text="Play in BeamNG",
            command=self.play_current,
            variant="success",
            height=42,
            radius=10,
            font=("Segoe UI", 10, "bold"),
            icon_factory=lambda fg: make_play_icon(14, color=fg),
            palette=p,
        )
        self.play_button.pack(fill="x", pady=(0, 8))

        self.zip_row = tk.Frame(self.ready_frame, bg=p["bg"])
        self.zip_row.pack(fill="x", pady=(0, 8))
        self.save_button = RoundedButton(self.zip_row, text="Save ZIP", command=self.save_zip,
                                         variant="secondary", height=32, width=140, palette=p)
        self.install_button = RoundedButton(self.zip_row, text="Install to BeamNG", command=self.install_zip,
                                            variant="secondary", height=32, width=180, palette=p)
        self.save_button.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.install_button.pack(side="left", fill="x", expand=True)

        self.ready_sub_row = tk.Frame(self.ready_frame, bg=p["bg"])
        self.ready_sub_row.pack(fill="x")
        self.open_button = RoundedButton(
            self.ready_sub_row,
            text="Open folder",
            command=self.open_output,
            variant="secondary",
            width=108,
            height=32,
            radius=8,
            font=("Segoe UI", 9),
            palette=p,
        )
        self.open_button.pack(side="left")

        # --- 6. Footer (Advanced Toggle + Blind Mode Indicator) ---
        self.footer = tk.Frame(self.outer, bg=p["bg"])
        self.footer.pack(fill="x", pady=(4, 0))

        self.advanced_button = RoundedButton(
            self.footer,
            text="▸ Advanced",
            command=self.toggle_advanced,
            variant="ghost",
            width=102,
            height=28,
            radius=7,
            font=("Segoe UI", 9),
            palette=p,
        )
        self.advanced_button.pack(side="left")

        self.blind_badge = tk.Label(
            self.footer,
            text="Blind mode on",
            font=("Segoe UI", 8),
            fg=p["fg_muted"],
            bg=p["bg"],
        )
        self.blind_badge.pack(side="right", padx=(0, 2))

        # --- 7. Hidden Advanced Mode Drawer (collapsed by default) ---
        self.advanced_frame = tk.Frame(
            self.outer,
            bg=p["card"],
            highlightbackground=p["card_border"],
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        self._build_advanced_drawer()

    def _build_advanced_drawer(self) -> None:
        p = self.palette
        self._adv_labels: list[tk.Label] = []
        self._adv_switches: list[ToggleSwitch] = []
        self._adv_combos: list[ttk.Combobox] = []
        self._adv_frames: list[tk.Frame] = []

        grid = tk.Frame(self.advanced_frame, bg=p["card"])
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1, uniform="adv")
        grid.columnconfigure(1, weight=1, uniform="adv")
        self._adv_frames.append(grid)

        profiles = [_V3_LABEL if profile == "playable-v3" else profile for profile in GENERATION_PROFILES]

        combo_specs = [
            (0, 0, "Profile", self.generation_profile, tuple(profiles)),
            (0, 1, "Mode", self.play_mode, MODES),
            (1, 0, "Styling", self.style_family_label, tuple(_STYLE_LABELS[k] for k in STYLE_FAMILIES)),
            (1, 1, "Steering", self.steering_side_label, tuple(_STEERING_LABELS[k] for k in STEERING_SIDES)),
            (2, 0, "Accessories", self.accessory_density_label, tuple(_ACCESSORY_LABELS[k] for k in ACCESSORY_DENSITIES)),
            (2, 1, "Max attempts", self.max_attempts, tuple(str(n) for n in range(MIN_ATTEMPTS, MAX_ATTEMPTS + 1))),
            (3, 0, "Assembly", self.assembly, ("Original", "Touring 1", "Touring 2")),
            (3, 1, "Gearing", self.gearing, ("Profile", "Optimized", "Realistic", "Chaos")),
        ]
        for row, col, label_text, var, values in combo_specs:
            cell = tk.Frame(grid, bg=p["card"])
            cell.grid(row=row, column=col, sticky="ew", padx=(0, 8) if col == 0 else (8, 0), pady=(0, 8))
            self._adv_frames.append(cell)
            lbl = tk.Label(cell, text=label_text, font=("Segoe UI", 8), fg=p["fg_muted"], bg=p["card"], anchor="w")
            lbl.pack(fill="x", pady=(0, 2))
            self._adv_labels.append(lbl)
            combo = ttk.Combobox(cell, textvariable=var, values=values, state="readonly", style="App.TCombobox")
            combo.pack(fill="x")
            combo.bind("<<ComboboxSelected>>", lambda _e: self._persist_prefs())
            self._adv_combos.append(combo)

        # Toggle switches grid
        self._adv_divider1 = tk.Frame(self.advanced_frame, bg=p["divider"], height=1)
        self._adv_divider1.pack(fill="x", pady=(4, 10))

        toggles = tk.Frame(self.advanced_frame, bg=p["card"])
        toggles.pack(fill="x")
        toggles.columnconfigure(0, weight=1, uniform="tog")
        toggles.columnconfigure(1, weight=1, uniform="tog")
        self._adv_frames.append(toggles)

        toggle_specs = [
            (0, 0, "Interior", self.interior_enabled, self._persist_prefs),
            (0, 1, "Body morphs", self.morphs_enabled, self._persist_prefs),
            (1, 0, "Blind mode", self.blind, self.blind_changed),
            (1, 1, "Auto-launch", self.auto_launch, self._persist_prefs),
            (2, 0, "Automatically install generated cars into BeamNG", self.auto_install, self._persist_prefs),
        ]
        for row, col, label_text, var, cmd in toggle_specs:
            cell = tk.Frame(toggles, bg=p["card"])
            cell.grid(row=row, column=col, sticky="ew", columnspan=2 if var is self.auto_install else 1,
                      padx=0 if var is self.auto_install else ((0, 8) if col == 0 else (8, 0)), pady=(0, 8))
            self._adv_frames.append(cell)
            lbl = tk.Label(cell, text=label_text, font=("Segoe UI", 9), fg=p["fg"], bg=p["card"], anchor="w")
            lbl.pack(side="left")
            self._adv_labels.append(lbl)
            sw = ToggleSwitch(cell, variable=var, command=cmd, palette=p)
            sw.pack(side="right")
            self._adv_switches.append(sw)

        # Workspace display + utility actions
        self._adv_divider2 = tk.Frame(self.advanced_frame, bg=p["divider"], height=1)
        self._adv_divider2.pack(fill="x", pady=(2, 8))

        self.workspace_label = tk.Label(
            self.advanced_frame,
            text=f"Workspace: {self._short_path(self.workspace)}",
            font=("Segoe UI", 8),
            fg=p["fg_muted"],
            bg=p["card"],
            anchor="w",
        )
        self.workspace_label.pack(fill="x", pady=(0, 8))
        self._adv_labels.append(self.workspace_label)

        util_row = tk.Frame(self.advanced_frame, bg=p["card"])
        util_row.pack(fill="x")
        self._adv_frames.append(util_row)

        self.adv_open_button = RoundedButton(
            util_row,
            text="Folder",
            command=self.open_workspace_or_output,
            variant="secondary",
            width=72,
            height=30,
            radius=8,
            font=("Segoe UI", 8),
            palette=p,
        )
        self.adv_open_button.pack(side="left", padx=(0, 6))

        self.adv_reveal_button = RoundedButton(
            util_row,
            text="Reveal",
            command=self.reveal,
            variant="secondary",
            width=72,
            height=30,
            radius=8,
            font=("Segoe UI", 8),
            palette=p,
        )
        self.adv_reveal_button.pack(side="left", padx=(0, 6))

        self.copy_seed_button = RoundedButton(
            util_row,
            text="Copy code",
            command=self.copy_reproduction_info,
            variant="secondary",
            width=82,
            height=30,
            radius=8,
            font=("Segoe UI", 8),
            palette=p,
        )
        self.copy_seed_button.pack(side="left", padx=(0, 6))

        self.import_button = RoundedButton(
            util_row, text="Replay", command=self.import_code, variant="secondary",
            width=68, height=30, radius=8, font=("Segoe UI", 8), palette=p)
        self.import_button.pack(side="left", padx=(0, 6))
        self.generate_button = RoundedButton(
            util_row,
            text=".car only",
            command=lambda: self.generate(export=False),
            variant="secondary",
            width=82,
            height=30,
            radius=8,
            font=("Segoe UI", 8),
            palette=p,
        )
        self.generate_button.pack(side="right")

    @staticmethod
    def _short_path(path: Path, max_len: int = 48) -> str:
        text = str(path)
        if len(text) <= max_len:
            return text
        return "..." + text[-(max_len - 3) :]

    # --- Theme ---

    def toggle_theme(self) -> None:
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self.palette = _PALETTES[self.theme_name]
        self._apply_theme()
        self._persist_prefs()

    def _apply_theme(self) -> None:
        p = self.palette
        self.root.configure(bg=p["bg"])
        self.outer.configure(bg=p["bg"])
        self.header.configure(bg=p["bg"])
        self._title_box.configure(bg=p["bg"])
        self.icon_label.configure(bg=p["bg"])
        self.title_label.configure(fg=p["fg"], bg=p["bg"])
        self.subtitle_label.configure(fg=p["fg_muted"], bg=p["bg"])
        self.seed_row.configure(bg=p["bg"])
        self.brand_row.configure(bg=p["bg"])
        self.brand_label.configure(fg=p["fg_muted"], bg=p["bg"])
        self.brand_hint.configure(fg=p["fg_muted"], bg=p["bg"])
        self.brand_entry.configure(
            bg=p["input_bg"], fg=p["fg"], insertbackground=p["fg"],
            highlightbackground=p["input_border"], highlightcolor=p["accent"],
        )
        self.ready_frame.configure(bg=p["bg"])
        self.zip_row.configure(bg=p["bg"])
        self.save_button.apply_theme(p, p["bg"])
        self.install_button.apply_theme(p, p["bg"])
        self.ready_sub_row.configure(bg=p["bg"])
        self.footer.configure(bg=p["bg"])
        self.blind_badge.configure(fg=p["fg_muted"], bg=p["bg"])

        # Header icon
        header_icon = make_app_icon(36, accent=p["accent"])
        self._header_icon_photo = ImageTk.PhotoImage(header_icon)
        self.icon_label.configure(image=self._header_icon_photo)

        # Status card colors depend slightly on tone (paused/error)
        self._apply_status_card_theme()

        # Buttons on main background
        self.theme_button.apply_theme(p, p["bg"])
        self.seed_input.apply_theme(p, p["bg"])
        self.random_button.apply_theme(p, p["bg"])
        self.export_button.apply_theme(p, p["bg"])
        self.play_button.apply_theme(p, p["bg"])
        self.open_button.apply_theme(p, p["bg"])
        self.advanced_button.apply_theme(p, p["bg"])

        # Advanced drawer
        self.advanced_frame.configure(bg=p["card"], highlightbackground=p["card_border"])
        for frame in self._adv_frames:
            frame.configure(bg=p["card"])
        for lbl in self._adv_labels:
            is_muted = lbl.cget("font") in ("{Segoe UI} 8", "Segoe UI 8") or lbl is self.workspace_label
            lbl.configure(fg=p["fg_muted"] if is_muted else p["fg"], bg=p["card"])
        for sw in self._adv_switches:
            sw.apply_theme(p, p["card"])
        self._adv_divider1.configure(bg=p["divider"])
        self._adv_divider2.configure(bg=p["divider"])
        for btn in (self.adv_open_button, self.adv_reveal_button, self.copy_seed_button, self.import_button, self.generate_button):
            btn.apply_theme(p, p["card"])

        # ttk Combobox & Scrollbar styling
        try:
            self._style.theme_use("clam")
        except tk.TclError:
            pass
        self._style.configure(
            "App.TCombobox",
            fieldbackground=p["input_bg"],
            background=p["secondary_bg"],
            foreground=p["fg"],
            arrowcolor=p["fg_muted"],
            bordercolor=p["input_border"],
            lightcolor=p["input_border"],
            darkcolor=p["input_border"],
            padding=(6, 4),
        )
        self._style.map(
            "App.TCombobox",
            fieldbackground=[("readonly", p["input_bg"])],
            foreground=[("readonly", p["fg"])],
            selectbackground=[("readonly", p["input_bg"])],
            selectforeground=[("readonly", p["fg"])],
        )
        self.root.option_add("*TCombobox*Listbox.background", p["card"])
        self.root.option_add("*TCombobox*Listbox.foreground", p["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")

        _apply_windows_titlebar_theme(self.root, dark=(self.theme_name == "dark"))

    def _apply_status_card_theme(self) -> None:
        p = self.palette
        if self.status_tone == "paused":
            card_bg = p["warning_bg"]
            border = p["warning_border"]
            fg = p["warning_fg"]
            dot = p["dot_paused"]
        elif self.status_tone == "error":
            card_bg = p["danger_bg"]
            border = p["danger_border"]
            fg = p["danger_fg"]
            dot = p["dot_error"]
        else:
            card_bg = p["card"]
            border = p["card_border"]
            fg = p["fg"]
            dot = {
                "active": p["dot_active"],
                "ready": p["dot_ready"],
            }.get(self.status_tone, p["dot_idle"])

        self.status_card.configure(bg=card_bg, highlightbackground=border)
        self.status_top.configure(bg=card_bg)
        self.status_dot.configure(bg=card_bg)
        self.status_dot.delete("all")
        dot_img = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        ImageDraw.Draw(dot_img).ellipse([4, 4, 35, 35], fill=_hex_to_rgba(dot))
        self._dot_photo = ImageTk.PhotoImage(dot_img.resize((10, 10), Image.Resampling.LANCZOS))
        self.status_dot.create_image(0, 0, anchor="nw", image=self._dot_photo)
        self.status_label.configure(bg=card_bg, fg=fg)
        self.status_actions.configure(bg=card_bg)
        self.details_frame.configure(bg=card_bg)
        self.progress.apply_theme(p, card_bg)
        self.resume_button.apply_theme(p, card_bg)
        self.cancel_button.apply_theme(p, card_bg)
        self.details_toggle.apply_theme(p, card_bg)
        self.details_text.configure(
            bg=p["log_bg"],
            fg=p["log_fg"],
            highlightbackground=p["card_border"],
            highlightcolor=p["card_border"],
            insertbackground=p["log_fg"],
        )

    # --- Preferences & Options ---

    def current_generation_options(self) -> dict[str, Any]:
        try:
            attempts = int(self.max_attempts.get())
        except ValueError:
            attempts = 4
        attempts = max(MIN_ATTEMPTS, min(MAX_ATTEMPTS, attempts))
        return {
            "style_family": _STYLE_FROM_LABEL.get(self.style_family_label.get(), "auto"),
            "accessory_density": _ACCESSORY_FROM_LABEL.get(self.accessory_density_label.get(), "normal"),
            "interior_enabled": bool(self.interior_enabled.get()),
            "steering_side": _STEERING_FROM_LABEL.get(self.steering_side_label.get(), "random"),
            "morphs_enabled": bool(self.morphs_enabled.get()),
            "max_attempts": attempts,
        }

    def _profile_id(self) -> str:
        value = self.generation_profile.get()
        return "playable-v3" if value == _V3_LABEL else value or default_generation_profile()

    def snapshot_prefs(self) -> UiPrefs:
        opts = self.current_generation_options()
        geom: str | None = None
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y()
            if self.root.winfo_ismapped():
                geom = f"+{x}+{y}"
        except tk.TclError:
            geom = self.prefs.window_geometry
        return UiPrefs(
            theme=self.theme_name,
            mode=self.play_mode.get() if self.play_mode.get() in MODES else "Verified",
            auto_launch=bool(self.auto_launch.get()),
            blind_mode=bool(self.blind.get()),
            generation_profile=self._profile_id(),
            auto_install=self.auto_install.get(),
            install_folder=self.install_folder,
            manufacturer=self.manufacturer_input.get().strip(),
            style_family=opts["style_family"],
            interior_enabled=opts["interior_enabled"],
            steering_side=opts["steering_side"],
            accessory_density=opts["accessory_density"],
            morphs_enabled=opts["morphs_enabled"],
            max_attempts=opts["max_attempts"],
            window_geometry=geom or self.prefs.window_geometry,
        )

    def _persist_prefs(self) -> None:
        self.prefs = self.snapshot_prefs()
        self.blind_badge.configure(text="Blind mode on" if self.prefs.blind_mode else "Blind mode off")
        try:
            save_prefs(self.workspace, self.prefs)
        except OSError:
            pass

    # --- Layout Toggles ---

    def toggle_advanced(self) -> None:
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.advanced_button.set_text("▾ Advanced")
            self.advanced_frame.pack(fill="x", pady=(10, 0))
        else:
            self.advanced_button.set_text("▸ Advanced")
            self.advanced_frame.pack_forget()
        self._fit_window_height()

    def toggle_details(self) -> None:
        self.details_open = not self.details_open
        if self.details_open:
            self.details_toggle.set_text("▾ Details")
            self.details_frame.pack(fill="x", pady=(8, 0))
        else:
            self.details_toggle.set_text("▸ Details")
            self.details_frame.pack_forget()
        self._fit_window_height()

    def _fit_window_height(self, *, initial: bool = False) -> None:
        try:
            self.root.update_idletasks()
            req_h = max(320, self.outer.winfo_reqheight() + 4)
            width = self.DEFAULT_WIDTH if initial else max(self.DEFAULT_WIDTH, self.root.winfo_width())
            if initial and self.prefs.window_geometry and self.prefs.window_geometry.startswith(("+", "-")):
                self.root.geometry(f"{width}x{req_h}{self.prefs.window_geometry}")
            else:
                self.root.geometry(f"{width}x{req_h}")
        except tk.TclError:
            pass

    # --- User Actions ---

    def random_seed(self) -> None:
        self.seed_input.set_seed(secrets.token_urlsafe(12))
        self.seed_input.entry.focus_set()

    def _update_manufacturer_visibility(self, _event=None) -> None:
        if self.input_mode.get() == "Inspired":
            if not self.brand_row.winfo_manager():
                self.brand_row.pack(fill="x", pady=(0, 10), after=self.seed_row)
        else:
            self.brand_row.pack_forget()
        self._fit_window_height()

    def import_code(self):
        from tkinter import simpledialog, messagebox
        from .replay import decode
        if self.active or self.in_flight:
            return
        code = simpledialog.askstring("Replay vehicle", "Paste AS1 code to generate", parent=self.root)
        if code:
            try:
                record = decode(code.strip())
            except ValueError as exc:
                messagebox.showerror("Replay", str(exc))
                return
            self.seed_input.set_seed(record["seed"])
            self.generate(export=True, replay=record)

    def generate(self, *, export: bool, replay=None) -> None:
        if self.active or self.in_flight:
            return
        seed = self.seed_input.get_seed()
        self.last_seed = seed
        auto_launch = bool(self.auto_launch.get()) if export else False
        runtime_validation = export and self.play_mode.get() == "Verified"
        self.play_when_ready = export and self.play_mode.get() == "Play"
        generation_profile = self._profile_id()
        gen_options = self.current_generation_options()
        if not replay and generation_profile in {"playable-v2", "playable-v3"}:
            gen_options["brand_dna_revision"] = "brand-dna-v3"
        if not replay and self.input_mode.get() == "Inspired":
            # Touring 2 uses the bounded shape/power shortlist; Touring 1 stays
            # on the legacy Inspired V2 selector for historical comparison.
            gen_options["input_mode"] = (
                "inspired-v2" if self.assembly.get() == "Touring 1" else "inspired-v5"
            )
            gen_options["brand_dna_revision"] = "brand-dna-v3"
            from .brand_identity import ManufacturerInputError, validate_manufacturer
            try:
                manufacturer = validate_manufacturer(self.manufacturer_input.get())
            except ManufacturerInputError as exc:
                self._set_status(str(exc), "error")
                return
            if manufacturer:
                gen_options["manufacturer"] = manufacturer
        if not replay and (
            self.assembly.get() == "Touring 2"
            or (self.input_mode.get() == "Inspired" and self.assembly.get() == "Original")
        ):
            gen_options["assembly"] = "touring-2"
        elif not replay and self.assembly.get() == "Touring 1":
            gen_options["assembly"] = "touring-1"
        if not replay and self.gearing.get() != "Profile":
            gen_options["gearing"] = self.gearing.get().lower()
        if not replay and generation_profile not in ("playable-v2","playable-v3") and (
                {"input_mode", "assembly", "gearing"} & gen_options.keys()):
            self._set_status("Choose Playable V2 or V3 in Advanced for these options.", "error")
            return

        self.job_id = None
        self.artifact = None
        self.last_report = None
        self.revealed_report = None
        self.can_export = False
        self.is_paused = False
        self.revealed = False
        self._set_details_text("")
        self.set_active(True)
        self._set_status("Preparing your mystery car...", "active")

        kwargs: dict[str, Any] = {
            "export": export,
            "auto_launch": auto_launch,
            "runtime_validation": runtime_validation,
            "generation_profile": generation_profile,
        }
        if generation_profile in {"playable-v2", "playable-v3"} and _accepts_generation_options(self.service.start):
            kwargs["generation_options"] = gen_options

        if replay:
            kwargs.update(generation_profile=replay["profile"], generation_options=replay["options"],
                          edge_biased=replay["edge"], candidate_index=replay["attempt"],
                          gearing_version=replay["gearing"], replay=replay)
            seed = self.last_seed = replay["seed"]
        self.submit(lambda: self.service.start(seed, **kwargs), self.show_status)

    def resume_current(self) -> None:
        job_id = self.job_id
        if job_id is None or self.active or self.in_flight or not (self.is_paused or self.can_export):
            return
        auto_launch = bool(self.auto_launch.get())
        runtime_validation = self.play_mode.get() == "Verified"
        self.play_when_ready = self.play_mode.get() == "Play"
        self.is_paused = False
        self.set_active(True)
        self._set_status("Waiting for isolated Automation foreground access...", "active")
        self.submit(
            lambda: self.service.request_export(
                job_id, auto_launch=auto_launch, runtime_validation=runtime_validation
            ),
            self.show_status,
        )

    export_current = resume_current

    def open_output(self) -> None:
        target = self.artifact.parent if self.artifact is not None else self.workspace
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except (OSError, AttributeError) as exc:
            self._set_status(str(exc), "error")

    def open_workspace_or_output(self) -> None:
        self.open_output()

    def save_zip(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save ZIP", defaultextension=".zip", confirmoverwrite=False,
            initialfile=(self.last_report or {}).get("zip_filename", "Untitled.zip"), filetypes=[("BeamNG mod", "*.zip")],
        )
        if path:
            self._publish_zip(Path(path), install=False)

    def install_zip(self, *, automatic: bool = False) -> None:
        folder = Path(self.install_folder) if self.install_folder else beamng_user_folder()
        if not automatic or folder is None or not folder.is_dir():
            selected = filedialog.askdirectory(
                parent=self.root, initialdir=str(folder) if folder else None, mustexist=True,
                title="Choose BeamNG user folder (Launcher → Manage User Folder → Open in Explorer)",
            )
            if not selected:
                if automatic:
                    self._after_export()
                return
            folder = Path(selected)
        self._publish_zip(folder, install=True, automatic=automatic)

    def _publish_zip(self, path: Path, *, install: bool, automatic: bool = False,
                     replace_digest: str | None = None) -> None:
        job_id = self.job_id
        if not job_id or self.in_flight or not self._is_playable():
            return

        def copy() -> Report:
            try:
                if install:
                    return self.archives.install(job_id, path, automatic=automatic, replace_digest=replace_digest)
                return self.archives.save(job_id, path, replace_digest=replace_digest)
            except (ValueError, OSError) as exc:
                return {"error": str(exc)}

        def done(result: Report) -> None:
            if result.get("conflict"):
                if messagebox.askyesno("Replace ZIP?", f"Replace the different archive at {result['path']}?",
                                       parent=self.root, default="no"):
                    self._publish_zip(path, install=install, automatic=automatic, replace_digest=result["conflict"])
                    return
                self._set_status("The existing ZIP was kept.", "ready")
            elif result.get("error") or result.get("choose_folder"):
                self._set_status(result.get("error") or "Choose a valid BeamNG user folder.", "error")
            elif install:
                selected = result["path"].parent.parent
                self.install_folder = None if selected == beamng_user_folder() else str(selected)
                self._persist_prefs()
                msg = "Already installed." if result["duplicate"] else "Installed to BeamNG."
                self._set_status(msg + " If BeamNG is open, refresh mods or restart.", "ready")
            else:
                self._set_status("ZIP already saved." if result["duplicate"] else "ZIP saved.", "ready")
            self._fit_window_height()
            if automatic:
                self._after_export()

        self._set_status("Installing to BeamNG..." if install else "Saving ZIP...", "active")
        self.submit(copy, done)

    def _after_export(self) -> None:
        if self.play_when_ready:
            self.play_when_ready = False
            self.play_current()
        elif not self.blind.get() and not self.revealed:
            self.reveal()

    def play_current(self) -> None:
        if self.job_id and not self.active and not self.in_flight and self._is_playable():
            job_id = self.job_id
            self.submit(
                lambda: self.service.play(job_id),
                lambda _: self._set_status("Launching BeamNG with your mystery car...", "ready")
                if not self.auto_install.get() else None,
            )

    def cancel(self) -> None:
        job_id = self.job_id
        if job_id is None or not self.active or self.in_flight:
            return
        self.stop_polling()
        self._set_status("Stopping generation...", "active")
        self.submit(lambda: self.service.cancel(job_id), self.show_status)

    def poll(self) -> None:
        self.poll_timer = None
        job_id = self.job_id
        if job_id is not None and self.active:
            self.submit(lambda: self.service.status(job_id), self.show_status)

    def copy_reproduction_info(self) -> None:
        planned_options = self.current_generation_options()
        if self._profile_id() in {"playable-v2", "playable-v3"}:
            planned_options["brand_dna_revision"] = "brand-dna-v3"
            if self.input_mode.get() == "Inspired":
                planned_options["input_mode"] = (
                    "inspired-v2" if self.assembly.get() == "Touring 1" else "inspired-v5"
                )
                manufacturer = self.manufacturer_input.get().strip()
                if manufacturer:
                    planned_options["manufacturer"] = manufacturer
        info = {
            "seed": self.seed_input.get_seed() or self.last_seed,
            "generation_profile": self._profile_id(),
            "mode": self.play_mode.get(),
            "generation_options": planned_options,
        }
        if self.job_id:
            info["job_id"] = self.job_id
        if self.job_id and not self.active:
            try:
                text = self.service.replay_code(self.job_id)
            except ValueError as exc:
                self._set_status(str(exc), "error")
                return
        else:
            text = json.dumps(info, ensure_ascii=False, indent=2)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.copy_seed_button.set_text("Copied!")
            if self.copy_reset_timer is not None:
                try:
                    self.root.after_cancel(self.copy_reset_timer)
                except tk.TclError:
                    pass
            self.copy_reset_timer = self.root.after(1400, lambda: self._safe_set_copy_label("Copy code"))
        except tk.TclError:
            pass

    def _safe_set_copy_label(self, text: str) -> None:
        if not self.closing:
            try:
                self.copy_seed_button.set_text(text)
            except tk.TclError:
                pass

    # --- Status & Reporting ---

    def _set_status(self, message: str, tone: str) -> None:
        self.status_text.set(message)
        self.status_tone = tone
        self._apply_status_card_theme()

    def _is_playable(self) -> bool:
        report = self.last_report or {}
        return bool((report.get("state") or report.get("status")) == "complete"
                    and self.artifact is not None and self.artifact.suffix.casefold() == ".zip")

    def show_status(self, result: Report) -> None:
        self.last_report = result
        job_id = result.get("job_id")
        if isinstance(job_id, str):
            self.job_id = job_id

        state = str(result.get("state") or result.get("status") or "").casefold()
        phase = str(result.get("phase") or result.get("stage") or "").casefold()
        artifact = result.get("beamng_zip") or result.get("vehicle_file")
        self.artifact = Path(artifact) if isinstance(artifact, str) else None
        self.is_paused = state == "paused"
        self.can_export = (
            self.artifact is not None
            and phase != "candidates_exhausted"
            and (not result.get("beamng_zip") or state in {"failed", "paused"})
        )

        message, tone = friendly_status_message(result)
        self._set_status(message, tone)
        self._refresh_details_text()

        is_running = state in _RUNNING_STATES and self.job_id is not None
        self.set_active(is_running)

        if self.active:
            self.stop_polling()
            self.poll_timer = self.root.after(500, self.poll)
        elif state == "complete":
            if result.get("beamng_zip") and self.auto_install.get():
                self.install_zip(automatic=True)
            else:
                self._after_export()

        self._sync_visibility()

    def blind_changed(self) -> None:
        self._persist_prefs()
        if self.blind.get():
            self.revealed = False
            self.revealed_report = None
            self._refresh_details_text()
        elif not self.active and self.job_id is not None:
            self.reveal()

    def reveal(self) -> None:
        job_id = self.job_id
        if job_id is None or self.active or self.in_flight or self.revealed:
            return
        self.blind.set(False)
        self._persist_prefs()
        self.submit(lambda: self.service.report(job_id, reveal=True), self.show_report)

    def show_report(self, report: Report) -> None:
        if not self.blind.get():
            self.revealed = True
            self.revealed_report = report
            self._refresh_details_text()
            if not self.details_open:
                self.toggle_details()

    def _refresh_details_text(self) -> None:
        if self.revealed and self.revealed_report is not None:
            text = json.dumps(self.revealed_report, ensure_ascii=False, indent=2, default=str)
            power = self.revealed_report.get("power_target")
            if power:
                actual = power.get("realized_kw")
                output = "awaiting native calculation" if actual is None else f"{actual:.1f} kW in Automation"
                text = f"Requested {power['requested_kw']:.1f} kW · {output}\n\n" + text
        elif self.last_report is not None:
            # Show technical status/error info without leaking hidden design specs
            safe = {
                k: v
                for k, v in self.last_report.items()
                if k
                in {
                    "job_id",
                    "status",
                    "state",
                    "phase",
                    "stage",
                    "candidate_index",
                    "runtime_validation_status",
                    "repair_summary",
                    "error",
                    "message",
                    "detail",
                    "timings",
                }
                and v is not None
            }
            text = json.dumps(safe, ensure_ascii=False, indent=2, default=str)
        else:
            text = ""
        self._set_details_text(text)

    def _set_details_text(self, text: str) -> None:
        self.details_text.configure(state="normal")
        self.details_text.delete("1.0", "end")
        if text:
            self.details_text.insert("1.0", text)
        self.details_text.configure(state="disabled")

    def set_active(self, active: bool) -> None:
        if active != self.active:
            if active:
                self.progress.pack(fill="x", pady=(10, 0))
                self.progress.start()
            else:
                self.progress.stop()
                self.progress.pack_forget()
        self.active = active
        self.update_actions()
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        # Status actions row (Resume / Cancel) + inline Details toggle in status_top
        for child in (self.resume_button, self.cancel_button, self.details_toggle):
            child.pack_forget()

        if self.last_report is not None or self.revealed_report is not None:
            self.status_label.configure(wraplength=290)
            self.details_toggle.pack(side="right", padx=(8, 0), before=self.status_label)
        else:
            self.status_label.configure(wraplength=370)

        show_actions = False
        if self.is_paused and not self.active:
            self.resume_button.pack(side="left", padx=(0, 8))
            show_actions = True
        if self.active and self.job_id is not None:
            self.cancel_button.pack(side="left", padx=(0, 8))
            show_actions = True

        if show_actions:
            self.status_actions.pack(fill="x", pady=(10, 0), before=self.details_frame if self.details_open else None)
        else:
            self.status_actions.pack_forget()

        # Ready / Play section
        if not self.active and self._is_playable():
            if not self.ready_frame.winfo_ismapped():
                self.ready_frame.pack(fill="x", pady=(2, 8), before=self.footer)
        else:
            self.ready_frame.pack_forget()

        self._fit_window_height()

    def update_actions(self) -> None:
        start_allowed = not self.active and not self.in_flight
        self.export_button.configure(state="normal" if start_allowed else "disabled")
        self.generate_button.configure(state="normal" if start_allowed else "disabled")
        self.random_button.configure(state="normal" if start_allowed else "disabled")
        self.cancel_button.configure(state="normal" if self.job_id and self.active and not self.in_flight else "disabled")
        self.resume_button.configure(state="normal" if (self.is_paused or self.can_export) and start_allowed else "disabled")
        reveal_enabled = bool(self.job_id and start_allowed and not self.revealed)
        self.adv_reveal_button.configure(state="normal" if reveal_enabled else "disabled")
        self.open_button.configure(state="normal" if self.artifact is not None else "disabled")
        for button in (self.play_button, self.save_button, self.install_button):
            button.configure(state="normal" if start_allowed and self._is_playable() else "disabled")

    # --- Non-blocking Executor ---

    def submit(self, action: Callable[[], Report], callback: Callable[[Report], None]) -> None:
        self.in_flight = True
        self.update_actions()
        future = self.executor.submit(action)
        future.add_done_callback(lambda completed: self.completed.put((completed, callback)))

    def drain_completions(self) -> None:
        self.drain_timer = None
        while True:
            try:
                future, callback = self.completed.get_nowait()
            except Empty:
                break
            self.in_flight = False
            try:
                callback(future.result())
            except Exception as exc:
                self._set_status(str(exc) or type(exc).__name__, "error")
                self.set_active(False)
            self.update_actions()
        if not self.closing:
            self.drain_timer = self.root.after(50, self.drain_completions)

    def stop_polling(self) -> None:
        if self.poll_timer is not None:
            try:
                self.root.after_cancel(self.poll_timer)
            except tk.TclError:
                pass
            self.poll_timer = None

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self._persist_prefs()
        self.stop_polling()
        self.progress.stop()
        if self.copy_reset_timer is not None:
            try:
                self.root.after_cancel(self.copy_reset_timer)
            except tk.TclError:
                pass
            self.copy_reset_timer = None
        if self.drain_timer is not None:
            try:
                self.root.after_cancel(self.drain_timer)
            except tk.TclError:
                pass
            self.drain_timer = None
        self.executor.shutdown(wait=False, cancel_futures=True)
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> None:
    _enable_windows_dpi_awareness()
    from .jobs import JobService

    root = tk.Tk()
    VehicleGeneratorWindow(root, JobService())
    root.mainloop()


if __name__ == "__main__":
    main()
