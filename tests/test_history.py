"""All tests use generated data, never the user's actual history."""

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch
from uuid import uuid4

from codex_history import storage, terminal, ui
from codex_history.profiles import Registry
from codex_history.accounts import Identity


def settle(root, window):
    end = time.monotonic() + 5
    root.update()
    while window._workers or window.busy or window.search_running:
        if time.monotonic() > end:
            raise AssertionError("Background task timed out")
        time.sleep(.01)
        root.update()
    root.update()


class LocalHistoryTests(unittest.TestCase):
    def setUp(self):
        # The test folder is also a mock working directory with spaces and symbols.
        self.home = Path(tempfile.gettempdir()) / f"Codex tests & 中文 {uuid4()}"
        self.home.mkdir()
        self.addCleanup(self.home.rmdir)
        env = patch.dict(os.environ, CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.ids = [str(uuid4()) for _ in range(4)]
        db = self.create_db("state_5.sqlite")
        try:
            db.execute(
                """CREATE TABLE threads(id, source, cwd, archived, updated_at,
                creator_user_id, creator_account_id, name, title, preview,
                first_user_message, created_at)"""
            )
            for i, src in enumerate(["cli", "vscode", "exec", "sub"]):
                db.execute(
                    "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        self.ids[i],
                        src,
                        str(self.home if i != 1 else self.home / "missing"),
                        0,
                        1700000000 + i,
                        i,
                        i,
                        "测试 " + str(i),
                        "",
                        "",
                        "",
                        1700000000 + i,
                    ),
                )
            db.commit()
        finally:
            db.close()
        db = self.create_db("thread_history_1.sqlite")
        try:
            db.execute("CREATE TABLE thread_items(thread_id,item_json,item_type,rollout_ordinal)")
            for i, key in enumerate(self.ids):
                data = [
                    dict(type="userMessage", content=[dict(type="text", text="测试消息" + str(i))]),
                    dict(type="agentMessage", text="answer" + str(i)),
                    dict(type="commandExecution", text="hidden"),
                ]
                for j, item in enumerate(data):
                    db.execute(
                        "INSERT INTO thread_items VALUES(?,?,?,?)",
                        (key, json.dumps(item), item["type"], j),
                    )
            db.commit()
        finally:
            db.close()

    def create_db(self, name):
        path = self.home / name
        self.addCleanup(path.unlink, missing_ok=True)
        return sqlite3.connect(path)

    def test_read_only_storage(self):
        with storage.read_db("state") as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE forbidden(i)")
        self.assertEqual(list(storage.sessions()), self.ids[::-1])
        self.assertEqual(
            list(storage.messages(self.ids[1])), [("你", "测试消息1"), ("Codex", "answer1")]
        )
        self.assertEqual(storage.search_bodies("ANSWER2"), {self.ids[2]})
        self.assertEqual(storage.search_bodies("hidden"), set())

    def test_unreadable_messages_do_not_hide_other_matches(self):
        db = sqlite3.connect(self.home / "thread_history_1.sqlite")
        try:
            with db:
                for i, raw in enumerate(
                    (
                        "{",
                        '{"type":"agentMessage","text":null}',
                        '{"type":"userMessage","content":[null]}',
                    )
                ):
                    db.execute(
                        "INSERT INTO thread_items VALUES(?,?,?,?)",
                        (self.ids[0], raw, "userMessage", -3 + i),
                    )
        finally:
            db.close()
        self.assertEqual(storage.search_bodies("answer3"), {self.ids[3]})
        preview = list(storage.messages(self.ids[0]))
        self.assertEqual(preview[-1], ("Codex", "answer0"))
        self.assertEqual(preview[0][0], "提示")

    def test_unusable_timestamp_keeps_the_thread(self):
        db = sqlite3.connect(self.home / "state_5.sqlite")
        try:
            with db:
                db.execute("UPDATE threads SET updated_at=NULL WHERE id=?", (self.ids[0],))
                db.execute("UPDATE threads SET updated_at=? WHERE id=?", (10**18, self.ids[1]))
        finally:
            db.close()
        records = storage.sessions()
        self.assertEqual(len(records), 4)
        for key in self.ids[:2]:
            self.assertEqual(records[key]["when"], "时间未知")

    def test_relative_codex_home_survives_new_console(self):
        with patch.dict(os.environ, CODEX_HOME="relative-home"), patch.object(
            terminal, "find_cli", return_value=["fake.exe"]
        ), patch("subprocess.Popen") as spawn:
            terminal.new_console(self.ids[0], self.home)
            self.assertEqual(spawn.call_args.kwargs["env"]["CODEX_HOME"], str(storage.codex_home()))

    def test_missing_database(self):
        with self.assertRaises(FileNotFoundError), storage.read_db("unknown"):
            pass
        self.assertFalse((self.home / "unknown_1.sqlite").exists())

    def test_resume_argv(self):
        with patch.object(terminal, "find_cli", return_value=["fake.exe"]):
            args = terminal.codex_args(self.ids[0], self.home)
            self.assertEqual(
                args, ["fake.exe", "resume", "--no-daemon", "-C", str(self.home), self.ids[0]]
            )
            for key, folder in [("bad & id", self.home), (self.ids[0], self.home / "missing")]:
                with self.assertRaises(ValueError):
                    terminal.codex_args(key, folder)

    def test_windows_launch_environment(self):
        with patch.object(terminal, "find_cli", return_value=["fake.exe"]), patch(
            "subprocess.Popen"
        ) as spawn:
            for term in ["dumb", "xterm-256color", ""]:
                with self.subTest(term=term), patch.dict(os.environ, TERM=term):
                    terminal.new_console(self.ids[0], self.home)
                    args, kwargs = spawn.call_args
                    self.assertEqual(args[0][-3:], ["--continue", self.ids[0], str(self.home)])
                    self.assertEqual(kwargs["env"].get("TERM"), None if term == "dumb" else term)
                    self.assertEqual(os.environ["TERM"], term)
                    self.assertFalse(kwargs.get("shell", False))

    def test_packaged_launch_needs_no_system_python(self):
        with patch.object(terminal.sys, "frozen", True, create=True), patch.object(
            terminal.sys, "_MEIPASS", "bundle", create=True
        ), patch.object(terminal, "find_cli", return_value=["codex.exe"]), patch(
            "subprocess.Popen"
        ) as spawn, patch.object(
            terminal.ctypes, "windll"
        ) as dll:
            terminal.new_console(self.ids[0], self.home)
            args, kwargs = spawn.call_args
            self.assertEqual(
                args[0], ["codex.exe", "resume", "--no-daemon", "-C", str(self.home), self.ids[0]]
            )
            self.assertEqual(kwargs["creationflags"], terminal.subprocess.CREATE_NEW_CONSOLE)
            dll.kernel32.SetDllDirectoryW.assert_called_with("bundle")

    def test_child_does_not_reuse_previous_exe_runtime_after_upgrade(self):
        stale = {
            "_PYI_ARCHIVE_FILE": str(self.home / "CodexHistory.exe"),
            "_PYI_APPLICATION_HOME_DIR": str(self.home / "_MEI123"),
            "_PYI_PARENT_PROCESS_LEVEL": "1",
            "_PYI_SPLASH_IPC": "1234",
            "_MEIPASS2": str(self.home / "_MEI123"),
        }
        with patch.dict(os.environ, stale):
            for home in (None, self.home):
                child = terminal.child_env(home)
                self.assertTrue(stale.keys().isdisjoint(child))
            for key, value in stale.items():
                self.assertEqual(os.environ[key], value)

    def test_child_env_only_strips_bundled_tcl_tk_paths(self):
        bundle = self.home / "bundle"
        tcl = str(bundle / "_tcl_data")
        tk_path = str(bundle / "_tk_data")
        with patch.object(terminal.sys, "_MEIPASS", str(bundle), create=True), patch.dict(
            os.environ, TCL_LIBRARY=tcl, TK_LIBRARY=tk_path
        ):
            child = terminal.child_env(self.home)
            self.assertNotIn("TCL_LIBRARY", child)
            self.assertNotIn("TK_LIBRARY", child)
            self.assertEqual(os.environ["TCL_LIBRARY"], tcl)
            self.assertEqual(os.environ["TK_LIBRARY"], tk_path)
        # A source process may itself have been started by an older EXE.
        custom = str(self.home / "custom" / "tk8.6")
        with patch.dict(os.environ, TCL_LIBRARY=str(self.home / "_MEI123" / "_tcl_data"),
                        TK_LIBRARY=custom):
            child = terminal.child_env()
            self.assertNotIn("TCL_LIBRARY", child)
            self.assertEqual(child["TK_LIBRARY"], custom)

    def test_find_npm_cli(self):
        mock_root = Path("C:/programs")
        js = mock_root / "node_modules/@openai/codex/bin/codex.js"
        node = mock_root / "node.exe"
        files = {node, js, mock_root / "codex.cmd"}
        with patch("os.get_exec_path", return_value=[str(mock_root)]), patch.object(
            Path, "is_file", lambda p: p in files
        ):
            self.assertEqual(terminal.find_cli(), [str(node), str(js)])
            files.clear()
            with self.assertRaises(FileNotFoundError):
                terminal.find_cli()

    def test_ui(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        errors = []
        root.report_callback_exception = lambda *args: errors.append(args)
        with patch("tkinter.messagebox.showerror", side_effect=AssertionError), patch(
            "codex_history.ui.inspect_account", return_value=Identity("chatgpt")
        ), patch(
            "codex_history.ui.new_console"
        ) as launch:
            win = ui.Browser(root, Registry(self.home / "app", self.home))
            root.update()
            self.assertEqual(len(win.tree.get_children()), 2)
            self.assertTrue(win.tree.parent(self.ids[0]).startswith("project:"))
            win.grouped.set(False)
            win.filter()
            self.assertEqual(len(win.tree.get_children()), 2)
            win.tree.selection_set(self.ids[0])
            root.update()
            self.assertEqual(win.current, self.ids[0])
            self.assertIn("answer0", win.body.get("1.0", "end"))
            self.assertIn("测试消息0", win.body.get("1.0", "end"))
            win.acct.current(1)
            win.filter()
            root.update()
            self.assertEqual(win.tree.get_children(), (self.ids[0],))
            win.reset()
            win.deep.set(True)
            win.term.set("Answer1")
            win.filter()
            settle(root, win)
            self.assertEqual(win.tree.get_children(), (self.ids[1],))
            win.tree.selection_set(self.ids[1])
            root.update()
            with patch(
                "tkinter.filedialog.askdirectory", return_value=str(self.home)
            ) as choose, patch("tkinter.messagebox.askokcancel", return_value=False):
                win.resume()
                settle(root, win)
                choose.assert_called_once()
                launch.assert_not_called()
            with patch("tkinter.filedialog.askdirectory", return_value=str(self.home)), patch(
                "tkinter.messagebox.askokcancel", return_value=True
            ), patch("tkinter.Tk.clipboard_clear"), patch("tkinter.Tk.clipboard_append") as copy:
                win.copy_cmd()
                settle(root, win)
                copy.assert_called_once_with(terminal.resume_command(self.ids[1], self.home, self.home))
                win.resume()
                settle(root, win)
                launch.assert_called_once_with(self.ids[1], str(self.home), self.home)
            win.reset()
            win.kind.current(3)
            win.filter()
            root.update()
            self.assertEqual(len(win.tree.get_children()), 4)
            win.tree.selection_set(self.ids[3])
            root.update()
            self.assertEqual(str(win.launch["state"]), "disabled")
            win.reload()
            root.update()
            self.assertEqual(win.current, self.ids[3])
            self.assertFalse(win.deep.get())
            with patch("codex_history.storage.sessions", side_effect=sqlite3.OperationalError), patch(
                "tkinter.messagebox.showerror"
            ) as alert:
                win.reload()
                root.update()
                alert.assert_not_called()
                self.assertIn("无法读取", win.status["text"])
                self.assertEqual(win.tree.get_children(), ())
                self.assertIsNone(win.current)
                self.assertEqual(str(win.launch["state"]), "disabled")
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
