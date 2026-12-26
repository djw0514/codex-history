"""Interaction tests for the Windows two-line list. No live account calls."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from codex_history import panels
from test_v21 import Isolated


class DesktopTests(Isolated):
    def test_manual_fingerprint_works_with_daily_off(self):
        self.fixtures()
        root, app = self.window()
        app.manage()
        root.update()
        manager = app.manager
        profile = manager.selected
        self.assertTrue(manager.daily.get())
        manager.daily_btn.invoke()
        self.assertFalse(app.fingerprint_store.status(profile).enabled)
        with patch.object(app, "start_fingerprint") as start:
            manager.fingerprint_btn.invoke()
            start.assert_called_once_with(profile)
        manager.close()

    def test_keyboard_and_group_navigation(self):
        self.fixtures()
        root, app = self.window()
        tree = app.tree
        tree.selection_set("project:0")
        tree._key(SimpleNamespace(keysym="Right"))
        first, second = tree.get_children("project:0")
        self.assertEqual(app.current, first)
        tree._key(SimpleNamespace(keysym="Down"))
        self.assertEqual(app.current, second)
        tree._key(SimpleNamespace(keysym="Left"))
        self.assertIsNone(app.current)
        tree._key(SimpleNamespace(keysym="Left"))
        self.assertNotIn(first, tree.visible)
        tree.selection_set(first)
        self.assertIn(first, tree.visible)
        self.assertEqual(app.current, first)
        self.assertTrue(app.focus_record())

    def test_preview_source_actions_and_empty_states(self):
        self.fixtures()
        self.reg.link(self.dest, self.key)
        root, app = self.window()
        self.assertEqual(app.welcome.winfo_manager(), "pack")
        self.assertFalse(app.reader.winfo_manager())
        app.tree.selection_set(self.dest)
        root.update()
        self.assertEqual(app.origin.winfo_manager(), "pack")
        self.assertIn(self.other, app.details.tip)
        self.assertEqual(app.reader.winfo_manager(), "pack")
        with patch.object(root, "clipboard_clear") as clear, patch.object(root, "clipboard_append") as copy:
            app.copy_id(self.other)
            clear.assert_called_once()
            copy.assert_called_once_with(self.other)
        panels.thread_info(app)
        for win in root.winfo_children():
            if win.winfo_class() == "Toplevel":
                win.destroy()
        app.term.set("no-match-495")
        app.filter()
        self.assertFalse(app.current)
        self.assertIn("没有匹配", app.blank_title["text"])
        app.blank_action.invoke()
        self.assertTrue(app.tree.exists(self.dest))

    def test_filters_theme_and_actions_survive_rebuild(self):
        self.fixtures()
        root, app = self.window()
        app.tree.selection_set(self.key)
        app.star.invoke()
        app.pin.invoke()
        self.assertTrue(app.star.selected and app.pin.selected)
        app.toggle_group()
        self.assertFalse(app.grouped.get())
        self.assertEqual(app.tree.parent(self.key), "")
        app.theme_toggle.invoke()
        self.assertTrue(app.dark and app.star.dark and app.tree.dark)
        self.assertEqual(app.current, self.key)
        self.assertEqual(app.body.get("1.0", "end").strip().splitlines()[-1], "answer A")
        self.assertTrue(self.reg.prefs["dark"])
        app.toggle_search()
        self.assertTrue(app.deep.get() and app.fulltext.selected)
        app.reset()
        self.assertFalse(app.fulltext.selected)
        app.theme_toggle.invoke()
        self.assertFalse(app.dark)
        self.assertTrue(app.star.selected)
        self.assertTrue(app.pin.selected)

    def test_large_list_renders_only_viewport(self):
        raw = self.fixtures()
        root, app = self.window()
        ids = [str(uuid4()) for _ in range(3000)]
        rows = {key: dict(raw[self.key], id=key, title=("项目" * 150 + str(i)))
                for i, key in enumerate(ids)}
        app.apply_catalog((rows, []))
        app.tree._resize()
        root.update()
        self.assertEqual(len(app.tree.get_children("project:0")), len(ids))
        self.assertLess(len(app.tree.find_all()), 100)
        app.tree.selection_set(ids[-1])
        self.assertEqual(app.current, ids[-1])
        self.assertEqual(app.tree.visible[-1], ids[-1])
        app.tree._key(SimpleNamespace(keysym="Home"))
        self.assertEqual(app.tree.selection(), ("project:0",))
