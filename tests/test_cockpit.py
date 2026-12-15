"""Optional real-archive regression using the existing V2 sedan fixture."""

from pathlib import Path
import json
import tempfile
import unittest
import zipfile

from automation_seed.beam_validation import validate_beamng_export
from automation_seed.cockpit import process
from automation_seed.generator import file_fingerprint


class CockpitArchiveTests(unittest.TestCase):
    def test_real_export_round_trip(self):
        results = Path(".local/playable-v2/live_results.json")
        if not results.exists():
            self.skipTest("Local V2 capture unavailable")
        row = next(
            r
            for r in json.loads(results.read_text("utf8"))["vehicles"]
            if r["slot"] == "sedan"
        )
        source = Path(row["zip_path"])
        if not source.exists():
            self.skipTest("Original sedan unavailable")
        job = json.loads(
            (Path(".local/jobs") / row["job_id"] / "job.json").read_text("utf8")
        )
        fixtures = job["design"]["fixtures"]
        initial = file_fingerprint(source)
        with tempfile.TemporaryDirectory() as tmp:
            one, two = Path(tmp) / "one.zip", Path(tmp) / "two.zip"
            result = process(source, one, fixtures)
            self.assertEqual(7, len(result["props"]))
            self.assertTrue(validate_beamng_export(one).valid)
            process(source, two, fixtures)
            self.assertEqual(file_fingerprint(one), file_fingerprint(two))
            self.assertEqual(initial, file_fingerprint(source))
            with self.assertRaises(ValueError):
                process(one, Path(tmp) / "repeat.zip", fixtures)
            with zipfile.ZipFile(source) as old, zipfile.ZipFile(one) as new:
                changed = [
                    n
                    for n in old.namelist()
                    if old.getinfo(n).CRC != new.getinfo(n).CRC
                ]
                self.assertEqual(len(changed), 2)
                self.assertTrue(
                    all(n.endswith(("_main.jbeam", "_bodymesh.dae")) for n in changed)
                )
