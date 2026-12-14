"""A read-only window that shows a plain-text report, with Save as... and Copy.

Used by the failure report (Calculations tab, right-click). The text is meant
to be saved or pasted somewhere else, so it is shown exactly as it will be
written: fixed-width font, no wrapping.
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


class TextReportWindow(tk.Toplevel):
    def __init__(self, parent, title, text, save_dir=None, save_name="report.txt",
                 note=None):
        super().__init__(parent)
        self.title(title)
        self.geometry("1100x720")
        self._text = text
        self._save_dir = save_dir
        self._save_name = save_name

        bar = ttk.Frame(self)
        bar.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(8, 4))
        ttk.Button(bar, text="Save as...", command=self.save_as).pack(side=tk.LEFT)
        ttk.Button(bar, text="Copy all", command=self.copy_all).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(bar, text="Close", command=self.destroy).pack(side=tk.RIGHT)
        self.status_var = tk.StringVar(value=note or "")
        ttk.Label(bar, textvariable=self.status_var, foreground="#666").pack(
            side=tk.LEFT, padx=10)

        body = ttk.Frame(self)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        self.text = tk.Text(body, wrap=tk.NONE, font="TkFixedFont", undo=False)
        ys = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.text.yview)
        xs = ttk.Scrollbar(body, orient=tk.HORIZONTAL, command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.text.insert("1.0", text)
        self.text.configure(state=tk.DISABLED)     # read-only, still selectable

    def save_as(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="Save report as", defaultextension=".txt",
            initialdir=self._save_dir or os.getcwd(), initialfile=self._save_name,
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")])
        if not path:
            return None
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(self._text)
        except OSError as e:
            messagebox.showerror("Could not save", str(e), parent=self)
            return None
        self.status_var.set("Saved: {}".format(path))
        return path

    def copy_all(self):
        self.clipboard_clear()
        self.clipboard_append(self._text)
        self.status_var.set("Copied the whole report to the clipboard.")
