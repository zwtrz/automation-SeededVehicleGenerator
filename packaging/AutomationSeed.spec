import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

debug = bool(os.getenv("ASE_ONEDIR"))
a = Analysis([os.path.join(SPECPATH, "desktop.py")],
             datas=collect_data_files("automation_seed", includes=["data/*.json"]),
             hiddenimports=collect_submodules("winrt"))
# Use the system-installed Microsoft redistributable for public builds.
a.binaries = [
    entry for entry in a.binaries
    if entry[0].casefold() not in {"vcruntime140.dll", "vcruntime140_1.dll"}
]
pyz = PYZ(a.pure)
files = [] if debug else [a.binaries, a.datas]
exe = EXE(pyz, a.scripts, *files, [], name="AutomationSeed",
          exclude_binaries=debug, console=debug, upx=False)
if debug:
    coll = COLLECT(exe, a.binaries, a.datas, name="AutomationSeed", upx=False)
