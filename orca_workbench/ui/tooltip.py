"""Hover-tooltips for Tkinter widgets.

Tkinter has none of its own. `tip(widget, text)` shows `text` in a small window
without a frame once the pointer rests on the widget.

A tooltip is one or two short sentences (tests/test_tooltips.py checks every
call); what needs more room belongs in Help > Tables and keys or in docs/.

Where it appears: below the thing the pointer is on, above it where the screen
ends. "The thing" is the widget itself for a button or a field, the row for a
table, and the pointer for any other large widget. So the tip neither covers
what is being pointed at nor turns up at the far end of a large table.
"""

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk


_BG = "#ffffe0"
_FG = "#000000"

FONT_SIZE = 11
_GAP = 5              # pixels between the tip and what it belongs to
_LARGE = 3.0          # a widget taller than this many text lines is "large"

# Global on/off switch for every tooltip in the app. Toggled from the toolbar
# checkbox so experienced users can silence the hints. Checked at show time.
_ENABLED = True


def set_enabled(value):
    # type: (bool) -> None
    global _ENABLED
    _ENABLED = bool(value)


def set_colors(bg, fg):
    # type: (str, str) -> None
    """Set the tooltip popup colours (called by the skin/theming layer). Read at
    show time, so it applies to every tooltip from here on."""
    global _BG, _FG
    if bg:
        _BG = bg
    if fg:
        _FG = fg


def is_enabled():
    # type: () -> bool
    return _ENABLED


def place(size, pointer, keep_clear, screen, table=None):
    # type: (tuple, tuple, tuple, tuple, tuple) -> tuple
    """Top left corner of a tip of `size` (width, height).

    `keep_clear`, `screen` and `table` are (left, top, right, bottom). The tip
    stays on the screen and off `keep_clear`: below it if there is room, else
    above it, else beside it. Over a `table` (any large widget) it stays within
    that where it can, rather than cover what comes below."""
    w, h = size
    left, top, right, bottom = keep_clear
    x0, y0, x1, y1 = screen
    x = max(x0, min(pointer[0] + _GAP, x1 - w))
    below, above = bottom + _GAP, top - _GAP - h
    if table is not None:
        if below + h <= min(y1, table[3]):
            return x, below
        if above >= max(y0, table[1]):
            return x, above
    if below + h <= y1:
        return x, below
    if above >= y0:
        return x, above
    y = max(y0, min(pointer[1], y1 - h))
    if right + _GAP + w <= x1:
        return right + _GAP, y
    return max(x0, left - _GAP - w), y


def screen_at(widget, x, y):
    # type: (tk.Misc, int, int) -> tuple
    """(left, top, right, bottom) of the screen the point is on, without the
    taskbar. Tk itself only knows the size of the first screen on Windows."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class Info(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
            user32 = ctypes.WinDLL("user32")
            user32.MonitorFromPoint.restype = wintypes.HANDLE
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
            info = Info()
            info.cbSize = ctypes.sizeof(Info)
            screen = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
            if user32.GetMonitorInfoW(screen, ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


class Tooltip(object):
    def __init__(self, widget, text, delay=450, always=False):
        # type: (tk.Widget, str, int, bool) -> None
        self.widget = widget
        self.text = text
        self.always = always        # shown even with tooltips switched off
        self.delay = delay
        self._after_id = None
        self._tip = None
        self._clear = None    # what the tip must not cover while it is shown
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Motion>", self._moved, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _text(self):
        # type: () -> str
        return self.text

    def _schedule(self, _event=None):
        if not (_ENABLED or self.always):
            return
        self._unschedule()
        self._after_id = self.widget.after(self.delay, self._show)

    def _unschedule(self):
        aid = self._after_id
        self._after_id = None
        if aid is not None:
            try:
                self.widget.after_cancel(aid)
            except tk.TclError:
                pass

    def _moved(self, event):
        """Wait until the pointer rests; take the tip away when it goes on to
        something else in the same widget (another row of a table)."""
        if self._after_id is not None:
            self._schedule()
        elif self._tip is not None and self._clear is not None:
            left, top, right, bottom = self._clear
            if not (left <= event.x_root <= right and top <= event.y_root <= bottom):
                self._hide()

    def _thing_at(self, x, y):
        # type: (int, int) -> tuple
        """What the pointer is on, and the widget if it is a large one (else
        None), both as (left, top, right, bottom) on the screen."""
        w = self.widget
        left, top = w.winfo_rootx(), w.winfo_rooty()
        width, height = w.winfo_width(), w.winfo_height()
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        if height <= _LARGE * line:
            return (left, top, left + width, top + height), None
        whole = (left, top, left + width, top + height)
        if isinstance(w, ttk.Treeview):
            row = w.identify_row(y - top)
            box = w.bbox(row) if row else None
            if box:
                return (left, top + box[1], left + width, top + box[1] + box[3]), whole
        # Anything else that is large: the pointer itself, with its arrow.
        return (x - line, y - line, x + line, y + int(1.5 * line)), whole

    def _show(self):
        self._after_id = None
        if self._tip is not None or not (_ENABLED or self.always) or not self._text():
            return
        try:
            x, y = self.widget.winfo_pointerxy()
            self._clear, table = self._thing_at(x, y)
            tip = tk.Toplevel(self.widget)
        except tk.TclError:
            return
        tip.withdraw()
        tip.wm_overrideredirect(True)
        font = tkfont.Font(
            tip, family=tkfont.nametofont("TkDefaultFont").actual("family"), size=FONT_SIZE)
        tk.Label(tip, text=self._text(), justify=tk.LEFT, background=_BG, foreground=_FG,
                 relief=tk.SOLID, borderwidth=1, highlightthickness=0,
                 wraplength=font.measure("0") * 48, padx=7, pady=4, font=font).pack()
        tip.update_idletasks()
        size = tip.winfo_reqwidth(), tip.winfo_reqheight()
        tip.wm_geometry("+{}+{}".format(
            *place(size, (x, y), self._clear, screen_at(self.widget, x, y), table)))
        tip.deiconify()
        # Keep above other windows if the window manager supports it.
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._tip = tip
        self._font = font     # Tk drops a named font when its Python object goes

    def _hide(self, _event=None):
        self._unschedule()
        tip = self._tip
        self._tip = None
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass


class TabTooltip(Tooltip):
    """The tips of a notebook's tabs. The tabs are no widgets, so this looks at
    which one the pointer is on."""

    def __init__(self, notebook, texts, delay=450):
        super(TabTooltip, self).__init__(notebook, "", delay)
        self._texts = texts         # label on the tab -> text
        self._on = -1               # the tab the pointer is on

    def _moved(self, event):
        i = self._tab_at(event.x, event.y)
        if i != self._on:
            self._on = i
            self._hide()
            if i >= 0:
                self._schedule()
        elif self._after_id is not None:
            self._schedule()

    def _tab_at(self, x, y):
        # type: (int, int) -> int
        """Number of the tab at (x, y) of the notebook, or -1."""
        try:
            return int(self.widget.index("@{},{}".format(x, y)))
        except (tk.TclError, ValueError):
            return -1

    def _text(self):
        x, y = self.widget.winfo_pointerxy()
        i = self._tab_at(x - self.widget.winfo_rootx(), y - self.widget.winfo_rooty())
        if i < 0:
            return ""
        return self._texts.get(str(self.widget.tab(i, "text")).strip(), "")

    def _thing_at(self, x, y):
        w = self.widget
        left, top = w.winfo_rootx(), w.winfo_rooty()
        x, y = x - left, y - top
        i = self._tab_at(x, y)
        # The notebook does not say where a tab ends: look for it.
        edges = []
        for dx, dy in ((-1, 0), (0, -1), (1, 0), (0, 1)):
            px, py = x, y
            while self._tab_at(px + dx, py + dy) == i and \
                    0 <= px <= w.winfo_width() and 0 <= py <= w.winfo_height():
                px, py = px + dx, py + dy
            edges.append(px if dx else py)
        return (left + edges[0], top + edges[1], left + edges[2], top + edges[3]), None


def tip_tabs(notebook, texts):
    # type: (tk.Widget, dict) -> TabTooltip
    """Show texts[label] when the pointer rests on the tab with that label."""
    return TabTooltip(notebook, texts)


def tip(widget, text, always=False):
    # type: (tk.Widget, str, bool) -> Tooltip
    """Show `text` when the pointer rests on `widget`; with `always`, also while "Show
    tooltips" is off."""
    return Tooltip(widget, text, always=always)
