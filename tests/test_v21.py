"""Codex History 2.1.0 regression tests. Every CLI/identity fixture is synthetic."""

from contextlib import closing
from dataclasses import replace
from io import BytesIO
import base64
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

from codex_history import accounts, archives, continuity, details, dialogs, runtime, storage, ui
from codex_history.accounts import Identity
from codex_history.privacy import redact
from codex_history.profiles import Registry
from codex_history.usage import NA, Quota
from test_history import settle
from test_multi_account import create_session


class Isolated(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.gettempdir()) / ("history-test-" + uuid4().hex)
        self.temp.mkdir()
        self.addCleanup(shutil.rmtree, self.temp)
        self.home = self.temp / "empty"
        self.home.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.home), CODEX_SQLITE_HOME="")
        env.start()
        self.addCleanup(env.stop)
        self.reg = Registry(self.temp / "app", self.home)
        self.a, self.b = self.reg.create("甲"), self.reg.create("乙")
        self.who = Identity("chatgpt", "A", "example@example.org", "Home", "org")
        self.ident, self.other = str(uuid4()), str(uuid4())
        self.key = self.a.row_key(self.ident)
        self.dest = self.b.row_key(self.other)
        self.project = self.temp / "project"
        self.project.mkdir()

    def fixtures(self):
        create_session(self.a.home, self.project, self.ident, "A", "answer A")
        create_session(self.b.home, self.project, self.other, "B", "answer B")
        return storage.catalog([self.a, self.b])[0]

    def insert(self, data):
        with closing(sqlite3.connect(self.a.home / "thread_history_1.sqlite")) as db:
            for i, item in enumerate(data, 1):
                db.execute("INSERT INTO thread_items VALUES(?,?,?,?)",
                           (self.ident, json.dumps(item), item["type"], i))
            db.commit()

    def window(self, live=False):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        errors = []
        root.report_callback_exception = lambda *args: errors.append(args)
        self.addCleanup(self.assertEqual, errors, [])
        app = ui.Browser(root, self.reg, live=live)
        root.update()
        return root, app


class Accounts(Isolated):
    def test_official_optional_fields_and_masking(self):
        peer = accounts.Server(self.a)
        acct = {"account": {"type": "chatgpt", "email": self.who.email,
                            "workspaceName": "Home", "planType": "plus"}, "userId": "A"}
        fixture = {
            "account/read": acct, "config/read": {"config": {}},
            "model/list": {"data": [{"model": "sample", "isDefault": True}]},
            "account/rateLimits/read": {"accountId": "org", "rateLimits": {
                "primary": {"usedPercent": 97, "windowDurationMins": 300, "resetsAt": 1777789100},
                "secondary": {"usedPercent": 15}, "credits": {"balance": "0"}}},
            "account/usage/read": {"summary": {"lifetimeTokens": 654321}},
        }
        (self.a.home / "models_cache.json").write_text(
            json.dumps({"models": [{"slug": "sample", "context_window": 100000}]}))
        peer.call = Mock(side_effect=lambda name, params, **kw: fixture[name])
        value = peer.identity(self.project)
        self.assertEqual(value.fingerprint, ("org", "A"))
        self.assertNotIn(self.who.email, value.label)
        self.assertIn("plus", value.label)
        self.assertEqual(value.capacity, 100000)
        self.assertEqual(value.quota.windows[0].remaining, "3%")
        self.assertNotEqual(value.quota.windows[0].reset, NA)
        self.assertEqual(value.quota.tokens, "654,321")
        self.assertEqual(value.quota.credits, "0")
        self.assertTrue(value.quota.warning)
        self.assertFalse(any(c.args[1].get("refreshToken") for c in peer.call.call_args_list))

    def test_unavailable_never_invents_credit(self):
        peer = accounts.Server(self.a)
        def fake(method, args, **kw):
            if method == "account/read":
                return {"account": {"type": "chatgpt"}}
            raise ValueError("unsupported")
        peer.call = fake
        info = peer.identity(self.project)
        self.assertIsNone(info.fingerprint)
        self.assertIsNone(info.capacity)
        self.assertIn(NA, info.quota.short)
        self.assertEqual(info.quota.tokens, NA)
        self.assertEqual(info.quota.credits, NA)
        self.assertFalse(info.quota.warning)
        invalid = Quota.parse({"rateLimits": {"primary": {"usedPercent": False}}}, {})
        self.assertEqual(invalid.windows[0].remaining, NA)
        self.assertTrue(Quota.parse({"ordinaryUsageAllowed": False}, {}).warning)

    def test_explicit_rejection_not_reported_as_missing_quota(self):
        peer = accounts.Server(self.a)
        peer._write = Mock()
        peer.responses.put({"id": 1, "error": {"code": 401, "message": "sensitive error text"}})
        with self.assertRaises(accounts.LoginExpired) as error:
            peer.optional("account/rateLimits/read", {})
        self.assertNotIn("sensitive", str(error.exception))

    def test_identity_changed_during_check(self):
        peer = accounts.Server(self.a)
        peer.call = Mock(side_effect=[{"account": {"type": "chatgpt"}, "userId": "A"},
                                      {"account": {"type": "chatgpt"}, "userId": "B"}])
        peer.optional = Mock(return_value={})
        with self.assertRaisesRegex(ValueError, "发生变化"):
            peer.identity()

    @patch("codex_history.accounts.spawn_cli")
    @patch("codex_history.accounts.find_cli", return_value=["codex.exe"])
    def test_cancel_timeout_and_recovery(self, cli, spawn):
        child = spawn.return_value
        child.poll.return_value = None
        child.wait.return_value = 0
        stop = threading.Event()
        stop.set()
        with accounts.cancellable_login(stop), self.assertRaisesRegex(ValueError, "已取消"):
            accounts.change_login(self.a, True)
        with self.assertRaisesRegex(ValueError, "超时"):
            accounts.change_login(self.b, True, timeout=0)
        self.assertEqual(child.terminate.call_count, 2)
        accounts.change_login(self.a, True)
        for call, profile in zip(spawn.call_args_list, [self.a, self.b, self.a]):
            self.assertEqual(call.kwargs["env"]["CODEX_HOME"], str(profile.home))
        self.assertEqual(os.environ["CODEX_HOME"], str(self.home))

    def test_removed_home_and_duplicate_login(self):
        self.reg.remove(self.b.key)
        self.assertEqual(self.reg.discover(), [self.b.home])
        with self.assertRaises(ValueError):
            self.reg.restore_profile("../invalid", "x")
        restored = self.reg.restore_profile(self.b.key, "乙恢复")
        self.assertEqual(restored.home, self.b.home)
        self.assertFalse(self.reg.discover())
        self.assertTrue(self.who.same_person(replace(self.who, workspace="X")))
        self.assertFalse(self.who.same_person(replace(self.who, user_id="B")))

    def test_verified_owner_requires_two_fields_and_unique_match(self):
        raw = self.fixtures()
        self.reg.annotate(self.key, author="手动来源")
        owners = {self.a.key: self.who}
        view = runtime.decorate(raw, self.reg, owners)
        self.assertEqual(view[self.key]["account"], "已核对 · 甲")
        owners[self.b.key] = self.who
        view = runtime.decorate(raw, self.reg, owners)
        self.assertEqual(view[self.key]["account"], "标注 · 手动来源")
        raw[self.key]["owner"] = (None, None)
        self.assertFalse(self.who.check_owner(raw[self.key]))
        with self.assertRaises(ValueError):
            self.who.check_owner(raw[self.dest])

    def test_background_checks_and_bad_profile_are_separate(self):
        self.fixtures()
        root, app = self.window()
        self.reg.select(self.b.key)
        with patch("codex_history.monitor.inspect_account",
                   side_effect=lambda p: self.who if p == self.a else Identity("")) as probe:
            app.check_all()
            settle(root, app)
        self.assertEqual(probe.call_count, 3)
        self.assertEqual(probe.call_args_list[0].args, (self.b,))
        self.assertEqual(len(app.checked), 3)
        self.assertIn("失效", app.alerts[self.b.key])
        self.assertEqual(app.registry.current, self.b)
        self.assertIn("已核对", app.data[self.key]["account"])
        app.record_status(self.b, None, ValueError())
        self.assertIn(NA, app.status_for(self.b))
        self.assertIn(self.key, app.data)


class Handoffs(Isolated):
    def test_local_review_modes_load_asynchronously(self):
        self.fixtures()
        self.insert([{"type": "userMessage", "content": [{"type": "text", "text": "请完成项目"}]},
                     {"type": "agentMessage", "text": "已完成项目"}])
        root, app = self.window()
        def buttons(widget):
            for w in widget.winfo_children():
                if isinstance(w, tk.Button):
                    yield w
                yield from buttons(w)
        def start(mode):
            choices = {w["text"]: w for w in buttons(root)}
            choices[mode].invoke()
            submit = choices["确认新建并打开"]
            def wait():
                if submit["state"] == "disabled":
                    root.after(10, wait)
                    return
                submit.invoke()
            root.after(10, wait)
        for mode, expected in [("最近 N 轮", "【你】"), ("本地交接摘要", "## 主要需求"),
                               ("全部可用文字", "answer A")]:
            root.after(5, start, mode)
            result = dialogs.review_handoff(app, app.data[self.key], str(self.project),
                                             self.b, self.who, "")
            self.assertIn(expected, result)
            self.assertIn("已完成项目", result)

    def test_complete_rounds_only(self):
        data = [("Codex", "开场"), ("你", "最早"), ("Codex", "回复"), ("你", "第二次"),
                ("Codex", "过程"), ("Codex", "完成"), ("你", "未回复")]
        last = continuity.last_rounds(data, 1)
        self.assertEqual(last, "【你】\n第二次\n\n【Codex】\n过程\n\n【Codex】\n完成")
        self.assertIn("最早", continuity.last_rounds(data, 2))
        with self.assertRaises(ValueError):
            continuity.last_rounds(data, 0)
        self.assertNotIn("隐藏", continuity.transcript(data + [("工具", "隐藏")]))

    def test_local_summary_uses_evidence(self):
        report = continuity.summarize([
            ("你", "完善历史。必须保留数据。查看 docs.md。"),
            ("Codex", "目前已完成登录。采用隔离目录。尚未完成打包。下一步测试。"),
            ("工具", "不可提交")], ["ui.py"])
        for title, _ in continuity.SECTIONS:
            self.assertIn("## " + title, report)
        self.assertIn("变更记录 · ui.py", report)
        self.assertIn("正文提及，修改情况待核对 · docs.md", report)
        self.assertNotIn("不可提交", report)
        self.assertNotIn("打包", report.split("## 已完成")[1].split("## 待办")[0])
        self.assertIn("待补充", continuity.summarize([]))

    def test_context_budgets_and_trimming(self):
        self.assertEqual(continuity.budget(1000), 700)
        for capacity in (None, 1000):
            text = "测试" * 20000 + "保留结尾"
            with self.assertRaises(ValueError):
                continuity.validate_text(text, capacity)
            summary = continuity.trim(text, capacity)
            self.assertTrue(summary.endswith("保留结尾"))
            continuity.validate_text(summary, capacity)
        with self.assertRaises(ValueError):
            continuity.validate_text("a" * (continuity.MAX_BYTES+1), 99999999)

    @patch("codex_history.accounts.Server")
    def test_changed_identity_expiry_and_context_stop_before_staging(self, server):
        cli = server.return_value.__enter__.return_value
        for actual in (replace(self.who, account_id="other"), replace(self.who, user_id="other"),
                       Identity(""), replace(self.who, capacity=2)):
            cli.identity.return_value = actual
            with self.assertRaises(ValueError):
                accounts.handoff(self.b, self.who, self.project, "reviewed")
        cli.call.assert_not_called()

    @patch("codex_history.accounts.Server")
    def test_stage_failure_has_recovery_id_without_automatic_retry(self, server):
        cli = server.return_value.__enter__.return_value
        cli.identity.return_value = self.who
        cli.call.side_effect = [{"thread": {"id": self.other}}, {}, ValueError("timeout")]
        with self.assertRaises(accounts.StagingError) as error:
            accounts.handoff(self.a, self.who, self.project, "reviewed")
        self.assertEqual(error.exception.ident, self.other)
        self.assertEqual(cli.call.call_count, 3)
        self.reg.link(self.dest, self.key)
        self.assertEqual(self.reg.related(self.dest), self.reg.related(self.key))
        self.assertEqual(self.reg.related(self.key), [(self.dest, self.key)])


class Library(Isolated):
    def test_inherited_home_keeps_managed_notes_links_and_lock_keys(self):
        self.fixtures()
        self.reg.annotate(self.key, star=True, note="important")
        self.reg.link(self.dest, self.key)
        self.reg.annotate(self.ident, note="different default thread")
        saved = self.reg.file.read_bytes()
        (self.temp / ".codex").mkdir()
        create_session(self.temp / ".codex", self.project, self.ident, "Default", "answer default")
        with patch.dict(os.environ, CODEX_HOME=str(self.a.home)), patch.object(Path, "home", return_value=self.temp):
            reg = Registry(self.reg.root)
            self.assertEqual(reg.current, reg.default)
            self.assertEqual(reg.default.home, self.temp / ".codex")
            self.assertEqual(reg.sources, (reg.default, self.a, self.b))
            self.assertEqual(reg.file.read_bytes(), saved)
            for sources in (reg.profiles.values(), reversed(tuple(reg.profiles.values()))):
                rows, warnings = storage.catalog(sources)
                self.assertFalse(warnings)
                self.assertEqual(set(rows), {self.ident, self.key, self.dest})
                view = runtime.decorate(rows, reg, {self.a.key: self.who})
                self.assertEqual(view[self.ident]["refs"]["note"], "different default thread")
                self.assertEqual(view[self.key]["profile"], self.a)
                self.assertTrue(view[self.key]["refs"]["star"])
                self.assertEqual(view[self.key]["refs"]["note"], "important")
                self.assertEqual(reg.related(self.key), [(self.dest, self.key)])
            lock = runtime.lock_path(self.a, self.ident)
            lock.parent.mkdir()
            lock.touch()
            with patch("codex_history.runtime.is_locked", return_value=True):
                self.assertEqual(runtime.scan(reg.profiles.values())[1], {self.key})
            reg.select(self.a.key)
            reg.rename(self.a.key, "updated")
            self.assertEqual(reg.current.name, "updated")
            reg.annotate(reg.current.row_key(self.ident), pin=True)
            reg.select("default")
        normal = Registry(self.reg.root, self.home)
        self.assertEqual(normal.current, normal.default)
        self.assertTrue(normal.notes[self.key]["pin"])
        self.assertEqual(normal.notes[self.ident]["note"], "different default thread")
        reg.remove(self.a.key)
        self.assertEqual(reg.current, reg.default)
        self.assertIn(reg.default, reg.sources)

    def test_managed_terminal_keeps_three_independent_accounts(self):
        from codex_history.fingerprints import Store
        home = self.temp / ".codex"
        home.mkdir()
        self.reg.select(self.b.key)
        with patch.dict(os.environ, CODEX_HOME=str(self.a.home), CODEX_SQLITE_HOME=str(self.a.home)), \
                patch.object(Path, "home", return_value=self.temp):
            self.reg = Registry(self.reg.root)
            default = self.reg.default
            self.assertEqual(storage.database_dir(default), home)
            self.assertEqual(len({Store.key(p) for p in self.reg.sources}), 3)
            root, app = self.window()
            self.assertEqual(app.executors, [default, self.a, self.b])
            self.assertEqual(app.active.get(), self.b.name)
            manager = dialogs.AccountManager(app)
            self.assertEqual(len(manager.tree.get_children()), 3)
            manager.close()
            with patch.object(accounts, "find_cli", return_value=["cli.exe"]), \
                    patch.object(accounts, "spawn_cli") as spawn:
                spawn.return_value.wait.return_value = 0
                accounts.change_login(default, False, confirmed_default=home.resolve())
                env = spawn.call_args.kwargs["env"]
                self.assertEqual(env["CODEX_HOME"], str(home))
                self.assertNotIn("CODEX_SQLITE_HOME", env)
                with patch.dict(os.environ, CODEX_HOME=str(self.b.home)), self.assertRaises(ValueError):
                    accounts.change_login(default, False, confirmed_default=home.resolve())
                spawn.assert_called_once()

    def test_custom_cli_directory_remains_default(self):
        self.assertEqual(Registry(self.reg.root).default.home, self.home)

    def test_overlapping_home_uses_one_account_for_checks_and_handoff(self):
        self.fixtures()
        self.reg = Registry(self.reg.root, self.b.home)
        root, app = self.window()
        self.assertEqual(app.executors, [self.a, self.b])
        self.assertEqual(app.active.get(), self.b.name)
        manager = dialogs.AccountManager(app)
        self.assertEqual(manager.selected, self.b)
        self.assertEqual(len(manager.tree.get_children()), 2)
        manager.close()
        with patch("codex_history.monitor.inspect_account", return_value=Identity("")) as check:
            app.check_all()
            settle(root, app)
            self.assertEqual([c.args[0] for c in check.call_args_list], [self.b, self.a])
        app.select_row(self.key)
        new_id = str(uuid4())
        identity = Identity("chatgpt", "B")
        with patch("codex_history.ui.inspect_account", return_value=identity), patch(
            "codex_history.ui.review_handoff", return_value="approved"
        ), patch("codex_history.ui.handoff", return_value=new_id) as handoff, patch(
            "codex_history.ui.new_console"
        ) as launch, patch("tkinter.messagebox.showerror", side_effect=AssertionError):
            app.take_over()
            settle(root, app)
            handoff.assert_called_once_with(self.b, identity, str(self.project), "approved")
            launch.assert_called_once_with(new_id, str(self.project), self.b.home)
            self.assertEqual(self.reg.links, {self.b.row_key(new_id): self.key})

    def corrupt_history(self, valid_first=False):
        self.fixtures()
        with closing(sqlite3.connect(self.a.home / "thread_history_1.sqlite")) as db:
            if not valid_first:
                db.execute("DELETE FROM thread_items")
            db.execute("INSERT INTO thread_items VALUES(?,?,?,?)",
                       (self.ident, "{", "userMessage", 1))
            db.commit()

    def rollout(self, *messages):
        path = self.a.home / "sessions" / f"rollout-test-{self.ident}.jsonl"
        path.parent.mkdir(exist_ok=True)
        events = [dict(type="session_meta", payload={"id": self.ident, "cwd": str(self.project)})]
        events.extend(dict(type="event_msg", payload={"type": kind, "message": body})
                      for kind, body in messages)
        path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf8")

    def test_unreadable_message_uses_rollout_in_preview_backup_and_export(self):
        self.corrupt_history()
        self.rollout(("user_message", "recovered text"), ("agent_message", "recovered reply"))
        rows, _ = storage.catalog([self.a])
        expected = [("你", "recovered text"), ("Codex", "recovered reply")]
        self.assertEqual(list(storage.preview(rows[self.key])), expected)
        out = self.temp / "recovered.json"
        archives.export_session(rows[self.key], out)
        self.assertEqual(json.loads(out.read_bytes())["messages"], list(map(list, expected)))
        target = self.temp / "recovered.zip"
        self.assertEqual(archives.backup(self.reg, rows, target), 1)
        restored = Registry(self.temp / "restored", self.home)
        self.assertEqual(archives.restore(restored, target), 1)
        imported, _ = storage.catalog(restored.profiles.values())
        self.assertEqual(list(storage.preview(next(iter(imported.values())))), expected)

    def test_partial_database_recovers_once_and_searches_cached_and_uncached(self):
        self.corrupt_history(valid_first=True)
        self.rollout(("agent_message", "answer A"), ("user_message", "recovered question"))
        rows, _ = storage.catalog([self.a])
        self.assertEqual(list(storage.preview(rows[self.key], require_complete=True)),
                         [("Codex", "answer A"), ("你", "recovered question")])
        cache = storage.TextCache()
        for index in (None, cache, cache):
            self.assertEqual(storage.search_catalog(rows, "recovered", index), ({self.key}, []))

    def test_incomplete_backup_preserves_previous_zip_and_good_messages(self):
        self.corrupt_history(valid_first=True)
        target = self.temp / "previous.zip"
        target.write_bytes(b"previous backup")
        for fallback in (None, [], [("user_message", "missing first answer")],
                         [("agent_message", "different"), ("user_message", "question")]):
            with self.subTest(fallback=fallback):
                if fallback is not None:
                    self.rollout(*fallback)
                rows, _ = storage.catalog([self.a])
                visible = list(storage.preview(rows[self.key]))
                self.assertEqual(visible[0], ("Codex", "answer A"))
                self.assertEqual(visible[1][0], "提示")
                with self.assertRaisesRegex(ValueError, "未覆盖"):
                    archives.backup(self.reg, rows, target)
                self.assertEqual(target.read_bytes(), b"previous backup")
                self.assertFalse(list(self.temp.glob("backup-*.tmp")))

    def test_damaged_only_is_distinct_from_intentionally_empty_session(self):
        self.corrupt_history()
        rows, _ = storage.catalog([self.a])
        target = self.temp / "test.zip"
        with self.assertRaises(ValueError):
            archives.backup(self.reg, rows, target)
        self.assertFalse(target.exists())
        with closing(sqlite3.connect(self.a.home / "thread_history_1.sqlite")) as db:
            db.execute("DELETE FROM thread_items")
            db.commit()
        self.assertEqual(archives.backup(self.reg, rows, target), 1)
        with ZipFile(target) as archive:
            self.assertEqual(json.loads(archive.read(f"history/{self.key}.json"))["messages"], [])

    def test_wrong_session_file_cannot_replace_a_damaged_message(self):
        self.corrupt_history()
        self.rollout(("user_message", "different thread"))
        rows, _ = storage.catalog([self.a])
        path = rows[self.key]["file"]
        contents = path.read_text("utf8").replace(self.ident, self.other)
        path.write_text(contents, encoding="utf8")
        self.assertEqual(list(storage.preview(rows[self.key]))[0][0], "提示")
        self.assertEqual(storage.search_catalog(rows, "different thread"), (set(), [self.a.name]))
        with self.assertRaisesRegex(ValueError, self.ident):
            archives.backup(self.reg, rows, self.temp / "test.zip")

    def test_quoted_credentials_and_bearer_tokens_in_context(self):
        for text in ('password="demo words, more; still private"', "password='demo words'",
                     r'password="demo \"escaped\" words"', "password='demo''s words'",
                     '--password "demo words"', 'token="Bearer demo-token"', "token=Bearer demo-token",
                     "Authorization: bEaReR demo-token", "api_key='demo words'",
                     '{"refresh_token": "Bearer demo-token", "field": 42}'):
            with self.subTest(text=text):
                value = redact("before " + text + " after")
                self.assertIn("〔凭据已隐藏〕", value)
                self.assertTrue(value.startswith("before ") and value.endswith(" after"))
                self.assertNotRegex(value, "demo|words|private|escaped")
                self.assertEqual(redact(value), value)
        self.assertEqual(redact('password="trimmed secret\nnext line'), '〔凭据已隐藏〕\nnext line')
        self.assertEqual(redact("token budget and password policy"), "token budget and password policy")

    def test_secrets_stay_out_of_archives_and_exports(self):
        rows = self.fixtures()
        self.insert([{"type": "agentMessage", "text": 'password="fake phrase42" token="Bearer hidden42"'},
                     {"type": "commandExecution", "command": "run --password='long command42'"}])
        self.reg.annotate(self.key, note="token=Bearer note42")
        target = self.temp / "masked.zip"
        archives.backup(self.reg, rows, target)
        with ZipFile(target) as archive:
            result = b"".join(archive.read(name) for name in archive.namelist()).decode("utf8")
        self.assertNotRegex(result, "phrase42|hidden42|command42|note42")
        self.assertIn("answer A", result)
        for ext in (".md", ".json", ".html"):
            out = self.temp / ("masked" + ext)
            archives.export_session(rows[self.key], out)
            self.assertNotRegex(out.read_text("utf8"), "phrase42|hidden42|command42")

    def test_skip_damaged_profile_preserve_other_and_original_entry(self):
        config = json.loads(self.reg.file.read_bytes())
        config["profiles"][0]["id"] = "bad/path"
        self.reg.file.write_text(json.dumps(config))
        recovered = Registry(self.reg.root, self.home, recover=True)
        self.assertEqual(recovered.profiles[self.b.key], self.b)
        self.assertEqual(len(recovered.unavailable), 1)
        recovered.select(self.b.key)
        self.assertIn(config["profiles"][0], json.loads(self.reg.file.read_bytes())["profiles"])

    def test_old_database_has_no_guessed_creator(self):
        with closing(sqlite3.connect(self.a.home / "state_2.sqlite")) as db:
            db.execute("CREATE TABLE threads(id, source, cwd, title, updated_at_ms)")
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?)",
                       (self.ident, "cli", str(self.project), "旧会话", 1111000))
            db.commit()
        raw, warnings = storage.catalog([self.a])
        self.assertFalse(warnings)
        self.assertEqual(raw[self.key]["owner"], (None, None))
        self.assertEqual(raw[self.key]["updated"], 1111)
        self.reg.annotate(self.key, author="我标记的账号")
        rows = runtime.decorate(raw, self.reg, {self.a.key: self.who})
        self.assertEqual(rows[self.key]["account"], "标注 · 我标记的账号")

    def test_registry_20_migration_is_lazy(self):
        cfg = json.loads(self.reg.file.read_bytes())
        for k in ("notes", "prefs", "projects"):
            cfg.pop(k)
        data = json.dumps(cfg).encode()
        self.reg.file.write_bytes(data)
        upgraded = Registry(self.reg.root, self.home)
        self.assertEqual(upgraded.file.read_bytes(), data)
        self.assertEqual(upgraded.profiles, self.reg.profiles)
        upgraded.preferences(dark=True)
        self.assertTrue(Registry(self.reg.root, self.home).prefs["dark"])
        self.reg.file.write_bytes(b"broken")
        fallback = Registry(self.reg.root, self.home, fallback=True)
        with self.assertRaises(ValueError):
            fallback.preferences(dark=False)
        self.assertEqual(self.reg.file.read_bytes(), b"broken")

    def test_cache_reuse_and_invalidation(self):
        rows = self.fixtures()
        cache = storage.TextCache()
        self.assertEqual(storage.search_catalog(rows, "answer", cache)[0], set(rows))
        with patch("codex_history.storage.read_db", side_effect=AssertionError):
            self.assertEqual(storage.search_catalog(rows, "ANSWER B", cache)[0], {self.dest})
        self.insert([{"type": "agentMessage", "text": "new entry " * 5000}])
        self.assertEqual(storage.search_catalog(rows, "new entry", cache)[0], {self.key})
        small = storage.TextCache(10)
        self.assertEqual(storage.search_catalog(rows, "answer", small)[0], set(rows))
        self.assertLessEqual(small.bytes, 10)

    def test_follow_new_rows_and_locks(self):
        root, app = self.window(True)
        app.scan_history()
        settle(root, app)
        self.assertFalse(app.data)
        self.fixtures()
        app.scan_history()
        settle(root, app)
        self.assertEqual(set(app.data), {self.key, self.dest})
        app.select_row(self.key)
        settle(root, app)
        self.assertIn("answer A", app.body.get("1.0", "end"))
        self.insert([{"type": "agentMessage", "text": "new entry"}])
        app.scan_history()
        settle(root, app)
        self.assertEqual(app.current, self.key)
        self.assertIn("new entry", app.body.get("1.0", "end"))

    @unittest.skipUnless(os.name == "nt", "Windows byte-range lock")
    def test_active_lock_and_stale_file(self):
        import msvcrt
        rows = self.fixtures()
        path = runtime.lock_path(self.a, self.ident)
        path.parent.mkdir()
        path.touch()
        self.assertFalse(runtime.is_locked(path))
        with path.open("rb+", buffering=0) as stream:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                active = runtime.scan([self.a])[1]
                self.assertIn(self.key, active)
                terminals = runtime.Terminals()
                terminals.external = active
                self.assertTrue(terminals.conflicts(self.project, rows))
                self.assertFalse(terminals.conflicts(self.home, rows))
            finally:
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        self.assertFalse(runtime.scan([self.a])[1])

    @patch("tkinter.messagebox.showwarning")
    @patch("tkinter.messagebox.askokcancel", return_value=False)
    def test_same_thread_blocked_and_project_conflict_requires_confirmation(self, agree, warning):
        self.fixtures()
        root, app = self.window()
        child = Mock()
        child.poll.return_value = None
        app.terminals.track(child, self.project, self.key)
        self.assertFalse(app.guard(self.project, self.key))
        warning.assert_called_once()
        self.assertFalse(app.guard(self.project, self.dest))
        agree.assert_called_once()
        child.poll.return_value = 0
        self.assertTrue(app.guard(self.project, self.key))

    @patch("codex_history.ui.new_console")
    @patch("tkinter.messagebox.askokcancel", return_value=True)
    @patch("codex_history.ui.inspect_account", return_value=Identity("chatgpt", "B"))
    def test_notes_filter_path_and_project_default(self, check, agree, launch):
        raw = self.fixtures()
        key = raw[self.key]["project"]
        self.reg.annotate(self.key, pin=True, tags="稳定", author="标记", note="待验证")
        self.reg.project(key, folder=str(self.home), default=self.b.key, alias="测试目录")
        self.reg.preferences(dark=True)
        root, app = self.window()
        app.select_row(self.key)
        root.update()
        app.toggle("star")
        root.update()
        app.change_scope("收藏会话")
        root.update()
        self.assertTrue(app.tree.exists(self.key))
        self.assertFalse(app.tree.exists(self.dest))
        self.assertEqual(app.data[self.key]["original"], str(self.project))
        self.assertIn("测试目录", app.data[self.key]["search"])
        self.assertIn("待验证", app.data[self.key]["search"])
        self.assertIn("稳定", app.data[self.key]["search"])
        self.assertEqual(app.body.cget("background"), "#15252f")
        app.new()
        settle(root, app)
        launch.assert_called_once_with(None, str(self.home), self.b.home)
        self.assertEqual(self.reg.active, "default")
        self.assertTrue(Registry(self.reg.root, self.home).notes[self.key]["star"])
        app.date.set("2026-10-01~2026-12-01")
        app.filter()
        self.assertFalse(app.tree.exists(self.key))
        self.assertTrue(runtime.filter_date("2026-11-01 11:00", app.date.get()))

    def test_markdown_and_tool_redaction(self):
        rows = self.fixtures()
        self.insert([{"type": "commandExecution", "command": "demo --password=private",
                      "status": "completed", "exitCode": 0},
                     {"type": "fileChange", "changes": [{"path": "fixed.py"}], "status": "completed"},
                     {"type": "fileChange", "changes": [{"path": "notdone.py"}], "status": "failed"},
                     {"type": "agentMessage", "text": "# heading\n**strong**\n~~~js\ncode\n~~~"}])
        images, tools, changes = details.inspect_items(rows[self.key])
        self.assertFalse(images)
        self.assertEqual(changes, ["fixed.py"])
        self.assertNotIn("private", "".join(tools))
        self.assertEqual(len(tools), 3)
        root, app = self.window()
        app.select_row(self.key)
        root.update()
        for tag in ("heading", "strong", "code"):
            self.assertTrue(app.body.tag_ranges(tag))

    def test_inline_image_and_remote_image_rejection(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow optional for source-only use")
        rows = self.fixtures()
        data = BytesIO()
        Image.new("RGB", (80, 40)).save(data, "PNG")
        url = "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()
        self.insert([{"type": "userMessage", "content": [{"type": "image", "url": url},
                                                        {"type": "image", "url": "https://example.org/x.png"}]}])
        images, _, _ = details.inspect_items(rows[self.key])
        self.assertEqual(images[0].thumbnail((40, 40)).size, (40, 20))
        with self.assertRaises(ValueError):
            images[1].thumbnail((40, 40))

    def test_local_export_escaping_and_redaction(self):
        rows = self.fixtures()
        self.insert([{"type": "agentMessage", "text": "<script>text</script> password=private"}])
        for suffix in (".md", ".json", ".html"):
            out = self.temp / ("sample" + suffix)
            archives.export_session(rows[self.key], out)
            value = out.read_text("utf8")
            self.assertIn("answer A", value)
            self.assertNotIn("private", value)
            if suffix == ".html":
                self.assertNotIn("<script>", value)

    def test_backup_restore_isolated_no_config_or_credential_files(self):
        rows = self.fixtures()
        self.reg.preferences(dark=True, refresh=120)
        self.reg.link(self.dest, self.key)
        self.reg.annotate(self.key, star=True, tags="可复查")
        self.reg.project(rows[self.key]["project"], alias="手动项目")
        (self.a.home / "auth.json").write_text("SYNTHETIC_NO_SECRET")
        target = self.temp / "archive.zip"
        self.assertEqual(archives.backup(self.reg, rows, target), 2)
        with ZipFile(target) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(set(z.namelist()), {"index.json", f"history/{self.key}.json",
                                                  f"history/{self.dest}.json"})
            data = b"".join(z.read(name) for name in z.namelist())
            self.assertNotIn(b"SYNTHETIC_NO_SECRET", data)
            self.assertNotIn(b"forced_login_method", data)
        restored = Registry(self.temp / "restored", self.home)
        self.assertEqual(archives.restore(restored, target), 2)
        self.assertTrue(restored.prefs["dark"])
        self.assertEqual(len(restored.links), 1)
        self.assertEqual(restored.active, "default")
        imported = storage.catalog(restored.profiles.values())[0]
        self.assertEqual(len(imported), 2)
        for r in imported.values():
            self.assertFalse(r["profile"].runnable)
        hits, _ = storage.search_catalog(imported, "answer A")
        self.assertEqual(len(hits), 1)
        key = hits.pop()
        self.assertTrue(restored.notes[key]["star"])
        self.assertEqual(restored.notes[key]["tags"], "可复查")
        self.assertEqual(len(restored.related(key)), 1)
        self.assertEqual(list(storage.preview(rows[self.key])), list(storage.preview(imported[key])))

    def test_restore_rejects_unexpected_paths_and_keeps_existing_config(self):
        raw = self.reg.file.read_bytes()
        target = self.temp / "backup.zip"
        archives.backup(self.reg, self.fixtures(), target)
        with ZipFile(target, "a") as bad:
            bad.writestr("../outside.txt", b"bad")
        with self.assertRaises(ValueError):
            archives.restore(self.reg, target)
        self.assertFalse((self.temp / "outside.txt").exists())
        self.assertEqual(self.reg.file.read_bytes(), raw)

    def test_tampered_archive_does_not_hide_healthy_sources(self):
        rows = self.fixtures()
        target = self.temp / "export.zip"
        archives.backup(self.reg, rows, target)
        archives.restore(self.reg, target, False)
        archive = next(p for p in self.reg.profiles.values() if p.kind == "archive")
        (archive.home / "index.json").write_text("{}bad")
        data, warnings = storage.catalog(self.reg.profiles.values())
        self.assertTrue(set(rows).issubset(data))
        self.assertTrue(any(archive.name in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
