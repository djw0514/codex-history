"""Portable visible history, isolated from all live CLI state and authentication."""

from datetime import datetime
from html import escape
import json
import shutil
import sqlite3
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from .details import inspect_items
from .privacy import redact
from .profiles import Profile, clean_notes, clean_prefs, clean_projects, _row_key
from .storage import KINDS, UID, preview, project_key

FORMAT = "codex-history-visible-v1"
MAX_ENTRY = 64 * 1024 * 1024
MAX_SESSIONS = 100_000
MAX_TOTAL = 4 * 1024**3


def _check_limits(count, size):
    if count > MAX_SESSIONS or size > MAX_TOTAL:
        raise ValueError("备份超过恢复限制（10 万条会话，解压后共 4 GiB）。")


def _safe(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return value


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf8")


def _payload(record):
    messages = list(preview(record, require_complete=True))
    _, tools, _ = inspect_items(record)
    return _safe({"messages": messages, "tools": tools})


def export_session(record, path):
    target = Path(path)
    data = _payload(record)
    title = redact(record["title"])
    if target.suffix.lower() == ".json":
        output = json.dumps(dict(title=title, id=record["id"], **data), ensure_ascii=False, indent=2)
    elif target.suffix.lower() == ".html":
        output = ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                  'content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;">'
                  '<style>body{max-width:860px;margin:4rem auto;color:#173441;font:16px system-ui}'
                  'pre{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.65}h3{color:#086854}</style>'
                  f'<h1>{escape(title)}</h1>')
        for who, msg in data["messages"]:
            output += f"<h3>{escape(who)}</h3><pre>{escape(msg)}</pre>"
        if data["tools"]:
            output += "<h3>工具记录</h3><pre>" + escape("\n\n".join(data["tools"])) + "</pre>"
    elif target.suffix.lower() == ".md":
        output = f"# {title}\n\n" + "\n\n".join(f"## {w}\n\n{m}" for w, m in data["messages"])
        if data["tools"]:
            output += "\n\n## 工具记录\n\n" + "\n\n".join(data["tools"])
    else:
        raise ValueError("请选择 Markdown、JSON 或 HTML 文件。")
    target.write_text(output, encoding="utf8")


def _keep_previous(target):
    previous = target.with_name(f"{target.stem}.previous-{uuid4().hex[:12]}.zip")
    pending = previous.with_suffix(".tmp")
    with target.open("rb") as src:
        dst = pending.open("xb")
        try:
            with dst:
                shutil.copyfileobj(src, dst)
            pending.rename(previous)
        finally:
            pending.unlink(missing_ok=True)


def backup(registry, rows, target):
    """Serialize allowlisted fields only. Never recursively copy a CLI home."""
    target = Path(target)
    if target.suffix.lower() != ".zip":
        raise ValueError("备份文件扩展名应为 .zip。")
    _check_limits(len(rows), 0)
    if not rows and target.exists():
        raise ValueError("当前没有可备份的会话，未覆盖已有文件。")
    tmp = target.with_name(f"backup-{uuid4().hex}.tmp")
    manifest = dict(format=FORMAT, prefs=registry.prefs, projects=registry.projects,
                    links=registry.links, notes=registry.notes, rows={},
                    sources={key: p.name for key, p in registry.profiles.items()})
    skipped = []
    total = 0
    try:
        with ZipFile(tmp, "x", compression=ZIP_DEFLATED) as archive:
            for key, record in rows.items():
                try:
                    raw = _json(_payload(record))
                except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error):
                    skipped.append(key)
                    continue
                if len(raw) > MAX_ENTRY:
                    skipped.append(key)
                    continue
                total += len(raw)
                _check_limits(len(rows), total)
                item = {k: record[k] for k in ("title", "created", "updated", "kind", "owner", "archived")}
                item["cwd"] = record.get("original", record["cwd"])
                manifest["rows"][key] = item
                archive.writestr(f"history/{key}.json", raw)
            data = _json(_safe(manifest))
            if len(data) > MAX_ENTRY:
                raise ValueError("备份目录超出大小限制。")
            _check_limits(len(rows), total + len(data))
            archive.writestr("index.json", data)
        if skipped:
            examples = "、".join(key.rsplit("/", 1)[-1] for key in skipped[:3])
            raise ValueError(f"{len(skipped)} 条会话无法完整备份，未覆盖已有文件。"
                             f"请检查损坏或过大的记录。\n会话 ID（最多显示 3 条）　{examples}")
        # Re-open the finished ZIP through exactly the same validator as restore.
        with ZipFile(tmp) as archive:
            _validate_archive(archive)
        if not registry.read_only and registry.newer() is not None:
            raise ValueError("备份期间账号登记已改变，请刷新后重试，未覆盖已有文件。")
        if target.exists():
            if not rows:
                raise ValueError("空备份不能覆盖已有文件。")
            _keep_previous(target)
        tmp.replace(target)
        return len(manifest["rows"])
    finally:
        tmp.unlink(missing_ok=True)


def _validated_entry(entry):
    if not isinstance(entry, dict):
        raise ValueError("记录格式无效。")
    msgs, tools = entry.get("messages"), entry.get("tools", [])
    if not isinstance(msgs, list) or not all(
        isinstance(m, list) and len(m) == 2 and m[0] in ("你", "Codex") and isinstance(m[1], str)
        for m in msgs
    ) or not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        raise ValueError("备份消息格式无效。")
    return {"messages": msgs, "tools": tools}


def read_entry(record):
    return _safe(_validated_entry(json.loads(record["snapshot"].read_bytes())))


def _check_meta(meta):
    if not isinstance(meta, dict) or not isinstance(meta.get("title"), str) or not isinstance(
        meta.get("cwd"), str) or meta.get("kind") not in KINDS[:-1]:
        raise ValueError("备份元数据无效。")
    owner = meta.get("owner")
    if not isinstance(owner, list) or len(owner) != 2 or not all(
        v is None or type(v) in (str, int) for v in owner
    ):
        raise ValueError("备份创建者格式无效。")
    for field in ("updated", "created"):
        if not isinstance(meta.get(field), int) or not -1 <= meta[field] <= 32503680000:
            raise ValueError("备份日期无效。")
    return {k: meta[k] for k in ("title", "cwd", "kind", "owner", "archived", "updated", "created")}


def archived_rows(profile):
    index = json.loads((profile.home / "index.json").read_bytes())
    records = {}
    for ident, meta in index.items():
        if not UID.fullmatch(ident):
            raise ValueError("备份索引无效。")
        r = _check_meta(meta)
        r["owner"] = tuple(r["owner"])
        r["title"] = redact(r["title"])
        when = datetime.fromtimestamp(max(0, r["updated"])).strftime("%Y-%m-%d %H:%M")
        r.update(profile=profile, id=ident, dbdir=profile.home, project=project_key(r["cwd"]),
                 snapshot=profile.home / f"{ident}.json", when=when,
                 search=" ".join([ident, when, r["title"], r["cwd"], r["kind"]]).casefold())
        records[profile.row_key(ident)] = r
    return records


def _validate_archive(archive):
    entries = archive.infolist()
    _check_limits(len(entries) - 1, sum(x.file_size for x in entries))
    if any(x.file_size > MAX_ENTRY for x in entries):
        raise ValueError("备份超过安全读取限制。")
    manifest = json.loads(archive.read("index.json"))
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ValueError("不是支持的 Codex History 备份。")
    rows = manifest.get("rows")
    if not isinstance(rows, dict):
        raise ValueError("备份目录无效。")
    expected = {"index.json"} | {f"history/{key}.json" for key in rows}
    if (len(entries) != len(expected) or set(archive.namelist()) != expected
            or not all(_row_key(k) and not k.startswith("/") for k in rows)):
        raise ValueError("备份包含重复、缺失或意外的条目。")
    for key, item in rows.items():
        _check_meta(item)
        _validated_entry(json.loads(archive.read(f"history/{key}.json")))
    return manifest


def restore(registry, file, settings=True):
    """Validate the complete archive before importing into fresh, non-executable directories."""
    profiles, notes = dict(registry.profiles), dict(registry.notes)
    projects, prefs, links = dict(registry.projects), dict(registry.prefs), dict(registry.links)
    mapped, groups = {}, {}
    with ZipFile(file, "r") as archive:
        manifest = _validate_archive(archive)
        rows = manifest["rows"]
        for key, item in rows.items():
            old, _, ident = key.rpartition("/")
            source = old or "default"
            if source not in groups:
                new = uuid4().hex
                home = registry.data_folder("archives") / new
                home.mkdir(parents=True, mode=0o700 if registry.data_root != registry.root else 0o777)
                name = str(manifest.get("sources", {}).get(source, "历史"))
                label = "备份 " + "".join(c for c in name if c.isprintable())[:17] + " · " + new[:6]
                profile = Profile(new, label, home, "archive")
                profiles[new] = profile
                groups[source] = profile, {}
            profile, index = groups[source]
            entry = _validated_entry(json.loads(archive.read(f"history/{key}.json")))
            (profile.home / f"{ident}.json").write_bytes(_json(entry))
            index[ident] = _check_meta(item)
            mapped[key] = profile.row_key(ident)
        for profile, index in groups.values():
            (profile.home / "index.json").write_bytes(_json(index))
    for key, value in clean_notes(manifest.get("notes", {})).items():
        if key in mapped:
            notes[mapped[key]] = value
    for dest, source in manifest.get("links", {}).items():
        if dest in mapped and source in mapped and dest != source:
            links[mapped[dest]] = mapped[source]
    if settings:
        prefs.update(clean_prefs(manifest.get("prefs", {})))
        for key, info in clean_projects(manifest.get("projects", {})).items():
            if info.get("default") not in registry.profiles:
                info.pop("default", None)
            # Paths from a backup must never force an automatic launch at an outside location.
            path = info.get("folder")
            if path and (not Path(path).is_absolute() or path.startswith(("\\\\", "//"))):
                info.pop("folder", None)
            projects.setdefault(key, info)
    registry._save(profiles, registry.active, links, notes=notes, projects=projects, prefs=prefs)
    return len(mapped)
