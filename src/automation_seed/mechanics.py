"""Compose observed component bundles and vary dependency-aware mechanical values."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from math import ceil, floor, isclose, isfinite
from pathlib import Path

from .catalog import StockCatalog
from .dotcar import Table
from .rng import Stream


_CYLINDERS = re.compile(rb"EngBlock_(?:Inl|Box|V)([0-9]+)(?:_[A-Za-z0-9]+)?_Name")
_ENGINE_PI = 3.14159265
_AXLE_FIELDS = ("Inside", "Outside", "MaxInside", "MaxOutside", "Width", "Rim", "ProfileCalc", "OverallDiameter")
_ROLE_SQL = {"Model": ("m", "Models"), "Trim": ("t", "Trims"), "Family": ("f", "Families"), "Variant": ("v", "Variants")}


@dataclass(frozen=True)
class _Bundle:
    name: str
    role: str
    anchors: tuple[tuple[str, str], ...]
    parts: tuple[str, ...]


_BUNDLES = (
    _Bundle("engine_internals", "Variant",
            (("Family", "BlockConfig"), ("Family", "BlockType"), ("Family", "Head"),
             ("Variant", "AspirationType")), ("Crank", "Conrods", "Pistons")),
    _Bundle("transmission_ratios", "Trim", (("Trim", "GearboxType"),), ("GearboxRatios",)),
    _Bundle("differential", "Trim", (("Trim", "DriveType"), ("Trim", "GearboxType")), ("Differential",)),
    _Bundle("suspension_components", "Trim",
            (("Model", "Chassis"), ("Model", "FrontSuspension"), ("Model", "RearSuspension")),
            ("Springs", "Dampers", "SwayBars")),
    _Bundle("interior_equipment", "Trim",
            (("Trim", "FrontRowSeats"), ("Trim", "SecondRowSeats"), ("Trim", "ThirdRowSeats")),
            ("Interior", "Entertainment", "PowerSteering", "Assist", "Safety")),
)
_PresetGroup = dict[tuple[bytes, ...], tuple[tuple[tuple[bytes, ...], int], ...]]


def _column(role: str, name: str) -> str:
    return f'{_ROLE_SQL[role][0]}."{name}"'


def _bundle_groups(db: sqlite3.Connection, bundle: _Bundle, columns: dict[str, set[str]]) -> _PresetGroup:
    fields = (*bundle.anchors, *((bundle.role, part) for part in bundle.parts))
    if any(name not in columns[role] for role, name in fields):
        return {}
    joins = (
        "Trims t JOIN Models m ON t.MUID = m.UID" if bundle.role == "Trim"
        else "Variants v JOIN Families f ON v.FUID = f.UID"
    )
    selection = ", ".join(_column(*item) for item in fields)
    age_column = _column(bundle.role, "InternalDays")
    query = f"SELECT {selection}, MIN({age_column}) FROM {joins} GROUP BY {selection}"
    groups: dict[tuple[bytes, ...], list[tuple[tuple[bytes, ...], int]]] = {}
    length = len(bundle.anchors)
    for row in db.execute(query):
        if not all(isinstance(value, bytes) and value and value.isascii() for value in row[:-1]):
            continue
        if type(row[-1]) is not int or row[-1] < 1:
            continue
        groups.setdefault(row[:length], []).append((row[length:-1], row[-1]))
    return {anchor: tuple(sorted(entries)) for anchor, entries in groups.items()}


@lru_cache(maxsize=2)
def _mechanical_presets(path: Path, fingerprint: str) -> dict[str, _PresetGroup]:
    # A catalog fingerprint in the cache key invalidates choices after an installed update.
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.text_factory = bytes
        db.execute("BEGIN")
        columns = {
            role: {row[1].decode("ascii") for row in db.execute(f"PRAGMA table_info([{table}])")}
            for role, (_, table) in _ROLE_SQL.items()
        }
        return {bundle.name: _bundle_groups(db, bundle, columns) for bundle in _BUNDLES}


def _compose(design: Table, catalog: StockCatalog, root: bytes, attempt: int) -> dict[str, dict[str, str]]:
    presets = _mechanical_presets(catalog.path, catalog.fingerprint)
    changes: dict[str, dict[str, str]] = {}
    for bundle in _BUNDLES:
        target = design.table(bundle.role)
        age = target.get("InternalDays")
        if not isinstance(age, float) or not isfinite(age):
            continue
        # Changing the number of ratios would invalidate explicit ratio arrays.
        gearing = target.get("AdvancedGearing")
        if bundle.name == "transmission_ratios" and isinstance(gearing, Table) and gearing.get("IsAdvancedGearingEnabled") is not False:
            continue
        anchor = tuple(design.table(role).get(name) for role, name in bundle.anchors)
        if not all(isinstance(value, bytes) for value in anchor):
            continue
        options = [values for values, introduction in presets[bundle.name].get(anchor, ()) if introduction <= age]
        if not options:
            continue
        stream = Stream(root, f"parts-{bundle.name}", attempt)
        parts = options[stream.integer(0, len(options) - 1)]
        modified = {}
        for name, value in zip(bundle.parts, parts, strict=True):
            if target.get(name) != value:
                target.set(name, value)
                modified[name] = value.decode("ascii")
        if modified:
            changes[bundle.name] = modified
    return changes


def _dimensions(family: Table, variant: Table, stream: Stream, edge: bool) -> dict[str, float]:
    configuration = family.get("BlockConfig")
    layout = _CYLINDERS.fullmatch(configuration) if isinstance(configuration, bytes) else None
    if layout is None:
        return {}
    cylinders = int(layout.group(1))
    block_bore, block_stroke = family.get("Bore"), family.get("Stroke")
    bore, stroke, capacity = variant.get("Bore"), variant.get("Stroke"), variant.get("Capacity")
    values = (block_bore, block_stroke, bore, stroke, capacity)
    if not all(isinstance(value, float) and isfinite(value) and value > 0 for value in values):
        return {}
    volume_ratio = cylinders * _ENGINE_PI / 4e6
    if not isclose(bore * bore * stroke * volume_ratio, capacity, rel_tol=1e-6):
        return {}
    if bore > block_bore or stroke > block_stroke:
        return {}

    def reduce(current: float, minimum: float) -> float:
        low, high = ceil(minimum * 10 - 1e-7), floor(current * 10 + 1e-7)
        return stream.sample(low, high, edge) / 10 if low <= high else current

    new_bore = reduce(bore, max(block_bore * 0.85, bore * 0.86))
    new_stroke = reduce(stroke, max(block_stroke * 0.9, stroke * 0.91))
    if new_bore == bore and new_stroke == stroke:
        return {}
    changes = {"Bore": new_bore, "Stroke": new_stroke, "Capacity": new_bore * new_bore * new_stroke * volume_ratio}
    for key, value in changes.items():
        variant.set(key, value)
    return changes


def tune_power(family, variant, target, source):
    """Bound displacement to the donor block and retain matched fuel and internals."""
    bore, stroke, capacity = (variant.get(k) for k in ("Bore", "Stroke", "Capacity"))
    limits = family.get("Bore"), family.get("Stroke")
    if not all(isinstance(n,float) and isfinite(n) and n > 0
               for n in (bore, stroke, capacity, source, *limits)):
        return {}
    if bore > limits[0] or stroke > limits[1]:
        return {}
    # Volume is a search proxy only. Keep stroke and redline paired.
    scale = max(.95, min(1.05, (target/source)**.5))
    new_bore = max(min(bore, limits[0]*.85), min(limits[0], round(bore*scale,1)))
    edits = {}
    if new_bore != bore:
        edits.update(Bore=new_bore, Capacity=capacity*(new_bore/bore)**2)
    if target > source*1.1:
        for key, upper in (("IntakeSize",.75), ("SpringStiffnessSetting",.88)):
            value = variant.get(key)
            if isinstance(value,float) and 0 < value < upper:
                edits[key] = min(upper, round(value+.05,5))
    for key,value in edits.items():
        variant.set(key,value)
    return edits


def _wheel_widths(trim: Table, stream: Stream, edge: bool) -> dict[str, float]:
    details = trim.get("TyreDetails")
    if not isinstance(details, Table):
        return {}
    min_profile = details.get("MinProfile")
    if not isinstance(min_profile, float) or not isfinite(min_profile):
        return {}
    edits = {}
    for axle in ("Front", "Rear"):
        wheel = details.get(axle)
        if not isinstance(wheel, Table):
            continue
        values = tuple(wheel.get(field) for field in _AXLE_FIELDS)
        if not all(isinstance(value, float) and isfinite(value) for value in values):
            continue
        inside, outside, max_inside, max_outside, width, rim, profile, diameter = values
        if width <= 0 or rim <= 0 or diameter <= rim * 25.4:
            continue
        if not isclose((diameter - rim * 25.4) * 50 / width, profile, rel_tol=1e-6):
            continue
        if not isclose(inside + outside, width, abs_tol=1e-6):
            continue
        if (width, rim, diameter) != tuple(trim.get(axle + key) for key in ("TyreWidth", "RimDiameter", "OverallDiameter")):
            continue

        # Retain the fitted wheel center, rolling diameter, rim and brake clearance.
        choices = []
        for change in range(-30, 61, 10):
            candidate_width = width + change
            half = change / 2
            if not 115 <= candidate_width <= 320 or not min(inside, 0) <= inside + half <= max_inside:
                continue
            if not min(outside, 0) <= outside + half <= max_outside:
                continue
            aspect = (diameter - rim * 25.4) * 50 / candidate_width
            label = 5 * floor((aspect + 2.5) / 5)
            if min_profile <= label <= 100:
                choices.append((candidate_width, inside + half, outside + half, aspect, label))
        if not choices:
            continue
        new_width, new_inside, new_outside, new_ratio, new_label = choices[stream.sample(0, len(choices) - 1, edge)]
        if new_width != width:
            field = axle + "TyreWidth"
            trim.set(field, new_width)
            edits[field] = new_width
            for name, value in zip(("Width", "Inside", "Outside", "ProfileCalc", "Profile"),
                                   (new_width, new_inside, new_outside, new_ratio, new_label), strict=True):
                wheel.set(name, value)
    return edits


def _sample_controls(table: Table, stream: Stream, edge: bool, ranges: dict[str, tuple[int, int, int]]) -> dict[str, float]:
    edits = {}
    for name, (low, high, scale) in sorted(ranges.items()):
        original = table.get(name)
        if isinstance(original, float) and isfinite(original):
            value = stream.sample(low, high, edge) / scale
            if value != original:
                table.set(name, value)
                edits[name] = value
    return edits


def vary_mechanics(
    design: Table,
    root: bytes,
    attempt: int,
    edge: bool,
    *,
    catalog: StockCatalog | None = None,
) -> dict[str, dict[str, float | str]]:
    """Apply deterministic variation while keeping linked fields and assembly constraints consistent."""
    family, variant, trim = (design.table(role) for role in ("Family", "Variant", "Trim"))

    def stream(subsystem: str) -> Stream:
        return Stream(root, subsystem, attempt)

    changes = _compose(design, catalog, root, attempt) if catalog is not None else {}
    changes["engine_geometry"] = _dimensions(family, variant, stream("engine-geometry"), edge)
    changes["wheel_dimensions"] = _wheel_widths(trim, stream("wheel-dimensions"), edge)
    mixture = {"FuelMap": (10, 90, 100), "IntakeSize": (8, 75, 100)}
    if variant.get("FuelSystemType") == b"FuelSys_Carb_Name":
        mixture["CarbSize"] = (15, 100, 100)
    changes["fuel_tuning"] = _sample_controls(variant, stream("fuel-tuning"), edge, mixture)
    changes["valvetrain"] = _sample_controls(variant, stream("valvetrain"), edge, {
        "SpringStiffnessSetting": (13, 88, 100),
    })
    diameter = variant.get("ExhaustDiameter")
    if isinstance(diameter, float) and 0.375 <= diameter <= 10:
        low, high = max(375, ceil(diameter * 800)), min(10_000, floor(diameter * 1220))
        changes["exhaust"] = _sample_controls(variant, stream("exhaust"), edge, {"ExhaustDiameter": (low, high, 1000)})
    changes["alignment"] = _sample_controls(trim, stream("alignment"), edge, {
        "FrontCamber": (-27, 0, 10), "RearCamber": (-30, 0, 10),
        "FrontToe": (-65, 85, 100), "RearToe": (-85, 75, 100),
    })
    changes["brake_force"] = _sample_controls(trim, stream("brake-force"), edge, {
        "FrontBrakeForce": (53, 150, 1), "RearBrakeForce": (23, 150, 1),
    })
    changes["mass_optimization"] = _sample_controls(trim, stream("mass-optimization"), edge, {
        "WeightOptimizationFraction": (10, 90, 100),
    })
    drive = trim.get("DriveType")
    if isinstance(drive, bytes) and b"AWD_" in drive:
        changes["awd_split"] = _sample_controls(trim, stream("awd-split"), edge, {"PowerDistribution": (20, 80, 100)})
    return {name: edits for name, edits in changes.items() if edits}
