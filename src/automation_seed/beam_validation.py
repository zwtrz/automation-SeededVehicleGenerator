"""Read-only static checks for single-vehicle BeamNG export archives."""

from dataclasses import asdict, dataclass
import hashlib
import json
import lzma
import math
from pathlib import Path
import posixpath
import re
from typing import Iterator
import xml.etree.ElementTree as ET
import zipfile
import zlib


_MAX_MEMBERS = 4096
_MAX_MEMBER_BYTES = 128 * 1024**2
_MAX_ARCHIVE_CONTENT_BYTES = 1024**3
_MAX_METADATA_BYTES = 16 * 1024**2
_PRIMITIVES = {"lines", "linestrips", "polygons", "polylist", "triangles", "trifans", "tristrips"}
_TEXTURES = {".dds", ".png", ".jpg", ".jpeg", ".tga"}
_TOKEN = re.compile(
    r'(?P<skip>\s+|//[^\r\n]*|/\*[\s\S]*?\*/)'
    r'|(?P<string>"(?:[^"\\\x00-\x1f]|\\.)*")'
    r'|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
    r'|(?P<literal>true|false|null)|(?P<punct>[{}\[\]:,])'
)


@dataclass(frozen=True)
class BeamExportReport:
    valid: bool
    model: str | None
    sha256: str | None
    members: int
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    ev_plan: dict | None = None

    def to_dict(self) -> dict:
        result = asdict(self)
        if self.ev_plan is None:
            result.pop("ev_plan")
        return result


def _tokens(text: str) -> Iterator[tuple[str, str]]:
    position = 0
    while position < len(text):
        token = _TOKEN.match(text, position)
        if token is None:
            raise ValueError(f"invalid JBeam token at character {position + 1}")
        kind = token.lastgroup
        if kind != "skip":
            yield kind, token[0]
        position = token.end()


class _JBeamParser:
    def __init__(self, data: bytes, *, jbeam: bool = False):
        self.tokens = _tokens(data.decode("utf-8-sig"))
        self.current = next(self.tokens, ("end", ""))
        self.repeated_properties = 0
        self.redundant_commas = 0
        self.jbeam = jbeam

    def separators(self) -> None:
        if self.accept(",") and self.jbeam:
            while self.accept(","):
                self.redundant_commas += 1

    def accept(self, punctuation: str) -> bool:
        if self.current != ("punct", punctuation):
            return False
        self.advance()
        return True

    def advance(self) -> tuple[str, str]:
        token = self.current
        self.current = next(self.tokens, ("end", ""))
        return token

    def value(self, depth: int = 0):
        if depth > 64:
            raise ValueError("JBeam nesting exceeds 64 levels")
        if self.accept("{"):
            result = {}
            while not self.accept("}"):
                kind, quoted = self.advance()
                if kind != "string" or not self.accept(":"):
                    raise ValueError("expected a quoted JBeam property and colon")
                key = json.loads(quoted)
                if key in result:
                    self.repeated_properties += 1
                result[key] = self.value(depth + 1)
                self.separators()
            return result
        if self.accept("["):
            result = []
            while not self.accept("]"):
                result.append(self.value(depth + 1))
                self.separators()
            return result
        kind, text = self.advance()
        if kind in {"string", "literal"}:
            return json.loads(text)
        if kind == "number":
            # BeamNG stores JBeam numeric values as floating point.
            result = float(text)
            if not math.isfinite(result):
                raise ValueError("nonfinite JBeam number")
            return result
        raise ValueError("expected a JBeam value")

    def object(self) -> dict:
        result = self.value()
        self.separators()
        if not isinstance(result, dict) or self.current[0] != "end":
            raise ValueError("expected one JBeam object")
        return result


class _ColladaBuilder(ET.TreeBuilder):
    def doctype(self, name, public_id, system_id):
        raise ValueError("Collada document type declarations are unsupported")


def _collada_meshes(data: bytes) -> set[str]:
    root = ET.fromstring(data, parser=ET.XMLParser(target=_ColladaBuilder()))
    if root.tag.rsplit("}", 1)[-1] != "COLLADA":
        raise ValueError("expected a COLLADA document")
    names = set()
    has_geometry = False
    for geometry in root.findall(".//{*}geometry"):
        mesh = geometry.find("{*}mesh")
        if mesh is not None and any(
            item.tag.rsplit("}", 1)[-1] in _PRIMITIVES
            and int(item.get("count", "0")) > 0
            for item in mesh
        ):
            has_geometry = True
            names.update(geometry.get(key) for key in ("id", "name") if geometry.get(key))
    if not has_geometry:
        raise ValueError("Collada document contains no mesh geometry")
    for node in root.findall(".//{*}node"):
        if node.find("{*}instance_geometry") is not None:
            names.update(node.get(key) for key in ("id", "name") if node.get(key))
    return names


def _archive_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > _MAX_MEMBERS:
        raise ValueError("ZIP member count exceeds the validation limit")
    paths = set()
    size = 0
    for entry in members:
        name = entry.orig_filename.rstrip("/")
        parts = name.split("/")
        if (
            any(part in {"", ".", ".."} for part in parts)
            or any(char in name for char in ("\\", ":", "\x00"))
        ):
            raise ValueError(f"unsafe ZIP member path {entry.orig_filename!r}")
        if name.casefold() in paths:
            raise ValueError(f"repeated ZIP member path {name!r}")
        paths.add(name.casefold())
        if entry.flag_bits & 1 or (entry.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError(f"encrypted or symbolic-link ZIP member {name!r}")
        size += entry.file_size
        if entry.file_size > _MAX_MEMBER_BYTES or size > _MAX_ARCHIVE_CONTENT_BYTES:
            raise ValueError("uncompressed ZIP size exceeds the validation limit")
    return [entry for entry in members if not entry.is_dir()]


def _table_rows(parts: dict, section: str) -> Iterator[list]:
    for part in parts.values():
        table = part.get(section)
        if isinstance(table, list):
            yield from (row for row in table[1:] if isinstance(row, list) and row)


def _strings(data) -> Iterator[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for item in data.values():
            yield from _strings(item)
    elif isinstance(data, list):
        for item in data:
            yield from _strings(item)


def _local_texture_refs(document: dict, material_path: str) -> Iterator[str]:
    model_root = "/".join(material_path.split("/")[:2]).casefold() + "/"
    parent = posixpath.dirname(material_path)
    for value in _strings(document):
        path = value.replace("\\", "/")
        if posixpath.splitext(path)[1].casefold() not in _TEXTURES:
            continue
        if path.startswith(("/", "vehicles/", "art/")):
            resolved = posixpath.normpath(path.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join(parent, path))
        if resolved.casefold().startswith(model_root):
            yield resolved


def _validate_vehicle(
    archive: zipfile.ZipFile, entries: list[zipfile.ZipInfo], warnings: list[str]
) -> dict | None:
    parts = {}
    ev_configs = {}
    configs = {}
    default_pc = None
    meshes = set()
    texture_refs = set()
    dae_count = 0
    has_compiled_mesh = False
    for entry in entries:
        suffix = Path(entry.filename).suffix.lower()
        try:
            if suffix in {".jbeam", ".pc", ".json"}:
                if entry.file_size > _MAX_METADATA_BYTES:
                    raise ValueError("JBeam or JSON size exceeds the validation limit")
                parser = _JBeamParser(archive.read(entry), jbeam=suffix == ".jbeam")
                document = parser.object()
                if parser.repeated_properties:
                    warnings.append(
                        f"{entry.filename} repeats {parser.repeated_properties} property name(s)."
                    )
                if parser.redundant_commas:
                    warnings.append(f"{entry.filename} contains {parser.redundant_commas} redundant JBeam commas.")
                if suffix == ".jbeam":
                    if any(not isinstance(part, dict) for part in document.values()):
                        raise ValueError("JBeam part definition is not an object")
                    if parts.keys() & document.keys():
                        raise ValueError("repeated part definition across JBeam files")
                    parts.update(document)
                elif suffix == ".pc":
                    configs[Path(entry.filename).stem] = document
                elif Path(entry.filename).name == "info.json":
                    default_pc = document.get("default_pc")
                elif "automation_seed_bev" in document:
                    ev_configs[Path(entry.filename).stem] = document["automation_seed_bev"]
                elif entry.filename.lower().endswith(".materials.json"):
                    texture_refs.update(_local_texture_refs(document, entry.filename))
            elif suffix == ".dae":
                meshes.update(_collada_meshes(archive.read(entry)))
                dae_count += 1
            elif suffix == ".cdae":
                has_compiled_mesh = has_compiled_mesh or entry.file_size > 0
        except (ValueError, UnicodeError, ET.ParseError) as problem:
            raise ValueError(f"{entry.filename}: {problem}") from problem

    if not any(part.get("slotType") == "main" for part in parts.values()):
        raise ValueError("vehicle JBeam has no main part")
    for section in ("nodes", "beams"):
        if not any(_table_rows(parts, section)):
            raise ValueError(f"vehicle JBeam has no {section} rows")
    engines = {"camsoEngine", "combustionEngine", "electricMotor"}
    if not any(isinstance(row[0], str) and row[0] in engines
               for row in _table_rows(parts, "powertrain")):
        raise ValueError("vehicle JBeam has no engine or motor device")

    ev_plan = None
    if ev_configs:
        from .ev import verify_bev
        try:
            ev_plan = ev_configs["info_" + default_pc]
            pc = configs[default_pc]
            axle = ev_plan["drivetrain"][0]
            active = verify_bev(parts, pc, axle)
            pack = active[pc["parts"]["Camso_FuelTank"]]["mainBattery"]
            motor = active[pc["parts"]["Camso_ElectricMotor_" + axle]][{"F": "frontMotor", "R": "rearMotor"}[axle]]
            if not (ev_plan["revision"] == "camso-bev-v1"
                    and motor["energyStorage"] == "mainBattery"
                    and motor["maxRPM"] == ev_plan["max_rpm"]
                    and pack["batteryCapacity"] == ev_plan["battery_kwh"]
                    and 0 < pc["vars"]["$charge"] <= pack["batteryCapacity"]):
                raise ValueError("Invalid BEV capacity or motor")
        except (KeyError, TypeError, AttributeError, IndexError) as problem:
            raise ValueError(f"Invalid default BEV parts: {problem}") from problem

    if not dae_count and not has_compiled_mesh:
        raise ValueError("vehicle archive has no Collada or compiled Collada mesh")
    bundled = {entry.filename.casefold() for entry in entries}
    for name in sorted(texture_refs):
        path = name.casefold()
        # BeamNG can ship a compiled DDS for a material that refers to a PNG.
        compiled = posixpath.splitext(path)[0] + ".dds"
        if path not in bundled and not (path.endswith(".png") and compiled in bundled):
            raise ValueError(f"material references a missing model texture {name!r}")
    if has_compiled_mesh:
        warnings.append("Compiled Collada mesh content requires game validation.")
    if meshes:
        referenced = {
            row[0] for row in _table_rows(parts, "flexbodies") if isinstance(row[0], str)
        }
        unresolved = sorted(referenced - meshes)
        if unresolved:
            warnings.append(
                f"{len(unresolved)} flexbody mesh name(s) were not resolved within the "
                "model directory. These can come from shared BeamNG assets or slot expressions."
            )
    return ev_plan


def validate_beamng_export(
    path: Path | str, *, expected_model: str | None = None
) -> BeamExportReport:
    """Check package structure, CRCs, and essential assets without running or extracting it."""
    model = None
    member_count = 0
    warnings = []
    try:
        with Path(path).open("rb") as source, zipfile.ZipFile(source) as archive:
            members = _archive_members(archive)
            member_count = len(members)
            groups: dict[str, list[zipfile.ZipInfo]] = {}
            models = set()
            for entry in members:
                pieces = entry.filename.split("/")
                if len(pieces) >= 3 and pieces[0] == "vehicles":
                    groups.setdefault(pieces[1], []).append(entry)
                    if pieces[-1].lower().endswith(".jbeam") and pieces[1] != "common":
                        models.add(pieces[1])
            if expected_model is None and len(models) == 1:
                model = models.pop()
            elif expected_model is not None and expected_model in models:
                model = expected_model
            else:
                raise ValueError("ZIP does not contain exactly one identifiable requested vehicle model")
            corrupt = archive.testzip()
            if corrupt is not None:
                raise ValueError(f"ZIP CRC mismatch in {corrupt!r}")
            ev_plan = _validate_vehicle(archive, groups[model], warnings)
            source.seek(0)
            digest = hashlib.file_digest(source, "sha256").hexdigest()
    except (
        OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile,
        EOFError, zlib.error, lzma.LZMAError,
    ) as problem:
        return BeamExportReport(False, model, None, member_count, (str(problem),), tuple(warnings))
    return BeamExportReport(True, model, digest, member_count, warnings=tuple(warnings), ev_plan=ev_plan)
