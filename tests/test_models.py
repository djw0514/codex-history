"""Model selection uses isolated CLI homes and no real credentials."""

import json
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from codex_history import accounts, config_edit, dialogs, ui
from codex_history.profiles import Registry
from test_history import settle


class ModelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reg = Registry(self.root / "app", self.root / "default")
        self.reg.default.home.mkdir()
        self.a, self.b = self.reg.create("甲"), self.reg.create("乙")
        self.path = self.a.home / "config.toml"
        self.backup = self.a.home / "config.toml.model.bak"

    def test_set_replace_and_reset_only_top_level(self):
        raw = (b'# model = "old"\r\nexample = """\r\nmodel = "old"\r\n"""\r\n'
               b'"model"  =  \'old\'  # keep me\r\n[profiles.work]\r\nmodel = "old"\r\n')
        self.path.write_bytes(raw)
        other = (self.b.home / "config.toml").read_bytes()
        self.assertTrue(config_edit.set_model(self.a, "org/mini:2", expected=raw))
        saved = raw.replace(b"'old'", b'"org/mini:2"')
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertFalse(config_edit.set_model(self.a, "org/mini:2", expected=saved))
        self.assertEqual(self.backup.read_bytes(), raw)
        self.assertTrue(config_edit.set_model(self.a, None, expected=saved))
        self.assertEqual(self.backup.read_bytes(), saved)
        self.assertEqual(self.path.read_bytes(), raw.replace(b'"model"  =  \'old\'  ', b""))
        self.assertEqual((self.b.home / "config.toml").read_bytes(), other)
        self.assertFalse((self.reg.default.home / "config.toml").exists())

    def test_default_and_managed_persist_independently(self):
        self.assertEqual(config_edit.model_setting(self.reg.default), (None, None))
        config_edit.set_model(self.reg.default, "first", expected=None)
        original = self.path.read_bytes()
        config_edit.set_model(self.a, "second", expected=original)
        reloaded = Registry(self.reg.root, self.reg.default.home)
        self.assertEqual([config_edit.model_setting(p)[1] for p in reloaded.sources],
                         ["first", "second", None])
        self.assertTrue(config_edit.read_config(self.a)[1]["features"]["respect_system_proxy"])
        config_edit.set_model(self.a, None, expected=self.path.read_bytes())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(reloaded.file.read_bytes(), self.reg.file.read_bytes())

    def test_model_edit_preserves_login_migration_header(self):
        raw = b'cli_auth_credentials_store = "auto"\nforced_login_method = "chatgpt"\n'
        self.path.write_bytes(raw)
        config_edit.set_model(self.a, "example", expected=raw)
        config_edit.allow_api_login(self.a)
        self.assertEqual(config_edit.read_config(self.a)[1],
                         {"cli_auth_credentials_store": "auto", "model": "example"})

    def test_refuse_untrusted_input_changed_config_and_read_only(self):
        original = self.path.read_bytes()
        for value in ("", "abc\nkey=1", "a b", "--option", '"model"'):
            with self.assertRaises(ValueError):
                config_edit.set_model(self.a, value, expected=original)
        self.path.write_bytes(original + b"# edited\n")
        with self.assertRaises(ValueError):
            config_edit.set_model(self.a, "new", expected=original)
        self.assertEqual(self.path.read_bytes(), original + b"# edited\n")
        for raw in (b'model = 123', b'not valid'):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                config_edit.set_model(self.a, "new", expected=raw)
            self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(self.backup.exists())
        history = self.reg.attach("历史", self.root)
        with self.assertRaises(ValueError):
            config_edit.set_model(history, "new", expected=None)
        with self.assertRaises(ValueError):
            accounts.model_choices(history)

    @patch("codex_history.accounts.Server")
    def test_picker_pages_filters_and_uses_only_selected_cache(self, factory):
        server = factory.return_value.__enter__.return_value
        server.call.side_effect = [
            {"data": [{"model": "visible"}, {"model": "hidden", "hidden": True}], "nextCursor": "p2"},
            {"data": [{"model": "visible"}, {"id": "second"}], "nextCursor": "p2"},
        ]
        self.assertEqual(accounts.model_choices(self.a), (("visible", "second"), "CLI"))
        factory.assert_called_once_with(self.a)
        self.assertEqual(server.call.call_args.args[1]["cursor"], "p2")
        self.assertTrue(all(c.args[0] == "model/list" for c in server.call.call_args_list))
        (self.a.home / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "cached", "visibility": "list"}, {"slug": "private", "visibility": "hide"},
            None, {"slug": "cached"}]}), encoding="utf8")
        factory.side_effect = OSError
        self.assertEqual(accounts.model_choices(self.a), (("cached",), "缓存"))
        self.assertEqual(accounts.model_choices(self.b), ((), "缓存"))

    @patch("codex_history.dialogs.model_choices", return_value=(("first", "second"), "CLI"))
    def test_manager_set_cancel_reset_and_readonly(self, choices):
        history = self.reg.attach("历史", self.root)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        errors = []
        root.report_callback_exception = lambda *args: errors.append(args)
        app = ui.Browser(root, self.reg)
        manager = dialogs.AccountManager(app)
        manager.refresh(self.a.key)
        self.assertEqual(manager.tree.set(self.a.key, "model"), dialogs.FOLLOW_CLI)

        def edit(value, confirm):
            def interact():
                win = manager.win.grab_current()
                try:
                    body, = win.winfo_children()
                    picker = next(w for w in body.winfo_children() if isinstance(w, ttk.Combobox))
                    if app._workers:
                        root.after(20, interact)
                        return
                    self.assertEqual(list(picker["values"]), [dialogs.FOLLOW_CLI, "first", "second"])
                    picker.set(value)
                    bar = next(w for w in body.winfo_children() if isinstance(w, tk.Frame))
                    next(b for b in bar.winfo_children() if b["text"] == confirm).invoke()
                except Exception:
                    win.destroy()
                    raise
            root.after(50, interact)
            manager.model_btn.invoke()
            settle(root, app)
            self.assertEqual(errors, [])
            choices.assert_called_with(self.a)

        edit("second", "保存")
        self.assertEqual(manager.tree.set(self.a.key, "model"), "second")
        self.assertEqual(self.reg.current, self.reg.default)
        edit("first", "取消")
        self.assertEqual(config_edit.model_setting(self.a)[1], "second")
        edit(dialogs.FOLLOW_CLI, "保存")
        self.assertIsNone(config_edit.model_setting(self.a)[1])
        manager.refresh(history.key)
        self.assertEqual(manager.model_btn["state"], "disabled")
        self.reg.read_only = True
        manager.refresh(self.reg.default.key)
        self.assertEqual(manager.model_btn["state"], "disabled")
        manager.close()
