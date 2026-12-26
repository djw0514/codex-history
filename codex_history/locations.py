"""Relocate selected bulky folders without moving a CLI home, credentials or SQLite files."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4


FOLDERS = {"sessions": "会话文件", "archived_sessions": "已归档会话", "generated_images": "生成的图片"}


def local_folder(value):
    path = Path(value)
    if (not path.is_absolute() or path == path.parent or ".." in path.parts
            or str(path).startswith("\\\\") or "\0" in str(path)):
        raise ValueError("请选择本地磁盘上的专用文件夹，不能直接使用盘符根目录。")
    return path


def writable_location(value):
    path = local_folder(value)
    if os.name == "nt":
        from ctypes import windll
        if windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3):
            raise ValueError("请选择可用的本地磁盘，不能使用网络映射盘。")
    if path.resolve() != path:
        raise ValueError("请选择实际目录，不能使用重定向路径。")
    return path


def _redirected(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _marker(folder):
    return folder.with_name(f".codex-history-{folder.name}.path")


def check_transfers(home):
    """A missing destination must not silently start a second history at the old path."""
    for name in FOLDERS:
        folder = home / name
        if os.path.lexists(_marker(folder)):
            try:
                if folder_location(home, name) != folder:
                    continue
            except (OSError, ValueError, RuntimeError):
                pass
            raise ValueError(f"{FOLDERS[name]}的迁移位置不可用，请连接原磁盘并检查目录联接。")


def folder_location(home, name):
    """Only follow a junction if the exact destination was registered in this home."""
    if name not in FOLDERS:
        raise ValueError("不支持迁移此目录。")
    folder = home / name
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return folder
    if not _redirected(info):
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("数据路径不是目录。")
        return folder
    marker = _marker(folder)
    if (getattr(info, "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT
            and marker.is_file() and not _redirected(marker.lstat()) and marker.stat().st_size < 32768):
        target = local_folder(marker.read_text("utf8"))
        if (target.name == name and target.parent.parent.name == "history"
                and re.fullmatch("[a-f0-9]{32}", target.parent.name)
                and target.is_dir() and target.resolve(strict=True) == target
                and folder.resolve(strict=True) == target):
            return target
    raise ValueError("无法核对目录联接，请检查目标磁盘与原目录。")


def _snapshot(root):
    """Capture each directory and regular file. Never recurse through a reparse point."""
    entries = {}

    def visit(path):
        info = path.lstat()
        if _redirected(info):
            raise ValueError("发现链接或重定向文件，已停止迁移。")
        rel = path.relative_to(root)
        if stat.S_ISDIR(info.st_mode):
            entries[rel] = None
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            entries[rel] = (info.st_size, info.st_mtime_ns, info.st_ino)
        else:
            raise ValueError("发现硬链接或特殊文件，已停止迁移。")

    visit(root)
    return entries


def _size(entries):
    return sum(info[0] for info in entries.values() if info)


def measure(profile, name):
    profile.check_home()
    folder = folder_location(profile.home, name)
    return folder, _size(_snapshot(folder)) if folder.exists() else 0


def _check_idle(profile):
    from .runtime import is_locked
    profile.check_home()
    locks = profile.home / "thread-writer-locks"
    if locks.is_dir() and any(is_locked(p) is not False for p in locks.iterdir() if p.suffix == ".lock"):
        raise ValueError("检测到正在使用的会话，请结束此账号的任务并关闭相关终端后重试。")


def _digest(file):
    result = hashlib.sha256()
    with file.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.digest()


def _copy(source, target, entries):
    if shutil.disk_usage(target.parent).free < _size(entries):
        raise ValueError("目标磁盘剩余空间不足。")
    target.mkdir(mode=0o700)
    for rel, info in entries.items():
        if rel == Path("."):
            continue
        src, dst = source / rel, target / rel
        if _redirected(src.lstat()):
            raise ValueError("复制期间源目录发生重定向。")
        if info is None:
            dst.mkdir()
        else:
            shutil.copy2(src, dst, follow_symlinks=False)
            if _redirected(dst.lstat()) or _digest(src) != _digest(dst):
                raise ValueError("文件校验失败，未替换原目录。")


@dataclass
class Transfer:
    active: Path
    previous: Path
    entries: dict

    def remove_previous(self):
        """Called only after a separate confirmation. Never recursively delete a directory."""
        if (self.previous.resolve(strict=True) != self.previous or self.active.resolve(strict=True) != self.active
                or _snapshot(self.previous) != self.entries):
            raise ValueError("旧副本已变化，已保留。")
        current = _snapshot(self.active)
        for rel, info in self.entries.items():
            if info and (not current.get(rel) or _digest(self.previous / rel) != _digest(self.active / rel)):
                raise ValueError("新旧内容已不一致，已保留旧副本。")
        if _snapshot(self.previous) != self.entries or _snapshot(self.active) != current:
            raise ValueError("校验期间数据已变化，已保留旧副本。")
        for rel, info in reversed(self.entries.items()):
            path = self.previous / rel
            if info:
                path.unlink()
            else:
                path.rmdir()


def _junction(target, temporary):
    import _winapi
    _winapi.CreateJunction(str(target), str(temporary))
    if temporary.resolve(strict=True) != target:
        raise ValueError("未能建立指向目标的目录联接。")


def _swap(path, staging, previous):
    path.rename(previous)
    try:
        staging.rename(path)
    except OSError:
        previous.rename(path)
        raise


def relocate(profile, name, destination):
    """None restores the original layout. Prepare and verify the copy before a short rename swap."""
    if os.name != "nt" or not profile.runnable or name not in FOLDERS:
        raise ValueError("仅能迁移 Windows 上默认 CLI 或独立账号的会话和图片。")
    _check_idle(profile)
    home = local_folder(profile.home.resolve(strict=True))
    folder = home / name
    source = folder_location(home, name)
    restore = destination is None
    if restore != (source != folder):
        raise ValueError("目录位置已变化，请重新检查。更换磁盘前请先移回原处。")
    if not source.is_dir():
        raise ValueError("此目录还没有数据。")
    entries = _snapshot(source)
    nonce = uuid4().hex
    staging = home / f".{name}-new-{nonce}"
    retired = home / f"{name}-old-{nonce}"
    marker = _marker(folder)
    if restore:
        target = staging
        # Codex can store the canonical path in state.sqlite after a resume.
        # Keep that path working too, without editing any CLI database.
        alias = source.with_name(staging.name)
        old_data = source.with_name(retired.name)
    else:
        base = writable_location(destination)
        if base.is_relative_to(home):
            raise ValueError("请选择账号以外的本地实际目录。")
        parent = base / "history" / nonce
        if parent.resolve() != parent:
            raise ValueError("目标目录发生重定向。")
        parent.mkdir(parents=True, mode=0o700)
        target = parent / name

    created_marker = False
    try:
        _copy(source, target, entries)
        if not restore:
            _junction(target, staging)
            with marker.open("x", encoding="utf8") as stream:
                created_marker = True
                stream.write(str(target))
        _check_idle(profile)
        if folder_location(home, name) != source or _snapshot(source) != entries:
            raise ValueError("复制期间数据发生变化，请关闭相关程序后重试。")
        _swap(folder, staging, retired)
        if restore:
            try:
                _junction(folder, alias)
                _swap(source, alias, old_data)
            except (OSError, ValueError, RuntimeError):
                if os.path.lexists(alias):
                    alias.rmdir()
                _swap(folder, retired, staging)
                raise
    except (OSError, ValueError, RuntimeError) as exc:
        if created_marker:
            marker.unlink(missing_ok=True)
        if not restore and os.path.lexists(staging):
            staging.rmdir()  # Remove only the temporary junction.
        if restore and os.path.lexists(old_data):
            raise ValueError(f"原路径被占用，请检查原数据 {old_data} 和副本 {target}。") from exc
        if os.path.lexists(retired):
            raise ValueError(f"原路径被占用，请检查原数据 {retired} 和副本 {target}。") from exc
        note = f"\n未启用的副本位于 {target}" if target.exists() else ""
        raise ValueError(f"迁移未完成，原目录已保留。{exc}{note}") from exc
    if restore:
        retired.rmdir()  # The previous junction, never its contents.
        marker.unlink()
        return Transfer(folder, old_data, entries)
    return Transfer(target, retired, entries)
