"""Create a self-contained x64 executable and verify its embedded runtime."""

import importlib.metadata
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from codex_history import __version__ as VERSION

NAME = f"CodexHistory-{VERSION}-windows-x64"
DIST = ROOT / "dist" / f"v{VERSION}"


def version_info(build_dir):
    numbers = tuple(map(int, VERSION.split("."))) + (0,)
    target = build_dir / "version_info.txt"
    target.write_text(f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=63, flags=0,
                      OS=262148, fileType=1, subtype=0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('080404B0', [
        StringStruct('FileDescription', 'Codex History'),
        StringStruct('FileVersion', '{VERSION}'),
        StringStruct('InternalName', 'CodexHistory'),
        StringStruct('OriginalFilename', 'CodexHistory.exe'),
        StringStruct('ProductName', 'Codex History'),
        StringStruct('ProductVersion', '{VERSION}')])]),
        VarFileInfo([VarStruct('Translation', [2052, 1200])])])
""", encoding="utf8")
    return target


def build():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Use a 64-bit Windows CPython interpreter.")
    build_dir = ROOT / "build"
    build_dir.mkdir(exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    runtime = Path(sys.base_prefix)
    notices = [runtime / "LICENSE.txt", runtime / "tcl/tk8.6/license.terms"]
    dist = importlib.metadata.distribution("pyinstaller")
    notices.extend(dist.locate_file(p) for p in dist.files if p.name == "COPYING.txt")
    pillow = importlib.metadata.distribution("pillow")
    notices.extend(pillow.locate_file(p) for p in pillow.files if p.name == "LICENSE")
    options = []
    for path in notices:
        if path.is_file():
            options += ["--add-data", f"{path}:licenses"]
    if (runtime / "conda-meta").is_dir():
        raise SystemExit("Use python.org CPython for the EXE. Conda DLLs can break SQLite, ctypes and Tk.")
    staging = build_dir / "portable"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--windowed",
            "--noconfirm",
            "--noupx",
            "--collect-data",
            "lmfpd",
            "--name",
            NAME,
            "--version-file",
            str(version_info(build_dir)),
            "--icon",
            str(ROOT / "scripts/codex-history.ico"),
            "--specpath",
            str(build_dir),
            "--workpath",
            str(build_dir),
            "--distpath",
            str(staging),
            *options,
            str(ROOT / "__main__.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    candidate = staging / f"{NAME}.exe"
    subprocess.run([str(candidate), "--self-test"], check=True, timeout=240)
    candidate.replace(DIST / candidate.name)


if __name__ == "__main__":
    build()
