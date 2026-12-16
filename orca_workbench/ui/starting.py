"""The "Starting MoloM ..." sign in the lower left of the window.

MoloM needs two to three seconds from the double-click to its window, and the
app showed nothing in that time (Christian, 2026-08-27: "there is no indication
after double click that something is even happening"). `start` launches an
external program and shows a moving bar in the status row until the program's
window is there.

On Windows the app can see that window (`procs.has_window`). Elsewhere it
cannot, so the bar stays for a few seconds. A program that ends at once with
an error is reported instead of leaving the user waiting.
"""

import subprocess
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import List, Optional

from orca_workbench.core import procs
from orca_workbench.core import roundtrip as roundtrip_mod

POLL_MS = 250
BLIND_SECONDS = 5.0      # how long the bar stays where windows cannot be seen
GIVE_UP_SECONDS = 60.0   # a program that never shows a window


class StartSign(ttk.Frame):
    """Bar and text; packed into the status row only while something starts."""

    def __init__(self, parent):
        super().__init__(parent)
        self.text = tk.StringVar()
        self.bar = ttk.Progressbar(self, mode="indeterminate", length=110)
        self.bar.pack(side=tk.LEFT, padx=(4, 6), pady=1)
        ttk.Label(self, textvariable=self.text).pack(side=tk.LEFT, padx=(0, 10))
        self._running = []       # [(child, name, label, started at)]
        self._after = None

    @property
    def active(self):
        # type: () -> bool
        return bool(self._running)

    def watch(self, child, name, label):
        """Show the sign until `child` has a window."""
        self._running.append((child, name, label, time.time()))
        self._show()
        if self._after is None:
            self._after = self.after(POLL_MS, self._poll)

    def _show(self):
        if not self._running:
            self.bar.stop()
            self.pack_forget()
            return
        _child, name, label, _t = self._running[-1]
        self.text.set("Starting {}{} ...".format(name, " for " + label if label else ""))
        if not self.winfo_manager():
            before = [w for w in self.master.pack_slaves() if w is not self]
            self.pack(side=tk.LEFT, **({"before": before[0]} if before else {}))
            self.bar.start(40)
        self.update_idletasks()

    def _poll(self):
        self._after = None
        still = []
        for item in self._running:
            child, name, _label, started = item
            code = child.poll()
            if code is not None:
                if code:
                    self._failed(name, code)
                continue
            seen = procs.has_window(child.pid)
            limit = BLIND_SECONDS if seen is None else GIVE_UP_SECONDS
            if seen or time.time() - started > limit:
                continue
            still.append(item)
        self._running = still
        self._show()
        if still:
            self._after = self.after(POLL_MS, self._poll)

    def _failed(self, name, code):
        messagebox.showwarning(
            "{} did not start".format(name),
            "{} ended right after it was started (exit code {}).\n\nCheck its path under "
            "Settings > External programs.".format(name, code))

    def destroy(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        super().destroy()


def start(app, args, env=None, label="", name=None):
    # type: (object, List[str], Optional[dict], str, Optional[str]) -> object
    """Launch `args` and show the sign in `app`'s status row. Returns the Popen
    object; a program that cannot be launched raises, as Popen does."""
    child = subprocess.Popen(args, env=env, **procs.hidden())
    sign = getattr(app, "start_sign", None)
    if sign is not None:
        sign.watch(child, name or roundtrip_mod.friendly_name(args[0]), label)
    return child
