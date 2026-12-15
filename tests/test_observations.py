import json
from pathlib import Path
import tempfile
import unittest

from automation_seed.observations import (
    CompatibilitySnapshot,
    ObservationError,
    load_compatibility_snapshot,
    write_observation,
)


class CompatibilityObservationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.snapshot = CompatibilitySnapshot.create(
            automation_build="25030173",
            catalog_fingerprint="a" * 64,
            rules={"front": {"camber": 0}},
        )

    def write_snapshot(self, value):
        path = self.root / "snapshot.json"
        path.write_text(json.dumps(value, indent=2), encoding="utf-8")
        return path

    def test_load_validates_build_catalog_and_fingerprint(self):
        path = self.write_snapshot(self.snapshot.to_dict())
        result = load_compatibility_snapshot(
            path, automation_build="25030173", catalog_fingerprint="a" * 64,
        )
        self.assertEqual(result, self.snapshot)
        with self.assertRaisesRegex(ObservationError, "another Automation build"):
            load_compatibility_snapshot(path, automation_build="other")
        with self.assertRaisesRegex(ObservationError, "another asset catalog"):
            load_compatibility_snapshot(path, catalog_fingerprint="b" * 64)

    def test_mutating_exported_rules_does_not_change_the_snapshot(self):
        copied = self.snapshot.to_dict()
        copied["rules"]["front"]["camber"] = 3
        with self.assertRaisesRegex(ObservationError, "fingerprint mismatch"):
            load_compatibility_snapshot(self.write_snapshot(copied))
        self.assertEqual(self.snapshot.to_dict()["rules"]["front"]["camber"], 0)

    def test_rejects_new_schema_and_duplicate_keys(self):
        value = {**self.snapshot.to_dict(), "schema_version": 2}
        path = self.write_snapshot(value)
        with self.assertRaisesRegex(ObservationError, "schema version"):
            load_compatibility_snapshot(path)
        path.write_text('{"schema_version":1,"schema_version":2}', encoding="utf-8")
        with self.assertRaisesRegex(ObservationError, "Repeated JSON property"):
            load_compatibility_snapshot(path)

    def test_records_are_separate_fingerprinted_and_idempotent(self):
        args = {
            "snapshot": self.snapshot,
            "source": "automation",
            "case_id": "../native trial",
            "evidence": {"z": 2, "a": "retained"},
        }
        records = self.root / "observations"
        automation = write_observation(records, **args)
        mtime = automation.stat().st_mtime_ns
        self.assertEqual(write_observation(records, **args), automation)
        self.assertEqual(automation.stat().st_mtime_ns, mtime)
        sqlite = write_observation(records, **{**args, "source": "sqlite"})
        self.assertNotEqual(sqlite, automation)
        result = json.loads(automation.read_text("utf-8"))
        self.assertEqual(automation.name, f"automation-{result['fingerprint']}.json")
        self.assertEqual(result["snapshot_fingerprint"], self.snapshot.fingerprint)
        self.assertEqual(result["case_id"], "../native trial")
        self.assertEqual(self.snapshot.to_dict()["rules"], {"front": {"camber": 0}})

    def test_writers_preserve_a_different_existing_record(self):
        args = {"snapshot": self.snapshot, "source": "sqlite", "case_id": "id", "evidence": {}}
        record = write_observation(self.root, **args)
        record.write_bytes(b"collision")
        with self.assertRaisesRegex(ObservationError, "incompatible record"):
            write_observation(self.root, **args)
        self.assertEqual(record.read_bytes(), b"collision")
        self.assertEqual(list(self.root.glob(".observation-*")), [])

    def test_rejects_nonfinite_values(self):
        with self.assertRaisesRegex(ObservationError, "Invalid JSON data"):
            write_observation(
                self.root, snapshot=self.snapshot, source="sqlite", case_id="id",
                evidence={"boost": float("nan")},
            )
