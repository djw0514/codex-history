"""Small, validated edits to a managed account's TOML. Preserve unrelated text verbatim."""

import json
import re
import stat
import threading
from uuid import uuid4

from .storage import tomllib

_lock = threading.Lock()
_UNCHECKED = object()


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


def read_config(profile):
    if not profile.runnable:
        raise ValueError("只读来源没有可管理的 CLI 配置。")
    if not tomllib:
        raise ValueError("解析配置需要 Python 3.11 或安装 tomli。")
    raw = _read(profile)
    try:
        return raw, tomllib.loads((raw or b"").decode("utf8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("config.toml 格式有误，请修复后重试。") from exc


def option(data, table, key, kind):
    section = data.get(table, {})
    if not isinstance(section, dict) or (key in section and type(section[key]) is not kind):
        raise ValueError(f"请检查 config.toml 中的 {table}.{key}。")
    return section.get(key)


def _edits(text, data, table, key, value):
    # Each candidate must round-trip to exactly the requested change. This also
    # handles lookalikes in comments, multiline strings and nested tables.
    literal = json.dumps(value)
    setting = f"{key} = {literal}"
    nl = "\r\n" if "\r\n" in text else "\n"
    if table not in data:
        separator = nl if text and not text.endswith("\n") else ""
        yield text + separator + f"[{table}]" + nl + setting + nl
        return
    section = data[table]
    if key in section:
        pattern = rf"""\b{key}["']?[ \t]*=[ \t]*(true\b|false\b|"[^"\r\n]*"|'[^'\r\n]*')"""
        for m in re.finditer(pattern, text):
            yield text[:m.start(1)] + literal + text[m.end(1):]
        return
    header = rf"""(?m)^[ \t]*\[[ \t]*["']?{table}["']?[ \t]*\][^\n]*(?:\n|$)"""
    for m in re.finditer(header, text):
        end = m.end()
        yield text[:end] + ("" if text[end-1] == "\n" else nl) + setting + nl + text[end:]
    yield table + "." + setting + nl + text
    for m in re.finditer(rf"""(?m)^[ \t]*["']?{table}["']?[ \t]*=[ \t]*\{{""", text):
        yield text[:m.end()] + setting + (", " if section else "") + text[m.end():]


def _write(path, content, *, profile=None, original=None):
    temp = path.with_name(f".config-{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(content)
        if profile and _read(profile) != original:
            raise ValueError("配置刚被其他窗口修改，请重试。")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def allow_api_login(profile):
    """Retire only the literal header written by older versions of Registry.create."""
    if not profile.managed:
        raise ValueError("仅允许修改独立账号的配置。")
    with _lock:
        raw, data = read_config(profile)
        if data.get("forced_login_method") != "chatgpt":
            return
        header = b'cli_auth_credentials_store = "auto"'
        restriction = b'forced_login_method = "chatgpt"'
        for nl in (b"\r\n", b"\n"):
            prefix = header + nl + restriction + nl
            if raw.startswith(prefix):
                candidate = header + nl + raw[len(prefix):]
                del data["forced_login_method"]
                if tomllib.loads(candidate.decode("utf8")) == data:
                    path = profile.home / "config.toml"
                    _write(path.with_name("config.toml.login.bak"), raw)
                    _write(path, candidate, profile=profile, original=raw)
                    return
        raise ValueError("该目录的 config.toml 限制为 ChatGPT 登录。请核对 forced_login_method 或添加新账号。")


def set_option(profile, table, key, value, *, backup, missing_only=False, expected=_UNCHECKED):
    if not profile.managed:
        raise ValueError("仅允许修改独立账号的配置。")
    with _lock:
        raw, data = read_config(profile)
        current = option(data, table, key, type(value))
        if current == value or (missing_only and current is not None):
            return False
        if expected is not _UNCHECKED and raw != expected:
            raise ValueError("检测期间配置已改变，请重新检查。")
        target = {**data, table: {**data.get(table, {}), key: value}}
        for candidate in _edits((raw or b"").decode("utf8"), data, table, key, value):
            try:
                if tomllib.loads(candidate) == target:
                    break
            except (ValueError, RecursionError):
                continue
        else:
            raise ValueError(f"无法安全修改 {table}.{key}，请手动检查 config.toml。")
        path = profile.home / "config.toml"
        if raw is not None:
            _write(path.with_name(f"config.toml.{backup}.bak"), raw)
        _write(path, candidate.encode("utf8"), profile=profile, original=raw)
        return True
