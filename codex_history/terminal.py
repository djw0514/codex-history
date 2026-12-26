"""Start Codex in its own Windows console. Pass arguments without a shell."""

import ctypes
import os
from pathlib import Path
import platform
import subprocess
import sys
import threading

from .storage import UID, codex_home

PROJECT = Path(__file__).resolve().parents[1]
_dll_lock = threading.Lock()
_overrides = (
    "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_AUTH_JSON",
    "CODEX_SQLITE_HOME", "OPENAI_BASE_URL", "CODEX_HOME",
)
_bundle_vars = (
    "_PYI_ARCHIVE_FILE", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC", "_MEIPASS2",
)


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


def direct_cli(cli):
    """Prefer the npm package's direct child for tasks that may be cancelled or timed out."""
    if len(cli) == 2:
        package = Path(cli[1]).parents[1]
        arch, target = ("arm64", "aarch64") if platform.machine().lower() == "arm64" else ("x64", "x86_64")
        # npm can hoist the optional platform package beside @openai/codex.
        for scope in (package / "node_modules/@openai", package.parent):
            vendor = scope / f"codex-win32-{arch}/vendor/{target}-pc-windows-msvc"
            for folder in ("bin", "codex"):
                native = vendor / folder / "codex.exe"
                if native.is_file():
                    return [str(native)]
    return cli


def codex_args(ident, folder):
    if not Path(folder).is_absolute() or not Path(folder).is_dir():
        raise ValueError("工作目录无效。")
    if ident is None:
        return [*find_cli(), "--no-daemon", "-C", str(folder)]
    if not UID.fullmatch(ident):
        raise ValueError("会话 ID 或工作目录无效。")
    return [*find_cli(), "resume", "--no-daemon", "-C", str(folder), ident]


def child_env(home=None):
    """Use the account's own config.toml for proxy policy without changing system settings."""
    env = os.environ.copy()
    # A long-lived CLI can reopen the same EXE after its original bundle has been removed.
    # Drop the bootloader's private state so that launch extracts its own runtime.
    for key in _bundle_vars:
        env.pop(key, None)
    # The bundled Tcl/Tk scripts match only the bundled interpreter. A terminal
    # can also outlive the temporary PyInstaller directory it inherited.
    bundle = getattr(sys, "_MEIPASS", None)
    for name in ("TCL_LIBRARY", "TK_LIBRARY"):
        if name in env:
            path = Path(env[name])
            if (bundle and path.is_relative_to(bundle)) or (
                path.parent.name.upper().startswith("_MEI")
                and path.name.lower() in ("_tcl_data", "_tk_data")
            ):
                env.pop(name)
    if home is not None:
        if not Path(home).is_absolute() or not Path(home).is_dir():
            raise ValueError("账号目录无效，已取消启动。")
        for key in (*_overrides, "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID",
                    "CODEX_DAEMON_SHUTDOWN_FILE", "CODEX_DAEMON_SHUTDOWN_SOCKET"):
            env.pop(key, None)
        env["CODEX_HOME"] = str(home)
    elif "CODEX_HOME" in env:
        env["CODEX_HOME"] = str(codex_home())
    # The new console is interactive even if the parent ran in a non-TTY shell.
    if env.get("TERM", "").strip().lower() == "dumb":
        env.pop("TERM")
    return env


def spawn_cli(command, **kwargs):
    if not getattr(sys, "frozen", False):
        return subprocess.Popen(command, **kwargs)
    # PyInstaller's DLL search directory is process-wide, including worker threads.
    with _dll_lock:
        set_dll_path = ctypes.windll.kernel32.SetDllDirectoryW
        set_dll_path(None)
        try:
            return subprocess.Popen(command, **kwargs)
        finally:
            set_dll_path(sys._MEIPASS)


def new_console(ident, folder, home=None):
    command = codex_args(ident, folder)
    env = child_env(home)
    if getattr(sys, "frozen", False):
        return spawn_cli(command, cwd=Path.home(), env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    action = ["--new"] if ident is None else ["--continue", ident]
    return subprocess.Popen(
        [
            str(Path(sys.executable).with_name("python.exe")),
            "-I",
            "-B",
            str(PROJECT),
            *action,
            str(folder),
        ],
        cwd=Path.home(),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        env=env,
    )


def _quote(value):
    # PowerShell also treats curly quotes as string delimiters.
    text = str(value)
    if any(c in text for c in "\r\n\x00\u2018\u2019\u201a\u201b"):
        raise ValueError("该路径无法安全地复制为 PowerShell 命令，请直接启动终端。")
    return "'" + text.replace("'", "''") + "'"


def resume_command(ident, folder, home):
    """PowerShell invocation scoped to this home, even when pasted in another session."""
    if not UID.fullmatch(ident) or not Path(home).is_absolute() or not Path(folder).is_absolute():
        raise ValueError("路径或会话编号无效。")
    names = ",".join(_quote(k) for k in (*_overrides, *_bundle_vars))
    return (
        "& { $old=@{}; foreach ($n in @(" + names + ")) { "
        "$old[$n]=[Environment]::GetEnvironmentVariable($n) }; try { "
        "foreach ($n in $old.Keys) { [Environment]::SetEnvironmentVariable($n,$null) }; "
        f"$env:CODEX_HOME={_quote(home)}; codex resume --no-daemon -C {_quote(folder)} {ident}"
        " } finally { foreach ($n in $old.Keys) { "
        "[Environment]::SetEnvironmentVariable($n,$old[$n]) } } }"
    )


def continue_in_terminal(ident, folder):
    try:
        code = subprocess.call(codex_args(ident, folder), cwd=Path.home(), env=child_env())
        if not code:
            return 0
        print(f"\nCodex 退出码 {code}。请检查当前登录账号和目录，确认该会话未在其他窗口使用。")
    except (OSError, ValueError) as err:
        print(err)
        code = 1
    input("按回车关闭此窗口。")
    return code
