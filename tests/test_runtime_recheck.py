import hashlib
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from automation_seed.beam_runtime import BeamRuntimeReport
from automation_seed.beam_validation import BeamExportReport
from automation_seed.jobs import JobError, JobService


class RuntimeRecheckTests(TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.service = JobService(Path(root.name))
        self.addCleanup(self.service.pool.shutdown)
        self.uid = str(uuid4())
        folder = self.service.jobs / self.uid
        folder.mkdir()
        self.zip = folder / "vehicle.zip"
        self.zip.write_bytes(b"previous export")
        self.digest = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.static = BeamExportReport(True, "myst_car", self.digest, 12)
        self.service._write(folder, dict(
            job_id=self.uid, status="complete", phase="validated", label="Myst", seed="checked",
            zip_validation=self.static.to_dict(), export_requested=True, design={},
            stages=dict(native_export=True, static_validation=True),
            runtime_validation=dict(status="available_opt_in", validated=False),
        ))
        static = patch("automation_seed.jobs.validate_beamng_export", return_value=self.static)
        self.static_check = static.start()
        self.addCleanup(static.stop)

    def result(self, passed):
        return BeamRuntimeReport(
            True, True, passed, "passed" if passed else "failed", "myst_car", str(self.zip),
            static_report=self.static.to_dict(), checks={"engine_startup": passed},
            telemetry={"max_displacement_m": 45 if passed else 0},
            failure_reasons=() if passed else ("engine did not start",),
        )

    @patch("automation_seed.jobs.validate_beamng_runtime")
    def test_failure_then_success_survives_reopen_and_static_recheck(self, run):
        run.side_effect = [self.result(False), self.result(True)]
        self.service.validate(self.uid, runtime=True)
        first = self.service.report(self.uid, reveal=True)
        self.assertEqual(first["runtime_validation_status"], "failed")
        self.assertEqual(first["runtime_validation"]["failure_reasons"], ["engine did not start"])
        self.service.validate(self.uid, runtime=True)
        self.service.validate(self.uid)
        reopened = JobService(self.service.workspace)
        self.addCleanup(reopened.pool.shutdown)
        final = reopened.report(self.uid, reveal=True)
        self.assertEqual(final["phase"], "runtime_validated")
        self.assertEqual(final["runtime_validation_status"], "passed")
        self.assertTrue(final["stages"]["runtime_validation"])
        self.assertEqual(final["runtime_validation"]["attempt"], 2)
        self.assertEqual(final["runtime_validation"]["zip_sha256"], self.digest)
        self.assertEqual(final["runtime_validation"]["telemetry"]["max_displacement_m"], 45)
        self.assertNotIn("runtime_validation", reopened.report(self.uid))
        self.assertEqual(run.call_count, 2)

    @patch("automation_seed.jobs.validate_beamng_runtime")
    def test_replaced_zip_cannot_gain_verification(self, run):
        self.static_check.return_value = BeamExportReport(True, "myst_car", "c"*64, 12)
        with self.assertRaises(JobError):
            self.service.validate(self.uid, runtime=True)
        run.assert_not_called()
        self.static_check.return_value = self.static
        run.return_value = self.result(True)
        self.zip.write_bytes(b"changed during playback")
        with self.assertRaises(JobError):
            self.service.validate(self.uid, runtime=True)
        self.assertEqual(self.service.status(self.uid)["runtime_validation_status"], "available_opt_in")
