"""Portable candidate identity. Native acceptance and ZIP bytes remain external."""
import base64
import hashlib
import json
import re

from .gearing import VERSION


def record(job):
    design = job["design"]
    return dict(revision=1, seed=job["seed"], profile=job["generation_profile"],
                options=job.get("generation_options", {}), edge=job["edge_biased"],
                attempt=job.get("candidate_index", 0), gearing=job.get("gearing_version"),
                build=design["automation_build"], catalog=design["catalog_fingerprint"],
                ratios=(job.get("gear_audit") or {}).get("optimization", {}).get("proposed"),
                candidate=job["fingerprint"])


def _pack(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > 65536:
        raise ValueError("Replay exceeds 64 KiB.")
    payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"AS1.{payload}.{hashlib.sha256(raw).hexdigest()[:16]}"


def encode(job):
    return _pack(record(job))


def decode(code):
    from .jobs import normalize_generation_options, GENERATION_PROFILES
    try:
        if len(code) > 87500:
            raise ValueError
        _, payload, _ = code.split(".")
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(data, dict) or _pack(data) != code:
            raise ValueError
        # Early AS1 codes predate optimized ratios.
        if data.get("gearing") in (None, VERSION):
            data.setdefault("ratios", None)
        if (not data
                or set(data) != set("revision seed profile options edge attempt gearing build catalog candidate ratios".split())
                or (data["ratios"] is not None and (not isinstance(data["ratios"], list)
                    or not 2 <= len(data["ratios"]) <= 32
                    or not all(type(n) in (float,int) and 0<n<=100 for n in data["ratios"])))
                or type(data["revision"]) is not int or data["revision"] != 1
                or type(data["edge"]) is not bool or type(data["attempt"]) is not int
                or not 0 <= data["attempt"] < 8 or data["profile"] not in GENERATION_PROFILES
                or data["gearing"] not in (None, VERSION, "optimized-v1", "optimized-v2", "chaos-v1")
                or not re.fullmatch("[0-9a-f]{64}", data["candidate"])
                or normalize_generation_options(data["options"]) != data["options"]):
            raise ValueError
        data["seed"].encode("utf8")
        return data
    except (ValueError, TypeError, AttributeError, RuntimeError, RecursionError):
        raise ValueError("Invalid, damaged or unsupported AS1 replay code.") from None
