"""Build deterministic native design inputs from installed catalog structures."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

from . import __version__
from .catalog import StockCatalog, build_design
from .dotcar import Table, dump_lua, parse, validate_numbers
from .rng import Stream, root_seed

if TYPE_CHECKING:
    from .catalog import StockDesign
    from .structure import StructuralSelection

SCHEMA_VERSION = 2608310000
DESIGN_NAMESPACE = UUID("540dd6ad-66a3-421a-ab73-179f152a3940")


@dataclass
class GenerationContext:
    """Shared deterministic state passed to optional generation extension hooks."""

    root: bytes
    attempt: int
    edge: bool
    catalog: StockCatalog
    design: Table
    structure: Any
    engine: Any
    palette: Table | None
    metadata: dict[str, Any] = field(default_factory=dict)
    generation_options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GenerationHooks:
    """Deterministic extension points for verified peer generation modules.

    Hooks run in pipeline order after base design assembly and must derive
    independent RNG streams via ``Stream(ctx.root, "<subsystem>", ctx.attempt)``
    so existing streams remain untouched.
    """

    compose_mechanics: Callable[[GenerationContext], dict[str, Any]] | None = None
    apply_morphs: Callable[[GenerationContext], dict[str, Any]] | None = None
    generate_fixtures: Callable[[GenerationContext], dict[str, Any]] | None = None
    check_and_repair: Callable[[GenerationContext], dict[str, Any]] | None = None
    select_structure: Callable[[StockCatalog, "StockDesign", bytes, int, bool], "StructuralSelection"] | None = None
    replace_legacy_paint: bool = False


@dataclass(frozen=True)
class Generated:
    data: bytes
    fingerprint: str
    trim_uid: str
    variant_uid: str
    label: str
    report: dict
    repairs: tuple[dict[str, Any], ...] = ()


def file_fingerprint(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _fingerprint_projection(report: dict) -> dict:
    """Drop additive geometry diagnostics from the historical semantic hash.

    The seat-fit evidence is useful for review but does not change a candidate
    when it is merely reported. Actual placement changes remain represented by
    the fixture placements in this report and by the serialized .car itself.
    """
    fixtures = report.get("fixtures")
    if not isinstance(fixtures, dict):
        return report
    interior = fixtures.get("interior")
    if not isinstance(interior, dict) or "joint_fit_evidence" not in interior:
        return report
    projected = dict(report)
    projected_fixtures = dict(fixtures)
    projected_interior = dict(interior)
    projected_interior.pop("joint_fit_evidence", None)
    projected_fixtures["interior"] = projected_interior
    projected["fixtures"] = projected_fixtures
    return projected


def _numeric_edits(
    table: Table, stream: Stream, fields: dict[str, tuple[int, int]],
    edge: bool, *, base: int = 100,
) -> dict[str, float]:
    changed = {}
    for name, (low, high) in sorted(fields.items()):
        if isinstance(table.get(name), float):
            value = stream.sample(low, high, edge) / base
            table.set(name, value)
            changed[name] = value
    return changed


def _relative_edits(
    table: Table, stream: Stream, fields: tuple[str, ...], low: int, high: int, edge: bool
) -> dict[str, float]:
    changed = {}
    for name in fields:
        original = table.get(name)
        if isinstance(original, float) and original > 0:
            value = round(original * stream.sample(low, high, edge) / 100, 5)
            table.set(name, value)
            changed[name] = value
    return changed


def _paint(trim: Table, root: bytes, attempt: int, edge: bool) -> dict:
    params = trim.get("PaintParameters")
    if not isinstance(params, Table):
        return {}
    slots = params.table("Slots")
    paints = params.table("Paints")
    stream = Stream(root, "paint", attempt)
    new_slots = Table([])
    new_paints = Table([])
    colors = {}
    for index, (slot, paint_id) in enumerate(sorted(slots.entries), 1):
        original = paints.get(paint_id)
        if not isinstance(original, Table):
            continue
        paint = original.clone()
        color = paint.get(2)
        if not isinstance(color, Table) or not isinstance(color.get("CarBaseColor"), Table):
            continue
        hsv = color.table("CarBaseColor").table("Value")
        values = {"H": stream.integer(0, 359), "S": stream.sample(18, 100, edge) / 100,
                  "V": stream.sample(22, 100, edge) / 100}
        for channel, value in values.items():
            hsv.set(channel, value)
        paint.set(1, f"Color {index}")
        new_id = uuid5(DESIGN_NAMESPACE, f"{root.hex()}|paint|{attempt}|{index}").hex.upper()
        new_paints.set(new_id, paint)
        new_slots.set(slot, new_id)
        colors[slot.decode("utf-8")] = values
    if colors and len(new_slots.entries) == len(slots.entries):
        params.set("Slots", new_slots)
        params.set("Paints", new_paints)
        return colors
    return {}


def _str_field(table: Table, key: str, fallback: str) -> str:
    value = table.get(key)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return fallback


def _uid_field(table: Table, key: str, fallback: str, *, nested_key: str = "UID") -> str:
    nested = table.get(key)
    if isinstance(nested, Table):
        return _str_field(nested, nested_key, _str_field(nested, "UID", fallback))
    return _str_field(table, key, fallback)


def generate(
    seed: str, catalog: StockCatalog, *, job_id: UUID, build_id: str,
    palette_path: Path | None = None, edge: bool = True, attempt: int = 0,
    hooks: GenerationHooks | None = None,
    generation_options: dict[str, Any] | None = None,
) -> Generated:
    root = root_seed(seed)
    by_year = defaultdict(list)
    for candidate in sorted(catalog.designs, key=lambda d: (d.model_uid, d.trim_uid, d.family_uid, d.variant_uid)):
        by_year[candidate.year].append(candidate)
    years = sorted(by_year)
    if not years:
        raise ValueError("The installed catalog contains no supported designs")
    era = Stream(root, "era", attempt)
    body_rng = Stream(root, "body", attempt)
    year = years[era.integer(0, len(years) - 1)]
    options = by_year[year]
    structure = options[body_rng.integer(0, len(options) - 1)]
    engines = (structure, *catalog.compatible_engines(structure))
    engine_rng = Stream(root, "engine-architecture", attempt)
    engine = engines[engine_rng.integer(0, len(engines) - 1)]
    selection = (hooks.select_structure(catalog, structure, root, attempt, edge)
                 if hooks is not None and hooks.select_structure is not None else None)
    if selection is not None:
        engine = selection.engine
    intent = None
    input_mode = (generation_options or {}).get("input_mode")
    brand_dna_revision = (generation_options or {}).get("brand_dna_revision")
    brand_identity = None
    if brand_dna_revision in {"brand-dna-v1", "brand-dna-v2", "brand-dna-v3"}:
        from .brand_identity import resolve_identity
        brand_identity = resolve_identity(
            root, (generation_options or {}).get("manufacturer"),
            brand_dna_revision=(brand_dna_revision if brand_dna_revision == "brand-dna-v3" else None),
        )
        if brand_dna_revision == "brand-dna-v2":
            brand_identity = {
                **brand_identity,
                "brand_dna_revision": "brand-dna-v2",
                "implemented_biases": ["preferred_style_family", "palette_family"],
                "pending_visual_biases": ["grille_language", "lighting_language", "physical_badges"],
            }
        elif brand_dna_revision == "brand-dna-v3":
            brand_identity = {
                **brand_identity,
                "brand_dna_revision": "brand-dna-v3",
                "implemented_biases": ["preferred_style_family", "palette_family"],
                "pending_visual_biases": ["grille_language", "lighting_language",
                                           "physical_badges", "physical_lettering",
                                           "rendered_typography", "rendered_wordmark"],
            }
    if brand_identity and (generation_options or {}).get("exterior_cosmetics_revision") in ("body-relative-v2", "body-relative-v3", "body-relative-v4", "body-relative-v5"):
        for trait in ("grille_language", "lighting_language"):
            if trait in brand_identity.get("pending_visual_biases", []):
                brand_identity["implemented_biases"].append(trait)
                brand_identity["pending_visual_biases"].remove(trait)
    brand_tendencies = (
        brand_identity.get("engineering_tendencies")
        if brand_dna_revision == "brand-dna-v3"
        and input_mode in {"inspired", "inspired-v2", "inspired-v3", "inspired-v4", "inspired-v5"}
        and isinstance(brand_identity, dict) else None
    )
    ev = None
    if (generation_options or {}).get("composition_revision") == "roles-v1":
        from .composition import compose
        intent, chosen, ev = compose(seed, generation_options, catalog, root, attempt, structure, brand_tendencies)
        if chosen:
            structure, engine, selection = chosen
            year = structure.year
        if intent and intent.get("style") and generation_options.get("style_family", "auto") == "auto":
            generation_options = dict(generation_options, style_family=intent["style"])
    elif input_mode == "inspired":
        from .inspired import interpret, choose
        intent = interpret(seed)
        match = choose(catalog, intent, root, attempt, brand_tendencies=brand_tendencies)
        if match:
            structure = engine = match
            year = match.year
            selection = None
    elif input_mode == "inspired-v2":
        from .inspired import choose_v2, interpret_v2
        intent = interpret_v2(seed)
        chosen = choose_v2(catalog, intent, root, attempt, structure,
                           touring=generation_options.get("assembly") == "touring-2",
                           brand_tendencies=brand_tendencies)
        if chosen:
            structure, engine, selection = chosen
            year = structure.year
        if intent.get("style") and generation_options.get("style_family", "auto") == "auto":
            generation_options = dict(generation_options, style_family=intent["style"])
    elif input_mode == "inspired-v3":
        from .inspired import choose_v3, interpret_v2
        intent = interpret_v2(seed)
        intent["selection_revision"] = "shape-locked-compatible-power-v1"
        chosen = choose_v3(catalog, intent, root, attempt, structure,
                           brand_tendencies=brand_tendencies)
        if chosen:
            structure, engine, selection = chosen
            year = structure.year
        if intent.get("style") and generation_options.get("style_family", "auto") == "auto":
            generation_options = dict(generation_options, style_family=intent["style"])
    elif input_mode in ("inspired-v4", "inspired-v5"):
        if input_mode == "inspired-v5":
            from .inspired import choose_v5 as select, interpret_v3 as parse_intent
        else:
            from .inspired import choose_v4 as select, interpret_v2 as parse_intent
        intent = parse_intent(seed)
        ranking = {"shape_tie": True} if (input_mode == "inspired-v5" and
                   generation_options.get("power_tuning_revision") in ("flow-v3", "flow-v4", "flow-v5")) else {}
        chosen = select(catalog, intent, root, attempt, structure,
                        brand_tendencies=brand_tendencies, **ranking)
        if chosen:
            structure, engine, selection = chosen
            year = structure.year
        if intent.get("style") and generation_options.get("style_family", "auto") == "auto":
            generation_options = dict(generation_options, style_family=intent["style"])
    if brand_identity is not None and isinstance(intent, dict):
        if intent.get("brand_engineering_preference"):
            contract = dict(brand_identity.get("preference_contract") or {})
            contract.update({
                "scope": "soft_powertrain_candidate_ranking",
                "applied_to_powertrain_selection": True,
                "applied_to_engine_tuning": False,
                "explicit_requests_take_precedence": True,
                "native_compatibility_takes_precedence": True,
            })
            brand_identity["preference_contract"] = contract
    label = f"Myst{job_id.hex[:12]}"
    names = {"Family": f"{label} Engine", "Variant": "Tune", "Model": label, "Trim": "Car"}
    ids = {kind: uuid5(job_id, kind).hex.upper() for kind in names}
    palette_data = palette_path.read_bytes() if palette_path else None
    palette = parse(palette_data) if palette_data is not None else None
    design = build_design(
        catalog, structure, ids=ids, names=names, version=SCHEMA_VERSION,
        cosmetic_reference=palette,
        **({"powertrain_donor": engine} if selection is not None and engine != structure
           else {"engine": engine if engine != structure else None}),
    )
    variant = design.table("Variant")
    trim = design.table("Trim")
    def stream(name: str) -> Stream:
        return Stream(root, name, attempt)

    target = (intent or {}).get("power_kw") if not ev and (generation_options or {}).get("assembly") == "touring-2" else None
    if target and engine.source_power:
        from copy import deepcopy
        donor_variant = deepcopy(variant)
    changes = {
        "engine_tuning": _relative_edits(variant, stream("engine-tuning"),
            ("Compression", "CamProfileSetting", "RPMLimit"), 90, 107, edge),
        "transmission": _numeric_edits(trim, stream("transmission"),
            {"RatioSpacing": (18, 84), "TargetFirstGearFraction": (24, 76),
             "TargetTopSpeedFraction": (25, 75)}, edge),
        "suspension": _relative_edits(trim, stream("suspension"),
            ("FrontSpringStiffness", "RearSpringStiffness", "FrontDamperStiffness",
             "RearDamperStiffness", "FrontSwayBarStiffness", "RearSwayBarStiffness",
             "RideHeight"), 68, 135, edge),
        "brakes": _numeric_edits(trim, stream("brakes"),
            {"FrontPadType": (5, 95)}, edge),
        "aerodynamics": _numeric_edits(trim, stream("aerodynamics"),
            {"BrakeCoolingFraction": (0, 90), "CoolingAirflowFraction": (12, 95),
             "InclinationFront": (10, 90), "InclinationRear": (10, 90)}, edge),
        "quality": _numeric_edits(trim, stream("materials"),
            {name: (-400, 600) for name in
             ("QualityBody", "QualityInterior", "QualityTyre", "QualitySuspension")}, edge),
    }
    replace_paint = bool(hooks is not None and hooks.replace_legacy_paint)
    colors = {} if replace_paint else _paint(trim, root, attempt, edge)
    hook_reports: dict[str, Any] = {}
    if brand_identity is not None:
        hook_reports["brand_identity"] = brand_identity
    if intent is not None:
        hook_reports["inspired"] = intent
    if selection is not None:
        hook_reports["structural_selection"] = selection.report
        hook_reports["independent_components"] = sorted(selection.report.get("generated_structural_fields", ()))
    repairs: list[dict[str, Any]] = []
    opts_copy = dict(generation_options) if generation_options else {}
    if hooks is not None:
        ctx = GenerationContext(
            root=root, attempt=attempt, edge=edge, catalog=catalog,
            design=design, structure=structure, engine=engine, palette=palette,
            metadata={"automation_build": build_id,
                      **({"generation_options": dict(opts_copy)} if opts_copy else {}),
                      **({"brand_identity": brand_identity} if brand_identity is not None else {}),
                      **({"inspired_intent": intent} if intent is not None else {})},
            generation_options=dict(opts_copy),
        )
        for report_key, meta_key, fn in (
            ("mechanical_composition", "mechanics", hooks.compose_mechanics),
            ("morphs", "morphs", hooks.apply_morphs),
            ("fixtures", "fixtures", hooks.generate_fixtures),
        ):
            if fn is not None:
                result_map = fn(ctx)
                if meta_key == "mechanics" and target and engine.source_power:
                    if input_mode == "inspired-v5":
                        from .inspired import tune_power_v5 as tune_power
                    else:
                        from .mechanics import tune_power
                    for group in ("engine_geometry", "engine_internals", "fuel_tuning", "valvetrain", "exhaust"):
                        result_map.get("edits", {}).pop(group, None)
                    variant.entries[:] = donor_variant.entries
                    changes["engine_tuning"] = tune_power(design.table("Family"), variant, target, engine.source_power)
                    flow = opts_copy.get("power_tuning_revision")
                    if input_mode == "inspired-v5" and flow in ("flow-v1", "flow-v2", "flow-v3", "flow-v4", "flow-v5"):
                        from .inspired import tune_intake_flow
                        plan = intent.get("power_plan")
                        edits = changes["engine_tuning"]
                        tune_intake_flow(variant, plan, edits)
                        if flow in ("flow-v2", "flow-v3", "flow-v4", "flow-v5"):
                            from .inspired import tune_cam_flow
                            tune_cam_flow(catalog, engine, variant, plan, edits)
                        if flow == "flow-v4":
                            from .inspired import tune_native_reference_envelope
                            tune_native_reference_envelope(catalog, engine, variant, plan, edits)
                        elif flow == "flow-v5":
                            from .inspired import tune_native_exhaust
                            tune_native_exhaust(catalog, structure, engine, variant, plan, edits)
                    intent["tuning"] = changes["engine_tuning"]
                    intent["native_power_status"] = "pending"
                if result_map:
                    ctx.metadata[meta_key] = result_map
                    hook_reports[report_key] = result_map
        if hooks.check_and_repair is not None:
            compat = hooks.check_and_repair(ctx)
            if compat:
                ctx.metadata["compatibility"] = compat
                hook_reports["compatibility"] = compat
                raw_repairs = compat.get("repairs")
                if isinstance(raw_repairs, (list, tuple)):
                    repairs.extend(item for item in raw_repairs if isinstance(item, dict))
                    hook_reports["repairs"] = list(repairs)
        if replace_paint:
            v2_paint = ctx.metadata.get("paint")
            if isinstance(v2_paint, dict) and v2_paint:
                colors = v2_paint
            elif isinstance(hook_reports.get("fixtures"), dict):
                ext_paint = (
                    hook_reports["fixtures"].get("exterior", {}).get("paint")
                    or hook_reports["fixtures"].get("paint")
                )
                if isinstance(ext_paint, dict):
                    colors = ext_paint
        model = design.table("Model")
        family = design.table("Family")
        variant = design.table("Variant")
        trim = design.table("Trim")
    else:
        ctx = None
        model = design.table("Model")
        family = design.table("Family")
    if ev:
        desc = trim.get("Description") or b""
        if b"!ev!" not in desc.split():
            trim.set("Description", (desc + b" !ev!").strip())
        hook_reports["ev"] = ev
    validate_numbers(design)
    encoded = dump_lua(design)
    reparsed = parse(encoded)
    for owner, field_name, target in (("Variant", "FUID", "Family"),
                                      ("Trim", "VUID", "Variant"), ("Trim", "MUID", "Model")):
        if reparsed.table(owner).get(field_name) != ids[target].encode():
            raise ValueError(f"Invalid generated vehicle reference {owner}.{field_name}")
    mech_meta = ctx.metadata.get("mechanics", {}) if ctx is not None else {}
    engine_variant_uid = (
        str(mech_meta["engine_variant"])
        if isinstance(mech_meta, dict) and mech_meta.get("engine_variant")
        else engine.variant_uid
    )
    engine_swapped = bool(
        mech_meta.get("engine_swapped")
        if isinstance(mech_meta, dict) and "engine_swapped" in mech_meta
        else engine_variant_uid != structure.variant_uid
    )
    report = {
        "generation_version": __version__, "automation_build": build_id, "seed_sha256": root.hex(),
        "catalog_fingerprint": catalog.fingerprint,
        "palette_sha256": hashlib.sha256(palette_data).hexdigest() if palette_data is not None else None,
        "attempt": attempt, "edge_biased": edge, "era": year,
        "sources": {"structural_trim": structure.trim_uid, "engine_variant": engine_variant_uid,
                    "engine_swapped": engine_swapped},
        "components": {
            "body_family": _uid_field(model, "BodyFamily", structure.body_family_uid, nested_key="FamilyUID"),
            "body_variant": _uid_field(trim, "BodyVariant", structure.body_variant_uid),
            "chassis": _str_field(model, "Chassis", structure.chassis),
            "engine_layout": _str_field(family, "BlockConfig", engine.engine_layout),
            "aspiration": _str_field(variant, "AspirationType", engine.aspiration),
            "drivetrain": _str_field(trim, "DriveType", structure.drive_type),
            "transmission": _str_field(trim, "GearboxType", structure.gearbox_type),
            "front_suspension": _str_field(model, "FrontSuspension", structure.front_suspension),
            "rear_suspension": _str_field(model, "RearSuspension", structure.rear_suspension),
        },
        "independent_edits": changes, "paint": colors,
        "fixture_count": len(trim.table("Fixtures").entries),
        "engine_displacement_l": variant.get("Capacity"),
        **({"generation_options": opts_copy} if opts_copy else {}),
        **hook_reports,
    }
    fingerprint = hashlib.sha256(json.dumps(_fingerprint_projection(report), sort_keys=True, separators=(",", ":"),
                                            allow_nan=False).encode()).hexdigest()
    return Generated(encoded, fingerprint, ids["Trim"], ids["Variant"], label, report, tuple(repairs))
