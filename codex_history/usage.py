"""Parse optional Codex App Server fields conservatively. Do not synthesize plan limits."""

from dataclasses import dataclass
from datetime import datetime
import math

NA = "暂不可用"


def number(value):
    return type(value) in (float, int) and 0 <= value < 1e30 and math.isfinite(value)


def reset_time(timestamp):
    if not number(timestamp) or not timestamp:
        return NA
    try:
        return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return NA


@dataclass(frozen=True)
class Window:
    name: str
    used: float | None
    reset: str

    @property
    def remaining(self):
        return f"{max(0, 100 - self.used):g}%" if self.used is not None else NA

    def describe(self):
        used = f"{self.used:g}%" if self.used is not None else NA
        return f"{self.name}   已用 {used}   剩余 {self.remaining}   重置 {self.reset}"


@dataclass(frozen=True)
class Quota:
    windows: tuple = ()
    credits: str = NA
    tokens: str = NA
    blocked: bool = False

    @classmethod
    def parse(cls, limits, usage):
        main = limits.get("rateLimits") or {}
        if not isinstance(main, dict):
            main = {}
        buckets = limits.get("rateLimitsByLimitId")
        rows = []
        if main:
            rows.append((main.get("limitId") or "codex", main))
        if isinstance(buckets, dict):
            for key, snap in buckets.items():
                if isinstance(snap, dict) and not any(k == key or v == snap for k, v in rows):
                    rows.append((key, snap))
        result = []
        for key, snap in rows:
            for window, title in (("primary", "主窗口"), ("secondary", "次窗口")):
                value = snap.get(window)
                if not isinstance(value, dict):
                    continue
                mins = value.get("windowDurationMins")
                if number(mins) and mins:
                    title = f"{mins/60:g} 小时" if not mins % 60 else f"{mins:g} 分钟"
                percent = value.get("usedPercent")
                result.append(Window(f"{snap.get('limitName') or key} · {title}",
                                     percent if number(percent) else None,
                                     reset_time(value.get("resetsAt"))))
        credits = main.get("credits")
        balance = NA
        if isinstance(credits, dict):
            if credits.get("unlimited") is True:
                balance = "不限量"
            elif credits.get("balance") is not None:
                balance = str(credits["balance"]).strip() or NA
        summary = usage.get("summary") or {}
        total = summary.get("lifetimeTokens") if isinstance(summary, dict) else None
        tokens = f"{total:,}" if number(total) else NA
        return cls(tuple(result), balance, tokens, limits.get("ordinaryUsageAllowed") is False
                   or main.get("spendControlReached") is True)

    @property
    def warning(self):
        if self.blocked or any(w.used is not None and w.used >= 100 for w in self.windows):
            return "额度受限，请检查窗口或手动切换账号"
        if any(w.used is not None and w.used >= 90 for w in self.windows):
            return "部分额度剩余不足或等于 10%"
        return ""

    @property
    def short(self):
        if self.warning:
            return self.warning
        return "剩余 " + " / ".join(w.remaining for w in self.windows[:2]) if self.windows else "额度" + NA

    @property
    def detail(self):
        return "\n".join([*(w.describe() for w in self.windows),
                          f"工作区余额  {self.credits}    累计 Token  {self.tokens}",
                          self.warning]).strip()
