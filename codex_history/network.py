"""Summarize Windows proxy settings and the Codex network checks without logging secrets."""

import re
import socket
from urllib.parse import urlsplit

from .accounts import network_checks
from .proxy import proxy_enabled


def _endpoint(server):
    # Windows supports a common proxy or per-protocol entries such as http=...;https=...
    if re.match(r"(?i)^(http|https|ftp|socks)\s*=", server):
        entries = {key.strip().lower(): value.strip() for part in server.split(";")
                   for key, sep, value in (part.partition("="),) if sep}
        server = entries.get("https", "")
        if not server:
            return "未指定 HTTPS 代理", None
    try:
        url = urlsplit(server if "://" in server else "//" + server)
        host, port = url.hostname, url.port
    except ValueError:
        return "地址格式异常", None
    if not host or not port:
        return "已启用，未识别端口", None
    if host not in ("127.0.0.1", "::1", "localhost"):
        return "已启用远程代理", None
    address = "[::1]" if host == "::1" else host
    return f"已启用　{address}:{port}", (host, port)


def system_proxy():
    """Read local settings only. Leave route selection and PAC evaluation to Codex."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            def value(name):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    return None

            if value("ProxyEnable"):
                return _endpoint(str(value("ProxyServer") or "").strip())
            if value("AutoConfigURL"):
                return "已配置自动脚本 (PAC)", None
            return "手动代理未开启", None
    except (ImportError, OSError):
        return "无法读取", None


def _result(check, websocket=False):
    if not isinstance(check, dict):
        return "未检测"
    status = check.get("status")
    if status == "ok":
        return "握手成功" if websocket else "服务可达"
    if status not in ("error", "failed", "fail", "warning"):
        return "未检测"
    details = check.get("details")
    if isinstance(details, dict):
        error = str(details.get("handshake transport error", ""))
        if re.search(r"(?i)\bhttp 401\b", error):
            return "收到 HTTP 401，服务可达，认证未通过。请检查登录"
        if re.search(r"(?i)\bhttp 403\b", error):
            return "收到 HTTP 403，访问受限。请检查登录和代理规则"
    return "握手未通过，可能回退到 HTTPS" if websocket else "未通过，请检查网络和代理"


def diagnose(profile):
    if not profile.runnable:
        raise ValueError("只读来源不能运行网络检测。")
    system, local = system_proxy()
    lines = ["Windows 系统代理　" + system]
    if local:
        try:
            with socket.create_connection(local, timeout=2):
                lines.append("本机代理端口　可连接")
        except OSError:
            lines.append("本机代理端口　连接失败，请检查代理程序和端口")
    try:
        flag = proxy_enabled(profile)
        lines.append("账号系统代理　" + {True: "开启", False: "关闭", None: "未设置"}[flag])
        checks = network_checks(profile)
    except (OSError, RuntimeError):
        lines.append("无法读取账号配置或启动 Codex，请检查目录和 CLI 安装。")
    except ValueError as exc:
        lines.append(str(exc))
    else:
        lines.extend((
            "HTTPS　" + _result(checks.get("network.provider_reachability")),
            "WebSocket　" + _result(checks.get("network.websocket_reachability"), True),
        ))
    return "\n\n".join(lines)
