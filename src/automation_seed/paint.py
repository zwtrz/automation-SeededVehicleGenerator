"""Coherent procedural automotive paint and material-role system for Playable V2."""

from __future__ import annotations

import colorsys
from dataclasses import dataclass
import math
from typing import Any
from uuid import UUID, uuid5

from .dotcar import Table
from .rng import Stream
from .styling import ResolvedStyle

_PAINT_NAMESPACE = UUID("8b7d4c21-9e14-4d6f-a309-1c2b3a4d5e6f")

# Verified real vanilla CustomPaint material GUIDs from Automation build 25030173 AssetRegistry.
CP_CAR_PAINT = "F25184A14A687C6A9B0B9BB39136032F"
CP_PLASTIC_MATTE = "9A992F2C4C9E45A1F54288851EED6063"
CP_CHROME = "C9B14BF04FAE8EAF308F0EBC9398C7EE"
CP_ALUMINIUM = "FCEB72B04BAC57C58A1C08B894580FB4"
CP_CARBON = "47CA113E4756B6B59F5BD3B15F397E69"
CP_STEEL = "B3DC48384CB50A151A684BA1891AC5B5"
CP_LEATHER = "AAD6D43C4C81FAC76B6FB5AD8316FD19"
CP_CLOTH = "97687AFB4ADC0542ECBB3383C0C22510"
CP_WRINKLE_PAINT = "7F7E2FD945043FC5E980CCA6F27F45FB"

# Material-role slots that MUST NEVER be overwritten with opaque body paint.
PROTECTED_SLOTS = frozenset({
    "windows",
    "tyresidewall",
    "tyretread",
    "chassis",
    "fenderliner",
    "runninggear",
    "suspension",
    "exhaust",
    "carpet",
})

BODY_CORE_SLOTS = ("paint1", "paint2", "bonnet", "roof", "paint_misc_1", "paint_misc_2", "paint_misc_3")
BODY_EXTERIOR_SLOTS = ("bumper_front", "bumper_rear", "wingmirror", "tray")
TRIM_SLOTS = ("trim", "windowtrim", "pillar", "trim_misc_1", "trim_misc_2", "trim_misc_3")
WHEEL_SLOTS = ("wheel_primary", "wheel_secondary", "wheel_lip", "brake_calliper")


@dataclass(frozen=True)
class HSVColor:
    h: float  # 0..360
    s: float  # 0..1
    v: float  # 0..1

    def to_dict(self) -> dict[str, float]:
        return {"H": round(self.h % 360.0, 2), "S": round(_clamp(self.s, 0.0, 1.0), 4), "V": round(_clamp(self.v, 0.0, 1.0), 4)}


@dataclass(frozen=True)
class MaterialSpec:
    role: str
    name: str
    material_guid: str
    color: HSVColor
    shininess: float | None = None
    flake: float | None = None
    pearl: float | None = None
    fresnel_color: HSVColor | None = None


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _rand_float(stream: Stream, lo: float, hi: float) -> float:
    if hi <= lo:
        return lo
    return lo + (hi - lo) * (stream.integer(0, 10000) / 10000.0)


def oklch_to_hsv(lightness: float, chroma: float, hue_deg: float) -> HSVColor:
    """Convert perceptual OKLCH (L in 0..1, C in 0..0.37, H in deg) to clamped sRGB HSV."""
    L = _clamp(lightness, 0.02, 0.98)
    C = _clamp(chroma, 0.0, 0.34)
    h_rad = math.radians(hue_deg % 360.0)
    a = C * math.cos(h_rad)
    b = C * math.sin(h_rad)

    # OKLab -> linear LMS -> linear sRGB
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b

    l3 = l_ * l_ * l_
    m3 = m_ * m_ * m_
    s3 = s_ * s_ * s_

    r_lin = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g_lin = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    b_lin = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3

    # Soft gamut clamp (preserving luminance/hue feel rather than harsh clipping)
    def lin_to_srgb(c: float) -> float:
        c = _clamp(c, 0.0, 1.0)
        return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

    r, g, b_val = lin_to_srgb(r_lin), lin_to_srgb(g_lin), lin_to_srgb(b_lin)
    h, s, v = colorsys.rgb_to_hsv(r, g, b_val)
    return HSVColor(h * 360.0, s, v)


def _finish_params(finish: str, stream: Stream, primary_lch: tuple[float, float, float]) -> tuple[float, float, float, HSVColor | None]:
    L, C, H = primary_lch
    if finish == "matte":
        return _rand_float(stream, 0.14, 0.26), 0.0, 0.0, None
    if finish == "satin":
        return _rand_float(stream, 0.42, 0.58), _rand_float(stream, 0.15, 0.35), 0.0, None
    if finish == "solid":
        return _rand_float(stream, 0.80, 0.94), 0.0, 0.0, None
    if finish == "gloss":
        return _rand_float(stream, 0.88, 1.0), _rand_float(stream, 0.0, 0.18), 0.0, None
    if finish == "pearl":
        fresnel = oklch_to_hsv(_clamp(L + 0.10, 0.25, 0.94), _clamp(C + 0.05, 0.06, 0.24), (H + _rand_float(stream, 22.0, 48.0)) % 360.0)
        return _rand_float(stream, 0.90, 1.0), _rand_float(stream, 0.52, 0.82), _rand_float(stream, 0.42, 0.76), fresnel
    # Default: metallic
    return _rand_float(stream, 0.84, 0.98), _rand_float(stream, 0.42, 0.78), _rand_float(stream, 0.04, 0.18), None


def _pick_base_lch(style: ResolvedStyle, stream: Stream) -> tuple[float, float, float]:
    """Generate a realistic perceptual OKLCH primary body color suited to the strategy."""
    strat = style.paint_strategy
    if strat == "cursed":
        return (
            _rand_float(stream, 0.28, 0.92),
            _rand_float(stream, 0.16, 0.33),
            _rand_float(stream, 0.0, 360.0),
        )
    if strat == "utility":
        # Fleet whites, safety yellows/oranges, olive/slate/navy utility colors
        bucket = stream.integer(0, 9)
        if bucket <= 3:  # clean white / warm white / light grey
            return _rand_float(stream, 0.82, 0.95), _rand_float(stream, 0.0, 0.025), _rand_float(stream, 40.0, 240.0)
        if bucket <= 5:  # earthy olive / khaki / sand / forest
            return _rand_float(stream, 0.36, 0.62), _rand_float(stream, 0.04, 0.10), _rand_float(stream, 75.0, 145.0)
        if bucket <= 7:  # slate / navy / charcoal
            return _rand_float(stream, 0.26, 0.52), _rand_float(stream, 0.02, 0.08), _rand_float(stream, 220.0, 265.0)
        # fleet yellow / orange / work red
        return _rand_float(stream, 0.62, 0.82), _rand_float(stream, 0.14, 0.22), _rand_float(stream, 30.0, 95.0)

    if strat == "muted_economy":
        bucket = stream.integer(0, 9)
        if bucket <= 4:  # silvers, greys, white, champagne, beige
            return _rand_float(stream, 0.42, 0.90), _rand_float(stream, 0.005, 0.04), _rand_float(stream, 45.0, 260.0)
        # muted everyday blues, reds, greens, browns
        return _rand_float(stream, 0.34, 0.64), _rand_float(stream, 0.05, 0.12), _rand_float(stream, 0.0, 360.0)

    if strat in ("factory_monochrome", "metallic_monochrome", "body_black_trim", "body_chrome_trim"):
        bucket = stream.integer(0, 11)
        if bucket <= 3:  # automotive neutrals: obsidian, graphite, silver, pearl white
            return _rand_float(stream, 0.18, 0.93), _rand_float(stream, 0.0, 0.025), _rand_float(stream, 200.0, 260.0)
        if bucket <= 6:  # rich deep blues / british racing greens / burgundy
            hue_choices = ((225.0, 265.0), (135.0, 168.0), (12.0, 34.0))
            h_lo, h_hi = hue_choices[stream.integer(0, len(hue_choices) - 1)]
            return _rand_float(stream, 0.28, 0.50), _rand_float(stream, 0.07, 0.15), _rand_float(stream, h_lo, h_hi)
        # balanced mid-tone automotive colors across the wheel
        return _rand_float(stream, 0.38, 0.68), _rand_float(stream, 0.08, 0.17), _rand_float(stream, 0.0, 360.0)

    if strat == "retro_combo":
        # Heritage pastels, cream, teal, mustard, terracotta, sky blue, forest green
        bucket = stream.integer(0, 5)
        if bucket <= 2:  # heritage pastel
            return _rand_float(stream, 0.68, 0.84), _rand_float(stream, 0.06, 0.13), _rand_float(stream, 0.0, 360.0)
        # deep vintage enamel
        return _rand_float(stream, 0.34, 0.56), _rand_float(stream, 0.08, 0.16), _rand_float(stream, 0.0, 360.0)

    if strat in ("sport_contrast", "vibrant_custom"):
        bucket = stream.integer(0, 9)
        if bucket == 0:  # crisp racing white / chalk grey
            return _rand_float(stream, 0.86, 0.95), _rand_float(stream, 0.0, 0.02), _rand_float(stream, 60.0, 240.0)
        if bucket == 1:  # stealth dark metallic
            return _rand_float(stream, 0.18, 0.30), _rand_float(stream, 0.01, 0.05), _rand_float(stream, 210.0, 270.0)
        # punchy sports hues: crimson, electric blue, sunburst yellow, tangerine, emerald, violet
        return _rand_float(stream, 0.46, 0.76), _rand_float(stream, 0.15, 0.25), _rand_float(stream, 0.0, 360.0)

    if strat == "unusual_coherent":
        # Intentional unusual hues: teal, plum, copper, sage, petrol, ochre, lavender-slate
        bands = ((175.0, 210.0), (295.0, 335.0), (42.0, 72.0), (125.0, 160.0), (255.0, 285.0))
        h_lo, h_hi = bands[stream.integer(0, len(bands) - 1)]
        return _rand_float(stream, 0.38, 0.72), _rand_float(stream, 0.08, 0.18), _rand_float(stream, h_lo, h_hi)

    # two_tone default
    return _rand_float(stream, 0.32, 0.68), _rand_float(stream, 0.07, 0.18), _rand_float(stream, 0.0, 360.0)


def _apply_brand_palette(
    primary_lch: tuple[float, float, float],
    family: str | None,
    *,
    root: bytes,
    attempt: int,
) -> tuple[tuple[float, float, float], dict[str, Any] | None]:
    """Softly bias a new-version brand palette without replacing car-level color entropy."""
    if family is None:
        return primary_lch, None
    valid = {"cool-metal", "earthy", "high-contrast", "restrained", "bright", "two-tone"}
    if family not in valid:
        raise ValueError(f"Unknown brand palette family {family!r}")
    strategy_target = {
        "two-tone": "two_tone",
        "high-contrast": "sport_contrast",
        "restrained": "factory_monochrome",
    }.get(family)
    stream = Stream(root, "brand-palette-bias-v2", attempt)
    # This signature is a preference, not a paint lock: most, but not all,
    # products from one brand follow it.
    if stream.integer(0, 9999) >= 6200:
        return primary_lch, {
            "family": family,
            "color_bias_applied": False,
            "strategy_bias_target": strategy_target,
            "method": "soft_preference",
        }

    lightness, chroma, hue = primary_lch
    if family in {"cool-metal", "earthy"}:
        hue_range = (190.0, 265.0) if family == "cool-metal" else (28.0, 145.0)
        target_hue = hue_range[0] + (hue_range[1] - hue_range[0]) * stream.integer(0, 10000) / 10000
        hue_delta = (target_hue - hue + 180.0) % 360.0 - 180.0
        hue = (hue + hue_delta * 0.42) % 360.0
        target_chroma = 0.115 if family == "cool-metal" else 0.105
        chroma += (target_chroma - chroma) * 0.28
    elif family == "restrained":
        chroma *= 0.66
    elif family == "bright":
        chroma += (min(0.25, max(chroma, 0.19)) - chroma) * 0.38

    adjusted = (round(_clamp(lightness, 0.12, 0.96), 5),
                round(_clamp(chroma, 0.0, 0.28), 5), round(hue % 360.0, 4))
    return adjusted, {
        "family": family,
        "color_bias_applied": adjusted != primary_lch,
        "strategy_bias_target": strategy_target,
        "method": "soft_preference",
        "base_lch": [round(value, 5) for value in primary_lch],
        "biased_lch": list(adjusted),
    }


def _pick_secondary_and_accent(
    primary_lch: tuple[float, float, float],
    style: ResolvedStyle,
    stream: Stream,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    L, C, H = primary_lch
    strat = style.paint_strategy
    if strat == "cursed":
        sec = (_rand_float(stream, 0.25, 0.92), _rand_float(stream, 0.16, 0.33), (H + _rand_float(stream, 70.0, 290.0)) % 360.0)
        acc = (_rand_float(stream, 0.35, 0.94), _rand_float(stream, 0.18, 0.33), (H + _rand_float(stream, 110.0, 250.0)) % 360.0)
        return sec, acc

    if strat == "two_tone":
        if L < 0.56:
            # Classic cream/silver/champagne secondary against darker body
            sec = (_rand_float(stream, 0.78, 0.92), _rand_float(stream, 0.01, 0.05), (H + 25.0) % 360.0)
        else:
            # Deep charcoal/slate or darker tonal lower/roof against light body
            sec = (_rand_float(stream, 0.22, 0.38), _rand_float(stream, 0.015, 0.06), (H + 15.0) % 360.0)
        acc = (_clamp(L + 0.12, 0.35, 0.85), _clamp(C + 0.04, 0.06, 0.20), (H + 30.0) % 360.0)
        return sec, acc

    if strat == "retro_combo":
        # Warm ivory / cream roof or contrasting heritage tone
        sec = (_rand_float(stream, 0.86, 0.94), _rand_float(stream, 0.02, 0.055), _rand_float(stream, 78.0, 102.0))
        acc = (_rand_float(stream, 0.45, 0.68), _rand_float(stream, 0.10, 0.18), (H + 150.0) % 360.0)
        return sec, acc

    if strat == "sport_contrast":
        # Deep gloss charcoal/black roof/mirrors + energetic caliper/detail accent
        sec = (_rand_float(stream, 0.14, 0.24), _rand_float(stream, 0.005, 0.02), H)
        accent_hue = (H + (180.0 if C > 0.10 else _rand_float(stream, 18.0, 88.0))) % 360.0
        acc = (_rand_float(stream, 0.56, 0.74), _rand_float(stream, 0.18, 0.26), accent_hue)
        return sec, acc

    if strat == "unusual_coherent":
        # Harmonious split-complement / warm-metal pairing
        shift = 150.0 if stream.integer(0, 1) == 0 else 210.0
        sec_L = 0.78 if L < 0.52 else 0.28
        sec = (sec_L, _rand_float(stream, 0.04, 0.11), (H + shift) % 360.0)
        acc = (_clamp(0.65 if L < 0.5 else 0.45, 0.35, 0.78), _rand_float(stream, 0.12, 0.20), (H + shift) % 360.0)
        return sec, acc

    # Monochrome / subtle tonal secondary
    sec_L = _clamp(L + (0.10 if L < 0.45 else -0.12), 0.18, 0.90)
    sec = (sec_L, _clamp(C * 0.75, 0.0, 0.16), (H + 8.0) % 360.0)
    acc = (_clamp(L + 0.06, 0.35, 0.80), _clamp(C * 0.9, 0.04, 0.18), (H + 20.0) % 360.0)
    return sec, acc


def _trim_material(trim_finish: str, primary: MaterialSpec, stream: Stream) -> MaterialSpec:
    if trim_finish == "chrome":
        return MaterialSpec("trim", "Chrome Trim", CP_CHROME, HSVColor(0.0, 0.0, 0.92))
    if trim_finish == "satin_silver":
        return MaterialSpec("trim", "Satin Alloy Trim", CP_ALUMINIUM, HSVColor(210.0, 0.04, _rand_float(stream, 0.58, 0.74)))
    if trim_finish == "carbon":
        return MaterialSpec("trim", "Carbon Trim", CP_CARBON, HSVColor(220.0, 0.05, _rand_float(stream, 0.08, 0.14)))
    if trim_finish == "gloss_black":
        return MaterialSpec(
            "trim", "Gloss Black Trim", CP_CAR_PAINT,
            HSVColor(220.0, 0.04, _rand_float(stream, 0.03, 0.07)),
            shininess=0.95, flake=0.05, pearl=0.0,
        )
    if trim_finish == "body_color":
        return MaterialSpec(
            "trim", "Body Color Trim", CP_CAR_PAINT,
            primary.color, shininess=primary.shininess, flake=primary.flake, pearl=primary.pearl,
        )
    # Default: matte dark charcoal automotive plastic
    return MaterialSpec("trim", "Matte Plastic Trim", CP_PLASTIC_MATTE, HSVColor(220.0, 0.05, _rand_float(stream, 0.07, 0.14)))


def _wheel_material(style: ResolvedStyle, primary_lch: tuple[float, float, float], stream: Stream) -> tuple[MaterialSpec, MaterialSpec]:
    fam = style.family
    if style.cursed:
        w1 = MaterialSpec(
            "wheel_primary", "Cursed Wheel", CP_CAR_PAINT,
            oklch_to_hsv(_rand_float(stream, 0.40, 0.90), _rand_float(stream, 0.18, 0.32), _rand_float(stream, 0.0, 360.0)),
            shininess=0.9, flake=0.6, pearl=0.3,
        )
        w2 = MaterialSpec("wheel_lip", "Cursed Lip", CP_CHROME, HSVColor(0.0, 0.0, 0.92))
        return w1, w2

    if fam in ("economy", "commercial"):
        roll = stream.integer(0, 2)
        if roll == 0:
            w1 = MaterialSpec("wheel_primary", "Steel Wheel", CP_STEEL, HSVColor(215.0, 0.04, _rand_float(stream, 0.18, 0.30)))
        else:
            w1 = MaterialSpec("wheel_primary", "Silver Wheel", CP_ALUMINIUM, HSVColor(210.0, 0.03, _rand_float(stream, 0.62, 0.78)))
        return w1, w1

    if fam in ("classic", "luxury"):
        roll = stream.integer(0, 2)
        if roll == 0:
            w1 = MaterialSpec("wheel_primary", "Chrome Wheel", CP_CHROME, HSVColor(0.0, 0.0, 0.92))
        else:
            w1 = MaterialSpec("wheel_primary", "Machined Alloy", CP_ALUMINIUM, HSVColor(215.0, 0.03, _rand_float(stream, 0.68, 0.84)))
        lip = MaterialSpec("wheel_lip", "Polished Lip", CP_CHROME, HSVColor(0.0, 0.0, 0.92))
        return w1, lip

    if fam in ("rally", "street_tuner", "sport"):
        roll = stream.integer(0, 4)
        if roll == 0:  # rally/tuner gold or bronze
            w1 = MaterialSpec(
                "wheel_primary", "Bronze Alloy", CP_CAR_PAINT,
                oklch_to_hsv(_rand_float(stream, 0.52, 0.68), _rand_float(stream, 0.08, 0.14), _rand_float(stream, 72.0, 92.0)),
                shininess=0.82, flake=0.65, pearl=0.0,
            )
        elif roll == 1:  # satin gunmetal
            w1 = MaterialSpec("wheel_primary", "Gunmetal Alloy", CP_ALUMINIUM, HSVColor(220.0, 0.05, _rand_float(stream, 0.22, 0.36)))
        elif roll == 2:  # gloss black sport wheel
            w1 = MaterialSpec("wheel_primary", "Gloss Black Wheel", CP_CAR_PAINT, HSVColor(220.0, 0.04, 0.06), shininess=0.92, flake=0.1, pearl=0.0)
        elif roll == 3 and fam == "rally" and primary_lch[0] < 0.75:  # rally white
            w1 = MaterialSpec("wheel_primary", "Rally White Wheel", CP_CAR_PAINT, HSVColor(0.0, 0.02, 0.92), shininess=0.86, flake=0.0, pearl=0.0)
        else:
            w1 = MaterialSpec("wheel_primary", "Sport Silver Alloy", CP_ALUMINIUM, HSVColor(215.0, 0.03, _rand_float(stream, 0.65, 0.80)))
        lip = MaterialSpec("wheel_lip", "Machined Lip", CP_ALUMINIUM, HSVColor(210.0, 0.02, 0.78))
        return w1, lip

    if fam == "offroad":
        roll = stream.integer(0, 2)
        if roll <= 1:
            w1 = MaterialSpec("wheel_primary", "Matte Black Offroad Wheel", CP_PLASTIC_MATTE, HSVColor(220.0, 0.04, _rand_float(stream, 0.08, 0.16)))
        else:
            w1 = MaterialSpec("wheel_primary", "Gunmetal Steel Wheel", CP_STEEL, HSVColor(215.0, 0.05, _rand_float(stream, 0.26, 0.40)))
        return w1, w1

    # Factory / sleeper / minimalist / experimental
    roll = stream.integer(0, 3)
    if roll == 0:
        w1 = MaterialSpec("wheel_primary", "Dark Alloy", CP_ALUMINIUM, HSVColor(220.0, 0.05, _rand_float(stream, 0.26, 0.42)))
    else:
        w1 = MaterialSpec("wheel_primary", "Factory Alloy", CP_ALUMINIUM, HSVColor(215.0, 0.03, _rand_float(stream, 0.64, 0.80)))
    return w1, w1


def _build_paint_table(spec: MaterialSpec) -> Table:
    """Encode a MaterialSpec into Automation's exact PaintParameters.Paints[uid] table."""
    c = spec.color.to_dict()
    params: list[tuple[bytes, Table]] = [
        (
            b"CarBaseColor",
            Table([
                (b"SlotType", b"Vector"),
                (
                    b"Value",
                    Table([
                        (b"A", 1.0),
                        (b"H", float(c["H"])),
                        (b"S", float(c["S"])),
                        (b"V", float(c["V"])),
                    ]),
                ),
            ]),
        )
    ]
    if spec.material_guid == CP_CAR_PAINT:
        if spec.shininess is not None:
            params.append((
                b"Base Shininess",
                Table([(b"SlotType", b"Scalar"), (b"Value", round(_clamp(spec.shininess, 0.0, 1.0), 4))]),
            ))
        if spec.flake is not None:
            params.append((
                b"MasterFlake",
                Table([(b"SlotType", b"Scalar"), (b"Value", round(_clamp(spec.flake, 0.0, 1.0), 4))]),
            ))
        if spec.pearl is not None:
            params.append((
                b"PearlStrength",
                Table([(b"SlotType", b"Scalar"), (b"Value", round(_clamp(spec.pearl, 0.0, 1.0), 4))]),
            ))
        if spec.fresnel_color is not None:
            fc = spec.fresnel_color.to_dict()
            params.append((
                b"CarFresnelColor",
                Table([
                    (b"SlotType", b"Vector"),
                    (
                        b"Value",
                        Table([
                            (b"A", 1.0),
                            (b"H", float(fc["H"])),
                            (b"S", float(fc["S"])),
                            (b"V", float(fc["V"])),
                        ]),
                    ),
                ]),
            ))
    return Table(
        [
            (1.0, spec.name.encode("utf-8")),
            (2.0, Table(params)),
            (3.0, spec.material_guid.encode("ascii")),
        ],
        3,
    )


def apply_procedural_paint(
    trim: Table,
    style: ResolvedStyle,
    *,
    root: bytes,
    attempt: int = 0,
    brand_palette_family: str | None = None,
) -> dict[str, Any]:
    """Generate and apply a coherent procedural palette & material-role assignment to Trim.

    Uses ``Stream(root, "v2-paint-palette", attempt)`` for vehicle color and a
    separate brand-domain stream only when a versioned palette preference is supplied.
    Always preserves glass transparency via ``Trim.AestheticSettings`` and
    never paints protected material slots (windows, rubber tires, chassis).
    """
    stream = Stream(root, "v2-paint-palette", attempt)

    primary_lch = _pick_base_lch(style, stream)
    primary_lch, brand_palette = _apply_brand_palette(
        primary_lch, brand_palette_family, root=root, attempt=attempt,
    )
    secondary_lch, accent_lch = _pick_secondary_and_accent(primary_lch, style, stream)

    primary_hsv = oklch_to_hsv(*primary_lch)
    secondary_hsv = oklch_to_hsv(*secondary_lch)
    accent_hsv = oklch_to_hsv(*accent_lch)

    shininess, flake, pearl, fresnel = _finish_params(style.paint_finish, stream, primary_lch)
    primary_spec = MaterialSpec(
        "primary", f"{style.family.title()} Primary", CP_CAR_PAINT, primary_hsv,
        shininess=shininess, flake=flake, pearl=pearl, fresnel_color=fresnel,
    )
    secondary_spec = MaterialSpec(
        "secondary", f"{style.family.title()} Secondary", CP_CAR_PAINT, secondary_hsv,
        shininess=_clamp(shininess, 0.55, 0.98), flake=round(flake * 0.6, 4), pearl=0.0,
    )
    trim_spec = _trim_material(style.trim_finish, primary_spec, stream)
    pillar_spec = MaterialSpec(
        "pillar", "Pillar Matte Black", CP_PLASTIC_MATTE,
        HSVColor(220.0, 0.04, _rand_float(stream, 0.05, 0.11)),
    )
    if style.trim_finish == "chrome" and style.family == "classic":
        pillar_spec = primary_spec
    elif style.trim_finish == "gloss_black" and style.family in ("luxury", "sport", "minimalist"):
        pillar_spec = trim_spec

    wheel_primary_spec, wheel_lip_spec = _wheel_material(style, primary_lch, stream)

    if style.family in ("sport", "street_tuner", "rally") or style.cursed:
        caliper_spec = MaterialSpec(
            "brake_calliper", "Accent Caliper", CP_CAR_PAINT, accent_hsv,
            shininess=0.88, flake=0.15, pearl=0.0,
        )
    else:
        caliper_spec = MaterialSpec(
            "brake_calliper", "Cast Caliper", CP_STEEL,
            HSVColor(215.0, 0.04, _rand_float(stream, 0.25, 0.42)),
        )

    # Extra chaotic specs only for cursed mode
    specs_by_role: dict[str, MaterialSpec] = {
        "primary": primary_spec,
        "secondary": secondary_spec,
        "trim": trim_spec,
        "pillar": pillar_spec,
        "wheel_primary": wheel_primary_spec,
        "wheel_lip": wheel_lip_spec,
        "brake_calliper": caliper_spec,
    }

    strat = style.paint_strategy
    slot_to_role: dict[str, str] = {}

    if strat == "cursed":
        # Unrestricted multi-panel chaos while still leaving protected glass/rubber untouched!
        for idx, slot in enumerate(("paint1", "paint2", "bonnet", "roof", "bumper_front", "bumper_rear", "wingmirror", "tray", "paint_misc_1", "paint_misc_2", "paint_misc_3")):
            role_key = f"cursed_{idx}"
            clch = (_rand_float(stream, 0.22, 0.94), _rand_float(stream, 0.14, 0.33), _rand_float(stream, 0.0, 360.0))
            specs_by_role[role_key] = MaterialSpec(
                role_key, f"Cursed Panel {idx + 1}", CP_CAR_PAINT, oklch_to_hsv(*clch),
                shininess=_rand_float(stream, 0.15, 1.0), flake=_rand_float(stream, 0.0, 0.95),
                pearl=_rand_float(stream, 0.0, 0.85),
            )
            slot_to_role[slot] = role_key
        for slot in TRIM_SLOTS:
            slot_to_role[slot] = "trim" if stream.integer(0, 1) == 0 else "secondary"
    else:
        # Coherent body panels: default all main panels to exact primary paint!
        for slot in ("paint1", "paint2", "bonnet", "roof", "paint_misc_1", "paint_misc_2", "paint_misc_3", "tray"):
            slot_to_role[slot] = "primary"

        # Strategy-driven harmonious panel pairings
        if strat in ("two_tone", "retro_combo"):
            variant = stream.integer(0, 2)
            if variant == 0:  # contrasting roof + secondary body band
                slot_to_role["roof"] = "secondary"
                slot_to_role["paint2"] = "secondary"
            elif variant == 1:  # lower two-tone (bumpers + paint2)
                slot_to_role["paint2"] = "secondary"
                slot_to_role["bumper_front"] = "secondary"
                slot_to_role["bumper_rear"] = "secondary"
            else:  # contrasting roof & mirrors
                slot_to_role["roof"] = "secondary"
                slot_to_role["wingmirror"] = "secondary"
        elif strat == "sport_contrast":
            slot_to_role["roof"] = "secondary"
            slot_to_role["wingmirror"] = "secondary"
            if style.family == "street_tuner" and stream.integer(0, 2) == 0:
                slot_to_role["bonnet"] = "trim"  # carbon or gloss-black hood
        elif strat == "unusual_coherent":
            slot_to_role["roof"] = "secondary"
            slot_to_role["paint_misc_1"] = "secondary"

        # Bumpers & mirrors
        if "bumper_front" not in slot_to_role:
            if strat in ("utility", "body_black_trim") or (style.family in ("economy", "commercial", "offroad") and style.trim_finish == "black_plastic"):
                slot_to_role["bumper_front"] = "trim"
                slot_to_role["bumper_rear"] = "trim"
            elif strat == "body_chrome_trim" and style.family == "classic":
                slot_to_role["bumper_front"] = "trim"
                slot_to_role["bumper_rear"] = "trim"
            else:
                slot_to_role["bumper_front"] = "primary"
                slot_to_role["bumper_rear"] = "primary"
        if "wingmirror" not in slot_to_role:
            slot_to_role["wingmirror"] = "trim" if style.family in ("economy", "commercial", "offroad") else "primary"

        # Trim slots
        slot_to_role["trim"] = "trim"
        slot_to_role["windowtrim"] = "trim"
        slot_to_role["pillar"] = "pillar"
        slot_to_role["trim_misc_1"] = "trim"
        slot_to_role["trim_misc_2"] = "trim"
        slot_to_role["trim_misc_3"] = "trim"

    # Wheel & brake caliper slots
    slot_to_role["wheel_primary"] = "wheel_primary"
    slot_to_role["wheel_secondary"] = "wheel_primary"
    slot_to_role["wheel_lip"] = "wheel_lip"
    slot_to_role["brake_calliper"] = "brake_calliper"

    # Safety assertion: NEVER write protected material-role slots!
    for protected in PROTECTED_SLOTS:
        slot_to_role.pop(protected, None)

    # Deduplicate referenced roles and mint deterministic Paint UIDs
    used_roles = sorted(set(slot_to_role.values()))
    role_to_uid: dict[str, str] = {}
    paints_entries: list[tuple[bytes, Table]] = []
    for role in used_roles:
        uid = uuid5(_PAINT_NAMESPACE, f"{root.hex()}|v2-paint|{attempt}|{role}").hex.upper()
        role_to_uid[role] = uid
        paints_entries.append((uid.encode("ascii"), _build_paint_table(specs_by_role[role])))

    slots_entries: list[tuple[bytes, bytes]] = [
        (slot.encode("ascii"), role_to_uid[role].encode("ascii"))
        for slot, role in sorted(slot_to_role.items())
    ]

    # Preserve any existing unrelated PaintParameters keys if present, replacing Slots and Paints cleanly
    existing_params = trim.get("PaintParameters")
    if isinstance(existing_params, Table):
        params_table = existing_params.clone()
    else:
        params_table = Table([])
    params_table.set("Slots", Table(slots_entries))
    params_table.set("Paints", Table(paints_entries))
    trim.set("PaintParameters", params_table)

    # CRITICAL: Guarantee genuinely transparent window glass for BeamNG cockpit view!
    # Automation's stock Competitors.db uses WindowTransparency=0.1 -> opacityFactor=0.90 (nearly opaque).
    # WindowTransparency in [0.82, 0.88] exports opacityFactor in [0.12, 0.18] (clear automotive glass).
    if style.cursed:
        window_transparency = round(_rand_float(stream, 0.78, 0.86), 3)
        window_tint = round(_rand_float(stream, 0.18, 0.42), 3)
    elif style.family in ("luxury", "sport", "street_tuner"):
        window_transparency = round(_rand_float(stream, 0.80, 0.86), 3)
        window_tint = round(_rand_float(stream, 0.24, 0.38), 3)
    else:
        window_transparency = round(_rand_float(stream, 0.83, 0.88), 3)
        window_tint = round(_rand_float(stream, 0.14, 0.28), 3)

    existing_aes = trim.get("AestheticSettings")
    aes = existing_aes.clone() if isinstance(existing_aes, Table) else Table([])
    aes.set("WindowTransparency", window_transparency)
    aes.set("WindowTint", window_tint)
    trim.set("AestheticSettings", aes)

    report = {
        "strategy": strat,
        "finish": style.paint_finish,
        "trim_finish": style.trim_finish,
        "primary_hsv": primary_hsv.to_dict(),
        "secondary_hsv": secondary_hsv.to_dict(),
        "accent_hsv": accent_hsv.to_dict(),
        "window_transparency": window_transparency,
        "window_tint": window_tint,
        "paint_uids": dict(role_to_uid),
        "slot_roles": dict(slot_to_role),
        "material_guids": {role: specs_by_role[role].material_guid for role in used_roles},
    }
    if brand_palette is not None:
        report["brand_palette"] = {
            **brand_palette,
            "paint_strategy_selected": style.paint_strategy,
            "strategy_target_selected": (
                brand_palette.get("strategy_bias_target") == style.paint_strategy
                if brand_palette.get("strategy_bias_target") is not None else None
            ),
        }
    return report
