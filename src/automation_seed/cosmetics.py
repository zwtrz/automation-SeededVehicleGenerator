"""Experimental fixture generation using native decorative fixtures as references."""

from dataclasses import dataclass
from math import isfinite
import re
from uuid import UUID, uuid5

from .dotcar import Table, Value
from .rng import Stream


_SCHEMA_VERSION = 2608310000
_CATEGORIES = frozenset({b"EFixtureType::EFT_AERIAL", b"EFixtureType::EFT_TRIM_MISC"})
_PLAYABLE_CATEGORIES = _CATEGORIES | {
    b"EFixtureType::EFT_HEADLIGHT", b"EFixtureType::EFT_TAILLIGHT", b"EFixtureType::EFT_GRILL",
    b"EFixtureType::EFT_Scoop", b"EFixtureType::EFT_EXHAUST", b"EFixtureType::EFT_MIRROR",
    b"EFixtureType::EFT_FUELCAP_DOOR", b"EFixtureType::EFT_HANDLE",
}
_GUID = re.compile(rb"[0-9A-F]{32}")
_EMPTY_GUID = b"0" * 32


class FixtureError(ValueError):
    """The local reference lacks the supported fixture placement data."""


@dataclass(frozen=True)
class FixturePlacement:
    row: int
    asset_uid: str
    instance_uid: str
    category: str
    replaced: bool


def _guid(value: Value) -> bool:
    return isinstance(value, bytes) and value != _EMPTY_GUID and _GUID.fullmatch(value) is not None


def _vector(row: Table, start: int) -> tuple[float, ...]:
    values = tuple(row.get(i) for i in range(start, start + 3))
    if not all(type(v) is float and isfinite(v) for v in values):
        raise FixtureError("Fixture or bone data has an invalid vector.")
    return values


def _same_body(trim: Table, reference: Table) -> bool:
    body, source_body = trim.table("BodyVariant"), reference.table("BodyVariant")
    uid = body.get("UID")
    if not _guid(uid) or uid != source_body.get("UID") or body.get("ModID") != b"" or source_body.get("ModID") != b"":
        return False

    def bones(owner: Table) -> dict[bytes, tuple[float, ...]]:
        result = {}
        for name, vector in owner.table("Bones").entries:
            if not isinstance(name, bytes) or not isinstance(vector, Table) or name in result:
                raise FixtureError("The trim has an unsupported bone list.")
            if [k for k, _ in vector.entries] != [1.0, 2.0, 3.0]:
                raise FixtureError("The trim has an unsupported bone vector.")
            result[name] = _vector(vector, 1)
        return result

    return bones(trim) == bones(reference)


def _fixture_rows(table: Table) -> list[Table]:
    rows = []
    used = set()
    for index, (key, row) in enumerate(table.entries, 1):
        if type(key) is not float or key != index or not isinstance(row, Table):
            raise FixtureError("Expected a fixture array with contiguous numeric indices.")
        instance = row.get(16)
        if not _guid(instance) or instance in used:
            raise FixtureError("Expected distinct fixture instance GUIDs.")
        used.add(instance)
        rows.append(row)
    return rows


def _usable(row: Table, categories=_CATEGORIES) -> bool:
    category = row.get(14)
    if not isinstance(category, bytes) or category not in categories:
        return False
    if [key for key, _ in row.entries] != list(range(1, 30)) or not _guid(row.get(1)):
        return False
    if row.get(17) != _EMPTY_GUID or any(row.get(i) != b"" for i in (21, 24, 27)) or row.get(26) is not None:
        return False
    if any(not isinstance(value := row.get(i), Table) or value.entries for i in (15, 23)):
        return False
    if type(row.get(11)) is not bool or any(type(row.get(i)) is not bool for i in (18, 19, 20, 22, 29)):
        return False
    _vector(row, 2)
    _vector(row, 5)
    return all(value > 0 for value in _vector(row, 8))


def _contains(value: Value, instance: bytes) -> bool:
    if isinstance(value, Table):
        return any(_contains(k, instance) or _contains(v, instance) for k, v in value.entries)
    return isinstance(value, bytes) and instance in value


def generate_experimental_fixtures(
    document: Table, reference: Table, *, root: bytes, attempt: int = 0, edge: bool = True, limit: int = 4,
) -> tuple[FixturePlacement, ...]:
    """Recombine simple decorative assets at observed placements on the same body.

    Both documents must come from the supported format and share a vanilla body
    variant and its exact bone coordinates. The caller supplies the native
    reference. An occupied placement is reused only for its own unlinked,
    replaceable fixture. A vacant placement receives a new fixture row.
    """
    if not 1 <= limit <= 8:
        raise FixtureError("Fixture limit must be between one and eight.")
    if document.get("Version") != _SCHEMA_VERSION or reference.get("Version") != _SCHEMA_VERSION:
        raise FixtureError("Fixture generation supports the 2608310000 vehicle format.")
    trim, source = document.table("Trim"), reference.table("Trim")
    trim_uid = trim.get("UID")
    if not _guid(trim_uid) or not _same_body(trim, source):
        raise FixtureError("Fixture generation requires the same vanilla body and bone coordinates.")

    rows = _fixture_rows(trim.table("Fixtures"))
    source_rows = _fixture_rows(source.table("Fixtures"))
    donors = [row for row in source_rows if _usable(row)]
    slots = {_vector(row, 2): i for i, row in enumerate(rows)}
    if len(slots) != len(rows):
        raise FixtureError("The target has multiple fixtures at the same placement.")
    candidates = []
    seen_anchors = set()
    for anchor in donors:
        position = _vector(anchor, 2)
        if position in seen_anchors:
            continue
        seen_anchors.add(position)
        at = slots.get(position)
        if at is not None:
            instance = rows[at].get(16)
            if instance != anchor.get(16) or not _usable(rows[at]):
                continue
            if any(_contains(row, instance) for i, row in enumerate(rows) if i != at):
                continue
        candidates.append((at, anchor))
    if not candidates:
        return ()

    stream = Stream(root, "fixtures", attempt)
    count = stream.sample(1, min(limit, len(candidates)), edge)
    placements = []
    originals = {row.get(16) for row in rows}
    for _ in range(count):
        at, anchor = candidates.pop(stream.integer(0, len(candidates) - 1))
        compatible = [row for row in donors if _behavior(row) == _behavior(anchor)]
        donor = compatible[stream.integer(0, len(compatible) - 1)]
        fixture = donor.clone()
        for i in range(2, 8):
            fixture.set(i, anchor.get(i))
        for i, (low, high) in enumerate(((58, 154), (90, 113), (62, 150)), 8):
            scale = stream.sample(low, high, edge)
            fixture.set(i, round(donor.get(i) * (101 if scale == 100 else scale) / 100, 5))
        fixture.set(11, bool(anchor.get(11)) and bool(stream.integer(0, 1)))
        replace = at is not None
        if at is None:
            at = len(rows)
        instance = uuid5(UUID(trim_uid.decode()), f"fixture-v1/{root.hex()}/{attempt}/{at}").hex.upper()
        if instance.encode() in originals:
            raise FixtureError("Generated fixture instance GUID already exists.")
        fixture.set(16, instance)
        rows[at:at + 1] = [fixture]
        placements.append(FixturePlacement(at + 1, fixture.get(1).decode(), instance, fixture.get(14).decode(), replace))
    trim.set("Fixtures", Table([(float(i), row) for i, row in enumerate(rows, 1)], len(rows)))
    return tuple(placements)


def _behavior(row: Table) -> tuple[Value, ...]:
    # Match the observed placement modes without interpreting undocumented booleans.
    return tuple(row.get(i) for i in (18, 19, 20, 22, 29))


def _body_frame(trim: Table) -> tuple[float, float, float, float] | None:
    body = trim.table("BodyVariant")
    dims = body.get("BodyDimensions")
    if body.get("ModID") != b"" or not isinstance(dims, Table):
        return None
    width, length, height = (dims.get(axis) for axis in ("x", "y", "z"))
    front = body.get("FrontAxleYPosition")
    rear = body.get("RearAxleYPosition")
    if not all(type(value) is float and isfinite(value)
               for value in (width, length, height, front, rear)):
        return None
    if not (width > 0 and height > 0 and 0 < front - rear < length):
        return None
    return width, length, height, (front + rear) / 2


def generate_projected_fixtures(
    document: Table, reference: Table, *, root: bytes, attempt: int = 0, edge: bool = True,
    expanded: bool = False,
) -> dict:
    """Project simple, unlinked native fixture records onto a vanilla body frame.

    Body dimensions and axle positions supply a coarse frame. These samples
    are candidate coordinates, so the layout still requires a live mesh check.
    """
    if document.get("Version") != _SCHEMA_VERSION or reference.get("Version") != _SCHEMA_VERSION:
        return {"status": "unsupported_format"}
    trim, source = document.table("Trim"), reference.table("Trim")
    uid = trim.get("UID")
    target_frame, source_frame = _body_frame(trim), _body_frame(source)
    if not _guid(uid) or not target_frame or not source_frame:
        return {"status": "no_vanilla_body_frame"}
    rows = _fixture_rows(trim.table("Fixtures"))
    categories = _PLAYABLE_CATEGORIES if expanded else _CATEGORIES
    donors = [row for row in _fixture_rows(source.table("Fixtures")) if _usable(row, categories)]
    modes = {(False, False, True, False, False)}
    if expanded:
        modes.add((False, True, True, False, False))
    anchors = [row for row in donors if _behavior(row) in modes]
    if not anchors:
        return {"status": "no_supported_fixture_reference"}

    # Use the same wire flags when exchanging assets across placement examples.
    anchors.sort(key=lambda row: (_vector(row, 2), row.get(1)))
    donors = sorted(anchors, key=lambda row: (row.get(1), _vector(row, 2)))
    width, length, height, center = target_frame
    source_width, source_length, source_height, source_center = source_frame
    stream = Stream(root, "projected-fixtures-v1", attempt)
    count = stream.sample(2, 5, edge)
    existing_positions = {_vector(row, 2) for row in rows}
    existing_ids = {row.get(16) for row in rows}
    placements = []
    for slot in range(1, count + 1):
        anchor = anchors[stream.integer(0, len(anchors) - 1)]
        donor = anchor if expanded else donors[stream.integer(0, len(donors) - 1)]
        x, y, z = _vector(anchor, 2)
        pitch, roll, yaw = _vector(anchor, 5)
        position = (
            round(width * (x / source_width + stream.sample(-29, 29, edge) / 100), 5),
            round(center + length * ((y - source_center) / source_length
                                    + stream.sample(-4, 6, edge) / 100), 5),
            round(height * (z / source_height + stream.sample(-4, 4, edge) / 100), 5),
        )
        if position in existing_positions:
            continue
        rotation = (round(pitch + stream.sample(-17, 17, edge), 5), round(roll, 5),
                    round(yaw + stream.sample(-19, 19, edge), 5))
        scale = tuple(round(value * stream.sample(55, 180, edge) / 100, 5) for value in _vector(donor, 8))
        instance = uuid5(UUID(uid.decode("ascii")), f"projected-fixture-v1/{root.hex()}/{attempt}/{slot}")
        instance_id = instance.hex.upper().encode("ascii")
        if instance_id in existing_ids:
            raise FixtureError("Generated fixture instance GUID already exists.")
        row = donor.clone()
        for field, value in enumerate((*position, *rotation, *scale), 2):
            row.set(field, value)
        row.set(11, False)
        row.set(16, instance_id)
        rows.append(row)
        existing_positions.add(position)
        existing_ids.add(instance_id)
        placements.append({"row": len(rows), "asset_uid": row.get(1).decode("ascii"),
                           "category": row.get(14).decode("ascii"), "position": position,
                           "rotation": rotation, "scale": scale})
    if placements:
        trim.set("Fixtures", Table([(float(index), row) for index, row in enumerate(rows, 1)], len(rows)))
    # The report contributes to the canonical fingerprint. Instance GUIDs
    # deliberately differ on independent jobs of the same seed.
    return {"status": "candidate", "method": "vanilla_body_frame_projection_v1", "placements": placements}
