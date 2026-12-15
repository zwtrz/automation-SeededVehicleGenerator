"""Experimental absolute bone positions from a verified vanilla body profile."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from math import ceil, floor, isfinite
from typing import TypeAlias

from .dotcar import Table
from .rng import Stream

Vector: TypeAlias = tuple[float, float, float]
_SCHEMA_VERSION = 2608310000


class MorphError(ValueError):
    """The selected body or profile cannot use experimental morphs."""


@dataclass(frozen=True)
class BoneRange:
    name: str
    minimum: Vector
    maximum: Vector
    mirror: str | None = None


@dataclass(frozen=True)
class MorphProfile:
    body_uid: str
    source: str
    rest_positions: tuple[tuple[str, Vector], ...]
    ranges: tuple[BoneRange, ...]

    @property
    def fingerprint(self) -> str:
        data = (self.body_uid, self.source, sorted(self.rest_positions),
                sorted((bone.name, bone.minimum, bone.maximum, bone.mirror) for bone in self.ranges))
        encoded = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


def _finite_vector(vector: tuple[float, ...]) -> bool:
    return len(vector) == 3 and all(type(value) in (float, int) and isfinite(value) for value in vector)


def _current_position(trim: Table, rest: dict[str, Vector]) -> dict[str, Vector]:
    bones = trim.get("Bones")
    if bones is None or isinstance(bones, Table) and not bones.entries:
        return rest.copy()
    if not isinstance(bones, Table):
        raise MorphError("The vehicle has an unsupported bone table.")
    current = {}
    for key, vector in bones.entries:
        if not isinstance(key, bytes) or not isinstance(vector, Table):
            raise MorphError("The vehicle has an unsupported bone record.")
        name = key.decode("utf-8", errors="strict")
        values = tuple(vector.get(i) for i in (1, 2, 3))
        if name in current or [k for k, _ in vector.entries] != [1, 2, 3] or not _finite_vector(values):
            raise MorphError("The vehicle has an unsupported bone vector.")
        current[name] = values
    if current.keys() != rest.keys():
        raise MorphError("The vehicle bone names differ from the installed body profile.")
    return current


def apply_experimental_morphs(
    document: Table, profile: MorphProfile, *, root: bytes, attempt: int = 0,
    edge: bool = True, max_bones: int = 3, max_movement_cm: float = 20.0, distinct_tail: bool = False,
    allowed_bones: set[str] | None = None,
    requested_deltas: dict[str, Vector] | None = None,
) -> dict[str, object]:
    """Fill Trim.Bones with native-space positions within supplied asset limits.

    The profile pairs the exact asset's component-space rest positions with its
    PreviewData BoneConstraints. It can be obtained from installed data without
    copying mesh files. Bounds on the experiment also limit combined distortion.
    """
    if max_bones < 1 or not isfinite(max_movement_cm) or max_movement_cm <= 0:
        raise MorphError("Expected positive morph limits.")
    trim = document.table("Trim")
    body = trim.table("BodyVariant")
    if (document.get("Version") != _SCHEMA_VERSION or body.get("ModID") != b""
            or not profile.body_uid or body.get("UID") != profile.body_uid.encode("ascii")):
        raise MorphError("The morph profile must match the exact vanilla body variant and file format.")
    fixtures = trim.get("Fixtures")
    if isinstance(fixtures, Table) and fixtures.entries:
        raise MorphError("Use a fixture-free trim while experimental morph attachment is unverified.")

    rest = dict(profile.rest_positions)
    ranges = {bone.name: bone for bone in profile.ranges}
    if (not rest or len(rest) != len(profile.rest_positions) or len(ranges) != len(profile.ranges)
            or not all(name and _finite_vector(position) for name, position in rest.items())):
        raise MorphError("Invalid rest skeleton or duplicate names in the morph profile.")

    for name, bone in sorted(ranges.items()):
        if name not in rest or not _finite_vector(bone.minimum) or not _finite_vector(bone.maximum):
            raise MorphError("The profile includes a range for an unknown bone or a nonfinite limit.")
        if any(low > 0 or high < 0 for low, high in zip(bone.minimum, bone.maximum)):
            raise MorphError("Expected asset motion bounds measured around the rest position.")
        if bone.mirror:
            mirror_rest = rest.get(bone.mirror)
            if (not mirror_rest or bone.mirror == name or
                    rest[name][0] * mirror_rest[0] >= 0 or abs(rest[name][0] + mirror_rest[0]) > 0.1):
                raise MorphError("The profile includes an invalid mirror bone.")

    positions = _current_position(trim, rest)
    available = []
    for name, bone in sorted(ranges.items()):
        if allowed_bones is not None and name not in allowed_bones:
            continue
        if name in {"root", "bone-root", "bone_root"} or name.startswith(("wheelfront", "wheelrear", "axle")):
            continue
        lower, upper = bone.minimum, bone.maximum
        if partner := ranges.get(bone.mirror or ""):
            mirrored_min = (-partner.maximum[0], *partner.minimum[1:])
            mirrored_max = (-partner.minimum[0], *partner.maximum[1:])
            lower = tuple(max(a, b) for a, b in zip(lower, mirrored_min))
            upper = tuple(min(a, b) for a, b in zip(upper, mirrored_max))
        axes = tuple((ceil(max(low, -max_movement_cm) * 100), floor(min(high, max_movement_cm) * 100))
                     for low, high in zip(lower, upper))
        if any(low < high for low, high in axes):
            available.append((bone, axes))

    stream = Stream(root, "body-morphs-experimental", attempt)
    modified = {}
    if requested_deltas is not None:
        by_name = {bone.name: axes for bone, axes in available}
        for bone_name, displacement in sorted(requested_deltas.items()):
            if bone_name not in by_name or not _finite_vector(displacement):
                raise MorphError(f"Requested body control {bone_name!r} is not available in this profile.")
            axes = by_name[bone_name]
            ticks = tuple(round(float(value) * 100) for value in displacement)
            if any(tick < axis[0] or tick > axis[1] for tick, axis in zip(ticks, axes)):
                raise MorphError(f"Requested movement exceeds the verified bound for {bone_name!r}.")
            bone = ranges[bone_name]
            for name, delta_ticks in ((bone.name, ticks),
                                      (bone.mirror, (-ticks[0], ticks[1], ticks[2]))):
                if name is None:
                    continue
                absolute = tuple(round(base + tick / 100, 6)
                                 for base, tick in zip(rest[name], delta_ticks))
                if absolute != positions[name]:
                    modified[name] = [round(new - previous, 6)
                                       for new, previous in zip(absolute, positions[name])]
                    positions[name] = absolute
    elif available:
        for _ in range(stream.sample(1, min(max_bones, len(available)), edge)):
            bone, axes = available.pop(stream.integer(0, len(available) - 1))
            if bone.name in modified or bone.mirror in modified:
                continue
            sampled = tuple(stream.sample(low, high, edge) if low < high else 0 for low, high in axes)
            if distinct_tail and bone.name == "rear_length":
                low, high = axes[1]
                # Choose opposite outer halves of verified travel for short and long tails.
                if low < 0 < high:
                    dy = (stream.integer(low, low//2) if stream.integer(0, 1)
                          else stream.integer((high+1)//2, high))
                    sampled = (sampled[0], dy, sampled[2])
            for name, ticks in ((bone.name, sampled), (bone.mirror, (-sampled[0], *sampled[1:]))):
                if name is None:
                    continue
                absolute = tuple(round(base + tick / 100, 6) for base, tick in zip(rest[name], ticks))
                if absolute != positions[name]:
                    modified[name] = [round(new - previous, 6) for new, previous in zip(absolute, positions[name])]
                    positions[name] = absolute

    if modified:
        entries = [(name.encode("utf-8"), Table([(float(i), value) for i, value in enumerate(vector, 1)], 3))
                   for name, vector in sorted(positions.items())]
        trim.set("Bones", Table(entries))
    return {"applied": bool(modified), "profile_sha256": profile.fingerprint, "deltas": modified,
            "modified_bones": sorted(modified), "bones_modified": len(modified)}
