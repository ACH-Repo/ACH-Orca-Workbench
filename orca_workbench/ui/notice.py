"""Lines above a table that say something can be dealt with later.

The alternative to a window that has to be clicked away. A window stops the
work; a line waits. Use a window only where an answer is needed before the
program can go on, or before something is lost (delete, overwrite, submit).
Everything else that the user should know goes into a line here, or, if it
needs no action, into the status line at the bottom.
"""

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Tuple

# (background, text), fixed on purpose: they mean the same in every look, and
# each pair is readable on its own. "yellow" belongs to the yellow rows.
COLOURS = {"open": ("#dbeafe", "#12304f"), "good": ("#dcf5dd", "#12401a"),
           "look": ("#ffe3b3", "#4a2f00"), "yellow": ("#fff3a3", "#453700")}


class NoticeLine(tk.Frame):
    """A coloured line of text with buttons at its right end."""

    def __init__(self, parent):
        super().__init__(parent, borderwidth=1, relief=tk.SOLID)
        self.text = tk.StringVar(master=self)
        self.buttons = tk.Frame(self)
        self.buttons.pack(side=tk.RIGHT, padx=4, pady=3)
        self.label = tk.Label(self, textvariable=self.text, justify=tk.LEFT, anchor=tk.W)
        self.label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8, pady=3)
        self.bind("<Configure>", lambda e: self.label.configure(
            wraplength=max(200, e.width - self.buttons.winfo_reqwidth() - 40)))

    def paint(self, kind):
        # type: (str) -> None
        bg, fg = COLOURS[kind]
        for w in (self, self.buttons):
            w.configure(background=bg)
        self.label.configure(background=bg, foreground=fg)


class Notices(object):
    """The notices of one tab, each known by a key. `strip` is an empty frame,
    packed above `before` while there is something to show."""

    def __init__(self, strip, before):
        self.strip = strip
        self._before = before
        self._lines = {}        # type: Dict[str, NoticeLine]

    def show(self, key, text, buttons=(), kind="look", close=True):
        # type: (str, str, List[Tuple[str, Callable]], str, bool) -> None
        """Show or change notice `key`. `buttons` are (label, command) pairs;
        with `close` a Close button takes the line away."""
        line = self._lines.get(key)
        if line is None:
            line = self._lines[key] = NoticeLine(self.strip)
            line.pack(side=tk.TOP, fill=tk.X, pady=1)
        for w in line.buttons.winfo_children():
            w.destroy()
        todo = list(buttons) + ([("Close", lambda: self.hide(key))] if close else [])
        for label, command in todo:
            ttk.Button(line.buttons, text=label, command=command).pack(side=tk.LEFT, padx=2)
        line.text.set(text)
        line.paint(kind)
        if not self.strip.winfo_manager():
            self.strip.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(0, 2), before=self._before)

    def hide(self, key):
        # type: (str) -> None
        line = self._lines.pop(key, None)
        if line is not None:
            line.destroy()
        if not self._lines and self.strip.winfo_manager():
            self.strip.pack_forget()

    def clear(self):
        for key in list(self._lines):
            self.hide(key)

    def text(self, key):
        # type: (str) -> Optional[str]
        line = self._lines.get(key)
        return line.text.get() if line is not None else None
