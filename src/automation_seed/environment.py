"""Read-only discovery of Steam installations and export inputs."""

import os
import re
import struct
from pathlib import Path

AUTOMATION = "293760"
BEAMNG = "284160"
TESTED_BUILD = "25030173"


def steam_paths() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg

    roots = []
    locations = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
    )
    for hive, key, value in locations:
        try:
            with winreg.OpenKey(hive, key) as handle:
                roots.append(Path(winreg.QueryValueEx(handle, value)[0]))
        except OSError:
            continue
    libraries = set(roots)
    for root in roots:
        config = root / "steamapps/libraryfolders.vdf"
        if config.is_file():
            data = config.read_text("utf-8-sig", errors="replace")
            for path in re.findall(r'^\s*"path"\s+"([^"]+)"', data, re.M):
                libraries.add(Path(path.replace("\\\\", "\\")))
    return sorted(libraries, key=lambda path: str(path).casefold())


def pe_architecture(executable: Path) -> str | None:
    try:
        with executable.open("rb") as stream:
            if stream.read(2) != b"MZ":
                return None
            stream.seek(60)
            stream.seek(struct.unpack("<I", stream.read(4))[0])
            if stream.read(4) != b"PE\0\0":
                return None
            machine = struct.unpack("<H", stream.read(2))[0]
            return {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(machine)
    except (OSError, struct.error):
        return None


def _manifest(libraries: list[Path], app_id: str) -> dict | None:
    for library in libraries:
        path = library / f"steamapps/appmanifest_{app_id}.acf"
        if not path.is_file():
            continue
        raw = path.read_text("utf-8-sig", errors="replace")
        fields = dict(re.findall(r'^\s*"([^"]+)"\s+"([^"]*)"', raw, re.M))
        install = library / "steamapps/common" / fields["installdir"]
        if install.is_dir():
            return {
                "path": str(install),
                "build_id": fields.get("buildid"),
                "branch": fields.get("betakey", "public"),
                "manifest": str(path),
            }
    return None


def discover_beamng(
    libraries: list[Path] | None = None,
    *,
    local_app_data: Path | None = None,
    include_registry: bool = False,
    include_drive_scan: bool = False,
) -> dict | None:
    """Find an installed BeamNG runtime using explicit, read-only local sources."""
    libraries = steam_paths() if libraries is None else libraries
    local = local_app_data or Path(os.environ.get("LOCALAPPDATA", Path.home()))
    candidates: list[tuple[str, Path, dict]] = []
    override = os.environ.get("AUTOMATION_SEED_BEAMNG_DIR", "").strip()
    if override:
        candidates.append(("env_override", Path(override), {}))
    manifest = _manifest(libraries, BEAMNG)
    if manifest:
        candidates.append(("steam_manifest", Path(manifest["path"]), manifest))
    ini = local / "BeamNG" / "BeamNG.drive.ini"
    if ini.is_file():
        values = {}
        for line in ini.read_text("utf-8-sig", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith(("#", ";", "[")):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        path = values.get("installPath")
        if path:
            candidates.append(("beamng_ini", Path(path), {"version": values.get("version")}))

    seen: set[str] = set()
    for source, install, metadata in candidates:
        key = os.path.normcase(os.path.normpath(str(install)))
        if key in seen:
            continue
        seen.add(key)
        direct = install / "Bin64" / "BeamNG.drive.x64.exe"
        launcher = install / "BeamNG.drive.exe"
        executable = direct if direct.is_file() else launcher if launcher.is_file() else None
        if executable is None:
            continue
        version = metadata.get("version")
        return {
            **metadata,
            "path": str(install),
            "source": source,
            "executable": str(executable),
            "launcher": str(launcher) if launcher.is_file() else None,
            "architecture": pe_architecture(executable),
            "version": version or executable_version(executable),
        }
    return None


def executable_version(executable: Path) -> str | None:
    """Read the executable's product version when Windows provides one."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(str(executable), None)
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(str(executable), 0, size, buffer):
            return None
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ctypes.windll.version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)):
            return None
        class _FixedFileInfo(ctypes.Structure):
            _fields_ = [("signature", wintypes.DWORD), ("struct_version", wintypes.DWORD),
                        ("file_version_ms", wintypes.DWORD), ("file_version_ls", wintypes.DWORD)]
        info = ctypes.cast(pointer, ctypes.POINTER(_FixedFileInfo)).contents
        return ".".join(str(value) for value in (
            info.file_version_ms >> 16, info.file_version_ms & 0xFFFF,
            info.file_version_ls >> 16, info.file_version_ls & 0xFFFF,
        ))
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def discover() -> dict:
    libraries = steam_paths()
    override = os.environ.get("AUTOMATION_SEED_AUTOMATION_DIR")
    if override:
        folder = Path(override).resolve()
        automation = _manifest([folder.parent.parent.parent], AUTOMATION)
        if automation and Path(automation["path"]).resolve() != folder:
            automation = None
    else:
        automation = _manifest(libraries, AUTOMATION)
    if automation:
        install = Path(automation["path"])
        executable = install / "UE427/AutomationGame/Binaries/Win64/AutomationGame-Win64-Shipping.exe"
        exporter = install / "UE427/AutomationGame/Content/ExportPlugins/AutomationCarExBNGx64.dll"
        version = install / "BuildVersion"
        automation.update(
            executable=str(executable) if executable.is_file() else None,
            architecture=pe_architecture(executable),
            version=version.read_text("utf-8-sig").strip() if version.is_file() else None,
            beam_exporter=str(exporter) if exporter.is_file() else None,
        )
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    return {
        "steam_libraries": [str(library) for library in libraries],
        "automation": automation,
        "beamng": discover_beamng(libraries, local_app_data=local),
        "automation_user_data": str(local / "AutomationGame/Saved/UserData"),
        "antigravity_installed": (local / "Programs/antigravity/Antigravity.exe").is_file(),
        "workshop": sorted({
            child.name
            for library in libraries
            for child in (library / f"steamapps/workshop/content/{AUTOMATION}").glob("*")
            if child.is_dir() and child.name.isascii() and child.name.isdecimal()
        }),
    }
