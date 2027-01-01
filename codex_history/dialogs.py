"""Account management and explicit text review before a handoff."""

from collections import deque
from pathlib import Path
import sqlite3
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

from .accounts import LoginMethod, cancellable_login, change_login, inspect_account, model_choices
from .config_edit import model_setting, set_model
from .continuity import transcript, summarize, last_rounds, trim, estimate, validate_text, budget
from .details import inspect_items
from .network import diagnose, system_proxy
from .proxy import apply_proxy, proxy_enabled
from . import sandbox
from .theme import apply_theme, BG, FG, SUB, KEY, FONT, LINE, SOFT, MUTED, style_color
from .widgets import Action, Scrollbar, divider, hint
from .storage import preview


def button(frame, label, command, primary=False):
    return Action(frame, label, command, "primary" if primary else "outline")


def modal(root, title):
    win = tk.Toplevel(root, bg=BG)
    win.title(title)
    win.transient(root)

    def position(event):
        if event.widget != win or getattr(win, "placed_once", False):
            return
        win.placed_once = True
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        if root.winfo_viewable():
            x = root.winfo_rootx() + (root.winfo_width()-w)//2
            y = root.winfo_rooty() + (root.winfo_height()-h)//2
            win.geometry(f"+{max(0, x)}+{max(32, y)}")

    win.bind("<Map>", position, add="+")
    win.grab_set()
    return win


LOGIN_OPTIONS = {
    LoginMethod.BROWSER: ("ChatGPT · 浏览器", "在浏览器中登录 ChatGPT，核对账号和工作区后授权。"),
    LoginMethod.API_KEY: ("OpenAI API Key", "使用 API 账户按量计费。请只输入密钥，不要加 Bearer 前缀。"),
    LoginMethod.DEVICE: ("ChatGPT · 设备码", "按终端提示打开网址并输入一次性设备码。请勿向他人透露设备码。"),
    LoginMethod.TOKEN: ("Codex 访问令牌", "仅输入 Codex CLI 支持的访问令牌。请勿粘贴密码或整个登录文件。"),
}


def login_dialog(manager, profile=None):
    """Collect a credential only for the selected method, never in a saved preference."""
    win = modal(manager.win, "登录 · " + profile.name if profile else "添加账号")
    px = manager.app.px
    body = tk.Frame(win, bg=BG, padx=px(20), pady=px(16))
    body.pack(fill="both", expand=True)
    result = None

    def label(text, *, muted=False):
        item = tk.Label(body, text=text, bg=BG, fg=SUB if muted else FG, font=(FONT, 10),
                        anchor="w", justify="left", wraplength=px(415))
        item.pack(fill="x", pady=(0, px(6)))
        return item

    def entry(**options):
        return tk.Entry(body, font=(FONT, 10), width=46, relief="flat", highlightthickness=1,
                        highlightbackground=LINE, highlightcolor=KEY, **options)

    if profile:
        label(f"将替换「{profile.name}」的登录，原登录可能在授权前失效。请先结束运行中的任务。"
              "要保留原登录，请改用“添加账号”。", muted=True)
    else:
        label("账号名称")
        name = entry()
        name.pack(fill="x", ipady=px(6), pady=(0, px(12)))
    label("登录方式")
    methods = list(LOGIN_OPTIONS)
    picker = ttk.Combobox(body, state="readonly", font=(FONT, 10),
                          values=[choice[0] for choice in LOGIN_OPTIONS.values()])
    picker.pack(fill="x", pady=(0, px(8)))
    current = manager.app.identities.get(profile.key) if profile else None
    picker.current(methods.index(LoginMethod.API_KEY) if current and current.method == "apiKey" else 0)
    hint = label("", muted=True)
    secret = entry(show="●", exportselection=False)
    note = label("凭据仅交给本机 Codex CLI 保存。", muted=True)
    bar = tk.Frame(body, bg=BG)
    bar.pack(fill="x", pady=(px(12), 0))

    def choose(*_):
        method = methods[picker.current()]
        secret.delete(0, "end")
        text = LOGIN_OPTIONS[method][1]
        if profile and method == LoginMethod.API_KEY:
            text += "旧版本创建的默认登录限制会在备份配置后移除。"
        hint.config(text=text)
        if method.needs_secret:
            secret.pack(fill="x", ipady=px(6), pady=(0, px(6)), before=bar)
            note.pack(fill="x", before=bar)
            secret.focus_set()
        else:
            secret.pack_forget()
            note.pack_forget()

    def submit(*_):
        nonlocal result
        method = methods[picker.current()]
        alias = profile.name if profile else name.get().strip()
        if not alias:
            messagebox.showwarning("需要名称", "请输入本机账号名称。", parent=win)
            name.focus_set()
            return
        try:
            method.validate(secret.get())
        except ValueError as exc:
            messagebox.showwarning("请检查凭据", str(exc), parent=win)
            secret.focus_set()
            return
        result = alias, method, secret.get()
        secret.delete(0, "end")
        win.destroy()

    button(bar, "替换登录" if profile else "添加并登录", submit, True).pack(side="right")
    button(bar, "取消", win.destroy).pack(side="right", padx=px(8))
    picker.bind("<<ComboboxSelected>>", choose)
    secret.bind("<Return>", submit)
    win.bind("<Escape>", lambda _: win.destroy())
    choose()
    if not profile:
        name.focus_set()
    apply_theme(win, manager.registry.prefs["dark"])
    manager.win.wait_window(win)
    manager.win.grab_set()
    return result


FOLLOW_CLI = "跟随 CLI"


def model_label(profile):
    if not profile.runnable:
        return "—"
    try:
        return model_setting(profile)[1] or FOLLOW_CLI
    except (OSError, ValueError, RuntimeError):
        return "配置不可用"


def model_dialog(manager, profile, original, current):
    """Keep the account and configuration snapshot fixed while the picker is open."""
    win = modal(manager.win, "默认模型 · " + profile.name)
    px = manager.app.px
    body = tk.Frame(win, bg=BG, padx=px(20), pady=px(16))
    body.pack(fill="both", expand=True)

    def label(text, color=SUB):
        item = tk.Label(body, text=text, bg=BG, fg=color, font=(FONT, 10),
                        anchor="w", justify="left", wraplength=px(450))
        item.pack(fill="x", pady=(0, px(6)))
        return item

    label(f"「{profile.name}」的新会话默认模型", FG)
    picker = ttk.Combobox(body, font=(FONT, 10), width=46, values=[FOLLOW_CLI])
    picker.set(current or FOLLOW_CLI)
    picker.pack(fill="x", pady=(0, px(6)))
    status = label("正在读取此账号的模型列表，也可直接输入模型 ID。")
    label("选择“跟随 CLI”可移除账号指定的模型。项目或命名配置可以覆盖此设置，已打开的终端不会切换模型。")
    label(f"保存位置　{profile.home / 'config.toml'}")
    bar = tk.Frame(body, bg=BG)
    bar.pack(fill="x", pady=(px(10), 0))

    def loaded(result, error):
        if not win.winfo_exists():
            return
        choices, source = result if not error else ((), "")
        picker.configure(values=[FOLLOW_CLI, *choices])
        status.config(text=(f"来自此账号的{source}，也可输入自定义模型 ID。" if choices
                            else "未取得模型列表，可输入模型 ID 或选择跟随 CLI。"))

    def save(*_):
        value = picker.get().strip()
        try:
            set_model(profile, None if value == FOLLOW_CLI else value, expected=original)
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("模型设置未保存", str(exc), parent=win)
            return
        win.destroy()

    button(bar, "保存", save, True).pack(side="right")
    button(bar, "取消", win.destroy).pack(side="right", padx=px(8))
    picker.bind("<Return>", save)
    win.bind("<Escape>", lambda _: win.destroy())
    apply_theme(win, manager.registry.prefs["dark"])
    picker.focus_set()
    manager.app.background(lambda: model_choices(profile), loaded)
    manager.win.wait_window(win)
    manager.win.grab_set()


class AccountManager:
    def __init__(self, app):
        self.app = app
        self.registry = app.registry
        self.win = modal(app.root, "管理账号与历史来源")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.busy = False
        self.testing = False
        self.cancel = threading.Event()
        self.app.manager = self
        top = tk.Frame(self.win, bg=BG)
        top.pack(fill="x", padx=16, pady=14)
        tk.Label(top, text="账号与历史来源", bg=BG, fg=FG, font=(FONT, 14, "bold")).pack(side="left")
        button(top, "＋ 添加账号", self.add, True).pack(side="right")
        button(top, "接入历史目录", self.attach).pack(side="right", padx=8)
        button(top, "恢复账号", self.restore).pack(side="right")
        button(top, "扫描目录", self.scan).pack(side="right", padx=8)
        self.model_btn = button(top, "设置默认模型", self.choose_model)
        self.model_btn.pack(side="left", padx=12)
        box = tk.Frame(self.win, bg="white")
        box.pack(fill="both", expand=True, padx=16)
        self.tree = ttk.Treeview(box, columns=("name", "type", "model", "state", "time"),
                                 show="headings", selectmode="browse", height=5)
        for col, label, width in (("name", "名称", 140), ("type", "用途", 80),
                                  ("model", "默认模型", 145), ("state", "登录状态与额度", 315),
                                  ("time", "最近检查", 128)):
            self.tree.heading(col, text=label, anchor="w")
            self.tree.column(col, width=app.px(width), anchor="w")
        scroll = Scrollbar(box, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.detail = tk.Label(self.win, bg=BG, fg=SUB, justify="left", anchor="w",
                               wraplength=app.px(640), font=(FONT, 10))
        self.detail.pack(fill="x", padx=18, pady=(8, 3))
        summary = tk.Frame(self.win, bg="white")
        summary.pack(fill="both", expand=True, padx=16, pady=(4, 12))
        self.usage = tk.Text(summary, height=5, width=1, bg="white", fg=FG, wrap="word",
                             relief="flat", font=(FONT, 10), padx=14, pady=10, spacing3=4)
        track = Scrollbar(summary, command=self.usage.yview)
        self.usage.configure(yscrollcommand=track.set)
        track.pack(side="right", fill="y")
        self.usage.pack(fill="both", expand=True)
        self.actions = {}
        self.fingerprint_controls()
        self.network_controls()
        self.sandbox_controls()
        bar = tk.Frame(self.win, bg=BG)
        bar.pack(fill="x", padx=16, pady=(0, 14))
        for label, func in (("切换使用", self.use), ("检查登录", self.check),
                            ("登录", self.login), ("退出登录", self.logout),
                            ("改名", self.rename), ("移除", self.remove)):
            self.actions[label] = button(bar, label, func, label == "切换使用")
            self.actions[label].pack(side="left", padx=(0, 6))
        button(bar, "完成", self.close).pack(side="right")
        self.cancel_btn = button(bar, "取消登录", self.cancel.set)
        button(bar, "全部检查", self.app.check_all).pack(side="right", padx=6)
        apply_theme(self.win, self.registry.prefs["dark"])
        self.refresh(self.registry.current.key)

    def close(self):
        if not self.busy or self.testing:
            self.app.manager = None
            self.win.destroy()

    def choose_model(self):
        p = self.selected
        if not p or not p.runnable or self.busy or self.registry.read_only:
            return
        try:
            original, current = model_setting(p)
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("无法读取模型设置", str(exc), parent=self.win)
            return
        self._begin(p, "正在设置默认模型…")
        try:
            model_dialog(self, p, original, current)
        finally:
            self.busy = False
            self.refresh(p.key)

    def fingerprint_controls(self):
        row = tk.Frame(self.win, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 12))
        self.daily = tk.BooleanVar(master=self.win)
        self.daily_btn = tk.Checkbutton(row, text="每日自动检测", variable=self.daily, command=self.save_daily,
                                        bg=BG, fg=FG, font=(FONT, 10))
        self.daily_btn.pack(side="left", padx=(0, 10))
        self.fingerprint_btn = button(row, "检测模型指纹", self.test_fingerprint)
        self.fingerprint_btn.pack(side="right", padx=(8, 0))
        self.fingerprint_status = hint(tk.Label(row, bg=BG, fg=FG, anchor="w", width=1,
                                                 font=(FONT, 10)), "")
        self.fingerprint_status.pack(fill="x")
        tk.Label(row, bg=BG, fg=SUB, font=(FONT, 9), anchor="w", width=1,
                 text="Dubias 仅比较模型相似性。每轮 3 个挑战，失败最多重试 3 次，API 可能计费。").pack(fill="x")

    def show_fingerprint(self, p):
        available = p.runnable and not self.registry.read_only
        probe = self.app.probes.get(p.key)
        status = None
        text = "只读来源不检测模型指纹"
        if available:
            try:
                status = self.app.fingerprint_store.status(p)
                text = self.app.probe_notes.get(p.key) or status.description
            except (OSError, sqlite3.Error):
                text = "本机指纹记录不可用，请检查数据目录。"
        self.daily.set(bool(status and status.enabled))
        self.daily_btn.config(state="normal" if status else "disabled")
        if probe:
            text = ("自动 · " if probe.automatic else "手动 · ") + probe.phase
        self.fingerprint_status.config(text=text)
        self.fingerprint_status.tip = text
        can_run = status and not status.running
        self.fingerprint_btn.config(text="取消检测" if probe else "检测模型指纹",
                                    state="normal" if probe or can_run else "disabled")
        self.fingerprint_btn.repaint(self.app.dark)
        # Do not replace or remove this login while the three samples are in flight.
        idle = not probe and not (status and status.running)
        for name, allowed in (("登录", p.managed and available), ("退出登录", available),
                              ("移除", p != self.registry.default and not self.registry.read_only)):
            self.actions[name].config(state="normal" if idle and allowed else "disabled")

    def save_daily(self):
        p = self.selected
        if not p or not p.runnable or self.busy or self.registry.read_only:
            return
        try:
            self.registry.require_registered(p)
            self.app.fingerprint_store.enable(p, self.daily.get())
            self.app.probe_due.pop(p.key, None)
            probe = self.app.probes.get(p.key)
            if probe and probe.automatic and not self.daily.get():
                probe.stop()
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            messagebox.showerror("未能保存", "无法保存此账号的每日检测设置。", parent=self.win)
        self.show_fingerprint(p)

    def test_fingerprint(self):
        p = self.selected
        if p and not self.busy:
            if p.key in self.app.probes:
                self.app.probes[p.key].stop()
            else:
                self.app.start_fingerprint(p)

    def network_controls(self):
        row = tk.Frame(self.win, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 10))
        self.proxy = tk.BooleanVar(master=self.win)
        self.proxy_new = tk.BooleanVar(master=self.win, value=self.registry.prefs["proxy_new"])
        for label, var, command in (("使用系统代理", self.proxy, self.save_proxy),
                                    ("新账号默认开启", self.proxy_new, self.new_proxy_default)):
            self.actions[label] = tk.Checkbutton(row, text=label, variable=var, command=command,
                                                 bg=BG, fg=FG, font=(FONT, 10))
            self.actions[label].pack(side="left", padx=(0, 8))
        self.system = tk.Label(row, bg=BG, fg=SUB, font=(FONT, 9), anchor="w", width=1)
        self.system.pack(side="left", fill="x", expand=True)
        for label, func in (("测试网络连接", self.test_network),
                            ("应用到全部账号", lambda: self.save_proxy(all_accounts=True))):
            self.actions[label] = button(row, label, func)
            self.actions[label].pack(side="right", padx=(6, 0))

    def sandbox_controls(self):
        row = tk.Frame(self.win, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 12))
        tk.Label(row, text="Windows 沙箱", bg=BG, fg=FG, font=(FONT, 10)).pack(side="left")
        self.sandbox_picker = ttk.Combobox(row, state="readonly", values=list(sandbox.MODES.values()),
                                           width=15, font=(FONT, 10))
        self.sandbox_picker.pack(side="left", padx=10)
        self.sandbox_picker.bind("<<ComboboxSelected>>", self.choose_sandbox)
        self.actions["测试 MXC"] = button(row, "测试 MXC", self.test_mxc)
        self.actions["测试 MXC"].pack(side="right")
        self.sandbox_status = tk.Label(row, bg=BG, fg=SUB, font=(FONT, 9), width=1, anchor="w")
        self.sandbox_status.pack(side="left", fill="x", expand=True)

    def show_sandbox(self, p):
        editable = p.managed and not self.registry.read_only
        mode, prefer = None, None
        note = "仅供查看" if not p.runnable else "由默认 CLI 管理"
        if p.runnable:
            try:
                mode, prefer = sandbox.selection(p)
                if editable:
                    note = {"mxc": "下次启动使用 MXC", "elevated": "旧版沙箱，可能需要管理员初始化",
                            "unelevated": "旧版沙箱，网络隔离较弱"}.get(mode, "沿用 CLI 配置")
                    if prefer is True:
                        note = "配置已指定优先使用 MXC"
                    check = self.app.sandbox_checks.get(p.key)
                    if check:
                        note = check.message if check.ok else "MXC 检测未通过，点击“测试 MXC”查看详情"
                    state = self.app.sandbox_states.get(p.key)
                    if state and state.stale:
                        note = "旧终端可能仍使用之前的沙箱，请在任务结束后重开"
            except (OSError, ValueError, RuntimeError):
                editable, note = False, "无法读取配置，请检查 config.toml"
        label = sandbox.MODES.get(mode, "未指定" if mode is None else "其他配置")
        self.sandbox_picker.set(label if p.runnable else "—")
        self.sandbox_picker.config(state="readonly" if editable else "disabled")
        self.sandbox_status.config(text=note)

    def choose_sandbox(self, *_):
        p, index = self.selected, self.sandbox_picker.current()
        if self.busy or not p or not p.managed or self.registry.read_only or index < 0:
            return
        mode = list(sandbox.MODES)[index]
        self.show_sandbox(p)
        if self.sandbox_picker.get() == sandbox.MODES[mode]:
            return
        note = {"mxc": "将先实测 MXC，通过后保存。", "elevated": "此模式可能需要管理员授权并创建沙箱账号。",
                "unelevated": "此模式的网络隔离较弱，不支持禁止读取指定路径。"}[mode]
        if messagebox.askokcancel(
                "更改 Windows 沙箱", f"将「{p.name}」改为 {sandbox.MODES[mode]}？\n{note}\n"
                "现有终端保持原设置。请在任务完成后重新打开。", parent=self.win, default="cancel"):
            self._sandbox_job(p, mode)

    def test_mxc(self):
        p = self.selected
        if p and p.managed and not self.registry.read_only and not self.busy:
            self._sandbox_job(p, None)

    def _sandbox_job(self, p, mode):
        self.testing = mode is None
        self._begin(p, "正在测试 MXC…" if mode in (None, "mxc") else "正在保存沙箱设置…")

        def work():
            return sandbox.probe_mxc(p) if mode is None else sandbox.configure(p, mode)

        def done(check, error):
            if self.app.manager is not self:
                return
            self.testing = self.busy = False
            if check:
                self.app.sandbox_checks[p.key] = check
            elif not error:
                self.app.sandbox_checks.pop(p.key, None)
            self.refresh(p.key)
            if error:
                reason = str(error) if isinstance(error, ValueError) else "请检查 CLI 和配置文件权限。"
                messagebox.showerror("沙箱操作未完成", reason, parent=self.win)
            elif check and not check.ok:
                messagebox.showwarning("MXC 检测", check.message + "\n已保留原配置。", parent=self.win)
            elif mode is None:
                messagebox.showinfo("MXC 检测", "工作区沙箱返回 MXC_OK，退出码为 0。\n原配置未修改。",
                                    parent=self.win)
            else:
                self.app.check_terminals()

        self.app.background(work, done)

    def refresh(self, key):
        self.tree.delete(*self.tree.get_children())
        kinds = {"default": "已有 CLI", "managed": "独立账号", "history": "仅查看", "archive": "只读备份"}
        for p in self.registry.sources:
            state = self.app.status_for(p) if p.runnable else "只读，不管理登录"
            name = ("✓  " if p == self.registry.current else "") + p.name
            self.tree.insert("", "end", iid=p.key, values=(name, kinds[p.kind], model_label(p), state,
                                                           self.app.checked.get(p.key, "—")))
        self.tree.selection_set(key)
        self.tree.see(key)
        self.select()

    @property
    def selected(self):
        keys = self.tree.selection()
        return self.registry.profiles.get(keys[0]) if keys else None

    def select(self, *_):
        p = self.selected
        if not p or self.busy:
            return
        tips = {
            "default": "退出前会再次确认。重新登录请在该目录对应的终端运行 codex login。",
            "managed": "点击“登录”可使用浏览器、API Key、设备码或访问令牌。退出登录或移除账号会保留记录。",
            "archive": "恢复的只读副本。可导出文字或在新会话接手项目。",
            "history": "仅汇总本地历史。选中会话后可用其他已登录账号接手项目。",
        }
        can_edit = p.managed and not self.registry.read_only
        self.model_btn.config(state="normal" if p.runnable and not self.registry.read_only else "disabled")
        self.system.config(text="Windows　" + system_proxy()[0])
        self.proxy.set(False)
        if p.runnable:
            try:
                self.proxy.set(proxy_enabled(p) is True)
            except (OSError, ValueError, RuntimeError):
                can_edit = False
                tips[p.kind] = "无法读取代理设置，请检查 config.toml 或点击“测试网络连接”。"
        self.detail.config(text=f"{p.home}\n{tips[p.kind]}")
        self.show_sandbox(p)
        self.usage.config(state="normal")
        self.usage.delete("1.0", "end")
        info = self.app.identities.get(p.key)
        desc = self.app.status_for(p) + "    " + self.app.checked.get(p.key, "")
        if info and info.method == "apiKey":
            desc += "\n已检测到本地 API Key，未验证线上权限。API 用量请在 OpenAI 平台查看。"
        elif info and info.method == "chatgpt":
            desc += "\n" + info.quota.detail
        self.usage.insert("1.0", desc if p.runnable else "只读来源不检查登录状态。")
        self.usage.config(state="disabled")
        enabled = {"切换使用": p.runnable, "检查登录": p.runnable,
                   "登录": p.managed and not self.registry.read_only,
                   "退出登录": p.runnable and not self.registry.read_only,
                   "改名": p != self.registry.default, "移除": p != self.registry.default,
                   "使用系统代理": can_edit, "新账号默认开启": not self.registry.read_only,
                   "应用到全部账号": can_edit, "测试网络连接": p.runnable and not self.registry.read_only,
                   "测试 MXC": p.managed and not self.registry.read_only}
        for label, control in self.actions.items():
            control.config(state="normal" if enabled[label] else "disabled")
        self.show_fingerprint(p)

    def new_proxy_default(self):
        self.app.save(lambda: self.registry.preferences(proxy_new=self.proxy_new.get()))
        self.proxy_new.set(self.registry.prefs["proxy_new"])

    def _begin(self, profile, text):
        self.busy = True
        self.model_btn.config(state="disabled")
        self.sandbox_picker.config(state="disabled")
        self.daily_btn.config(state="disabled")
        self.fingerprint_btn.config(state="disabled")
        for control in self.actions.values():
            control.config(state="disabled")
        self.detail.config(text=profile.name + "　" + text)

    def save_proxy(self, all_accounts=False):
        p = self.selected
        if self.busy or not p or not p.managed or self.registry.read_only:
            return
        enabled = self.proxy.get()
        targets = [p]
        if all_accounts:
            targets = [other for other in self.registry.sources if other.managed]
            action = "开启" if enabled else "关闭"
            if not messagebox.askokcancel(
                    "批量设置系统代理", f"对 {len(targets)} 个独立账号全部{action}系统代理？\n"
                    "将覆盖这些账号已有的代理开关，默认 CLI 和只读来源保持原样。",
                    parent=self.win, default="cancel"):
                return
        self._begin(p, "正在保存代理设置…")

        def done(result, error):
            self.busy = False
            self.refresh(p.key)
            count, failures = result if not error else (0, ["请检查账号目录和文件权限。"])
            if failures:
                messagebox.showwarning("代理设置未全部保存", "\n".join(failures), parent=self.win)
            elif all_accounts:
                messagebox.showinfo("系统代理", f"已修改 {count} 个独立账号。重新打开 Codex 终端后生效。",
                                    parent=self.win)

        self.app.background(lambda: apply_proxy(targets, enabled), done)

    def test_network(self):
        p = self.selected
        if not p or not p.runnable or self.busy or self.registry.read_only:
            return
        self.testing = True
        self._begin(p, "正在通过 Codex 检测网络连接，可关闭此窗口…")

        def done(report, error):
            if self.app.manager is not self:
                return
            self.testing = self.busy = False
            self.refresh(p.key)
            messagebox.showinfo("网络诊断 · " + p.name, "网络检测失败，请检查 CLI 和代理设置。"
                                if error else report, parent=self.win)

        self.app.background(lambda: diagnose(p), done)

    def mutate(self, operation):
        try:
            profile = operation()
        except (OSError, ValueError) as exc:
            messagebox.showerror("账号设置未保存", str(exc), parent=self.win)
            return None
        self.app.update_profiles()
        self.app.reload()
        if self.app.live:
            self.app.check_terminals()
            self.app.background(self.registry.discover, self.app.show_retained)
        self.refresh(profile.key if profile else self.registry.current.key)
        return profile

    def add(self):
        if self.busy or self.registry.read_only:
            return
        choice = login_dialog(self)
        if choice:
            name, method, secret = choice
            p = self.mutate(lambda: self.registry.create(name))
            if p:
                self.run(p, True, method=method, secret=secret)

    def attach(self):
        if self.busy:
            return
        folder = filedialog.askdirectory(parent=self.win, title="选择已有 Codex 数据目录或数据库目录",
                                         mustexist=True)
        if not folder:
            return
        name = simpledialog.askstring("接入历史目录", "历史来源名称（仅查看）",
                                      initialvalue=Path(folder).name, parent=self.win)
        if name is not None:
            self.mutate(lambda: self.registry.attach(name, folder))

    def restore(self):
        self.discover(None)

    def scan(self):
        parent = filedialog.askdirectory(parent=self.win, mustexist=True,
                                         title="扫描此目录的一级子目录及其中的 .codex")
        if parent:
            self.discover(parent)

    def discover(self, parent):
        if self.busy:
            return
        try:
            paths = self.registry.discover(parent)
        except OSError as exc:
            messagebox.showerror("无法扫描", str(exc), parent=self.win)
            return
        if not paths:
            messagebox.showinfo("扫描完成", "没有发现尚未接入的数据目录。", parent=self.win)
            return
        dlg = modal(self.win, "选择只读来源" if parent else "恢复保留在本机的独立账号")
        tk.Label(dlg, text="仅恢复自己信任的本机目录。登录状态将通过官方 CLI 检查。",
                 bg=BG, fg=SUB).pack(pady=10)
        choices = tk.Listbox(dlg, width=90, height=10, exportselection=False, font=(FONT, 10))
        choices.pack(padx=12, fill="both", expand=True)
        for path in paths:
            choices.insert("end", str(path))
        choices.selection_set(0)
        def choose():
            if not choices.curselection():
                return
            path = paths[choices.curselection()[0]]
            name = simpledialog.askstring("本机别名", "输入账号或来源名称",
                                          initialvalue=path.name[:14], parent=dlg)
            if not name:
                return
            dlg.destroy()
            if parent:
                self.mutate(lambda: self.registry.attach(name, path))
            else:
                profile = self.mutate(lambda: self.registry.restore_profile(path.name, name))
                if profile:
                    self.run(profile, None, restored=True)
        button(dlg, "确认接入", choose, True).pack(pady=12)
        apply_theme(dlg, self.registry.prefs["dark"])
        self.win.wait_window(dlg)
        self.win.grab_set()

    def use(self):
        p = self.selected
        if p and p.runnable and not self.busy:
            self.mutate(lambda: self.registry.select(p.key))
            if self.registry.active == p.key:
                self.close()
                if self.app.live:
                    self.app.probe(p)

    def check(self):
        if self.selected and not self.busy:
            self.run(self.selected, None)

    def login(self):
        p = self.selected
        if not p or not p.managed or self.busy or self.registry.read_only:
            return
        choice = login_dialog(self, p)
        if choice:
            _, method, secret = choice
            self.run(p, True, method=method, secret=secret)

    def logout(self):
        p = self.selected
        if not p or self.busy or not p.runnable or self.registry.read_only:
            return
        if not messagebox.askokcancel(
            "退出登录", f"将退出「{p.name}」的登录。使用此目录的终端可能中断，历史记录会保留。",
            parent=self.win, default="cancel"
        ):
            return
        if p == self.registry.default:
            try:
                home = p.home.resolve(strict=True)
            except (OSError, RuntimeError):
                messagebox.showerror("无法退出", "无法确认默认 CLI 目录，请检查路径。", parent=self.win)
                return
            if messagebox.askokcancel(
                "再次确认退出默认 CLI",
                f"将对以下目录运行 codex logout：\n{home}\n\n"
                "共用此登录的终端、编辑器和阅读器可能需要重新登录。"
                "其他独立目录的登录会保留。确认退出默认 CLI？",
                parent=self.win, icon="warning", default="cancel",
            ):
                self.run(p, False, confirmed_default=home)
        else:
            self.run(p, False)

    def run(self, p, login, *, restored=False, confirmed_default=None,
            method=LoginMethod.BROWSER, secret=""):
        self.cancel.clear()
        self.app.invalidate(p.key)
        if login:
            self.cancel_btn.pack(side="right")
        progress = {LoginMethod.BROWSER: "请在浏览器核对登录账号，5 分钟后超时。",
                    LoginMethod.DEVICE: "请按终端提示完成设备码授权，5 分钟后超时。"}
        info = {None: "正在核对登录状态…", True: progress.get(method, "正在通过 Codex CLI 登录…"),
                False: "正在退出登录…"}
        self._begin(p, info[login])

        reports = {}

        def work():
            if restored or login:
                checks, errors = sandbox.prepare_profiles([p])
                reports.update(checks)
                if errors:
                    raise ValueError(errors[0])
            if login is not None:
                if self.cancel.is_set():
                    raise ValueError("已取消登录。")
                with cancellable_login(self.cancel):
                    if login:
                        change_login(p, True, method=method, secret=secret)
                    elif confirmed_default is not None:
                        change_login(p, login, confirmed_default=confirmed_default)
                    else:
                        change_login(p, login)
            return inspect_account(p)

        def done(identity, error):
            self.busy = False
            self.app.sandbox_checks.update(reports)
            if restored or login:
                self.app.check_terminals()
            self.cancel_btn.pack_forget()
            self.app.record_status(p, identity, error)
            duplicates = [other.name for key, other in self.registry.profiles.items()
                          if key != p.key and identity and key in self.app.identities
                          and identity.same_person(self.app.identities[key])]
            if login and identity and identity.method and identity.method != method.account_type:
                error = ValueError("CLI 返回的登录方式与所选方式不一致，未自动切换。请检查该账号的配置。")
            elif duplicates and login:
                messagebox.showwarning("可能重复登录", "同一用户也出现在 " + "、".join(duplicates)
                                       + "。请核对工作区，未自动切换。", parent=self.win)
            elif login and identity and identity.method:
                try:
                    self.registry.select(p.key)
                except (OSError, ValueError) as exc:
                    error = exc
            self.app.update_profiles()
            self.refresh(p.key)
            if error:
                messagebox.showerror("未能完成操作", str(error), parent=self.win)
            elif login and not identity.method:
                messagebox.showwarning("未登录", "暂未检测到登录，请重新检查。", parent=self.win)

        self.app.background(work, done)

    def rename(self):
        p = self.selected
        if p and not self.busy:
            name = simpledialog.askstring("改名", "本机显示名称", initialvalue=p.name, parent=self.win)
            if name is not None:
                self.mutate(lambda: self.registry.rename(p.key, name))
                self.refresh(p.key)

    def remove(self):
        p = self.selected
        if p and not self.busy and messagebox.askokcancel(
            "移除来源", f"从列表移除「{p.name}」及其交接关联？\n\n{p.home}\n\n"
            "本机文件会保留，此操作不会退出登录。如需退出，请先点“退出登录”。",
            parent=self.win, default="cancel",
        ):
            self.mutate(lambda: self.registry.remove(p.key))


def excerpt(record):
    """Brief, explicitly requested verbatim excerpts. No model calls or automatic summaries."""
    parts = deque(maxlen=4)
    for who, body in preview(record):
        if who in ("你", "Codex"):
            parts.append(who + "\n" + (body[:2400] + " …〔节选〕" if len(body) > 2400 else body))
    return "\n\n".join(parts)


def review_handoff(app, record, folder, target, identity, selection, initial=""):
    win = modal(app.root, "接手项目 · 审阅后再创建会话")
    result = None
    holder = {}
    running = False
    px = app.px
    pad = px(20)
    header = tk.Frame(win, bg="white")
    header.pack(fill="x")
    route = tk.Frame(header, bg="white")
    route.pack(fill="x", padx=pad, pady=(px(15), px(7)))
    tk.Label(route, text="接手项目", bg="white", fg=FG, font=(FONT, 14, "bold")).pack(side="left")
    tk.Label(route, text=f"{record['profile'].name}   →   {target.name}", bg=SOFT,
             fg=KEY, font=(FONT, 10, "bold"), padx=px(10), pady=px(4)).pack(side="left", padx=px(14))
    info = (f"来源会话　{record['title'][:60]}\n目标身份　{identity.label}    ·    模型 {identity.model or '暂不可用'}\n"
            f"项目目录　{folder}")
    if identity.method == "apiKey":
        info += "\nAPI Key 无法核对具体用户和工作区，请确认目标账号与计费方式。"
    tk.Label(header, text=info, bg="white", fg=SUB, font=(FONT, 10), justify="left",
             wraplength=px(745)).pack(anchor="w", padx=pad, pady=(0, px(13)))
    divider(win)
    bar = tk.Frame(win, bg=BG)
    bar.pack(fill="x", padx=pad, pady=(px(14), px(9)))
    tk.Label(bar, text="带入内容", font=(FONT, 10, "bold"), bg=BG, fg=FG).pack(side="left", padx=(0, 10))
    options = tk.Frame(win, bg=BG)
    options.pack(fill="x", padx=pad, pady=(0, px(6)))
    tk.Label(options, text="交接预览", font=(FONT, 10, "bold"), bg=BG, fg=FG).pack(side="left", padx=(0, 9))
    actions = tk.Frame(win, bg=BG)
    actions.pack(side="bottom", fill="x", padx=pad, pady=(0, px(15)))
    number = tk.Label(actions, bg=BG, fg=SUB, font=(FONT, 9))
    number.pack(side="left")
    tk.Label(win, text="仅预览区的文字会写入新会话，并随下一条消息提交。请移除敏感信息和不希望执行的指令。",
             bg=BG, fg=SUB, font=(FONT, 9), justify="left", wraplength=px(730)).pack(
        side="bottom", anchor="w", padx=pad, pady=px(11))
    box = tk.Frame(win, bg="white", highlightthickness=1, highlightbackground=LINE, highlightcolor=KEY)
    box.pack(fill="both", expand=True, padx=pad)
    editor = tk.Text(box, width=81, height=11, bd=0, padx=px(13), pady=px(12), spacing2=4,
                     undo=True, font=(FONT, 11), wrap="char", highlightthickness=0)
    scroll = Scrollbar(box, command=editor.yview)
    scroll.pack(side="right", fill="y")
    editor.config(yscrollcommand=scroll.set)
    editor.pack(fill="both", expand=True)
    editor.insert("1.0", initial)
    placeholder = tk.Label(editor, font=(FONT, 10), fg=MUTED, bg="white",
                           text="直接输入交接说明，或从上方选择消息。留空将创建空白会话。")
    placeholder.bind("<Button-1>", lambda _: editor.focus_set())

    def insert(value, replace=False):
        if not value:
            messagebox.showinfo("没有可用文字", "没有符合条件的消息，可直接手写交接说明。", parent=win)
            return
        if replace:
            if editor.get("1.0", "end-1c") and not messagebox.askokcancel(
                    "更新预览", "将替换当前编辑区的文字，继续吗？", parent=win):
                return
            editor.delete("1.0", "end")
        editor.insert("insert", value)
        editor.edit_separator()

    def pick(messages):
        dlg = modal(win, "选择消息 · 支持多选")
        tk.Label(dlg, text="按住 Ctrl 或 Shift 多选，确认后按原顺序插入。", bg=BG, fg=FG).pack(pady=8)
        choices = tk.Listbox(dlg, width=78, height=16, selectmode="extended", font=(FONT, 10))
        choices.pack(fill="both", expand=True, padx=12)
        for i, (who, text) in enumerate(messages, 1):
            choices.insert("end", f"{i}   {who}   {' '.join(text.split())[:100]}")
        def choose():
            items = [messages[i] for i in choices.curselection()]
            dlg.destroy()
            insert(transcript(items))
        button(dlg, "插入所选消息", choose, True).pack(pady=10)
        apply_theme(dlg, app.registry.prefs["dark"])
        win.wait_window(dlg)
        if win.winfo_exists():
            win.grab_set()

    def fill(mode):
        nonlocal running
        if running:
            return
        count = n.get()
        running = True
        number.config(text="正在本机整理，未调用模型…")
        submit_btn.configure(state="disabled")

        def work():
            if "messages" not in holder:
                holder["messages"] = [(w, m) for w, m in preview(record) if w in ("你", "Codex")]
            items = holder["messages"]
            if mode == "summary":
                return summarize(items, inspect_items(record)[2])
            if mode == "recent":
                return last_rounds(items, int(count))
            if mode == "all":
                return transcript(items)
            if mode == "pick":
                return items
            return excerpt(record)

        def done(data, error):
            nonlocal running
            running = False
            if not win.winfo_exists():
                return
            submit_btn.configure(state="normal")
            update()
            if error:
                messagebox.showerror("无法整理", str(error), parent=win)
            elif mode == "pick":
                pick(data)
            else:
                insert(data, mode != "excerpt")

        app.background(work, done)

    def update(*_):
        text = editor.get("1.0", "end-1c")
        if text:
            placeholder.place_forget()
        else:
            placeholder.place(x=px(16), y=px(12), bordermode="outside")
        limit = budget(identity.capacity)
        label = f"估算预算 {limit:,} Token" if limit else "容量未知 · 最多 16,000 字"
        try:
            validate_text(text, identity.capacity)
            color = style_color(SUB, app.dark)
        except ValueError:
            color = style_color("#d05041", app.dark)
        if not running:
            number.config(text=f"{len(text):,} 字 · 约 {estimate(text):,} Token · {label}", fg=color)
        editor.edit_modified(False)

    def submit():
        nonlocal result
        text = editor.get("1.0", "end-1c")
        try:
            validate_text(text, identity.capacity)
        except ValueError as error:
            messagebox.showwarning("请精简文字", str(error), parent=win)
            return
        result = text
        win.destroy()

    button(bar, "不带历史", lambda: editor.delete("1.0", "end")).pack(side="left")
    button(bar, "选取消息", lambda: fill("pick")).pack(side="left", padx=6)
    n = ttk.Spinbox(bar, from_=1, to=10000, width=5, font=(FONT, 11))
    n.set("3")
    n.pack(side="left")
    button(bar, "最近 N 轮", lambda: fill("recent")).pack(side="left", padx=6)
    button(bar, "本地交接摘要", lambda: fill("summary")).pack(side="left")
    button(bar, "全部可用文字", lambda: fill("all")).pack(side="left", padx=6)
    pick_button = Action(options, "插入预览选区", lambda: insert(selection), "link", small=True)
    pick_button.pack(side="left")
    if not selection:
        pick_button.config(state="disabled")
    Action(options, "插入最近 4 条摘录", lambda: fill("excerpt"), "link", small=True).pack(side="left", padx=6)
    Action(options, "裁剪并保留末尾", lambda: insert(trim(editor.get("1.0", "end-1c"), identity.capacity), True),
           "quiet", small=True).pack(side="right")
    submit_btn = button(actions, "确认新建并打开", submit, True)
    submit_btn.pack(side="right")
    button(actions, "取消", win.destroy).pack(side="right", padx=8)
    editor.bind("<<Modified>>", update)
    win.bind("<Escape>", lambda _: win.destroy())
    update()
    apply_theme(win, app.registry.prefs["dark"])
    editor.focus_set()
    app.root.wait_window(win)
    return result
