"""Read metadata and displayable messages without opening the login file."""

import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
from datetime import datetime

UID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
KINDS = ("交互会话", "自动执行", "辅助任务", "全部记录")


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()


@contextlib.contextmanager
def read_db(prefix):
    home = codex_home()
    candidates = [p for p in home.glob(prefix + "_*.sqlite") if p.stem[len(prefix) + 1 :].isdigit()]
    if not candidates:
        raise FileNotFoundError(f"在 {home} 下找不到 {prefix} 历史数据库。")
    path = max(candidates, key=lambda p: int(p.stem.split("_")[-1]))
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        yield db


def clean(text):
    return " ".join((text or "").split())


def category(src):
    if src in ("cli", "vscode"):
        return KINDS[0]
    if src in ("exec", "appServer", "app_server"):
        return KINDS[1]
    return KINDS[2]


def sessions():
    """Assign local labels in creation order, then sort by recent activity."""
    with read_db("state") as db:
        items = db.execute(
            """
          SELECT id, source, cwd, archived, updated_at, creator_user_id, creator_account_id,
                 coalesce(nullif(name,''), nullif(title,''), substr(preview,1,300),'') label,
                 substr(first_user_message,1,1000) first_msg
          FROM threads ORDER BY created_at, id"""
        ).fetchall()
    labels, records = {}, {}
    for r in items:
        ident = r["id"]
        if not isinstance(ident, str) or not UID.fullmatch(ident):
            continue
        owner = (r["creator_account_id"], r["creator_user_id"])
        account = labels.setdefault(owner, f"账号 {len(labels)+1}") if any(owner) else "早期记录"
        kind = category(r["source"])
        title = clean(r["label"]) or clean(r["first_msg"]) or f"{kind} · {ident[-8:]}"
        if r["archived"]:
            title = "［已归档］" + title
        cwd = (r["cwd"] or "").removeprefix("\\\\?\\")
        try:
            updated = int(r["updated_at"])
            when = datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OverflowError, OSError):
            updated, when = -1, "时间未知"
        records[ident] = dict(
            id=ident,
            kind=kind,
            account=account,
            title=title,
            cwd=cwd,
            when=when,
            archived=r["archived"],
            updated=updated,
            search=" ".join(
                (title, clean(r["first_msg"]), ident, cwd, when, kind, account)
            ).casefold(),
        )
    return dict(sorted(records.items(), key=lambda e: e[1]["updated"], reverse=True))


def decode_message(raw):
    """Keep malformed items local to their row so later messages remain accessible."""
    try:
        item = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(item, dict):
        return None
    if item.get("type") == "agentMessage":
        text = item.get("text")
        return ("Codex", text) if isinstance(text, str) else None
    if item.get("type") != "userMessage" or not isinstance(item.get("content"), list):
        return None
    parts = []
    for c in item["content"]:
        if not isinstance(c, dict):
            return None
        if c.get("type") == "text":
            if not isinstance(c.get("text"), str):
                return None
            parts.append(c["text"])
        elif c.get("type") in ("image", "localImage"):
            parts.append("［图片附件］")
        else:
            parts.append("［附件］")
    return "你", "".join(parts)


def messages(ident):
    with read_db("thread_history") as db:
        for row in db.execute(
            """SELECT item_json FROM thread_items WHERE thread_id=?
            AND item_type IN ('userMessage','agentMessage') ORDER BY rollout_ordinal""",
            (ident,),
        ):
            who, body = decode_message(row[0]) or ("提示", "此条消息无法解析，已跳过。")
            if body.strip():
                yield who, body.strip()


def search_bodies(needle):
    """Run only when a user opts in to searching message text."""
    needle = needle.casefold()
    found = set()
    with read_db("thread_history") as db:
        for key, raw in db.execute(
            """SELECT thread_id, item_json FROM thread_items
            WHERE item_type IN ('userMessage','agentMessage')"""
        ):
            if key in found:
                continue
            message = decode_message(raw)
            if message and needle in message[1].casefold():
                found.add(key)
    return found
