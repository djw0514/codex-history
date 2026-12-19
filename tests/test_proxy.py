"""System proxy changes and diagnostics use isolated homes and synthetic CLI results."""

from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch
from uuid import uuid4

from codex_history import accounts, config_edit, dialogs, network, proxy, sandbox, terminal, ui
from codex_history.profiles import Registry
from test_history import settle


class ProxyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "original"
        self.home.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.home), CODEX_SQLITE_HOME="")
        env.start()
        self.addCleanup(env.stop)
        self.reg = Registry(self.root / "registry", self.home)
        self.a = self.reg.create("甲")
        self.b = self.reg.create("乙")
        self.config = self.a.home / "config.toml"
        self.backup = self.a.home / "config.toml.proxy.bak"

    def window(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        return root, ui.Browser(root, self.reg)

    def test_new_profiles_and_explicit_opt_out(self):
        self.assertTrue(proxy.proxy_enabled(self.a))
        self.assertFalse(self.backup.exists())
        self.reg.preferences(proxy_new=False)
        reg = Registry(self.reg.root, self.home)
        c = reg.create("丙")
        self.assertFalse(proxy.proxy_enabled(c))
        self.assertTrue(proxy.set_proxy(self.a, False))
        original = self.config.read_bytes()
        self.assertIn(b"respect_system_proxy = false", original)
        self.assertEqual(proxy.apply_proxy(reg.sources), (0, []))
        self.assertEqual(self.config.read_bytes(), original)
        self.assertIn(b"respect_system_proxy = true", self.backup.read_bytes())
        self.assertTrue(proxy.proxy_enabled(self.b))
        self.assertFalse((self.home / "config.toml").exists())

    def test_upgrade_preserves_other_tables_comments_and_line_endings(self):
        raw = (b'# header\r\nmodel = "gpt-test"\r\n[features]  # note\r\nother = false\r\n'
               b'[projects."example"]\r\nrespect_system_proxy = true  # unrelated\r\n')
        self.config.write_bytes(raw)
        self.assertTrue(proxy.set_proxy(self.a))
        self.assertEqual(self.backup.read_bytes(), raw)
        expected = raw.replace(b"other =", b"respect_system_proxy = true\r\nother =")
        self.assertEqual(self.config.read_bytes(), expected)
        self.assertFalse(proxy.set_proxy(self.a))
        self.assertEqual(self.backup.read_bytes(), raw)
        proxy.set_proxy(self.a, False)
        self.assertEqual(self.config.read_bytes(), expected.replace(b" = true", b" = false", 1))
        self.assertEqual(self.backup.read_bytes(), expected)

    def test_toml_variants_and_lookalikes(self):
        for original in ['# respect_system_proxy = false\n[features]', 'features.other = false\n',
                         'features = {other=true}\n', '["features"]\n"respect_system_proxy" = false',
                         'example = """\n[features]\nrespect_system_proxy = false\n"""\n[other]\na = 1',
                         '[profiles.one.features]\nrespect_system_proxy = false\n[features]\n']:
            with self.subTest(original=original):
                self.config.write_text(original, encoding="utf8")
                expected = config_edit.tomllib.loads(original)
                for flag in (True, False):
                    self.assertTrue(proxy.set_proxy(self.a, flag))
                    expected.setdefault("features", {})["respect_system_proxy"] = flag
                    self.assertEqual(config_edit.tomllib.loads(self.config.read_text(encoding="utf8")), expected)

    def test_partial_failure_read_only_and_missing_file(self):
        external = self.root / "external"
        external.mkdir()
        history = self.reg.attach("历史", external)
        for p in (history, self.reg.default):
            with self.assertRaises(ValueError):
                proxy.set_proxy(p, True)
        (self.b.home / "config.toml").unlink()
        raw = b'[features]\nrespect_system_proxy = "secret"\n'
        self.config.write_bytes(raw)
        count, failures = proxy.apply_proxy(self.reg.sources)
        self.assertEqual(count, 1)
        self.assertTrue(proxy.proxy_enabled(self.b))
        self.assertEqual(len(failures), 1)
        self.assertNotIn("secret", failures[0])
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertFalse(self.backup.exists())
        self.assertFalse((external / "config.toml").exists())
        self.assertFalse((self.home / "config.toml").exists())
        for bad in (b"[broken", b"\xff", b"features = 5"):
            self.config.write_bytes(bad)
            with self.assertRaises(ValueError):
                proxy.set_proxy(self.a)
            self.assertEqual(self.config.read_bytes(), bad)

    def test_redirected_config_and_concurrent_edit_are_preserved(self):
        self.config.unlink()
        original = self.home / "config.toml"
        original.write_bytes(b"# default")
        os.link(original, self.config)
        with self.assertRaises(ValueError):
            proxy.set_proxy(self.a)
        self.assertEqual(original.read_bytes(), b"# default")
        self.config.unlink()
        self.config.write_bytes(b"# old")
        write = config_edit._write

        def concurrent(path, raw, **kwargs):
            write(path, raw, **kwargs)
            if path == self.backup:
                self.config.write_bytes(b"# updated elsewhere")

        with patch.object(config_edit, "_write", side_effect=concurrent), self.assertRaises(ValueError):
            proxy.set_proxy(self.a)
        self.assertEqual(self.config.read_bytes(), b"# updated elsewhere")

    @patch("codex_history.monitor.inspect_account", return_value=accounts.Identity(""))
    def test_repair_happens_before_polling_even_with_aliased_default(self, inspect):
        self.config.write_bytes(b"# old")
        proxy.set_proxy(self.b, False)
        self.reg = Registry(self.reg.root, self.a.home)
        root, app = self.window()
        observed = []
        inspect.side_effect = lambda p: observed.append(proxy.proxy_enabled(p)) or accounts.Identity("")
        with patch.object(sandbox, "probe_mxc", return_value=sandbox.Check(True, "ok")):
            app.start_monitor()
            settle(root, app)
        self.assertEqual(observed, [True, False])
        self.assertEqual(self.backup.read_bytes(), b"# old")

    def test_all_cli_entry_points_share_selected_home(self):
        ident = str(uuid4())
        proxy.set_proxy(self.b, False)
        for profile, enabled in ((self.a, True), (self.b, False)):
            with patch.object(terminal, "find_cli", return_value=["cli.exe"]), patch(
                    "subprocess.Popen") as spawn, patch.object(terminal.sys, "frozen", False, create=True):
                for action in (None, ident):
                    terminal.new_console(action, self.root, profile.home)
                    self.assertEqual(spawn.call_args.kwargs["env"]["CODEX_HOME"], str(profile.home))
            command = terminal.resume_command(ident, self.root, profile.home)
            self.assertIn(f"$env:CODEX_HOME='{profile.home}'", command)
            with patch.object(accounts, "find_cli", return_value=["cli.exe"]), patch.object(
                    accounts, "spawn_cli") as spawn:
                child = spawn.return_value
                child.wait.return_value = 0
                child.stdout = BytesIO()
                accounts.change_login(profile, True)
                accounts.change_login(profile, False)
                with patch.object(accounts.Server, "call", return_value={"codexHome": str(profile.home)}):
                    with accounts.Server(profile):
                        pass
                self.assertEqual(len(spawn.call_args_list), 3)
                for call in spawn.call_args_list:
                    self.assertEqual(call.kwargs["env"]["CODEX_HOME"], str(profile.home))
            self.assertIs(proxy.proxy_enabled(profile), enabled)

    def test_packaged_console_and_source_wrapper_reuse_account_config(self):
        ident = str(uuid4())
        for action in (None, ident):
            with patch.object(terminal, "find_cli", return_value=["cli.exe"]), patch.object(
                    terminal.sys, "frozen", True, create=True), patch.object(terminal, "spawn_cli") as spawn:
                terminal.new_console(action, self.root, self.a.home)
                frozen = spawn.call_args
                self.assertEqual(frozen.kwargs["env"]["CODEX_HOME"], str(self.a.home))
            with patch.dict(os.environ, CODEX_HOME=str(self.a.home)), patch.object(
                    terminal, "find_cli", return_value=["cli.exe"]), patch("subprocess.call", return_value=0) as cli:
                self.assertEqual(terminal.continue_in_terminal(action, self.root), 0)
                self.assertEqual(cli.call_args.args, frozen.args)
                self.assertEqual(cli.call_args.kwargs["env"]["CODEX_HOME"], str(self.a.home))

    @patch("tkinter.messagebox.showinfo")
    @patch("tkinter.messagebox.askokcancel", return_value=True)
    def test_manager_switches_batch_and_diagnostics(self, confirm, info):
        history = self.reg.attach("外部", self.root)
        root, app = self.window()
        manager = dialogs.AccountManager(app)
        self.assertEqual(manager.actions["使用系统代理"]["state"], "disabled")
        manager.refresh(history.key)
        self.assertEqual(manager.actions["测试网络连接"]["state"], "disabled")
        manager.refresh(self.a.key)
        manager.actions["新账号默认开启"].invoke()
        self.assertFalse(self.reg.prefs["proxy_new"])
        manager.actions["使用系统代理"].invoke()
        settle(root, app)
        self.assertFalse(proxy.proxy_enabled(self.a))
        self.assertTrue(proxy.proxy_enabled(self.b))
        manager.actions["应用到全部账号"].invoke()
        settle(root, app)
        confirm.assert_called_once()
        self.assertFalse(proxy.proxy_enabled(self.b))
        with patch("codex_history.dialogs.diagnose", return_value="report") as diagnose:
            manager.actions["测试网络连接"].invoke()
            settle(root, app)
            diagnose.assert_called_once_with(self.a)
            self.assertEqual(info.call_args.args[1], "report")
            manager.actions["测试网络连接"].invoke()
            manager.close()
            settle(root, app)
            self.assertEqual(info.call_count, 2)

    @patch("codex_history.dialogs.inspect_account", return_value=accounts.Identity(""))
    def test_restored_profile_is_repaired_before_login_check(self, inspect):
        self.config.write_bytes(b"# kept")
        self.reg.remove(self.a.key)
        root, app = self.window()
        manager = dialogs.AccountManager(app)
        restored = self.reg.restore_profile(self.a.key, "恢复")
        observed = []
        inspect.side_effect = lambda p: observed.append(proxy.proxy_enabled(p)) or accounts.Identity("")
        with patch.object(sandbox, "probe_mxc", return_value=sandbox.Check(True, "ok")):
            manager.run(restored, None, restored=True)
            settle(root, app)
        self.assertEqual(observed, [True])
        self.assertEqual(sandbox.selection(restored)[0], "mxc")
        manager.close()

    def test_proxy_addresses_and_local_port_failure(self):
        for server in ("http=localhost:7777;https=127.0.0.1:7897", "127.0.0.1:7897",
                       "HTTPS=http://user:secret@127.0.0.1:7897;http=localhost:7001"):
            text, target = network._endpoint(server)
            self.assertEqual(target, ("127.0.0.1", 7897))
            self.assertNotIn("secret", text)
        for server in ("http=localhost:7897", "http://user:secret@example.org:123", "bad:port"):
            text, target = network._endpoint(server)
            self.assertIsNone(target)
            self.assertNotIn("secret", text)
        with patch.object(network, "system_proxy", return_value=("开启", ("127.0.0.1", 7897))), patch(
                "socket.create_connection", side_effect=OSError), patch.object(
                network, "network_checks", return_value={"network.websocket_reachability": {"status": "ok"}}):
            report = network.diagnose(self.a)
            self.assertIn("端口　连接失败", report)
            self.assertIn("握手成功", report)
            self.assertIn("HTTPS　未检测", report)

    @patch("codex_history.network.system_proxy", return_value=("关闭", None))
    @patch("codex_history.accounts.find_cli", return_value=["codex.exe"])
    @patch("codex_history.accounts.spawn_cli")
    def test_diagnostics_use_profile_and_redact_cli_failures(self, spawn, cli, system):
        child = spawn.return_value
        checks = {"network.provider_reachability": {"status": "ok"},
                  "network.websocket_reachability": {"status": "warning", "summary": "secret",
                    "details": {"handshake transport error": "http 401 Unauthorized: secret"}}}
        child.communicate.return_value = json.dumps({"checks": checks}).encode(), None
        report = network.diagnose(self.a)
        self.assertIn("HTTPS　服务可达", report)
        self.assertIn("401", report)
        self.assertNotIn("握手成功", report)
        self.assertNotIn("secret", report)
        self.assertEqual(spawn.call_args.args[0], ["codex.exe", "doctor", "--network-only", "--json"])
        self.assertEqual(spawn.call_args.kwargs["env"]["CODEX_HOME"], str(self.a.home))
        child.communicate.return_value = b"invalid secret", None
        self.assertNotIn("secret", network.diagnose(self.a))
        child.communicate.side_effect = [subprocess.TimeoutExpired("doctor", 1), (b"", None)]
        self.assertIn("超时", network.diagnose(self.a))
        child.kill.assert_called_once()
