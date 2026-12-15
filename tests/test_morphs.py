"""Offline tests for the experimental body-position sampler."""

from dataclasses import replace
import unittest

from automation_seed.dotcar import Table, dump_lua, parse
from automation_seed.morphs import BoneRange, MorphError, MorphProfile, apply_experimental_morphs
from automation_seed.rng import root_seed


_UID = "1" * 32
_ROOT = root_seed("形状-v1")
_PROFILE = MorphProfile(
    _UID, "synthetic source",
    (("root", (0.0, 0.0, 0.0)), ("hood", (0.0, 130.0, 35.0)),
     ("wheelfront", (-80.0, 95.0, 0.0))),
    (BoneRange("hood", (0.0, -30.0, 0.0), (0.0, 12.0, 0.0)),
     BoneRange("wheelfront", (-10.0, 0.0, 0.0), (0.0, 0.0, 0.0))),
)


def _document() -> Table:
    return Table([
        (b"Version", 2608310000.0),
        (b"Trim", Table([
            (b"BodyVariant", Table([(b"UID", _UID.encode()), (b"ModID", b"")])),
            (b"Bones", Table()), (b"Fixtures", Table()), (b"Unknown", b"keep"),
        ])),
    ])


class BodyMorphTests(unittest.TestCase):
    def test_deterministic_absolute_coordinates_and_wire_shape(self):
        a, b = _document(), _document()
        first = apply_experimental_morphs(a, _PROFILE, root=_ROOT, max_movement_cm=8)
        swapped_profile = replace(_PROFILE, rest_positions=tuple(reversed(_PROFILE.rest_positions)),
                                  ranges=tuple(reversed(_PROFILE.ranges)))
        second = apply_experimental_morphs(b, swapped_profile, root=_ROOT, max_movement_cm=8)
        self.assertEqual(first, second)
        self.assertEqual(dump_lua(a), dump_lua(b))
        self.assertEqual(first["modified_bones"], ["hood"])
        trim = parse(dump_lua(a)).table("Trim")
        bones = trim.table("Bones")
        self.assertEqual(trim.get("Unknown"), b"keep")
        hood = bones.get("hood")
        self.assertEqual([hood.get(i) for i in (1, 3)], [0.0, 35.0])
        self.assertLessEqual(abs(hood.get(2) - 130), 8)
        self.assertNotEqual(hood.get(2), 130)
        self.assertEqual(bones.get("wheelfront").get(1), -80)

    def test_honors_mirrored_partner_with_narrower_authoring_range(self):
        profile = MorphProfile(
            _UID, "synthetic source",
            (("l_side", (-3.0, 5.0, 10.0)), ("r_side", (3.0, 5.0, 10.0))),
            (BoneRange("l_side", (-12.0, 0.0, 0.0), (0.0, 0.0, 0.0), "r_side"),
             BoneRange("r_side", (0.0, 0.0, 0.0), (2.0, 0.0, 0.0), "l_side")),
        )
        car = _document()
        result = apply_experimental_morphs(car, profile, root=_ROOT)
        self.assertEqual(result["modified_bones"], ["l_side", "r_side"])
        left = car.table("Trim").table("Bones").get("l_side").get(1)
        right = car.table("Trim").table("Bones").get("r_side").get(1)
        self.assertAlmostEqual(-left, right)
        self.assertGreater(right, 3)
        self.assertLessEqual(right, 5)

    def test_rejects_missing_authority_and_preserves_bad_input(self):
        car = _document()
        for profile in (replace(_PROFILE, body_uid="2" * 32),
                        replace(_PROFILE, ranges=(BoneRange("unknown", (0, 0, 0), (1, 1, 1)),)),
                        replace(_PROFILE, ranges=(BoneRange("hood", (0, 0, 0), (float("inf"), 1, 1)),))):
            with self.assertRaises(MorphError):
                apply_experimental_morphs(car, profile, root=_ROOT)
        self.assertEqual(car.table("Trim").table("Bones").entries, [])
        car.table("Trim").table("Fixtures").set(1, Table())
        with self.assertRaises(MorphError):
            apply_experimental_morphs(car, _PROFILE, root=_ROOT)
