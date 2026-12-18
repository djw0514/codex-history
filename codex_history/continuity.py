"""Local, deterministic handoff preparation. No model requests or implicit uploads."""

import math
import re

# Byte ceiling protects the local stdio transport. The model budget is checked separately.
MAX_BYTES = 4 * 1024 * 1024
UNKNOWN_CHARS = 16000
SECTIONS = (
    ("背景与最终目标", None),
    ("主要需求", None),
    ("当前进度", r"目前|当前|进度|已完成|正在|进展|状态|progress|currently"),
    ("已完成", r"完成|已(?:更新|改|实现|修复|通过|验证|添加|生成|安装)|测试通过|done|passed|implemented|fixed"),
    ("待办", r"未完成|尚未|仍需|待办|待验|待补|还需|todo|pending|remaining"),
    ("涉及的重要文件", None),
    ("已确定的技术方案", r"采用|选用|决定|改用|使用了|方案为|选定|decided|using|chosen"),
    ("已知问题与下一步", r"失败|错误|风险|问题|异常|后续|下一步|建议|报错|error|next|issue|fail"),
    ("关键约束", r"必须|避免|不得|禁止|保留|限制|仅限|不能|不要|需要|约束|must|never|only|avoid"),
)
FILES = re.compile(r"(?i)(?<![\w.\-\\/])(?:[a-z]:)?[\w.\-\\/]+\.(?:py|cpp|cc|c|h|go|rs|java|m?js|tsx?|jsx|md|"
                   r"json|css|vue|html|cs|yml|yaml|toml|ini|ps1|sql|ipynb|txt|tex|docx|sh)\b")


def estimate(text):
    # Approximation, not a tokenizer. Reserve capacity for instructions, tools and a reply.
    non_ascii = len(text) - len(text.encode("ascii", "ignore"))
    return math.ceil(non_ascii * 1.4 + (len(text) - non_ascii) / 3)


def budget(capacity):
    return int(capacity * .7) if capacity else None


def validate_text(text, capacity=None):
    if "\x00" in text or len(text.encode("utf8")) > MAX_BYTES:
        raise ValueError("交接正文包含空字符或超过 4 MiB，请裁剪后重试。")
    if not capacity and len(text) > UNKNOWN_CHARS:
        raise ValueError("目标模型容量暂不可用，按 16,000 字保守限制。可裁剪或改用本地摘要。")
    if capacity and estimate(text) > budget(capacity):
        raise ValueError("超过本次建议交接预算，请裁剪、精简或使用本地摘要。")


def trim(text, capacity):
    try:
        validate_text(text, capacity)
        return text
    except ValueError:
        pass
    marker = "〔已裁去前文，仅保留末尾〕\n"
    text = text.replace("\0", "")
    lo, hi = 0, len(text)
    while lo < hi:
        size = (lo + hi + 1) // 2
        try:
            validate_text(marker + text[-size:], capacity)
            lo = size
        except ValueError:
            hi = size - 1
    return marker + text[-lo:] if lo else ""


def transcript(messages):
    return "\n\n".join(f"【{who}】\n{body}" for who, body in messages if who in ("你", "Codex"))


def last_rounds(messages, count):
    """One user request and all its replies. Omit unanswered requests and orphan replies."""
    if not 1 <= count <= 10000:
        raise ValueError("请填写 1 至 10000 的轮数。")
    groups = []
    for who, text in messages:
        if who == "你":
            groups.append([(who, text)])
        elif who == "Codex" and groups:
            groups[-1].append((who, text))
    complete = [g for g in groups if len(g) > 1]
    return transcript(item for group in complete[-count:] for item in group)


def summarize(messages, changed=()):
    """Extract attributable statements. A file mention alone is never evidence of an edit."""
    requests, replies, lines, mentions = [], [], [], []
    for who, raw in messages:
        if who not in ("你", "Codex"):
            continue
        prose = re.sub(r"```.*?(?:```|$)", " ", raw, flags=re.S)
        mentions.extend(FILES.findall(raw)[:16])
        for line in re.split(r"[\r\n]+|(?<=[。！？])", prose):
            line = line.strip(" \t#*·-")
            if len(line) < 2:
                continue
            line = line[:260] + ("…" if len(line) > 260 else "")
            lines.append(line)
            (requests if who == "你" else replies).append(line)
    known = list(dict.fromkeys(changed))
    mentioned = [v for v in dict.fromkeys(mentions) if v not in known]
    result = ["# 项目交接摘要（本地摘录，请核对）"]
    for title, pattern in SECTIONS:
        if title == "背景与最终目标":
            values = requests[:2]
        elif title == "主要需求":
            values = list(dict.fromkeys(requests))[-7:]
        elif title == "涉及的重要文件":
            values = ["变更记录 · " + name for name in known[-20:]]
            values.extend("正文提及，修改情况待核对 · " + name for name in mentioned[-10:])
        else:
            pool = replies if title in ("当前进度", "已完成", "已确定的技术方案") else lines
            values = [line for line in pool if re.search(pattern, line, re.I)]
            if title == "已完成":
                values = [v for v in values if not re.search(
                    r"未|待|需|将|失败|没[有能]|无法|不能|pending|not |fail", v, re.I)]
            values = list(dict.fromkeys(values))[-(2 if title == "当前进度" else 5):]
        result.extend(["", "## " + title, *["- " + value for value in values or ["待补充"]]])
    return "\n".join(result)
