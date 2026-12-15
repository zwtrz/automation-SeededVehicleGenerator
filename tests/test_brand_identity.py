from __future__ import annotations

import unittest

from automation_seed.brand_identity import (
    MAX_MANUFACTURER_CODEPOINTS,
    ManufacturerInputError,
    REVISION_V3,
    canonical_manufacturer,
    resolve_identity,
    validate_manufacturer,
)
from automation_seed.rng import root_seed
from automation_seed.styling import STYLE_FAMILIES, select_style


class BrandIdentityTests(unittest.TestCase):
    def test_canonical_identity_preserves_display_spelling_and_unicode(self):
        first = resolve_identity(root_seed("small hatch description"), "  Nuvòra Motors  ")
        same = resolve_identity(root_seed("utility van description"), "NUVÒRA   MOTORS")

        self.assertEqual(first["display_name"], "Nuvòra Motors")
        self.assertEqual(first["canonical_key"], "nuvòra motors")
        self.assertEqual(first["brand_id"], same["brand_id"])
        self.assertEqual(first["mark_hash"], same["mark_hash"])
        self.assertEqual(first["visual_dna"], same["visual_dna"])
        self.assertNotEqual(first["model_name"], same["model_name"])
        self.assertEqual(first["physical_badges"], "not_rendered")

    def test_blank_name_is_repeatable_and_reusable_as_an_explicit_brand(self):
        root = root_seed("arbitrary vehicle description")
        first = resolve_identity(root)
        repeated = resolve_identity(root)
        reused = resolve_identity(root, first["display_name"])

        self.assertEqual(first, repeated)
        self.assertEqual(first["brand_id"], reused["brand_id"])
        self.assertEqual(first["mark_hash"], reused["mark_hash"])

    def test_brand_root_and_model_stream_are_independent(self):
        brand_a = resolve_identity(root_seed("one requested car"), "Gear Garden")
        brand_b = resolve_identity(root_seed("another requested car"), "Gear Garden")
        other_brand = resolve_identity(root_seed("one requested car"), "Blue Relay")

        self.assertEqual(brand_a["brand_id"], brand_b["brand_id"])
        self.assertEqual(brand_a["mark_hash"], brand_b["mark_hash"])
        self.assertNotEqual(brand_a["model_name"], brand_b["model_name"])
        self.assertNotEqual(brand_a["model_name"], other_brand["model_name"])
        self.assertNotEqual(brand_a["brand_id"], other_brand["brand_id"])

    def test_v3_typography_wordmark_and_engineering_preferences_are_stable_per_brand(self):
        first = resolve_identity(
            root_seed("small hatch"), "Nuvora Motors", brand_dna_revision=REVISION_V3,
        )
        same_brand = resolve_identity(
            root_seed("utility van"), "NUVORA   MOTORS", brand_dna_revision=REVISION_V3,
        )

        for key in ("typography_tokens", "wordmark_tokens", "engineering_tendencies"):
            self.assertEqual(first[key], same_brand[key])
        self.assertNotEqual(first["model_name"], same_brand["model_name"])
        self.assertEqual(first["brand_dna_revision"], REVISION_V3)
        tendencies = first["engineering_tendencies"]
        self.assertIn(tendencies["preferred_engine_layout"], {
            "EngBlock_Inl", "EngBlock_Box", "EngBlock_V", None,
        })
        self.assertIn(tendencies["preferred_aspiration"], {
            "Aspiration_Natural_Name", "Aspiration_Turbo_Name",
            "Aspiration_Supercharger_Name", None,
        })
        self.assertIn(tendencies["target_character"], {
            "economy", "performance", "utility", "luxury",
        })
        self.assertGreaterEqual(tendencies["preference_strength"], 0.0)
        self.assertLessEqual(tendencies["preference_strength"], 1.0)
        self.assertTrue(tendencies["explicit_requests_override"])
        self.assertTrue(tendencies["compatibility_override"])
        self.assertEqual(first["preference_contract"], {
            "scope": "metadata_only",
            "preferences_are_soft": True,
            "explicit_inspired_requests_take_precedence": True,
            "mechanical_compatibility_takes_precedence": True,
            "hard_user_intent_wins": True,
            "native_compatibility_wins": True,
            "applied_to_mechanics": False,
        })

    def test_v3_preferences_diverge_for_different_brands(self):
        first = resolve_identity(
            root_seed("same vehicle"), "Gear Garden", brand_dna_revision=REVISION_V3,
        )
        other = resolve_identity(
            root_seed("same vehicle"), "Blue Relay", brand_dna_revision=REVISION_V3,
        )

        self.assertNotEqual(first["brand_id"], other["brand_id"])
        for key in ("typography_tokens", "wordmark_tokens", "engineering_tendencies"):
            self.assertNotEqual(first[key], other[key])

    def test_v3_blank_manufacturer_has_stable_fictional_brand_preferences(self):
        root = root_seed("fictional identity seed")
        first = resolve_identity(root, brand_dna_revision=REVISION_V3)
        repeated = resolve_identity(root, brand_dna_revision=REVISION_V3)
        reused = resolve_identity(
            root_seed("another vehicle"), first["display_name"], brand_dna_revision=REVISION_V3,
        )

        self.assertEqual(first, repeated)
        self.assertTrue(first["display_name"])
        for key in ("brand_id", "typography_tokens", "wordmark_tokens", "engineering_tendencies"):
            self.assertEqual(first[key], reused[key])

    def test_default_identity_keeps_the_legacy_revision_payload(self):
        root = root_seed("compatibility seed")
        expected = {
            "brand_id": "9ec5f33463fd29f07a10ffd21a76a396d02ca0c4d3f8e5389292d1d8e34e9fe3",
            "canonical_key": "nuvora motors",
            "display_name": "Nuvora Motors",
            "identity_revision": "brand-identity-v1",
            "implemented_biases": ["preferred_style_family"],
            "mark_hash": "f531958fff3ce06d44b425ed74463cdeadf32cf1c2dab5a2d539dafd7ee9582d",
            "mark_spec": {
                "aspect_permille": 1179,
                "family": "roundel",
                "frame": True,
                "initials": "NM",
                "inset_permille": 95,
                "motif": "spark",
                "roundedness_permille": 761,
                "schema": "original-mark-v1",
                "stroke_permille": 107,
                "symmetry": "bilateral",
            },
            "model_name": "Raekkrur Go",
            "naming_grammar": "word-pair",
            "pending_visual_biases": ["palette_family", "grille_language", "lighting_language"],
            "physical_badges": "not_rendered",
            "trim_name": "Rough",
            "visual_dna": {
                "grille_language": "stacked",
                "lighting_language": "angular",
                "palette_family": "earthy",
                "preferred_style_family": "luxury",
                "style_family_multiplier": 1.55,
            },
            "wordmark_style_id": "wordmark-8de76da816aa",
        }
        default = resolve_identity(root, "Nuvora Motors")

        self.assertEqual(default, expected)
        self.assertEqual(
            resolve_identity(root, "Nuvora Motors", brand_dna_revision="brand-dna-v1"),
            expected,
        )

    def test_generated_names_and_marks_have_useful_variation(self):
        identities = [resolve_identity(root_seed(f"seed {index}")) for index in range(40)]
        self.assertGreaterEqual(len({item["display_name"] for item in identities}), 38)
        self.assertGreaterEqual(len({item["mark_hash"] for item in identities}), 35)
        self.assertGreaterEqual(len({item["visual_dna"]["preferred_style_family"] for item in identities}), 8)
        self.assertTrue(all(item["mark_spec"]["schema"] == "original-mark-v1" for item in identities))

    def test_manufacturer_validation_rejects_controls_and_overlong_values(self):
        self.assertEqual(validate_manufacturer("  Société Nébuleuse  "), "Société Nébuleuse")
        self.assertEqual(validate_manufacturer("Baby 👶‍🔧"), "Baby 👶‍🔧")
        self.assertEqual(canonical_manufacturer(" NUVÒRA   MOTORS "), "nuvòra motors")
        with self.assertRaises(ManufacturerInputError):
            validate_manufacturer("Bad\nName")
        with self.assertRaises(ManufacturerInputError):
            validate_manufacturer("X" * (MAX_MANUFACTURER_CODEPOINTS + 1))

    def test_brand_style_preference_is_soft_and_manual_style_still_wins(self):
        observed = {
            select_style(root_seed(f"car {index}"), preferred_family="economy",
                         preference_multiplier=1.55).family
            for index in range(300)
        }
        self.assertIn("economy", observed)
        self.assertGreater(len(observed), 1)
        fixed = select_style(root_seed("explicit sport"), style_family="sport",
                             preferred_family="economy", preference_multiplier=1.8)
        self.assertEqual(fixed.family, "sport")
        self.assertEqual(set(STYLE_FAMILIES) - observed, set())


if __name__ == "__main__":
    unittest.main()
