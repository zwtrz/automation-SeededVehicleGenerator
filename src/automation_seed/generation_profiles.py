"""Named generation extensions that callers can persist with their jobs."""

from functools import partial
import json
from pathlib import Path

from .cosmetics import generate_projected_fixtures
from .generator import GenerationContext, GenerationHooks
from .mechanics import vary_mechanics
from .morphs import BoneRange, MorphError, MorphProfile, apply_experimental_morphs
from .repair import repair_local_vehicle_links


BASELINE_PROFILE = "baseline"
MECHANICAL_PROFILE = "mechanics-v1"
PROCEDURAL_PROFILE = "procedural-v1"
PROCEDURAL_V2_PROFILE = "procedural-v2"
PROCEDURAL_V3_PROFILE = "procedural-v3"
PLAYABLE_PROFILE = "playable-v1"
PLAYABLE_V2_PROFILE = "playable-v2"
PLAYABLE_V3_PROFILE = "playable-v3"
PLAYABLE_V4_PROFILE = "playable-v4"
GENERATION_PROFILES = (BASELINE_PROFILE, MECHANICAL_PROFILE, PROCEDURAL_PROFILE,
                       PROCEDURAL_V2_PROFILE, PROCEDURAL_V3_PROFILE, PLAYABLE_PROFILE,
                       PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE)


def _compose(ctx: GenerationContext) -> dict:
    edits = vary_mechanics(ctx.design, ctx.root, ctx.attempt, ctx.edge, catalog=ctx.catalog)
    return {"profile": MECHANICAL_PROFILE, "validation": "offline", "edits": edits}


def _fixtures(ctx: GenerationContext) -> dict:
    if ctx.palette is None:
        return {"status": "no_local_fixture_reference"}
    return generate_projected_fixtures(ctx.design, ctx.palette, root=ctx.root, attempt=ctx.attempt, edge=ctx.edge)


def _repair_links(ctx: GenerationContext) -> dict:
    return repair_local_vehicle_links(ctx.design)


def _playable_morph(ctx: GenerationContext, *, profile: MorphProfile | None) -> dict:
    if profile is None or ctx.structure.body_variant_uid != profile.body_uid:
        return {"applied": False, "reason": "no_verified_body_profile"}
    try:
        return apply_experimental_morphs(ctx.design, profile, root=ctx.root, attempt=ctx.attempt,
                                         edge=ctx.edge, max_bones=1)
    except MorphError as exc:
        return {"applied": False, "reason": str(exc)}


def _playable_fixtures(ctx: GenerationContext) -> dict:
    if ctx.metadata.get("morphs", {}).get("applied"):
        return {"status": "morphed_body_attachment_unverified"}
    if ctx.palette is None:
        return {"status": "no_local_fixture_reference"}
    return generate_projected_fixtures(ctx.design, ctx.palette, root=ctx.root, attempt=ctx.attempt,
                                       edge=ctx.edge, expanded=True)


def _load_morph_profile(morph_path: Path | None) -> MorphProfile | None:
    if morph_path is None or not morph_path.is_file():
        return None
    data = json.loads(morph_path.read_text("utf-8"))
    return MorphProfile(
        data["body_uid"], data["source"],
        tuple((name, tuple(vector)) for name, vector in data["rest_positions"].items()),
        tuple(BoneRange(item["name"], tuple(item["minimum"]), tuple(item["maximum"]),
                        item.get("mirror")) for item in data["ranges"]),
    )


def _load_native_shape_profiles(*, extension=False) -> dict[str, MorphProfile]:
    resource = "native-shape-extension.json" if extension else "native-shape-profiles-v1.json"
    path = Path(__file__).with_name("data") / resource
    data = json.loads(path.read_text("utf-8"))
    profiles = {}
    for uid, item in data["profiles"].items():
        source = (f"{item['source']}; body asset sha256={item['body_asset_sha256']}; "
                  f"mesh asset sha256={item['mesh_asset_sha256']}; build={data['source_build']}")
        profiles[uid] = MorphProfile(
            item["body_uid"], source,
            tuple((name, tuple(vector)) for name, vector in item["rest_positions"].items()),
            tuple(BoneRange(row["name"], tuple(row["minimum"]), tuple(row["maximum"]))
                  for row in item["ranges"]),
        )
    return profiles


def _playable_v2_fixtures(ctx: GenerationContext, *, animated=False) -> dict:
    from .exterior import apply_exterior_v2
    from .interior import generate_interior

    ext = apply_exterior_v2(ctx)
    ctx.metadata["exterior"] = ext
    if isinstance(ext.get("paint"), dict):
        ctx.metadata["paint"] = ext["paint"]

    inte = generate_interior(ctx, animated=animated)
    ctx.metadata["interior"] = inte
    if isinstance(inte.get("driver_camera"), dict):
        ctx.metadata["driver_camera"] = inte["driver_camera"]

    ext_count = int(ext.get("fixture_count", 0) or 0)
    int_count = int(inte.get("fixture_count", 0) or 0)
    return {
        "status": "applied" if ext.get("status") == "applied" else ext.get("status", "unknown"),
        "method": "playable_v3" if animated else "playable_v2",
        "exterior": ext,
        "interior": inte,
        "style": ext.get("style"),
        "body_class": ext.get("body_class"),
        "morphed_body": bool(ext.get("morphed_body", False)),
        "driver_camera": inte.get("driver_camera"),
        "exterior_fixture_count": ext_count,
        "interior_fixture_count": int_count,
        "total_fixture_count": ext_count + int_count,
    }


def hooks_for_profile(profile: str, *, morph_path: Path | None = None) -> GenerationHooks | None:
    """Resolve a stored profile to its deterministic generation hooks."""
    if profile == BASELINE_PROFILE:
        return None
    if profile == MECHANICAL_PROFILE:
        return GenerationHooks(compose_mechanics=_compose)
    if profile == PROCEDURAL_PROFILE:
        from .structure import select_structure

        return GenerationHooks(compose_mechanics=_compose, generate_fixtures=_fixtures, check_and_repair=_repair_links,
                               select_structure=select_structure)
    if profile == PROCEDURAL_V2_PROFILE:
        from .structure import select_structure

        return GenerationHooks(compose_mechanics=_compose, generate_fixtures=_fixtures, check_and_repair=_repair_links,
                               select_structure=partial(select_structure, include_projected=True))
    if profile == PROCEDURAL_V3_PROFILE:
        from .structure import select_structure

        return GenerationHooks(compose_mechanics=_compose, generate_fixtures=_fixtures, check_and_repair=_repair_links,
                               select_structure=partial(select_structure, include_projected=True, prefer_novel=True))
    if profile == PLAYABLE_PROFILE:
        from .structure import select_structure

        morph = _load_morph_profile(morph_path)
        return GenerationHooks(compose_mechanics=_compose, generate_fixtures=_playable_fixtures,
                               check_and_repair=_repair_links, select_structure=select_structure,
                               apply_morphs=partial(_playable_morph, profile=morph))
    if profile in (PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE):
        from .exterior import apply_v2_morphs
        from .structure import select_structure

        morph = _load_morph_profile(morph_path)
        shape_profiles = _load_native_shape_profiles()
        return GenerationHooks(
            compose_mechanics=_compose,
            apply_morphs=partial(apply_v2_morphs, profile=morph, profiles=shape_profiles),
            generate_fixtures=partial(_playable_v2_fixtures, animated=profile in (PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE)),
            check_and_repair=_repair_links,
            select_structure=select_structure,
            replace_legacy_paint=True,
        )
    raise ValueError(f"Unknown generation profile {profile!r}")
