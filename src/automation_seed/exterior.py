"""Playable V2 procedural exterior visual design, body bounds, and semantic fixture placement."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from math import floor, isfinite, sqrt
from pathlib import Path, PurePosixPath
import re
import tempfile
import zipfile
from xml.etree import ElementTree as ET
import unicodedata
from typing import Any
from uuid import UUID, uuid5

from .dotcar import Table, Value
from .fixture_catalog import ExteriorCatalog, ExteriorFixture, load_exterior_catalog
from .generator import GenerationContext
from .morphs import MorphError, MorphProfile, apply_experimental_morphs
from .paint import apply_procedural_paint
from .rng import Stream
from .styling import ResolvedStyle, select_style

_SCHEMA_VERSION = 2608310000
_EMPTY_GUID = b"0" * 32

_BODY_TYPE_TO_CLASS: dict[str, str] = {
    "EBodyType::EBT_SEDAN": "sedan",
    "EBodyType::EBT_COUPE": "coupe",
    "EBodyType::EBT_HATCHBACK": "hatchback",
    "EBodyType::EBT_WAGON": "wagon",
    "EBodyType::EBT_SUV": "suv",
    "EBodyType::EBT_VAN": "van",
    "EBodyType::EBT_PEOPLEMOVER": "peoplemover",
    "EBodyType::EBT_TRUCK": "truck",
}

_DENSITY_MULTIPLIER: dict[str, float] = {
    "clean": 0.25,
    "normal": 1.0,
    "loaded": 1.65,
}

_BELTLINE_RATIO_BY_CLASS: dict[str, float] = {
    "coupe": 0.56,
    "sedan": 0.54,
    "hatchback": 0.52,
    "wagon": 0.52,
    "suv": 0.50,
    "van": 0.47,
    "peoplemover": 0.48,
    "truck": 0.52,
    "unknown": 0.52,
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _rand_float(stream: Stream, lo: float, hi: float) -> float:
    if hi <= lo:
        return lo
    return lo + (hi - lo) * (stream.integer(0, 10000) / 10000.0)


def _decode_str(value: Value, default: str = "") -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return default


def _finite_float(value: Value, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(float(value)):
        return float(value)
    return default


def _extract_engine_bounds_yz(bounds_table: Value) -> tuple[list[float], list[float]]:
    ys: list[float] = []
    zs: list[float] = []
    if not isinstance(bounds_table, Table):
        return ys, zs
    for _, pt in bounds_table.entries:
        if isinstance(pt, Table):
            y = pt.get(2)
            z = pt.get(3)
            if isinstance(y, (int, float)) and isfinite(float(y)):
                ys.append(float(y))
            if isinstance(z, (int, float)) and isfinite(float(z)):
                zs.append(float(z))
    return ys, zs


def _normalize_morph_deltas(raw: dict[str, Any] | None) -> dict[str, tuple[float, float, float]]:
    result: dict[str, tuple[float, float, float]] = {}
    if not isinstance(raw, dict):
        return result
    for name, vec in raw.items():
        if isinstance(vec, (list, tuple)) and len(vec) == 3:
            vals = tuple(float(v) for v in vec)
            if all(isfinite(v) for v in vals):
                result[str(name).lower().replace("-", "_")] = (vals[0], vals[1], vals[2])
    return result


def compute_body_bounds(
    trim: Table,
    *,
    morph_deltas: dict[str, Any] | None = None,
    shell_bounds_cm: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute final body-relative geometry bounds in Automation cm coordinates.

    Coordinate convention (empirically verified against Automation build 25030173):
    - Units: centimeters (cm)
    - +X: vehicle LEFT (LHD driver side), -X: vehicle RIGHT (RHD driver side)
    - +Y: FRONT (FrontAxleYPosition > 0), -Y: REAR (RearAxleYPosition < 0)
    - +Z: UP (body bottom sill around -4.5 cm, roof peak at z_min + height)

    Accounts for ``Trim.Bones`` morph deltas when supplied via ``morph_deltas``
    and marks ``morphed=True`` whenever ``Trim.Bones`` is populated.
    """
    body = trim.get("BodyVariant")
    if not isinstance(body, Table):
        raise ValueError("Trim is missing BodyVariant table.")
    dims = body.get("BodyDimensions")
    if not isinstance(dims, Table):
        raise ValueError("BodyVariant is missing BodyDimensions table.")

    width = _finite_float(dims.get("x"), 170.0)
    length = _finite_float(dims.get("y"), 420.0)
    height = _finite_float(dims.get("z"), 128.0)
    if width <= 0 or length <= 0 or height <= 0:
        raise ValueError(f"Invalid BodyDimensions: x={width}, y={length}, z={height}")

    front_axle_y = _finite_float(body.get("FrontAxleYPosition"), length * 0.30)
    rear_axle_y = _finite_float(body.get("RearAxleYPosition"), -length * 0.30)
    wheelbase = _finite_float(body.get("WheelBase"), front_axle_y - rear_axle_y)
    if wheelbase <= 0:
        wheelbase = max(120.0, front_axle_y - rear_axle_y)

    track_front = _finite_float(body.get("BaseFrontTrackWidth"), width * 0.84)
    track_rear = _finite_float(body.get("BaseRearTrackWidth"), width * 0.84)
    height_offset = _finite_float(body.get("HeightOffset"), 0.0)
    body_type = _decode_str(body.get("BodyType"), "EBodyType::EBT_SEDAN")
    body_class = _BODY_TYPE_TO_CLASS.get(body_type, "unknown")
    doors = max(2, int(round(_finite_float(body.get("Doors"), 4.0))))
    cab_over = bool(body.get("CabOver", False))
    convertible = bool(body.get("ConvertableHard", False)) or bool(body.get("ConvertableSoft", False))
    year = int(round(_finite_float(body.get("Year"), 1995.0)))
    body_uid = _decode_str(body.get("UID"), "")

    # Estimate longitudinal center (y_mid) from axles + engine bay bounds
    axle_mid = (front_axle_y + rear_axle_y) / 2.0
    feb_y, feb_z = _extract_engine_bounds_yz(body.get("FrontEngineBounds"))
    reb_y, _ = _extract_engine_bounds_yz(body.get("RearEngineBounds"))
    if feb_y and reb_y:
        eng_mid = (max(feb_y) + min(reb_y)) / 2.0
        y_mid = 0.55 * eng_mid + 0.45 * axle_mid - 7.0
    else:
        y_mid = axle_mid - 8.5

    y_max = y_mid + length / 2.0
    y_min = y_mid - length / 2.0

    # Ensure sensible minimum overhangs beyond both axles
    min_overhang = 22.0
    if y_max < front_axle_y + min_overhang:
        shift = (front_axle_y + min_overhang) - y_max
        y_max += shift
        y_min += shift
    elif y_min > rear_axle_y - min_overhang:
        shift = y_min - (rear_axle_y - min_overhang)
        y_max -= shift
        y_min -= shift
    y_mid = (y_min + y_max) / 2.0

    half_width = width / 2.0
    x_min = -half_width
    x_max = half_width

    # Empirical vertical sill baseline across vanilla Automation bodies
    z_min = _clamp(-4.5 - 0.15 * height_offset, -8.0, 4.5)
    z_max = z_min + height

    # V7 can supply an absolute shell in the native axle frame. Reject a
    # partial, displaced or implausibly scaled observation as a single unit.
    measured = False
    if isinstance(shell_bounds_cm, dict):
        a, b, c, d, e, f = (
            _finite_float(shell_bounds_cm.get(key), float("nan"))
            for key in ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")
        )
        if (all(isfinite(n) for n in (a, b, c, d, e, f))
                and abs(a + b) < 1 and abs(e - z_min) < 12
                and c < rear_axle_y - min_overhang and d > front_axle_y + min_overhang
                and all(.8 <= actual / reference <= 1.2 for actual, reference in
                        ((b-a, width), (d-c, length), (f-e, height)))):
            x_min, x_max, y_min, y_max, z_min, z_max = a, b, c, d, e, f
            width, length, height = b-a, d-c, f-e
            half_width, y_mid = width / 2, (c+d) / 2
            measured = True

    # Cabin & deck landmarks
    floor_z = z_min + max(8.0, height * 0.095)
    belt_ratio = _BELTLINE_RATIO_BY_CLASS.get(body_class, 0.52)
    beltline_z = z_min + height * belt_ratio
    if feb_z:
        feb_top = max(feb_z)
        if z_min + height * 0.36 <= feb_top <= z_min + height * 0.68:
            beltline_z = 0.55 * beltline_z + 0.45 * feb_top

    hood_z = _clamp(beltline_z - height * 0.03, z_min + height * 0.34, z_max - height * 0.24)
    roof_z = z_max - max(2.0, height * 0.025)

    front_overhang = y_max - front_axle_y
    rear_overhang = rear_axle_y - y_min

    # Cabin front (firewall / windshield base)
    if cab_over:
        cabin_y_front = y_max - length * 0.14
    elif feb_y:
        cabin_y_front = _clamp(min(feb_y) - 6.0, front_axle_y - wheelbase * 0.45, front_axle_y - wheelbase * 0.08)
    else:
        cabin_y_front = front_axle_y - wheelbase * (0.20 if body_class in ("van", "peoplemover") else 0.26)

    # Cabin rear (C/D-pillar / rear cabin wall)
    if body_class in ("van", "peoplemover"):
        cabin_y_rear = rear_axle_y - rear_overhang * 0.62
    elif body_class in ("suv", "wagon"):
        cabin_y_rear = rear_axle_y - rear_overhang * 0.52
    elif body_class == "hatchback":
        cabin_y_rear = rear_axle_y - rear_overhang * 0.34
    elif body_class == "truck":
        cabin_y_rear = rear_axle_y + wheelbase * 0.14
    elif body_class == "coupe":
        cabin_y_rear = rear_axle_y + wheelbase * 0.06
    else:  # sedan / unknown
        cabin_y_rear = rear_axle_y - rear_overhang * 0.08

    # Ensure cabin always has usable length
    if cabin_y_front - cabin_y_rear < 90.0:
        center_cabin = (front_axle_y + rear_axle_y) / 2.0 - 5.0
        cabin_y_front = min(y_max - 35.0, center_cabin + 55.0)
        cabin_y_rear = max(y_min + 25.0, center_cabin - 55.0)

    # Apply morph bone deltas when present
    bones_table = trim.get("Bones")
    has_bones = isinstance(bones_table, Table) and bool(bones_table.entries)
    deltas = _normalize_morph_deltas(morph_deltas)
    morphed = has_bones or bool(deltas)

    if deltas and not measured:
        front_dy = 0.0
        rear_dy = 0.0
        width_dx = 0.0
        roof_dz = 0.0
        hood_dz = 0.0
        cabin_front_dy = 0.0
        cabin_rear_dy = 0.0
        for bname, (dx, dy, dz) in deltas.items():
            if any(tok in bname for tok in ("front_length", "front_end", "front_bumper", "nose")):
                if abs(dy) > abs(front_dy):
                    front_dy = dy
            if any(tok in bname for tok in ("rear_length", "rear_end", "rear_bumper", "tail", "boot")):
                if abs(dy) > abs(rear_dy):
                    rear_dy = dy
            if any(tok in bname for tok in ("fender", "quarter", "side_", "arch", "door")):
                width_dx = max(width_dx, abs(dx))
            if "roof" in bname:
                if abs(dz) > abs(roof_dz):
                    roof_dz = dz
            if "hood" in bname or "bonnet" in bname or "fender_height" in bname:
                if abs(dz) > abs(hood_dz):
                    hood_dz = dz
            if "a_pillar" in bname or "cabin_front" in bname:
                if abs(dy) > abs(cabin_front_dy):
                    cabin_front_dy = dy
            if ("c_pillar" in bname or "d_pillar" in bname
                    or "rear_pillar" in bname or "cabin_rear" in bname):
                if abs(dy) > abs(cabin_rear_dy):
                    cabin_rear_dy = dy

        y_max += front_dy
        y_min += rear_dy
        half_width = max(55.0, half_width + width_dx)
        x_min = -half_width
        x_max = half_width
        width = half_width * 2.0
        length = max(200.0, y_max - y_min)
        y_mid = (y_min + y_max) / 2.0
        z_max = max(z_min + 80.0, z_max + roof_dz)
        roof_z = max(beltline_z + 20.0, roof_z + roof_dz)
        height = z_max - z_min
        hood_z = _clamp(hood_z + hood_dz, z_min + height * 0.30, roof_z - 15.0)
        cabin_y_front = _clamp(cabin_y_front + cabin_front_dy, cabin_y_rear + 85.0, y_max - 25.0)
        cabin_y_rear = _clamp(cabin_y_rear + cabin_rear_dy, y_min + 15.0, cabin_y_front - 85.0)
        front_overhang = y_max - front_axle_y
        rear_overhang = rear_axle_y - y_min

    cabin_x_half = half_width * (0.80 if body_class in ("van", "peoplemover", "suv") else 0.76)

    return {
        "units": "cm",
        "axes": {"left": "+X", "right": "-X", "front": "+Y", "rear": "-Y", "up": "+Z"},
        "body_uid": body_uid,
        "body_type": body_type,
        "body_class": body_class,
        "doors": doors,
        "cab_over": cab_over,
        "convertible": convertible,
        "year": year,
        "width": round(width, 3),
        "length": round(length, 3),
        "height": round(height, 3),
        "half_width": round(half_width, 3),
        "wheelbase": round(wheelbase, 3),
        "front_axle_y": round(front_axle_y, 3),
        "rear_axle_y": round(rear_axle_y, 3),
        "track_front": round(track_front, 3),
        "track_rear": round(track_rear, 3),
        "height_offset": round(height_offset, 3),
        "x_min": round(x_min, 3),
        "x_max": round(x_max, 3),
        "y_min": round(y_min, 3),
        "y_max": round(y_max, 3),
        "y_mid": round(y_mid, 3),
        "z_min": round(z_min, 3),
        "z_max": round(z_max, 3),
        "front_overhang": round(front_overhang, 3),
        "rear_overhang": round(rear_overhang, 3),
        "cabin_y_front": round(cabin_y_front, 3),
        "cabin_y_rear": round(cabin_y_rear, 3),
        "cabin_x_half": round(cabin_x_half, 3),
        "floor_z": round(floor_z, 3),
        "beltline_z": round(beltline_z, 3),
        "roof_z": round(roof_z, 3),
        "hood_y_front": round(y_max - 4.0, 3),
        "hood_y_rear": round(cabin_y_front, 3),
        "hood_z": round(hood_z, 3),
        "trunk_y_front": round(cabin_y_rear, 3),
        "trunk_y_rear": round(y_min, 3),
        "morphed": morphed,
        "bone_deltas": {k: list(v) for k, v in sorted(deltas.items())},
        **({"anchor_basis": "native_shell"} if measured else {}),
    }


def make_fixture_row(
    asset_uid: str,
    pos: tuple[float, float, float],
    rot: tuple[float, float, float],
    scale: tuple[float, float, float],
    mirrored: bool,
    category: str,
    instance_uid: str,
    *,
    layer: float = 0.0,
    angle2d: float = 0.0,
    materials: dict[str, str] | None = None,
    f18: bool = False,
    cardinal: bool = True,
    cardinal_up: bool = True,
    is_3d: bool = False,
    custom_name: str = "",
    depth_offset: float = 0.0,
    f29: bool = False,
) -> Table:
    """Build a verified 29-field Automation fixture row table."""
    mat_entries = [
        (k.encode("ascii"), v.encode("ascii"))
        for k, v in sorted((materials or {}).items())
    ]
    entries = [
        (1.0, asset_uid.encode("ascii")),
        (2.0, round(float(pos[0]), 4)),
        (3.0, round(float(pos[1]), 4)),
        (4.0, round(float(pos[2]), 4)),
        (5.0, round(float(rot[0]), 4)),
        (6.0, round(float(rot[1]), 4)),
        (7.0, round(float(rot[2]), 4)),
        (8.0, round(float(scale[0]), 4)),
        (9.0, round(float(scale[1]), 4)),
        (10.0, round(float(scale[2]), 4)),
        (11.0, bool(mirrored)),
        (12.0, float(layer)),
        (13.0, round(float(angle2d), 4)),
        (14.0, category.encode("ascii")),
        (15.0, Table(mat_entries, 0)),
        (16.0, instance_uid.encode("ascii")),
        (17.0, _EMPTY_GUID),
        (18.0, bool(f18)),
        (19.0, bool(cardinal)),
        (20.0, bool(cardinal_up)),
        (21.0, b""),
        (22.0, bool(is_3d)),
        (23.0, Table([], 0)),
        (24.0, b""),
        (25.0, custom_name.encode("utf-8")),
        (26.0, None),
        (27.0, b""),
        (28.0, round(float(depth_offset), 4)),
        (29.0, bool(f29)),
    ]
    return Table(entries, 29)


@dataclass
class _PlacedSpec:
    role: str
    zone: str
    fixture: ExteriorFixture
    pos: tuple[float, float, float]
    rot: tuple[float, float, float]
    scale: tuple[float, float, float]
    mirrored: bool
    cardinal: bool
    angle2d: float = 0.0
    layer: float = 0.0
    layout: str = ""
    attachment: str = ""


def _pick_asset(
    catalog: ExteriorCatalog,
    role: str,
    style: ResolvedStyle,
    stream: Stream,
    *,
    require_conforming: bool = False,
) -> ExteriorFixture | None:
    """Select a real vanilla fixture for ``role`` biased toward style & era without collapsing diversity."""
    pref = (*style.rules.preferred_tags, style.era_hint) if not style.cursed else ()
    avoid = style.rules.avoid_tags if not style.cursed else ()
    ranked = catalog.query(
        role,
        preferred_tags=pref,
        avoid_tags=avoid,
        year=None if style.cursed else style.year,
        require_conforming=require_conforming,
    )
    if not ranked:
        return None
    if style.cursed or len(ranked) <= 3:
        return ranked[stream.integer(0, len(ranked) - 1)]
    # Pick from top half (at least 6 candidates) to maintain strong visual coherence AND rich seed variety
    top_k = max(6, (len(ranked) + 1) // 2)
    top_k = min(top_k, len(ranked))
    return ranked[stream.integer(0, top_k - 1)]


def _fit_scale(
    fixture: ExteriorFixture,
    target_w: float,
    target_h: float,
    *,
    depth_scale: float = 1.0,
    min_scale: float = 0.35,
    max_scale: float = 2.15,
    uniform: bool = False,
) -> tuple[float, float, float]:
    """Compute realistic (sx, sy, sz) scaling factors from real asset ApproxSize."""
    aw, _ad, ah = fixture.approx_size
    sx = _clamp(target_w / max(aw, 2.0), min_scale, max_scale)
    sz = _clamp(target_h / max(ah, 2.0), min_scale, max_scale)
    if uniform:
        u = _clamp((sx + sz) / 2.0, min_scale, max_scale)
        return (round(u, 4), round(_clamp(u * depth_scale, min_scale, max_scale), 4), round(u, 4))
    sy = _clamp(depth_scale, min_scale, max_scale)
    return (round(sx, 4), round(sy, 4), round(sz, 4))


def _chance(stream: Stream, probability: float) -> bool:
    if probability <= 0.0:
        return False
    if probability >= 1.0:
        return True
    return stream.integer(0, 9999) < int(round(probability * 10000))


def _front_corner_setback_cm(bounds: dict[str, Any]) -> float:
    """Empirical front-corner Y setback from y_max so headlights/fogs hit curved fenders."""
    year = int(bounds.get("year", 1995))
    body_class = str(bounds.get("body_class", "sedan"))
    if year <= 1945 and body_class != "suv":
        return 21.0
    if year < 1965:
        return 6.0
    return 7.5


def _rear_corner_setback_cm(bounds: dict[str, Any]) -> float:
    """Empirical rear-corner Y inset from y_min so taillights hit sloped fastback/modern tails."""
    year = int(bounds.get("year", 1995))
    body_class = str(bounds.get("body_class", "sedan"))
    if year <= 1945 and body_class != "suv":
        return 14.5
    if year < 1965:
        return 7.0
    return 5.0


def _mirror_x_ratio(bounds: dict[str, Any]) -> float:
    """Empirical door-shoulder X ratio so side mirrors sit flush against tapered cowls."""
    year = int(bounds.get("year", 1995))
    body_class = str(bounds.get("body_class", "sedan"))
    if year <= 1945 and body_class != "suv":
        return 0.78
    if year < 1965:
        return 0.88
    return 0.94


def _plan_exterior_placements(
    bounds: dict[str, Any],
    style: ResolvedStyle,
    catalog: ExteriorCatalog,
    fx_stream: Stream,
    tx_stream: Stream,
    *,
    cosmetics_revision: str = "legacy",
) -> list[_PlacedSpec]:
    """Plan semantically coherent exterior fixtures across all body-relative zones."""
    w = bounds["width"]
    hw = bounds["half_width"]
    length = bounds["length"]
    h = bounds["height"]
    y_max = bounds["y_max"]
    y_min = bounds["y_min"]
    y_mid = bounds["y_mid"]
    z_min = bounds["z_min"]
    belt_z = bounds["beltline_z"]
    hood_z = bounds["hood_z"]
    roof_z = bounds["roof_z"]
    cabin_y_front = bounds["cabin_y_front"]
    cabin_y_rear = bounds["cabin_y_rear"]
    cabin_x_half = bounds["cabin_x_half"]
    front_axle_y = bounds["front_axle_y"]
    rear_axle_y = bounds["rear_axle_y"]
    body_class = bounds["body_class"]
    cab_over = bounds["cab_over"]
    convertible = bounds["convertible"]
    doors = bounds["doors"]

    rules = style.rules
    cursed = style.cursed
    density_mult = _DENSITY_MULTIPLIER.get(style.accessory_density, 1.0)
    max_sc = 2.60 if cursed else 2.05

    placements: list[_PlacedSpec] = []

    # --- 1. FRONT FASCIA: Grille + Paired Headlights + Optional Front Bumper ---
    year = int(bounds.get("year", 1995))
    front_corner_y = y_max - _front_corner_setback_cm(bounds)
    rear_corner_y = y_min + _rear_corner_setback_cm(bounds)

    grille_half_w = 0.0
    grille_z = z_min + h * _rand_float(tx_stream, 0.19, 0.24)
    grille_asset = _pick_asset(catalog, "grille", style, fx_stream, require_conforming=True)
    if grille_asset is not None:
        g_mult = _rand_float(tx_stream, *rules.grille_scale_range)
        g_width_frac = 0.25 if year < 1965 else 0.33
        g_target_w = _clamp(w * g_width_frac * g_mult, 30.0, w * (0.36 if year < 1965 else 0.50))
        if cosmetics_revision in ("body-relative-v2", "body-relative-v3", "body-relative-v4", "body-relative-v5"):
            g_target_w = min(w*.46, g_target_w*{"minimal":.76,"horizontal":1.13,
                "wide-center":1.20,"stacked":.85}.get(bounds.get("grille_language"),1.))
        g_target_h = _clamp(h * 0.12 * g_mult, 9.0, min(18.0, h * 0.17))
        g_scale = _fit_scale(grille_asset, g_target_w, g_target_h, max_scale=min(max_sc, 1.45))
        grille_half_w = (grille_asset.approx_size[0] * g_scale[0]) / 2.0
        placements.append(_PlacedSpec(
            role="grille",
            zone="front_fascia_center",
            fixture=grille_asset,
            pos=(0.0, y_max - 3.0, grille_z),
            rot=(0.0, 0.0, 0.0),
            scale=g_scale,
            mirrored=False,
            cardinal=True,
            layer=0.0,
        ))

    hl_asset = _pick_asset(catalog, "headlight", style, fx_stream, require_conforming=True)
    hl_z = z_min + h * (_rand_float(tx_stream, 0.28, 0.35) if year < 1965 else _rand_float(tx_stream, 0.31, 0.39))
    hl_x = hw * (_rand_float(tx_stream, 0.54, 0.64) if year < 1965 else _rand_float(tx_stream, 0.58, 0.70))
    if hl_asset is not None:
        hl_mult = _rand_float(tx_stream, *rules.headlight_scale_range)
        hl_target_w = _clamp(w * (0.14 if year < 1965 else 0.17) * hl_mult, 16.0, hw * 0.42)
        hl_target_h = _clamp(h * 0.13 * hl_mult, 11.0, h * 0.21)
        hl_scale = _fit_scale(hl_asset, hl_target_w, hl_target_h, max_scale=min(max_sc, 1.65))
        hl_half_w = (hl_asset.approx_size[0] * hl_scale[0]) / 2.0
        # Keep clear separation between grille and headlights while staying on the front fenders
        min_hl_x = grille_half_w + hl_half_w + 4.0
        hl_x = _clamp(max(hl_x, min_hl_x), hw * 0.46, hw - max(10.0, hl_half_w * 0.65))
        if cursed and _chance(fx_stream, 0.35):
            # Occasional chaotic asymmetric headlights ONLY in cursed mode
            hl_asset_2 = _pick_asset(catalog, "headlight", style, fx_stream, require_conforming=True) or hl_asset
            placements.append(_PlacedSpec(
                role="headlight", zone="front_corners", fixture=hl_asset,
                pos=(-hl_x, front_corner_y, hl_z), rot=(0.0, 0.0, 0.0), scale=hl_scale,
                mirrored=False, cardinal=True, angle2d=_rand_float(tx_stream, -15.0, 15.0),
            ))
            placements.append(_PlacedSpec(
                role="headlight", zone="front_corners", fixture=hl_asset_2,
                pos=(hl_x, front_corner_y, hl_z + _rand_float(tx_stream, -6.0, 6.0)),
                rot=(0.0, 0.0, 0.0), scale=_fit_scale(hl_asset_2, hl_target_w * 0.85, hl_target_h * 1.15, max_scale=max_sc),
                mirrored=False, cardinal=True, angle2d=_rand_float(tx_stream, -18.0, 18.0),
            ))
        else:
            placements.append(_PlacedSpec(
                role="headlight",
                zone="front_corners",
                fixture=hl_asset,
                pos=(-hl_x, front_corner_y, hl_z),
                rot=(0.0, 0.0, 0.0),
                scale=hl_scale,
                mirrored=True,
                cardinal=True,
                layer=1.0,
            ))

    has_front_bumper = _chance(fx_stream, rules.front_bumper_chance)
    if has_front_bumper:
        fb_asset = _pick_asset(catalog, "bumper", style, fx_stream)
        if fb_asset is not None:
            fb_target_w = _clamp(w * _rand_float(tx_stream, 0.78, 0.90), 95.0, w * 0.94)
            fb_target_h = _clamp(h * _rand_float(tx_stream, 0.09, 0.15), 9.0, 24.0)
            fb_scale = _fit_scale(fb_asset, fb_target_w, fb_target_h, max_scale=max_sc)
            placements.append(_PlacedSpec(
                role="bumper",
                zone="front_lower_bumper",
                fixture=fb_asset,
                pos=(0.0, y_max, z_min + h * _rand_float(tx_stream, 0.11, 0.17)),
                rot=(0.0, 0.0, 0.0),
                scale=fb_scale,
                mirrored=False,
                cardinal=True,
                layer=1.0,
            ))

    # --- 2. REAR FASCIA: Paired Taillights + License Plate + Exhaust + Optional Rear Bumper ---
    tl_asset = _pick_asset(catalog, "taillight", style, fx_stream, require_conforming=True)
    tl_z = z_min + h * (_rand_float(tx_stream, 0.25, 0.33) if year < 1965 else _rand_float(tx_stream, 0.31, 0.41))
    tl_x = hw * (_rand_float(tx_stream, 0.48, 0.60) if year < 1965 else _rand_float(tx_stream, 0.56, 0.70))
    if tl_asset is not None:
        tl_mult = _rand_float(tx_stream, *rules.taillight_scale_range)
        tl_target_w = _clamp(w * (0.14 if year < 1965 else 0.19) * tl_mult, 14.0, hw * 0.46)
        tl_target_h = _clamp(h * 0.12 * tl_mult, 9.0, h * 0.20)
        tl_scale = _fit_scale(tl_asset, tl_target_w, tl_target_h, max_scale=min(max_sc, 1.65))
        tl_half_w = (tl_asset.approx_size[0] * tl_scale[0]) / 2.0
        tl_x = _clamp(tl_x, max(28.0, tl_half_w + 18.0), hw - max(10.0, tl_half_w * 0.60))
        placements.append(_PlacedSpec(
            role="taillight",
            zone="rear_corners",
            fixture=tl_asset,
            pos=(-tl_x, rear_corner_y, tl_z),
            rot=(0.0, 0.0, -180.0),
            scale=tl_scale,
            mirrored=True,
            cardinal=True,
            layer=1.0,
        ))

    plate_asset = _pick_asset(catalog, "license_plate", style, fx_stream)
    if plate_asset is not None:
        # Standard Euro (~52x14cm) and US (~32x16cm) plates preserve natural aspect ratio near 1.0 scale.
        p_u = round(_clamp((w / 172.0) * _rand_float(tx_stream, 0.88, 1.04), 0.78, 1.08), 4)
        p_scale = (p_u, 0.35, p_u)
        placements.append(_PlacedSpec(
            role="license_plate",
            zone="rear_fascia_center",
            fixture=plate_asset,
            pos=(0.0, y_min, z_min + h * _rand_float(tx_stream, 0.24, 0.34)),
            rot=(0.0, 0.0, -180.0),
            scale=p_scale,
            mirrored=False,
            cardinal=True,
            layer=2.0,
        ))
        if _chance(fx_stream, 0.65):
            # Optional front license plate
            front_plate_x = 0.0 if not (style.family in ("sport", "street_tuner", "rally") and _chance(fx_stream, 0.28)) else hw * 0.34
            placements.append(_PlacedSpec(
                role="license_plate",
                zone="front_lower_bumper",
                fixture=plate_asset,
                pos=(front_plate_x, y_max, z_min + h * _rand_float(tx_stream, 0.13, 0.20)),
                rot=(0.0, 0.0, 0.0),
                scale=p_scale,
                mirrored=False,
                cardinal=True,
                layer=2.0,
            ))

    has_rear_bumper = _chance(fx_stream, rules.rear_bumper_chance)
    if has_rear_bumper:
        rb_asset = _pick_asset(catalog, "bumper", style, fx_stream)
        if rb_asset is not None:
            rb_target_w = _clamp(w * _rand_float(tx_stream, 0.78, 0.90), 95.0, w * 0.94)
            rb_target_h = _clamp(h * _rand_float(tx_stream, 0.09, 0.14), 9.0, 22.0)
            rb_scale = _fit_scale(rb_asset, rb_target_w, rb_target_h, max_scale=max_sc)
            placements.append(_PlacedSpec(
                role="bumper",
                zone="rear_lower_bumper",
                fixture=rb_asset,
                pos=(0.0, y_min, z_min + h * _rand_float(tx_stream, 0.12, 0.18)),
                rot=(0.0, 0.0, -180.0),
                scale=rb_scale,
                mirrored=False,
                cardinal=True,
                layer=1.0,
            ))

    exh_asset = _pick_asset(catalog, "exhaust", style, fx_stream)
    if exh_asset is not None:
        if cosmetics_revision in ("body-relative-v1","body-relative-v2","body-relative-v3", "body-relative-v4", "body-relative-v5"):
            # The opt-in layout grammar retains style-family dual-exhaust rates,
            # then chooses an outlet arrangement and anchors it to usable body width
            # and rear overhang. The legacy profile below remains byte-for-byte stable.
            dual_exh = _chance(fx_stream, rules.dual_exhaust_chance)
            if dual_exh:
                arrangement = "dual_inboard" if _chance(tx_stream, 0.35) else "dual_outboard"
            else:
                arrangement = ("single_center", "single_left", "single_right")[fx_stream.integer(0, 2)]

            exh_target = _clamp(w * (0.070 if style.family in ("sport", "street_tuner") else 0.052), 8.0, 16.0)
            if dual_exh:
                exh_target *= 0.78
            exh_scale = _fit_scale(exh_asset, exh_target, exh_target * 0.82, depth_scale=1.0, uniform=True, max_scale=1.8)
            outlet_half_width = exh_asset.approx_size[0] * exh_scale[0] / 2.0
            usable_half_width = max(0.0, hw - outlet_half_width - 1.0)
            if arrangement == "single_center":
                exh_x = 0.0
            else:
                ratio = _rand_float(tx_stream, 0.38, 0.56) if arrangement == "dual_outboard" else _rand_float(tx_stream, 0.25, 0.38)
                if arrangement in ("single_left", "single_right"):
                    ratio = _rand_float(tx_stream, 0.34, 0.51)
                exh_x = min(usable_half_width, hw * ratio)
                if arrangement == "single_left":
                    exh_x = -exh_x
            rear_inset = _clamp(bounds["rear_overhang"] * _rand_float(tx_stream, 0.025, 0.10), 1.0, 6.0)
            exh_y = _clamp(y_min + rear_inset, y_min + 1.0, rear_axle_y - 1.0)
            exh_z = z_min + h * _rand_float(tx_stream, 0.055, 0.105)
            placements.append(_PlacedSpec(
                role="exhaust",
                zone="rear_lower_bumper",
                fixture=exh_asset,
                pos=(exh_x, exh_y, exh_z),
                rot=(0.0, 0.0, -180.0),
                scale=exh_scale,
                mirrored=dual_exh,
                cardinal=True,
                layer=2.0,
            ))
        else:
            dual_exh = _chance(fx_stream, rules.dual_exhaust_chance)
            exh_x = hw * _rand_float(tx_stream, 0.36, 0.54)
            if not dual_exh and _chance(fx_stream, 0.5):
                exh_x = -exh_x
            exh_target = _clamp(w * (0.075 if style.family in ("sport", "street_tuner") else 0.055), 8.0, 16.0)
            exh_scale = _fit_scale(exh_asset, exh_target, exh_target * 0.85, depth_scale=1.0, uniform=True, max_scale=1.8)
            placements.append(_PlacedSpec(
                role="exhaust",
                zone="rear_lower_bumper",
                fixture=exh_asset,
                pos=(exh_x, y_min + 1.0, z_min + h * _rand_float(tx_stream, 0.06, 0.11)),
                rot=(0.0, 0.0, -180.0),
                scale=exh_scale,
                mirrored=dual_exh,
                cardinal=True,
                layer=2.0,
            ))

    # --- 3. SIDE FUNCTIONAL PARTS: Mirrors + Door Handles + Asymmetric Fuel Cap ---
    mirror_asset = _pick_asset(catalog, "mirror", style, fx_stream)
    if mirror_asset is not None:
        m_ref = max(mirror_asset.approx_size[0], mirror_asset.approx_size[1], 6.0)
        m_u = round(_clamp(_clamp(w * 0.075, 9.5, 14.5) / m_ref, 0.70, 1.25), 4)
        m_scale = (m_u, m_u, m_u)
        mirror_x = -hw * _mirror_x_ratio(bounds)
        mirror_y = _clamp(cabin_y_front - 16.0, rear_axle_y + 24.0, front_axle_y - 16.0)
        if style.family == "classic" and style.year < 1978 and not cab_over and _chance(fx_stream, 0.28):
            # Classic fender-mounted mirrors sit cleanly atop the front fender
            mirror_y = front_axle_y - 6.0
        placements.append(_PlacedSpec(
            role="mirror",
            zone="doors",
            fixture=mirror_asset,
            pos=(mirror_x, mirror_y, belt_z - 1.5),
            rot=(0.0, 0.0, 90.0),
            scale=m_scale,
            mirrored=True,
            cardinal=mirror_asset.cardinal,
            layer=1.0,
        ))

    handle_asset = _pick_asset(catalog, "door_handle", style, fx_stream)
    if handle_asset is not None:
        h_scale = _fit_scale(handle_asset, _clamp(w * 0.09, 12.0, 18.0), _clamp(h * 0.04, 4.0, 7.0), depth_scale=1.0, max_scale=1.5)
        front_handle_y = _clamp(cabin_y_front - (cabin_y_front - cabin_y_rear) * 0.42, rear_axle_y + 20.0, cabin_y_front - 32.0)
        placements.append(_PlacedSpec(
            role="door_handle",
            zone="doors",
            fixture=handle_asset,
            pos=(-hw, front_handle_y, belt_z - 6.0),
            rot=(0.0, 0.0, 90.0),
            scale=h_scale,
            mirrored=True,
            cardinal=handle_asset.cardinal,
            layer=1.0,
        ))
        if doors >= 4 and (cabin_y_front - cabin_y_rear) >= 135.0 and body_class != "truck":
            rear_handle_y = _clamp(front_handle_y - (cabin_y_front - cabin_y_rear) * 0.34, rear_axle_y + 6.0, front_handle_y - 48.0)
            placements.append(_PlacedSpec(
                role="door_handle",
                zone="doors",
                fixture=handle_asset,
                pos=(-hw, rear_handle_y, belt_z - 6.0),
                rot=(0.0, 0.0, 90.0),
                scale=h_scale,
                mirrored=True,
                cardinal=handle_asset.cardinal,
                layer=1.0,
            ))

    fuel_asset = _pick_asset(catalog, "fuel_cap", style, fx_stream)
    if fuel_asset is not None:
        fc_side = -1.0 if _chance(fx_stream, 0.5) else 1.0
        fc_yaw = 90.0 if fc_side < 0 else -90.0
        fc_scale = _fit_scale(fuel_asset, 12.0, 12.0, uniform=True, min_scale=0.5, max_scale=1.35)
        placements.append(_PlacedSpec(
            role="fuel_cap",
            zone="rear_fenders",
            fixture=fuel_asset,
            pos=(fc_side * hw, rear_axle_y + _rand_float(tx_stream, -8.0, 14.0), belt_z - 4.0),
            rot=(0.0, 0.0, fc_yaw),
            scale=fc_scale,
            mirrored=False,
            cardinal=fuel_asset.cardinal,
            layer=1.0,
        ))

    # --- 4. OPTIONAL WEIGHTED ACCESSORIES (Style + Density + Body-Class Aware) ---
    min_opt, max_opt = rules.max_optional_accessories
    if style.accessory_density == "clean":
        opt_cap = max(1 if cursed else 0, min(2, int(round(max_opt * 0.35))))
    elif style.accessory_density == "loaded":
        opt_cap = min(10, int(round(max_opt * 1.45)) + 1)
    else:
        opt_cap = fx_stream.integer(min_opt, max_opt) if max_opt > min_opt else max_opt

    # Ordered candidate accessory slots with body-class feasibility checks
    # Note: asymmetric single-arm cowl wipers (`HR_Wipers`) are intentionally omitted from
    # procedural auto-placement because they wrap down narrow/curved fenders in UE4 projection.
    accessory_candidates: list[str] = [
        "fog_light",
        "front_lip",
        "rear_diffuser",
        "wing",
        "spoiler",
        "hood_scoop",
        "hood_vent",
        "side_vent",
        "roof_rail",
        "sunroof",
        "fender_flare",
        "mud_flap",
        "aerial",
        "tow_hook",
        "utility_misc",
        "trim_accent",
    ]

    # Deterministic shuffle of optional candidates so cap doesn't always favor the first items
    shuffled = list(accessory_candidates)
    for i in range(len(shuffled) - 1, 0, -1):
        j = fx_stream.integer(0, i)
        shuffled[i], shuffled[j] = shuffled[j], shuffled[i]

    refined = bounds.get("assembly") == "touring-2"
    added_optional = 0
    chosen_aero_rear = False

    for role in shuffled:
        if added_optional >= opt_cap:
            break
        base_prob = rules.accessory_probs.get(role, 0.0)
        eff_prob = _clamp(base_prob * density_mult, 0.0, 0.96)
        if refined and style.accessory_density != "clean" and base_prob > 0:
            eff_prob = min(.96, eff_prob + (.24 if style.accessory_density == "loaded" else .12))
            if role in ("hood_scoop", "hood_vent") and any(p.zone == "hood" for p in placements):
                continue
            if role in ("wing", "spoiler") and chosen_aero_rear:
                continue
        if not _chance(fx_stream, eff_prob):
            continue

        # Body-class coherence guards (relaxed in cursed mode)
        if not cursed:
            if role in ("hood_scoop", "hood_vent") and (cab_over or (bounds["hood_y_front"] - bounds["hood_y_rear"]) < 42.0):
                continue
            if role in ("roof_rail", "sunroof") and convertible:
                continue
            if role == "roof_rail" and body_class in ("coupe", "truck"):
                continue
            if role == "wing" and body_class in ("van", "peoplemover", "truck", "suv"):
                continue
            if role == "rear_diffuser" and (body_class in ("truck", "van") or year < 1972):
                continue
            if role == "front_lip" and (body_class in ("truck", "van", "suv") or year < 1972):
                continue
            if role in ("wing", "spoiler") and (chosen_aero_rear or year < 1968):
                continue
            if role == "fender_flare" and year < 1955 and style.family not in ("offroad", "rally"):
                continue

        asset = _pick_asset(catalog, role, style, fx_stream)
        if asset is None:
            continue

        if role == "fog_light":
            fg_x = _clamp(hw * _rand_float(tx_stream, 0.48, 0.62), 24.0, hw - 16.0)
            fg_scale = _fit_scale(asset, _clamp(w * 0.095, 11.0, 20.0), _clamp(h * 0.065, 7.0, 13.0), max_scale=1.5)
            placements.append(_PlacedSpec(
                role=role, zone="front_lower_bumper", fixture=asset,
                pos=(-fg_x, front_corner_y, z_min + h * _rand_float(tx_stream, 0.14, 0.21)),
                rot=(0.0, 0.0, 0.0), scale=fg_scale, mirrored=True, cardinal=asset.cardinal, layer=2.0,
            ))
        elif role == "front_lip":
            lip_scale = _fit_scale(asset, _clamp(w * 0.72, 92.0, w * 0.80), _clamp(h * 0.065, 6.0, 12.0), max_scale=min(max_sc, 1.45))
            placements.append(_PlacedSpec(
                role=role, zone="front_lower_bumper", fixture=asset,
                pos=(0.0, y_max - 6.0, z_min + h * _rand_float(tx_stream, 0.04, 0.08)),
                rot=(0.0, 0.0, 0.0), scale=lip_scale, mirrored=False, cardinal=True, layer=2.0,
            ))
        elif role == "rear_diffuser":
            dif_scale = _fit_scale(asset, _clamp(w * 0.78, 92.0, w * 0.88), _clamp(h * 0.11, 10.0, 18.0), max_scale=max_sc)
            placements.append(_PlacedSpec(
                role=role, zone="rear_lower_bumper", fixture=asset,
                pos=(0.0, y_min, z_min + h * _rand_float(tx_stream, 0.06, 0.10)),
                rot=(0.0, 0.0, -180.0), scale=dif_scale, mirrored=False, cardinal=True, layer=1.0,
            ))
        elif role in ("wing", "spoiler"):
            chosen_aero_rear = True
            roof_mounted = body_class in ("hatchback", "wagon", "suv", "van", "peoplemover")
            target_span = _clamp(w * (0.86 if role == "wing" else 0.82), 100.0, w * 0.94)
            target_h = _clamp(h * (0.20 if role == "wing" else 0.08), 8.0, 34.0 if role == "wing" else 14.0)
            aero_scale = _fit_scale(asset, target_span, target_h, max_scale=1.7)
            aero_y = (cabin_y_rear + 8.0) if roof_mounted else (y_min + _rand_float(tx_stream, 10.0, 22.0))
            aero_z = (roof_z - 1.0) if roof_mounted else (belt_z + _rand_float(tx_stream, 2.0, 8.0))
            placements.append(_PlacedSpec(
                role=role, zone="roof" if roof_mounted else "trunk", fixture=asset,
                pos=(0.0, aero_y, aero_z), rot=(-82.0, 0.0, -180.0),
                scale=aero_scale, mirrored=False, cardinal=True, layer=2.0,
            ))
        elif role == "hood_scoop":
            hood_mid_y = (bounds["hood_y_front"] + bounds["hood_y_rear"]) * 0.5
            sc_w = _clamp(w * _rand_float(tx_stream, 0.24, 0.36), 28.0, w * 0.44)
            sc_l = _clamp((bounds["hood_y_front"] - bounds["hood_y_rear"]) * 0.48, 28.0, 62.0)
            sc_scale = _fit_scale(asset, sc_w, sc_l, depth_scale=1.0, max_scale=1.8)
            placements.append(_PlacedSpec(
                role=role, zone="hood", fixture=asset,
                pos=(0.0, hood_mid_y, hood_z), rot=(-84.0, 0.0, 0.0),
                scale=sc_scale, mirrored=False, cardinal=False, layer=1.0,
            ))
        elif role == "hood_vent":
            hood_y = bounds["hood_y_rear"] + (bounds["hood_y_front"] - bounds["hood_y_rear"]) * 0.46
            hv_scale = _fit_scale(asset, _clamp(w * 0.14, 16.0, 28.0), _clamp(length * 0.06, 16.0, 28.0), max_scale=1.6)
            placements.append(_PlacedSpec(
                role=role, zone="hood", fixture=asset,
                pos=(-hw * 0.40, hood_y, hood_z), rot=(-84.0, 0.0, 0.0),
                scale=hv_scale, mirrored=True, cardinal=False, layer=1.0,
            ))
        elif role == "side_vent":
            sv_y = _clamp(front_axle_y - 34.0, cabin_y_front - 12.0, front_axle_y - 18.0)
            sv_scale = _fit_scale(asset, _clamp(length * 0.06, 16.0, 30.0), _clamp(h * 0.10, 10.0, 18.0), max_scale=1.6)
            placements.append(_PlacedSpec(
                role=role, zone="front_fenders", fixture=asset,
                pos=(-hw * _mirror_x_ratio(bounds), sv_y, belt_z - 12.0), rot=(0.0, 0.0, 90.0),
                scale=sv_scale, mirrored=True, cardinal=asset.cardinal, layer=1.0,
            ))
        elif role == "roof_rail":
            roof_len = max(70.0, (cabin_y_front - cabin_y_rear) * 0.72)
            rr_scale = _fit_scale(asset, 5.0, roof_len, depth_scale=1.0, min_scale=0.5, max_scale=1.5)
            placements.append(_PlacedSpec(
                role=role, zone="roof", fixture=asset,
                pos=(-cabin_x_half * 0.76, (cabin_y_front + cabin_y_rear) * 0.5, roof_z),
                rot=(-86.0, 0.0, 0.0), scale=rr_scale, mirrored=True, cardinal=False, layer=1.0,
            ))
        elif role == "sunroof":
            sr_w = _clamp(cabin_x_half * 1.15, 62.0, cabin_x_half * 1.45)
            sr_l = _clamp((cabin_y_front - cabin_y_rear) * 0.34, 38.0, 66.0)
            sr_scale = _fit_scale(asset, sr_w, sr_l, depth_scale=1.0, max_scale=1.4)
            placements.append(_PlacedSpec(
                role=role, zone="roof", fixture=asset,
                pos=(0.0, cabin_y_front - (cabin_y_front - cabin_y_rear) * 0.36, roof_z),
                rot=(-86.0, 0.0, 0.0), scale=sr_scale, mirrored=False, cardinal=False, layer=1.0,
            ))
        elif role == "fender_flare":
            fl_scale = _fit_scale(asset, _clamp(length * 0.16, 52.0, 78.0), _clamp(h * 0.16, 14.0, 26.0), max_scale=1.8)
            for arch_y, zone_name in ((front_axle_y, "front_fenders"), (rear_axle_y, "rear_fenders")):
                placements.append(_PlacedSpec(
                    role=role, zone=zone_name, fixture=asset,
                    pos=(-hw, arch_y, z_min + h * 0.23), rot=(0.0, 0.0, 90.0),
                    scale=fl_scale, mirrored=True, cardinal=True, layer=1.0,
                ))
        elif role == "mud_flap":
            mf_u = round(_rand_float(tx_stream, 0.85, 1.15), 4)
            mf_scale = (mf_u, mf_u, mf_u)
            placements.append(_PlacedSpec(
                role=role, zone="rear_fenders", fixture=asset,
                pos=(-hw + 12.0, rear_axle_y - 34.0, z_min + 8.0), rot=(0.0, 0.0, -180.0),
                scale=mf_scale, mirrored=True, cardinal=True, layer=1.0,
            ))
        elif role == "aerial":
            if cosmetics_revision in ("body-relative-v1","body-relative-v2","body-relative-v3", "body-relative-v4", "body-relative-v5"):
                side_ratio = _rand_float(tx_stream, 0.18, 0.42)
                asym_x = 0.0 if not _chance(fx_stream, rules.asymmetric_accessory_chance) else ((-1.0 if _chance(fx_stream, 0.5) else 1.0) * min(cabin_x_half * side_ratio, hw * 0.48))
                cabin_len = max(1.0, cabin_y_front - cabin_y_rear)
                if convertible:
                    ae_y = _clamp(y_min + bounds["rear_overhang"] * _rand_float(tx_stream, 0.30, 0.68), y_min + 6.0, rear_axle_y - 2.0)
                    ae_z = belt_z + 2.0
                else:
                    roof_anchor = fx_stream.integer(0, 2)
                    ae_y = (
                        cabin_y_front - cabin_len * 0.18
                        if roof_anchor == 0
                        else cabin_y_rear + cabin_len * (0.20 if roof_anchor == 1 else 0.42)
                    )
                    ae_z = roof_z
            else:
                asym_x = 0.0 if not _chance(fx_stream, rules.asymmetric_accessory_chance) else (-hw * 0.45 if _chance(fx_stream, 0.5) else hw * 0.45)
                ae_y = (cabin_y_rear + 14.0) if not convertible else (y_min + 18.0)
                ae_z = roof_z if not convertible else (belt_z + 2.0)
            ae_scale = _fit_scale(asset, 4.0, 18.0, uniform=True, min_scale=0.65, max_scale=1.6)
            placements.append(_PlacedSpec(
                role=role, zone="roof" if not convertible else "rear_fenders", fixture=asset,
                pos=(asym_x, ae_y, ae_z), rot=(-84.0, 0.0, 0.0),
                scale=ae_scale, mirrored=False, cardinal=False, layer=1.0,
            ))
        elif role == "tow_hook":
            th_side = -1.0 if _chance(fx_stream, 0.5) else 1.0
            th_front = _chance(fx_stream, 0.55)
            th_scale = _fit_scale(asset, 9.0, 10.0, uniform=True, min_scale=0.6, max_scale=1.4)
            placements.append(_PlacedSpec(
                role=role, zone="front_lower_bumper" if th_front else "rear_lower_bumper", fixture=asset,
                pos=(th_side * hw * 0.38, y_max if th_front else y_min, z_min + h * 0.10),
                rot=(0.0, 0.0, 0.0 if th_front else -180.0),
                scale=th_scale, mirrored=False, cardinal=True, layer=2.0,
            ))
        elif role == "wiper":
            wp_scale = _fit_scale(asset, _clamp(cabin_x_half * 1.15, 55.0, 95.0), 6.0, max_scale=1.5)
            placements.append(_PlacedSpec(
                role=role, zone="hood", fixture=asset,
                pos=(0.0, cabin_y_front + 6.0, belt_z + 3.0), rot=(-74.0, 0.0, 0.0),
                scale=wp_scale, mirrored=False, cardinal=False, layer=2.0,
            ))
        elif role == "utility_misc":
            um_side = -1.0 if _chance(fx_stream, 0.5) else 1.0
            um_yaw = 90.0 if um_side < 0 else -90.0
            um_scale = _fit_scale(asset, 18.0, 20.0, uniform=True, min_scale=0.6, max_scale=1.35)
            if cosmetics_revision in ("body-relative-v1","body-relative-v2","body-relative-v3", "body-relative-v4", "body-relative-v5"):
                rear_inset = bounds["rear_overhang"] * _rand_float(tx_stream, 0.16, 0.56)
                um_y = _clamp(rear_axle_y - rear_inset, y_min + 5.0, rear_axle_y - 5.0)
                um_z = z_min + h * _rand_float(tx_stream, 0.24, 0.43)
            else:
                um_y = rear_axle_y - 12.0
                um_z = belt_z - 14.0
            placements.append(_PlacedSpec(
                role=role, zone="rear_fenders", fixture=asset,
                pos=(um_side * hw, um_y, um_z),
                rot=(0.0, 0.0, um_yaw), scale=um_scale, mirrored=False, cardinal=True, layer=1.0,
            ))
        elif role == "trim_accent":
            if asset.approx_size[0] < 15.0:
                ta_u = round(_rand_float(tx_stream, 0.85, 1.25), 4)
                ta_scale = (ta_u, ta_u, ta_u)
            else:
                ta_scale = _fit_scale(asset, _clamp(bounds["wheelbase"] * 0.45, 45.0, 110.0), _clamp(h * 0.04, 3.0, 6.0), max_scale=1.8)
            placements.append(_PlacedSpec(
                role=role, zone="lower_side_body", fixture=asset,
                pos=(-hw, y_mid, z_min + h * 0.27), rot=(0.0, 0.0, 90.0),
                scale=ta_scale, mirrored=True, cardinal=True, layer=1.0,
            ))
        else:
            continue

        added_optional += 1

    return placements


def _fit_outlets(planned, bounds, stream, *, adaptive=False):
    """Plan native projected tips within the estimated apron and wheel envelopes."""
    from dataclasses import replace
    tip = next((p for p in planned if p.role == "exhaust"), None)
    if tip is None:
        return planned
    others = [p for p in planned if p is not tip]
    half = bounds["half_width"]
    bottom, rear = bounds["z_min"], bounds["y_min"]
    height = bounds["height"]
    aw, ad, ah = tip.fixture.approx_size
    scale = min(tip.scale[0], 10/max(aw,1), 7/max(ah,1), 18/max(ad,1))
    if scale < .35:
        return others
    width, depth, tall = aw*scale, ad*scale, ah*scale
    z = bottom + tall/2 + 1.8
    gap = width + 2.4
    x = half*.46
    layouts = {
        "center": [(0,z,False)],
        "center_pair": [(gap/2,z,True)],
        "dual": [(x,z,True)],
        "quad": [(x-gap/2,z,True), (x+gap/2,z,True)],
        "stacked": [(x,z,True), (x,z+tall+1.8,True)],
        "high": [(half*.38,bottom+height*.21,True)],
        "side": [(half,z,False)],
        "offset": [(-x,z,False)],
    }
    requested = list(layouts)[stream.integer(0,len(layouts)-1)]
    def overlaps(spec, axis, u, v):
        a, b = spec.pos[axis], spec.pos[2]
        if spec.mirrored:
            u, a = abs(u), abs(a)
        return (abs(u-a) < (width+spec.fixture.approx_size[0]*spec.scale[0])/2+1.5
                and abs(v-b) < (tall+spec.fixture.approx_size[2]*spec.scale[2])/2+1.5)
    choices = list(dict.fromkeys((requested,"dual","offset","center")))
    if adaptive:
        # When a wide bumper occupies the lower panel, try its upper edge,
        # then the side sill if wheel travel and overhang permit it.
        choices += [layout for layout in ("high", "side") if layout not in choices]
    for name in choices:
        placed = []
        for u,v,pair in layouts[name]:
            if name == "side":
                # Reserve 54 cm each side of the axle for tyre travel.
                y = bounds["rear_axle_y"] - 54 - width/2
                if y-width/2 < rear+15 or any(abs(spec.pos[0]) > half*.67 and
                        overlaps(spec,1,y,v) for spec in others):
                    break
                u = (-1 if stream.integer(0,1) else 1)*(half-1.5)
                rot = (0.,0.,90. if u < 0 else -90.)
                zone = "rear_fenders"
            else:
                y = rear + max(1.5, _rear_corner_setback_cm(bounds)*(u/(half*.65))**2)
                if (abs(u)+width/2 > half*.80 or y+depth > bounds["rear_axle_y"]-48
                        or v+tall/2 > bottom+height*.26 or any(
                            spec.pos[1] < rear+25 and overlaps(spec,0,q,v)
                            for spec in others for q in ((u,-u) if pair else (u,)))):
                    break
                rot = (0.,0.,-180.)
                zone = "rear_lower_bumper"
            placed.append(replace(tip, pos=(u,y,v), rot=rot, scale=(scale,)*3,
                                  zone=zone, mirrored=pair, layout=name))
        else:
            return others+placed
    return others


@lru_cache(maxsize=1)
def _fascia_measurements():
    return json.loads((Path(__file__).with_name("data") / "native-fascia-v1.json").read_text("utf8"))


def _panel_depth(bounds, front, x, z):
    """Bilinear setback and local yaw from the paired native shell grids."""
    from math import atan, degrees
    if bounds.get("anchor_basis") != "native_shell":
        return None
    data = _fascia_measurements()
    states = data["profiles"].get(bounds["body_uid"], [])
    if not states:
        return None
    step = bounds["half_width"] * data["half_width_step"]
    u, v = abs(x)/step, (z - bounds["z_min"])/data["height_step_cm"] - 1
    i, j = floor(u), floor(v)
    label = "front" if front else "rear"
    values = []
    for state in states:
        grid = state[label]
        if not (0 <= i < len(grid[0])-1 and 0 <= j < len(grid)-1):
            return None
        a, b = grid[j][i:i+2]
        c, d = grid[j+1][i:i+2]
        if None in (a,b,c,d) or max(a,b,c,d) - min(a,b,c,d) > 8:
            return None
        left = a + (c-a)*(v-j)
        right = b + (d-b)*(v-j)
        values.append((left+(right-left)*(u-i), (right-left)/step))
    start, end = (row["shell_bounds_cm"] for row in (states[0], states[-1]))
    t = 0. if len(states) == 1 else (bounds["y_max"]-start["y_max"])/(end["y_max"]-start["y_max"])
    if not 0 <= t <= 1 or any(abs(bounds[k]-(start[k]+t*(end[k]-start[k]))) > .01 for k in start):
        return None
    depth, slope = (a+t*(b-a) for a,b in zip(values[0], values[-1]))
    yaw = _clamp(degrees(atan(slope)), -22., 22.) if abs(x) > 1 else 0.
    return depth, yaw if x >= 0 else -yaw


def _attach_to_panel(spec, bounds):
    from dataclasses import replace
    front = spec.zone.startswith("front")
    x, _, z = spec.pos
    hit = _panel_depth(bounds, front, x, z)
    if hit is None:
        return spec
    depth, yaw = hit
    y = bounds["y_max"]-depth if front else bounds["y_min"]+depth
    return replace(spec, pos=(x, y, z), rot=(0., 0., -yaw if front else -180.+yaw),
                   cardinal=not yaw, attachment="sampled_shell")


def _panel_overlap(first, second, margin=2.):
    """Include both projected faces of mirrored fixtures and rotated silhouettes."""
    from math import cos, sin, radians
    if first.zone.startswith("front") != second.zone.startswith("front"):
        return False
    def extent(spec):
        w, _, h = (abs(a*b)/2 for a,b in zip(spec.fixture.approx_size, spec.scale))
        c, s = abs(cos(radians(spec.angle2d))), abs(sin(radians(spec.angle2d)))
        return w*c+h*s, h*c+w*s
    w, h = extent(first)
    a, b = extent(second)
    x1, x2 = first.pos[0], second.pos[0]
    if first.mirrored or second.mirrored:
        x1, x2 = abs(x1), abs(x2)
    return abs(x1-x2) < w+a+margin and abs(first.pos[2]-second.pos[2]) < h+b+margin


def _fit_panel_accessories(planned, bounds, stream):
    """Reserve primary lamps, grille and outlets, then pack movable accessories."""
    from dataclasses import replace
    movable = ("fog_light", "license_plate", "tow_hook")
    fixed = [p for p in planned if p.role not in movable]
    half, bottom, h = bounds["half_width"], bounds["z_min"], bounds["height"]
    grille = next((s for s in fixed if s.role == "grille"), None)
    bumper = next((s for s in fixed if s.role == "bumper" and s.zone.startswith("front")), None)
    def half_height(s):
        return abs(s.fixture.approx_size[2] * s.scale[2]) / 2
    if grille and bumper and _panel_overlap(grille, bumper):
        # On a narrow nose the grille and bumper can occupy the same strip.
        # Keep the grille below the hood and preserve the headlights.
        z = bumper.pos[2] + half_height(bumper) + half_height(grille) + 2.1
        lifted = replace(grille, pos=(*grille.pos[:2], z))
        if (z + half_height(grille) < bounds["hood_z"]-2 and z < bottom+.33*h
                and not any(_panel_overlap(lifted, p) for p in fixed if p.role == "headlight")):
            fixed[fixed.index(grille)] = lifted
    fitted = _fit_outlets(fixed, bounds, stream, adaptive=True)
    blockers = [p for p in fitted if p.role in {
        "grille", "bumper", "headlight", "taillight", "exhaust", "front_lip", "rear_diffuser", "vent"
    } and p.layout != "side"]
    def alternatives(spec):
        x, _, z = spec.pos
        plate = spec.role == "license_plate"
        front = spec.zone.startswith("front")
        low, high = ((.09, .29) if front else (.13, .39)) if plate else (.08, .26)
        xs = [x]
        if plate and x:
            xs.append(0.)
        elif not plate:
            xs.extend((-1 if x < 0 else 1) * half * r for r in (.60, .48, .70, .37))
        for ratio in (1., .88, .78) if plate else (1., .85, .72, .60):
            sx, sy, sz = spec.scale
            if min(sx, sz)*ratio < .35 or (plate and sx*ratio < .72):
                continue
            width = spec.fixture.approx_size[0]*sx*ratio
            height = spec.fixture.approx_size[2]*sz*ratio
            if width < 4 or height < 4:
                continue
            # The nearest free interval starts above or below another face.
            # Evaluate those edges explicitly so narrow gaps aren't missed.
            offsets = {0.}
            for obstacle in blockers:
                if obstacle.zone.startswith("front") == front:
                    gap = height/2 + half_height(obstacle) + (3.1 if plate else 2.1)
                    offsets.update(obstacle.pos[2]-z+sign*gap for sign in (-1, 1))
            for dz in sorted(offsets, key=lambda d: (abs(d), d)):
                if not max(low*h, height/2+3) <= z+dz-bottom <= high*h:
                    continue
                for u in xs:
                    if abs(u)+width/2 > .84*half or (spec.mirrored and abs(u) < width/2+2):
                        continue
                    depth = (_front_corner_setback_cm if front else _rear_corner_setback_cm)(bounds)
                    inset = depth*(u/(.65*half))**2
                    y = bounds["y_max"]-inset if front else bounds["y_min"]+inset
                    yield replace(spec, pos=(u,y,z+dz), scale=(sx*ratio, sy, sz*ratio))
    for role in movable:
        for spec in (s for s in planned if s.role == role):
            for item in alternatives(spec):
                if any(_panel_overlap(item, b, 3. if role == "license_plate" else 2.) for b in blockers):
                    continue
                fitted.append(item)
                blockers.append(item)
                break
    return [_attach_to_panel(item, bounds) if item.role in {
                "headlight", "taillight", "fog_light", "license_plate", "tow_hook", "grille"
            } else item for item in fitted]


def _clear_plates(planned):
    """Reject occluded plates using scaled face rectangles in native centimetres."""
    def overlaps(a, b):
        if a.zone.startswith("front") != b.zone.startswith("front"):
            return False
        dx = abs(abs(a.pos[0]) - abs(b.pos[0])) if b.mirrored else abs(a.pos[0] - b.pos[0])
        for i, gap in ((0, dx), (2, abs(a.pos[2] - b.pos[2]))):
            if gap > 3 + sum(abs(s.scale[i]) * s.fixture.approx_size[i] / 2 for s in (a, b)):
                return False
        return True

    obstacles = [s for s in planned if s.role in
                 ("bumper", "grille", "grill", "headlight", "taillight", "exhaust", "vent")]
    return [s for s in planned if s.role != "license_plate"
            or not any(overlaps(s, b) for b in obstacles)]


def fit_fascias(planned, bounds, stream):
    """Use a shared lamp aspect and the tangent of a shallow curved fascia."""
    from dataclasses import replace
    from math import atan, degrees
    half = bounds["half_width"]
    aspect = stream.integer(78, 111) / 100
    aspect *= {"slim": .72, "round": 1.15, "angular": .84,
               "soft-square": 1.08}.get(bounds.get("lighting_language"), 1.)
    fitted = []
    for spec in planned:
        if spec.role not in ("headlight", "taillight"):
            fitted.append(spec)
            continue
        front = spec.role == "headlight"
        inset = (_front_corner_setback_cm if front else _rear_corner_setback_cm)(bounds)
        x, _, z = spec.pos
        # Calibrate the arc at the existing corner anchor, then follow local slope.
        curvature = inset / (.65 * half)**2
        depth = min(1.45*inset, curvature*x*x)
        y = bounds["y_max"]-depth if front else bounds["y_min"]+depth
        yaw = _clamp(degrees(atan(2*curvature*x)), -16, 16)
        sx, sy, sz = spec.scale
        width = max(1, spec.fixture.approx_size[0]*sx)
        sx *= min(1., 2*max(1.,half-abs(x)-1)/width)
        fitted.append(replace(spec, pos=(x,y,z), scale=(sx,sy,sz*aspect),
                              rot=(0.,0., -yaw if front else -180.+yaw), cardinal=False))
    return fitted


def apply_v2_morphs(
    ctx: GenerationContext,
    *,
    profile: MorphProfile | None = None,
    profiles: dict[str, MorphProfile] | None = None,
    max_bones: int = 2,
    max_movement_cm: float = 12.0,
) -> dict[str, Any]:
    """Safely apply conservative body morphs compatible with V2 exterior fixtures.

    Respects ``ctx.metadata.get("generation_options", {}).get("morphs_enabled", True)``.
    Always falls back cleanly without error if no verified morph profile matches.
    """
    opts = ctx.metadata.get("generation_options") or {}
    if not bool(opts.get("morphs_enabled", True)):
        return {"applied": False, "reason": "morphs_disabled"}
    if opts.get("body_shape_revision") == "none":
        return {"applied": False, "reason": "body_shape_revision_disabled"}

    body_uid = getattr(ctx.structure, "body_variant_uid", "")
    if opts.get("body_shape_revision") in ("native-shape-v4","native-shape-v5","native-shape-v6", "native-shape-v7"):
        from .generation_profiles import _load_native_shape_profiles
        profiles = {**(profiles or {}), **_load_native_shape_profiles(extension=True)}
    chosen: MorphProfile | None = None
    if profiles and body_uid in profiles:
        chosen = profiles[body_uid]
    elif profile is not None and profile.body_uid == body_uid:
        chosen = profile
    if opts.get("assembly") == "touring-2" and body_uid == "ABB8573549A0B4BACE7C92A8BA43E83C":
        from pathlib import Path
        from .generation_profiles import _load_morph_profile
        chosen = _load_morph_profile(Path(__file__).with_name("data") / "touring-morph.json")
    if chosen is None:
        return {"applied": False, "reason": "no_verified_body_profile"}
    if (profiles and body_uid in profiles) or (opts.get("body_shape_revision") in ("native-shape-v3", "native-shape-v4","native-shape-v5","native-shape-v6", "native-shape-v7")
            and body_uid == "ABB8573549A0B4BACE7C92A8BA43E83C"):
        revision = opts.get("body_shape_revision")
        from .body_shape import SUPPORTED_BODY_SHAPE_REVISIONS, apply_native_shape
        if revision not in SUPPORTED_BODY_SHAPE_REVISIONS:
            return {"applied": False, "reason": "body_shape_revision_required"}
        intent = (ctx.metadata.get("inspired_intent")
                  if opts.get("input_mode") in ("inspired-v3","inspired-v5") or (opts.get("input_mode") == "inspired-v4" and revision in ("native-shape-v3", "native-shape-v4","native-shape-v5","native-shape-v6", "native-shape-v7")) else None)
        return apply_native_shape(
            ctx.design, chosen, root=ctx.root, attempt=ctx.attempt,
            edge=ctx.edge,
            automation_build=str(ctx.metadata.get("automation_build", "")),
            intent=intent, revision=revision,
        )
    if opts.get("assembly") == "touring-2":
        max_movement_cm = 20.0

    try:
        return apply_experimental_morphs(
            ctx.design,
            chosen,
            root=ctx.root,
            attempt=ctx.attempt,
            edge=ctx.edge,
            max_bones=max_bones,
            max_movement_cm=max_movement_cm,
            distinct_tail=opts.get("assembly") == "touring-2",
        )
    except MorphError as exc:
        return {"applied": False, "reason": str(exc)}


def apply_exterior_v2(
    ctx: GenerationContext,
    *,
    catalog: ExteriorCatalog | None = None,
) -> dict[str, Any]:
    """Generate coherent Playable V2 styling, procedural paint, rims, and exterior fixtures.

    Writes ``ctx.metadata["body_bounds"]`` and ``ctx.metadata["style"]`` for
    downstream subsystems (e.g. ``@interior``).
    Uses independent RNG streams:
    - ``Stream(root, "v2-style-family", attempt)`` (in styling.py)
    - ``Stream(root, "v2-paint-palette", attempt)`` (in paint.py)
    - ``Stream(root, "v2-exterior-fixtures", attempt)``
    - ``Stream(root, "v2-exterior-transforms", attempt)``
    """
    if ctx.design.get("Version") != _SCHEMA_VERSION:
        return {"status": "unsupported_format"}

    trim = ctx.design.table("Trim")
    trim_uid = _decode_str(trim.get("UID"), "")
    if len(trim_uid) != 32:
        return {"status": "invalid_trim_uid"}

    opts = ctx.metadata.get("generation_options") or {}
    style_family = str(opts.get("style_family", "auto") or "auto")
    accessory_density = str(opts.get("accessory_density", "normal") or "normal")
    requested_cosmetics_revision = str(opts.get("exterior_cosmetics_revision", "legacy") or "legacy").strip().lower()
    cosmetics_revision = requested_cosmetics_revision if requested_cosmetics_revision in ("body-relative-v1","body-relative-v2","body-relative-v3", "body-relative-v4", "body-relative-v5") else "legacy"

    morph_meta = ctx.metadata.get("morphs") if isinstance(ctx.metadata.get("morphs"), dict) else {}
    morph_deltas = morph_meta.get("anchor_deltas_cm", morph_meta.get("deltas")) if isinstance(morph_meta, dict) else None
    shell_bounds = (morph_meta.get("anchor_shell_bounds_cm")
                    if opts.get("body_shape_revision") == "native-shape-v7" else None)
    bounds = compute_body_bounds(trim, morph_deltas=morph_deltas, shell_bounds_cm=shell_bounds)
    ctx.metadata["body_bounds"] = bounds
    brand = ctx.metadata.get("brand_identity")
    visual_dna = brand.get("visual_dna", {}) if isinstance(brand, dict) else {}
    brand_palette_family = (
        visual_dna.get("palette_family")
        if opts.get("brand_dna_revision") in {"brand-dna-v2", "brand-dna-v3"}
        else None
    )

    style = select_style(
        ctx.root,
        attempt=ctx.attempt,
        year=bounds["year"],
        body_class=bounds["body_class"],
        style_family=style_family,
        accessory_density=accessory_density,
        preferred_family=visual_dna.get("preferred_style_family"),
        preference_multiplier=visual_dna.get("style_family_multiplier", 1.0),
        preferred_palette_family=brand_palette_family,
    )

    paint_report = apply_procedural_paint(
        trim, style, root=ctx.root, attempt=ctx.attempt,
        brand_palette_family=brand_palette_family,
    )

    style_meta = {
        **style.to_metadata(),
        "primary_hsv": paint_report["primary_hsv"],
        "secondary_hsv": paint_report["secondary_hsv"],
        "accent_hsv": paint_report["accent_hsv"],
        "paint_uids": paint_report["paint_uids"],
        **({"brand_palette_family": brand_palette_family}
           if brand_palette_family is not None else {}),
        **({"exterior_cosmetics_revision": cosmetics_revision}
           if cosmetics_revision != "legacy" else {}),
    }
    ctx.metadata["style"] = style_meta

    ext_catalog = catalog if catalog is not None else load_exterior_catalog()
    fx_stream = Stream(ctx.root, "v2-exterior-fixtures", ctx.attempt)
    tx_stream = Stream(ctx.root, "v2-exterior-transforms", ctx.attempt)

    # Select style-coherent real vanilla wheel rim
    rim_guid: str | None = None
    rims = ext_catalog.query_rims(preferred_tags=style.rules.wheel_style_tags)
    if rims:
        top_r = len(rims) if style.cursed else min(len(rims), max(8, len(rims) // 2))
        chosen_rim = rims[fx_stream.integer(0, top_r - 1)]
        rim_guid = chosen_rim.guid
        trim.set("RimChoice", rim_guid.encode("ascii"))

    refined = (ctx.metadata.get("generation_options") or {}).get("assembly") == "touring-2"
    if refined:
        bounds = dict(bounds, assembly="touring-2")
    if cosmetics_revision in ("body-relative-v2", "body-relative-v3", "body-relative-v4", "body-relative-v5"):
        bounds = dict(bounds, grille_language=visual_dna.get("grille_language"),
                      lighting_language=visual_dna.get("lighting_language"))
    planned = _plan_exterior_placements(
        bounds, style, ext_catalog, fx_stream, tx_stream,
        cosmetics_revision=cosmetics_revision,
    )
    if refined:
        planned = fit_fascias(planned, bounds, Stream(ctx.root, "touring-fascia", ctx.attempt))

    if cosmetics_revision == "body-relative-v5":
        planned = _fit_panel_accessories(planned, bounds, Stream(ctx.root, "outlet-layout/v2", ctx.attempt))
    elif cosmetics_revision in ("body-relative-v2", "body-relative-v3", "body-relative-v4"):
        planned = _fit_outlets(planned, bounds, Stream(ctx.root, "outlet-layout/v2", ctx.attempt))

    if cosmetics_revision in ("body-relative-v3", "body-relative-v4"):
        planned = _clear_plates(planned)
    if cosmetics_revision in ("body-relative-v4", "body-relative-v5") and morph_deltas:
        # A roof control is not a rigid roof translation. On 8EB671 a
        # 15.6 cm control moved the panel less than 1 cm. Avoid hanging
        # 3D accessories from an uncalibrated roof estimate.
        if any("roof" in name and abs(delta[2]) > 2 for name, delta in morph_deltas.items()):
            planned = [item for item in planned if item.zone != "roof"]

    # Append cleanly onto any existing fixtures without clobbering unrelated records
    existing_table = trim.get("Fixtures")
    rows: list[Table] = []
    existing_ids: set[bytes] = set()
    if isinstance(existing_table, Table):
        for _, row in existing_table.entries:
            if isinstance(row, Table):
                rows.append(row)
                inst = row.get(16)
                if isinstance(inst, bytes):
                    existing_ids.add(inst)

    trim_uuid = UUID(trim_uid)
    placement_records: list[dict[str, Any]] = []
    for slot_idx, spec in enumerate(planned, 1):
        instance_str = uuid5(trim_uuid, f"v2-exterior/{ctx.root.hex()}/{ctx.attempt}/{slot_idx}").hex.upper()
        instance_bytes = instance_str.encode("ascii")
        while instance_bytes in existing_ids:
            slot_idx += 1000
            instance_str = uuid5(trim_uuid, f"v2-exterior/{ctx.root.hex()}/{ctx.attempt}/{slot_idx}").hex.upper()
            instance_bytes = instance_str.encode("ascii")
        existing_ids.add(instance_bytes)

        row = make_fixture_row(
            asset_uid=spec.fixture.guid,
            pos=spec.pos,
            rot=spec.rot,
            scale=spec.scale,
            mirrored=spec.mirrored,
            category=spec.fixture.category,
            instance_uid=instance_str,
            layer=spec.layer,
            angle2d=spec.angle2d,
            cardinal=spec.cardinal,
            cardinal_up=True,
            is_3d=False,
        )
        rows.append(row)
        placement_records.append({
            "row": len(rows),
            "role": spec.role,
            "zone": spec.zone,
            "asset_uid": spec.fixture.guid,
            "category": spec.fixture.category,
            "position": [round(v, 4) for v in spec.pos],
            "rotation": [round(v, 4) for v in spec.rot],
            "scale": [round(v, 4) for v in spec.scale],
            "mirrored": spec.mirrored,
            **({"attachment": spec.attachment} if spec.attachment else {}),
            **({"layout": spec.layout, "clearance": "estimated_fixture_bounds"} if spec.layout else {}),
        })

    trim.set("Fixtures", Table([(float(i), row) for i, row in enumerate(rows, 1)], len(rows)))

    return {
        "status": "applied",
        "method": "playable_v2_exterior",
        "catalog_fingerprint": ext_catalog.fingerprint,
        "style": {k: v for k, v in style_meta.items() if k != "paint_uids"},
        "paint": {
            "strategy": paint_report["strategy"],
            "finish": paint_report["finish"],
            "trim_finish": paint_report["trim_finish"],
            "primary_hsv": paint_report["primary_hsv"],
            "secondary_hsv": paint_report["secondary_hsv"],
            "accent_hsv": paint_report["accent_hsv"],
            "window_transparency": paint_report["window_transparency"],
            "window_tint": paint_report["window_tint"],
            "slot_roles": paint_report["slot_roles"],
            **({"brand_palette": paint_report["brand_palette"]}
               if "brand_palette" in paint_report else {}),
        },
        "rim_guid": rim_guid,
        "morphed_body": bounds["morphed"],
        **({"anchor_basis": bounds["anchor_basis"]} if "anchor_basis" in bounds else {}),
        "body_class": bounds["body_class"],
        **({"exterior_cosmetics_revision": cosmetics_revision}
           if cosmetics_revision != "legacy" else {}),
        "fixture_count": len(placement_records),
        "roles_placed": sorted({item["role"] for item in placement_records}),
        "placements": placement_records,
    }


# Small original 3x5 stroke-cell alphabet. It is deliberately bundled in code,
# avoiding machine-local font discovery and external font licensing variance.
_BADGE_GLYPHS = {
    "A": ("010", "101", "111", "101", "101"), "B": ("110", "101", "110", "101", "110"),
    "C": ("011", "100", "100", "100", "011"), "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"), "F": ("111", "100", "110", "100", "100"),
    "G": ("011", "100", "101", "101", "011"), "H": ("101", "101", "111", "101", "101"),
    "I": ("111", "010", "010", "010", "111"), "J": ("001", "001", "001", "101", "010"),
    "K": ("101", "101", "110", "101", "101"), "L": ("100", "100", "100", "100", "111"),
    "M": ("101", "111", "111", "101", "101"), "N": ("101", "111", "111", "111", "101"),
    "O": ("010", "101", "101", "101", "010"), "P": ("110", "101", "110", "100", "100"),
    "Q": ("010", "101", "101", "011", "001"), "R": ("110", "101", "110", "101", "101"),
    "S": ("011", "100", "010", "001", "110"), "T": ("111", "010", "010", "010", "010"),
    "U": ("101", "101", "101", "101", "111"), "V": ("101", "101", "101", "101", "010"),
    "W": ("101", "101", "111", "111", "101"), "X": ("101", "101", "010", "101", "101"),
    "Y": ("101", "101", "010", "010", "010"), "Z": ("111", "001", "010", "100", "111"),
    "0": ("111", "101", "101", "101", "111"), "1": ("010", "110", "010", "010", "111"),
    "2": ("110", "001", "010", "100", "111"), "3": ("110", "001", "010", "001", "110"),
    "4": ("101", "101", "111", "001", "001"), "5": ("111", "100", "110", "001", "110"),
    "6": ("011", "100", "110", "101", "010"), "7": ("111", "001", "010", "010", "010"),
    "8": ("010", "101", "010", "101", "010"), "9": ("010", "101", "011", "001", "110"),
    "&": ("010", "101", "010", "101", "011"), "-": ("000", "000", "111", "000", "000"),
    ".": ("000", "000", "000", "000", "010"), "+": ("000", "010", "111", "010", "000"),
    "?": ("110", "001", "010", "000", "010"), " ": ("000", "000", "000", "000", "000"),
}


class _BrandSurfaceIndex:
    """Bounded X/Z ray index over the exported body0 shell, with Y as ray axis."""

    def __init__(self, triangles, *, cell_cm: float = 16.0):
        self.cell = cell_cm
        self.bins: dict[tuple[int, int], list[tuple]] = {}
        self.large: list[tuple] = []
        self.bounds = [[float("inf"), float("-inf")] for _ in range(3)]
        for material, group in triangles:
            paint = material if "carpaint" in material.casefold() else False
            for a, b, c in group:
                item = (a, b, c)
                for point in item:
                    for axis in range(3):
                        self.bounds[axis][0] = min(self.bounds[axis][0], point[axis])
                        self.bounds[axis][1] = max(self.bounds[axis][1], point[axis])
                det = (b[0] - a[0]) * (c[2] - a[2]) - (c[0] - a[0]) * (b[2] - a[2])
                if abs(det) < 1e-5:
                    continue
                item = (*item, det, paint)
                gx0, gx1 = floor(min(a[0], b[0], c[0]) / cell_cm), floor(max(a[0], b[0], c[0]) / cell_cm)
                gz0, gz1 = floor(min(a[2], b[2], c[2]) / cell_cm), floor(max(a[2], b[2], c[2]) / cell_cm)
                cells = (gx1 - gx0 + 1) * (gz1 - gz0 + 1)
                if cells > 180:
                    self.large.append(item)
                    continue
                for gx in range(gx0, gx1 + 1):
                    for gz in range(gz0, gz1 + 1):
                        self.bins.setdefault((gx, gz), []).append(item)
        if any(lo == float("inf") for lo, _hi in self.bounds):
            raise ValueError("body0 has no usable triangles")

    def add_obstacles(self, groups):
        # Keep panel search coordinates relative to the painted shell. Mirrors
        # and other protrusions only occlude rays, never widen the search box.
        extra = _BrandSurfaceIndex((("obstruction", faces) for _,faces in groups), cell_cm=self.cell)
        for key, faces in extra.bins.items():
            self.bins.setdefault(key, []).extend(faces)
        self.large.extend(extra.large)

    def hit(self, x: float, z: float, side: int, *, min_alignment: float = 0.42):
        candidates = self.bins.get((floor(x / self.cell), floor(z / self.cell)), ())
        best = None
        for a, b, c, det, paint in (*candidates, *self.large):
            u = ((x - a[0]) * (c[2] - a[2]) - (z - a[2]) * (c[0] - a[0])) / det
            v = ((z - a[2]) * (b[0] - a[0]) - (x - a[0]) * (b[2] - a[2])) / det
            if min(u, v, 1.0 - u - v) < -1e-7:
                continue
            y = a[1] + u * (b[1] - a[1]) + v * (c[1] - a[1])
            ab = tuple(b[i] - a[i] for i in range(3))
            ac = tuple(c[i] - a[i] for i in range(3))
            normal = (ab[1] * ac[2] - ab[2] * ac[1],
                      ab[2] * ac[0] - ab[0] * ac[2],
                      ab[0] * ac[1] - ab[1] * ac[0])
            length = sqrt(sum(value * value for value in normal))
            if length < 1e-9:
                continue
            normal = tuple(value / length for value in normal)
            alignment = normal[1] * side
            if best is None or side * y > side * best[0]:
                best = (y, x, z, normal, alignment, paint)
        # Do not see through an obstructing grille, glass, or a backface.
        return best if best and best[5] and best[4] >= min_alignment else None


def _logo_grid(mark_spec: dict[str, Any], *, separate_initials=False) -> set[tuple[int, int]]:
    """Build a compact original monogram/frame from stable mark tokens."""
    family = str(mark_spec.get("family", "abstract"))
    pixels: set[tuple[int, int]] = set()

    def line(a, b):
        steps = max(abs(b[0] - a[0]), abs(b[1] - a[1]), 1)
        for i in range(steps + 1):
            x = round(a[0] + (b[0] - a[0]) * i / steps)
            y = round(a[1] + (b[1] - a[1]) * i / steps)
            pixels.add((x, y))

    if family == "roundel":
        for y in range(13):
            for x in range(13):
                radius = sqrt((x - 6) ** 2 + (y - 6) ** 2)
                if 4.8 <= radius <= 5.8:
                    pixels.add((x, y))
    elif family in {"shield", "diamond"}:
        points = ([(2, 1), (10, 1), (11, 7), (6, 12), (1, 7), (2, 1)]
                  if family == "shield" else [(6, 0), (12, 6), (6, 12), (0, 6), (6, 0)])
        for a, b in zip(points, points[1:]):
            line(a, b)
    elif family == "bars":
        for y in (3, 6, 9):
            line((2, y), (10, y))
    elif family == "wings":
        line((6, 3), (6, 9))
        for end_y, half_span in ((4, 5), (6, 6), (8, 4)):
            line((6, end_y), (6 - half_span, end_y - 1))
            line((6, end_y), (6 + half_span, end_y - 1))
    else:
        for start, end in (((1, 3), (5, 7)), ((7, 5), (11, 9)), ((3, 10), (8, 5))):
            line(start, end)

    initials = unicodedata.normalize("NFKD", str(mark_spec.get("initials", "A")))
    initials = "".join(char for char in initials if not unicodedata.combining(char)).upper()
    initials = "".join(char for char in initials if char in _BADGE_GLYPHS)[:2]
    if separate_initials:
        if not initials:
            return pixels
        # Preserve negative space around the monogram. For a winged badge
        # carry the strokes out past the letters instead of overprinting them.
        gap = 4 if len(initials) > 1 else 2
        pixels = {(x, y) for x, y in pixels if abs(x-6) > gap or abs(y-6) > 3}
        if family in {"wings", "bars"}:
            pixels.clear()
            for sign in (-1, 1):
                for level in range(3):
                    y = 4 + 2*level
                    tip = gap + 6 - level
                    line((6+sign*(gap+1), y), (6+sign*tip, y))
                    if family == "wings":
                        line((6+sign*tip, y), (6+sign*(tip+1), y-1))
    else:
        initials = initials or "A"
    starts = (3, 7) if len(initials) > 1 else (5,)
    for char, x0 in zip(initials, starts):
        for row, bits in enumerate(_BADGE_GLYPHS[char]):
            for col, bit in enumerate(bits):
                if bit == "1":
                    pixels.add((x0 + col, 4 + row))
    return pixels


# The same camera-facing basis is used on both ends and both flanks.
# Side projection uses a proper quarter turn so winding is preserved.
def _badge_plan(identity, *, refined=False, manufacturer_sides=False):
    spec = identity["mark_spec"]
    typography = identity.get("typography_tokens", {})
    word = identity.get("wordmark_tokens", {})
    width = {"condensed": .76, "extended": 1.25}.get(typography.get("width"), 1.)
    fill = {"book": .70, "medium": .81, "bold": .91, "black": .99}.get(typography.get("weight"), .85)
    pitch = 4 + typography.get("tracking_permille", 0) / 250 + {"tight": -.3, "open": .45}.get(word.get("spacing"), 0)
    italic = .16 if typography.get("typeface_character") in ("humanist_sans", "industrial_grotesk") else 0
    if refined:
        # Fine cells disappear in Small Grid reflections. Keep the type weight
        # range, with nearly continuous strokes even for the lightest face.
        fill = .90 + .09 * (fill - .70) / .29
    logo = _logo_grid(spec, separate_initials=manufacturer_sides)
    aspect = spec.get("aspect_permille", 1000) / 1000
    if manufacturer_sides and spec.get("family") in ("wings", "bars"):
        aspect *= .7
    for role, side, dx, levels, key in (
        ("front_emblem", 1, 0, (.43, .49, .38, .54, .34), None),
        ("rear_emblem", -1, 0, (.53, .48, .43, .38), None),
        ("rear_wordmark", -1, 0, (.42, .37, .48, .32, .55), "display_name"),
        ("rear_model", -1, -.21, (.43, .38, .48, .34, .52), "model_name"),
        ("rear_trim", -1, .21, (.43, .38, .48, .34, .52), "trim_name"),
        ("side_left", 1, -.26, (.46, .42, .50), "trim_name"),
        ("side_right", -1, -.26, (.46, .42, .50), "trim_name"),
    ):
        if manufacturer_sides and role.startswith("side_"):
            key = "display_name"
        text = identity.get(key, "") if key else ""
        if not key:
            size = (.62 if side > 0 else .51) if refined else (.48 if side > 0 else .38)
            cells = [(u - 6, 6 - v, .72 + spec.get("stroke_permille", 70) / 440, 1.)
                     for u, v in sorted(logo)]
            yield role, side, dx, levels, text, cells, size * aspect, size
            continue
        letters = unicodedata.normalize("NFKD", text).upper()
        cells = []
        cursor = 0.
        for ch in letters:
            if unicodedata.combining(ch):
                accents = {"́": ((1,3),(2,4)), "̀": ((1,3),(0,4)), "̂": ((0,3),(1,4),(2,3)),
                           "̃": ((0,3),(1,4),(2,3),(3,4)), "̈": ((0,3),(2,3)), "̧": ((1,-3),(0,-4))}
                if not cursor or ch not in accents:
                    cells = []
                    break
                cells.extend((cursor-pitch+col, y, fill*.8, 1.) for col,y in accents[ch])
                continue
            if ch not in _BADGE_GLYPHS or len(letters) > 40:
                cells = []
                break
            scale = .81 if cursor and typography.get("case") in ("small_caps", "title_case") else 1.
            for row, bits in enumerate(_BADGE_GLYPHS[ch]):
                y = (4-row)*scale - 2
                for col, bit in enumerate(bits):
                    if bit == "1":
                        cells.append((cursor + col + y*italic, y, fill, scale))
            cursor += pitch
        size = min(.31 if key == "display_name" else .36, 24/max(1, cursor*width))
        if refined:
            size = min(.54 if role.startswith("side_") else .59, 24/max(1,cursor*width))
        if size < .125:
            cells = []
        yield role, side, dx, levels, text, cells, size*width, size


def _fit_mark(index, entry, occupied):
    role, side, dx, levels, text, cells, sx, sz = entry
    if not cells:
        return None
    lateral = role.startswith("side_")
    (left, right), (back, front), (low, high) = index.bounds
    xmin = min(u-f/2 for u,v,f,k in cells)
    xmax = max(u+f/2 for u,v,f,k in cells)
    umid = (xmax+xmin)/2
    zmin = min(v-f*k/2 for u,v,f,k in cells)
    zmax = max(v+f*k/2 for u,v,f,k in cells)
    vmid = (zmin+zmax)/2
    for shrink in (1., .76):
        w, h = (xmax-xmin)*sx*shrink, (zmax-zmin)*sz*shrink
        for fraction in levels:
            for offset in ([dx, dx*.78] if dx else [dx]):
                x = (left+right)/2 + offset*(right-left)
                z = low + fraction*(high-low)
                if any(side == sign and abs(x-a) < (w+c)/2+1 and abs(z-b) < (h+d)/2+1
                       for sign,a,b,c,d in occupied):
                    continue
                center = index.hit(x,z,side,min_alignment=.62)
                if not center or (center[0]-(back+front)/2)*side < (front-back)*.37:
                    continue
                normal = center[3]
                cache = {}
                def sample(u,v):
                    key = (round(x-side*u,5), round(z+v,5))
                    if key not in cache:
                        hit = index.hit(*key,side,min_alignment=.55)
                        if not hit or sum(a*b for a,b in zip(normal,hit[3])) < .93:
                            return None
                        # Bound the distance to the tangent plane across the whole badge.
                        if abs(normal[0]*(key[0]-x)+normal[1]*(hit[0]-center[0])+normal[2]*v) > .48:
                            return None
                        cache[key] = (key[0],hit[0],key[1])
                    return cache[key]
                if not all(sample(i*w/4,j*h/2) for i in range(-2,3) for j in (-1,0,1)):
                    continue
                points = []
                error = 0.
                for u,v,fill,scale in cells:
                    a,b = (u-umid)*sx*shrink,(v-vmid)*sz*shrink
                    du,dv = fill*sx*shrink/2,fill*scale*sz*shrink/2
                    corners = [sample(a+i*du,b+j*dv) for i,j in ((-1,-1),(1,-1),(1,1),(-1,1))]
                    mid = sample(a,b)
                    if not mid or not all(corners):
                        break
                    error = max(error, *(abs((corners[i][1]+corners[i+2][1])/2-mid[1]) for i in (0,1)))
                    if error > .045 or any(abs(corners[i][1]-corners[i-1][1]) > 3*(dv if i%2==0 else du)+.04 for i in range(4)):
                        break
                    for i in (0,1,2,0,2,3):
                        px,py,pz = corners[i]
                        py += side*.12
                        points.append((py,-px,pz) if lateral else (px,py,pz))
                else:
                    occupied.append((side,x,z,w,h))
                    return points, {"role":role, "text":text, "width_cm":round(w,3), "height_cm":round(h,3),
                                    "center_cm":[center[0],-x,z] if lateral else [x,center[0],z],
                                    "max_chord_error_mm":round(error*10,4), "ray_offset_mm":1.2,
                                    "samples":len(cache), "triangle_count":len(points)//3}
    return None


def _brand_material_color(identity: dict[str, Any]) -> tuple[float, float, float]:
    palette = str((identity.get("visual_dna") or {}).get("palette_family", "cool-metal"))
    return {
        "earthy": (0.72, 0.40, 0.22),
        "bright": (0.84, 0.69, 0.30),
        "high-contrast": (0.82, 0.84, 0.87),
        "two-tone": (0.76, 0.78, 0.80),
        "restrained": (0.73, 0.76, 0.78),
        "cool-metal": (0.78, 0.81, 0.84),
    }.get(palette, (0.78, 0.81, 0.84))


def _body_binding(root, main):
    from .cabin_audit import frame_from_jbeam
    unit = root.find("./{*}asset/{*}unit")
    if (unit is None or not abs(float(unit.get("meter", "nan")) - .01) < 1e-8
            or root.findtext("./{*}asset/{*}up_axis") != "Z_UP"):
        raise ValueError("unsupported_collada_units_or_axis")
    active = root.find("./{*}scene/{*}instance_visual_scene")
    if active is None:
        raise ValueError("missing_scene")
    scenes = [scene for scene in root.findall("./{*}library_visual_scenes/{*}visual_scene")
              if active.get("url") == "#" + scene.get("id","")]
    if len(scenes) != 1:
        raise ValueError("ambiguous_active_scene")
    node, = [n for n in scenes[0].findall(".//{*}node") if n.get("id","").endswith("_body0")]
    name = node.get("id")
    frame = frame_from_jbeam(main, "body0")
    if (not re.search(r'\[\s*"' + re.escape(name) + r'"\s*,\s*\[\s*"CarBody"', main)
            or abs(abs(frame.rot[2])-180) > .01 or frame.scale != (1,1,1)):
        raise ValueError("unverified_body_flexbody_or_heading")
    instance, = node.findall("./{*}instance_geometry")
    geometry, = [g for g in root.findall("./{*}library_geometries/{*}geometry")
                 if "#"+g.get("id","") == instance.get("url") == "#"+name+"-lib"]
    return name, geometry.find("./{*}mesh"), instance.find("./{*}bind_material/{*}technique_common")


def _append_brand_geometry(root, main, material_name, vertices, color):
    # Extend the existing flexbody's indexed streams, including both UV sets.
    name, mesh, bindings = _body_binding(root, main)
    namespace = root.tag[1:].split("}", 1)[0]
    ET.register_namespace("", namespace)
    def sub(parent, tag, **attrs):
        return ET.SubElement(parent, f"{{{namespace}}}{tag}", attrs)
    normals = []
    for i in range(0,len(vertices),3):
        a,b,c = vertices[i:i+3]
        u,v = [tuple(y-x for y,x in zip(pt,a)) for pt in (b,c)]
        n = tuple(u[j-2]*v[j-1]-u[j-1]*v[j-2] for j in range(3))
        length = sqrt(sum(x*x for x in n))
        if not length > 1e-7:
            raise ValueError("degenerate_badge_triangle")
        normals.extend([tuple(x/length for x in n)]*3)
    template = mesh.find("./{*}triangles")
    inputs = sorted(template.findall("./{*}input"), key=lambda el:int(el.get("offset")))
    starts = []
    block = sub(mesh,"triangles",count=str(len(vertices)//3),material=material_name)
    for offset, field in enumerate(inputs):
        if int(field.get("offset")) != offset:
            raise ValueError("unexpected_body_index_layout")
        sub(block,"input",**field.attrib)
        semantic = field.get("semantic")
        ref = field.get("source")
        if semantic == "VERTEX":
            vertex, = [v for v in mesh.findall("./{*}vertices") if "#"+v.get("id") == ref]
            ref = vertex.find("./{*}input[@semantic='POSITION']").get("source")
            values = vertices
        elif semantic == "NORMAL":
            values = normals
        elif semantic == "TEXCOORD":
            values = [(0,0),(1,0),(1,1),(0,0),(1,1),(0,1)]*(len(vertices)//6)
        else:
            raise ValueError("unsupported_body_attribute")
        src, = [el for el in mesh.findall("./{*}source") if "#"+el.get("id") == ref]
        arr = src.find("./{*}float_array")
        acc = src.find("./{*}technique_common/{*}accessor")
        stride = int(acc.get("stride"))
        start = int(acc.get("count"))
        if stride != len(values[0]) or start*stride != int(arr.get("count")):
            raise ValueError("inconsistent_attribute_stride")
        starts.append(start)
        arr.text += " "+" ".join(f"{x:.6f}" for row in values for x in row)
        acc.set("count",str(start+len(values)))
        arr.set("count",str((start+len(values))*stride))
    sub(block,"p").text = " ".join(str(start+i) for i in range(len(vertices)) for start in starts)
    effect = sub(root.find("./{*}library_effects"),"effect",id=material_name+"_fx")
    shader = sub(sub(sub(effect,"profile_COMMON"),"technique",sid="standard"),"lambert")
    sub(sub(shader,"diffuse"),"color").text = " ".join(map(str,(*color,1)))
    mat = sub(root.find("./{*}library_materials"),"material",id=material_name,name=material_name)
    sub(mat,"instance_effect",url="#"+material_name+"_fx")
    sub(bindings,"instance_material",symbol=material_name,target="#"+material_name)
    return ET.tostring(root,encoding="utf-8",xml_declaration=True)


def _fixture_obstacles(root, main):
    """Map separately attached native fixture triangles to body0 scene centimetres."""
    from .cabin_audit import (_scene_node_transform, frame_from_jbeam,
                              _apply_matrix, transform_point)
    body = frame_from_jbeam(main, "body0")
    obstacles = []
    for geometry in root.findall("./{*}library_geometries/{*}geometry"):
        found = re.fullmatch(r"([a-zA-Z0-9]+)_(efixturetype__[^#]+)-lib", geometry.get("id", ""))
        if not found:
            continue
        part = found.group(2)
        frame = frame_from_jbeam(main, part)
        matrix = _scene_node_transform(root, part)
        mesh = geometry.find("./{*}mesh")
        position = mesh.find("./{*}vertices/{*}input[@semantic='POSITION']").get("source")
        source, = [el for el in mesh.findall("./{*}source") if "#"+el.get("id") == position]
        values = list(map(float, source.find("./{*}float_array").text.split()))
        if len(values) % 3 or source.find("./{*}technique_common/{*}accessor").get("stride") != "3":
            raise ValueError("unsupported_fixture_positions")
        points = [transform_point(_apply_matrix(p, matrix), frame, body)
                  for p in zip(values[::3], values[1::3], values[2::3])]
        faces = []
        for block in mesh.findall("./{*}triangles"):
            fields = block.findall("./{*}input")
            stride = 1 + max(int(el.get("offset")) for el in fields)
            offset = int(block.find("./{*}input[@semantic='VERTEX']").get("offset"))
            ids = list(map(int, block.find("./{*}p").text.split()))[offset::stride]
            if len(ids) != 3*int(block.get("count")) or any(i<0 or i>=len(points) for i in ids):
                raise ValueError("invalid_fixture_indices")
            faces.extend((points[a],points[b],points[c]) for a,b,c in zip(ids[::3],ids[1::3],ids[2::3]))
        if not faces:
            raise ValueError("unsupported_fixture_mesh")
        obstacles.append((part, faces))
    return obstacles


def _project_roles(groups, identity, obstacles=(), *, refined=False, fixtures=()):
    if refined:
        # The first carpaint group is the native shell. Later carpaint groups
        # include painted fixtures and vent inserts, unsuitable for lettering.
        primary = next((material for material, _ in groups if "carpaint" in material.lower()), None)
        groups = [(material if material == primary else "obstacle", faces) for material,faces in groups]
    index = _BrandSurfaceIndex(groups)
    if obstacles:
        index.add_obstacles(obstacles)
    w,l,h = [hi-lo for lo,hi in index.bounds]
    if not (90 < w < 360 and 1.4*w < l < 950 and 25 < h < 420):
        raise ValueError("body0_dimensions_outside_vehicle_range")
    vertices, placements, skipped, occupied = [], [], {}, []
    plan = list(_badge_plan(identity, refined=refined))
    for entry in plan[:5]:
        result = _fit_mark(index,entry,occupied)
        if result:
            vertices.extend(result[0])
            placements.append(result[1])
        else:
            skipped[entry[0]] = "no_clear_painted_panel" if entry[5] else "unsupported_or_long_text"
    del index
    lateral = _BrandSurfaceIndex((m, [tuple((-y,x,z) for x,y,z in tri) for tri in group])
                                  for m,group in groups)
    if obstacles:
        lateral.add_obstacles((m, [tuple((-y,x,z) for x,y,z in tri) for tri in group])
                              for m,group in obstacles)
    # Recesses can still return a painted hit through their cutout. Reserve
    # fixture footprints as well as the visible, transformed mesh triangles.
    blocked = []
    for fixture in fixtures:
        size = {"side_vent":(46,24), "mirror":(28,22), "door_handle":(22,10),
                "fuel_cap":(17,17)}.get(fixture.get("role"))
        if size:
            _, y, z = fixture["position"]
            blocked.extend((side,-y,z,*size) for side in (-1,1))
    pair = [_fit_mark(lateral,entry,blocked.copy()) for entry in plan[5:]]
    if blocked and not all(pair):
        pair = [_fit_mark(lateral,(*entry[:2],-.12,*entry[3:]),blocked.copy()) for entry in plan[5:]]
    if all(pair):
        for points,placement in pair:
            vertices.extend(points)
            placements.append(placement)
    else:
        skipped["side_pair"] = "no_matching_clear_panels"
    return vertices, placements, skipped


def process_branding_zip(source: Path, destination: Path, brand_identity: dict[str, Any], *, paint=None,
                         revision="brand-badge-geometry-v4", fixtures=()) -> dict[str, Any]:
    """Add deterministic original front/rear brand geometry to a BeamNG export.

    Contract: ``brand_identity`` is the JSON-safe object stored at
    ``job['design']['brand_identity']``. Only brand-dna-v3 with a stable
    ``brand_id``, display name, and mark_spec is supported. The processor
    writes a new ZIP beside the immutable native input; it never edits the
    source and never launches a game. Status ``geometry_added_render_pending``
    means geometry and material references are packaged, not visually accepted.
    Unsupported body surfaces return an explicit reason and produce no output.
    """
    source, destination = Path(source), Path(destination)
    if not isinstance(brand_identity, dict) or brand_identity.get("brand_dna_revision") != "brand-dna-v3":
        return {"status": "unsupported", "reason": "brand_dna_v3_identity_required"}
    brand_id = str(brand_identity.get("brand_id", ""))
    display = str(brand_identity.get("display_name", ""))
    mark_spec = brand_identity.get("mark_spec")
    if not re.fullmatch(r"[0-9a-f]{64}", brand_id) or not display or not isinstance(mark_spec, dict):
        return {"status": "unsupported", "reason": "brand_identity_fields_invalid"}
    if not source.is_file() or destination.exists() or source.resolve() == destination.resolve():
        return {"status": "unsupported", "reason": "existing_source_and_unused_destination_required"}

    input_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    prefix = "asebrand_" + brand_id[:12]
    material_name = prefix + "_material"
    colors = _brand_material_color(brand_identity)
    current = revision == "brand-badge-geometry-v5"
    refined = current or revision in ("brand-badge-geometry-v3","brand-badge-geometry-v4")
    hsv = (paint or {}).get("primary_hsv") or {}
    if current:
        from colorsys import hsv_to_rgb
        rgb = hsv_to_rgb(hsv.get("H", 0)/360, hsv.get("S", 0), hsv.get("V", 0))
        lightness = sum(c*w for c,w in zip(rgb, (.2126, .7152, .0722)))
        colors = (.012, .016, .024) if lightness > .48 else (.94, .96, 1.)
    elif refined:
        colors = (.018,.022,.03) if hsv.get("V",0) > .45 or hsv.get("S",1) < .14 else (.91,.92,.94)
    elif hsv.get("V",0) > .65:
        colors = (.055,.065,.085)
    try:
        with zipfile.ZipFile(source, "r") as archive:
            names = archive.namelist()
            if len(names) > 4096 or sum(x.file_size for x in archive.infolist()) > 1024**3 or any(
                    x.file_size > 128*1024**2 or (x.external_attr >> 16) & 0o170000 == 0o120000
                    for x in archive.infolist()):
                raise ValueError("unsafe_archive_limits_or_link")
            if len(names) != len({str(PurePosixPath(n)).casefold() for n in names}):
                return {"status": "unsupported", "reason": "duplicate_archive_members"}
            if any(":" in name or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or "\\" in name
                   for name in names):
                return {"status": "unsupported", "reason": "unsafe_archive_member_path"}
            main_candidates = [name for name in names if name.startswith("vehicles/") and name.lower().endswith("_main.jbeam")]
            if len(main_candidates) != 1:
                return {"status": "unsupported", "reason": "unique_main_jbeam_not_found"}
            folder = main_candidates[0].rsplit("/", 1)[0]
            dae_candidates = [name for name in names if name.startswith(folder + "/") and name.lower().endswith("_bodymesh.dae")]
            if len(dae_candidates) != 1:
                return {"status": "unsupported", "reason": "unique_bodymesh_dae_not_found"}
            dae_name = dae_candidates[0]
            materials_name = "/".join(folder.split("/")[:2]) + "/" + prefix + ".materials.json"
            dae_info = archive.getinfo(dae_name)
            if dae_info.file_size > 96 * 1024 * 1024:
                return {"status": "unsupported", "reason": "bodymesh_exceeds_processing_limit"}
            dae_data = archive.read(dae_name)
            dae_root = ET.fromstring(dae_data)
            if any((el.get("id") or "").startswith("asebrand_") for el in dae_root.iter()):
                return {"status": "already_applied", "input_sha256": input_hash}
            if materials_name.casefold() in {n.casefold() for n in names}:
                raise ValueError("brand_material_member_collision")
            main = archive.read(main_candidates[0]).decode("utf-8-sig")
            mesh_name, _, _ = _body_binding(dae_root,main)
            from .cabin_audit import _scene_node_transform, geometry_groups, _inverse_affine, _apply_matrix
            dae_text = dae_data.decode("utf-8", "strict")
            transform = _scene_node_transform(dae_root, "body0")
            inverse = _inverse_affine(transform)
            identity_matrix = (1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1)
            groups = geometry_groups(dae_text,"body0",node_transform=None if transform == identity_matrix else transform)
            if not current and revision not in ("brand-badge-geometry-v1", "brand-badge-geometry-v2", "brand-badge-geometry-v3", "brand-badge-geometry-v4"):
                raise ValueError("unknown_branding_revision")
            obstacles = _fixture_obstacles(dae_root, main) if revision != "brand-badge-geometry-v1" else []
            obstacle_counts = {part: len(faces) for part,faces in obstacles}
            if current:
                from .branding_panels import project_roles, ROLES
                vertices, placements, skipped = project_roles(groups, brand_identity, obstacles, fixtures)
            else:
                vertices,placements,skipped = _project_roles(groups,brand_identity,obstacles,refined=refined,
                                                             fixtures=fixtures if revision == "brand-badge-geometry-v4" else ())
            del obstacles
            del groups, dae_text, dae_data
            if not vertices:
                return {"status":"unsupported","reason":"no_contiguous_supported_body0_badge_surfaces",
                        "skipped":skipped,"input_sha256":input_hash,
                        **({"expected_roles": ROLES, "rendered_roles": []} if current else {})}
            vertices = [_apply_matrix(pt,inverse) for pt in vertices]
            roles = [placement["role"] for placement in placements]
            dae_output = _append_brand_geometry(dae_root,main,material_name,vertices,colors)
            material_data = {
                material_name: {
                    "name": material_name, "mapTo": material_name, "class": "Material",
                    "version": 1.5, "doubleSided": True,
                    "Stages": [{"baseColorFactor": [*colors, 1.0], "metallicFactor": .18 if current else 0.72,
                                "roughnessFactor": .42 if current else 0.3}, {}, {}, {}],
                }
            }
            del dae_root
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".brand-", suffix=".zip", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                with zipfile.ZipFile(tmp_path, "w") as output:
                    output.comment = archive.comment
                    for info in archive.infolist():
                        data = dae_output if info.filename == dae_name else archive.read(info.filename)
                        copied = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                        copied.compress_type = info.compress_type
                        copied.comment = info.comment
                        copied.extra = info.extra
                        copied.external_attr = info.external_attr
                        copied.internal_attr = info.internal_attr
                        copied.create_system = info.create_system
                        output.writestr(copied, data, compresslevel=1)
                    materials_info = zipfile.ZipInfo(materials_name, date_time=(1980, 1, 1, 0, 0, 0))
                    materials_info.compress_type = zipfile.ZIP_DEFLATED
                    output.writestr(materials_info,
                                    json.dumps(material_data, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                                    compresslevel=1)
                with zipfile.ZipFile(tmp_path) as verification:
                    bad = verification.testzip()
                    if bad:
                        raise ValueError("brand_zip_integrity_check_failed")
                    _, mesh, bindings = _body_binding(ET.fromstring(verification.read(dae_name)),main)
                    material = json.loads(verification.read(materials_name))[material_name]
                    if (material["mapTo"] != material_name
                            or mesh.find(f"./{{*}}triangles[@material='{material_name}']") is None
                            or bindings.find(f"./{{*}}instance_material[@target='#{material_name}']") is None):
                        raise ValueError("brand_binding_failed")
                from .beam_validation import validate_beamng_export
                static = validate_beamng_export(tmp_path)
                if not static.valid or hashlib.sha256(source.read_bytes()).hexdigest() != input_hash:
                    raise ValueError(f"archive validation failed {static.errors}")
                tmp_path.replace(destination)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise

        output_hash = hashlib.sha256(destination.read_bytes()).hexdigest()
        return {
            "status": "geometry_added_render_pending", "revision": revision, "fixture_obstacles": obstacle_counts,
            "brand_id": brand_id, "mesh_name": mesh_name, "material_name": material_name,
            "dae_member": dae_name, "materials_member": materials_name, "roles_added": roles,
            **({"expected_roles": ROLES, "rendered_roles": [], "display_name": display,
                "scene_transform": transform, "unit_m": .01, "flexbody_group": "CarBody"}
               if current else {}),
            "placements_body0_cm": placements, "triangle_count": len(vertices) // 3,
            "skipped":skipped, "mark_hash":brand_identity.get("mark_hash"),
            "static":static.to_dict(), "material_rgb":colors,
            "geometry_sha256":hashlib.sha256(json.dumps([vertices, colors],separators=(",",":")).encode()).hexdigest(),
            "glyph_policy":"Latin capitals, common accent marks, skip unsupported scripts",
            "input_sha256": input_hash, "output_sha256": output_hash,
            "source_zip_unchanged": True, "rendered_or_runtime_verified": False,
        }
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ET.ParseError, zipfile.BadZipFile) as exc:
        return {"status": "unsupported", "reason": str(exc)[:240], "input_sha256": input_hash}
