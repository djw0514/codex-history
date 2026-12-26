"""All login input and directories in this suite are disposable fixtures."""

import json
import os
from pathlib import Path
import subprocess
import threading
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from codex_history import accounts, archives, dialogs, locations, panels, runtime, sandbox, storage
from codex_history.accounts import Identity, LoginMethod
from codex_history.profiles import Registry
from test_history import settle
from test_v21 import Isolated


def children(win):
    for widget in win.winfo_children():
        yield widget
        yield from children(widget)


class LoginTests(Isolated):
    @patch("codex_history.accounts.find_cli", return_value=["cli.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_stdin_only_and_device_console(self, spawn, _):
        process = spawn.return_value
        process.wait.return_value = 0
        for method in (LoginMethod.API_KEY, LoginMethod.TOKEN, LoginMethod.DEVICE):
            secret = "test-only-credential" if method.needs_secret else ""
            process.reset_mock()
            with patch.dict(os.environ, OPENAI_API_KEY="other-key", CODEX_ACCESS_TOKEN="other-token"):
                accounts.change_login(self.a, True, method=method, secret=secret)
            args, opts = spawn.call_args
            self.assertEqual(args[0], ["cli.exe", "login", method.value])
            self.assertNotIn("OPENAI_API_KEY", opts["env"])
            self.assertNotIn("CODEX_ACCESS_TOKEN", opts["env"])
            self.assertEqual(opts["env"]["CODEX_HOME"], str(self.a.home))
            if method.needs_secret:
                self.assertNotIn(secret, repr(spawn.call_args))
                self.assertEqual(opts["creationflags"], subprocess.CREATE_NO_WINDOW)
                self.assertEqual(opts["stdin"], subprocess.PIPE)
                self.assertEqual(opts["stdout"], subprocess.DEVNULL)
                self.assertEqual(opts["stderr"], subprocess.DEVNULL)
                process.stdin.write.assert_called_once_with((secret + "\n").encode())
                self.assertNotIn(secret, self.reg.file.read_text("utf8"))
                self.assertNotIn(secret, (self.a.home / "config.toml").read_text("utf8"))
            else:
                self.assertEqual(opts["creationflags"], subprocess.CREATE_NEW_CONSOLE)
                process.stdin.write.assert_not_called()

    @patch("codex_history.accounts.find_cli", return_value=["cli.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_reject_bad_input_and_cancel_before_sending(self, spawn, _):
        for bad in ("", " ", "two words", "bad\nkey", "bad\0key", "bad\r", "非密钥"):
            with self.assertRaises(ValueError):
                accounts.change_login(self.a, True, method=LoginMethod.API_KEY, secret=bad)
        for profile in (self.reg.default, self.reg.attach("历史", self.project)):
            with self.assertRaises(ValueError):
                accounts.change_login(profile, True, method=LoginMethod.TOKEN, secret="example")
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(ValueError, "已取消"):
            accounts.change_login(self.a, True, cancel=stop, method=LoginMethod.API_KEY, secret="example")
        spawn.assert_not_called()
        spawn.return_value.stdin.write.side_effect = BrokenPipeError("test-only-credential")
        with self.assertRaises(ValueError) as error:
            accounts.change_login(self.a, True, method=LoginMethod.API_KEY, secret="test-only-credential")
        self.assertNotIn("test-only-credential", str(error.exception))

    @patch("codex_history.accounts.find_cli", return_value=["cli.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_only_remove_old_generated_restriction_on_api_login(self, spawn, _):
        spawn.return_value.wait.return_value = 0
        config = self.a.home / "config.toml"
        head = b'cli_auth_credentials_store = "auto"\r\n'
        old = b'forced_login_method = "chatgpt"\r\n'
        tail = b'\r\n[features]\r\nrespect_system_proxy = false\r\n# ' + old
        original = head + old + tail
        config.write_bytes(original)
        accounts.change_login(self.a, True, method=LoginMethod.DEVICE)
        self.assertEqual(config.read_bytes(), original)
        accounts.change_login(self.a, True, method=LoginMethod.API_KEY, secret="example")
        self.assertEqual(config.read_bytes(), head + tail)
        self.assertEqual(config.with_name("config.toml.login.bak").read_bytes(), original)
        config.write_bytes(b"# custom\n" + original)
        with self.assertRaisesRegex(ValueError, "forced_login_method"):
            accounts.change_login(self.a, True, method=LoginMethod.API_KEY, secret="example")
        self.assertEqual(spawn.call_count, 2)

    def test_api_model_without_chatgpt_quota(self):
        server = accounts.Server(self.a)
        server.call = Mock(return_value={"account": {"type": "apiKey"}})
        server.optional = Mock(return_value={"config": {"model": "fixture", "model_context_window": 32000}})
        identity = server.identity()
        server.optional.assert_not_called()
        self.assertIsNone(identity.fingerprint)
        self.assertFalse(identity.check_owner({"owner": ("org", "A")}))
        identity = server.identity(self.project)
        server.optional.assert_called_once_with("config/read", {"includeLayers": False, "cwd": str(self.project)})
        self.assertEqual((identity.model, identity.capacity), ("fixture", 32000))
        identity.require_login(self.a)

    @patch("codex_history.dialogs.inspect_account", return_value=Identity("apiKey"))
    @patch("codex_history.dialogs.change_login")
    @patch("codex_history.sandbox.probe_mxc", return_value=sandbox.Check(False, "test"))
    @patch("tkinter.messagebox.showerror", side_effect=AssertionError)
    def test_add_with_masked_secret_and_reset_on_switch(self, _, probe, change, inspect):
        root, app = self.window()
        manager = dialogs.AccountManager(app)
        seen = []

        def fill():
            dlg = next(w for w in manager.win.winfo_children() if isinstance(w, tk.Toplevel))
            try:
                picker = next(w for w in children(dlg) if isinstance(w, ttk.Combobox))
                name, secret = [w for w in children(dlg) if type(w) is tk.Entry]
                name.insert(0, "API 测试")
                for method in (LoginMethod.TOKEN, LoginMethod.API_KEY):
                    picker.current(list(dialogs.LOGIN_OPTIONS).index(method))
                    picker.event_generate("<<ComboboxSelected>>")
                    seen.append((secret.get(), bool(secret["show"]), secret.winfo_manager()))
                    secret.insert(0, "test-only-credential")
                next(w for w in children(dlg) if isinstance(w, tk.Button) and w["text"] == "添加并登录").invoke()
            finally:
                if dlg.winfo_exists():
                    dlg.destroy()

        root.after(10, fill)
        manager.add()
        settle(root, app)
        self.assertEqual(seen, [("", True, "pack"), ("", True, "pack")])
        current = self.reg.current
        self.assertEqual(current.name, "API 测试")
        self.assertIn("API Key", app.status_for(current))
        self.assertNotIn("test-only-credential", self.reg.file.read_text("utf8"))
        self.assertNotIn("工作区余额", manager.usage.get("1.0", "end"))
        change.assert_called_once_with(current, True, method=LoginMethod.API_KEY, secret="test-only-credential")
        with patch.object(dialogs, "login_dialog", return_value=None):
            manager.login()
            manager.add()
        self.assertEqual(change.call_count, 1)
        manager.close()


class LocationTests(Isolated):
    def test_location_changes_only_new_profiles_and_restored_archives(self):
        rows = self.fixtures()
        path = self.temp / "新 位置"
        self.reg.set_data_root(path)
        new = self.reg.create("丙")
        self.assertEqual(new.home, path / "profiles" / new.key)
        reg = Registry(self.reg.root, self.home)
        self.assertEqual(reg.file, self.reg.file)
        self.assertEqual(reg.data_root, path)
        self.assertEqual(reg.profiles[self.a.key], self.a)
        self.assertEqual(reg.profiles[new.key], new)
        backup = self.temp / "history.zip"
        archives.backup(reg, rows, backup)
        with ZipFile(backup) as archive:
            manifest = json.loads(archive.read("index.json"))
            self.assertNotIn("data_root", manifest["prefs"])
        archives.restore(reg, backup)
        for p in reg.sources:
            if p.kind == "archive":
                self.assertEqual(p.home.parent, path / "archives")
        reg.set_data_root(reg.root)
        reg.remove(new.key)
        reg = Registry(reg.root, self.home)
        self.assertEqual(reg.discover(), [new.home])
        self.assertEqual(reg.restore_profile(new.key, new.name), new)
        self.assertEqual(reg.create("丁").home.parent, reg.root / "profiles")

    def test_unsafe_or_missing_location_never_falls_back(self):
        for path in (Path("relative"), self.a.home / "nested", self.temp.anchor):
            with self.assertRaises(ValueError):
                self.reg.set_data_root(path)
        path = self.temp / "unavailable"
        self.reg.set_data_root(path)
        path.rmdir()
        with self.assertRaisesRegex(ValueError, "存储位置不可用"):
            self.reg.create("丙")
        self.assertFalse(path.exists())

    def folder(self, profile):
        root = profile.home / "sessions"
        (root / "2026").mkdir(parents=True)
        file = root / "2026" / f"rollout-test-{self.ident}.jsonl"
        events = [dict(type="session_meta", payload=dict(id=self.ident, cwd=str(self.project))),
                  dict(type="event_msg", payload=dict(type="agent_message", message="test reply"))]
        file.write_text("\n".join(json.dumps(row) for row in events), encoding="utf8")
        return root, file

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    def test_round_trip_existing_sessions_and_read_legacy(self):
        for p in (self.reg.default, self.a):
            folder, file = self.folder(p)
            auth = p.home / "auth.json"
            auth.write_bytes(b"synthetic fixture")
            data = file.read_bytes()
            moved = locations.relocate(p, "sessions", self.temp / "目标")
            self.assertEqual(folder.resolve(), moved.active)
            self.assertEqual(locations.measure(p, "sessions"), (moved.active, len(data)))
            self.assertEqual(file.read_bytes(), data)
            self.assertEqual(auth.read_bytes(), b"synthetic fixture")
            self.assertFalse((moved.active / auth.name).exists())
            self.assertTrue(any(str(moved.active) in row[1] for row in runtime.scan([p])[0]))
            moved.remove_previous()
            self.assertFalse(moved.previous.exists())
            rows, errors = storage.catalog([p])
            self.assertFalse(errors)
            self.assertIn(("Codex", "test reply"), list(storage.preview(rows[p.row_key(self.ident)])))
            restored = locations.relocate(p, "sessions", None)
            self.assertEqual(folder.resolve(), folder)
            restored.remove_previous()
            self.assertEqual(moved.active.resolve(), folder)
            self.assertFalse(restored.previous.exists())
            self.assertEqual(file.read_bytes(), data)

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    def test_refuse_unsafe_targets_busy_sessions_and_changed_copies(self):
        folder, file = self.folder(self.a)
        dest = self.temp / "target"
        for p, name, target in ((self.a, "secrets", dest), (self.a, "sessions", folder / "target"),
                                (self.reg.attach("历史", self.project), "sessions", dest)):
            with self.assertRaises(ValueError):
                locations.relocate(p, name, target)
        lock = runtime.lock_path(self.a, self.ident)
        lock.parent.mkdir()
        lock.touch()
        with patch.object(runtime, "is_locked", return_value=True), self.assertRaisesRegex(ValueError, "使用"):
            locations.relocate(self.a, "sessions", dest)
        with patch.object(locations.shutil, "copy2", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(ValueError, "原目录已保留"):
                locations.relocate(self.a, "sessions", dest)
        self.assertTrue(file.is_file())
        self.assertEqual(folder.resolve(), folder)
        moved = locations.relocate(self.a, "sessions", dest)
        file.write_bytes(b"changed after transfer")
        with self.assertRaisesRegex(ValueError, "不一致"):
            moved.remove_previous()
        self.assertTrue(moved.previous.is_dir())

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    def test_failure_during_swap_rolls_back(self):
        folder, file = self.folder(self.a)
        before = file.read_bytes()
        rename = Path.rename
        def fail_swap(src, dst):
            if src.name.startswith(".sessions-new-"):
                raise PermissionError("occupied")
            return rename(src, dst)
        with patch.object(Path, "rename", fail_swap), self.assertRaisesRegex(ValueError, "原目录已保留"):
            locations.relocate(self.a, "sessions", self.temp / "dest")
        self.assertEqual(folder.resolve(), folder)
        self.assertEqual(file.read_bytes(), before)
        self.assertFalse(locations._marker(folder).exists())

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    def test_offline_drive_keeps_sqlite_visible_and_blocks_new_history(self):
        self.fixtures()
        folder, file = self.folder(self.a)
        moved = locations.relocate(self.a, "sessions", self.temp / "dest")
        away = moved.active.with_name("disconnected")
        moved.active.rename(away)
        with self.assertRaisesRegex(ValueError, "迁移位置不可用"):
            locations.check_transfers(self.a.home)
        rows, warnings = storage.catalog([self.a])
        self.assertIn(self.key, rows)
        self.assertIn("连接原磁盘", warnings[0])
        away.rename(moved.active)
        locations.check_transfers(self.a.home)
        with patch.object(locations, "_junction", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "原目录已保留"):
                locations.relocate(self.a, "sessions", None)
        self.assertEqual(folder.resolve(), moved.active)
        self.assertTrue(file.exists())

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    def test_ignore_foreign_junctions_and_reject_nested_redirects(self):
        import _winapi
        self.folder(self.b)
        link = self.a.home / "sessions"
        _winapi.CreateJunction(str(self.b.home / "sessions"), str(link))
        self.assertEqual(storage.catalog([self.a])[0], {})
        with self.assertRaisesRegex(ValueError, "联接"):
            locations.relocate(self.a, "sessions", self.temp / "dest")
        _winapi.CreateJunction(str(self.project), str(self.b.home / "sessions" / "foreign"))
        with self.assertRaisesRegex(ValueError, "重定向"):
            locations.relocate(self.b, "sessions", self.temp / "dest")

    @unittest.skipUnless(os.name == "nt", "Requires Windows directory junctions")
    @patch("tkinter.messagebox.askokcancel", return_value=True)
    @patch("tkinter.messagebox.askyesno", return_value=False)
    @patch("tkinter.messagebox.showerror", side_effect=AssertionError)
    def test_storage_move_ui_keeps_old_copy_by_default(self, _, remove, confirm):
        folder, file = self.folder(self.reg.default)
        root, app = self.window()
        selected = self.temp / "storage"
        selected.mkdir()
        def edit():
            dlg = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            try:
                settle(root, app)
                buttons = {w["text"]: w for w in children(dlg) if isinstance(w, tk.Button)}
                buttons["迁移到…"].invoke()
                settle(root, app)
                self.assertEqual(buttons["移回原处"]["state"], "normal")
            finally:
                dlg.destroy()
        root.after(10, edit)
        with patch("tkinter.filedialog.askdirectory", return_value=str(selected)):
            panels.storage_settings(app, root)
        self.assertEqual(remove.call_args.kwargs["default"], "no")
        self.assertEqual(confirm.call_args.kwargs["default"], "cancel")
        self.assertTrue(folder.resolve().is_relative_to(selected))
        self.assertEqual(len(list(self.home.glob("sessions-old-*"))), 1)
        self.assertTrue(file.exists())

    @patch("tkinter.messagebox.showinfo")
    @patch("tkinter.messagebox.showerror", side_effect=AssertionError)
    def test_storage_settings_chooses_folder(self, _, info):
        root, app = self.window()
        selected = self.temp / "storage"
        selected.mkdir()
        def edit():
            dlg = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            try:
                buttons = {w["text"]: w for w in children(dlg) if isinstance(w, tk.Button)}
                buttons["选择文件夹"].invoke()
                buttons["保存位置"].invoke()
            finally:
                dlg.destroy()
        root.after(10, edit)
        with patch("tkinter.filedialog.askdirectory", return_value=str(selected)):
            panels.storage_settings(app, root)
        settle(root, app)
        self.assertEqual(self.reg.data_root, selected)
