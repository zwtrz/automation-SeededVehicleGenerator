import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from automation_seed.artifacts import JobArtifacts, beamng_user_folder


class ArtifactTests(unittest.TestCase):
    def test_seed_names_and_install_collisions(self):
        import json
        from automation_seed.naming import name_export, zip_name

        self.assertEqual(zip_name("chopped wagon 92"), "chopped_wagon_92.zip")
        self.assertEqual(zip_name("../CON"), "_CON.zip")
        self.assertEqual(zip_name(""), "Untitled.zip")
        self.assertLess(len(zip_name("🚥" * 200).encode("utf-16-le")), 160)
        installed = []
        for i, seed in enumerate(("São Paulo!", "São Paulo!", "São/Paulo!", "a\x00b")):
            raw = self.root / "raw.zip"
            model = f"myst{i}"
            with ZipFile(raw, "w") as z:
                z.writestr(f"vehicles/{model}/info.json", "{}")
                z.writestr(f"vehicles/{model}/info_a.json", "{}")
            self.source.unlink()
            name_export(raw, self.source, model, seed, f"playable-v{2 + i % 2}")
            with ZipFile(self.source) as z:
                self.assertEqual(
                    json.loads(z.read(f"mod_info/{model}/info.json"))["seed"], seed
                )
                if i < 3:
                    self.assertEqual(
                        json.loads(z.read(f"vehicles/{model}/info_a.json"))[
                            "Configuration"
                        ],
                        seed,
                    )
            self.job["seed"] = seed
            self.job["zip_validation"].update(
                model=model, sha256=hashlib.sha256(self.source.read_bytes()).hexdigest()
            )
            installed.append(self.artifacts.install("job", self.profile)["path"])
            self.assertTrue(self.artifacts.install("job", self.profile)["duplicate"])
        self.assertEqual(len(set(installed)), 4)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = self.root / "normal"
        self.profile.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.source = self.workspace / "vehicle.zip"
        with ZipFile(self.source, "w") as archive:
            archive.writestr("vehicles/example/info.json", "{}")
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.job = {
            "status": "complete",
            "zip_validation": {
                "valid": True,
                "sha256": self.digest,
                "model": "example",
            },
        }
        service = Mock(workspace=self.workspace)
        service._read.return_value = (self.workspace, self.job)
        service._candidate_dir.return_value = self.workspace
        self.artifacts = JobArtifacts(service)

    def test_default_custom_and_ambiguous_user_folder(self):
        base = self.root / "BeamNG"
        ini = base / "BeamNG.drive.ini"
        default = base / "BeamNG.drive/current"
        default.mkdir(parents=True)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            self.assertEqual(beamng_user_folder(), default.resolve())
            for name in ("", "../normal", str(self.profile)):
                ini.write_text("userFolder = " + name, encoding="utf-8-sig")
                self.assertEqual(
                    beamng_user_folder(), (self.profile if name else default).resolve()
                )
            ini.write_text("userFolder = a\nuserFolder = b")
            self.assertIsNone(beamng_user_folder())

    def test_save_conflict_confirmation_and_hash_check(self):
        target = self.root / "car.zip"
        target.write_bytes(b"old")
        result = self.artifacts.save("job", target)
        self.assertEqual(target.read_bytes(), b"old")
        self.artifacts.save("job", target, replace_digest=result["conflict"])
        self.assertEqual(target.read_bytes(), self.source.read_bytes())
        self.source.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.artifacts.save("job", target)

    def test_install_duplicate_renamed_and_unrelated_file(self):
        target = self.artifacts.install("job", self.profile)["path"]
        self.assertEqual(target.parent, self.profile.resolve() / "mods")
        self.assertEqual(target.read_bytes(), self.source.read_bytes())
        self.assertTrue(self.artifacts.install("job", self.profile)["duplicate"])
        other = target.rename(target.with_name("renamed.zip"))
        self.assertEqual(self.artifacts.install("job", self.profile)["path"], other)
        other.unlink()
        target.write_bytes(b"another mod")
        with self.assertRaises(ValueError):
            self.artifacts.install("job", self.profile)
        self.assertEqual(target.read_bytes(), b"another mod")

    def test_replacement_consent_bound_to_existing_bytes(self):
        target = self.artifacts.install("job", self.profile)["path"]
        with ZipFile(target, "a") as archive:
            archive.writestr("vehicles/example/test", "test")
        result = self.artifacts.install("job", self.profile)
        self.assertNotEqual(target.read_bytes(), self.source.read_bytes())
        self.artifacts.install("job", self.profile, replace_digest=result["conflict"])
        self.assertEqual(target.read_bytes(), self.source.read_bytes())

    def test_reject_isolated_installation_game_and_incomplete_jobs(self):
        with self.assertRaises(ValueError):
            self.artifacts.install("job", self.workspace)
        (self.profile / "BeamNG.drive.exe").touch()
        with self.assertRaises(ValueError):
            self.artifacts.install("job", self.profile)
        (self.profile / "BeamNG.drive.exe").unlink()
        for state in ("failed", "paused", "running", "cancelled"):
            self.job["status"] = state
            with self.assertRaises(ValueError):
                self.artifacts.install("job", self.profile)
        self.job.update(status="complete", runtime_validation_requested=True)
        with self.assertRaises(ValueError):
            self.artifacts.install("job", self.profile, automatic=True)
        self.assertFalse((self.profile / "mods").exists())
        self.job.update(
            runtime_validation={"validated": True, "zip_sha256": self.digest}
        )
        self.assertFalse(
            self.artifacts.install("job", self.profile, automatic=True)["duplicate"]
        )
