"""Read metadata and displayable messages without opening the login file."""

import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
from datetime import datetime
from collections import defaultdict, OrderedDict

from .privacy import redact
from .locations import check_transfers, folder_location

try:
    import tomllib
except ImportError:  # Python 3.10
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

UID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
KINDS = ("交互会话", "自动执行", "辅助任务", "全部记录")
_UNREADABLE_MESSAGE = ("提示", "此条消息无法解析，已跳过。")


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()


@contextlib.contextmanager
def read_db(prefix, home=None):
    home = home or codex_home()
    candidates = [p for p in home.glob(prefix + "_*.sqlite") if p.stem[len(prefix) + 1 :].isdigit()]
    if not candidates:
        raise FileNotFoundError(f"在 {home} 下找不到 {prefix} 历史数据库。")
    path = max(candidates, key=lambda p: int(p.stem.split("_")[-1]))
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        yield db


def clean(text):
    return " ".join(str(text or "").split())


def category(src):
    if src in ("cli", "vscode"):
        return KINDS[0]
    if src in ("exec", "appServer", "app_server"):
        return KINDS[1]
    return KINDS[2]


def sessions(home=None):
    """Assign local labels in creation order, then sort by recent activity."""
    with read_db("state", home) as db:
        columns = {column[1] for column in db.execute("PRAGMA table_info(threads)")}
        if "id" not in columns:
            raise sqlite3.DatabaseError("Missing threads index")

        def field(name, default="NULL"):
            return name if name in columns else default

        def timestamp(name):
            return field(name, field(name + "_ms") + " / 1000")

        # Older CLI versions may have no creator columns or thread names.
        items = db.execute(f"""
            SELECT id, {field('source')} AS source, {field('cwd')} AS cwd,
                   {field('archived', '0')} AS archived,
                   CAST({timestamp('created_at')} AS INTEGER) AS created_at,
                   {timestamp('updated_at')} AS updated_at,
                   {field('creator_user_id')} AS creator_user_id,
                   {field('creator_account_id')} AS creator_account_id,
                   coalesce(nullif({field('name')},''), nullif({field('title')},''),
                            substr({field('preview')},1,300),'') label,
                   substr({field('first_user_message')},1,1000) first_msg
            FROM threads ORDER BY created_at, id""").fetchall()
    labels, records = {}, {}
    for r in items:
        ident = r["id"]
        if not isinstance(ident, str) or not UID.fullmatch(ident):
            continue
        owner = (r["creator_account_id"], r["creator_user_id"])
        account = labels.setdefault(owner, f"账号 {len(labels)+1}") if any(owner) else "早期记录"
        kind = category(r["source"])
        title = clean(r["label"]) or clean(r["first_msg"]) or f"{kind} · {ident[-8:]}"
        title = redact(title)
        if r["archived"]:
            title = "［已归档］" + title
        cwd = str(r["cwd"] or "").removeprefix("\\\\?\\")
        try:
            updated = int(r["updated_at"])
            when = datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OverflowError, OSError):
            updated, when = -1, "时间未知"
        records[ident] = dict(
            id=ident,
            owner=owner,
            created=r["created_at"] or 0,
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


def messages(ident, home=None):
    with read_db("thread_history", home) as db:
        for row in db.execute(
            """SELECT item_json FROM thread_items WHERE thread_id=?
            AND item_type IN ('userMessage','agentMessage') ORDER BY rollout_ordinal""",
            (ident,),
        ):
            who, body = decode_message(row[0]) or _UNREADABLE_MESSAGE
            if body.strip():
                yield who, body.strip()


def _search_rows(home, incomplete):
    """A single broken message makes the thread eligible for JSONL search too."""
    with read_db("thread_history", home) as db:
        for key, raw in db.execute(
            """SELECT thread_id, item_json FROM thread_items
            WHERE item_type IN ('userMessage','agentMessage')"""
        ):
            message = decode_message(raw)
            if message is None:
                incomplete.add(key)
            elif message[1].strip():
                yield key, message[1].casefold()


def search_bodies(needle, home=None, indexed=None):
    """Run only when a user opts in to searching message text."""
    needle = needle.casefold()
    found, incomplete = set(), set()
    for key, text in _search_rows(home, incomplete):
        if indexed is not None:
            indexed.add(key)
        if key not in found and needle in text:
            found.add(key)
    if indexed is not None:
        indexed.difference_update(incomplete)
    return found


def sqlite_override(profile):
    if profile.kind == "default" and profile.inherited_home is None:
        return os.environ.get("CODEX_SQLITE_HOME")


def database_dir(profile):
    override = sqlite_override(profile)
    config = profile.home / "config.toml"
    if not override and tomllib and config.is_file():
        with config.open("rb") as stream:
            override = tomllib.load(stream).get("sqlite_home")
    if not override:
        return profile.home
    if not isinstance(override, str):
        raise ValueError("sqlite_home 路径无效")
    return (profile.home / Path(override).expanduser()).absolute()


def project_key(cwd):
    return os.path.normcase(os.path.normpath(cwd)) if cwd else ""


def _events(path, ident, *, strict=False):
    verified = False
    with path.open("rb") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                event = None
            if not (isinstance(event, dict) and isinstance(event.get("payload"), dict)
                    and isinstance(event.get("type"), str)):
                if strict or not verified:
                    raise ValueError("会话文件损坏或未写完。")
                continue
            if event["type"] == "session_meta":
                if event["payload"].get("id") != ident:
                    raise ValueError("会话文件编号不匹配")
                verified = True
            if not verified:
                raise ValueError("会话文件缺少元数据")
            yield event["type"], event["payload"]
    if not verified:
        raise ValueError("会话文件缺少元数据")


def _legacy_messages(path, ident, *, strict=False):
    # Use visible events where available. Do not expose system prompts or tool output.
    have_events = False
    for kind, payload in _events(path, ident, strict=strict):
        if kind != "event_msg":
            continue
        who = {"user_message": "你", "agent_message": "Codex"}.get(str(payload.get("type")))
        text = payload.get("message")
        if strict and who and not isinstance(text, str):
            raise ValueError("会话消息缺少正文。")
        if who == "你" and isinstance(text, str):
            # Mirror decode_message without serializing image URLs or local paths.
            images = sum(len(v) for v in (payload.get("images"), payload.get("local_images"))
                         if isinstance(v, list))
            text = "［图片附件］" * images + text
        if who and isinstance(text, str) and text.strip():
            have_events = True
            yield who, text.strip()
    if have_events:
        return
    for kind, payload in _events(path, ident, strict=strict):
        if kind != "response_item" or payload.get("type") != "message":
            continue
        who = {"user": "你", "assistant": "Codex"}.get(str(payload.get("role")))
        content = payload.get("content")
        if strict and who and (not isinstance(content, list) or any(
                not isinstance(p, dict) or (p.get("type") in ("input_text", "output_text", "text")
                                            and not isinstance(p.get("text"), str)) for p in content)):
            raise ValueError("会话消息格式有误。")
        if not who or not isinstance(content, list):
            continue
        text = "\n".join(p["text"] for p in content if isinstance(p, dict)
                         and p.get("type") in ("input_text", "output_text", "text")
                         and isinstance(p.get("text"), str))
        if text.strip():
            yield who, text.strip()


def _legacy_record(path, ident, archived):
    # Only inspect the first line for the index. Read conversation text on demand.
    with path.open("rb") as stream:
        first = json.loads(stream.readline(1_048_576))
    if not isinstance(first, dict) or first.get("type") != "session_meta":
        raise ValueError("会话文件缺少元数据")
    meta = first.get("payload")
    if not isinstance(meta, dict) or meta.get("id") != ident:
        raise ValueError("会话文件编号不匹配")
    source = meta.get("source", "cli")
    kind = category(source)
    cwd = str(meta.get("cwd") or "").removeprefix("\\\\?\\")
    modified = int(path.stat().st_mtime)
    when = datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M")
    title = ("［已归档］" if archived else "") + "本地文件 · " + ident[-8:]
    return dict(id=ident, title=title, cwd=cwd, when=when, updated=modified, created=modified,
                owner=(None, None), kind=kind, archived=archived, legacy=True,
                search=" ".join((title, cwd, when, ident, kind)).casefold())


def rollout_folders(profile):
    home = profile.home
    for name in ("sessions", "archived_sessions"):
        try:
            folder = folder_location(home, name)
        except (OSError, ValueError, RuntimeError):
            continue
        if folder.is_dir() and (profile.runnable or folder.resolve().is_relative_to(home.resolve())):
            yield folder, name == "archived_sessions"


def _rollouts(profile, indexed):
    for folder, archived in rollout_folders(profile):
        root = folder.resolve()
        for path in folder.rglob("rollout-*.jsonl"):
            ident = path.stem[-36:]
            try:
                # Unknown empty files are not sessions. An indexed file truncated
                # to zero, however, must still reach the strict backup reader.
                if (UID.fullmatch(ident) and path.resolve().is_relative_to(root)
                        and (path.stat().st_size or ident in indexed)):
                    yield ident, path, archived
            except FileNotFoundError:  # A running CLI may archive a file during refresh.
                continue


def managed_default(profiles, *, check_home_only=False):
    """Compare homes before applying an optional SQLite override."""
    default = next((p for p in profiles if p.key == "default"), None)
    if default is None or (not check_home_only and sqlite_override(default)):
        return None
    try:
        home = default.home.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    for profile in profiles:
        if not profile.managed:
            continue
        try:
            if profile.home.resolve() == home:
                return profile
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def distinct_sources(profiles):
    profiles = tuple(profiles)
    if managed_default(profiles) is None:
        return profiles
    return tuple(p for p in profiles if p.key != "default")


def catalog(profiles):
    """Merge indexes without modifying any database. Keep duplicate UUIDs source-scoped."""
    records, warnings, seen = {}, [], set()
    for profile in distinct_sources(profiles):
        try:
            home = profile.home
            if not home.is_dir():
                warnings.append(f"{profile.name} 的数据目录不可用")
                continue
            if profile.kind == "archive":
                from .archives import archived_rows
                records.update(archived_rows(profile))
                continue
            if profile.runnable:
                try:
                    check_transfers(home)
                except ValueError as exc:
                    warnings.append(f"{profile.name}　{exc}")
            dbdir = database_dir(profile)
            physical = dbdir.resolve()
            if physical in seen:
                warnings.append(f"{profile.name} 的数据库已由其他来源载入")
                continue
            seen.add(physical)
            try:
                items = sessions(dbdir)
            except FileNotFoundError:
                items = {}
            except (OSError, sqlite3.Error, ValueError, TypeError):
                warnings.append(f"{profile.name} 的索引无法读取，尝试会话文件")
                items = {}
            missing = 0
            for ident, path, archived in _rollouts(profile, items):
                if ident not in items:
                    try:
                        items[ident] = _legacy_record(path, ident, archived)
                    except (OSError, ValueError, OverflowError, RecursionError):
                        missing += 1
                        continue
                items[ident]["file"] = path
            if missing:
                warnings.append(f"{profile.name} 有 {missing} 个会话文件无法识别")
            if not items and not profile.managed:
                warnings.append(f"{profile.name} 暂无可读历史")
            for ident, item in items.items():
                item.update(profile=profile, dbdir=dbdir, project=project_key(item["cwd"]))
                records[profile.row_key(ident)] = item
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OverflowError, sqlite3.Error):
            warnings.append(f"{profile.name} 的路径或配置无法读取")
    labels = {}
    for r in sorted(records.values(), key=lambda x: (x["created"] or 0, x["id"])):
        owner = r["owner"]
        label = labels.setdefault(owner, f"账号 {len(labels)+1}") if any(owner) else "早期记录"
        # Regenerate the searchable label after merging the per-home creation orders.
        if "account" in r:
            r["search"] = r["search"].removesuffix(" " + r["account"].casefold())
        r["account"] = label
        r["search"] += f" {label} {r['profile'].name}".casefold()
    return dict(sorted(records.items(), key=lambda kv: -kv[1]["updated"])), warnings


def _covers(longer, shorter):
    """Each row, including a damaged one, needs its own ordered match."""
    remaining = iter(longer)
    return all(any(row == _UNREADABLE_MESSAGE or row == item for item in remaining)
               for row in shorter)


def _history_messages(record, *, strict=False):
    path = record.get("file")
    ident = record["id"]
    if record.get("legacy"):
        return _legacy_messages(path, ident, strict=strict)
    rows = messages(ident, record["dbdir"])
    if not path:
        return rows

    # Choose a single transcript before displaying anything, so switching to
    # JSONL partway through a damaged thread cannot duplicate the first turns.
    indexed = []
    try:
        indexed.extend(rows)
    except FileNotFoundError:
        return _legacy_messages(path, ident, strict=strict)
    except (OSError, sqlite3.Error):
        indexed.append(_UNREADABLE_MESSAGE)
    try:
        recovered = list(_legacy_messages(path, ident, strict=strict))
    except (OSError, ValueError):
        if strict or not indexed:
            raise
        return indexed
    # A valid SQLite prefix can still be missing the latest turns. Never merge
    # conflicting transcripts by concatenation or by message count alone.
    if len(recovered) >= len(indexed) and _covers(recovered, indexed):
        return recovered
    if strict and (_UNREADABLE_MESSAGE in indexed or not _covers(indexed, recovered)):
        raise ValueError("数据库和会话文件正文不一致，无法确认完整性。")
    return indexed


def preview(record, *, require_complete=False):
    if record.get("snapshot"):
        from .archives import read_entry
        for who, message in read_entry(record)["messages"]:
            yield who, message
        return
    for who, text in _history_messages(record, strict=require_complete):
        if require_complete and who not in ("你", "Codex"):
            raise ValueError("会话正文不完整，无法从本地会话文件恢复全部消息。")
        yield who, redact(text)


def search_catalog(records, needle, cache=None):
    """Search each database once and fall back to JSONL for unindexed threads."""
    needle = needle.casefold()
    by_db = defaultdict(list)
    for key, row in records.items():
        by_db[row["dbdir"]].append((key, row))
    hits, warnings = set(), []
    for directory, group in by_db.items():
        if group[0][1].get("snapshot"):
            for key, record in group:
                try:
                    if any(needle in text.casefold() for _, text in preview(record)):
                        hits.add(key)
                except (OSError, ValueError, TypeError):
                    warnings.append(record["profile"].name)
            continue
        indexed, matched = set(), set()
        try:
            matched = (cache.find(directory, needle, indexed) if cache is not None
                       else search_bodies(needle, directory, indexed))
        except (OSError, sqlite3.Error):
            if any(not row.get("file") for _, row in group):
                warnings.append(group[0][1]["profile"].name)
        for key, row in group:
            if row["id"] in matched:
                hits.add(key)
            elif row["id"] not in indexed and row.get("file"):
                try:
                    if any(needle in body.casefold() for _, body in _legacy_messages(row["file"], row["id"])):
                        hits.add(key)
                except (OSError, ValueError, TypeError):
                    warnings.append(row["profile"].name)
    return hits, sorted(set(warnings))


class TextCache:
    """A bounded, lazy, in-memory index. Only one UI search worker enters it at a time."""

    def __init__(self, size=64 * 1024 * 1024):
        self.size = size
        self.items = OrderedDict()
        self.bytes = 0

    @staticmethod
    def stamp(directory):
        return tuple(sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns)
                            for p in directory.glob("thread_history_*.sqlite*")
                            if p.name.endswith((".sqlite", ".sqlite-wal"))))

    def find(self, directory, needle, indexed):
        stamp = self.stamp(directory)
        word = needle.casefold().encode("utf8")
        old = self.items.pop(directory, None)
        if old:
            if old[0] == stamp:
                self.items[directory] = old
                indexed.update(old[1])
                indexed.difference_update(old[3])
                return {k for k, values in old[1].items() if any(word in b for b in values)}
            self.bytes -= old[2]
        text, found, size = defaultdict(list), set(), 0
        incomplete = set()
        for ident, body in _search_rows(directory, incomplete):
            indexed.add(ident)
            data = body.encode("utf8")
            if word in data:
                found.add(ident)
            size += len(data) + 64
            if size <= self.size:
                text[ident].append(data)
        indexed.difference_update(incomplete)
        size += len(incomplete) * 128
        if size <= self.size and self.stamp(directory) == stamp:
            while self.items and self.bytes + size > self.size:
                self.bytes -= self.items.popitem(last=False)[1][2]
            self.items[directory] = stamp, text, size, incomplete
            self.bytes += size
        return found
