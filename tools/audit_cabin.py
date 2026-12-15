"""Usage: python tools/audit_cabin.py path/to/job.json ..."""
from pathlib import Path
import json
import sys
from automation_seed.cabin_audit import measure

for name in sys.argv[1:]:
    path = Path(name)
    job = json.loads(path.read_text("utf8"))
    if not job["design"].get("fixtures",{}).get("interior",{}).get("placements"):
        continue
    folder = path.parent / "attempts" / str(job["candidate_index"])
    for file in ("native.zip", "vehicle.zip"):
        if (folder / file).is_file():
            try:
                measured = measure(folder / file, job["design"]["fixtures"]["interior"])
            except (ValueError, KeyError, IndexError) as exc:
                print(json.dumps(dict(job=job["job_id"], file=file, unsupported=str(exc))))
                continue
            print(json.dumps(dict(job=job["job_id"], file=file,
                                  body0_frame=measured["body0_frame"],
                                  chassis1_frame=measured["chassis1_frame"],
                                  seats=measured["seats"])))
