"""Single-motor Camso EV profiles and native BeamNG part selection."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from zipfile import ZipFile

from .beam_validation import _JBeamParser, _archive_members


# Model family, reference trim, kW, Nm, kWh, axle, design rpm/kmh/kg/m, source.
# Tesla publishes model identity here. All Tesla ratings are rounded design
# targets for a single motor approximation, including normally AWD families.
_PROFILES = {
    "BYD Dolphin Mini": ("Chile 2026 38.9 kWh", 55, 135, 38.9, "FWD", 12000, 135, 1250, 3.8,
        "https://www.byd.com/material/byd-site/cl/new-flyers/Ficha%20T%C3%A9cnica%20-%20DOLPHIN%20MINI%20-%202026.06.pdf"),
    "BYD Dolphin": ("Singapore 44.9 kWh", 70, 180, 44.9, "FWD", 13000, 155, 1450, 4.3,
        "https://www.byd.com/material/byd-site/sg/product/pdf/BYD%20Dolphin%20Spec%20Sheet%20%28Digital%29.pdf"),
    "BYD Seal": ("Zambia Premium RWD", 230, 360, 82.56, "RWD", 16000, 190, 2050, 4.8,
        "https://www.byd.com/material/byd-site/zm/product/seal-rhd/BYD%20SEAL%20Vehicle%20Specifications.pdf"),
    "Tesla Model 3": ("sedan", 200, 350, 60, "RWD", 16000, 200, 1750, 4.7, "https://www.tesla.com/model3"),
    "Tesla Model Y": ("SUV", 220, 380, 70, "RWD", 16000, 200, 1950, 4.8, "https://www.tesla.com/modely"),
    "Tesla Model S": ("large sedan", 350, 550, 100, "RWD", 18000, 240, 2150, 5, "https://www.tesla.com/models"),
    "Tesla Model X": ("large SUV", 350, 550, 100, "RWD", 18000, 230, 2400, 5, "https://www.tesla.com/modelx"),
    "Tesla Cybertruck": ("pickup", 400, 650, 120, "RWD", 16000, 180, 3000, 5.7, "https://www.tesla.com/cybertruck"),
    "Generic": ("compact", 110, 240, 50, "FWD", 13500, 165, 1550, 4.2, None),
}


def build_ev_plan(reference: str = "", *, power_kw=None, battery_kwh=None, drivetrain=None) -> dict:
    """Resolve an offline reference. The caller must request a matching donor axle."""
    key = re.sub("[^a-z0-9]", "", (reference or "").lower())
    if "seagull" in key or key == "byd":
        key = "dolphinmini"
    if key == "tesla":
        key = "model3"
    name = next((n for n in _PROFILES if n.lower().split(" ", 1)[-1].replace(" ", "") in key), "Generic")
    trim, kw, nm, kwh, axle, rpm, speed, mass, length, source = _PROFILES[name]
    drive = (drivetrain or axle).upper()
    if drive not in {"FWD", "RWD"}:
        raise ValueError("Single-motor BEV supports FWD or RWD only.")
    power = float(kw if power_kw is None else power_kw)
    capacity = float(kwh if battery_kwh is None else battery_kwh)
    if not (10 <= power <= 600 and 5 <= capacity <= 180):
        raise ValueError("BEV design supports 10–600 kW and 5–180 kWh.")
    torque = nm * power / kw
    return {
        "revision": "camso-bev-v1", "reference": name, "trim": trim,
        "source": source, "reference_date": "2026-12-14",
        "provenance": ("BYD trim power, torque, capacity and drive. Other targets estimated."
                       if name.startswith("BYD") else "Single-motor design estimates, not factory specifications."),
        "power_kw": power, "battery_kwh": capacity, "drivetrain": drive,
        "torque_nm": round(torque, 5), "max_rpm": rpm,
        "base_rpm": round(power * 30000 / (math.pi * torque), 4),
        "top_speed_kmh": speed, "target_mass_kg": mass, "target_length_m": length,
    }


def _curve(plan):
    # A chord of a constant-power hyperbola overshoots between knots.
    # Endpoint torque at the following RPM keeps even interpolation below target.
    base, limit = int(plan["base_rpm"]), plan["max_rpm"]
    knee = int(limit * 0.95)
    points = list(range(base, knee, 50)) + [knee]
    peak = plan["torque_nm"]
    bound = plan["power_kw"] * 30000 / math.pi
    rows = [[0, peak], [base - 50, peak]]
    for rpm, following in zip(points, points[1:] + [knee]):
        rows.append([rpm, round(min(peak, bound / following), 6)])
    return [["rpm", "torque"], *rows, [limit, 0]]


def _one(values, label):
    matches = list(values)
    if len(matches) != 1:
        raise ValueError(f"Expected one native {label}, got {len(matches)}")
    return matches[0]


def _active(parts, choices):
    queue = [_one((k for k, v in parts.items() if v.get("slotType") == "main"), "root")]
    active = {}
    while queue:
        key = queue.pop()
        if key in active:
            raise ValueError(f"Duplicate active BEV part {key}")
        part = active[key] = parts[key]
        for row in part.get("slots", [])[1:]:
            if not isinstance(row, list):
                continue
            selected = choices.get(row[0], row[1])
            if selected in parts:
                queue.append(selected)
    return active


def verify_bev(parts, config, axle):
    from .beam_validation import _table_rows

    active = _active(parts, config["parts"])
    devices = {}
    for row in _table_rows(active, "powertrain"):
        if row[0] not in ("shaft", "electricMotor", "differential") or row[1] in devices:
            raise ValueError(f"Unexpected or duplicate BEV device {row[:2]}")
        devices[row[1]] = row
    if list(_table_rows(active, "energyStorage")) != [["electricBattery", "mainBattery"]]:
        raise ValueError("BEV must have only a native electric battery")
    if sum(r[0] == "electricMotor" for r in devices.values()) != 1:
        raise ValueError("Single motor required")
    side = {"F": "front", "R": "rear"}[axle]
    motor = side + "Motor"
    controller = active["Camso_Engine_ElectricController"]["vehicleController"]
    if controller["shiftLogicName"] != "electricMotor" or motor not in controller["motorNames"]:
        raise ValueError("Electric shift controller missing")
    for position in ("L", "R"):
        wheel = axle + position
        chain = [motor, side + "DriveShaft", side + "Diff", "halfshaft" + wheel, "wheelaxle" + wheel]
        for device, parent, kind in zip(chain, ["dummy", *chain], ("electricMotor", "shaft", "differential", "shaft", "shaft")):
            if devices[device][2] != parent or devices[device][0] != kind:
                raise ValueError(f"Broken BEV path at {device}")
        if devices[chain[-1]][4]["connectedWheel"] != wheel:
            raise ValueError("BEV axle disconnected")
    return active


def _pack_mass(trim, text, capacity):
    # electricBattery.lua stores energy only. Distribute the estimated pack
    # on existing low chassis nodes, avoiding new geometry or collision nodes.
    nodes = []
    weight = None
    for row in trim["nodes"]:
        if isinstance(row, dict):
            weight = row.get("nodeWeight", weight)
        elif (isinstance(row, list) and row[0].startswith("body") and len(row) == 5
              and not row[4] and weight and abs(row[2]) < 1.1):
            nodes.append((row[3], row[0], weight))
    nodes.sort()
    selected = nodes[:max(40, len(nodes) // 2)]
    if len(selected) < 20:
        raise ValueError("Insufficient native chassis nodes for battery mass")
    mass = round(capacity * 5, 2)
    weights = {name: round(w + mass / len(selected), 6) for _, name, w in selected}
    def replace(match):
        key = match[2]
        if key not in weights:
            return match[0]
        return match[1] + '"nodeWeight":' + str(weights.pop(key)) + '}'
    text = re.sub(r'(\[\s*"(body\d+)"\s*,(?:\s*[-+.0-9eE]+\s*,){3}\s*\{)\s*\}', replace, text)
    if weights:
        raise ValueError("Unexpected chassis node format")
    return text.encode(), {"pack_mass_kg_estimate": mass, "chassis_nodes": len(selected)}


def _encode(document):
    return json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2).encode()


def process_bev_zip(source, target, plan):
    """Patch the named staging ZIP only. Unsupported donors fail closed."""
    if plan["revision"] != "camso-bev-v1" or plan["drivetrain"] not in ("FWD", "RWD"):
        raise ValueError("Unsupported BEV plan")
    axle = plan["drivetrain"][0]
    side = {"F": "front", "R": "rear"}[axle]
    with ZipFile(source) as src:
        entries = _archive_members(src)
        root = _one((e.filename for e in entries if re.fullmatch("vehicles/[^/]+/info[.]json", e.filename)), "vehicle")
        prefix = root[:-9]
        trim = json.loads(src.read(root))["default_pc"]
        pc = prefix + trim + ".pc"
        info = prefix + "info_" + trim + ".json"
        cfg = json.loads(src.read(pc))
        meta = json.loads(src.read(info))
        parts, paths, docs = {}, {}, {}
        for e in entries:
            if not e.filename.endswith(".jbeam"):
                continue
            doc = docs[e.filename] = _JBeamParser(src.read(e), jbeam=True).object()
            parts.update(doc)
            paths.update(dict.fromkeys(doc, e.filename))
        choices = cfg["parts"]
        controller = "Camso_Engine_ElectricController"
        battery = "Camso_Battery_" + trim
        native = choices.get("Camso_Engine") == controller
        motor_slot = "Camso_ElectricMotor_" + axle
        motor_key = motor_slot + "_" + trim
        if motor_key not in parts:
            raise ValueError(f"Native export does not contain requested {side} electric motor")
        choices.update(Camso_Engine=controller, Camso_FuelTank=battery, Camso_Transmission="",
                       Camso_engine_mesh="", Camso_exhaust="", Camso_ElectricMotor_F="", Camso_ElectricMotor_R="")
        choices[motor_slot] = motor_key
        if "Camso_SpeedLimiter_off" in parts:
            choices["Camso_SpeedLimiter"] = "Camso_SpeedLimiter_off"
        for key, part in parts.items():
            if key.endswith("_electric") and key.startswith(("Camso_DriveModes_", "Camso_TC_")):
                choices[part["slotType"]] = key
        active = verify_bev(parts, cfg, axle)
        final = active[choices["Camso_finaldrive_" + side]][side + "Diff"]["gearRatio"]
        if isinstance(final, str):
            final = cfg["vars"][final]
        wheel = active[choices["Camso_wheels_" + side]]
        radius = _one((row["radius"] for row in wheel["pressureWheels"]
                       if isinstance(row, dict) and "radius" in row), "wheel radius")
        reduction = plan["max_rpm"] * 0.95 * 2 * math.pi * radius * 0.06 / plan["top_speed_kmh"]
        part = active[motor_key]
        name = side + "Motor"
        motor = part[name]
        if motor["energyStorage"] != "mainBattery" or not (0.1 < radius < 1 and 0 < final < 20):
            raise ValueError("Unexpected native motor or final drive")
        part["powertrain"][2][4]["gearRatio"] = round(reduction / final, 7)
        motor.update(torque=_curve(plan), maxRPM=plan["max_rpm"], electricalEfficiency=0.91,
                     maximumWantedRegenTorque=round(plan["torque_nm"] * 0.4, 3))
        capacity = plan["battery_kwh"]
        pack = active[battery]
        pack["mainBattery"].update(batteryCapacity=capacity, startingCapacity="$charge")
        charge = _one((r for r in pack["variables"] if r[0] == "$charge"), "charge control")
        charge[4] = charge[6] = capacity
        cfg["vars"].pop("$fuel", None)
        cfg["vars"]["$charge"] = capacity
        main = choices["Camso_Trim"]
        chassis, audit = _pack_mass(active[main], src.read(paths[main]).decode("utf-8-sig"), capacity)
        for field in ("Induction Type", "Weight", "Weight/Power", "0-100 km/h", "Top Speed", "PowerPeakRPM", "TorquePeakRPM"):
            meta.pop(field, None)
        meta.update(Propulsion="Electric", Transmission="Single Speed", Drivetrain=plan["drivetrain"],
                    Power=round(plan["power_kw"] / 0.745699872), Torque=round(plan["torque_nm"]))
        meta["Fuel Type"] = "Battery"
        meta["automation_seed_bev"] = plan
        changes = {pc: _encode(cfg), info: _encode(meta), paths[main]: chassis}
        for key in (motor_key, battery):
            changes[paths[key]] = _encode(docs[paths[key]])
        with ZipFile(target, "x") as dst:
            for e in entries:
                dst.writestr(e, changes.get(e.filename) or src.read(e), compresslevel=1)
    return dict(audit, native_controller_selected=native, default_pc=trim, motor=name,
                battery_kwh=capacity, nominal_radius_m=radius, total_reduction=round(reduction, 6),
                curve_peak_kw=round(max(rpm * nm * math.pi / 30000 for rpm, nm in motor["torque"][1:]), 4))
