"""Measured shell calibration and deterministic seat search regressions."""

import json
import unittest

from automation_seed.body_response import DATA, check_tail_response, tail_response
from automation_seed.body_shape import apply_native_shape
from automation_seed.cabin_audit import VerticalIndex
from automation_seed.cabin_search import floor_contact
from automation_seed.dotcar import Table, dump_lua, parse
from automation_seed.generation_profiles import _load_morph_profile, _load_native_shape_profiles
from automation_seed.morphs import MorphError
from automation_seed.rng import root_seed


class MeasuredShellV7Tests(unittest.TestCase):
    def test_archived_shell_samples_reproduce_bounds_and_controls(self):
        from hashlib import sha256
        from pathlib import Path
        from zipfile import ZipFile

        from automation_seed.cabin_audit import geometry_groups
        from automation_seed.morphs import _current_position

        data = json.loads(DATA.with_name("native-shape-response-v2.json").read_text("utf8"))
        profiles = {**_load_native_shape_profiles(), **_load_native_shape_profiles(extension=True)}
        for uid, response in data["profiles"].items():
            profile = profiles[uid]
            self.assertEqual(profile.fingerprint, response["profile_sha256"])
            rest = dict(profile.rest_positions)
            for sample in response["samples"]:
                for source in sample["source_archives"]:
                    with self.subTest(job=source["job_id"]):
                        path = Path(".local/jobs") / source["job_id"] / "attempts/0/native.zip"
                        if not path.is_file():
                            self.skipTest("Requires archived native shell exports")
                        self.assertEqual(sha256(path.read_bytes()).hexdigest(), source["native_zip_sha256"])
                        with ZipFile(path) as archive:
                            car, = (name for name in archive.namelist() if name.endswith(".car"))
                            mesh, = (name for name in archive.namelist() if name.endswith("_bodymesh.dae"))
                            trim = parse(archive.read(car)).table("Trim")
                            dae = archive.read(mesh)
                        self.assertEqual(trim.table("BodyVariant").get("UID"), uid.encode())
                        self.assertEqual(sha256(dae).hexdigest(), source["bodymesh_dae_sha256"])
                        current = _current_position(trim, rest)
                        for name, pt in current.items():
                            expected = sample["controls_cm"].get(name, [0.0] * 3)
                            for value, baseline, movement in zip(pt, rest[name], expected):
                                self.assertAlmostEqual(value - baseline, movement, places=5)
                        groups = dict(geometry_groups(dae.decode(), "body0"))
                        xyz = zip(*(point for tri in groups[source["shell_group"]] for point in tri))
                        for axis, values in zip("xyz", xyz):
                            self.assertEqual(min(values), sample["shell_bounds_cm"][axis + "_min"])
                            self.assertEqual(max(values), sample["shell_bounds_cm"][axis + "_max"])
                        y = [point[1] for tri in groups[source["glazing_group"]] for point in tri]
                        self.assertEqual([min(y), max(y)], sample["glazing_y_cm"])

    def shape(self, body_uid, axles, source, target, reference, **options):
        profiles = {**_load_native_shape_profiles(), **_load_native_shape_profiles(extension=True)}
        body = Table([
            (b"UID", body_uid.encode()), (b"ModID", b""),
            (b"FrontAxleYPosition", axles[0]), (b"RearAxleYPosition", axles[1]),
        ])
        doc = Table([(b"Version", 2608310000.0), (b"Trim", Table([(b"BodyVariant", body)]))])
        return apply_native_shape(
            doc, profiles[body_uid], root=root_seed("measured-shell-v7"), attempt=0,
            edge=False, automation_build=options.get("build", "25030173"),
            intent={"reference": reference, "source_mm": source, "target_mm": target},
            revision=options.get("revision", "native-shape-v7"),
        )

    def test_sedan_fits_only_the_observed_combined_movement(self):
        body_uid = "776E0B4F463D2F7C747131987509688E"
        source = [4421, 1856, 1551, 2650]
        target = [4390.375, 1856, 1541.763, 2650]
        result = self.shape(body_uid, [132.5, -132.5], source, target, "beetle")
        self.assertEqual(result["anchor_response_calibration"]["sample_progress"], 0.5)
        self.assertEqual(result["deltas"], {
            "frontlength": [0, -8, 0], "rearlength": [0, 8, 0], "roofheight": [0, 0, -2.55],
        })
        self.assertEqual(result["anchor_shell_bounds_cm"]["y_max"], 211.9155)
        self.assertEqual(result["shape_fit"]["predicted_dimensions_mm"],
                         [4390.375, 1856.095, 1541.763, 2650])
        measured = result["anchor_response_calibration"]["normalized_descriptors"]
        self.assertAlmostEqual(measured["glazing_span"], 223.9255 / 265, places=8)

        outside = self.shape(body_uid, [132.5, -132.5], source, [4700, 1800, 1600, 2500], "beetle")
        self.assertFalse(outside["applied"])
        self.assertEqual(outside["anchor_response_calibration"]["sample_progress"], 0.0)
        self.assertEqual(outside["shape_fit"]["residual_after_mm"], [-278.57, 56.095, -52.637, 150])
        mismatched = self.shape(body_uid, [130, -132.5], source, target, "beetle")
        self.assertNotIn("anchor_response_calibration", mismatched)

        seeded = self.shape(body_uid, [132.5, -132.5], None, None, "")
        self.assertEqual(seeded, self.shape(body_uid, [132.5, -132.5], None, None, ""))
        self.assertGreater(seeded["anchor_response_calibration"]["sample_progress"], 0)
        self.assertLessEqual(seeded["anchor_response_calibration"]["sample_progress"], 1)
        self.assertNotIn("shape_fit", seeded)

    def test_kwid_exact_sample_uses_observation_without_extrapolation(self):
        body_uid = "8EB6711D4FD71FA5F681FF946AD68CA5"
        source, target = [3721, 1475, 1325, 2360], [3731, 1579, 1481, 2423]
        result = self.shape(body_uid, [112.2, -123.8], source, target, "kwid")
        self.assertEqual(result["deltas"]["roof_height"], [0, 0, 15.6])
        self.assertEqual(result["anchor_shell_bounds_cm"]["z_max"], 128.062)
        self.assertEqual(result["shape_fit"]["predicted_dimensions_mm"],
                         [3683.39, 1475, 1333.428, 2360])
        self.assertNotIn("residual_before_mm", result["shape_fit"])
        self.assertEqual(result["anchor_response_calibration"]["native_trim_dimensions_mm"],
                         [3720.602, 1475, 1325.484, 2360])
        self.assertEqual(len(result["anchor_response_calibration"]["source_jobs"]), 3)

        other_state = self.shape(body_uid, [112.2, -123.8], source, [3731, 1579, 1471, 2423], "kwid")
        self.assertNotIn("anchor_shell_bounds_cm", other_state)
        legacy = self.shape(body_uid, [112.2, -123.8], source, target, "kwid",
                            revision="native-shape-v6")
        self.assertEqual(legacy["shape_fit"]["predicted_dimensions_mm"], [3731, 1475, 1481, 2360])
        self.assertNotIn("anchor_shell_bounds_cm", legacy)
        unsupported = self.shape(body_uid, [112.2, -123.8], source, target, "kwid", build="2")
        self.assertEqual(unsupported["reason"], "unsupported_game_build")

        sibling = self.shape("C0EB548447706B18B7A824BC01BFB3A4", [112.2, -123.8],
                             source, source, "kwid")
        self.assertFalse(sibling["applied"])
        self.assertEqual(sibling["anchor_shell_bounds_cm"]["z_max"], 127.246)


class MeasuredShapeTests(unittest.TestCase):
    def setUp(self):
        self.profile = _load_morph_profile(DATA.with_name("touring-morph.json"))
        self.rows = json.loads(DATA.read_text("utf8"))
        self.build = "25030173"

    def test_native_sedan_anchor_response_interpolates_inside_measured_range(self):
        profile = _load_native_shape_profiles(extension=True)[
            "776E0B4F463D2F7C747131987509688E"
        ]

        def fit(target, revision="native-shape-v6"):
            body = Table([(b"UID", profile.body_uid.encode()), (b"ModID", b"")])
            doc = Table([
                (b"Version", 2608310000.0),
                (b"Trim", Table([(b"BodyVariant", body)])),
            ])
            result = apply_native_shape(
                doc, profile, root=root_seed("body-response-fit"), attempt=0,
                edge=False, automation_build=self.build,
                intent={"reference": "beetle", "source_mm": [4421, 1856, 1551, 2650],
                        "target_mm": target}, revision=revision,
            )
            return result

        result = fit([4221, 1856, 1526, 2650])
        anchors = result["anchor_deltas_cm"]
        self.assertAlmostEqual(anchors["front_length"][1], -2.784375)
        self.assertAlmostEqual(anchors["rear_length"][1], 1.0975)
        self.assertAlmostEqual(anchors["roof_height"][2], -.54902)
        evidence = result["anchor_response_calibration"]
        self.assertEqual(evidence["revision"], "native-shape-response-v1")
        self.assertEqual(evidence["calibrated_controls"],
                         ["front_length", "rear_length", "roof_height"])
        self.assertTrue(evidence["native_mesh_measured"])
        self.assertFalse(evidence["visual_reviewed"])

        outside = fit([4521, 1856, 1576, 2650])
        self.assertEqual(outside["anchor_response_calibration"]["calibrated_controls"], [])
        self.assertEqual(outside["anchor_response_calibration"]["outside_sample_interval"],
                         ["front_length", "rear_length", "roof_height"])
        self.assertEqual(outside["anchor_deltas_cm"]["front_length"][1], 5.0)

        historical = fit([4221, 1856, 1526, 2650], revision="native-shape-v5")
        self.assertEqual(historical["anchor_deltas_cm"]["front_length"][1], -10.0)
        self.assertNotIn("anchor_response_calibration", historical)
        self.assertEqual(historical["revision"], "native-shape-v5")

    def fit(self, intent, revision="native-shape-v3"):
        body = Table([(b"UID", self.profile.body_uid.encode()), (b"ModID", b"")])
        doc = Table(
            [(b"Version", 2608310000.0), (b"Trim", Table([(b"BodyVariant", body)]))]
        )
        result = apply_native_shape(
            doc,
            self.profile,
            root=root_seed("tail"),
            attempt=0,
            edge=False,
            automation_build=self.build,
            intent=intent,
            revision=revision,
        )
        return result, parse(dump_lua(doc)).table("Trim")

    def test_only_measured_region_moves(self):
        low, high, slope = tail_response(self.profile, self.build, self.rows[::-1])
        self.assertEqual((low, high), (-1.02, 18.7))
        self.assertAlmostEqual(slope, -2.32 / 19.72)
        result, trim = self.fit(
            {
                "source_mm": [3869, 1538, 1280, 2380],
                "target_mm": [3750, 1620, 1300, 2300],
            }
        )
        self.assertEqual(result["deltas"]["rear_length"][1], high)
        self.assertAlmostEqual(
            trim.table("Bones").table("rear_length").get(2), -201.299982
        )
        self.assertAlmostEqual(result["anchor_deltas_cm"]["rear_length"][1], 2.2)
        self.assertEqual(result["shape_fit"]["residual_after_mm"], [97, -82, -20, 80])
        self.assertFalse(result["native_render_confirmation"])

    def test_seed_is_reproducible_and_revisions_are_isolated(self):
        result, _ = self.fit(None)
        self.assertEqual(self.fit(None)[0], result)
        self.assertTrue(
            -1.02
            <= result["shape_fit"]["requested_deltas_cm"]["rear_length"][1]
            <= 18.7
        )
        self.assertFalse(self.fit(None, "native-shape-v2")[0]["applied"])

    def test_reject_confounders_and_repeated_export(self):
        first, last = self.rows
        for invalid in (
            dict(last, profile="other"),
            dict(last, build="old"),
            dict(last, cm=dict(last["cm"], width=150)),
        ):
            with self.assertRaises(MorphError):
                tail_response(self.profile, self.build, [first, invalid])
        with self.assertRaises(MorphError):
            check_tail_response(self.profile, self.build, last)
        held = dict(
            last, dae_sha256="synthetic", dy_cm=0, cm=dict(last["cm"], length=387)
        )
        self.assertEqual(
            check_tail_response(self.profile, self.build, held)["residual_mm"], 1.13
        )


class SupportTests(unittest.TestCase):
    def test_tunnel_and_high_surface_are_not_floor(self):
        def slab(h):
            return ((0, 0, h), (10, 0, h), (0, 10, h))

        floor = [
            ("chassis_steel", slab(0)),
            ("roof", slab(10)),
            ("blackrubber", slab(1)),
        ]
        self.assertEqual(floor_contact(VerticalIndex(floor), [(2, 2, 2)], 8), [2])
        index = VerticalIndex([*floor, ("tunnel_floor", slab(4))])
        self.assertEqual(floor_contact(index, [(2, 2, 2)], 8), [])
        self.assertEqual(floor_contact(index, [(9, 9, 2)], 8), [])

    def test_exact_panel_and_seat_pose(self):
        from uuid import UUID

        from automation_seed.generation_profiles import hooks_for_profile
        from automation_seed.generator import generate
        from automation_seed.jobs import JobError, JobService

        service = JobService()
        try:
            build, catalog = service._source()
        except JobError as error:
            self.skipTest(str(error))
        finally:
            service.pool.shutdown()
        if str(build) != "25030173":
            self.skipTest("Requires archived build")

        def candidate(revision, side="lhd"):
            generated = generate(
                "v2-batch-04",
                catalog,
                job_id=UUID("5aed9699-6936-43db-99b8-0dca9f7819f0"),
                hooks=hooks_for_profile("playable-v2"),
                build_id=build,
                attempt=1,
                generation_options={
                    "assembly": "touring-2",
                    "cabin_fit_revision": revision,
                    "steering_side": side,
                    "animate_steering_wheel": True,
                },
            )
            return generated.report["fixtures"]["interior"]

        original = candidate("seat-scale-v1")
        fitted = candidate("seat-scale-v2")
        self.assertEqual(original["joint_fit"], "original")
        self.assertEqual(fitted["joint_fit"], "adjusted")
        self.assertEqual(candidate("seat-scale-v2", "rhd")["joint_fit"], "original")
        self.assertEqual(fitted["rear_bench"], "omitted_unverified_floor")
        self.assertEqual(
            fitted["steering_animation"]["directive"],
            original["steering_animation"]["directive"],
        )
        before = {p["role"]: p for p in original["placements"]}
        after = {p["role"]: p for p in fitted["placements"]}
        self.assertEqual(after["dashboard"], before["dashboard"])
        self.assertEqual(after["floor"], before["floor"])
        self.assertEqual(after["driver_seat"]["position"], [35.614, 17.805, 6.607])
        self.assertEqual(after["passenger_seat"]["position"], [-35.614, 17.805, 6.607])
        for role in (
            "pedals",
            "driver_camera",
            "steering_wheel",
            "steering_column",
            "gauge_cluster",
        ):
            self.assertAlmostEqual(
                after[role]["position"][0] - before[role]["position"][0], 5
            )
        metrics = fitted["joint_fit_evidence"]
        self.assertEqual(metrics["seat_scale_x_factor"], 0.82)
        self.assertEqual(metrics["measured_minimum_support_gap_cm"], 0.024)
        self.assertEqual(
            sum(
                row["supported_samples"]
                for row in metrics["paired_support_evidence"].values()
            ),
            74,
        )


class ArchivedEvidenceTests(unittest.TestCase):
    def test_rederive_native_pair(self):
        from pathlib import Path

        from automation_seed.body_response import observe_tail

        profile = _load_morph_profile(DATA.with_name("touring-morph.json"))
        cache = {}
        for row in json.loads(DATA.read_text("utf8")):
            job = row.pop("job_id")
            path = Path(".local/jobs") / job / "attempts/0/vehicle.zip"
            if not path.is_file():
                self.skipTest("Requires archived native pair")
            actual = observe_tail(
                path, profile, row["build"], row["shell_groups"], cache=cache
            )
            self.assertEqual(actual, row)
        self.assertEqual(len(cache), 2)

    def test_rederive_paired_seat_profile(self):
        from hashlib import sha256
        from pathlib import Path

        from automation_seed.cabin_audit import search_front_pair

        profile = json.loads(DATA.with_name("touring-floor-fit.json").read_text("utf8"))
        row = profile["scaled_rows"][0]
        source = row["source_evidence"]
        folder = Path(".local/jobs") / source["job_id"]
        path = folder / "attempts/1/vehicle.zip"
        if not path.is_file():
            self.skipTest("Requires archived interior")
        self.assertEqual(
            sha256(path.read_bytes()).hexdigest(), source["vehicle_zip_sha256"]
        )
        interior = json.loads((folder / "job.json").read_text("utf8"))["design"][
            "fixtures"
        ]["interior"]
        actual = search_front_pair(
            path, interior, floor_material=source["floor_material"], legacy_sampling=True
        )
        self.assertEqual(actual["checked_seat_vertices"], 4850)
        self.assertEqual(actual, {k: row[k] for k in actual})

    def test_ladder_pose_without_carpet_vertices(self):
        from hashlib import sha256
        from pathlib import Path
        from automation_seed.cabin_audit import search_front_pair

        profile = json.loads(DATA.with_name("touring-ladder-fit.json").read_text("utf8"))
        row = profile["scaled_rows"][0]
        src = row["source_evidence"]
        job = Path(".local/jobs") / src["job_id"]
        archive = job / "attempts/0/native.zip"
        if not archive.is_file():
            self.skipTest("Requires archived ladder chassis")
        self.assertEqual(sha256(archive.read_bytes()).hexdigest(), src["native_zip_sha256"])
        interior = json.loads((job / "job.json").read_bytes())["design"]["fixtures"]["interior"]
        pose = search_front_pair(archive, interior)
        self.assertEqual(pose["checked_seat_vertices"], 4788)
        self.assertAlmostEqual(pose["dz_up_cm"] + src["source_pivot_z_cm"],
                               row["dz_up_cm"] + profile["pivot"][2])
        for key in ("paired_support", "scale_x_factor", "dx_outward_cm"):
            self.assertEqual(pose[key], row[key])
