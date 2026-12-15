import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from automation_seed.exporter_guard import ExportGuard, ExportGuardError, begin_export_guard


class ExporterGuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.mods = self.workspace / "external" / "mods"
        self.mods.mkdir(parents=True)
        self.target = self.mods / "camso_car.zip"
        self.audit = self.workspace / "job" / "export-audit"

    def test_backups_and_reports_diffs_without_altering_external_files(self):
        db = self.mods / "db.json"
        db.write_bytes(b'{"before":true}')
        settings = self.workspace / "external" / "prefs.ini"
        settings.write_bytes(b"before-settings")
        other = self.mods / "untouched.zip"
        other.write_bytes(b"vanilla-mod")
        guard = begin_export_guard(self.target, self.audit, tracked_paths=(settings,))
        guard.require_clear()
        self.assertTrue(guard.baseline_absent)

        baseline = json.loads((self.audit / "before.json").read_text("utf-8"))
        db_backup = baseline["tracked"][str(db)]["backup"]
        self.assertEqual((self.audit / db_backup).read_bytes(), b'{"before":true}')
        self.assertEqual(
            baseline["tracked"][str(db)]["sha256"],
            hashlib.sha256(b'{"before":true}').hexdigest(),
        )
        self.assertNotIn("sha256", baseline["mods_entries"]["untouched.zip"])

        self.target.write_bytes(b"native-export")
        db.write_bytes(b'{"after":true}')
        settings.write_bytes(b"after-settings")
        report = guard.finish()
        self.assertEqual(report["mods_changes"]["camso_car.zip"]["change"], "created")
        self.assertEqual(report["tracked_changes"][str(db)]["change"], "modified")
        self.assertEqual(report["tracked_changes"][str(settings)]["change"], "modified")
        self.assertNotIn("untouched.zip", report["mods_changes"])
        self.assertTrue(Path(report["manifest"]).is_file())
        self.assertEqual(db.read_bytes(), b'{"after":true}')
        self.assertEqual(settings.read_bytes(), b"after-settings")
        self.assertEqual(other.read_bytes(), b"vanilla-mod")

    def test_preexisting_zip_is_backed_up_and_cannot_be_treated_as_new(self):
        self.target.write_bytes(b"user-mod")
        guard = begin_export_guard(self.target, self.audit)
        self.assertFalse(guard.baseline_absent)
        with self.assertRaisesRegex(ExportGuardError, "existed before"):
            guard.require_clear()
        with self.assertRaisesRegex(ExportGuardError, "occupied"):
            guard.copy_created_to(self.audit.parent / "copy.zip")
        backup = guard.before["tracked"][str(self.target)]["backup"]
        self.assertEqual((self.audit / backup).read_bytes(), b"user-mod")
        self.assertEqual(self.target.read_bytes(), b"user-mod")

    def test_intervening_tmp_blocks_the_export_click(self):
        guard = begin_export_guard(self.target, self.audit)
        self.target.with_suffix(".zip.tmp").write_bytes(b"other-export")
        with self.assertRaisesRegex(ExportGuardError, "appeared after preflight"):
            guard.require_clear()

    def test_resume_copies_newly_created_zip_with_digest_and_leaves_source(self):
        begin_export_guard(self.target, self.audit).require_clear()
        self.target.write_bytes(b"native-export")
        guard = ExportGuard.load(self.audit)
        destination = self.audit.parent / "copy.zip"
        sha256 = hashlib.sha256(b"native-export").hexdigest()
        self.assertEqual(guard.copy_created_to(destination, expected_sha256=sha256), destination)
        self.assertEqual(destination.read_bytes(), b"native-export")
        self.assertEqual(self.target.read_bytes(), b"native-export")
        with self.assertRaisesRegex(ExportGuardError, "already exists"):
            guard.copy_created_to(destination)
        self.assertEqual(destination.read_bytes(), b"native-export")

    def test_audit_can_observe_multiple_times_and_keeps_the_original_baseline(self):
        guard = begin_export_guard(self.target, self.audit)
        before = (self.audit / "before.json").read_bytes()
        self.target.write_bytes(b"native-export")
        first = guard.finish()
        self.target.unlink()
        second = guard.finish()
        self.assertNotEqual(first["manifest"], second["manifest"])
        self.assertTrue(Path(first["manifest"]).is_file())
        self.assertNotIn("camso_car.zip", second["mods_changes"])
        self.assertEqual((self.audit / "before.json").read_bytes(), before)

    def test_mismatched_digest_leaves_no_local_output_or_source_change(self):
        guard = begin_export_guard(self.target, self.audit)
        self.target.write_bytes(b"changed")
        destination = self.audit.parent / "copy.zip"
        with self.assertRaisesRegex(ExportGuardError, "changed since verification"):
            guard.copy_created_to(destination, expected_sha256="0" * 64)
        self.assertFalse(destination.exists())
        self.assertEqual(self.target.read_bytes(), b"changed")
        self.assertEqual(list(self.audit.parent.glob(".export-*")), [])

    def test_auditing_refuses_real_mods_path_and_duplicate_baselines(self):
        with self.assertRaisesRegex(ExportGuardError, "outside"):
            begin_export_guard(self.target, self.mods / "audit")
        begin_export_guard(self.target, self.audit)
        with self.assertRaisesRegex(ExportGuardError, "already exists"):
            begin_export_guard(self.target, self.audit)

    def test_locked_log_falls_back_to_metadata_without_changing_the_source(self):
        locked = self.workspace / "locked.log"
        locked.write_bytes(b"application holds this log")
        with patch("automation_seed.exporter_guard._hash_file", side_effect=PermissionError("sharing denied")):
            guard = begin_export_guard(self.target, self.audit, tracked_paths=(locked,))
        record = guard.before["tracked"][str(locked)]
        self.assertEqual(record["kind"], "file")
        self.assertFalse(record["content_readable"])
        self.assertNotIn("backup", record)
        report = guard.finish()
        self.assertEqual(report["tracked_changes"], {})
        self.assertEqual(report["unreadable_paths"], [str(locked)])
        self.assertEqual(locked.read_bytes(), b"application holds this log")
