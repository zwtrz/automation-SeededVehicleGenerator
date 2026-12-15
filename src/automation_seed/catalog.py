"""Read Automation's installed vanilla design catalog without changing its database."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Mapping, TypeAlias

from .dotcar import DotCarError, Table, dump_binary, parse, parse_binary, validate_numbers


class CatalogError(ValueError):
    """Missing or unsupported installed design data."""


_UID = re.compile(r"[0-9A-F]{32}")
_CYLINDERS = re.compile(r"EngBlock_(?:Inl|Box|V)([0-9]+)(?:_[A-Za-z0-9]+)?_Name")
_PROJECTION_FIELDS = ("BlockType", "Head", "Valves", "Bore", "Stroke")
_PROJECTED_ROUTE = "experimental_cross_family_envelope_v1"
_Packaging: TypeAlias = tuple[str, str, str, str, bytes]
_RECORDS = {"Model": "Models", "Trim": "Trims", "Family": "Families", "Variant": "Variants"}
_POWERTRAIN_FIELDS = (
    "EnginePoint", "GearboxPoint", "DriveType", "GearboxType", "GearboxRatios", "Differential",
    "PowerDistribution", "RatioSpacing", "TargetTopSpeedFraction", "TargetFirstGearFraction",
    "SpeedLimiter", "AdvancedGearing",
)
_PLATFORM_COLUMNS = {
    "Models": ("ChassisMaterial", "PanelMaterial", "Bones"),
    "Trims": ("Bones", "WheelBaseLength", "SuspensionOffset", "FrontOverallDiameter", "RearOverallDiameter"),
}
_SIBLING_GEOMETRY = (
    "FrontAxleYPosition", "RearAxleYPosition", "BaseFrontTrackWidth", "BaseRearTrackWidth", "WheelBase",
    "CabOver", "HeightOffset", "EngineTypes", "TrimEngineTypes", "FrontSuspensionToDisable",
    "FrontEngineBounds", "MidEngineBounds", "RearEngineBounds", "EngineBayBounds",
)
_TABLE_FIELDS = {
    "Model": {"Bones", "BodyFamily", "BodyVariant", "Fixtures", "TechPool"},
    "Trim": {
        "AdvancedGearing", "AestheticSettings", "BodyVariant", "Bones", "EnginePoint",
        "Fixtures", "GearboxPoint", "PaintParameters", "TechPool", "TyreDetails",
    },
    "Family": {"TechPool"},
    "Variant": {"RockerSettings", "TechPool"},
}
_REQUIRED_COLUMNS = {
    "Models": {
        "UID", "InternalDays", "BodyFamily", "Chassis", "EnginePlacement",
        "FrontSuspension", "RearSuspension",
    },
    "Trims": {
        "UID", "MUID", "VUID", "InternalDays", "BodyVariant", "DriveType", "GearboxType",
        "EnginePoint", "GearboxPoint",
    },
    "Families": {"UID", "InternalDays", "BlockConfig"},
    "Variants": {"UID", "FUID", "InternalDays", "GameVersion", "AspirationType", "Capacity"},
    "EngineResults": {"UID", "PeakPower"},
    "TrimResults": {"UID", "Weight"},
}
_DESIGNS_SQL = """
    SELECT m.UID AS model_uid, t.UID AS trim_uid, f.UID AS family_uid, v.UID AS variant_uid,
           m.BodyFamily AS body_family, t.BodyVariant AS body_variant,
           t.InternalDays AS trim_day, f.InternalDays AS family_day, v.InternalDays AS variant_day,
           v.GameVersion AS game_version, m.Chassis AS chassis, m.EnginePlacement AS engine_placement,
           m.FrontSuspension AS front_suspension, m.RearSuspension AS rear_suspension,
           f.BlockConfig AS engine_layout, v.AspirationType AS aspiration,
           t.DriveType AS drive_type, t.GearboxType AS gearbox_type,
           t.EnginePoint AS engine_point, t.GearboxPoint AS gearbox_point,
           v.Capacity AS displacement, {engine_columns} er.PeakPower AS source_power, tr.Weight AS source_weight
           {powertrain_columns}
    FROM Models m
    JOIN Trims t ON t.MUID = m.UID
    JOIN Variants v ON t.VUID = v.UID
    JOIN Families f ON v.FUID = f.UID
    LEFT JOIN EngineResults er ON er.UID = v.UID
    LEFT JOIN TrimResults tr ON tr.UID = t.UID
    ORDER BY m.UID COLLATE BINARY, t.UID COLLATE BINARY, f.UID COLLATE BINARY, v.UID COLLATE BINARY
"""


@dataclass(frozen=True, slots=True)
class StockDesign:
    model_uid: str
    trim_uid: str
    family_uid: str
    variant_uid: str
    body_family_uid: str
    body_variant_uid: str
    trim_day: int
    family_day: int
    variant_day: int
    game_version: int
    chassis: str
    engine_placement: str
    front_suspension: str
    rear_suspension: str
    engine_layout: str
    aspiration: str
    drive_type: str
    gearbox_type: str
    displacement: float
    source_power: float | None
    source_weight: float | None
    _mount_key: bytes = field(repr=False)
    _platform_key: bytes | None = field(default=None, repr=False)
    _sibling_key: bytes | None = field(default=None, repr=False)
    _equal_wheel_diameters: bool = field(default=False, repr=False)
    _engine_projection: tuple[tuple[str, str, str], float, float, int] | None = field(default=None, repr=False)

    @property
    def year(self) -> int:
        return 1940 + (self.trim_day - 1) // 360

    @property
    def _packaging(self) -> _Packaging:
        return (self.model_uid, self.body_variant_uid, self.drive_type, self.gearbox_type, self._mount_key)


@dataclass(frozen=True, slots=True)
class PowertrainMatch:
    donor: StockDesign
    route: str
    identical_mounts: bool

    @property
    def transfer_mounts(self) -> bool:
        return self.route != _PROJECTED_ROUTE


@dataclass(frozen=True)
class StockCatalog:
    path: Path
    fingerprint: str
    designs: tuple[StockDesign, ...]
    _signature: tuple[int, int] = field(repr=False)
    _alternatives: dict[_Packaging, tuple[StockDesign, ...]] = field(repr=False, compare=False)
    _by_trim: dict[str, StockDesign] = field(repr=False, compare=False)
    _platforms: dict[bytes, tuple[StockDesign, ...]] = field(default_factory=dict, repr=False, compare=False)
    _siblings: dict[bytes, tuple[StockDesign, ...]] = field(default_factory=dict, repr=False, compare=False)
    _variant_architectures: frozenset[tuple[str, str, str]] = field(default_factory=frozenset, repr=False, compare=False)
    _family_architectures: frozenset[tuple[str, str, str]] = field(default_factory=frozenset, repr=False, compare=False)
    _projection_index: dict[tuple, tuple[StockDesign, ...]] = field(default_factory=dict, repr=False, compare=False)

    def find_design(self, trim_uid: str) -> StockDesign | None:
        """Look up a previously recorded catalog selection."""
        return self._by_trim.get(trim_uid)

    def compatible_engines(self, design: StockDesign) -> tuple[StockDesign, ...]:
        """Find other engines observed with the same body, gearbox and exact mount geometry."""
        candidates = {}
        for item in self._alternatives.get(design._packaging, ()):
            if (
                item.variant_uid != design.variant_uid
                and max(item.family_day, item.variant_day) <= design.trim_day
            ):
                candidates.setdefault((item.family_uid, item.variant_uid), item)
        return tuple(candidates[key] for key in sorted(candidates))

    def powertrain_candidates(self, design: StockDesign, *, include_projected: bool = False) -> tuple[PowertrainMatch, ...]:
        """Find era-eligible donor assemblies with matching observed platform geometry."""
        if self.find_design(design.trim_uid) != design:
            return ()
        matches = {}
        for key, pool, route in (
            (design._platform_key, self._platforms, "observed_same_platform"),
            (design._sibling_key, self._siblings, "experimental_sibling_platform"),
        ):
            if key is None:
                continue
            for item in pool.get(key, ()):
                if item.trim_uid in matches or item.variant_uid == design.variant_uid:
                    continue
                if route == "experimental_sibling_platform" and item.body_variant_uid == design.body_variant_uid:
                    continue
                if item.game_version != design.game_version or max(item.trim_day, item.family_day, item.variant_day) > design.trim_day:
                    continue
                if ("AWD" in item.drive_type or "4x4" in item.drive_type) and not (
                    item._equal_wheel_diameters and design._equal_wheel_diameters
                ):
                    continue
                identical = (
                    item._mount_key == design._mount_key
                    and item.drive_type == design.drive_type and item.gearbox_type == design.gearbox_type
                )
                matches[item.trim_uid] = PowertrainMatch(item, "identical_mounts" if identical else route, identical)
        if include_projected:
            for item in self._projected_donors(design):
                matches[item.trim_uid] = PowertrainMatch(item, _PROJECTED_ROUTE, False)
        return tuple(matches[key] for key in sorted(matches))

    def _projected_donors(self, design: StockDesign) -> tuple[StockDesign, ...]:
        if design._engine_projection is None:
            return ()
        _, bore, stroke, cylinders = design._engine_projection
        matches = {}
        for item in self._projection_index.get(_projection_key(design), ()):
            if (
                item.body_family_uid == design.body_family_uid
                or item.game_version != design.game_version
                or max(item.trim_day, item.family_day, item.variant_day) > design.trim_day
                or item.aspiration not in (design.aspiration, "Aspiration_Natural_Name")
                or self.has_stock_family_architecture(design.body_family_uid, item.engine_layout, item.aspiration)
            ):
                continue
            _, donor_bore, donor_stroke, donor_cylinders = item._engine_projection
            if donor_bore <= bore and donor_stroke <= stroke and donor_cylinders <= cylinders:
                matches.setdefault(item.variant_uid, item)
        return tuple(matches[key] for key in sorted(matches))

    def has_stock_variant_architecture(self, body_variant_uid: str, engine_layout: str, aspiration: str) -> bool:
        """Check the observed pair of body variant and engine layout/aspiration."""
        return (body_variant_uid, engine_layout, aspiration) in self._variant_architectures

    def has_stock_family_architecture(self, body_family_uid: str, engine_layout: str, aspiration: str) -> bool:
        return (body_family_uid, engine_layout, aspiration) in self._family_architectures

    def metrics(self) -> dict:
        """Summarize the compatible source catalog. Values describe source designs."""
        groups = {
            field: dict(sorted(Counter(getattr(design, field) for design in self.designs).items()))
            for field in (
                "game_version", "year", "body_family_uid", "body_variant_uid", "chassis",
                "engine_layout", "aspiration", "drive_type", "gearbox_type",
                "front_suspension", "rear_suspension",
            )
        }
        return {
            "fingerprint": self.fingerprint,
            "design_count": len(self.designs),
            "distinct_body_families": len(groups["body_family_uid"]),
            "distinct_body_variants": len(groups["body_variant_uid"]),
            "model_count": len({design.model_uid for design in self.designs}),
            "alternate_engine_groups": len(self._alternatives),
            "eligible_alternate_engine_designs": sum(bool(self.compatible_engines(design)) for design in self.designs),
            "distribution": groups,
        }


def _stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _connection(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    # SQL TEXT columns also contain literal NULs and non-UTF-8 binary data.
    db.text_factory = bytes
    return db


def _id(value: bytes | str | None) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii")
    if not isinstance(value, str) or not _UID.fullmatch(value):
        raise CatalogError("Invalid Automation design or asset UID")
    return value


def _record_text(value: bytes | None) -> str:
    if not isinstance(value, bytes) or not value:
        raise CatalogError("Catalog required text field is empty or has an invalid type")
    return value.decode("utf-8")


def _asset_uids(raw: bytes, cached: dict[bytes, tuple[str, str] | None]) -> tuple[str, str] | None:
    if not isinstance(raw, bytes):
        raise CatalogError("Catalog body asset is not a serialized field")
    if raw not in cached:
        body = parse(raw)
        cached[raw] = (_id(body.get("FamilyUID")), _id(body.get("UID"))) if body.get("ModID") == b"" else None
    return cached[raw]


def _digest(values: tuple) -> bytes:
    content = hashlib.sha256()
    for value in values:
        raw = dump_binary(float(value) if type(value) is int else value)
        content.update(len(raw).to_bytes(4, "little"))
        content.update(raw)
    return content.digest()


def _canonical(value):
    if isinstance(value, Table):
        fields = sorted(value.entries, key=lambda entry: dump_binary(entry[0]))
        return Table([(key, _canonical(child)) for key, child in fields])
    return value


def _sibling_geometry(raw: bytes, cache: dict[bytes, bytes | None]) -> bytes | None:
    if raw not in cache:
        body = parse(raw)
        values = tuple(body.get(field) for field in _SIBLING_GEOMETRY)
        complete = all(value is not None for value in values)
        cache[raw] = _digest(tuple(_canonical(value) for value in values)) if complete else None
    return cache[raw]


def _platform_keys(row: sqlite3.Row, body_family_uid: str, cache: dict[bytes, bytes | None]) -> tuple:
    if "platform_wheelbase" not in row.keys():
        return None, None, False
    # Both coordinates and the chassis/body deformation used to measure them must match.
    common = (
        row["chassis"], row["engine_placement"], row["front_suspension"], row["rear_suspension"],
        row["platform_chassis_material"], row["platform_panel_material"], row["platform_model_bones"],
        row["platform_trim_bones"], row["platform_wheelbase"], row["platform_suspension_offset"],
    )
    front, rear = row["platform_front_diameter"], row["platform_rear_diameter"]
    wheel_match = type(front) in (float, int) and front > 0 and front == rear
    if any(row["package_" + field_name] is None for field_name in _POWERTRAIN_FIELDS):
        return None, None, wheel_match
    # The stock Model bones and Trim wheelbase cache are unset. The asset table
    # retains the wheelbase, and nonempty caches still participate in the key.
    if any(value is None for index, value in enumerate(common) if index not in (6, 8)):
        return None, None, wheel_match
    shape = _sibling_geometry(row["body_variant"], cache)
    exact = _digest(common + (row["body_family"], row["body_variant"]))
    sibling = _digest(common + (body_family_uid.encode("ascii"), shape)) if shape is not None else None
    return exact, sibling, wheel_match


def _platform_selection(columns: dict[str, set[str]]) -> str:
    if any(not set(names) <= columns[table] for table, names in _PLATFORM_COLUMNS.items()):
        return ""
    if not set(_POWERTRAIN_FIELDS) <= columns["Trims"]:
        return ""
    return """
        , m.ChassisMaterial AS platform_chassis_material, m.PanelMaterial AS platform_panel_material,
        m.Bones AS platform_model_bones, t.Bones AS platform_trim_bones, t.WheelBaseLength AS platform_wheelbase,
        t.SuspensionOffset AS platform_suspension_offset, t.FrontOverallDiameter AS platform_front_diameter,
        t.RearOverallDiameter AS platform_rear_diameter,
    """ + ", ".join(f't."{name}" AS package_{name}' for name in _POWERTRAIN_FIELDS)


def _projection_key(design: StockDesign) -> tuple:
    return (design._engine_projection[0], design.engine_placement)


def _candidate(
    row: sqlite3.Row, body_cache: dict[bytes, tuple[str, str] | None], geometry_cache: dict[bytes, bytes | None],
) -> StockDesign | None:
    model_body = _asset_uids(row["body_family"], body_cache)
    trim_body = _asset_uids(row["body_variant"], body_cache)
    if model_body is None or trim_body is None:
        return None
    body_family_uid, body_variant_uid = trim_body
    if model_body[0] != body_family_uid:
        raise CatalogError("Model and trim disagree on body family")
    for raw in (row["engine_point"], row["gearbox_point"]):
        if not isinstance(raw, bytes):
            raise CatalogError("Catalog mount is not a serialized field")
        validate_numbers(parse(raw))
    for name in ("trim_day", "family_day", "variant_day", "game_version"):
        if type(row[name]) is not int or row[name] < 1:
            raise CatalogError(f"Invalid catalog {name}")
    for name in ("displacement", "source_power", "source_weight"):
        if row[name] is None and name != "displacement":
            continue
        if type(row[name]) not in (int, float) or not isfinite(row[name]):
            raise CatalogError(f"Invalid catalog {name}")
    mount = hashlib.sha256()
    for raw in (row["body_variant"], row["engine_point"], row["gearbox_point"]):
        mount.update(len(raw).to_bytes(4, "little"))
        mount.update(raw)
    platform, sibling, wheel_match = _platform_keys(row, body_family_uid, geometry_cache)
    layout = _record_text(row["engine_layout"])
    cylinders = _CYLINDERS.fullmatch(layout)
    projection = None
    if cylinders and all(type(row[name]) in (int, float) and row[name] > 0 for name in ("bore", "stroke")) and all(
        isinstance(row[name], bytes) and row[name] for name in ("block_type", "head_type", "valves")
    ):
        projection = ((row["block_type"].decode("utf-8", "replace"), row["head_type"].decode("utf-8", "replace"),
                       row["valves"].decode("utf-8", "replace")),
                      float(row["bore"]), float(row["stroke"]), int(cylinders[1]))
    return StockDesign(
        model_uid=_id(row["model_uid"]),
        trim_uid=_id(row["trim_uid"]),
        family_uid=_id(row["family_uid"]),
        variant_uid=_id(row["variant_uid"]),
        body_family_uid=body_family_uid,
        body_variant_uid=body_variant_uid,
        trim_day=row["trim_day"],
        family_day=row["family_day"],
        variant_day=row["variant_day"],
        game_version=row["game_version"],
        chassis=_record_text(row["chassis"]),
        engine_placement=_record_text(row["engine_placement"]),
        front_suspension=_record_text(row["front_suspension"]),
        rear_suspension=_record_text(row["rear_suspension"]),
        engine_layout=_record_text(row["engine_layout"]),
        aspiration=_record_text(row["aspiration"]),
        drive_type=_record_text(row["drive_type"]),
        gearbox_type=_record_text(row["gearbox_type"]),
        displacement=row["displacement"],
        source_power=row["source_power"],
        source_weight=row["source_weight"],
        _mount_key=mount.digest(),
        _platform_key=platform,
        _sibling_key=sibling,
        _equal_wheel_diameters=wheel_match,
        _engine_projection=projection,
    )


def load_catalog(path: Path) -> StockCatalog:
    """Fingerprint and index the installed Competitors.db in reproducible ID order."""
    path = Path(path).resolve()
    designs = []
    body_cache: dict[bytes, tuple[str, str] | None] = {}
    geometry_cache: dict[bytes, bytes | None] = {}
    try:
        signature = _stamp(path)
        with path.open("rb") as stream:
            fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
        with closing(_connection(path)) as db:
            db.execute("BEGIN")
            columns = {}
            for table, required in _REQUIRED_COLUMNS.items():
                actual = {row["name"].decode() for row in db.execute(f"PRAGMA table_info([{table}])")}
                if missing := required - actual:
                    raise CatalogError(f"Unsupported {table} schema. Missing {', '.join(sorted(missing))}")
                columns[table] = actual
            engine_columns = (
                "f.BlockType AS block_type, f.Head AS head_type, f.Valves AS valves, v.Bore AS bore, v.Stroke AS stroke,"
                if {"BlockType", "Head", "Valves"} <= columns["Families"] and {"Bore", "Stroke"} <= columns["Variants"]
                else "NULL AS block_type, NULL AS head_type, NULL AS valves, NULL AS bore, NULL AS stroke,"
            )
            query = _DESIGNS_SQL.format(powertrain_columns=_platform_selection(columns), engine_columns=engine_columns)
            for row in db.execute(query):
                if (design := _candidate(row, body_cache, geometry_cache)) is not None:
                    designs.append(design)
        if signature != _stamp(path):
            raise CatalogError("Catalog changed during indexing")
    except (OSError, sqlite3.Error, DotCarError, UnicodeError) as exc:
        raise CatalogError(f"Could not read installed design catalog. {exc}") from exc
    if not designs:
        raise CatalogError("Catalog has no compatible vanilla designs")
    packaging: dict[_Packaging, list[StockDesign]] = {}
    platforms: dict[bytes, list[StockDesign]] = {}
    siblings: dict[bytes, list[StockDesign]] = {}
    for design in designs:
        packaging.setdefault(design._packaging, []).append(design)
        if design._platform_key is not None:
            platforms.setdefault(design._platform_key, []).append(design)
        if design._sibling_key is not None:
            siblings.setdefault(design._sibling_key, []).append(design)
    projection_index: dict[tuple, list[StockDesign]] = {}
    for design in designs:
        if design._engine_projection is not None:
            projection_index.setdefault(_projection_key(design), []).append(design)
    alternatives = {
        key: tuple(entries) for key, entries in packaging.items()
        if len({entry.variant_uid for entry in entries}) > 1
    }
    return StockCatalog(
        path, fingerprint, tuple(designs), signature, alternatives, {d.trim_uid: d for d in designs},
        {key: tuple(group) for key, group in platforms.items() if len(group) > 1},
        {key: tuple(group) for key, group in siblings.items() if len(group) > 1},
        frozenset((d.body_variant_uid, d.engine_layout, d.aspiration) for d in designs),
        frozenset((d.body_family_uid, d.engine_layout, d.aspiration) for d in designs),
        {key: tuple(group) for key, group in projection_index.items()},
    )


def _read_record(db: sqlite3.Connection, kind: str, uid: str) -> Table:
    table = _RECORDS[kind]
    row = db.execute(f"SELECT * FROM [{table}] WHERE UID = ?", (uid,)).fetchone()
    if row is None:
        raise CatalogError(f"Catalog {kind} record disappeared")
    record = Table()
    for name in row.keys():
        value = row[name]
        if name in _TABLE_FIELDS[kind] and isinstance(value, bytes) and value.startswith(b"\x01"):
            value = parse_binary(value)
        if value is not None:
            record.set(name, value)
    return record


def build_design(
    catalog: StockCatalog,
    design: StockDesign,
    *,
    ids: Mapping[str, str],
    version: int,
    names: Mapping[str, str] | None = None,
    cosmetic_reference: Table | None = None,
    engine: StockDesign | None = None,
    powertrain_donor: StockDesign | None = None,
) -> Table:
    """Build a fresh Lua .car document from a validated stock compatibility tuple."""
    if catalog.find_design(design.trim_uid) != design:
        raise CatalogError("Design is absent from this catalog")
    if engine is not None and powertrain_donor is not None:
        raise CatalogError("Choose one engine or one observed powertrain assembly")
    if engine is not None and engine not in catalog.compatible_engines(design):
        raise CatalogError("Engine alternative does not have matching catalog mounts and vehicle era")
    donor_match = next((match for match in catalog.powertrain_candidates(design, include_projected=True)
                        if powertrain_donor == match.donor), None) if powertrain_donor is not None else None
    if powertrain_donor is not None and donor_match is None:
        raise CatalogError("Powertrain donor lacks matching catalog geometry or era")
    if set(ids) != set(_RECORDS) or len(set(ids.values())) != len(_RECORDS):
        raise CatalogError("Provide four distinct fresh vehicle record UIDs")
    fresh = {kind: _id(uid) for kind, uid in ids.items()}
    if type(version) is not int or version <= 0:
        raise CatalogError("Provide a positive current .car format version")
    if _stamp(catalog.path) != catalog._signature:
        raise CatalogError("Catalog changed since it was indexed")
    selected_engine = powertrain_donor or engine or design
    sources = {
        "Model": design.model_uid,
        "Trim": design.trim_uid,
        "Family": selected_engine.family_uid,
        "Variant": selected_engine.variant_uid,
    }
    old_ids = {design.model_uid, design.trim_uid, design.family_uid, design.variant_uid, *sources.values()}
    if set(fresh.values()) & old_ids:
        raise CatalogError("Fresh vehicle UIDs must differ from source record UIDs")
    document = Table()
    document.set("Version", version)
    document.set("ImageFiles", Table())
    if cosmetic_reference is not None and isinstance(copyright_notice := cosmetic_reference.get("Copyright"), bytes):
        document.set("Copyright", copyright_notice)
    try:
        with closing(_connection(catalog.path)) as db:
            db.execute("BEGIN")
            for kind, source in sources.items():
                record = _read_record(db, kind, source)
                record.set("UID", fresh[kind])
                record.set("Name", (names or {}).get(kind, f"Mystery {kind} {fresh[kind][:8]}"))
                document.set(kind, record)
            if powertrain_donor is not None and donor_match.transfer_mounts:
                donor_trim = _read_record(db, "Trim", powertrain_donor.trim_uid)
                target_trim = document.table("Trim")
                for field_name in _POWERTRAIN_FIELDS:
                    value = donor_trim.get(field_name)
                    if value is None:
                        raise CatalogError(f"Powertrain donor lacks required {field_name}")
                    target_trim.set(field_name, value)
    except (OSError, sqlite3.Error, DotCarError) as exc:
        raise CatalogError(f"Could not load source vehicle records. {exc}") from exc
    if _stamp(catalog.path) != catalog._signature:
        raise CatalogError("Catalog changed during vehicle construction")
    trim = document.table("Trim")
    trim.set("MUID", fresh["Model"])
    trim.set("VUID", fresh["Variant"])
    document.table("Variant").set("FUID", fresh["Family"])
    if not isinstance(trim.get("Fixtures"), Table):
        trim.set("Fixtures", Table())
    if cosmetic_reference is not None:
        _add_cosmetics(document, cosmetic_reference, design, fresh["Trim"])
    validate_numbers(document)
    return document


def _add_cosmetics(document: Table, reference: Table, design: StockDesign, trim_uid: str) -> None:
    trim = document.table("Trim")
    reference_trim = reference.table("Trim")
    if isinstance(paints := reference_trim.get("PaintParameters"), Table):
        trim.set("PaintParameters", paints.clone())
    if (
        isinstance(body := reference_trim.get("BodyVariant"), Table)
        and body.get("UID") == design.body_variant_uid.encode("ascii")
        and isinstance(fixtures := reference_trim.get("Fixtures"), Table)
    ):
        trim.set("Fixtures", fixtures.clone())
    if isinstance(pricing := reference.get("TrimPricing"), Table):
        pricing = pricing.clone()
        pricing.set("TUID", trim_uid)
        document.set("TrimPricing", pricing)
    if isinstance(regional := reference.get("TrimDealerPricing"), Table):
        regional = regional.clone()
        for _, region in regional.entries:
            if isinstance(region, Table):
                region.set("TUID", trim_uid)
        document.set("TrimDealerPricing", regional)
