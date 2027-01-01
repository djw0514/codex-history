"""Local Codex history viewer and multi-account terminal launcher."""

import ctypes
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from .accounts import handoff, inspect_account, StagingError
from . import __version__, panels
from .runtime import Terminals, decorate, filter_date, is_locked, lock_path, project_key
from .monitor import Monitor
from .locations import check_transfers
from .theme import markdown, LINE, MUTED, SOFT, style_color
from .widgets import Action, NavItem, ICONS, logo, divider, hint, icon_button, Scrollbar, folder_icon
from .session_list import SessionList
from .storage import TextCache
from .dialogs import BG, FG, SUB, KEY, FONT, AccountManager, button, model_label, review_handoff
from .profiles import Registry
from .storage import KINDS, catalog, preview, search_catalog
from .terminal import new_console, resume_command

ALL = "全部创建者"


class Browser(Monitor):
    def __init__(self, root, registry=None, *, live=False):
        self.live = live
        self.view_id = 0
        self.last_active = set()
        self.render_timer = None
        self.jump_key = self.restore_scroll = None
        self._timer = None
        self.warnings, self.warning, self.cache = [], '', None
        self.root = root
        self.registry = registry or Registry()
        self.init_fingerprints()
        self.identities, self.checked, self.alerts, self.epochs = {}, {}, {}, {}
        self.manager = None
        self.clock_timer = None
        self.scanning = self.batch_checks = False
        self.stamp = None
        self.generation = 0
        self.terminals = Terminals()
        self.sandbox_checks = {}
        self.sandbox_states = {}
        self.sandbox_due = self.sandbox_epoch = 0
        self.index = TextCache()
        self.raw_rows = {}
        self.catalog_ready = False
        self.dark = self.registry.prefs["dark"]
        self.data, self.current, self.pending = {}, None, None
        self.busy = False
        self.jobs = queue.Queue()
        self._workers = 0
        self.search_id = 0
        self.search_running = False
        self.search_pending = None
        self.grouped = tk.BooleanVar(value=True)
        self.deep = tk.BooleanVar()
        self.term = tk.StringVar()
        root.title(f"Codex History {__version__}")
        root.configure(bg="white")
        w, h = root.winfo_screenwidth(), root.winfo_screenheight()
        self.scale = max(1, root.winfo_fpixels("1i") / 96)
        px = self.px
        width, height = min(w-40, px(1440)), min(h-90, px(880))
        root.geometry(f"{width}x{height}")
        root.minsize(min(w-40, px(1010)), min(h-90, px(570)))
        ttk.Style(root).theme_use("clam")
        root.option_add("*TCombobox*Listbox.font", (FONT, 10))
        self._toolbar()
        divider(root)
        self._footer()
        split = tk.PanedWindow(root, orient="horizontal", sashwidth=3, sashrelief="flat",
                               bg=LINE, bd=0, opaqueresize=True)
        split.pack(fill="both", expand=True)
        sidebar = tk.Frame(split, bg=BG)
        left = tk.Frame(split, bg="white")
        right = tk.Frame(split, bg="white")
        side = min(px(228), round(width*.198))
        center = max(px(333), round(width*.30))
        split.add(sidebar, minsize=px(165), width=side, stretch="never")
        split.add(left, minsize=px(315), width=center, stretch="always")
        split.add(right, minsize=px(378), width=max(px(378), width-side-center-6), stretch="always")
        self._sidebar(sidebar)
        self._list(left)
        self._preview(right)
        self.update_profiles()
        if self.live:
            self.refresh_rows()
            self.status.config(text="正在读取本地目录…")
        else:
            self.reload()
        root.bind("<Destroy>", self._cleanup, add="+")
        root.bind("<Escape>", lambda _: self.reset())
        root.bind("<Control-f>", self.focus_search)
        root.bind("<F5>", lambda _: self.reload())
        self.reconfigure()

    def px(self, value):
        return round(self.scale * value)

    def focus_search(self, *_):
        self.entry.focus_set()
        self.entry.selection_range(0, "end")
        return "break"

    def _toolbar(self):
        px = self.px
        top = tk.Frame(self.root, bg="white")
        top.pack(fill="x", padx=px(20), pady=px(14))
        self.brand = logo(self.root)
        self.folder_image = folder_icon(self.root)
        tk.Label(top, image=self.brand, bg="white", bd=0).pack(side="left")
        tk.Label(top, text="Codex History", font=("Segoe UI", 15, "bold"), fg=FG,
                 bg="white").pack(side="left", padx=(px(10), px(22)))
        divider(top, "left", pady=px(6))
        self.active = ttk.Combobox(top, font=(FONT, 10, "bold"), state="readonly",
                                   style="Bar.TCombobox", width=12)
        self.active.pack(side="left", padx=(px(18), px(10)))
        self.active.bind("<<ComboboxSelected>>", self.switch)
        button(top, "＋  新会话", self.new, True).pack(side="right")
        icon_button(top, "\ue713", "设置与数据", self.settings, False).pack(
            side="right", padx=(2, px(12)))
        self.theme_toggle = icon_button(top, "\ue708", "切换深色模式", self.switch_theme, False)
        self.theme_toggle.pack(side="right")
        Action(top, "账号管理", self.manage, "quiet").pack(side="right", padx=px(4))
        self.account_state = hint(tk.Label(top, font=(FONT, 9), fg=SUB, bg="white",
                                           anchor="w", width=1), "")
        self.check_btn = icon_button(top, "\ue72c", "检查当前账号的登录状态和额度", self.check)
        self.check_btn.pack(side="left", padx=(0, px(5)))
        self.account_state.pack(side="left", expand=True, fill="x")

    def _footer(self):
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(side="bottom", fill="x")
        divider(self.root, "bottom")
        self.stats = tk.Label(footer, bg=BG, fg=SUB, font=(FONT, 9))
        self.stats.pack(side="left", padx=self.px(16), pady=self.px(5))
        divider(footer, "left", pady=7)
        self.status = tk.Label(footer, font=(FONT, 9), fg=SUB, bg=BG, anchor="w", width=1)
        self.status.pack(side="left", fill="x", expand=True, padx=self.px(14))
        tk.Label(footer, text=f"Codex History   {__version__}", font=("Segoe UI", 9),
                 fg=MUTED, bg=BG).pack(side="right", padx=self.px(16))

    def switch_theme(self):
        if self.save(lambda: self.registry.preferences(dark=not self.dark)):
            self.reconfigure()

    def settings(self):
        if not self.busy:
            panels.settings(self)

    def _sidebar(self, frame):
        px = self.px
        pad = px(14)
        quick = tk.Frame(frame, bg=BG)
        quick.pack(fill="x", padx=px(10), pady=px(14))
        self.scope = tk.StringVar(value="全部项目")
        self.nav_items = []
        for name, mark in (("全部项目", "\ue80a"), ("最近使用", "\ue81c"), ("收藏会话", "\ue734")):
            nav = NavItem(quick, mark, name, self.change_scope)
            nav.pack(fill="x", pady=1)
            self.nav_items.append(nav)
        divider(frame, padx=pad)
        self.source, self.acct, self.project = [
            ttk.Combobox(frame, font=(FONT, 9), state="readonly", width=9) for _ in range(3)]
        self.retained = button(frame, "恢复账号", self.manage)
        self.old_terminals = button(frame, "旧终端需重开", self.explain_old_terminals)
        for control in (self.acct, self.source):
            control.pack(side="bottom", fill="x", padx=pad, pady=(0, px(11)))
            control.bind("<<ComboboxSelected>>", self.filter)
        tk.Label(frame, text="账号筛选", bg=BG, fg=SUB, font=(FONT, 9, "bold")).pack(
            side="bottom", anchor="w", padx=pad, pady=px(8))
        divider(frame, "bottom", padx=pad)
        title = tk.Frame(frame, bg=BG)
        title.pack(fill="x", padx=pad, pady=(px(12), px(5)))
        tk.Label(title, text="项目目录", bg=BG, fg=SUB, font=(FONT, 9, "bold")).pack(side="left")
        icon_button(title, "\ue713", "项目设置 · 名称、路径和默认账号",
                    lambda: panels.edit_project(self)).pack(side="right")
        self.project.pack(fill="x", padx=pad, pady=(0, px(6)))
        self.project.bind("<<ComboboxSelected>>", self.project_selected)
        area = tk.Frame(frame, bg=BG)
        area.pack(fill="both", expand=True, padx=(px(10), 2), pady=(0, px(8)))
        self.nav = ttk.Treeview(area, style="Nav.Treeview", show="tree", height=2, selectmode="browse")
        self.nav.column("#0", width=px(120), minwidth=50)
        scroll = Scrollbar(area, command=self.nav.yview, style="Nav.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        self.nav.configure(yscrollcommand=scroll.set)
        self.nav.pack(fill="both", expand=True)
        self.nav.bind("<<TreeviewSelect>>", self.choose_project)

    def project_selected(self, *_):
        self.nav.selection_remove(*self.nav.selection())
        self.filter()

    def choose_project(self, *_):
        rows = self.nav.selection()
        if rows and rows[0].startswith("dir:"):
            self.project.current(int(rows[0][4:]))
            self.filter()

    def change_scope(self, scope):
        self.scope.set(scope)
        self.project.current(0)
        self.nav.selection_remove(*self.nav.selection())
        self.filter()

    def _list(self, left):
        px = self.px
        pad = px(16)
        line = tk.Frame(left, bg="white")
        line.pack(fill="x", padx=pad, pady=(px(14), px(10)))
        self.list_name = tk.Label(line, text="会话列表", font=(FONT, 13, "bold"), fg=FG, bg="white")
        self.list_name.pack(side="left")
        self.matches = tk.Label(line, text="", font=("Segoe UI", 10, "bold"), fg=KEY, bg="white")
        self.matches.pack(side="left", padx=px(6))
        icon_button(line, "\ue72c", "刷新历史  F5", self.reload).pack(side="right")
        Action(line, "重置", self.reset, "quiet", small=True, tip="重置所有筛选  Esc").pack(side="right")
        search = tk.Frame(left, bg=BG, highlightbackground=LINE, highlightthickness=1)
        search.pack(fill="x", padx=pad)
        tk.Label(search, font=(ICONS, 11), fg=MUTED, bg=BG, text="\ue721").pack(
            side="left", padx=(px(9), px(6)))
        self.fulltext = Action(search, "全文", self.toggle_search, "quiet", small=True, tip="同时搜索对话正文")
        self.fulltext.pack(side="right", padx=2, pady=2)
        divider(search, "right", pady=px(8))
        self.entry = tk.Entry(search, textvariable=self.term, font=(FONT, 10), fg=FG, bg=BG,
                              bd=0, highlightthickness=0, width=5, relief="flat")
        self.entry.surface = BG
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self.placeholder = tk.Label(self.entry, font=(FONT, 9), fg=MUTED, bg=BG,
                                    text="搜索标题、标签…   Ctrl+F", anchor="w", padx=0)
        self.placeholder.bind("<Button-1>", self.focus_search)
        self.entry.bind("<FocusIn>", lambda _: self._placeholder(True))
        self.entry.bind("<FocusOut>", lambda _: self._placeholder(False))
        self.term.trace_add("write", self.schedule)
        self.entry.bind("<Return>", self.filter)
        self._placeholder(False)
        filters = tk.Frame(left, bg="white")
        filters.pack(fill="x", padx=pad, pady=px(10))
        self.kind = ttk.Combobox(filters, font=(FONT, 9), state="readonly", width=8, values=KINDS)
        self.date = ttk.Combobox(filters, font=(FONT, 9), width=10,
                                 values=("全部日期", "今天", "近 7 天", "近 30 天"))
        hint(self.date, "按日期筛选。也可输入 2026-12-01 或起止日期，用 ~ 分隔后回车。")
        self.by_group = Action(filters, "分组", self.toggle_group, "quiet", small=True,
                               tip="按项目分组或按更新时间平铺")
        self.by_group.pack(side="right")
        for ctrl in (self.kind, self.date):
            ctrl.current(0)
            ctrl.pack(side="left", padx=(0, px(6)), fill="x", expand=True)
            ctrl.bind("<<ComboboxSelected>>", self.filter)
            ctrl.bind("<Return>", self.filter)
        divider(left)
        self.tree = SessionList(left, self)
        scroll = Scrollbar(left, command=self.tree.scroll)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)

    def _placeholder(self, focused):
        if self.term.get() or focused:
            self.placeholder.place_forget()
        else:
            self.placeholder.place(x=0, y=0, relwidth=1, relheight=1)
        self.entry.master.config(highlightbackground=style_color(KEY if focused else LINE, self.dark),
                                 highlightcolor=style_color(KEY, self.dark))

    def toggle_search(self):
        self.deep.set(not self.deep.get())
        self.filter()

    def toggle_group(self):
        self.grouped.set(not self.grouped.get())
        self.filter()

    def _preview(self, right):
        px = self.px
        pad = px(22)
        self.welcome = tk.Frame(right, bg="white")
        hero = tk.Frame(self.welcome, bg="white")
        hero.place(relx=.5, rely=.46, anchor="center", relwidth=.95)
        self.blank_glyph = tk.Label(hero, text="\ue8f2", bg="white", fg=KEY, font=(ICONS, 34))
        self.blank_glyph.pack(pady=px(16))
        self.blank_title = tk.Label(hero, bg="white", fg=FG, font=(FONT, 15, "bold"))
        self.blank_title.pack()
        self.blank_desc = tk.Label(hero, bg="white", fg=SUB, font=(FONT, 10), justify="center",
                                   wraplength=px(325))
        self.blank_desc.pack(pady=(px(10), px(18)))
        bar = tk.Frame(hero, bg="white")
        bar.pack()
        self.blank_action = Action(bar, "查找会话", self.focus_search)
        self.blank_action.pack(side="left", padx=4)
        button(bar, "＋  新会话", self.new, True).pack(side="left", padx=4)
        self.reader = tk.Frame(right, bg="white")
        title = tk.Frame(self.reader, bg="white")
        title.pack(fill="x", padx=(pad, px(14)), pady=(px(16), px(4)))
        self.overflow = icon_button(title, "\ue712", "更多操作", self.thread_menu)
        self.overflow.pack(side="right")
        self.pin = icon_button(title, "\ue718", "置顶会话", lambda: self.toggle("pin"))
        self.pin.pack(side="right", padx=3)
        self.star = icon_button(title, "\ue734", "收藏会话", lambda: self.toggle("star"))
        self.star.pack(side="right")
        self.head = hint(tk.Label(title, font=(FONT, 14, "bold"), anchor="w", fg=FG,
                                  bg="white", width=1), "")
        self.head.pack(side="left", expand=True, fill="x")
        self.details = hint(tk.Label(self.reader, bg="white", font=(FONT, 9), fg=SUB,
                                     justify="left", anchor="w", width=1), "")
        self.details.pack(fill="x", padx=pad, pady=(1, px(10)))
        row = tk.Frame(self.reader, bg="white")
        row.pack(fill="x", padx=(pad, px(14)), pady=(0, px(12)))
        self.export = Action(row, "导出", lambda: panels.export(self), "quiet", small=True)
        self.export.pack(side="right")
        self.more = Action(row, "附件与工具", lambda: panels.inspect_dialog(self), "quiet", small=True)
        self.more.pack(side="right")
        self.note = Action(row, "标签备注", lambda: panels.edit_thread(self), "quiet", small=True)
        self.note.pack(side="right")
        tk.Label(row, image=self.folder_image, bg="white", fg=SUB).pack(side="left")
        self.metadata = hint(tk.Label(row, bg="white", fg=SUB, font=(FONT, 9), anchor="w", width=1), "")
        self.metadata.pack(side="left", fill="x", expand=True, padx=px(5))
        divider(self.reader)
        buttons = tk.Frame(self.reader, bg="white")
        buttons.pack(side="bottom", fill="x", padx=px(16), pady=px(14))
        self.take = button(buttons, "接手项目", self.take_over, True)
        self.take.pack(side="right")
        self.launch = button(buttons, "继续原会话", self.resume)
        self.launch.pack(side="right", padx=px(8))
        self.target = hint(tk.Label(buttons, bg="white", fg=SUB, anchor="w", font=(FONT, 9), width=1), "")
        self.target.pack(side="left", fill="x", expand=True)
        divider(self.reader, "bottom")
        foot = tk.Frame(self.reader, bg="white")
        foot.pack(side="bottom", fill="x", padx=px(12), pady=(0, px(4)))
        self.down = icon_button(foot, "\ue74b", "跳至会话末尾", lambda: self.body.yview_moveto(1))
        self.down.pack(side="right")
        self.origin = Action(foot, "关联会话", lambda: panels.relations(self), "link", small=True)
        self.conversation_count = tk.Label(foot, bg="white", fg=MUTED, font=(FONT, 9))
        self.conversation_count.pack(side="left", padx=px(10))
        box = tk.Frame(self.reader, bg="white")
        box.pack(fill="both", expand=True)
        self.avatars = {name: logo(box, 23, name == "你") for name in ("你", "Codex")}
        self.body = tk.Text(box, bg="white", fg=FG, font=(FONT, 11), wrap="char",
                            exportselection=False, width=2, height=2, padx=pad, pady=px(12),
                            spacing1=2, spacing2=px(5), spacing3=2, bd=0, highlightthickness=0,
                            relief="flat", state="disabled")
        scroll = Scrollbar(box, command=self.body.yview)
        self.body.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.body.pack(fill="both", expand=True)

    def thread_menu(self):
        if not self.current:
            return
        row = self.data[self.current]
        c = lambda value: style_color(value, self.dark)
        menu = tk.Menu(self.root, tearoff=False, font=(FONT, 10), bg=c("white"), fg=c(FG),
                       activebackground=c(SOFT), activeforeground=c(KEY), bd=0)
        menu.add_command(label="会话详情", command=lambda: panels.thread_info(self))
        menu.add_command(label="项目设置", command=lambda: panels.edit_project(self))
        menu.add_command(label="关联会话", command=lambda: panels.relations(self),
                         state="normal" if self.registry.related(self.current) else "disabled")
        menu.add_separator()
        menu.add_command(label="复制会话 ID", command=lambda: self.copy_id(row["id"]))
        menu.add_command(label="复制恢复命令", command=self.copy_cmd, state=self.launch.cget("state"))
        menu.add_command(label="跳至末尾", command=lambda: self.body.yview_moveto(1))
        menu.update_idletasks()
        try:
            menu.tk_popup(self.overflow.winfo_rootx()+self.overflow.winfo_width()-menu.winfo_reqwidth(),
                          self.overflow.winfo_rooty()+self.overflow.winfo_height())
        finally:
            menu.grab_release()
            menu.destroy()

    def copy_id(self, ident):
        self.root.clipboard_clear()
        self.root.clipboard_append(ident)
        self.status.config(text="已复制会话 ID")

    def empty(self, title, note, glyph="\ue8f2", action="查找会话", command=None):
        self.reader.pack_forget()
        self.welcome.pack(fill="both", expand=True)
        self.blank_glyph.config(text=glyph)
        self.blank_title.config(text=title[:36], wraplength=self.px(335))
        self.blank_desc.config(text=note[:180])
        self.blank_action.config(text=action, command=command or self.focus_search)
        self.blank_action.repaint(self.dark)

    def _cleanup(self, event):
        if event.widget == self.root:
            for probe in self.probes.values():
                probe.stop()
            for timer in (self._timer, self.pending, self.clock_timer, self.render_timer):
                if timer:
                    self.root.after_cancel(timer)

    def background(self, work, done):
        # Never call Tk from the CLI or search threads, even while the root is closing.
        def run():
            try:
                self.jobs.put((done, work(), None))
            except Exception as exc:
                self.jobs.put((done, None, exc))

        self._workers += 1
        if not self._timer:
            self._timer = self.root.after(45, self._collect)
        threading.Thread(target=run, daemon=True).start()

    def _collect(self):
        self._timer = None
        try:
            while not self.jobs.empty():
                callback, result, error = self.jobs.get_nowait()
                self._workers -= 1
                callback(result, error)
        finally:
            if self._workers and not self._timer and self.root.winfo_exists():
                self._timer = self.root.after(45, self._collect)

    def status_for(self, profile):
        identity = self.identities.get(profile.key)
        if not identity:
            return self.alerts.get(profile.key, "未检查")
        if not identity.method:
            return identity.label
        note = self.alerts.get(profile.key) or (identity.quota.short if identity.method == "chatgpt" else "")
        return "  ·  ".join(filter(None, [identity.label, note]))

    def update_profiles(self):
        self.executors = [p for p in self.registry.sources if p.runnable]
        self.active["values"] = [p.name for p in self.executors]
        p = self.registry.current
        self.active.current(self.executors.index(p))
        identity = self.identities.get(p.key)
        state = self.status_for(p)
        detail = state + "    " + self.checked.get(p.key, "")
        if identity and identity.method == "chatgpt":
            state = "   ·   ".join(filter(None, ("已登录", identity.plan,
                                   self.alerts.get(p.key) or identity.quota.short)))
        self.account_state.config(text=state)
        self.account_state.tip = detail
        self.check_btn.tip = "检查当前账号的登录状态和额度\n" + detail
        self.target.config(text="接手账号   " + p.name)
        self.target.tip = "接手使用  " + p.name

    def switch(self, *_):
        selected = self.active.current()
        try:
            if not self.busy and selected >= 0:
                self.registry.select(self.executors[selected].key)
        except (OSError, ValueError) as exc:
            messagebox.showerror("未能切换", str(exc), parent=self.root)
        self.update_profiles()
        if (self.live or self.registry.current.managed) and not self.busy:
            self.probe(self.registry.current)

    def probe(self, p):
        epoch = self.invalidate(p.key)
        def done(identity, error):
            if self.epochs.get(p.key) == epoch and p.key in self.registry.profiles:
                self.record_status(p, identity, error)
                if not self.busy:
                    self.update_profiles()
        self.background(lambda: inspect_account(p), done)

    def manage(self):
        if not self.busy:
            AccountManager(self)

    def task(self, label, work, success, failure=None):
        if self.busy:
            return
        self.busy = True
        self.active.config(state="disabled")
        self.account_state.config(text=label)

        def finish(value, error):
            self.busy = False
            self.active.config(state="readonly")
            self.update_profiles()
            try:
                if error and failure:
                    failure(error)
                    return
                if error:
                    raise error
                success(value)
            except Exception as exc:
                messagebox.showerror("操作未完成", str(exc), parent=self.root)

        self.background(work, finish)

    def check(self, profile=None, action=None, folder=None):
        if self.busy:
            return
        if self.registry.read_only:
            messagebox.showwarning("只读模式", "请修复账号登记文件后重新打开。", parent=self.root)
            return
        profile = profile or self.registry.current
        self.invalidate(profile.key)
        previous = self.identities.get(profile.key)

        def checked(identity):
            self.record_status(profile, identity)
            self.update_profiles()
            if action:
                identity.require_login(profile)
                check_transfers(profile.home)
                if previous and previous.method and previous != identity:
                    raise ValueError("账号身份或工作区发生变化，请重新核对后再操作。")
                if identity.quota.warning and not messagebox.askokcancel(
                        "额度提醒", identity.quota.warning + "。仍用当前账号继续吗？",
                        parent=self.root, default="cancel"):
                    return
                action(identity)

        def failed(error):
            self.record_status(profile, None, error)
            self.update_profiles()
            messagebox.showerror("登录检查失败", str(error), parent=self.root)

        inspect = (lambda: inspect_account(profile, folder)) if folder else (lambda: inspect_account(profile))
        self.task(f"正在检查 {profile.name}…", inspect, checked, failed)

    @staticmethod
    def options(control, items):
        old = control.get()
        control["values"] = items
        control.current(items.index(old) if old in items else 0)

    def save(self, operation):
        if self.busy:
            return False
        try:
            operation()
            return True
        except (ValueError, OSError) as error:
            messagebox.showerror("未能保存", str(error), parent=self.root)
            return False

    def toggle(self, name):
        key = self.current
        if key:
            value = not self.data[key]["refs"].get(name)
            if self.save(lambda: self.registry.annotate(key, **{name: value})):
                self.refresh_rows()

    def focus_record(self):
        selection = self.tree.selection()
        if selection:
            key = selection[0]
            if key in self.data:
                return self.data[key]
            if key in self.group_dirs:
                return self.data.get(self.tree.get_children(key)[0])
        index = self.project.current()
        if index > 0:
            project = list(self.projects)[index-1]
            return next((r for r in self.data.values() if r["project"] == project), None)

    def refresh_running(self):
        active = self.terminals.active()
        if active != self.last_active:
            self.last_active = active
            self.tree.request_paint()

    def reload(self, focus=None):
        self.generation += 1
        version = self.generation
        profiles = self.registry.sources

        def done(value, error):
            if version != self.generation:
                return
            if error:
                self.status.config(text="载入失败，保留已有列表。请检查目录后刷新。")
                return
            self.apply_catalog(value)
            if focus in self.data:
                self.select_row(focus)

        if self.live:
            self.status.config(text="正在载入本机历史…")
            self.background(lambda: catalog(profiles), done)
        else:
            done(catalog(profiles), None)

    def apply_catalog(self, result):
        self.catalog_ready = True
        self.raw_rows, self.warnings = result
        if self.registry.unavailable:
            self.warnings = [f"{len(self.registry.unavailable)} 个来源的登记异常，原条目已保留", *self.warnings]
        self.warning = "　".join(self.warnings)
        self.cache = None
        self.refresh_rows()

    def refresh_rows(self):
        self.data = decorate(self.raw_rows, self.registry, self.identities)
        self.options(self.acct, [ALL, *sorted({r["account"] for r in self.data.values()})])
        self.sources = self.registry.sources
        self.options(self.source, ["全部来源", *("来源 · " + p.name for p in self.sources)])
        self.projects = {}
        labels = ["全部项目"]
        self.nav.delete(*self.nav.get_children())
        parents = {}
        for r in self.data.values():
            p = r["project"]
            if p in self.projects:
                continue
            folder = r["cwd"] or "未记录路径"
            self.projects[p] = folder
            label = r["alias"]
            path = Path(folder)
            parent = str(path.parent)
            if parent not in parents:
                parents[parent] = self.nav.insert("", "end", text=parent, open=True, tags=("group",))
            self.nav.insert(parents[parent], "end", iid=f"dir:{len(labels)}",
                            image=self.folder_image, text="  " + (label or path.name or folder))
            labels.append((label + " · " if label else "") + folder)
        self.options(self.project, labels)
        counts = (len(self.projects),
                  sum(filter_date(row["when"], "近 7 天") for row in self.data.values()),
                  sum(bool(row["refs"].get("star")) for row in self.data.values()))
        for item, count in zip(self.nav_items, counts):
            item.count = str(count)
        self.stats.config(text=f"{len(self.projects)} 个项目　{len(self.data)} 条记录")
        self.filter()

    def schedule(self, *_):
        self._placeholder(self.root.tk.call("focus") == str(self.entry))
        if self.pending:
            self.root.after_cancel(self.pending)
        self.pending = self.root.after(320, self.filter)

    def reset(self):
        for control in (self.kind, self.acct, self.source, self.project, self.date):
            control.current(0)
        self.scope.set("全部项目")
        self.nav.selection_remove(*self.nav.selection())
        self.deep.set(False)
        self.term.set("")
        self.filter()

    def filter(self, *_):
        self.by_group.select(self.grouped.get())
        self.fulltext.select(self.deep.get())
        for item in self.nav_items:
            item.active = self.scope.get() == item.name
            item.draw()
        if self.pending:
            self.root.after_cancel(self.pending)
            self.pending = None
        needle = self.term.get().strip().casefold()
        self.search_id += 1
        self.search_pending = None
        if self.deep.get() and needle:
            if self.cache and self.cache[0] == needle:
                self._populate(needle, *self.cache[1])
            else:
                self.status.config(text="正在搜索全部来源的正文…")
                self.search_pending = (self.search_id, self.data, needle)
                self._search()
        else:
            self._populate(needle, set(), [])

    def _search(self):
        if self.search_running or not self.search_pending:
            return
        self.search_running = True
        token, records, needle = self.search_pending
        self.search_pending = None

        def done(result, error):
            self.search_running = False
            if token == self.search_id:
                if error:
                    result = (set(), ["正文检索失败"])
                else:
                    self.cache = needle, result
                self._populate(needle, *result)
            self._search()

        self.background(lambda: search_catalog(records, needle, self.index), done)

    def _populate(self, needle, hits, skipped):
        old = self.jump_key or self.current
        self.jump_key = None
        position = self.body.yview()[0] if self.current and old == self.current and not needle else None
        self.show(None)
        kind, account = self.kind.get(), self.acct.get()
        source, project = self.source.current(), self.project.current()
        keys = list(self.projects)
        self.last_active = self.terminals.active()
        scope, date = self.scope.get(), self.date.get()
        grouped = self.grouped.get()
        source_profile = self.sources[source-1] if source > 0 else None
        selected = keys[project-1] if project > 0 else None

        def matching():
            for key, r in self.data.items():
                if scope == "收藏会话" and not r["refs"].get("star"):
                    continue
                if not filter_date(r["when"], date) or (
                        scope == "最近使用" and not filter_date(r["when"], "近 7 天")):
                    continue
                if kind != KINDS[-1] and r["kind"] != kind:
                    continue
                if account != ALL and r["account"] != account:
                    continue
                if source_profile and r["profile"] != source_profile:
                    continue
                if selected is not None and r["project"] != selected:
                    continue
                if needle not in r["search"] and key not in hits:
                    continue
                yield key

        items = list(matching())
        self.tree.rebuild(items, grouped)
        self.group_dirs = {key: self.projects[p] for key, p in self.tree.groups.items()}
        count = len(items)
        self.list_name.config(text="会话列表" if scope == "全部项目" else scope)
        self.matches.config(text=str(count))
        note = self.warning or ("已搜索正文和标题" if self.deep.get() and needle else
                                "选中会话查看内容" if not count else "")
        if skipped:
            note = "部分来源的正文不可用　" + "、".join(skipped)
        summary = "  ·  ".join(filter(None, (scope, f"{count} 条会话", note)))
        self.status.config(text=summary)
        if old and self.tree.exists(old):
            if position is not None:
                self.restore_scroll = (old, position)
            self.tree.selection_set(old)
        elif not self.data:
            self.empty("暂无本地会话", "添加账号或接入本机已有的历史目录。",
                       "\ue8b7", "账号管理", self.manage)
        elif not count:
            self.empty("没有匹配的会话", "请更换关键词，或调整项目、账号和日期条件。",
                       "\ue721", "重置筛选", self.reset)

    def pick(self, *_):
        selection = self.tree.selection()
        if selection:
            key = selection[0]
            if key in self.group_dirs:
                self.show(None)
                self.empty("项目目录", self.group_dirs[key] + "\n在这个项目中新建会话，或更改项目设置。",
                           "\ue8b7", "项目设置", lambda: panels.edit_project(self))
            elif key in self.data and key != self.current:
                self.show(key)

    def show(self, key):
        self.current = key
        offset = self.restore_scroll
        self.restore_scroll = None
        self.view_id += 1
        version = self.view_id
        self.body.config(state="normal")
        self.body.delete("1.0", "end")
        if self.render_timer:
            self.root.after_cancel(self.render_timer)
            self.render_timer = None
        self.conversation_count.config(text="")
        self.origin.pack_forget()
        for control in (self.launch, self.take):
            control.config(state="disabled")
        self.body.config(state="disabled")
        if not key:
            self.empty("选择一条会话", "从列表预览对话，或用当前账号接手项目。")
            return
        self.welcome.pack_forget()
        self.reader.pack(fill="both", expand=True)
        r = self.data[key]
        p = r["profile"]
        refs = r["refs"]
        self.head.config(text=r["title"][:160])
        self.head.tip = r["title"][:480]
        creator = r["account"]
        source = "" if creator == "已核对 · " + p.name else "来源 " + p.name
        details = "    ·    ".join(filter(None, (creator, source, r["when"], r["kind"])))
        self.details.config(text=details)
        self.details.tip = details + "\n" + r["id"]
        project = r["alias"] or Path(r["cwd"]).name or r["cwd"] or "未记录目录"
        text = "   ·   ".join(filter(None, (project, refs.get("tags"), (refs.get("note") or "").split("\n")[0][:64])))
        self.metadata.config(text=text)
        self.metadata.tip = r["cwd"] + "\n" + text
        self.star.config(text="\ue735" if refs.get("star") else "\ue734")
        self.star.select(bool(refs.get("star")))
        self.star.tip = "取消收藏" if refs.get("star") else "收藏会话"
        self.pin.select(bool(refs.get("pin")))
        self.pin.tip = "取消置顶" if refs.get("pin") else "置顶会话"
        if self.registry.related(key):
            self.origin.pack(side="left")
        readonly = r["kind"] == KINDS[2] or r["archived"]
        if not readonly:
            self.take.config(state="normal")
            if p.runnable:
                self.launch.config(state="normal")
        self.conversation_count.config(text="加载中…")

        def render(items, error):
            if self.view_id != version:
                return
            self.body.config(state="normal")
            if readonly:
                self.body.insert("end", "辅助任务和归档会话仅供查看。\n")
            if error:
                self.body.insert("end", f"暂时无法显示正文（{type(error).__name__}），可刷新重试。")
            elif not items:
                self.body.insert("end", "此会话暂时没有可显示的文字。")
            self.body.config(state="disabled")
            self.conversation_count.config(text=f"{len(items or [])} 条消息" if not error else "读取失败")
            iterator = iter(items or ())

            def chunk():
                self.render_timer = None
                if self.view_id != version:
                    return
                self.body.config(state="normal")
                size = 0
                for who, body in iterator:
                    if who in self.avatars:
                        self.body.image_create("end", image=self.avatars[who], align="center")
                    self.body.insert("end", "  " + who + "\n", who)
                    markdown(self.body, body + "\n\n")
                    size += len(body) + 1000
                    if self.live and size >= 36000:
                        self.body.config(state="disabled")
                        self.render_timer = self.root.after(5, chunk)
                        return
                self.body.config(state="disabled")
                self.body.yview_moveto(offset[1] if offset and key == offset[0] else 0)
                needle = self.term.get().strip()
                if needle and self.deep.get():
                    pos = self.body.search(needle, "1.0", stopindex="end", nocase=True)
                    if pos:
                        self.body.tag_add("hit", pos, pos + f"+{len(needle)}c")
                        self.body.see(pos)
            chunk()

        if self.live:
            self.background(lambda: list(preview(r)), render)
        else:
            try:
                items = list(preview(r))
            except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as exc:
                render([], exc)
            else:
                render(items, None)

    def select_row(self, key):
        if key not in self.data:
            return
        self.reset()
        self.kind.current(len(KINDS)-1)
        self.jump_key = key
        self.filter()

    def folder(self, original=""):
        if re.match(r"^[A-Za-z]:[\\/]", original) and Path(original).is_dir():
            return os.path.normpath(original)
        selected = filedialog.askdirectory(parent=self.root, mustexist=True,
                                           title="请选择项目目录" if not original else "原目录不可用，请选择当前项目目录")
        return os.path.normpath(selected) if selected else None

    def guard(self, folder, key=None):
        if key:
            record = self.data[key]
            status = is_locked(lock_path(record["profile"], record["id"]))
            if status is False:
                self.terminals.external.discard(key)
            if status or key in self.terminals.active():
                messagebox.showwarning("会话正在运行", "请先在另一个终端结束此会话后再试。", parent=self.root)
                return False
            if status is None and not messagebox.askokcancel(
                    "无法核对运行状态", "请确认没有其他终端正在运行此会话。", parent=self.root, default="cancel"):
                return False
        if self.terminals.conflicts(folder, self.data):
            return messagebox.askokcancel("同一项目正在使用", f"{folder}\n其他终端可能正在更改相同文件。仍要继续吗？",
                                          parent=self.root, default="cancel")
        return True

    def launch_terminal(self, ident, folder, profile, key=None):
        self.registry.require_registered(profile)
        process = new_console(ident, folder, profile.home)
        self.terminals.track(process, folder, key, profile.key)
        self.refresh_running()

    def new(self):
        if self.busy:
            return
        record = self.focus_record()
        folder = self.folder(record["cwd"] if record else "")
        if not folder:
            return
        key = record["project"] if record else project_key(folder)
        preferred = self.registry.projects.get(key, {}).get("default")
        p = self.registry.resolve_profile(preferred) or self.registry.current
        if not p.runnable:
            p = self.registry.current

        def start(identity):
            if messagebox.askokcancel(
                "新建会话", f"使用账号　{p.name} · {identity.label}\n账号默认模型　{model_label(p)}\n项目目录　{folder}\n\n"
                "将打开独立终端，不带入原对话。", parent=self.root
            ) and self.guard(folder):
                self.launch_terminal(None, folder, p)

        self.check(p, start)

    def copy_cmd(self):
        self.resume(copy=True)

    def resume(self, copy=False):
        if self.busy or not self.current:
            return
        key = self.current
        r = self.data[key]
        p = r["profile"]
        if not p.runnable or r["archived"] or r["kind"] == KINDS[2]:
            return
        folder = self.folder(r["cwd"])
        if not folder:
            return

        def start(identity):
            matched = identity.check_owner(r)
            caution = "" if matched else "创建者或工作区无法完全核对，请确认这是原登录身份。\n"
            action = "复制 PowerShell 恢复命令" if copy else "继续原会话"
            if not messagebox.askokcancel(
                action, f"{r['title'][:70]}\n\n原来源　{p.name} · {identity.label}\n"
                f"创建者　{r['account']}\n项目　{folder}\n\n{caution}"
                "继续时会使用此来源的登录，发送消息可能提交旧上下文。请确认会话未在其他终端运行。",
                parent=self.root, default="cancel",
            ):
                return
            if not self.guard(folder, key):
                return
            if copy:
                self.registry.require_registered(p)
                command = resume_command(r["id"], folder, p.home)
                self.root.clipboard_clear()
                self.root.clipboard_append(command)
                self.status.config(text=f"已复制 {p.name} 的 PowerShell 命令。执行前请核对该目录的登录。")
            else:
                self.launch_terminal(r["id"], folder, p, key)

        self.check(p, start)

    def take_over(self):
        if self.busy or not self.current:
            return
        source = self.current
        r = self.data[source]
        if r["archived"] or r["kind"] == KINDS[2]:
            return
        target = self.registry.current
        selection = self.body.get("sel.first", "sel.last") if self.body.tag_ranges("sel") else ""
        folder = self.folder(r["cwd"])
        if not folder:
            return

        def remember(ident):
            key = target.row_key(ident)
            try:
                self.registry.link(key, source)
            except (OSError, ValueError) as error:
                messagebox.showwarning("会话已创建，来源关联未保存", str(error), parent=self.root)
            self.reload(key)
            return key

        def open_new(ident):
            key = remember(ident)
            try:
                self.launch_terminal(ident, folder, target, key)
            except (OSError, ValueError) as error:
                messagebox.showwarning(
                    "终端未打开", f"交接已保存。刷新后选中新会话，点击“继续原会话”重试。\n{ident}\n{error}",
                    parent=self.root)

        def review(identity, initial=""):
            text = (review_handoff(self, r, folder, target, identity, selection, initial)
                    if initial else review_handoff(self, r, folder, target, identity, selection))
            if text is None or not self.guard(folder):
                return

            def failed(error):
                if isinstance(error, StagingError):
                    remember(error.ident)
                    messagebox.showwarning("请先检查新会话", str(error) + "\n可从关联会话返回原记录重新接手。",
                                           parent=self.root)
                    return
                if messagebox.askretrycancel("交接失败", str(error) + "\n重试会重新核对账号并保留预览，"
                                            "请先检查是否已有新会话。", parent=self.root, default="cancel"):
                    self.check(target, lambda value: review(value, text), folder)
            self.task("正在新建接手会话…", lambda: handoff(target, identity, folder, text), open_new, failed)

        self.check(target, review, folder)


def run():
    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    try:
        registry = Registry(recover=True)
    except (ValueError, OSError) as error:
        messagebox.showwarning("账号列表不可用", f"{error}\n仅查看默认来源，保留原配置。", parent=root)
        registry = Registry(fallback=True)
    window = Browser(root, registry, live=True)
    window.start_monitor()
    root.mainloop()
