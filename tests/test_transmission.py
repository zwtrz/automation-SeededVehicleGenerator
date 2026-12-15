import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from automation_seed.beam_runtime import drivetrain_issues
from automation_seed.gearing import tune


class GearTests(unittest.TestCase):
    def test_slow_and_single_shift(self):
        self.assertFalse(drivetrain_issues([{"gear": 1}] * 80))
        self.assertFalse(drivetrain_issues([{"actual": n} for n in (1, 0, 2, 0, 3)]))
        self.assertTrue(drivetrain_issues([{"gear": n} for n in (1, 0) * 8]))

    def test_native_automatic_adapters(self):
        from automation_seed.optimizer import optimize, optimize_v2
        base = Path(".local/refinement/gearing")
        if not (base / "auto-stock.json").is_file() or not (base / "dct-stock.json").is_file():
            self.skipTest("Local transmission A/B archives unavailable")
        for name, kind in (("auto", "Automatic"), ("dct", "DCT")):
            report = json.loads((base / f"{name}-stock.json").read_text(encoding="utf-8-sig"))
            with ZipFile(report["zip_path"]) as z:
                model = report["model"]
                with self.assertRaises(ValueError):
                    optimize(z,model)
                patch,audit = optimize_v2(z,model)
                self.assertEqual((patch,audit), optimize_v2(z,model))
                self.assertEqual(audit["architecture"], kind)
                self.assertEqual(len(audit["baseline"]),len(audit["proposed"]))
                self.assertEqual(len(patch),1)
                path, data = next(iter(patch.items()))
                old, new = json.loads(z.read(path)), json.loads(data)
                for key in list(new["vars"]):
                    if key.startswith("$gear_") and key not in old["vars"]:
                        del new["vars"][key]
                self.assertEqual(old,new)

    def test_real_coupe(self):
        root = Path(".local/v3/e")
        if not (root / "morphed_fixtures.zip").exists():
            self.skipTest("Local regression ZIP unavailable")
        old = json.loads((root / "morphed_fixtures-physics.json").read_text())
        self.assertTrue(drivetrain_issues(old["telemetry"]["drive_samples"]))
        with ZipFile(root / "morphed_fixtures.zip") as z:
            changes = tune(z, "myst04b2349ff330_car", "chopped wagon 92")
            self.assertEqual(
                changes, tune(z, "myst04b2349ff330_car", "chopped wagon 92")
            )
            self.assertEqual(
                json.loads(next(iter(changes.values())))["vars"],
                {"$finaldrive_f": 4.4, "$finaldrive_r": 4.4, "$gear_2_686fd": 1.56},
            )
