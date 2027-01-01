"""Secondary views for project settings, annotations, backups and the activity log."""

from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import __version__, archives, locations
from .details import inspect_items
from .storage import catalog
from .dialogs import modal, button, BG, SUB, FG, KEY, FONT
from .theme import apply_theme


def heading(win, value, small=False):
    tk.Label(win, text=value, bg=BG, fg=SUB if small else FG, justify="left", anchor="w",
             wraplength=640, font=(FONT, 10) if small else (FONT, 13, "bold")).pack(
        anchor="w", fill="x", padx=16, pady=(10, 5))


def field(win, title, initial):
    line = tk.Frame(win, bg=BG)
    line.pack(fill="x", padx=16, pady=5)
    tk.Label(line, text=title, bg=BG, fg=SUB, width=15, anchor="w",
             font=(FONT, 10)).pack(side="left")
    value = tk.StringVar(value=initial)
    tk.Entry(line, textvariable=value, width=45, font=(FONT, 10), relief="flat").pack(
        side="left", fill="x", expand=True, ipady=5)
    return value


def themed(app, win):
    apply_theme(win, app.registry.prefs["dark"])


def thread_info(app):
    if not app.current:
        return
    row = app.data[app.current]
    win = modal(app.root, "会话详情")
    heading(win, row["title"][:120])
    fields = [("创建者", row["account"]), ("历史来源", row["profile"].name),
              ("会话类型", row["kind"]), ("更新时间", row["when"]), ("项目目录", row["cwd"])]
    if row["original"] != row["cwd"]:
        fields.append(("原始目录", row["original"]))
    fields += [("会话 ID", row["id"]), ("标签", row["refs"].get("tags")),
               ("备注", row["refs"].get("note"))]
    view = tk.Text(win, relief="flat", padx=16, pady=14, width=68, height=16, wrap="char",
                   font=(FONT, 10), spacing2=4)
    view.pack(fill="both", expand=True, padx=16, pady=6)
    view.insert("end", "\n\n".join(label+"    "+str(value) for label, value in fields if value))
    view.configure(state="disabled")
    button(win, "完成", win.destroy, True).pack(anchor="e", padx=16, pady=12)
    themed(app, win)


def edit_thread(app):
    key = app.current
    if not key:
        return
    row = app.data[key]
    notes = row["refs"]
    win = modal(app.root, "整理会话")
    heading(win, row["title"][:80])
    tags = field(win, "标签", notes.get("tags", ""))
    author = field(win, "创建者标注", notes.get("author", ""))
    heading(win, "标注仅供查找，不参与身份核对。留空可移除。", True)
    heading(win, "我的备注")
    editor = tk.Text(win, width=60, height=8, font=(FONT, 10), wrap="char", relief="flat")
    editor.insert("1.0", notes.get("note", ""))
    editor.pack(fill="both", expand=True, padx=16)

    def save():
        note = editor.get("1.0", "end-1c")
        if len(note) > 8000 or len(tags.get()) > 512 or len(author.get()) > 64:
            messagebox.showwarning("文字过长", "备注最多 8000 字，标签 512 字，标注 64 字。", parent=win)
            return
        if app.save(lambda: app.registry.annotate(key, note=note, tags=tags.get(), author=author.get())):
            win.destroy()
            app.refresh_rows()

    button(win, "保存", save, True).pack(pady=12)
    themed(app, win)


def edit_project(app):
    row = app.focus_record()
    if not row:
        messagebox.showinfo("选择项目", "请先选择一个项目或会话。", parent=app.root)
        return
    key = row["project"]
    project = app.registry.projects.get(key, {})
    win = modal(app.root, "项目设置")
    heading(win, "项目设置")
    heading(win, "原始路径　" + row["original"], True)
    alias = field(win, "显示名称", project.get("alias", ""))
    folder = field(win, "迁移后的目录", project.get("folder", ""))

    def browse():
        path = filedialog.askdirectory(parent=win, mustexist=True)
        if path:
            folder.set(path)

    button(win, "重新选择目录", browse).pack(anchor="e", padx=16, pady=4)
    heading(win, "默认新会话账号", True)
    profiles = [p for p in app.registry.profiles.values() if p.runnable]
    names = ["使用顶部当前账号", *(p.name for p in profiles)]
    keys = ["", *(p.key for p in profiles)]
    combo = ttk.Combobox(win, state="readonly", values=names, font=(FONT, 10))
    combo.current(keys.index(project["default"]) if project.get("default") in keys else 0)
    combo.pack(fill="x", padx=16)
    heading(win, "默认账号用于新会话。接手项目始终使用顶部所选账号，继续原会话使用原来源。"
            "路径留空可撤销迁移，不会移动文件。", True)

    def save():
        new = folder.get().strip()
        if new and (not Path(new).is_absolute() or not Path(new).is_dir()):
            messagebox.showerror("路径无效", "请选择可用的绝对目录。", parent=win)
            return
        if app.save(lambda: app.registry.project(key, alias=alias.get().strip(), folder=new,
                                                  default=keys[combo.current()])):
            win.destroy()
            app.refresh_rows()

    button(win, "保存项目设置", save, True).pack(pady=12)
    themed(app, win)


def storage_settings(app, parent):
    registry = app.registry
    win = modal(parent, "存储位置")
    win.protocol("WM_DELETE_WINDOW", lambda: None if app.busy else win.destroy())
    heading(win, "新账号与恢复的备份")
    heading(win, "新账号的完整 Codex 目录会保存在这里，可能包含凭据。请选择本人专用的本地文件夹。"
            "已有账号和备份的位置保持不变。", True)
    path = field(win, "默认保存位置", str(registry.data_root))
    row = tk.Frame(win, bg=BG)
    row.pack(fill="x", padx=16, pady=6)

    def choose():
        value = filedialog.askdirectory(parent=win, mustexist=True, title="选择本机专用数据目录")
        if value:
            path.set(value)

    def save():
        if app.save(lambda: registry.set_data_root(path.get().strip())):
            path.set(str(registry.data_root))
            messagebox.showinfo("已保存", "新账号和以后恢复的备份将使用此位置。", parent=win)

    button(row, "使用 D 盘", lambda: path.set(r"D:\CodexHistory")).pack(side="left")
    button(row, "选择文件夹", choose).pack(side="left", padx=8)
    button(row, "恢复默认", lambda: path.set(str(registry.root))).pack(side="left")
    button(row, "保存位置", save, True).pack(side="right")

    heading(win, "迁移已有数据")
    heading(win, "一次迁移一个目录。请先关闭对应账号的终端和编辑器。登录和数据库保留在原处，"
            "迁移后通过 Windows 目录联接继续使用原路径。", True)
    profiles = [p for p in registry.sources if p.runnable]
    selectors = tk.Frame(win, bg=BG)
    selectors.pack(fill="x", padx=16, pady=6)
    accounts = ttk.Combobox(selectors, state="readonly", font=(FONT, 10),
                            values=[p.name for p in profiles])
    accounts.current(profiles.index(registry.current))
    accounts.pack(side="left", fill="x", expand=True)
    kinds = ttk.Combobox(selectors, state="readonly", font=(FONT, 10),
                         values=list(locations.FOLDERS.values()), width=17)
    kinds.current(0)
    kinds.pack(side="left", padx=(8, 0))
    detail = tk.Label(win, text="", bg=BG, fg=FG, anchor="w", justify="left",
                      height=3, wraplength=app.px(550), font=(FONT, 10))
    detail.pack(fill="x", padx=16, pady=4)
    actions = tk.Frame(win, bg=BG)
    actions.pack(fill="x", padx=16, pady=(4, 15))
    generation = 0

    def selection():
        return profiles[accounts.current()], list(locations.FOLDERS)[kinds.current()]

    def refresh(*_):
        nonlocal generation
        generation += 1
        current = generation
        profile, name = selection()
        move.config(state="disabled")
        restore.config(state="disabled")
        detail.config(text="正在统计目录大小…")

        def measured(result, error):
            if not win.winfo_exists() or current != generation:
                return
            if error:
                detail.config(text=str(error))
                return
            folder, size = result
            relocated = folder != profile.home / name
            label = "已迁移" if relocated else "原位置"
            detail.config(text=f"{label}   ·   {size / 2**20:,.1f} MiB\n{folder}")
            if size or relocated:
                (restore if relocated else move).config(state="normal")

        app.background(lambda: locations.measure(profile, name), measured)

    def transfer(back=False):
        if app.busy or registry.read_only:
            return
        profile, name = selection()
        if any(key == profile.key for key, _ in app.terminals.launches()):
            messagebox.showwarning("终端仍在运行", "请先关闭此账号的终端。", parent=win)
            return
        destination = None
        if not back:
            suggested = registry.data_root if registry.data_root != registry.root else Path("D:/")
            directory = filedialog.askdirectory(parent=win, mustexist=True, title="选择迁移目标的上级目录",
                                                initialdir=str(suggested if suggested.is_dir() else Path.home()))
            if not directory:
                return
            destination = Path(directory)
            if destination == destination.parent:
                destination /= "CodexHistory"
            if any(destination.resolve().is_relative_to(p.home.resolve()) for p in registry.sources):
                messagebox.showerror("位置无效", "请勿迁移到账号或历史目录中。", parent=win)
                return
        target = destination / "history" if destination else profile.home / name
        reminder = "移回后会在原磁盘保留目录联接，以兼容 CLI 已记录的路径。请勿删除联接。\n" if back else ""
        if not messagebox.askokcancel(
                "确认移回" if back else "确认迁移",
                f"账号　{profile.name} · {locations.FOLDERS[name]}\n{detail['text']}\n\n"
                f"目标位置　{target}\n\n{reminder}请选择可信的本地磁盘，操作期间请勿启动 Codex。"
                "复制校验完成后会单独询问是否删除旧副本。", parent=win, default="cancel"):
            return
        for control in (accounts, kinds, move, restore, close):
            control.config(state="disabled")
        detail.config(text="正在复制和校验文件，请保持窗口打开…")

        def finish(error=None):
            accounts.config(state="readonly")
            kinds.config(state="readonly")
            close.config(state="normal")
            app.reload()
            refresh()
            if error:
                messagebox.showerror("存储操作未完成", str(error), parent=win)

        def moved(result):
            if messagebox.askyesno(
                    "迁移完成，是否释放原磁盘空间？",
                    f"正在使用　{result.active}\n\n旧副本　{result.previous}\n\n"
                    "是否再次校验并永久删除旧副本？选“否”保留该副本，磁盘占用不会减少。",
                    parent=win, icon="warning", default="no"):
                detail.config(text="正在复核并清理旧副本…")
                app.task("正在复核旧副本…", result.remove_previous, lambda _: finish(), finish)
            else:
                finish()

        app.task("正在迁移数据…", lambda: locations.relocate(profile, name, destination), moved, finish)

    move = button(actions, "迁移到…", transfer, True)
    move.pack(side="left")
    restore = button(actions, "移回原处", lambda: transfer(True))
    restore.pack(side="left", padx=8)
    close = button(actions, "完成", win.destroy)
    close.pack(side="right")
    for picker in (accounts, kinds):
        picker.bind("<<ComboboxSelected>>", refresh)
    themed(app, win)
    refresh()
    parent.wait_window(win)
    parent.grab_set()


def settings(app):
    win = modal(app.root, f"设置与数据 · Codex History {__version__}")
    prefs = app.registry.prefs
    heading(win, "外观与自动刷新")
    dark = tk.BooleanVar(value=prefs["dark"])
    tk.Checkbutton(win, text="深色模式", variable=dark, bg=BG, fg=FG, font=(FONT, 10)).pack(
        anchor="w", padx=16)
    refresh = field(win, "账号检查（秒）", prefs["refresh"])
    watch = field(win, "历史刷新（秒）", prefs["watch"])
    heading(win, "输入 0 可关闭。账号检查最短 60 秒，历史刷新最短 3 秒。"
            "账号检查会通过 Codex 查询当前状态和用量，不自动切换或提交对话。", True)

    def save():
        try:
            a, b = int(refresh.get()), int(watch.get())
            if (a and not 60 <= a <= 86400) or (b and not 3 <= b <= 86400):
                raise ValueError()
        except ValueError:
            messagebox.showerror("刷新间隔无效", "请输入有效的整数秒，最大为 86400。", parent=win)
            return
        if app.save(lambda: app.registry.preferences(dark=dark.get(), refresh=a, watch=b)):
            win.destroy()
            app.reconfigure()

    heading(win, "历史与配置")
    heading(win, "ZIP 包含可读对话、工具摘要、会话整理、交接关联和项目设置。"
            "不保存凭据文件、原数据库、图片原件或 Codex 配置。"
            "正文仍可能含私人信息，备份未加密，请妥善保管。", True)
    bar = tk.Frame(win, bg=BG)
    bar.pack(fill="x", padx=16, pady=14)

    def do_backup():
        if not app.catalog_ready or app.busy:
            return
        file = filedialog.asksaveasfilename(parent=win, defaultextension=".zip",
                                            filetypes=[("Codex History 备份", "*.zip")])
        if not file:
            return
        win.destroy()
        registry = app.registry

        def scanned(result):
            rows, warnings = result
            if registry.unavailable:
                warnings.append("部分来源的登记异常。")
            if warnings and not messagebox.askokcancel(
                    "部分来源不可用", "只能备份当前可读取的来源。仍要继续吗？\n" + "\n".join(warnings),
                    parent=app.root, default="cancel"):
                return
            app.task("正在生成并校验本机备份…", lambda: archives.backup(registry, rows, file),
                     lambda n: messagebox.showinfo("备份完成", f"已备份 {n} 条记录。\n{file}", parent=app.root))

        app.task("正在重新核对备份来源…", lambda: catalog(registry.sources), scanned)

    def do_restore():
        file = filedialog.askopenfilename(parent=win, filetypes=[("Codex History 备份", "*.zip")])
        if not file:
            return
        answer = messagebox.askyesnocancel(
            "恢复可信的本地备份",
            "将新增只读历史副本，保留已有记录和登录状态。\n\n"
            "同时恢复主题、定时设置、新账号的代理默认值与缺失的项目配置吗？\n"
            "选“否”只导入历史、标签、备注和交接关联。",
            parent=win, default="cancel")
        if answer is None:
            return
        win.destroy()

        def finished(count):
            app.update_profiles()
            app.reload()
            app.reconfigure()
            messagebox.showinfo("恢复完成", f"已导入 {count} 条只读记录，可按“来源”筛选。", parent=app.root)

        app.task("正在校验并导入备份…", lambda: archives.restore(app.registry, file, answer), finished)

    backup_btn = button(bar, "备份到 ZIP", do_backup)
    backup_btn.pack(side="left")
    if not app.catalog_ready:
        backup_btn.config(state="disabled")
        heading(win, "历史尚未加载完成，请返回主窗口，待加载完成后再打开设置备份。", True)
    button(bar, "恢复备份", do_restore).pack(side="left", padx=8)
    if not app.registry.read_only:
        button(bar, "存储位置", lambda: storage_settings(app, win)).pack(side="left")
    button(bar, "保存设置", save, True).pack(side="right")
    themed(app, win)


def export(app):
    if not app.current or app.busy:
        return
    row = app.data[app.current]
    file = filedialog.asksaveasfilename(
        parent=app.root, title="导出会话文字和工具摘要", initialfile="Codex-" + row["id"][:8],
        defaultextension=".md", filetypes=[("Markdown", "*.md"), ("JSON", "*.json"), ("HTML", "*.html")])
    if file:
        app.task("导出中…", lambda: archives.export_session(row, file),
                 lambda _: app.status.config(text=f"已导出至 {file}"))


def relations(app):
    key = app.current
    pairs = app.registry.related(key)
    if not pairs:
        return
    win = modal(app.root, "关联会话")
    heading(win, "交接记录")
    keys = []
    listing = tk.Listbox(win, width=76, height=8, font=(FONT, 10))
    listing.pack(fill="both", expand=True, padx=16)
    for dest, source in pairs:
        target = source if key == dest else dest
        keys.append(target)
        row = app.data.get(target)
        text = (f"{row['profile'].name}  ·  {row['when']}  ·  {row['title']}" if row else
                "暂不可用 · " + target[-36:])
        listing.insert("end", ("接手自　" if key == dest else "交接到　") + text)
    listing.selection_set(0)

    def jump():
        if listing.curselection():
            ref = keys[listing.curselection()[0]]
            if ref not in app.data:
                messagebox.showinfo("来源不可用", "请重新接入来源或刷新历史。", parent=win)
                return
            win.destroy()
            app.select_row(ref)

    button(win, "查看会话", jump, True).pack(pady=12)
    themed(app, win)


def inspect_dialog(app):
    if not app.current or app.busy:
        return
    row = app.data[app.current]

    def open_items(data):
        images, tools, _ = data
        win = modal(app.root, "图片附件与工具调用")
        heading(win, f"图片 {len(images)}   ·   工具调用 {len(tools)}")
        display = tk.Text(win, wrap="char", height=18, width=78, font=(FONT, 10), relief="flat",
                          padx=12, pady=10)
        display.pack(fill="both", expand=True, padx=12)
        display.insert("end", "\n\n".join(tools) or "本条记录没有可显示的工具调用。")
        display.configure(state="disabled")
        if images:
            bar = tk.Frame(win, bg=BG)
            bar.pack(fill="x", padx=12, pady=8)
            choices = ttk.Combobox(bar, state="readonly", values=[im.label for im in images], width=44)
            choices.pack(side="left", fill="x", expand=True)
            choices.current(0)

            def show():
                ref = images[choices.current()]
                def ready(image, error):
                    if not win.winfo_exists():
                        return
                    if error:
                        messagebox.showinfo("无法预览", "请检查本机图片、格式及 Pillow 依赖。", parent=win)
                        return
                    from PIL import ImageTk
                    viewer = modal(win, ref.label)
                    view = tk.Label(viewer, bg=BG)
                    view.image = ImageTk.PhotoImage(image, master=viewer)
                    view.configure(image=view.image)
                    view.pack(padx=8, pady=8)
                    viewer.bind("<Escape>", lambda _: viewer.destroy())
                    win.wait_window(viewer)
                    win.grab_set()

                size = (min(1200, win.winfo_screenwidth()-100), min(850, win.winfo_screenheight()-180))
                app.background(lambda: ref.thumbnail(size), ready)

            button(bar, "预览所选图片", show).pack(side="right", padx=(8, 0))
        heading(win, "工具记录只读，不执行命令，也不下载远程图片。", True)
        themed(app, win)

    app.task("读取图片和工具记录…", lambda: inspect_items(row), open_items)
