"""Record native exporter side effects without changing the external export directory."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from uuid import uuid4


class ExportGuardError(RuntimeError):
    """The exporter path could not be audited safely."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _state(path: Path) -> dict:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return {"kind": "missing"}
    attributes = getattr(entry, "st_file_attributes", 0)
    if stat.S_ISLNK(entry.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        kind = "link"
    elif stat.S_ISREG(entry.st_mode):
        kind = "file"
    elif stat.S_ISDIR(entry.st_mode):
        kind = "directory"
    else:
        kind = "other"
    return {
        "kind": kind,
        "size": entry.st_size,
        "modified_ns": entry.st_mtime_ns,
        "file_id": [entry.st_dev, entry.st_ino],
    }


def _inventory(folder: Path) -> dict[str, dict]:
    try:
        return {path.name: _state(path) for path in sorted(folder.iterdir())}
    except FileNotFoundError:
        return {}


def _identity(stream) -> list[int]:
    entry = os.fstat(stream.fileno())
    return [entry.st_dev, entry.st_ino]


def _hash_file(path: Path, before: dict, copy=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if _identity(stream) != before["file_id"]:
            raise ExportGuardError(f"File changed identity while being opened: {path}")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            if copy is not None:
                copy.write(chunk)
    if _state(path) != before:
        raise ExportGuardError(f"File changed while it was being read: {path}")
    return digest.hexdigest()


def _capture(path: Path, backup: Path | None = None) -> dict:
    state = _state(path)
    if state["kind"] != "file":
        return state
    try:
        if backup is None:
            return {**state, "sha256": _hash_file(path, state), "content_readable": True}
        with backup.open("xb") as copy:
            digest = _hash_file(path, state, copy)
            copy.flush()
            os.fsync(copy.fileno())
        return {**state, "sha256": digest, "backup": f"backups/{backup.name}",
                "content_readable": True}
    except PermissionError:
        # Windows applications may keep their log open without FILE_SHARE_READ.
        # Preserve its filesystem identity and timestamps in the audit, then
        # compare those values after export. Never alter the locked source.
        if backup is not None:
            backup.unlink(missing_ok=True)
        return {**state, "content_readable": False}


def _json(path: Path, data: dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".audit-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _diff(before: dict, after: dict) -> dict:
    changed = {}
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, {"kind": "missing"}), after.get(key, {"kind": "missing"})
        core = ("kind", "size", "modified_ns", "file_id")
        same_state = all(old.get(field) == new.get(field) for field in core)
        same_digest = "sha256" not in old or "sha256" not in new or old["sha256"] == new["sha256"]
        if same_state and same_digest:
            continue
        if old["kind"] == "missing":
            change = "created"
        elif new["kind"] == "missing":
            change = "removed"
        else:
            change = "modified"
        changed[key] = {"change": change, "before": old, "after": new}
    return changed


class ExportGuard:
    def __init__(self, audit_dir: Path, before: dict):
        self.audit_dir = audit_dir
        self.target = Path(before["target"])
        self.before = before

    @classmethod
    def load(cls, audit_dir: Path) -> "ExportGuard":
        directory = Path(audit_dir).resolve()
        try:
            before = json.loads((directory / "before.json").read_text("utf-8"))
            if before["schema"] != 1 or not Path(before["target"]).is_absolute():
                raise ValueError("unsupported audit manifest")
            if not Path(before["resolved_mods"]).is_absolute():
                raise ValueError("missing resolved export directory")
            target_keys = before["collision_paths"]
            if str(before["target"]) not in target_keys or not all(
                key in before["tracked"] for key in target_keys
            ):
                raise ValueError("incomplete audit manifest")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ExportGuardError(f"Cannot read exporter audit baseline in {directory}: {exc}") from exc
        return cls(directory, before)

    @property
    def baseline_absent(self) -> bool:
        """Whether all output collision paths were absent before export."""
        return all(
            self.before["tracked"][path]["kind"] == "missing"
            for path in self.before["collision_paths"]
        )

    def require_clear(self) -> None:
        """Check the baseline and current state immediately before clicking Export."""
        if self.target.parent.resolve() != Path(self.before["resolved_mods"]):
            raise ExportGuardError("The external mods directory changed after preflight.")
        for path in self.before["collision_paths"]:
            if self.before["tracked"][path]["kind"] != "missing":
                raise ExportGuardError(
                    f"An export path existed before this job: {path}. See {self.audit_dir}."
                )
            if _state(Path(path))["kind"] != "missing":
                raise ExportGuardError(f"An export path appeared after preflight: {path}.")

    def finish(self) -> dict:
        """Record changes since preflight, including failure and interruption observations."""
        observed = {}
        for name in self.before["tracked"]:
            path = Path(name)
            try:
                observed[name] = _capture(path)
            except (OSError, ExportGuardError) as exc:
                observed[name] = {"kind": "unreadable", "error": str(exc)}
        result = {
            "schema": 1,
            "target": str(self.target),
            "resolved_mods": str(self.target.parent.resolve()),
            "observed_at": _now(),
            "tracked_changes": _diff(self.before["tracked"], observed),
            "unreadable_paths": sorted(name for name in self.before["tracked"]
                                        if self.before["tracked"][name].get("content_readable") is False
                                        or observed[name].get("content_readable") is False
                                        or observed[name].get("kind") == "unreadable"),
            "mods_changes": _diff(self.before["mods_entries"], _inventory(self.target.parent)),
        }
        path = self.audit_dir / f"after-{uuid4().hex}.json"
        _json(path, result)
        return {**result, "manifest": str(path)}

    def copy_created_to(
        self, destination: Path, *, expected_sha256: str | None = None
    ) -> Path:
        """Copy a new export to an unused local destination, preserving the original."""
        if not self.baseline_absent:
            raise ExportGuardError("The original export paths were occupied before preflight.")
        if self.target.parent.resolve() != Path(self.before["resolved_mods"]):
            raise ExportGuardError("The external mods directory changed after preflight.")
        destination = Path(destination).absolute()
        if destination.resolve().is_relative_to(self.target.parent.resolve()):
            raise ExportGuardError("The preserved copy must be outside the external mods directory.")
        if destination.resolve() in (Path(path).resolve() for path in self.before["tracked"]):
            raise ExportGuardError("The preserved copy must be separate from all audited paths.")
        state = _state(self.target)
        if state["kind"] != "file":
            raise ExportGuardError(f"No regular exporter output to preserve: {self.target}")
        staged = None
        try:
            with NamedTemporaryFile(dir=destination.parent, prefix=".export-", delete=False) as stream:
                staged = Path(stream.name)
                sha256 = _hash_file(self.target, state, stream)
                if expected_sha256 is not None and sha256 != expected_sha256:
                    raise ExportGuardError("Exporter output changed since verification.")
                stream.flush()
                os.fsync(stream.fileno())
            # A sibling hard link publishes a complete copy without replacing an existing file.
            os.link(staged, destination)
        except FileExistsError as exc:
            raise ExportGuardError(f"Preserved copy already exists: {destination}") from exc
        except OSError as exc:
            raise ExportGuardError(f"Cannot preserve exporter output at {destination}: {exc}") from exc
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
        return destination


def begin_export_guard(
    expected_zip: Path, audit_dir: Path, *, tracked_paths: tuple[Path, ...] = ()
) -> ExportGuard:
    """Back up audited files and record a durable baseline before native export."""
    target = Path(expected_zip).absolute()
    if target.suffix.lower() != ".zip":
        raise ExportGuardError("Expected exporter output must be a ZIP path.")
    directory = Path(audit_dir).resolve()
    mods = target.parent.resolve()
    if directory.is_relative_to(mods):
        raise ExportGuardError("Export audit storage must be outside the external mods directory.")
    try:
        directory.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise ExportGuardError(f"An export audit already exists: {directory}") from exc
    except OSError as exc:
        raise ExportGuardError(f"Cannot create exporter audit in {directory}: {exc}") from exc
    backups = directory / "backups"
    backups.mkdir()
    collision_paths = (target, target.with_suffix(".tmp"), target.with_suffix(".zip.tmp"))
    profile = target.parent.parent
    tracked = dict.fromkeys((
        *collision_paths,
        target.parent / "db.json",
        profile / "beamng.log",
        profile / "beamng-launcher.log",
        profile / "settings/game-settings.json",
        profile / "settings/settings.json",
        *(Path(path).absolute() for path in tracked_paths),
    ))
    try:
        before = {
            "schema": 1,
            "prepared_at": _now(),
            "target": str(target),
            "resolved_mods": str(mods),
            "collision_paths": [str(path) for path in collision_paths],
            "mods_entries": _inventory(target.parent),
            "tracked": {
                str(path): _capture(path, backups / f"{index:02}.backup")
                for index, path in enumerate(tracked, 1)
            },
        }
        _json(directory / "before.json", before)
    except OSError as exc:
        raise ExportGuardError(f"Cannot capture exporter audit baseline in {directory}: {exc}") from exc
    return ExportGuard(directory, before)
