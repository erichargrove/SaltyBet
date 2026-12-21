# PyInstaller spec for SaltyBet. Build with:  python packaging/build.py
#
# One folder (not one file): starts faster and trips antivirus less often.
# Windows and macOS builds have no console window (stop SaltyBet with the
# Quit button on the page; output goes to saltybet.log next to the data
# file). The Linux build keeps its console, so starting it from a terminal
# shows where it is running.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))
from saltybet_web import __version__  # noqa: E402

WINDOWED = sys.platform in ("win32", "darwin")

a = Analysis(
    [str(ROOT / "packaging" / "run_saltybet.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "saltybet_web" / "static"), "saltybet_web/static")],
    # uvicorn picks its event loop, protocols and lifespan by name at runtime.
    hiddenimports=collect_submodules("uvicorn"),
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SaltyBet",
    console=not WINDOWED,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SaltyBet", upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="SaltyBet.app",
        bundle_identifier="io.github.saltybet",
        info_plist={
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            # No window of its own: keep it out of the Dock, where it would
            # look stuck. It runs in the browser and stops with Quit.
            "LSUIElement": True,
        },
    )
