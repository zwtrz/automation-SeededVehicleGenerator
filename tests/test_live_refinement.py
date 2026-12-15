"""Versioned native controls and geometry guards from the live acceptance run."""
from types import SimpleNamespace
from unittest import TestCase
from uuid import UUID

from automation_seed.exterior import (
    _PlacedSpec, _clear_plates, _fit_panel_accessories, _panel_overlap, compute_body_bounds,
)
from automation_seed.rng import Stream
from automation_seed.dotcar import Table
from automation_seed.generation_profiles import hooks_for_profile
from automation_seed.generator import generate
from automation_seed.jobs import JobError, JobService


class ProjectionTests(TestCase):
    def test_flat_carpet_crossing_seat_does_not_move_with_it(self):
        from automation_seed.cabin_audit import _seat_groups
        panel = [((-15,0,1), (15,0,1), (0,10,1))]*22
        seat = [((-5,0,1), (5,0,1), (0,10,9))]*23
        matches = _seat_groups([("alcantara", panel), ("leather", seat)],
                               (-10,-10,0), (10,10,20))
        self.assertEqual([m for _,m,_ in matches], ["leather"])

    def test_mirrored_lamps_and_plate_move_within_the_panel_or_drop(self):
        def part(role, x, z, w, h, mirrored=False):
            return _PlacedSpec(role, "front_lower_bumper", SimpleNamespace(approx_size=(w,4,h)),
                               (x,200,z), (0.,0.,0.), (1.,1.,1.), mirrored, True)
        bounds = dict(half_width=85., z_min=0., height=140., y_min=-200., y_max=200., hood_z=70.)
        bumper = part("bumper", 0, 15, 150, 10)
        plate = part("license_plate", 0, 15, 48, 14)
        lamp = part("fog_light", -48, 15, 14, 9, True)
        hook = part("tow_hook", 48, 15, 6, 7)
        self.assertTrue(_panel_overlap(lamp, hook))
        def solve(*parts):
            return _fit_panel_accessories(parts, bounds, Stream(bytes(32), "test", 0))
        result = solve(bumper, plate, lamp, hook)
        self.assertEqual({s.role for s in result}, {"bumper","fog_light","license_plate","tow_hook"})
        for i, item in enumerate(result):
            for other in result[:i]:
                self.assertFalse(_panel_overlap(item, other))
        covered = part("bumper", 0, 22, 180, 60)
        self.assertEqual(solve(covered, plate, lamp, hook), [covered])

    def test_shell_is_absolute_and_invalid_frames_fall_back(self):
        trim = Table([(b"BodyVariant", Table([(b"BodyDimensions",
                    Table([(b"x", 160.), (b"y", 400.), (b"z", 135.)]))]))])
        shell = dict(x_min=-80., x_max=80., y_min=-205., y_max=193., z_min=-3., z_max=130.)
        deltas = {"roof_height": [0,0,15], "front_length": [0,10,0]}
        old = compute_body_bounds(trim, morph_deltas=deltas)
        new = compute_body_bounds(trim, morph_deltas=deltas, shell_bounds_cm=shell)
        for key, value in shell.items():
            self.assertEqual(new[key], value)
        self.assertTrue(new["morphed"])
        for invalid in ({}, dict(shell, x_min=float("nan")), dict(shell, y_max=98.),
                        dict(shell, z_max=320.), dict(shell, x_max=97.)):
            self.assertEqual(compute_body_bounds(trim, morph_deltas=deltas,
                                                 shell_bounds_cm=invalid), old)

    def test_plates_respect_orientation_and_occlusion(self):
        def part(role, zone, z):
            return SimpleNamespace(role=role, zone=zone, pos=(0, 0, z), scale=(1, 1, 1),
                                   mirrored=False, fixture=SimpleNamespace(approx_size=(40, 4, 14)))
        grille = part("grille", "front_center", 22)
        front = part("license_plate", "front_lower_bumper", 30)
        rear = part("license_plate", "rear_fascia_center", 30)
        self.assertEqual(_clear_plates([grille, front, rear]), [grille, rear])
        self.assertEqual(_clear_plates([rear, part("bumper", "rear_lower_bumper", 23)])[0].role, "bumper")

class NativePackageTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from unittest import SkipTest
        service = JobService()
        try:
            cls.build, cls.catalog = service._source()
        except JobError as exc:
            raise SkipTest(str(exc))
        finally:
            service.pool.shutdown()

    def design(self, seed, **opts):
        return generate(seed, self.catalog, job_id=UUID(int=41), build_id=self.build,
                        hooks=hooks_for_profile("playable-v3"), attempt=0,
                        generation_options=dict(assembly="touring-2", brand_dna_revision="brand-dna-v3",
                            exterior_cosmetics_revision="body-relative-v4", body_shape_revision="native-shape-v5")
                            | opts).report

    def test_shell_frames_and_rear_seats_in_serialized_designs(self):
        opts = dict(input_mode="inspired-v5", power_tuning_revision="flow-v3",
                    body_shape_revision="native-shape-v7", cabin_fit_revision="split-v3")
        kwid = self.design("Renault kwidd 80 cv", **opts)
        exterior = kwid["fixtures"]["exterior"]
        self.assertEqual(exterior["anchor_basis"], "native_shell")
        grille = next(r for r in exterior["placements"] if r["role"] == "grille")
        self.assertAlmostEqual(grille["position"][1], 184.232 - 3)
        self.assertEqual(kwid["fixtures"]["interior"]["rear_bench"], "omitted_unverified_floor")
        self.assertFalse(any(r["zone"] == "roof" for r in exterior["placements"]))

        def cabin(attempt, revision):
            return generate("fusca de 1000 cavalos", self.catalog, job_id=UUID(int=41),
                    build_id=self.build, hooks=hooks_for_profile("playable-v3"), attempt=attempt,
                    generation_options=dict(opts, assembly="touring-2", cabin_fit_revision=revision,
                                            brand_dna_revision="brand-dna-v3")).report["fixtures"]["interior"]
        self.assertEqual(cabin(0, "split-v2")["rear_bench"], "omitted_unverified_floor")
        for attempt in (0, 1):
            interior = cabin(attempt, "split-v3")
            seats = [r for r in interior["placements"] if r["role"].startswith("rear_split_")]
            self.assertEqual([s["position"] for s in seats], [[-41., -75., 13.19], [41., -75., 13.19]])
            front = min(s["bbox_min"][1] for s in interior["placements"]
                        if s["role"] in ("driver_seat", "passenger_seat"))
            for seat in seats:
                self.assertEqual(seat["scale"], [.64, .539, .7962])
                self.assertGreater(front - seat["bbox_max"][1], 4 + 1.24)

    def test_measured_split_rear_pair_is_revision_gated(self):
        def cabin(rev):
            return self.design("viadinho", cabin_fit_revision=rev,
                               morphs_enabled=False)["fixtures"]["interior"]
        self.assertEqual(cabin("seat-scale-v2")["rear_bench"], "omitted_unverified_floor")
        split = cabin("split-v1")
        self.assertEqual(split["rear_bench"], "split_pair")
        corrected = cabin("split-v2")
        self.assertEqual(corrected["joint_fit"], "adjusted")
        self.assertEqual(corrected["joint_fit_evidence"]["fit_method"], "split-v2")
        seats = [r for r in split["placements"] if r["role"].startswith("rear_split_")]
        self.assertEqual([s["position"][0] for s in seats], [-39.,39.])

    def test_request_ranking_and_calibrated_anchors(self):
        options = dict(input_mode="inspired-v5", manufacturer="Vértice", power_tuning_revision="flow-v3")
        economy = self.design("Renault kwidd 80 cv", **options)
        self.assertEqual(economy["inspired"]["selection_policy"], "shape-locked")
        extreme = self.design("fusca de 1000 cavalos", **options)
        self.assertAlmostEqual(extreme["inspired"]["power_kw"], 735.50, places=2)
        self.assertEqual(extreme["inspired"]["tuning"]["CamProfileSetting"], .55737)
        self.assertNotIn("RPMLimit", extreme["inspired"]["tuning"])
        self.assertIsNone(extreme["inspired"]["power_plan"]["realized_kw"])
        self.assertEqual(extreme["morphs"]["anchor_deltas_cm"]["front_length"][1], -4.455)

    def test_ladder_pose_moves_driver_controls_with_front_pair_only(self):
        def cabin(rev):
            return self.design("fusca de 1000 cavalos", input_mode="inspired-v5",
                power_tuning_revision="flow-v3", body_shape_revision="native-shape-v7",
                cabin_fit_revision=rev)["fixtures"]["interior"]
        old, new = cabin("split-v3"), cabin("split-v4")
        self.assertEqual(old["joint_fit"], "original")
        self.assertEqual(new["joint_fit"], "adjusted")
        before, after = [{p["role"]:p for p in c["placements"]} for c in (old,new)]
        for role in ("driver_seat", "steering_column", "steering_wheel", "driver_camera"):
            self.assertEqual(after[role]["position"][0], -41.655)
        for role in ("rear_split_left", "rear_split_right"):
            self.assertEqual(after[role]["position"], before[role]["position"])
        self.assertEqual(after["passenger_seat"]["position"], [41.655,-13.035,13.684])
        fit = new["joint_fit_evidence"]
        self.assertEqual(fit["fit_method"], "split-v4")
        self.assertEqual(fit["wheel_to_seat_centerline_cm"], 0)
        self.assertEqual(fit["camera_to_seat_centerline_cm"], 0)
        self.assertTrue(fit["plan_animation_config_preserved"])

    def test_fascia_v5_follows_painted_and_plastic_panels(self):
        for seed, y, lamp_y in (("fusca de 1000 cavalos", 207.7, 205.8),
                                ("Renault kwidd 80 cv", 186.9, 171.8)):
            result = self.design(seed, input_mode="inspired-v5", body_shape_revision="native-shape-v7",
                                 exterior_cosmetics_revision="body-relative-v5", power_tuning_revision="flow-v3")
            parts = {p["role"]: p for p in result["fixtures"]["exterior"]["placements"]}
            for role in ("grille", "headlight", "taillight", "fog_light", "license_plate"):
                self.assertEqual(parts[role]["attachment"], "sampled_shell")
            self.assertAlmostEqual(parts["headlight"]["position"][1], lamp_y, delta=.25)
            self.assertAlmostEqual(parts["grille"]["position"][1], y, delta=.35)
            self.assertLessEqual(abs(parts["headlight"]["rotation"][2]), 22.)
