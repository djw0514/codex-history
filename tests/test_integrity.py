"""Regression tests for backup, identity and sampling. Temporary homes only."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tkinter as tk
from unittest.mock import Mock, patch
from zipfile import ZipFile

from codex_history import accounts, archives, config_edit, dialogs, fingerprints, panels, storage
from codex_history.profiles import Registry
from test_history import settle
from test_multi_account import create_session
from test_v21 import Isolated


class BackupTests(Isolated):
    def setUp(self):
        super().setUp()
        self.target = self.temp / "history.zip"
        self.path = self.a.home / "sessions" / f"rollout-test-{self.ident}.jsonl"
        self.path.parent.mkdir()
        self.meta = json.dumps(dict(type="session_meta", payload=dict(id=self.ident)))
        self.first = json.dumps(dict(type="event_msg", payload=dict(type="agent_message", message="answer A")))
        self.extra = json.dumps(dict(type="event_msg", payload=dict(type="user_message", message="later")))

    def test_settings_waits_for_first_load_then_rescans(self):
        def backup_button(win):
            for parent in win.winfo_children():
                for widget in parent.winfo_children():
                    if isinstance(widget, tk.Button) and widget["text"] == "备份到 ZIP":
                        return widget
            self.fail("Missing backup button")

        self.fixtures()
        root, app = self.window(live=True)
        self.target.write_bytes(b"old")
        app.settings()
        win = root.grab_current()
        self.assertEqual(backup_button(win)["state"], "disabled")
        win.destroy()
        app.apply_catalog(storage.catalog([self.a]))
        self.assertEqual(len(app.data), 1)
        create_session(self.home, self.project, self.ident, "C", "new")
        with patch.object(panels.filedialog, "asksaveasfilename", return_value=str(self.target)), \
                patch.object(panels.messagebox, "showinfo") as success, \
                patch.object(panels.messagebox, "showerror", side_effect=AssertionError):
            app.settings()
            backup_button(root.grab_current()).invoke()
            settle(root, app)
            success.assert_called_once()
        with ZipFile(self.target) as z:
            self.assertEqual(len(json.loads(z.read("index.json"))["rows"]), 3)

    def test_overwrite_retains_last_zip_and_rejects_empty(self):
        rows = self.fixtures()
        archives.backup(self.reg, rows, self.target)
        original = self.target.read_bytes()
        with self.assertRaises(ValueError):
            archives.backup(self.reg, {}, self.target)
        self.assertEqual(self.target.read_bytes(), original)
        archives.backup(self.reg, {self.key: rows[self.key]}, self.target)
        previous, = self.temp.glob("history.previous-*.zip")
        self.assertEqual(previous.read_bytes(), original)
        other = Registry(self.temp / "restored", self.home)
        self.assertEqual(archives.restore(other, previous), 2)

    def test_same_restore_limits_and_validation_before_replace(self):
        rows = self.fixtures()
        archives.backup(self.reg, rows, self.target)
        original = self.target.read_bytes()
        with ZipFile(self.target) as z:
            total = sum(i.file_size for i in z.infolist())
        for name, amount in (("MAX_SESSIONS", 1), ("MAX_TOTAL", total - 1), ("MAX_ENTRY", 4)):
            with self.subTest(name=name), patch.object(archives, name, amount):
                with self.assertRaises(ValueError):
                    archives.backup(self.reg, rows, self.target)
                with self.assertRaises(ValueError):
                    archives.restore(self.reg, self.target)
        with self.assertRaises(ValueError):
            archives.backup(self.reg, {"bad-id": rows[self.key]}, self.target)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertFalse(list(self.temp.glob("backup-*.tmp")))

    def test_failed_preservation_leaves_no_partial_zip(self):
        rows = self.fixtures()
        self.target.write_bytes(b"prior")
        with patch.object(archives.shutil, "copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                archives.backup(self.reg, rows, self.target)
        self.assertEqual(self.target.read_bytes(), b"prior")
        self.assertFalse(list(self.temp.glob("history.previous-*")))
        self.assertFalse(list(self.temp.glob("backup-*.tmp")))

    def test_image_events_match_index_without_exporting_images(self):
        self.fixtures()
        self.insert([{"type": "userMessage", "content": [
            {"type": "localImage", "path": "private.png"}, {"type": "text", "text": "question"}]}])
        question = dict(type="user_message", message="question", local_images=["private.png"])
        self.path.write_text("\n".join([self.meta, self.first,
                                       json.dumps(dict(type="event_msg", payload=question)), self.extra]),
                             encoding="utf8")
        rows, _ = storage.catalog([self.a])
        archives.backup(self.reg, rows, self.target)
        with ZipFile(self.target) as z:
            messages = json.loads(z.read(f"history/{self.key}.json"))["messages"]
        self.assertEqual(messages[1:], [["你", "［图片附件］question"], ["你", "later"]])

    def test_valid_but_short_index_recovers_complete_rollout(self):
        self.fixtures()
        self.path.write_text("\n".join([self.meta, self.first, self.extra]), encoding="utf8")
        rows, _ = storage.catalog([self.a])
        archives.backup(self.reg, rows, self.target)
        with ZipFile(self.target) as z:
            messages = json.loads(z.read(f"history/{self.key}.json"))["messages"]
            self.assertEqual(messages, [["Codex", "answer A"], ["你", "later"]])
        self.path.write_text("\n".join([self.meta, self.extra]), encoding="utf8")
        with self.assertRaises(ValueError):
            archives.backup(self.reg, rows, self.target)

    def test_damaged_or_unverified_rollout_does_not_replace_zip(self):
        self.fixtures()
        with closing(sqlite3.connect(self.a.home / "thread_history_1.sqlite")) as db:
            db.execute("DELETE FROM thread_items")
            db.commit()
        self.target.write_bytes(b"prior")
        for data in ["", self.meta + "\n{", self.extra, "{\n" + self.first, self.meta + "\n" + self.first + "\n{"]:
            self.path.write_text(data, encoding="utf8")
            rows, _ = storage.catalog([self.a])
            with self.assertRaisesRegex(ValueError, self.ident):
                archives.backup(self.reg, rows, self.target)
            self.assertEqual(self.target.read_bytes(), b"prior")

    def test_chinese_and_basic_are_redacted_in_zip_and_export(self):
        rows = self.fixtures()
        secret = "sk-proj-" + "X" * 25
        basic = "U2FtcGxlOmZha2U="
        self.insert([{"type": "agentMessage", "text": f"密钥是{secret}请检查\nAuthorization: Basic {basic}"}])
        archives.backup(self.reg, rows, self.target)
        out = self.temp / "export.json"
        archives.export_session(rows[self.key], out)
        with ZipFile(self.target) as z:
            for content in (z.read(f"history/{self.key}.json").decode(), out.read_text("utf8")):
                self.assertNotIn(secret, content)
                self.assertNotIn(basic, content)
                self.assertIn("请检查", content)


class RegistrationTests(Isolated):
    def test_unchanged_registry_is_not_reloaded(self):
        self.assertIsNone(self.reg.newer())
        fresh = Registry(self.reg.root, self.home)
        self.assertIsNone(fresh.newer())
        self.reg.select(self.b.key)
        self.assertIsNone(self.reg.newer())
        self.assertEqual(fresh.newer().current, self.b)

    def test_removed_home_never_becomes_default_even_after_switching_disks(self):
        self.reg.set_data_root(self.temp / "alternate")
        outside = self.reg.create("外部")
        self.reg.set_data_root(self.reg.root)
        for p in (self.a, outside):
            self.reg.select(p.key)
            self.reg.remove(p.key)
            with patch.dict(os.environ, CODEX_HOME=str(p.home)), patch.object(Path, "home", return_value=self.temp):
                fresh = Registry(self.reg.root)
                self.assertEqual(fresh.current.home, self.temp / ".codex")
                self.assertIn(p.home, fresh.discover())
                self.assertNotIn(p.home, [i.home for i in fresh.sources])
                self.assertEqual(fresh.restore_profile(p.key, p.name), p)
            self.reg = Registry(self.reg.root, self.home)

    def test_same_window_removal_stops_active_probe(self):
        _, app = self.window(live=True)
        probe = app.probes[self.a.key] = fingerprints.Probe(self.a, True)
        self.reg.remove(self.a.key)
        app.poll_fingerprints(app.probe_start + 1)
        self.assertTrue(probe.cancelled.is_set())

    def test_other_window_updates_list_and_stops_removed_probe(self):
        root, app = self.window(live=True)
        manager = dialogs.AccountManager(app)
        manager.refresh(self.a.key)
        probe = app.probes[self.a.key] = fingerprints.Probe(self.a, True)
        other = Registry(self.reg.root, self.home)
        other.remove(self.a.key)
        other.select(self.b.key)
        app.poll_fingerprints(app.probe_start + 1)
        settle(root, app)
        self.assertTrue(probe.cancelled.is_set())
        self.assertFalse(manager.tree.exists(self.a.key))
        self.assertEqual(app.registry.current, self.b)
        self.assertEqual(manager.selected, self.b)
        self.assertNotIn(self.a, app.executors)
        manager.close()

    def test_stale_login_setting_and_sampling_stop_before_cli(self):
        original = config_edit.model_setting(self.a)[0]
        other = Registry(self.reg.root, self.home)
        other.remove(self.a.key)
        with patch.object(accounts, "spawn_cli") as spawn, patch.object(fingerprints, "inspect_account") as inspect:
            with self.assertRaises(ValueError):
                accounts.change_login(self.a, False)
            with self.assertRaises(ValueError):
                config_edit.set_model(self.a, "wrong", expected=original)
            probe = fingerprints.Probe(self.a, True)
            self.assertTrue(probe.run(fingerprints.Store(self.reg.root)))
            inspect.assert_not_called()
            spawn.assert_not_called()

    def test_unknown_model_never_falls_back_or_claims_the_day(self):
        server = accounts.Server(self.a)
        server.call = Mock(return_value={"account": {"type": "apiKey"}})
        server.optional = Mock(side_effect=[{}, {"data": [{"model": "wrong", "isDefault": True}]}])
        identity = server.identity(self.project)
        self.assertEqual(identity.model, "")
        self.assertEqual(server.optional.call_count, 1)
        store = fingerprints.Store(self.reg.root)
        probe = fingerprints.Probe(self.a, True)
        with patch.object(fingerprints, "inspect_account", return_value=identity), \
                patch.object(probe, "measure") as measure:
            self.assertIn("模型", probe.run(store))
            measure.assert_not_called()
            self.assertTrue(store.status(self.a).due())
