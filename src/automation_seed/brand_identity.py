"""Deterministic, local-only identity data for versioned vehicle generation.

This module defines a stable fictional manufacturer identity and a compact
original emblem specification.  It does not claim that the emblem has been
rendered or attached to a vehicle; physical badge output is a later pipeline.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any

from .rng import Stream
from .styling import STYLE_FAMILIES


REVISION = "brand-dna-v1"
REVISION_V2 = "brand-dna-v2"
REVISION_V3 = "brand-dna-v3"
IDENTITY_REVISION = "brand-identity-v1"
MAX_MANUFACTURER_CODEPOINTS = 64

SUPPORTED_BRAND_DNA_REVISIONS = frozenset({REVISION, REVISION_V2, REVISION_V3})

_ONSETS = ("b", "br", "c", "d", "dr", "f", "g", "gr", "k", "kr", "l", "m", "n", "p", "r", "s", "st", "t", "tr", "v", "w", "z")
_VOWELS = ("a", "e", "i", "o", "u", "ae", "ai", "io", "oa", "ou")
_CODAS = ("", "n", "r", "s", "m", "l", "t", "d", "v", "k", "x")
_COMPANY_SUFFIXES = ("", " Motors", " Works", " Automotive", " Mobility", " & Co.")
_EMBLEM_FAMILIES = ("roundel", "shield", "diamond", "bars", "wings", "abstract")
_MOTIFS = ("orbit", "spark", "path", "bridge", "peak", "ribbon", "compass", "pulse")
_PALETTE_FAMILIES = ("cool-metal", "earthy", "high-contrast", "restrained", "bright", "two-tone")
_GRILLE_LANGUAGES = ("horizontal", "split", "wide-center", "geometric", "minimal", "stacked")
_LIGHT_LANGUAGES = ("round", "slim", "twin", "angular", "soft-square", "segmented")
_TYPEFACE_CHARACTERS = (
    "geometric_sans", "humanist_sans", "industrial_grotesk", "technical_mono",
    "transitional_serif", "rounded_sans",
)
_TYPE_WEIGHTS = ("book", "medium", "bold", "black")
_TYPE_WIDTHS = ("condensed", "standard", "extended")
_TYPE_CASES = ("uppercase", "title_case", "small_caps")
_WORDMARK_CONSTRUCTIONS = ("wordmark", "monogram", "combination")
_WORDMARK_LETTERFORMS = ("cut_corner", "rounded", "straight", "flared", "notched")
_WORDMARK_SPACING = ("tight", "balanced", "open")
_WORDMARK_SYMBOL_PLACEMENTS = ("left", "above", "integrated")
_WORDMARK_BASELINES = ("flat", "ascending", "stepped")
_NATIVE_ENGINE_LAYOUTS = ("EngBlock_Inl", "EngBlock_Box", "EngBlock_V", None)
_NATIVE_ASPIRATIONS = (
    "Aspiration_Natural_Name", "Aspiration_Turbo_Name", "Aspiration_Supercharger_Name", None,
)
_TARGET_CHARACTERS = ("economy", "performance", "utility", "luxury")
_BIDI_OVERRIDES = frozenset(chr(codepoint) for codepoint in (
    0x061C, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069,
))


class ManufacturerInputError(ValueError):
    """Invalid Inspired manufacturer entry."""


def validate_manufacturer(value: object) -> str:
    """Trim and validate a user-entered display name without rewriting it."""
    if not isinstance(value, str):
        raise ManufacturerInputError("Manufacturer must be text.")
    display = value.strip()
    if len(display) > MAX_MANUFACTURER_CODEPOINTS:
        raise ManufacturerInputError(
            f"Manufacturer must be {MAX_MANUFACTURER_CODEPOINTS} characters or fewer."
        )
    if any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} or char in _BIDI_OVERRIDES
           for char in display):
        raise ManufacturerInputError("Manufacturer cannot contain controls, line breaks or bidi overrides.")
    return display


def canonical_manufacturer(display: str) -> str:
    """Return the documented identity key; user-facing spelling stays separate."""
    normalized = unicodedata.normalize("NFKC", display).casefold()
    return " ".join(normalized.split())


def _pick(stream: Stream, options: tuple[str, ...]) -> str:
    return options[stream.integer(0, len(options) - 1)]


def _syllable(stream: Stream) -> str:
    return _pick(stream, _ONSETS) + _pick(stream, _VOWELS) + _pick(stream, _CODAS)


def _word(stream: Stream, syllables: int | None = None) -> str:
    count = syllables if syllables is not None else stream.integer(2, 3)
    return "".join(_syllable(stream) for _ in range(count)).capitalize()


def _generated_manufacturer(root: bytes) -> str:
    stream = Stream(root, "brand-name/v1", 0)
    return _word(stream) + _pick(stream, _COMPANY_SUFFIXES)


def _initials(canonical_key: str) -> str:
    words = canonical_key.split()
    letters = [word[0].upper() for word in words if word and word[0].isalnum()]
    return "".join(letters[:2])


def _stable_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _v3_preference_metadata(brand_root: bytes) -> dict[str, Any]:
    """Return versioned soft preferences derived only from canonical brand identity."""
    typography = Stream(brand_root, "brand-typography-tokens/v3", 0)
    typography_tokens = {
        "typeface_character": _pick(typography, _TYPEFACE_CHARACTERS),
        "weight": _pick(typography, _TYPE_WEIGHTS),
        "width": _pick(typography, _TYPE_WIDTHS),
        "case": _pick(typography, _TYPE_CASES),
        "tracking_permille": typography.integer(-20, 120),
    }

    wordmark = Stream(brand_root, "brand-wordmark-tokens/v3", 0)
    wordmark_tokens = {
        "construction": _pick(wordmark, _WORDMARK_CONSTRUCTIONS),
        "letterform": _pick(wordmark, _WORDMARK_LETTERFORMS),
        "spacing": _pick(wordmark, _WORDMARK_SPACING),
        "symbol_placement": _pick(wordmark, _WORDMARK_SYMBOL_PLACEMENTS),
        "baseline": _pick(wordmark, _WORDMARK_BASELINES),
    }

    engineering = Stream(brand_root, "brand-engineering-tendencies/v3", 0)
    engineering_tendencies = {
        "preferred_engine_layout": _pick(engineering, _NATIVE_ENGINE_LAYOUTS),
        "preferred_aspiration": _pick(engineering, _NATIVE_ASPIRATIONS),
        "target_character": _pick(engineering, _TARGET_CHARACTERS),
        "preference_strength": engineering.integer(150, 850) / 1000,
        "explicit_requests_override": True,
        "compatibility_override": True,
    }

    return {
        "brand_dna_revision": REVISION_V3,
        "typography_tokens": typography_tokens,
        "wordmark_tokens": wordmark_tokens,
        "engineering_tendencies": engineering_tendencies,
        "preference_contract": {
            "scope": "metadata_only",
            "preferences_are_soft": True,
            "explicit_inspired_requests_take_precedence": True,
            "mechanical_compatibility_takes_precedence": True,
            "hard_user_intent_wins": True,
            "native_compatibility_wins": True,
            "applied_to_mechanics": False,
        },
    }


def resolve_identity(
    root: bytes,
    manufacturer: str | None = None,
    *,
    brand_dna_revision: str | None = None,
) -> dict[str, Any]:
    """Build stable brand DNA and per-request model identity.

    The brand root depends only on normalized manufacturer identity. The
    generated manufacturer and model naming streams depend on the exact UTF-8
    vehicle input root and intentionally ignore retry/attempt numbers. The
    optional brand-dna-v3 extension adds metadata-only typography, wordmark,
    and engineering preferences; omitting it preserves the legacy payload.
    """
    if brand_dna_revision is not None and brand_dna_revision not in SUPPORTED_BRAND_DNA_REVISIONS:
        supported = ", ".join(sorted(SUPPORTED_BRAND_DNA_REVISIONS))
        raise ValueError(f"Unsupported brand DNA revision {brand_dna_revision!r}; expected one of: {supported}.")

    display = validate_manufacturer(manufacturer) if manufacturer is not None else ""
    if not display:
        display = _generated_manufacturer(root)
    canonical = canonical_manufacturer(display)
    if not canonical:
        raise ManufacturerInputError("Manufacturer name could not be normalized.")

    brand_root = hashlib.sha256(b"automation-seed/brand-dna/v1\0" + canonical.encode("utf-8")).digest()
    mark_stream = Stream(brand_root, "emblem-mark/v1", 0)
    initials = _initials(canonical)
    mark_spec = {
        "schema": "original-mark-v1",
        "family": _pick(mark_stream, _EMBLEM_FAMILIES),
        "motif": _pick(mark_stream, _MOTIFS),
        "initials": initials,
        "frame": bool(mark_stream.integer(0, 1)),
        "symmetry": _pick(mark_stream, ("bilateral", "radial", "offset")),
        "aspect_permille": mark_stream.integer(760, 1320),
        "stroke_permille": mark_stream.integer(35, 115),
        "inset_permille": mark_stream.integer(90, 210),
        "roundedness_permille": mark_stream.integer(0, 900),
    }
    mark_hash = hashlib.sha256(_stable_json(mark_spec)).hexdigest()

    dna_stream = Stream(brand_root, "brand-style-dna/v1", 0)
    preferred_family = _pick(dna_stream, STYLE_FAMILIES)
    style = {
        "preferred_style_family": preferred_family,
        "style_family_multiplier": 1.55,
        "palette_family": _pick(dna_stream, _PALETTE_FAMILIES),
        "grille_language": _pick(dna_stream, _GRILLE_LANGUAGES),
        "lighting_language": _pick(dna_stream, _LIGHT_LANGUAGES),
    }

    naming_stream = Stream(brand_root, "brand-naming-dna/v1", 0)
    grammar = naming_stream.integer(0, 2)
    model_stream = Stream(root, "brand-model-name/v1", 0)
    if grammar == 0:
        model = _word(model_stream)
        grammar_id = "syllabic"
    elif grammar == 1:
        model = f"{_pick(model_stream, ('A', 'C', 'K', 'M', 'R', 'S', 'V'))}{model_stream.integer(100, 990)}"
        grammar_id = "letter-number"
    else:
        model = f"{_word(model_stream, 2)} {_pick(model_stream, ('One', 'Nova', 'Line', 'Tour', 'Go', 'X'))}"
        grammar_id = "word-pair"
    trim_stream = Stream(root, "brand-trim-name/v1", 0)
    trim = _pick(trim_stream, ("Base", "Plus", "Tour", "S", "GT", "LX", "Urban", "Sport", "Rough", "Deluxe"))

    wordmark_hash = hashlib.sha256(b"wordmark/v1\0" + brand_root).hexdigest()[:12]
    identity = {
        "identity_revision": IDENTITY_REVISION,
        "display_name": display,
        "canonical_key": canonical,
        "brand_id": hashlib.sha256(b"automation-seed/brand-id/v1\0" + canonical.encode("utf-8")).hexdigest(),
        "mark_spec": mark_spec,
        "mark_hash": mark_hash,
        "wordmark_style_id": f"wordmark-{wordmark_hash}",
        "visual_dna": style,
        "implemented_biases": ["preferred_style_family"],
        "pending_visual_biases": ["palette_family", "grille_language", "lighting_language"],
        "naming_grammar": grammar_id,
        "model_name": model,
        "trim_name": trim,
        "physical_badges": "not_rendered",
    }
    if brand_dna_revision == REVISION_V3:
        identity.update(_v3_preference_metadata(brand_root))
    return identity
