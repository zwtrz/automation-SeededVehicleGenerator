"""Offline calibration of one native Y control against matched body0 shell exports."""

from __future__ import annotations

import json
from hashlib import sha256
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from .cabin_audit import geometry_groups
from .dotcar import parse
from .morphs import MorphError, _current_position

DATA = Path(__file__).with_name("data") / "touring-tail-response.json"


def observe_tail(
    archive, profile, build, shell_groups, *, bone="rear_length", cache=None
):
    """Select explicitly reviewed paint groups. Accessories can share the paint shader."""
    path = Path(archive)
    digest = sha256(path.read_bytes()).hexdigest()
    key = (
        profile.body_uid,
        profile.fingerprint,
        build,
        digest,
        tuple(shell_groups),
        bone,
    )
    if cache is not None and key in cache:
        return cache[key]
    with ZipFile(path) as z:
        (car_name,) = [n for n in z.namelist() if n.endswith(".car")]
        (dae_name,) = [n for n in z.namelist() if n.endswith("_bodymesh.dae")]
        car, mesh = z.read(car_name), z.read(dae_name)
    trim = parse(car).table("Trim")
    body = trim.table("BodyVariant")
    if body.get("UID") != profile.body_uid.encode() or body.get("ModID") != b"":
        raise MorphError("Body variant mismatch")
    rest = dict(profile.rest_positions)
    positions = _current_position(trim, rest)
    dy = round(positions[bone][1] - rest[bone][1], 6)
    if any(
        abs(v - base) > 1e-4
        for name, vector in positions.items()
        for axis, (v, base) in enumerate(zip(vector, rest[name]))
        if (name, axis) != (bone, 1)
    ):
        raise MorphError("Multiple control changes confound the response")
    dae = mesh.decode()
    if 'meter = "0.010000"' not in dae or "<up_axis>Z_UP</up_axis>" not in dae:
        raise MorphError("Expected native Z-up centimeter mesh")
    groups = dict(geometry_groups(dae, "body0"))
    if not shell_groups or any(
        "carpaint" not in g or g not in groups for g in shell_groups
    ):
        raise MorphError("Expected reviewed shell material groups")
    points = {p for g in shell_groups for tri in groups[g] for p in tri}
    xs, ys, zs = zip(*points)
    # Window spans avoid relying on a particular tessellation of the roof.
    glazing = [
        p[1]
        for g, triangles in groups.items()
        if "carwindows" in g
        for tri in triangles
        for p in tri
    ]
    wheelbase = body.get("WheelBase")
    if (
        not wheelbase
        or abs(
            body.get("FrontAxleYPosition") - body.get("RearAxleYPosition") - wheelbase
        )
        > 0.01
    ):
        raise MorphError("Unverified axle spacing")
    metrics = {
        "length": max(ys) - min(ys),
        "width": max(xs) - min(xs),
        "shell_height": max(zs) - min(zs),
        "wheelbase": wheelbase,
        "hood": max(ys) - max(glazing),
        "cabin": max(glazing) - min(glazing),
        "rear_overhang": body.get("RearAxleYPosition") - min(ys),
        "roof_peak": max(zs),
    }
    observation = {
        "body": profile.body_uid,
        "profile": profile.fingerprint,
        "build": build,
        "archive_sha256": digest,
        "car_sha256": sha256(car).hexdigest(),
        "dae_sha256": sha256(mesh).hexdigest(),
        "shell_groups": list(shell_groups),
        "bone": bone,
        "dy_cm": dy,
        "body_type": body.get("BodyType").decode(),
        "year": body.get("Year"),
        "cm": {k: round(v, 6) for k, v in metrics.items()},
        "normalized": {k: round(v / wheelbase, 8) for k, v in metrics.items()},
    }
    if cache is not None:
        cache[key] = observation
    return observation


def tail_response(profile, build, observations):
    """Reject mixed profiles and perturbations that move an unmodeled region."""
    first, last = sorted(observations, key=lambda row: row["dy_cm"])
    for row in (first, last):
        if (row["body"], row["profile"], row["build"], row["bone"]) != (
            profile.body_uid,
            profile.fingerprint,
            build,
            "rear_length",
        ):
            raise MorphError("Calibration does not match this native profile")
    span = last["dy_cm"] - first["dy_cm"]
    delta = {k: last["cm"][k] - v for k, v in first["cm"].items()}
    if (
        not (first["dy_cm"] <= 0 <= last["dy_cm"])
        or span < 0.1
        or first["dae_sha256"] == last["dae_sha256"]
        or any(not isfinite(v) for v in delta.values())
        or abs(delta["length"]) < 0.05
        or abs(delta["length"] - delta["rear_overhang"]) > 0.05
        or any(
            abs(v) > 0.05
            for k, v in delta.items()
            if k not in ("length", "rear_overhang")
        )
    ):
        raise MorphError("Insufficient isolated rear length evidence")
    return first["dy_cm"], last["dy_cm"], delta["length"] / span


def measured_tail_fit(profile, build, intent, stream, edge):
    observations = json.loads(DATA.read_text("utf8"))
    low, high, slope = tail_response(profile, build, observations)
    source, target = (intent.get(k) for k in ("source_mm", "target_mm"))
    reference = all(
        isinstance(row, (tuple, list))
        and len(row) >= 4
        and all(isinstance(v, (float, int)) and isfinite(v) and v > 0 for v in row[:4])
        for row in (source, target)
    )
    if reference:
        # Quantized bounded least squares for one observable control.
        dy = (
            min(
                range(round(low * 100), round(high * 100) + 1),
                key=lambda t: ((source[0] + t * slope / 10 - target[0]) ** 2, abs(t)),
            )
            / 100
        )
    else:
        dy = stream.sample(round(low * 100), round(high * 100), edge) / 100
    fit = {
        "requested_deltas_cm": {"rear_length": [0.0, dy, 0.0]},
        "response_model": "paired native body0 shell interpolation",
        "control_bounds_cm": [low, high],
        "length_cm_per_control_cm": round(slope, 9),
        "source_archives": [row["archive_sha256"] for row in observations],
        "modeled_axes": ["length"],
        "unmodeled_axes": ["width", "height", "wheelbase"],
        "native_render_confirmation": False,
    }
    if reference:
        predicted = list(source[:4])
        predicted[0] = round(predicted[0] + 10 * dy * slope, 3)
        fit.update(
            source_dimensions_mm=list(source[:4]),
            target_dimensions_mm=list(target[:4]),
            predicted_dimensions_mm=predicted,
            residual_before_mm=[round(a - b, 3) for a, b in zip(source[:4], target)],
            residual_after_mm=[round(a - b, 3) for a, b in zip(predicted, target)],
        )
    return fit, {"rear_length": [0.0, round(-slope * dy, 6), 0.0]}


def check_tail_response(profile, build, observation):
    """Compare an independent export with the two-point shell prediction."""
    pair = json.loads(DATA.read_text("utf8"))
    low, high, slope = tail_response(profile, build, pair)
    if (
        any(observation[k] != pair[0][k] for k in ("body", "profile", "build", "bone"))
        or observation["dae_sha256"] in {r["dae_sha256"] for r in pair}
        or not low <= observation["dy_cm"] <= high
    ):
        raise MorphError("Expected independent in-range export")
    start = min(pair, key=lambda r: r["dy_cm"])
    predicted = start["cm"]["length"] + slope * (observation["dy_cm"] - low)
    actual = observation["cm"]["length"]
    return {
        "predicted_shell_mm": round(10 * predicted, 3),
        "actual_shell_mm": round(10 * actual, 3),
        "residual_mm": round(10 * (actual - predicted), 3),
    }
