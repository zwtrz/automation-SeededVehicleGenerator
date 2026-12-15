"""Measure deterministic offline (Gate F) and live-batch (Gate E) design benchmarks."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import median
from time import monotonic, perf_counter, process_time, sleep
from typing import Any, Callable, Mapping, Sequence
from uuid import UUID, uuid5

from .catalog import StockCatalog, load_catalog
from .dotcar import Table, dump_lua, parse
from .generation_profiles import BASELINE_PROFILE, GENERATION_PROFILES, hooks_for_profile
from .generator import Generated, generate
from .rng import root_seed


_JOBS = UUID("2ac824f3-e874-4ebc-b9b0-fcefa6ab0944")
_SMOKE = (
    "",
    "banana",
    "雪 🎡 café",
    "雪 🎡 cafe\u0301",
    r"D:\vehicle\seed path\..\car.car",
    "Get-ChildItem; echo '$HOME' & |",
    "  whitespace\r\n\t ",
    "🙂" * 4096,
    "69420",
    "!@#$%^&*()=[]{}<>?/\\'\",.",
)
_LIVE_EXTREMES = (
    "",
    "banana",
    "雪 🎡 café",
    "extreme-minivan-v16",
    "extreme-micro-hyper",
    "extreme-asymmetric-fixtures",
    "extreme-morph-distortion",
    r"D:\vehicle\seed path\..\car.car",
    "🙂" * 4096,
    "!@#$%^&*()=[]{}<>?/\\'\",.",
)
_STRUCTURAL_COMPONENT_KEYS = (
    "body_family",
    "body_variant",
    "chassis",
    "engine_layout",
    "aspiration",
    "drivetrain",
    "transmission",
    "front_suspension",
    "rear_suspension",
)
_AUTOMATION_PROCESS_NAME = "AutomationGame-Win64-Shipping.exe"


def benchmark_seeds(count: int) -> tuple[str, ...]:
    """Return a stable seed corpus spanning empty, Unicode and command-shaped text."""
    if count < 1:
        raise ValueError("Benchmark count must be positive")
    return _SMOKE[:count] + tuple(f"offline-design-{index:03d}" for index in range(len(_SMOKE), count))


def live_benchmark_seeds(count: int = 10) -> tuple[str, ...]:
    """Return a stable Gate E live-batch seed corpus including deliberate extremes."""
    if count < 1:
        raise ValueError("Live benchmark count must be positive")
    return _LIVE_EXTREMES[:count] + tuple(f"live-extreme-{index:03d}" for index in range(len(_LIVE_EXTREMES), count))


def _summary(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        "min": round(ordered[0], 4),
        "median": round(median(ordered), 4),
        "p95": round(ordered[ceil(0.95 * len(ordered)) - 1], 4),
        "max": round(ordered[-1], 4),
    }


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator > 0 else 0.0


def _peak_working_set() -> int | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("page_faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t),
            ("working_set", ctypes.c_size_t),
            ("quota_peak_paged_pool", ctypes.c_size_t),
            ("quota_paged_pool", ctypes.c_size_t),
            ("quota_peak_nonpaged_pool", ctypes.c_size_t),
            ("quota_nonpaged_pool", ctypes.c_size_t),
            ("pagefile_usage", ctypes.c_size_t),
            ("peak_pagefile_usage", ctypes.c_size_t),
        ]

    get_process = ctypes.WinDLL("kernel32").GetCurrentProcess
    get_process.restype = wintypes.HANDLE
    get_memory = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD]
    get_memory.restype = wintypes.BOOL
    counters = ProcessMemoryCounters()
    counters.size = ctypes.sizeof(counters)
    return counters.peak_working_set if get_memory(get_process(), ctypes.byref(counters), counters.size) else None


def sample_process_metrics(process_name: str = _AUTOMATION_PROCESS_NAME) -> dict[str, Any] | None:
    """Sample Windows CPU time and working-set memory for a running process by executable name."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class FileTime(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessMemoryCounters),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        return None
    pids: list[int] = []
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        target = process_name.casefold()
        if k32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                if entry.szExeFile.casefold() == target:
                    pids.append(int(entry.th32ProcessID))
                if not k32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        k32.CloseHandle(snapshot)

    if not pids:
        return None

    def _ft_seconds(ft: FileTime) -> float:
        return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7

    total_ws = 0
    max_peak_ws = 0
    total_kernel = 0.0
    total_user = 0.0
    sampled_pids: list[int] = []
    for pid in pids:
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            continue
        try:
            pmc = ProcessMemoryCounters()
            pmc.cb = ctypes.sizeof(pmc)
            ok_mem = bool(psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb))
            ct, et, kt, ut = FileTime(), FileTime(), FileTime(), FileTime()
            ok_time = bool(k32.GetProcessTimes(
                handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)
            ))
            if ok_mem or ok_time:
                sampled_pids.append(pid)
                if ok_mem:
                    total_ws += int(pmc.WorkingSetSize)
                    max_peak_ws = max(max_peak_ws, int(pmc.PeakWorkingSetSize))
                if ok_time:
                    total_kernel += _ft_seconds(kt)
                    total_user += _ft_seconds(ut)
        finally:
            k32.CloseHandle(handle)

    if not sampled_pids:
        return None
    return {
        "process_name": process_name,
        "pids": sampled_pids,
        "working_set_bytes": total_ws,
        "peak_working_set_bytes": max_peak_ws,
        "kernel_cpu_seconds": round(total_kernel, 4),
        "user_cpu_seconds": round(total_user, 4),
        "cpu_seconds": round(total_kernel + total_user, 4),
    }


def _normalised_payload(result: Generated) -> bytes:
    root = parse(result.data)
    replacements = {}
    for kind in ("Model", "Trim", "Family", "Variant"):
        row = root.table(kind)
        replacements[row.get("UID")] = kind.encode()
        if kind in ("Model", "Family"):
            replacements[row.get("Name")] = kind.upper().encode()
    fixtures = root.table("Trim").get("Fixtures")
    if isinstance(fixtures, Table):
        for index, (_, fixture) in enumerate(fixtures.entries, 1):
            if isinstance(fixture, Table) and isinstance(instance := fixture.get(16), bytes):
                replacements[instance] = f"FIXTURE/{index}".encode("ascii")
    todo = [root]
    while todo:
        table = todo.pop()
        for key, child in table.entries:
            if isinstance(child, Table):
                todo.append(child)
            elif isinstance(child, bytes) and child in replacements:
                table.set(key, replacements[child])
    return dump_lua(root)


def _decode_text(value: Any) -> str | None:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return None


def _extract_components(root: Table, report: Mapping[str, Any]) -> dict[str, str]:
    """Read mechanical component IDs from the serialized .car, falling back to report."""
    reported = report.get("components") or {}
    model = root.table("Model")
    trim = root.table("Trim")
    family = root.table("Family")
    variant = root.table("Variant")

    body_family = None
    if isinstance(bf := model.get("BodyFamily"), Table):
        body_family = _decode_text(bf.get("FamilyUID") or bf.get("UID"))
    body_variant = None
    if isinstance(bv := trim.get("BodyVariant"), Table):
        body_variant = _decode_text(bv.get("UID"))
        if body_family is None:
            body_family = _decode_text(bv.get("FamilyUID"))

    extracted = {
        "body_family": body_family or reported.get("body_family"),
        "body_variant": body_variant or reported.get("body_variant"),
        "chassis": _decode_text(model.get("Chassis")) or reported.get("chassis"),
        "engine_layout": _decode_text(family.get("BlockConfig")) or reported.get("engine_layout"),
        "aspiration": _decode_text(variant.get("AspirationType")) or reported.get("aspiration"),
        "drivetrain": _decode_text(trim.get("DriveType")) or reported.get("drivetrain"),
        "transmission": _decode_text(trim.get("GearboxType")) or reported.get("transmission"),
        "front_suspension": _decode_text(model.get("FrontSuspension")) or reported.get("front_suspension"),
        "rear_suspension": _decode_text(model.get("RearSuspension")) or reported.get("rear_suspension"),
    }
    return {k: v for k, v in extracted.items() if isinstance(v, str) and v}


def _stock_combination_sets(catalog: StockCatalog) -> tuple[set[tuple[str, ...]], set[tuple[str, ...]], set[tuple[str, ...]]]:
    full = set()
    core = set()
    body_engine = set()
    for d in catalog.designs:
        full.add((
            d.body_family_uid,
            d.body_variant_uid,
            d.chassis,
            d.engine_layout,
            d.aspiration,
            d.drive_type,
            d.gearbox_type,
            d.front_suspension,
            d.rear_suspension,
        ))
        core.add((
            d.body_family_uid,
            d.engine_layout,
            d.aspiration,
            d.drive_type,
            d.gearbox_type,
            d.chassis,
        ))
        body_engine.add((d.body_family_uid, d.engine_layout, d.aspiration))
    return full, core, body_engine


def _float_tuple(table: Table, keys: tuple[int, ...], decimals: int = 3) -> tuple[float, ...] | None:
    vals = []
    for k in keys:
        v = table.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            return None
        vals.append(round(float(v), decimals))
    return tuple(vals)


def _inspect_fixtures(trim: Table) -> dict[str, Any]:
    fixtures = trim.get("Fixtures")
    if not isinstance(fixtures, Table) or not fixtures.entries:
        return {
            "count": 0,
            "assets": set(),
            "categories": Counter(),
            "mirrored": 0,
            "unmirrored": 0,
            "positions": set(),
            "rotations": set(),
            "nonzero_rotations": 0,
            "scales": set(),
            "scale_values": [],
            "non_unit_scales": 0,
            "extreme_scales": 0,
        }
    assets: set[str] = set()
    categories: Counter[str] = Counter()
    mirrored = 0
    unmirrored = 0
    positions: set[tuple[float, ...]] = set()
    rotations: set[tuple[float, ...]] = set()
    nonzero_rotations = 0
    scales: set[tuple[float, ...]] = set()
    scale_values: list[float] = []
    non_unit_scales = 0
    extreme_scales = 0
    count = 0

    for _, fixture in fixtures.entries:
        if not isinstance(fixture, Table):
            continue
        count += 1
        if asset := _decode_text(fixture.get(1)):
            assets.add(asset)
        if cat := _decode_text(fixture.get(14)):
            categories[cat] += 1
        mirror_flag = fixture.get(11)
        if isinstance(mirror_flag, bool):
            if mirror_flag:
                mirrored += 1
            else:
                unmirrored += 1
        elif isinstance(mirror_flag, (int, float)):
            if mirror_flag:
                mirrored += 1
            else:
                unmirrored += 1
        if pos := _float_tuple(fixture, (2, 3, 4), 2):
            positions.add(pos)
        if rot := _float_tuple(fixture, (5, 6, 7), 2):
            rotations.add(rot)
            if any(abs(r) > 1e-4 for r in rot):
                nonzero_rotations += 1
        if sc := _float_tuple(fixture, (8, 9, 10), 3):
            scales.add(sc)
            scale_values.extend(sc)
            if any(abs(s - 1.0) > 1e-3 for s in sc):
                non_unit_scales += 1
            if any(s < 0.5 or s > 2.0 for s in sc):
                extreme_scales += 1

    return {
        "count": count,
        "assets": assets,
        "categories": categories,
        "mirrored": mirrored,
        "unmirrored": unmirrored,
        "positions": positions,
        "rotations": rotations,
        "nonzero_rotations": nonzero_rotations,
        "scales": scales,
        "scale_values": scale_values,
        "non_unit_scales": non_unit_scales,
        "extreme_scales": extreme_scales,
    }


def _inspect_bones(root: Table, report: Mapping[str, Any]) -> dict[str, Any]:
    bone_entries: dict[str, tuple[float, ...]] = {}
    extreme_count = 0

    for owner_name in ("Model", "Trim"):
        owner = root.get(owner_name)
        if not isinstance(owner, Table):
            continue
        bones = owner.get("Bones")
        if not isinstance(bones, Table):
            continue
        for raw_key, value in bones.entries:
            name = _decode_text(raw_key) or str(raw_key)
            key = f"{owner_name}.{name}"
            if isinstance(value, Table):
                vec = tuple(
                    round(float(v), 3)
                    for _, v in value.entries
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                )
                if vec:
                    bone_entries[key] = vec
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                val = round(float(value), 4)
                bone_entries[key] = (val,)
                if abs(val) >= 0.7:
                    extreme_count += 1

    morph_report = report.get("body_morphs") if isinstance(report.get("body_morphs"), Mapping) else report.get("morphs")
    reported_modified = 0
    reported_extreme = 0
    reported_bones: set[str] = set()
    if isinstance(morph_report, Mapping):
        if isinstance(deltas := morph_report.get("deltas"), Mapping):
            reported_bones.update(str(k) for k in deltas)
        if isinstance(modified_list := morph_report.get("modified_bones"), (list, tuple)):
            reported_bones.update(str(k) for k in modified_list)
        if isinstance(m_count := morph_report.get("bones_modified"), int):
            reported_modified = m_count
        else:
            reported_modified = len(reported_bones)
        if isinstance(ext := morph_report.get("extreme_morph_count"), int):
            reported_extreme = ext
        elif isinstance(ext := morph_report.get("extreme_count"), int):
            reported_extreme = ext

    # Detect extreme normalized vector bones (e.g. [-1, 1] slider vectors) directly when no world-cm coordinates.
    for vec in bone_entries.values():
        if len(vec) >= 2 and all(abs(v) <= 2.0 for v in vec) and any(abs(v) >= 0.7 for v in vec):
            extreme_count += 1

    return {
        "bone_entries": bone_entries,
        "reported_modified": reported_modified,
        "reported_bones": reported_bones,
        "extreme_count": max(extreme_count, reported_extreme),
    }


def _extract_repairs(report: Mapping[str, Any]) -> tuple[int, Counter[str]]:
    categories: Counter[str] = Counter()
    repairs = report.get("repairs")
    if repairs is None and isinstance(compat := report.get("compatibility"), Mapping):
        repairs = compat.get("repairs")
    count = 0
    if isinstance(repairs, (list, tuple)):
        for item in repairs:
            count += 1
            if isinstance(item, Mapping):
                cat = item.get("category") or item.get("failure_category") or item.get("subsystem") or "unknown"
                categories[str(cat)] += 1
            else:
                categories[str(item)] += 1
    elif isinstance(repairs, Mapping):
        if isinstance(steps := repairs.get("steps"), (list, tuple)):
            for item in steps:
                count += 1
                cat = item.get("category") if isinstance(item, Mapping) else str(item)
                categories[str(cat or "unknown")] += 1
        elif isinstance(c := repairs.get("count"), int):
            count = c
            if isinstance(cats := repairs.get("categories"), Mapping):
                for k, v in cats.items():
                    if isinstance(v, int):
                        categories[str(k)] += v
    if count == 0 and isinstance(rc := report.get("repair_count"), int) and rc > 0:
        count = rc
        categories["unspecified"] += rc
    return count, categories


def _extract_provenance(
    report: Mapping[str, Any],
    fixture_count: int,
    modified_morphs: int,
) -> tuple[int, int, int, int]:
    """Return (inherited_total, generated_total, structural_inherited, structural_generated)."""
    provenance = report.get("provenance")
    if not isinstance(provenance, Mapping):
        for parent_key in ("mechanics", "compatibility"):
            parent = report.get(parent_key)
            if isinstance(parent, Mapping) and isinstance(parent.get("provenance"), Mapping):
                provenance = parent["provenance"]
                break
    if isinstance(provenance, Mapping):
        inh = provenance.get("inherited_count")
        gen = provenance.get("generated_count")
        if isinstance(inh, int) and isinstance(gen, int):
            s_inh = provenance.get("structural_inherited_count", inh)
            s_gen = provenance.get("structural_generated_count", gen)
            return inh, gen, int(s_inh), int(s_gen)

    # Fallback: count directly from known structural + tuning + cosmetic fields.
    independent_components = set(report.get("independent_components") or ())
    sources = report.get("sources") or {}
    if sources.get("engine_swapped") and "structural_selection" not in report:
        independent_components.update({"engine_layout", "aspiration"})

    components = report.get("components") or {}
    struct_gen = sum(1 for key in _STRUCTURAL_COMPONENT_KEYS if key in components and key in independent_components)
    struct_inh = sum(1 for key in _STRUCTURAL_COMPONENT_KEYS if key in components and key not in independent_components)

    tuning_gen = 0
    for edits in (report.get("independent_edits") or {}).values():
        if isinstance(edits, Mapping):
            tuning_gen += len(edits)
    for edits in _mechanical_edits(report).values():
        tuning_gen += len(edits)

    paint_gen = len(report.get("paint") or {})
    fixture_gen = 1 if fixture_count > 0 else 0
    morph_gen = modified_morphs

    total_gen = struct_gen + tuning_gen + paint_gen + fixture_gen + morph_gen
    total_inh = struct_inh
    return total_inh, total_gen, struct_inh, struct_gen


def _mechanical_edits(report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    composition = report.get("mechanical_composition")
    edits = composition.get("edits") if isinstance(composition, Mapping) else None
    if not isinstance(edits, Mapping):
        return {}
    return {name: fields for name, fields in edits.items() if isinstance(fields, Mapping) and fields}


def run_diversity_benchmark(
    catalog: StockCatalog,
    build_id: str,
    *,
    count: int = 100,
    palette_path: Path | None = None,
    edge: bool = True,
    repeat_count: int = 3,
    seeds: Sequence[str] | None = None,
    profile: str = BASELINE_PROFILE,
) -> dict[str, Any]:
    """Summarize Gate F offline diversity, novelty, fixture, morph, repair, and determinism metrics."""
    corpus = tuple(seeds) if seeds is not None else benchmark_seeds(count)
    if not corpus or len(set(corpus)) != len(corpus):
        raise ValueError("Benchmark requires a nonempty collection of distinct seeds")
    if repeat_count < 0:
        raise ValueError("Repeat count must be nonnegative")
    hooks = hooks_for_profile(profile)
    hook_argument = {"hooks": hooks} if hooks is not None else {}

    def generate_case(seed: str, job_id: UUID) -> Generated:
        return generate(
            seed, catalog, job_id=job_id, build_id=build_id, palette_path=palette_path, edge=edge, **hook_argument,
        )

    stock_full, stock_core, stock_body_engine = _stock_combination_sets(catalog)
    stock_variant_engine = {(d.body_variant_uid, d.engine_layout, d.aspiration) for d in catalog.designs}
    novel_variant_engine = 0
    procedurally_placed_fixtures = 0
    designs_with_procedural_fixtures = 0
    structural_routes: Counter[str] = Counter()
    engines_by_variant = {d.variant_uid: d for d in catalog.designs}

    histograms: dict[str, Counter] = defaultdict(Counter)
    measurements: dict[str, list[float]] = defaultdict(list)
    fingerprints: set[str] = set()
    failures: list[dict[str, Any]] = []
    repeats: list[dict[str, Any]] = []
    extremes: Counter[str] = Counter()
    distinct_palettes: set[str] = set()
    total_bytes = 0
    alternate_count = 0
    mechanical_subsystems: Counter[str] = Counter()

    # Novelty tracking
    novel_full = 0
    stock_matching = 0
    novel_core = 0
    novel_body_engine = 0
    distinct_mech_combos: set[tuple[str, ...]] = set()

    # Fixture tracking
    total_fixtures = 0
    nonzero_fixture_designs = 0
    asymmetric_fixture_designs = 0
    fixture_counts: list[float] = []
    distinct_fixture_assets: set[str] = set()
    fixture_categories: Counter[str] = Counter()
    mirrored_fixtures = 0
    unmirrored_fixtures = 0
    distinct_positions: set[tuple[float, ...]] = set()
    distinct_rotations: set[tuple[float, ...]] = set()
    nonzero_rotation_count = 0
    distinct_scales: set[tuple[float, ...]] = set()
    all_scale_values: list[float] = []
    non_unit_scale_count = 0
    extreme_scale_count = 0

    # Morph tracking
    designs_with_bones = 0
    designs_with_modified_morphs = 0
    designs_with_extreme_morphs = 0
    total_bone_entries = 0
    total_extreme_morphs = 0
    bone_values_seen: dict[str, set[tuple[float, ...]]] = defaultdict(set)
    bone_vectors_by_design: list[dict[str, tuple[float, ...]]] = []
    reported_modified_bones: set[str] = set()

    # Repair tracking
    repaired_designs = 0
    repairs_attempted = 0
    repair_categories: Counter[str] = Counter()

    # Provenance tracking
    total_inherited_props = 0
    total_generated_props = 0
    total_struct_inherited = 0
    total_struct_generated = 0

    wall_start, cpu_start = perf_counter(), process_time()
    for index, seed in enumerate(corpus):
        job_id = uuid5(_JOBS, f"design/{index}")
        elapsed = perf_counter()
        try:
            result = generate_case(seed, job_id)
        except Exception as exc:
            failures.append({
                "seed_sha256": root_seed(seed).hex(),
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            })
            continue

        measurements["generation_ms"].append((perf_counter() - elapsed) * 1000)
        total_bytes += len(result.data)
        fingerprints.add(result.fingerprint)
        report = result.report
        mechanical_subsystems.update(_mechanical_edits(report).keys())

        root = parse(result.data)
        trim = root.table("Trim")
        components = _extract_components(root, report)

        for field, identifier in components.items():
            histograms[field][identifier] += 1
        histograms["year"][report["era"]] += 1

        # Novelty vs Competitors.db stock tuples
        full_tuple = tuple(components.get(k, "") for k in _STRUCTURAL_COMPONENT_KEYS)
        core_tuple = (
            components.get("body_family", ""),
            components.get("engine_layout", ""),
            components.get("aspiration", ""),
            components.get("drivetrain", ""),
            components.get("transmission", ""),
            components.get("chassis", ""),
        )
        be_tuple = (
            components.get("body_family", ""),
            components.get("engine_layout", ""),
            components.get("aspiration", ""),
        )
        distinct_mech_combos.add(full_tuple)
        if full_tuple in stock_full:
            stock_matching += 1
        else:
            novel_full += 1
        if core_tuple not in stock_core:
            novel_core += 1
        if be_tuple not in stock_body_engine:
            novel_body_engine += 1
        if (components.get("body_variant", ""), *be_tuple[1:]) not in stock_variant_engine:
            novel_variant_engine += 1
        selection = report.get("structural_selection")
        if isinstance(selection, Mapping) and (route := selection.get("route")):
            structural_routes[str(route)] += 1

        alternate_count += int(bool((report.get("sources") or {}).get("engine_swapped")))
        measurements["engine_displacement_l"].append(report["engine_displacement_l"])
        source = catalog.find_design((report.get("sources") or {}).get("structural_trim", ""))
        if source is not None and source.source_weight is not None:
            measurements["source_trim_weight_kg"].append(source.source_weight)
        engine_variant_uid = (report.get("sources") or {}).get("engine_variant", "")
        source_engine = engines_by_variant.get(engine_variant_uid)
        if source_engine is not None and source_engine.source_power is not None:
            measurements["source_engine_peak_power"].append(source_engine.source_power)
        extremes["sub_litre_engine"] += int(report["engine_displacement_l"] < 1)
        extremes["engine_at_least_6_l"] += int(report["engine_displacement_l"] >= 6)
        if report.get("paint"):
            distinct_palettes.add(json.dumps(report["paint"], sort_keys=True))

        # Fixtures
        fx = _inspect_fixtures(trim)
        f_count = fx["count"]
        histograms["fixture_count"][f_count] += 1
        fixture_counts.append(float(f_count))
        total_fixtures += f_count
        if f_count > 0:
            nonzero_fixture_designs += 1
        fixture_report = report.get("fixtures")
        placements = fixture_report.get("placements", ()) if isinstance(fixture_report, Mapping) else ()
        if isinstance(placements, (list, tuple)) and placements:
            designs_with_procedural_fixtures += 1
            procedurally_placed_fixtures += len(placements)
        if fx["unmirrored"] > 0:
            asymmetric_fixture_designs += 1
        distinct_fixture_assets.update(fx["assets"])
        fixture_categories.update(fx["categories"])
        for cat, cnt in fx["categories"].items():
            histograms["fixture_category"][cat] += cnt
        mirrored_fixtures += fx["mirrored"]
        unmirrored_fixtures += fx["unmirrored"]
        distinct_positions.update(fx["positions"])
        distinct_rotations.update(fx["rotations"])
        nonzero_rotation_count += fx["nonzero_rotations"]
        distinct_scales.update(fx["scales"])
        all_scale_values.extend(fx["scale_values"])
        non_unit_scale_count += fx["non_unit_scales"]
        extreme_scale_count += fx["extreme_scales"]

        # Body morphs
        bm = _inspect_bones(root, report)
        if bm["bone_entries"]:
            designs_with_bones += 1
            total_bone_entries += len(bm["bone_entries"])
            for b_name, b_val in bm["bone_entries"].items():
                bone_values_seen[b_name].add(b_val)
        bone_vectors_by_design.append(bm["bone_entries"])
        modified_morph_count = bm["reported_modified"]
        reported_modified_bones.update(bm["reported_bones"])
        if modified_morph_count > 0:
            designs_with_modified_morphs += 1
        if bm["extreme_count"] > 0:
            designs_with_extreme_morphs += 1
            total_extreme_morphs += bm["extreme_count"]

        # Repairs
        rep_count, rep_cats = _extract_repairs(report)
        if rep_count > 0:
            repaired_designs += 1
            repairs_attempted += rep_count
            repair_categories.update(rep_cats)

        # Provenance (inherited vs independently generated)
        inh_n, gen_n, s_inh_n, s_gen_n = _extract_provenance(report, f_count, modified_morph_count)
        total_inherited_props += inh_n
        total_generated_props += gen_n
        total_struct_inherited += s_inh_n
        total_struct_generated += s_gen_n

        # Determinism repeat checks
        if index < min(repeat_count, len(corpus)):
            independent = generate_case(seed, uuid5(_JOBS, f"independent/{index}"))
            same_job = generate_case(seed, job_id)
            repeats.append({
                "seed_sha256": report["seed_sha256"],
                "independent_job_identity": independent.trim_uid != result.trim_uid,
                "same_canonical_fingerprint": independent.fingerprint == result.fingerprint,
                "same_canonical_payload": _normalised_payload(independent) == _normalised_payload(result),
                "same_job_byte_roundtrip": same_job.data == result.data,
            })

    wall_seconds, cpu_seconds = perf_counter() - wall_start, process_time() - cpu_start
    completed = len(corpus) - len(failures)
    years_seen = sorted(histograms["year"].keys())
    bones_varied_names = {name for name, vals in bone_values_seen.items() if len(vals) >= 2} | reported_modified_bones

    # If no explicit morph extreme counts were reported, detect large world-space 3D bone vector
    # deviations (>= 25.0 units from per-bone median) across designs sharing the same bone name.
    if total_extreme_morphs == 0 and bone_vectors_by_design:
        bone_medians: dict[str, tuple[float, ...]] = {}
        for b_name, vals in bone_values_seen.items():
            if len(vals) >= 2:
                vecs = [v for v in vals if len(v) == 3 and any(abs(c) > 2.0 for c in v)]
                if len(vecs) >= 2:
                    bone_medians[b_name] = tuple(median(v[i] for v in vecs) for i in range(3))
        if bone_medians:
            for design_bones in bone_vectors_by_design:
                design_ext = 0
                for b_name, vec in design_bones.items():
                    med = bone_medians.get(b_name)
                    if med is not None and len(vec) == 3:
                        dist = math.sqrt(sum((vec[i] - med[i]) ** 2 for i in range(3)))
                        if dist >= 25.0:
                            design_ext += 1
                if design_ext > 0:
                    total_extreme_morphs += design_ext
                    designs_with_extreme_morphs += 1
    all_repeat_passed = all(
        all(check[field] for field in (
            "independent_job_identity", "same_canonical_fingerprint",
            "same_canonical_payload", "same_job_byte_roundtrip",
        ))
        for check in repeats
    )

    return {
        "scope": "offline design generation and serialization",
        "catalog_fingerprint": catalog.fingerprint,
        "automation_build": build_id,
        "generation_profile": profile,
        "edge_biased": edge,
        "attempted": len(corpus),
        "completed": completed,
        "failed": len(failures),
        "repaired": repaired_designs,
        "skipped": 0,
        "failures": failures,
        "distinct_design_fingerprints": len(fingerprints),
        "distinct_paint_palettes": len(distinct_palettes),
        "alternate_engine_count": alternate_count,
        "mechanical_subsystem_design_counts": dict(sorted(mechanical_subsystems.items())),
        "repairs_attempted": repairs_attempted,
        "diversity": {
            "unique_body_families": len(histograms["body_family"]),
            "unique_body_variants": len(histograms["body_variant"]),
            "unique_engine_architectures": len(histograms["engine_layout"]),
            "unique_aspirations": len(histograms["aspiration"]),
            "unique_drivetrains": len(histograms["drivetrain"]),
            "unique_gearboxes": len(histograms["transmission"]),
            "unique_chassis_types": len(histograms["chassis"]),
            "unique_front_suspensions": len(histograms["front_suspension"]),
            "unique_rear_suspensions": len(histograms["rear_suspension"]),
            "unique_years": len(years_seen),
            "year_span": [years_seen[0], years_seen[-1]] if years_seen else None,
        },
        "novelty": {
            "novel_mechanical_combinations": novel_full,
            "stock_matching_combinations": stock_matching,
            "novel_combination_rate": _rate(novel_full, completed),
            "donor_dependence_rate": _rate(stock_matching, completed),
            "novel_core_combinations": novel_core,
            "novel_body_engine_pairs": novel_body_engine,
            "novel_body_variant_engine_pairs": novel_variant_engine,
            "distinct_mechanical_combinations": len(distinct_mech_combos),
            "structural_selection_routes": dict(sorted(structural_routes.items())),
        },
        "fixtures": {
            "total_fixtures": total_fixtures,
            "nonzero_fixture_designs": nonzero_fixture_designs,
            "designs_with_procedural_fixtures": designs_with_procedural_fixtures,
            "procedurally_placed_fixtures": procedurally_placed_fixtures,
            "procedural_fixture_rate": _rate(designs_with_procedural_fixtures, completed),
            "zero_fixture_designs": completed - nonzero_fixture_designs,
            "nonzero_fixture_rate": _rate(nonzero_fixture_designs, completed),
            "fixture_count_summary": _summary(fixture_counts),
            "distinct_fixture_assets": len(distinct_fixture_assets),
            "distinct_fixture_categories": len(fixture_categories),
            "category_distribution": dict(sorted(fixture_categories.items())),
            "mirrored_fixture_count": mirrored_fixtures,
            "unmirrored_fixture_count": unmirrored_fixtures,
            "asymmetric_fixture_designs": asymmetric_fixture_designs,
            "distinct_positions": len(distinct_positions),
            "distinct_rotations": len(distinct_rotations),
            "nonzero_rotation_count": nonzero_rotation_count,
            "distinct_scales": len(distinct_scales),
            "non_unit_scale_count": non_unit_scale_count,
            "extreme_scale_count": extreme_scale_count,
            "scale_summary": _summary(all_scale_values),
        },
        "morphs": {
            "designs_with_bones": designs_with_bones,
            "designs_with_modified_morphs": designs_with_modified_morphs,
            "distinct_bone_names": len(set(bone_values_seen) | reported_modified_bones),
            "bones_varied": len(bones_varied_names),
            "total_bone_entries": total_bone_entries,
            "extreme_morph_count": total_extreme_morphs,
            "designs_with_extreme_morphs": designs_with_extreme_morphs,
        },
        "repairs": {
            "repaired_designs": repaired_designs,
            "repairs_attempted": repairs_attempted,
            "repair_frequency": _rate(repaired_designs, len(corpus)),
            "categories": dict(sorted(repair_categories.items())),
        },
        "property_provenance": {
            "total_inherited_properties": total_inherited_props,
            "total_generated_properties": total_generated_props,
            "mean_inherited_per_design": round(total_inherited_props / completed, 4) if completed else 0.0,
            "mean_generated_per_design": round(total_generated_props / completed, 4) if completed else 0.0,
            "inherited_property_ratio": _rate(total_inherited_props, total_inherited_props + total_generated_props),
            "generated_property_ratio": _rate(total_generated_props, total_inherited_props + total_generated_props),
            "structural_inherited_properties": total_struct_inherited,
            "structural_generated_properties": total_struct_generated,
            "structural_generated_ratio": _rate(total_struct_generated, total_struct_inherited + total_struct_generated),
        },
        "repeat_checks": repeats,
        "repeat_summary": {
            "checked": len(repeats),
            "passed": sum(
                all(check[field] for field in (
                    "independent_job_identity", "same_canonical_fingerprint",
                    "same_canonical_payload", "same_job_byte_roundtrip",
                ))
                for check in repeats
            ),
            "all_passed": all_repeat_passed,
        },
        "wall_seconds": round(wall_seconds, 4),
        "cpu_seconds": round(cpu_seconds, 4),
        "total_generated_bytes": total_bytes,
        "distributions": {field: dict(sorted(counts.items())) for field, counts in sorted(histograms.items())},
        "measurements": {field: _summary(values) for field, values in sorted(measurements.items())},
        "extremes": dict(extremes),
    }


def extract_stage_timings(timings: Mapping[str, Any] | None) -> dict[str, float]:
    """Normalize per-stage durations from either direct stage keys or JobService cumulative keys."""
    if not isinstance(timings, Mapping):
        return {}
    out: dict[str, float] = {}

    def _num(key: str) -> float | None:
        v = timings.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
            return float(v)
        return None

    if (v := _num("construction_seconds")) is not None:
        out["construction_seconds"] = round(v, 4)

    # Direct per-stage keys take precedence when provided.
    for stage in ("import_seconds", "calculation_seconds", "export_seconds", "validation_seconds", "total_seconds"):
        if (v := _num(stage)) is not None:
            out[stage] = round(v, 4)

    # Derive stage deltas from JobService's cumulative native_through_*_seconds markers.
    t_imp = _num("native_through_importing_seconds")
    t_calc = _num("native_through_calculating_seconds")
    t_exp = _num("native_through_exporting_seconds")
    t_val = _num("native_and_validation_seconds")

    if "import_seconds" not in out and t_imp is not None:
        out["import_seconds"] = round(t_imp, 4)
    if "calculation_seconds" not in out and t_calc is not None:
        prev = t_imp if t_imp is not None else 0.0
        out["calculation_seconds"] = round(max(0.0, t_calc - prev), 4)
    if "export_seconds" not in out and t_exp is not None:
        prev = t_calc if t_calc is not None else (t_imp if t_imp is not None else 0.0)
        out["export_seconds"] = round(max(0.0, t_exp - prev), 4)
    if "validation_seconds" not in out and t_val is not None:
        prev = t_exp if t_exp is not None else (t_calc if t_calc is not None else 0.0)
        out["validation_seconds"] = round(max(0.0, t_val - prev), 4)

    return out


def _native_results_match(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None, rel_tol: float = 1e-4) -> bool | None:
    if not isinstance(first, Mapping) or not isinstance(second, Mapping):
        return None
    keys = ("peak_power_kw", "peak_torque_nm", "max_rpm", "weight_kg")
    compared = 0
    for key in keys:
        a, b = first.get(key), second.get(key)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            compared += 1
            if not math.isclose(float(a), float(b), rel_tol=rel_tol, abs_tol=1e-4):
                return False
    return True if compared > 0 else None


def _make_service_runner(service: Any, *, poll_interval: float, job_timeout: float) -> Callable[[str, bool], dict[str, Any]]:
    terminal = {"complete", "failed", "paused", "cancelled", "skipped"}

    def _run_one(seed: str, edge: bool) -> dict[str, Any]:
        started = service.start(seed, edge_biased=edge, export=True)
        job_id = started["job_id"]
        deadline = monotonic() + job_timeout
        while True:
            state = service.status(job_id)
            if state.get("status") in terminal:
                return service.report(job_id, reveal=True)
            if monotonic() >= deadline:
                service.cancel(job_id)
                report = service.report(job_id, reveal=True)
                report["status"] = "failed"
                report["error"] = {"code": "benchmark_timeout", "message": f"Job exceeded {job_timeout}s timeout."}
                return report
            sleep(poll_interval)

    return _run_one


def run_live_benchmark(
    *,
    runner: Callable[[str, bool], Mapping[str, Any]] | None = None,
    service: Any = None,
    seeds: Sequence[str] | None = None,
    count: int = 10,
    edge: bool = True,
    repeat_count: int = 3,
    build_id: str | None = None,
    process_sampler: Callable[[], Mapping[str, Any] | None] | None = None,
    poll_interval: float = 1.0,
    job_timeout: float = 600.0,
) -> dict[str, Any]:
    """Run a Gate E live-batch benchmark and record completed, failed, repaired, and skipped separately."""
    if runner is None and service is None:
        raise ValueError("Provide either a live runner callable or a JobService instance")
    if runner is not None and service is not None:
        raise ValueError("Provide either runner or service, not both")
    if repeat_count < 0:
        raise ValueError("Repeat count must be nonnegative")

    corpus = tuple(seeds) if seeds is not None else live_benchmark_seeds(count)
    if not corpus or len(set(corpus)) != len(corpus):
        raise ValueError("Live benchmark requires a nonempty collection of distinct seeds")

    execute = runner if runner is not None else _make_service_runner(
        service, poll_interval=poll_interval, job_timeout=job_timeout
    )
    sampler = process_sampler if process_sampler is not None else sample_process_metrics

    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    skipped_records: list[dict[str, Any]] = []
    repeat_checks: list[dict[str, Any]] = []
    stage_timings: dict[str, list[float]] = defaultdict(list)
    repair_categories: Counter[str] = Counter()
    process_samples: list[dict[str, Any]] = []
    fingerprints: set[str] = set()

    completed = 0
    failed = 0
    repaired = 0
    skipped = 0
    repairs_attempted = 0

    wall_start = perf_counter()
    before_sample = sampler()
    if isinstance(before_sample, Mapping):
        process_samples.append(dict(before_sample))

    def _run_case(seed: str, *, is_repeat: bool = False) -> dict[str, Any]:
        seed_hash = root_seed(seed).hex()
        case_start = perf_counter()
        try:
            raw = dict(execute(seed, edge))
        except Exception as exc:
            raw = {
                "status": "failed",
                "phase": "runner_exception",
                "error": {"code": type(exc).__name__, "message": str(exc)},
                "timings": {},
            }
        elapsed_s = round(perf_counter() - case_start, 4)
        sample = sampler()
        if isinstance(sample, Mapping):
            process_samples.append(dict(sample))

        status = str(raw.get("status", "failed"))
        design_report = raw.get("design") if isinstance(raw.get("design"), Mapping) else {}
        rep_count, rep_cats = _extract_repairs(raw if "repairs" in raw or "repair_count" in raw else design_report)
        timings = extract_stage_timings(raw.get("timings"))
        timings.setdefault("total_seconds", elapsed_s)

        return {
            "seed_sha256": seed_hash,
            "is_repeat": is_repeat,
            "job_id": raw.get("job_id"),
            "status": status,
            "phase": raw.get("phase"),
            "stages": raw.get("stages"),
            "fingerprint": raw.get("fingerprint") or design_report.get("fingerprint"),
            "repaired": rep_count > 0 or bool(raw.get("repaired")),
            "repair_count": rep_count,
            "repair_categories": dict(sorted(rep_cats.items())),
            "error": raw.get("error"),
            "message": raw.get("message"),
            "skip_reason": raw.get("skip_reason") or raw.get("message") if status == "skipped" else None,
            "timings": timings,
            "native_results": raw.get("native_results"),
            "zip_validation": raw.get("zip_validation"),
            "process_sample": dict(sample) if isinstance(sample, Mapping) else None,
        }

    for seed in corpus:
        rec = _run_case(seed, is_repeat=False)
        records.append(rec)
        if rec["status"] == "complete":
            completed += 1
            if rec["fingerprint"]:
                fingerprints.add(str(rec["fingerprint"]))
        elif rec["status"] == "skipped":
            skipped += 1
            skipped_records.append({
                "seed_sha256": rec["seed_sha256"],
                "job_id": rec["job_id"],
                "reason": rec["skip_reason"],
            })
        else:
            failed += 1
            failures.append({
                "seed_sha256": rec["seed_sha256"],
                "job_id": rec["job_id"],
                "status": rec["status"],
                "phase": rec["phase"],
                "error": rec["error"],
                "message": rec["message"],
            })

        if rec["repaired"]:
            repaired += 1
            repairs_attempted += max(1, rec["repair_count"])
            repair_categories.update(rec["repair_categories"])

        for stage_key, stage_val in rec["timings"].items():
            stage_timings[stage_key].append(stage_val)

    for index in range(min(repeat_count, len(corpus))):
        initial = records[index]
        repeat_rec = _run_case(corpus[index], is_repeat=True)
        independent_id = (
            initial["job_id"] is not None
            and repeat_rec["job_id"] is not None
            and initial["job_id"] != repeat_rec["job_id"]
        )
        same_fp = (
            initial["fingerprint"] is not None
            and repeat_rec["fingerprint"] is not None
            and initial["fingerprint"] == repeat_rec["fingerprint"]
        )
        first_zip, last_zip = initial["zip_validation"], repeat_rec["zip_validation"]
        first_model = first_zip.get("model") if isinstance(first_zip, Mapping) else None
        last_model = last_zip.get("model") if isinstance(last_zip, Mapping) else None
        first_sha = first_zip.get("sha256") if isinstance(first_zip, Mapping) else None
        last_sha = last_zip.get("sha256") if isinstance(last_zip, Mapping) else None
        repeat_checks.append({
            "seed_sha256": initial["seed_sha256"],
            "initial_job_id": initial["job_id"],
            "repeat_job_id": repeat_rec["job_id"],
            "initial_status": initial["status"],
            "repeat_status": repeat_rec["status"],
            "both_completed": initial["status"] == "complete" and repeat_rec["status"] == "complete",
            "independent_job_identity": independent_id,
            "same_canonical_fingerprint": same_fp,
            "native_results_match": _native_results_match(initial["native_results"], repeat_rec["native_results"]),
            "distinct_exported_models": first_model != last_model if first_model and last_model else None,
            "distinct_zip_hashes": first_sha != last_sha if first_sha and last_sha else None,
            "timings": repeat_rec["timings"],
        })

    wall_seconds = round(perf_counter() - wall_start, 4)

    ws_values = [float(s["working_set_bytes"]) for s in process_samples if isinstance(s.get("working_set_bytes"), (int, float))]
    peak_ws_values = [int(s["peak_working_set_bytes"]) for s in process_samples if isinstance(s.get("peak_working_set_bytes"), (int, float))]
    cpu_values = [float(s["cpu_seconds"]) for s in process_samples if isinstance(s.get("cpu_seconds"), (int, float))]

    # Accumulate positive CPU deltas across contiguous PID sets so mid-batch Automation restarts do not zero out CPU time.
    cpu_delta_total: float | None = None
    pid_restarts = 0
    pids_seen: set[int] = set()
    prev_pids: tuple[int, ...] | None = None
    prev_cpu: float | None = None
    for s in process_samples:
        raw_pids = s.get("pids")
        curr_pids = tuple(sorted(int(p) for p in raw_pids)) if isinstance(raw_pids, (list, tuple)) else ()
        pids_seen.update(curr_pids)
        curr_cpu = float(s["cpu_seconds"]) if isinstance(s.get("cpu_seconds"), (int, float)) else None
        if prev_pids is not None and curr_pids != prev_pids:
            pid_restarts += 1
            prev_cpu = curr_cpu
        elif curr_cpu is not None and prev_cpu is not None:
            cpu_delta_total = (cpu_delta_total or 0.0) + max(0.0, curr_cpu - prev_cpu)
            prev_cpu = curr_cpu
        elif curr_cpu is not None:
            prev_cpu = curr_cpu
        prev_pids = curr_pids

    proc_summary: dict[str, Any] = {
        "samples_collected": len(process_samples),
        "pids_seen": sorted(pids_seen),
        "pid_restarts": pid_restarts,
        "working_set_bytes": _summary(ws_values),
        "max_peak_working_set_bytes": max(peak_ws_values) if peak_ws_values else None,
        "cpu_seconds": _summary(cpu_values),
        "cpu_seconds_delta": round(cpu_delta_total, 4) if cpu_delta_total is not None else None,
    }

    def _repeat_passed(check: Mapping[str, Any]) -> bool:
        return bool(
            check["both_completed"]
            and check["independent_job_identity"]
            and check["same_canonical_fingerprint"]
            and check["native_results_match"] is True
            and check["distinct_exported_models"] is not False
            and check["distinct_zip_hashes"] is not False
        )

    return {
        "scope": "live native import, calculation, export, and validation",
        "automation_build": build_id,
        "edge_biased": edge,
        "attempted": len(corpus),
        "completed": completed,
        "failed": failed,
        "repaired": repaired,
        "skipped": skipped,
        "distinct_design_fingerprints": len(fingerprints),
        "repairs": {
            "repaired_designs": repaired,
            "repairs_attempted": repairs_attempted,
            "repair_frequency": _rate(repaired, len(corpus)),
            "categories": dict(sorted(repair_categories.items())),
        },
        "stage_timings": {stage: _summary(vals) for stage, vals in sorted(stage_timings.items())},
        "automation_process_metrics": proc_summary,
        "repeat_checks": repeat_checks,
        "repeat_summary": {
            "checked": len(repeat_checks),
            "passed": sum(_repeat_passed(c) for c in repeat_checks),
            "all_passed": all(_repeat_passed(c) for c in repeat_checks),
        },
        "failures": failures,
        "skipped_records": skipped_records,
        "records": records,
        "wall_seconds": wall_seconds,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="Installed Automation Competitors.db path")
    parser.add_argument("--build", required=True, help="Installed Steam Automation build ID")
    parser.add_argument("--count", type=int, default=100, help="Number of distinct seeds")
    parser.add_argument("--repeats", type=int, default=3, help="Number of independent determinism repeats")
    parser.add_argument("--palette", type=Path, help="Optional reference .car for paint definitions")
    parser.add_argument("--ordinary", action="store_true", help="Use ordinary sampling")
    parser.add_argument("--profile", choices=GENERATION_PROFILES, default=BASELINE_PROFILE, help="Select the offline generation profile")
    parser.add_argument("--output", type=Path, help="Optional path to write JSON report")
    args = parser.parse_args()
    start = perf_counter()
    catalog = load_catalog(args.catalog)
    load_ms = (perf_counter() - start) * 1000
    result = run_diversity_benchmark(
        catalog,
        args.build,
        count=args.count,
        palette_path=args.palette,
        edge=not args.ordinary,
        repeat_count=args.repeats,
        profile=args.profile,
    )
    result["catalog_load_ms"] = round(load_ms, 4)
    result["process_peak_working_set_bytes"] = _peak_working_set()
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    if result["failed"] or not result["repeat_summary"]["all_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
