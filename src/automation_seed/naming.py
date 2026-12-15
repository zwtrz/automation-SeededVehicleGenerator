"""Presentation only. The original seed and internal resource paths stay distinct."""

import json
import re
import unicodedata
from zipfile import ZipFile, ZipInfo


def display_name(seed):
    clean = "".join(
        " " if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in seed
    )
    return clean[:96].strip() or "Untitled"


def zip_name(seed):
    stem = re.sub(r'[\s<>:"/\\|?*]+', "_", display_name(seed)).strip(". _")
    stem = (
        stem.encode("utf-16-le")[:144].decode("utf-16-le", "ignore").rstrip(" .")
        or "Untitled"
    )
    if re.fullmatch(
        r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$",
        stem.split(".")[0].strip(),
        re.I,
    ):
        stem = "_" + stem
    return stem + ".zip"


def name_export(source, target, model, seed, profile, gearing_version=None):
    name = display_name(seed)
    root = f"vehicles/{model}/"
    metadata = {
        "name": name,
        "title": name,
        "seed": seed,
        "profile": profile,
        "model": model,
    }
    with ZipFile(source) as src, ZipFile(target, "x") as dst:
        from .gearing import tune, VERSION

        changes = tune(src, model, seed) if gearing_version == VERSION else {}
        if gearing_version in ("optimized-v1", "optimized-v2"):
            from .optimizer import optimize
            if gearing_version == "optimized-v2":
                from .optimizer import optimize_v2 as optimize
            try:
                changes, metadata["optimization"] = optimize(src, model)
            except (KeyError, ValueError, TypeError, IndexError, StopIteration, ArithmeticError) as exc:
                metadata["optimizer_skipped"] = str(exc) or "Unsupported powertrain data"
        metadata.update(gearing_version=gearing_version, gearing_adjusted=bool(changes))
        src.getinfo(root + "info.json")
        for entry in src.infolist():
            data = changes.get(entry.filename) or src.read(entry)
            if entry.filename.startswith(root) and re.fullmatch(
                r"info(?:_[^/]+)?\.json", entry.filename[len(root) :]
            ):
                obj = json.loads(data)
                obj[
                    "Name" if entry.filename == root + "info.json" else "Configuration"
                ] = name
                data = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
            if entry.filename != f"mod_info/{model}/info.json":
                dst.writestr(entry, data, compresslevel=1)
        dst.writestr(ZipInfo(f"mod_info/{model}/info.json"), json.dumps(metadata))
    return {key:metadata[key] for key in ("gearing_version","gearing_adjusted","optimizer_skipped","optimization")
            if key in metadata}
