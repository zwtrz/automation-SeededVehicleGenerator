from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from automation_seed.jobs import JobService
from automation_seed.native import NativeInterrupted, _Window


class NativeQueueTests(unittest.TestCase):
    def test_offline_candidate_gets_hash_pinned_resume_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = JobService(Path(tmp))
            job_id = str(uuid4())
            directory = service._dir(job_id)
            directory.mkdir()
            payload = b"same-candidate-car"
            (directory / "vehicle.car").write_bytes(payload)
            job = {
                "job_id": job_id,
                "status": "complete",
                "phase": "serialized",
                "export_requested": False,
                "generation_profile": "baseline",
                "candidate_index": 0,
                "fingerprint": "candidate-fingerprint",
                "stages": {"serialized": True},
            }
            service._write(directory, job)

            handoff = json.loads((directory / "native-work.json").read_text("utf-8"))
            self.assertEqual(handoff["state"], "ready_for_native")
            self.assertEqual(handoff["candidate_fingerprint"], "candidate-fingerprint")
            self.assertEqual(handoff["car_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertTrue(handoff["resume"].get("command") or handoff["resume"].get("application_action"))

            queue = service.native_queue()
            self.assertFalse(queue["queue_started_games"])
            self.assertFalse(queue["queue_changed_foreground"])
            self.assertEqual([item["job_id"] for item in queue["items"]], [job_id])

            service._write(directory, job, status="running", export_requested=True,
                           phase="awaiting_desktop")
            handoff = json.loads((directory / "native-work.json").read_text("utf-8"))
            self.assertEqual(handoff["state"], "awaiting_desktop")

            (directory / "vehicle.car").write_bytes(b"changed")
            self.assertEqual(service.native_queue()["items"][0]["state"], "candidate_changed")
            from automation_seed.jobs import JobError
            with self.assertRaisesRegex(JobError, "Queued .car changed"):
                service.resume(job_id, export=True)
            service.pool.shutdown(wait=True)


class ForegroundWaitTests(unittest.TestCase):
    def test_waits_for_user_focus_without_activating_window(self):
        values = iter((10, 42))
        window = object.__new__(_Window)
        window.hwnd = 42
        window.gui = SimpleNamespace(GetForegroundWindow=lambda: next(values))
        window.cancel = lambda: False
        asyncio.run(window.await_foreground(timeout=1.0))

    def test_focus_loss_precedes_escape_in_another_application(self):
        window = object.__new__(_Window)
        window.hwnd = 42
        window.gui = SimpleNamespace(GetForegroundWindow=lambda: 99)
        window.api = Mock()
        window.cancel = Mock(return_value=False)
        with self.assertRaisesRegex(NativeInterrupted, "lost focus"):
            window.guard()
        window.api.GetAsyncKeyState.assert_not_called()
        window.cancel.assert_not_called()

    def test_timeout_pauses_without_sending_input(self):
        window = object.__new__(_Window)
        window.hwnd = 42
        window.gui = SimpleNamespace(GetForegroundWindow=lambda: 10)
        window.cancel = Mock(return_value=False)
        with self.assertRaisesRegex(NativeInterrupted, "queued"):
            asyncio.run(window.await_foreground(timeout=0.0))
        window.cancel.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
