"""Shared desktop controls and theme."""

from __future__ import annotations

import platform
import tkinter as tk
from tkinter import ttk

BG = "#101521"
SIDE = "#151b29"
CARD = "#1b2233"
INPUT = "#121827"
BORDER = "#303a52"
LIGHT = "#f0f2fa"
MUTED = "#aeb9ce"
ACCENT = "#bfc3ff"
ACCENT_DARK = "#242750"
GREEN = "#81d5b3"
YELLOW = "#f0c783"
RED = "#f8a8ac"
FONT = "Segoe UI" if platform.system() == "Windows" else "DejaVu Sans"


def theme(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=CARD, foreground=LIGHT, font=(FONT, 10),
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, troughcolor=INPUT)
    style.configure("TCombobox", fieldbackground=INPUT, selectbackground=ACCENT_DARK,
                    selectforeground=LIGHT, arrowsize=14, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", INPUT)], foreground=[("readonly", LIGHT)])
    style.configure("Treeview", background=INPUT, fieldbackground=INPUT,
                    bordercolor=BORDER, rowheight=29)
    style.configure("Treeview.Heading", background=CARD, foreground=MUTED,
                    font=(FONT, 9, "bold"), relief="flat", padding=5)
    style.map("Treeview.Heading", background=[("active", BORDER)])
    style.map("Treeview", background=[("selected", ACCENT_DARK)], foreground=[("selected", LIGHT)])
    style.configure("Vertical.TScrollbar", background=BORDER, arrowsize=11,
                    bordercolor=INPUT, lightcolor=BORDER, darkcolor=BORDER, troughcolor=INPUT, arrowcolor=MUTED)
    root.option_add("*TCombobox*Listbox.background", INPUT)
    root.option_add("*TCombobox*Listbox.foreground", LIGHT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_DARK)
    root.option_add("*TCombobox*Listbox.selectForeground", LIGHT)


def frame(parent, bg=BG, bordered=False, **kw):
    return tk.Frame(parent, bg=bg, highlightbackground=BORDER, highlightthickness=int(bordered), **kw)


def label(parent, text, size=10, color=LIGHT, bold=False, bg=None, **kw):
    return tk.Label(parent, text=text, bg=bg or parent.cget("bg"), fg=color,
                    font=(FONT, size, "bold" if bold else "normal"), anchor="w", justify="left", **kw)


def button(parent, text, command, kind="secondary", **kw):
    backgrounds = {
        "secondary": (CARD, LIGHT, BORDER),
        "primary": (ACCENT, "#181d35", "#d8d9ff"),
        "quiet": (parent.cget("bg"), MUTED, BORDER),
        "nav": (parent.cget("bg"), MUTED, BORDER),
        "selected": (ACCENT_DARK, ACCENT, "#393d69"),
        "danger": ("#412533", RED, "#553244"),
    }
    bg, fg, active = backgrounds[kind]
    return tk.Button(parent, text=text, command=command, bg=bg, fg=fg, disabledforeground="#748096",
                     activebackground=active, activeforeground=fg, relief="flat", bd=0,
                     padx=13, pady=8, cursor="hand2", font=(FONT, 10, "bold"),
                     highlightbackground=parent.cget("bg"), highlightcolor=ACCENT, highlightthickness=1, **kw)


def entry(parent, variable=None, **kw):
    return tk.Entry(parent, textvariable=variable, bg=INPUT, fg=LIGHT, insertbackground=LIGHT,
                    selectbackground=ACCENT_DARK, selectforeground=LIGHT, relief="flat", bd=6,
                    font=(FONT, 10), highlightthickness=1, highlightbackground=BORDER,
                    highlightcolor=ACCENT, **kw)


def check(parent, text, variable, command=None, **kw):
    return tk.Checkbutton(parent, text=text, variable=variable, command=command,
                          bg=parent.cget("bg"), fg=LIGHT, activebackground=parent.cget("bg"),
                          activeforeground=ACCENT, selectcolor=INPUT, font=(FONT, 10),
                          highlightcolor=ACCENT, highlightbackground=parent.cget("bg"),
                          bd=0, pady=3, anchor="w", **kw)


def hairline(parent, **kw):
    frame(parent, BORDER, height=1).pack(fill="x", **kw)


def badge(parent, text, color=ACCENT, background=ACCENT_DARK):
    obj = label(parent, text, 9, color, True, bg=background, padx=9, pady=4)
    return obj


def textbox(parent, **kw):
    return tk.Text(parent, bg=INPUT, fg=LIGHT, insertbackground=LIGHT, selectbackground=ACCENT_DARK,
                   relief="flat", bd=9, highlightthickness=1, highlightbackground=BORDER,
                   highlightcolor=ACCENT, font=(FONT, 10), **kw)


def treeview(parent, columns, height=8):
    container = frame(parent, INPUT, bordered=True)
    table = ttk.Treeview(container, columns=tuple(key for key, *_ in columns), height=height)
    vertical = ttk.Scrollbar(container, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=vertical.set)
    vertical.pack(side="right", fill="y")
    table.pack(fill="both", expand=True)
    for key, title, width, stretch in columns:
        table.heading(key, text=title, anchor="w")
        table.column(key, width=width, minwidth=65, stretch=stretch, anchor="w")
    return container, table


def window(parent, title, width, height, on_close=None):
    obj = tk.Toplevel(parent)
    obj.title(title)
    obj.configure(bg=BG)
    obj.transient(parent)
    obj.geometry(f"{width}x{height}")
    obj.minsize(min(width, 560), min(height, 480))
    obj.update_idletasks()
    x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
    y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
    obj.geometry(f"+{x}+{y}")
    close = on_close or obj.destroy
    obj.protocol("WM_DELETE_WINDOW", close)
    obj.bind("<Escape>", lambda _event: close())
    previous = parent.grab_current()
    if previous and previous is not obj:
        def restore_grab(event):
            if event.widget is obj and previous.winfo_exists():
                previous.grab_set()
        obj.bind("<Destroy>", restore_grab)
    obj.grab_set()
    return obj


class Scroll:
    def __init__(self, parent, color=BG):
        self.container = frame(parent, color)
        self.canvas = tk.Canvas(self.container, bg=color, bd=0, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(self.container, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner = frame(self.canvas, color)
        item = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width))
        self.container.bind("<MouseWheel>", self.wheel)

    def update_scrollbar(self, first, last):
        self.scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            if self.scrollbar.winfo_manager():
                self.scrollbar.pack_forget()
        elif not self.scrollbar.winfo_manager():
            self.scrollbar.pack(side="right", fill="y", before=self.canvas)

    def wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"
