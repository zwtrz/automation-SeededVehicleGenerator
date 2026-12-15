from __future__ import annotations

import unittest

from automation_seed.cabin_audit import (
    Frame, VerticalIndex, _IDENTITY_MATRIX, _apply_matrix, _inverse_affine,
    _material_kind, _multiply_matrices, _scene_transform,
    fit_sensitivity, geometry_groups, transform_point,
)


class CabinTransformTests(unittest.TestCase):
    def test_identity_and_centimeter_to_meter_transform(self):
        frame = Frame((0, 0, 0), (0, 0, 0), (1, 1, 1))
        self.assertEqual(transform_point((100, -200, 300), frame, frame), (100, -200, 300))

    def test_relative_one_meter_translation_is_applied_once(self):
        source = Frame((1, 0, 0), (0, 0, 0), (1, 1, 1))
        target = Frame((0, 0, 0), (0, 0, 0), (1, 1, 1))
        self.assertEqual(transform_point((0, 0, 0), source, target), (100, 0, 0))

    def test_rotation_roundtrip_with_asymmetric_point(self):
        frame = Frame((0.25, -1.0, 0.5), (11, -17, 83), (1, 1, 1))
        target = Frame((-0.5, 0.75, 1.2), (-8, 14, 27), (1, 1, 1))
        point = (31.5, -72.25, 8.75)
        relative = transform_point(point, frame, target)
        restored = transform_point(relative, target, frame)
        for actual, expected in zip(restored, point):
            self.assertAlmostEqual(actual, expected, places=8)

    def test_collada_triangle_input_offsets_are_respected(self):
        dae = '''<geometry id="mesh_body0"><mesh>
          <source id="mesh_body0-POSITION"><float_array>0 0 0 1 0 0 0 1 2</float_array></source>
          <triangles material="floor"><input semantic="VERTEX" source="#mesh_body0-vertices" offset="0"/>
            <input semantic="NORMAL" source="#mesh_body0-NORMAL" offset="1"/><p>0 9 1 9 2 9</p>
          </triangles></mesh></geometry>'''
        groups = geometry_groups(dae, "body0")
        self.assertEqual(groups[0][1][0], ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 2.0)))

    def test_collada_node_translation_is_applied_to_vertices(self):
        dae = '''<COLLADA><library_geometries><geometry id="mesh_body0"><mesh>
          <source id="mesh_body0-POSITION"><float_array>2 3 4 3 3 4 2 4 4</float_array></source>
          <triangles material="floor"><input semantic="VERTEX" offset="0"/><p>0 1 2</p></triangles>
        </mesh></geometry></library_geometries><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_body0"><matrix>1 0 0 10 0 1 0 20 0 0 1 30 0 0 0 1</matrix>
            <instance_geometry url="#mesh_body0"/></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        matrix = _scene_transform(dae, "body0")
        self.assertEqual(geometry_groups(dae, "body0", node_transform=matrix)[0][1][0],
                         ((12.0, 23.0, 34.0), (13.0, 23.0, 34.0), (12.0, 24.0, 34.0)))

    def test_collada_node_rotation_and_parent_translation_compose(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="parent"><matrix>1 0 0 10 0 1 0 0 0 0 1 0 0 0 0 1</matrix>
            <node id="mesh_body0"><matrix>0 -1 0 0 1 0 0 0 0 0 1 0 0 0 0 1</matrix>
              <instance_geometry url="#mesh_body0"/></node>
          </node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        self.assertEqual(_scene_transform(dae, "body0"),
                         (0.0, -1.0, 0.0, 10.0, 1.0, 0.0, 0.0, 0.0,
                          0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0))
        transformed = geometry_groups(
            '''<COLLADA><library_geometries><geometry id="mesh_body0"><mesh>
            <source id="mesh_body0-POSITION"><float_array>2 3 4 3 3 4 2 4 4</float_array></source>
            <triangles material="floor"><input semantic="VERTEX" offset="0"/><p>0 1 2</p></triangles>
            </mesh></geometry></library_geometries></COLLADA>''',
            "body0", node_transform=_scene_transform(dae, "body0"))[0][1][0]
        self.assertEqual(transformed, ((7.0, 2.0, 4.0), (7.0, 3.0, 4.0), (6.0, 2.0, 4.0)))

    def test_collada_translate_rotate_scale_compose_in_document_order(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_body0"><translate>10 0 0</translate><rotate>0 0 1 90</rotate>
            <scale>2 3 4</scale><instance_geometry url="#mesh_body0"/></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        matrix = _scene_transform(dae, "body0")
        self.assertEqual(_apply_matrix((1, 1, 1), matrix), (7.0, 2.0, 4.0))

    def test_collada_rotate_rejects_a_zero_length_axis(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_body0"><rotate>0 0 0 90</rotate></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        with self.assertRaisesRegex(ValueError, "zero-length axis"):
            _scene_transform(dae, "body0")

    def test_collada_singular_scale_is_rejected(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_chassis1"><scale>1 0 1</scale></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        with self.assertRaisesRegex(ValueError, "chassis1 scene transform is singular"):
            _scene_transform(dae, "chassis1")

    def test_collada_missing_node_matrix_remains_identity(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_body0"><instance_geometry url="#mesh_body0"/></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        self.assertEqual(_scene_transform(dae, "body0"), _IDENTITY_MATRIX)

    def test_scene_frame_is_relative_to_body0_before_jbeam_conversion(self):
        body0 = (1, 0, 0, 10, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        chassis1 = (1, 0, 0, 12, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        body_local = _multiply_matrices(_inverse_affine(body0), chassis1)
        self.assertEqual(_apply_matrix((0, 0, 0), body_local), (2, 0, 0))

    def test_collada_non_affine_matrix_is_rejected(self):
        dae = '''<COLLADA><library_visual_scenes><visual_scene id="Scene">
          <node id="mesh_body0"><matrix>1 0 0 0 0 1 0 0 0 0 1 0 0 0.1 0 1</matrix></node>
        </visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>'''
        with self.assertRaisesRegex(ValueError, "must be affine"):
            _scene_transform(dae, "body0")

    def test_vertical_index_interpolates_a_sloped_floor(self):
        index = VerticalIndex([("floor", ((0, 0, 0), (10, 0, 1), (0, 10, 2)))], cell_cm=10)
        self.assertAlmostEqual(index.hits(2, 3)[0][0], 0.8)

    def test_tunnel_and_seat_material_classes_remain_distinct(self):
        self.assertEqual(_material_kind("material_5_chassis_steel_a12"), "structure")
        self.assertEqual(_material_kind("material_7_m_alcantara_inst1_a12"), "seat_or_upholstery")

    def test_support_grid_requires_both_front_seats_and_rejects_obstructed_bench(self):
        from automation_seed.cabin_audit import support_profile
        row = dict(dx_outward_cm=0, dz_up_cm=1, headroom_min_cm=16,
                   support_gap_cm={"min": -.1, "median": .5},
                   support_coverage=18, centerline_structure_samples=0)
        seat = dict(role="driver_seat", asset_uid="asset", pivot_cm=[30,0,5],
                    support_samples=20, fit_sensitivity=[row])
        other = dict(seat, role="passenger_seat", pivot_cm=[-30,0,5])
        self.assertEqual(support_profile("body",[seat]), [])
        self.assertEqual(support_profile("body",[seat,other])[0]["rows"][0][4], .9)
        bench = dict(seat, role="rear_seat",pivot_cm=[0,-80,5],
                     obstacle_classes={"other_elevated_structure":1})
        self.assertEqual(support_profile("body",[bench]), [])
        bench["obstacle_classes"]["other_elevated_structure"] = 0
        self.assertEqual(support_profile("body",[bench])[0]["role"], "rear_seat")

    def test_fit_search_keeps_unmodified_supported_seat(self):
        floor = VerticalIndex([("floor", ((-80, -20, 0), (80, -20, 0), (80, 20, 0))),
                               ("floor", ((-80, -20, 0), (80, 20, 0), (-80, 20, 0)))])
        samples = [(-30, -10, 1), (-25, 0, 1), (-30, 10, 1)]
        candidates = fit_sensitivity(samples, floor, ((-36, -12, 1), (-24, 12, 70)),
                                     cabin_width_cm=160, headroom_min_cm=30)
        self.assertEqual((candidates[0]["dx_outward_cm"], candidates[0]["dz_up_cm"]), (0.0, 0.0))
        self.assertTrue(candidates[0]["passes_local_contact_checks"])

    def test_fit_search_lowers_floating_seat_to_measured_floor(self):
        floor = VerticalIndex([("floor", ((-80, -20, 0), (80, -20, 0), (80, 20, 0))),
                               ("floor", ((-80, -20, 0), (80, 20, 0), (-80, 20, 0)))])
        samples = [(30, -10, 13), (30, 0, 13), (30, 10, 13)]
        candidates = fit_sensitivity(
            samples, floor, ((24, -12, 13), (36, 12, 73)),
            cabin_width_cm=160, headroom_min_cm=40,
        )
        self.assertEqual((candidates[0]["dx_outward_cm"], candidates[0]["dz_up_cm"]), (0.0, -12.0))
        self.assertEqual(candidates[0]["support_gap_cm"]["median"], 1.0)
        self.assertTrue(candidates[0]["passes_local_contact_checks"])

    def test_fit_search_rejects_reversed_vertical_bounds(self):
        floor = VerticalIndex([])
        with self.assertRaises(ValueError):
            fit_sensitivity([], floor, ((0, 0, 0), (1, 1, 1)),
                            min_vertical_cm=4, max_vertical_cm=-4)


if __name__ == "__main__":
    unittest.main()
