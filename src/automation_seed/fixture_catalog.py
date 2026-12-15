"""Deterministic vanilla Automation exterior fixture & rim catalog extractor and loader."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import struct
import zlib

from .environment import discover

_CATALOG_SCHEMA_VERSION = 1
_DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "data" / "exterior_fixtures.json"
_GUID_RE = re.compile(r"^[0-9A-F]{32}$")
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)\s*$")
_DECADE_RE = re.compile(r"(?:^|[/_\-])((?:19|20)\d{2}|\d{2}s)(?:[/_\-]|$)", re.IGNORECASE)

_ALLOWED_EXTERIOR_CATEGORIES = frozenset({
    "EFixtureType::EFT_HEADLIGHT",
    "EFixtureType::EFT_TAILLIGHT",
    "EFixtureType::EFT_GRILL",
    "EFixtureType::EFT_BUMPER_BAR",
    "EFixtureType::EFT_LIP",
    "EFixtureType::EFT_HANDLE",
    "EFixtureType::EFT_MIRROR",
    "EFixtureType::EFT_EXHAUST",
    "EFixtureType::EFT_NUMBER_PLATE",
    "EFixtureType::EFT_WING",
    "EFixtureType::EFT_SPOILER",
    "EFixtureType::EFT_Scoop",
    "EFixtureType::EFT_VENT",
    "EFixtureType::EFT_INDICATOR",
    "EFixtureType::EFT_FUELCAP_DOOR",
    "EFixtureType::EFT_AERIAL",
    "EFixtureType::EFT_TOW_HOOK",
    "EFixtureType::EFT_WINDOW",
    "EFixtureType::EFT_TRIM_MISC",
})

_DEFAULT_SIZE_BY_ROLE: dict[str, tuple[float, float, float]] = {
    "headlight": (34.0, 12.0, 18.0),
    "taillight": (36.0, 10.0, 16.0),
    "grille": (76.0, 8.0, 24.0),
    "bumper": (125.0, 18.0, 18.0),
    "front_lip": (110.0, 20.0, 10.0),
    "rear_diffuser": (110.0, 18.0, 18.0),
    "door_handle": (16.0, 4.0, 5.0),
    "mirror": (16.0, 12.0, 10.0),
    "exhaust": (12.0, 20.0, 10.0),
    "license_plate": (46.0, 2.0, 12.0),
    "fuel_cap": (12.0, 2.0, 12.0),
    "spoiler": (115.0, 16.0, 10.0),
    "wing": (135.0, 38.0, 34.0),
    "hood_scoop": (42.0, 8.0, 48.0),
    "hood_vent": (24.0, 4.0, 22.0),
    "side_vent": (26.0, 6.0, 14.0),
    "fog_light": (16.0, 8.0, 10.0),
    "roof_rail": (5.0, 8.0, 130.0),
    "sunroof": (88.0, 6.0, 56.0),
    "mud_flap": (3.0, 18.0, 26.0),
    "fender_flare": (20.0, 12.0, 68.0),
    "aerial": (4.0, 4.0, 28.0),
    "tow_hook": (8.0, 18.0, 10.0),
    "wiper": (64.0, 6.0, 5.0),
    "louver": (90.0, 12.0, 58.0),
    "utility_misc": (20.0, 10.0, 20.0),
    "tailfin": (12.0, 45.0, 24.0),
    "trim_accent": (42.0, 3.0, 4.0),
}


@dataclass(frozen=True)
class ExteriorFixture:
    """Verified real vanilla Automation exterior fixture asset."""

    guid: str
    category: str
    role: str
    path: str
    name: str
    family_guid: str | None
    year: int | None
    cardinal: bool
    conforming: bool
    additional: bool
    breakable: bool
    approx_size: tuple[float, float, float]
    style_tags: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "guid": self.guid,
            "category": self.category,
            "role": self.role,
            "path": self.path,
            "name": self.name,
            "family_guid": self.family_guid,
            "year": self.year,
            "cardinal": self.cardinal,
            "conforming": self.conforming,
            "additional": self.additional,
            "breakable": self.breakable,
            "approx_size": [round(v, 2) for v in self.approx_size],
            "style_tags": list(self.style_tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ExteriorFixture":
        size = data["approx_size"]
        if not isinstance(size, (list, tuple)) or len(size) != 3:
            raise ValueError(f"Invalid approx_size for fixture {data.get('guid')}")
        guid = str(data["guid"]).upper()
        if not _GUID_RE.fullmatch(guid):
            raise ValueError(f"Invalid fixture GUID: {guid!r}")
        return cls(
            guid=guid,
            category=str(data["category"]),
            role=str(data["role"]),
            path=str(data["path"]),
            name=str(data["name"]),
            family_guid=str(data["family_guid"]).upper() if data.get("family_guid") else None,
            year=int(data["year"]) if data.get("year") is not None else None,
            cardinal=bool(data["cardinal"]),
            conforming=bool(data["conforming"]),
            additional=bool(data["additional"]),
            breakable=bool(data["breakable"]),
            approx_size=(float(size[0]), float(size[1]), float(size[2])),
            style_tags=tuple(sorted({str(tag) for tag in (data.get("style_tags") or ())})),
        )


@dataclass(frozen=True)
class VanillaRim:
    """Verified real vanilla Automation wheel rim asset."""

    guid: str
    name: str
    family_guid: str | None
    style_tags: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "guid": self.guid,
            "name": self.name,
            "family_guid": self.family_guid,
            "style_tags": list(self.style_tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "VanillaRim":
        guid = str(data["guid"]).upper()
        if not _GUID_RE.fullmatch(guid):
            raise ValueError(f"Invalid rim GUID: {guid!r}")
        return cls(
            guid=guid,
            name=str(data["name"]),
            family_guid=str(data["family_guid"]).upper() if data.get("family_guid") else None,
            style_tags=tuple(sorted({str(tag) for tag in (data.get("style_tags") or ())})),
        )


class ExteriorCatalog:
    """Indexed, deterministic catalog of real vanilla exterior fixtures and rims."""

    def __init__(
        self,
        fixtures: tuple[ExteriorFixture, ...],
        rims: tuple[VanillaRim, ...] = (),
        *,
        source_build: str = "unknown",
        schema_version: int = _CATALOG_SCHEMA_VERSION,
    ) -> None:
        self.schema_version = int(schema_version)
        self.source_build = str(source_build)
        self.fixtures = tuple(sorted(fixtures, key=lambda item: (item.role, item.category, item.guid)))
        self.rims = tuple(sorted(rims, key=lambda item: item.guid))

        self._by_guid: dict[str, ExteriorFixture] = {}
        by_role: dict[str, list[ExteriorFixture]] = defaultdict(list)
        by_cat: dict[str, list[ExteriorFixture]] = defaultdict(list)
        for item in self.fixtures:
            if item.guid in self._by_guid:
                raise ValueError(f"Duplicate fixture GUID in exterior catalog: {item.guid}")
            self._by_guid[item.guid] = item
            by_role[item.role].append(item)
            by_cat[item.category].append(item)

        self._by_role = {role: tuple(items) for role, items in sorted(by_role.items())}
        self._by_category = {cat: tuple(items) for cat, items in sorted(by_cat.items())}
        self._rims_by_guid = {rim.guid: rim for rim in self.rims}

        canonical = json.dumps(
            {
                "schema_version": self.schema_version,
                "fixtures": [item.to_dict() for item in self.fixtures],
                "rims": [rim.to_dict() for rim in self.rims],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        self.fingerprint = hashlib.sha256(canonical).hexdigest()

    def roles(self) -> tuple[str, ...]:
        return tuple(self._by_role.keys())

    def categories(self) -> tuple[str, ...]:
        return tuple(self._by_category.keys())

    def by_guid(self, guid: str) -> ExteriorFixture | None:
        return self._by_guid.get(guid.upper())

    def by_role(self, role: str) -> tuple[ExteriorFixture, ...]:
        return self._by_role.get(role, ())

    def by_category(self, category: str) -> tuple[ExteriorFixture, ...]:
        return self._by_category.get(category, ())

    def query(
        self,
        role: str,
        *,
        preferred_tags: tuple[str, ...] = (),
        avoid_tags: tuple[str, ...] = (),
        year: int | None = None,
        require_conforming: bool = False,
    ) -> tuple[ExteriorFixture, ...]:
        """Return matching fixtures ordered deterministically by affinity score."""
        pool = self.by_role(role)
        if require_conforming:
            conf = tuple(item for item in pool if item.conforming)
            if conf:
                pool = conf
        if not pool:
            return ()
        pref = set(preferred_tags)
        avoid = set(avoid_tags)

        def score(item: ExteriorFixture) -> tuple[int, str]:
            tags = set(item.style_tags)
            pts = len(tags & pref) * 3 - len(tags & avoid) * 4
            if year is not None and item.year is not None:
                diff = abs(item.year - year)
                if diff <= 12:
                    pts += 2
                elif diff <= 25:
                    pts += 1
                elif diff >= 45:
                    pts -= 2
            return (-pts, item.guid)

        return tuple(sorted(pool, key=score))

    def query_rims(self, *, preferred_tags: tuple[str, ...] = ()) -> tuple[VanillaRim, ...]:
        if not self.rims:
            return ()
        pref = set(preferred_tags)
        return tuple(sorted(self.rims, key=lambda r: (-len(set(r.style_tags) & pref), r.guid)))

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "source_build": self.source_build,
            "fingerprint": self.fingerprint,
            "fixtures": [item.to_dict() for item in self.fixtures],
            "rims": [rim.to_dict() for rim in self.rims],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ExteriorCatalog":
        fixtures = tuple(ExteriorFixture.from_dict(item) for item in data.get("fixtures", ()))
        rims = tuple(VanillaRim.from_dict(item) for item in data.get("rims", ()))
        return cls(
            fixtures,
            rims,
            source_build=str(data.get("source_build", "unknown")),
            schema_version=int(data.get("schema_version", _CATALOG_SCHEMA_VERSION)),
        )


# ---------------------------------------------------------------------------
# Self-contained UE4.27 Pak v11 + AssetRegistry.bin + FixturePreviewCPP reader
# ---------------------------------------------------------------------------

def _read_fstring(buf: bytes, off: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<i", buf, off)
    off += 4
    if length == 0:
        return "", off
    if length > 0:
        return buf[off:off + length - 1].decode("utf-8", "replace"), off + length
    n = -length
    return buf[off:off + (n - 1) * 2].decode("utf-16-le", "replace"), off + n * 2


class _PakV11:
    """Minimal read-only UE 4.27 Pak v11 reader."""

    def __init__(self, path: Path) -> None:
        self.path = path
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 512))
            tail = fh.read(min(size, 512))
        rel = tail.rfind(struct.pack("<I", 0x5A6F12E1))
        if rel == -1:
            raise ValueError(f"Not a UE4 pak file: {path}")
        self.version, self.index_offset, self.index_size = struct.unpack_from("<Iqq", tail, rel + 4)
        comp_off = rel + 44
        self.compression_methods: list[str] = []
        while comp_off + 32 <= len(tail):
            name = tail[comp_off:comp_off + 32].split(b"\x00", 1)[0].decode("ascii", "replace")
            if name:
                self.compression_methods.append(name)
            comp_off += 32

        with path.open("rb") as fh:
            fh.seek(self.index_offset)
            idx = fh.read(self.index_size)
        off = 0
        _, off = _read_fstring(idx, off)
        _, _, has_phi = struct.unpack_from("<iQi", idx, off)
        off += 16 + (36 if has_phi else 0)
        (has_fdi,) = struct.unpack_from("<i", idx, off)
        off += 4
        fdi_off = fdi_size = 0
        if has_fdi:
            fdi_off, fdi_size = struct.unpack_from("<qq", idx, off)
            off += 36
        (encoded_size,) = struct.unpack_from("<i", idx, off)
        off += 4
        self.encoded_entries = idx[off:off + encoded_size]
        self.entries: dict[str, int] = {}
        if has_fdi and fdi_size > 0:
            with path.open("rb") as fh:
                fh.seek(fdi_off)
                fdi = fh.read(fdi_size)
            doff = 0
            (dir_count,) = struct.unpack_from("<i", fdi, doff)
            doff += 4
            for _ in range(dir_count):
                dname, doff = _read_fstring(fdi, doff)
                (fcount,) = struct.unpack_from("<i", fdi, doff)
                doff += 4
                for _ in range(fcount):
                    fname, doff = _read_fstring(fdi, doff)
                    (loc,) = struct.unpack_from("<i", fdi, doff)
                    doff += 4
                    self.entries[(dname + fname).lstrip("/")] = loc

    def _entry_offset(self, loc: int) -> int:
        if loc < 0:
            raise ValueError(f"Unsupported unencoded pak entry loc={loc}")
        buf = self.encoded_entries
        (flags,) = struct.unpack_from("<I", buf, loc)
        off = loc + 4
        if (flags & 0x3F) == 0x3F:
            off += 4
        if (flags >> 31) & 1:
            return struct.unpack_from("<I", buf, off)[0]
        return struct.unpack_from("<Q", buf, off)[0]

    def read_file(self, rel_path: str, fh=None) -> bytes:
        offset = self._entry_offset(self.entries[rel_path])
        close_after = fh is None
        if fh is None:
            fh = self.path.open("rb")
        try:
            fh.seek(offset)
            hdr = fh.read(48)
            _, _, uncomp, comp_idx = struct.unpack_from("<qqqI", hdr, 0)
            blocks = []
            if comp_idx != 0:
                (bcount,) = struct.unpack("<i", fh.read(4))
                for _ in range(bcount):
                    blocks.append(struct.unpack("<qq", fh.read(16)))
            fh.read(5)
            if comp_idx == 0:
                return fh.read(uncomp)
            method = self.compression_methods[comp_idx - 1] if 1 <= comp_idx <= len(self.compression_methods) else ""
            if method.lower() != "zlib":
                raise NotImplementedError(f"Unsupported pak compression: {method}")
            out = bytearray()
            for start, end in blocks:
                fh.seek(offset + start)
                out.extend(zlib.decompress(fh.read(end - start)))
            return bytes(out)
        finally:
            if close_after:
                fh.close()


def _parse_asset_registry(ar: bytes) -> list[tuple[str, str, str, str, str, dict[str, str]]]:
    num_names, _, _ = struct.unpack_from("<IIQ", ar, 20)
    off = 36 + num_names * 8
    hdr_off = off
    cur = off + num_names * 2
    names: list[str] = []
    for i in range(num_names):
        b0 = ar[hdr_off + 2 * i]
        b1 = ar[hdr_off + 2 * i + 1]
        length = ((b0 & 0x7F) << 8) | b1
        if b0 & 0x80:
            names.append(ar[cur:cur + length * 2].decode("utf-16-le", "replace"))
            cur += length * 2
        else:
            names.append(ar[cur:cur + length].decode("latin-1"))
            cur += length
    off = cur

    (
        _magic,
        num_nl_names,
        num_n_names,
        num_nl_paths,
        num_n_paths,
        num_texts,
        num_ansi,
        num_wide,
        num_ansi_bytes,
        num_wide_chars,
        num_nl_pairs,
        num_n_pairs,
        _num_text_bytes,
    ) = struct.unpack_from("<13I", ar, off)
    p = off + 52
    texts = []
    for _ in range(num_texts):
        s, p = _read_fstring(ar, p)
        texts.append(s)
    nl_names = [names[i] for i in struct.unpack_from(f"<{num_nl_names}i", ar, p)]
    p += num_nl_names * 4
    n_names = []
    for _ in range(num_n_names):
        idx, num = struct.unpack_from("<ii", ar, p)
        p += 8
        n_names.append(f"{names[idx]}_{num - 1}" if num > 0 else names[idx])
    nl_paths = []
    for _ in range(num_nl_paths):
        c, o, pkg = struct.unpack_from("<iii", ar, p)
        p += 12
        nl_paths.append(f"{names[c]}'{names[pkg]}.{names[o]}'")
    n_paths = []
    for _ in range(num_n_paths):
        c, o_idx, o_num, pkg = struct.unpack_from("<iiii", ar, p)
        p += 16
        obj = f"{names[o_idx]}_{o_num - 1}" if o_num > 0 else names[o_idx]
        n_paths.append(f"{names[c]}'{names[pkg]}.{obj}'")
    ansi_offs = struct.unpack_from(f"<{num_ansi}I", ar, p)
    p += num_ansi * 4
    wide_offs = struct.unpack_from(f"<{num_wide}I", ar, p)
    p += num_wide * 4
    ansi_buf = ar[p:p + num_ansi_bytes]
    p += num_ansi_bytes
    ansi_strs = [ansi_buf[o:ansi_buf.find(b"\x00", o)].decode("latin-1") for o in ansi_offs]
    wide_buf = ar[p:p + num_wide_chars * 2]
    p += num_wide_chars * 2
    wide_strs = []
    for o in wide_offs:
        bo = o * 2
        end = bo
        while end + 1 < len(wide_buf) and (wide_buf[end] != 0 or wide_buf[end + 1] != 0):
            end += 2
        wide_strs.append(wide_buf[bo:end].decode("utf-16-le", "replace"))

    def decode_val(val_id: int) -> str:
        vtype = val_id & 0x7
        idx = val_id >> 3
        if vtype == 0:
            return ansi_strs[idx]
        if vtype == 1:
            return wide_strs[idx]
        if vtype == 2:
            return nl_names[idx]
        if vtype == 3:
            return n_names[idx]
        if vtype == 4:
            return nl_paths[idx]
        if vtype == 5:
            return n_paths[idx]
        if vtype == 6:
            return texts[idx]
        return ""

    nl_pairs = struct.unpack_from(f"<{num_nl_pairs * 2}I", ar, p)
    p += num_nl_pairs * 8
    n_pairs = struct.unpack_from(f"<{num_n_pairs * 3}I", ar, p)
    p += num_n_pairs * 12
    (end_magic,) = struct.unpack_from("<I", ar, p)
    if end_magic != 0x87654321:
        raise ValueError("Unexpected AssetRegistry FStore end marker")
    p += 4
    (asset_count,) = struct.unpack_from("<i", ar, p)
    p += 4

    def read_fname(pos: int) -> tuple[str, int]:
        (idx,) = struct.unpack_from("<I", ar, pos)
        pos += 4
        if idx & 0x80000000:
            (num,) = struct.unpack_from("<I", ar, pos)
            pos += 4
            base = names[idx & 0x7FFFFFFF]
            return (f"{base}_{num - 1}" if num > 0 else base), pos
        return names[idx], pos

    assets = []
    for _ in range(asset_count):
        obj_path, p = read_fname(p)
        pkg_path, p = read_fname(p)
        cls, p = read_fname(p)
        pkg_name, p = read_fname(p)
        asset_name, p = read_fname(p)
        pair_begin, flags_num = struct.unpack_from("<II", ar, p)
        p += 8
        (bundle_count,) = struct.unpack_from("<i", ar, p)
        p += 4
        for _ in range(bundle_count):
            _, p = read_fname(p)
            (basset_count,) = struct.unpack_from("<i", ar, p)
            p += 4
            for _ in range(basset_count):
                _, p = read_fname(p)
                _, p = _read_fstring(ar, p)
        (chunk_count,) = struct.unpack_from("<i", ar, p)
        p += 4 + chunk_count * 4 + 4

        num_pairs = flags_num & 0x7FFFFFFF
        tags: dict[str, str] = {}
        if flags_num & 0x80000000:
            for k in range(num_pairs):
                k_idx = nl_pairs[(pair_begin + k) * 2]
                v_id = nl_pairs[(pair_begin + k) * 2 + 1]
                tags[names[k_idx]] = decode_val(v_id)
        else:
            for k in range(num_pairs):
                k_idx = n_pairs[(pair_begin + k) * 3]
                k_num = n_pairs[(pair_begin + k) * 3 + 1]
                v_id = n_pairs[(pair_begin + k) * 3 + 2]
                k_name = f"{names[k_idx]}_{k_num - 1}" if k_num > 0 else names[k_idx]
                tags[k_name] = decode_val(v_id)
        assets.append((obj_path, pkg_path, cls, pkg_name, asset_name, tags))
    return assets


def _parse_uasset_props(ua: bytes, ue: bytes) -> dict[str, object]:
    off = 20
    (cv_count,) = struct.unpack_from("<i", ua, off)
    off += 4 + cv_count * 20 + 4
    _, off = _read_fstring(ua, off)
    _, name_count, name_offset = struct.unpack_from("<Iii", ua, off)
    noff = name_offset
    unames: list[str] = []
    for _ in range(name_count):
        s, noff = _read_fstring(ua, noff)
        noff += 4
        unames.append(s)

    pos = 0
    props: dict[str, object] = {}
    while pos + 8 <= len(ue):
        n_idx, n_num = struct.unpack_from("<ii", ue, pos)
        if not (0 <= n_idx < len(unames)) or n_num != 0:
            break
        pname = unames[n_idx]
        pos += 8
        if pname == "None" or pos + 16 > len(ue):
            break
        t_idx, _t_num, size, _arr_idx = struct.unpack_from("<iiii", ue, pos)
        if not (0 <= t_idx < len(unames)) or size < 0 or size > len(ue):
            break
        ptype = unames[t_idx]
        pos += 16
        extra = ""
        if ptype == "StructProperty":
            sn_idx, _ = struct.unpack_from("<ii", ue, pos)
            extra = unames[sn_idx] if 0 <= sn_idx < len(unames) else ""
            pos += 24
        elif ptype in ("ByteProperty", "EnumProperty"):
            en_idx, _ = struct.unpack_from("<ii", ue, pos)
            extra = unames[en_idx] if 0 <= en_idx < len(unames) else ""
            pos += 8
        elif ptype == "BoolProperty":
            bval = bool(ue[pos])
            pos += 1
            has_guid = ue[pos]
            pos += 1 + (16 if has_guid else 0)
            props[pname] = bval
            continue
        elif ptype == "ArrayProperty":
            pos += 8
        elif ptype == "MapProperty":
            pos += 16
        elif ptype == "SetProperty":
            pos += 8
        has_guid = ue[pos]
        pos += 1 + (16 if has_guid else 0)
        payload = ue[pos:pos + size]
        pos += size

        if ptype == "FloatProperty" and size == 4:
            val: object = struct.unpack("<f", payload)[0]
        elif ptype == "IntProperty" and size == 4:
            val = struct.unpack("<i", payload)[0]
        elif ptype in ("EnumProperty", "ByteProperty") and size == 8:
            vi, _ = struct.unpack("<ii", payload)
            val = unames[vi] if 0 <= vi < len(unames) else vi
        elif ptype == "ByteProperty" and size == 1:
            val = payload[0]
        elif ptype == "NameProperty" and size == 8:
            vi, _ = struct.unpack("<ii", payload)
            val = unames[vi] if 0 <= vi < len(unames) else vi
        elif ptype == "StrProperty" and size >= 4:
            val, _ = _read_fstring(payload, 0)
        elif ptype == "StructProperty" and extra == "Guid" and size == 16:
            a, b, c, d = struct.unpack("<IIII", payload)
            val = f"{a:08X}{b:08X}{c:08X}{d:08X}"
        elif ptype == "StructProperty" and extra == "Vector" and size == 12:
            val = struct.unpack("<fff", payload)
        elif ptype == "SoftObjectProperty" and size >= 8:
            vi, _ = struct.unpack_from("<ii", payload, 0)
            val = unames[vi] if 0 <= vi < len(unames) else ""
        else:
            val = None
        props[pname] = val
    return props


def _classify_role(category: str, rel_path: str) -> str | None:
    low = rel_path.lower()
    if category == "EFixtureType::EFT_HEADLIGHT":
        return "headlight"
    if category == "EFixtureType::EFT_TAILLIGHT":
        return "taillight"
    if category == "EFixtureType::EFT_GRILL":
        return "grille"
    if category == "EFixtureType::EFT_BUMPER_BAR":
        return "bumper"
    if category == "EFixtureType::EFT_LIP":
        if "diffus" in low or "difus" in low:
            return "rear_diffuser"
        return "front_lip"
    if category == "EFixtureType::EFT_HANDLE":
        return "door_handle"
    if category == "EFixtureType::EFT_MIRROR":
        return "mirror"
    if category == "EFixtureType::EFT_EXHAUST":
        return "exhaust"
    if category == "EFixtureType::EFT_NUMBER_PLATE":
        return "license_plate"
    if category == "EFixtureType::EFT_FUELCAP_DOOR":
        return "fuel_cap"
    if category == "EFixtureType::EFT_SPOILER":
        return "spoiler"
    if category == "EFixtureType::EFT_WING":
        return "wing"
    if category == "EFixtureType::EFT_Scoop":
        return "hood_scoop"
    if category == "EFixtureType::EFT_INDICATOR":
        return "fog_light"
    if category == "EFixtureType::EFT_AERIAL":
        return "aerial"
    if category == "EFixtureType::EFT_TOW_HOOK":
        return "tow_hook"
    if category == "EFixtureType::EFT_WINDOW":
        return "sunroof"
    if category == "EFixtureType::EFT_VENT":
        if "accent" in low:
            return "trim_accent"
        if "hood" in low or "bonnet" in low:
            return "hood_vent"
        return "side_vent"
    if category == "EFixtureType::EFT_TRIM_MISC":
        if "roof_rail" in low or "dachreling" in low:
            return "roof_rail"
        if "mudflap" in low:
            return "mud_flap"
        if "wheel_arch" in low or "arch" in low:
            return "fender_flare"
        if "wiper" in low and "headlight" not in low:
            return "wiper"
        if "louvre" in low or "louver" in low:
            return "louver"
        if "tailfin" in low:
            return "tailfin"
        if any(k in low for k in ("jerry", "grabhandle", "hoodlatch", "hinge")):
            return "utility_misc"
        if "sensor" in low or "button" in low:
            return "trim_accent"
        return None
    return None


def _infer_year(raw_year: object, rel_path: str) -> int | None:
    # Automation's newer/community packs often set raw Year=1940 as a sandbox unlock sentinel
    # even when the asset path explicitly declares Modern_2025 / Y2K / 80s / 90s.
    low = rel_path.lower()
    m = _DECADE_RE.search(rel_path)
    path_year: int | None = None
    if m:
        token = m.group(1).lower()
        if token.endswith("s"):
            num = int(token[:-1])
            path_year = (1900 + num) if num >= 40 else (2000 + num)
        else:
            yr = int(token)
            if 1940 <= yr <= 2030:
                path_year = yr
    if path_year is None:
        if "y2k" in low:
            path_year = 2000
        elif "modern" in low:
            path_year = 2018
        elif "56series" in low:
            path_year = 1956
        elif "67series" in low:
            path_year = 1967

    if isinstance(raw_year, int) and 1940 <= raw_year <= 2030:
        if raw_year == 1940 and path_year is not None and path_year > 1949:
            return path_year
        return raw_year
    return path_year


def _infer_style_tags(role: str, rel_path: str, year: int | None, size: tuple[float, float, float]) -> tuple[str, ...]:
    low = rel_path.lower()
    tags: set[str] = set()
    w, d, h = size
    aspect = (w / h) if h > 0.5 else 1.0

    # Era tags
    if year is not None:
        if year < 1965:
            tags.update(("vintage", "classic"))
        elif year < 1982:
            tags.add("classic")
        elif year < 1998:
            tags.add("retro")
        elif year < 2014:
            tags.add("modern")
        else:
            tags.update(("modern", "contemporary"))
    if any(k in low for k in ("modern", "2024", "2025", "2026", "kyorg", "venom", "led", "10s", "20s")):
        tags.add("modern")
    if any(k in low for k in ("40s", "50s", "60s", "56series", "67series", "classic", "vintage", "winga", "tailfin")):
        tags.add("classic")
    if any(k in low for k in ("70s", "80s", "90s", "y2k", "bento", "retro")):
        tags.add("retro")

    # Style / vibe tags from asset names & proportions
    if any(k in low for k in ("gpv", "trocc", "offroad", "mudflap", "jerry", "tow", "bull", "rally", "arch")):
        tags.update(("offroad", "utility"))
    if any(k in low for k in ("rally", "mudflap", "fog", "scoop", "louver", "louvre")):
        tags.add("rally")
    if any(k in low for k in ("sport", "diffus", "difus", "splitter", "wing", "spoiler", "bulge", "aero", "ss_", "gt")):
        tags.update(("sport", "tuner"))
    if any(k in low for k in ("lux", "milano", "iconic", "chrome", "tier", "euro")):
        tags.add("luxury")
    if any(k in low for k in ("basic", "simple", "economy", "compact", "inset", "stubby")):
        tags.update(("economy", "minimal"))
    if any(k in low for k in ("round", "circle", "ring")):
        tags.add("round")
    if aspect >= 2.2:
        tags.add("wide")
    elif 0.75 <= aspect <= 1.35:
        tags.add("compact")
    if w >= 95 or h >= 45:
        tags.add("large")
    if d >= 20 or (role == "wing" and h >= 35):
        tags.add("aggressive")
    else:
        tags.add("subtle")

    if not (tags & {"classic", "retro", "modern", "vintage"}):
        tags.add("factory")
    return tuple(sorted(tags))


def _infer_rim_tags(name: str) -> tuple[str, ...]:
    low = name.lower()
    tags: set[str] = set()
    if any(k in low for k in ("steel", "hubcap", "basic", "util", "truck", "van")):
        tags.update(("economy", "commercial", "classic"))
    if any(k in low for k in ("wire", "spoke", "classic", "retro", "vintage", "chrome", "50", "60", "70")):
        tags.add("classic")
    if any(k in low for k in ("rally", "offroad", "nomad", "arizona", "baja", "bead")):
        tags.update(("offroad", "rally"))
    if any(k in low for k in ("sport", "race", "gt", "track", "mesh", "turbo", "aero", "blade", "split")):
        tags.update(("sport", "street_tuner"))
    if any(k in low for k in ("lux", "multi", "turbine", "dish", "monoblock", "prestige")):
        tags.add("luxury")
    if not tags:
        tags.add("factory")
    return tuple(sorted(tags))


_ROLE_SIZE_BOUNDS: dict[str, tuple[float, float, float, float]] = {
    # (min_w, max_w, min_h, max_h) in cm to reject modular sub-parts / tiny end-caps / full-width bases
    "headlight": (12.0, 65.0, 6.0, 40.0),
    "taillight": (12.0, 65.0, 5.0, 36.0),
    "grille": (28.0, 130.0, 8.0, 45.0),
    "bumper": (55.0, 165.0, 5.0, 32.0),
    "door_handle": (10.0, 26.0, 3.0, 12.0),
    "mirror": (5.0, 32.0, 4.0, 28.0),
    "hood_vent": (8.0, 45.0, 5.0, 35.0),
    "license_plate": (26.0, 60.0, 10.0, 22.0),
    "trim_accent": (14.0, 90.0, 2.0, 10.0),
}

_EXCLUDED_SUBPART_TOKENS = (
    "/base/",
    "_base_",
    "plates_inset",
    "sensor_solo",
    "thumb_button",
)


def _passes_role_quality_filter(role: str, rel_path: str, size: tuple[float, float, float]) -> bool:
    low = rel_path.lower()
    if any(tok in low for tok in _EXCLUDED_SUBPART_TOKENS):
        return False
    bounds = _ROLE_SIZE_BOUNDS.get(role)
    if bounds is not None:
        min_w, max_w, min_h, max_h = bounds
        w, d, h = size
        eff_w = max(w, d) if role == "mirror" else w
        if not (min_w <= eff_w <= max_w and min_h <= h <= max_h):
            return False
    return True


def _parse_approx_size(raw: str | None, role: str) -> tuple[float, float, float]:
    if raw:
        m = _SIZE_RE.match(raw)
        if m:
            dims = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
            if all(v > 0.1 for v in dims):
                return dims
    return _DEFAULT_SIZE_BY_ROLE.get(role, (25.0, 10.0, 15.0))


def _select_diverse_subset(items: list[ExteriorFixture], limit: int) -> list[ExteriorFixture]:
    """Deterministically pick a diverse subset spanning families, eras, sizes, and style tags."""
    if len(items) <= limit:
        return items
    ordered = sorted(items, key=lambda x: x.guid)
    chosen: list[ExteriorFixture] = []
    used_guids: set[str] = set()
    family_counts: dict[str, int] = defaultdict(int)
    folder_counts: dict[str, int] = defaultdict(int)

    # Pass 1: maximize coverage across (folder, style bucket) with max 2 per family
    def folder_key(item: ExteriorFixture) -> str:
        parts = item.path.split("/")
        return "/".join(parts[:2]) if len(parts) >= 2 else parts[0]

    for cap_per_family, cap_per_folder in ((1, 2), (2, 4), (4, 8), (999, 999)):
        for item in ordered:
            if len(chosen) >= limit:
                break
            if item.guid in used_guids:
                continue
            fam = item.family_guid or item.guid
            fld = folder_key(item)
            if family_counts[fam] >= cap_per_family or folder_counts[fld] >= cap_per_folder:
                continue
            chosen.append(item)
            used_guids.add(item.guid)
            family_counts[fam] += 1
            folder_counts[fld] += 1
        if len(chosen) >= limit:
            break
    return chosen


def extract_exterior_catalog(
    automation_root: Path | None = None,
    *,
    max_per_role: int | None = None,
    max_rims: int | None = None,
) -> ExteriorCatalog:
    """Extract verified real vanilla exterior fixtures & rims from installed Automation paks."""
    build_id = "unknown"
    if automation_root is None:
        env = discover()
        auto = env.get("automation") or {}
        if not auto.get("path"):
            raise FileNotFoundError("Installed Automation directory could not be discovered.")
        automation_root = Path(auto["path"])
        build_id = str(auto.get("build_id") or "unknown")
    paks_dir = automation_root / "UE427" / "AutomationGame" / "Content" / "Paks"
    p0 = _PakV11(paks_dir / "pakchunk0-WindowsNoEditor.pak")
    p10 = _PakV11(paks_dir / "pakchunk10-WindowsNoEditor.pak")
    assets = _parse_asset_registry(p0.read_file("AutomationGame/AssetRegistry.bin"))

    mesh_sizes: dict[str, str] = {}
    rims_raw: list[VanillaRim] = []
    previews = []
    for obj, _pkg_path, cls, pkg_name, asset_name, tags in assets:
        if cls in ("StaticMesh", "SkeletalMesh") and "ApproxSize" in tags:
            mesh_sizes[pkg_name] = tags["ApproxSize"]
            mesh_sizes[obj] = tags["ApproxSize"]
        elif cls == "FixturePreviewCPP":
            previews.append((pkg_name, asset_name, tags))
        elif cls == "RimPreview":
            guid = (tags.get("Guid") or "").upper()
            if _GUID_RE.fullmatch(guid):
                fam = (tags.get("FamilyGUID") or "").upper()
                rims_raw.append(
                    VanillaRim(
                        guid=guid,
                        name=asset_name,
                        family_guid=fam if _GUID_RE.fullmatch(fam) and fam != "0" * 32 else None,
                        style_tags=_infer_rim_tags(asset_name),
                    )
                )

    by_role: dict[str, list[ExteriorFixture]] = defaultdict(list)
    seen_guids: set[str] = set()
    with p10.path.open("rb") as f10, p0.path.open("rb") as f0:
        for pkg_name, asset_name, tags in previews:
            if not pkg_name.startswith("/Game/Fixtures/"):
                continue
            rel = pkg_name[len("/Game/Fixtures/"):]
            if rel + ".uasset" in p10.entries and rel + ".uexp" in p10.entries:
                ua = p10.read_file(rel + ".uasset", fh=f10)
                ue = p10.read_file(rel + ".uexp", fh=f10)
            else:
                r0 = "AutomationGame/Content/Fixtures/" + rel
                if r0 + ".uasset" in p0.entries and r0 + ".uexp" in p0.entries:
                    ua = p0.read_file(r0 + ".uasset", fh=f0)
                    ue = p0.read_file(r0 + ".uexp", fh=f0)
                else:
                    continue

            props = _parse_uasset_props(ua, ue)
            category = str(props.get("FixtureType") or "EFixtureType::EFT_AERIAL")
            if category not in _ALLOWED_EXTERIOR_CATEGORIES or "FixtureWidget" in props:
                continue
            has_conforming = "ConformingMesh" in props
            has_additional = "AdditionalMesh" in props
            if not (has_conforming or has_additional):
                continue
            role = _classify_role(category, rel)
            if role is None:
                continue
            guid = str(props.get("GUID") or tags.get("Guid") or "").upper()
            if not _GUID_RE.fullmatch(guid) or guid in seen_guids:
                continue
            seen_guids.add(guid)

            # Compute component-wise envelope across ConformingMesh and AdditionalMesh so dual-mesh
            # fixtures (e.g. mirrors with small conforming base + larger housing) report true size.
            parsed_sizes: list[tuple[float, float, float]] = []
            for mesh_key in ("ConformingMesh", "AdditionalMesh"):
                mesh_ref = props.get(mesh_key)
                if isinstance(mesh_ref, str) and mesh_ref:
                    m_pkg = mesh_ref.split(".")[0]
                    raw_sz = mesh_sizes.get(mesh_ref) or mesh_sizes.get(m_pkg)
                    if raw_sz:
                        m = _SIZE_RE.match(raw_sz)
                        if m:
                            dims = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
                            if all(v > 0.1 for v in dims):
                                parsed_sizes.append(dims)
            if parsed_sizes:
                approx_size = (
                    max(s[0] for s in parsed_sizes),
                    max(s[1] for s in parsed_sizes),
                    max(s[2] for s in parsed_sizes),
                )
            else:
                approx_size = _parse_approx_size(None, role)
            if not _passes_role_quality_filter(role, rel, approx_size):
                continue
            year = _infer_year(props.get("Year"), rel)
            fam_raw = str(props.get("FamilyGUID") or tags.get("FamilyGUID") or "").upper()
            family_guid = fam_raw if _GUID_RE.fullmatch(fam_raw) and fam_raw != "0" * 32 else None
            cardinal = bool(props.get("LockNormalToCardinal", False))
            breakable = (
                str(props.get("ExportBreakabilityOverride") or "")
                != "EFixtureBreakabilityOverride::EFBO_ForceUnbreakable"
            )
            style_tags = _infer_style_tags(role, rel, year, approx_size)
            by_role[role].append(
                ExteriorFixture(
                    guid=guid,
                    category=category,
                    role=role,
                    path=rel,
                    name=asset_name,
                    family_guid=family_guid,
                    year=year,
                    cardinal=cardinal,
                    conforming=has_conforming,
                    additional=has_additional,
                    breakable=breakable,
                    approx_size=approx_size,
                    style_tags=style_tags,
                )
            )

    fixtures: list[ExteriorFixture] = []
    for role in sorted(by_role):
        items = by_role[role]
        if max_per_role is not None:
            items = _select_diverse_subset(items, max_per_role)
        fixtures.extend(items)

    rims_dedup = {r.guid: r for r in rims_raw}
    rims_list = sorted(rims_dedup.values(), key=lambda r: r.guid)
    if max_rims is not None and len(rims_list) > max_rims:
        # Spread deterministically across families
        picked: list[VanillaRim] = []
        fam_cnt: dict[str, int] = defaultdict(int)
        for cap in (1, 2, 999):
            for rim in rims_list:
                if len(picked) >= max_rims:
                    break
                if rim in picked:
                    continue
                fk = rim.family_guid or rim.guid
                if fam_cnt[fk] >= cap:
                    continue
                picked.append(rim)
                fam_cnt[fk] += 1
            if len(picked) >= max_rims:
                break
        rims_list = picked

    return ExteriorCatalog(tuple(fixtures), tuple(rims_list), source_build=build_id)


def save_exterior_catalog(catalog: ExteriorCatalog, path: Path = _DEFAULT_MANIFEST_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(catalog.to_dict(), indent=2, ensure_ascii=True) + "\n"
    path.write_text(payload, encoding="utf-8")


@lru_cache(maxsize=4)
def _load_cached(path_str: str) -> ExteriorCatalog:
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    return ExteriorCatalog.from_dict(data)


def load_exterior_catalog(path: Path | None = None) -> ExteriorCatalog:
    """Load the verified offline vanilla exterior fixture catalog."""
    target = (path or _DEFAULT_MANIFEST_PATH).resolve()
    if not target.is_file():
        raise FileNotFoundError(
            f"Exterior fixture catalog manifest not found at {target}. "
            "Run extract_exterior_catalog() to build it from installed Automation paks."
        )
    return _load_cached(str(target))
