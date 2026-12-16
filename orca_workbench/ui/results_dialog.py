"""The question before finished results are replaced (core/run_folders.py).

This is one of the few windows that have to be there: the files it is about
cannot be brought back. Enter and Escape are the harmless answers.
"""

import tkinter as tk
from tkinter import ttk

from orca_workbench.ui.modal import ScrollArea, make_modal

LEAVE, REPLACE = "leave", "replace"

_DOING = {"build": "Building", "submit": "Submitting", "run": "Running"}
MOST = 100      # rows in the list


class ResultsDialog(tk.Toplevel):
    def __init__(self, parent, held, n_total, verb, name_of):
        super().__init__(parent)
        self.title("Finished results")
        self.answer = None
        one = len(held) == 1

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        replace = tk.Button(btns, text="Replace the results",
                            command=lambda: self._done(REPLACE), bg="#c0392b", fg="white",
                            activebackground="#a93226", activeforeground="white")
        replace.pack(side=tk.RIGHT, padx=4)
        leave = ttk.Button(btns, text="Leave {} out".format("it" if one else "them"),
                           command=lambda: self._done(LEAVE))
        leave.pack(side=tk.RIGHT, padx=4)

        area = ScrollArea(self)
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        ttk.Label(area.inner, justify=tk.LEFT, wraplength=620, text=(
            "{} of the {} calculations would replace finished results. {} {} writes new files "
            "into the same folder, and the old ones cannot be brought back.".format(
                len(held), n_total, _DOING[verb], "it" if one else "them") if n_total > 1 else
            "This calculation would replace finished results. {} it writes new files into the "
            "same folder, and the old ones cannot be brought back.".format(_DOING[verb]))).pack(
            side=tk.TOP, anchor=tk.W, padx=12, pady=(12, 6))
        table = ttk.Frame(area.inner)
        table.pack(side=tk.TOP, anchor=tk.W, padx=12)
        for r, h in enumerate(held[:MOST]):
            ttk.Label(table, text=name_of([h.calc])).grid(row=2 * r, column=0, sticky=tk.W)
            ttk.Label(table, text="{}  ({})".format(h.folder, ", ".join(h.files)),
                      style="Muted.TLabel", wraplength=600, justify=tk.LEFT).grid(
                row=2 * r + 1, column=0, sticky=tk.W, padx=(16, 0), pady=(0, 4))
        if len(held) > MOST:
            ttk.Label(table, text="... and {} more".format(len(held) - MOST)).grid(
                row=2 * MOST, column=0, sticky=tk.W)
        ttk.Label(area.inner, justify=tk.LEFT, wraplength=620, style="Muted.TLabel", text=(
            "To keep both, leave {} out and give {} another category: that is another "
            "folder.".format(*(("it", "it") if one else ("them", "them"))))).pack(
            side=tk.TOP, anchor=tk.W, padx=12, pady=(6, 4))
        for b in btns.winfo_children():
            b.bind("<Return>", lambda e: (e.widget.invoke(), "break")[1])
        self.bind("<Escape>", lambda e: self.destroy())
        leave.focus_set()
        make_modal(self, parent)

    def _done(self, answer):
        self.answer = answer
        self.destroy()


def ask(parent, held, n_total, verb, name_of):
    """LEAVE, REPLACE, or None if the user cancelled."""
    d = ResultsDialog(parent, held, n_total, verb, name_of)
    parent.wait_window(d)
    return d.answer
