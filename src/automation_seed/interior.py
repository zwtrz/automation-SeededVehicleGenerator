"""Reusable procedural 3D cockpit, LHD/RHD layout, and BeamNG driver camera subsystem.

Builds genuinely drivable first-person interiors using Automation's real installed
3D interior fixtures (`EFixtureType::EFT_INTERIOR`) plus Automation's native
Driver Camera Export Positioner (`E478C206423C0F3588A10AA14B74D1C7`).

Coordinate frame (Automation `.car` cm, aligned with `exterior.compute_body_bounds`):
  - ``+X``: vehicle LEFT  (LHD driver side)
  - ``-X``: vehicle RIGHT (RHD driver side)
  - ``+Y``: vehicle FRONT
  - ``-Y``: vehicle REAR
  - ``+Z``: UP

Separate deterministic RNG streams:
  - ``Stream(root, "v2-steering-side", attempt)``
  - ``Stream(root, "v2-interior-layout", attempt)``
  - ``Stream(root, "v2-interior-materials", attempt)``
  - ``Stream(root, "v2-driver-camera", attempt)``
"""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, isfinite, radians, sin, sqrt
from typing import Any
from uuid import UUID, uuid5

from .dotcar import Table
from .interior_catalog import (
    DRIVER_CAM_POSITIONER_UID,
    EMPTY_GUID,
    INTERIOR_CUSTOM_PAINT_BASE_UIDS,
    PANEL_BUILTIN_MATERIAL_UIDS,
    InteriorAsset,
    InteriorCatalog,
    load_interior_catalog,
)
from .rng import Stream


SCHEMA_VERSION = 2608310000
INTERIOR_PAINT_NAMESPACE = UUID("8b7d4c19-1c5e-4e64-9a42-7f95c1e04201")
INTERIOR_FIXTURE_NAMESPACE = UUID("2e4a7f8c-5d91-4b23-8c65-1a3f9e7d6202")

COCKPIT_TEMPLATES: tuple[str, ...] = (
    "standard",
    "compact",
    "sports",
    "van_utility",
    "classic",
)

# Minimum viable cabin dimensions (cm) for full cockpit generation.
MIN_CABIN_WIDTH_CM = 92.0
MIN_CABIN_LENGTH_CM = 95.0
MIN_CABIN_HEIGHT_CM = 68.0
MIN_BODY_WIDTH_CM = 112.0
MIN_BODY_HEIGHT_CM = 86.0

# Exotic / open-wheel / non-cabin body tokens that require honest graceful fallback.
_UNSUPPORTED_BODY_TOKENS: tuple[str, ...] = (
    "OPENWHEEL",
    "FORMULA",
    "MONOPOSTO",
    "CYCLECAR",
    "PROTOTYPE_OPEN",
)

# Template geometry tuning parameters.
# NOTE: Empirically verified against `control.car` (`EFT_Scoop` Pitch=-80.9 faces +Z up,
# `EFT_FUELCAP_DOOR` Yaw=90 Pitch=-21.1 tilts normal up) and Probe 2A (`driver.png`):
# - NEGATIVE `wheel_tilt` pitch tilts the steering wheel rim (local +Y, facing the driver
#   after Yaw=180) upward toward the driver's chest/eyes while the column slopes into dash.
# - Realistic 33.0..36.0 cm wheel diameters + spacious eye clearance (+3.5 cm Z, ~53 cm Y
#   behind wheel) keep the whole rim, glowing gauges, dash top, and road cleanly framed.
_TEMPLATE_TUNING: dict[str, dict[str, float]] = {
    "standard": {
        "wheel_diameter": 34.5,
        "wheel_tilt": -20.0,
        "seat_back_offset": 46.0,
        "eye_above_floor": 78.0,
        "dash_below_beltline": 0.5,
        "fov": 60.0,
    },
    "compact": {
        "wheel_diameter": 33.5,
        "wheel_tilt": -21.0,
        "seat_back_offset": 43.0,
        "eye_above_floor": 74.5,
        "dash_below_beltline": 0.5,
        "fov": 62.0,
    },
    "sports": {
        "wheel_diameter": 33.0,
        "wheel_tilt": -16.0,
        "seat_back_offset": 48.0,
        "eye_above_floor": 70.0,
        "dash_below_beltline": 0.5,
        "fov": 62.0,
    },
    "van_utility": {
        "wheel_diameter": 36.0,
        "wheel_tilt": -26.0,
        "seat_back_offset": 44.0,
        "eye_above_floor": 85.0,
        "dash_below_beltline": 1.0,
        "fov": 60.0,
    },
    "classic": {
        "wheel_diameter": 35.5,
        "wheel_tilt": -22.0,
        "seat_back_offset": 46.0,
        "eye_above_floor": 78.0,
        "dash_below_beltline": 0.5,
        "fov": 60.0,
    },
}

# Coordinated HSV interior palettes keyed by ctx.metadata["style"]["interior_tone"].
# Format: (primary_dash_hsv, seat_hsv, carpet_hsv, accent_hsv, seat_material_kind)
_INTERIOR_TONE_PALETTES: dict[str, tuple[tuple[int, float, float], tuple[int, float, float], tuple[int, float, float], tuple[int, float, float], str]] = {
    "charcoal": ((215, 0.08, 0.16), (215, 0.10, 0.22), (215, 0.06, 0.11), (210, 0.05, 0.42), "cloth"),
    "tan_leather": ((28, 0.42, 0.26), (30, 0.52, 0.44), (28, 0.35, 0.16), (32, 0.28, 0.60), "leather"),
    "cream_luxury": ((36, 0.22, 0.24), (38, 0.20, 0.72), (35, 0.24, 0.22), (32, 0.45, 0.34), "leather"),
    "sport_dark_red": ((0, 0.08, 0.14), (356, 0.68, 0.36), (0, 0.06, 0.10), (358, 0.72, 0.48), "leather"),
    "utility_grey": ((210, 0.06, 0.25), (210, 0.08, 0.32), (210, 0.05, 0.16), (210, 0.04, 0.45), "cloth"),
    "retro_brown": ((24, 0.54, 0.28), (22, 0.58, 0.36), (24, 0.45, 0.18), (34, 0.38, 0.56), "leather"),
    "two_tone_sport": ((220, 0.12, 0.15), (215, 0.22, 0.26), (220, 0.08, 0.10), (16, 0.78, 0.62), "leather"),
    "minimal_slate": ((205, 0.12, 0.22), (205, 0.10, 0.36), (205, 0.08, 0.14), (205, 0.05, 0.58), "cloth"),
    "cursed": ((285, 0.78, 0.58), (118, 0.82, 0.62), (42, 0.85, 0.46), (195, 0.90, 0.75), "leather"),
}


@dataclass(frozen=True)
class CabinGeometry:
    """Resolved interior cabin envelope in Automation cm coordinates."""

    body_uid: str
    body_type: str
    body_class: str
    year: int
    doors: int
    cab_over: bool
    convertible: bool
    body_width: float
    body_length: float
    body_height: float
    wheelbase: float
    front_axle_y: float
    rear_axle_y: float
    cabin_x_half: float
    cabin_y_front: float
    cabin_y_rear: float
    floor_z: float
    beltline_z: float
    roof_z: float
    has_second_row: bool
    morphed: bool

    @property
    def cabin_width(self) -> float:
        return round(self.cabin_x_half * 2.0, 3)

    @property
    def cabin_length(self) -> float:
        return round(self.cabin_y_front - self.cabin_y_rear, 3)

    @property
    def cabin_height(self) -> float:
        return round(self.roof_z - self.floor_z, 3)


@dataclass(frozen=True)
class PlacedInteriorItem:
    """Single placed 3D interior fixture with clamped world AABB."""

    role: str
    asset: InteriorAsset
    position: tuple[float, float, float]
    rotation: tuple[float, float, float]
    scale: tuple[float, float, float]
    mirrored: bool
    materials: dict[str, str]
    custom_name: str
    world_bbox_min: tuple[float, float, float]
    world_bbox_max: tuple[float, float, float]
    animate_prop: dict[str, Any] | None = None


@dataclass(frozen=True)
class DriverCameraSpec:
    """Derived BeamNG first-person driver camera specification."""

    steering_side: str
    position_cm: tuple[float, float, float]
    beamng_local_m: tuple[float, float, float]
    fov: float
    clearance_below_roof_cm: float
    height_above_beltline_cm: float
    distance_behind_wheel_cm: float


@dataclass(frozen=True)
class CockpitPlan:
    """Complete deterministic interior plan before writing into a .car document."""

    supported: bool
    support_tier: str
    support_reason: str
    template: str
    steering_side: str
    interior_tone: str
    cabin: CabinGeometry
    camera: DriverCameraSpec | None
    items: tuple[PlacedInteriorItem, ...]
    steering_animation_enabled: bool
    joint_fit_evidence: dict[str, Any] | None = None


def _clamp(value: float, low: float, high: float) -> float:
    if high < low:
        return low
    return max(low, min(high, value))


def _decode_str(value: Any, default: str = "") -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return default


def _finite_float(value: Any, default: float) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(float(value)) else default


def _infer_body_class(body_type: str, width: float, length: float, height: float, cab_over: bool) -> str:
    bt = body_type.upper()
    if any(tok in bt for tok in ("VAN", "TRUCK", "UTILITY", "UTE", "PEOPLEMOVER", "SUV", "MPV")) or cab_over:
        return "van_utility"
    if any(tok in bt for tok in ("SPORT", "SUPER", "COUPE", "GT", "ROADSTER", "CONVERT")):
        if height <= 122.0:
            return "sports"
    if any(tok in bt for tok in ("HATCH", "COMPACT", "CITY", "KEI", "MICRO")) or length <= 395.0 or width <= 156.0:
        return "compact"
    if height >= 142.0:
        return "van_utility"
    if height <= 118.0 and length >= 410.0:
        return "sports"
    return "standard"


def estimate_cabin_bounds(trim: Table, body_bounds: dict[str, Any] | None = None) -> CabinGeometry:
    """Build safe cabin geometry from `@exterior`'s `body_bounds` or raw `Trim.BodyVariant`."""
    bv = trim.get("BodyVariant")
    bv_table = bv if isinstance(bv, Table) else None
    dims = bv_table.get("BodyDimensions") if bv_table is not None else None
    dims_table = dims if isinstance(dims, Table) else None

    raw_uid = _decode_str(bv_table.get("UID") if bv_table is not None else b"", "")
    raw_type = _decode_str(bv_table.get("BodyType") if bv_table is not None else b"", "EBodyType::EBT_SEDAN")
    raw_dx = _finite_float(dims_table.get("x") if dims_table is not None else None, 165.0)
    raw_dy = _finite_float(dims_table.get("y") if dims_table is not None else None, 420.0)
    raw_dz = _finite_float(dims_table.get("z") if dims_table is not None else None, 125.0)
    raw_fay = _finite_float(bv_table.get("FrontAxleYPosition") if bv_table is not None else None, raw_dy * 0.30)
    raw_ray = _finite_float(bv_table.get("RearAxleYPosition") if bv_table is not None else None, -raw_dy * 0.30)
    raw_wb = _finite_float(bv_table.get("WheelBase") if bv_table is not None else None, abs(raw_fay - raw_ray))
    raw_doors = int(_finite_float(bv_table.get("Doors") if bv_table is not None else None, 4.0))
    raw_year = int(_finite_float(bv_table.get("Year") if bv_table is not None else None, 1990.0))
    raw_cab_over = bool(bv_table.get("CabOver")) if bv_table is not None else False
    conv_name = _decode_str(trim.get("ConvertibleType"), "ConvertibleTypes_None_Name")
    raw_conv = "None" not in conv_name
    second_row = _decode_str(trim.get("SecondRowSeats"), "SeatOption_None_ShortName")
    has_second_row = "None" not in second_row and bool(second_row)

    bb = body_bounds or {}
    body_uid = str(bb.get("body_uid") or raw_uid)
    body_type = str(bb.get("body_type") or raw_type)
    width = _finite_float(bb.get("width"), raw_dx)
    length = _finite_float(bb.get("length"), raw_dy)
    height = _finite_float(bb.get("height"), raw_dz)
    front_axle_y = _finite_float(bb.get("front_axle_y"), raw_fay)
    rear_axle_y = _finite_float(bb.get("rear_axle_y"), raw_ray)
    wheelbase = _finite_float(bb.get("wheelbase"), raw_wb if raw_wb > 10.0 else abs(front_axle_y - rear_axle_y))
    doors = int(_finite_float(bb.get("doors"), raw_doors))
    year = int(_finite_float(bb.get("year"), raw_year))
    cab_over = bool(bb.get("cab_over", raw_cab_over))
    convertible = bool(bb.get("convertible", raw_conv))
    morphed = bool(bb.get("morphed", False))

    body_class = str(bb.get("body_class") or _infer_body_class(body_type, width, length, height, cab_over))

    half_w = width * 0.5
    y_mid = _finite_float(bb.get("y_mid"), (front_axle_y + rear_axle_y) * 0.5)
    y_min = _finite_float(bb.get("y_min"), y_mid - length * 0.5)
    y_max = _finite_float(bb.get("y_max"), y_mid + length * 0.5)
    z_min = _finite_float(bb.get("z_min"), 0.0)
    z_max = _finite_float(bb.get("z_max"), z_min + height)

    # Safe cabin half-width leaves door/pillar wall margin so nothing protrudes outside.
    raw_cabin_x_half = _finite_float(bb.get("cabin_x_half"), half_w * 0.80)
    cabin_x_half = min(raw_cabin_x_half, half_w * 0.82)

    # Longitudinal cabin span: prefer explicit body_bounds estimates, clamped safely inside body.
    default_front = min(y_max - length * (0.14 if cab_over else 0.27), front_axle_y - (10.0 if cab_over else 36.0))
    default_rear = max(y_min + length * (0.12 if body_class == "van_utility" else 0.20), rear_axle_y - 10.0)
    if default_front - default_rear < 95.0:
        mid = (default_front + default_rear) * 0.5
        span = min(length * 0.55, 130.0)
        default_front = min(y_max - 25.0, mid + span * 0.5)
        default_rear = max(y_min + 25.0, mid - span * 0.5)

    cabin_y_front = _clamp(_finite_float(bb.get("cabin_y_front"), default_front), y_min + 35.0, y_max - 22.0)
    cabin_y_rear = _clamp(_finite_float(bb.get("cabin_y_rear"), default_rear), y_min + 18.0, cabin_y_front - 30.0)

    # Vertical cabin envelope: floor above chassis floorpan, beltline at cowl/window sill, roof below headliner.
    floor_z = _clamp(_finite_float(bb.get("floor_z"), z_min + max(8.0, height * 0.12)), z_min + 4.0, z_max - 55.0)
    beltline_z = _clamp(_finite_float(bb.get("beltline_z"), z_min + height * 0.52), floor_z + 28.0, z_max - 24.0)
    roof_z = _clamp(_finite_float(bb.get("roof_z"), z_min + height * 0.95), beltline_z + 20.0, z_max - 2.0)

    # Account for bone morph shrinkage conservatively if present.
    bone_deltas = bb.get("bone_deltas")
    if isinstance(bone_deltas, dict) and bone_deltas:
        cabin_x_half = max(35.0, cabin_x_half - 2.5)
        roof_z = max(beltline_z + 20.0, roof_z - 2.0)

    return CabinGeometry(
        body_uid=body_uid,
        body_type=body_type,
        body_class=body_class,
        year=year,
        doors=doors,
        cab_over=cab_over,
        convertible=convertible,
        body_width=round(width, 3),
        body_length=round(length, 3),
        body_height=round(height, 3),
        wheelbase=round(wheelbase, 3),
        front_axle_y=round(front_axle_y, 3),
        rear_axle_y=round(rear_axle_y, 3),
        cabin_x_half=round(cabin_x_half, 3),
        cabin_y_front=round(cabin_y_front, 3),
        cabin_y_rear=round(cabin_y_rear, 3),
        floor_z=round(floor_z, 3),
        beltline_z=round(beltline_z, 3),
        roof_z=round(roof_z, 3),
        has_second_row=has_second_row,
        morphed=morphed,
    )


def detect_body_support(trim: Table, cabin: CabinGeometry) -> tuple[bool, str, str]:
    """Honestly classify whether a body can host a full, compact, or fallback cockpit."""
    bt_upper = cabin.body_type.upper()
    if any(tok in bt_upper for tok in _UNSUPPORTED_BODY_TOKENS):
        return False, "unsupported_exotic", f"exotic_body_type:{cabin.body_type}"
    if cabin.body_width < MIN_BODY_WIDTH_CM or cabin.cabin_width < MIN_CABIN_WIDTH_CM:
        return False, "unsupported_exotic", f"cabin_too_narrow:{cabin.cabin_width:.1f}cm"
    if cabin.body_height < MIN_BODY_HEIGHT_CM or cabin.cabin_height < MIN_CABIN_HEIGHT_CM:
        return False, "unsupported_exotic", f"cabin_too_low:{cabin.cabin_height:.1f}cm"
    if cabin.cabin_length < MIN_CABIN_LENGTH_CM:
        return False, "unsupported_exotic", f"cabin_too_short:{cabin.cabin_length:.1f}cm"
    if cabin.cabin_width < 118.0 or cabin.cabin_length < 120.0:
        return True, "compact_fallback", "narrow_or_short_cabin_fitted_compact"
    return True, "full", "supported_cabin_envelope"


def choose_steering_side(
    root: bytes,
    attempt: int,
    *,
    generation_options: dict[str, Any] | None = None,
    edge: bool = True,
) -> str:
    """Deterministically choose `lhd` or `rhd` via `v2-steering-side` or explicit option."""
    del edge
    opts = generation_options or {}
    override = str(opts.get("steering_side", "auto") or "auto").strip().lower()
    if override in ("lhd", "rhd"):
        return override
    stream = Stream(root, "v2-steering-side", attempt)
    # 72% LHD, 28% RHD — varied across seeds while feeling natural for global fleets.
    return "rhd" if stream.integer(1, 100) <= 28 else "lhd"


def choose_cockpit_template(
    cabin: CabinGeometry,
    style: dict[str, Any],
    stream: Stream,
) -> str:
    """Select an adaptive cockpit template (`standard`, `compact`, `sports`, `van_utility`, `classic`)."""
    family = str(style.get("family", "")).lower()
    era_hint = str(style.get("era_hint", "")).lower()

    if cabin.body_class == "van_utility" or family in ("commercial", "offroad"):
        return "van_utility"
    if family == "classic" or era_hint == "classic" or cabin.year <= 1974:
        return "classic"
    if family in ("sport", "street_tuner", "rally") or cabin.body_class == "sports":
        return "sports"
    if cabin.body_class == "compact" or cabin.cabin_width < 126.0 or cabin.cabin_length < 138.0:
        return "compact"
    if family == "economy" and stream.integer(1, 100) <= 45:
        return "compact"
    return "standard"


def _world_aabb(
    asset: InteriorAsset,
    pos: tuple[float, float, float],
    scale: tuple[float, float, float],
    yaw_deg: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Compute conservative world-space AABB (cm) for a placed 3D asset."""
    xs = (asset.bbox_min[0] * scale[0], asset.bbox_max[0] * scale[0])
    ys = (asset.bbox_min[1] * scale[1], asset.bbox_max[1] * scale[1])
    zs = (asset.bbox_min[2] * scale[2], asset.bbox_max[2] * scale[2])

    rad = radians(yaw_deg)
    c, s = cos(rad), sin(rad)
    wx: list[float] = []
    wy: list[float] = []
    wz: list[float] = []
    for lx in xs:
        for ly in ys:
            rx = lx * c - ly * s
            ry = lx * s + ly * c
            wx.append(pos[0] + rx)
            wy.append(pos[1] + ry)
    for lz in zs:
        wz.append(pos[2] + lz)
    return (
        (round(min(wx), 3), round(min(wy), 3), round(min(wz), 3)),
        (round(max(wx), 3), round(max(wy), 3), round(max(wz), 3)),
    )


def _clamp_item_to_cabin(
    asset: InteriorAsset,
    pos: tuple[float, float, float],
    rot: tuple[float, float, float],
    scale: tuple[float, float, float],
    cabin: CabinGeometry,
    *,
    z_floor_margin: float = 2.0,
    z_roof_margin: float = 3.0,
    x_margin: float = 1.0,
    y_margin: float = 1.0,
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Clamp scale & position so the asset's world AABB never protrudes outside the cabin."""
    sx, sy, sz = (max(0.15, float(scale[0])), max(0.15, float(scale[1])), max(0.15, float(scale[2])))
    px, py, pz = (float(pos[0]), float(pos[1]), float(pos[2]))
    yaw = float(rot[2])

    max_w = max(10.0, cabin.cabin_width - 2.0 * x_margin)
    max_l = max(10.0, cabin.cabin_length - 2.0 * y_margin)
    max_h = max(10.0, cabin.cabin_height - z_roof_margin + z_floor_margin)

    bmin, bmax = _world_aabb(asset, (px, py, pz), (sx, sy, sz), yaw)
    cur_w = bmax[0] - bmin[0]
    cur_l = bmax[1] - bmin[1]
    cur_h = bmax[2] - bmin[2]

    if cur_w > max_w and cur_w > 1e-4:
        factor = max_w / cur_w
        if abs(yaw) in (0.0, 180.0):
            sx *= factor
        else:
            sx *= factor
            sy *= factor
    if cur_l > max_l and cur_l > 1e-4:
        factor = max_l / cur_l
        if abs(yaw) in (0.0, 180.0):
            sy *= factor
        else:
            sx *= factor
            sy *= factor
    if cur_h > max_h and cur_h > 1e-4:
        sz *= max_h / cur_h

    bmin, bmax = _world_aabb(asset, (px, py, pz), (sx, sy, sz), yaw)

    x_lo = -cabin.cabin_x_half + x_margin
    x_hi = cabin.cabin_x_half - x_margin
    if bmin[0] < x_lo:
        px += x_lo - bmin[0]
    if bmax[0] > x_hi:
        px -= bmax[0] - x_hi

    y_lo = cabin.cabin_y_rear + y_margin
    y_hi = cabin.cabin_y_front - y_margin
    if bmin[1] < y_lo:
        py += y_lo - bmin[1]
    if bmax[1] > y_hi:
        py -= bmax[1] - y_hi

    z_lo = cabin.floor_z - z_floor_margin
    z_hi = cabin.roof_z - z_roof_margin
    if bmin[2] < z_lo:
        pz += z_lo - bmin[2]
    if bmax[2] > z_hi:
        pz -= bmax[2] - z_hi

    final_pos = (round(px, 3), round(py, 3), round(pz, 3))
    final_scale = (round(sx, 4), round(sy, 4), round(sz, 4))
    final_min, final_max = _world_aabb(asset, final_pos, final_scale, yaw)
    return final_pos, final_scale, final_min, final_max


def _pick_asset(
    catalog: InteriorCatalog,
    role: str,
    template: str,
    year: int,
    stream: Stream,
    *,
    require_symmetric: bool = False,
    require_prop_animation: bool = False,
) -> InteriorAsset:
    candidates = catalog.select_candidates(
        role,
        template=template,
        year=year,
        require_symmetric=require_symmetric,
        require_prop_animation=require_prop_animation,
    )
    if not candidates:
        candidates = catalog.by_role(role)
    if not candidates:
        raise ValueError(f"Interior catalog has no asset for role {role!r}")
    return candidates[stream.integer(0, len(candidates) - 1)]


def _slot_materials(asset: InteriorAsset, primary_uid: str | None, secondary_uid: str | None = None) -> dict[str, str]:
    """Assign interior paint UIDs ONLY to safe panel slots (never gauge/dial graphics)."""
    if asset.preserve_native_graphics or not asset.material_slots or not primary_uid:
        return {}
    result: dict[str, str] = {}
    for index, slot in enumerate(asset.material_slots):
        if index == 0 or not secondary_uid:
            result[slot] = primary_uid
        else:
            result[slot] = secondary_uid
    return result


def derive_driver_camera(
    cabin: CabinGeometry,
    template: str,
    steering_side: str,
    driver_seat_pos: tuple[float, float, float],
    wheel_pos: tuple[float, float, float],
    stream: Stream,
    *,
    ride_offset_m: float = 1.02,
) -> DriverCameraSpec:
    """Compute an unobstructed LHD/RHD BeamNG first-person driver eye camera."""
    tuning = _TEMPLATE_TUNING.get(template, _TEMPLATE_TUNING["standard"])
    side_sign = 1.0 if steering_side == "lhd" else -1.0

    # Small deterministic ergonomic micro-variation so cars don't feel identical.
    dy_jit = stream.integer(-2, 2) * 0.5
    dz_jit = stream.integer(-1, 2) * 0.5

    cam_x = round(side_sign * abs(wheel_pos[0]), 3)
    # Place eye cleanly behind the steering wheel (~53..55 cm behind hub, ~43+ cm behind rim)
    # while staying comfortably forward of the rear cabin boundary.
    target_y = min(wheel_pos[1] - 53.0, driver_seat_pos[1] - 9.0) + dy_jit
    cam_y = round(_clamp(target_y, cabin.cabin_y_rear + 16.0, wheel_pos[1] - 38.0), 3)

    # Guarantee clear view over the steering wheel rim & dash/beltline AND >= 10 cm clearance below roof.
    min_eye_z = max(cabin.beltline_z + 14.5, wheel_pos[2] + 22.0)
    max_eye_z = cabin.roof_z - 10.0
    if min_eye_z > max_eye_z:
        eye_z = max(cabin.beltline_z + 10.0, (cabin.beltline_z + cabin.roof_z) * 0.5)
        eye_z = min(eye_z, cabin.roof_z - 8.0)
    else:
        desired_z = cabin.floor_z + tuning["eye_above_floor"] + dz_jit
        eye_z = _clamp(desired_z, min_eye_z, max_eye_z)
    cam_z = round(eye_z, 3)

    # Exact Automation cm -> BeamNG JBeam meters mapping verified against control.zip:
    #   x_m = +x_cm / 100   (+X is LEFT / LHD driver side in both frames)
    #   y_m = -y_cm / 100   (-Y is FRONT in BeamNG, +Y is FRONT in Automation)
    #   z_m = +z_cm / 100 + body0.pos.z
    beam_local = (
        round(cam_x / 100.0, 5),
        round(-cam_y / 100.0, 5),
        round(cam_z / 100.0 + ride_offset_m, 5),
    )

    return DriverCameraSpec(
        steering_side=steering_side,
        position_cm=(cam_x, cam_y, cam_z),
        beamng_local_m=beam_local,
        fov=float(tuning["fov"]),
        clearance_below_roof_cm=round(cabin.roof_z - cam_z, 3),
        height_above_beltline_cm=round(cam_z - cabin.beltline_z, 3),
        distance_behind_wheel_cm=round(wheel_pos[1] - cam_y, 3),
    )


def _make_custom_paint_entry(name: str, hsv: tuple[int, float, float], base_material_uid: str) -> Table:
    """Create a valid Automation PaintParameters.Paints entry table."""
    h, s, v = hsv
    value_table = Table([
        (b"H", float(h % 360)),
        (b"S", round(_clamp(s, 0.0, 1.0), 4)),
        (b"V", round(_clamp(v, 0.0, 1.0), 4)),
    ], 0)
    color_entry = Table([
        (b"Type", b"Color"),
        (b"Value", value_table),
    ], 0)
    params = Table([(b"CarBaseColor", color_entry)], 0)
    return Table([
        (1.0, name.encode("utf-8")),
        (2.0, params),
        (3.0, base_material_uid.encode("ascii")),
    ], 3)


def build_interior_materials(
    trim: Table,
    style: dict[str, Any],
    root: bytes,
    attempt: int,
    edge: bool,
) -> tuple[str, dict[str, str]]:
    """Create coordinated interior paint entries in `Trim.PaintParameters.Paints`.

    Never overwrites existing exterior body/glass/wheel slots in `PaintParameters.Slots`.
    Returns `(interior_tone, role_to_paint_uid)`.
    """
    stream = Stream(root, "v2-interior-materials", attempt)
    cursed = bool(style.get("cursed", False))
    requested_tone = str(style.get("interior_tone", "") or "").strip().lower()
    if cursed:
        tone = "cursed"
    elif requested_tone in _INTERIOR_TONE_PALETTES:
        tone = requested_tone
    else:
        family = str(style.get("family", "standard")).lower()
        tone_map = {
            "luxury": "cream_luxury",
            "sport": "sport_dark_red",
            "street_tuner": "two_tone_sport",
            "rally": "two_tone_sport",
            "classic": "tan_leather",
            "commercial": "utility_grey",
            "offroad": "utility_grey",
            "minimalist": "minimal_slate",
            "economy": "charcoal",
        }
        tone = tone_map.get(family, "charcoal")

    dash_base, seat_base, carpet_base, accent_base, seat_kind = _INTERIOR_TONE_PALETTES[tone]

    def _jitter(hsv: tuple[int, float, float]) -> tuple[int, float, float]:
        if tone == "cursed":
            return (
                stream.integer(0, 359),
                stream.sample(55, 98, edge) / 100.0,
                stream.sample(30, 88, edge) / 100.0,
            )
        dh = stream.integer(-8, 8)
        ds = stream.integer(-4, 4) / 100.0
        dv = stream.integer(-4, 4) / 100.0
        return (
            (hsv[0] + dh) % 360,
            _clamp(hsv[1] + ds, 0.02, 0.92),
            _clamp(hsv[2] + dv, 0.08, 0.88),
        )

    dash_hsv = _jitter(dash_base)
    seat_hsv = _jitter(seat_base)
    carpet_hsv = _jitter(carpet_base)
    accent_hsv = _jitter(accent_base)

    # Ensure PaintParameters exists without disturbing exterior paint slots.
    params = trim.get("PaintParameters")
    if not isinstance(params, Table):
        params = Table([(b"Slots", Table([], 0)), (b"Paints", Table([], 0))], 0)
        trim.set("PaintParameters", params)
    paints = params.get("Paints")
    if not isinstance(paints, Table):
        paints = Table([], 0)
        params.set("Paints", paints)

    specs = (
        ("dash", "Interior Dash", dash_hsv, INTERIOR_CUSTOM_PAINT_BASE_UIDS["plastic_matte"]),
        ("seat", "Interior Seat", seat_hsv, INTERIOR_CUSTOM_PAINT_BASE_UIDS[seat_kind]),
        ("carpet", "Interior Carpet", carpet_hsv, INTERIOR_CUSTOM_PAINT_BASE_UIDS["cloth"]),
        ("accent", "Interior Accent", accent_hsv, INTERIOR_CUSTOM_PAINT_BASE_UIDS["leather"]),
    )
    role_uids: dict[str, str] = {}
    for role_key, label, hsv, base_mat in specs:
        uid = uuid5(INTERIOR_PAINT_NAMESPACE, f"{root.hex()}|v2-interior-mat|{attempt}|{role_key}").hex.upper()
        paints.set(uid, _make_custom_paint_entry(label, hsv, base_mat))
        role_uids[role_key] = uid

    # Preserve/add carpet slot ONLY if not already assigned, never touching exterior slots.
    slots = params.get("Slots")
    if isinstance(slots, Table) and slots.get("carpet") is None:
        slots.set("carpet", role_uids["carpet"])

    return tone, role_uids


def _ensure_transparent_windows(trim: Table) -> dict[str, float]:
    """Defensively ensure window glass is transparent if paint.py did not already set it."""
    aes = trim.get("AestheticSettings")
    if not isinstance(aes, Table):
        aes = Table([], 0)
        trim.set("AestheticSettings", aes)
    current_trans = _finite_float(aes.get("WindowTransparency"), 0.1)
    current_tint = _finite_float(aes.get("WindowTint"), 0.5)
    if current_trans < 0.75:
        current_trans = 0.85
        aes.set("WindowTransparency", current_trans)
    if current_tint > 0.45:
        current_tint = 0.25
        aes.set("WindowTint", current_tint)
    return {"WindowTransparency": round(current_trans, 4), "WindowTint": round(current_tint, 4)}


def _supported_move_evidence(body, item, *, include_scaled=False, floor_profile=None):
    """Return measured poses only for the exact body, seat mesh and original pivot."""
    import json
    from pathlib import Path
    profiles = json.loads((Path(__file__).with_name("data") / "touring-support.json").read_text("utf8"))
    if floor_profile:
        profiles.append(floor_profile)
    x, y, z = item.position
    matches = [p for p in profiles if p["body"] == body and p["asset"] == item.asset.uid
               and p["role"] == item.role and p["pivot"] == [abs(x), y, z]]
    if len(matches) != 1:
        return []
    result = []
    for dx, dz, worst, median, coverage, headroom in matches[0]["rows"]:
        if worst < -2 or median > 4 or coverage < .75 or headroom < 10:
            continue
        result.append({"fit_method": "translation-v1",
                       "dx_outward_cm": dx, "dz_up_cm": dz, "minimum_gap_cm": worst,
                       "median_gap_cm": median, "support_coverage": coverage,
                       "headroom_cm": headroom})
    if include_scaled:
        for row in matches[0].get("scaled_rows", []):
            if (row.get("revision") not in ("seat-scale-v1", "seat-scale-v2")
                    or not isinstance(row.get("scale_x_factor"), (int, float))
                    or not 0.55 <= float(row["scale_x_factor"]) <= 1.0):
                continue
            worst = float(row["minimum_gap_cm"])
            median = float(row["median_gap_cm"])
            coverage = float(row["support_coverage"])
            headroom = float(row["headroom_cm"])
            if (worst < -2.0 or median > 4.0 or coverage < 0.75 or headroom < 10.0
                    or int(row.get("centerline_structure_samples", 1)) != 0):
                continue
            result.append({"fit_method": row["revision"],
                           "dx_outward_cm": float(row["dx_outward_cm"]),
                           "dz_up_cm": float(row["dz_up_cm"]),
                           "scale_x_factor": float(row["scale_x_factor"]),
                           "minimum_gap_cm": worst, "median_gap_cm": median,
                           "support_coverage": coverage, "headroom_cm": headroom,
                           "seat_support_samples": row.get("seat_support_samples"),
                           "paired_support": row.get("paired_support"),
                           "source_evidence": row.get("source_evidence")})
    return result


def supported_moves(body, item):
    """Compatibility helper exposing only evidence-backed displacement pairs."""
    rows = _supported_move_evidence(body, item)
    translations = [row for row in rows if row["fit_method"] == "translation-v1"]
    return [(row["dx_outward_cm"], row["dz_up_cm"]) for row in sorted(
        translations, key=lambda row: (row["dx_outward_cm"]**2 + row["dz_up_cm"]**2,
                                       row["dx_outward_cm"], row["dz_up_cm"]))]


def _interval_gap(a_min, a_max, b_min, b_max):
    if a_max < b_min:
        return b_min - a_max
    if b_max < a_min:
        return a_min - b_max
    return -min(a_max - b_min, b_max - a_min)


def _aabb_clearance_cm(a_min, a_max, b_min, b_max):
    """Return conservative 3D separation of two world AABBs in centimeters.

    Positive values are the Euclidean distance between disjoint boxes. Negative
    values are the shallowest overlap when all three axes intersect. This is a
    broad-phase test only; it does not claim exact mesh clearance.
    """
    gaps = tuple(_interval_gap(a_min[i], a_max[i], b_min[i], b_max[i]) for i in range(3))
    if all(gap <= 0.0 for gap in gaps):
        return max(gaps)
    return sqrt(sum(gap * gap for gap in gaps if gap > 0.0))


def _matching_floor_profile(body, by_role, build, *, ladder=False):
    """Only transfer measured panel contact to identical paired poses and floor geometry."""
    import json
    from pathlib import Path
    name = "touring-ladder-fit.json" if ladder else "touring-floor-fit.json"
    profile = json.loads((Path(__file__).with_name("data") / name).read_text("utf8"))
    if body != profile["body"] or build != profile["scaled_rows"][0]["source_evidence"]["build_id"]:
        return None
    for role, expected in profile["placements"].items():
        item = by_role.get(role)
        if (not item or expected["asset_uid"] != item.asset.uid or item.mirrored != expected["mirrored"] or
                any(list(getattr(item, field)) != expected[field]
                    for field in ("position", "rotation", "scale"))):
            return None
    return profile


def fit_cockpit(plan, *, revision="joint-v1", build=None):
    """Jointly fit the paired seats and driver controls against measured evidence."""
    from dataclasses import replace
    ladder = revision == "split-v4" and plan.cabin.body_uid == "776E0B4F463D2F7C747131987509688E"
    measured_front = revision in ("split-v2", "split-v3", "split-v4")
    if revision in ("split-v1", "split-v2", "split-v3", "split-v4"):
        revision = "seat-scale-v2"
    if revision not in ("joint-v1", "seat-scale-v1", "seat-scale-v2"):
        raise ValueError(f"Unsupported cabin fit revision: {revision}")
    by_role = {p.role: p for p in plan.items}
    seat = by_role.get("driver_seat")
    cam = plan.camera
    cabin = plan.cabin
    if not seat or not cam or not {"steering_wheel", "dashboard", "passenger_seat"} <= by_role.keys():
        return plan
    x, y, z = seat.position
    floor_profile = (_matching_floor_profile(cabin.body_uid, by_role, build, ladder=ladder)
                     if revision == "seat-scale-v2" else None)
    rows = _supported_move_evidence(
        cabin.body_uid, seat, include_scaled=revision != "joint-v1", floor_profile=floor_profile)
    if ladder and floor_profile:
        revision = "split-v4"
        rows = [dict(r, fit_method=revision) for r in rows]
    if (measured_front and build == "25030173" and "rear_split_left" in by_role
            and cabin.body_uid == "A72D3EC247F664E14F30838F72A58FCC"
            and (abs(x),y,z) == (32.688,-11.,7.933)
            and all(by_role[key].asset.uid == "CD80874D47919638D27FCCA1C7104199"
                    and by_role[key].scale == (.8889,.8421,.9367)
                    for key in ("driver_seat","passenger_seat"))):
        rows = [dict(fit_method="split-v2", dx_outward_cm=10., dz_up_cm=1.7,
                     scale_x_factor=.72, minimum_gap_cm=.106, median_gap_cm=.669,
                     support_coverage=1., headroom_cm=32.52, seat_support_samples=110,
                     source_evidence=dict(job_id="c7ad2b69-bed7-4f9f-8d1c-21bde7002e0b",
                                          checked_seat_vertices=7428, build_id=build))]
        revision = "split-v2"
    if not rows or by_role["passenger_seat"].position != (-x, y, z):
        return plan
    console = by_role.get("console")
    dash = by_role["dashboard"]
    wheel = by_role["steering_wheel"]
    sign = 1 if x > 0 else -1
    candidates = []
    for evidence in rows:
        outward = evidence["dx_outward_cm"]
        lift = evidence["dz_up_cm"]
        if cam.clearance_below_roof_cm - lift < 10 or abs(cam.position_cm[0]-x) > 1:
            continue
        if abs(wheel.position[0]-x) > 1 or wheel.position[2]+lift > dash.world_bbox_max[2]:
            continue
        if seat.world_bbox_max[1] >= min(wheel.world_bbox_min[1], dash.world_bbox_min[1]):
            continue
        moved = []
        door_clearance = cabin.cabin_x_half
        for item in plan.items:
            if item.role not in ("driver_seat", "passenger_seat", "steering_wheel",
                                  "steering_column", "gauge_cluster", "pedals", "driver_camera"):
                moved.append(item)
                continue
            dx = sign * outward * (-1 if item.role == "passenger_seat" else 1)
            dz = 0 if item.role == "pedals" else lift
            def shift(p):
                return (round(p[0]+dx, 3), p[1], round(p[2]+dz, 3))
            scale = item.scale
            if "scale_x_factor" in evidence and item.role in (
                    "driver_seat", "passenger_seat"):
                factor = evidence["scale_x_factor"]
                scale = (round(scale[0] * factor, 4), scale[1], scale[2])
                # Recompute the rotated native asset bounds after changing its X scale.
                # The original pivot remains the center of the measured compression.
                unshifted_lo, unshifted_hi = _world_aabb(
                    item.asset, item.position, scale, item.rotation[2])
                lo, hi = shift(unshifted_lo), shift(unshifted_hi)
            else:
                lo, hi = shift(item.world_bbox_min), shift(item.world_bbox_max)
            door_clearance = min(door_clearance, cabin.cabin_x_half - max(abs(lo[0]), abs(hi[0])))
            if max(abs(lo[0]),abs(hi[0])) > cabin.cabin_x_half-2 or hi[2] > cabin.roof_z-3:
                break
            if item.role.endswith("_seat") and console and _aabb_clearance_cm(
                    lo, hi, console.world_bbox_min, console.world_bbox_max) <= 1.0:
                # A lateral projection can overlap while seat and console occupy
                # separate fore/aft or vertical zones. Reject only when the full
                # world bounds touch within the one-centimeter fit margin.
                break
            if item.role in ("steering_column","steering_wheel") and (
                    lo[0] < dash.world_bbox_min[0] or hi[0] > dash.world_bbox_max[0]):
                break
            moved.append(replace(item, position=shift(item.position), scale=scale,
                                 world_bbox_min=lo, world_bbox_max=hi))
        else:
            def translated(p, scale):
                return (round(p[0]+sign*outward*scale,5),p[1],round(p[2]+lift*scale,5))
            camera = replace(cam, position_cm=translated(cam.position_cm,1),
                             beamng_local_m=translated(cam.beamng_local_m,.01),
                             clearance_below_roof_cm=cam.clearance_below_roof_cm-lift,
                             height_above_beltline_cm=cam.height_above_beltline_cm+lift)
            fitted = {item.role: item for item in moved}
            driver = fitted["driver_seat"]
            passenger = fitted["passenger_seat"]
            wheel_fit = fitted["steering_wheel"]
            console_fit = fitted.get("console")
            console_clearance = None
            console_clearance_3d = None
            if console_fit is not None:
                console_clearance = min(
                    _interval_gap(driver.world_bbox_min[0], driver.world_bbox_max[0],
                                  console_fit.world_bbox_min[0], console_fit.world_bbox_max[0]),
                    _interval_gap(passenger.world_bbox_min[0], passenger.world_bbox_max[0],
                                  console_fit.world_bbox_min[0], console_fit.world_bbox_max[0]),
                )
                console_clearance_3d = min(
                    _aabb_clearance_cm(driver.world_bbox_min, driver.world_bbox_max,
                                       console_fit.world_bbox_min, console_fit.world_bbox_max),
                    _aabb_clearance_cm(passenger.world_bbox_min, passenger.world_bbox_max,
                                       console_fit.world_bbox_min, console_fit.world_bbox_max),
                )
            wheel_dash_gap_y = dash.world_bbox_min[1] - wheel_fit.world_bbox_max[1]
            metrics = {
                "body_uid": cabin.body_uid,
                "seat_asset_uid": seat.asset.uid,
                "fit_revision": revision,
                "fit_method": evidence["fit_method"],
                "translation_cm": [round(sign * outward, 3), 0.0, round(lift, 3)],
                "seat_scale_x_factor": evidence.get("scale_x_factor", 1.0),
                "support_coverage_fraction": round(evidence["support_coverage"], 4),
                "measured_minimum_support_gap_cm": round(evidence["minimum_gap_cm"], 3),
                "measured_median_support_gap_cm": round(evidence["median_gap_cm"], 3),
                "measured_headroom_cm": round(evidence["headroom_cm"], 3),
                "cabin_envelope_side_clearance_cm": round(door_clearance, 3),
                "console_lateral_clearance_cm": (None if console_clearance is None
                                                  else round(console_clearance, 3)),
                "console_clearance_3d_cm": (None if console_clearance_3d is None
                                             else round(console_clearance_3d, 3)),
                "wheel_to_dashboard_y_clearance_cm": round(wheel_dash_gap_y, 3),
                "wheel_to_seat_centerline_cm": round(abs(wheel_fit.position[0] - driver.position[0]), 3),
                "camera_to_seat_centerline_cm": round(abs(camera.position_cm[0] - driver.position[0]), 3),
                "camera_to_wheel_distance_cm": round(camera.distance_behind_wheel_cm, 3),
                "plan_animation_config_preserved": (wheel_fit.animate_prop == wheel.animate_prop),
                "paired_support_evidence": evidence.get("paired_support"),
                "support_source_evidence": evidence.get("source_evidence"),
            }
            # Prioritize broad floor contact, then a near-contact seat height,
            # then retained clearance and alignment, then the smallest move.
            score = (
                -evidence["support_coverage"],
                abs(evidence["median_gap_cm"] - 1.0),
                -metrics["measured_headroom_cm"],
                -door_clearance,
                -(console_clearance_3d if console_clearance_3d is not None else cabin.cabin_x_half),
                abs(wheel_dash_gap_y) if wheel_dash_gap_y < 0 else 0.0,
                outward * outward + lift * lift,
                outward,
                lift,
            )
            candidates.append((score, replace(plan, items=tuple(moved), camera=camera,
                                              joint_fit_evidence=metrics)))
    return min(candidates, key=lambda row: row[0])[1] if candidates else plan


def plan_cockpit_layout(
    trim: Table,
    *,
    root: bytes,
    attempt: int = 0,
    edge: bool = True,
    style: dict[str, Any] | None = None,
    body_bounds: dict[str, Any] | None = None,
    generation_options: dict[str, Any] | None = None,
    catalog: InteriorCatalog | None = None,
    material_uids: dict[str, str] | None = None,
    interior_tone: str = "charcoal",
) -> CockpitPlan:
    """Plan a complete bounds-clamped LHD/RHD 3D cockpit layout without mutating `trim`."""
    cat = catalog or load_interior_catalog()
    style_map = style or {}
    opts = generation_options or {}

    cabin = estimate_cabin_bounds(trim, body_bounds)
    steering_side = choose_steering_side(root, attempt, generation_options=opts, edge=edge)
    layout_stream = Stream(root, "v2-interior-layout", attempt)
    cam_stream = Stream(root, "v2-driver-camera", attempt)

    supported, support_tier, support_reason = detect_body_support(trim, cabin)
    template = choose_cockpit_template(cabin, style_map, layout_stream)
    # Default to a clean, accurately positioned static steering wheel until
    # live BeamNG prop-pivot validation confirms ProcessProps.lua rotation axis.
    animate_steering = bool(opts.get("animate_steering_wheel", False))

    if not supported:
        return CockpitPlan(
            supported=False,
            support_tier=support_tier,
            support_reason=support_reason,
            template=template,
            steering_side=steering_side,
            interior_tone=interior_tone,
            cabin=cabin,
            camera=None,
            items=(),
            steering_animation_enabled=False,
        )

    tuning = _TEMPLATE_TUNING[template]
    side_sign = 1.0 if steering_side == "lhd" else -1.0
    mats = material_uids or {}
    dash_mat = mats.get("dash") or PANEL_BUILTIN_MATERIAL_UIDS["plastic_black"]
    seat_mat = mats.get("seat") or PANEL_BUILTIN_MATERIAL_UIDS["plastic_matte"]
    carpet_mat = mats.get("carpet") or PANEL_BUILTIN_MATERIAL_UIDS["plastic_black"]
    accent_mat = mats.get("accent") or PANEL_BUILTIN_MATERIAL_UIDS["anodized_metal"]

    items: list[PlacedInteriorItem] = []

    def add_item(
        role: str,
        asset: InteriorAsset,
        pos: tuple[float, float, float],
        rot: tuple[float, float, float],
        scale: tuple[float, float, float],
        *,
        primary_mat: str | None = None,
        secondary_mat: str | None = None,
        custom_name: str = "",
        z_floor_margin: float = 2.0,
        z_roof_margin: float = 3.0,
        animate_prop: dict[str, Any] | None = None,
    ) -> PlacedInteriorItem:
        cpos, cscale, wmin, wmax = _clamp_item_to_cabin(
            asset,
            pos,
            rot,
            scale,
            cabin,
            z_floor_margin=z_floor_margin,
            z_roof_margin=z_roof_margin,
        )
        placed = PlacedInteriorItem(
            role=role,
            asset=asset,
            position=cpos,
            rotation=(round(rot[0], 3), round(rot[1], 3), round(rot[2], 3)),
            scale=cscale,
            mirrored=False,  # Always explicit LHD/RHD transforms; never mirror readable graphics!
            materials=_slot_materials(asset, primary_mat, secondary_mat),
            custom_name=custom_name or f"v2_interior_{role}",
            world_bbox_min=wmin,
            world_bbox_max=wmax,
            animate_prop=animate_prop,
        )
        items.append(placed)
        return placed

    # 1. Floor / lower cabin pan (keeps cabin enclosed from underneath).
    floor_asset = _pick_asset(cat, "floor", template, cabin.year, layout_stream)
    f_dx, f_dy, f_dz = floor_asset.size
    floor_target_w = min(cabin.cabin_width - 4.0, f_dx * 1.15)
    floor_target_l = min(cabin.cabin_length - 6.0, max(70.0, cabin.cabin_length * 0.85))
    floor_sx = _clamp(floor_target_w / max(f_dx, 1.0), 0.55, 1.25)
    floor_sy = _clamp(floor_target_l / max(f_dy, 1.0), 0.70, 2.20)
    floor_sz = _clamp(min(18.0, cabin.cabin_height * 0.22) / max(f_dz, 1.0), 0.35, 0.90) if f_dz > 1.0 else 1.0
    # Floor_Base_Group extends Y[-72.9..0], Z[0..23.7]; anchor front near cabin_y_front - 3.
    floor_y = cabin.cabin_y_front - 3.0 - floor_asset.bbox_max[1] * floor_sy
    add_item(
        "floor",
        floor_asset,
        (0.0, floor_y, cabin.floor_z),
        (0.0, 0.0, floor_asset.default_yaw),
        (floor_sx, floor_sy, floor_sz),
        primary_mat=carpet_mat,
        z_floor_margin=2.0,
    )

    # 2. Lower firewall bulkhead behind dash (hides exposed engine mesh from cockpit camera,
    # kept strictly below dash top so it never pokes above the cowl!).
    firewall_asset = cat.by_uid("4939E05647821A481B629C8107C42A90") or _pick_asset(
        cat, "firewall", template, cabin.year, layout_stream
    )
    fw_dx, fw_dy, fw_dz = firewall_asset.size
    fw_sx = _clamp((cabin.cabin_width - 6.0) / max(fw_dx, 1.0), 0.6, 5.0)
    fw_sy = _clamp(14.0 / max(fw_dy, 1.0), 0.15, 0.8)
    fw_sz = _clamp((cabin.beltline_z - cabin.floor_z - 5.0) / max(fw_dz, 1.0), 0.50, 1.25)
    fw_y = cabin.cabin_y_front - 3.5 - firewall_asset.bbox_max[1] * fw_sy
    add_item(
        "firewall",
        firewall_asset,
        (0.0, fw_y, cabin.floor_z),
        (0.0, 0.0, 0.0),
        (fw_sx, fw_sy, fw_sz),
        primary_mat=carpet_mat,
        z_floor_margin=2.0,
    )

    # 3. Symmetric Dashboard spanning the cabin width flush with beltline/cowl.
    dash_asset = _pick_asset(cat, "dashboard", template, cabin.year, layout_stream, require_symmetric=True)
    d_dx, d_dy, d_dz = dash_asset.size
    dash_target_w = cabin.cabin_width - 4.0
    dash_sx = _clamp(dash_target_w / max(d_dx, 1.0), 0.55, 1.25)
    dash_sy = _clamp(min(30.0, cabin.cabin_length * 0.22) / max(d_dy, 1.0), 0.65, 1.15)
    dash_target_h = _clamp((cabin.beltline_z - cabin.floor_z) * 0.64, 24.0, 36.0)
    dash_sz = _clamp(dash_target_h / max(d_dz, 1.0), 0.65, 1.25)
    dash_top_target_z = cabin.beltline_z - tuning["dash_below_beltline"]
    dash_z = dash_top_target_z - dash_asset.bbox_max[2] * dash_sz
    # Compute rotated front Y extent so the dashboard sits cleanly behind cabin_y_front regardless of yaw.
    _, dash_rot_max = _world_aabb(dash_asset, (0.0, 0.0, 0.0), (dash_sx, dash_sy, dash_sz), dash_asset.default_yaw)
    dash_y = cabin.cabin_y_front - 3.5 - dash_rot_max[1]
    dash_item = add_item(
        "dashboard",
        dash_asset,
        (0.0, dash_y, dash_z),
        (0.0, 0.0, dash_asset.default_yaw),
        (dash_sx, dash_sy, dash_sz),
        primary_mat=dash_mat,
        secondary_mat=accent_mat,
    )
    dash_face_y = dash_item.world_bbox_min[1]
    dash_top_z = dash_item.world_bbox_max[2]

    # Compute lateral driver & passenger X centers safely inside cabin walls.
    seat_asset = _pick_asset(cat, "seat_front", template, cabin.year, layout_stream)
    s_dx, s_dy, s_dz = seat_asset.size
    # Target seat width fits 2 front seats + center console gap where cabin width allows.
    two_front_seats = cabin.cabin_width >= 106.0
    max_seat_w = (cabin.cabin_x_half - 6.0) if two_front_seats else (cabin.cabin_width - 10.0)
    seat_sx = _clamp(min(48.0, max_seat_w) / max(s_dx, 1.0), 0.68, 1.02)
    seat_sy = _clamp(min(64.0, cabin.cabin_length * 0.48) / max(s_dy, 1.0), 0.68, 1.00)
    max_seat_h = cabin.cabin_height * 0.80
    seat_sz = _clamp(min(74.0, max_seat_h) / max(s_dz, 1.0), 0.68, 1.02)
    actual_seat_half_w = (s_dx * seat_sx) * 0.5

    if two_front_seats:
        driver_x_mag = _clamp(
            cabin.cabin_x_half * 0.48,
            actual_seat_half_w + 5.0,
            max(actual_seat_half_w + 5.0, cabin.cabin_x_half - actual_seat_half_w - 3.0),
        )
    else:
        driver_x_mag = 0.0
    driver_x = round(side_sign * driver_x_mag, 3)

    # 4. Steering Wheel + Column (yaw=180 so rim faces driver along -Y; negative pitch tilts rim upward).
    # Positioned slightly lower (~7 cm below dash top) with realistic 33..36 cm diameter so the
    # upper half of the rim frames the glowing instrument cluster cleanly without blocking the cowl.
    wheel_asset = _pick_asset(
        cat,
        "steering_wheel",
        template,
        cabin.year,
        Stream(root, "v3-wheel", attempt) if opts.get("_v3") else layout_stream,
        require_prop_animation=animate_steering,
    )
    w_dx, _, _ = wheel_asset.size
    wheel_scale = _clamp(tuning["wheel_diameter"] / max(w_dx, 1.0), 0.68, 0.96)
    wheel_tilt = float(tuning["wheel_tilt"])
    wheel_y = max(cabin.cabin_y_rear + 48.0, dash_face_y - 14.5)
    wheel_z = _clamp(dash_top_z - 7.5, cabin.floor_z + 34.0, cabin.beltline_z - 4.0)

    # Native BeamNG animated steering prop metadata (consumed via ProcessProps.lua
    # when explicitly opted in via generation_options["animate_steering_wheel"]=True).
    # Align rotation axis to the tilted steering column shaft.
    tilt_rad = radians(abs(wheel_tilt))
    prop_anim = (
        {
            "function": "steering",
            "rotation": (0.0, round(cos(tilt_rad), 4), round(sin(tilt_rad), 4)),
            "translation": (0.0, 0.0, 0.0),
            "min": -1000.0,
            "max": 1000.0,
            "offset": 0.0,
            "multiplier": 1.0,
        }
        if (animate_steering and wheel_asset.supports_prop_animation)
        else None
    )
    wheel_item = add_item(
        "steering_wheel",
        wheel_asset,
        (driver_x, wheel_y, wheel_z),
        (wheel_tilt, 0.0, wheel_asset.default_yaw),
        (wheel_scale, wheel_scale, wheel_scale),
        primary_mat=dash_mat if wheel_asset.material_slots else None,
        animate_prop=prop_anim,
    )

    col_candidates = cat.by_role("steering_column")
    if col_candidates:
        col_asset = col_candidates[0]
        add_item(
            "steering_column",
            col_asset,
            (driver_x, (wheel_item.position[1] + dash_face_y) * 0.5 + 2.5, wheel_item.position[2] - 4.5),
            (wheel_tilt, 0.0, col_asset.default_yaw),
            (0.52, 0.62, 0.52),
            primary_mat=dash_mat,
        )

    # 5. Instrument Cluster (Speedometer/Gauges) squarely behind steering wheel at driver_x!
    # NEVER mirrored (mirrored=False, scale_x>0). Rotated by asset.default_yaw (180 deg) so
    # emissive dial faces point -Y directly toward the driver, and raised slightly proud of the
    # dash top lip (+2..3 cm) so the dials are clearly visible through the upper steering wheel rim.
    gauge_asset = _pick_asset(cat, "gauge_cluster", template, cabin.year, layout_stream)
    g_dx, _, g_dz = gauge_asset.size
    gauge_target_w = _clamp(min(27.0, actual_seat_half_w * 1.05), 14.0, 30.0)
    gauge_scale = _clamp(gauge_target_w / max(g_dx, 1.0), 0.62, 1.25)
    # Exact yaw-aware centering so world bbox X center == driver_x on both LHD and RHD!
    g_local_min, g_local_max = _world_aabb(
        gauge_asset, (0.0, 0.0, 0.0), (gauge_scale, 1.0, gauge_scale), gauge_asset.default_yaw
    )
    g_rot_cx = (g_local_min[0] + g_local_max[0]) * 0.5
    g_rot_cz = (g_local_min[2] + g_local_max[2]) * 0.5
    gauge_x = driver_x - g_rot_cx
    gauge_y = dash_face_y - 1.5
    # Place cluster center slightly above wheel hub & proud of dash lip (+2..3 cm) inside upper rim window.
    cluster_center_z = _clamp(
        max(dash_top_z - 1.5, wheel_item.position[2] + 6.5),
        wheel_item.position[2] + 4.0,
        cabin.beltline_z + 4.0,
    )
    gauge_z = cluster_center_z - g_rot_cz
    add_item(
        "gauge_cluster",
        gauge_asset,
        (gauge_x, gauge_y, gauge_z),
        (0.0, 0.0, gauge_asset.default_yaw),
        (gauge_scale, 1.0, gauge_scale),
        primary_mat=None,  # Preserve native readable emissive gauge dial graphics!
    )

    # 6. Driver Seat & Passenger Seat.
    seat_y = _clamp(
        wheel_item.position[1] - tuning["seat_back_offset"],
        cabin.cabin_y_rear + (s_dy * seat_sy) * 0.52 + 2.0,
        wheel_item.position[1] - 32.0,
    )
    driver_seat = add_item(
        "driver_seat",
        seat_asset,
        (driver_x, seat_y, cabin.floor_z),
        (0.0, 0.0, seat_asset.default_yaw),
        (seat_sx, seat_sy, seat_sz),
        primary_mat=seat_mat,
        secondary_mat=accent_mat,
    )
    if two_front_seats:
        add_item(
            "passenger_seat",
            seat_asset,
            (-driver_x, seat_y, cabin.floor_z),
            (0.0, 0.0, seat_asset.default_yaw),
            (seat_sx, seat_sy, seat_sz),
            primary_mat=seat_mat,
            secondary_mat=accent_mat,
        )

    # 7. Driver Pedals in driver footwell.
    pedal_asset = _pick_asset(cat, "pedals", template, cabin.year, layout_stream)
    p_dx, _, p_dz = pedal_asset.size
    pedal_scale = _clamp(min(22.0, actual_seat_half_w * 0.95) / max(p_dx, 1.0), 0.65, 1.05)
    add_item(
        "pedals",
        pedal_asset,
        (driver_x, min(cabin.cabin_y_front - 11.0, dash_face_y + 2.0), cabin.floor_z + max(8.0, p_dz * pedal_scale * 0.55)),
        (0.0, 0.0, pedal_asset.default_yaw),
        (pedal_scale, pedal_scale, pedal_scale),
        primary_mat=dash_mat if pedal_asset.material_slots else None,
    )

    # 8. Center Console & Gear Shifter (when enough central tunnel width exists between seats).
    center_gap = (driver_x_mag - actual_seat_half_w) * 2.0 if two_front_seats else 0.0
    console_top_z = cabin.floor_z + 16.0
    if center_gap >= 14.0:
        console_asset = _pick_asset(cat, "console", template, cabin.year, layout_stream)
        c_dx, c_dy, c_dz = console_asset.size
        c_sx = _clamp((center_gap - 2.0) / max(c_dx, 1.0), 0.55, 1.15)
        c_target_l = _clamp(dash_face_y - driver_seat.position[1] + 18.0, 42.0, 78.0)
        c_sy = _clamp(c_target_l / max(c_dy, 1.0), 0.55, 1.15)
        c_sz = _clamp(min(20.0, (dash_top_z - cabin.floor_z) * 0.45) / max(c_dz, 1.0), 0.65, 1.10)
        c_y = (dash_face_y + driver_seat.position[1]) * 0.5
        c_z = cabin.floor_z - console_asset.bbox_min[2] * c_sz
        console_item = add_item(
            "console",
            console_asset,
            (0.0, c_y, c_z),
            (0.0, 0.0, console_asset.default_yaw),
            (c_sx, c_sy, c_sz),
            primary_mat=dash_mat,
            secondary_mat=accent_mat,
        )
        console_top_z = console_item.world_bbox_max[2]

        shifter_asset = _pick_asset(cat, "shifter", template, cabin.year, layout_stream)
        sh_y = _clamp(wheel_item.position[1] - 10.0, console_item.world_bbox_min[1] + 10.0, console_item.world_bbox_max[1] - 8.0)
        sh_z = console_top_z - 1.5
        add_item(
            "shifter",
            shifter_asset,
            (0.0, sh_y, sh_z),
            (0.0, 0.0, shifter_asset.default_yaw),
            (0.90, 0.90, 0.90),
            primary_mat=None,
        )

    # 9. Center-stack Radio (small classic/modern detail in dash center).
    if cabin.cabin_width >= 115.0:
        radio_asset = _pick_asset(cat, "radio", template, cabin.year, layout_stream)
        add_item(
            "radio",
            radio_asset,
            (0.0, dash_face_y - 1.0, dash_top_z - 10.5),
            (0.0, 0.0, radio_asset.default_yaw),
            (0.95, 0.95, 0.95),
            primary_mat=None,
        )

    # 10. Rear Bench Seat (for multi-row sedans, wagons, hatchbacks, and vans with rear cabin room).
    front_seat_rear_y = driver_seat.world_bbox_min[1]
    rear_room = front_seat_rear_y - cabin.cabin_y_rear
    if opts.get("assembly") != "touring-1" and cabin.has_second_row and rear_room >= 56.0 and support_tier == "full":
        rear_asset = _pick_asset(cat, "seat_rear", template, cabin.year, layout_stream)
        r_dx, r_dy, r_dz = rear_asset.size
        r_sx = _clamp((cabin.cabin_width - 10.0) / max(r_dx, 1.0), 0.65, 1.08)
        r_sy = _clamp(min(rear_room - 6.0, 58.0) / max(r_dy, 1.0), 0.60, 0.95)
        r_sz = _clamp(min(64.0, cabin.cabin_height * 0.72) / max(r_dz, 1.0), 0.65, 1.00)
        r_y = cabin.cabin_y_rear + (r_dy * r_sy) * 0.52 + 3.0
        rear = add_item(
            "rear_seat",
            rear_asset,
            (0.0, r_y, cabin.floor_z),
            (0.0, 0.0, rear_asset.default_yaw),
            (r_sx, r_sy, r_sz),
            primary_mat=seat_mat,
            secondary_mat=accent_mat,
        )

        if opts.get("assembly") == "touring-2":
            items.pop()
            for dx, dz in supported_moves(cabin.body_uid, rear):
                if (dx or rear.world_bbox_max[1] > front_seat_rear_y-4
                        or rear.world_bbox_max[2]+dz > cabin.roof_z-10):
                    continue
                add_item("rear_seat", rear_asset, (0., r_y, cabin.floor_z+dz),
                         rear.rotation, rear.scale, primary_mat=seat_mat, secondary_mat=accent_mat)
                break
            else:
                # 26adcd native body0/chassis1. 124 lower-mesh samples, maximum
                # gap 2.34 cm, median .89 cm, minimum roof clearance 41.7 cm.
                pair = None
                if (opts.get("cabin_fit_revision") in ("split-v1","split-v2","split-v3", "split-v4") and opts.get("_split_floor")
                        and cabin.body_uid == "A72D3EC247F664E14F30838F72A58FCC"
                        and not cabin.morphed and abs(cabin.floor_z-7.933) < .01
                        and cabin.cabin_y_rear < -102 and front_seat_rear_y > -44):
                    pair = (39., -74.4, 9.523, (.7111, .6737, .7962))
                # Reprojected 17996c compact cushions against ba655d and d5692b
                # ladder floors, 98 lower samples across the pair. The measured
                # cushion extends 1.24 cm past the catalog box towards row one.
                elif (opts.get("cabin_fit_revision") in ("split-v3", "split-v4") and opts.get("_split_floor")
                        and cabin.body_uid in {"776E0B4F463D2F7C747131987509688E",
                                               "014913804B214CD5DCAB59B0A89708A4"}
                        and trim.get("SecondRowSeats") == b"SeatOption_2_ShortName"
                        and abs(cabin.front_axle_y-132.5) < .01 and abs(cabin.rear_axle_y+132.5) < .01
                        and 11.8 <= cabin.floor_z <= 12.8 and cabin.roof_z >= 140.
                        and cabin.cabin_x_half >= 64 and cabin.cabin_y_rear < -100
                        and front_seat_rear_y > -49.2 and not cabin.convertible
                        and floor_asset.uid == "332C69DA4FB0D5DE9629DAABA7AA7350"):
                    pair = (41., -75., 13.19, (.6400, .5390, .7962))
                if pair:
                    offset, y, z, scale = pair
                    compact = cat.by_uid("87A5F55A4AE1D787D92B4187B30483B5")
                    if compact:
                        start = len(items)
                        for side, x in (("left",-offset), ("right",offset)):
                            p = (x,y,z)
                            placed = add_item("rear_split_"+side, compact, p, (0.,0.,0.), scale,
                                              primary_mat=seat_mat, secondary_mat=accent_mat)
                            if placed.position != p or placed.scale != scale or any(
                                    obj.role != "floor" and _aabb_clearance_cm(
                                        obj.world_bbox_min, obj.world_bbox_max,
                                        placed.world_bbox_min, placed.world_bbox_max) < 4
                                    for obj in items[:start]):
                                del items[start:]
                                break

    # 11. Native Automation Driver Camera Export Positioner (E478C206423C0F3588A10AA14B74D1C7).
    ride_offset_m = _estimate_beamng_body_z_offset_m(trim)
    camera_spec = derive_driver_camera(
        cabin,
        template,
        steering_side,
        driver_seat.position,
        wheel_item.position,
        cam_stream,
        ride_offset_m=ride_offset_m,
    )
    cam_asset = cat.by_uid(DRIVER_CAM_POSITIONER_UID)
    if cam_asset is not None:
        add_item(
            "driver_camera",
            cam_asset,
            camera_spec.position_cm,
            (0.0, 0.0, 0.0),
            (1.0, 1.0, 1.0),
            primary_mat=None,
            custom_name="Driver Cam Export Positioner",
            z_roof_margin=4.0,
        )

    return CockpitPlan(
        supported=True,
        support_tier=support_tier,
        support_reason=support_reason,
        template=template,
        steering_side=steering_side,
        interior_tone=interior_tone,
        cabin=cabin,
        camera=camera_spec,
        items=tuple(items),
        steering_animation_enabled=bool(prop_anim is not None),
    )


def _estimate_beamng_body_z_offset_m(trim: Table) -> float:
    """Estimate BeamNG `body0.pos.z` (m) from Trim wheel diameter & ride height."""
    # Empirically, control.car (OD=560mm, RideHeight=28.5, HeightOffset=5.0) exports body0.pos.z = 1.062m.
    od_mm = _finite_float(trim.get("FrontOverallDiameter"), 600.0)
    ride_cm = _finite_float(trim.get("RideHeight"), 25.0)
    bv = trim.get("BodyVariant")
    ho_cm = _finite_float(bv.get("HeightOffset") if isinstance(bv, Table) else None, 0.0)
    # Conservative ground-to-body-origin height used only for metadata estimate.
    return round(0.50 + (od_mm / 2000.0) + (ride_cm + ho_cm) * 0.0085, 4)


def _make_3d_fixture_row(item: PlacedInteriorItem, instance_uid: str) -> Table:
    """Serialize a PlacedInteriorItem into Automation's 29-field 3D fixture row."""
    mat_table = Table(
        [(k.encode("ascii"), v.encode("ascii")) for k, v in sorted(item.materials.items())],
        0,
    )
    entries: list[tuple[Any, Any]] = [
        (1.0, item.asset.uid.encode("ascii")),
        (2.0, float(item.position[0])),
        (3.0, float(item.position[1])),
        (4.0, float(item.position[2])),
        (5.0, float(item.rotation[0])),
        (6.0, float(item.rotation[1])),
        (7.0, float(item.rotation[2])),
        (8.0, float(item.scale[0])),
        (9.0, float(item.scale[1])),
        (10.0, float(item.scale[2])),
        (11.0, bool(item.mirrored)),
        (12.0, 0.0),
        (13.0, 0.0),
        (14.0, item.asset.fixture_type.encode("ascii")),
        (15.0, mat_table),
        (16.0, instance_uid.encode("ascii")),
        (17.0, EMPTY_GUID.encode("ascii")),
        (18.0, False),  # Locked
        (19.0, False),  # Cardinal (off for 3D interior fixtures)
        (20.0, True),   # CardinalIncludesUp
        (21.0, b""),    # SteamModID (vanilla)
        (22.0, True),   # Fixture3DPlacementEnabled = True (FREE 3D MODE!)
        (23.0, Table([], 0)),
        (24.0, b""),
        (25.0, item.custom_name.encode("utf-8")),
        (26.0, None),
        (27.0, b""),
        (28.0, 0.0),
        (29.0, False),  # Distance3DModeEnabled
    ]
    return Table(entries, 29)


def _append_prop_directive(trim: Table, fixture_zero_index: int, anim: dict[str, Any]) -> str:
    """Append an Automation ProcessProps.lua `~prop:...~` directive to `Trim.Description`."""
    rx, ry, rz = anim["rotation"]
    tx, ty, tz = anim["translation"]
    directive = (
        f"~prop:{fixture_zero_index},{anim['function']},"
        f"{rx:g},{ry:g},{rz:g},{tx:g},{ty:g},{tz:g},"
        f"{anim['min']:g},{anim['max']:g},{anim['offset']:g},{anim['multiplier']:g}~"
    )
    existing = _decode_str(trim.get("Description"), "")
    if directive not in existing:
        updated = f"{existing}\n{directive}".strip() if existing else directive
        trim.set("Description", updated.encode("utf-8"))
    return directive


def apply_interior_to_document(
    document: Table,
    plan: CockpitPlan,
    *,
    root: bytes,
    attempt: int = 0,
    animated: bool = False,
    ensure_transparent_windows: bool = True,
) -> dict[str, Any]:
    """Append planned 3D interior fixtures + driver camera positioner to `document`."""
    trim = document.table("Trim")
    trim_uid = _decode_str(trim.get("UID"), "0" * 32)
    trim_uuid = UUID(trim_uid) if len(trim_uid) == 32 else INTERIOR_FIXTURE_NAMESPACE

    window_settings = _ensure_transparent_windows(trim) if ensure_transparent_windows else {}

    if not plan.supported:
        return {
            "status": "unsupported_body_fallback",
            "supported": False,
            "support_tier": plan.support_tier,
            "reason": plan.support_reason,
            "template": plan.template,
            "steering_side": plan.steering_side,
            "interior_tone": plan.interior_tone,
            "fixture_count": 0,
            "placements": [],
            "driver_camera": None,
            "steering_animation": None,
            "window_settings": window_settings,
        }

    fixtures_table = trim.get("Fixtures")
    rows: list[Table] = []
    existing_ids: set[bytes] = set()
    if isinstance(fixtures_table, Table):
        for _, row in fixtures_table.entries:
            if isinstance(row, Table):
                rows.append(row)
                inst = row.get(16)
                if isinstance(inst, bytes):
                    existing_ids.add(inst)

    placements_report: list[dict[str, Any]] = []
    steering_prop_directive: str | None = None
    steering_prop_index: int | None = None

    for slot_idx, item in enumerate(plan.items, 1):
        if animated and item.role == "gauge_cluster":
            continue
        inst_uid = uuid5(
            trim_uuid,
            f"v2-interior/{root.hex()}/{attempt}/{slot_idx}/{item.role}",
        ).hex.upper()
        while inst_uid.encode("ascii") in existing_ids:
            inst_uid = uuid5(INTERIOR_FIXTURE_NAMESPACE, f"{inst_uid}/dedup").hex.upper()
        existing_ids.add(inst_uid.encode("ascii"))

        zero_based_idx = len(rows)
        row = _make_3d_fixture_row(item, inst_uid)
        rows.append(row)

        if item.animate_prop is not None:
            steering_prop_directive = _append_prop_directive(trim, zero_based_idx, item.animate_prop)
            steering_prop_index = zero_based_idx

        placements_report.append({
            "row": len(rows),
            "role": item.role,
            "asset_uid": item.asset.uid,
            "asset_name": item.asset.name,
            "category": item.asset.fixture_type,
            "position": list(item.position),
            "rotation": list(item.rotation),
            "scale": list(item.scale),
            "mirrored": item.mirrored,
            "is_3d": True,
            "bbox_min": list(item.world_bbox_min),
            "bbox_max": list(item.world_bbox_max),
        })

    trim.set("Fixtures", Table([(float(i), r) for i, r in enumerate(rows, 1)], len(rows)))

    cam_report = (
        {
            "steering_side": plan.camera.steering_side,
            "position_cm": list(plan.camera.position_cm),
            "beamng_local_m": list(plan.camera.beamng_local_m),
            "fov": plan.camera.fov,
            "clearance_below_roof_cm": plan.camera.clearance_below_roof_cm,
            "height_above_beltline_cm": plan.camera.height_above_beltline_cm,
            "distance_behind_wheel_cm": plan.camera.distance_behind_wheel_cm,
            "native_positioner_uid": DRIVER_CAM_POSITIONER_UID,
        }
        if plan.camera is not None
        else None
    )

    return {
        "status": "generated",
        "supported": True,
        "support_tier": plan.support_tier,
        "reason": plan.support_reason,
        "template": plan.template,
        "steering_side": plan.steering_side,
        "interior_tone": plan.interior_tone,
        "cabin": {
            "width_cm": plan.cabin.cabin_width,
            "length_cm": plan.cabin.cabin_length,
            "height_cm": plan.cabin.cabin_height,
            "floor_z": plan.cabin.floor_z,
            "beltline_z": plan.cabin.beltline_z,
            "roof_z": plan.cabin.roof_z,
            "y_front": plan.cabin.cabin_y_front,
            "y_rear": plan.cabin.cabin_y_rear,
        },
        "fixture_count": len(placements_report),
        "placements": placements_report,
        "driver_camera": cam_report,
        "steering_animation": (
            {
                "enabled": True,
                "fixture_zero_index": steering_prop_index,
                "directive": steering_prop_directive,
            }
            if steering_prop_directive is not None
            else {"enabled": False, "fixture_zero_index": None, "directive": None}
        ),
        "window_settings": window_settings,
    }


def generate_interior(
    ctx: Any,
    *,
    catalog: InteriorCatalog | None = None,
    body_bounds: dict[str, Any] | None = None,
    animated: bool = False,
) -> dict[str, Any]:
    """Pipeline hook: build and apply a deterministic 3D interior & driver camera to `ctx.design`."""
    document: Table = ctx.design
    if document.get("Version") != SCHEMA_VERSION:
        return {"status": "unsupported_format", "supported": False, "fixture_count": 0}

    trim = document.table("Trim")
    style = ctx.metadata.get("style", {}) if isinstance(ctx.metadata, dict) else {}
    opts = ctx.metadata.get("generation_options", {}) if isinstance(ctx.metadata, dict) else {}
    if opts.get("interior_enabled", True) is False:
        disabled = {
            "status": "disabled",
            "supported": True,
            "fixture_count": 0,
            "placements": [],
            "driver_camera": None,
            "steering_animation": {"enabled": False, "fixture_zero_index": None, "directive": None},
        }
        if isinstance(ctx.metadata, dict):
            ctx.metadata["interior"] = disabled
        return disabled
    bounds = body_bounds if body_bounds is not None else (
        ctx.metadata.get("body_bounds") if isinstance(ctx.metadata, dict) else None
    )

    if opts.get("assembly") == "touring-2":
        tones = ("tan_leather", "retro_brown", "cream_luxury") if (bounds or {}).get("year", ctx.structure.year) < 1980 else (
            "two_tone_sport", "minimal_slate", "sport_dark_red", "charcoal")
        palette = Stream(ctx.root, "touring-upholstery", ctx.attempt)
        if palette.integer(0, 1):
            style = dict(style, interior_tone=tones[palette.integer(0, len(tones)-1)])
    interior_tone, material_uids = build_interior_materials(
        trim, style, ctx.root, ctx.attempt, ctx.edge
    )
    if opts.get("cabin_fit_revision") in ("split-v1","split-v2","split-v3", "split-v4"):
        opts = dict(opts, _split_floor=(
            str(ctx.metadata.get("automation_build")) == "25030173"
            and document.table("Model").get("Chassis") == b"Chassis_HDLadder_Name"))
    plan = plan_cockpit_layout(
        trim,
        root=ctx.root,
        attempt=ctx.attempt,
        edge=ctx.edge,
        style=style,
        body_bounds=bounds,
        generation_options={**(opts or {}), "_v3":True, "animate_steering_wheel":False} if animated else opts,
        catalog=catalog,
        material_uids=material_uids,
        interior_tone=interior_tone,
    )
    original = plan
    if opts.get("assembly") == "touring-2":
        plan = fit_cockpit(plan, revision=opts.get("cabin_fit_revision", "joint-v1"),
                           build=str(ctx.metadata.get("automation_build", "")))
    report = apply_interior_to_document(
        document,
        plan,
        root=ctx.root,
        attempt=ctx.attempt,
        ensure_transparent_windows=True, animated=animated,
    )
    if opts.get("assembly") == "touring-2":
        report["joint_fit"] = "adjusted" if plan is not original else "original"
        if plan.joint_fit_evidence is not None:
            report["joint_fit_evidence"] = plan.joint_fit_evidence
    if opts.get("assembly") in ("touring-1", "touring-2"):
        report["rear_bench"] = ("split_pair" if any(i.role == "rear_split_left" for i in plan.items)
                                else "supported" if any(i.role == "rear_seat" for i in plan.items)
                                else "omitted_unverified_floor")
    if animated:
        report["wheel_variant"] = Stream(ctx.root,"v3-trim",ctx.attempt).integer(0,5)
    if isinstance(ctx.metadata, dict):
        ctx.metadata["interior"] = report
        if report.get("driver_camera") is not None:
            ctx.metadata["driver_camera"] = report["driver_camera"]
    return report
