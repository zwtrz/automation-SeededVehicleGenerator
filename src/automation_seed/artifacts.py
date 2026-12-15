"""Publish the final, validated job archive without touching the raw export."""

from __future__ import annotations

from .naming import zip_name
import hashlib
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from zipfile import BadZipFile, ZipFile

if TYPE_CHECKING:
    from .jobs import JobService


def beamng_user_folder() -> Path | None:
    """BeamNG's Windows rule from https://documentation.beamng.com/support/version/."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    base = Path(local) / "BeamNG"
    try:
        lines = (base / "BeamNG.drive.ini").read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except (OSError, UnicodeError):
        return None
    paths = set()
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip().casefold() == "userfolder":
            paths.add(value.strip().strip('"'))
    if len(paths) > 1:
        return None
    path = base / (next(iter(paths), "") or "BeamNG.drive/current")
    return path.resolve() if path.is_dir() else None


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _publish(source: Path, target: Path, expected: str, replace_digest: str | None) -> dict:
    if target.suffix.lower() != ".zip":
        raise ValueError("Choose a ZIP filename ending in .zip.")
    if target.is_symlink():
        raise ValueError("Choose a regular file instead of a symbolic link.")
    if target.exists():
        existing = _digest(target)
        if existing == expected:
            return {"path": target, "duplicate": True}
        if existing != replace_digest:
            return {"path": target, "conflict": existing}
    elif replace_digest:
        raise ValueError("Destination changed. Please try again.")

    with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as temp:
        staged = Path(temp.name)
    try:
        shutil.copyfile(source, staged)
        if _digest(staged) != expected:
            raise ValueError("Copy failed verification. The destination was left untouched.")
        if replace_digest:
            if _digest(target) != replace_digest:
                raise ValueError("Destination changed. Please try again.")
            os.replace(staged, target)
        elif os.name == "nt":
            os.rename(staged, target)  # Windows refuses to replace an existing file.
        else:
            os.link(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    if _digest(target) != expected:
        raise ValueError("The destination ZIP failed verification.")
    return {"path": target, "duplicate": False}


class JobArtifacts:
    def __init__(self, service: JobService):
        self.service = service

    def _final(self, job_id: str, *, automatic: bool = False) -> tuple[Path, str, str]:
        directory, job = self.service._read(job_id)
        source = self.service._candidate_dir(directory, job) / "vehicle.zip"
        validation = job.get("zip_validation") or {}
        digest = validation.get("sha256")
        if (job["status"] != "complete" or not validation.get("valid") or not digest
                or not source.is_file() or _digest(source) != digest):
            raise ValueError("A completed export with an unchanged, validated ZIP is required.")
        runtime = job.get("runtime_validation") or {}
        if automatic and job.get("runtime_validation_requested") and (
            not runtime.get("validated") or runtime.get("zip_sha256") != digest
        ):
            raise ValueError("Automatic installation skipped. BeamNG verification is incomplete.")
        return source, digest, validation["model"]

    def save(self, job_id: str, target: Path, *, replace_digest: str | None = None) -> dict:
        source, digest, _ = self._final(job_id)
        if target.resolve().is_relative_to(self.service.workspace.resolve() / "jobs"):
            raise ValueError("Choose a destination outside the job archives.")
        return _publish(source, target, digest, replace_digest)

    def install(self, job_id: str, folder: Path | None = None, *,
                automatic: bool = False, replace_digest: str | None = None) -> dict:
        source, digest, model = self._final(job_id, automatic=automatic)
        folder = folder or beamng_user_folder()
        if not folder or not folder.is_dir():
            return {"choose_folder": True}
        if folder.name.lower() == "mods":
            folder = folder.parent
        mods = (folder / "mods").resolve()
        if (mods.is_relative_to(self.service.workspace.resolve())
                or any((p / "BeamNG.drive.exe").exists() for p in (mods, *mods.parents))
                or ((folder / "current").is_dir() and not mods.exists())):
            raise ValueError("Select the normal user folder from BeamNG Launcher → Manage User Folder.")
        mods.mkdir(exist_ok=True)
        job = self.service._read(job_id)[1]
        target = mods / (zip_name(job["seed"]) if "seed" in job else f"automation_seed_{digest[:20]}.zip")
        size = source.stat().st_size
        for candidate in mods.glob("*.zip"):
            if (candidate.is_file() and candidate.stat().st_size == size
                    and _digest(candidate) == digest):
                return {"path": candidate, "duplicate": True}
        if target.exists():
            try:
                with ZipFile(target) as archive:
                    models = {name.split("/")[1] for name in archive.namelist()
                              if name.startswith("vehicles/") and name.count("/") >= 2}
            except BadZipFile:
                models = set()
            if models != {model} and "seed" in job:
                target = target.with_name(f"{target.stem}_{digest[:12]}.zip")
                if target.exists():
                    raise ValueError("The alternate mod filename is already occupied.")
            elif models != {model}:
                raise ValueError("Another file occupies the mod destination. Move it before installing.")
        return _publish(source, target, digest, replace_digest)
