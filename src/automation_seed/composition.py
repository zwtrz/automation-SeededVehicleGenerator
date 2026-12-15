"""V4 role-aware requests. Literal Seed never enters the parser."""
from dataclasses import dataclass, asdict
import re
import unicodedata

from .inspired import descriptors, interpret_v3, choose_v5, REFERENCES
from .rng import Stream

# Rounded silhouette goals in mm, not homologation data. Electrical target
# trims and manufacturer sources live alongside the motor model in ev.py.
SHAPES = {
    "BYD Dolphin Mini": ("hatchback", (3780,1720,1580,2500)),
    "BYD Dolphin": ("hatchback", (4290,1770,1570,2700)),
    "BYD Seal": ("sedan", (4800,1880,1460,2920)),
    "Tesla Model 3": ("sedan", (4720,1850,1440,2875)),
    "Tesla Model S": ("sedan", (5000,1980,1440,2960)),
    "Tesla Model X": ("suv", (5050,2000,1680,2960)),
    "Tesla Model Y": ("suv", (4800,1920,1620,2890)),
    "Tesla Cybertruck": ("truck", (5700,2100,1800,3600)),
}
# 458 Italia, Ferrari 2016 prospectus p.66. Generic Ferrari requests
# use this as a preference, not a claim that a stock part is a Ferrari.
FERRARI = "https://cdn.ferrari.com/cms/network/media/pdf/12_prospectus_ferrari_n_v_eu_20160103.pdf#page=66"
_ALIASES = (
    ("BYD Dolphin Mini", r"(?:byd )?(?:dolphin mini|seagull)"),
    ("BYD Dolphin", r"(?:byd )?dolphin"), ("BYD Seal", r"(?:byd )?seal"),
    *((f"Tesla Model {i}", rf"(?:tesla )?model ?{i.lower()}") for i in "3syx"),
    ("Tesla Cybertruck", r"(?:tesla )?cybertruck"),
    ("BYD Dolphin Mini", "byd"), ("Tesla Model 3", "tesla"),
    ("Ferrari 458", r"ferrari 458(?: italia)?"), ("Ferrari 488", r"ferrari 488(?: gtb)?"),
    ("Ferrari", "ferrari"), ("kwid",r"(?:renault )?(?:kwidd?|kwiid|qwid|quid)"),
    ("beetle",r"fusca|beetle|kafer"), ("uno",r"(?:fiat )?uno"),
)


def alias(text):
    return next((name for name, pattern in _ALIASES if re.search(r"\b(?:"+pattern+r")\b",text)), None)


@dataclass(frozen=True)
class Request:
    body: str | None
    engine: str | None
    style: str | None
    propulsion: str
    power_kw: float | None
    layout: str | None
    turbo: bool | None
    rpm: int | None
    battery_kwh: float | None
    drive: str | None
    explicit_power: bool
    explicit_layout: bool
    unknown_engine: str | None


def parse_request(seed, propulsion="auto"):
    text = "".join(c for c in unicodedata.normalize("NFKD",seed[:2048].casefold())
                   if not unicodedata.combining(c))
    text = " ".join(re.sub(r"['’]s\b","",text).split())
    base = interpret_v3(text)
    left, right = text, ""
    sw = re.search(r"\b([\w]+(?: 458| 488)?)\s*[- ]swapped\b",text)
    if sw:
        right = sw[1]
        left = text[:sw.start()]+" "+text[sw.end():]
    else:
        m = re.search(r"\b(?:(?:com )?motor(?: (?:de|do|da))?|engine (?:from|of)|swap(?: de)?|with (?=[^,]*\bengine\b))\s+",text)
        if m:
            left,right=text[:m.start()],text[m.end():]
    body=alias(re.split(r"\b(?:estilo|style|styled like)\b",left)[0])
    donor=alias(right)
    layout=base.get("layout")
    power=base.get("power_kw")
    turbo=base.get("turbo")
    rpm=re.search(r"\b(\d{3,5})\s*rpm\b",text)
    capacity=re.search(r"\b(\d{1,3}(?:[.,]\d+)?)\s*kwh\b",text)
    if propulsion == "auto":
        if re.search(r"\b(?:ice|gasolina|combustao|petrol|gasoline)\b",text):
            propulsion="ice"
        elif re.search(r"\b(?:bev|ev|electric|eletric[oa]s?)\b",text):
            propulsion="ev"
        elif layout or donor in ("kwid","beetle") or (donor or "").startswith("Ferrari"):
            propulsion="ice"
        else:
            propulsion="ev" if (donor or body) in SHAPES else "ice"
    preferred = donor or body
    if propulsion=="ice" and (preferred or "").startswith("Ferrari"):
        layout=layout or "V8"
        power=power if power is not None else (490. if preferred=="Ferrari 488" else 570*.73549875)
        if turbo is None:
            turbo=preferred=="Ferrari 488"
    elif propulsion=="ice" and donor in ("kwid","beetle"):
        layout=layout or ("Inl3" if donor=="kwid" else "Box4")
        power=power if power is not None else (80 if donor=="kwid" else 50)*.73549875
    return Request(body,donor,base.get("style"),propulsion,power,layout,turbo,
                   int(rpm[1]) if rpm else None,float(capacity[1].replace(",",".")) if capacity else None,
                   base.get("drive"),"power_kw" in base,"layout" in base,
                   right[:72] if right and not donor and not layout and propulsion=="ice" else None)


def electric_structure(catalog, ref, plan, root, attempt, literal):
    desc=descriptors(catalog.path,catalog.fingerprint)
    kind,dims=SHAPES.get(ref, REFERENCES[ref][1::2] if ref in REFERENCES else (None,()))
    eligible=[]
    for d in catalog.designs:
        if plan["drivetrain"] not in d.drive_type or d.body_variant_uid not in desc:
            continue
        typ,actual=desc[d.body_variant_uid]
        score=(typ!=kind if kind else False,
               sum(abs(x-y)/y for x,y in zip(actual,dims))+.004*max(0,2015-d.year),
               d.trim_uid)
        eligible.append((score,d,typ,actual))
    if not eligible:
        raise ValueError("No catalog vehicle with the requested electric drive axle.")
    eligible.sort(key=lambda r:r[0])
    pool=[q for q in eligible if not q[0][0]] or eligible
    ix=Stream(root,"ev-carrier-v1",attempt).integer(0,len(pool)-1) if literal or not dims else attempt%len(pool)
    _,vehicle,typ,actual=pool[ix]
    return vehicle,dict(source_mm=actual,target_mm=list(dims),body_class=typ,source_year=vehicle.year,
                        selected_drivetrain=vehicle.drive_type,carrier_only=True)


def compose(seed, opts, catalog, root, attempt, structure, tendencies):
    inspired=opts.get("input_mode")=="inspired-v5"
    mode=opts.get("propulsion","auto")
    if not inspired:
        if mode=="auto":
            mode="ev" if Stream(root,"seed-ev-v1",0).integer(0,9)==0 else "ice"
        if mode=="ice":
            return None,None,None
    req=parse_request(seed if inspired else "",mode)
    intent=interpret_v3(seed) if inspired else {}
    intent.pop("reference",None)
    if req.body in REFERENCES:
        intent["reference"]=req.body
    if req.body:
        intent.pop("vehicle_class",None)
    if (req.body or "").startswith("Ferrari"):
        intent["vehicle_class"]="supercar"
    if req.body in SHAPES and req.propulsion=="ice":
        intent["vehicle_class"]={"hatchback":"compact"}.get(SHAPES[req.body][0],SHAPES[req.body][0])
    intent["composition"]=asdict(req)
    if req.propulsion=="ev":
        from .ev import build_ev_plan
        plan=build_ev_plan(req.engine or req.body or "",power_kw=req.power_kw,
                           battery_kwh=req.battery_kwh,drivetrain=req.drive)
        vehicle,meta=electric_structure(catalog,req.body,plan,root,attempt,not inspired)
        intent.update(meta)
        return intent if inspired else None,(vehicle,vehicle,None),plan
    for key in ("layout","power_kw","turbo"):
        val=getattr(req,key)
        if val is not None:
            intent[key]=val
    if (req.engine or req.body or "").startswith("Ferrari"):
        intent["engine_character"]={"source":FERRARI,"target_rpm":req.rpm or (8000 if req.turbo else 9000)}
    candidates=[]
    # Compare complete donor routes. Only inferred architecture can yield to
    # a materially stronger, still same-class engine.
    for relaxed in ([False,True] if req.engine and not req.explicit_layout and req.power_kw else [False]):
        trial=dict(intent)
        if relaxed:
            trial.pop("layout",None)
            if "turbo" not in interpret_v3(seed):
                trial.pop("turbo",None)
        result=choose_v5(catalog,trial,root,attempt,structure,brand_tendencies=tendencies,shape_tie=True)
        if result is None:
            continue
        donor=result[1]
        cost=abs((donor.source_power or 0)-req.power_kw)/req.power_kw if req.power_kw else 0
        if req.layout and f"_{req.layout}_" not in donor.engine_layout:
            cost+=.27
        candidates.append((cost,trial,result))
    if not candidates:
        return intent,None,None
    _,winner,result=min(candidates,key=lambda v:v[0])
    if req.engine:
        winner["architecture_trials"]=[dict(trial_id=f"architecture-{i}",layout=r[1].engine_layout,
            source_kw=r[1].source_power,variant=r[1].variant_uid,body=r[0].body_variant_uid,
            selected=r==result) for i,(_,_,r) in enumerate(candidates)]
        winner["architecture_substituted"]=bool(req.layout and f"_{req.layout}_" not in result[1].engine_layout)
    return winner,result,None

