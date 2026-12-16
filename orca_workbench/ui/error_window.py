"""Show the errors that happen inside a button, menu entry or key press.

Tkinter catches such an error and prints it to stderr. Started as
`orca-workbench-gui` there is no console, so the button simply seemed dead:
the constraints window failed that way from 2026-09-07 to 2026-12-16 and the
only trace was a traceback in a log nobody opens. `install(root)` sends every
such error to the log AND to a window.

Errors of background threads are handled the same way. An error that keeps
repeating (a redraw, a mouse move) does not stack up windows: while one is
open, further errors are added to it, and the tick box in the window keeps one
particular error quiet until the next start. Everything is always logged.
"""

import os
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

from orca_workbench import APP_NAME
from orca_workbench.core import procs

_PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def describe(exc, val, tb):
    # type: (type, BaseException, object) -> tuple
    """(error line, place, key): what went wrong, where in our code, and what
    makes this "the same error" the next time."""
    text = str(val).strip()
    what = "{}: {}".format(exc.__name__, text) if text else exc.__name__
    frames = traceback.extract_tb(tb)
    ours = [f for f in frames if os.path.abspath(f.filename).startswith(_PKG)]
    last = (ours or frames or [None])[-1]
    if last is None:
        return what, "", (exc.__name__, "", 0)
    place = "{} ({}, line {})".format(last.name, os.path.basename(last.filename), last.lineno)
    return what, place, (exc.__name__, last.filename, last.lineno)


class ErrorReporter(object):
    def __init__(self, root):
        self.root = root
        self.window = None          # type: ErrorWindow
        self.quiet = set()          # keys the user does not want to see again
        self._old_thread_hook = None

    def install(self):
        # An instance attribute shadows Tk.report_callback_exception, which
        # every widget's callback ends up calling.
        self.root.report_callback_exception = self.report
        self._old_thread_hook = threading.excepthook
        threading.excepthook = self._thread_error
        self.root.bind("<Destroy>", self._on_destroy, add="+")
        return self

    def _on_destroy(self, event):
        if event.widget is self.root and threading.excepthook == self._thread_error:
            threading.excepthook = self._old_thread_hook

    def _thread_error(self, args):
        if args.exc_type is SystemExit:
            return
        info = (args.exc_type, args.exc_value, args.exc_traceback)
        try:
            self.root.after(0, lambda: self.report(*info))
        except Exception:           # the window is already gone
            procs.log_error("".join(traceback.format_exception(*info)))

    def report(self, exc, val, tb):
        """Called with the error; logs it and shows it. Must never raise."""
        details = "".join(traceback.format_exception(exc, val, tb))
        if issubclass(exc, KeyboardInterrupt):
            procs.log_error(details)
            return
        log = procs.log_error(details)
        what, place, key = describe(exc, val, tb)
        if key in self.quiet:
            return
        try:
            if self.window is not None and self.window.winfo_exists():
                self.window.add(what, place, key, details)
                return
            self.window = ErrorWindow(self.root, self, what, place, key, details, log)
        except Exception:
            procs.log_error("the error window itself failed:\n" + traceback.format_exc())
            try:
                messagebox.showerror("{}: error".format(APP_NAME), "{}\n\n{}".format(what, place))
            except Exception:
                pass


class ErrorWindow(tk.Toplevel):
    def __init__(self, root, reporter, what, place, key, details, log):
        super().__init__(root)
        self.title("{}: an action failed".format(APP_NAME))
        self._reporter = reporter
        self._keys = [key]
        self._details = [details]
        # A dialog that failed may still hold the input grab; this window takes
        # it over (or its buttons would be dead) and hands it back on closing.
        try:
            self._old_grab = root.grab_current()
        except (tk.TclError, KeyError):
            self._old_grab = None

        ttk.Label(self, text="The last action stopped with an error. Your project is still open.",
                  justify=tk.LEFT).pack(side=tk.TOP, anchor=tk.W, padx=14, pady=(14, 6))
        self.what_var = tk.StringVar(value=what)
        ttk.Label(self, textvariable=self.what_var, font=("TkDefaultFont", 10, "bold"),
                  wraplength=700, justify=tk.LEFT).pack(side=tk.TOP, anchor=tk.W, padx=14)
        self.place_var = tk.StringVar(value="in " + place if place else "")
        ttk.Label(self, textvariable=self.place_var, wraplength=700, justify=tk.LEFT).pack(
            side=tk.TOP, anchor=tk.W, padx=14, pady=(0, 6))

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=(4, 12))
        close = ttk.Button(btns, text="Close", command=self.destroy)
        close.pack(side=tk.RIGHT)
        self.copy_btn = ttk.Button(btns, text="Copy details", command=self._copy)
        self.copy_btn.pack(side=tk.RIGHT, padx=6)
        self.quiet_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(btns, text="Do not show this error again until the next start",
                        variable=self.quiet_var).pack(side=tk.LEFT)
        if log:
            ttk.Label(self, text="The details are also in {}".format(log)).pack(
                side=tk.BOTTOM, anchor=tk.W, padx=14, pady=(4, 0))

        body = ttk.Frame(self)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=14, pady=2)
        self.box = tk.Text(body, wrap=tk.NONE, font="TkFixedFont", height=12, width=92, undo=False)
        ys = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.box.yview)
        self.box.configure(yscrollcommand=ys.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        self.box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._fill()
        self.bind("<Escape>", lambda _e: self.destroy())

        from orca_workbench.ui.modal import make_modal
        make_modal(self, root)
        close.focus_set()

    def _fill(self):
        self.box.configure(state=tk.NORMAL)
        self.box.delete("1.0", tk.END)
        self.box.insert("1.0", "\n".join(self._details))
        self.box.configure(state=tk.DISABLED)
        self.box.see(tk.END)

    def add(self, what, place, key, details):
        """Another error while this window is open."""
        if key not in self._keys:
            self._keys.append(key)
        if len(self._details) < 10:          # the log has them all
            self._details.append(details)
            self._fill()
        self._more = getattr(self, "_more", 0) + 1
        self.place_var.set("in {}\n({} more error{} since this window opened)".format(
            place, self._more, "" if self._more == 1 else "s"))
        self.what_var.set(what)

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append("\n".join(self._details))
        self.copy_btn.configure(text="Copied")

    def destroy(self):
        try:
            if self.quiet_var.get():
                self._reporter.quiet.update(self._keys)
        except (tk.TclError, AttributeError):
            pass
        old = getattr(self, "_old_grab", None)
        super().destroy()
        try:
            if old is not None and old.winfo_exists():
                old.grab_set()
        except tk.TclError:
            pass


def install(root):
    # type: (tk.Tk) -> ErrorReporter
    return ErrorReporter(root).install()
