"""Offline invariants for same-body procedural fixture placement."""

import unittest

from automation_seed.cosmetics import FixtureError, generate_experimental_fixtures, generate_projected_fixtures
from automation_seed.dotcar import Table, dump_lua, parse
from automation_seed.rng import root_seed


_ROOT = root_seed("fixture 🌼")
_BODY_UID = b"D" * 32
_ASSET_UID = b"A" * 32
_INSTANCE_UID = b"B" * 32


def _fixture() -> Table:
    values = (
        _ASSET_UID, 8.0, 120.0, 40.0, -1.0, 2.0, -90.0, 1.0, 1.0, 1.0,
        True, 0.0, 0.0, b"EFixtureType::EFT_AERIAL", Table(), _INSTANCE_UID, b"0" * 32,
        False, False, True, b"", False, Table(), b"", b"", None, b"", 0.0, False,
    )
    return Table([(float(i), value) for i, value in enumerate(values, 1)], len(values))


def _vehicle(fixture: Table | None = None) -> Table:
    entries = [(1.0, fixture)] if fixture is not None else []
    return Table([(b"Version", 2608310000.0), (b"Trim", Table([
        (b"UID", b"C" * 32),
        (b"BodyVariant", Table([(b"UID", _BODY_UID), (b"ModID", b"")])),
        (b"Bones", Table([(b"root", Table([(1.0, 0.0), (2.0, 0.0), (3.0, 0.0)], 3))])),
        (b"Fixtures", Table(entries, len(entries))),
        (b"Unknown", b"unchanged"),
    ]))])


class FixturePlacementTests(unittest.TestCase):
    def test_projection_varies_placement_and_normalizes_independent_instance_ids(self):
        donors = _vehicle(_fixture())
        a, b = _vehicle(), _vehicle()
        for vehicle, width in ((donors, 140.0), (a, 170.0), (b, 170.0)):
            body = vehicle.table("Trim").table("BodyVariant")
            body.set("BodyDimensions", Table([(b"x", width), (b"y", 400.0), (b"z", 110.0)]))
            body.set("FrontAxleYPosition", 125.0)
            body.set("RearAxleYPosition", -120.0)
        b.table("Trim").set("UID", b"E" * 32)
        source_bytes = dump_lua(donors)
        first = generate_projected_fixtures(a, donors, root=_ROOT)
        second = generate_projected_fixtures(b, donors, root=_ROOT)
        self.assertEqual(first, second)
        rows_a = parse(dump_lua(a)).table("Trim").table("Fixtures").entries
        rows_b = parse(dump_lua(b)).table("Trim").table("Fixtures").entries
        self.assertGreaterEqual(len(rows_a), 2)
        self.assertEqual(len({row.get(16) for _, row in rows_a}), len(rows_a))
        for (_, row_a), (_, row_b), placement in zip(rows_a, rows_b, first["placements"], strict=True):
            self.assertNotEqual(row_a.get(16), row_b.get(16))
            self.assertEqual(tuple(row_b.get(i) for i in (2, 3, 4)), placement["position"])
            self.assertNotEqual(placement["position"], (8.0, 120.0, 40.0))
        self.assertEqual(dump_lua(donors), source_bytes)

    def test_appends_deterministic_new_instance_with_verifiable_source_assets(self):
        donors = _vehicle(_fixture())
        a, b = _vehicle(), _vehicle()
        first = generate_experimental_fixtures(a, donors, root=_ROOT)
        second = generate_experimental_fixtures(b, donors, root=_ROOT)
        self.assertEqual(first, second)
        self.assertEqual(dump_lua(a), dump_lua(b))
        self.assertEqual(len(first), 1)
        self.assertFalse(first[0].replaced)
        trim = parse(dump_lua(a)).table("Trim")
        fixture = trim.table("Fixtures").get(1)
        source = donors.table("Trim").table("Fixtures").get(1)
        self.assertEqual(trim.get("Unknown"), b"unchanged")
        self.assertEqual(fixture.get(1), _ASSET_UID)
        self.assertNotEqual(fixture.get(16), _INSTANCE_UID)
        self.assertEqual(fixture.get(16).decode(), first[0].instance_uid)
        self.assertEqual([fixture.get(i) for i in range(2, 8)], [source.get(i) for i in range(2, 8)])
        self.assertNotEqual([fixture.get(i) for i in range(8, 11)], [source.get(i) for i in range(8, 11)])

    def test_replaced_fixture_is_own_unlinked_instance(self):
        donors = _vehicle(_fixture())
        vehicle = donors.clone()
        result = generate_experimental_fixtures(vehicle, donors, root=_ROOT)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0].replaced)
        self.assertEqual(result[0].row, 1)

        conflicting = _fixture()
        conflicting.set(16, b"E" * 32)
        vehicle = _vehicle(conflicting)
        self.assertEqual(generate_experimental_fixtures(vehicle, donors, root=_ROOT), ())
        self.assertEqual(vehicle.table("Trim").table("Fixtures").get(1).get(16), b"E" * 32)

    def test_rejects_unsupported_body_or_morph_and_leaves_source_unchanged(self):
        donors = _vehicle(_fixture())
        original = dump_lua(donors)
        wrong_body = _vehicle()
        wrong_body.table("Trim").table("BodyVariant").set("UID", b"E" * 32)
        wrong_pose = _vehicle()
        wrong_pose.table("Trim").table("Bones").get("root").set(2, 12.0)
        for vehicle in (wrong_body, wrong_pose):
            with self.assertRaises(FixtureError):
                generate_experimental_fixtures(vehicle, donors, root=_ROOT)
            self.assertEqual(vehicle.table("Trim").table("Fixtures").entries, [])
        self.assertEqual(dump_lua(donors), original)

    def test_refuses_linked_or_custom_material_source(self):
        fixture = _fixture()
        fixture.set(17, b"2" * 32)
        self.assertEqual(generate_experimental_fixtures(_vehicle(), _vehicle(fixture), root=_ROOT), ())
        fixture.set(17, b"0" * 32)
        fixture.get(15).set("panel_1", b"3" * 32)
        self.assertEqual(generate_experimental_fixtures(_vehicle(), _vehicle(fixture), root=_ROOT), ())
