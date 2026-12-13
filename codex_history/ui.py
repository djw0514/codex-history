"""Windows desktop interface for local Codex sessions."""

import ctypes
import os
import re
import sqlite3
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import ttk, messagebox, filedialog

from .storage import KINDS, sessions, messages, search_bodies
from .terminal import new_console

ALL = "全部账号"
BG, FG, SUB, KEY = "#f2f5f7", "#152d38", "#486476", "#00695e"
FONT = "Microsoft YaHei UI"


def make_button(frame, label, command, primary=False):
    bg, fg = (KEY, "white") if primary else ("#e2ecee", FG)
    return tk.Button(
        frame,
        text=label,
        command=command,
        bd=0,
        bg=bg,
        fg=fg,
        padx=13,
        pady=6,
        activebackground="#0b756d",
        activeforeground="white",
        cursor="hand2",
        font=(FONT, 10, "bold" if primary else "normal"),
    )


class Browser:
    def __init__(self, root):
        self.root = root
        self.data, self.current, self.pending = {}, None, None
        root.title("Codex 全部历史   ·   本机只读浏览")
        root.configure(bg=BG)
        w, h = root.winfo_screenwidth(), root.winfo_screenheight()
        self.scale = max(1, root.winfo_fpixels("1i") / 96)
        px = lambda n: int(self.scale * n)
        root.geometry(f"{min(w-55,px(1260))}x{min(h-105,px(800))}")
        root.minsize(min(w - 60, px(850)), min(h - 110, px(480)))
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "Treeview",
            rowheight=px(35),
            font=(FONT, 10),
            foreground=FG,
            borderwidth=0,
            background="white",
            fieldbackground="white",
        )
        style.configure(
            "Treeview.Heading",
            font=(FONT, 9, "bold"),
            foreground=SUB,
            background="#e5ecef",
            padding=6,
        )
        style.map(
            "Treeview", background=[("selected", "#ccebe6")], foreground=[("selected", "#004b44")]
        )
        style.configure("TCombobox", padding=5)
        root.option_add("*TCombobox*Listbox.font", (FONT, 10))
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=16, pady=(12, 4))
        tk.Label(top, text="Codex  /  全部历史", font=(FONT, 16, "bold"), fg=FG, bg=BG).pack(
            side="left"
        )
        self.stats = tk.Label(top, bg=BG, fg=SUB, font=(FONT, 10))
        self.stats.pack(side="left", padx=16)
        make_button(top, "刷新  F5", self.reload).pack(side="right")
        bar = tk.Frame(root, bg=BG)
        bar.pack(fill="x", padx=16, pady=(6, 10))
        self.kind = ttk.Combobox(bar, font=(FONT, 10), values=KINDS, state="readonly", width=10)
        self.kind.current(0)
        self.acct = ttk.Combobox(bar, font=(FONT, 10), state="readonly", width=10)
        for ctrl in (self.kind, self.acct):
            ctrl.pack(side="left", padx=(0, 8))
            ctrl.bind("<<ComboboxSelected>>", self.filter)
        tk.Label(bar, text="搜索", font=(FONT, 10), fg=SUB, bg=BG).pack(side="left", padx=(8, 5))
        self.term = tk.StringVar()
        self.entry = tk.Entry(
            bar,
            textvariable=self.term,
            font=(FONT, 11),
            fg=FG,
            bd=0,
            highlightthickness=1,
            highlightbackground="#cad9de",
            highlightcolor=KEY,
            width=12,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.deep = tk.BooleanVar()
        tk.Checkbutton(
            bar,
            text="包含正文",
            variable=self.deep,
            font=(FONT, 10),
            bg=BG,
            fg=FG,
            activebackground=BG,
            command=self.filter,
        ).pack(side="left", padx=6)
        make_button(bar, "清空", self.reset).pack(side="right")
        self.term.trace_add("write", self.schedule)
        self.entry.bind("<Return>", self.filter)
        root.bind("<Escape>", lambda e: self.reset())
        root.bind("<Control-f>", lambda e: self.entry.focus_set())
        root.bind("<F5>", lambda e: self.reload())

        split = tk.PanedWindow(
            root, orient="horizontal", sashwidth=8, bg=BG, bd=0, opaqueresize=True
        )
        split.pack(fill="both", expand=True, padx=16)
        left, right = tk.Frame(split, bg="white"), tk.Frame(split, bg="white")
        split.add(left, minsize=px(295), width=min(px(555), int(w * 0.44)), stretch="always")
        split.add(right, minsize=px(290), stretch="always")
        self.tree = ttk.Treeview(
            left,
            columns=("when", "title", "account"),
            show="headings",
            selectmode="browse",
            height=6,
        )
        for col, label, size, fixed in (
            ("when", "最近更新", 112, True),
            ("title", "会话标题", 320, False),
            ("account", "创建账号", 84, True),
        ):
            self.tree.heading(col, text=label, anchor="w")
            self.tree.column(col, width=px(size), minwidth=px(54), stretch=not fixed)
        self.tree.tag_configure("even", background="#f7fafb")
        scroll = ttk.Scrollbar(left, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.pick)

        self.head = tk.Label(
            right, text="请选择左侧会话", font=(FONT, 12, "bold"), anchor="w", fg=FG, bg="white", width=1
        )
        self.head.pack(fill="x", padx=14, pady=(12, 4))
        self.details = tk.Label(
            right, bg="white", font=(FONT, 9), fg=SUB, justify="left", anchor="w", width=1
        )
        self.details.pack(fill="x", padx=14, pady=(0, 10))
        buttons = tk.Frame(right, bg="white")
        buttons.pack(side="bottom", fill="x", padx=12, pady=10)
        self.launch = make_button(buttons, "在终端继续", self.resume, True)
        self.launch.pack(side="right")
        self.copy = make_button(buttons, "复制恢复命令", self.copy_cmd)
        self.copy.pack(side="right", padx=(0, 8))
        self.down = make_button(buttons, "到末尾", lambda: self.body.yview_moveto(1))
        self.down.pack(side="left")
        box = tk.Frame(right, bg="#f8fafb", bd=0)
        box.pack(fill="both", expand=True)
        self.body = tk.Text(
            box,
            bg="#f8fafb",
            fg=FG,
            font=(FONT, 10),
            wrap="char",
            width=2,
            height=2,
            padx=14,
            pady=10,
            spacing2=3,
            bd=0,
            state="disabled",
            selectbackground="#a4dcd6",
        )
        scroll = ttk.Scrollbar(box, command=self.body.yview)
        scroll.pack(side="right", fill="y")
        self.body.configure(yscrollcommand=scroll.set)
        self.body.pack(fill="both", expand=True)
        for who, color in (("你", "#85511d"), ("Codex", KEY)):
            self.body.tag_configure(
                who, foreground=color, font=(FONT, 10, "bold"), spacing1=10, spacing3=4
            )
        self.body.tag_configure("hit", background="#ffe18d")
        self.status = tk.Label(root, font=(FONT, 9), anchor="w", fg=SUB, bg=BG)
        self.status.pack(fill="x", padx=16, pady=8)
        self.reload()

    def reload(self):
        try:
            self.data = sessions()
        except (OSError, sqlite3.Error) as err:
            self.data = {}
            messagebox.showerror("未能读取本机索引", str(err), parent=self.root)
        accounts = sorted(set(v["account"] for v in self.data.values()))
        self.acct["values"] = [ALL] + accounts
        if self.acct.get() not in accounts:
            self.acct.current(0)
        totals = Counter(v["kind"] for v in self.data.values())
        self.stats.config(text="     ".join(f"{k}  {totals[k]}" for k in KINDS[:-1]))
        self.filter()

    def schedule(self, *_):
        if self.pending:
            self.root.after_cancel(self.pending)
        self.pending = self.root.after(280, self.filter)

    def reset(self):
        self.kind.current(0)
        self.acct.current(0)
        self.deep.set(False)
        self.term.set("")
        self.filter()

    def filter(self, *_):
        if self.pending:
            self.root.after_cancel(self.pending)
            self.pending = None
        old = self.current
        self.show(None)
        self.tree.delete(*self.tree.get_children())
        needle = self.term.get().strip().casefold()
        acc, kind = self.acct.get(), self.kind.get()
        hits, warning = set(), ""
        if self.deep.get() and needle:
            try:
                hits = search_bodies(needle)
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                warning = "正文检索暂不可用，已按标题和目录查找。"
        count = 0
        for ident, r in self.data.items():
            if kind != KINDS[-1] and r["kind"] != kind:
                continue
            if acc != ALL and r["account"] != acc:
                continue
            if needle not in r["search"] and ident not in hits:
                continue
            self.tree.insert(
                "",
                "end",
                iid=ident,
                values=(r["when"][-11:], r["title"][:140], r["account"]),
                tags=("even",) if count % 2 else (),
            )
            count += 1
        self.status.config(
            text=f"找到 {count} 条     " + (warning or "可搜索标题、项目目录、日期或 ID。账号按首次出现顺序编号，早期记录没有账号标记。")
        )
        if old and self.tree.exists(old):
            self.tree.selection_set(old)
            self.tree.focus(old)
            self.tree.see(old)
        elif not count:
            self.head.config(text="没有匹配的记录，请调整筛选条件")

    def pick(self, *_):
        selection = self.tree.selection()
        if selection and selection[0] != self.current:
            self.show(selection[0])

    def show(self, ident):
        self.current = ident
        self.body.config(state="normal")
        self.body.delete("1.0", "end")
        self.head.config(text="请选择左侧会话")
        self.details.config(text="点击会话后在本机查看文字消息，勾选“包含正文”可全文搜索。")
        self.copy.config(state="disabled")
        self.launch.config(state="disabled")
        if ident:
            r = self.data[ident]
            self.head.config(text=r["title"][:160])
            self.details.config(
                text=f"{r['when']}    ·    {r['account']}    ·    {r['kind']}\n{r['cwd']}\n{ident}"
            )
            if r["kind"] != KINDS[2] and not r["archived"]:
                self.copy.config(state="normal")
                self.launch.config(state="normal")
            else:
                self.body.insert("end", "辅助任务和归档会话仅供查看。\n")
            n = 0
            try:
                for who, body in messages(ident):
                    n += 1
                    self.body.insert("end", who + "\n", who)
                    self.body.insert("end", body + "\n\n")
                if not n:
                    self.body.insert("end", "本条记录没有可显示的文字消息。")
            except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as err:
                self.body.insert("end", f"暂时无法显示正文（{type(err).__name__}），可刷新重试。")
        self.body.config(state="disabled")
        self.body.yview_moveto(0)
        needle = self.term.get().strip()
        if ident and needle and self.deep.get():
            loc = self.body.search(needle, "1.0", stopindex="end", nocase=True)
            if loc:
                self.body.tag_add("hit", loc, loc + f"+{len(needle)}c")
                self.body.see(loc)

    def copy_cmd(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("codex resume --no-daemon " + self.current)
        self.status.config(text="命令已复制。请在项目目录中运行，发送消息前检查当前账号。")

    def resume(self):
        r = self.data[self.current]
        folder = r["cwd"]
        if not re.match(r"^[A-Za-z]:[\\/]", folder) or not Path(folder).is_dir():
            folder = filedialog.askdirectory(
                parent=self.root, mustexist=True, title="原工作目录不可用，请选择现在的项目目录"
            )
            if not folder:
                return
            folder = os.path.normpath(folder)
        if not messagebox.askokcancel(
            "确认继续此会话",
            f"{r['title'][:72]}\n{r['account']}  ·  {r['when']}\n工作目录   {folder}\n\n"
            "终端将使用当前登录的 Codex 账号。继续发送消息时，旧对话内容可能随请求提交到该账号。"
            "请确认账号和路径正确，且该会话未在其他窗口运行。",
            parent=self.root,
            default="cancel",
        ):
            return
        try:
            new_console(r["id"], folder)
        except (OSError, ValueError) as err:
            messagebox.showerror("无法启动", str(err), parent=self.root)


def run():
    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    Browser(root)
    root.mainloop()
