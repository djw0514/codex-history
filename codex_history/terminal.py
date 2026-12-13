"""Start Codex in its own Windows console. Pass arguments without a shell."""

import ctypes
import os
from pathlib import Path
import subprocess
import sys

from .storage import UID, codex_home

PROJECT = Path(__file__).resolve().parents[1]


def find_cli():
    """Support a native CLI and the standard Windows npm installation."""
    paths = [Path(p.strip('"')) for p in os.get_exec_path() if p]
    paths = [p for p in paths if p.is_absolute()]
    for folder in paths:
        binary = folder / "codex.exe"
        if binary.is_file():
            return [str(binary)]
        script = folder / "node_modules/@openai/codex/bin/codex.js"
        if (folder / "codex.cmd").is_file() and script.is_file():
            for base in [folder, *paths]:
                node = base / "node.exe"
                if node.is_file():
                    return [str(node), str(script)]
    raise FileNotFoundError("在 PATH 里找不到 Codex CLI。请检查安装，或复制恢复命令后手动运行。")


def codex_args(ident, folder):
    if not UID.fullmatch(ident) or not Path(folder).is_absolute() or not Path(folder).is_dir():
        raise ValueError("会话 ID 或工作目录无效。")
    return [*find_cli(), "resume", "--no-daemon", "-C", str(folder), ident]


def new_console(ident, folder):
    command = codex_args(ident, folder)
    env = os.environ.copy()
    # The terminal starts in the user profile. Resolve a relative CODEX_HOME before changing cwd.
    if "CODEX_HOME" in env:
        env["CODEX_HOME"] = str(codex_home())
    # The new console is interactive even if the parent ran in a non-TTY shell.
    if env.get("TERM", "").strip().lower() == "dumb":
        env.pop("TERM")
    if getattr(sys, "frozen", False):
        # Do not let external Node/Codex load DLLs from the bundled Python runtime.
        set_dll_path = ctypes.windll.kernel32.SetDllDirectoryW
        set_dll_path(None)
        try:
            return subprocess.Popen(
                command, cwd=Path.home(), env=env, creationflags=subprocess.CREATE_NEW_CONSOLE
            )
        finally:
            set_dll_path(sys._MEIPASS)
    return subprocess.Popen(
        [
            str(Path(sys.executable).with_name("python.exe")),
            "-I",
            "-B",
            str(PROJECT),
            "--continue",
            ident,
            str(folder),
        ],
        cwd=Path.home(),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        env=env,
    )


def continue_in_terminal(ident, folder):
    try:
        code = subprocess.call(codex_args(ident, folder), cwd=Path.home())
        if not code:
            return 0
        print(f"\nCodex 退出码 {code}。请检查当前登录账号和目录，确认该会话未在其他窗口使用。")
    except (OSError, ValueError) as err:
        print(err)
        code = 1
    input("按回车关闭此窗口。")
    return code
