"""Build the SaltyBet app for this computer's OS and pack it for download.

    python packaging/build.py            # build, smoke test, archive
    python packaging/build.py --no-test  # skip the smoke test

Needs PyInstaller (pip install -e ".[package]"). PyInstaller can't build for
another OS, so run this on each OS (CI does: .github/workflows/build.yml).
Output: dist/SaltyBet (dist/SaltyBet.app on macOS) and an archive named
SaltyBet-<version>-<os>-<arch>.zip / .tar.gz in dist/.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT))

from saltybet_web import __version__  # noqa: E402


def os_name():
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def arch():
    m = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(m, m)


def executable():
    """The built program to run."""
    if sys.platform == "darwin":
        return DIST / "SaltyBet.app" / "Contents" / "MacOS" / "SaltyBet"
    return DIST / "SaltyBet" / ("SaltyBet.exe" if sys.platform == "win32" else "SaltyBet")


def archive():
    name = f"SaltyBet-{__version__}-{os_name()}-{arch()}"
    if sys.platform == "darwin":
        # ditto keeps the app bundle's symlinks and permissions.
        out = DIST / f"{name}.zip"
        subprocess.run(["ditto", "-c", "-k", "--keepParent",
                        str(DIST / "SaltyBet.app"), str(out)], check=True)
    elif sys.platform == "win32":
        out = Path(shutil.make_archive(str(DIST / name), "zip", DIST, "SaltyBet"))
    else:
        # tar.gz keeps the executable bit (zip may not).
        out = DIST / f"{name}.tar.gz"
        with tarfile.open(out, "w:gz") as tar:
            tar.add(DIST / "SaltyBet", arcname="SaltyBet")
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-test", action="store_true",
                        help="don't run the smoke test on the build")
    args = parser.parse_args(argv)

    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm",
                    "--clean", "--distpath", str(DIST),
                    "--workpath", str(ROOT / "build" / "pyinstaller"),
                    str(ROOT / "packaging" / "saltybet.spec")],
                   check=True, cwd=ROOT)
    if not args.no_test:
        cmd = [sys.executable, str(ROOT / "packaging" / "smoke_test.py"),
               str(executable())]
        if sys.platform == "darwin":
            # Also open the bundle the way Finder does.
            cmd += ["--app", str(DIST / "SaltyBet.app")]
        subprocess.run(cmd, check=True)
    out = archive()
    print(f"Built {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
