"""Non-blocking polling for the desktop app. All UI state is applied on Tk's thread."""

from datetime import date, datetime
import sqlite3
import time
from tkinter import messagebox

from .accounts import inspect_account, LoginExpired
from .fingerprints import Probe, Store
from .runtime import scan
from .sandbox import prepare_profiles
from .sandbox_watch import inspect_terminals
from .storage import catalog
from .theme import apply_theme, markdown_style


class Monitor:
    def init_fingerprints(self):
        self.fingerprint_store = Store(self.registry.root)
        self.probes = {}
        self.probe_notes = {}
        self.probe_due = {}
        self.probe_day = date.today()
        self.probe_start = time.monotonic() + 20

    def refresh_fingerprint(self, key):
        manager = self.manager
        if manager and not manager.busy and manager.selected and manager.selected.key == key:
            manager.show_fingerprint(manager.selected)

    def start_fingerprint(self, profile, *, automatic=False):
        key = profile.key
        if (self.registry.read_only or not profile.runnable or key in self.probes
                or profile not in self.registry.sources or (self.manager and self.manager.busy)):
            return
        try:
            self.registry.require_registered(profile)
        except (OSError, ValueError, RuntimeError):
            self.probe_notes[key] = "账号登记已改变或不可用，已暂停检测。"
            self.refresh_fingerprint(key)
            return
        probe = self.probes[key] = Probe(profile, automatic)
        self.probe_notes.pop(key, None)
        self.refresh_fingerprint(key)

        def done(note, error):
            self.probes.pop(key, None)
            if error:
                note = "检测未完成，请检查本机记录或账号目录。"
            if note:
                self.probe_notes[key] = note
            self.refresh_fingerprint(key)

        self.background(lambda: probe.run(self.fingerprint_store), done)

    def poll_fingerprints(self, now):
        if not self.live or self.registry.read_only:
            return
        if not self.sync_registry():
            return
        if self.probes:
            for key in self.probes:
                self.refresh_fingerprint(key)
            return
        if now < self.probe_start or self.busy or self.batch_checks or (self.manager and self.manager.busy):
            return
        if date.today() != self.probe_day:
            self.probe_day = date.today()
            self.probe_due.clear()
        # Recheck signed-out and unavailable profiles later, independently of the quota timer.
        for profile in self.registry.sources:
            key = profile.key
            if not profile.runnable or now < self.probe_due.get(key, 0):
                continue
            self.probe_due[key] = now + 300
            try:
                if self.fingerprint_store.status(profile).due():
                    self.start_fingerprint(profile, automatic=True)
                    break
            except (OSError, sqlite3.Error):
                self.probe_notes[key] = "无法读取本机指纹记录，已暂停检测。"

    def sync_registry(self):
        """Never apply a new account selection underneath a confirmation dialog."""
        try:
            updated = self.registry.newer()
        except (OSError, ValueError, RuntimeError):
            self.status.config(text="账号登记暂不可用，已暂停自动检测。")
            return False
        for probe in self.probes.values():
            if probe.profile not in (updated or self.registry).sources:
                probe.stop()
        if updated is None:
            return True
        manager = self.manager
        grab = self.root.tk.call("grab", "current", self.root)
        if self.busy or (manager and manager.busy) or (grab and (not manager or str(grab) != str(manager.win))):
            return False
        for profile in self.registry.sources:
            if profile not in updated.sources:
                key = profile.key
                self.invalidate(key)
                for cache in (self.identities, self.alerts, self.checked, self.probe_notes,
                              self.probe_due, self.sandbox_states, self.sandbox_checks):
                    cache.pop(key, None)
        old_prefs = self.registry.prefs
        self.registry = updated
        self.update_profiles()
        if old_prefs != updated.prefs:
            self.reconfigure()
        if manager:
            selected = manager.selected
            manager.registry = updated
            manager.proxy_new.set(updated.prefs["proxy_new"])
            manager.refresh(selected.key if selected in updated.sources else updated.current.key)
        self.catalog_ready = False
        self.reload()
        self.background(updated.discover, self.show_retained)
        self.account_due = 0
        return True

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
            self.task("正在检查独立账号的代理和沙箱设置…", lambda: prepare_profiles(managed),
                      lambda result: self._start_polling(*result),
                      lambda _: self._start_polling(errors=["请在账号管理中检查代理和沙箱设置。"]))
        else:
            self._start_polling()

    def _start_polling(self, checks=None, errors=()):
        self.sandbox_checks.update(checks or {})
        if not self.registry.prefs["watch"]:
            self.reload()
        self.tick()
        if errors:
            messagebox.showwarning("部分账号配置未更新", "\n".join(errors), parent=self.root)

    def check_terminals(self):
        self.sandbox_due = time.monotonic() + 30
        self.sandbox_epoch += 1
        epoch = self.sandbox_epoch
        profiles, previous = self.registry.sources, self.sandbox_states
        launches = self.terminals.launches()

        def done(states, error):
            if error or epoch != self.sandbox_epoch:
                return
            self.sandbox_states = states
            if any(state.stale for state in states.values()):
                if not self.old_terminals.winfo_manager():
                    self.old_terminals.pack(side="bottom", fill="x", padx=8, pady=3)
            else:
                self.old_terminals.pack_forget()
            if self.manager and not self.manager.busy and self.manager.selected:
                self.manager.show_sandbox(self.manager.selected)

        self.background(lambda: inspect_terminals(profiles, previous, launches), done)

    def explain_old_terminals(self):
        names = [p.name for p in self.registry.sources
                 if p.key in self.sandbox_states and self.sandbox_states[p.key].stale]
        if names:
            messagebox.showinfo(
                "旧终端需重开", "以下账号有终端早于配置更新启动，可能仍在使用旧沙箱。\n\n"
                + "、".join(names) + "\n\n请等任务完成后退出旧终端，再从历史中继续原会话。",
                parent=self.root)
        self.check_terminals()

    def show_retained(self, homes, error):
        if homes and not self.registry.read_only:
            self.retained.config(text=f"可恢复 {len(homes)} 个账号")
            self.retained.pack(side="bottom", fill="x", padx=8, pady=3)
        else:
            self.retained.pack_forget()

    def tick(self):
        now = time.monotonic()
        self.poll_fingerprints(now)
        poll = self.registry.prefs["refresh"]
        watch = self.registry.prefs["watch"]
        if now >= self.sandbox_due and not self.busy and not (self.manager and self.manager.busy):
            self.check_terminals()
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
            if identity.method and previous != identity:
                self.probe_due.pop(key, None)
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
