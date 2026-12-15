"""Persistent UI preferences for the desktop app (strictly separate from seed state)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .generation_profiles import GENERATION_PROFILES, PLAYABLE_V2_PROFILE

PREFS_FILENAME = "ui_prefs.json"

THEMES = ("light", "dark")
MODES = ("Fast", "Verified", "Play")
STYLE_FAMILIES = (
    "auto",
    "economy",
    "factory",
    "luxury",
    "sport",
    "street_tuner",
    "rally",
    "offroad",
    "commercial",
    "classic",
    "experimental",
    "sleeper",
    "minimalist",
    "cursed",
)
ACCESSORY_DENSITIES = ("normal", "clean", "loaded")
STEERING_SIDES = ("random", "lhd", "rhd")
MIN_ATTEMPTS = 1
MAX_ATTEMPTS = 8


def default_generation_profile() -> str:
    """Default for a new setup. Explicit user preferences take precedence."""
    return PLAYABLE_V2_PROFILE


@dataclass(frozen=True)
class UiPrefs:
    """Ordinary UI preferences stored outside any seed or job state."""

    theme: str = "dark"
    mode: str = "Verified"
    auto_launch: bool = True
    blind_mode: bool = True
    generation_profile: str = ""
    style_family: str = "auto"
    interior_enabled: bool = True
    steering_side: str = "random"
    accessory_density: str = "normal"
    morphs_enabled: bool = True
    max_attempts: int = 4
    window_geometry: str | None = None
    auto_install: bool = False
    install_folder: str | None = None
    manufacturer: str = ""

    def __post_init__(self) -> None:
        if not self.generation_profile:
            object.__setattr__(self, "generation_profile", default_generation_profile())

    def generation_options(self) -> dict[str, Any]:
        """Build the generation_options payload expected by JobService.start."""
        return {
            "style_family": self.style_family,
            "accessory_density": self.accessory_density,
            "interior_enabled": bool(self.interior_enabled),
            "steering_side": self.steering_side,
            "morphs_enabled": bool(self.morphs_enabled),
            "max_attempts": int(self.max_attempts),
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: object) -> UiPrefs:
        defaults = cls()
        if not isinstance(raw, dict):
            return defaults

        def pick_choice(key: str, allowed: tuple[str, ...], fallback: str) -> str:
            val = raw.get(key)
            return val if isinstance(val, str) and val in allowed else fallback

        def pick_bool(key: str, fallback: bool) -> bool:
            val = raw.get(key)
            return val if isinstance(val, bool) else fallback

        raw_attempts = raw.get("max_attempts")
        if isinstance(raw_attempts, int) and not isinstance(raw_attempts, bool):
            attempts = max(MIN_ATTEMPTS, min(MAX_ATTEMPTS, raw_attempts))
        else:
            attempts = defaults.max_attempts

        raw_geom = raw.get("window_geometry")
        geometry = raw_geom if isinstance(raw_geom, str) and _valid_geometry(raw_geom) else None

        profile = pick_choice("generation_profile", GENERATION_PROFILES, defaults.generation_profile)
        folder = raw.get("install_folder")
        manufacturer = raw.get("manufacturer")

        return cls(
            theme=pick_choice("theme", THEMES, defaults.theme),
            mode=pick_choice("mode", MODES, defaults.mode),
            auto_launch=pick_bool("auto_launch", defaults.auto_launch),
            blind_mode=pick_bool("blind_mode", defaults.blind_mode),
            generation_profile=profile,
            style_family=pick_choice("style_family", STYLE_FAMILIES, defaults.style_family),
            interior_enabled=pick_bool("interior_enabled", defaults.interior_enabled),
            steering_side=pick_choice("steering_side", STEERING_SIDES, defaults.steering_side),
            accessory_density=pick_choice("accessory_density", ACCESSORY_DENSITIES, defaults.accessory_density),
            morphs_enabled=pick_bool("morphs_enabled", defaults.morphs_enabled),
            max_attempts=attempts,
            window_geometry=geometry,
            auto_install=pick_bool("auto_install", False),
            install_folder=folder if isinstance(folder, str) and Path(folder).is_absolute() else None,
            manufacturer=manufacturer.strip() if isinstance(manufacturer, str) else "",
        )


def _valid_geometry(value: str) -> bool:
    """Validate a Tk geometry string (either '+x+y' position or 'WxH+x+y')."""
    text = value.strip()
    if not text or len(text) > 32:
        return False
    # Allow position-only '+x+y' (including negative offsets like '+100-50' or '-100+50')
    # or full 'WxH+x+y'.
    parts = text.replace("-", "+-").split("+")
    if parts[0]:
        size = parts[0].split("x")
        if len(size) != 2:
            return False
        try:
            w, h = int(size[0]), int(size[1])
        except ValueError:
            return False
        if w < 300 or h < 200 or w > 4000 or h > 3000:
            return False
    offsets = [p for p in parts[1:] if p != ""]
    if len(offsets) not in (0, 2):
        return False
    for off in offsets:
        try:
            val = int(off)
        except ValueError:
            return False
        if abs(val) > 10000:
            return False
    return bool(parts[0] or len(offsets) == 2)


def prefs_path(workspace: Path) -> Path:
    return Path(workspace) / PREFS_FILENAME


def load_prefs(workspace: Path) -> UiPrefs:
    """Load UI preferences from <workspace>/ui_prefs.json, falling back cleanly to defaults."""
    path = prefs_path(workspace)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return UiPrefs()
    return UiPrefs.from_dict(raw)


def save_prefs(workspace: Path, prefs: UiPrefs) -> Path:
    """Atomically write UI preferences to <workspace>/ui_prefs.json."""
    path = prefs_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(prefs.to_dict(), ensure_ascii=True, indent=2) + "\n").encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        stream.write(payload)
        temp = Path(stream.name)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return path
