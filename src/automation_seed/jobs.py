"""Persistent job manifests shared by the desktop, CLI, and MCP server."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, perf_counter, sleep
from typing import Any
from uuid import UUID, uuid4, uuid5

from . import native
from .beam_runtime import LIGHT_VALIDATION_ARGS, RuntimeValidationConfig, launch_beamng_play, validate_beamng_runtime
from .beam_validation import validate_beamng_export
from .camera_postprocess import inspect_exported_camera_and_props, patch_driver_camera_if_needed
from .catalog import load_catalog
from .environment import TESTED_BUILD, discover
from .exporter_guard import ExportGuard, ExportGuardError, begin_export_guard
from .gearing import VERSION as GEARING_VERSION
from .naming import display_name, name_export, zip_name
from .generator import GenerationHooks, file_fingerprint, generate
from .generation_profiles import (
    BASELINE_PROFILE,
    GENERATION_PROFILES,
    PLAYABLE_PROFILE,
    PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE,
    hooks_for_profile,
)
from .styling import ACCESSORY_DENSITIES, ALL_STYLE_OPTIONS

CATALOG = "UE427/AutomationGame/Content/GameData/Camso/tycoon/Competitors.db"
ACTIVE = {"queued", "running"}
PLAYABLE_ATTEMPTS = 4
MAX_PLAYABLE_ATTEMPTS = 8
_PLAYABLE_PROFILES = frozenset({PLAYABLE_PROFILE, PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE})
_STEERING_SIDES = frozenset({"random", "lhd", "rhd"})
_ALLOWED_GENERATION_OPTIONS = frozenset({
    "style_family",
    "accessory_density",
    "interior_enabled",
    "steering_side",
    "morphs_enabled",
    "assembly", "gearing", "input_mode", "composition_revision", "propulsion", "propulsion_revision",
    "animate_steering_wheel",
    "body_shape_revision",
    "physical_branding_revision",
    "exterior_cosmetics_revision",
    "power_tuning_revision",
    "cabin_fit_revision",
    "brand_dna_revision",
    "manufacturer",
    "max_attempts",
})
PAUSABLE_ERRORS = {"busy", "game_closed", "launch_timeout", "profile_unverified"}
BLIND_OFFLINE_NOTE = "Design parameters remain hidden until Reveal is explicitly requested."
BLIND_NATIVE_NOTE = (
    "Design parameters remain hidden in reports and filenames, but native Automation "
    "calculation and export run in a visible foreground window."
)
LOG = logging.getLogger(__name__)


class JobError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _brand_export_stage(patched: Path, design: dict, revision="brand-badge-geometry-v4") -> dict:
    """Add optional marks to the post-cockpit working copy only."""
    from .exterior import process_branding_zip
    branded = patched.with_name("branded.tmp.zip")
    branded.unlink(missing_ok=True)
    try:
        exterior = design.get("fixtures", {}).get("exterior", {})
        result = process_branding_zip(patched, branded, design.get("brand_identity"),
                                      paint=design.get("paint"), revision=revision,
                                      fixtures=exterior.get("placements", ()))
        if result["status"] == "geometry_added_render_pending":
            branded.replace(patched)
            return result
        return {"status": "branding_skipped", "details": result}
    except Exception as exc:
        LOG.exception("Branding skipped, retaining prior export stage")
        return {"status": "branding_skipped", "reason": type(exc).__name__}
    finally:
        branded.unlink(missing_ok=True)


def normalize_generation_options(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize optional Playable generation options."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise JobError("invalid_generation_options", "generation_options must be a JSON object.")
    unknown = sorted(set(raw.keys()) - _ALLOWED_GENERATION_OPTIONS)
    if unknown:
        raise JobError("invalid_generation_options", f"Unknown generation_options keys: {', '.join(unknown)}")
    normalized: dict[str, Any] = {}
    for key, choices in (("composition_revision", ("roles-v1",)),
                         ("propulsion", ("auto", "ice", "ev")),
                         ("propulsion_revision", ("camso-bev-v1",)),
                         ("assembly", ("touring-1", "touring-2")), ("gearing", ("optimized", "realistic", "chaos")),
                         ("input_mode", ("inspired", "inspired-v2", "inspired-v3", "inspired-v4", "inspired-v5")),
                         ("body_shape_revision", ("none", "native-shape-v1", "native-shape-v2", "native-shape-v3", "native-shape-v4", "native-shape-v5", "native-shape-v6", "native-shape-v7")),
                         ("physical_branding_revision", ("none", "brand-badge-geometry-v1", "brand-badge-geometry-v2", "brand-badge-geometry-v3", "brand-badge-geometry-v4", "brand-badge-geometry-v5")),
                         ("exterior_cosmetics_revision", ("legacy", "body-relative-v1", "body-relative-v2", "body-relative-v3", "body-relative-v4", "body-relative-v5")),
                         ("power_tuning_revision", ("baseline", "flow-v1", "flow-v2", "flow-v3", "flow-v4", "flow-v5")),
                         ("cabin_fit_revision", ("joint-v1", "seat-scale-v1", "seat-scale-v2", "split-v1", "split-v2", "split-v3", "split-v4")),
                         ("brand_dna_revision", ("brand-dna-v1", "brand-dna-v2", "brand-dna-v3"))):
        if key in raw:
            if raw[key] not in choices:
                raise JobError("invalid_generation_options", f"Unsupported {key} option")
            normalized[key] = raw[key]
    if "manufacturer" in raw:
        if normalized.get("input_mode") not in {"inspired", "inspired-v2", "inspired-v3", "inspired-v4", "inspired-v5"}:
            raise JobError("invalid_generation_options", "manufacturer is available only in Inspired mode.")
        from .brand_identity import ManufacturerInputError, validate_manufacturer
        try:
            normalized["manufacturer"] = validate_manufacturer(raw["manufacturer"])
        except ManufacturerInputError as exc:
            raise JobError("invalid_generation_options", str(exc)) from exc
        normalized.setdefault("brand_dna_revision", "brand-dna-v3")
    if "style_family" in raw and raw["style_family"] is not None:
        val = str(raw["style_family"]).strip().lower()
        if val not in ALL_STYLE_OPTIONS:
            raise JobError("invalid_generation_options", f"Invalid style_family {raw['style_family']!r}.")
        normalized["style_family"] = val
    if "accessory_density" in raw and raw["accessory_density"] is not None:
        val = str(raw["accessory_density"]).strip().lower()
        if val not in ACCESSORY_DENSITIES:
            raise JobError("invalid_generation_options", f"Invalid accessory_density {raw['accessory_density']!r}.")
        normalized["accessory_density"] = val
    if "steering_side" in raw and raw["steering_side"] is not None:
        val = str(raw["steering_side"]).strip().lower()
        if val not in _STEERING_SIDES:
            raise JobError("invalid_generation_options", f"Invalid steering_side {raw['steering_side']!r}.")
        normalized["steering_side"] = val
    for bool_key in ("interior_enabled", "morphs_enabled", "animate_steering_wheel"):
        if bool_key in raw and raw[bool_key] is not None:
            if type(raw[bool_key]) is not bool:
                raise JobError("invalid_generation_options", f"{bool_key} must be a boolean.")
            normalized[bool_key] = raw[bool_key]
    if "max_attempts" in raw and raw["max_attempts"] is not None:
        ma = raw["max_attempts"]
        if type(ma) is not int or not 1 <= ma <= MAX_PLAYABLE_ATTEMPTS:
            raise JobError("invalid_generation_options", f"max_attempts must be an integer between 1 and {MAX_PLAYABLE_ATTEMPTS}.")
        normalized["max_attempts"] = ma
    return normalized


def workspace_default() -> Path:
    override = os.environ.get("AUTOMATION_SEED_HOME")
    if override:
        return Path(override).resolve()
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file():
        return checkout / ".local"
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AutomationSeed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        stream.write(content)
        temp = Path(stream.name)
    try:
        for attempt in range(8):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                sleep(0.015 + 0.005 * attempt)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _claim(path: Path):
    """Non-blocking process lock. Windows and Unix release it on process exit."""
    with path.open("a+b", buffering=0) as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise JobError("busy", "Another job or application holds the Automation session.") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise JobError("busy", "Another job or application holds the Automation session.") from exc
            yield


@lru_cache(maxsize=4)
def _catalog_cached(path: Path, size: int, modified: int):
    return load_catalog(path)


class JobService:
    def __init__(
        self,
        workspace: Path | None = None,
        *,
        hooks: GenerationHooks | None = None,
        launch_timeout: float = 120.0,
        poll_interval: float = 1.0,
    ):
        self.workspace = (workspace or workspace_default()).resolve()
        self.profile = self.workspace / "automation"
        self.jobs = self.workspace / "jobs"
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.hooks = hooks
        self.launch_timeout = launch_timeout
        self.poll_interval = poll_interval
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="generation")
        self.process_jobs = {}

    def environment(self) -> dict:
        return {**discover(), "workspace": str(self.workspace), "isolated_profile": str(self.profile)}

    def _runtime_availability(self) -> tuple[str, str]:
        if discover()["beamng"]:
            return (
                "available_opt_in",
                "Isolated BeamNG runtime validation is available as an explicit post-export option.",
            )
        return (
            "unavailable_game_absent",
            "BeamNG.drive is not installed locally; only static ZIP validation is available.",
        )

    def capabilities(self) -> dict:
        env = discover()
        installed = env["automation"]
        supported = bool(installed and installed["build_id"] == TESTED_BUILD)
        return {
            "generation": "available" if supported else "unsupported_build",
            "generation_profiles": list(GENERATION_PROFILES) if supported else [],
            "automation_import": "verified_by_live_experiment" if supported else "unavailable",
            "automation_calculation": "verified_by_live_experiment" if supported else "unavailable",
            "automation_export": "verified_by_live_experiment" if supported else "unavailable",
            "automated_native_workflow": "verified_on_build_25030173" if supported else "unavailable",
            "auto_launch_automation": "available" if supported else "unavailable",
            "windows_ocr": native.ocr_available(),
            "static_beamng_validation": "available",
            "beamng_runtime": "available_opt_in" if env["beamng"] else "unavailable_game_absent",
        }

    def game_status(self) -> dict:
        return {**native.game_status(self.profile), "beamng_installed": bool(discover()["beamng"])}

    def _source(self):
        installed = discover()["automation"]
        if not installed or installed["build_id"] != TESTED_BUILD:
            raise JobError("unsupported_build", f"Generation has been verified on Automation build {TESTED_BUILD}.")
        path = Path(installed["path"]) / CATALOG
        if not path.is_file():
            raise JobError("catalog_missing", "The installed competitor catalog is missing.")
        stamp = path.stat()
        return installed["build_id"], _catalog_cached(path, stamp.st_size, stamp.st_mtime_ns)

    def catalog_metrics(self) -> dict:
        _, catalog = self._source()
        return {**catalog.metrics(), "fingerprint": catalog.fingerprint}

    def _dir(self, job_id: str) -> Path:
        try:
            parsed = UUID(job_id)
        except (ValueError, AttributeError, TypeError) as exc:
            raise JobError("invalid_job_id", "Expected a generation job UUID.") from exc
        return self.jobs / str(parsed)

    def _read(self, job_id: str) -> tuple[Path, dict]:
        directory = self._dir(job_id)
        manifest = directory / "job.json"
        for attempt in range(8):
            try:
                data = json.loads(manifest.read_text("utf-8"))
                return directory, data
            except FileNotFoundError as exc:
                raise JobError("job_not_found", "No generation job has that ID.") from exc
            except PermissionError:
                if attempt == 7:
                    raise
                sleep(0.015 + 0.005 * attempt)
        raise JobError("job_not_found", "No generation job has that ID.")

    def _write(self, directory: Path, job: dict, **patch) -> None:
        job.update(patch, updated_at=_now())
        _atomic(directory / "job.json", json.dumps(job, ensure_ascii=True, indent=2).encode())
        self._sync_native_work(directory, job)

    def _sync_native_work(self, directory: Path, job: dict, *, persist=True) -> dict | None:
        """Keep an atomic, hash-pinned handoff beside the current candidate."""
        candidate = self._candidate_dir(directory, job)
        car = candidate / "vehicle.car"
        if not car.is_file():
            return
        digest = hashlib.sha256()
        with car.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        native_archive = candidate / "native.zip"
        archive = candidate / "vehicle.zip"
        stages = job.get("stages", {})
        error = job.get("error") if isinstance(job.get("error"), dict) else {}
        reason = str(error.get("message") or job.get("message") or "")
        if archive.is_file() and stages.get("static_validation") is True:
            state = "native_exported"
        elif job.get("phase") == "awaiting_desktop" or error.get("code") in {
            "game_closed", "profile_unverified", "launch_timeout"
        }:
            state = "awaiting_desktop"
        elif job.get("status") == "paused" and "focus" in reason.casefold():
            state = "paused_focus"
        elif job.get("status") == "running" and job.get("export_requested"):
            state = "native_in_progress"
        elif job.get("status") == "paused" and job.get("export_requested"):
            state = "paused_native"
        else:
            state = "ready_for_native"

        if getattr(sys, "frozen", False):
            resume = {"command": None,
                      "application_action": f"AutomationSeed → Resume job {job['job_id']}"}
        else:
            args = [sys.executable, "-m", "automation_seed.cli", "export", job["job_id"]]
            resume = {"command": subprocess.list2cmdline(args), "arguments": args}
        if job.get("runtime_validation_requested") and resume["command"]:
            resume["arguments"].append("--runtime-validation")
            resume["command"] = subprocess.list2cmdline(resume["arguments"])

        entry = {
            "schema": 1,
            "job_id": job["job_id"],
            "state": state,
            "candidate_fingerprint": job.get("fingerprint"),
            "candidate_attempt": job.get("candidate_index", 0),
            "generation_profile": job.get("generation_profile"),
            "generation_options": job.get("generation_options", {}),
            "catalog_fingerprint": (job.get("design") or {}).get("catalog_fingerprint"),
            "car_path": str(car.resolve()),
            "car_sha256": digest.hexdigest(),
            "car_bytes": car.stat().st_size,
            "required_observation": [
                "Automation build 25030173, isolated profile",
                "Foreground access is required by the current OCR driver",
                "No input is sent until the isolated Automation window is foreground",
            ],
            "automation_profile": str(self.profile),
            "resume": resume,
            "expected_outputs": [str(native_archive.resolve()), str(archive.resolve())],
            "updated_at": job.get("updated_at"),
        }
        if persist:
            _atomic(candidate / "native-work.json",
                    json.dumps(entry, ensure_ascii=True, indent=2).encode("utf-8"))
        return entry

    def native_queue(self) -> dict:
        """List current resumable candidates without launching either game."""
        entries = []
        for path in sorted(self.jobs.glob("*/job.json")):
            try:
                job = json.loads(path.read_text("utf-8"))
                candidate = self._candidate_dir(path.parent, job)
                handoff = candidate / "native-work.json"
                car = candidate / "vehicle.car"
                if not car.is_file():
                    continue
                entry = (json.loads(handoff.read_text("utf-8")) if handoff.is_file()
                         else self._sync_native_work(path.parent, job, persist=False))
                if not entry:
                    continue
                if entry["state"] != "native_exported":
                    if entry["car_sha256"] != hashlib.sha256(car.read_bytes()).hexdigest():
                        entry.update(state="candidate_changed", resume=None)
                    entries.append(entry)
            except (OSError, KeyError, ValueError, TypeError):
                continue
        return {"count": len(entries), "items": entries,
                "queue_started_games": False, "queue_changed_foreground": False}

    @staticmethod
    def _candidate_dir(directory: Path, job: dict) -> Path:
        if job.get("generation_profile") in _PLAYABLE_PROFILES:
            return directory / "attempts" / str(job.get("candidate_index", 0))
        return directory

    @staticmethod
    def _max_attempts(job: dict) -> int:
        opts = job.get("generation_options")
        if isinstance(opts, dict) and isinstance(opts.get("max_attempts"), int):
            return max(1, min(MAX_PLAYABLE_ATTEMPTS, opts["max_attempts"]))
        return PLAYABLE_ATTEMPTS

    def _stage_summary(self, job: dict, status: str) -> dict[str, str]:
        stages = job.get("stages", {})
        phase = job.get("phase", "")
        export_requested = bool(job.get("export_requested"))

        if stages.get("serialized"):
            offline = "complete"
        elif status == "failed":
            offline = "failed"
        elif phase == "generating":
            offline = "running"
        else:
            offline = "pending"

        def native_stage(done_key: str, active_phases: set[str], prior_done: bool) -> str:
            if not export_requested:
                return "not_requested"
            if stages.get(done_key) is True:
                return "complete"
            if status == "paused" and prior_done:
                return "paused"
            if status == "failed" and prior_done:
                return "failed"
            if status == "running" and phase in active_phases:
                return "running"
            return "pending"

        native_import = native_stage("imported", {"launching_automation", "importing"}, offline == "complete")
        native_calc = native_stage("calculated", {"calculating"}, stages.get("imported") is True)
        native_export = native_stage("native_export", {"exporting"}, stages.get("calculated") is True)
        if not export_requested:
            native_completion = export_available = "not_requested"
        elif stages.get("native_completion_verified") is True:
            native_completion = "verified"
            export_available = "available" if stages.get("export_available") is True else "unverified"
        elif stages.get("completion_blocked") is True:
            native_completion = "blocked"
            export_available = "disabled"
        elif stages.get("calculated") is True:
            native_completion = "unverified"
            export_available = "unverified"
        else:
            native_completion = export_available = "pending"

        if not export_requested:
            static_val = "not_requested"
        elif stages.get("static_validation") is True:
            static_val = "passed"
        elif stages.get("static_validation") is False or phase == "validation_failed":
            static_val = "failed"
        elif status == "running" and phase == "validating":
            static_val = "running"
        else:
            static_val = "pending"

        runtime_info = job.get("runtime_validation")
        if job.get("runtime_validation_requested") and phase == "runtime_validating" and status in ACTIVE:
            runtime_val = "running"
        elif isinstance(runtime_info, dict) and isinstance(runtime_info.get("status"), str):
            runtime_val = runtime_info["status"]
        elif job.get("runtime_validation_requested") and static_val == "passed":
            runtime_val = "pending"
        elif job.get("runtime_validation_requested") and static_val == "failed":
            runtime_val = "not_run_static_failed"
        elif not export_requested:
            runtime_val = "not_requested"
        elif static_val == "passed":
            runtime_val, _ = self._runtime_availability()
        else:
            runtime_val = "not_run"

        return {
            "offline_generation": offline,
            "native_import": native_import,
            "native_calculation": native_calc,
            "native_completion": native_completion,
            "export_availability": export_available,
            "native_export": native_export,
            "static_validation": static_val,
            "runtime_validation": runtime_val,
        }

    @staticmethod
    def _repair_summary(job: dict) -> dict:
        repairs = job.get("repairs") or []
        categories = sorted({
            str(entry["category"]) for entry in repairs
            if isinstance(entry, dict) and entry.get("category")
        })
        return {"count": len(repairs), "repaired": bool(repairs), "categories": categories}

    def _public(self, directory: Path, job: dict) -> dict:
        info = {k: job[k] for k in ("job_id", "status", "phase", "created_at", "updated_at",
                                  "fingerprint", "error", "message", "timings",
                                  "export_requested", "auto_launch", "runtime_validation_requested",
                                  "generation_profile", "candidate_index", "generation_options") if k in job}
        info["zip_filename"] = zip_name(job.get("seed", ""))
        candidate = self._candidate_dir(directory, job)
        if (candidate / "vehicle.car").is_file():
            info["vehicle_file"] = str(candidate / "vehicle.car")
        if (candidate / "vehicle.zip").is_file():
            info["beamng_zip"] = str(candidate / "vehicle.zip")
        if (directory / "cancel").exists() and info["status"] in ACTIVE:
            info["status"] = "cancelling"
        summary = self._stage_summary(job, info["status"])
        info["stage_summary"] = summary
        info["runtime_validation_status"] = summary["runtime_validation"]
        info["repair_summary"] = self._repair_summary(job)
        return info

    def start(self, seed: str, *, edge_biased: bool = True, export: bool = False,
              auto_launch: bool = False, runtime_validation: bool = False,
              generation_profile: str = BASELINE_PROFILE, candidate_index: int = 0,
              generation_options: dict[str, Any] | None = None, gearing_version=GEARING_VERSION, replay=None) -> dict:
        if generation_profile not in GENERATION_PROFILES:
            raise JobError("invalid_generation_profile", "Choose one of the available generation profiles.")
        normalized_options = (
            normalize_generation_options(generation_options)
            if generation_profile in (PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE)
            else {}
        )
        if generation_profile == PLAYABLE_V4_PROFILE:
            if not replay:
                normalized_options.update(assembly="touring-2", brand_dna_revision="brand-dna-v3",
                    composition_revision="roles-v1", propulsion_revision="camso-bev-v1",
                    physical_branding_revision="brand-badge-geometry-v5")
                normalized_options.setdefault("propulsion", "auto")
                if normalized_options.get("input_mode"):
                    normalized_options["input_mode"] = "inspired-v5"
                    normalized_options.setdefault("power_tuning_revision", "flow-v5")
        elif {"composition_revision","propulsion_revision","propulsion"} & normalized_options.keys():
            raise JobError("invalid_generation_options", "Propulsion selection requires Playable V4.")
        # AS1 stores the effective options from the original candidate. Older
        # codes may omit fields that newer jobs now fill with defaults. Keep a
        # replay's option map byte-for-byte semantic; default expansion belongs
        # only to fresh jobs.
        if not replay:
            if normalized_options.get("input_mode") in {"inspired-v3", "inspired-v4", "inspired-v5"}:
                normalized_options.setdefault("assembly", "touring-2")
            elif normalized_options.get("input_mode") in {"inspired", "inspired-v2"}:
                normalized_options.setdefault("assembly", "touring-1")
            if normalized_options.get("input_mode") in {"inspired", "inspired-v2", "inspired-v3", "inspired-v4", "inspired-v5"}:
                normalized_options.setdefault("brand_dna_revision", "brand-dna-v3")
        if normalized_options.get("assembly") and not replay:
            normalized_options = dict({"style_family":"auto", "steering_side":"random",
                                       "accessory_density":"normal", "interior_enabled":True,
                                       "morphs_enabled":True, "max_attempts":PLAYABLE_ATTEMPTS,
                                       "gearing":"optimized"}, **normalized_options)
            if normalized_options.get("assembly") == "touring-2":
                normalized_options.setdefault("brand_dna_revision", "brand-dna-v3")
                if normalized_options["brand_dna_revision"] == "brand-dna-v3":
                    normalized_options.setdefault("physical_branding_revision", "brand-badge-geometry-v4")
                normalized_options.setdefault("body_shape_revision", "native-shape-v7")
                normalized_options.setdefault("exterior_cosmetics_revision", "body-relative-v5")
                if normalized_options.get("input_mode") == "inspired-v5":
                    normalized_options.setdefault("power_tuning_revision", "flow-v3")
                normalized_options.setdefault("cabin_fit_revision", "split-v4")
        attempt_limit = normalized_options.get("max_attempts", PLAYABLE_ATTEMPTS)
        if type(candidate_index) is not int or not 0 <= candidate_index < attempt_limit or (
            candidate_index and generation_profile not in _PLAYABLE_PROFILES
        ):
            raise JobError("invalid_candidate", "The saved candidate is outside the playable retry limit.")
        try:
            seed.encode("utf-8", "strict")
        except UnicodeError as exc:
            raise JobError("invalid_utf8", "The seed contains an unpaired Unicode surrogate.") from exc
        if runtime_validation and not export:
            raise JobError("runtime_requires_export", "BeamNG runtime validation requires export=true.")
        job_id = str(uuid4())
        directory = self._dir(job_id)
        directory.mkdir()
        data = {"job_id": job_id, "seed": seed, "edge_biased": edge_biased,
                "export_requested": export, "auto_launch": bool(auto_launch),
                "runtime_validation_requested": bool(runtime_validation),
                "generation_profile": generation_profile,
                "status": "queued", "phase": "queued",
                "created_at": _now(), "timings": {}, "repairs": []}
        if generation_profile in (PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE):
            if replay is not None:
                data["gearing_version"] = replay.get("gearing")
            else:
                optimized = "optimized-v2" if normalized_options.get("assembly") == "touring-2" else "optimized-v1"
                data["gearing_version"] = {"optimized": optimized, "chaos": "chaos-v1"}.get(
                    normalized_options.get("gearing"), gearing_version)
        if generation_profile in _PLAYABLE_PROFILES:
            data["candidate_index"] = candidate_index
        if normalized_options:
            data["generation_options"] = normalized_options
        if replay:
            data["replay"] = replay
        self._write(directory, data)
        self.process_jobs[job_id] = self.pool.submit(self._run, job_id)
        return self._public(directory, data)

    def status(self, job_id: str) -> dict:
        directory, job = self._read(job_id)
        own_future = self.process_jobs.get(job["job_id"])
        if job["status"] in ACTIVE and (own_future is None or own_future.done()):
            try:
                with _claim(directory / "worker.lock"):
                    if self._read(job_id)[1]["status"] in ACTIVE:
                        job = {**job, "status": "paused", "message": "Worker stopped. Resume from this job ID."}
            except JobError:
                pass
        return self._public(directory, job)

    def cancel(self, job_id: str) -> dict:
        directory, job = self._read(job_id)
        if job["status"] in ACTIVE:
            (directory / "cancel").touch()
        return self.status(job_id)

    def report(self, job_id: str, *, reveal: bool = False) -> dict:
        _, job = self._read(job_id)
        export_requested = bool(job.get("export_requested"))
        result = {
            **self.status(job_id),
            "stages": job.get("stages", {}),
            "blind_mode": {
                "design_hidden": not reveal,
                "native_foreground_exposure": export_requested,
                "note": BLIND_NATIVE_NOTE if export_requested else BLIND_OFFLINE_NOTE,
            },
        }
        if reveal and "design" in job:
            result.update(
                gear_audit=job.get("gear_audit"),
                vehicle_name=display_name(job["seed"]),
                design=job["design"],
                native_results=job.get("native_results"),
                zip_validation=job.get("zip_validation"),
                runtime_validation=job.get("runtime_validation"),
                repairs=job.get("repairs", []),
                rejected_candidates=job.get("rejected_candidates", []),
            )
            target = job["design"].get("inspired", {}).get("power_kw")
            actual = (job.get("native_results") or {}).get("peak_power_kw")
            if job["design"].get("ev"):
                result["electric"] = job["design"]["ev"]
                result["ev_audit"] = job.get("ev_audit")
                result["carrier_native_results"] = result.pop("native_results", None)
            elif target is not None:
                result["power_target"] = dict(requested_kw=target, realized_kw=actual,
                    difference_kw=None if actual is None else round(actual-target, 2),
                    measurement="Automation EngineResults" if actual is not None else "pending",
                    within_ten_percent=None if actual is None else abs(actual-target) <= .1*target)
            if "interior_export_audit" in job:
                result["interior_export_audit"] = job["interior_export_audit"]
        return result

    def request_export(self, job_id: str, *, auto_launch: bool | None = None,
                       runtime_validation: bool | None = None) -> dict:
        return self.resume(job_id, export=True, auto_launch=auto_launch,
                           runtime_validation=runtime_validation)

    def resume(self, job_id: str, *, export: bool | None = None, auto_launch: bool | None = None,
               runtime_validation: bool | None = None) -> dict:
        directory, job = self._read(job_id)
        if self.status(job_id)["status"] in ACTIVE | {"cancelling"}:
            return self.status(job_id)
        with _claim(directory / "worker.lock"):
            job = self._read(job_id)[1]
            wants_runtime = (job.get("runtime_validation_requested", False)
                             if runtime_validation is None else bool(runtime_validation))
            wants_export = job.get("export_requested", False) if export is None else bool(export)
            candidate = self._candidate_dir(directory, job)
            manifest = candidate / "native-work.json"
            if wants_export and manifest.is_file() and not (candidate / "native.zip").exists():
                expected = json.loads(manifest.read_text("utf-8"))["car_sha256"]
                car = candidate / "vehicle.car"
                if not car.is_file() or hashlib.sha256(car.read_bytes()).hexdigest() != expected:
                    raise JobError("candidate_changed", "Queued .car changed. Restore the original file or replay the seed.")
            if wants_runtime and not wants_export:
                raise JobError("runtime_requires_export", "BeamNG runtime validation requires a native export.")
            runtime_status = (job.get("runtime_validation") or {}).get("status")
            runtime_done = runtime_status in {
                "passed", "not_run_static_failed"
            }
            if ((self._candidate_dir(directory, job) / "vehicle.zip").is_file()
                    and job.get("stages", {}).get("static_validation") is True
                    and (not wants_runtime or runtime_done)):
                return self.report(job_id)
            (directory / "cancel").unlink(missing_ok=True)
            self._write(
                directory, job, status="queued", error=None, message=None,
                export_requested=wants_export,
                auto_launch=job.get("auto_launch", False) if auto_launch is None else bool(auto_launch),
                runtime_validation_requested=wants_runtime,
            )
        self.process_jobs[job["job_id"]] = self.pool.submit(self._run, job["job_id"])
        return self.status(job_id)

    def replay_code(self, job_id):
        from .replay import encode
        _, job = self._read(job_id)
        if job["status"] != "complete":
            raise ValueError("Complete generation before copying a replay code.")
        return encode(job)

    def reproduce(self, job_id: str) -> dict:
        _, old = self._read(job_id)
        replay = None
        if isinstance(old.get("design"), dict) and isinstance(old.get("fingerprint"), str):
            from .replay import record

            replay = record(old)
            # AS1 candidate replay checks semantic identity; native ratio proposals
            # are recalculated by the current supported gearing implementation.
            replay["ratios"] = None
        return self.start(old["seed"], edge_biased=old["edge_biased"],
                          generation_profile=old.get("generation_profile", BASELINE_PROFILE),
                          candidate_index=old.get("candidate_index", 0),
                          generation_options=old.get("generation_options"), gearing_version=old.get("gearing_version"),
                          replay=replay)

    @staticmethod
    def _runtime_record(report: dict, attempt: int, digest: str) -> dict:
        if (report.get("static_report") or {}).get("sha256") != digest:
            raise JobError("export_changed", "BeamNG checked a different ZIP. Restore the original export.")
        return {
            "validated": bool(report["runtime_validated"]),
            "status": report["runtime_status"],
            "zip_sha256": digest,
            "attempt": attempt,
            **{key: report[key] for key in (
                "failure_reasons", "warnings", "checks", "telemetry", "isolated_userpath",
                "duration_seconds", "process_exit_code", "process_responsive",
            )},
        }

    def validate(self, job_id: str, *, runtime: bool = False) -> dict:
        if not runtime:
            return self._validate_export(job_id, runtime=False)
        directory, _ = self._read(job_id)
        with _claim(directory / "worker.lock"):
            return self._validate_export(job_id, runtime=True)

    def _validate_export(self, job_id: str, *, runtime: bool) -> dict:
        directory, job = self._read(job_id)
        path = self._candidate_dir(directory, job) / "vehicle.zip"
        if not path.is_file():
            raise JobError("export_missing", "This job does not yet have a native BeamNG ZIP.")
        expected = f"{job['label'].lower()}_car"
        result = validate_beamng_export(path, expected_model=expected)
        runtime_report = None
        if runtime and result.valid:
            if result.sha256 != (job.get("zip_validation") or {}).get("sha256"):
                raise JobError("export_changed", "Restore the validated export before running BeamNG.")
            if job["status"] in ACTIVE:
                raise JobError("busy", "Wait for the export job to finish before running BeamNG.")
            runtime_report = validate_beamng_runtime(
                path,
                expected_model=expected,
                config=RuntimeValidationConfig(
                    userpath=directory / "beamng-runtime" / f"validate-{uuid4()}",
                    extra_args=LIGHT_VALIDATION_ARGS,
                ),
            ).to_dict()
            runtime_status = runtime_report["runtime_status"]
            runtime_reason = "; ".join(runtime_report["failure_reasons"])
            if file_fingerprint(path) != result.sha256:
                raise JobError("export_changed", "The ZIP changed during BeamNG validation.")
            attempt = job.get("runtime_validation_attempts", 0) + 1
            record = self._runtime_record(runtime_report, attempt, result.sha256)
            # A separate validation runs after the export worker has finished.
            # Keep its exact result available to Reveal and automatic installation.
            job.setdefault("stages", {})["runtime_validation"] = record["validated"]
            update = {}
            if runtime_status == "passed":
                update.update(phase="runtime_validated", status="complete", message=None, error=None)
            elif runtime_status == "failed":
                update.update(phase="runtime_failed", status="failed",
                              message=runtime_reason or "BeamNG could not finish validation.")
            else:
                update.update(phase="runtime_blocked", message=runtime_reason)
            self._write(directory, job, runtime_validation_requested=True,
                        runtime_validation_attempts=attempt, runtime_validation=record, **update)
        elif runtime:
            runtime_status, runtime_reason = "not_run_static_failed", "Static ZIP validation failed."
        else:
            runtime_status, runtime_reason = self._runtime_availability()
        return {
            "job_id": job["job_id"],
            "static_valid": result.valid,
            "static_status": "passed" if result.valid else "failed",
            "sha256": result.sha256,
            "members": result.members,
            "error_count": len(result.errors),
            "warning_count": len(result.warnings),
            "runtime_validated": bool(runtime_report and runtime_report["runtime_validated"]),
            "runtime_status": runtime_status,
            "runtime_reason": runtime_reason,
            **({"runtime_validation": runtime_report} if runtime_report is not None else {}),
        }

    def play(self, job_id: str) -> dict:
        directory, job = self._read(job_id)
        candidate = self._candidate_dir(directory, job)
        zip_path = candidate / "vehicle.zip"
        if not zip_path.is_file() or not job.get("stages", {}).get("static_validation"):
            raise JobError("export_missing", "Generate a statically validated export before launching BeamNG.")
        model = f"{job['label'].lower()}_car"
        report = validate_beamng_export(zip_path, expected_model=model)
        if not report.valid or report.sha256 != (job.get("zip_validation") or {}).get("sha256"):
            raise JobError("export_changed", "The export changed on disk. Generate a fresh vehicle.")
        userpath = self.workspace / "beamng-play"
        with _claim(self.workspace / "beamng-play.lock"):
            pid = launch_beamng_play(zip_path, model=model, userpath=userpath)
        return {"pid": pid, "model": model, "userpath": str(userpath)}

    def _run(self, job_id: str) -> None:
        directory, job = self._read(job_id)
        try:
            with _claim(directory / "worker.lock"):
                self._run_claimed(directory, job)
        except JobError:
            LOG.info("Skipped duplicate worker for %s", job_id)

    def _run_claimed(self, directory: Path, job: dict) -> None:
        while True:
            try:
                self._run_candidate(directory, job)
                return
            except native.NativeVehicleIncomplete as error:
                index = job.get("candidate_index", 0)
                if job.get("generation_profile") not in _PLAYABLE_PROFILES:
                    self._write(directory, job, status="paused",
                                error={"code": "native_stage", "message": str(error)})
                    return
                attempt_limit = self._max_attempts(job)
                rejected = {"index": index, "label": job["label"], "fingerprint": job["fingerprint"],
                            "reason": str(error), "native_results": job.get("native_results")}
                history = [item for item in job.get("rejected_candidates", []) if item["index"] != index]
                history.append(rejected)
                self._write(directory, job, rejected_candidates=history)
                candidate = self._candidate_dir(directory, job)
                _atomic(candidate / "rejected.json", (directory / "job.json").read_bytes())
                if job.get("replay"):
                    self._write(directory, job, status="failed", phase="replay_rejected",
                                message="Automation rejected the recorded candidate. No substitution was made.")
                    return
                if index + 1 >= attempt_limit:
                    self._write(directory, job, status="failed", phase="candidates_exhausted",
                                error={"code": "candidates_exhausted",
                                       "message": "Automation could not complete any remaining candidate for this seed."})
                    return
                for field in ("design", "label", "trim_uid", "variant_uid", "fingerprint",
                              "native_results", "export_audit", "zip_validation", "runtime_validation",
                              "interior_export_audit"):
                    job.pop(field, None)
                self._write(directory, job, candidate_index=index + 1, stages={}, repairs=[], timings={},
                            phase="generating", message=f"Trying candidate {index + 2} of {attempt_limit}.")

    def _run_candidate(self, directory: Path, job: dict) -> None:
        clock = perf_counter()
        cancelled = (directory / "cancel").exists
        stages = dict(job.get("stages", {}))
        try:
            if cancelled():
                raise native.NativeInterrupted("Cancellation requested.")
            self._write(directory, job, status="running", stages=stages)
            candidate = self._candidate_dir(directory, job)
            candidate.mkdir(parents=True, exist_ok=True)
            if not (candidate / "vehicle.car").is_file() or "design" not in job:
                self._write(directory, job, phase="generating")
                build, catalog = self._source()
                palette = self.workspace / "catalog/control.car"
                index = job.get("candidate_index", 0)
                candidate_id = UUID(job["job_id"])
                if index:
                    candidate_id = uuid5(candidate_id, f"playable-candidate/{index}")
                profile_name = job.get("generation_profile", BASELINE_PROFILE)
                result = generate(
                    job["seed"], catalog, job_id=candidate_id, build_id=build, attempt=index,
                    palette_path=palette if palette.is_file() else None,
                    edge=job["edge_biased"],
                    hooks=hooks_for_profile(profile_name,
                                            morph_path=self.workspace / "catalog/playable-morph.json") or self.hooks,
                    generation_options=job.get("generation_options") if profile_name in (PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE) else None,
                )
                if job.get("replay"):
                    from .replay import record
                    computed = record(dict(job, design=result.report, fingerprint=result.fingerprint))
                    if computed != dict(job["replay"], ratios=None):
                        raise JobError("replay_mismatch", "Build, catalog or design differs from the saved replay.")
                _atomic(candidate / "vehicle.car", result.data)
                stages["serialized"] = True
                job["timings"]["construction_seconds"] = round(perf_counter() - clock, 4)
                self._write(
                    directory, job, phase="serialized", fingerprint=result.fingerprint,
                    trim_uid=result.trim_uid, variant_uid=result.variant_uid, label=result.label,
                    design=result.report, repairs=list(result.repairs), message=None,
                )
            if cancelled():
                raise native.NativeInterrupted("Cancellation requested.")
            if not job["export_requested"]:
                self._write(directory, job, status="complete", phase="serialized")
                return
            with _claim(self.workspace / "automation.lock"):
                self._native_run(directory, job, cancelled)
        except native.NativeInterrupted as error:
            status = "cancelled" if cancelled() else "paused"
            self._write(directory, job, status=status, message=str(error))
        except JobError as error:
            self._write(directory, job, status="paused" if error.code in PAUSABLE_ERRORS else "failed",
                        error={"code": error.code, "message": error.message})
        except native.NativeVehicleIncomplete:
            raise
        except native.NativeError as error:
            self._write(directory, job, status="paused", error={"code": "native_stage", "message": str(error)})
        except ExportGuardError as error:
            self._write(directory, job, status="paused", error={"code": "export_audit", "message": str(error)})
        except Exception:
            LOG.exception("Local generation job %s failed", job["job_id"])
            self._write(directory, job, status="failed",
                        error={"code": "generation_failed", "message": "See the local application logs for details."})

    def _ensure_automation_ready(self, directory: Path, job: dict, cancelled) -> None:
        status = self.game_status()
        if status["running"] and status["profile_verified"]:
            return
        if not job.get("auto_launch"):
            if not status["running"]:
                raise JobError(
                    "game_closed",
                    "The .car is ready. Launch isolated Automation (or resume with auto_launch) to export.",
                )
            raise JobError("profile_unverified", "Automation has not confirmed the isolated user-data path.")

        launch_clock = perf_counter()
        if not status["running"]:
            installed = discover()["automation"]
            if not installed or installed["build_id"] != TESTED_BUILD or not installed["executable"]:
                raise JobError("unsupported_build", f"Generation has been verified on Automation build {TESTED_BUILD}.")
            self._write(directory, job, phase="launching_automation",
                        message="Launching isolated Automation and waiting for profile and window readiness.")
            native.launch(self.profile, Path(installed["executable"]))

        deadline = monotonic() + self.launch_timeout
        while True:
            if cancelled():
                raise native.NativeInterrupted("Cancellation requested while waiting for Automation.")
            current = self.game_status()
            if current["running"] and current["profile_verified"]:
                job["timings"]["automation_launch_seconds"] = round(perf_counter() - launch_clock, 4)
                self._write(directory, job, phase="importing", message=None)
                return
            if monotonic() >= deadline:
                raise JobError(
                    "launch_timeout",
                    "Timed out waiting for isolated Automation window and profile readiness. Resume once Automation is ready.",
                )
            sleep(self.poll_interval)

    @staticmethod
    def _audit_and_patch_v2_export(local_zip: Path, job: dict) -> dict[str, Any]:
        """Inspect exported BeamNG ZIP camera/props/glass and patch dash cam ONLY if deviated."""
        try:
            before = inspect_exported_camera_and_props(local_zip)
        except Exception as exc:
            LOG.warning("Playable V2 export camera inspection skipped for %s: %s", local_zip, exc)
            return {"status": "inspection_error", "error": str(exc), "patched": False}

        design = job.get("design") if isinstance(job.get("design"), dict) else {}
        fixtures = design.get("fixtures") if isinstance(design.get("fixtures"), dict) else {}
        driver_cam = fixtures.get("driver_camera")
        if not isinstance(driver_cam, dict) and isinstance(fixtures.get("interior"), dict):
            driver_cam = fixtures["interior"].get("driver_camera")

        patch_result: dict[str, Any] | None = None
        after = before
        if (
            isinstance(driver_cam, dict)
            and isinstance(driver_cam.get("position_cm"), (list, tuple))
            and len(driver_cam["position_cm"]) == 3
        ):
            target_cm = tuple(float(v) for v in driver_cam["position_cm"])
            raw_fov = driver_cam.get("fov")
            fov = float(raw_fov) if isinstance(raw_fov, (int, float)) else None
            try:
                # Large disagreements have been caused by reading another mesh's
                # transform. Never move a native eye point metres on that evidence.
                from math import dist
                from .camera_postprocess import automation_cm_to_beamng_m
                if (before.dash_cam_m and before.body0_pos_m and
                        dist(before.dash_cam_m, automation_cm_to_beamng_m(target_cm, before.body0_pos_m)) > 0.9):
                    patch_result = {"status": "camera_disagreement_review", "patched": False}
                else:
                    patch_result = patch_driver_camera_if_needed(local_zip, target_cm, fov=fov)
                if patch_result.get("patched"):
                    after = inspect_exported_camera_and_props(local_zip)
            except Exception as exc:
                LOG.warning("Playable V2 driver camera patch failed for %s: %s", local_zip, exc)
                patch_result = {"status": "patch_error", "error": str(exc), "patched": False}

        return {
            "status": (patch_result or {}).get("status", "inspected_only"),
            "patched": bool((patch_result or {}).get("patched", False)),
            "main_jbeam": after.main_jbeam_member,
            "body0_pos_m": list(after.body0_pos_m) if after.body0_pos_m else None,
            "dash_cam_m": list(after.dash_cam_m) if after.dash_cam_m else None,
            "dash_fov": after.dash_fov,
            "steering_prop_meshes": list(after.steering_prop_meshes),
            "window_opacity_factors": dict(after.window_opacity_factors),
            "patch_result": patch_result,
        }

    def _native_run(self, directory: Path, job: dict, cancelled) -> None:
        clock = perf_counter()
        candidate = self._candidate_dir(directory, job)
        local_zip = candidate / "vehicle.zip"
        model = f"{job['label'].lower()}_car"
        pending_zip = native.beam_mods() / f"camso_{model}.zip"
        audit_dir = candidate / "export-audit"
        # A prior preflight can stop partway through copying a locked Windows
        # log. Keep that partial evidence intact and use a fresh directory for
        # the retry instead of deleting any captured user data.
        if audit_dir.exists() and not (audit_dir / "before.json").is_file():
            audit_dir = candidate / f"export-audit-retry-{uuid4().hex}"
        guard = ExportGuard.load(audit_dir) if (audit_dir / "before.json").is_file() else None
        if guard is not None and guard.target != pending_zip.absolute():
            raise ExportGuardError("The configured BeamNG output path changed after preflight.")
        if not local_zip.is_file() and not (candidate / "native.zip").is_file():
            probe = native.evidence(self.profile, job["trim_uid"], job["variant_uid"])
            recovery = guard is not None and pending_zip.is_file() and (
                job["stages"].get("export_started") and probe.get("calculated") and guard.baseline_absent
            )
            if not recovery:
                self._ensure_automation_ready(directory, job, cancelled)
                imports = self.profile / "Saved/UserData/CarSaveImport"
                if not probe:
                    staged = imports / f"{job['label']}.car"
                    data = (candidate / "vehicle.car").read_bytes()
                    if not staged.exists():
                        _atomic(staged, data)
                    elif staged.read_bytes() != data:
                        raise JobError("import_collision", "A different file already uses the job's import filename.")
                if guard is None:
                    local = Path(os.environ["LOCALAPPDATA"])
                    guard = begin_export_guard(pending_zip, audit_dir, tracked_paths=(
                        local / "AutomationGame/ExporterPrefs/BNGExporter.db",
                        local / "AutomationGame/Saved/Logs/BeamNGExporter.log",
                        local / "BeamNG/BeamNG.drive.ini",
                    ))

                def update(phase: str) -> None:
                    if phase == "awaiting_desktop":
                        self._write(directory, job, phase=phase,
                                    message="Waiting for you to bring isolated Automation forward; no input has been sent.")
                        return
                    if phase == "exporting":
                        guard.require_clear()
                    if phase == "completion_blocked":
                        job["stages"]["completion_blocked"] = True
                        job["stages"]["native_completion_verified"] = False
                        job["stages"]["export_available"] = False
                    elif phase == "native_completion_verified":
                        job["stages"]["native_completion_verified"] = True
                        job["stages"]["completion_blocked"] = False
                    elif phase == "export_available":
                        job["stages"]["export_available"] = True
                    else:
                        job["stages"]["export_started" if phase == "exporting" else phase] = True
                    job["native_results"] = native.evidence(
                        self.profile, job["trim_uid"], job["variant_uid"]
                    )
                    job["timings"][f"native_through_{phase}_seconds"] = round(perf_counter() - clock, 4)
                    self._write(directory, job, phase=phase, message=None)

                try:
                    asyncio.run(native.drive_native(self.profile, label=job["label"],
                        trim_uid=job["trim_uid"], variant_uid=job["variant_uid"], export=True,
                        cancelled=cancelled, update=update))
                finally:
                    job["export_audit"] = guard.finish()["manifest"]
                    self._write(directory, job)
            self._write(directory, job, phase="validating")
            verified = validate_beamng_export(pending_zip, expected_model=model)
            if not verified.valid:
                job["stages"]["static_validation"] = False
                self._write(directory, job, status="failed", phase="validation_failed",
                            zip_validation=verified.to_dict())
                return
            guard.copy_created_to(candidate / "native.zip", expected_sha256=verified.sha256)
            if pending_zip.is_file() and file_fingerprint(pending_zip) == verified.sha256:
                pending_zip.unlink()
            job["export_audit"] = guard.finish()["manifest"]
        raw = candidate / "native.zip"
        if raw.is_file() and not local_zip.exists():
            patched = candidate / "camera.zip"
            shutil.copyfile(raw, patched)
            profile = job.get("generation_profile", BASELINE_PROFILE)
            audit = self._audit_and_patch_v2_export(patched, job) if profile in (PLAYABLE_V2_PROFILE, PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE) else {}
            job["interior_export_audit"] = audit
            audit["raw_sha256"] = file_fingerprint(raw)
            if profile in (PLAYABLE_V3_PROFILE, PLAYABLE_V4_PROFILE):
                from .cockpit import process
                final = candidate / "cockpit.tmp.zip"
                final.unlink(missing_ok=True)
                try:
                    audit["cockpit"] = process(patched, final, job["design"]["fixtures"])
                except Exception as exc:
                    raise JobError("cockpit_failed", f"Experimental cockpit failed. Native ZIP preserved. Try Playable V2. {exc}") from exc
                final.replace(patched)
            revision = (job.get("generation_options") or {}).get("physical_branding_revision")
            if revision in ("brand-badge-geometry-v1", "brand-badge-geometry-v2", "brand-badge-geometry-v3", "brand-badge-geometry-v4", "brand-badge-geometry-v5"):
                audit["branding"] = _brand_export_stage(patched, job["design"], revision)
            named = candidate / "named.tmp.zip"
            named.unlink(missing_ok=True)
            ev = job["design"].get("ev")
            job["gear_audit"] = name_export(patched, named, model, job["seed"], profile,
                                             None if ev else job.get("gearing_version"))
            pinned = job.get("replay", {}).get("ratios")
            if pinned and list(job["gear_audit"].get("optimization", {}).get("proposed", [])) != pinned:
                raise JobError("replay_gearing", "Native gearing differs from the saved replay.")
            if ev:
                from .ev import process_bev_zip
                adapted = candidate / "electric.tmp.zip"
                adapted.unlink(missing_ok=True)
                try:
                    job["ev_audit"] = process_bev_zip(named, adapted, ev)
                    adapted.replace(local_zip)
                    named.unlink()
                except Exception as exc:
                    raise JobError("ev_conversion_failed", f"Electric configuration failed. Native ZIP preserved. {exc}") from exc
            else:
                named.replace(local_zip)
            patched.unlink()
            audit["final_sha256"] = file_fingerprint(local_zip)
            if profile == PLAYABLE_V4_PROFILE:
                for record in (audit.get("branding"), job.get("ev_audit")):
                    if isinstance(record, dict):
                        record["final_zip_sha256"] = audit["final_sha256"]
        self._write(directory, job, phase="validating")
        validation = validate_beamng_export(local_zip, expected_model=model)
        runtime_report = None
        if validation.valid and job.get("runtime_validation_requested"):
            attempt = int(job.get("runtime_validation_attempts", 0)) + 1
            job["runtime_validation_attempts"] = attempt
            self._write(directory, job, phase="runtime_validating")
            runtime_userpath = candidate / "beamng-runtime" / f"attempt-{attempt}"
            runtime_report = validate_beamng_runtime(
                local_zip,
                expected_model=model,
                config=RuntimeValidationConfig(userpath=runtime_userpath, extra_args=LIGHT_VALIDATION_ARGS),
            ).to_dict()
            runtime_status = runtime_report["runtime_status"]
            job["runtime_validation"] = self._runtime_record(runtime_report, attempt, validation.sha256)
        elif validation.valid:
            runtime_status, runtime_reason = self._runtime_availability()
        else:
            runtime_status, runtime_reason = "not_run_static_failed", "Static ZIP validation failed."
        runtime_passed = runtime_status != "failed"
        job["stages"].update(
            native_export=True,
            static_validation=validation.valid,
            runtime_validation=(runtime_report or {}).get("runtime_validated", False),
        )
        job["timings"]["native_and_validation_seconds"] = round(perf_counter() - clock, 4)
        successful = validation.valid and runtime_passed
        message = None
        if runtime_status == "failed":
            failed_checks = [key.replace("_", " ") for key, passed in runtime_report["checks"].items()
                             if not passed]
            message = ("BeamNG checks failed: " + ", ".join(failed_checks) + "."
                       if failed_checks else "BeamNG could not finish validation. Reveal vehicle for the report.")
        final_phase = (
            "runtime_validated" if runtime_status == "passed" else
            "runtime_blocked" if runtime_status == "blocked_game_absent" else
            "runtime_failed" if runtime_status == "failed" else
            "validated" if validation.valid else "validation_failed"
        )
        self._write(directory, job, status="complete" if successful else "failed",
                    phase=final_phase,
                    message=message,
                    native_results=native.evidence(self.profile, job["trim_uid"], job["variant_uid"]),
                    zip_validation=validation.to_dict(),
                    runtime_validation=job.get("runtime_validation") or {
                        "validated": False,
                        "status": runtime_status,
                        "reason": runtime_reason,
                    })
