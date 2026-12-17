"""Settings > SLURM submit script: the general script, and one for the open project only.

The general script is a setting of the user on this computer and holds for every project
(core/config.py). Overwrite opens a second window with the script of the project that is
open. That one is saved in the project file and used for nothing else.
"""

import os
import tkinter as tk
from tkinter import messagebox, ttk

from orca_workbench.core import config as config_mod
from orca_workbench.core import slurm
from orca_workbench.ui.modal import make_modal
from orca_workbench.ui.tooltip import tip

KEEP = "Orcastrator fills in the parts like !!##CORES##!!, so leave them as they are."


class ScriptWindow(tk.Toplevel):
    """A text with Save and Cancel. `said` is told in the status line after saving."""

    def __init__(self, app, parent, title, head, notes, text, reset):
        super().__init__(parent)
        self.app, self._parent = app, parent
        self.title(title)
        self.geometry("760x560")
        self._line(head, None, (10, 6))
        for note in notes:
            self._line(note, "Attention.TLabel", (0, 6))

        self.bar = ttk.Frame(self)
        self.bar.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=8)
        ttk.Button(self.bar, text=reset[0], command=lambda: self.put(reset[1]())).pack(
            side=tk.LEFT)
        ttk.Button(self.bar, text="Cancel", command=self.close).pack(side=tk.RIGHT, padx=4)
        ttk.Button(self.bar, text="Save", command=self.save).pack(side=tk.RIGHT, padx=4)

        frame = ttk.Frame(self)
        frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10)
        self.text = tk.Text(frame, wrap="none", font=("Courier", 10), undo=True)
        ys = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.text.yview)
        xs = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.put(text)
        self.text.edit_reset()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.text.focus_set()
        make_modal(self, parent)

    def _line(self, text, style, pady):
        ttk.Label(self, text=text, wraplength=720, justify=tk.LEFT,
                  **({"style": style} if style else {})).pack(
                      side=tk.TOP, anchor=tk.W, padx=10, pady=pady)

    def put(self, text):
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", text)
        self.text.see("1.0")

    def get(self):
        return self.text.get("1.0", tk.END).rstrip("\n") + "\n"

    def save(self):
        missing = slurm.missing_required_placeholders(self.get())
        if missing and not messagebox.askyesno(
                "Missing placeholders",
                "The script lacks {}. Jobs built from it will not run.\n\nSave anyway?".format(
                    ", ".join("!!##{}##!!".format(m) for m in missing)), parent=self):
            return
        self.store(self.get())

    def close(self):
        """The window below gets the keyboard and mouse back, if it is one of these."""
        below = self._parent
        self.destroy()
        if isinstance(below, ScriptWindow) and below.winfo_exists():
            below.grab_set()
            below.text.focus_set()


def _lacks(text, reset):
    missing = slurm.missing_fixes(text)
    return ["This script lacks fixes of the packaged one:\n{}\n{}".format(
        "\n".join("- " + w for w in missing), reset)] if missing else []


class GeneralScript(ScriptWindow):
    def __init__(self, app):
        text = slurm.load_template()
        notes = _lacks(text, "Press \"Reset to packaged default\" and put your own changes "
                             "back in.")
        if app.project.slurm_template:
            notes.insert(0, "The open project does not use this script. It has its own: press "
                            "Overwrite to see it.")
        super().__init__(
            app, app.root, "SLURM submit script template",
            "Used for every job, in all projects on this computer. " + KEEP, notes, text,
            ("Reset to packaged default", slurm.default_template_text))
        self._was = self.get()
        self.overwrite = ttk.Button(self.bar, text="Overwrite", command=self.on_overwrite)
        self.overwrite.pack(side=tk.LEFT, padx=8)
        tip(self.overwrite, "Change SLURM settings for this project file only.", always=True)

    def on_overwrite(self):
        return ProjectScript(self)

    def store(self, text):
        # The same as the packaged one: store nothing, so that it goes on following the
        # package and its fixes.
        same = text.strip() == slurm.default_template_text().strip()
        config_mod.set_value(slurm.CONFIG_KEY, "" if same else text)
        self.close()
        self.app.set_status("SLURM submit script saved. It is used for jobs that are built "
                            "from now on.")


class ProjectScript(ScriptWindow):
    """Filled with the project's own script, else with what the window below shows: an edit
    just made there was perhaps meant for this project only."""

    def __init__(self, general):
        app, own = general.app, general.app.project.slurm_template
        self._general = general
        self._takes_over = not own or general.get() == general._was
        name = os.path.basename(app.project.path or "") or "this project"
        super().__init__(
            app, general, "SLURM submit script for {} only".format(name),
            "Used only for {} and saved in that file. ".format(name) + KEEP,
            _lacks(own or general.get(), "Press \"Reset to general script\" and put your own "
                                         "changes back in."),
            own or general.get(), ("Reset to general script", slurm.load_template))

    def store(self, text):
        app = self.app
        again = slurm.set_project_template(app.project, text)
        own = bool(app.project.slurm_template)
        self.close()
        if self._takes_over:            # nothing is left in the window below to be saved
            self._general.close()
        if again is None:
            app.set_status("Nothing has changed: this project uses {} SLURM script.".format(
                "its own" if own else "the general"))
            return
        app.mark_dirty()
        app.refresh_all_tabs()
        app.set_status("This project now uses {} SLURM script.{}".format(
            "its own" if own else "the general", "" if not again else
            " {} to be built again.".format("1 calculation has" if again == 1 else
                                            "{} calculations have".format(again))))
