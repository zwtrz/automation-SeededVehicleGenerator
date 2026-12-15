import math
import unittest

from automation_seed.dial import SPEED_DEG_PER_MPS, TACH_DEG_PER_RPM, dial


class DialTests(unittest.TestCase):
    def test_geometry(self):
        for tach in (False, True):
            mesh = dial("sport", 2, tach)
            self.assertEqual(mesh, dial("sport", 2, tach))
            self.assertEqual(set(mesh), {"face", "marks", "needle"})
            for vertices in mesh.values():
                self.assertEqual(len(vertices) % 3, 0)
                self.assertLessEqual(max(math.hypot(x, y) for x, y, z in vertices), .067001)
                for a, b, c in zip(vertices[::3], vertices[1::3], vertices[2::3]):
                    self.assertGreater((b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]), 0)
            self.assertGreater(min(z for x, y, z in mesh["needle"]), max(z for x, y, z in mesh["marks"]))

    def test_needle_scale(self):
        for tach, signal, multiplier in ((False, 240 / 3.6, SPEED_DEG_PER_MPS),
                                         (True, 12000, TACH_DEG_PER_RPM)):
            x, y, _ = dial("classic", 0, tach)["needle"][0]
            start = math.degrees(math.atan2(x, y))
            self.assertAlmostEqual(start, -120)
            self.assertAlmostEqual(start + signal * multiplier / 2, 0)
            self.assertAlmostEqual(start + signal * multiplier, 120)
