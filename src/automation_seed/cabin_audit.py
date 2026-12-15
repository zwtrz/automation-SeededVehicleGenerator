"""Offline, mesh-backed seat support diagnostics for exported BeamNG cars."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import cos, floor, isfinite, radians, sin, sqrt
import json
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

Point = tuple[float, float, float]
Triangle = tuple[Point, Point, Point]
Matrix4 = tuple[float, ...]
_IDENTITY_MATRIX: Matrix4 = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


@dataclass(frozen=True)
class Frame:
    """JBeam flexbody transform. Position is metres, rotation is degrees."""

    pos: Point
    rot: Point
    scale: Point


def _rotate_zxy(point: Point, rot: Point) -> Point:
    """Apply the intrinsic +Z, +X, +Y flexbody Euler convention."""
    x, y, z = point
    rz, rx, ry = (radians(v) for v in (rot[2], rot[0], rot[1]))
    x, z = cos(ry) * x + sin(ry) * z, -sin(ry) * x + cos(ry) * z
    y, z = cos(rx) * y - sin(rx) * z, sin(rx) * y + cos(rx) * z
    x, y = cos(rz) * x - sin(rz) * y, sin(rz) * x + cos(rz) * y
    return x, y, z


def _inverse_rotate_zxy(point: Point, rot: Point) -> Point:
    x,y,z = point
    rz,rx,ry = (radians(v) for v in (rot[2],rot[0],rot[1]))
    x,y = cos(rz)*x+sin(rz)*y, -sin(rz)*x+cos(rz)*y
    y,z = cos(rx)*y+sin(rx)*z, -sin(rx)*y+cos(rx)*z
    x,z = cos(ry)*x-sin(ry)*z, sin(ry)*x+cos(ry)*z
    return x,y,z


def transform_point(point_cm: Point, source: Frame, target: Frame) -> Point:
    """Map a source-frame DAE centimetre point into a target-frame DAE cm."""
    scaled = tuple(point_cm[i] * 0.01 * source.scale[i] for i in range(3))
    rotated = _rotate_zxy(scaled, source.rot)
    world = tuple(source.pos[i] + rotated[i] for i in range(3))
    relative = tuple(world[i] - target.pos[i] for i in range(3))
    local = _inverse_rotate_zxy(relative, target.rot)
    return tuple(local[i] / target.scale[i] * 100 for i in range(3))


def frame_from_jbeam(main: str, part: str) -> Frame:
    for line in main.splitlines():
        if f'_{part}"' not in line or '"pos"' not in line:
            continue
        raw = line[line.index("{"):]
        obj, _ = json.JSONDecoder().raw_decode(raw)
        vec = lambda name, default: tuple(float(obj.get(name, {}).get(k, default)) for k in "xyz")
        return Frame(vec("pos", 0.0), vec("rot", 0.0), vec("scale", 1.0))
    raise ValueError(f"Missing JBeam flexbody transform for {part}")


def _scene_transform(dae: str, part: str) -> Matrix4:
    return _scene_node_transform(ET.fromstring(dae), part)


def _scene_node_transform(root, part: str) -> Matrix4:
    """Reuse one parsed vehicle document for multiple flexbody transforms."""
    parent = {child: element for element in root.iter() for child in element}
    scenes = root.findall(".//{*}scene/{*}instance_visual_scene")
    active_scene_id = scenes[0].get("url", "")[1:] if scenes else None
    search_root = next((element for element in root.findall(".//{*}visual_scene")
                        if element.get("id") == active_scene_id), root) if active_scene_id else root
    node = next((element for element in search_root.findall(".//{*}node")
                 if (element.get("id") or "").endswith(f"_{part}")), None)
    if node is None:
        raise ValueError(f"Missing COLLADA scene node for {part}")
    chain = []
    current = node
    while current is not None:
        if current.tag.rsplit("}", 1)[-1] == "node":
            local_transform = _IDENTITY_MATRIX
            has_transform = False
            for transform in current:
                kind = transform.tag.rsplit("}", 1)[-1]
                if kind in {"matrix", "translate", "rotate", "scale", "lookat", "skew"}:
                    local_transform = _multiply_matrices(
                        local_transform, _scene_element_transform(transform, part)
                    )
                    has_transform = True
            if has_transform:
                chain.append(local_transform)
        current = parent.get(current)
    # COLLADA serializes matrix values row-major and uses column vectors.
    # Applying child-local then parent-local transforms gives parent * child * point.
    result = _IDENTITY_MATRIX
    for matrix in reversed(chain):
        result = _multiply_matrices(result, matrix)
    _inverse_affine(result, part=part)
    return result


def _scene_element_transform(element, part: str) -> Matrix4:
    """Parse a supported COLLADA transform element as a row-major 4x4 matrix."""
    kind = element.tag.rsplit("}", 1)[-1]
    try:
        values = tuple(map(float, (element.text or "").split()))
    except ValueError as exc:
        raise ValueError(f"COLLADA scene transform {kind} for {part} contains invalid numbers") from exc
    if not all(map(isfinite, values)):
        raise ValueError(f"COLLADA scene transform {kind} for {part} contains a nonfinite value")

    if kind == "matrix":
        if len(values) != 16:
            raise ValueError(f"COLLADA scene matrix for {part} must contain 16 values")
        if any(abs(values[i] - expected) > 1e-7 for i, expected in
               ((12, 0), (13, 0), (14, 0), (15, 1))):
            raise ValueError(f"COLLADA scene matrix for {part} must be affine")
        return values
    if kind == "translate":
        if len(values) != 3:
            raise ValueError(f"COLLADA scene translate for {part} must contain 3 values")
        x, y, z = values
        return (1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z, 0, 0, 0, 1)
    if kind == "scale":
        if len(values) != 3:
            raise ValueError(f"COLLADA scene scale for {part} must contain 3 values")
        x, y, z = values
        return (x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1)
    if kind == "rotate":
        if len(values) != 4:
            raise ValueError(f"COLLADA scene rotate for {part} must contain axis XYZ and angle")
        x, y, z, degrees = values
        length = sqrt(x*x + y*y + z*z)
        if length < 1e-12:
            raise ValueError(f"COLLADA scene rotate for {part} has a zero-length axis")
        x, y, z = x/length, y/length, z/length
        angle = radians(degrees)
        c, s, t = cos(angle), sin(angle), 1.0-cos(angle)
        return (
            t*x*x+c, t*x*y-s*z, t*x*z+s*y, 0,
            t*x*y+s*z, t*y*y+c, t*y*z-s*x, 0,
            t*x*z-s*y, t*y*z+s*x, t*z*z+c, 0,
            0, 0, 0, 1,
        )
    raise ValueError(f"Unsupported COLLADA scene transform {kind} for {part}")


def _multiply_matrices(left: Matrix4, right: Matrix4) -> Matrix4:
    return tuple(sum(left[row * 4 + k] * right[k * 4 + col] for k in range(4))
                 for row in range(4) for col in range(4))


def _inverse_affine(matrix: Matrix4, *, part: str = "body0") -> Matrix4:
    a, b, c = matrix[0], matrix[1], matrix[2]
    d, e, f = matrix[4], matrix[5], matrix[6]
    g, h, i = matrix[8], matrix[9], matrix[10]
    det = a*(e*i-f*h) - b*(d*i-f*g) + c*(d*h-e*g)
    if abs(det) < 1e-12:
        raise ValueError(f"COLLADA {part} scene transform is singular")
    inv3 = ((e*i-f*h)/det, (c*h-b*i)/det, (b*f-c*e)/det,
            (f*g-d*i)/det, (a*i-c*g)/det, (c*d-a*f)/det,
            (d*h-e*g)/det, (b*g-a*h)/det, (a*e-b*d)/det)
    tx, ty, tz = matrix[3], matrix[7], matrix[11]
    it = tuple(-sum(inv3[row*3+col] * (tx, ty, tz)[col] for col in range(3))
               for row in range(3))
    return (inv3[0], inv3[1], inv3[2], it[0],
            inv3[3], inv3[4], inv3[5], it[1],
            inv3[6], inv3[7], inv3[8], it[2],
            0, 0, 0, 1)


def _apply_matrix(point: Point, matrix: Matrix4) -> Point:
    x, y, z = point
    return (matrix[0]*x + matrix[1]*y + matrix[2]*z + matrix[3],
            matrix[4]*x + matrix[5]*y + matrix[6]*z + matrix[7],
            matrix[8]*x + matrix[9]*y + matrix[10]*z + matrix[11])


def geometry_groups(dae: str, part: str, *, node_transform: Matrix4 | None = None) -> list[tuple[str, list[Triangle]]]:
    block = None
    for match in re.finditer(r'<geometry\b([^>]*)>(.*?)</geometry>', dae, re.S):
        if re.search(rf'_{re.escape(part)}-POSITION(?:-|\")', match.group(2)[:500]):
            block = match.group(2)
            break
    if block is None:
        raise ValueError(f"Missing DAE geometry for {part}")
    source = re.search(r'<source\b[^>]*id="[^"]*POSITION"[^>]*>.*?<float_array\b[^>]*>(.*?)</float_array>',
                       block, re.S)
    if source is None:
        raise ValueError(f"Missing POSITION array for {part}")
    values = list(map(float, source.group(1).split()))
    if len(values) % 3:
        raise ValueError("Position array is not XYZ triples")
    points = list(zip(values[::3], values[1::3], values[2::3]))
    groups = []
    for match in re.finditer(r'<triangles\b([^>]*)>(.*?)</triangles>', block, re.S):
        tag, body = match.group(1), match.group(2)
        material = re.search(r'\bmaterial="([^"]+)"', tag)
        p = re.search(r'<p>(.*?)</p>', body, re.S)
        if p is None:
            continue
        inputs = [dict(re.findall(r'(\w+)="([^"]+)"', item))
                  for item in re.findall(r'<input\b([^>]*)>', body)]
        stride = max((int(item.get("offset", 0)) for item in inputs), default=0) + 1
        vertex_offset = next((int(item["offset"]) for item in inputs
                              if item.get("semantic") == "VERTEX"), 0)
        indices = list(map(int, p.group(1).split()))
        if len(indices) % (stride * 3):
            raise ValueError("COLLADA triangle index count is malformed")
        triangles = []
        for i in range(0, len(indices), stride * 3):
            ids = (indices[i + vertex_offset], indices[i + stride + vertex_offset],
                   indices[i + 2 * stride + vertex_offset])
            triangle = tuple(points[j] for j in ids)
            if node_transform is not None:
                triangle = tuple(_apply_matrix(point, node_transform) for point in triangle)
            triangles.append(triangle)
        groups.append((material.group(1) if material else "", triangles))
    return groups


class VerticalIndex:
    """Small XY grid index for vertical triangle intersections."""

    def __init__(self, triangles, cell_cm=20.0):
        self.cell = cell_cm
        self.bins = defaultdict(list)
        self.triangles = []
        for material, points in triangles:
            a, b, c = points
            det = (b[0]-a[0])*(c[1]-a[1]) - (c[0]-a[0])*(b[1]-a[1])
            if abs(det) < 1e-6:
                continue
            item = (a, b, c, material)
            idx = len(self.triangles)
            self.triangles.append(item)
            xmin, xmax = min(a[0],b[0],c[0]), max(a[0],b[0],c[0])
            ymin, ymax = min(a[1],b[1],c[1]), max(a[1],b[1],c[1])
            for gx in range(floor(xmin/cell_cm), floor(xmax/cell_cm)+1):
                for gy in range(floor(ymin/cell_cm), floor(ymax/cell_cm)+1):
                    self.bins[(gx,gy)].append(idx)

    def hits(self, x, y):
        rows = []
        for idx in self.bins.get((floor(x/self.cell), floor(y/self.cell)), ()):
            a,b,c,material = self.triangles[idx]
            det = (b[0]-a[0])*(c[1]-a[1]) - (c[0]-a[0])*(b[1]-a[1])
            u = ((x-a[0])*(c[1]-a[1]) - (y-a[1])*(c[0]-a[0])) / det
            v = ((y-a[1])*(b[0]-a[0]) - (x-a[0])*(b[1]-a[1])) / det
            if min(u,v,1-u-v) >= -1e-7:
                z = a[2] + u*(b[2]-a[2]) + v*(c[2]-a[2])
                rows.append((round(z, 3), idx, material))
        rows.sort()
        unique = []
        for hit in rows:
            if unique and abs(hit[0]-unique[-1][0]) < 0.05:
                continue
            unique.append(hit)
        return unique


def _material_kind(material: str) -> str:
    text = material.casefold()
    if any(token in text for token in ("alcantara", "leather", "cloth", "blackplastic_002")):
        return "seat_or_upholstery"
    if any(token in text for token in ("chassis_steel", "frame", "floor")):
        return "structure"
    return "other"


def _inside(point, lo, hi, pad=1.0):
    return all(lo[i]-pad <= point[i] <= hi[i]+pad for i in range(3))


def _seat_groups(groups, lo, hi, *, legacy_sampling=False):
    tokens = ("cloth", "leather", "alcantara", "blackplastic_002")
    candidates = []
    for material, triangles in groups:
        if not any(token in material.casefold() for token in tokens):
            continue
        inside = [tri for tri in triangles if _inside(tuple(sum(p[i] for p in tri)/3 for i in range(3)), lo, hi)]
        # A carpet panel can share an upholstery material and have many
        # triangle centroids inside the seat box. Its vertices belong to
        # the floor and must not move with the seat during a fit search.
        if len(inside) >= 20:
            heights = [p[2] for tri in inside for p in tri]
            if (not legacy_sampling and max(heights) - min(heights) < .05 and max(heights) <= lo[2]+2
                    and any(not _inside(p, lo, hi, 3.) for tri in inside for p in tri)):
                continue
            candidates.append((len(inside), material, inside))
    candidates.sort(key=lambda row: (-row[0], row[1]))
    return candidates[:6]


def _support_samples(candidate_groups, lo, hi, cell=5.0):
    # Use vertices on the actual lowest mesh surface, rather than empty AABB cells.
    points = {}
    for _, material, triangles in candidate_groups:
        for tri in triangles:
            for p in tri:
                if p[2] > lo[2] + 2.0 or not _inside(p,lo,hi,2.0):
                    continue
                key = (round(p[0]/cell), round(p[1]/cell))
                if key not in points or p[2] < points[key][2]:
                    points[key] = p
    if len(points) < 5:
        # Sparse or rounded meshes receive a lower-confidence wider band.
        for _, _, triangles in candidate_groups:
            for tri in triangles:
                for p in tri:
                    if p[2] > lo[2] + 5.0 or not _inside(p,lo,hi,2.0):
                        continue
                    key=(round(p[0]/cell),round(p[1]/cell))
                    if key not in points or p[2] < points[key][2]: points[key]=p
    return sorted(points.values())


def fit_sensitivity(samples, chassis_index, bbox, *, cabin_width_cm=None,
                    headroom_min_cm=None, max_outward_cm=8.0,
                    min_vertical_cm=-16.0, max_vertical_cm=4.0):
    """Evaluate a small deterministic translation grid without mutating a candidate."""
    if min_vertical_cm > max_vertical_cm:
        raise ValueError("min_vertical_cm must not exceed max_vertical_cm")
    lo, hi = bbox
    center_x = (lo[0] + hi[0]) * 0.5
    outward = 1.0 if center_x >= 0 else -1.0
    result = []
    for lateral_cm in range(0, int(max_outward_cm) + 1, 2):
        dx = outward * lateral_cm
        if cabin_width_cm and max(abs(lo[0] + dx), abs(hi[0] + dx)) > cabin_width_cm * 0.5 - 1.0:
            continue
        center_limit = max(12.0, abs(center_x + dx) - 6.0)
        for vertical_cm in range(int(min_vertical_cm), int(max_vertical_cm) + 1):
            gaps = []
            tunnel_points = set()
            for x, y, z in samples:
                x2, z2 = x + dx, z + vertical_cm
                hits = [h for h in chassis_index.hits(x2, y)
                        if _material_kind(h[2]) != "seat_or_upholstery"]
                below = [h for h in hits if h[0] <= z2 + 3.0]
                if below:
                    hit = max(below, key=lambda h: h[0])
                    gaps.append(z2 - hit[0])
                if any(h[0] > z2 + 8.0 and abs(x2) < center_limit and
                       _material_kind(h[2]) == "structure" for h in hits):
                    tunnel_points.add((round(x2, 1), round(y, 1)))
            if not gaps:
                continue
            ordered = sorted(gaps)
            quantile = lambda p: round(ordered[min(len(ordered)-1, round((len(ordered)-1)*p))], 2)
            min_gap = round(ordered[0], 2)
            headroom = None if headroom_min_cm is None else round(headroom_min_cm - vertical_cm, 2)
            feasible = (min_gap >= -2.0 and quantile(.5) <= 4.0 and not tunnel_points and
                        (headroom is None or headroom >= 10.0))
            result.append({
                "dx_outward_cm": round(dx, 2), "dz_up_cm": float(vertical_cm),
                "support_coverage": len(gaps), "support_gap_cm": {
                    "p10": quantile(.1), "median": quantile(.5), "p90": quantile(.9),
                    "min": min_gap, "max": round(ordered[-1], 2)},
                "centerline_structure_samples": len(tunnel_points),
                "headroom_min_cm": headroom, "passes_local_contact_checks": feasible,
                "unvalidated_constraints": ["steering-wheel alignment", "door and console clearance",
                                             "rendered seating pose"],
                "displacement_cm": round((dx*dx + vertical_cm*vertical_cm) ** .5, 3),
            })
    result.sort(key=lambda item: (not item["passes_local_contact_checks"],
                                  item["centerline_structure_samples"],
                                  max(0.0, -2.0 - item["support_gap_cm"]["min"]),
                                  -item["support_coverage"],
                                  abs(item["support_gap_cm"]["median"] - 1.0),
                                  item["displacement_cm"],
                                  item["dx_outward_cm"], item["dz_up_cm"]))
    return result


def _roof_hits(roof, x, y, beltline):
    return [h[0] for h in roof.hits(x,y) if h[0] > beltline]


def support_profile(body_uid, seats):
    """Compress measured grids into matching front pairs and centered rear poses."""
    result = []
    roles = {s["role"]:s for s in seats}
    for name in ("driver_seat", "rear_seat"):
        seat = roles.get(name)
        if not seat:
            continue
        x,y,z = seat["pivot_cm"]
        pair = [seat]
        if name == "driver_seat":
            other = roles.get("passenger_seat")
            if not other or other["asset_uid"] != seat["asset_uid"] or other["pivot_cm"] != [-x,y,z]:
                continue
            pair.append(other)
        elif seat["obstacle_classes"]["other_elevated_structure"]:
            continue
        grids = [{(abs(r["dx_outward_cm"]),r["dz_up_cm"]): r for r in s["fit_sensitivity"]
                  if r["headroom_min_cm"] is not None and not r["centerline_structure_samples"]}
                 for s in pair]
        candidates = []
        for dx,dz in sorted(set.intersection(*(set(g) for g in grids))):
            if name == "rear_seat" and dx:
                continue
            rows = [g[dx,dz] for g in grids]
            candidates.append([dx,dz,min(r["support_gap_cm"]["min"] for r in rows),
                               max(abs(r["support_gap_cm"]["median"]) for r in rows),
                               min(r["support_coverage"]/s["support_samples"] for r,s in zip(rows,pair)),
                               min(r["headroom_min_cm"] for r in rows)])
        if candidates:
            result.append(dict(body=body_uid, asset=seat["asset_uid"], role=name,
                               pivot=[abs(x),y,z], rows=candidates))
    return result


def _load_geometry(archive):
    with ZipFile(archive) as z:
        dae_name = next(n for n in z.namelist() if n.endswith("_bodymesh.dae"))
        dae = z.read(dae_name).decode()
        main = None
        for name in z.namelist():
            if not name.endswith(".jbeam"):
                continue
            text = z.read(name).decode(errors="replace")
            if '_body0"' in text and '_chassis1"' in text:
                main = text
                break
        if main is None:
            raise ValueError("Missing shared body0/chassis1 JBeam definition")
    if 'meter = "0.010000"' not in dae or '<up_axis>Z_UP</up_axis>' not in dae:
        raise ValueError("Unsupported COLLADA unit or up axis")
    body_scene_transform = _scene_transform(dae, "body0")
    chassis_scene_transform = _scene_transform(dae, "chassis1")
    # Placement bounds and beltline are expressed in body0 local coordinates.
    # Convert chassis scene coordinates into that same local frame before the
    # established JBeam chassis1 -> body0 conversion.
    chassis_relative_scene_transform = _multiply_matrices(
        _inverse_affine(body_scene_transform), chassis_scene_transform)
    body_frame, chassis_frame = frame_from_jbeam(main,"body0"), frame_from_jbeam(main,"chassis1")
    body_groups = geometry_groups(dae,"body0")
    chassis_groups = geometry_groups(dae,"chassis1",node_transform=chassis_relative_scene_transform)
    chassis_common = [(material, tuple(transform_point(point,chassis_frame,body_frame) for point in tri))
                      for material,triangles in chassis_groups for tri in triangles]
    chassis_index = VerticalIndex(chassis_common)
    return body_frame, chassis_frame, body_groups, chassis_index


def search_front_pair(archive, interior, *, floor_material=None, legacy_sampling=False):
    """Offline candidate for a reviewed profile. No automatic promotion into generation."""
    from .cabin_search import paired_search
    _, _, groups, chassis = _load_geometry(archive)
    return paired_search(interior, groups, chassis, floor_material=floor_material,
                         legacy_sampling=legacy_sampling)


def measure(archive, interior, *, full_grid=False, min_vertical_cm=-16.0,
            max_vertical_cm=4.0, max_outward_cm=8.0):
    body_frame, chassis_frame, body_groups, chassis_index = _load_geometry(archive)
    seat_index_cache = {}
    for material,triangles in body_groups:
        if "carpaint" in material.casefold():
            seat_index_cache["roof"] = VerticalIndex([(material,tri) for tri in triangles])
            break
    roof = seat_index_cache.get("roof")
    if roof is None:
        raise ValueError("No body shell material available for roof clearance")
    results = []
    for seat in interior.get("placements", ()):
        if "seat" not in seat.get("role", ""):
            continue
        lo,hi = seat["bbox_min"],seat["bbox_max"]
        candidates = _seat_groups(body_groups,lo,hi)
        seat_triangles = [(material,tri) for _,material,tris in candidates for tri in tris]
        samples = _support_samples(candidates,lo,hi)
        cabin_width = interior.get("cabin", {}).get("width_cm")
        floors, obstacles = [], []
        seat_center_x = (lo[0] + hi[0]) * 0.5
        inboard_limit = max(12.0, abs(seat_center_x) - 6.0)
        for x,y,z in samples:
            hits = chassis_index.hits(x,y)
            below = [h for h in hits if h[0] <= z+3.0
                     and _material_kind(h[2]) != "seat_or_upholstery"]
            floor_hit = max(below,key=lambda h:h[0]) if below else None
            if floor_hit:
                floors.append((z-floor_hit[0],x,y,z,floor_hit[0],floor_hit[2]))
            obstacles.extend((h[0]-z,x,y,z,h[2],
                              "seat_mesh_or_upholstery" if _material_kind(h[2]) == "seat_or_upholstery"
                              else "centerline_structure" if abs(x) < inboard_limit
                              else "other_elevated_structure")
                             for h in hits if h[0] > z+8.0)
        roof_clearances = []
        for _,tri in seat_triangles:
            p = tuple(sum(v[i] for v in tri)/3 for i in range(3))
            if p[2] < interior.get("cabin",{}).get("beltline_z",0):
                continue
            roof_z = _roof_hits(roof,p[0],p[1],interior.get("cabin",{}).get("beltline_z",0))
            if roof_z:
                roof_clearances.append(min(roof_z)-p[2])
        gaps = sorted(row[0] for row in floors)
        q = lambda values,p: round(values[min(len(values)-1,round((len(values)-1)*p))],2) if values else None
        fit_candidates = fit_sensitivity(
            samples, chassis_index, (lo, hi), cabin_width_cm=cabin_width,
            headroom_min_cm=min(roof_clearances) if roof_clearances else None,
            min_vertical_cm=min_vertical_cm, max_vertical_cm=max_vertical_cm,
            max_outward_cm=max_outward_cm,
        )
        results.append({
            "role":seat["role"],"asset_uid":seat["asset_uid"],"pivot_cm":seat["position"],
            "bbox_cm":[lo,hi],"raw_space":"COLLADA body0 local cm; DAE Z_UP",
            "units":{"dae_to_jbeam":0.01,"jbeam_position":"m","output":"cm"},
            "transform_chain":"chassis1 DAE local -> JBeam chassis1 flexbody transform -> inverse body0 transform -> body0 local",
            "support_material_triangles":{m:n for n,m,_ in candidates},
            "support_samples":len(samples),"floor_sample_count":len(floors),
            "floor_gap_cm":{"p10":q(gaps,.1),"median":q(gaps,.5),"p90":q(gaps,.9),
                             "min":min(gaps) if gaps else None,"max":max(gaps) if gaps else None},
            "potential_obstacle_samples":len(obstacles),
            "obstacle_materials":sorted({r[4] for r in obstacles}),
            "obstacle_classes":{kind:sum(r[5] == kind for r in obstacles)
                                for kind in ("centerline_structure", "other_elevated_structure",
                                             "seat_mesh_or_upholstery")},
            "elevated_surface_examples":[dict(height_above_seat_cm=round(d,2),x_cm=round(x,1),
                                                y_cm=round(y,1),seat_z_cm=round(sz,1),material=mat,
                                                classification=kind)
                                           for d,x,y,sz,mat,kind in sorted(obstacles,reverse=True)[:12]],
            "headroom_sample_count":len(roof_clearances),
            "headroom_cm":{"min":round(min(roof_clearances),2) if roof_clearances else None,
                            "median":q(sorted(roof_clearances),.5)},
            "example_support_points":[dict(gap_cm=round(g,2),x_cm=round(x,1),y_cm=round(y,1),
                                             seat_z_cm=round(sz,1),surface_z_cm=round(fz,1),material=mat)
                                      for g,x,y,sz,fz,mat in floors[:12]],
            "fit_sensitivity":fit_candidates if full_grid else fit_candidates[:8],
        })
    return {"schema":2,"archive":str(archive),"body0_frame":body_frame.__dict__,
            "chassis1_frame":chassis_frame.__dict__,"seats":results}
