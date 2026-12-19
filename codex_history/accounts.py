"""Use only the Codex CLI and its local stdio protocol. No access to auth.json."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
from threading import Thread
import time

from . import __version__
from .storage import UID, codex_home, database_dir
from .usage import NA, Quota
from .continuity import validate_text
from .terminal import child_env, direct_cli, find_cli, spawn_cli

class LoginExpired(ValueError):
    """Only an explicit authentication rejection establishes login failure."""


class StagingError(ValueError):
    """A new thread exists. Never replay an ambiguous write automatically."""

    def __init__(self, ident, reason):
        self.ident = ident
        super().__init__(f"新会话 {ident} 已创建，但交接未确认完成。请先查看新会话，避免重复带入文字。\n{reason}")


@dataclass(frozen=True)
class Identity:
    method: str
    user_id: str = ""
    email: str = ""
    workspace: str = ""
    account_id: str = ""
    plan: str = field(default="", compare=False)
    quota: Quota = field(default_factory=Quota, compare=False)
    model: str = field(default="", compare=False)
    capacity: int | None = field(default=None, compare=False)

    @property
    def fingerprint(self):
        if self.method != "chatgpt" or not self.user_id or not self.account_id:
            return None
        return self.account_id, self.user_id

    def same_person(self, other):
        if self.method != other.method:
            return False
        if self.user_id and other.user_id:
            return self.user_id == other.user_id
        return bool(self.email and other.email and self.email.casefold() == other.email.casefold())

    @classmethod
    def parse(cls, response):
        account = response.get("account")
        if not account:
            return cls("")
        if not isinstance(account, dict):
            raise ValueError("无法识别 Codex 账号信息。")
        return cls(str(account.get("type") or ""), str(response.get("userId") or ""),
                   str(account.get("email") or ""), str(account.get("workspaceName") or ""),
                   str(account.get("chatgptAccountId") or ""), str(account.get("planType") or ""))

    @property
    def label(self):
        if not self.method:
            return "未登录"
        if self.method != "chatgpt":
            return "API Key" if self.method == "apiKey" else "其他登录方式"
        local, _, domain = self.email.partition("@")
        masked = (local[:2] if len(local) > 2 else local[:1]) + "***@" + domain if domain else ""
        return " · ".join(("已登录", masked or "邮箱" + NA, self.plan or "套餐" + NA, self.workspace or "工作区" + NA))

    def require_login(self, profile):
        if not self.method:
            raise ValueError(f"{profile.name} 未登录，请先登录后重试。")
        if profile.managed and self.method != "chatgpt":
            raise ValueError(f"{profile.name} 未使用 ChatGPT 登录，请在账号管理中重新登录。")

    def check_owner(self, record):
        account, user = record["owner"]
        if (user and self.user_id and str(user) != self.user_id) or (
            account and self.account_id and str(account) != self.account_id
        ):
            raise ValueError("当前登录与会话创建者不一致。请用原账号登录，或选择“接手项目”新建会话。")
        return bool(user and account and self.user_id and self.account_id)


def _validate(profile):
    if not profile.runnable:
        raise ValueError("只读历史来源不能用于登录或启动终端。")
    profile.check_home()
    if profile.kind == "default" and os.environ.get("CODEX_SQLITE_HOME"):
        raise ValueError("检测到 CODEX_SQLITE_HOME 覆盖。为防止使用错误的会话库，请在原 CLI 中继续。")
    if profile.managed and database_dir(profile).resolve() != profile.home.resolve():
        raise ValueError("独立账号配置了外部 sqlite_home。为防止混用历史，请先恢复独立目录。")


_cancel = ContextVar("login_cancel", default=None)


@contextmanager
def cancellable_login(event):
    """Scope cancellation to this worker so independent logins cannot cancel each other."""
    token = _cancel.set(event)
    try:
        yield
    finally:
        _cancel.reset(token)


def change_login(profile, login, cancel=None, timeout=300, *, confirmed_default=None):
    """Interactive OAuth belongs to the CLI. A distinct new console shows its browser URL."""
    if not profile.managed:
        if profile.kind != "default" or profile.key != "default" or login is not False:
            raise ValueError("仅可在独立账号中登录。只读来源不能更改登录状态。")
        if confirmed_default != profile.home.resolve() or profile.home != codex_home():
            raise ValueError("默认 CLI 目录未确认或已变化，请重新核对后再退出。")
    _validate(profile)
    cancel = cancel or _cancel.get()
    action = "login" if login else "logout"
    flags = subprocess.CREATE_NEW_CONSOLE if login else subprocess.CREATE_NO_WINDOW
    cli = direct_cli(find_cli())
    process = spawn_cli([*cli, action], env=child_env(profile.home), cwd=Path.home(),
                        creationflags=flags)
    end = time.monotonic() + (timeout if login else 30)
    while True:
        cancelled = cancel is not None and cancel.is_set()
        if cancelled or time.monotonic() >= end:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            raise ValueError("已取消登录，请重新检查状态。" if cancelled else "授权或退出超时，请检查状态后重试。")
        try:
            result = process.wait(timeout=.3)
            break
        except subprocess.TimeoutExpired:
            continue
    if result != 0:
        raise ValueError("登录已取消或未完成，请重试。" if login else "退出登录失败，请检查 CLI。")


def network_checks(profile, timeout=45):
    """Run the selected account's network probes. Never forward raw CLI output to Tk."""
    _validate(profile)
    cli = direct_cli(find_cli())
    process = spawn_cli(
        [*cli, "doctor", "--network-only", "--json"],
        env=child_env(profile.home), cwd=Path.home(), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.communicate()
        raise ValueError("网络诊断超时，请检查系统代理和网络连接。") from exc
    # The CLI can return warnings even with exit code 0. Read individual check results.
    try:
        checks = json.loads(output)["checks"]
        if not isinstance(checks, dict) or not any(k.startswith("network.") for k in checks):
            raise ValueError()
        return checks
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("没有收到网络检测结果，请检查 CLI 版本和账号配置。") from exc


def _read_responses(stream, responses):
    try:
        for line in stream:
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(msg, dict) and "id" in msg and "method" not in msg:
                responses.put(msg)
    finally:
        responses.put(None)


class Server:
    """A short-lived private CLI connection. No listening socket or background daemon."""

    def __init__(self, profile):
        self.profile = profile
        self.responses = Queue()
        self.request = 0

    def __enter__(self):
        _validate(self.profile)
        self.process = spawn_cli(
            [*find_cli(), "app-server", "--stdio"],
            env=child_env(self.profile.home), cwd=Path.home(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.reader = Thread(target=_read_responses, args=(self.process.stdout, self.responses),
                             daemon=True)
        self.reader.start()
        try:
            init = self.call("initialize", {"clientInfo": {
                "name": "codex_history", "title": "Codex History", "version": __version__,
            }})
            reported = init.get("codexHome")
            if not reported or Path(reported).resolve() != self.profile.home.resolve():
                raise ValueError("Codex 实际使用的数据目录不匹配，操作已停止。")
            self._write({"method": "initialized", "params": {}})
            return self
        except BaseException:
            self.close()
            raise

    def _write(self, payload):
        self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf8"))
        self.process.stdin.flush()

    def call(self, method, params, timeout=30):
        self.request += 1
        self._write(dict(method=method, id=self.request, params=params))
        end = time.monotonic() + timeout
        while True:
            try:
                packet = self.responses.get(timeout=max(0, end - time.monotonic()))
            except Empty as exc:
                raise ValueError(f"Codex 响应超时（{method}），请重试。") from exc
            if packet is None:
                raise ValueError("Codex 提前退出，请检查版本、登录状态和配置。")
            if packet["id"] == self.request:
                if "error" in packet or not isinstance(packet.get("result"), dict):
                    error = packet.get("error")
                    if isinstance(error, dict) and method.startswith("account/"):
                        message = str(error.get("message", "")).lower()
                        if error.get("code") == 401 or any(phrase in message for phrase in (
                                "401 unauthorized", "token expired", "token has expired",
                                "invalid_grant", "authentication required", "login required")):
                            raise LoginExpired("登录失效，请在对应的 Codex 账号中重新登录或手动切换。")
                    raise ValueError(f"Codex 无法执行 {method}，请检查 CLI 版本和账号权限。")
                return packet["result"]

    def optional(self, method, params):
        try:
            return self.call(method, params, timeout=8)
        except LoginExpired:
            raise
        except (ValueError, OSError):
            return {}

    def identity(self, folder=None):
        read = lambda: Identity.parse(self.call("account/read", {"refreshToken": False}))
        identity = read()
        if identity.method != "chatgpt":
            return identity
        limits = self.optional("account/rateLimits/read", {"excludeResetCreditDetails": True})
        usage = self.optional("account/usage/read", {})
        config = {}
        if folder:
            config = self.optional("config/read", {"includeLayers": False,
                                                   "cwd": str(folder)}).get("config")
        config = config if isinstance(config, dict) else {}
        model = config.get("model")
        if folder and not model:
            models = self.optional("model/list", {}).get("data")
            if isinstance(models, list):
                model = next((m.get("model") for m in models if isinstance(m, dict)
                              and m.get("isDefault") is True), None)
        if read() != identity:
            raise ValueError("检查期间登录身份发生变化，请重新检查。")
        acct = limits.get("accountId")
        if identity.account_id and acct and identity.account_id != acct:
            raise ValueError("额度与登录账号不一致，请重新核对。")
        capacity = config.get("model_context_window")
        if not capacity and model:
            path = self.profile.home / "models_cache.json"
            try:
                if path.stat().st_size < 10_000_000:
                    for entry in json.loads(path.read_bytes()).get("models", []):
                        if entry.get("slug") == model:
                            capacity = entry.get("context_window")
                            break
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        main = limits.get("rateLimits")
        plan = main.get("planType") if isinstance(main, dict) else None
        return replace(identity, account_id=identity.account_id or str(acct or ""),
                       plan=identity.plan or str(plan or ""),
                       model=str(model or ""), quota=Quota.parse(limits, usage),
                       capacity=capacity if type(capacity) is int and capacity > 0 else None)

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=2)
        if not self.reader.is_alive():
            self.process.stdout.close()

    def __exit__(self, *_):
        self.close()


def inspect_account(profile, folder=None):
    with Server(profile) as server:
        return server.identity(folder)


def handoff(profile, expected, folder, text):
    """Create a distinct thread and stage only the reviewed text. Never start a model turn."""
    validate_text(text, expected.capacity)
    if not Path(folder).is_absolute() or not Path(folder).is_dir():
        raise ValueError("项目目录不可用。")
    with Server(profile) as server:
        identity = server.identity(folder)
        identity.require_login(profile)
        validate_text(text, identity.capacity)
        if identity != expected or (expected.model and identity.model != expected.model):
            raise ValueError("登录身份、工作区或目标模型已经改变，请重新核对后再接手。")
        result = server.call("thread/start", {"cwd": str(folder), "ephemeral": False})
        ident = (result.get("thread") or {}).get("id")
        if not isinstance(ident, str) or not UID.fullmatch(ident):
            raise ValueError("未能识别新会话编号，原会话保持不变。")
        try:
            server.call("thread/name/set", {
                "threadId": ident, "name": "接手项目 · " + time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            if text.strip():
                server.call("thread/inject_items", {
                    "threadId": ident,
                    "items": [{"type": "message", "role": "user", "content": [
                        {"type": "input_text", "text": text},
                    ]}],
                })
        except (ValueError, OSError) as exc:
            raise StagingError(ident, exc) from exc
    return ident
