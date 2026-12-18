"""Settings > SLURM submit script: the general script, and one for the open project only.

The general script is a setting of the user on this computer and holds for every project
(core/config.py). Overwrite opens a second window with the script of the project that is
open. That one is saved in the project file and used for nothing else.

Saving is never automatic: Save changes keeps the window open, and a line beside the
buttons says what was saved, when and where, or that the text shown is not saved yet.
Close asks before it drops an edit. Nobody should start hours of jobs on a script that
was never saved.
"""

import os
import time
import tkinter as tk
from tkinter import messagebox, ttk

from orca_workbench.core import config as config_mod
from orca_workbench.core import slurm
from orca_workbench.core.project import save_project
from orca_workbench.ui.modal import make_modal
from orca_workbench.ui.tooltip import tip

KEEP = "Orcastrator fills in the parts like !!##CORES##!!, so leave them as they are."
NOT_SAVED = "Not saved yet. Jobs are built with the script from before until you press Save changes."


class ScriptWindow(tk.Toplevel):
    """A text with Save changes and Close. `in_use` is the script in effect now: the line
    above the buttons compares the text with it."""

    def __init__(self, app, parent, title, head, notes, text, reset, in_use, first_word):
        super().__init__(parent)
        self.app, self._parent, self._title = app, parent, title
        self._in_use, self._word = in_use, (first_word, "Muted.TLabel")
        self.title(title)
        self.geometry("760x580")
        self._line(head, None, (10, 6))
        for note in notes:
            self._line(note, "Attention.TLabel", (0, 6))

        self.bar = ttk.Frame(self)
        self.bar.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=8)
        ttk.Button(self.bar, text=reset[0], command=lambda: self.put(reset[1]())).pack(
            side=tk.LEFT)
        ttk.Button(self.bar, text="Close", command=self.close).pack(side=tk.RIGHT, padx=4)
        self.save_button = ttk.Button(self.bar, text="Save changes", command=self.save)
        self.save_button.pack(side=tk.RIGHT, padx=4)
        self.state_line = ttk.Label(self, wraplength=720, justify=tk.LEFT)
        self.state_line.pack(side=tk.BOTTOM, anchor=tk.W, padx=10, pady=(6, 0))

        frame = ttk.Frame(self)
        frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10)
        self.text = tk.Text(frame, wrap="none", font=("Courier", 10), undo=True)
        ys = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.text.yview)
        xs = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.text.bind("<<Modified>>", self._on_modified)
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
        self.show_state()

    def get(self):
        return self.text.get("1.0", tk.END).rstrip("\n") + "\n"

    def changed(self):
        """The text differs from the script in use (blank lines at the end do not count)."""
        return self.get().strip() != self._in_use.strip()

    def _on_modified(self, _event=None):
        self.text.edit_modified(False)      # else Tk says nothing about the next change
        self.show_state()

    def show_state(self):
        """Orange line, active button and a mark in the title while the text is not saved;
        after a save the line says when and where it went."""
        if self.changed():
            self.state_line.configure(text=NOT_SAVED, style="Attention.TLabel")
            self.save_button.state(["!disabled"])
            self.title(self._title + "   (not saved)")
        else:
            self.state_line.configure(text=self._word[0], style=self._word[1])
            self.save_button.state(["disabled"])
            self.title(self._title)

    def save(self):
        """Returns whether the text shown is now the script in use."""
        if not self.changed():
            return True
        text = self.get()
        missing = slurm.missing_required_placeholders(text)
        if missing and not messagebox.askyesno(
                "Missing placeholders",
                "The script lacks {}. Jobs built from it will not run.\n\nSave anyway?".format(
                    ", ".join("!!##{}##!!".format(m) for m in missing)), parent=self):
            return False
        word, good = self.store(text)
        self._in_use = text
        self._word = (word, "Done.TLabel" if good else "Attention.TLabel")
        self.show_state()
        return True

    def close(self):
        """Asks first if the text is not saved: save, drop it, or stay."""
        if self.changed():
            keep = messagebox.askyesnocancel(
                "Not saved", "The script has changes that are not saved.\n\n"
                "Save them before closing?", parent=self)
            if keep is None or (keep and not self.save()):
                return
        self.close_now()

    def close_now(self):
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


def _at():
    return time.strftime("%H:%M:%S")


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
            ("Reset to packaged default", slurm.default_template_text), text,
            "This is the script in use.")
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
        self.app.set_status("SLURM submit script saved. It is used for jobs that are built "
                            "from now on.")
        return ("Saved at {}. Jobs built from now on use this script, in all projects on "
                "this computer{}.".format(_at(), " that have no script of their own"
                                          if self.app.project.slurm_template else ""), True)


class ProjectScript(ScriptWindow):
    """Filled with the project's own script, else with what the window below shows: an edit
    just made there was perhaps meant for this project only."""

    def __init__(self, general):
        app, own = general.app, general.app.project.slurm_template
        self._general = general
        self._takes_over = not own or general.get() == general._was
        self._saved = False
        name = os.path.basename(app.project.path or "") or "this project"
        super().__init__(
            app, general, "SLURM submit script for {} only".format(name),
            "Used only for {} and saved in that file. ".format(name) + KEEP,
            _lacks(own or general.get(), "Press \"Reset to general script\" and put your own "
                                         "changes back in."),
            own or general.get(), ("Reset to general script", slurm.load_template),
            own or slurm.load_template(),
            "This is the script of this project." if own else
            "So far this project uses the general script. Change it here and press Save "
            "changes to give the project its own.")

    def store(self, text):
        app = self.app
        again = slurm.set_project_template(app.project, text)
        self._saved = True
        own = bool(app.project.slurm_template)
        uses = "its own" if own else "the general"
        if again is None:
            return ("Nothing has changed: this project uses {} script.".format(uses), True)
        app.mark_dirty()
        app.refresh_all_tabs()
        build = "" if not again else " {} to be built again.".format(
            "1 calculation has" if again == 1 else "{} calculations have".format(again))
        app.set_status("This project now uses {} SLURM script.{}".format(uses, build))
        if not app.project.path or app._on_tempsave():
            return ("Taken over at {} for jobs built from now on, but the project has no file "
                    "yet: save it with File > Save, or the script is lost.{}".format(
                        _at(), build), False)
        try:
            save_project(app.project)       # saved means: in the file
        except Exception as e:
            return ("Taken over at {} for jobs built from now on, but {} could not be "
                    "written: {}{}".format(_at(), os.path.basename(app.project.path), e,
                                           build), False)
        app.mark_clean()
        return ("Saved in {} at {}. This project uses {} script for jobs built from now "
                "on.{}".format(os.path.basename(app.project.path), _at(), uses, build), True)

    def close_now(self):
        """Once this window has saved an edit it took over from the window below, nothing
        is left there to save: that one closes as well."""
        general = self._general
        super().close_now()
        if self._saved and self._takes_over and general.winfo_exists():
            general.close_now()
