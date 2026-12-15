"""Rebuild measured nose/tail setbacks from the pinned native-shape-v7 shells."""
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from automation_seed.body_shape import _measured_shell_responses
from automation_seed.cabin_audit import geometry_groups
from automation_seed.exterior import _BrandSurfaceIndex


def surface(source):
    archive = Path(".local/jobs") / source["job_id"] / "attempts/0/native.zip"
    if sha256(archive.read_bytes()).hexdigest() != source["native_zip_sha256"]:
        raise ValueError(f"Changed native ZIP {archive}")
    with ZipFile(archive) as z:
        dae = z.read(next(n for n in z.namelist() if n.endswith("_bodymesh.dae")))
    if sha256(dae).hexdigest() != source["bodymesh_dae_sha256"]:
        raise ValueError("Unexpected body geometry")
    groups = geometry_groups(dae.decode(), "body0")
    # Unlike lettering, projected fixtures may attach to an unpainted bumper.
    # The four pinned compact archives have a separate structural apron (slot 1).
    eligible = [group for name, group in groups if name == source["shell_group"]
                or (name.startswith("material_1_mp_plastic_inst_") and len(group) in (2140, 2064))]
    return _BrandSurfaceIndex([("carpaint_or_structural_apron", faces) for faces in eligible])


def sample_depth(indices, side, x, z, end):
    # Both sides must have shell support. Skip deep holes, wheel wells and
    # steep returns. Different fixtures in archived samples can cut the shell.
    depths = []
    for index in indices:
        for u in (x, -x):
            hit = index.hit(u, z, side, min_alignment=.55)
            if hit and -4 <= (end-hit[0])*side <= 30:
                depths.append((end-hit[0])*side)
    if len(depths) != len(indices)*2 or max(depths)-min(depths) > 1.5:
        return None
    return round(median(depths), 3)


def derive():
    catalog = _measured_shell_responses()
    rows = {}
    for uid, profile in catalog["profiles"].items():
        rows[uid] = []
        for sample in profile["samples"]:
            bb = sample["shell_bounds_cm"]
            indices = [surface(s) for s in sample["source_archives"]]
            half = (bb["x_max"] - bb["x_min"]) / 2
            row = {"shell_bounds_cm": bb}
            for side, label, end in ((1, "front", bb["y_max"]), (-1, "rear", bb["y_min"])):
                row[label] = [[sample_depth(indices, side, half*u/10, bb["z_min"] + h, end)
                               for u in range(9)] for h in range(5, 66, 5)]
            rows[uid].append(row)
    return {"source": catalog["revision"], "build": catalog["automation_build"],
            "height_step_cm": 5, "half_width_step": .1, "profiles": rows}


if __name__ == "__main__":
    result = derive()
    path = Path("src/automation_seed/data/native-fascia-v1.json")
    path.write_bytes((json.dumps(result, separators=(",", ":")) + "\n").encode())
    for uid, states in result["profiles"].items():
        for state in states:
            print(uid, [(label, sum(v is not None for row in state[label] for v in row))
                        for label in ("front", "rear")])
