"""Non-blocking polling for the desktop app. All UI state is applied on Tk's thread."""

from datetime import datetime
import time
from tkinter import messagebox

from .accounts import inspect_account, LoginExpired
from .proxy import apply_proxy
from .runtime import scan
from .storage import catalog
from .theme import apply_theme, markdown_style


class Monitor:
    def reconfigure(self):
        self.dark = self.registry.prefs["dark"]
        apply_theme(self.root, self.dark)
        markdown_style(self.body, self.dark)
        self.theme_toggle.config(text="\ue706" if self.dark else "\ue708")
        self.theme_toggle.tip = "切换至浅色模式" if self.dark else "切换至深色模式"
        self.account_due = self.history_due = 0

    def start_monitor(self):
        self.account_due = self.history_due = 0
        self.background(self.registry.discover, self.show_retained)
        managed = [p for p in self.registry.sources if p.managed]
        if managed and not self.registry.read_only:
            # Finish the one-time edits before any login check or console can load the file.
            self.task("正在检查独立账号的代理设置…", lambda: apply_proxy(managed),
                      lambda result: self._start_polling(result[1]),
                      lambda _: self._start_polling(["请在账号管理中检查系统代理设置。"]))
        else:
            self._start_polling()

    def _start_polling(self, errors=()):
        if not self.registry.prefs["watch"]:
            self.reload()
        self.tick()
        if errors:
            messagebox.showwarning("部分账号的代理配置未更新", "\n".join(errors), parent=self.root)

    def show_retained(self, homes, error):
        if homes and not self.registry.read_only:
            self.retained.config(text=f"可恢复 {len(homes)} 个账号")
            self.retained.pack(side="bottom", fill="x", padx=8, pady=3)
        else:
            self.retained.pack_forget()

    def tick(self):
        now = time.monotonic()
        poll = self.registry.prefs["refresh"]
        watch = self.registry.prefs["watch"]
        if poll and now >= self.account_due and not self.busy:
            self.account_due = now + poll
            self.check_all()
        if watch and now >= self.history_due and not self.scanning and not self.busy:
            self.history_due = now + watch
            self.scan_history()
        self.clock_timer = self.root.after(1000, self.tick)

    def scan_history(self):
        profiles = self.registry.sources
        generation = self.generation
        self.scanning = True
        old = self.stamp

        def work():
            stamp, busy = scan(profiles)
            return stamp, busy, catalog(profiles) if stamp != old else None

        def done(data, error):
            self.scanning = False
            if error or generation != self.generation or self.busy or self.root.tk.call("grab", "current"):
                return
            stamp, busy, items = data
            self.terminals.external = busy
            self.stamp = stamp
            if items is not None:
                self.apply_catalog(items)
            else:
                self.refresh_running()

        self.background(work, done)

    def invalidate(self, key):
        self.epochs[key] = self.epochs.get(key, 0) + 1
        return self.epochs[key]

    def record_status(self, profile, identity, error=None):
        key = profile.key
        previous = self.identities.get(key)
        self.checked[key] = datetime.now().strftime("%m-%d %H:%M:%S")
        if not identity or error:
            self.identities.pop(key, None)
            self.alerts[key] = str(error) if isinstance(error, LoginExpired) else "登录检查失败，暂不可用"
        else:
            self.identities[key] = identity
            self.alerts.pop(key, None)
            if previous and previous.method and previous != identity and identity.method:
                self.alerts[key] = "身份或工作区已改变，请核对"
            elif not identity.method:
                self.alerts[key] = "未登录或登录失效，可手动切换"
            elif identity.quota.warning:
                self.alerts[key] = identity.quota.warning
        if key in self.alerts:
            self.status.config(text=profile.name + "   " + self.alerts[key])
        if getattr(previous, "fingerprint", None) != getattr(identity, "fingerprint", None):
            self.refresh_rows()

    def check_all(self):
        if self.batch_checks or self.registry.read_only or (self.manager and self.manager.busy):
            return
        self.batch_checks = True
        waiting = [p for p in self.registry.sources if p.runnable]
        waiting.sort(key=lambda p: p != self.registry.current)

        def step():
            if not waiting:
                self.batch_checks = False
                return
            profile = waiting.pop(0)
            if profile.key not in self.registry.profiles or (self.manager and self.manager.busy):
                step()
                return
            epoch = self.epochs.get(profile.key, 0)

            def done(identity, error):
                if (self.epochs.get(profile.key, 0) == epoch
                        and self.registry.profiles.get(profile.key) == profile):
                    self.record_status(profile, identity, error)
                    if not self.busy:
                        self.update_profiles()
                    if self.manager and not self.manager.busy and self.manager.selected:
                        self.manager.refresh(self.manager.selected.key)
                step()

            self.background(lambda: inspect_account(profile), done)

        step()
