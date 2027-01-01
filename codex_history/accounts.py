"""Use only the Codex CLI and its local stdio protocol. No access to auth.json."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import Enum
import json
from pathlib import Path
from queue import Queue, Empty
import subprocess
from threading import Thread
import time

from . import __version__
from .config_edit import allow_api_login
from .storage import UID, codex_home, database_dir, sqlite_override
from .usage import NA, Quota
from .continuity import validate_text
from .terminal import child_env, direct_cli, find_cli, spawn_cli


class LoginMethod(Enum):
    BROWSER = ""
    API_KEY = "--with-api-key"
    DEVICE = "--device-auth"
    TOKEN = "--with-access-token"

    @property
    def needs_secret(self):
        return self in (self.API_KEY, self.TOKEN)

    @property
    def account_type(self):
        return "apiKey" if self == self.API_KEY else "chatgpt"

    def validate(self, secret):
        if self.needs_secret:
            if not secret or not secret.isascii() or not secret.isprintable() or " " in secret:
                raise ValueError("请输入完整的密钥或访问令牌，不能包含空格、换行或控制字符。")
        elif secret:
            raise ValueError("所选登录方式不需要密钥。")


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
            return "已配置 API Key" if self.method == "apiKey" else "其他登录方式"
        local, _, domain = self.email.partition("@")
        masked = (local[:2] if len(local) > 2 else local[:1]) + "***@" + domain if domain else ""
        return " · ".join(("已登录", masked or "邮箱" + NA, self.plan or "套餐" + NA, self.workspace or "工作区" + NA))

    def require_login(self, profile):
        if not self.method:
            raise ValueError(f"{profile.name} 未登录，请先登录后重试。")
        if profile.managed and self.method not in ("chatgpt", "apiKey"):
            raise ValueError(f"{profile.name} 的登录类型暂不支持，请在账号管理中重新登录。")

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
    if sqlite_override(profile):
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


def change_login(profile, login, cancel=None, timeout=300, *, confirmed_default=None,
                 method=LoginMethod.BROWSER, secret=""):
    """Show interactive flows in a console. Only the CLI's stdin receives a secret."""
    if not profile.managed:
        if profile.kind != "default" or profile.key != "default" or login is not False:
            raise ValueError("仅可在独立账号中登录。只读来源不能更改登录状态。")
        expected = Path.home() / ".codex" if profile.inherited_home else codex_home()
        if (confirmed_default != profile.home.resolve() or profile.home != expected
                or (profile.inherited_home and profile.inherited_home != codex_home())):
            raise ValueError("默认 CLI 目录未确认或已变化，请重新核对后再退出。")
    _validate(profile)
    if not isinstance(method, LoginMethod) or (not login and method != LoginMethod.BROWSER):
        raise ValueError("登录方式无效。")
    method.validate(secret)
    cancel = cancel or _cancel.get()
    action = "login" if login else "logout"
    interactive = login and not method.needs_secret
    flags = subprocess.CREATE_NEW_CONSOLE if interactive else subprocess.CREATE_NO_WINDOW
    cli = direct_cli(find_cli())
    args = [*cli, action]
    if method.value:
        args.append(method.value)
    streams = {}
    if method.needs_secret:
        if cancel is not None and cancel.is_set():
            raise ValueError("已取消登录。")
        if timeout <= 0:
            raise ValueError("登录超时。")
        streams = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if method == LoginMethod.API_KEY:
            allow_api_login(profile)
    profile.check_home()
    process = spawn_cli(args, env=child_env(profile.home), cwd=Path.home(),
                        creationflags=flags, **streams)
    end = time.monotonic() + (timeout if login else 30)
    if method.needs_secret:
        try:
            with process.stdin:
                process.stdin.write((secret + "\n").encode("ascii"))
        except OSError:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            raise ValueError("未能将凭据交给 Codex，请检查 CLI 版本。") from None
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
        if method.needs_secret:
            raise ValueError("凭据登录失败，请检查输入、CLI 版本和工作区的登录限制。")
        if method == LoginMethod.DEVICE:
            raise ValueError("设备码登录未完成，请检查 ChatGPT 安全设置或工作区是否允许设备码登录。")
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
        if identity.method == "chatgpt":
            limits = self.optional("account/rateLimits/read", {"excludeResetCreditDetails": True})
            usage = self.optional("account/usage/read", {})
        elif identity.method == "apiKey" and folder:
            limits, usage = {}, {}
        else:
            return identity
        config = {}
        if folder:
            config = self.optional("config/read", {"includeLayers": False,
                                                   "cwd": str(folder)}).get("config")
        # A missing response is not evidence that the user chose the CLI default.
        known = isinstance(config, dict)
        config = config if known else {}
        model = config.get("model")
        if folder and known and model is None:
            models = self.optional("model/list", {}).get("data")
            if isinstance(models, list):
                model = next((m.get("model") for m in models if isinstance(m, dict)
                              and m.get("isDefault") is True), None)
        if not isinstance(model, str) or not model.strip():
            model = ""
        if read() != identity:
            raise ValueError("检查期间登录身份发生变化，请重新检查。")
        acct = limits.get("accountId")
        if identity.account_id and acct and identity.account_id != acct:
            raise ValueError("额度与登录账号不一致，请重新核对。")
        capacity = config.get("model_context_window")
        if not capacity and model:
            capacity = next((entry.get("context_window") for entry in cached_models(self.profile)
                             if entry.get("slug") == model), None)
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


def cached_models(profile):
    path = profile.home / "models_cache.json"
    try:
        if path.stat().st_size < 10_000_000:
            entries = json.loads(path.read_bytes()).get("models")
            if isinstance(entries, list):
                return [entry for entry in entries if isinstance(entry, dict)]
    except (OSError, ValueError, AttributeError, RecursionError):
        pass
    return []


def model_choices(profile):
    """Ask this account's CLI for selectable IDs without starting a model turn."""
    if not profile.runnable:
        raise ValueError("只读来源不能选择模型。")
    ids = {}
    try:
        with Server(profile) as server:
            params = {"limit": 100}
            seen = set()
            while True:
                page = server.call("model/list", params, timeout=10)
                rows = page.get("data")
                if not isinstance(rows, list):
                    break
                for row in rows:
                    if not isinstance(row, dict) or row.get("hidden"):
                        continue
                    name = row.get("model") or row.get("id")
                    if isinstance(name, str) and name.strip() and name.isprintable():
                        ids[name] = None
                cursor = page.get("nextCursor")
                if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) >= 20:
                    break
                seen.add(cursor)
                params = {"limit": 100, "cursor": cursor}
    except (OSError, ValueError):
        pass
    if ids:
        return tuple(ids), "CLI"
    for row in cached_models(profile):
        name = row.get("slug")
        if (row.get("visibility", "list") == "list" and not row.get("hidden")
                and isinstance(name, str) and name.strip() and name.isprintable()):
            ids[name] = None
    return tuple(ids), "缓存"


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
