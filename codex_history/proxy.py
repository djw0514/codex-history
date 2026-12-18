"""Edit just the system proxy feature in an independent Codex home."""

import re
import stat
import threading
from uuid import uuid4

from .storage import tomllib

FEATURE = "respect_system_proxy"
_lock = threading.Lock()


def feature_table(enabled):
    return f"[features]\n{FEATURE} = {str(enabled).lower()}\n"


def _read(profile):
    profile.check_home()
    path = profile.home / "config.toml"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("config.toml 不是独立的常规文件，已跳过。")
    return path.read_bytes()


def _parse(raw):
    if not tomllib:
        raise ValueError("解析配置需要 Python 3.11 或安装 tomli。")
    try:
        data = tomllib.loads((raw or b"").decode("utf8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("config.toml 格式有误，请修复后重试。") from exc
    features = data.get("features", {})
    if not isinstance(features, dict) or (FEATURE in features and type(features[FEATURE]) is not bool):
        raise ValueError("请检查 config.toml 中的 features 和系统代理开关。")
    return data


def proxy_enabled(profile):
    """None means absent, which is distinct from an explicit opt-out."""
    if not profile.runnable:
        raise ValueError("只读来源没有可管理的代理设置。")
    return _parse(_read(profile)).get("features", {}).get(FEATURE)


def _edits(text, data, enabled):
    # Generate local edits, including dotted and inline tables. Only a full TOML
    # round trip can distinguish a real key from a comment, example or nested key.
    value = str(enabled).lower()
    nl = "\r\n" if "\r\n" in text else "\n"
    if "features" not in data:
        separator = nl if text and not text.endswith("\n") else ""
        yield text + separator + feature_table(enabled).replace("\n", nl)
        return
    features = data["features"]
    if FEATURE in features:
        for m in re.finditer(r"""\brespect_system_proxy["']?[ \t]*=[ \t]*(true|false)\b""", text):
            yield text[:m.start(1)] + value + text[m.end(1):]
        return
    setting = f"{FEATURE} = {value}"
    for m in re.finditer(r"""(?m)^[ \t]*\[[ \t]*["']?features["']?[ \t]*\][^\n]*(?:\n|$)""", text):
        end = m.end()
        yield text[:end] + ("" if text[end-1] == "\n" else nl) + setting + nl + text[end:]
    yield "features." + setting + nl + text
    for m in re.finditer(r"""(?m)^[ \t]*["']?features["']?[ \t]*=[ \t]*\{""", text):
        yield text[:m.end()] + setting + (", " if features else "") + text[m.end():]


def _updated(raw, data, enabled):
    features = data.get("features", {})
    target = {**data, "features": {**features, FEATURE: enabled}}
    for candidate in _edits((raw or b"").decode("utf8"), data, enabled):
        try:
            if tomllib.loads(candidate) == target:
                return candidate.encode("utf8")
        except (ValueError, RecursionError):
            continue
    raise ValueError("无法安全修改系统代理，请手动检查 config.toml。")


def _write(path, content, *, profile=None, original=None):
    temp = path.with_name(f".proxy-{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(content)
        if profile and _read(profile) != original:
            raise ValueError("配置刚被其他窗口修改，请重试。")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def set_proxy(profile, enabled=None):
    """Default to repairing missing fields only. Keep an explicit false across restarts."""
    if not profile.managed:
        raise ValueError("仅允许修改独立账号的系统代理。")
    with _lock:
        raw = _read(profile)
        data = _parse(raw)
        current = data.get("features", {}).get(FEATURE)
        if current is not None and (enabled is None or current == enabled):
            return False
        updated = _updated(raw, data, True if enabled is None else enabled)
        path = profile.home / "config.toml"
        if raw is not None:
            _write(path.with_name("config.toml.proxy.bak"), raw)
        _write(path, updated, profile=profile, original=raw)
        return True


def apply_proxy(profiles, enabled=None):
    changed, errors = 0, []
    for profile in profiles:
        if not profile.managed:
            continue
        try:
            changed += set_proxy(profile, enabled)
        except (OSError, ValueError, RuntimeError) as error:
            reason = str(error) if isinstance(error, ValueError) else "无法读写配置，请检查目录和权限。"
            errors.append(f"{profile.name}　{reason}")
    return changed, errors
