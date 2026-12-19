"""Check MXC with the selected CLI, without invoking legacy sandbox provisioning."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .config_edit import option, read_config, set_option
from .proxy import set_proxy
from .terminal import child_env, direct_cli, find_cli, spawn_cli

MODES = {"mxc": "MXC", "elevated": "Elevated", "unelevated": "Unelevated"}


@dataclass(frozen=True)
class Check:
    ok: bool
    message: str


def _selection(data):
    mode = option(data, "windows", "sandbox", str)
    prefer = option(data, "features", "prefer_mxc", bool)
    return mode, prefer


def selection(profile):
    return _selection(read_config(profile)[1])


def _run(args, env, cwd, timeout):
    process = spawn_cli(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise
    return process.returncode, output.strip()


def probe_mxc(profile):
    """Explicit MXC fails closed on unsupported hosts. Do not infer support from a build number."""
    if not profile.managed:
        raise ValueError("只能测试已登记的独立账号。")
    if os.name != "nt":
        return Check(False, "MXC 需要兼容的 Windows 11。")
    profile.check_home()
    try:
        cli = direct_cli(find_cli())
        env = child_env(profile.home)
        with TemporaryDirectory(prefix="codex-history-mxc-") as cwd:
            code, output = _run([*cli, "--version"], env, cwd, 5)
            version = re.search(rb"\bcodex-cli (\d+)\.(\d+)\.(\d+)", output)
            if code or not version or tuple(map(int, version.groups())) < (0, 162, 0):
                return Check(False, "请使用 Codex CLI 0.162.0 或更高版本测试 MXC。")
            cmd = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe")
            args = [*cli, "-c", "windows.sandbox=mxc", "sandbox", "--include-managed-config",
                    "--permission-profile", ":workspace", "--", cmd, "/d", "/c", "echo", "MXC_OK"]
            code, output = _run(args, env, cwd, 15)
    except subprocess.TimeoutExpired:
        return Check(False, "MXC 检测超时，请稍后重试。")
    except OSError:
        return Check(False, "无法启动 MXC 检测，请检查 CLI 安装和目录权限。")
    if code or output != b"MXC_OK":
        return Check(False, "MXC 测试未通过，请检查 Windows 支持情况、CLI 版本和管理策略。")
    return Check(True, "MXC 测试通过")


def _has_choice(data):
    mode, prefer = _selection(data)
    if mode is not None or prefer is not None or data.get("profile"):
        return True
    profiles = data.get("profiles", {})
    return not isinstance(profiles, dict) or any(
        not isinstance(p, dict) or _selection(p) != (None, None) for p in profiles.values()
    )


def configure(profile, mode=None):
    """With no explicit request, probe and fill missing settings only. Never downgrade automatically."""
    if not profile.managed:
        raise ValueError("只能修改已登记的独立账号。")
    raw, data = read_config(profile)
    auto = mode is None
    if auto:
        if _has_choice(data):
            return None
        mode = "mxc"
    if mode not in MODES:
        raise ValueError("请选择支持的沙箱类型。")
    if _selection(data)[1] is True and mode != "mxc":
        raise ValueError("账号配置已启用 prefer_mxc。请先在 CLI 中核对该选项。")
    result = None
    if mode == "mxc":
        result = probe_mxc(profile)
        if not result.ok:
            return result
    set_option(profile, "windows", "sandbox", mode, backup="sandbox", missing_only=auto, expected=raw)
    return result


def prepare_profiles(profiles):
    """Called before polling and before login on creation or recovery."""
    reports, errors = {}, []
    for p in profiles:
        if not p.managed:
            continue
        try:
            set_proxy(p)
            check = configure(p)
            if check:
                reports[p.key] = check
        except (OSError, ValueError, RuntimeError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "无法读写配置，请检查目录和权限。"
            errors.append(f"{p.name}　{message}")
    return reports, errors
