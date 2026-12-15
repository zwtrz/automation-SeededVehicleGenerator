"""Versioned compatibility snapshots and detached, append-only observations."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Literal


class ObservationError(ValueError):
    """A compatibility snapshot or observation is invalid."""


def _canonical(value: dict) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError) as exc:
        raise ObservationError(f"Invalid JSON data: {exc}") from exc


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _properties(pairs: list[tuple]) -> dict:
    properties = {}
    for key, value in pairs:
        if key in properties:
            raise ObservationError(f"Repeated JSON property {key!r}.")
        properties[key] = value
    return properties


@dataclass(frozen=True)
class CompatibilitySnapshot:
    automation_build: str
    catalog_fingerprint: str
    fingerprint: str
    _payload: bytes

    @classmethod
    def create(
        cls, *, automation_build: str, catalog_fingerprint: str, rules: dict
    ) -> "CompatibilitySnapshot":
        if not isinstance(automation_build, str) or not automation_build:
            raise ObservationError("An Automation build identifier is required.")
        if not isinstance(catalog_fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", catalog_fingerprint):
            raise ObservationError("The catalog fingerprint must be a lowercase SHA-256 digest.")
        if not isinstance(rules, dict):
            raise ObservationError("Compatibility rules must be a JSON object.")
        payload = _canonical({
            "schema_version": 1,
            "automation_build": automation_build,
            "catalog_fingerprint": catalog_fingerprint,
            "rules": rules,
        })
        return cls(automation_build, catalog_fingerprint, _digest(payload), payload)

    def to_dict(self) -> dict:
        return {**json.loads(self._payload), "fingerprint": self.fingerprint}


def load_compatibility_snapshot(
    path: Path, *, automation_build: str | None = None, catalog_fingerprint: str | None = None
) -> CompatibilitySnapshot:
    try:
        document = json.loads(Path(path).read_text("utf-8"), object_pairs_hook=_properties)
    except (OSError, ValueError) as exc:
        raise ObservationError(f"Cannot read compatibility snapshot: {exc}") from exc
    fields = {"schema_version", "automation_build", "catalog_fingerprint", "rules", "fingerprint"}
    if not isinstance(document, dict) or set(document) != fields:
        raise ObservationError("Invalid compatibility snapshot envelope.")
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ObservationError("Unsupported compatibility snapshot schema version.")
    snapshot = CompatibilitySnapshot.create(
        automation_build=document["automation_build"],
        catalog_fingerprint=document["catalog_fingerprint"],
        rules=document["rules"],
    )
    if document["fingerprint"] != snapshot.fingerprint:
        raise ObservationError("Compatibility snapshot fingerprint mismatch.")
    if automation_build is not None and snapshot.automation_build != automation_build:
        raise ObservationError("Compatibility snapshot belongs to another Automation build.")
    if catalog_fingerprint is not None and snapshot.catalog_fingerprint != catalog_fingerprint:
        raise ObservationError("Compatibility snapshot belongs to another asset catalog.")
    return snapshot


def write_observation(
    directory: Path,
    *,
    snapshot: CompatibilitySnapshot,
    source: Literal["sqlite", "automation"],
    case_id: str,
    evidence: dict,
) -> Path:
    """Publish a separate immutable record tied to its source snapshot."""
    if source not in ("sqlite", "automation"):
        raise ObservationError("Observation source must be sqlite or automation.")
    if not isinstance(case_id, str) or not case_id or not isinstance(evidence, dict):
        raise ObservationError("An observation needs a case identifier and JSON evidence.")
    document = {
        "schema_version": 1,
        "source": source,
        "case_id": case_id,
        "automation_build": snapshot.automation_build,
        "catalog_fingerprint": snapshot.catalog_fingerprint,
        "snapshot_fingerprint": snapshot.fingerprint,
        "evidence": evidence,
    }
    fingerprint = _digest(_canonical(document))
    content = _canonical({**document, "fingerprint": fingerprint}) + b"\n"
    directory = Path(directory)
    path = directory / f"{source}-{fingerprint}.json"
    staged = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, prefix=".observation-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(staged, path)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ObservationError(f"An incompatible record already exists at {path}.") from None
    except OSError as exc:
        raise ObservationError(f"Cannot publish the compatibility observation: {exc}") from exc
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return path
