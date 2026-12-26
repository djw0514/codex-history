"""Read-only change detection and live-session evidence, independent of login state."""

import os
import time
from collections import defaultdict
from pathlib import Path

from .storage import database_dir, distinct_sources, project_key, rollout_folders, UID


def is_locked(path):
    """A leftover file is not a running thread. Probe an existing lock without creating one."""
    try:
        with path.open("rb", buffering=0) as stream:
            if os.name == "nt":
                import msvcrt
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBRLCK, 1)
                except PermissionError:
                    return True
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                try:
                    fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return None


def lock_path(profile, ident):
    return profile.home / "thread-writer-locks" / (ident + ".lock")


def scan(profiles):
    """Run in a worker. Include WAL changes, renamed legacy files and outside terminals."""
    stamps = []
    busy = set()
    for profile in distinct_sources(profiles):
        home = profile.home
        if profile.kind == "archive":
            continue
        try:
            directory = database_dir(profile)
            files = [home / "session_index.jsonl", home / "config.toml"]
            for prefix in ("state_", "thread_history_"):
                files.extend(p for p in directory.glob(prefix + "*.sqlite*")
                             if p.name.endswith((".sqlite", ".sqlite-wal")))
            for folder, _ in rollout_folders(profile):
                files.extend(folder.rglob("rollout-*.jsonl"))
            for p in files:
                try:
                    s = p.stat()
                    stamps.append((profile.key, str(p), s.st_size, s.st_mtime_ns))
                except OSError:
                    continue
            for p in (home / "thread-writer-locks").glob("*.lock"):
                if UID.fullmatch(p.stem) and is_locked(p):
                    busy.add(profile.row_key(p.stem))
        except (OSError, ValueError, RuntimeError):
            stamps.append((profile.key, "unavailable", 0, 0))
    return frozenset(stamps), busy


class Terminals:
    def __init__(self):
        self.started = []
        self.external = set()

    def track(self, process, folder, key=None, profile_key=None):
        self.started.append((process, project_key(str(folder)), key, profile_key, time.time_ns()))

    def launches(self):
        self.update()
        return [(profile, started) for _, _, _, profile, started in self.started if profile]

    def update(self):
        self.started = [item for item in self.started if item[0].poll() is None]

    def active(self):
        self.update()
        return self.external | {key for _, _, key, _, _ in self.started if key}

    def conflicts(self, folder, rows):
        path = project_key(str(folder))
        active = self.active()
        return any(item[1] == path for item in self.started) or any(
            key in rows and project_key(rows[key]["cwd"]) == path for key in active
        )


def decorate(rows, registry, identities):
    """Do not confuse an alias, a duplicate login or a manual label with identity proof."""
    owners = defaultdict(list)
    for key, identity in identities.items():
        if key in registry.profiles and identity.fingerprint:
            owners[identity.fingerprint].append(registry.profiles[key].name)
    result = {}
    for key, row in rows.items():
        refs = registry.notes.get(key, {})
        project = registry.projects.get(row["project"], {})
        labels = owners.get(tuple(str(value) for value in row["owner"]), [])
        label = row["account"]
        if len(labels) == 1:
            label = "已核对 · " + labels[0]
        elif refs.get("author"):
            label = "标注 · " + refs["author"]
        elif len(labels) > 1:
            label += "（多处登录）"
        alias = project.get("alias", "")
        folder = project.get("folder") or row["cwd"]
        search = " ".join((row["search"], label, alias, folder, refs.get("note", ""),
                           refs.get("tags", ""))).casefold()
        result[key] = {**row, "account": label, "search": search, "alias": alias,
                       "cwd": folder, "original": row["cwd"], "refs": refs}
    return dict(sorted(result.items(), key=lambda v: (not v[1]["refs"].get("pin"), -v[1]["updated"])))


def filter_date(when, selected):
    if selected in ("", "全部日期"):
        return True
    if selected in ("今天", "近 7 天", "近 30 天"):
        days = {"今天": 1, "近 7 天": 7, "近 30 天": 30}[selected]
        from datetime import date, timedelta
        return when[:10] >= (date.today() - timedelta(days=days-1)).isoformat() and when[:10] <= date.today().isoformat()
    start, _, end = selected.strip().partition("~")
    return start.strip() <= when[:10] <= (end.strip() or start.strip())
