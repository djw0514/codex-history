"""Create a self-contained x64 executable and verify its embedded runtime."""

import importlib.metadata
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.1"
NAME = f"CodexHistory-{VERSION}-windows-x64"


def build():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Use a 64-bit Windows CPython interpreter.")
    build_dir = ROOT / "build"
    build_dir.mkdir(exist_ok=True)
    output = ROOT / "dist"
    runtime = Path(sys.base_prefix)
    notices = [runtime / "LICENSE.txt", runtime / "tcl/tk8.6/license.terms"]
    dist = importlib.metadata.distribution("pyinstaller")
    notices.extend(dist.locate_file(p) for p in dist.files if p.name == "COPYING.txt")
    options = []
    for path in notices:
        if path.is_file():
            options += ["--add-data", f"{path}:licenses"]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--windowed",
            "--noconfirm",
            "--noupx",
            "--name",
            NAME,
            "--icon",
            str(ROOT / "scripts/codex-history.ico"),
            "--specpath",
            str(build_dir),
            "--workpath",
            str(build_dir),
            "--distpath",
            str(output),
            *options,
            str(ROOT / "__main__.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run([str(output / f"{NAME}.exe"), "--self-test"], check=True, timeout=240)


if __name__ == "__main__":
    build()
