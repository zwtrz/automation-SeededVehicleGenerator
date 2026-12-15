"""Compare body vertices and list fixture mesh evidence in real Automation exports."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import dist, isfinite
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from .beam_validation import _archive_members, _ColladaBuilder


_BODY_ID = re.compile(r"[a-z0-9]+_(body\d+)-lib", re.IGNORECASE)
_FIXTURE_ID = re.compile(r"[a-z0-9]+_(efixturetype__eft_.+)-lib", re.IGNORECASE)


def _body_positions(geometry: ET.Element) -> tuple[list[tuple[float, float, float]], str]:
    mesh = geometry.find("{*}mesh")
    if mesh is None:
        raise ValueError("Missing body mesh")
    vertex_input = next((entry for entry in mesh.findall("{*}vertices/{*}input")
                         if entry.get("semantic") == "POSITION"), None)
    if vertex_input is None:
        raise ValueError("Missing body POSITION input")
    source_id = vertex_input.get("source", "").removeprefix("#")
    source = next((entry for entry in mesh.findall("{*}source") if entry.get("id") == source_id), None)
    if source is None:
        raise ValueError("Missing body POSITION source")
    accessor = source.find("{*}technique_common/{*}accessor")
    array = source.find("{*}float_array")
    if (accessor is None or array is None or accessor.get("stride") != "3"
            or accessor.get("offset", "0") != "0" or accessor.get("source") != "#" + array.get("id", "")):
        raise ValueError("Unsupported body POSITION array")
    coordinates = [float(component) for component in (array.text or "").split()]
    if (not coordinates or len(coordinates) != 3 * int(accessor.get("count", "0"))
            or int(array.get("count", "0")) != len(coordinates) or not all(map(isfinite, coordinates))):
        raise ValueError("Invalid body POSITION values")
    indices = sha256()
    for primitive in mesh:
        for index_list in primitive.findall("{*}p"):
            indices.update(" ".join((index_list.text or "").split()).encode("ascii"))
            indices.update(b"\n")
    return list(zip(coordinates[::3], coordinates[1::3], coordinates[2::3], strict=True)), indices.hexdigest()


def _inspect_export(path: Path) -> tuple[dict[str, tuple[list[tuple[float, float, float]], str]], list[str]]:
    bodies, fixtures = {}, []
    with ZipFile(path) as archive:
        for member in _archive_members(archive):
            if not member.filename.casefold().endswith(".dae"):
                continue
            root = ET.fromstring(archive.read(member), parser=ET.XMLParser(target=_ColladaBuilder()))
            for geometry in root.findall(".//{*}geometry"):
                geometry_id = geometry.get("id", "")
                if match := _BODY_ID.fullmatch(geometry_id):
                    name = match[1].casefold()
                    if name in bodies:
                        raise ValueError(f"Duplicate body mesh {name}")
                    bodies[name] = _body_positions(geometry)
                elif match := _FIXTURE_ID.fullmatch(geometry_id):
                    fixtures.append(match[1].casefold())
    if not bodies:
        raise ValueError(f"No supported Automation body mesh in {path}")
    return bodies, sorted(fixtures)


def _rounded_vertices(vertices: list[tuple[float, float, float]]) -> Counter:
    return Counter(tuple(round(component, 6) for component in vertex) for vertex in vertices)


def compare_export_geometry(control: Path, candidate: Path) -> dict:
    """Compare local Collada positions within the exporter’s coordinate system."""
    before, fixtures_before = _inspect_export(control)
    after, fixtures_after = _inspect_export(candidate)
    comparisons = {}
    for name in sorted(before.keys() & after.keys()):
        original, old_topology = before[name]
        changed, new_topology = after[name]
        same_layout = len(original) == len(changed) and old_topology == new_topology
        old_points, new_points = _rounded_vertices(original), _rounded_vertices(changed)
        comparisons[name] = {
            "control_vertex_count": len(original), "candidate_vertex_count": len(changed),
            "same_index_layout": same_layout, "same_rounded_position_multiset": old_points == new_points,
            "removed_positions": (old_points - new_points).total(),
            "added_positions": (new_points - old_points).total(),
            "max_indexed_distance": max(map(dist, original, changed)) if same_layout else None,
        }
    return {"matched_bodies": comparisons, "removed_bodies": sorted(before.keys() - after.keys()),
            "added_bodies": sorted(after.keys() - before.keys()),
            "control_fixture_meshes": fixtures_before, "candidate_fixture_meshes": fixtures_after}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare_export_geometry(args.control, args.candidate), indent=2))


if __name__ == "__main__":
    main()
