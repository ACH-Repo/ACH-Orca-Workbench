"""The menu Macro: run a Python macro on the project, start a new one, and copy what an AI
agent needs to write one."""

import os
import tkinter as tk
from tkinter import filedialog, messagebox

from orca_workbench.core import config as config_mod
from orca_workbench.core import macro_run
from orca_workbench.core import project_summary
from orca_workbench.ui import extprog
from orca_workbench.ui.macro_window import MacroWindow, states

MOST_RECENT = 5
_TYPES = [("Python macro", "*.py"), ("All files", "*.*")]


class MacroMenu(tk.Menu):
    def __init__(self, app, menubar):
        super().__init__(menubar, tearoff=0, postcommand=self._fill)
        self.app = app
        self._fill()

    def _fill(self):
        """Drawn anew whenever it opens, for the list of recent macros."""
        self.delete(0, tk.END)
        self.add_command(label="Run macro...", command=self.on_run)
        for path in self.recent():
            folder, name = os.path.split(path)
            self.add_command(label="Run again: {}  ({})".format(name, folder),
                             command=lambda p=path: self.run(p))
        self.add_separator()
        self.add_command(label="New macro...", command=self.on_new)
        self.add_separator()
        self.add_command(label="Copy project summary", command=self.on_copy_summary)
        self.add_command(label="Copy guide for AI agents", command=self.on_copy_guide)

    @staticmethod
    def recent():
        paths = config_mod.get("recent_macros") or []
        return [p for p in paths if isinstance(p, str)][:MOST_RECENT]

    def _remember(self, path, there=True):
        path = os.path.abspath(path)
        others = [p for p in self.recent() if os.path.normcase(p) != os.path.normcase(path)]
        config_mod.set_value("recent_macros", ([path] if there else []) +
                             others[:MOST_RECENT - int(there)])

    def _folder(self):
        """Where the last macro was, else the folder of the project."""
        return next((os.path.dirname(p) for p in self.recent()
                     if os.path.isdir(os.path.dirname(p))), self.app.project.root())

    def on_run(self):
        path = filedialog.askopenfilename(parent=self.app.root, title="Run macro",
                                          initialdir=self._folder(), filetypes=_TYPES)
        if path:
            self.run(path)

    def run(self, path):
        if not os.path.isfile(path):
            self._remember(path, there=False)
            self.app.set_status("{} is not there any more.".format(path))
            return None
        self._remember(path)
        return MacroWindow(self.app, path)

    def _selected(self):
        """The file names of the molecules that are selected, on the tab in front."""
        if self.app.current_tab() == "calculations_tab":
            return list(dict.fromkeys(
                c.molecule_filename for c in self.app.calculations_tab._selected()))
        tab = self.app.molecules_tab
        return list(tab.tree.selection()) if tab is not None else []

    def _copy(self, text):
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(text)

    def on_copy_summary(self):
        app, chosen = self.app, self._selected()
        self._copy(project_summary.summary(
            app.project, app.recipes, states(app), chosen,
            cores=int(config_mod.get("default_cores", 0) or 0),
            maxcore=int(config_mod.get("default_maxcore_mb", 0) or 0)))
        app.set_status("Copied the project summary, {}.".format(
            "without atoms, because no molecule is selected" if not chosen else
            "with the atoms of {}".format(chosen[0] if len(chosen) == 1 else
                                          "{} selected molecules".format(len(chosen)))))

    def on_copy_guide(self):
        self._copy(project_summary.ai_guide())
        self.app.set_status("Copied the guide for AI agents. An agent needs the project summary "
                            "as well.")

    def on_new(self):
        """A commented example under a name of one's own, opened in the text editor."""
        path = filedialog.asksaveasfilename(
            parent=self.app.root, title="New macro", initialdir=self._folder(),
            initialfile="macro.py", defaultextension=".py", filetypes=_TYPES)
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(macro_run.example())
        except OSError as e:
            messagebox.showerror("New macro", str(e), parent=self.app.root)
            return
        self._remember(path)
        self.app.set_status("{} is open in the text editor. Save it there, then Macro > Run "
                            "again.".format(os.path.basename(path)))
        extprog.open_with(self.app.root, "text_editor_path", path, "text editor",
                          "The program in which macros and recipes are edited, e.g. Notepad++.")
