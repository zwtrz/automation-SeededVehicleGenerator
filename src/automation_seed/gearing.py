"""Versioned, conservative default tuning for exported manual transmissions."""

import json
import re

from .rng import Stream, root_seed

VERSION = "manual-spacing-v1"


def tune(archive, model, seed):
    root = f"vehicles/{model}/"
    pc = json.loads(archive.read(root + "info.json"))["default_pc"]
    path = root + pc + ".pc"
    transmission = root + pc + "/camso_transmission_" + pc + ".jbeam"
    if transmission not in archive.namelist() or path not in archive.namelist():
        return {}
    text = archive.read(transmission).decode()
    if not re.search(r'\[\s*"manualGearbox"\s*,\s*"gearbox"', text):
        return {}
    config = json.loads(archive.read(path))
    values = config.get("vars", {})
    rows = re.findall(
        r'\["(\$gear_\d+_\w+)", "range", ":1", "Gearing", ([0-9.]+)', text
    )
    keys = [k for k, _ in rows]
    if len(rows) < 3 or keys != [f"$gear_{i + 1}_{pc}" for i in range(len(keys))]:
        return {}
    ratios = [float(values.get(k, v)) for k, v in rows]
    if not all(a > b > 0 for a, b in zip(ratios, ratios[1:])):
        return {}
    # Leave normal wide boxes alone. Extreme steps can strand the engine
    # near idle. Keep launch, top gear, reverse, and differential unchanged.
    if min(b / a for a, b in zip(ratios, ratios[1:])) >= 0.40:
        return {}
    rng = Stream(root_seed(seed), VERSION)
    step = (ratios[-1] / ratios[0]) ** (1 / (len(rows) - 1))
    new = [ratios[0]]
    for i in range(1, len(rows) - 1):
        new.append(round(ratios[0] * step**i * (1 + rng.integer(-15, 15) / 1000), 2))
    new.append(ratios[-1])
    if not all(a > b > 0 for a, b in zip(new, new[1:])):
        return {}
    config.setdefault("vars", {}).update(zip(keys[1:-1], new[1:-1]))
    return {path: json.dumps(config, indent=2).encode()}
