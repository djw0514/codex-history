"""The local catalogue contains names, locations and thread references, never tokens."""

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from .proxy import feature_table
from .storage import codex_home, managed_default, UID
from .locations import local_folder, writable_location


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    home: Path
    kind: str
    inherited_home: Path | None = None
    registry: "Registry | None" = field(default=None, compare=False, repr=False)

    @property
    def managed(self):
        return self.kind == "managed"

    @property
    def runnable(self):
        return self.kind in ("default", "managed")

    def check_home(self):
        if self.registry is not None:
            self.registry.require_registered(self)
        if not self.home.is_dir():
            raise ValueError(f"{self.name} 的数据目录不可用，请检查路径。")
        if self.managed and self.home.resolve() != self.home.parent / self.key:
            raise ValueError("账号目录发生重定向，已取消操作。")

    def row_key(self, ident):
        return ident if self.key == "default" else f"{self.key}/{ident}"


def _label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 32 or not value.isprintable():
        raise ValueError("名称须为 1 至 32 个可显示的字符。")
    return value.strip()


def _row_key(value):
    if not isinstance(value, str):
        return False
    source, _, ident = value.rpartition("/")
    return bool((not source or re.fullmatch("[a-f0-9]{32}", source)) and UID.fullmatch(ident))


def clean_notes(data):
    result = {}
    for key, fields in data.items():
        if not _row_key(key) or not isinstance(fields, dict):
            continue
        result[key] = {k: bool(fields.get(k)) for k in ("star", "pin")}
        for name, limit in (("tags", 512), ("note", 8000), ("author", 64)):
            value = fields.get(name, "")
            result[key][name] = value[:limit].strip() if isinstance(value, str) else ""
    return result


def clean_projects(data):
    return {key: {n: fields[n][:4096] for n in ("alias", "folder", "default")
                  if isinstance(fields.get(n), str)}
            for key, fields in data.items() if isinstance(key, str) and isinstance(fields, dict)}


def clean_prefs(data):
    prefs = {}
    for name in ("dark", "proxy_new"):
        if isinstance(data.get(name), bool):
            prefs[name] = data[name]
    for name, low in (("refresh", 60), ("watch", 3)):
        n = data.get(name)
        if type(n) is int and (n == 0 or low <= n <= 86400):
            prefs[name] = n
    return prefs


class Registry:
    """Keep the default CLI home separate from the managed account directories."""

    def __init__(self, root=None, default=None, *, fallback=False, recover=False):
        if root is None:
            local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
            root = Path(local) / "CodexHistory"
        self.root = Path(root).absolute()
        self.file = self.root / "accounts.json"
        self.data_root = self.root
        # Retain locations for removed profiles so they can be recovered after switching drives.
        self._locations = {}
        self._explicit_default = default
        self.default = Profile("default", "默认 CLI", default or codex_home(), "default", registry=self)
        self._stamp = None
        self.profiles = {self.default.key: self.default}
        self._default_alias = None
        self.active = self.default.key
        self.links = {}
        self.notes, self.projects = {}, {}
        self.prefs = {"dark": False, "refresh": 300, "watch": 8, "proxy_new": True}
        self._saved = None
        self.read_only = fallback
        self.unavailable = []
        if fallback:
            if default is None:
                self._separate_default()
            return
        try:
            with self.file.open("rb") as stream:
                self._saved = stream.read()
                self._stamp = self._signature(os.fstat(stream.fileno()))
        except FileNotFoundError:
            if default is None:
                self._separate_default()
            return
        try:
            cfg = json.loads(self._saved)
            if cfg["version"] != 1:
                raise ValueError()
            if not isinstance(cfg["profiles"], list):
                raise ValueError()
            self.data_root = local_folder(cfg.get("data_root", str(self.root)))
            for key, path in cfg.get("locations", {}).items():
                if not re.fullmatch("[a-f0-9]{32}", key):
                    raise ValueError()
                self._locations[key] = local_folder(path)
            if default is None:
                self._separate_default()
            for row in cfg["profiles"]:
                try:
                    key, kind = row["id"], row["kind"]
                    if not re.fullmatch("[a-f0-9]{32}", key) or key in self.profiles:
                        raise ValueError()
                    if kind not in ("managed", "history", "archive"):
                        raise ValueError()
                    home = self._managed_home(key) if kind == "managed" else Path(row["path"])
                    if not home.is_absolute():
                        raise ValueError()
                    self.profiles[key] = Profile(key, self._name(row["name"]), home, kind, registry=self)
                except (ValueError, TypeError, KeyError, OSError):
                    if not recover:
                        raise
                    self.unavailable.append(row)
            self._default_alias = managed_default(self.profiles.values())
            if self.profiles.get(cfg["active"], self.default).runnable and cfg["active"] in self.profiles:
                self.active = cfg["active"]
            elif not recover and cfg["active"] not in self.profiles:
                raise ValueError()
            for dest, src in cfg["links"].items():
                if not _row_key(dest) or not _row_key(src):
                    raise ValueError()
                self.links[dest] = src
            self.notes = clean_notes(cfg.get("notes", {}))
            self.projects = clean_projects(cfg.get("projects", {}))
            self.prefs.update(clean_prefs(cfg.get("prefs", {})))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            raise ValueError(f"无法解析账号列表，原文件已保留。请检查 {self.file}") from error

    def _managed_home(self, key):
        return self._locations.get(key, self.root) / "profiles" / key

    def _separate_default(self):
        # The directory survives removal. A terminal can keep inheriting it long
        # after the corresponding entry has disappeared from accounts.json.
        home = self.default.home
        try:
            home = home.resolve()
        except (OSError, ValueError, RuntimeError):
            pass
        key = home.name.lower()
        if (re.fullmatch("[a-f0-9]{32}", key) and home.parent.name.lower() == "profiles"
                and (self._managed_home(key) in (home, self.default.home)
                     or home.parent.parent == self.data_root or self.read_only)):
            self.default = replace(self.default, home=Path.home() / ".codex", inherited_home=self.default.home)
            self.profiles["default"] = self.default

    @staticmethod
    def _signature(info):
        return info.st_ino, info.st_size, info.st_mtime_ns

    def newer(self):
        """Load a replacement snapshot only when a different window has saved."""
        try:
            stamp = self._signature(self.file.stat())
        except FileNotFoundError:
            stamp = None
        if stamp == self._stamp:
            return None
        if stamp is None:
            raise ValueError("账号登记文件不见了，操作已暂停。")
        updated = Registry(self.root, self._explicit_default, recover=True)
        if updated._saved is None:
            raise ValueError("读取账号登记失败，操作已暂停。")
        return updated

    def require_registered(self, profile):
        latest = self.newer() or self
        if self.read_only or profile not in latest.sources:
            raise ValueError("账号已移除或登记已改变，请刷新后重试。")

    def set_data_root(self, path):
        if self.read_only:
            raise ValueError("账号登记文件只读，无法更改存储位置。")
        root = writable_location(path)
        if any(root.is_relative_to(p.home.resolve()) for p in self.sources):
            raise ValueError("请选择账号和历史目录以外的文件夹。")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not os.access(root, os.W_OK):
            raise ValueError("所选目录不可写，请选择其他位置。")
        self._save(self.profiles, self.active, self.links, data_root=root)

    def data_folder(self, kind):
        """Never fall back to the system drive when a chosen disk is unavailable."""
        if self.data_root != self.root:
            if not self.data_root.is_dir():
                raise ValueError("存储位置不可用，请连接磁盘或在设置中重新选择。")
            writable_location(self.data_root)
        folder = self.data_root / kind
        if folder.resolve() != folder:
            raise ValueError("存储位置发生重定向，请检查目录。")
        return folder

    def _name(self, name, except_key=None):
        name = _label(name)
        if any(p.key != except_key and p.name.casefold() == name.casefold()
               for p in self.profiles.values()):
            raise ValueError("名称已使用，请另取一个名称。")
        return name

    @property
    def sources(self):
        """One selectable source per home. Keep 'default' in the saved settings."""
        return tuple(p for p in self.profiles.values() if not self._default_alias or p != self.default)

    def resolve_profile(self, key):
        if key == self.default.key and self._default_alias:
            return self._default_alias
        return self.profiles.get(key)

    @property
    def current(self):
        return self.resolve_profile(self.active)

    def _save(self, profiles, active, links, *, notes=None, projects=None, prefs=None, data_root=None):
        if self.read_only:
            raise ValueError("登记文件无法读取，当前仅可浏览默认来源。")
        notes = self.notes if notes is None else notes
        projects = self.projects if projects is None else projects
        prefs = self.prefs if prefs is None else prefs
        data_root = data_root or self.data_root
        locations = dict(self._locations)
        rows = []
        for profile in profiles.values():
            if profile == self.default:
                continue
            row = dict(id=profile.key, kind=profile.kind, name=profile.name)
            if not profile.managed:
                row["path"] = str(profile.home)
            elif profile.home.parent.parent != self.root:
                locations[profile.key] = profile.home.parent.parent
            rows.append(row)
        rows.extend(self.unavailable)
        data = json.dumps(dict(version=1, profiles=rows, active=active, links=links,
                               data_root=str(data_root), locations={k: str(v) for k, v in locations.items()},
                               notes=notes, projects=projects, prefs=prefs),
                          ensure_ascii=False, indent=2).encode("utf8")
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"accounts-{uuid4().hex}.tmp"
        try:
            tmp.write_bytes(data)
            try:
                existing = self.file.read_bytes()
            except FileNotFoundError:
                existing = None
            if existing != self._saved:
                raise ValueError("另一窗口已修改账号列表，请重新打开软件后再操作。")
            stamp = self._signature(tmp.stat())
            tmp.replace(self.file)
            self._stamp = stamp
        finally:
            tmp.unlink(missing_ok=True)
        self._saved = data
        if profiles is not self.profiles:
            self._default_alias = managed_default(profiles.values())
        self.profiles, self.active, self.links = profiles, active, links
        self.data_root, self._locations = data_root, locations
        self.notes, self.projects, self.prefs = notes, projects, prefs

    def annotate(self, key, **fields):
        notes = clean_notes({key: {**self.notes.get(key, {}), **fields}})
        self._save(self.profiles, self.active, self.links, notes={**self.notes, **notes})

    def project(self, key, **fields):
        projects = clean_projects({key: {**self.projects.get(key, {}), **fields}})
        self._save(self.profiles, self.active, self.links, projects={**self.projects, **projects})

    def preferences(self, **values):
        self._save(self.profiles, self.active, self.links,
                   prefs={**self.prefs, **clean_prefs(values)})

    def discover(self, parent=None):
        """Offer only immediate children. A removed home is never silently signed in again."""
        if parent is None:
            paths = [self._managed_home(k) for k in self._locations if k not in self.profiles]
            directory = self.root / "profiles"
            if directory.is_dir():
                paths.extend(p for p in directory.iterdir() if re.fullmatch("[a-f0-9]{32}", p.name)
                             and p.name not in self.profiles and p.name not in self._locations)
        else:
            directory = Path(parent)
            if not directory.is_dir():
                return []
            paths = directory.iterdir()
        known = {p.home.absolute() for p in self.profiles.values()}
        found = []
        for path in paths:
            try:
                if path in known or not path.is_dir() or path.resolve() != path.parent.resolve() / path.name:
                    continue
                if parent is None:
                    found.append(path)
                elif (path / "sessions").is_dir() or any(path.glob("state_*.sqlite")):
                    found.append(path)
                elif (path / ".codex").is_dir() and path / ".codex" not in known:
                    found.append(path / ".codex")
            except (OSError, RuntimeError):
                continue
        return sorted(found)

    def restore_profile(self, key, name):
        if not re.fullmatch("[a-f0-9]{32}", key) or self._managed_home(key) not in self.discover():
            raise ValueError("只能恢复本软件独立账号目录中未登记的账号。")
        profile = Profile(key, self._name(name), self._managed_home(key), "managed")
        profile.check_home()
        profile = replace(profile, registry=self)
        self._save({**self.profiles, key: profile}, self.active, self.links)
        return profile

    def related(self, key):
        return [(dest, source) for dest, source in self.links.items()
                if key == source or key == dest]

    def create(self, name):
        if self.read_only:
            raise ValueError("登记文件只读，暂时无法添加账号。")
        name = self._name(name)
        key = uuid4().hex
        home = self.data_folder("profiles") / key
        home.mkdir(parents=True, mode=0o700 if self.data_root != self.root else 0o777)
        # All CLI entry points use this home, including the very first login.
        with (home / "config.toml").open("x", encoding="utf8") as config:
            config.write('cli_auth_credentials_store = "auto"\n\n')
            config.write(feature_table(self.prefs["proxy_new"]))
        profile = Profile(key, name, home, "managed", registry=self)
        self._save({**self.profiles, key: profile}, self.active, self.links)
        return profile

    def attach(self, name, folder):
        name = self._name(name)
        home = Path(folder).resolve(strict=True)
        if not home.is_dir() or any(home == p.home.resolve() for p in self.profiles.values()):
            raise ValueError("请选择尚未接入的 Codex 数据目录。")
        profile = Profile(uuid4().hex, name, home, "history")
        self._save({**self.profiles, profile.key: profile}, self.active, self.links)
        return profile

    def rename(self, key, name):
        p = self.profiles[key]
        if p == self.default:
            raise ValueError("默认 CLI 名称不可修改。")
        profile = replace(p, name=self._name(name, key))
        self._save({**self.profiles, key: profile}, self.active, self.links)

    def select(self, key):
        if not self.profiles[key].runnable:
            raise ValueError("仅供浏览的目录不能用于启动终端。")
        if key != self.active:
            self._save(self.profiles, key, self.links)

    def remove(self, key):
        if key == self.default.key:
            raise ValueError("不能移除默认 CLI。")
        profiles = {k: p for k, p in self.profiles.items() if k != key}
        active = self.active if self.active in profiles else self.default.key
        prefix = key + "/"
        links = {k: v for k, v in self.links.items()
                 if not k.startswith(prefix) and not v.startswith(prefix)}
        self._save(profiles, active, links)

    def link(self, dest, source):
        if not _row_key(dest) or not _row_key(source) or dest == source:
            raise ValueError("接手会话的编号无效。")
        self._save(self.profiles, self.active, {**self.links, dest: source})
