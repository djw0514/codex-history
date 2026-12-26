"""Exercise isolated profiles, history routing and account-sensitive actions with fake data."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch
from uuid import uuid4

from codex_history import accounts, dialogs, sandbox, storage, terminal, ui
from codex_history.accounts import Identity
from codex_history.profiles import Registry
from test_history import settle


def create_session(home, cwd, ident, owner, text):
    home.mkdir(exist_ok=True)
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
        db.execute("""CREATE TABLE threads(id, source, cwd, archived, updated_at,
            creator_user_id, creator_account_id, name, title, preview, first_user_message,
            created_at)""")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (ident, "cli", str(cwd), 0, 10, owner, "org", "Example", "", "", "", 10))
        db.commit()
    with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db:
        db.execute("CREATE TABLE thread_items(thread_id,item_json,item_type,rollout_ordinal)")
        msg = {"type": "agentMessage", "text": text}
        db.execute("INSERT INTO thread_items VALUES(?,?,?,0)", (ident, json.dumps(msg), msg["type"]))
        db.commit()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / f"Codex History test {uuid4()}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.default = self.root / "common"
        self.default.mkdir()
        self.app = self.root / "app"
        self.reg = Registry(self.app, self.default)
        self.b = self.reg.create("个人 B")
        self.project = self.root / "项目 A & B's $test"
        self.project.mkdir()
        self.ident = str(uuid4())
        self.other_id = str(uuid4())
        self.identity = Identity("chatgpt", "B", "persona@example.com", "Work", "org")
        with_env = patch.dict(os.environ, CODEX_HOME=str(self.default), CODEX_SQLITE_HOME="")
        with_env.start()
        self.addCleanup(with_env.stop)

    def both(self):
        create_session(self.default, self.project, self.ident, "A", "alpha from A")
        create_session(self.b.home, str(self.project).upper(), self.ident, "B", "beta from B")
        return storage.catalog(self.reg.profiles.values())

    def test_manage_and_reload(self):
        self.assertFalse((self.default / "config.toml").exists())
        self.assertFalse((self.b.home / "auth.json").exists())
        self.assertNotIn("forced_login_method", (self.b.home / "config.toml").read_text())
        self.reg.select(self.b.key)
        self.reg.rename(self.b.key, "新名称")
        self.reg.link(self.b.row_key(self.other_id), self.ident)
        reg = Registry(self.app, self.default)
        self.assertEqual(reg.current.name, "新名称")
        self.assertEqual(reg.current.home, self.b.home)
        self.assertEqual(reg.links[self.b.row_key(self.other_id)], self.ident)
        reg.remove(self.b.key)
        self.assertTrue(self.b.home.is_dir())
        self.assertEqual(reg.active, "default")
        self.assertEqual(reg.links, {})
        self.assertNotIn("auth", reg.file.read_text("utf8"))

    def test_invalid_names_sources_and_conflicts(self):
        for name in ("", "A" * 35, "个人 b", "bad\nname", "默认 CLI"):
            with self.assertRaises(ValueError):
                self.reg.create(name)
        with self.assertRaises(ValueError):
            self.reg.attach("same", self.b.home)
        extra = self.reg.attach("旧目录", self.project)
        with self.assertRaises(ValueError):
            self.reg.select(extra.key)
        for p in (extra, self.reg.default):
            with self.assertRaises(ValueError):
                accounts.change_login(p, False)
        with self.assertRaises(ValueError):
            self.reg.remove("default")
        other = Registry(self.app, self.default)
        self.reg.select(self.b.key)
        with self.assertRaises(ValueError):
            other.remove(self.b.key)
        self.assertEqual(Registry(self.app, self.default).current, self.b)

    def test_bad_settings_are_not_overwritten(self):
        config = json.loads(self.reg.file.read_text("utf8"))
        config["profiles"][0]["id"] = "../outside"
        self.reg.file.write_text(json.dumps(config))
        with self.assertRaises(ValueError):
            Registry(self.app, self.default)
        self.assertIn("outside", self.reg.file.read_text())

    def test_duplicate_ids_and_case_insensitive_grouping(self):
        rows, warnings = self.both()
        self.assertFalse(warnings)
        second = self.b.row_key(self.ident)
        self.assertEqual(set(rows), {self.ident, second})
        self.assertNotEqual(rows[self.ident]["account"], rows[second]["account"])
        self.assertEqual(rows[self.ident]["project"], rows[second]["project"])
        self.assertEqual(list(storage.preview(rows[second])), [("Codex", "beta from B")])
        self.assertEqual(storage.search_catalog(rows, "BETA"), ({second}, []))
        self.assertEqual(storage.search_catalog(rows, "ALPHA"), ({self.ident}, []))

    def test_broken_source_does_not_mask_healthy_ones(self):
        self.both()
        bad = self.reg.attach("坏库", self.project)
        (bad.home / "state_5.sqlite").write_text("error")
        (self.b.home / "thread_history_1.sqlite").write_text("error")
        records, warnings = storage.catalog(self.reg.profiles.values())
        self.assertEqual(len(records), 2)
        self.assertTrue(any("坏库" in msg for msg in warnings))
        self.assertEqual(storage.search_catalog(records, "alpha"), ({self.ident}, [self.b.name]))

    @unittest.skipUnless(storage.tomllib, "Automatic sqlite_home detection requires tomllib")
    def test_custom_database_and_deduplication(self):
        directory = self.default / "shared"
        create_session(directory, self.project, self.ident, "A", "custom")
        (self.default / "config.toml").write_text('sqlite_home = "shared"')
        self.reg.attach("共享", directory)
        records, warnings = storage.catalog(self.reg.profiles.values())
        self.assertEqual(list(records), [self.ident])
        self.assertTrue(any("共享" in msg for msg in warnings))
        self.assertEqual(list(storage.preview(records[self.ident])), [("Codex", "custom")])
        (self.b.home / "config.toml").write_text('sqlite_home = "outside"')
        with self.assertRaises(ValueError):
            accounts.inspect_account(self.b)

    def test_legacy_and_archive(self):
        path = self.default / "archived_sessions"
        path.mkdir()
        events = [
            ("session_meta", {"cwd": str(self.project), "id": self.ident, "source": "cli"}),
            ("event_msg", {"type": "user_message", "message": "legacy question"}),
            ("event_msg", {"type": "agent_message", "message": "legacy answer"}),
            ("response_item", {"type": "message", "role": "assistant",
                               "content": [{"type": "output_text", "text": "legacy answer"}]}),
            ("event_msg", {"type": "command_execution", "message": "tool output"}),
        ]
        (path / f"rollout-2026-{self.ident}.jsonl").write_text(
            "\n".join(json.dumps(dict(type=k, payload=p)) for k, p in events) + "\n{",
            encoding="utf8")
        (path / f"rollout-2026-{self.other_id}.jsonl").touch()
        records, warnings = storage.catalog(self.reg.profiles.values())
        self.assertFalse(warnings)
        self.assertTrue(records[self.ident]["archived"])
        self.assertEqual(list(storage.preview(records[self.ident])),
                         [("你", "legacy question"), ("Codex", "legacy answer")])
        self.assertEqual(storage.search_catalog(records, "legacy answer"), ({self.ident}, []))
        self.assertEqual(storage.search_catalog(records, "tool"), (set(), []))

    def test_launch_isolation_and_new(self):
        with patch.dict(os.environ, OPENAI_API_KEY="unused-test", CODEX_SQLITE_HOME="unused",
                        CODEX_SESSION_ID="unused", CODEX_ACCESS_TOKEN="unused"), patch.object(
            terminal, "find_cli", return_value=["fake.exe"]
        ), patch("subprocess.Popen") as popen:
            terminal.new_console(None, self.project, self.b.home)
            args, kwargs = popen.call_args
            self.assertEqual(args[0][-2:], ["--new", str(self.project)])
            env = kwargs["env"]
            self.assertEqual(env["CODEX_HOME"], str(self.b.home))
            for key in ("OPENAI_API_KEY", "CODEX_SQLITE_HOME", "CODEX_SESSION_ID", "CODEX_ACCESS_TOKEN"):
                self.assertNotIn(key, env)
            self.assertEqual(os.environ["CODEX_HOME"], str(self.default))
            self.assertEqual(os.environ["OPENAI_API_KEY"], "unused-test")
            self.assertEqual(terminal.codex_args(None, self.project),
                             ["fake.exe", "--no-daemon", "-C", str(self.project)])
            terminal.new_console(self.ident, self.project, self.default)
            self.assertEqual(popen.call_args.kwargs["env"]["CODEX_HOME"], str(self.default))
            self.assertEqual(env["CODEX_HOME"], str(self.b.home))

    def test_copied_powershell_command_scopes_home_and_quotes_path(self):
        script = terminal.resume_command(self.ident, self.project, self.b.home)
        self.assertIn("B''s $test", script)
        self.assertIn("finally", script)
        self.assertIn("_PYI_APPLICATION_HOME_DIR", script)
        self.assertIn("_PYI_ARCHIVE_FILE", script)
        self.assertIn(str(self.b.home), script)
        with self.assertRaises(ValueError):
            terminal.resume_command("bad;run", self.project, self.b.home)
        with self.assertRaises(ValueError):
            terminal.resume_command(self.ident, str(self.project) + "\n", self.b.home)

    @patch("codex_history.accounts.find_cli", return_value=["cli.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_login_logout_scoped(self, spawn, _):
        spawn.return_value.wait.return_value = 0
        for login in (True, False):
            accounts.change_login(self.b, login)
            args, opts = spawn.call_args
            self.assertEqual(args[0], ["cli.exe", "login" if login else "logout"])
            self.assertEqual(opts["env"]["CODEX_HOME"], str(self.b.home))
            self.assertFalse(opts.get("shell"))
        spawn.return_value.wait.return_value = 1
        with self.assertRaises(ValueError):
            accounts.change_login(self.b, True)

    @patch("codex_history.accounts.find_cli", return_value=["cli.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_default_logout_requires_confirmed_home(self, spawn, _):
        spawn.return_value.wait.return_value = 0
        profile = self.reg.default
        home = profile.home.resolve()
        for login, confirmed in ((True, home), (False, None), (False, self.b.home)):
            with self.assertRaises(ValueError):
                accounts.change_login(profile, login, confirmed_default=confirmed)
        with patch.dict(os.environ, CODEX_HOME=str(self.b.home)):
            with self.assertRaises(ValueError):
                accounts.change_login(profile, False, confirmed_default=home)
        spawn.assert_not_called()
        accounts.change_login(profile, False, confirmed_default=home)
        args, opts = spawn.call_args
        self.assertEqual(args[0], ["cli.exe", "logout"])
        self.assertEqual(opts["env"]["CODEX_HOME"], str(self.default))
        self.assertNotIn("OPENAI_API_KEY", opts["env"])

    def test_identity_and_mismatch(self):
        account = Identity.parse({"userId": "B", "account": {"type": "chatgpt",
                               "email": "persona@example.com", "workspaceName": "Work"}})
        self.assertNotIn("persona", account.label)
        self.assertIn("Work", account.label)
        with self.assertRaises(ValueError):
            account.check_owner({"owner": ("org", "A")})
        self.assertFalse(account.check_owner({"owner": ("org", "B")}))
        with self.assertRaises(ValueError):
            self.identity.check_owner({"owner": ("different", "B")})
        self.assertTrue(self.identity.check_owner({"owner": ("org", "B")}))
        Identity("apiKey").require_login(self.b)
        for mode in ("", "unknown"):
            with self.assertRaises(ValueError):
                Identity(mode).require_login(self.b)

    @patch("codex_history.accounts.Server")
    def test_handoff_stages_only_approved_text(self, factory):
        server = factory.return_value.__enter__.return_value
        server.identity.return_value = self.identity
        server.call.return_value = {"thread": {"id": self.other_id}}
        for text in ("", "用户确认的说明"):
            server.call.reset_mock()
            result = accounts.handoff(self.b, self.identity, self.project, text)
            self.assertEqual(result, self.other_id)
            methods = [c.args[0] for c in server.call.call_args_list]
            expected = ["thread/start", "thread/name/set"] + (["thread/inject_items"] if text else [])
            self.assertEqual(methods, expected)
            if text:
                request = server.call.call_args.args[1]
                self.assertEqual(request["items"][0]["content"][0]["text"], text)
                self.assertEqual(request["threadId"], self.other_id)
        server.call.reset_mock()
        server.identity.return_value = Identity("chatgpt", "other")
        with self.assertRaises(ValueError):
            accounts.handoff(self.b, self.identity, self.project, "do not send")
        server.call.assert_not_called()

    def window(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        errors = []
        root.report_callback_exception = lambda *args: errors.append(args)
        self.addCleanup(self.assertEqual, errors, [])
        win = ui.Browser(root, self.reg)
        root.update()
        win.tree.selection_set(self.ident)
        root.update()
        return root, win

    @patch("codex_history.ui.inspect_account")
    @patch("tkinter.messagebox.showerror", side_effect=AssertionError)
    @patch("codex_history.ui.new_console")
    def test_switch_and_cancel_keep_history_and_session(self, launch, _, inspect):
        self.both()
        inspect.return_value = self.identity
        root, win = self.window()
        before = win.tree.get_children("project:0")
        win.active.current(1)
        win.switch()
        settle(root, win)
        self.assertEqual(win.registry.current, self.b)
        self.assertEqual(win.current, self.ident)
        self.assertEqual(win.tree.get_children("project:0"), before)
        self.assertEqual(len(before), 2)
        with patch("codex_history.ui.review_handoff", return_value=None), patch(
            "codex_history.ui.handoff"
        ) as start:
            win.take_over()
            settle(root, win)
            start.assert_not_called()
            launch.assert_not_called()
        with patch("tkinter.messagebox.askokcancel", return_value=True):
            win.new()
            settle(root, win)
            launch.assert_called_once_with(None, str(self.project), self.b.home)
        win.source.current(2)
        win.filter()
        self.assertEqual(win.tree.get_children("project:0"), (self.b.row_key(self.ident),))

    @patch("codex_history.ui.inspect_account")
    @patch("tkinter.messagebox.showerror", side_effect=AssertionError)
    @patch("codex_history.ui.new_console")
    def test_resume_and_handoff_use_distinct_accounts(self, launch, _, inspect):
        self.both()
        root, win = self.window()
        win.registry.select(self.b.key)
        win.update_profiles()
        inspect.return_value = Identity("chatgpt", "A")
        with patch("tkinter.messagebox.askokcancel", return_value=True):
            win.resume()
            settle(root, win)
            inspect.assert_called_once_with(self.reg.default)
            launch.assert_called_once_with(self.ident, str(self.project), self.default)
        inspect.return_value = self.identity
        with patch("codex_history.ui.review_handoff", return_value="reviewed"), patch(
            "codex_history.ui.handoff", return_value=self.other_id
        ) as start:
            win.take_over()
            settle(root, win)
            start.assert_called_once_with(self.b, self.identity, str(self.project), "reviewed")
            launch.assert_called_with(self.other_id, str(self.project), self.b.home)
            self.assertEqual(self.reg.links[self.b.row_key(self.other_id)], self.ident)

    def test_account_window_uses_read_only_capabilities(self):
        self.both()
        extra = self.reg.attach("旧资料", self.project)
        root, win = self.window()
        manager = dialogs.AccountManager(win)
        root.update()
        self.assertEqual(manager.actions["登录"]["state"], "disabled")
        self.assertEqual(manager.actions["退出登录"]["state"], "normal")
        manager.refresh(self.b.key)
        self.assertEqual(manager.actions["登录"]["state"], "normal")
        manager.refresh(extra.key)
        self.assertEqual(manager.actions["切换使用"]["state"], "disabled")
        self.assertEqual(manager.actions["退出登录"]["state"], "disabled")
        manager.close()

    @patch("codex_history.dialogs.inspect_account", return_value=Identity(""))
    @patch("codex_history.dialogs.change_login")
    @patch("tkinter.messagebox.askokcancel")
    def test_default_logout_requires_both_confirmations(self, ask, change, inspect):
        self.both()
        root, win = self.window()
        manager = dialogs.AccountManager(win)
        manager.refresh("default")
        for answers in ([False], [True, False], [True, True]):
            ask.reset_mock()
            ask.side_effect = answers
            change.assert_not_called()
            manager.logout()
            settle(root, win)
            self.assertEqual(ask.call_count, len(answers))
            self.assertTrue(all(c.kwargs["default"] == "cancel" for c in ask.call_args_list))
        self.assertIn(str(self.default.resolve()), ask.call_args.args[1])
        change.assert_called_once_with(self.reg.default, False, confirmed_default=self.default.resolve())
        inspect.assert_called_once_with(self.reg.default)
        self.assertEqual(len(win.data), 2)
        manager.close()

    @patch("codex_history.dialogs.inspect_account")
    @patch("codex_history.dialogs.change_login")
    @patch("codex_history.dialogs.login_dialog", return_value=("New account", accounts.LoginMethod.BROWSER, ""))
    @patch("tkinter.messagebox.askokcancel", return_value=True)
    def test_add_switch_logout_and_keep_history(self, _, ask, change, inspect):
        self.both()
        root, win = self.window()
        manager = dialogs.AccountManager(win)
        inspect.return_value = self.identity
        with patch.object(sandbox, "probe_mxc", return_value=sandbox.Check(True, "ok")):
            manager.add()
            settle(root, win)
        new = self.reg.current
        self.assertEqual(new.name, "New account")
        self.assertEqual(sandbox.selection(new)[0], "mxc")
        self.assertEqual(win.active.get(), "New account")
        self.assertIn("已登录", win.status_for(new))
        change.assert_called_once_with(new, True, method=accounts.LoginMethod.BROWSER, secret="")
        inspect.return_value = Identity("")
        manager.logout()
        settle(root, win)
        self.assertEqual(win.status_for(new), "未登录")
        change.assert_called_with(new, False)
        self.assertEqual(len(win.data), 2)
        manager.refresh(self.b.key)
        manager.use()
        root.update()
        self.assertEqual(win.registry.current, self.b)
        self.assertEqual(win.active.get(), self.b.name)

    def test_handoff_dialog_starts_empty_and_requires_opt_in(self):
        self.both()
        root, win = self.window()
        record = win.data[self.ident]
        observed = []

        def children(widget):
            for child in widget.winfo_children():
                yield child
                yield from children(child)

        def edit(insert, cancel):
            dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
            editor = next(w for w in children(dialog) if isinstance(w, tk.Text))
            buttons = {w["text"]: w for w in children(dialog) if isinstance(w, tk.Button)}
            observed.append(editor.get("1.0", "end-1c"))
            if insert:
                buttons["插入预览选区"].invoke()
                editor.insert("end", " edited")
            buttons["取消" if cancel else "确认新建并打开"].invoke()

        for insert, cancel, expected in [(False, False, ""), (True, True, None),
                                          (True, False, "selected edited")]:
            root.after(10, edit, insert, cancel)
            result = dialogs.review_handoff(win, record, self.project, self.b, self.identity, "selected")
            self.assertEqual(result, expected)
        self.assertEqual(observed, ["", "", ""])

    @patch("codex_history.ui.new_console")
    @patch("tkinter.messagebox.showerror")
    @patch("codex_history.ui.inspect_account", return_value=Identity("chatgpt", "B"))
    def test_wrong_user_never_launches_or_copies(self, inspect, alert, launch):
        self.both()
        root, win = self.window()
        with patch("tkinter.Tk.clipboard_clear") as clear:
            for action in (win.resume, win.copy_cmd):
                action()
                settle(root, win)
            self.assertEqual(alert.call_count, 2)
            clear.assert_not_called()
            launch.assert_not_called()
