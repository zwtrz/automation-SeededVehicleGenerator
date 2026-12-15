"""Versioned, bounded use of native Automation body morph controls."""

from __future__ import annotations

import json
from functools import lru_cache
from math import isfinite
from pathlib import Path
from typing import Any

from .morphs import MorphError, MorphProfile, _current_position, apply_experimental_morphs
from .rng import Stream

BODY_SHAPE_REVISION = "native-shape-v1"
SUPPORTED_BODY_SHAPE_REVISIONS = (
    "native-shape-v1", "native-shape-v2", "native-shape-v3", "native-shape-v4",
    "native-shape-v5", "native-shape-v6", "native-shape-v7",
)
SUPPORTED_AUTOMATION_BUILD = "25030173"

# The whitelist is intentionally small: each control changes an exterior
# silhouette region that is also accounted for by the semantic fixture anchors.
_SEED_CONTROLS = {
    "B34CCAAC4EC58AD32E5E70B3BAA7D6B1": {
        "front-end", "rear-end", "a-pillar-bottom", "rear-pillar-bottom",
        "rear-pillar-top", "wing",
    },
    "8EB6711D4FD71FA5F681FF946AD68CA5": {
        "front_length", "rear_length", "cabin_front", "roof_height",
    },
}

_REFERENCE_CONTROLS = {
    # Moving the front and rear body end pivots changes the length estimate by
    # their signed component-space Y displacement. This is a pivot model, not
    # a native-rendered mesh sensitivity measurement.
    "beetle": {
        "body_uid": "B34CCAAC4EC58AD32E5E70B3BAA7D6B1",
        "front": "front-end",
        "rear": "rear-end",
    },
    "kwid": {
        "body_uid": "8EB6711D4FD71FA5F681FF946AD68CA5",
        "front": "front_length",
        "rear": "rear_length",
        "roof": "roof_height",
    },
}


def _bound(profile: MorphProfile, bone_name: str, axis: int, max_cm: float) -> tuple[float, float]:
    item = next((value for value in profile.ranges if value.name == bone_name), None)
    if item is None:
        return (0.0, 0.0)
    return max(float(item.minimum[axis]), -max_cm), min(float(item.maximum[axis]), max_cm)


@lru_cache(maxsize=1)
def _native_shape_responses() -> dict[str, Any]:
    path = Path(__file__).with_name("data") / "native-shape-response-v1.json"
    return json.loads(path.read_text("utf8"))


@lru_cache(maxsize=1)
def _measured_shell_responses() -> dict[str, Any]:
    path = Path(__file__).with_name("data") / "native-shape-response-v2.json"
    return json.loads(path.read_text("utf8"))


def _shell_descriptors(
    bounds: dict[str, float], glazing: list[float], axles: list[float],
) -> dict[str, float]:
    front_axle, rear_axle = axles
    return {
        "length": bounds["y_max"] - bounds["y_min"],
        "width": bounds["x_max"] - bounds["x_min"],
        "height": bounds["z_max"] - bounds["z_min"],
        "wheelbase": front_axle - rear_axle,
        "front_overhang": bounds["y_max"] - front_axle,
        "rear_overhang": rear_axle - bounds["y_min"],
        "glazing_span": glazing[1] - glazing[0],
        "nose_to_glazing": bounds["y_max"] - glazing[1],
        "roof_peak": bounds["z_max"],
    }


def _dimension_vector(descriptors: dict[str, float]) -> list[float]:
    return [round(descriptors[axis] * 10, 3) for axis in ("length", "width", "height", "wheelbase")]


def _target_dimensions(intent: dict[str, Any]) -> list[float] | None:
    row = intent.get("target_mm")
    if not isinstance(row, (list, tuple)) or len(row) < 4:
        return None
    try:
        values = [float(value) for value in row[:4]]
    except (ValueError, TypeError, OverflowError):
        return None
    return values if all(value > 0 and isfinite(value) for value in values) else None


def _current_control_state(document, profile: MorphProfile) -> dict[str, list[float]]:
    rest = dict(profile.rest_positions)
    state = {}
    for name, position in _current_position(document.table("Trim"), rest).items():
        delta = [round(value - base, 6) for value, base in zip(position, rest[name])]
        if any(abs(value) > 1e-4 for value in delta):
            state[name] = delta
    return state


def _measured_shell_shape(document, profile: MorphProfile, *, root: bytes, attempt: int,
                          edge: bool, automation_build: str, intent: dict[str, Any]) -> dict[str, Any]:
    revision = "native-shape-v7"
    catalog = _measured_shell_responses()
    catalog_response = catalog["profiles"].get(profile.body_uid)
    response = None
    if (catalog_response and catalog["automation_build"] == automation_build
            and catalog_response["profile_sha256"] == profile.fingerprint):
        body = document.table("Trim").table("BodyVariant")
        axles = [body.get(key) for key in ("FrontAxleYPosition", "RearAxleYPosition")]
        if all(isinstance(actual, (int, float)) and abs(actual - measured) <= 0.01
               for actual, measured in zip(axles, catalog_response["axles_y_cm"])):
            response = catalog_response

    target = _target_dimensions(intent)
    progress = None
    if response and response["response_model"] == "coupled_linear":
        start, end = response["samples"]
        axles = response["axles_y_cm"]
        start_dimensions, end_dimensions = [
            _dimension_vector(_shell_descriptors(row["shell_bounds_cm"], row["glazing_y_cm"], axles))
            for row in (start, end)
        ]
        if target:
            # One sampled trajectory moved all three controls together. Find
            # the nearest point by relative error in length and height.
            change = [(end_dimensions[i] - start_dimensions[i]) / target[i] for i in (0, 2)]
            wanted = [(target[i] - start_dimensions[i]) / target[i] for i in (0, 2)]
            progress = max(0.0, min(1.0, sum(a * b for a, b in zip(change, wanted))
                                    / sum(value ** 2 for value in change)))
        else:
            progress = Stream(root, "native-shell-v7", attempt).sample(0, 1000, edge) / 1000
        progress = round(progress, 3)
        requested = {name: [round(progress * axis, 2) for axis in vector]
                     for name, vector in end["controls_cm"].items()}
        max_movement = max(abs(axis) for vector in end["controls_cm"].values() for axis in vector)
        try:
            result = apply_experimental_morphs(
                document, profile, root=root, attempt=attempt, edge=edge, max_bones=len(requested),
                max_movement_cm=max_movement, requested_deltas=requested,
            )
        except MorphError as exc:
            return {"applied": False, "revision": revision, "reason": str(exc)}
        bounds = {key: round(value + progress * (end["shell_bounds_cm"][key] - value), 6)
                  for key, value in start["shell_bounds_cm"].items()}
        glazing = [round(a + progress * (b - a), 6)
                   for a, b in zip(start["glazing_y_cm"], end["glazing_y_cm"])]
        method = "paired_native_shell_fit" if target else "seeded_native_shell_response"
        result.update(method=method, controls_source=profile.source)
        fit = {"requested_deltas_cm": requested, "modeled_axes": ["length", "height"],
               "unmodeled_axes": ["width", "wheelbase"],
               "source_dimensions_mm": start_dimensions}
    else:
        # Bypass older calibration if this body's measured profile or axle
        # coordinates do not match. Other body variants retain v6 behavior.
        prior = ("native-shape-v4" if catalog_response and not response
                 and catalog_response["response_model"] == "coupled_linear" else "native-shape-v6")
        result = apply_native_shape(document, profile, root=root, attempt=attempt, edge=edge,
                                    automation_build=automation_build, intent=intent, revision=prior)
        result = {**result, "revision": revision, "fallback_revision": prior}
        if not response or "reason" in result:
            return result
        state = _current_control_state(document, profile)
        sample = next((row for row in response["samples"] if row["controls_cm"] == state), None)
        if not sample:
            return result
        bounds = sample["shell_bounds_cm"].copy()
        glazing = sample["glazing_y_cm"]
        axles = response["axles_y_cm"]
        fit = dict(result.get("shape_fit", {}))
        fit.update(modeled_axes=[], unmodeled_axes=["length", "width", "height", "wheelbase"])
        fit.pop("source_dimensions_mm", None)
        fit.pop("residual_before_mm", None)

    descriptors = _shell_descriptors(bounds, glazing, axles)
    dimensions = _dimension_vector(descriptors)
    calibrated = {
        "revision": catalog["revision"],
        "method": response["response_model"],
        "coordinate_basis": catalog["coordinate_basis"],
        "source_jobs": [row["job_id"] for sample in response["samples"]
                        for row in sample["source_archives"]],
        "source_archive_sha256": [row["native_zip_sha256"] for sample in response["samples"]
                                  for row in sample["source_archives"]],
        "normalized_descriptors": {key: round(value / descriptors["wheelbase"], 8)
                                   for key, value in descriptors.items()},
        "native_trim_dimensions_mm": response["native_trim_dimensions_mm"],
        "shell_dimensions_mm": dimensions,
        "native_mesh_measured": True,
        "visual_reviewed": False,
    }
    if progress is not None:
        calibrated["sample_progress"] = progress
    elif not sample["controls_cm"]:
        fit["source_dimensions_mm"] = dimensions
    if target and fit:
        fit.update(
            target_dimensions_mm=target,
            predicted_dimensions_mm=dimensions,
            residual_after_mm=[round(a - b, 3) for a, b in zip(dimensions, target)],
            response_model=response["response_model"],
            dimension_basis=catalog["coordinate_basis"],
            native_render_confirmation=False,
        )
        if source := fit.get("source_dimensions_mm"):
            fit["residual_before_mm"] = [round(a - b, 3) for a, b in zip(source, target)]
        result["shape_fit"] = fit
    return {**result, "revision": revision, "anchor_shell_bounds_cm": bounds,
            "anchor_response_calibration": calibrated, "native_render_confirmation": False}


def _calibrate_anchor_deltas(
    body_uid: str, build: str, anchors: dict[str, list[float]],
) -> tuple[dict[str, list[float]], dict[str, Any] | None]:
    """Interpolate fixture-anchor movement only inside a pinned native sample interval."""
    catalog = _native_shape_responses()
    profile = catalog.get("profiles", {}).get(body_uid)
    if not profile or catalog.get("automation_build") != build:
        return anchors, None

    calibrated: list[str] = []
    outside_sample: list[str] = []
    controls = profile.get("controls", {})
    for control, response in controls.items():
        name = {
            "frontlength": "front_length",
            "rearlength": "rear_length",
            "roofheight": "roof_height",
        }.get(control)
        vector = anchors.get(name) if name else None
        if vector is None:
            continue
        axis = int(response["axis"])
        value = float(vector[axis])
        low, high = (float(part) for part in response["valid_input_interval_cm"])
        if value < low - 1e-6 or value > high + 1e-6:
            outside_sample.append(name)
            continue
        input_delta = float(response["input_delta_cm"])
        if not input_delta:
            continue
        vector[axis] = round(value * float(response["measured_shell_delta_cm"]) / input_delta, 6)
        calibrated.append(name)

    evidence = {
        "revision": catalog["revision"],
        "method": catalog["method"],
        "source_jobs": profile["source_jobs"],
        "source_archive_sha256": [row["native_zip_sha256"] for row in profile["source_archives"]],
        "calibrated_controls": sorted(calibrated),
        "outside_sample_interval": sorted(outside_sample),
        "native_mesh_measured": bool(catalog.get("native_mesh_measured")),
        "visual_reviewed": bool(catalog.get("visual_reviewed")),
    }
    return anchors, evidence


def reference_shape_displacements(
    profile: MorphProfile, intent: dict[str, Any], *, max_movement_cm: float = 12.0,
) -> dict[str, Any] | None:
    """Solve a small bounded least-squares fit for explicitly modeled controls.

    Only pivot-projected length and roof-height responses are scored. Width and
    wheelbase are retained as residuals because this version has no verified
    native sensitivity for them.
    """
    reference = _REFERENCE_CONTROLS.get(str(intent.get("reference", "")))
    if reference and (intent.get("reference"), profile.body_uid) in {
        ("beetle", "776E0B4F463D2F7C747131987509688E"),
        ("kwid", "C0EB548447706B18B7A824BC01BFB3A4"),
    }:
        controls = {r.name.replace("_", ""): r.name for r in profile.ranges}
        reference = dict(body_uid=profile.body_uid, front=controls["frontlength"],
                         rear=controls["rearlength"], roof=controls["roofheight"])
    source = intent.get("source_mm")
    target = intent.get("target_mm")
    if (not reference or reference["body_uid"] != profile.body_uid
            or not isinstance(source, (list, tuple)) or not isinstance(target, (list, tuple))
            or len(source) < 4 or len(target) < 4):
        return None
    try:
        source_mm = [float(value) for value in source[:4]]
        target_mm = [float(value) for value in target[:4]]
    except (TypeError, ValueError):
        return None
    if not all(value > 0 for value in source_mm + target_mm):
        return None

    front_name, rear_name = reference["front"], reference["rear"]
    # Equal endpoint sensitivities give the minimum-norm solution when the
    # requested length change is divided evenly between front and rear.
    requested_length_cm = (target_mm[0] - source_mm[0]) / 10.0
    front_dy = requested_length_cm / 2.0
    rear_dy = -requested_length_cm / 2.0
    front_lo, front_hi = _bound(profile, front_name, 1, max_movement_cm)
    rear_lo, rear_hi = _bound(profile, rear_name, 1, max_movement_cm)
    front_dy = round(max(front_lo, min(front_hi, front_dy)), 2)
    rear_dy = round(max(rear_lo, min(rear_hi, rear_dy)), 2)
    requested = {
        front_name: (0.0, front_dy, 0.0),
        rear_name: (0.0, rear_dy, 0.0),
    }
    predicted = list(source_mm)
    predicted[0] += round((front_dy - rear_dy) * 10.0, 2)

    roof_name = reference.get("roof")
    roof_dz = 0.0
    if roof_name:
        roof_lo, roof_hi = _bound(profile, roof_name, 2, max_movement_cm)
        requested_height_cm = (target_mm[2] - source_mm[2]) / 10.0
        roof_dz = round(max(roof_lo, min(roof_hi, requested_height_cm)), 2)
        requested[roof_name] = (0.0, 0.0, roof_dz)
        predicted[2] += roof_dz * 10.0

    residual_before = [round(a - b, 2) for a, b in zip(source_mm, target_mm)]
    residual_after = [round(a - b, 2) for a, b in zip(predicted, target_mm)]
    return {
        "requested_deltas_cm": {name: list(vector) for name, vector in requested.items()},
        "source_dimensions_mm": source_mm,
        "target_dimensions_mm": target_mm,
        "predicted_dimensions_mm": [round(value, 2) for value in predicted],
        "residual_before_mm": residual_before,
        "residual_after_mm": residual_after,
        "modeled_axes": ["length", "height"] if roof_name else ["length"],
        "unmodeled_axes": ["width", "wheelbase"],
        "response_model": "native control pivot displacement; estimate only",
        "native_render_confirmation": False,
    }


def apply_native_shape(
    document,
    profile: MorphProfile,
    *,
    root: bytes,
    attempt: int,
    edge: bool,
    automation_build: str,
    intent: dict[str, Any] | None = None,
    revision: str = BODY_SHAPE_REVISION,
) -> dict[str, Any]:
    """Apply versioned native morph controls or fit known Inspired dimensions."""
    if revision not in SUPPORTED_BODY_SHAPE_REVISIONS:
        return {"applied": False, "reason": "unsupported_body_shape_revision",
                "revision": revision}
    if automation_build != SUPPORTED_AUTOMATION_BUILD:
        return {"applied": False, "reason": "unsupported_game_build",
                "expected_build": SUPPORTED_AUTOMATION_BUILD, "actual_build": automation_build}
    if revision == "native-shape-v7":
        return _measured_shell_shape(document, profile, root=root, attempt=attempt, edge=edge,
                                     automation_build=automation_build, intent=intent or {})
    if revision in ("native-shape-v4","native-shape-v5","native-shape-v6"):
        if profile.body_uid in _SEED_CONTROLS or profile.body_uid == "ABB8573549A0B4BACE7C92A8BA43E83C":
            prior = apply_native_shape(document, profile, root=root, attempt=attempt, edge=edge,
                                       automation_build=automation_build, intent=intent, revision="native-shape-v3")
            return {**prior, "revision": revision, "fallback_revision": "native-shape-v3"}
        controls = {item.name for item in profile.ranges if item.name.replace("_","") in
                    {"front", "rear", "frontlength", "rearlength", "roofheight"}}
        if not controls:
            return {"applied": False, "reason": "unsupported_native_controls"}
        fit = reference_shape_displacements(profile, intent or {}, max_movement_cm=16.)
        try:
            result = apply_experimental_morphs(
                document, profile, root=root, attempt=attempt, edge=edge,
                max_bones=3, max_movement_cm=16 if fit else 7,
                allowed_bones=controls, requested_deltas=fit["requested_deltas_cm"] if fit else None,
            )
        except MorphError as exc:
            return {"applied": False, "revision": revision, "reason": str(exc)}
        aliases = {"front": "front_length", "frontlength": "front_length",
                   "rear": "rear_length", "rearlength": "rear_length", "roofheight": "roof_height"}
        anchors = {aliases.get(k,k): v for k,v in result.get("deltas",{}).items()}
        response_evidence = None
        if revision == "native-shape-v6":
            anchors, response_evidence = _calibrate_anchor_deltas(
                profile.body_uid, automation_build, anchors,
            )
        # Keep the historical v5 output byte-for-byte stable. v6 generalizes
        # that one measured extreme to interpolated controls inside the
        # pinned native-export sample interval.
        elif (revision == "native-shape-v5"
              and profile.body_uid == "776E0B4F463D2F7C747131987509688E"
              and anchors == {"front_length": [0.0, -16.0, 0.0],
                              "rear_length": [0.0, 16.0, 0.0],
                              "roof_height": [0.0, 0.0, -5.1]}):
            anchors = {"front_length": [0.0, -4.455, 0.0],
                       "rear_length": [0.0, 1.756, 0.0],
                       "roof_height": [0.0, 0.0, -1.12]}
        return {**result, "revision": revision, "controls_source": profile.source,
                "anchor_deltas_cm": anchors, "native_render_confirmation": False,
                "method": "bounded_reference_fit" if fit else "seeded_native_controls",
                **({"shape_fit": fit} if fit else {}),
                **({"anchor_response_calibration": response_evidence}
                   if response_evidence else {})}
    if revision == "native-shape-v3":
        if profile.body_uid == "ABB8573549A0B4BACE7C92A8BA43E83C":
            from .body_response import measured_tail_fit
            from .morphs import _current_position
            from .rng import Stream
            try:
                rest = dict(profile.rest_positions)
                current = _current_position(document.table("Trim"), rest)
                if any(abs(v - base) > 1e-4 for name, vector in current.items()
                       if name != "rear_length" for v, base in zip(vector, rest[name])):
                    raise MorphError("Uncalibrated starting skeleton")
                fit, anchors = measured_tail_fit(
                    profile, automation_build, intent or {},
                    Stream(root, "native-tail-v3", attempt), edge)
                result = apply_experimental_morphs(
                    document, profile, root=root, attempt=attempt, edge=edge, max_bones=1,
                    max_movement_cm=20, requested_deltas=fit["requested_deltas_cm"])
            except MorphError as exc:
                return {"applied": False, "revision": revision, "reason": str(exc)}
            return {**result, "revision": revision, "method": "measured_native_tail",
                    "shape_fit": fit, "anchor_deltas_cm": anchors,
                    "controls_source": profile.source, "native_render_confirmation": False}
        fallback = apply_native_shape(
            document, profile, root=root, attempt=attempt, edge=edge,
            automation_build=automation_build, intent=intent, revision="native-shape-v2")
        return {**fallback, "revision": revision, "fallback_revision": "native-shape-v2"}
    allowed = _SEED_CONTROLS.get(profile.body_uid)
    if not allowed:
        return {"applied": False, "reason": "no_supported_native_shape_controls"}
    # v2 uses the same native controls, but permits the full observed roof
    # movement needed to reach the Kwid reference height (15.6 cm versus the
    # old 12 cm safety cap). This is still a native pivot estimate pending a
    # rendered export check.
    reference_limit = 18.0 if revision == "native-shape-v2" else 12.0
    fit = (reference_shape_displacements(profile, intent or {},
                                         max_movement_cm=reference_limit) if intent else None)
    if fit:
        try:
            result = apply_experimental_morphs(
                document, profile, root=root, attempt=attempt, edge=edge,
                max_bones=3, max_movement_cm=reference_limit,
                requested_deltas=fit["requested_deltas_cm"],
            )
        except MorphError as exc:
            return {"applied": False, "revision": revision, "reason": str(exc)}
        return {
            **result,
            "revision": revision,
            "method": "bounded_reference_fit",
            "controls_source": profile.source,
            "shape_fit": fit,
        }

    seeded_bones = 3 if revision == "native-shape-v2" else 2
    seeded_movement = 8.0 if revision == "native-shape-v2" else 5.0
    try:
        result = apply_experimental_morphs(
            document, profile, root=root, attempt=attempt, edge=edge,
            max_bones=seeded_bones, max_movement_cm=seeded_movement, allowed_bones=allowed,
        )
    except MorphError as exc:
        return {"applied": False, "revision": revision, "reason": str(exc)}
    return {
        **result,
        "revision": revision,
        "method": "seeded_native_controls",
        **({"control_budget": {"max_bones": seeded_bones,
                                "max_movement_cm": seeded_movement}}
           if revision == "native-shape-v2" else {}),
        "controls_source": profile.source,
        "seed_control_whitelist": sorted(allowed),
        "native_render_confirmation": False,
    }
