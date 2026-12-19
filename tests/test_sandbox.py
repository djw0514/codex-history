"""Exercise sandbox migration, diagnostics and stale terminal warnings with simulated accounts."""

import os
from pathlib import Path
import subprocess
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from codex_history import config_edit, dialogs, proxy, runtime, sandbox, sandbox_watch, ui
from codex_history.profiles import Registry
from test_history import settle


OK = sandbox.Check(True, "测试通过")
NO = sandbox.Check(False, "测试未通过")


class SandboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.default = self.base / "default"
        self.default.mkdir()
        self.reg = Registry(self.base / "app", self.default)
        self.p = self.reg.create("甲")
        self.file = self.p.home / "config.toml"
        self.backup = self.p.home / "config.toml.sandbox.bak"
        env = patch.dict(os.environ, CODEX_HOME=str(self.default), CODEX_SQLITE_HOME="")
        env.start()
        self.addCleanup(env.stop)

    def manager(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        app = ui.Browser(root, self.reg)
        manager = dialogs.AccountManager(app)
        manager.refresh(self.p.key)
        return root, app, manager

    @patch.object(sandbox, "probe_mxc", return_value=OK)
    def test_fill_only_once_and_preserve_other_config(self, probe):
        raw = (b'[features]\r\nrespect_system_proxy = false\r\n[windows] # keep\r\n'
               b'sandbox_private_desktop = true\r\n[custom.windows]\r\nsandbox = "elevated"\r\n')
        self.file.write_bytes(raw)
        checks, errors = sandbox.prepare_profiles(self.reg.sources)
        self.assertFalse(errors)
        self.assertEqual(checks, {self.p.key: OK})
        self.assertEqual(self.backup.read_bytes(), raw)
        self.assertEqual(self.file.read_bytes(), raw.replace(
            b"# keep\r\n", b'# keep\r\nsandbox = "mxc"\r\n'))
        self.assertEqual(sandbox.prepare_profiles(self.reg.sources), ({}, []))
        probe.assert_called_once_with(self.p)
        self.assertFalse(proxy.proxy_enabled(self.p))

    @patch.object(sandbox, "probe_mxc", side_effect=AssertionError)
    def test_auto_preserves_explicit_sandbox_and_preferences(self, probe):
        for line in ('windows.sandbox = "mxc"', 'windows.sandbox = "elevated"',
                     "[windows]\nsandbox = 'unelevated'", 'windows = {sandbox = "future"}',
                     "features.prefer_mxc = false", "features.prefer_mxc = true",
                     '[profiles.home.windows]\nsandbox = "elevated"', 'profile = "work"'):
            with self.subTest(line=line):
                raw = line.encode()
                self.file.write_bytes(raw)
                self.assertIsNone(sandbox.configure(self.p))
                self.assertEqual(self.file.read_bytes(), raw)
                self.assertFalse(self.backup.exists())
        probe.assert_not_called()

    @patch.object(sandbox, "probe_mxc", return_value=NO)
    def test_unsupported_never_sets_a_fallback_or_breaks_proxy_repair(self, probe):
        self.file.write_bytes(b"# legacy account")
        results, errors = sandbox.prepare_profiles(self.reg.sources)
        self.assertEqual((results, errors), ({self.p.key: NO}, []))
        self.assertTrue(proxy.proxy_enabled(self.p))
        self.assertNotIn("windows", config_edit.read_config(self.p)[1])
        sandbox.configure(self.p, "elevated")
        saved = self.file.read_bytes()
        self.assertEqual(sandbox.configure(self.p, "mxc"), NO)
        self.assertEqual(self.file.read_bytes(), saved)

    @patch.object(sandbox, "probe_mxc", return_value=OK)
    def test_explicit_modes_toml_variants_and_lookalikes(self, probe):
        for text in ('windows.sandbox = "elevated" # original',
                     "windows = { sandbox = 'elevated', other = true }", 'windows = {}',
                     '["windows"]\n"sandbox" = "elevated"', '[windows]',
                     'example = """\n[windows]\nsandbox = "elevated"\n"""\n[windows]\n',
                     "[windows]\n# sandbox = 'elevated'\nsandbox = 'elevated'\n"):
            self.file.write_text(text, encoding="utf8")
            expected = config_edit.tomllib.loads(text)
            for mode in ("mxc", "unelevated", "elevated"):
                with self.subTest(text=text, mode=mode):
                    sandbox.configure(self.p, mode)
                    expected.setdefault("windows", {})["sandbox"] = mode
                    self.assertEqual(config_edit.read_config(self.p)[1], expected)
        self.assertEqual(probe.call_count, 7)
        with self.assertRaises(ValueError):
            sandbox.configure(self.p, "disabled")

    def test_no_overwrite_while_testing(self):
        def edit(profile):
            self.file.write_bytes(b'[windows]\nsandbox = "elevated"\n')
            return OK

        with patch.object(sandbox, "probe_mxc", side_effect=edit):
            sandbox.configure(self.p)
            self.assertEqual(sandbox.selection(self.p)[0], "elevated")
            with self.assertRaisesRegex(ValueError, "配置已改变"):
                self.file.write_bytes(b"# changed")
                sandbox.configure(self.p, "mxc")
            self.assertEqual(sandbox.selection(self.p)[0], "elevated")
        self.assertFalse(self.backup.exists())

    @patch.object(sandbox, "probe_mxc", return_value=OK)
    def test_bad_config_does_not_block_other_profiles_or_touch_read_only(self, probe):
        ext = self.reg.attach("external", self.base)
        b = self.reg.create("乙")
        self.file.write_bytes(b'[windows]\nsandbox=42\n[features]\nrespect_system_proxy=true')
        original = self.file.read_bytes()
        checks, errors = sandbox.prepare_profiles(self.reg.sources)
        self.assertEqual(len(errors), 1)
        self.assertEqual(checks, {b.key: OK})
        self.assertEqual(self.file.read_bytes(), original)
        probe.assert_called_once_with(b)
        for p in (self.reg.default, ext):
            with self.assertRaises(ValueError):
                sandbox.configure(p, "mxc")
            self.assertFalse((p.home / "config.toml").exists())

    @patch.object(sandbox, "find_cli", return_value=["cli.exe"])
    @patch.object(sandbox, "spawn_cli")
    def test_probe_cli_args_result_and_account_isolation(self, spawn, cli):
        saved = self.file.read_bytes()
        child = spawn.return_value
        child.returncode = 0
        child.communicate.side_effect = [(b"codex-cli 0.179.0\n", None), (b"MXC_OK\r\n", None)]
        with patch.dict(os.environ, OPENAI_API_KEY="test", CODEX_THREAD_ID="other"):
            self.assertTrue(sandbox.probe_mxc(self.p).ok)
        args, opts = spawn.call_args
        self.assertEqual(args[0][:7], ["cli.exe", "-c", "windows.sandbox=mxc", "sandbox",
                                       "--include-managed-config", "--permission-profile", ":workspace"])
        self.assertEqual(args[0][-4:], ["/d", "/c", "echo", "MXC_OK"])
        self.assertNotIn("OPENAI_API_KEY", opts["env"])
        self.assertNotIn("CODEX_THREAD_ID", opts["env"])
        self.assertEqual(opts["env"]["CODEX_HOME"], str(self.p.home))
        self.assertFalse(opts.get("shell"))
        self.assertEqual(self.file.read_bytes(), saved)

    @patch.object(sandbox, "find_cli", return_value=["cli.exe"])
    @patch.object(sandbox, "_run")
    def test_unsupported_cli_policy_and_bad_output(self, run, cli):
        for version, status, stdout in ((b"0.161.0", 0, b"MXC_OK"), (b"0.179.0", 1, b"MXC_OK"),
                                        (b"0.179.0", 0, b"error: MXC_OK")):
            run.reset_mock()
            run.side_effect = [(0, b"codex-cli " + version), (status, stdout)]
            self.assertFalse(sandbox.configure(self.p).ok)
            self.assertEqual(run.call_count, 1 if version == b"0.161.0" else 2)
            self.assertIsNone(sandbox.selection(self.p)[0])
        run.side_effect = FileNotFoundError("secret")
        check = sandbox.configure(self.p)
        self.assertFalse(check.ok)
        self.assertNotIn("secret", check.message)

    @patch.object(sandbox, "find_cli", return_value=["cli.exe"])
    @patch.object(sandbox, "spawn_cli")
    def test_probe_timeout_cleans_up(self, spawn, cli):
        process = spawn.return_value
        process.communicate.side_effect = [subprocess.TimeoutExpired("codex", 5), (b"", None)]
        self.assertIn("超时", sandbox.probe_mxc(self.p).message)
        process.kill.assert_called_once()

    def test_external_locked_thread_uses_live_owner_start_time(self):
        sandbox.configure(self.p, "elevated")
        locks = self.p.home / "thread-writer-locks"
        locks.mkdir()
        path = locks / (str(uuid4()) + ".lock")
        path.touch()
        stamp = self.file.stat().st_mtime_ns
        with patch.object(sandbox_watch, "lock_owners", return_value={72: stamp - 10}) as owners:
            states = sandbox_watch.inspect_terminals(self.reg.sources, {}, [])
            owners.assert_not_called()
            self.assertFalse(states[self.p.key].stale)
            with patch.object(sandbox_watch, "is_locked", return_value=True):
                states = sandbox_watch.inspect_terminals(self.reg.sources, states, [])
                self.assertTrue(states[self.p.key].stale)
                owners.assert_called_once_with([path])
                owners.return_value = {73: stamp + 10}
                states = sandbox_watch.inspect_terminals(self.reg.sources, states, [])
                self.assertFalse(states[self.p.key].stale)

    def test_in_app_terminals_and_unrelated_edits(self):
        terminal = runtime.Terminals()
        child = Mock()
        child.poll.return_value = None
        sandbox.configure(self.p, "elevated")
        initial = sandbox_watch.inspect_terminals(self.reg.sources, {}, [])
        start = initial[self.p.key].changed_ns + 100
        with patch("codex_history.runtime.time.time_ns", return_value=start):
            terminal.track(child, self.base, profile_key=self.p.key)
        proxy.set_proxy(self.p, False)
        states = sandbox_watch.inspect_terminals(self.reg.sources, initial, terminal.launches())
        self.assertFalse(states[self.p.key].stale)
        sandbox.configure(self.p, "unelevated")
        os.utime(self.file, ns=(start + 10000, start + 10000))
        states = sandbox_watch.inspect_terminals(self.reg.sources, states, terminal.launches())
        self.assertTrue(states[self.p.key].stale)
        self.assertFalse(sandbox_watch.inspect_terminals(self.reg.sources, states, [("other", 1)])[self.p.key].stale)
        child.poll.return_value = 0
        self.assertFalse(sandbox_watch.inspect_terminals(self.reg.sources, states, terminal.launches())[self.p.key].stale)

    @patch("tkinter.messagebox.showinfo")
    @patch("tkinter.messagebox.askokcancel", return_value=True)
    @patch.object(sandbox, "probe_mxc", return_value=OK)
    def test_manager_selection_test_and_stale_banner(self, probe, confirm, info):
        root, app, manager = self.manager()
        manager.refresh(self.reg.default.key)
        self.assertTrue(manager.sandbox_picker.instate(["disabled"]))
        self.assertEqual(manager.actions["测试 MXC"]["state"], "disabled")
        manager.refresh(self.p.key)
        manager.actions["测试 MXC"].invoke()
        settle(root, app)
        self.assertIsNone(sandbox.selection(self.p)[0])
        info.assert_called_once()
        manager.sandbox_picker.current(0)
        manager.choose_sandbox()
        settle(root, app)
        self.assertEqual(sandbox.selection(self.p)[0], "mxc")
        self.assertEqual(manager.sandbox_picker.get(), "MXC")
        confirm.return_value = False
        manager.sandbox_picker.current(1)
        manager.choose_sandbox()
        self.assertEqual(manager.sandbox_picker.get(), "MXC")
        with patch.object(app.terminals, "launches", return_value=[(self.p.key, 1)]):
            app.check_terminals()
            settle(root, app)
            self.assertIn("旧终端", manager.sandbox_status["text"])
            self.assertEqual(app.old_terminals.winfo_manager(), "pack")
        app.check_terminals()
        settle(root, app)
        self.assertFalse(app.old_terminals.winfo_manager())
        manager.close()
