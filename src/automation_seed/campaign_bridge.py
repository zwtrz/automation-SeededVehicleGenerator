"""Read a finished Campaign AI design and serialize it as a fresh Sandbox .car.

Campaign and Sandbox databases share the four core design-record layouts on the
tested Automation build. This bridge copies those records, decodes SQLite BLOB
fields that contain Automation's own serialized values, remaps only the design
record links, and leaves the source Campaign database untouched.

The output still requires an in-game Sandbox import, recalculation, export, and
runtime validation before it can be considered a proven vehicle transfer.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from typing import Mapping
from uuid import UUID, uuid4, uuid5

from . import native
from .dotcar import DotCarError, Table, Value, dump_lua, parse, parse_binary, validate_numbers


class CampaignBridgeError(ValueError):
    """Campaign database cannot be mapped safely to one Sandbox car file."""


_UID = re.compile(r"[0-9A-F]{32}")
_RECORDS = {"Model": "Models", "Trim": "Trims", "Family": "Families", "Variant": "Variants"}
_SERIALIZED_FIELDS = {
    "Model": {"BodyFamily", "BodyVariant", "Bones", "Fixtures", "TechPool"},
    "Trim": {
        "BodyVariant", "EnginePoint", "GearboxPoint", "TyreDetails", "PaintParameters",
        "Bones", "Fixtures", "TechPool", "AestheticSettings", "AdvancedGearing",
    },
    "Family": {"TechPool"},
    "Variant": {"RockerSettings", "TechPool", "AdditionalData"},
}


@dataclass(frozen=True, slots=True)
class CampaignVehicle:
    """A remapped native Campaign configuration and its serialized .car file."""

    project_uid: str
    source_uids: Mapping[str, str]
    output_uids: Mapping[str, str]
    model_name: str
    trim_name: str
    engine_name: str
    game_version: int
    document: Table
    car_bytes: bytes


def _connect_readonly(path: Path) -> sqlite3.Connection:
    path = Path(path).resolve()
    if not path.is_file():
        raise CampaignBridgeError(f"Database does not exist: {path}")
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        # Automation stores literal NUL/non-UTF-8 bytes in some columns declared
        # as SQL TEXT. Match the existing catalog reader and defer interpretation
        # until each field's serializer semantics are known.
        connection.text_factory = bytes
        connection.execute("PRAGMA query_only=ON")
        return connection
    except sqlite3.Error as exc:
        raise CampaignBridgeError(f"Could not open database read-only: {exc}") from exc


def _uid(value: object, label: str) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("ascii")
        except UnicodeDecodeError:
            value = None
    if not isinstance(value, str) or not _UID.fullmatch(value):
        raise CampaignBridgeError(f"Invalid {label} UID in Campaign database")
    return value


def _record(db: sqlite3.Connection, kind: str, uid: str) -> Table | None:
    table_name = _RECORDS[kind]
    row = db.execute(f'SELECT * FROM "{table_name}" WHERE UID=?', (uid,)).fetchone()
    if row is None:
        return None
    table = Table()
    for field in row.keys():
        value = row[field]
        if value is None:
            continue
        if field in _SERIALIZED_FIELDS[kind] and isinstance(value, bytes):
            if not value.startswith(b"\x01"):
                raise CampaignBridgeError(f"Campaign {kind}.{field} is not a recognized serialized value")
            try:
                value = parse_binary(value)
            except DotCarError as exc:
                raise CampaignBridgeError(f"Could not decode Campaign {kind}.{field}: {exc}") from exc
            if value is None:
                continue
        try:
            table.set(field, value)
        except DotCarError as exc:
            raise CampaignBridgeError(f"Unsupported Campaign {kind}.{field} value: {exc}") from exc
    return table


def _same_value(left: Value, right: Value) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, Table) and isinstance(right, Table):
        # Compare indexed values and keyed fields independently of wire order.
        # Preserve the value order of duplicate keys if the source contains any.
        def by_key(table: Table) -> dict:
            grouped = {}
            for key, value in table.entries:
                grouped.setdefault((type(key), key), []).append(value)
            return grouped

        a, b = by_key(left), by_key(right)
        return a.keys() == b.keys() and all(
            len(values) == len(b[key]) and all(_same_value(x, y) for x, y in zip(values, b[key]))
            for key, values in a.items()
        )
    return left == right


def audit_sandbox_transfer(car: Path, profile: Path) -> dict:
    """Report what Sandbox persisted for this exact input file without launching a game."""
    content = Path(car).read_bytes()
    document = parse(content)
    validate_numbers(document)
    expected = {kind: document.table(kind) for kind in _RECORDS}
    if any(not isinstance(key, bytes) for record in expected.values() for key, _ in record.entries):
        raise CampaignBridgeError("The .car core records must use named fields")
    uids = {kind: _uid(record.get("UID"), kind) for kind, record in expected.items()}
    links = {("Trim", "MUID"): "Model", ("Trim", "VUID"): "Variant", ("Variant", "FUID"): "Family"}
    if len(set(uids.values())) != len(uids) or any(
        expected[kind].get(field) != uids[target].encode("ascii")
        for (kind, field), target in links.items()
    ):
        raise CampaignBridgeError("The .car has duplicate UIDs or inconsistent vehicle links")

    profile = Path(profile).resolve()
    database = profile / "Saved/UserData/Sandbox_241218.db"
    records = {}
    try:
        with closing(_connect_readonly(database)) as db:
            db.execute("BEGIN")
            for kind, uid in uids.items():
                actual = _record(db, kind, uid)
                if actual is None:
                    records[kind] = {"status": "absent"}
                    continue
                wanted_fields = {key for key, _ in expected[kind].entries}
                actual_fields = {key for key, _ in actual.entries}
                records[kind] = {
                    "status": "present",
                    "missing_fields": _field_names(wanted_fields - actual_fields),
                    "added_fields": _field_names(actual_fields - wanted_fields),
                    "changed_fields": _field_names(
                        {key for key in wanted_fields & actual_fields
                         if not _same_value(expected[kind].get(key), actual.get(key))}
                    ),
                }
                for (owner, field), target in links.items():
                    if owner == kind and actual.get(field) != uids[target].encode("ascii"):
                        records[kind]["status"] = "link_mismatch"
    except sqlite3.Error as exc:
        raise CampaignBridgeError(f"Could not inspect Sandbox database: {exc}") from exc
    statuses = {record["status"] for record in records.values()}
    results = (
        native.evidence(profile, uids["Trim"], uids["Variant"]) if statuses == {"present"} else {}
    )
    return {
        "input_sha256": sha256(content).hexdigest(),
        "sandbox_database": str(database),
        "uids": uids,
        "records": records,
        "native_results": results,
    }


def _field_names(keys: set[bytes]) -> list[str]:
    return sorted(key.decode("utf-8", "backslashreplace") for key in keys)


def _fresh_ids(
    source_uids: Mapping[str, str], ids: Mapping[str, str] | None,
    existing_uids: set[str], id_namespace: str | UUID | None,
) -> dict[str, str]:
    if ids is not None and id_namespace is not None:
        raise CampaignBridgeError("Choose explicit UIDs or an ID namespace, not both")
    if ids is not None and set(ids) != set(_RECORDS):
        raise CampaignBridgeError("Provide fresh UIDs for Model, Trim, Family, and Variant")
    try:
        namespace = UUID(str(id_namespace)) if id_namespace is not None else None
    except (ValueError, TypeError, AttributeError) as exc:
        raise CampaignBridgeError("id_namespace must be a UUID") from exc
    for _ in range(8):
        fresh = (
            {kind: uuid5(namespace, f"campaign-car-v1/{source_uids[kind]}").hex.upper() for kind in _RECORDS}
            if namespace is not None else
            {kind: uuid4().hex.upper() for kind in _RECORDS} if ids is None else
            {kind: _uid(ids[kind], f"new {kind}") for kind in _RECORDS}
        )
        if len(set(fresh.values())) != len(_RECORDS):
            raise CampaignBridgeError("New design UIDs must be distinct")
        if set(fresh.values()) & set(source_uids.values()):
            raise CampaignBridgeError("New design UIDs must not reuse Campaign UIDs")
        if set(fresh.values()) & existing_uids:
            if ids is not None:
                raise CampaignBridgeError("New design UIDs collide with an existing Sandbox record")
            continue
        return fresh
    raise CampaignBridgeError("Could not allocate fresh Sandbox record UIDs")


def _sandbox_uids(path: Path | None) -> set[str]:
    if path is None:
        return set()
    try:
        with closing(_connect_readonly(path)) as db:
            found: set[str] = set()
            for table in _RECORDS.values():
                for row in db.execute(f'SELECT UID FROM "{table}"'):
                    found.add(_uid(row[0], f"Sandbox {table}"))
            return found
    except CampaignBridgeError:
        raise
    except sqlite3.Error as exc:
        raise CampaignBridgeError(f"Could not check Sandbox UID collisions: {exc}") from exc


def campaign_vehicle_to_car(
    database: Path,
    *,
    project_uid: str | None = None,
    trim_uid: str | None = None,
    ids: Mapping[str, str] | None = None,
    version: int | None = None,
    sandbox_database: Path | None = None,
    id_namespace: str | UUID | None = None,
    reference_car: Path | None = None,
) -> CampaignVehicle:
    """Map one Campaign car project to a fresh, literal Lua `.car` document.

    A project with multiple trims requires an explicit `trim_uid`; there is no
    implicit preference for an arbitrary configuration. If `version` is absent,
    the core records' common GameVersion is used for the .car Version value.
    """
    try:
        with closing(_connect_readonly(Path(database))) as db:
            required_tables = set(_RECORDS.values()) | {"CarProjects", "EngineProjects"}
            actual_tables = {
                row[0].decode("ascii") if isinstance(row[0], bytes) else row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            missing_tables = required_tables - actual_tables
            if missing_tables:
                raise CampaignBridgeError(f"Campaign schema is missing tables: {', '.join(sorted(missing_tables))}")

            projects = db.execute("SELECT UID, MUID, GameVersion FROM CarProjects ORDER BY UID").fetchall()
            if project_uid is None:
                if len(projects) != 1:
                    raise CampaignBridgeError("Specify project_uid when the Campaign database has zero or multiple car projects")
                project = projects[0]
            else:
                project_uid = _uid(project_uid, "car project")
                project = next((row for row in projects if row["UID"] == project_uid), None)
                if project is None:
                    raise CampaignBridgeError(f"Campaign car project {project_uid} is missing")
            selected_project_uid = _uid(project["UID"], "car project")
            model_uid = _uid(project["MUID"], "model")

            model_row = db.execute("SELECT UID, GameVersion FROM Models WHERE UID=?", (model_uid,)).fetchone()
            if model_row is None:
                raise CampaignBridgeError("Car project points to a missing model")
            trim_rows = db.execute("SELECT UID, VUID, MUID, GameVersion FROM Trims WHERE MUID=? ORDER BY UID", (model_uid,)).fetchall()
            if trim_uid is None:
                if len(trim_rows) != 1:
                    raise CampaignBridgeError("Specify trim_uid when the Campaign model has zero or multiple trims")
                trim_row = trim_rows[0]
            else:
                trim_uid = _uid(trim_uid, "trim")
                trim_row = next((row for row in trim_rows if row["UID"] == trim_uid), None)
                if trim_row is None:
                    raise CampaignBridgeError("Requested trim is not attached to the selected Campaign model")
            source_trim_uid = _uid(trim_row["UID"], "trim")
            if _uid(trim_row["MUID"], "trim model link") != model_uid:
                raise CampaignBridgeError("Campaign trim/model link is inconsistent")

            variant_uid = _uid(trim_row["VUID"], "engine variant")
            variant_row = db.execute("SELECT UID, FUID, GameVersion FROM Variants WHERE UID=?", (variant_uid,)).fetchone()
            if variant_row is None:
                raise CampaignBridgeError("Campaign trim points to a missing engine variant")
            family_uid = _uid(variant_row["FUID"], "engine family")
            family_row = db.execute("SELECT UID, GameVersion FROM Families WHERE UID=?", (family_uid,)).fetchone()
            if family_row is None:
                raise CampaignBridgeError("Campaign engine variant points to a missing engine family")

            # Campaign projects are related to family/facelift records separately
            # from the four `.car` design records. Ensure the referenced family is
            # a project owned by this campaign, not an unrelated catalog record.
            owned_engine = db.execute(
                "SELECT 1 FROM EngineProjects WHERE FamilyUID=? LIMIT 1", (family_uid,)
            ).fetchone()
            if owned_engine is None:
                raise CampaignBridgeError("Campaign engine family is not linked to an EngineProject")

            source = {
                "Model": model_uid,
                "Trim": source_trim_uid,
                "Family": family_uid,
                "Variant": variant_uid,
            }
            fresh = _fresh_ids(source, ids, _sandbox_uids(sandbox_database), id_namespace)
            document = Table()
            source_versions = {int(row["GameVersion"]) for row in (model_row, trim_row, variant_row, family_row)}
            if len(source_versions) != 1 or next(iter(source_versions)) <= 0:
                raise CampaignBridgeError("Campaign design records have inconsistent or missing GameVersion values")
            game_version = next(iter(source_versions))
            target_version = game_version if version is None else version
            if type(target_version) is not int or target_version <= 0:
                raise CampaignBridgeError("The .car Version must be a positive integer")

            for kind, uid in source.items():
                record = _record(db, kind, uid)
                if record is None:
                    raise CampaignBridgeError(f"Campaign {kind} record {uid} is missing")
                document.set(kind, record)
            document.set("Version", target_version)
            document.set("ImageFiles", Table())
            if reference_car is not None:
                try:
                    reference = parse(Path(reference_car).read_bytes())
                except (OSError, DotCarError) as exc:
                    raise CampaignBridgeError(f"Could not read .car metadata reference: {exc}") from exc
                copyright_notice = reference.get("Copyright")
                if not isinstance(copyright_notice, bytes):
                    raise CampaignBridgeError(".car metadata reference has no serialized Copyright field")
                document.set("Copyright", copyright_notice)

            document.table("Model").set("UID", fresh["Model"])
            document.table("Trim").set("UID", fresh["Trim"])
            document.table("Trim").set("MUID", fresh["Model"])
            document.table("Trim").set("VUID", fresh["Variant"])
            document.table("Family").set("UID", fresh["Family"])
            document.table("Variant").set("UID", fresh["Variant"])
            document.table("Variant").set("FUID", fresh["Family"])

            # Campaign pricing rows are optional in `.car`, but where present
            # they are useful supporting configuration and must point at the new
            # trim UID rather than the Campaign trim UID.
            pricing = (
                db.execute("SELECT * FROM TrimPricing WHERE TUID=?", (source_trim_uid,)).fetchone()
                if "TrimPricing" in actual_tables else None
            )
            if pricing is not None:
                pricing_table = Table()
                for field in pricing.keys():
                    value = pricing[field]
                    if value is not None:
                        pricing_table.set(field, value)
                pricing_table.set("TUID", fresh["Trim"])
                document.set("TrimPricing", pricing_table)
            regions = (
                db.execute("SELECT * FROM TrimDealerPricing WHERE TUID=? ORDER BY Region", (source_trim_uid,)).fetchall()
                if "TrimDealerPricing" in actual_tables else []
            )
            if regions:
                regional = Table()
                regional.array_count = len(regions)
                for i, row in enumerate(regions, start=1):
                    item = Table()
                    for field in row.keys():
                        value = row[field]
                        if value is not None:
                            item.set(field, value)
                    item.set("TUID", fresh["Trim"])
                    regional.set(float(i), item)
                document.set("TrimDealerPricing", regional)

            validate_numbers(document)
            car_bytes = dump_lua(document)
            # A round-trip through the same safe parser catches writer mistakes
            # and confirms that IDs/links actually survive serialization.
            parsed = parse(car_bytes)
            for kind in _RECORDS:
                if parsed.table(kind).get("UID") != fresh[kind].encode("ascii"):
                    raise CampaignBridgeError(f"Serialized .car did not retain the new {kind} UID")

            name = lambda table: (table.get("Name") or b"").decode("utf-8", "replace") if isinstance(table.get("Name"), bytes) else ""
            return CampaignVehicle(
                project_uid=selected_project_uid,
                source_uids=source,
                output_uids=fresh,
                model_name=name(document.table("Model")),
                trim_name=name(document.table("Trim")),
                engine_name=name(document.table("Variant")),
                game_version=game_version,
                document=document,
                car_bytes=car_bytes,
            )
    except CampaignBridgeError:
        raise
    except (OSError, sqlite3.Error, DotCarError, TypeError, ValueError) as exc:
        raise CampaignBridgeError(f"Could not map Campaign vehicle: {exc}") from exc


def write_campaign_vehicle_car(
    database: Path,
    output: Path,
    **options,
) -> CampaignVehicle:
    """Write the mapped file without replacing an existing output artifact."""
    vehicle = campaign_vehicle_to_car(database, **options)
    output = Path(output)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(vehicle.car_bytes)
    except FileExistsError as exc:
        raise CampaignBridgeError(f"Refusing to overwrite existing .car: {output}") from exc
    except OSError as exc:
        raise CampaignBridgeError(f"Could not write Campaign .car to {output}: {exc}") from exc
    return vehicle

