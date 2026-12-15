"""Offline unit tests for Playable V2 styling languages and procedural paint system."""

from __future__ import annotations

import math
import unittest

from automation_seed.dotcar import Table, dump_lua, parse, validate_numbers
from automation_seed.paint import (
    CP_ALUMINIUM,
    CP_CAR_PAINT,
    CP_CARBON,
    CP_CHROME,
    CP_PLASTIC_MATTE,
    CP_STEEL,
    PROTECTED_SLOTS,
    _apply_brand_palette,
    _pick_base_lch,
    apply_procedural_paint,
    oklch_to_hsv,
)
from automation_seed.rng import Stream, root_seed
from automation_seed.styling import (
    INTERIOR_TONES,
    STYLE_FAMILIES,
    era_hint_for_year,
    select_style,
)

VALID_MATERIAL_GUIDS = frozenset({
    CP_CAR_PAINT,
    CP_PLASTIC_MATTE,
    CP_CHROME,
    CP_ALUMINIUM,
    CP_CARBON,
    CP_STEEL,
})


def _blank_trim() -> Table:
    return Table([
        (b"UID", b"11112222333344445555666677778888"),
        (b"PaintParameters", Table([(b"Slots", Table([])), (b"Paints", Table([]))])),
        (b"AestheticSettings", Table([(b"WindowTint", 0.5), (b"WindowTransparency", 0.1)])),
    ])


class StylingTests(unittest.TestCase):
    def test_style_selection_is_deterministic(self) -> None:
        root = root_seed("determinism-check-v2")
        s1 = select_style(root, attempt=0, year=1992, body_class="sedan")
        s2 = select_style(root, attempt=0, year=1992, body_class="sedan")
        self.assertEqual(s1.to_metadata(), s2.to_metadata())

        # Different attempts diverge cleanly over a few attempts
        seen = {select_style(root, attempt=a, year=1992, body_class="sedan").family for a in range(12)}
        self.assertGreaterEqual(len(seen), 4)

    def test_all_twelve_families_reachable_and_auto_never_picks_cursed(self) -> None:
        observed = set()
        classes = ("sedan", "coupe", "hatchback", "wagon", "suv", "van", "truck")
        years = (1958, 1974, 1988, 2002, 2018)
        for i in range(320):
            root = root_seed(f"family-sweep-{i}")
            style = select_style(
                root,
                attempt=0,
                year=years[i % len(years)],
                body_class=classes[i % len(classes)],
                style_family="auto",
            )
            self.assertFalse(style.cursed)
            self.assertIn(style.family, STYLE_FAMILIES)
            self.assertIn(style.interior_tone, INTERIOR_TONES)
            observed.add(style.family)
        self.assertEqual(observed, set(STYLE_FAMILIES))

    def test_explicit_family_and_cursed_override(self) -> None:
        root = root_seed("override-test")
        for fam in STYLE_FAMILIES:
            style = select_style(root, style_family=fam)
            self.assertEqual(style.family, fam)
            self.assertFalse(style.cursed)

        cursed = select_style(root, style_family="cursed")
        self.assertEqual(cursed.family, "cursed")
        self.assertTrue(cursed.cursed)
        self.assertEqual(cursed.paint_strategy, "cursed")
        self.assertEqual(cursed.interior_tone, "cursed")

    def test_seed_text_is_never_interpreted_semantically(self) -> None:
        # Seeds named after families go through SHA-256 root_seed and should NOT literally force their names
        matches = 0
        for fam in STYLE_FAMILIES:
            style = select_style(root_seed(fam), year=1995, body_class="sedan", style_family="auto")
            if style.family == fam:
                matches += 1
        self.assertLess(matches, 5)

    def test_era_hint_boundaries(self) -> None:
        self.assertEqual(era_hint_for_year(1955), "vintage")
        self.assertEqual(era_hint_for_year(1972), "classic")
        self.assertEqual(era_hint_for_year(1991), "retro")
        self.assertEqual(era_hint_for_year(2008), "modern")
        self.assertEqual(era_hint_for_year(2022), "contemporary")


class PaintTests(unittest.TestCase):
    def test_oklch_to_hsv_always_valid(self) -> None:
        for L in (0.1, 0.35, 0.6, 0.88):
            for C in (0.0, 0.08, 0.22, 0.32):
                for H in (0.0, 45.0, 120.0, 210.0, 315.0):
                    hsv = oklch_to_hsv(L, C, H)
                    self.assertTrue(all(math.isfinite(x) for x in (hsv.h, hsv.s, hsv.v)))
                    self.assertGreaterEqual(hsv.h, 0.0)
                    self.assertLessEqual(hsv.h, 360.0)
                    self.assertGreaterEqual(hsv.s, 0.0)
                    self.assertLessEqual(hsv.s, 1.0)
                    self.assertGreaterEqual(hsv.v, 0.0)
                    self.assertLessEqual(hsv.v, 1.0)

    def test_paint_preserves_glass_transparency_and_protected_roles(self) -> None:
        for fam in (*STYLE_FAMILIES, "cursed"):
            trim = _blank_trim()
            root = root_seed(f"paint-role-check-{fam}")
            style = select_style(root, style_family=fam)
            report = apply_procedural_paint(trim, style, root=root, attempt=0)

            # Glass transparency MUST be clear for BeamNG cockpit vision
            aes = trim.table("AestheticSettings")
            wt = aes.get("WindowTransparency")
            tint = aes.get("WindowTint")
            self.assertGreaterEqual(wt, 0.78, f"Family {fam} produced near-opaque glass: {wt}")
            self.assertLessEqual(wt, 0.92)
            self.assertGreaterEqual(tint, 0.10)
            self.assertLessEqual(tint, 0.45)

            # Protected material-identity slots must NEVER be overwritten
            pp = trim.table("PaintParameters")
            slots = pp.table("Slots")
            paints = pp.table("Paints")
            slot_map = {k.decode("ascii"): v.decode("ascii") for k, v in slots.entries}
            for protected in PROTECTED_SLOTS:
                self.assertNotIn(protected, slot_map, f"Protected slot {protected} overwritten in {fam}")

            # Every referenced Paint UID must exist in Paints and use a real vanilla CustomPaint GUID
            paint_map = {k.decode("ascii"): v for k, v in paints.entries}
            for slot_name, pid in slot_map.items():
                self.assertIn(pid, paint_map, f"Missing paint UID for slot {slot_name}")
                mat_guid = paint_map[pid].get(3).decode("ascii")
                self.assertIn(mat_guid, VALID_MATERIAL_GUIDS)
                color = paint_map[pid].get(2).table("CarBaseColor")
                self.assertEqual(color.get("SlotType"), b"Vector")

            # Lua wire round-trip
            validate_numbers(trim)
            reparsed = parse(dump_lua(trim))
            self.assertEqual(len(reparsed.table("PaintParameters").table("Slots").entries), len(slots.entries))
            self.assertEqual(report["window_transparency"], wt)

    def test_coherent_body_panels_share_exact_paint_uid(self) -> None:
        # In monochrome/factory/economy strategies, main body panels MUST share exact paint UID (no clown-car!)
        checked_monochrome = 0
        for i in range(40):
            root = root_seed(f"coherence-{i}")
            style = select_style(root, style_family="factory")
            trim = _blank_trim()
            apply_procedural_paint(trim, style, root=root, attempt=0)
            slots = {k.decode("ascii"): v.decode("ascii") for k, v in trim.table("PaintParameters").table("Slots").entries}
            if style.paint_strategy in ("factory_monochrome", "metallic_monochrome", "body_black_trim", "body_chrome_trim"):
                checked_monochrome += 1
                self.assertEqual(slots["paint1"], slots["bonnet"])
                self.assertEqual(slots["paint1"], slots["roof"])
                self.assertEqual(slots["paint1"], slots["paint2"])
                self.assertEqual(slots["paint1"], slots["paint_misc_1"])
                self.assertEqual(slots["paint1"], slots["paint_misc_2"])
                self.assertEqual(slots["paint1"], slots["paint_misc_3"])
        self.assertGreaterEqual(checked_monochrome, 20)

    def test_cursed_mode_produces_multi_panel_chaos_while_keeping_glass_clear(self) -> None:
        root = root_seed("cursed-paint-test")
        style = select_style(root, style_family="cursed")
        trim = _blank_trim()
        apply_procedural_paint(trim, style, root=root, attempt=0)
        slots = {k.decode("ascii"): v.decode("ascii") for k, v in trim.table("PaintParameters").table("Slots").entries}
        body_uids = {slots[k] for k in ("paint1", "paint2", "bonnet", "roof", "bumper_front", "bumper_rear")}
        self.assertEqual(len(body_uids), 6)
        self.assertNotIn("windows", slots)
        self.assertGreaterEqual(trim.table("AestheticSettings").get("WindowTransparency"), 0.78)

    def test_paint_determinism(self) -> None:
        root = root_seed("paint-det")
        style = select_style(root, style_family="sport")
        t1, t2 = _blank_trim(), _blank_trim()
        r1 = apply_procedural_paint(t1, style, root=root, attempt=2)
        r2 = apply_procedural_paint(t2, style, root=root, attempt=2)
        self.assertEqual(r1, r2)
        self.assertEqual(dump_lua(t1), dump_lua(t2))

    def test_brand_palette_bias_is_stable_soft_and_changes_only_when_versioned(self) -> None:
        family = "cool-metal"
        selected = None
        for index in range(100):
            root = root_seed(f"brand-palette-{index}")
            style = select_style(root, style_family="factory")
            stream = Stream(root, "v2-paint-palette", 0)
            base = _pick_base_lch(style, stream)
            biased, report = _apply_brand_palette(base, family, root=root, attempt=0)
            if report and report["color_bias_applied"]:
                selected = (root, style, base, biased, report)
                break
        self.assertIsNotNone(selected)
        root, style, base, biased, report = selected
        again, again_report = _apply_brand_palette(base, family, root=root, attempt=0)
        self.assertEqual((biased, report), (again, again_report))
        self.assertNotEqual(base, biased)
        self.assertEqual(report["family"], family)

        # The pre-brand path still produces exactly the same paint tables.
        legacy_a, legacy_b = _blank_trim(), _blank_trim()
        plain = apply_procedural_paint(legacy_a, style, root=root, attempt=0)
        absent = apply_procedural_paint(legacy_b, style, root=root, attempt=0,
                                        brand_palette_family=None)
        self.assertEqual(plain, absent)
        self.assertEqual(dump_lua(legacy_a), dump_lua(legacy_b))

        branded = _blank_trim()
        branded_report = apply_procedural_paint(
            branded, style, root=root, attempt=0, brand_palette_family=family,
        )
        self.assertIn("brand_palette", branded_report)
        self.assertEqual(branded_report["brand_palette"]["family"], family)
        self.assertTrue(branded_report["brand_palette"]["color_bias_applied"])
        self.assertNotEqual(dump_lua(legacy_a), dump_lua(branded))

    def test_strategy_only_brand_palettes_do_not_claim_a_color_change(self) -> None:
        root = root_seed("strategy-only-brand-palette")
        base = (0.52, 0.08, 210.0)
        for family, target in (("high-contrast", "sport_contrast"), ("two-tone", "two_tone")):
            adjusted, report = _apply_brand_palette(base, family, root=root, attempt=0)
            self.assertEqual(adjusted, base)
            self.assertFalse(report["color_bias_applied"])
            self.assertEqual(report["strategy_bias_target"], target)


if __name__ == "__main__":
    unittest.main()
