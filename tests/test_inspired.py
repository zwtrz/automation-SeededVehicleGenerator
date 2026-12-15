"""Focused tests for the bounded Inspired V4 body/power trade-off."""

from __future__ import annotations

import unittest

from automation_seed.inspired import choose_v3, choose_v4, interpret_v2
from automation_seed.rng import root_seed


class InspiredPowerShapeTradeoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from automation_seed.jobs import JobError, JobService

        cls.service = JobService()
        try:
            cls.build, cls.catalog = cls.service._source()
        except JobError as exc:
            cls.service.pool.shutdown(wait=True)
            raise unittest.SkipTest(str(exc))
        if str(cls.build) != "25030173":
            cls.service.pool.shutdown(wait=True)
            raise unittest.SkipTest("requires the pinned Automation 25030173 catalog")

    @classmethod
    def tearDownClass(cls):
        service = getattr(cls, "service", None)
        if service is not None:
            service.pool.shutdown(wait=True)

    def test_fusca_power_request_uses_bounded_shape_tradeoff_deterministically(self):
        seed = "fusca de 1000 cavalos"
        root = root_seed(seed)
        default_structure = self.catalog.designs[0]

        locked_intent = interpret_v2(seed)
        locked = choose_v3(self.catalog, locked_intent, root, 0, default_structure)
        tradeoff_intent = interpret_v2(seed)
        tradeoff = choose_v4(self.catalog, tradeoff_intent, root, 0, default_structure)
        repeated_intent = interpret_v2(seed)
        repeated = choose_v4(self.catalog, repeated_intent, root, 0, default_structure)

        self.assertIsNotNone(locked)
        self.assertIsNotNone(tradeoff)
        self.assertEqual(
            (tradeoff[0].body_variant_uid, tradeoff[1].variant_uid),
            (repeated[0].body_variant_uid, repeated[1].variant_uid),
        )
        self.assertEqual(tradeoff[0].body_variant_uid, "776E0B4F463D2F7C747131987509688E")
        self.assertGreater(tradeoff[1].source_power, locked[1].source_power * 2.5)
        self.assertEqual(tradeoff_intent["selection_revision"], "bounded-shape-power-tradeoff-v1")
        self.assertFalse(tradeoff_intent["reference_shape_locked"])
        self.assertEqual(tradeoff_intent["body_class"], "sedan")

        evidence = tradeoff_intent["shape_power_tradeoff"]
        self.assertLessEqual(evidence["shape_score_delta"], evidence["maximum_shortlist_delta"])
        self.assertGreater(evidence["shape_score_delta"], 0)
        self.assertEqual(evidence["selected_body_score"], tradeoff_intent["body_shape_score"])
        self.assertTrue(evidence["catalog_power_is_not_realized_output"])
        self.assertEqual(tradeoff_intent["native_power_status"], "pending")

    def test_explicit_turbo_beats_conflicting_brand_and_unmet_layout_is_exact(self):
        tendencies = {
            "preferred_engine_layout": "EngBlock_Inl",
            "preferred_aspiration": "Aspiration_Natural_Name",
            "target_character": "economy",
            "preference_strength": 0.85,
        }
        turbo_seed = "fusca turbo"
        turbo_intent = interpret_v2(turbo_seed)
        _, turbo_engine, _ = choose_v4(
            self.catalog, turbo_intent, root_seed(turbo_seed), 0,
            self.catalog.designs[0], brand_tendencies=tendencies,
        )
        self.assertIn("Turbo", turbo_engine.aspiration)
        self.assertFalse(turbo_intent["brand_engineering_preference"]["selected_aspiration_matches"])
        self.assertTrue(turbo_intent["explicit_powertrain_constraints"]["turbo_satisfied"])
        self.assertNotIn("unmet_powertrain_constraints", turbo_intent)

        v12_seed = "fusca v12"
        v12_intent = interpret_v2(v12_seed)
        _, v12_engine, _ = choose_v4(
            self.catalog, v12_intent, root_seed(v12_seed), 0,
            self.catalog.designs[0], brand_tendencies=tendencies,
        )
        self.assertNotIn("_V12_", v12_engine.engine_layout)
        self.assertFalse(v12_intent["explicit_powertrain_constraints"]["layout_satisfied"])
        self.assertEqual(v12_intent["unmet_powertrain_constraints"], ["layout"])


if __name__ == "__main__":
    unittest.main()
