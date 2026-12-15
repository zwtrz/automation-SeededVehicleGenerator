"""Offline paired-seat search in body0 coordinates. Never modifies a saved design."""

from itertools import product
from math import ceil
from statistics import median

from .cabin_audit import VerticalIndex, _material_kind, _seat_groups, _support_samples
from .interior import _aabb_clearance_cm


def floor_contact(index, samples, beltline):
    """Return gaps to the highest structural floor. Never look through a tunnel."""
    gaps = []
    for x, y, z in samples:
        surfaces = [
            h
            for h in index.hits(x, y)
            if h[0] < beltline and _material_kind(h[2]) == "structure"
        ]
        if not surfaces:
            return []
        height, idx, material = surfaces[-1]
        if any(token in material.lower() for token in ("roof", "tunnel", "frame")):
            return []
        a, b, c, _ = index.triangles[idx]
        u, v = ([p[i] - a[i] for i in range(3)] for p in (b, c))
        nx, ny, nz = (
            u[1] * v[2] - v[1] * u[2],
            u[2] * v[0] - v[2] * u[0],
            u[0] * v[1] - v[0] * u[1],
        )
        if nx * nx + ny * ny > nz * nz:
            return []
        gaps.append(z - height)
    return gaps


def paired_search(interior, groups, chassis, *, floor_material=None, legacy_sampling=False):
    """Coarse and local search with a shared vertical shift solved from floor contact."""
    roles = {p["role"]: p for p in interior["placements"]}
    if not {"driver_seat", "passenger_seat"} <= roles.keys():
        return None
    seats = [roles[k] for k in ("driver_seat", "passenger_seat")]
    x, y, z = seats[0]["position"]
    if (
        seats[1]["position"] != [-x, y, z]
        or seats[1]["asset_uid"] != seats[0]["asset_uid"]
    ):
        return None
    cabin = interior["cabin"]
    belt = cabin["beltline_z"]
    panel = None
    if floor_material:
        floor = roles["floor"]
        # A reviewed material may also cover the firewall. Restrict candidate
        # triangles to the floor panel's actual placement.
        from .cabin_audit import _inside

        panel = VerticalIndex(
            ("floor", tri)
            for material, triangles in groups
            if material == floor_material
            for tri in triangles
            if all(_inside(p, floor["bbox_min"], floor["bbox_max"]) for p in tri)
        )
    geometry = []
    for seat in seats:
        lo, hi = seat["bbox_min"], seat["bbox_max"]
        patches = _seat_groups(groups, lo, hi, legacy_sampling=legacy_sampling)
        samples = _support_samples(patches, lo, hi)
        if len(samples) < 8:
            return None
        vertices = sorted(
            {p for _, _, triangles in patches for tri in triangles for p in tri}
        )
        geometry.append((lo, hi, seat["position"][0], samples, vertices))
    skin = [
        (name, tri)
        for name, triangles in groups
        if "carpaint" in name
        for tri in triangles
    ]
    roof = VerticalIndex(skin)
    side = VerticalIndex((m, [(y, z, x) for x, y, z in tri]) for m, tri in skin)
    candidates = []

    def evaluate(factor, outward):
        transformed = []
        for lo, hi, pivot, samples, vertices in geometry:

            def move(a, pivot=pivot):
                return (
                    pivot + (a - pivot) * factor + (outward if pivot > 0 else -outward)
                )

            if (hi[0] - lo[0]) * factor < 34 or max(
                abs(move(lo[0])), abs(move(hi[0]))
            ) > cabin["width_cm"] / 2 - 2:
                return
            points = [(move(x), y, z) for x, y, z in samples]
            gaps = floor_contact(chassis, points, belt)
            if not gaps:
                return
            if panel:
                panel_gaps = floor_contact(panel, points, belt)
                if not panel_gaps or any(a < b for a, b in zip(gaps, panel_gaps)):
                    return
                gaps = panel_gaps
            transformed.append(
                (
                    (move(lo[0]), *lo[1:]),
                    (move(hi[0]), *hi[1:]),
                    gaps,
                    [(move(x), y, z) for x, y, z in vertices],
                )
            )
        lowest = min(min(g) for _, _, g, _ in transformed)
        lift = max(-16, ceil((0.02 - lowest) * 10) / 10)
        if lift > 4 or _aabb_clearance_cm(*transformed[0][:2], *transformed[1][:2]) < 2:
            return
        rows = []
        for lo, hi, gaps, vertices in transformed:
            mid = median(gaps) + lift
            if mid > 4 or max(gaps) + lift > 7:
                return
            for role, margin in (("console", 1), ("door_left", 2), ("door_right", 2)):
                part = roles.get(role)
                if (
                    part
                    and _aabb_clearance_cm(
                        (*lo[:2], lo[2] + lift),
                        (*hi[:2], hi[2] + lift),
                        part["bbox_min"],
                        part["bbox_max"],
                    )
                    <= margin
                ):
                    return
            roofs, sides = [], []
            for x, y, z in vertices:
                if z > hi[2] - 5:
                    hits = [h[0] for h in roof.hits(x, y) if h[0] > belt]
                    if hits:
                        roofs.append(min(hits) - z - lift)
                if abs(x) >= max(abs(lo[0]), abs(hi[0])) - 5:
                    hits = [
                        abs(h[0])
                        for h in side.hits(y, z + lift)
                        if h[0] * x > 0 and abs(h[0]) > cabin["width_cm"] * 0.35
                    ]
                    if hits:
                        sides.append(min(hits) - abs(x))
            if not roofs or min(roofs) < 10 or not sides or min(sides) < 2:
                return
            rows.append(
                {
                    "samples": len(gaps),
                    "supported_samples": len(gaps),
                    "minimum_gap_cm": round(min(gaps) + lift, 3),
                    "median_gap_cm": round(mid, 3),
                    "headroom_cm": round(min(roofs), 3),
                    "headroom_samples": len(roofs),
                    "shell_side_clearance_cm": round(min(sides), 3),
                    "side_samples": len(sides),
                    "centerline_structure_samples": 0,
                }
            )
        score = (
            max(abs(r["median_gap_cm"] - 1) for r in rows)
            + 4 * (1 - factor)
            + outward / 20,
            -factor,
            outward,
        )
        candidates.append(
            (
                score,
                {
                    "scale_x_factor": factor,
                    "dx_outward_cm": outward,
                    "dz_up_cm": lift,
                    "paired_support": dict(zip(("driver", "passenger"), rows)),
                },
            )
        )

    for factor, dx in product((1, 0.94, 0.88, 0.82, 0.76, 0.72), range(0, 11, 2)):
        evaluate(factor, dx)
    if candidates:
        best = min(candidates, key=lambda r: r[0])[1]
        for df, dx in product((-0.03, 0, 0.03), (-1, 0, 1)):
            factor = round(best["scale_x_factor"] + df, 2)
            outward = best["dx_outward_cm"] + dx
            if 0.71 <= factor <= 1 and 0 <= outward <= 10 and (df or dx):
                evaluate(factor, outward)
        # Recheck the best poses using all identified seat vertices. Sparse
        # support cells alone can miss raised metal between mounting points.
        for _, pose in sorted(candidates, key=lambda r: r[0]):

            def clear(pivot, vertices, pose=pose):
                dx = pose["dx_outward_cm"] * (1 if pivot > 0 else -1)
                for x, y, z in vertices:
                    tx = pivot + (x - pivot) * pose["scale_x_factor"] + dx
                    hits = chassis.hits(tx, y)
                    if panel:
                        hits.extend(panel.hits(tx, y))
                    if any(z + pose["dz_up_cm"] < h[0] < belt for h in hits):
                        return False
                return True

            if all(clear(pivot, vertices) for _, _, pivot, _, vertices in geometry):
                pose["checked_seat_vertices"] = sum(len(g[-1]) for g in geometry)
                return pose
    return None
