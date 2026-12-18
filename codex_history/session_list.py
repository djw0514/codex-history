"""A two-line history list. Only the rows in the viewport allocate Tk drawing items."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
import tkinter as tk
from tkinter.font import Font

from .theme import FG, KEY, SUB, MUTED, LINE, SOFT, style_color, FONT
from .widgets import ICONS, plate


class SessionList(tk.Canvas):
    def __init__(self, parent, app):
        super().__init__(parent, height=1, width=1, highlightthickness=0, bd=0,
                         bg="white", takefocus=True, yscrollincrement=1)
        self.app = app
        self.dark = False
        self.nodes = {}
        self.children_by_key = defaultdict(list)
        self.open = set()
        self.groups = {}
        self.collapsed = set()
        self.current = self.hover = None
        self.visible, self.positions, self.starts = [], {}, []
        self.total = 0
        self.row_h, self.group_h = app.px(63), app.px(39)
        self.head = Font(self, family=FONT, size=10)
        self.bold = Font(self, family=FONT, size=10, weight="bold")
        self.caption = Font(self, family=FONT, size=9)
        self.tile = {}
        self._draw_id = None
        self.bind("<Configure>", self._resize)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<ButtonPress-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._motion)
        self.bind("<FocusIn>", self.request_paint)
        self.bind("<FocusOut>", self.request_paint)
        for key in ("Up", "Down", "Left", "Right", "Prior", "Next", "Home", "End", "Return", "space"):
            self.bind(f"<{key}>", self._key)

    def destroy(self):
        if self._draw_id:
            self.after_cancel(self._draw_id)
            self._draw_id = None
        super().destroy()

    def rebuild(self, items, grouped):
        top = max(0, self.canvasy(0))
        anchor = self._at(top)
        gap = top - self.starts[self.positions[anchor]] if anchor else 0
        previous = self.current
        self.current = self.hover = None
        self.groups.clear()
        self.children_by_key.clear()
        self.nodes.clear()
        self.open.clear()
        by_project = {}
        for key in items:
            parent = ""
            if grouped:
                p = self.app.data[key]["project"]
                if p not in by_project:
                    header = f"project:{len(by_project)}"
                    by_project[p] = header
                    self.groups[header] = p
                    self.children_by_key[""].append(header)
                    self.nodes[header] = ""
                    if p not in self.collapsed:
                        self.open.add(header)
                parent = by_project[p]
            self.children_by_key[parent].append(key)
            self.nodes[key] = parent
        self._layout()
        if anchor in self.positions and previous in self.nodes:
            self.yview_moveto((self.starts[self.positions[anchor]] + gap) / self.total)
        else:
            self.yview_moveto(0)

    def _layout(self):
        self.visible, self.positions, self.starts = [], {}, []
        self.total = 0

        def add(key):
            self.positions[key] = len(self.visible)
            self.starts.append(self.total)
            self.visible.append(key)
            self.total += self.group_h if key in self.groups else self.row_h

        for key in self.children_by_key[""]:
            add(key)
            if key in self.open:
                for sub in self.children_by_key[key]:
                    add(sub)
        self.configure(scrollregion=(0, 0, 1, self.total))
        self.request_paint()

    def get_children(self, key=""):
        return tuple(self.children_by_key.get(key, ()))

    def parent(self, key):
        return self.nodes[key]

    def exists(self, key):
        return key in self.nodes

    def selection(self):
        return (self.current,) if self.current else ()

    def selection_set(self, key):
        if key not in self.nodes or (key not in self.groups and key not in self.app.data):
            return
        self.current = key
        self.see(key)
        self.request_paint()
        self.app.pick()

    def see(self, key):
        parent = self.nodes.get(key)
        if parent and parent not in self.open:
            self._fold(parent)
        if key not in self.positions:
            return
        y = self.starts[self.positions[key]]
        top = self.canvasy(0)
        h = self.group_h if key in self.groups else self.row_h
        viewport = max(h, self.winfo_height())
        if y < top:
            self.yview_moveto(y / self.total)
        elif y+h > top+viewport:
            self.yview_moveto((y+h-viewport) / self.total)
        self.request_paint()

    def _fold(self, key):
        if key in self.open:
            self.open.remove(key)
            self.collapsed.add(self.groups[key])
        else:
            self.open.add(key)
            self.collapsed.discard(self.groups[key])
        self._layout()

    def _at(self, y):
        offset = self.canvasy(y)
        return self.visible[bisect_right(self.starts, offset)-1] if 0 <= offset < self.total else None

    def _motion(self, event):
        key = None if event.type == tk.EventType.Leave else self._at(event.y)
        if key != self.hover:
            self.hover = key
            self.configure(cursor="hand2" if key else "")
            self.request_paint()

    def _click(self, event):
        key = self._at(event.y)
        if key:
            self.focus_set()
            if key in self.groups:
                self._fold(key)
            self.selection_set(key)

    def _key(self, event):
        if not self.visible:
            return "break"
        key = self.current
        name = event.keysym
        if name in ("Return", "space", "Left", "Right") and key in self.groups:
            if name in ("Return", "space") or (name == "Left") == (key in self.open):
                self._fold(key)
            elif name == "Right":
                self.selection_set(self.children_by_key[key][0])
        elif name == "Left" and self.nodes.get(key):
            self.selection_set(self.nodes[key])
        elif name not in ("Return", "space", "Left", "Right"):
            step = max(1, self.winfo_height()//self.row_h)
            amount = {"Home": -len(self.visible), "End": len(self.visible), "Prior": -step,
                      "Next": step, "Up": -1, "Down": 1}[name]
            i = max(0, min(len(self.visible)-1, self.positions.get(key, -1)+amount))
            self.selection_set(self.visible[i])
        return "break"

    def _wheel(self, event):
        self.scroll("scroll", -round(event.delta * self.row_h / 60), "units")
        return "break"

    def scroll(self, *args):
        self.hover = None
        self.yview(*args)
        self.request_paint()

    def _resize(self, *_):
        self.tile.clear()
        self.request_paint()

    def repaint(self, dark):
        self.dark = dark
        self.configure(bg=style_color("white", dark))
        self._resize()

    def request_paint(self, *_):
        if not self._draw_id:
            self._draw_id = self.after_idle(self._paint)

    @staticmethod
    def _fit(text, face, width):
        if width < 15:
            return ""
        text = text[:180]
        if face.measure(text) <= width:
            return text
        a, b = 0, len(text)
        while b-a > 1:
            mid = (a+b)//2
            if face.measure(text[:mid]+"…") <= width:
                a = mid
            else:
                b = mid
        return text[:a]+"…"

    def _paint(self):
        self._draw_id = None
        self.delete("all")
        width = self.winfo_width()
        if width < 40:
            return
        c = lambda ink: style_color(ink, self.dark)
        px = self.app.px
        top = self.canvasy(0)
        bottom = top+self.winfo_height()
        now = date.today()
        today, yesterday = now.isoformat(), (now - timedelta(days=1)).isoformat()
        first = max(0, bisect_right(self.starts, top)-1)
        if not self.visible:
            self.create_text(width//2, px(58), text="没有匹配的会话", font=self.head, fill=c(MUTED))
        for i in range(first, len(self.visible)):
            key, y = self.visible[i], self.starts[i]
            if y >= bottom:
                break
            selected = key == self.current
            group = key in self.groups
            h = self.group_h if group else self.row_h
            if selected or key == self.hover:
                fill = SOFT if selected else "#f2f6f7"
                look = (h, fill)
                if look not in self.tile:
                    self.tile[look] = plate(self, width-px(16), h-px(3), c(fill), radius=px(8))
                self.create_image(px(8), y+px(1), anchor="nw", image=self.tile[look])
            if group:
                p = self.groups[key]
                folder = self.app.projects.get(p, p)
                title = self.app.registry.projects.get(p, {}).get("alias") or Path(folder).name or folder
                self.create_text(px(24), y+h//2, text="\ue70d" if key in self.open else "\ue76c",
                                 font=(ICONS, 8), fill=c(SUB))
                self.create_text(px(40), y+h//2, text=self._fit(title, self.bold, width-px(95)),
                                 anchor="w", font=self.bold, fill=c(FG))
                self.create_text(width-px(22), y+h//2, text=str(len(self.children_by_key[key])),
                                 anchor="e", font=("Segoe UI", 10), fill=c(MUTED))
                continue
            r = self.app.data.get(key)
            if not r:
                continue
            x = px(26) if self.nodes[key] else px(21)
            edge = width-px(20)
            for flag, glyph, color in (("star", "\ue735", "#b47b18"), ("pin", "\ue718", SUB)):
                if r["refs"].get(flag):
                    self.create_text(edge, y+px(20), text=glyph, anchor="e", fill=c(color), font=(ICONS, 11))
                    edge -= px(21)
            face = self.bold if selected else self.head
            self.create_text(x, y+px(20), anchor="w", text=self._fit(r["title"], face, edge-x-px(4)),
                             fill=c("#075e52" if selected else FG), font=face)
            when = r["when"].replace(today+" ", "今天 ").replace(yesterday+" ", "昨天 ")
            if when.startswith(today[:4] + "-"):
                when = when[5:]
            self.create_text(width-px(20), y+px(43), anchor="e", text=when, font=self.caption, fill=c(SUB))
            edge = width-px(30)-self.caption.measure(when)
            if key in self.app.last_active:
                self.create_text(edge, y+px(43), anchor="e", text="● 运行中", font=self.caption, fill=c(KEY))
                edge -= px(65)
            who = r["account"]
            if not self.nodes[key]:
                who = (r["alias"] or Path(r["cwd"]).name or r["kind"])+"   ·   "+who
            self.create_text(x, y+px(43), anchor="w", text=self._fit(who, self.caption, edge-x),
                             fill=c(SUB), font=self.caption)
