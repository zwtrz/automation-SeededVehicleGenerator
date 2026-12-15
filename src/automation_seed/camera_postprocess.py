"""Narrowly scoped post-export BeamNG ZIP driver-camera verifier & fallback helper.

This module operates strictly inside a single exported Automation BeamNG vehicle
ZIP archive (`vehicles/<model>/...`). It NEVER installs any global BeamNG mod
and NEVER modifies vehicle physics (nodes, beams, refNodes, suspension, engine,
or drivetrain).

Primary workflow:
  1. Automation's native `BP_DriverCamPositioner_Preview` fixture
     (`E478C206423C0F3588A10AA14B74D1C7`) sets `camerasInternal["dash"]` directly
     during native export via `BodyEditor::Get Export Camera Transforms`.
  2. `inspect_exported_camera_and_props(zip_path)` verifies the exported `dash`
     camera coordinates, `body0` height offset, glass opacity, and any native
     steering-wheel `props` entries.
  3. `patch_driver_camera_if_needed(zip_path, target_position_cm, ...)` is an
     opt-in fallback ONLY applied when the exported `dash` camera deviates from
     the desired cockpit eye position beyond a tolerance (e.g., if a specific
     body ignores the native camera positioner or stays LHD on an RHD build).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from math import dist, isfinite
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile


_FLOAT_RE = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"

# Match Automation's exported `dash` / `hood` rows inside `camerasInternal`:
# ["dash", "$=0.280571 + ($dashCamX or 0)", "$=0.125999 + ($dashCamY or 0)", "$=1.89156 + ($dashCamZ or 0)", 60, ...]
_CAM_ROW_RE = re.compile(
    r'(?P<prefix>\[\s*"(?P<kind>dash|hood)"\s*,\s*)'
    r'"(?P<x_expr>\$=[^"]+)"\s*,\s*'
    r'"(?P<y_expr>\$=[^"]+)"\s*,\s*'
    r'"(?P<z_expr>\$=[^"]+)"\s*,\s*'
    rf"(?P<fov>{_FLOAT_RE})",
)

_EXPR_BASE_RE = re.compile(rf"^\$=\s*({_FLOAT_RE})")

# Match Automation's body0 flexbody placement on its OWN entry line only (never scanning
# across newlines/entries into a later flexbody), including scientific notation floats!
# ["e3ef9_body0", ["CarBody"], [], {"pos":{"x":0, "y":9.89384e-05, "z":1.06225}, ...}]
_BODY0_FLEX_RE = re.compile(
    r'\["[^"\r\n]*_body0"\s*,\s*\["CarBody"\][^\r\n{}]*\{[^\r\n{}]*"pos"\s*:\s*\{\s*'
    rf'"x"\s*:\s*(?P<x>{_FLOAT_RE})\s*,\s*'
    rf'"y"\s*:\s*(?P<y>{_FLOAT_RE})\s*,\s*'
    rf'"z"\s*:\s*(?P<z>{_FLOAT_RE})\s*\}}',
)

_STEERING_PROP_RE = re.compile(r'\[\s*"steering"\s*,\s*"([^"]+)"', re.IGNORECASE)


@dataclass(frozen=True)
class ExportedCameraInfo:
    """Parsed camera & interior telemetry from an exported BeamNG vehicle ZIP."""

    main_jbeam_member: str
    body0_pos_m: tuple[float, float, float] | None
    dash_cam_m: tuple[float, float, float] | None
    dash_fov: float | None
    hood_cam_m: tuple[float, float, float] | None
    steering_prop_meshes: tuple[str, ...]
    window_opacity_factors: dict[str, float]


def automation_cm_to_beamng_m(
    position_cm: tuple[float, float, float],
    body0_pos_m: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Convert Automation `.car` cm coordinates into BeamNG JBeam world meters.

    Empirically verified against Automation build 25030173 (`control.car` vs `control.zip`):
      - ``x_m = +x_cm / 100 + body0.x``  (`+X` = LEFT / LHD driver side in both frames)
      - ``y_m = -y_cm / 100 + body0.y``  (`-Y` = FRONT in BeamNG, `+Y` = FRONT in Automation)
      - ``z_m = +z_cm / 100 + body0.z``  (`+Z` = UP)
    """
    x_cm, y_cm, z_cm = position_cm
    bx, by, bz = body0_pos_m
    if not all(isfinite(v) for v in (x_cm, y_cm, z_cm, bx, by, bz)):
        raise ValueError("Camera coordinates must be finite numbers.")
    return (
        round(x_cm / 100.0 + bx, 6),
        round(-y_cm / 100.0 + by, 6),
        round(z_cm / 100.0 + bz, 6),
    )


def _extract_expr_float(expr: str) -> float | None:
    match = _EXPR_BASE_RE.search(expr.strip())
    return float(match.group(1)) if match else None


def _find_main_jbeam_member(zf: zipfile.ZipFile) -> str | None:
    candidates = [
        name
        for name in sorted(zf.namelist())
        if name.lower().endswith("_main.jbeam") and name.lower().startswith("vehicles/")
    ]
    if candidates:
        return candidates[0]
    for name in sorted(zf.namelist()):
        if name.lower().endswith(".jbeam") and name.lower().startswith("vehicles/"):
            if b"camerasInternal" in zf.read(name):
                return name
    return None


def inspect_exported_camera_and_props(zip_path: Path) -> ExportedCameraInfo:
    """Read-only inspection of an exported BeamNG vehicle ZIP's camera, props, and glass."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        main_member = _find_main_jbeam_member(zf)
        if main_member is None:
            raise ValueError(f"No main JBeam with camerasInternal found in {zip_path}")
        jbeam_text = zf.read(main_member).decode("utf-8", "replace")

        body0_pos: tuple[float, float, float] | None = None
        body_m = _BODY0_FLEX_RE.search(jbeam_text)
        if body_m:
            body0_pos = (
                float(body_m.group("x")),
                float(body_m.group("y")),
                float(body_m.group("z")),
            )

        dash_cam: tuple[float, float, float] | None = None
        dash_fov: float | None = None
        hood_cam: tuple[float, float, float] | None = None
        for cam_m in _CAM_ROW_RE.finditer(jbeam_text):
            x_val = _extract_expr_float(cam_m.group("x_expr"))
            y_val = _extract_expr_float(cam_m.group("y_expr"))
            z_val = _extract_expr_float(cam_m.group("z_expr"))
            if x_val is None or y_val is None or z_val is None:
                continue
            if cam_m.group("kind") == "dash":
                dash_cam = (x_val, y_val, z_val)
                dash_fov = float(cam_m.group("fov"))
            elif cam_m.group("kind") == "hood":
                hood_cam = (x_val, y_val, z_val)

        steering_props: list[str] = []
        for member in sorted(zf.namelist()):
            if member.lower().endswith(".jbeam"):
                txt = zf.read(member).decode("utf-8", "replace")
                for sm in _STEERING_PROP_RE.finditer(txt):
                    steering_props.append(sm.group(1))

        window_opacity: dict[str, float] = {}
        for member in sorted(zf.namelist()):
            if member.lower().endswith(".materials.json"):
                try:
                    mats = json.loads(zf.read(member).decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(mats, dict):
                    for mat_name, mat_def in mats.items():
                        if "carwindows" not in mat_name.lower() or not isinstance(mat_def, dict):
                            continue
                        stages = mat_def.get("Stages")
                        if isinstance(stages, list) and stages and isinstance(stages[0], dict):
                            op = stages[0].get("opacityFactor")
                            if isinstance(op, (int, float)) and isfinite(float(op)):
                                window_opacity[mat_name] = round(float(op), 4)

    return ExportedCameraInfo(
        main_jbeam_member=main_member,
        body0_pos_m=body0_pos,
        dash_cam_m=dash_cam,
        dash_fov=dash_fov,
        hood_cam_m=hood_cam,
        steering_prop_meshes=tuple(sorted(set(steering_props))),
        window_opacity_factors=window_opacity,
    )


def rewrite_dash_camera_in_jbeam(
    jbeam_text: str,
    target_beamng_m: tuple[float, float, float],
    *,
    fov: float | None = None,
) -> tuple[str, bool]:
    """Rewrite ONLY the `camerasInternal` `dash` row inside JBeam text, preserving tuning offsets."""
    tx, ty, tz = target_beamng_m
    if not all(isfinite(v) for v in (tx, ty, tz)):
        raise ValueError("Target BeamNG camera coordinates must be finite.")
    if fov is not None and not (35.0 <= fov <= 95.0):
        raise ValueError(f"Camera FOV out of safe range [35, 95]: {fov}")

    replaced = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal replaced
        if match.group("kind") != "dash" or replaced:
            return match.group(0)
        replaced = True
        use_fov = f"{fov:g}" if fov is not None else match.group("fov")
        return (
            f'{match.group("prefix")}'
            f'"$={tx:.6g} + ($dashCamX or 0)", '
            f'"$={ty:.6g} + ($dashCamY or 0)", '
            f'"$={tz:.6g} + ($dashCamZ or 0)", '
            f'{use_fov}'
        )

    updated = _CAM_ROW_RE.sub(_replace, jbeam_text)
    return updated, replaced


def recover_legacy_camera(source: Path, destination: Path, audit: dict) -> None:
    """Undo only a recorded false correction on a separate archive."""
    record = audit["patch_result"]
    info = inspect_exported_camera_and_props(source)
    if destination.exists():
        raise FileExistsError(destination)
    if (not record.get("patched") or info.main_jbeam_member != record["main_jbeam"]
            or not info.body0_pos_m or not info.dash_cam_m
            or dist(info.dash_cam_m, record["target_dash_m"]) > 0.0001):
        raise ValueError("Camera audit does not match this export")
    x, y, z = (a - b for a, b in zip(record["previous_dash_m"], info.body0_pos_m, strict=True))
    result = patch_driver_camera_if_needed(source, (100*x, -100*y, 100*z),
                                           output_zip_path=destination, force=True)
    if not result["patched"]:
        raise ValueError("Unable to recover recorded dash position")


def patch_driver_camera_if_needed(
    zip_path: Path,
    target_position_cm: tuple[float, float, float],
    *,
    fov: float | None = None,
    tolerance_m: float = 0.08,
    output_zip_path: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Verify exported `dash` camera inside a single BeamNG ZIP and patch ONLY if deviated.

    Never touches any file outside `zip_path` (or `output_zip_path`), preserves all
    physics/nodes/beams/meshes verbatim, and verifies the resulting ZIP cleanly.
    """
    info = inspect_exported_camera_and_props(zip_path)
    if info.body0_pos_m is None:
        return {
            "status": "skipped_missing_body0_offset",
            "patched": False,
            "main_jbeam": info.main_jbeam_member,
            "exported_dash_m": list(info.dash_cam_m) if info.dash_cam_m else None,
        }
    target_m = automation_cm_to_beamng_m(target_position_cm, info.body0_pos_m)
    current_m = info.dash_cam_m
    delta_m = dist(current_m, target_m) if current_m is not None else float("inf")

    if not force and current_m is not None and delta_m <= tolerance_m:
        return {
            "status": "native_camera_accurate",
            "patched": False,
            "main_jbeam": info.main_jbeam_member,
            "exported_dash_m": list(current_m),
            "target_dash_m": list(target_m),
            "delta_m": round(delta_m, 5),
        }

    dest = output_zip_path or zip_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=str(dest.parent),
        prefix=f".{dest.stem}.",
        suffix=".tmp.zip",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)

    try:
        patched_ok = False
        with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(tmp_path, "w") as zout:
            for member in zin.infolist():
                payload = zin.read(member.filename)
                if member.filename == info.main_jbeam_member:
                    original_txt = payload.decode("utf-8", "replace")
                    new_txt, patched_ok = rewrite_dash_camera_in_jbeam(
                        original_txt, target_m, fov=fov
                    )
                    payload = new_txt.encode("utf-8")
                # Preserve member compression & metadata cleanly.
                zinfo = zipfile.ZipInfo(member.filename, date_time=member.date_time)
                zinfo.compress_type = member.compress_type
                zinfo.external_attr = member.external_attr
                zout.writestr(zinfo, payload)

        if not patched_ok:
            tmp_path.unlink(missing_ok=True)
            return {
                "status": "failed_dash_row_not_found",
                "patched": False,
                "main_jbeam": info.main_jbeam_member,
                "target_dash_m": list(target_m),
            }

        # Verify patched archive integrity before atomic swap!
        verify = inspect_exported_camera_and_props(tmp_path)
        if verify.dash_cam_m is None or dist(verify.dash_cam_m, target_m) > 1e-4:
            tmp_path.unlink(missing_ok=True)
            raise RuntimeError("Post-patch camera verification failed inside temporary ZIP.")

        tmp_path.replace(dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "status": "patched_driver_camera",
        "patched": True,
        "main_jbeam": info.main_jbeam_member,
        "previous_dash_m": list(current_m) if current_m is not None else None,
        "target_dash_m": list(target_m),
        "delta_before_m": round(delta_m, 5) if isfinite(delta_m) else None,
        "output_zip": str(dest),
    }
