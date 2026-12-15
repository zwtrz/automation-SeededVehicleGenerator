"""Physical marks v5. Project only onto a single unobstructed painted panel."""

from .exterior import _badge_plan, _BrandSurfaceIndex

ROLES = ("front_emblem", "rear_wordmark", "rear_emblem", "rear_model", "rear_trim", "side_left", "side_right")


def _shell(groups):
    # Automation splits e.g. a hatch lid from the main paint. Native shell
    # materials precede the fixtures, whose painted bezels must stay blockers.
    fixtures = False
    for name, faces in groups:
        key = name.lower()
        fixtures |= "fixture" in key
        opaque = not any(k in key for k in ("window", "glass", "transparent", "cutout", "grille", "lamp"))
        yield name if not fixtures and opaque else "obstacle", faces


def _flank(groups):
    for name, faces in groups:
        yield name, [tuple((-y, x, z) for x, y, z in tri) for tri in faces]


def _layout(entry):
    role, _, _, _, _, cells, sx, sz = entry
    x0 = min(x - f / 2 for x, y, f, k in cells)
    x1 = max(x + f / 2 for x, y, f, k in cells)
    y0 = min(y - f * k / 2 for x, y, f, k in cells)
    y1 = max(y + f * k / 2 for x, y, f, k in cells)
    height = {
        "front_emblem": 8.0,
        "rear_emblem": 6.0,
        "rear_wordmark": 5.0,
        "side_left": 4.5,
        "side_right": 4.5,
    }.get(role, 2.7)
    max_width = {"front_emblem": 15.0, "rear_emblem": 11.0, "rear_model": 16.0, "rear_trim": 16.0}.get(
        role, 32.0
    )
    scale = min(height / ((y1 - y0) * sz), max_width / ((x1 - x0) * sx))
    sx *= scale
    sz *= scale
    return (
        (x1 - x0) * sx,
        (y1 - y0) * sz,
        [
            ((x - (x0 + x1) / 2) * sx, (y - (y0 + y1) / 2) * sz, f * sx / 2, f * k * sz / 2)
            for x, y, f, k in cells
        ],
    )


def _candidates(index, entry, occupied, width, height):
    role, sign, dx, *_ = entry
    (left, right), (back, front), (low, high) = index.bounds
    if role.startswith("side"):
        offsets, level = (-0.12, -0.08, -0.17, -0.23, 0.12, 0.20), 0.44
    elif role == "front_emblem":
        offsets, level = (0, -0.085, 0.085), 0.36
    elif role == "rear_wordmark":
        offsets, level = (0, -0.12, 0.12, -0.23, 0.23), 0.44
    elif role == "rear_emblem":
        offsets, level = (0,), 0.52
    else:
        offsets, level = (dx, dx * 0.8, dx * 1.2), 0.43
    options = []
    for offset in offsets:
        x = (left + right) / 2 + offset * (right - left)
        for step in range(-6, 8):
            z = low + (level + step * 0.025) * (high - low)
            center = index.hit(x, z, sign, min_alignment=0.36 if role == "front_emblem" else 0.63)
            if not center or (center[0] - (front + back) / 2) * sign < (front - back) * 0.32:
                continue
            # On a sloping nose compress vertical projection to preserve surface height.
            alignment = center[4]
            for shrink in (1.0, 0.82, 0.68):
                w, h = width * shrink, height * shrink * alignment
                if any(
                    sign == s and abs(x - a) < (w + c) / 2 + 1.5 and abs(z - b) < (h + d) / 2 + 1.5
                    for s, a, b, c, d in occupied
                ):
                    continue
                score = 0.035 * abs(step) + 2 * abs(offset - offsets[0]) + 1 - shrink + 0.65 * (1 - alignment)
                options.append((score, center, w, h))
    return sorted(options, key=lambda item: item[0])


def _project(index, sign, lateral, center, cells, sx, sz):
    y, x, z, normal, alignment, panel = center
    samples = {}

    def hit(u, v):
        key = (round(x - sign * sx * u, 5), round(z + sz * v, 5))
        if key not in samples:
            point = index.hit(*key, sign, min_alignment=0.32)
            if not point or point[5] != panel or sum(a * b for a, b in zip(normal, point[3])) < 0.91:
                return None
            if abs(normal[0] * (key[0] - x) + normal[1] * (point[0] - y) + normal[2] * (key[1] - z)) > 1.1:
                return None
            samples[key] = point[0]
        return samples[key], *key

    points = []
    error = 0.0
    for u, v, du, dv in cells:
        corners = [hit(u + i * du, v + j * dv) for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        if not all(corners):
            return None
        # Test four edges, the diagonal and both triangle centroids for
        # cutouts or surface folds. Heights interpolate linearly in ray space.
        for ids in ((0, 1), (1, 2), (2, 3), (3, 0), (0, 2), (0, 1, 2), (0, 2, 3)):
            count = len(ids)
            mid = hit(
                u + sum((-du, du, du, -du)[i] for i in ids) / count,
                v + sum((-dv, -dv, dv, dv)[i] for i in ids) / count,
            )
            if not mid:
                return None
            error = max(error, abs(sum(corners[i][0] for i in ids) / count - mid[0]) * alignment)
            if error > 0.075:
                return None
        for i in (0, 1, 2, 0, 2, 3):
            py, px, pz = corners[i]
            # 1.8 mm normal separation, along the ray to retain silhouette.
            py += sign * 0.18 / alignment
            points.append((py, -px, pz) if lateral else (px, py, pz))
    return points, len(samples), error


def _place(index, entry, occupied):
    role, sign, _, _, text, cells, *_ = entry
    lateral = role.startswith("side_")
    if not cells:
        return [], "unsupported_or_long_text"
    width, height, layout = _layout(entry)
    if height < 1.5:
        return [], "below_readable_size"
    for _, center, w, h in _candidates(index, entry, occupied, width, height):
        y, x, z, _, alignment, panel = center
        if not all(
            (p := index.hit(x + i * w / 4, z + j * h / 2, sign, min_alignment=0.32)) and p[5] == panel
            for i in range(-2, 3)
            for j in (-1, 0, 1)
        ):
            continue
        result = _project(index, sign, lateral, center, layout, w / width, h / height)
        if result:
            points, samples, error = result
            occupied.append((sign, x, z, w, h))
            return points, {
                "role": role,
                "text": text,
                "glyphs": text.upper(),
                "panel": panel,
                "center_cm": [y, -x, z] if lateral else [x, y, z],
                "width_cm": round(w, 3),
                "height_cm": round(h, 3),
                "normal_offset_mm": 1.8,
                "ray_offset_mm": round(1.8 / alignment, 3),
                "max_chord_error_mm": round(error * 10, 4),
                "samples": samples,
                "triangle_count": len(points) // 3,
            }
    return [], "no_clear_contiguous_painted_panel"


def project_roles(groups, identity, obstacles=(), fixtures=()):
    plan = {e[0]: e for e in _badge_plan(identity, refined=True, manufacturer_sides=True)}
    vertices, placements, skipped = [], [], {}
    for lateral in (False, True):
        index = _BrandSurfaceIndex(_flank(_shell(groups)) if lateral else _shell(groups), cell_cm=5.0)
        if not lateral:
            w, l, h = [hi - lo for lo, hi in index.bounds]
            if not (90 < w < 360 and 1.4 * w < l < 950 and 25 < h < 420):
                raise ValueError("body0_dimensions_outside_vehicle_range")
        if obstacles:
            index.add_obstacles(_flank(obstacles) if lateral else obstacles)
        occupied = []
        for fixture in fixtures:
            role = fixture["role"]
            x, y, z = fixture["position"]
            if lateral:
                size = {
                    "side_vent": (46, 24),
                    "mirror": (28, 22),
                    "door_handle": (22, 10),
                    "fuel_cap": (17, 17),
                }.get(role)
                if size:
                    occupied.extend((side, -y, z, *size) for side in (-1, 1))
            elif role == "license_plate":
                occupied.append((1 if y > 0 else -1, x, z, 44, 14))
        for role in ROLES:
            if lateral != role.startswith("side_"):
                continue
            points, detail = _place(index, plan[role], occupied)
            if lateral and not points:
                emblem = (role, plan[role][1], *plan["front_emblem"][2:])
                fallback, emblem_detail = _place(index, emblem, occupied)
                if fallback:
                    emblem_detail["wordmark_skipped"] = detail
                    emblem_detail["fallback"] = "manufacturer_emblem"
                    points, detail = fallback, emblem_detail
            if points:
                vertices.extend(points)
                placements.append(detail)
            else:
                skipped[role] = detail
        del index
    return vertices, placements, skipped
