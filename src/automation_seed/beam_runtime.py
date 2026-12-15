"""Consumer Steam BeamNG.drive runtime validation bridge.

Clearly separates static ZIP validation from genuine BeamNG.drive runtime
execution (spawn, powertrain init, engine startup, stable idle, throttle
response, movement under own power, finite physics, responsive process).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from .child import launch_child
import sys
import tempfile
import time
from typing import Callable

from .beam_validation import BeamExportReport, validate_beamng_export
from .environment import BEAMNG, discover_beamng

RUNTIME_STATUS_PASSED = "passed"
RUNTIME_STATUS_FAILED = "failed"
RUNTIME_STATUS_BLOCKED_GAME_ABSENT = "blocked_game_absent"

DEFAULT_LEVEL = "smallgrid"
LIGHT_VALIDATION_ARGS = ("-headless", "-nosfx", "-batch", "-dont-grab-window-focus")
DEFAULT_EXTENSION_NAME = "automationSeedValidator"
DEFAULT_RESULT_FILENAME = "automation_seed_validation_result.json"

STEAM_INSTALL_URI = f"steam://install/{BEAMNG}"


@dataclass(frozen=True)
class RuntimeValidationConfig:
    level: str = DEFAULT_LEVEL
    extension_name: str = DEFAULT_EXTENSION_NAME
    result_filename: str = DEFAULT_RESULT_FILENAME
    timeout_seconds: float = 180.0
    spawn_timeout_seconds: float = 30.0
    powertrain_timeout_seconds: float = 15.0
    idle_seconds: float = 2.5
    drive_seconds: float = 6.0
    throttle_target: float = 0.85
    keep_userpath: bool = False
    userpath: Path | None = None
    extra_args: tuple[str, ...] = ()
    low_graphics: bool = False


@dataclass(frozen=True)
class RuntimeThresholds:
    """Pass/fail thresholds designed so slow/horrible cars PASS while
    unstartable, immobile, or broken-physics cars FAIL."""

    min_idle_rpm: float = 200.0
    min_throttle_rpm_delta: float = 100.0
    min_throttle_observed: float = 0.1
    min_displacement_m: float = 1.5
    min_peak_speed_mps: float = 0.5
    max_plausible_speed_mps: float = 250.0
    max_position_magnitude_m: float = 50000.0
    require_model_match: bool = True
    require_finite_physics: bool = True
    require_engine_running: bool = True
    require_responsive_process: bool = True


@dataclass(frozen=True)
class RuntimeExecutionResult:
    exit_code: int | None
    timed_out: bool
    duration_seconds: float
    telemetry: dict | None
    result_path: str | None = None
    stderr_tail: str = ""


@dataclass(frozen=True)
class BeamRuntimeReport:
    static_valid: bool
    runtime_executed: bool
    runtime_validated: bool
    runtime_status: str
    model: str | None
    zip_path: str
    static_report: dict | None = None
    beamng_executable: str | None = None
    isolated_userpath: str | None = None
    command: tuple[str, ...] = ()
    checks: dict[str, bool] = field(default_factory=dict)
    telemetry: dict | None = None
    failure_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    duration_seconds: float | None = None
    process_exit_code: int | None = None
    process_responsive: bool | None = None
    stderr_tail: str = ""
    enablement_command: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def enablement_command_for(zip_path: Path | str, *, model: str | None = None) -> str:
    """Return the exact documented enablement command for runtime validation."""
    quoted = str(Path(zip_path))
    if " " in quoted:
        quoted = f'"{quoted}"'
    model_flag = f" --model {model}" if model else ""
    return (
        f"Install BeamNG.drive via Steam ({STEAM_INSTALL_URI}), then run: "
        f"python -m automation_seed.beam_runtime {quoted}{model_flag}"
    )


def resolve_beamng_executable(beamng_info: dict | None = None) -> Path | None:
    """Resolve the runnable BeamNG.drive executable from discovery metadata."""
    info = discover_beamng() if beamng_info is None else beamng_info
    if not info:
        return None
    exe = info.get("executable")
    if exe:
        path = Path(exe)
        if path.is_file():
            return path
    install = info.get("path")
    if install:
        base = Path(install)
        for rel in ("Bin64/BeamNG.drive.x64.exe", "BeamNG.drive.exe"):
            candidate = base / rel
            if candidate.is_file():
                return candidate
    return None


def _lua_string(value: str) -> str:
    if any(ord(ch) < 0x20 for ch in value):
        raise ValueError(f"Unsupported control character in Lua string value: {value!r}")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


_LUA_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _lua_identifier(value: str) -> str:
    if not _LUA_IDENT_RE.match(value):
        raise ValueError(f"Invalid Lua extension identifier: {value!r}")
    return value


def build_launch_command(
    executable: Path | str,
    *,
    userpath: Path | str,
    model: str,
    level: str = DEFAULT_LEVEL,
    extension_name: str = DEFAULT_EXTENSION_NAME,
    extra_args: tuple[str, ...] = (),
) -> list[str]:
    """Construct the consumer Steam BeamNG.drive launch command."""
    if not model or not model.strip():
        raise ValueError("Vehicle model name is required to launch BeamNG.drive.")
    if not level or not level.strip():
        raise ValueError("Level name is required to launch BeamNG.drive.")
    ext = _lua_identifier(extension_name)
    return [
        str(Path(executable)),
        "-userpath",
        str(Path(userpath)),
        "-nolauncher",
        "-level",
        level,
        "-vehicle",
        model,
        "-onLevelLoad_ext",
        ext,
        *extra_args,
    ]


def render_validation_extension(
    *,
    expected_model: str,
    config: RuntimeValidationConfig = RuntimeValidationConfig(),
) -> str:
    """Generate the local BeamNG GE Lua validation extension."""
    ext = _lua_identifier(config.extension_name)
    hard_timeout = max(20.0, float(config.timeout_seconds) - 10.0)
    return f"""-- Auto-generated local BeamNG.drive runtime validator for Automation Seed.
local M = {{}}

local EXPECTED_MODEL = {_lua_string(expected_model)}
local RESULT_FILE = {_lua_string(config.result_filename)}
local SPAWN_TIMEOUT_SEC = {float(config.spawn_timeout_seconds):.3f}
local POWERTRAIN_TIMEOUT_SEC = {float(config.powertrain_timeout_seconds):.3f}
local IDLE_SEC = {float(config.idle_seconds):.3f}
local DRIVE_SEC = {float(config.drive_seconds):.3f}
local THROTTLE_TARGET = {float(config.throttle_target):.3f}
local HARD_TIMEOUT_SEC = {hard_timeout:.3f}
local POLL_INTERVAL_SEC = 0.20
local SPEED_ANOMALY_THRESHOLD_MPS = 250.0
local TOP_SPEED_SAMPLE_LIMIT = 10

local state = {{
  phase = "wait_spawn",
  wallElapsed = 0.0,
  phaseElapsed = 0.0,
  pollAccum = 0.0,
  shutdownDelay = 0.0,
  finalized = false,
  spawned = false,
  spawnedModel = nil,
  replacementRequested = false,
  groundRaySamples = 0,
  groundContactSamples = 0,
  powertrainInitialized = false,
  powertrainDeviceCount = 0,
  enginePresent = false,
  engineType = nil,
  engineRunning = false,
  engineRunningDuringIdle = false,
  engineDisabled = false,
  electricSamples = {{}},
  instabilityDetected = false,
  finitePhysics = true,
  nonfiniteReason = nil,
  startPos = nil,
  driveStartPos = nil,
  lastPos = nil,
  maxDisplacementM = 0.0,
  maxPosMagnitudeM = 0.0,
  peakSpeedMps = 0.0,
  peakSpeedAnyPhaseMps = 0.0,
  peakSpeedAnyPhase = nil,
  speedAnomalyCount = 0,
  topSpeedSamples = {{ }},
  peakWheelSpeedMps = 0.0,
  idleRpmSum = 0.0,
  idleRpmCount = 0,
  idleMinRpm = nil,
  idleMaxRpm = 0.0,
  peakDriveRpm = 0.0,
  maxThrottleObserved = 0.0,
  veTelemetrySamples = 0,
  driveSamples = {{}},
  geSamples = 0,
  timedOut = false,
  error = nil,
}}

local function isFinite(v)
  return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function checkVec3(v, label)
  if v == nil then
    return false
  end
  if not (isFinite(v.x) and isFinite(v.y) and isFinite(v.z)) then
    state.finitePhysics = false
    state.nonfiniteReason = label .. "_nonfinite"
    return false
  end
  return true
end

local function vec3Dist(a, b)
  local dx = a.x - b.x
  local dy = a.y - b.y
  local dz = a.z - b.z
  return math.sqrt(dx * dx + dy * dy + dz * dz)
end

local function vec3Len(v)
  return math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
end

local VE_PROBE_LUA = [[
  local devices = powertrain and powertrain.getDevices and powertrain.getDevices() or {{}}
  local devCount = 0
  local enginePresent = false
  local engineType = nil
  local engineDisabled = false
  local motors, combustion, motor = 0, 0, nil
  for _, d in pairs(devices) do
    devCount = devCount + 1
    local t = d.type or ""
    if t == "electricMotor" then
      motors, motor = motors + 1, d
    elseif t == "camsoEngine" or t == "combustionEngine" then
      combustion = combustion + 1
    end
    if t == "camsoEngine" or t == "combustionEngine" or t == "electricMotor" or d.name == "mainEngine" then
      enginePresent = true
      engineType = t
      if d.isDisabled or d.isBroken then
        engineDisabled = true
      end
    end
  end
  local ev = electrics and electrics.values or {{}}
  local box = powertrain.getDevice("gearbox") or {{}}
  local engine = powertrain.getDevice("mainEngine") or {{}}
  local instability = false
  if beamstate and beamstate.isInstabilityDetected then
    instability = true
  end
  local contact = false
  for _, wheel in pairs(wheels and wheels.wheels or {{}}) do
    if (wheel.contactMaterialID1 or -1) >= 0 then
      contact = true
      break
    end
  end
  local payload = {{
    powertrain_device_count = devCount,
    engine_present = enginePresent,
    engine_type = engineType,
    engine_disabled = engineDisabled,
    rpm = ev.rpm or 0,
    gear_index = ev.gearIndex,
    selected = ev.gear, actual = box.gearIndex, ratio = box.gearRatio,
    shifting = ev.isShifting, clutch = ev.clutchRatio, transmission = box.type,
    limiter = engine.revLimiterActive or false, requested = box.desiredGearIndex,
    mode = ev.gearboxMode, output_av = box.outputAV1,
    throttle = ev.throttle or ev.throttle_input or 0,
    wheelspeed = ev.wheelspeed or 0,
    airspeed = ev.airspeed or 0,
    running = (ev.running == true or ev.running == 1 or ev.engineRunning == 1 or (ev.rpm or 0) > 150),
    ignition_level = ev.ignitionLevel or 0,
    instability_detected = instability,
    wheel_contact = contact,
  }}
  if motor then
    local battery = energyStorage.getStorage("mainBattery") or {{}}
    local storageCount = 0
    for _ in pairs(energyStorage.getStorages()) do storageCount = storageCount + 1 end
    local loads = {{}}
    for _, w in pairs(wheels.wheels) do
      if w.name then loads[w.name] = w.downForce end
    end
    payload.electric = {{
      motors=motors, motor=motor.name, combustion=combustion, storages=storageCount,
      storage=battery.type, energy_j=battery.storedEnergy, capacity_j=battery.energyCapacity,
      wheel_torque_nm=wheels.wheelTorque, loads_n=loads,
      motor_rpm=math.abs(motor.outputAV1 or 0) * 9.549296596,
      gear=ev.gearIndex, ignition=ev.ignitionLevel,
      forward_mps=vec3(obj:getVelocity()):dot(obj:getDirectionVector())
    }}
  end
  obj:queueGameEngineLua("extensions.{ext}.onVehicleTelemetry(" .. string.format("%q", jsonEncode(payload)) .. ")")
]]

local VE_START_ENGINE_LUA = [[
  if controller and controller.mainController then
    if controller.mainController.setEngineIgnition then
      controller.mainController.setEngineIgnition(true)
    end
    if controller.mainController.setGearboxMode then
      controller.mainController.setGearboxMode("arcade")
    end
  end
  if electrics and electrics.setIgnitionLevel then
    electrics.setIgnitionLevel(3)
  end
  if input and input.event then
    input.event("parkingbrake", 0, 1)
    input.event("brake", 0, 1)
    input.event("throttle", 0, 1)
  end
]]

local VE_IDLE_LUA = [[
  if input and input.event then
    input.event("parkingbrake", 0, 1)
    input.event("brake", 0, 1)
    input.event("throttle", 0, 1)
  end
]]

local VE_DRIVE_LUA = string.format([[
  -- Mode is set once at startup. Re-selecting it aborts manual gearbox shifts.
  if input and input.event then
    input.event("parkingbrake", 0, 1)
    input.event("brake", 0, 1)
    input.event("throttle", %.3f, 1)
  end
]], THROTTLE_TARGET)

-- Arcade applies friction/regen braking, then engages reverse at rest.
local VE_BRAKE_LUA = [[
  input.event("throttle", 0, 1)
  input.event("brake", 1, 1)
]]

local function writeReportAndStop()
  if state.finalized then
    return
  end
  state.finalized = true
  local idleMean = nil
  if state.idleRpmCount > 0 then
    idleMean = state.idleRpmSum / state.idleRpmCount
  end
  local report = {{
    schema_version = 3,
    electric_samples = state.electricSamples,
    expected_model = EXPECTED_MODEL,
    spawned = state.spawned,
    spawned_model = state.spawnedModel,
    ground_ray_samples = state.groundRaySamples,
    ground_contact_samples = state.groundContactSamples,
    powertrain_initialized = state.powertrainInitialized,
    powertrain_device_count = state.powertrainDeviceCount,
    engine_present = state.enginePresent,
    engine_type = state.engineType,
    engine_running = state.engineRunning,
    engine_running_during_idle = state.engineRunningDuringIdle,
    engine_disabled = state.engineDisabled,
    idle_rpm_mean = idleMean,
    idle_rpm_min = state.idleMinRpm,
    idle_rpm_max = state.idleMaxRpm,
    peak_drive_rpm = state.peakDriveRpm,
    max_throttle_observed = state.maxThrottleObserved,
    max_displacement_m = state.maxDisplacementM,
    peak_speed_mps = state.peakSpeedMps,
    peak_speed_any_phase_mps = state.peakSpeedAnyPhaseMps,
    peak_speed_any_phase_phase = state.peakSpeedAnyPhase and state.peakSpeedAnyPhase.phase or nil,
    peak_speed_any_phase_wall_seconds = state.peakSpeedAnyPhase and state.peakSpeedAnyPhase.wall_seconds or nil,
    peak_speed_any_phase_phase_seconds = state.peakSpeedAnyPhase and state.peakSpeedAnyPhase.phase_seconds or nil,
    speed_anomaly_threshold_mps = SPEED_ANOMALY_THRESHOLD_MPS,
    speed_anomaly_count = state.speedAnomalyCount,
    top_speed_samples = state.topSpeedSamples,
    peak_wheelspeed_mps = state.peakWheelSpeedMps,
    max_position_magnitude_m = state.maxPosMagnitudeM,
    finite_physics = state.finitePhysics,
    nonfinite_reason = state.nonfiniteReason,
    instability_detected = state.instabilityDetected,
    ve_telemetry_samples = state.veTelemetrySamples,
    drive_samples = state.driveSamples,
    ge_samples = state.geSamples,
    wall_elapsed_seconds = state.wallElapsed,
    final_phase = state.phase,
    timed_out = state.timedOut,
    error = state.error,
  }}
  if jsonWriteFile then
    jsonWriteFile(RESULT_FILE, report, true)
  end
  state.phase = "shutdown"
  state.shutdownDelay = 0.25
end

function M.onVehicleTelemetry(encoded)
  if state.finalized or not encoded then
    return
  end
  local ok, data = pcall(jsonDecode, encoded)
  if not ok or type(data) ~= "table" then
    return
  end
  state.veTelemetrySamples = state.veTelemetrySamples + 1
  local devCount = tonumber(data.powertrain_device_count) or 0
  if devCount > 0 then
    state.powertrainInitialized = true
    if devCount > state.powertrainDeviceCount then
      state.powertrainDeviceCount = devCount
    end
  end
  if data.engine_present then
    state.enginePresent = true
    if type(data.engine_type) == "string" and data.engine_type ~= "" then
      state.engineType = data.engine_type
    end
  end
  if data.engine_disabled then
    state.engineDisabled = true
  end
  if data.electric and #state.electricSamples < 512 then
    data.electric.phase = state.phase
    data.electric.seconds = state.phaseElapsed
    table.insert(state.electricSamples, data.electric)
    if state.phase == "brake" and data.electric.gear == -1 and (data.electric.forward_mps or 0) < -1 then
      state.reversed = true
    end
  end
  if data.instability_detected then
    state.instabilityDetected = true
  end
  if (state.phase == "idle" or state.phase == "drive") and data.wheel_contact then
    state.groundContactSamples = state.groundContactSamples + 1
  end
  local rpm = data.rpm
  local throttle = data.throttle
  local wheelSpeed = data.wheelspeed
  if not (isFinite(rpm) and isFinite(throttle) and isFinite(wheelSpeed)) then
    state.finitePhysics = false
    state.nonfiniteReason = "ve_electrics_nonfinite"
    return
  end
  if data.running then
    state.engineRunning = true
  end
  if math.abs(wheelSpeed) > state.peakWheelSpeedMps then
    state.peakWheelSpeedMps = math.abs(wheelSpeed)
  end
  if state.phase == "idle" then
    state.idleRpmSum = state.idleRpmSum + rpm
    state.idleRpmCount = state.idleRpmCount + 1
    if state.idleMinRpm == nil or rpm < state.idleMinRpm then
      state.idleMinRpm = rpm
    end
    if rpm > state.idleMaxRpm then
      state.idleMaxRpm = rpm
    end
    if data.running then
      state.engineRunningDuringIdle = true
    end
  elseif state.phase == "drive" then
    if #state.driveSamples < 240 then
      table.insert(state.driveSamples, {{seconds=state.phaseElapsed, gear=data.gear_index,
        limiter=data.limiter, requested=data.requested, selected=data.selected, actual=data.actual, ratio=data.ratio, shifting=data.shifting,
        clutch=data.clutch, transmission=data.transmission, mode=data.mode, output_av=data.output_av,
        rpm=rpm, throttle=throttle, wheel_mps=wheelSpeed, air_mps=data.airspeed}})
    end
    if rpm > state.peakDriveRpm then
      state.peakDriveRpm = rpm
    end
    if throttle > state.maxThrottleObserved then
      state.maxThrottleObserved = throttle
    end
  end
end

local function sampleVehicle(veh)
  local pos = veh:getPosition()
  local vel = veh:getVelocity()
  if not (checkVec3(pos, "position") and checkVec3(vel, "velocity")) then
    return
  end
  state.geSamples = state.geSamples + 1
  local posMag = vec3Len(pos)
  if posMag > state.maxPosMagnitudeM then
    state.maxPosMagnitudeM = posMag
  end
  local speed = vec3Len(vel)
  if speed > state.peakSpeedAnyPhaseMps then
    state.peakSpeedAnyPhaseMps = speed
    state.peakSpeedAnyPhase = {{
      phase = state.phase,
      wall_seconds = state.wallElapsed,
      phase_seconds = state.phaseElapsed,
      speed_mps = speed,
    }}
  end
  if speed >= SPEED_ANOMALY_THRESHOLD_MPS then
    state.speedAnomalyCount = state.speedAnomalyCount + 1
  end
  if speed > 0.0 then
    local sample = {{
      phase = state.phase,
      wall_seconds = state.wallElapsed,
      phase_seconds = state.phaseElapsed,
      speed_mps = speed,
    }}
    local insertAt = #state.topSpeedSamples + 1
    for i, existing in ipairs(state.topSpeedSamples) do
      if speed > existing.speed_mps then
        insertAt = i
        break
      end
    end
    if insertAt <= TOP_SPEED_SAMPLE_LIMIT then
      table.insert(state.topSpeedSamples, insertAt, sample)
      if #state.topSpeedSamples > TOP_SPEED_SAMPLE_LIMIT then
        table.remove(state.topSpeedSamples)
      end
    end
  end
  -- Spawn settling can contain a one-frame contact/placement impulse. Assess
  -- speed plausibility only while throttle is intentionally applied; retain
  -- the all-phase maximum separately for diagnostics.
  if state.phase == "drive" and speed > state.peakSpeedMps then
    state.peakSpeedMps = speed
  end
  state.lastPos = {{ x = pos.x, y = pos.y, z = pos.z }}
  if state.startPos == nil then
    state.startPos = {{ x = pos.x, y = pos.y, z = pos.z }}
  end
  if state.phase == "drive" and state.driveStartPos ~= nil then
    local dist = vec3Dist(pos, state.driveStartPos)
    if dist > state.maxDisplacementM then
      state.maxDisplacementM = dist
    end
  end
end

function M.onUpdate(dtReal, dtSim)
  local realStep = isFinite(dtReal) and math.max(0.0, dtReal) or 0.0
  local simStep = isFinite(dtSim) and math.max(0.0, dtSim) or 0.0
  state.wallElapsed = state.wallElapsed + realStep

  if state.phase == "shutdown" then
    state.shutdownDelay = state.shutdownDelay - realStep
    if state.shutdownDelay <= 0.0 then
      if shutdown then
        shutdown(0)
      end
    end
    return
  end

  if state.wallElapsed >= HARD_TIMEOUT_SEC then
    state.timedOut = true
    state.error = "validation_hard_timeout"
    writeReportAndStop()
    return
  end

  local veh = be and be:getPlayerVehicle(0) or nil
  if state.phase == "wait_spawn" then
    state.phaseElapsed = state.phaseElapsed + realStep
    local activeModel = veh and veh.getJBeamFilename and veh:getJBeamFilename() or nil
    if activeModel == EXPECTED_MODEL then
      state.spawned = true
      state.spawnedModel = activeModel
      sampleVehicle(veh)
      veh:queueLuaCommand(VE_START_ENGINE_LUA)
      veh:queueLuaCommand(VE_PROBE_LUA)
      state.phase = "wait_powertrain"
      state.phaseElapsed = 0.0
      state.pollAccum = 0.0
    elseif state.phaseElapsed >= SPAWN_TIMEOUT_SEC then
      state.spawnedModel = activeModel
      state.timedOut = true
      state.error = "spawn_timeout"
      writeReportAndStop()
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
    writeReportAndStop()
    return
  end

  sampleVehicle(veh)
  if not state.finitePhysics then
    writeReportAndStop()
    return
  end

  state.pollAccum = state.pollAccum + realStep
  if state.pollAccum >= POLL_INTERVAL_SEC then
    state.pollAccum = 0.0
    if (state.phase == "idle" or state.phase == "drive") and castRayStatic then
      local groundDistance = castRayStatic(veh:getPosition(), vec3(0, 0, -1), 5)
      if isFinite(groundDistance) and groundDistance >= 0 and groundDistance < 5 then
        state.groundRaySamples = state.groundRaySamples + 1
      end
    end
    veh:queueLuaCommand(VE_PROBE_LUA)
  end

  if state.phase == "wait_powertrain" then
    state.phaseElapsed = state.phaseElapsed + realStep
    if state.powertrainInitialized and (state.engineRunning or state.engineType == "electricMotor" or state.phaseElapsed >= 3.0) then
      veh:queueLuaCommand(VE_IDLE_LUA)
      state.phase = "idle"
      log("I", "{ext}", "Validation phase: idle")
      state.phaseElapsed = 0.0
    elseif state.phaseElapsed >= POWERTRAIN_TIMEOUT_SEC then
      state.phase = "idle"
      state.phaseElapsed = 0.0
    end
  elseif state.phase == "idle" then
    state.phaseElapsed = state.phaseElapsed + simStep
    if state.phaseElapsed >= IDLE_SEC then
      local pos = veh:getPosition()
      if checkVec3(pos, "drive_start_position") then
        state.driveStartPos = {{ x = pos.x, y = pos.y, z = pos.z }}
      end
      veh:queueLuaCommand(VE_DRIVE_LUA)
      state.phase = "drive"
      log("I", "{ext}", "Validation phase: drive")
      state.phaseElapsed = 0.0
    end
  elseif state.phase == "drive" then
    state.phaseElapsed = state.phaseElapsed + simStep
    if state.pollAccum == 0.0 then
      veh:queueLuaCommand(VE_DRIVE_LUA)
    end
    if state.phaseElapsed >= DRIVE_SEC then
      if state.engineType == "electricMotor" then
        state.phase, state.phaseElapsed = "brake", 0
        veh:queueLuaCommand(VE_BRAKE_LUA)
        return
      end
      veh:queueLuaCommand(VE_IDLE_LUA)
      state.phase = "completed"
      writeReportAndStop()
    end
  elseif state.phase == "brake" then
    state.phaseElapsed = state.phaseElapsed + simStep
    if state.pollAccum == 0.0 then veh:queueLuaCommand(VE_BRAKE_LUA) end
    if state.reversed or state.phaseElapsed >= 15 then
      veh:queueLuaCommand(VE_IDLE_LUA)
      state.phase = "completed"
      writeReportAndStop()
    end
  end
end

function M.onExtensionLoaded()
  log("I", "{ext}", "Loaded Automation Seed runtime validator for " .. EXPECTED_MODEL)
end

function M.onClientPostStartMission()
  log("I", "{ext}", "Level loaded; beginning vehicle validation for " .. EXPECTED_MODEL)
end

return M
"""


def prepare_isolated_userpath(
    userpath: Path,
    *,
    zip_path: Path,
    expected_model: str,
    config: RuntimeValidationConfig = RuntimeValidationConfig(),
) -> dict[str, Path]:
    """Create an isolated BeamNG userpath with the vehicle mod and Lua extension."""
    # BeamNG 0.40+ stores active data in its `current` profile below -userpath.
    # Staging at the -userpath root leaves the vehicle invisible to its mod index.
    profile = userpath / "current"
    mods_dir = profile / "mods"
    ext_dir = profile / "lua" / "ge" / "extensions"
    mods_dir.mkdir(parents=True, exist_ok=True)
    ext_dir.mkdir(parents=True, exist_ok=True)
    if config.low_graphics:
        settings_path = profile / "settings" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        with settings_path.open("x", encoding="utf-8") as settings_file:
            json.dump({"GraphicDisplayModes": "Window", "GraphicDisplayResolutions": "640 480",
                       "GraphicOverallQuality": "Lowest", "fpsLimitEnabled": True, "fpsLimit": 30},
                      settings_file)

    staged_zip = mods_dir / f"camso_{expected_model}.zip"
    shutil.copy2(zip_path, staged_zip)

    extension_path = ext_dir / f"{config.extension_name}.lua"
    extension_source = render_validation_extension(
        expected_model=expected_model, config=config
    )
    extension_path.write_text(extension_source, encoding="utf-8", newline="\n")

    return {
        "userpath": userpath,
        "profile": profile,
        "staged_zip": staged_zip,
        "extension_path": extension_path,
        "expected_result_path": userpath / config.result_filename,
    }


def launch_beamng_play(zip_path: Path, *, model: str, userpath: Path) -> int:
    """Start ordinary interactive BeamNG with this export in an isolated profile."""
    executable = resolve_beamng_executable()
    if executable is None:
        raise ValueError("BeamNG.drive is required to play this vehicle.")
    if sys.platform == "win32":
        import pythoncom
        import win32api
        import win32com.client

        pythoncom.CoInitialize()
        try:
            wmi = win32com.client.GetObject("winmgmts:")
            running = wmi.ExecQuery(
                "SELECT CommandLine FROM Win32_Process WHERE Name = 'BeamNG.drive.x64.exe'"
            )
            for process in running:
                if not process.CommandLine:
                    continue
                args = win32api.CommandLineToArgv(process.CommandLine)
                if any(arg.casefold() == "-userpath" and Path(value).resolve() == userpath.resolve()
                       for arg, value in zip(args, args[1:])):
                    raise ValueError("Close the current BeamNG Play session before opening another vehicle.")
        finally:
            pythoncom.CoUninitialize()
    config = RuntimeValidationConfig(level="gridmap_v2", extension_name="automationSeedPlay")
    profile = userpath / "current"
    mods = profile / "mods"
    mods.mkdir(parents=True, exist_ok=True)
    staged_zip = mods / f"camso_{model}.zip"
    if not staged_zip.exists():
        shutil.copy2(zip_path, staged_zip)
    elif staged_zip.read_bytes() != zip_path.read_bytes():
        raise ValueError("A different ZIP with this vehicle name already exists in the Play profile.")
    extension_path = profile / "lua" / "ge" / "extensions" / f"{config.extension_name}.lua"
    extension_path.parent.mkdir(parents=True, exist_ok=True)
    extension_path.write_text(
        f"""local M = {{}}
local model = {_lua_string(model)}
local elapsed = 0
function M.onUpdate(dt)
  elapsed = elapsed + dt
  local veh = be and be:getPlayerVehicle(0)
  if veh and veh:getJBeamFilename() == model then
    M.onUpdate = nil
  elseif veh and FS:fileExists("/vehicles/" .. model .. "/info.json") and core_vehicles then
    local available = core_vehicles.getModel(model)
    if available and available.model then
      M.onUpdate = nil
      core_vehicles.replaceVehicle(model, {{}})
    end
  elseif elapsed > 60 then
    M.onUpdate = nil
  end
end
return M
""", encoding="utf-8"
    )
    command = build_launch_command(executable, userpath=userpath, model=model,
                                   level=config.level, extension_name=config.extension_name)
    return launch_child(command).pid


def _find_result_file(userpath: Path, filename: str) -> Path | None:
    direct = userpath / filename
    if direct.is_file():
        return direct
    for candidate in sorted(userpath.rglob(filename)):
        if candidate.is_file():
            return candidate
    return None


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _run_beamng_process(
    command: list[str],
    userpath: Path,
    config: RuntimeValidationConfig,
) -> RuntimeExecutionResult:
    start = time.perf_counter()
    userpath.mkdir(parents=True, exist_ok=True)
    stdout_path = userpath / "beamng_stdout.log"
    stderr_path = userpath / "beamng_stderr.log"
    stdout_stream = stdout_path.open("wb")
    stderr_stream = stderr_path.open("wb")
    try:
        proc = launch_child(command, stdout=stdout_stream, stderr=stderr_stream)
    except BaseException:
        stdout_stream.close()
        stderr_stream.close()
        raise
    timed_out = False
    result_file: Path | None = None
    try:
        deadline = start + float(config.timeout_seconds)
        while True:
            rc = proc.poll()
            if result_file is None:
                result_file = _find_result_file(userpath, config.result_filename)
            if rc is not None:
                break
            if result_file is not None:
                # Give BeamNG a brief grace window after writing JSON to shut down cleanly.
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

    if result_file is None:
        result_file = _find_result_file(userpath, config.result_filename)

    telemetry = None
    if result_file is not None:
        try:
            parsed = json.loads(result_file.read_text("utf-8-sig"))
            if isinstance(parsed, dict):
                telemetry = parsed
        except (OSError, json.JSONDecodeError):
            telemetry = None

    return RuntimeExecutionResult(
        exit_code=proc.returncode,
        timed_out=timed_out,
        duration_seconds=duration,
        telemetry=telemetry,
        result_path=str(result_file) if result_file is not None else None,
        stderr_tail=stderr_tail,
    )


def _evaluate_electric(samples, plan):
    rows = [r for r in samples if isinstance(r, dict) and r.get("phase") in ("idle", "drive", "brake")]
    fields = ("forward_mps", "wheel_torque_nm", "motor_rpm", "energy_j", "capacity_j")
    if not rows or not all(_is_finite_number(r.get(k)) for r in rows for k in fields):
        return {"electric_telemetry": False}
    drive = [r for r in rows if r["phase"] == "drive"]
    brake = [r for r in rows if r["phase"] == "brake"]
    idle = [r for r in rows if r["phase"] == "idle"]
    expected = {"FWD": "frontMotor", "RWD": "rearMotor"}.get(plan.get("drivetrain"))
    cap = plan.get("battery_kwh", rows[0]["capacity_j"] / 3600000) * 3600000
    return {
        "electric_ready": any(r.get("ignition") in (2, 3) for r in idle),
        "electric_only": all(r.get("motors") == 1 and r.get("combustion") == 0
                             and r.get("storages") == 1 and r.get("storage") == "electricBattery"
                             and (not expected or r.get("motor") == expected) for r in rows),
        "battery_capacity": all(0 < r["energy_j"] <= cap + 1 and abs(r["capacity_j"] - cap) < 1 for r in rows),
        "battery_discharge": len(drive) > 1 and drive[0]["energy_j"] > drive[-1]["energy_j"],
        "electric_traction": any(r["forward_mps"] > 0.5 and r["wheel_torque_nm"] > 0
                                 and 0 < r["motor_rpm"] <= plan.get("max_rpm", 30000) * 1.05 for r in drive),
        "electric_braking": bool(drive) and any(0 <= r["forward_mps"] < drive[-1]["forward_mps"] * 0.8 for r in brake),
        "electric_regen": any(b["forward_mps"] > 0 and b["energy_j"] > a["energy_j"] for a, b in zip(brake, brake[1:])),
        "electric_reverse": any(r.get("gear") == -1 and r["forward_mps"] < -0.5 for r in brake),
        "electric_wheel_loads": any(all(_is_finite_number(r.get("loads_n", {}).get(w)) and r["loads_n"][w] > 0
                                        for w in ("FL", "FR", "RL", "RR")) for r in idle),
    }


def evaluate_runtime_telemetry(
    telemetry: dict | None,
    *,
    expected_model: str,
    process_exit_code: int | None,
    process_timed_out: bool,
    thresholds: RuntimeThresholds = RuntimeThresholds(),
    ev_plan: dict | None = None,
) -> tuple[bool, dict[str, bool], tuple[str, ...], tuple[str, ...]]:
    """Evaluate raw BeamNG runtime telemetry against pass/fail criteria."""
    failures: list[str] = []
    warnings: list[str] = []

    telemetry_error = telemetry.get("error") if isinstance(telemetry, dict) else None
    responsive = (
        not process_timed_out
        and telemetry is not None
        and not bool(telemetry.get("timed_out"))
        and not bool(telemetry_error)
    )
    if process_timed_out:
        failures.append("BeamNG.drive process timed out before completing runtime validation.")
    elif telemetry is None:
        failures.append("BeamNG.drive exited without writing structured validation telemetry.")
    elif telemetry.get("timed_out"):
        failures.append(f"In-game validation timed out ({telemetry_error or 'unknown'}).")
    elif telemetry_error:
        failures.append(f"In-game validation reported an error: {telemetry_error}.")

    if telemetry is None:
        checks = {
            "spawn": False,
            "model_match": False,
            "powertrain_init": False,
            "engine_startup": False,
            "stable_idle": False,
            "throttle_response": False,
            "self_propelled_movement": False,
            "finite_physics": False,
            "responsive_process": False,
        }
        return False, checks, tuple(failures), tuple(warnings)

    spawned = bool(telemetry.get("spawned"))
    spawned_model = telemetry.get("spawned_model")
    model_match = (
        not thresholds.require_model_match
        or (isinstance(spawned_model, str) and spawned_model.casefold() == expected_model.casefold())
    )
    if not spawned:
        failures.append("Vehicle did not spawn in BeamNG.drive.")
    elif not model_match:
        failures.append(
            f"Spawned vehicle model {spawned_model!r} did not match expected {expected_model!r}."
        )

    device_count = telemetry.get("powertrain_device_count", 0)
    powertrain_init = bool(telemetry.get("powertrain_initialized")) and (
        _is_finite_number(device_count) and device_count >= 1
    )
    engine_present = bool(telemetry.get("engine_present"))
    if not powertrain_init or not engine_present:
        powertrain_init = False
        failures.append("Vehicle powertrain or engine/motor device failed to initialize.")

    engine_type = str(telemetry.get("engine_type") or "")
    is_electric = engine_type == "electricMotor"
    engine_disabled = bool(telemetry.get("engine_disabled"))
    engine_running = bool(telemetry.get("engine_running"))
    engine_startup = (not engine_disabled) and (is_electric or engine_running)
    if thresholds.require_engine_running and not engine_startup:
        if engine_disabled:
            failures.append("Engine or motor became disabled/broken during validation.")
        else:
            failures.append("Engine failed to start in BeamNG.drive.")

    idle_mean = telemetry.get("idle_rpm_mean")
    idle_min = telemetry.get("idle_rpm_min")
    idle_max = telemetry.get("idle_rpm_max")
    idle_running = bool(telemetry.get("engine_running_during_idle"))
    if is_electric:
        stable_idle = (not engine_disabled) and spawned
    else:
        idle_rpm_ok = (
            _is_finite_number(idle_mean)
            and float(idle_mean) >= thresholds.min_idle_rpm
            and (_is_finite_number(idle_min) and float(idle_min) >= thresholds.min_idle_rpm * 0.5)
        )
        stable_idle = (not engine_disabled) and (idle_running or idle_rpm_ok) and idle_rpm_ok
    if not stable_idle:
        failures.append(
            f"Engine did not maintain a stable idle (mean_rpm={idle_mean!r}, min_rpm={idle_min!r})."
        )

    peak_drive_rpm = telemetry.get("peak_drive_rpm")
    max_throttle = telemetry.get("max_throttle_observed")
    peak_speed = telemetry.get("peak_speed_mps")
    displacement = telemetry.get("max_displacement_m")
    peak_any_speed = telemetry.get("peak_speed_any_phase_mps")
    if (_is_finite_number(peak_any_speed)
            and float(peak_any_speed) > thresholds.max_plausible_speed_mps):
        peak_phase = telemetry.get("peak_speed_any_phase_phase") or "unknown phase"
        peak_wall_time = telemetry.get("peak_speed_any_phase_wall_seconds")
        top_samples = telemetry.get("top_speed_samples")
        anomaly_count = telemetry.get("speed_anomaly_count")
        warnings.append(
            "All-phase speed anomaly retained in diagnostics "
            f"(peak={float(peak_any_speed):.3f} m/s, phase={peak_phase}, "
            f"wall_time_s={peak_wall_time!r}, anomaly_samples={anomaly_count!r}, "
            f"top_samples={top_samples!r}); powered-drive plausibility uses peak_speed_mps."
        )

    rpm_baseline = float(idle_mean) if _is_finite_number(idle_mean) else 0.0
    rpm_responded = (
        _is_finite_number(peak_drive_rpm)
        and (float(peak_drive_rpm) - rpm_baseline) >= thresholds.min_throttle_rpm_delta
    )
    speed_responded = (
        _is_finite_number(peak_speed) and float(peak_speed) >= thresholds.min_peak_speed_mps
    )
    throttle_applied = (
        _is_finite_number(max_throttle) and float(max_throttle) >= thresholds.min_throttle_observed
    )
    throttle_response = throttle_applied and (rpm_responded or speed_responded)
    if not throttle_response:
        failures.append(
            "Vehicle did not respond to throttle input "
            f"(throttle={max_throttle!r}, idle_rpm={idle_mean!r}, peak_rpm={peak_drive_rpm!r}, peak_speed_mps={peak_speed!r})."
        )

    displacement_ok = (
        _is_finite_number(displacement) and float(displacement) >= thresholds.min_displacement_m
    )
    self_propelled_movement = displacement_ok and speed_responded
    if not self_propelled_movement:
        failures.append(
            "Vehicle failed to move under its own power "
            f"(displacement_m={displacement!r} < {thresholds.min_displacement_m}, "
            f"peak_speed_mps={peak_speed!r} < {thresholds.min_peak_speed_mps})."
        )

    pos_mag = telemetry.get("max_position_magnitude_m")
    instability = bool(telemetry.get("instability_detected"))
    telemetry_finite = bool(telemetry.get("finite_physics", False))
    numeric_fields_finite = all(
        _is_finite_number(val)
        for val in (displacement, peak_speed, pos_mag)
        if val is not None
    )
    bounds_plausible = (
        (_is_finite_number(peak_speed) and float(peak_speed) <= thresholds.max_plausible_speed_mps)
        and (_is_finite_number(pos_mag) and float(pos_mag) <= thresholds.max_position_magnitude_m)
    )
    finite_physics = telemetry_finite and numeric_fields_finite and bounds_plausible and not instability
    if thresholds.require_finite_physics and not finite_physics:
        reason = telemetry.get("nonfinite_reason")
        if instability:
            failures.append("BeamNG reported physics instability.")
        elif not bounds_plausible:
            failures.append(
                f"Physics state exceeded plausible bounds (peak_speed_mps={peak_speed!r}, pos_mag_m={pos_mag!r})."
            )
        else:
            failures.append(f"Non-finite physics state detected ({reason or 'unknown'}).")

    if process_exit_code not in (None, 0):
        warnings.append(f"BeamNG.drive exited with non-zero code {process_exit_code}.")

    checks = {
        "spawn": spawned,
        "model_match": model_match,
        "powertrain_init": powertrain_init,
        "engine_startup": engine_startup,
        "stable_idle": stable_idle,
        "throttle_response": throttle_response,
        "self_propelled_movement": self_propelled_movement,
        "finite_physics": finite_physics,
        "responsive_process": responsive,
    }
    if "ground_contact_samples" in telemetry:
        ground_contact = all(_is_finite_number(value) and value > 0 for value in (
            telemetry.get("ground_contact_samples"), telemetry.get("ground_ray_samples"),
        ))
        checks["ground_collision"] = ground_contact
        if not ground_contact:
            failures.append("No wheel contact and nearby static ground were observed during idle or driving.")
    samples = telemetry.get("drive_samples")
    if ev_plan is not None or (is_electric and telemetry.get("schema_version") == 3):
        electric = _evaluate_electric(telemetry.get("electric_samples") or [], ev_plan or {})
        electric.update(electric_motor=is_electric, clean_exit=process_exit_code == 0)
        checks.update(electric)
        failures.extend(f"BEV validation failed: {name}" for name, ok in electric.items() if not ok)
    elif not is_electric and isinstance(samples, list) and samples:
        telemetry["shift_summary"] = shift_summary(samples)
        issues = drivetrain_issues(samples)
        checks["shift_stability"] = not issues
        failures.extend(issues)
    passed = all(checks.values()) and not failures
    return passed, checks, tuple(failures), tuple(warnings)


def shift_summary(samples):
    """Use sampled controller state. Some gearboxes keep their target private."""
    last = None
    shifts = []
    neutral = requests = limiter = 0
    shifting = False
    for row in samples:
        gear = row.get("actual", row.get("gear"))
        if not isinstance(gear, (int, float)):
            continue
        limiter += bool(row.get("limiter"))
        requests += bool(row.get("shifting")) and not shifting
        shifting = bool(row.get("shifting"))
        if gear == 0 and last and last > 0:
            neutral += 1
        last = gear
        if gear > 0 and not shifting and (not shifts or shifts[-1]["gear"] != gear):
            shifts.append({k: row.get(k) for k in ("seconds", "rpm", "air_mps")} | {"gear": gear})
    return {"engagements": shifts, "neutral_entries": neutral,
            "observed_shift_starts": requests, "limiter_samples": limiter}


def drivetrain_issues(samples):
    """Repeated aborted upshifts are evidence. Staying in first alone isn't."""
    previous = attempts = 0
    in_neutral = False
    for sample in samples:
        gear = sample.get("actual", sample.get("gear"))
        if not isinstance(gear, (int, float)):
            continue
        if gear == 0 and previous > 0 and not in_neutral:
            attempts += 1
        elif gear > 0 and gear != previous:
            previous, attempts = gear, 0
        in_neutral = gear == 0
        if attempts >= 5:
            return [f"Repeated neutral transitions without completing a shift from gear {previous}."]
    return []


def validate_beamng_runtime(
    zip_path: Path | str,
    *,
    expected_model: str | None = None,
    config: RuntimeValidationConfig | None = None,
    thresholds: RuntimeThresholds | None = None,
    beamng_info: dict | None = None,
    runner: Callable[[list[str], Path, RuntimeValidationConfig], RuntimeExecutionResult] | None = None,
) -> BeamRuntimeReport:
    """Run static ZIP validation followed by isolated BeamNG.drive runtime validation."""
    cfg = config or RuntimeValidationConfig(extra_args=LIGHT_VALIDATION_ARGS)
    thresh = thresholds or RuntimeThresholds()
    archive_path = Path(zip_path).resolve()

    static_report: BeamExportReport = validate_beamng_export(
        archive_path, expected_model=expected_model
    )
    model = static_report.model or expected_model
    executable = resolve_beamng_executable(beamng_info)

    if executable is None:
        return BeamRuntimeReport(
            static_valid=static_report.valid,
            runtime_executed=False,
            runtime_validated=False,
            runtime_status=RUNTIME_STATUS_BLOCKED_GAME_ABSENT,
            model=model,
            zip_path=str(archive_path),
            static_report=static_report.to_dict(),
            beamng_executable=None,
            failure_reasons=(
                *static_report.errors,
                "BeamNG.drive is not installed locally; runtime validation is blocked.",
            ),
            warnings=static_report.warnings,
            enablement_command=enablement_command_for(archive_path, model=model),
        )

    if not static_report.valid or not model:
        return BeamRuntimeReport(
            static_valid=False,
            runtime_executed=False,
            runtime_validated=False,
            runtime_status=RUNTIME_STATUS_FAILED,
            model=model,
            zip_path=str(archive_path),
            static_report=static_report.to_dict(),
            beamng_executable=str(executable),
            failure_reasons=static_report.errors or ("Static BeamNG export validation failed.",),
            warnings=static_report.warnings,
        )

    cleanup_root: Path | None = None
    if cfg.userpath is not None:
        userpath = Path(cfg.userpath).resolve()
        userpath.mkdir(parents=True, exist_ok=True)
    else:
        temp_root = Path(tempfile.mkdtemp(prefix="automation_seed_beamng_"))
        userpath = temp_root / "userpath"
        if not cfg.keep_userpath:
            cleanup_root = temp_root

    try:
        prepare_isolated_userpath(
            userpath, zip_path=archive_path, expected_model=model, config=cfg
        )
        command = build_launch_command(
            executable,
            userpath=userpath,
            model=model,
            level=cfg.level,
            extension_name=cfg.extension_name,
            extra_args=cfg.extra_args,
        )
        exec_fn = runner or _run_beamng_process
        execution = exec_fn(command, userpath, cfg)
        passed, checks, failures, runtime_warnings = evaluate_runtime_telemetry(
            execution.telemetry,
            expected_model=model,
            process_exit_code=execution.exit_code,
            process_timed_out=execution.timed_out,
            thresholds=thresh,
            ev_plan=static_report.ev_plan,
        )
        return BeamRuntimeReport(
            static_valid=True,
            runtime_executed=True,
            runtime_validated=passed,
            runtime_status=RUNTIME_STATUS_PASSED if passed else RUNTIME_STATUS_FAILED,
            model=model,
            zip_path=str(archive_path),
            static_report=static_report.to_dict(),
            beamng_executable=str(executable),
            isolated_userpath=str(userpath),
            command=tuple(command),
            checks=checks,
            telemetry=execution.telemetry,
            failure_reasons=failures,
            warnings=(*static_report.warnings, *runtime_warnings),
            duration_seconds=execution.duration_seconds,
            process_exit_code=execution.exit_code,
            process_responsive=checks.get("responsive_process", False),
            stderr_tail=execution.stderr_tail,
        )
    finally:
        if cleanup_root is not None:
            shutil.rmtree(cleanup_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run static and isolated BeamNG.drive runtime validation on a vehicle export ZIP."
    )
    parser.add_argument("zip_path", type=Path, help="Path to the BeamNG vehicle export ZIP.")
    parser.add_argument("--model", default=None, help="Expected BeamNG vehicle model name.")
    parser.add_argument("--level", default=DEFAULT_LEVEL, help=f"BeamNG level name (default: {DEFAULT_LEVEL}).")
    parser.add_argument("--beam-arg", action="append", default=[], help="Additional argument, e.g. --beam-arg=-headless.")
    parser.add_argument("--low-graphics", action="store_true", help="Use isolated small-window settings and a 30 FPS cap.")
    parser.add_argument("--timeout", type=float, default=180.0, help="Hard process timeout in seconds.")
    parser.add_argument("--userpath", type=Path, default=None, help="Explicit isolated userpath directory.")
    parser.add_argument("--keep-userpath", action="store_true", help="Keep temporary isolated userpath after run.")
    parser.add_argument("--beamng-dir", type=Path, default=None, help="Explicit BeamNG.drive installation directory.")
    parser.add_argument("--drivetrain", action="store_true", help="35 second full-throttle Arcade shift check")
    args = parser.parse_args(argv)

    beamng_info = {"path": str(args.beamng_dir)} if args.beamng_dir is not None else None
    config = RuntimeValidationConfig(
        level=args.level,
        drive_seconds=35 if args.drivetrain else 6,
        throttle_target=1 if args.drivetrain else .85,
        timeout_seconds=args.timeout,
        userpath=args.userpath,
        keep_userpath=args.keep_userpath,
        extra_args=tuple(args.beam_arg) if args.beam_arg else LIGHT_VALIDATION_ARGS,
        low_graphics=args.low_graphics,
    )
    report = validate_beamng_runtime(
        args.zip_path,
        expected_model=args.model,
        config=config,
        beamng_info=beamng_info,
    )
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=True))
    if report.runtime_status == RUNTIME_STATUS_PASSED:
        return 0
    if report.runtime_status == RUNTIME_STATUS_BLOCKED_GAME_ABSENT:
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
