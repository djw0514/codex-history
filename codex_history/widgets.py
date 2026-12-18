"""Small native controls used by both light and dark Tk windows."""

from functools import lru_cache
import tkinter as tk
from tkinter import ttk

from .theme import FONT, FG, SUB, KEY, BG, LINE, SOFT, MUTED, style_color

try:
    from PIL import Image, ImageDraw, ImageTk
except ImportError:  # The source-only viewer can run without the optional image dependency.
    Image = None

ICONS = "Segoe MDL2 Assets"


def hint(widget, text):
    """Keep compact controls discoverable by pointer and keyboard."""
    widget.tip = text
    timer, tip = None, None

    def close(_=None):
        nonlocal timer, tip
        if timer:
            widget.after_cancel(timer)
            timer = None
        if tip:
            tip.destroy()
            tip = None

    def show():
        nonlocal timer, tip
        timer = None
        if not widget.winfo_viewable() or not widget.tip:
            return
        tip = tk.Toplevel(widget)
        tip.wm_overrideredirect(True)
        tip.wm_attributes("-topmost", True)
        tk.Label(tip, text=widget.tip, bg="#203036", fg="white", font=(FONT, 9),
                 justify="left", wraplength=475, padx=10, pady=6).pack()
        tip.update_idletasks()
        x = min(widget.winfo_rootx(), widget.winfo_screenwidth() - tip.winfo_reqwidth() - 10)
        y = widget.winfo_rooty() + widget.winfo_height() + 5
        if y + tip.winfo_reqheight() > widget.winfo_screenheight()-50:
            y = widget.winfo_rooty() - tip.winfo_reqheight() - 5
        tip.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def start(_):
        nonlocal timer
        close()
        timer = widget.after(550, show)

    widget.bind("<Enter>", start, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<Unmap>", "<Destroy>", "<KeyPress>"):
        widget.bind(event, close, add="+")
    return widget


def scale(widget, size):
    return round(size * max(1, widget.winfo_fpixels("1i") / 96))


@lru_cache(maxsize=128)
def _plate(width, height, fill, border, radius):
    image = Image.new("RGBA", (width * 3, height * 3))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1), radius * 3,
                           fill=fill, outline=border, width=3)
    return image.resize((width, height), Image.Resampling.LANCZOS)


def plate(parent, width, height, fill, border=None, radius=7):
    if Image:
        return ImageTk.PhotoImage(_plate(width, height, fill, border or fill, radius), master=parent)
    img = tk.PhotoImage(width=width, height=height, master=parent)
    img.put(fill, to=(0, 0, width, height))
    return img


class Scrollbar(ttk.Scrollbar):
    """Keep the gutter stable when the full document fits."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.normal = str(self["style"]) or "Vertical.TScrollbar"
        self.idle = None

    def set(self, first, last):
        idle = float(first) <= 0 and float(last) >= 1
        if self.idle != idle:
            self.idle = idle
            self.configure(style=("Idle." + self.normal) if idle else self.normal)
        super().set(first, last)


def folder_icon(parent):
    n = scale(parent, 16)
    if not Image:
        return plate(parent, n, n, "#8498a7")
    image = Image.new("RGBA", (4*n, 4*n))
    draw = ImageDraw.Draw(image)
    points = [(1.4, 4.4), (2, 3.1), (6.3, 3.1), (8, 5), (13.5, 5), (14.5, 6),
              (14.5, 12.4), (13.7, 13.2), (2.3, 13.2), (1.4, 12.4), (1.4, 4.4)]
    draw.line([(x*n/4, y*n/4) for x, y in points], fill="#7a94a4", width=round(n*.31), joint="curve")
    return ImageTk.PhotoImage(image.resize((n, n), Image.Resampling.LANCZOS), master=parent)


def logo(parent, size=34, person=False):
    """App mark or participant avatar. Tk retains the image for this window only."""
    n = scale(parent, size)
    if not Image:
        return plate(parent, n, n, "#7381aa" if person else KEY)
    f = n * 4 / 32
    img = Image.new("RGBA", (4*n, 4*n))
    pen = ImageDraw.Draw(img)
    pen.rounded_rectangle((0, 0, 4*n-1, 4*n-1), radius=round(f*(16 if person else 9)),
                          fill="#6679af" if person else KEY)
    if person:
        pen.ellipse(tuple(v*f for v in (12, 7, 20, 15)), fill="white")
        pen.rounded_rectangle(tuple(v*f for v in (8, 17, 24, 24)), radius=round(3*f), fill="white")
    else:
        pen.line([(9*f, 10*f), (15*f, 16*f), (9*f, 22*f)], fill="white",
                 width=round(2.6*f), joint="curve")
        pen.line([(16*f, 22*f), (24*f, 22*f)], width=round(2.6*f), fill="#b3f4df")
    return ImageTk.PhotoImage(img.resize((n, n), Image.Resampling.LANCZOS), master=parent)


class Action(tk.Button):
    """Use a real Button for keyboard, focus, state and native invoke semantics."""

    def __init__(self, parent, text, command, look="outline", *, glyph=False, small=False, tip=""):
        self.look = look
        self.glyph = glyph
        self.small = small
        self.hovered = self.focused = self.selected = False
        self.dark = False
        self.outer = str(parent.cget("bg"))
        face = ((ICONS, 12 if not small else 11) if glyph else
                (FONT, 9 if small else 10, "bold" if look == "primary" else "normal"))
        super().__init__(parent, text=text, font=face, command=command, relief="flat",
                         overrelief="flat", bd=0, highlightthickness=0, takefocus=1,
                         compound="center", padx=0, pady=0, cursor="hand2", default="disabled")
        self.bind("<Enter>", lambda e: self._state("hovered", True))
        self.bind("<Leave>", lambda e: self._state("hovered", False))
        self.bind("<FocusIn>", lambda e: self._state("focused", True))
        self.bind("<FocusOut>", lambda e: self._state("focused", False))
        self.bind("<Return>", lambda e: self.invoke())
        if tip:
            hint(self, tip)
        self.repaint(False)

    def _state(self, key, value):
        setattr(self, key, value)
        self.repaint(self.dark)

    def select(self, value):
        self._state("selected", value)

    def repaint(self, dark):
        self.dark = dark
        c = lambda value: style_color(value, dark)
        hover = self.hovered or self.focused
        outer = c(self.outer)
        if self.look == "primary":
            fill = ("#0c6356" if hover else KEY) if not dark else ("#127c6c" if hover else "#108472")
            ink, border = "white", fill
        elif self.selected:
            fill, ink, border = c(SOFT), c(KEY), c(SOFT)
        elif self.look in ("quiet", "link"):
            fill = c("#e9eff1") if hover else outer
            ink, border = c(KEY if self.look == "link" else SUB), fill
        else:
            fill = c("#f2f6f7" if hover else "white")
            ink, border = c(FG), c(MUTED if hover else LINE)
        if self.focused:
            border = c("#70b9ad")
        height = scale(self, 30 if self.small else 36)
        width = height if self.glyph else int(self.tk.call(
            "font", "measure", self.cget("font"), self.cget("text"))) + scale(self, 18 if self.small else 28)
        key = (width, height, fill, border)
        if getattr(self, "_key", None) != key:
            self._key = key
            self._art = plate(self, width, height, fill, border, scale(self, 7))
        # The image provides a rounded face. The label is native text at the display DPI.
        bg = outer if Image else fill
        self.configure(image=self._art, bg=bg, activebackground=bg, fg=ink, activeforeground=ink,
                       disabledforeground="#b1c2c8" if dark else "#84929d")


def icon_button(parent, glyph, tip, command, small=True):
    return Action(parent, glyph, command, "quiet", glyph=True, small=small, tip=tip)


def divider(parent, side="top", **options):
    vertical = side in ("left", "right")
    bar = tk.Frame(parent, bg=LINE, width=1, height=1)
    bar.pack(side=side, fill="y" if vertical else "x", **options)
    return bar


class NavItem(tk.Canvas):
    def __init__(self, parent, symbol, name, action):
        self.name, self.symbol, self.action = name, symbol, action
        self.hot = self.active = self.dark = False
        self.count = ""
        super().__init__(parent, bg=BG, width=1, height=scale(parent, 39), bd=0,
                         cursor="hand2", takefocus=1, highlightthickness=0)
        self.bind("<Configure>", lambda _: self.draw())
        self.bind("<Enter>", lambda _: self.hover(True))
        self.bind("<Leave>", lambda _: self.hover(False))
        self.bind("<FocusIn>", lambda _: self.draw())
        self.bind("<FocusOut>", lambda _: self.draw())
        for event in ("<Button-1>", "<Return>", "<space>"):
            self.bind(event, lambda _: self.action(self.name))

    def hover(self, value):
        self.hot = value
        self.draw()

    def repaint(self, dark):
        self.dark = dark
        self.draw()

    def draw(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        c = lambda v: style_color(v, self.dark)
        self.configure(bg=c(BG))
        self.delete("all")
        fg = c(KEY if self.active else FG)
        focused = self.tk.call("focus") == str(self)
        hot = self.hot or focused
        if self.active or hot:
            self.tile = plate(self, w, h, c(SOFT if self.active else "#e9eff1"),
                              c("#70b9ad") if focused else None, scale(self, 8))
            self.create_image(0, 0, anchor="nw", image=self.tile)
        self.create_text(scale(self, 20), h//2, text=self.symbol, fill=fg, font=(ICONS, 12))
        self.create_text(scale(self, 39), h//2, text=self.name, fill=fg, anchor="w",
                         font=(FONT, 10, "bold" if self.active else "normal"))
        if w > scale(self, 142):
            self.create_text(w-scale(self, 13), h//2, anchor="e", text=self.count,
                             fill=fg if self.active else c(MUTED), font=("Segoe UI", 10))
