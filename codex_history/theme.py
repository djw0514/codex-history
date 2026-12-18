"""Shared palette, native control styles and a selectable Markdown preview."""

import re
import tkinter as tk
from tkinter import ttk

FONT = "Microsoft YaHei UI"
FG = "#17242e"
SUB = "#566879"
MUTED = "#697c8b"
KEY = "#087c68"
BG = "#f6f8fa"
LINE = "#dfe5ea"
SOFT = "#e0f3ed"

DARK = {
    BG: "#101d26", FG: "#e9eff4", SUB: "#afbfcc", MUTED: "#97adba", KEY: "#64d9bd",
    LINE: "#30424e", SOFT: "#1e4947", "white": "#15252f", "#075e52": "#97ead6",
    "#e9eff1": "#213b46", "#f2f6f7": "#1c313e", "#b47b18": "#ffcb70",
    "#ffe18d": "#825914", "#eff4f6": "#223642", "#5166a5": "#acbbfb",
    "#d05041": "#f69a80", "#aab9c4": "#4e6571", "#e6ecef": "#2b4350",
}


def style_color(value, dark):
    return DARK.get(value, value) if dark else value


def apply_theme(root, dark):
    c = lambda value: style_color(value, dark)
    style = ttk.Style(root)
    px = lambda value: round(value * max(1, root.winfo_fpixels("1i") / 96))
    for name, bg in (("Treeview", "white"), ("Nav.Treeview", BG)):
        style.configure(name, rowheight=px(34), background=c(bg), fieldbackground=c(bg),
                        foreground=c(FG), borderwidth=0, bordercolor=c(bg), relief="flat",
                        lightcolor=c(bg), darkcolor=c(bg), font=(FONT, 10), indent=px(14))
        style.map(name, background=[("selected", c(SOFT))], foreground=[("selected", c("#075e52"))])
    style.layout("Nav.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure("Treeview.Heading", foreground=c(SUB), background=c(BG), relief="flat",
                    font=(FONT, 9, "bold"), borderwidth=0, padding=px(8))
    style.map("Treeview.Heading", background=[("active", c("#e9eff1"))])
    for kind, bg in (("TCombobox", "white"), ("TSpinbox", "white"), ("Bar.TCombobox", BG)):
        style.configure(kind, foreground=c(FG), fieldbackground=c(bg), background=c(bg),
                        bordercolor=c(LINE), arrowcolor=c(SUB), lightcolor=c(bg), darkcolor=c(bg),
                        insertcolor=c(FG), padding=(px(7), px(6)), borderwidth=1, relief="flat",
                        arrowsize=px(15), selectforeground=c(FG), selectbackground=c(bg))
        style.map(kind, fieldbackground=[("readonly", c(bg))], foreground=[("readonly", c(FG))],
                  background=[("active", c(SOFT)), ("!active", c(bg))],
                  lightcolor=[("!focus", c(bg))], darkcolor=[("!focus", c(bg))],
                  bordercolor=[("focus", c(KEY)), ("active", c(MUTED)), ("!focus", c(LINE))],
                  selectbackground=[("readonly", c(bg)), ("focus", c(SOFT))],
                  selectforeground=[("readonly", c(FG)), ("focus", c(FG))])
    style.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns",
                 "children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    for kind, bg in (("Vertical.TScrollbar", "white"), ("Nav.Vertical.TScrollbar", BG)):
        style.configure(kind, background=c(LINE), troughcolor=c(bg), width=px(7),
                        borderwidth=0, arrowsize=px(7), gripcount=0, relief="flat",
                        bordercolor=c(bg), darkcolor=c(LINE), lightcolor=c(LINE))
        style.map(kind, background=[("active", c("#aab9c4"))])
        style.configure("Idle."+kind, background=c(bg), darkcolor=c(bg), lightcolor=c(bg))
        style.map("Idle."+kind, background=[("active", c(bg))])
    root.option_add("*TCombobox*Listbox.background", c("white"))
    root.option_add("*TCombobox*Listbox.foreground", c(FG))
    root.option_add("*TCombobox*Listbox.selectBackground", c(SOFT))
    root.option_add("*TCombobox*Listbox.selectForeground", c(KEY))

    def visit(widget):
        if hasattr(widget, "repaint"):
            widget.repaint(dark)
            return
        if isinstance(widget, ttk.Treeview):
            widget.tag_configure("group", foreground=c(SUB), font=(FONT, 9, "bold"))
            widget.tag_configure("even", background=c(BG))
        if not isinstance(widget, ttk.Widget):
            if not hasattr(widget, "_day"):
                widget._day = {k: str(widget[k]) for k in (
                    "background", "foreground", "activebackground", "activeforeground",
                    "insertbackground", "selectbackground", "selectforeground",
                    "highlightbackground", "highlightcolor", "selectcolor", "disabledforeground"
                ) if k in widget.keys()}
            values = {k: c(v) for k, v in widget._day.items()}
            if isinstance(widget, (tk.Entry, tk.Text, tk.Listbox)):
                values.update(foreground=c(FG), background=c(getattr(widget, "surface", "white")),
                              selectbackground=c(SOFT), selectforeground=c("#075e52"))
                if "insertbackground" in widget.keys():
                    values["insertbackground"] = c(FG)
            if isinstance(widget, tk.Checkbutton):
                values.update(selectcolor=c("white"), activeforeground=c(KEY), activebackground=c(BG))
            if values:
                widget.configure(**values)
        for child in widget.winfo_children():
            visit(child)
    visit(root)


def markdown_style(body, dark):
    c = lambda value: style_color(value, dark)
    for role, ink in (("你", "#5166a5"), ("Codex", KEY)):
        body.tag_configure(role, foreground=c(ink), font=(FONT, 10, "bold"),
                           spacing1=7, spacing3=7)
    body.tag_configure("code", background=c("#eff4f6"), foreground=c(FG), font=("Consolas", 11),
                       lmargin1=12, lmargin2=12, spacing1=2, spacing3=3)
    body.tag_configure("mono", background=c("#eff4f6"), foreground=c(KEY), font=("Consolas", 11))
    body.tag_configure("heading", font=(FONT, 12, "bold"), foreground=c(FG), spacing1=4, spacing3=5)
    body.tag_configure("strong", font=(FONT, 11, "bold"))
    body.tag_configure("quote", lmargin1=12, lmargin2=12, foreground=c(SUB))
    body.tag_configure("syntax", elide=True)
    body.tag_configure("hit", background=c("#ffe18d"))


def markdown(body, value):
    """Keep original text and offsets intact for search and handoff selection."""
    fenced = False
    for line in value.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            body.insert("end", line, "syntax")
        elif fenced:
            body.insert("end", line, "code")
        elif re.match(r"^#{1,6}\s", stripped):
            marker = re.match(r"^\s*#{1,6}\s+", line).end()
            body.insert("end", line[:marker], "syntax")
            body.insert("end", line[marker:], "heading")
        elif stripped.startswith(">"):
            body.insert("end", line, "quote")
        else:
            pos = 0
            for match in re.finditer(r"`[^`\n]+`|\*\*[^*\n]+\*\*", line):
                if match.start() > pos:
                    body.insert("end", line[pos:match.start()])
                raw = match.group()
                edge = 2 if raw.startswith("*") else 1
                body.insert("end", raw[:edge], "syntax")
                body.insert("end", raw[edge:-edge], "strong" if edge == 2 else "mono")
                body.insert("end", raw[-edge:], "syntax")
                pos = match.end()
            if pos != len(line):
                body.insert("end", line[pos:])
