"""Deterministic searches over exported forward ratios on a simplified level road."""
import json
from math import isclose, isfinite, pi
from .beam_validation import _JBeamParser


def search(stock, limits, torque, idle, final, radius, mass, shift, *, extra=None):
    red = max(torque)
    peak = max(torque, key=lambda n: n*torque[n])
    # Estimated wheel power, rolling resistance, CdA 0.75 and traction cap.
    power = peak*torque[peak]*pi/30*.85
    roll = mass*9.81*.015
    target = next(v for v in range(1, 201) if v*(roll+.45*v*v) >= power)
    scale = final*30/(pi*radius)
    def force(v, g, launch):
        rpm = v*g*scale
        if rpm > red or (not launch and rpm < idle):
            return 0
        rpm = max(rpm, idle*1.5) if launch else rpm
        return min(mass*5, torque.get(round(rpm/100)*100,0)*g*final*.85/radius)

    def evaluate(gs):
        gear = 0
        seconds = 0
        v = 0
        distance = 0
        for _ in range(600):
            thrust = force(v,gs[gear],gear==0)
            drag = roll+.45*v*v
            if gear+1 < len(gs) and force(v,gs[gear+1],False) > thrust*1.02:
                gear += 1
                seconds += shift
                v = max(0,v-shift*drag/mass)
                continue
            if thrust <= drag:
                break
            v += .1*(thrust-drag)/mass
            seconds += .1
            if seconds <= 35:
                distance += .1*v
            if seconds >= 60:
                break
        return round(.65*v+.35*distance/35,5), round(v*3.6,2), round(distance,2)

    pool = _candidate_ratios(stock, limits, idle, red, peak, scale, target)
    if extra and all(lo <= g <= hi for g,(lo,hi) in zip(extra,limits)) and extra[0] > extra[1]:
        pool.add(extra)
    before = evaluate(stock)
    best = max(sorted(pool),key=lambda gs:(evaluate(gs)[0],gs==tuple(stock)))
    return best, dict(baseline=stock, proposed=best, candidates=len(pool),
                      estimate_columns=["score","kmh_60s","metres_35s"],
                      baseline_estimate=before, proposed_estimate=evaluate(best),
                      curve_end_rpm=red, peak_power_rpm=peak, radius_m=radius,
                      mass_kg=mass, final_drive=final, shift_s=shift)


def _candidate_ratios(stock, limits, idle, red, peak, scale, target):
    pool = {tuple(stock)}
    n = len(stock)-1
    for first in (stock[0], *(red/scale/v for v in (10,13,16,19,22))):
        for top in (stock[-1], *(peak/scale/target*k for k in (.82,.9,.96,1,1.05,1.1))):
            for shape in (.75,.88,1,1.16,1.3):
                gs = tuple(round(first*(top/first)**((i/n)**shape),2) for i in range(n+1))
                if (all(a>b>0 and red*b/a > idle*1.15 for a,b in zip(gs,gs[1:]))
                        and all(lo<=g<=hi for g,(lo,hi) in zip(gs,limits))):
                    pool.add(gs)
    return pool


def optimize_v2(z, model):
    return optimize(z, model, extended=True)


def optimize(z, model, *, extended=False):
    root = "vehicles/"+model+"/"
    def read(path):
        return json.loads(z.read(root+path))
    def part(path,key):
        return _JBeamParser(z.read(root+path),jbeam=True).object()[key]
    pc = read("info.json")["default_pc"]
    cfg = read(pc+".pc")
    info = read("info_"+pc+".json")
    kind, drive = info["Transmission"], info["Drivetrain"]
    automatic = extended and kind in ("DCT", "Automatic")
    if not automatic and (kind != "Manual" or drive not in ("RWD","FWD")):
        raise ValueError("Only exported FWD/RWD manuals are calibrated")
    parts = cfg["parts"]
    tx = part(f"{pc}/camso_transmission_{pc}.jbeam",parts["Camso_Transmission"])
    ctl = tx["vehicleController"]
    if automatic:
        path = [r[:3] for r in tx["powertrain"][1:]]
        expected = ([["dctGearbox", "gearbox", "mainEngine"]] if kind == "DCT" else
                    [["torqueConverter","torqueConverter","mainEngine"],
                     ["automaticGearbox","gearbox","torqueConverter"]])
        if path != expected or ctl.get("calculateOptimalLoadShiftPoints") is not True:
            raise ValueError("Unverified shift controller or active gearbox")
        if drive not in ("RWD","FWD") and not (kind == "DCT" and drive == "AWD"):
            raise ValueError("Unverified automatic drive layout")
        if tx["gearbox"]["gearRatios"][:2] != [f"$=-$gear_R_{pc}",0]:
            raise ValueError("Unrecognized reverse and neutral")
    keys = tx["gearbox"]["gearRatios"][2:]
    if len(keys)<2 or keys != [f"$gear_{i+1}_{pc}" for i in range(len(keys))]:
        raise ValueError("Unexpected gearbox variables")
    rows = {r[0]:r[4:7] for r in tx["variables"] if isinstance(r,list)}
    stock = [cfg["vars"].get(k,rows[k][0]) for k in keys]
    eid = parts["Camso_Engine"].split("_")[-1]
    engine = part(f"eng_{eid}/camso_engine_{eid}.jbeam",parts["Camso_Engine"])["mainEngine"]
    curve = {int(r[1]):r[2] for r in engine["torque"] if r[0]==100}
    axle,side = ("rear","R") if info["Drivetrain"]=="RWD" else ("front","F")
    wheel = part(f"{pc}/camso_wheels_{side}_{pc}.jbeam",parts["Camso_wheels_"+axle])
    radius = next(r["radius"] for r in wheel["pressureWheels"] if isinstance(r,dict) and "radius" in r)
    final = float(parts["Camso_finaldrive_"+axle].split("_")[-1])
    if not curve or min(final,radius,info["Weight"],*stock) <= 0:
        raise ValueError("Missing powertrain data")
    if automatic:
        axes = ("f","r") if drive == "AWD" else (side.lower(),)
        if any(cfg["vars"].get("$finaldrive_"+axis,final) != final for axis in axes):
            raise ValueError("Overridden final drive")
        if not all(isfinite(v) and v > 0 for v in (*stock, radius, final, info["Weight"],engine["idleRPM"])):
            raise ValueError("Invalid powertrain values")
    if automatic and drive == "AWD":
        rear = part(f"{pc}/camso_wheels_R_{pc}.jbeam",parts["Camso_wheels_rear"])
        rear_radius = next(r["radius"] for r in rear["pressureWheels"] if isinstance(r,dict) and "radius" in r)
        if final != float(parts["Camso_finaldrive_rear"].split("_")[-1]) or not isclose(radius,rear_radius,rel_tol=.02):
            raise ValueError("Unmatched AWD axles")
    shift = (ctl["dctClutchTime"] if automatic and kind == "DCT" else
             tx["gearbox"]["gearChangeTime"] if automatic else ctl["transmissionShiftDelay"])
    if not isfinite(shift) or shift < 0:
        raise ValueError("Unknown shift duration")
    ratios, audit = search(stock,[rows[k][1:] for k in keys],curve,engine["idleRPM"],
                           final,radius,info["Weight"],shift)
    if automatic and kind == "Automatic" and len(stock) == 2:
        # A long converter shift makes the launch estimate unreliable. Retain
        # first and limit the high gear extension to avoid losing midrange.
        top = min(stock[1], max(rows[keys[1]][1], ratios[1], round(stock[1]*.88, 2)))
        limits = [(stock[0], stock[0]), (top, top)]
        ratios, audit = search(stock, limits, curve, engine["idleRPM"],
                               final, radius, info["Weight"], shift, extra=(stock[0],top))
    if automatic:
        audit.update(architecture=kind, native_shift_points=True, drive=drive,
                     recovery_rpm=[round(max(curve)*b/a) for a,b in zip(ratios,ratios[1:])])
    if automatic and tuple(stock) == tuple(ratios):
        return {}, audit
    cfg["vars"].update(zip(keys,ratios))
    return {root+pc+".pc": json.dumps(cfg,indent=2).encode()}, audit
