"""Deterministic procedural automotive styling languages for Playable V2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .rng import Stream

STYLE_FAMILIES: tuple[str, ...] = (
    "economy",
    "factory",
    "luxury",
    "sport",
    "street_tuner",
    "rally",
    "offroad",
    "commercial",
    "classic",
    "experimental",
    "sleeper",
    "minimalist",
)

ALL_STYLE_OPTIONS: tuple[str, ...] = ("auto", *STYLE_FAMILIES, "cursed")
ACCESSORY_DENSITIES: tuple[str, ...] = ("clean", "normal", "loaded")

INTERIOR_TONES: tuple[str, ...] = (
    "charcoal",
    "tan_leather",
    "cream_luxury",
    "sport_dark_red",
    "utility_grey",
    "retro_brown",
    "two_tone_sport",
    "minimal_slate",
    "cursed",
)


@dataclass(frozen=True)
class StyleRules:
    """Weighted visual design grammar for a styling family (never a rigid template)."""

    name: str
    cursed: bool
    preferred_tags: tuple[str, ...]
    avoid_tags: tuple[str, ...]
    trim_finish_weights: tuple[tuple[str, int], ...]
    paint_strategy_weights: tuple[tuple[str, int], ...]
    paint_finish_weights: tuple[tuple[str, int], ...]
    interior_tone_weights: tuple[tuple[str, int], ...]
    accessory_probs: dict[str, float]
    max_optional_accessories: tuple[int, int]  # (min, max) at normal density
    asymmetric_accessory_chance: float
    dual_exhaust_chance: float
    front_bumper_chance: float
    rear_bumper_chance: float
    grille_scale_range: tuple[float, float]
    headlight_scale_range: tuple[float, float]
    taillight_scale_range: tuple[float, float]
    wheel_style_tags: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedStyle:
    """Concrete deterministic styling decisions resolved for one vehicle."""

    family: str
    cursed: bool
    era_hint: str
    year: int
    body_class: str
    accessory_density: str
    trim_finish: str
    paint_strategy: str
    paint_finish: str
    interior_tone: str
    rules: StyleRules

    def to_metadata(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "cursed": self.cursed,
            "era_hint": self.era_hint,
            "year": self.year,
            "body_class": self.body_class,
            "accessory_density": self.accessory_density,
            "trim_finish": self.trim_finish,
            "paint_strategy": self.paint_strategy,
            "paint_finish": self.paint_finish,
            "interior_tone": self.interior_tone,
        }


def _weighted_choice(stream: Stream, weighted: tuple[tuple[str, int], ...]) -> str:
    total = sum(w for _, w in weighted if w > 0)
    if total <= 0:
        return weighted[0][0]
    pick = stream.integer(0, total - 1)
    acc = 0
    for item, weight in weighted:
        if weight <= 0:
            continue
        acc += weight
        if pick < acc:
            return item
    return weighted[-1][0]


def era_hint_for_year(year: int) -> str:
    if year < 1965:
        return "vintage"
    if year <= 1982:
        return "classic"
    if year <= 1999:
        return "retro"
    if year <= 2014:
        return "modern"
    return "contemporary"


def _rules_table() -> dict[str, StyleRules]:
    return {
        "economy": StyleRules(
            name="economy",
            cursed=False,
            preferred_tags=("economy", "subtle", "compact", "factory"),
            avoid_tags=("aggressive", "large"),
            trim_finish_weights=(("black_plastic", 60), ("body_color", 22), ("satin_silver", 12), ("chrome", 6)),
            paint_strategy_weights=(
                ("muted_economy", 42),
                ("body_black_trim", 34),
                ("factory_monochrome", 16),
                ("two_tone", 8),
            ),
            paint_finish_weights=(("solid", 55), ("metallic", 30), ("gloss", 15)),
            interior_tone_weights=(("charcoal", 50), ("utility_grey", 35), ("minimal_slate", 15)),
            accessory_probs={
                "fog_light": 0.25,
                "front_lip": 0.08,
                "rear_diffuser": 0.05,
                "spoiler": 0.12,
                "wing": 0.0,
                "hood_scoop": 0.0,
                "hood_vent": 0.05,
                "side_vent": 0.08,
                "roof_rail": 0.18,
                "sunroof": 0.14,
                "mud_flap": 0.24,
                "fender_flare": 0.06,
                "aerial": 0.55,
                "tow_hook": 0.05,
                "wiper": 0.45,
                "utility_misc": 0.0,
                "trim_accent": 0.22,
            },
            max_optional_accessories=(0, 3),
            asymmetric_accessory_chance=0.35,
            dual_exhaust_chance=0.05,
            front_bumper_chance=0.75,
            rear_bumper_chance=0.75,
            grille_scale_range=(0.82, 1.02),
            headlight_scale_range=(0.86, 1.04),
            taillight_scale_range=(0.86, 1.04),
            wheel_style_tags=("economy", "factory"),
        ),
        "factory": StyleRules(
            name="factory",
            cursed=False,
            preferred_tags=("factory", "subtle"),
            avoid_tags=("aggressive",),
            trim_finish_weights=(("black_plastic", 34), ("chrome", 26), ("body_color", 26), ("satin_silver", 14)),
            paint_strategy_weights=(
                ("factory_monochrome", 34),
                ("metallic_monochrome", 28),
                ("body_black_trim", 20),
                ("body_chrome_trim", 12),
                ("two_tone", 6),
            ),
            paint_finish_weights=(("metallic", 46), ("gloss", 34), ("solid", 14), ("pearl", 6)),
            interior_tone_weights=(("charcoal", 44), ("tan_leather", 22), ("utility_grey", 18), ("minimal_slate", 16)),
            accessory_probs={
                "fog_light": 0.48,
                "front_lip": 0.16,
                "rear_diffuser": 0.10,
                "spoiler": 0.18,
                "wing": 0.02,
                "hood_scoop": 0.04,
                "hood_vent": 0.06,
                "side_vent": 0.14,
                "roof_rail": 0.20,
                "sunroof": 0.28,
                "mud_flap": 0.15,
                "fender_flare": 0.08,
                "aerial": 0.42,
                "tow_hook": 0.06,
                "wiper": 0.40,
                "utility_misc": 0.0,
                "trim_accent": 0.30,
            },
            max_optional_accessories=(1, 4),
            asymmetric_accessory_chance=0.25,
            dual_exhaust_chance=0.28,
            front_bumper_chance=0.78,
            rear_bumper_chance=0.78,
            grille_scale_range=(0.90, 1.10),
            headlight_scale_range=(0.92, 1.08),
            taillight_scale_range=(0.92, 1.08),
            wheel_style_tags=("factory", "luxury"),
        ),
        "luxury": StyleRules(
            name="luxury",
            cursed=False,
            preferred_tags=("luxury", "wide", "subtle"),
            avoid_tags=("aggressive", "offroad", "economy"),
            trim_finish_weights=(("chrome", 48), ("satin_silver", 26), ("gloss_black", 18), ("body_color", 8)),
            paint_strategy_weights=(
                ("metallic_monochrome", 36),
                ("body_chrome_trim", 34),
                ("two_tone", 18),
                ("factory_monochrome", 12),
            ),
            paint_finish_weights=(("metallic", 48), ("pearl", 32), ("gloss", 20)),
            interior_tone_weights=(("cream_luxury", 42), ("tan_leather", 36), ("charcoal", 22)),
            accessory_probs={
                "fog_light": 0.55,
                "front_lip": 0.14,
                "rear_diffuser": 0.14,
                "spoiler": 0.10,
                "wing": 0.0,
                "hood_scoop": 0.0,
                "hood_vent": 0.06,
                "side_vent": 0.28,
                "roof_rail": 0.12,
                "sunroof": 0.52,
                "mud_flap": 0.0,
                "fender_flare": 0.0,
                "aerial": 0.20,
                "tow_hook": 0.0,
                "wiper": 0.35,
                "utility_misc": 0.0,
                "trim_accent": 0.45,
            },
            max_optional_accessories=(1, 4),
            asymmetric_accessory_chance=0.10,
            dual_exhaust_chance=0.72,
            front_bumper_chance=0.80,
            rear_bumper_chance=0.80,
            grille_scale_range=(1.00, 1.22),
            headlight_scale_range=(0.94, 1.12),
            taillight_scale_range=(0.96, 1.14),
            wheel_style_tags=("luxury", "factory"),
        ),
        "sport": StyleRules(
            name="sport",
            cursed=False,
            preferred_tags=("sport", "wide", "modern", "aggressive"),
            avoid_tags=("economy", "offroad", "utility"),
            trim_finish_weights=(("gloss_black", 42), ("carbon", 28), ("body_color", 20), ("satin_silver", 10)),
            paint_strategy_weights=(
                ("sport_contrast", 38),
                ("vibrant_custom", 26),
                ("body_black_trim", 22),
                ("metallic_monochrome", 14),
            ),
            paint_finish_weights=(("metallic", 40), ("gloss", 34), ("pearl", 18), ("satin", 8)),
            interior_tone_weights=(("sport_dark_red", 42), ("two_tone_sport", 32), ("charcoal", 26)),
            accessory_probs={
                "fog_light": 0.42,
                "front_lip": 0.68,
                "rear_diffuser": 0.65,
                "spoiler": 0.48,
                "wing": 0.34,
                "hood_scoop": 0.26,
                "hood_vent": 0.38,
                "side_vent": 0.55,
                "roof_rail": 0.0,
                "sunroof": 0.22,
                "mud_flap": 0.0,
                "fender_flare": 0.14,
                "aerial": 0.12,
                "tow_hook": 0.16,
                "wiper": 0.28,
                "utility_misc": 0.0,
                "trim_accent": 0.26,
            },
            max_optional_accessories=(2, 6),
            asymmetric_accessory_chance=0.22,
            dual_exhaust_chance=0.82,
            front_bumper_chance=0.55,
            rear_bumper_chance=0.45,
            grille_scale_range=(0.95, 1.18),
            headlight_scale_range=(0.92, 1.10),
            taillight_scale_range=(0.94, 1.14),
            wheel_style_tags=("sport", "street_tuner"),
        ),
        "street_tuner": StyleRules(
            name="street_tuner",
            cursed=False,
            preferred_tags=("tuner", "sport", "aggressive", "retro", "modern"),
            avoid_tags=("economy", "classic"),
            trim_finish_weights=(("carbon", 42), ("gloss_black", 36), ("black_plastic", 14), ("body_color", 8)),
            paint_strategy_weights=(
                ("sport_contrast", 32),
                ("vibrant_custom", 32),
                ("two_tone", 22),
                ("unusual_coherent", 14),
            ),
            paint_finish_weights=(("pearl", 34), ("metallic", 30), ("satin", 20), ("gloss", 16)),
            interior_tone_weights=(("two_tone_sport", 44), ("sport_dark_red", 36), ("charcoal", 20)),
            accessory_probs={
                "fog_light": 0.50,
                "front_lip": 0.80,
                "rear_diffuser": 0.78,
                "spoiler": 0.35,
                "wing": 0.58,
                "hood_scoop": 0.46,
                "hood_vent": 0.52,
                "side_vent": 0.62,
                "roof_rail": 0.04,
                "sunroof": 0.26,
                "mud_flap": 0.18,
                "fender_flare": 0.44,
                "aerial": 0.15,
                "tow_hook": 0.42,
                "wiper": 0.25,
                "utility_misc": 0.08,
                "trim_accent": 0.32,
            },
            max_optional_accessories=(3, 7),
            asymmetric_accessory_chance=0.48,
            dual_exhaust_chance=0.76,
            front_bumper_chance=0.42,
            rear_bumper_chance=0.35,
            grille_scale_range=(1.00, 1.24),
            headlight_scale_range=(0.92, 1.12),
            taillight_scale_range=(0.94, 1.16),
            wheel_style_tags=("street_tuner", "sport"),
        ),
        "rally": StyleRules(
            name="rally",
            cursed=False,
            preferred_tags=("rally", "sport", "retro", "compact"),
            avoid_tags=("luxury",),
            trim_finish_weights=(("black_plastic", 44), ("gloss_black", 28), ("body_color", 18), ("carbon", 10)),
            paint_strategy_weights=(
                ("sport_contrast", 36),
                ("two_tone", 28),
                ("vibrant_custom", 22),
                ("retro_combo", 14),
            ),
            paint_finish_weights=(("solid", 42), ("gloss", 34), ("metallic", 24)),
            interior_tone_weights=(("sport_dark_red", 38), ("charcoal", 38), ("two_tone_sport", 24)),
            accessory_probs={
                "fog_light": 0.86,
                "front_lip": 0.42,
                "rear_diffuser": 0.28,
                "spoiler": 0.46,
                "wing": 0.44,
                "hood_scoop": 0.68,
                "hood_vent": 0.54,
                "side_vent": 0.34,
                "roof_rail": 0.10,
                "sunroof": 0.08,
                "mud_flap": 0.85,
                "fender_flare": 0.66,
                "aerial": 0.62,
                "tow_hook": 0.55,
                "wiper": 0.42,
                "utility_misc": 0.22,
                "trim_accent": 0.18,
            },
            max_optional_accessories=(3, 7),
            asymmetric_accessory_chance=0.45,
            dual_exhaust_chance=0.42,
            front_bumper_chance=0.62,
            rear_bumper_chance=0.58,
            grille_scale_range=(0.92, 1.14),
            headlight_scale_range=(0.96, 1.14),
            taillight_scale_range=(0.92, 1.08),
            wheel_style_tags=("rally", "offroad", "sport"),
        ),
        "offroad": StyleRules(
            name="offroad",
            cursed=False,
            preferred_tags=("offroad", "utility", "large"),
            avoid_tags=("luxury", "tuner"),
            trim_finish_weights=(("black_plastic", 68), ("satin_silver", 18), ("chrome", 8), ("body_color", 6)),
            paint_strategy_weights=(
                ("utility", 40),
                ("body_black_trim", 34),
                ("two_tone", 16),
                ("muted_economy", 10),
            ),
            paint_finish_weights=(("satin", 34), ("solid", 34), ("matte", 18), ("metallic", 14)),
            interior_tone_weights=(("utility_grey", 44), ("charcoal", 34), ("retro_brown", 22)),
            accessory_probs={
                "fog_light": 0.78,
                "front_lip": 0.08,
                "rear_diffuser": 0.0,
                "spoiler": 0.04,
                "wing": 0.0,
                "hood_scoop": 0.34,
                "hood_vent": 0.24,
                "side_vent": 0.22,
                "roof_rail": 0.76,
                "sunroof": 0.14,
                "mud_flap": 0.82,
                "fender_flare": 0.84,
                "aerial": 0.64,
                "tow_hook": 0.68,
                "wiper": 0.50,
                "utility_misc": 0.52,
                "trim_accent": 0.18,
            },
            max_optional_accessories=(3, 7),
            asymmetric_accessory_chance=0.55,
            dual_exhaust_chance=0.24,
            front_bumper_chance=0.92,
            rear_bumper_chance=0.90,
            grille_scale_range=(0.96, 1.18),
            headlight_scale_range=(0.90, 1.10),
            taillight_scale_range=(0.88, 1.06),
            wheel_style_tags=("offroad", "rally", "commercial"),
        ),
        "commercial": StyleRules(
            name="commercial",
            cursed=False,
            preferred_tags=("utility", "economy", "subtle", "factory"),
            avoid_tags=("sport", "tuner", "aggressive"),
            trim_finish_weights=(("black_plastic", 72), ("satin_silver", 16), ("chrome", 8), ("body_color", 4)),
            paint_strategy_weights=(
                ("utility", 48),
                ("body_black_trim", 30),
                ("muted_economy", 16),
                ("two_tone", 6),
            ),
            paint_finish_weights=(("solid", 68), ("gloss", 22), ("satin", 10)),
            interior_tone_weights=(("utility_grey", 64), ("charcoal", 36)),
            accessory_probs={
                "fog_light": 0.38,
                "front_lip": 0.0,
                "rear_diffuser": 0.0,
                "spoiler": 0.0,
                "wing": 0.0,
                "hood_scoop": 0.0,
                "hood_vent": 0.10,
                "side_vent": 0.14,
                "roof_rail": 0.60,
                "sunroof": 0.04,
                "mud_flap": 0.72,
                "fender_flare": 0.20,
                "aerial": 0.58,
                "tow_hook": 0.45,
                "wiper": 0.56,
                "utility_misc": 0.35,
                "trim_accent": 0.16,
            },
            max_optional_accessories=(1, 4),
            asymmetric_accessory_chance=0.40,
            dual_exhaust_chance=0.08,
            front_bumper_chance=0.90,
            rear_bumper_chance=0.88,
            grille_scale_range=(0.92, 1.12),
            headlight_scale_range=(0.88, 1.06),
            taillight_scale_range=(0.88, 1.06),
            wheel_style_tags=("commercial", "economy"),
        ),
        "classic": StyleRules(
            name="classic",
            cursed=False,
            preferred_tags=("classic", "vintage", "round", "subtle"),
            avoid_tags=("modern", "contemporary", "tuner"),
            trim_finish_weights=(("chrome", 74), ("satin_silver", 16), ("body_color", 10)),
            paint_strategy_weights=(
                ("body_chrome_trim", 42),
                ("retro_combo", 32),
                ("two_tone", 18),
                ("factory_monochrome", 8),
            ),
            paint_finish_weights=(("gloss", 54), ("solid", 28), ("metallic", 18)),
            interior_tone_weights=(("retro_brown", 40), ("tan_leather", 36), ("cream_luxury", 24)),
            accessory_probs={
                "fog_light": 0.46,
                "front_lip": 0.06,
                "rear_diffuser": 0.0,
                "spoiler": 0.08,
                "wing": 0.0,
                "hood_scoop": 0.14,
                "hood_vent": 0.12,
                "side_vent": 0.24,
                "roof_rail": 0.14,
                "sunroof": 0.12,
                "mud_flap": 0.16,
                "fender_flare": 0.06,
                "aerial": 0.62,
                "tow_hook": 0.06,
                "wiper": 0.52,
                "utility_misc": 0.10,
                "trim_accent": 0.48,
            },
            max_optional_accessories=(1, 4),
            asymmetric_accessory_chance=0.35,
            dual_exhaust_chance=0.36,
            front_bumper_chance=0.94,
            rear_bumper_chance=0.94,
            grille_scale_range=(0.88, 1.14),
            headlight_scale_range=(0.88, 1.08),
            taillight_scale_range=(0.86, 1.06),
            wheel_style_tags=("classic", "factory"),
        ),
        "experimental": StyleRules(
            name="experimental",
            cursed=False,
            preferred_tags=("modern", "contemporary", "wide", "aggressive"),
            avoid_tags=("economy",),
            trim_finish_weights=(("gloss_black", 32), ("satin_silver", 26), ("carbon", 24), ("body_color", 18)),
            paint_strategy_weights=(
                ("unusual_coherent", 42),
                ("two_tone", 26),
                ("vibrant_custom", 20),
                ("sport_contrast", 12),
            ),
            paint_finish_weights=(("pearl", 38), ("satin", 28), ("metallic", 22), ("matte", 12)),
            interior_tone_weights=(("minimal_slate", 40), ("two_tone_sport", 36), ("cream_luxury", 24)),
            accessory_probs={
                "fog_light": 0.36,
                "front_lip": 0.48,
                "rear_diffuser": 0.52,
                "spoiler": 0.32,
                "wing": 0.28,
                "hood_scoop": 0.28,
                "hood_vent": 0.44,
                "side_vent": 0.52,
                "roof_rail": 0.14,
                "sunroof": 0.46,
                "mud_flap": 0.06,
                "fender_flare": 0.24,
                "aerial": 0.14,
                "tow_hook": 0.12,
                "wiper": 0.18,
                "utility_misc": 0.10,
                "trim_accent": 0.44,
            },
            max_optional_accessories=(2, 6),
            asymmetric_accessory_chance=0.45,
            dual_exhaust_chance=0.60,
            front_bumper_chance=0.48,
            rear_bumper_chance=0.46,
            grille_scale_range=(0.76, 1.24),
            headlight_scale_range=(0.84, 1.16),
            taillight_scale_range=(0.88, 1.20),
            wheel_style_tags=("sport", "luxury", "street_tuner"),
        ),
        "sleeper": StyleRules(
            name="sleeper",
            cursed=False,
            preferred_tags=("factory", "subtle", "economy", "retro"),
            avoid_tags=("aggressive", "tuner"),
            trim_finish_weights=(("black_plastic", 42), ("body_color", 30), ("chrome", 18), ("satin_silver", 10)),
            paint_strategy_weights=(
                ("muted_economy", 38),
                ("factory_monochrome", 34),
                ("metallic_monochrome", 18),
                ("body_black_trim", 10),
            ),
            paint_finish_weights=(("metallic", 42), ("solid", 36), ("gloss", 22)),
            interior_tone_weights=(("charcoal", 56), ("utility_grey", 24), ("tan_leather", 20)),
            accessory_probs={
                "fog_light": 0.26,
                "front_lip": 0.12,
                "rear_diffuser": 0.08,
                "spoiler": 0.14,
                "wing": 0.0,
                "hood_scoop": 0.0,
                "hood_vent": 0.06,
                "side_vent": 0.06,
                "roof_rail": 0.12,
                "sunroof": 0.16,
                "mud_flap": 0.12,
                "fender_flare": 0.0,
                "aerial": 0.44,
                "tow_hook": 0.0,
                "wiper": 0.36,
                "utility_misc": 0.0,
                "trim_accent": 0.16,
            },
            max_optional_accessories=(0, 2),
            asymmetric_accessory_chance=0.15,
            dual_exhaust_chance=0.48,
            front_bumper_chance=0.80,
            rear_bumper_chance=0.80,
            grille_scale_range=(0.86, 1.04),
            headlight_scale_range=(0.90, 1.04),
            taillight_scale_range=(0.90, 1.04),
            wheel_style_tags=("factory", "economy"),
        ),
        "minimalist": StyleRules(
            name="minimalist",
            cursed=False,
            preferred_tags=("minimal", "subtle", "modern", "compact"),
            avoid_tags=("aggressive", "large", "offroad"),
            trim_finish_weights=(("body_color", 44), ("gloss_black", 32), ("satin_silver", 24)),
            paint_strategy_weights=(
                ("factory_monochrome", 44),
                ("metallic_monochrome", 34),
                ("body_black_trim", 14),
                ("unusual_coherent", 8),
            ),
            paint_finish_weights=(("satin", 34), ("metallic", 34), ("gloss", 22), ("matte", 10)),
            interior_tone_weights=(("minimal_slate", 58), ("charcoal", 26), ("cream_luxury", 16)),
            accessory_probs={
                "fog_light": 0.12,
                "front_lip": 0.10,
                "rear_diffuser": 0.12,
                "spoiler": 0.08,
                "wing": 0.0,
                "hood_scoop": 0.0,
                "hood_vent": 0.0,
                "side_vent": 0.08,
                "roof_rail": 0.06,
                "sunroof": 0.38,
                "mud_flap": 0.0,
                "fender_flare": 0.0,
                "aerial": 0.08,
                "tow_hook": 0.0,
                "wiper": 0.16,
                "utility_misc": 0.0,
                "trim_accent": 0.10,
            },
            max_optional_accessories=(0, 2),
            asymmetric_accessory_chance=0.05,
            dual_exhaust_chance=0.22,
            front_bumper_chance=0.35,
            rear_bumper_chance=0.35,
            grille_scale_range=(0.74, 0.96),
            headlight_scale_range=(0.84, 1.00),
            taillight_scale_range=(0.86, 1.04),
            wheel_style_tags=("factory", "luxury"),
        ),
        "cursed": StyleRules(
            name="cursed",
            cursed=True,
            preferred_tags=(),
            avoid_tags=(),
            trim_finish_weights=(
                ("chrome", 20),
                ("gloss_black", 20),
                ("carbon", 20),
                ("black_plastic", 15),
                ("body_color", 15),
                ("satin_silver", 10),
            ),
            paint_strategy_weights=(("cursed", 100),),
            paint_finish_weights=(("pearl", 30), ("metallic", 25), ("matte", 20), ("gloss", 15), ("satin", 10)),
            interior_tone_weights=(("cursed", 100),),
            accessory_probs={
                "fog_light": 0.72,
                "front_lip": 0.65,
                "rear_diffuser": 0.65,
                "spoiler": 0.55,
                "wing": 0.72,
                "hood_scoop": 0.75,
                "hood_vent": 0.65,
                "side_vent": 0.68,
                "roof_rail": 0.48,
                "sunroof": 0.40,
                "mud_flap": 0.55,
                "fender_flare": 0.58,
                "aerial": 0.75,
                "tow_hook": 0.55,
                "wiper": 0.45,
                "utility_misc": 0.55,
                "trim_accent": 0.50,
            },
            max_optional_accessories=(4, 9),
            asymmetric_accessory_chance=0.80,
            dual_exhaust_chance=0.65,
            front_bumper_chance=0.72,
            rear_bumper_chance=0.72,
            grille_scale_range=(0.65, 1.48),
            headlight_scale_range=(0.68, 1.42),
            taillight_scale_range=(0.68, 1.42),
            wheel_style_tags=(),
        ),
    }


STYLE_RULES: dict[str, StyleRules] = _rules_table()


def _family_weights_for_body(body_class: str, year: int) -> tuple[tuple[str, int], ...]:
    """Body/era-aware weights that keep all 12 families reachable while favoring plausible builds."""
    weights: dict[str, int] = {
        "economy": 11,
        "factory": 14,
        "luxury": 9,
        "sport": 10,
        "street_tuner": 7,
        "rally": 7,
        "offroad": 6,
        "commercial": 5,
        "classic": 8,
        "experimental": 6,
        "sleeper": 9,
        "minimalist": 8,
    }
    if body_class == "coupe":
        weights["sport"] += 10
        weights["street_tuner"] += 6
        weights["luxury"] += 4
        weights["commercial"] = 1
        weights["offroad"] = 2
    elif body_class == "sedan":
        weights["factory"] += 6
        weights["luxury"] += 6
        weights["sleeper"] += 6
        weights["commercial"] = 2
    elif body_class == "hatchback":
        weights["economy"] += 6
        weights["rally"] += 7
        weights["street_tuner"] += 5
        weights["minimalist"] += 4
    elif body_class == "wagon":
        weights["factory"] += 5
        weights["sleeper"] += 7
        weights["offroad"] += 4
        weights["rally"] += 3
    elif body_class in ("suv", "truck"):
        weights["offroad"] += 14
        weights["commercial"] += 9
        weights["factory"] += 4
        weights["luxury"] += 3
        weights["street_tuner"] = 3
    elif body_class in ("van", "peoplemover"):
        weights["commercial"] += 14
        weights["factory"] += 6
        weights["offroad"] += 5
        weights["sleeper"] += 4
        weights["sport"] = 3

    if year < 1978:
        weights["classic"] += 14
        weights["minimalist"] = max(2, weights["minimalist"] - 4)
        weights["experimental"] = max(2, weights["experimental"] - 2)
    elif year < 1998:
        weights["rally"] += 4
        weights["street_tuner"] += 3
        weights["classic"] += 3
    else:
        weights["minimalist"] += 4
        weights["experimental"] += 3
        weights["classic"] = max(2, weights["classic"] - 4)

    return tuple((name, weights[name]) for name in STYLE_FAMILIES)


def select_style(
    root: bytes,
    *,
    attempt: int = 0,
    year: int = 1995,
    body_class: str = "sedan",
    style_family: str = "auto",
    accessory_density: str = "normal",
    preferred_family: str | None = None,
    preference_multiplier: float = 1.0,
    preferred_palette_family: str | None = None,
) -> ResolvedStyle:
    """Deterministically select a visual design language and its resolved rules.

    Never interprets seed text semantically. Choices come from the existing
    independent style stream. Optional brand style and palette preferences are
    soft weights; an explicit style family still wins.
    """
    stream = Stream(root, "v2-style-family", attempt)
    requested = (style_family or "auto").strip().lower()
    if requested not in ALL_STYLE_OPTIONS:
        raise ValueError(f"Unknown style_family {style_family!r}; expected one of {ALL_STYLE_OPTIONS}")
    density = (accessory_density or "normal").strip().lower()
    if density not in ACCESSORY_DENSITIES:
        raise ValueError(f"Unknown accessory_density {accessory_density!r}; expected one of {ACCESSORY_DENSITIES}")

    if requested == "auto":
        weights = _family_weights_for_body(body_class, year)
        if preferred_family in STYLE_FAMILIES:
            # Brand identity is a soft preference. Keep every ordinary style
            # available so an economy-leaning mark can still produce a sports
            # car, truck or deliberately strange styling language.
            multiplier = max(1.0, min(1.8, float(preference_multiplier)))
            weights = tuple(
                (name, max(1, round(weight * (multiplier if name == preferred_family else 1.0))))
                for name, weight in weights
            )
        family = _weighted_choice(stream, weights)
    else:
        family = requested

    rules = STYLE_RULES[family]
    trim_finish = _weighted_choice(stream, rules.trim_finish_weights)
    paint_weights = rules.paint_strategy_weights
    if preferred_palette_family in {"two-tone", "high-contrast", "restrained"}:
        # A brand palette is a small preference over the existing style grammar.
        # All viable strategies retain positive weight, and explicit cursed paint
        # remains wholly governed by the cursed style rules.
        target = {
            "two-tone": "two_tone",
            "high-contrast": "sport_contrast",
            "restrained": "factory_monochrome",
        }[preferred_palette_family]
        multiplier = 1.45
        paint_weights = tuple(
            (name, max(1, round(weight * multiplier)) if name == target else weight)
            for name, weight in paint_weights
        )
    paint_strategy = _weighted_choice(stream, paint_weights)
    paint_finish = _weighted_choice(stream, rules.paint_finish_weights)
    interior_tone = _weighted_choice(stream, rules.interior_tone_weights)

    return ResolvedStyle(
        family=family,
        cursed=rules.cursed,
        era_hint=era_hint_for_year(year),
        year=int(year),
        body_class=body_class,
        accessory_density=density,
        trim_finish=trim_finish,
        paint_strategy=paint_strategy,
        paint_finish=paint_finish,
        interior_tone=interior_tone,
        rules=rules,
    )
