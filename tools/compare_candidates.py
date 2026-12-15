from automation_seed.jobs import JobService
from automation_seed.generator import generate
from automation_seed.generation_profiles import hooks_for_profile
from dataclasses import replace
from uuid import uuid4
s=JobService()
b,c=s._source()
c=replace(c,designs=tuple(reversed(c.designs)))
for seed,p,a,side in [("", "playable-v2",0,"lhd"),("S\xe3o 🚗","playable-v3",1,"rhd")]:
 r=generate(seed,c,job_id=uuid4(),build_id=b,attempt=a,palette_path=s.workspace/"catalog/control.car",hooks=hooks_for_profile(p,morph_path=s.workspace/"catalog/playable-morph.json"),generation_options={"steering_side":side})
 print(p,r.fingerprint)
