"""Visual evaluation, ZIP asset inspection, BeamNG screenshot capture, and contact sheets.

This module is strictly opt-in and separate from headless runtime validation
in ``beam_runtime.py`` (whose ``LIGHT_VALIDATION_ARGS`` remain untouched).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from .child import launch_child
import tempfile
import time
from typing import Callable, Sequence
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image, ImageDraw, ImageFont

from .beam_runtime import (
    _lua_identifier,
    _lua_string,
    build_launch_command,
    resolve_beamng_executable,
)
from .beam_validation import _ColladaBuilder, _JBeamParser, validate_beamng_export

DEFAULT_CAPTURE_LEVEL = "smallgrid"
DEFAULT_EXTENSION_NAME = "automationSeedVisualEval"
DEFAULT_MANIFEST_FILENAME = "visual_eval_manifest.json"
DEFAULT_SHOTS_SUBDIR = "visual_eval_shots"
STANDARD_VIEWS = ("front_3q", "rear_3q", "side_profile", "driver")
OPTIONAL_STEERED_VIEW = "driver_steered"

VIEW_LABELS = {
    "front_3q": "Front 3/4",
    "rear_3q": "Rear 3/4",
    "side_profile": "Side Profile",
    "driver": "Driver Camera",
    "driver_steered": "Driver (Steered)",
}

_DOLLAR_NUM_RE = re.compile(r"^\$=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)")
_FIXTURE_TOKEN_RE = re.compile(r"(?:efixturetype|eft_|fixture)", re.IGNORECASE)
_INTERIOR_TOKEN_RE = re.compile(
    r"(?:interior|cabin|dash|dashboard|steering|steerwheel|seat|console|cluster)",
    re.IGNORECASE,
)
_STEERING_TOKEN_RE = re.compile(r"steer", re.IGNORECASE)
_GLASS_TOKEN_RE = re.compile(r"(?:window|glass|windshield|windscreen)", re.IGNORECASE)
_PAINT_TOKEN_RE = re.compile(r"carpaint|\bpaint\b", re.IGNORECASE)


@dataclass(frozen=True)
class ZipVisualInspection:
    """Static visual/cockpit readiness report for an exported BeamNG vehicle ZIP.

    Note: Automation bakes static ``EFT_INTERIOR`` fixtures directly into the
    ``<prefix>_body0`` mesh inside ``.dae`` rather than emitting separate
    flexbodies, so ``interior_meshes`` captures unbaked/explicitly named
    interior nodes when present while baked cabins are verified via
    ``driver_camera`` and rendered BeamNG ``driver.png`` captures.
    """

    zip_path: str
    valid_zip: bool
    model: str | None
    dae_files: tuple[str, ...] = ()
    all_meshes: tuple[str, ...] = ()
    fixture_meshes: tuple[str, ...] = ()
    interior_meshes: tuple[str, ...] = ()
    steering_wheel_meshes: tuple[str, ...] = ()
    flexbody_meshes: tuple[str, ...] = ()
    steering_wheel_flexbodies: tuple[str, ...] = ()
    material_files: tuple[str, ...] = ()
    material_slots: tuple[dict, ...] = ()
    glass_materials: tuple[dict, ...] = ()
    paint_materials: tuple[dict, ...] = ()
    has_transparent_glass: bool = False
    cameras_internal: tuple[dict, ...] = ()
    driver_camera: dict | None = None
    has_driver_camera: bool = False
    props: tuple[dict, ...] = ()
    steering_wheel_props: tuple[dict, ...] = ()
    has_steering_wheel_binding: bool = False
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class VisualCaptureConfig:
    """Configuration for an isolated windowed BeamNG visual capture session."""

    level: str = DEFAULT_CAPTURE_LEVEL
    width: int = 1280
    height: int = 720
    graphics_quality: str = "Normal"
    extension_name: str = DEFAULT_EXTENSION_NAME
    manifest_filename: str = DEFAULT_MANIFEST_FILENAME
    shots_subdir: str = DEFAULT_SHOTS_SUBDIR
    timeout_seconds: float = 180.0
    spawn_timeout_seconds: float = 35.0
    settle_seconds: float = 1.5
    camera_settle_seconds: float = 0.45
    shot_timeout_seconds: float = 15.0
    fov_exterior: float = 38.0
    capture_steering_frame: bool = True
    cockpit_probe: bool = False
    detail_views: bool = False
    steering_input: float = 0.6
    dont_grab_focus: bool = True
    keep_userpath: bool = False
    userpath: Path | None = None
    extra_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class VisualCaptureExecutionResult:
    """Raw process execution result from a BeamNG visual capture launch."""

    exit_code: int | None
    timed_out: bool
    duration_seconds: float
    manifest: dict | None
    manifest_path: str | None = None
    stderr_tail: str = ""


@dataclass(frozen=True)
class VisualCaptureReport:
    """Result of capturing standard visual evaluation views for one vehicle ZIP."""

    captured: bool
    status: str
    model: str | None
    zip_path: str
    output_dir: str
    shots: dict[str, str] = field(default_factory=dict)
    shot_telemetry: tuple[dict, ...] = ()
    inspection: dict | None = None
    beamng_executable: str | None = None
    isolated_userpath: str | None = None
    command: tuple[str, ...] = ()
    manifest: dict | None = None
    duration_seconds: float | None = None
    process_exit_code: int | None = None
    failure_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    stderr_tail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ContactSheetVehicleEntry:
    """Metadata and shot paths for one vehicle row in a visual contact sheet."""

    shots: dict[str, Path | str]
    seed: str = ""
    job_id: str = ""
    body_type: str = ""
    style_family: str = ""
    steering_side: str = ""
    model: str = ""
    notes: str = ""


def _parse_numeric_expr(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        match = _DOLLAR_NUM_RE.match(value.strip())
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return None
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _extract_collada_mesh_names(data: bytes) -> tuple[str, ...]:
    root = ET.fromstring(data, parser=ET.XMLParser(target=_ColladaBuilder()))
    if root.tag.rsplit("}", 1)[-1] != "COLLADA":
        raise ValueError("expected a COLLADA document")
    names: set[str] = set()
    for geometry in root.findall(".//{*}geometry"):
        for key in ("id", "name"):
            val = geometry.get(key)
            if val:
                names.add(val)
    for node in root.findall(".//{*}node"):
        if node.find("{*}instance_geometry") is not None:
            for key in ("id", "name"):
                val = node.get(key)
                if val:
                    names.add(val)
    return tuple(sorted(names))


def _parse_cameras_internal(table: object) -> list[dict]:
    if not isinstance(table, list) or len(table) < 2:
        return []
    header = table[0] if isinstance(table[0], list) else []
    col_names = [str(col).rstrip(":") for col in header]
    modifiers: dict = {}
    entries: list[dict] = []
    for raw_row in table[1:]:
        if isinstance(raw_row, dict):
            modifiers.update(raw_row)
            continue
        if not isinstance(raw_row, list) or not raw_row:
            continue
        row_options = dict(modifiers)
        values = list(raw_row)
        if values and isinstance(values[-1], dict):
            row_options.update(values.pop())
        mapped: dict[str, object] = {}
        for idx, val in enumerate(values):
            key = col_names[idx] if idx < len(col_names) else f"col_{idx}"
            mapped[key] = val
        cam_type = str(mapped.get("type") or mapped.get("name") or "")
        ref_nodes = [
            str(mapped[k])
            for k in ("id1", "id2", "id3", "id4", "id5", "id6", "id7", "id8")
            if k in mapped and mapped[k] is not None
        ]
        is_driver = cam_type.lower() in {"dash", "driver"} or bool(row_options.get("cockpitCamera"))
        entries.append(
            {
                "type": cam_type,
                "x": mapped.get("x"),
                "y": mapped.get("y"),
                "z": mapped.get("z"),
                "x_numeric": _parse_numeric_expr(mapped.get("x")),
                "y_numeric": _parse_numeric_expr(mapped.get("y")),
                "z_numeric": _parse_numeric_expr(mapped.get("z")),
                "fov": mapped.get("fov"),
                "ref_nodes": ref_nodes,
                "options": row_options,
                "is_driver": is_driver,
                "right_hand_camera": row_options.get("rightHandCamera"),
            }
        )
    return entries


def _parse_props(table: object) -> list[dict]:
    if not isinstance(table, list) or len(table) < 2:
        return []
    header = table[0] if isinstance(table[0], list) else []
    col_names = [str(col).rstrip(":") for col in header]
    modifiers: dict = {}
    entries: list[dict] = []
    for raw_row in table[1:]:
        if isinstance(raw_row, dict):
            modifiers.update(raw_row)
            continue
        if not isinstance(raw_row, list) or not raw_row:
            continue
        row_options = dict(modifiers)
        values = list(raw_row)
        if values and isinstance(values[-1], dict):
            row_options.update(values.pop())
        mapped: dict[str, object] = {}
        for idx, val in enumerate(values):
            key = col_names[idx] if idx < len(col_names) else f"col_{idx}"
            mapped[key] = val
        entries.append(
            {
                "func": mapped.get("func"),
                "mesh": mapped.get("mesh"),
                "idRef": mapped.get("idRef"),
                "idX": mapped.get("idX"),
                "idY": mapped.get("idY"),
                "baseRotation": mapped.get("baseRotation"),
                "rotation": mapped.get("rotation"),
                "translation": mapped.get("translation"),
                "min": mapped.get("min"),
                "max": mapped.get("max"),
                "offset": mapped.get("offset"),
                "multiplier": mapped.get("multiplier"),
                "options": row_options,
            }
        )
    return entries


def _inspect_materials_doc(doc: dict) -> tuple[list[dict], list[dict], list[dict]]:
    slots: list[dict] = []
    glass: list[dict] = []
    paint: list[dict] = []
    for slot_key, entry in doc.items():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or slot_key)
        map_to = str(entry.get("mapTo") or "")
        stages = entry.get("Stages")
        stage0 = stages[0] if isinstance(stages, list) and stages and isinstance(stages[0], dict) else {}
        diffuse = stage0.get("diffuseColor")
        diffuse_alpha = (
            float(diffuse[3])
            if isinstance(diffuse, list) and len(diffuse) >= 4 and isinstance(diffuse[3], (int, float))
            else None
        )
        opacity_raw = stage0.get("opacityFactor")
        opacity_factor = float(opacity_raw) if isinstance(opacity_raw, (int, float)) else None
        translucent = bool(entry.get("translucent", False))
        alpha_ref = entry.get("alphaRef")
        slot_summary = {
            "name": name,
            "mapTo": map_to,
            "translucent": translucent,
            "alphaRef": alpha_ref,
            "diffuseColor": diffuse,
            "opacityFactor": opacity_factor,
            "roughnessFactor": stage0.get("roughnessFactor"),
            "metallicFactor": stage0.get("metallicFactor"),
            "clearCoatFactor": stage0.get("clearCoatFactor"),
        }
        slots.append(slot_summary)
        combined = f"{name} {map_to}"
        if _GLASS_TOKEN_RE.search(combined) or translucent:
            effective_alpha = opacity_factor if opacity_factor is not None else diffuse_alpha
            is_transparent = translucent and (effective_alpha is None or effective_alpha < 0.999)
            glass.append(
                {
                    "name": name,
                    "mapTo": map_to,
                    "translucent": translucent,
                    "alphaRef": alpha_ref,
                    "opacity_factor": opacity_factor,
                    "diffuse_alpha": diffuse_alpha,
                    "is_transparent": is_transparent,
                }
            )
        if _PAINT_TOKEN_RE.search(combined):
            paint.append(
                {
                    "name": name,
                    "diffuseColor": diffuse,
                    "metallicFactor": stage0.get("metallicFactor"),
                    "roughnessFactor": stage0.get("roughnessFactor"),
                    "clearCoatFactor": stage0.get("clearCoatFactor"),
                }
            )
    return slots, glass, paint


def inspect_vehicle_zip(
    zip_path: Path | str, *, expected_model: str | None = None
) -> ZipVisualInspection:
    """Inspect a BeamNG vehicle ZIP for fixtures, materials/glass, camerasInternal, and props."""
    path = Path(zip_path)
    static_report = validate_beamng_export(path, expected_model=expected_model)
    model = static_report.model or expected_model
    if not path.is_file():
        return ZipVisualInspection(
            zip_path=str(path),
            valid_zip=False,
            model=model,
            errors=(f"Vehicle ZIP does not exist: {path}",),
        )

    dae_files: list[str] = []
    all_meshes: set[str] = set()
    flexbodies: set[str] = set()
    material_files: list[str] = []
    material_slots: list[dict] = []
    glass_materials: list[dict] = []
    paint_materials: list[dict] = []
    cameras_internal: list[dict] = []
    props: list[dict] = []
    errors = list(static_report.errors)
    warnings = list(static_report.warnings)

    prefix = f"vehicles/{model}/".casefold() if model else "vehicles/"
    try:
        with zipfile.ZipFile(path, "r") as archive:
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                fname = entry.filename
                if not fname.casefold().startswith(prefix):
                    continue
                lower = fname.lower()
                if lower.endswith(".dae"):
                    dae_files.append(fname)
                    try:
                        all_meshes.update(_extract_collada_mesh_names(archive.read(entry)))
                    except (ValueError, ET.ParseError) as exc:
                        errors.append(f"{fname}: {exc}")
                elif lower.endswith(".materials.json"):
                    material_files.append(fname)
                    try:
                        doc = _JBeamParser(archive.read(entry), jbeam=False).object()
                        slots, glass, paint = _inspect_materials_doc(doc)
                        material_slots.extend(slots)
                        glass_materials.extend(glass)
                        paint_materials.extend(paint)
                    except (ValueError, UnicodeError) as exc:
                        errors.append(f"{fname}: {exc}")
                elif lower.endswith(".jbeam"):
                    try:
                        doc = _JBeamParser(archive.read(entry), jbeam=True).object()
                    except (ValueError, UnicodeError) as exc:
                        errors.append(f"{fname}: {exc}")
                        continue
                    for part in doc.values():
                        if not isinstance(part, dict):
                            continue
                        if "camerasInternal" in part:
                            cameras_internal.extend(_parse_cameras_internal(part["camerasInternal"]))
                        if "props" in part:
                            props.extend(_parse_props(part["props"]))
                        fb = part.get("flexbodies")
                        if isinstance(fb, list):
                            for row in fb[1:]:
                                if isinstance(row, list) and row and isinstance(row[0], str):
                                    flexbodies.add(row[0])
    except (OSError, zipfile.BadZipFile) as exc:
        errors.append(str(exc))

    sorted_meshes = tuple(sorted(all_meshes))
    fixture_meshes = tuple(name for name in sorted_meshes if _FIXTURE_TOKEN_RE.search(name))
    interior_meshes = tuple(name for name in sorted_meshes if _INTERIOR_TOKEN_RE.search(name))
    steering_meshes = tuple(name for name in sorted_meshes if _STEERING_TOKEN_RE.search(name))
    sorted_flexbodies = tuple(sorted(flexbodies))
    steering_flexbodies = tuple(name for name in sorted_flexbodies if _STEERING_TOKEN_RE.search(name))
    steering_props = tuple(
        p
        for p in props
        if (isinstance(p.get("func"), str) and _STEERING_TOKEN_RE.search(p["func"]))
        or (isinstance(p.get("mesh"), str) and _STEERING_TOKEN_RE.search(p["mesh"]))
    )
    driver_camera = next((c for c in cameras_internal if c.get("is_driver")), None)
    has_transparent_glass = any(bool(g.get("is_transparent")) for g in glass_materials)

    return ZipVisualInspection(
        zip_path=str(path),
        valid_zip=static_report.valid and not errors,
        model=model,
        dae_files=tuple(sorted(dae_files)),
        all_meshes=sorted_meshes,
        fixture_meshes=fixture_meshes,
        interior_meshes=interior_meshes,
        steering_wheel_meshes=steering_meshes,
        flexbody_meshes=sorted_flexbodies,
        steering_wheel_flexbodies=steering_flexbodies,
        material_files=tuple(sorted(material_files)),
        material_slots=tuple(material_slots),
        glass_materials=tuple(glass_materials),
        paint_materials=tuple(paint_materials),
        has_transparent_glass=has_transparent_glass,
        cameras_internal=tuple(cameras_internal),
        driver_camera=driver_camera,
        has_driver_camera=driver_camera is not None,
        props=tuple(props),
        steering_wheel_props=steering_props,
        has_steering_wheel_binding=bool(steering_props),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def render_visual_eval_extension(
    *,
    expected_model: str,
    config: VisualCaptureConfig = VisualCaptureConfig(),
    has_steering_wheel: bool = False,
) -> str:
    """Generate the local BeamNG GE Lua extension for multi-angle screenshot capture."""
    ext = _lua_identifier(config.extension_name)
    hard_timeout = max(30.0, float(config.timeout_seconds) - 10.0)
    capture_steering = "true" if (config.capture_steering_frame and has_steering_wheel) else "false"
    return f"""-- Auto-generated local BeamNG.drive visual evaluation extension for Automation Seed.
local M = {{}}

local EXPECTED_MODEL = {_lua_string(expected_model)}
local MANIFEST_FILE = {_lua_string(config.manifest_filename)}
local SHOTS_SUBDIR = {_lua_string(config.shots_subdir)}
local SPAWN_TIMEOUT_SEC = {float(config.spawn_timeout_seconds):.3f}
local SETTLE_SEC = {float(config.settle_seconds):.3f}
local CAMERA_SETTLE_SEC = {float(config.camera_settle_seconds):.3f}
local SHOT_TIMEOUT_SEC = {float(config.shot_timeout_seconds):.3f}
local HARD_TIMEOUT_SEC = {hard_timeout:.3f}
local FOV_EXTERIOR = {float(config.fov_exterior):.3f}
local CAPTURE_STEERING_FRAME = {capture_steering}
local STEERING_INPUT = {float(config.steering_input):.3f}

local state = {{
  phase = "wait_spawn",
  wallElapsed = 0.0,
  phaseElapsed = 0.0,
  shutdownDelay = 0.0,
  finalized = false,
  spawned = false,
  spawnedModel = nil,
  replacementRequested = false,
  screenshotDone = false,
  vehCenter = nil,
  vehHalfExtents = nil,
  vehPos = nil,
  driverCamName = nil,
  shots = {{}},
  shotIndex = 1,
  shotRecords = {{}},
  currentTelemetry = nil,
  timedOut = false,
  error = nil,
}}

local function isFinite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function vec3ToList(v)
  if not v then return nil end
  return {{ v.x, v.y, v.z }}
end

local function quatToList(q)
  if not q then return nil end
  return {{ q.x, q.y, q.z, q.w }}
end

local function restoreVisibility()
  if gameplay_markerInteraction and gameplay_markerInteraction.setMarkersVisibleTemporary then
    gameplay_markerInteraction.setMarkersVisibleTemporary(true)
  end
  if ui_visibility then
    if ui_visibility.setCef then ui_visibility.setCef(true) end
    if ui_visibility.setImgui then ui_visibility.setImgui(true) end
  end
end

local function writeManifestAndStop()
  if state.finalized then
    return
  end
  state.finalized = true
  restoreVisibility()
  local selector = {{}}
  if state.spawned and core_vehicles and core_vehicles.getModel then
    local ok, entry = pcall(core_vehicles.getModel, EXPECTED_MODEL)
    if ok and entry then
      selector.name = (entry.model or {{}}).Name
      selector.configurations = {{}}
      for _, config in pairs(entry.configs or {{}}) do
        table.insert(selector.configurations, config.Configuration or config.key or "")
      end
    end
  end
  local manifest = {{
    selector = selector,
    schema_version = 1,
    expected_model = EXPECTED_MODEL,
    spawned = state.spawned,
    spawned_model = state.spawnedModel,
    vehicle_pos = state.vehPos,
    oobb_center = state.vehCenter,
    oobb_half_extents = state.vehHalfExtents,
    driver_camera_name = state.driverCamName,
    capture_steering_frame = CAPTURE_STEERING_FRAME,
    shots = state.shotRecords,
    wall_elapsed_seconds = state.wallElapsed,
    final_phase = state.phase,
    timed_out = state.timedOut,
    error = state.error,
  }}
  if jsonWriteFile then
    jsonWriteFile(MANIFEST_FILE, manifest, true)
  end
  state.phase = "shutdown"
  state.shutdownDelay = 0.25
end

local function computeExteriorPose(veh, kind)
  local oobb = veh:getSpawnWorldOOBB()
  local center = vec3(oobb:getCenter())
  local he = oobb:getHalfExtents()
  local fwd = vec3(veh:getDirectionVector()):normalized()
  local up = vec3(veh:getDirectionVectorUp()):normalized()
  local right = fwd:cross(up):normalized()
  local target = center + up * (he.z * 0.05)
  local radius = math.sqrt(he.x * he.x + he.y * he.y + he.z * he.z)
  local d34 = math.max(3.6, radius * 2.15)
  local dSide = math.max(3.8, math.max(he.y, radius * 0.85) * 2.45)

  local offsetDir
  local dist
  if kind == "front_mark" or kind == "rear_marks" or kind == "outlets" then
    local sign = kind == "front_mark" and 1 or -1
    local elevation = kind == "outlets" and -0.56 or 0.03
    target = center + fwd * (he.y * sign) + up * (he.z * elevation)
    local pos = target + fwd * (sign * 1.25) + up * 0.10
    return pos, quatFromDir((target - pos):normalized(), up)
  elseif kind == "rear_cabin" then
    local pos = center + fwd * 0.26 + up * (he.z * 0.49)
    target = center - fwd * 0.90 - up * 0.035
    return pos, quatFromDir((target - pos):normalized(), up)
  elseif kind == "accessory" then
    target = center + fwd * (he.y * 0.34) + right * he.x + up * (he.z * 0.23)
    local pos = target + right * 1.42 + fwd * 0.27
    return pos, quatFromDir((target - pos):normalized(), up)
  elseif kind == "flank" then
    target = center + fwd * (he.y * 0.45) - right * he.x
    local pos = target - right * 1.2
    return pos, quatFromDir((target - pos):normalized(), up)
  elseif kind == "front_3q" then
    offsetDir = (fwd * 0.78 + right * 0.58 + up * 0.22):normalized()
    dist = d34
  elseif kind == "underside" then
    offsetDir = (-up + fwd * 0.06):normalized()
    dist = math.max(dSide, he.y * 3.65)
  elseif kind == "rear_3q" then
    offsetDir = (-fwd * 0.78 - right * 0.58 + up * 0.22):normalized()
    dist = d34
  else
    offsetDir = (-right * 0.99 + up * 0.10):normalized()
    dist = dSide
  end
  local camPos = center + offsetDir * dist
  local lookDir = (target - camPos):normalized()
  local camRot = quatFromDir(lookDir, vec3(0, 0, 1))
  return camPos, camRot
end

local function buildShotPlan(veh)
  local oobb = veh:getSpawnWorldOOBB()
  state.vehCenter = vec3ToList(vec3(oobb:getCenter()))
  state.vehHalfExtents = vec3ToList(oobb:getHalfExtents())
  state.vehPos = vec3ToList(veh:getPosition())

  local driverCamName = "driver"
  if core_camera and core_camera.getDriverCameraNameById then
    local resolved = core_camera.getDriverCameraNameById(veh:getId())
    if type(resolved) == "string" and resolved ~= "" then
      driverCamName = resolved
    end
  end
  state.driverCamName = driverCamName

  local shots = {{
    {{ name = "front_3q", mode = "free", kind = "front_3q", fov = FOV_EXTERIOR }},
    {{ name = "rear_3q", mode = "free", kind = "rear_3q", fov = FOV_EXTERIOR }},
    {{ name = "side_profile", mode = "free", kind = "side_profile", fov = FOV_EXTERIOR }},
    {{ name = "driver", mode = "driver", camName = driverCamName }},
  }}
  if {str(config.detail_views).lower()} then
    for _, detail in ipairs({{{{"front_mark", 29}}, {{"rear_marks", 32}}, {{"flank", 32}}, {{"outlets", 49}}, {{"rear_cabin", 83}}, {{"accessory", 54}}}}) do
      table.insert(shots, #shots, {{name=detail[1], mode="free", kind=detail[1], fov=detail[2]}})
    end
  end
  if CAPTURE_STEERING_FRAME then
    table.insert(shots, {{
      name = "driver_steered",
      mode = "driver",
      camName = driverCamName,
      steering = STEERING_INPUT,
    }})
  end
  if {str(config.cockpit_probe).lower()} then
    table.insert(shots, 4, {{ name = "underside", mode = "free", kind = "underside", fov = FOV_EXTERIOR }})
    for _, step in ipairs({{{{"left", -0.25}}, {{"center", 0}}, {{"drive", 0}}, {{"faster", 0}}}}) do
      table.insert(shots, {{name=step[1], mode="driver", camName=driverCamName, steering=step[2]}})
    end
  end
  state.shots = shots
  state.shotIndex = 1
end

local function applyShotCamera(veh, shot)
  if not core_camera then
    return
  end
  if shot.mode == "free" then
    local camPos, camRot = computeExteriorPose(veh, shot.kind)
    core_camera.setGlobalCameraByName("free", false)
    if core_camera.setSmoothedCam then
      core_camera.setSmoothedCam(0, false)
    end
    if core_camera.setPosRot then
      core_camera.setPosRot(0, camPos.x, camPos.y, camPos.z, camRot.x, camRot.y, camRot.z, camRot.w)
    end
    if core_camera.setFOV then
      core_camera.setFOV(0, shot.fov)
    end
  else
    core_camera.setByName(0, shot.camName or "driver", false)
    if shot.name == "drive" then
      veh:queueLuaCommand([[controller.mainController.setGearboxMode("arcade")
        input.event("parkingbrake",0,1)
        input.event("brake",0,1)
        input.event("throttle",0.85,1)]])
    end
    if shot.steering ~= nil then
      veh:queueLuaCommand(string.format(
        "if input and input.event then input.event('steering', %.3f, 1) end",
        shot.steering
      ))
    else
      veh:queueLuaCommand("if input and input.event then input.event('steering', 0.0, 1) end")
    end
  end
end

local function readCameraTelemetry()
  if not core_camera then
    return {{}}
  end
  local pos = core_camera.getPosition and core_camera.getPosition() or nil
  local rot = core_camera.getQuat and core_camera.getQuat() or nil
  local fov = core_camera.getFovDeg and core_camera.getFovDeg() or nil
  local activeCam = core_camera.getActiveCamName and core_camera.getActiveCamName(0) or nil
  return {{
    active_cam = activeCam,
    camera_pos = vec3ToList(pos),
    camera_rot = quatToList(rot),
    fov_deg = fov,
  }}
end

function M.onScreenshotAllDone()
  state.screenshotDone = true
end

function M.onUpdate(dtReal, dtSim)
  local realStep = isFinite(dtReal) and math.max(0.0, dtReal) or 0.0
  local simStep = isFinite(dtSim) and math.max(0.0, dtSim) or 0.0
  state.wallElapsed = state.wallElapsed + realStep

  if state.phase == "shutdown" then
    state.shutdownDelay = state.shutdownDelay - realStep
    if state.shutdownDelay <= 0.0 and shutdown then
      shutdown(0)
    end
    return
  end

  if state.wallElapsed >= HARD_TIMEOUT_SEC then
    state.timedOut = true
    state.error = "visual_eval_hard_timeout"
    writeManifestAndStop()
    return
  end

  local veh = be and be:getPlayerVehicle(0) or nil
  if state.phase == "wait_spawn" then
    state.phaseElapsed = state.phaseElapsed + realStep
    local activeModel = veh and veh.getJBeamFilename and veh:getJBeamFilename() or nil
    if activeModel == EXPECTED_MODEL then
      state.spawned = true
      state.spawnedModel = activeModel
      state.phase = "settle"
      state.phaseElapsed = 0.0
    elseif state.phaseElapsed >= SPAWN_TIMEOUT_SEC then
      state.spawnedModel = activeModel
      state.timedOut = true
      state.error = "spawn_timeout"
      writeManifestAndStop()
    elseif veh and not state.replacementRequested and core_vehicles and FS
        and FS:fileExists("/vehicles/" .. EXPECTED_MODEL .. "/info.json") then
      local model = core_vehicles.getModel(EXPECTED_MODEL)
      if model and model.model then
        state.replacementRequested = true
        core_vehicles.replaceVehicle(EXPECTED_MODEL, {{}})
      end
    end
    return
  end

  if veh == nil then
    state.error = "vehicle_lost"
    writeManifestAndStop()
    return
  end

  if state.phase == "settle" then
    state.phaseElapsed = state.phaseElapsed + simStep
    if state.phaseElapsed >= SETTLE_SEC then
      if FS and not FS:directoryExists(SHOTS_SUBDIR) then
        FS:directoryCreate(SHOTS_SUBDIR, true)
      end
      if ui_visibility then
        if ui_visibility.setCef then ui_visibility.setCef(false) end
        if ui_visibility.setImgui then ui_visibility.setImgui(false) end
      end
      if gameplay_markerInteraction and gameplay_markerInteraction.setMarkersVisibleTemporary then
        gameplay_markerInteraction.setMarkersVisibleTemporary(false)
      end
      buildShotPlan(veh)
      state.phase = "setup_shot"
      state.phaseElapsed = 0.0
    end
    return
  end

  local shot = state.shots[state.shotIndex]
  if not shot then
    state.phase = "completed"
    writeManifestAndStop()
    return
  end

  if state.phase == "setup_shot" then
    applyShotCamera(veh, shot)
    state.phase = "camera_settle"
    state.phaseElapsed = 0.0
  elseif state.phase == "camera_settle" then
    state.phaseElapsed = state.phaseElapsed + realStep
    if shot.mode == "free" then
      applyShotCamera(veh, shot)
    end
    if state.phaseElapsed >= CAMERA_SETTLE_SEC + ((state.shotIndex == 1 or shot.name == "faster") and 4 or 0) then
      state.currentTelemetry = readCameraTelemetry()
      if {str(config.cockpit_probe).lower()} then
        veh:queueLuaCommand("log('I','cockpitSample','"..shot.name.." '..dumps({{electrics.values.steering,electrics.values.wheelspeed,electrics.values.rpm}}))")
      end
      state.screenshotDone = false
      local relNoExt = SHOTS_SUBDIR .. "/" .. shot.name
      if screenshot and screenshot.doScreenshot then
        screenshot.doScreenshot(nil, nil, relNoExt, "png")
        state.phase = "wait_capture"
        state.phaseElapsed = 0.0
      else
        table.insert(state.shotRecords, {{
          name = shot.name,
          mode = shot.mode,
          rel_path = relNoExt .. ".png",
          captured = false,
          active_cam = state.currentTelemetry.active_cam,
          camera_pos = state.currentTelemetry.camera_pos,
          camera_rot = state.currentTelemetry.camera_rot,
          fov_deg = state.currentTelemetry.fov_deg,
          error = "screenshot_api_unavailable",
        }})
        state.shotIndex = state.shotIndex + 1
        state.phase = "setup_shot"
      end
    end
  elseif state.phase == "wait_capture" then
    state.phaseElapsed = state.phaseElapsed + realStep
    local relPng = SHOTS_SUBDIR .. "/" .. shot.name .. ".png"
    local exists = FS and FS:fileExists(relPng) and (FS:fileSize(relPng) or 0) > 0
    if (state.screenshotDone and exists) or (exists and state.phaseElapsed >= 1.5) then
      table.insert(state.shotRecords, {{
        name = shot.name,
        mode = shot.mode,
        rel_path = relPng,
        captured = true,
        active_cam = state.currentTelemetry.active_cam,
        camera_pos = state.currentTelemetry.camera_pos,
        camera_rot = state.currentTelemetry.camera_rot,
        fov_deg = state.currentTelemetry.fov_deg,
        error = nil,
      }})
      state.shotIndex = state.shotIndex + 1
      state.phase = "setup_shot"
      state.phaseElapsed = 0.0
    elseif state.phaseElapsed >= SHOT_TIMEOUT_SEC then
      table.insert(state.shotRecords, {{
        name = shot.name,
        mode = shot.mode,
        rel_path = relPng,
        captured = exists,
        active_cam = state.currentTelemetry.active_cam,
        camera_pos = state.currentTelemetry.camera_pos,
        camera_rot = state.currentTelemetry.camera_rot,
        fov_deg = state.currentTelemetry.fov_deg,
        error = exists and nil or "screenshot_timeout",
      }})
      state.shotIndex = state.shotIndex + 1
      state.phase = "setup_shot"
      state.phaseElapsed = 0.0
    end
  end
end

function M.onExtensionLoaded()
  log("I", "{ext}", "Loaded Automation Seed visual evaluation extension for " .. EXPECTED_MODEL)
end

return M
"""


def prepare_visual_userpath(
    userpath: Path,
    *,
    zip_path: Path,
    expected_model: str,
    config: VisualCaptureConfig = VisualCaptureConfig(),
    has_steering_wheel: bool = False,
) -> dict[str, Path]:
    """Create an isolated BeamNG userpath configured for windowed visual capture."""
    profile = userpath / "current"
    mods_dir = profile / "mods"
    ext_dir = profile / "lua" / "ge" / "extensions"
    settings_dir = profile / "settings"
    mods_dir.mkdir(parents=True, exist_ok=True)
    ext_dir.mkdir(parents=True, exist_ok=True)
    settings_dir.mkdir(parents=True, exist_ok=True)

    settings_path = settings_dir / "settings.json"
    settings_payload = {
        "GraphicDisplayModes": "Window",
        "GraphicDisplayResolutions": f"{int(config.width)} {int(config.height)}",
        "GraphicOverallQuality": config.graphics_quality,
        "screenshotFormat": "png",
        "vsync": False,
    }
    settings_path.write_text(json.dumps(settings_payload, indent=2), encoding="utf-8")

    staged_zip = mods_dir / f"camso_{expected_model}.zip"
    shutil.copy2(zip_path, staged_zip)

    extension_path = ext_dir / f"{config.extension_name}.lua"
    extension_source = render_visual_eval_extension(
        expected_model=expected_model,
        config=config,
        has_steering_wheel=has_steering_wheel,
    )
    extension_path.write_text(extension_source, encoding="utf-8", newline="\n")

    return {
        "userpath": userpath,
        "profile": profile,
        "settings_path": settings_path,
        "staged_zip": staged_zip,
        "extension_path": extension_path,
        "expected_manifest_path": userpath / config.manifest_filename,
    }


def _find_file_under(root: Path, filename: str) -> Path | None:
    direct = root / filename
    if direct.is_file():
        return direct
    for candidate in sorted(root.rglob(filename)):
        if candidate.is_file():
            return candidate
    return None


def _run_visual_capture_process(
    command: list[str],
    userpath: Path,
    config: VisualCaptureConfig,
) -> VisualCaptureExecutionResult:
    start = time.perf_counter()
    userpath.mkdir(parents=True, exist_ok=True)
    stdout_path = userpath / "beamng_visual_stdout.log"
    stderr_path = userpath / "beamng_visual_stderr.log"
    stdout_stream = stdout_path.open("wb")
    stderr_stream = stderr_path.open("wb")
    try:
        proc = launch_child(command, stdout=stdout_stream, stderr=stderr_stream)
    except BaseException:
        stdout_stream.close()
        stderr_stream.close()
        raise

    timed_out = False
    manifest_file: Path | None = None
    try:
        deadline = start + float(config.timeout_seconds)
        while True:
            rc = proc.poll()
            if manifest_file is None:
                manifest_file = _find_file_under(userpath, config.manifest_filename)
            if rc is not None:
                break
            if manifest_file is not None:
                try:
                    proc.wait(timeout=10.0)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5.0)
                break
            if time.perf_counter() >= deadline:
                timed_out = True
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5.0)
                break
            time.sleep(0.25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        stdout_stream.close()
        stderr_stream.close()

    duration = round(time.perf_counter() - start, 3)
    try:
        with stderr_path.open("rb") as stream:
            stream.seek(max(0, stderr_path.stat().st_size - 2000))
            stderr_tail = stream.read().decode("utf-8", errors="replace")
    except OSError:
        stderr_tail = ""

    if manifest_file is None:
        manifest_file = _find_file_under(userpath, config.manifest_filename)

    manifest = None
    if manifest_file is not None:
        try:
            parsed = json.loads(manifest_file.read_text("utf-8-sig"))
            if isinstance(parsed, dict):
                manifest = parsed
        except (OSError, json.JSONDecodeError):
            manifest = None

    return VisualCaptureExecutionResult(
        exit_code=proc.returncode,
        timed_out=timed_out,
        duration_seconds=duration,
        manifest=manifest,
        manifest_path=str(manifest_file) if manifest_file is not None else None,
        stderr_tail=stderr_tail,
    )


def _collect_captured_shots(
    *,
    userpath: Path,
    output_dir: Path,
    manifest: dict | None,
    config: VisualCaptureConfig,
) -> tuple[dict[str, str], tuple[dict, ...], list[str]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    shots_out: dict[str, str] = {}
    telemetry: list[dict] = []
    failures: list[str] = []

    raw_shots = manifest.get("shots") if isinstance(manifest, dict) else None
    if not isinstance(raw_shots, list):
        failures.append("Visual capture manifest did not record any shots.")
        return shots_out, tuple(telemetry), failures

    for item in raw_shots:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        rel_path = str(item.get("rel_path") or f"{config.shots_subdir}/{name}.png")
        filename = Path(rel_path).name
        found = _find_file_under(userpath, filename)
        copied_path: str | None = None
        if found is not None and found.stat().st_size > 0:
            dest = output_dir / filename
            shutil.copy2(found, dest)
            shots_out[name] = str(dest)
            copied_path = str(dest)
        elif item.get("error"):
            failures.append(f"Shot {name!r} failed: {item['error']}.")
        else:
            failures.append(f"Shot {name!r} PNG was not produced.")
        telemetry.append({**item, "output_path": copied_path})

    for required in STANDARD_VIEWS:
        if required not in shots_out:
            failures.append(f"Required view {required!r} is missing from captured shots.")
    return shots_out, tuple(telemetry), failures


def capture_vehicle_views(
    zip_path: Path | str,
    output_dir: Path | str,
    *,
    expected_model: str | None = None,
    config: VisualCaptureConfig | None = None,
    beamng_info: dict | None = None,
    runner: Callable[[list[str], Path, VisualCaptureConfig], VisualCaptureExecutionResult] | None = None,
) -> VisualCaptureReport:
    """Inspect a vehicle ZIP and capture 4+ standard BeamNG screenshots in an isolated profile."""
    cfg = config or VisualCaptureConfig()
    archive_path = Path(zip_path).resolve()
    out_dir = Path(output_dir).resolve()

    inspection = inspect_vehicle_zip(archive_path, expected_model=expected_model)
    model = inspection.model or expected_model
    executable = resolve_beamng_executable(beamng_info)

    if executable is None:
        return VisualCaptureReport(
            captured=False,
            status="blocked_game_absent",
            model=model,
            zip_path=str(archive_path),
            output_dir=str(out_dir),
            inspection=inspection.to_dict(),
            failure_reasons=(
                *inspection.errors,
                "BeamNG.drive is not installed locally; visual capture is blocked.",
            ),
            warnings=inspection.warnings,
        )

    if not inspection.valid_zip or not model:
        return VisualCaptureReport(
            captured=False,
            status="failed",
            model=model,
            zip_path=str(archive_path),
            output_dir=str(out_dir),
            inspection=inspection.to_dict(),
            beamng_executable=str(executable),
            failure_reasons=inspection.errors or ("Static BeamNG export validation failed.",),
            warnings=inspection.warnings,
        )

    cleanup_root: Path | None = None
    if cfg.userpath is not None:
        userpath = Path(cfg.userpath).resolve()
        userpath.mkdir(parents=True, exist_ok=True)
    else:
        temp_root = Path(tempfile.mkdtemp(prefix="automation_seed_visual_"))
        userpath = temp_root / "userpath"
        if not cfg.keep_userpath:
            cleanup_root = temp_root

    try:
        prepare_visual_userpath(
            userpath,
            zip_path=archive_path,
            expected_model=model,
            config=cfg,
            has_steering_wheel=inspection.has_steering_wheel_binding,
        )
        extra_args = (
            ("-dont-grab-window-focus", *cfg.extra_args)
            if cfg.dont_grab_focus and "-dont-grab-window-focus" not in cfg.extra_args
            else cfg.extra_args
        )
        command = build_launch_command(
            executable,
            userpath=userpath,
            model=model,
            level=cfg.level,
            extension_name=cfg.extension_name,
            extra_args=extra_args,
        )
        exec_fn = runner or _run_visual_capture_process
        execution = exec_fn(command, userpath, cfg)

        failures: list[str] = []
        if execution.timed_out:
            failures.append("BeamNG.drive visual capture timed out.")
        if execution.manifest is None:
            failures.append("BeamNG.drive exited without writing visual capture manifest.")
        elif execution.manifest.get("error"):
            failures.append(f"Visual capture error: {execution.manifest['error']}.")

        shots_out, telemetry, shot_failures = _collect_captured_shots(
            userpath=userpath,
            output_dir=out_dir,
            manifest=execution.manifest,
            config=cfg,
        )
        failures.extend(shot_failures)
        if cfg.cockpit_probe:
            log = _find_file_under(userpath, "beamng.log")
            samples = {}
            if log:
                for line in log.read_text("utf-8", errors="replace").splitlines():
                    if "libbeamng.cockpitSample:" in line:
                        name, _, data = line.rsplit("|", 1)[-1].strip().partition(" ")
                        values = data.strip("{} ").split(",")
                        if len(values) == 3:
                            samples[name] = dict(zip(("steering_deg", "wheelspeed_mps", "rpm"), map(float, values)))
            (out_dir / "electrics.json").write_text(json.dumps(samples, indent=2), encoding="utf-8")
            for name in ("driver", "driver_steered", "left", "center", "drive", "faster"):
                if name not in samples or name not in shots_out:
                    failures.append(f"Missing cockpit evidence for {name}")

        if execution.manifest is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest_copy = out_dir / cfg.manifest_filename
            manifest_copy.write_text(
                json.dumps(
                    {
                        "inspection": inspection.to_dict(),
                        "capture": execution.manifest,
                        "shots": shots_out,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

        success = not failures and all(v in shots_out for v in STANDARD_VIEWS)
        return VisualCaptureReport(
            captured=success,
            status="passed" if success else "failed",
            model=model,
            zip_path=str(archive_path),
            output_dir=str(out_dir),
            shots=shots_out,
            shot_telemetry=telemetry,
            inspection=inspection.to_dict(),
            beamng_executable=str(executable),
            isolated_userpath=str(userpath),
            command=tuple(command),
            manifest=execution.manifest,
            duration_seconds=execution.duration_seconds,
            process_exit_code=execution.exit_code,
            failure_reasons=tuple(failures),
            warnings=inspection.warnings,
            stderr_tail=execution.stderr_tail,
        )
    finally:
        if cleanup_root is not None:
            shutil.rmtree(cleanup_root, ignore_errors=True)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf"]
    )
    if os.name == "nt":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for name in candidates:
            font_path = fonts_dir / name
            if font_path.is_file():
                try:
                    return ImageFont.truetype(str(font_path), size=size)
                except OSError:
                    continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_contact_sheet(
    entries: Sequence[ContactSheetVehicleEntry],
    output_path: Path | str,
    *,
    title: str = "Automation Seed Visual Evaluation",
    tile_size: tuple[int, int] = (480, 270),
    views: Sequence[str] | None = None,
) -> Path:
    """Build a labeled Pillow contact sheet PNG across a batch of captured vehicles."""
    if not entries:
        raise ValueError("At least one vehicle entry is required to build a contact sheet.")

    if views is None:
        has_steered = any(OPTIONAL_STEERED_VIEW in entry.shots for entry in entries)
        view_order = (*STANDARD_VIEWS, OPTIONAL_STEERED_VIEW) if has_steered else STANDARD_VIEWS
    else:
        view_order = tuple(views)

    tile_w, tile_h = int(tile_size[0]), int(tile_size[1])
    pad = 16
    sidebar_w = 270
    header_h = 54
    col_label_h = 28
    row_h = tile_h + col_label_h + pad

    canvas_w = pad + sidebar_w + len(view_order) * (tile_w + pad)
    canvas_h = header_h + pad + len(entries) * row_h

    canvas = Image.new("RGB", (canvas_w, canvas_h), (22, 25, 32))
    draw = ImageDraw.Draw(canvas)
    title_font = _load_font(22, bold=True)
    header_font = _load_font(15, bold=True)
    body_font = _load_font(14, bold=False)

    draw.text((pad, 14), title, fill=(240, 244, 248), font=title_font)

    for row_idx, entry in enumerate(entries):
        y0 = header_h + row_idx * row_h
        meta_box = (pad, y0 + col_label_h, pad + sidebar_w - pad, y0 + col_label_h + tile_h)
        draw.rectangle(meta_box, fill=(32, 37, 48), outline=(58, 66, 82), width=1)

        meta_lines = [
            f"Seed: {entry.seed or '-'}",
            f"Job: {entry.job_id or '-'}",
            f"Body: {entry.body_type or '-'}",
            f"Style: {entry.style_family or '-'}",
            f"Steering: {entry.steering_side or '-'}",
        ]
        if entry.model:
            meta_lines.append(f"Model: {entry.model}")
        if entry.notes:
            meta_lines.append(entry.notes)

        text_y = y0 + col_label_h + 14
        for idx, line in enumerate(meta_lines):
            font = header_font if idx == 0 else body_font
            color = (245, 247, 250) if idx == 0 else (202, 210, 224)
            draw.text((pad + 12, text_y), line[:34], fill=color, font=font)
            text_y += 24

        for col_idx, view_key in enumerate(view_order):
            x0 = pad + sidebar_w + col_idx * (tile_w + pad)
            label = VIEW_LABELS.get(view_key, view_key)
            draw.text((x0 + 4, y0 + 4), label, fill=(190, 200, 216), font=header_font)

            tile_box = (x0, y0 + col_label_h, x0 + tile_w, y0 + col_label_h + tile_h)
            shot_raw = entry.shots.get(view_key)
            loaded = False
            if shot_raw is not None:
                shot_path = Path(shot_raw)
                if shot_path.is_file():
                    try:
                        with Image.open(shot_path) as img:
                            rgb = img.convert("RGB")
                            rgb.thumbnail((tile_w, tile_h), Image.Resampling.LANCZOS)
                            paste_x = x0 + (tile_w - rgb.width) // 2
                            paste_y = y0 + col_label_h + (tile_h - rgb.height) // 2
                            draw.rectangle(tile_box, fill=(14, 16, 20))
                            canvas.paste(rgb, (paste_x, paste_y))
                            loaded = True
                    except OSError:
                        loaded = False
            if not loaded:
                draw.rectangle(tile_box, fill=(40, 28, 32), outline=(140, 64, 72), width=1)
                draw.text(
                    (x0 + 16, y0 + col_label_h + tile_h // 2 - 10),
                    f"MISSING: {view_key}",
                    fill=(235, 175, 180),
                    font=header_font,
                )
            else:
                draw.rectangle(tile_box, outline=(58, 66, 82), width=1)

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest, format="PNG")
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect exported BeamNG vehicle ZIPs and capture visual evaluation renders."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    inspect_cmd = sub.add_parser("inspect", help="Inspect a vehicle ZIP without launching BeamNG.")
    inspect_cmd.add_argument("zip_path", type=Path)
    inspect_cmd.add_argument("--model", default=None)

    capture_cmd = sub.add_parser("capture", help="Capture 4+ standard BeamNG screenshots for a ZIP.")
    capture_cmd.add_argument("zip_path", type=Path)
    capture_cmd.add_argument("output_dir", type=Path)
    capture_cmd.add_argument("--model", default=None)
    capture_cmd.add_argument("--level", default=DEFAULT_CAPTURE_LEVEL)
    capture_cmd.add_argument("--width", type=int, default=1280)
    capture_cmd.add_argument("--height", type=int, default=720)
    capture_cmd.add_argument("--quality", default="Normal")
    capture_cmd.add_argument("--timeout", type=float, default=180.0)
    capture_cmd.add_argument("--userpath", type=Path, default=None)
    capture_cmd.add_argument("--keep-userpath", action="store_true")
    capture_cmd.add_argument("--cockpit-probe", action="store_true")
    capture_cmd.add_argument("--beamng-dir", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.command == "inspect":
        report = inspect_vehicle_zip(args.zip_path, expected_model=args.model)
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=True))
        return 0 if report.valid_zip else 1

    beamng_info = {"path": str(args.beamng_dir)} if args.beamng_dir is not None else None
    cfg = VisualCaptureConfig(
        level=args.level,
        width=args.width,
        height=args.height,
        graphics_quality=args.quality,
        timeout_seconds=args.timeout,
        userpath=args.userpath,
        keep_userpath=args.keep_userpath,
        cockpit_probe=args.cockpit_probe,
        camera_settle_seconds=1.1 if args.cockpit_probe else 0.45,
        steering_input=0.25 if args.cockpit_probe else 0.6,
    )
    report = capture_vehicle_views(
        args.zip_path,
        args.output_dir,
        expected_model=args.model,
        config=cfg,
        beamng_info=beamng_info,
    )
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=True))
    if report.status == "passed":
        return 0
    if report.status == "blocked_game_absent":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
