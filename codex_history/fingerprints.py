"""Per-home Dubias probes. Only Codex CLI handles the account's credentials."""

from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

from .accounts import inspect_account
from .terminal import child_env, direct_cli, find_cli, spawn_cli

RETRIES = 3
REQUEST_TIMEOUT = 120
# Cover all attempts plus time to load the bank and verify the account.
CLAIM_TIMEOUT = 3 * (1 + RETRIES) * REQUEST_TIMEOUT + 360


@dataclass(frozen=True)
class Status:
    enabled: bool = True
    day: str = ""
    started: float = 0
    automatic: bool = False
    result: str = ""

    @property
    def running(self):
        # A crashed process must not block manual checks forever.
        return bool(self.started and not self.result and 0 <= time.time() - self.started < CLAIM_TIMEOUT)

    @property
    def description(self):
        if not self.started:
            return "暂无记录"
        when = datetime.fromtimestamp(self.started).strftime("%Y-%m-%d %H:%M")
        result = self.result or ("检测中…" if self.running else "上次检测中断")
        return f"{when}  {'自动' if self.automatic else '手动'}  {result}"

    def due(self):
        return self.enabled and not self.running and self.day != date.today().isoformat()


class Store:
    """A short transaction claims the day before any model request, including across windows."""

    def __init__(self, root):
        self.path = root / "model-fingerprints.sqlite3"

    @staticmethod
    def key(profile):
        # The default CLI can point to different homes, or alias a managed account.
        return hashlib.sha256(os.path.normcase(str(profile.home)).encode("utf8")).hexdigest()

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.3)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS checks (
                home TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1,
                day TEXT NOT NULL DEFAULT '', started REAL NOT NULL DEFAULT 0,
                automatic INTEGER NOT NULL DEFAULT 0, result TEXT NOT NULL DEFAULT '')""")
            yield db

    def status(self, profile):
        if not self.path.exists():
            return Status()
        with self.connect() as db:
            row = db.execute("SELECT enabled, day, started, automatic, result FROM checks WHERE home=?",
                             (self.key(profile),)).fetchone()
            return Status(*row) if row else Status()

    def enable(self, profile, enabled):
        with self.connect() as db:
            db.execute("""INSERT INTO checks(home, enabled) VALUES (?, ?)
                          ON CONFLICT(home) DO UPDATE SET enabled=excluded.enabled""",
                       (self.key(profile), enabled))

    def claim(self, profile, automatic):
        with self.connect() as db:
            key = self.key(profile)
            db.execute("INSERT OR IGNORE INTO checks(home) VALUES (?)", (key,))
            now = time.time()
            day = datetime.fromtimestamp(now).date().isoformat()
            # A manual run does not erase the reservation for today's automatic run.
            changed = db.execute("""UPDATE checks SET started=?, automatic=?, result='',
                                    day=CASE WHEN ? THEN ? ELSE day END
                                    WHERE home=? AND (NOT ? OR (enabled AND day<>?))
                                    AND (started=0 OR result<>'' OR started<=? OR started>?)""",
                                 (now, automatic, automatic, day, key, automatic, day, now - CLAIM_TIMEOUT, now))
            return now if changed.rowcount else None

    def finish(self, profile, started, result):
        with self.connect() as db:
            db.execute("UPDATE checks SET result=? WHERE home=? AND started=? AND result=''",
                       (result, self.key(profile), started))


class ProbeError(Exception):
    """Only fixed, safe-to-display diagnostics may be stored."""


def load_detector():
    try:
        import lmfpd
    except ImportError:
        raise ProbeError("缺少 Dubias 依赖，请安装 requirements.txt 或更新程序。") from None
    try:
        return lmfpd, lmfpd.load()
    except Exception:
        raise ProbeError("无法加载 Dubias 参考库，请检查网络与本机缓存。") from None


def score(detector, outputs):
    analysis = detector.analyze(outputs, strict=True)
    if analysis["decision"] == "not_model":
        return "无法判断，数字序列不符合参考库的模型回答特征。"
    if analysis["decision"] != "scored" or analysis["used_outputs"] != 3 or not analysis["results"]:
        return "无法判断，未取得 3 份有效回答。"
    top = analysis["results"][0]
    name = top["display_name"] or top["model"]
    probability = top["probability"]
    suffix = f"（库内概率 {probability:.1%}）" if probability is not None else ""
    return f"最相似  {name}{suffix}"


def final_reply(raw):
    """Follow Dubias' codex-cli rules. Never score a tool result or an incomplete turn."""
    reply, completed = "", False
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            raise ProbeError("Codex 返回了无效的 JSON。") from None
        if not isinstance(event, dict):
            raise ProbeError("Codex 返回了无效的事件。")
        kind = event.get("type", "")
        if kind == "turn.failed" or (kind == "error" and event.get("severity") != "warning"):
            raise ProbeError("Codex 请求失败，请检查登录和网络。")
        if kind == "turn.completed":
            completed = True
        if kind.startswith("item."):
            item = event.get("item") or {}
            if item.get("type") == "error" and item.get("severity") == "warning":
                continue
            if item.get("type") not in ("reasoning", "agent_message"):
                raise ProbeError("本轮发生工具调用或出现未知回答类型，已停止。")
            if kind == "item.completed" and item["type"] == "agent_message":
                reply = item.get("text") or ""
    if not completed or not reply.strip():
        raise ProbeError("Codex 未返回完整的最终回答。")
    return reply


class Probe:
    """One cancellable round of three independent ephemeral CLI turns."""

    def __init__(self, profile, automatic):
        self.profile = profile
        self.automatic = automatic
        self.phase = "正在核对登录和额度…"
        self.cancelled = threading.Event()
        self.process = None

    def stop(self):
        self.cancelled.set()
        process = self.process
        if process is not None:
            with suppress(OSError):
                process.kill()

    def check(self):
        if self.cancelled.is_set():
            raise ProbeError("检测已取消。")

    def ask(self, cli, folder, model, prompt):
        self.check()
        self.profile.check_home()
        args = [*cli, "--no-daemon", "exec", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--web-search", "disabled", "--no-subagents",
                "--no-read-memories", "-c", "project_doc_max_bytes=0", "-c", "mcp_servers={}",
                "--effort", "low", "--json"]
        for feature in ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "multi_agent_v2"):
            args.extend(["--disable", feature])
        if model:
            args.extend(["--model", model])
        process = spawn_cli([*args, "-"], cwd=folder, env=child_env(self.profile.home),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
        self.process = process
        try:
            self.check()
            raw, _ = process.communicate(prompt.encode("utf8"), timeout=REQUEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ProbeError("Codex 响应超时，请检查网络或稍后手动重试。") from None
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
            self.process = None
        self.check()
        if process.returncode:
            raise ProbeError("Codex 请求失败，请检查登录、网络、模型和 CLI 版本。")
        return final_reply(raw)

    def measure(self, folder, identity):
        self.phase = "正在加载 Dubias 参考库…"
        cli = direct_cli(find_cli())
        if len(cli) != 1:
            raise ProbeError("找不到原生 codex.exe，请更新 Codex CLI。")
        sdk, detector = load_detector()
        outputs = []
        for n, challenge in enumerate(sdk.generate_challenges(3), 1):
            count = challenge["expected_count"]
            for attempt in range(RETRIES + 1):
                self.phase = f"正在采样  {n}/3" + (f"（重试 {attempt}/3）" if attempt else "…")
                sample = folder / f"{n}-{attempt}"
                sample.mkdir()
                try:
                    reply = self.ask(cli, sample, identity.model, challenge["prompt"])
                    numbers = sdk.parse_numbers(reply)
                    if len(numbers) < max(80, math.ceil(count * 0.55)):
                        raise ProbeError(f"第 {n} 份回答有效数字不足。")
                    break
                except ProbeError:
                    self.check()
                    if attempt == RETRIES:
                        raise ProbeError(f"第 {n} 份回答连续失败 4 次，已停止。") from None
                    if self.cancelled.wait(1):
                        self.check()
            outputs.append({"text": " ".join(map(str, numbers[:count])), "expected_count": count})
        self.check()
        self.phase = "正在本机评分…"
        if inspect_account(self.profile) != identity:
            raise ProbeError("登录身份已改变，已放弃本轮结果。")
        self.check()
        return score(detector, outputs)

    def run(self, store):
        p = self.profile
        if not p.runnable or (self.automatic and not store.status(p).due()):
            return ""
        with TemporaryDirectory(prefix="codex-history-probe-") as folder:
            try:
                p.check_home()
                identity = inspect_account(p, Path(folder))
                p.check_home()
            except (OSError, ValueError):
                return "无法核对登录，请先检查账号和 CLI。"
            if identity.method not in ("chatgpt", "apiKey"):
                return "请登录支持的 Codex 账号后再检测。"
            if not identity.model:
                return "无法确认当前模型，未发起采样。请检查 CLI 配置后重试。"
            if identity.quota.blocked or any(w.used is not None and w.used >= 100 for w in identity.quota.windows):
                return "账号额度受限，已跳过。"
            if self.cancelled.is_set():
                return "检测已取消。"
            started = store.claim(p, self.automatic)
            if started is None:
                return "" if self.automatic else "此账号已有检测在进行。"
            try:
                result = self.measure(Path(folder), identity)
            except ProbeError as exc:
                result = str(exc)
            except Exception:
                result = "检测失败，请检查 Codex CLI 和 Dubias 参考库。"
            if self.cancelled.is_set():
                result = "检测已取消。"
            model = identity.model or "CLI 默认模型"
            store.finish(p, started, f"{model}  ·  {result}")
            return ""
