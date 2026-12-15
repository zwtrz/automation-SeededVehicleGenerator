"""Small local Portuguese / English reference matcher. See README for provenance."""
from contextlib import closing
from decimal import Decimal
from functools import lru_cache
import hashlib
import json
import re
import unicodedata

from .catalog import _connection
from .dotcar import parse
from .rng import Stream

# Authored body preferences, then manufacturer's length, width, height and wheelbase in mm.
REFERENCES = {
    "beetle": (("fusca","beetle","kafer"), "sedan", 1969, (4070,1540,1500,2400)),
    "kwid": (("kwid","renault kwid"), "hatchback", 2020, (3731,1579,1481,2423)),
    "uno": (("uno","fiat uno"), "hatchback", 1995, ()),
}
DIGEST = hashlib.sha256(json.dumps(REFERENCES,sort_keys=True).encode()).hexdigest()
PARSER_V2_DIGEST = hashlib.sha256(json.dumps(
    {"references": REFERENCES,
     "units": {"cv": "0.73549875", "cavalos": "0.73549875", "hp": "0.745699872", "kw": "1"},
     "aliases": {"kwid": ["kwid", "kwidd", "kwiid", "qwid", "renault quid", "renault qwid"]}},
    sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def interpret(seed):
    text = "".join(c for c in unicodedata.normalize("NFKD",seed[:2048].casefold())
                   if not unicodedata.combining(c))
    words = " " + " ".join(re.findall(r"\w+",text)) + " "
    found = sorted({key for key,(aliases,*_) in REFERENCES.items()
                    if any(" "+alias+" " in words for alias in aliases)})
    intent = dict(parser="inspired-1", data=DIGEST, truncated=len(seed)>2048, conflicts=[])
    if len(found)==1:
        intent["reference"] = found[0]
    elif found:
        intent["conflicts"].append("model")
    units = {"cavalos":"0.7355","cv":"0.7355","hp":"0.7457","kw":"1"}
    requests = re.findall(r"\b(\d{1,7}(?:[.,]\d{1,3})?)\s*(cv|hp|kw|cavalos)\b", text)
    if len(requests)==1:
        number,unit = requests[0]
        intent.update(power_kw=float(Decimal(number.replace(",","."))*Decimal(units[unit])),unit=unit)
    elif requests:
        intent["conflicts"].append("power")
    layout = re.search(r"\b(v|i)\s*(12|16|10|8|6|5|4|3)\b",text)
    if layout:
        intent["layout"] = ("V" if layout[1]=="v" else "Inl")+layout[2]
    if re.search(r"\bturbo\b",text):
        intent["turbo"] = True
    if "fipe" in text or "r$" in text:
        intent["price"] = "unsupported"
    for style,pattern in (("cursed","fudido|zoado|cursed"),("street_tuner","tunado|tuned"),
                          ("classic","velho|classico|classic"),("sport","esportivo|sport")):
        if re.search(r"\b("+pattern+r")\b",text):
            intent["style"] = style
            break
    return intent


def interpret_v2(seed):
    """Versioned local parser with exact aliases, explicit ambiguity and precise units."""
    normalized = unicodedata.normalize("NFKC", seed[:2048].casefold())
    text = "".join(c for c in unicodedata.normalize("NFKD", normalized)
                   if not unicodedata.combining(c))
    words = re.findall(r"\w+", text)
    padded = " " + " ".join(words) + " "
    modern_beetle = bool(re.search(r"\b(?:new|modern)\s+beetle\b", padded))
    aliases = {
        "beetle": ("fusca", "kafer", "beetle"),
        "kwid": ("renault kwid", "kwid", "kwidd", "kwiid", "qwid", "renault quid", "renault qwid"),
        "uno": ("fiat uno", "uno"),
    }
    found = sorted({key for key, values in aliases.items()
                    if any(f" {alias} " in padded for alias in sorted(values, key=len, reverse=True))})
    if modern_beetle:
        classic_words = {"fusca", "kafer"} & set(words)
        found = [key for key in found if key != "beetle"]
    intent = {"parser": "inspired-2", "data": PARSER_V2_DIGEST,
              "truncated": len(seed) > 2048, "conflicts": []}
    if len(found) == 1:
        intent["reference"] = found[0]
    elif len(found) > 1:
        intent["conflicts"].append("model")
    elif modern_beetle:
        if classic_words:
            intent["conflicts"].append("model")
        else:
            intent["unsupported_reference"] = "modern_beetle"

    units = {"cv": Decimal("0.73549875"), "cavalos": Decimal("0.73549875"),
             "hp": Decimal("0.745699872"), "kw": Decimal("1")}
    requests = re.findall(r"\b(\d{1,7}(?:[.,]\d{1,3})?)\s*(cv|hp|kw|cavalos)\b", text)
    if len(requests) == 1:
        number, unit = requests[0]
        intent.update(power_kw=float(Decimal(number.replace(",", ".")) * units[unit]), unit=unit)
    elif requests:
        intent["conflicts"].append("power")
    layout = re.search(r"\b(v|i)\s*(12|16|10|8|6|5|4|3)\b|\binline\s*(12|10|8|6|5|4|3)\b", text)
    if layout:
        if layout[1]:
            intent["layout"] = ("V" if layout[1] == "v" else "Inl") + (layout[2] or "")
        else:
            intent["layout"] = "Inl" + layout[3]
    if re.search(r"\bturbo(?:charged)?\b", text):
        intent["turbo"] = True
    if "fipe" in text or "r$" in text:
        intent["price"] = "unsupported"
    for style, pattern in (("cursed", r"fudido|zoado|cursed"),
                           ("street_tuner", r"tunado|tuned"),
                           ("classic", r"velho|classico|classic"),
                           ("sport", r"esportivo|sport")):
        if re.search(r"\b(" + pattern + r")\b", text):
            intent["style"] = style
            break
    return intent


@lru_cache(maxsize=2)
def descriptors(path, digest):
    from .exterior import _BODY_TYPE_TO_CLASS
    result = {}
    with closing(_connection(path)) as db:
        for row in db.execute("SELECT DISTINCT BodyVariant FROM Trims ORDER BY BodyVariant"):
            body = parse(row[0])
            if body.get("ModID") != b"":
                continue
            dims = body.get("BodyDimensions")
            if not dims:
                continue
            values = [dims.get(k) for k in "yxz"] + [body.get("WheelBase")]
            if all(isinstance(x,(float,int)) and x>0 for x in values):
                result.setdefault(body.get("UID").decode(), (
                    _BODY_TYPE_TO_CLASS.get(body.get("BodyType",b"").decode(),"unknown"),
                    [round(x*10) for x in values]))
    return result


def choose(catalog, intent, root, attempt, *, brand_tendencies=None):
    ref = REFERENCES.get(intent.get("reference"))
    if (not ref and not any(k in intent for k in ("layout","turbo","power_kw"))
            and not brand_tendencies):
        return None
    bodies = descriptors(catalog.path,catalog.fingerprint) if ref else {}
    ranked = []
    if isinstance(brand_tendencies, dict):
        source_powers = [float(row.source_power) for row in catalog.designs
                         if row.source_power is not None and row.source_power > 0]
        displacements = [float(row.displacement) for row in catalog.designs
                         if row.displacement is not None and row.displacement > 0]
    else:
        source_powers, displacements = [], []
    for d in catalog.designs:
        penalty = 0
        if ref:
            if d.body_variant_uid not in bodies:
                continue
            kind, actual = bodies[d.body_variant_uid]
            penalty += .28*(kind!=ref[1]) + min(.3,abs(d.year-ref[2])*.006)
            penalty += sum(abs(a-b)/b for a,b in zip(actual,ref[3]))
        if "layout" in intent:
            penalty += .65*("_"+intent["layout"]+"_" not in d.engine_layout)
        if intent.get("turbo"):
            penalty += .45*("Turbo" not in d.aspiration)
        if "power_kw" in intent:
            target = intent["power_kw"]
            penalty += 1.25*abs((d.source_power or 0)-target)/max(target,20)
        if isinstance(brand_tendencies, dict):
            preference = _brand_engine_preference_penalty(
                d, brand_tendencies, power_ceiling=max(source_powers, default=0.0),
                min_displacement=min(displacements, default=0.0),
                max_displacement=max(displacements, default=0.0),
            )
            ranked.append((round(penalty,6), preference, d.trim_uid, d))
        else:
            ranked.append((round(penalty,6),d.trim_uid,d))
    if not ranked:
        intent["fallback"] = "no_matching_dimensions"
        return None
    ranked.sort()
    if isinstance(brand_tendencies, dict):
        ties = [d for score,_,_,d in ranked[:8] if score <= ranked[0][0]+.025]
    else:
        ties = [d for score,_,d in ranked[:8] if score <= ranked[0][0]+.025]
    pick = ties[Stream(root,"inspired-match",attempt).integer(0,len(ties)-1)]
    intent.update(source_power_kw=pick.source_power, source_year=pick.year)
    if ref:
        kind,actual = bodies[pick.body_variant_uid]
        intent.update(body_class=kind, source_mm=actual, target_mm=ref[3],
                      error_mm=[a-b for a,b in zip(actual,ref[3])])
    if isinstance(brand_tendencies, dict):
        intent["brand_engineering_preference"] = {
            "revision": "brand-dna-v3",
            "preferred_engine_layout": brand_tendencies.get("preferred_engine_layout"),
            "preferred_aspiration": brand_tendencies.get("preferred_aspiration"),
            "target_character": brand_tendencies.get("target_character"),
            "preference_strength": brand_tendencies.get("preference_strength"),
            "selected_layout_matches": (None if not brand_tendencies.get("preferred_engine_layout") else
                                         str(brand_tendencies["preferred_engine_layout"]) in str(pick.engine_layout)),
            "selected_aspiration_matches": (None if not brand_tendencies.get("preferred_aspiration") else
                                            str(brand_tendencies["preferred_aspiration"]) == str(pick.aspiration)),
            "explicit_requests_override": True,
            "native_compatibility_override": True,
            "catalog_power_is_not_realized_output": True,
        }
    return pick


def _body_shape_score(kind, actual, target_class, target_year, source_year, target_dims):
    """Score only body descriptors; engine power is deliberately absent."""
    score = .28 * (kind != target_class) + min(.3, abs(source_year - target_year) * .006)
    if target_dims:
        score += sum(abs(a - b) / b for a, b in zip(actual, target_dims))
    return score


def _brand_engine_preference_penalty(engine, tendencies, *, power_ceiling, min_displacement, max_displacement):
    """Return a small tie-break cost; compatibility and explicit intent rank first."""
    if not isinstance(tendencies, dict):
        return 0.0
    try:
        strength = max(0.0, min(1.0, float(tendencies.get("preference_strength", 0.0))))
    except (TypeError, ValueError):
        strength = 0.0
    if strength <= 0:
        return 0.0

    penalty = 0.0
    preferred_layout = tendencies.get("preferred_engine_layout")
    if preferred_layout and str(preferred_layout) not in str(engine.engine_layout):
        penalty += 0.025
    preferred_aspiration = tendencies.get("preferred_aspiration")
    if preferred_aspiration and str(preferred_aspiration) != str(engine.aspiration):
        penalty += 0.025

    # These are weak native catalog proxies. They never claim calculated
    # economy, torque, reliability, or realized performance.
    character = tendencies.get("target_character")
    displacement = float(engine.displacement or 0.0)
    span = max(max_displacement - min_displacement, 1e-9)
    if character == "performance" and power_ceiling > 0:
        power = float(engine.source_power or 0.0)
        penalty += 0.02 * (1.0 - max(0.0, min(1.0, power / power_ceiling)))
    elif character == "economy" and max_displacement > 0:
        penalty += 0.02 * max(0.0, min(1.0, (displacement - min_displacement) / span))
    return round(penalty * strength, 8)


def choose_v2(catalog, intent, root, attempt, default_structure, *, touring=False,
              lock_reference_shape=False, brand_tendencies=None, stock_pool=None):
    """Match body shape first, then choose a catalog-verified powertrain independently."""
    ref = REFERENCES.get(intent.get("reference"))
    if (not ref and not any(k in intent for k in ("layout", "turbo", "power_kw"))
            and not brand_tendencies and not stock_pool):
        return None

    bodies = descriptors(catalog.path, catalog.fingerprint) if ref else {}
    body_score = None
    body_dims = None
    structure = default_structure
    structures = [default_structure]
    if ref:
        aliases, target_class, target_year, target_dims = ref
        ranked_bodies = {}
        for design in catalog.designs:
            desc = bodies.get(design.body_variant_uid)
            if desc is None:
                continue
            kind, actual = desc
            score = _body_shape_score(kind, actual, target_class, target_year, design.year, target_dims)
            record = ranked_bodies.get(design.body_variant_uid)
            stable = (score, abs(design.year - target_year), design.trim_uid)
            if record is None or stable < record[0]:
                ranked_bodies[design.body_variant_uid] = (stable, kind, actual, design)
        if not ranked_bodies:
            intent["fallback"] = "no_body_descriptor_match"
            return None
        body_uid, record = min(ranked_bodies.items(), key=lambda item: (item[1][0][0], item[0]))
        body_score = record[0][0]
        body_kind, body_dims = record[1], record[2]
        structures = [d for d in catalog.designs if d.body_variant_uid == body_uid]
        structures.sort(key=lambda d: (abs(d.year - target_year), d.trim_uid))

    tune = touring and bool(intent.get("power_kw"))
    if tune and ref and not lock_reference_shape:
        # Keep the silhouette and period. Allow a larger footprint for power.
        shortlist = {uid for uid, (key, kind, dims, _) in ranked_bodies.items()
                     if kind == body_kind and key[0] <= body_score + .34
                     and (not target_dims or all(.78 <= x/y <= 1.23 for x,y in zip(dims,target_dims)))
                     and (intent.get("reference") != "beetle" or key[1] <= 16)}
        shortlist.add(body_uid)
        structures = sorted((d for d in catalog.designs if d.body_variant_uid in shortlist),
                            key=lambda d: d.trim_uid)
    candidates = []
    extended = intent.get("parser") == "inspired-3"
    for body_trim in stock_pool or structures:
        candidates.append({"structure": body_trim, "engine": body_trim,
                           "match": None, "route": "body_trim"})
        if stock_pool:
            continue
        candidates.extend({"structure": body_trim, "engine": engine, "match": None,
                           "route": "observed_same_body_mounts"}
                          for engine in catalog.compatible_engines(body_trim))
        matches = catalog.powertrain_candidates(body_trim, include_projected=True)
        candidates.extend({"structure": body_trim, "engine": match.donor,
                           "match": match, "route": match.route}
                          for match in matches)
    unique = {}
    for item in candidates:
        key = (item["structure"].trim_uid, item["engine"].trim_uid, item["route"])
        unique.setdefault(key, item)
    candidates = list(unique.values())

    def layout_matches(engine):
        wanted = intent.get("layout")
        return wanted is None or f"_{wanted}_" in engine.engine_layout

    def turbo_matches(engine):
        if extended and intent.get("turbo") is False:
            return "Natural" in engine.aspiration
        return not intent.get("turbo") or "Turbo" in engine.aspiration

    def drive_matches(item):
        if not extended or "drive" not in intent:
            return True
        match = item["match"]
        drive = item["engine"] if match and match.transfer_mounts else item["structure"]
        return intent["drive"] in drive.drive_type

    constrained = [item for item in candidates
                   if layout_matches(item["engine"]) and turbo_matches(item["engine"]) and drive_matches(item)]
    constraint_fallback = not constrained and any(k in intent for k in ("layout", "turbo"))
    pool = constrained or candidates
    target_kw = intent.get("power_kw")
    source_powers = [float(item["engine"].source_power) for item in pool
                     if item["engine"].source_power is not None and item["engine"].source_power > 0]
    displacements = [float(item["engine"].displacement) for item in pool
                     if item["engine"].displacement is not None and item["engine"].displacement > 0]
    power_ceiling = max(source_powers, default=0.0)
    min_displacement = min(displacements, default=0.0)
    max_displacement = max(displacements, default=0.0)
    if lock_reference_shape:
        # The v3 policy treats the reference body as a hard selection stage.
        # A high output donor on a different body may not buy its way into the
        # shortlist; only powertrains observed as compatible with this body are
        # considered below.
        intent["selection_policy"] = "inspired-v3-shape-locked"
        intent["reference_shape_locked"] = bool(ref)
        powers = [float(item["engine"].source_power) for item in pool
                  if item["engine"].source_power is not None and item["engine"].source_power > 0]
        if powers:
            ceiling = max(powers)
            intent["compatible_catalog_source_power_range_kw"] = [round(min(powers), 2), round(ceiling, 2)]
            intent["compatible_catalog_source_power_ceiling_kw"] = round(ceiling, 2)
            if target_kw is not None:
                intent["target_above_compatible_catalog_source_ceiling"] = bool(target_kw > ceiling)
                intent["requested_minus_catalog_source_ceiling_kw"] = round(target_kw - ceiling, 2)

    def ranking(item):
        engine, route = item["engine"], item["route"]
        body_trim = item["structure"]
        power = engine.source_power if engine.source_power and engine.source_power > 0 else None
        power_gap = abs(power - target_kw) / max(target_kw, 1.0) if target_kw and power else 10.0
        route_order = {"body_trim": 0, "observed_same_body_mounts": 1,
                       "identical_mounts": 2, "observed_same_platform": 3,
                       "experimental_sibling_platform": 4,
                       "experimental_cross_family_envelope_v1": 5}.get(route, 6)
        layout_miss = int(not layout_matches(engine))
        turbo_miss = int(not turbo_matches(engine)) + int(not drive_matches(item))
        brand_penalty = _brand_engine_preference_penalty(
            engine, brand_tendencies, power_ceiling=power_ceiling,
            min_displacement=min_displacement, max_displacement=max_displacement,
        )
        if tune and power:
            from math import log
            shape = ranked_bodies[body_trim.body_variant_uid][0][0] if ref else 0
            # Favor engines already near the target, with modest room to detune.
            residual = abs(log(power / target_kw))
            cost = residual + shape * 1.65 + .018 * route_order
            return (layout_miss + turbo_miss, round(cost, 8), route_order, brand_penalty,
                    body_trim.trim_uid, engine.trim_uid, engine.variant_uid)
        return (layout_miss + turbo_miss, round(power_gap, 8) if target_kw else 0.0,
                abs(body_trim.year - ref[2]) if ref else 0,
                route_order, brand_penalty, body_trim.trim_uid, engine.trim_uid, engine.variant_uid)

    pool.sort(key=ranking)
    if tune:
        pool = [item for item in pool if (item["engine"].source_power or 0)>0] or pool
        unique_engines = {}
        for item in pool:
            unique_engines.setdefault(item["engine"].variant_uid, item)
        pool = list(unique_engines.values())
        # Compare usable bore travel for the leading compatible engines. Only
        # credit reachable displacement, never extrapolate boost or redline.
        from .catalog import _read_record
        from .mechanics import tune_power
        from math import log
        def tuned_cost(item):
            engine = item["engine"]
            score = list(ranking(item))
            if not engine.source_power or engine.source_power <= 0:
                return score
            variant = _read_record(db, "Variant", engine.variant_uid)
            family = _read_record(db, "Family", engine.family_uid)
            capacity = variant.get("Capacity")
            tuner = tune_power_v5 if extended else tune_power
            changes = tuner(family, variant, target_kw, engine.source_power)
            if "Capacity" in changes:
                gap = log(engine.source_power/target_kw)
                travel = log(changes["Capacity"]/capacity)
                score[1] += .5*(abs(gap+travel)-abs(gap))
            return score

        # Keep a close match stable instead of trading it for uncertain tuning gains.
        if abs((pool[0]["engine"].source_power or 0)-target_kw) > .03*target_kw:
            with closing(_connection(catalog.path)) as db:
                pool[:8] = sorted(pool[:8], key=tuned_cost)
        intent["evaluated_engines"] = len(pool)
        intent["shortlist_kw"] = [round(item["engine"].source_power or 0,2) for item in pool[:4]]
    index = min(attempt, len(pool)-1) if tune else 0
    if stock_pool and not tune:
        # The sorted prefix shares all hard constraints. A narrow soft cost
        # band keeps continuous brand preferences from fixing one trim forever.
        best = ranking(pool[0])
        count = 0
        for item in pool:
            score = ranking(item)
            if score[:4] != best[:4] or score[4] > best[4] + .005:
                break
            count += 1
        index = Stream(root, "inspired-class", attempt).integer(0, count-1)
    chosen = pool[index]
    structure = chosen["structure"]
    engine = chosen["engine"]
    if tune and ref:
        key, body_kind, body_dims, _ = ranked_bodies[structure.body_variant_uid]
        body_score = key[0]
    selected_match = chosen["match"]
    selection = None
    if selected_match is not None:
        from .structure import StructuralSelection
        selection = StructuralSelection(engine, {
            "route": selected_match.route,
            "candidate_count": len(pool),
            "platform_evidence_version": 2,
            "validation": "offline",
            "body_trim_uid": structure.trim_uid,
            "donor_trim_uid": engine.trim_uid,
            "engine_variant": engine.variant_uid,
            "engine_swapped": engine.variant_uid != structure.variant_uid,
            "mounts_identical": selected_match.identical_mounts,
            "mounts_transferred": selected_match.transfer_mounts,
            "cross_body_variant": engine.body_variant_uid != structure.body_variant_uid,
            "cross_body_family": engine.body_family_uid != structure.body_family_uid,
            "selection_reason": "inspired_powertrain_after_independent_body_match",
        })

    if ref:
        intent.update(body_class=body_kind, source_mm=body_dims, target_mm=list(ref[3]),
                      error_mm=[a - b for a, b in zip(body_dims, ref[3])] if ref[3] else None,
                      body_shape_score=round(float(body_score), 6), source_year=structure.year)
    if intent.get("power_kw") is not None:
        actual_source = float(engine.source_power or 0.0)
        intent.update(selected_source_power_kw=actual_source,
                      source_power_gap_kw=round(actual_source - intent["power_kw"], 2),
                      source_power_gap_fraction=round((actual_source - intent["power_kw"])
                                                      / max(intent["power_kw"], 1.0), 4),
                      power_metric="catalog native source power; not generated result")
    intent.update(selected_engine_layout=engine.engine_layout,
                  selected_aspiration=engine.aspiration,
                  powertrain_route=chosen["route"])
    if isinstance(brand_tendencies, dict):
        preferred_layout = brand_tendencies.get("preferred_engine_layout")
        preferred_aspiration = brand_tendencies.get("preferred_aspiration")
        intent["brand_engineering_preference"] = {
            "revision": "brand-dna-v3",
            "preferred_engine_layout": preferred_layout,
            "preferred_aspiration": preferred_aspiration,
            "target_character": brand_tendencies.get("target_character"),
            "preference_strength": brand_tendencies.get("preference_strength"),
            "selected_layout_matches": (None if not preferred_layout else
                                         str(preferred_layout) in str(engine.engine_layout)),
            "selected_aspiration_matches": (None if not preferred_aspiration else
                                            str(preferred_aspiration) == str(engine.aspiration)),
            "explicit_requests_override": True,
            "native_compatibility_override": True,
            "catalog_power_is_not_realized_output": True,
        }
    if constraint_fallback:
        intent["unmet_powertrain_constraints"] = [k for k in ("layout", "turbo") if k in intent]
    return structure, engine, selection


def choose_v3(catalog, intent, root, attempt, default_structure, *, brand_tendencies=None):
    """Use the best reference body, then rank only its observed compatible engines.

    The parser and mechanical construction remain shared with Inspired V2. This
    selection revision removes V2's optional body shortlist expansion for power
    requests so requested output cannot silently replace the recognizable body.
    """
    return choose_v2(catalog, intent, root, attempt, default_structure,
                     touring=True, lock_reference_shape=True,
                     brand_tendencies=brand_tendencies)


def _closest_reference_body_score(catalog, ref):
    """Return the best per-body score using the same descriptors as selection."""
    _aliases, target_class, target_year, target_dims = ref
    bodies = descriptors(catalog.path, catalog.fingerprint)
    ranked = {}
    for design in catalog.designs:
        description = bodies.get(design.body_variant_uid)
        if description is None:
            continue
        kind, actual = description
        score = _body_shape_score(kind, actual, target_class, target_year,
                                  design.year, target_dims)
        stable = (score, abs(design.year - target_year), design.trim_uid)
        previous = ranked.get(design.body_variant_uid)
        if previous is None or stable < previous:
            ranked[design.body_variant_uid] = stable
    if not ranked:
        return None
    return min(ranked.values())[0]


def choose_v4(catalog, intent, root, attempt, default_structure, *, brand_tendencies=None):
    """Balance recognizable body fit with a bounded, tunable powertrain search.

    V3 remains the strict shape-locked policy for historical replay. V4 reuses
    V2's existing same-class body shortlist (score delta <= 0.34, dimensions
    within 0.78..1.23 of the reference, and a 16-year Beetle era window), then
    ranks only existing compatible/catalog-projected engine routes. Explicit
    layout/turbo filters and the target-aware tuning estimate rank before soft
    brand preferences. Catalog power remains a donor/source metric, not an
    Automation-calculated result.
    """
    ref = REFERENCES.get(intent.get("reference"))
    result = choose_v2(catalog, intent, root, attempt, default_structure,
                       touring=True, lock_reference_shape=False,
                       brand_tendencies=brand_tendencies)
    if result is None:
        return None

    structure, engine, selection = result
    intent["selection_revision"] = "bounded-shape-power-tradeoff-v1"
    intent["selection_policy"] = (
        "bounded-shape-power-tradeoff" if ref else "compatible-powertrain-ranking")
    intent["reference_shape_locked"] = False if ref else None
    if ref:
        best_score = _closest_reference_body_score(catalog, ref)
        selected_score = intent.get("body_shape_score")
        delta = (None if best_score is None or selected_score is None
                 else round(float(selected_score) - float(best_score), 6))
        intent["shape_power_tradeoff"] = {
            "best_reference_body_score": best_score,
            "selected_body_score": selected_score,
            "shape_score_delta": delta,
            "maximum_shortlist_delta": 0.34,
            "same_body_class_required": True,
            "dimension_ratio_range": [0.78, 1.23],
            "beetle_year_window": 16 if intent.get("reference") == "beetle" else None,
            "catalog_power_is_not_realized_output": True,
        }
    explicit_constraints = {}
    if "layout" in intent:
        explicit_constraints["layout_satisfied"] = (
            f"_{intent['layout']}_" in str(engine.engine_layout))
    if intent.get("turbo"):
        explicit_constraints["turbo_satisfied"] = "Turbo" in str(engine.aspiration)
    if explicit_constraints:
        intent["explicit_powertrain_constraints"] = explicit_constraints
        unmet = [name.removesuffix("_satisfied") for name, satisfied in explicit_constraints.items()
                 if not satisfied]
        if unmet:
            intent["unmet_powertrain_constraints"] = unmet
        else:
            intent.pop("unmet_powertrain_constraints", None)
    if intent.get("power_kw") is not None:
        intent["native_power_status"] = "pending"
        intent["power_source_is_realized_output"] = False
    return structure, engine, selection

# These are catalog demographic labels, not manufacturer or model aliases.
_CLASSES = {
    "supercar": ("coupe", "SUPER", r"super ?car|supercarro|super ?esportivo"),
    "hypercar": ("coupe", "HYPER", r"hyper ?car|hipercarro|hiper ?esportivo"),
    "pickup": ("truck", "PICKUP", r"picape|pick[ -]?up|caminhonete|camionete"),
    "utility": ("suv", "FAMILY_UTILITY", r"utilitario|utility"),
    "suv": ("suv", "SUV", r"suv|sport utility vehicle|utilitario esportivo"),
    "van": ("van", None, r"van|furgao"),
    "minivan": ("peoplemover", None, r"minivan|monovolume"),
    "wagon": ("wagon", None, r"station wagon|wagon|perua"),
    "coupe": ("coupe", None, r"coupe|cupe"),
    "sedan": ("sedan", None, r"sedan|seda"),
    "compact": ("hatchback", "CITY", r"compact[oa]?|subcompact[oa]?|hatch(?:back)?"),
    "economy": ("hatchback", "CITY_ECO", r"economico|economica|economy car|fuel[ -]efficient"),
}
_DRIVES = {
    "FWD": r"fwd|front[ -]wheel drive|tracao dianteira",
    "RWD": r"rwd|rear[ -]wheel drive|tracao traseira",
    "AWD": r"awd|all[ -]wheel drive|tracao integral",
    "4x4": r"4wd|4x4|four[ -]wheel drive",
}
_LAYOUTS = r"\b(v|i|inline|boxer|flat)\s*[- ]?\s*(16|12|10|8|6|5|4|3)\b|\b([34568]) cilindros em linha\b"
PARSER_V3_DIGEST = hashlib.sha256(json.dumps(
    [PARSER_V2_DIGEST, _CLASSES, _DRIVES, _LAYOUTS], sort_keys=True).encode()).hexdigest()


def interpret_v3(seed):
    """Resolve exact PT/EN tokens without deriving a brand from the request."""
    intent = interpret_v2(seed)
    intent.update(parser="inspired-3", data=PARSER_V3_DIGEST)
    text = "".join(c for c in unicodedata.normalize("NFKD", seed[:2048].casefold())
                   if not unicodedata.combining(c))
    text = " ".join(text.split())

    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", text))

    def resolve(field, values):
        intent.pop(field, None)
        if len(values) == 1:
            intent[field] = next(iter(values))
        elif values:
            intent["conflicts"].append(field)

    classes = {key for key, (_, _, pattern) in _CLASSES.items() if has(pattern)}
    if "suv" in classes:
        classes.discard("utility")
    if classes & {"supercar", "hypercar"}:
        classes.discard("coupe")
    if "economy" in classes:
        classes.discard("compact")
    resolve("vehicle_class", classes)
    if "reference" in intent and "vehicle_class" in intent:
        if REFERENCES[intent["reference"]][1] != _CLASSES[intent["vehicle_class"]][0]:
            intent["conflicts"].append("vehicle_class")
        intent.pop("vehicle_class")  # exact model takes precedence
    resolve("drive", {drive for drive, pattern in _DRIVES.items() if has(pattern)})
    layouts = {"v": "V", "i": "Inl", "inline": "Inl", "boxer": "Box", "flat": "Box"}
    resolve("layout", {layouts.get(prefix, "Inl") + (count or inline)
                       for prefix, count, inline in re.findall(_LAYOUTS, text)})
    aspiration = set()
    if has(r"aspirado|aspirada|naturally aspirated|sem turbo|no turbo"):
        aspiration.add(False)
    if re.search(r"\b(?:turbo(?:charged)?|biturbo|twin[ -]turbo)\b",
                 re.sub(r"\b(?:sem|no) turbo\b", "", text)):
        aspiration.add(True)
    resolve("turbo", aspiration)
    return intent


@lru_cache(maxsize=2)
def _demographics(path, digest):
    with closing(_connection(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='TrimSlots'").fetchone():
            return {}
        return {uid.decode(): category.decode().removeprefix("EDEMOGRAPHIC::ED_")
                for uid, category in db.execute(
                    "SELECT TUID, TargetDemographic1 FROM TrimSlots ORDER BY TUID, TargetDemographic1")
                if uid and category}


def _stock_pool(catalog, intent):
    request = intent.get("vehicle_class")
    if not request:
        if "reference" in intent or not any(k in intent for k in ("drive", "layout", "turbo")):
            return None
        return catalog.designs
    kind, demographic, _ = _CLASSES[request]
    descriptions = descriptors(catalog.path, catalog.fingerprint)
    categories = _demographics(catalog.path, catalog.fingerprint)
    pool = [d for d in catalog.designs if descriptions.get(d.body_variant_uid, (None,))[0] == kind]
    if demographic:
        matched = [d for d in pool if categories.get(d.trim_uid) == demographic
                   or categories.get(d.trim_uid, "").startswith(demographic + "_")]
        if matched:
            return matched
        intent["class_fallback"] = "body_class_only"
    if not pool:
        intent["class_fallback"] = "no_matching_body"
    return pool


def tune_power_v5(family, variant, target, source):
    """Retain close native packages and limit other edits to proven block travel and controls."""
    from .mechanics import tune_power

    if not source or not target or source <= 0 or target <= 0 or abs(source - target) <= .03 * target:
        return {}
    return tune_power(family, variant, target, source)


def tune_intake_flow(variant, plan, edits):
    """One bounded intake step for large deficits on fully sized NA blocks."""
    if not plan or not plan.get("source_kw") or plan["target_kw"] < 1.4 * plan["source_kw"]:
        return
    ranges = plan.get("catalog_control_ranges") or {}
    if ("Natural" not in plan["aspiration"] or "Capacity" in edits
            or ranges.get("observations", 0) < 10 or "IntakeSize" not in edits):
        return
    lo, hi = ranges["IntakeSize"]
    current = edits["IntakeSize"]
    if lo <= current < hi:
        value = min(hi, .75, round(current + .15, 5))
        if current < value:
            variant.set("IntakeSize", value)
            edits["IntakeSize"] = value


def tune_cam_flow(catalog, engine, variant, plan, edits):
    """Keep donor valve hardware and rev ceiling. Bound lift/duration by comparable NA engines."""
    if not plan or "IntakeSize" not in edits or "Natural" not in engine.aspiration:
        return
    if "Capacity" in edits or plan["target_kw"] < 1.4 * plan["source_kw"]:
        return
    cam = variant.get("CamProfileSetting")
    fuel = variant.get("FuelType")
    if not isinstance(cam,float) or not isinstance(fuel,bytes) or not 0 < cam < .55:
        return
    with closing(_connection(catalog.path)) as db:
        row = db.execute("""
            SELECT v.CamProfileSetting, v.UID FROM Variants v
            JOIN Families f ON f.UID = v.FUID JOIN EngineResults e ON e.UID = v.UID
            WHERE f.BlockConfig=? AND v.AspirationType=? AND v.FuelType=?
              AND v.GameVersion=? AND v.InternalDays<=? AND e.MTTF>0 AND e.PeakPower>0
              AND v.Capacity BETWEEN ? AND ? AND v.CamProfileSetting>?
              AND v.SpringStiffnessSetting<=?
            ORDER BY e.PeakPower DESC,v.UID LIMIT 1
        """, (engine.engine_layout,engine.aspiration,fuel.decode(),engine.game_version,
              variant.get("InternalDays"),variant.get("Capacity")*.85,variant.get("Capacity")*1.15,
              cam,variant.get("SpringStiffnessSetting"))).fetchone()
    if row:
        setting = min(.56, round(cam+.13,5), row[0])
        variant.set("CamProfileSetting",setting)
        edits["CamProfileSetting"] = setting
        plan["cam_reference_uid"] = row[1].decode() if isinstance(row[1],bytes) else row[1]
        plan["original_controls"]["CamProfileSetting"] = cam


def tune_native_reference_envelope(catalog, engine, variant, plan, edits):
    """Stage higher native-observed valve/RPM controls for a separate live probe.

    This copies only control values from the highest-power positive-MTTF engine
    in the same block layout, aspiration, fuel, game build and a bounded capacity
    window. It does not transplant its engine package or predict the selected
    engine's output; Automation must recalculate the candidate.
    """
    if not plan or not plan.get("source_kw") or not plan.get("target_kw"):
        return
    if plan["target_kw"] < 1.4 * plan["source_kw"]:
        return
    capacity = variant.get("Capacity")
    fuel = variant.get("FuelType")
    if not isinstance(capacity, float) or not isinstance(fuel, bytes):
        return

    from .catalog import _read_record

    with closing(_connection(catalog.path)) as db:
        trim = _read_record(db, "Trim", plan["structural_trim"])
        through_day = trim.get("InternalDays")
        if not isinstance(through_day, (int, float)):
            return
        row = db.execute("""
            SELECT f.UID AS family_uid, v.UID AS variant_uid, v.Capacity,
                   v.CamProfileSetting, v.RPMLimit, e.PeakPower, e.MTTF
            FROM Variants v JOIN Families f ON f.UID=v.FUID
            JOIN EngineResults e ON e.UID=v.UID
            WHERE f.BlockConfig=? AND v.AspirationType=? AND v.FuelType=?
              AND v.GameVersion=? AND f.InternalDays<=? AND v.InternalDays<=?
              AND v.Capacity BETWEEN ? AND ? AND e.MTTF>0 AND e.PeakPower>0
            ORDER BY e.PeakPower DESC, v.UID COLLATE BINARY ASC LIMIT 1
        """, (engine.engine_layout, engine.aspiration, fuel.decode(), engine.game_version,
              through_day, through_day, capacity * .85, capacity * 1.15)).fetchone()

    if row is None:
        plan["native_control_reference"] = {"status": "no_matching_native_reference"}
        return

    reference_controls = {
        "CamProfileSetting": row["CamProfileSetting"],
        "RPMLimit": row["RPMLimit"],
    }
    applied = {}
    for name, raw in reference_controls.items():
        current = variant.get(name)
        if (isinstance(raw, (int, float)) and isinstance(current, (int, float))
                and float(raw) > float(current)):
            value = float(raw)
            variant.set(name, value)
            edits[name] = value
            applied[name] = value

    decode = lambda value: value.decode("ascii") if isinstance(value, bytes) else value
    plan["native_control_reference"] = {
        "status": "staged_for_native_recalculation",
        "scope": "same_layout_aspiration_fuel_capacity_window",
        "source_family_uid": engine.family_uid,
        "reference_family_uid": decode(row["family_uid"]),
        "reference_variant_uid": decode(row["variant_uid"]),
        "reference_capacity_l": row["Capacity"],
        "capacity_window_l": [round(capacity * .85, 4), round(capacity * 1.15, 4)],
        "reference_native_peak_power_kw": row["PeakPower"],
        "reference_native_mttf": row["MTTF"],
        "reference_controls": {k: v for k, v in reference_controls.items() if v is not None},
        "applied_controls": applied,
        "selected_engine_realized_power_kw": None,
        "native_recalculation_required": True,
    }


def tune_native_exhaust(catalog, structure, engine, variant, plan, edits):
    """Stage a catalog-observed header and muffler package on the flow-v3 tune."""
    if (not plan or plan["target_kw"] < 1.4 * plan["source_kw"]
            or "Capacity" in edits or "Natural" not in engine.aspiration):
        return

    with closing(_connection(catalog.path)) as db:
        reference = db.execute("""
            SELECT v.UID, v.FUID, v.Capacity, v.Headers, v.HeaderSize, v.Muffler1,
                   v.Muffler2, e.PeakPower, e.MTTF
            FROM Variants source JOIN Families source_family ON source_family.UID=source.FUID
            JOIN Families f ON f.BlockConfig=source_family.BlockConfig
              AND f.BlockType=source_family.BlockType AND f.Head=source_family.Head
              AND f.Valves=source_family.Valves
            JOIN Variants v ON v.FUID=f.UID AND v.GameVersion=source.GameVersion
              AND v.AspirationType=source.AspirationType AND v.FuelType=source.FuelType
              AND v.ExhaustCount=source.ExhaustCount AND v.Cat=source.Cat
              AND v.ExhaustBypassValves=source.ExhaustBypassValves
            JOIN EngineResults e ON e.UID=v.UID
            WHERE source.UID=? AND f.InternalDays<=? AND v.InternalDays<=?
              AND v.Capacity BETWEEN source.Capacity * .85 AND source.Capacity * 1.15
              AND v.Headers='Header_LongTube_Name' AND v.Headers<>source.Headers
              AND v.HeaderSize BETWEEN 0 AND 1 AND v.Muffler1 IS NOT NULL AND v.Muffler2 IS NOT NULL
              AND e.PeakPower>? AND e.MTTF>0
            ORDER BY e.PeakPower DESC, v.UID COLLATE BINARY ASC LIMIT 1
        """, (engine.variant_uid, structure.trim_day, structure.trim_day, plan["source_kw"])).fetchone()
    if reference is None:
        return

    applied = {}
    original = {}
    for field in ("Headers", "HeaderSize", "Muffler1", "Muffler2"):
        value, current = reference[field], variant.get(field)
        if value == current:
            continue
        variant.set(field, value)
        applied[field] = value.decode("ascii") if isinstance(value, bytes) else value
        original[field] = current.decode("ascii") if isinstance(current, bytes) else current
    edits.update(applied)
    plan["native_exhaust_probe"] = {
        "status": "staged_for_native_recalculation",
        "control_revision": "flow-v3",
        "reference_family_uid": reference["FUID"].decode("ascii"),
        "reference_variant_uid": reference["UID"].decode("ascii"),
        "reference_capacity_l": reference["Capacity"],
        "reference_native_peak_power_kw": reference["PeakPower"],
        "reference_native_mttf": reference["MTTF"],
        "original_controls": original,
        "applied_controls": applied,
    }


def _constraints(intent, structure, engine, selection):
    drive = engine.drive_type if selection and selection.report["mounts_transferred"] else structure.drive_type
    checks = {}
    if "drive" in intent:
        checks["drive"] = intent["drive"] in drive
    if "turbo" in intent:
        checks["turbo"] = ("Turbo" if intent["turbo"] else "Natural") in engine.aspiration
    if "layout" in intent:
        checks["layout"] = f"_{intent['layout']}_" in engine.engine_layout
    intent["selected_drivetrain"] = drive
    if checks:
        intent["explicit_powertrain_constraints"] = {k + "_satisfied": v for k, v in checks.items()}
        intent.pop("unmet_powertrain_constraints", None)
        if not all(checks.values()):
            intent["unmet_powertrain_constraints"] = [k for k, v in checks.items() if not v]


def _control_ranges(db, engine, structure, fuel):
    """Context only. Other blocks and fuel systems do not imply transferable parts."""
    if not isinstance(fuel, bytes):
        return None
    row = db.execute("""
        SELECT COUNT(*), MIN(v.IntakeSize), MAX(v.IntakeSize),
               MIN(v.SpringStiffnessSetting), MAX(v.SpringStiffnessSetting),
               MIN(e.MTTF), MAX(e.MTTF)
        FROM Variants v JOIN Families f ON f.UID = v.FUID
        JOIN EngineResults e ON e.UID = v.UID
        WHERE f.BlockConfig = ? AND v.AspirationType = ? AND v.FuelType = ?
          AND v.GameVersion = ? AND v.InternalDays <= ? AND e.MTTF > 0 AND e.PeakPower > 0
    """, (engine.engine_layout, engine.aspiration, fuel.decode(), engine.game_version,
          structure.trim_day)).fetchone()
    return {
        "scope": "same_layout_aspiration_fuel_type_through_trim_date_positive_mttf",
        "observations": row[0], "IntakeSize": list(row[1:3]),
        "SpringStiffnessSetting": list(row[3:5]), "MTTF": list(row[5:7]),
    }


def _power_plan(catalog, request, result):
    from .catalog import _read_record

    structure, engine, _ = result
    target, source = request["power_kw"], engine.source_power
    with closing(_connection(catalog.path)) as db:
        variant = _read_record(db, "Variant", engine.variant_uid)
        family = _read_record(db, "Family", engine.family_uid)
        trim = _read_record(db, "Trim", structure.trim_uid)
        evidence = db.execute("SELECT * FROM EngineResults WHERE UID=?", (engine.variant_uid,)).fetchone()
        evidence = dict(evidence) if evidence else {}
        ranges = (_control_ranges(db, engine, structure, variant.get("FuelType"))
                  if "MTTF" in evidence and source and target > source * 1.1 else None)
    controls = {}
    for field in ("Bore", "Stroke", "Capacity", "FuelType", "FuelSystem", "IntakeSize",
                  "SpringStiffnessSetting", "RPMLimit", "ChargerMaxBoost_1", "ChargerMaxBoost_2"):
        if field.startswith("Charger") and "Natural" in engine.aspiration:
            continue
        value = variant.get(field)
        if isinstance(value, (bytes, float, int)):
            controls[field] = value.decode() if isinstance(value, bytes) else value
    edits = tune_power_v5(family, variant, target, source)
    predicted = source
    if source and "Capacity" in edits:
        predicted *= edits["Capacity"] / controls["Capacity"]
    # These are absolute edits relative to the same catalog package. No curve,
    # boost or redline extrapolation. Hold unrelated generation streams fixed.
    probes = []
    if source and target > source * 1.1 and edits:
        probes.append({"purpose": "stock_control", "edits": {}})
        isolated = {k: v for k, v in edits.items() if k != "SpringStiffnessSetting"}
        if isolated and isolated != edits:
            probes.append({"purpose": "isolate_spring_effect", "edits": isolated})
    return {
        "target_kw": target, "source_kw": source,
        "predicted_kw": predicted, "prediction_method": "displacement_ratio_only",
        "realized_kw": None, "native_status": "pending",
        "body_variant": structure.body_variant_uid, "structural_trim": structure.trim_uid,
        "engine_family": engine.family_uid, "engine_variant": engine.variant_uid,
        "original_controls": controls, "aspiration": engine.aspiration,
        "family_limits_mm": {k: family.get(k) for k in ("Bore", "Stroke")},
        "source_cooling_airflow_fraction": trim.get("CoolingAirflowFraction"),
        "catalog_engine_results": {k: evidence[k] for k in (
            "CoolingRequired", "PeakBoost", "MTTF", "ReliabilityPostEngineering")
            if k in evidence},
        "catalog_control_ranges": ranges,
        "baseline_edits": edits, "offline_probes": probes,
    }


def choose_v5(catalog, intent, root, attempt, default_structure, *, brand_tendencies=None, shape_tie=False):
    """Versioned class matching and comparison of bounded and shape-locked donors."""
    stock = _stock_pool(catalog, intent)
    options = {"brand_tendencies": brand_tendencies}
    if stock:
        result = choose_v2(catalog, intent, root, attempt, default_structure,
                           touring=True, stock_pool=stock, **options)
        structure = result[0]
        intent["selection_policy"] = "catalog_complete_vehicle"
        intent["catalog_category"] = _demographics(catalog.path, catalog.fingerprint).get(structure.trim_uid)
        desc = descriptors(catalog.path, catalog.fingerprint).get(structure.body_variant_uid)
        if desc:
            intent.update(body_class=desc[0], source_mm=desc[1], source_year=structure.year)
    else:
        original = dict(intent)
        result = choose_v4(catalog, intent, root, attempt, default_structure, **options)
        if result is None:
            return None
    _constraints(intent, *result)
    if intent.get("power_kw"):
        if intent.get("reference"):
            locked = choose_v3(catalog, original, root, attempt, default_structure, **options)
            _constraints(original, *locked)
            alternatives = []
            for policy, details, candidate in (("bounded", intent, result), ("locked", original, locked)):
                body, donor, _ = candidate
                relative_error = abs(details["source_power_gap_fraction"])
                shape = details["body_shape_score"]
                alternatives.append({
                    "policy": policy, "body_variant": body.body_variant_uid,
                    "structural_trim": body.trim_uid, "engine_family": donor.family_uid,
                    "engine_variant": donor.variant_uid, "source_kw": donor.source_power,
                    "relative_source_error": relative_error, "shape_score": shape,
                    "route": details["powertrain_route"],
                    "unmet": len(details.get("unmet_powertrain_constraints", [])),
                    "native_completion": "unknown",
                })
            # The paired economy exports differed from source power by 4.7%
            # and 14.6%. Do not trade away closer bodywork for small differences
            # in a catalog estimate. Large deficits retain their full penalty.
            near = shape_tie and all(a["relative_source_error"] <= .06 for a in alternatives)
            winner = min(alternatives, key=lambda a: (
                a["unmet"], (0 if near else a["relative_source_error"]) + a["shape_score"],
                a["route"] != "body_trim", a["relative_source_error"] if near else 0))
            if winner["policy"] == "locked":
                intent.clear()
                intent.update(original, selection_policy="shape-locked")
                result = locked
            intent["shape_power_comparison"] = alternatives
            if near:
                intent["shape_tie_tolerance"] = .06
        intent["power_plan"] = _power_plan(catalog, intent, result)
        intent.update(native_power_status="pending", power_source_is_realized_output=False)
    intent["selection_revision"] = "catalog-class-shape-power-v1"
    return result
