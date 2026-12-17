"""Macro > Run macro...: the text of the file, the preview, and Apply.

One window from start to end. Three things are meant to be seen before anything in the
project changes: what the file says, what it would change, and what it printed. The
macro itself runs in a process of its own (core/macro_run.py).
"""

import os
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from orca_workbench.core import calc_state
from orca_workbench.core import macro_run
from orca_workbench.ui.modal import make_modal, room_for

# The save file is a file like any other: a macro can overwrite it. What the copy protects
# is the project this window holds in memory.
TRUST = ("WARNING: MACRO SCRIPTS RUN PYTHON ON YOUR PC. ONLY THE PROJECT OPEN IN THIS WINDOW IS "
         "PROTECTED BY THE PREVIEW. FILES ON YOUR PC ARE NOT, INCLUDING YOUR SAVE FILE AND "
         "RESULTS. CHECK THE CODE CAREFULLY OR HAVE AN AI AGENT ASSIST YOU.")


def states(app):
    """{calculation id: state}, as the Calculations tab shows them."""
    tab = app._ensure_tab("calculations_tab")
    return {c.id: calc_state.WORDS[tab._own_state(c)[1]] for c in app.project.planned_calcs}


class MacroWindow(tk.Toplevel):
    def __init__(self, app, path):
        super().__init__(app.root)
        self.app, self.path = app, os.path.abspath(path)
        self.title("Macro: " + os.path.basename(path))
        left, top, right, bottom = room_for(app.root)
        scale = self.winfo_fpixels("1i") / 96.0
        self.geometry("{}x{}".format(min(int(900 * scale), right - left - 60),
                                     min(int(580 * scale), bottom - top - 100)))
        self.phase = ""                 # "read", "running", "preview" or "error"
        self.source = self.result = None
        self._run, self._after = None, None

        self.buttons = ttk.Frame(self)
        self.buttons.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        self.body = ttk.Frame(self)
        self.body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12, pady=(10, 0))
        self.bind("<Escape>", lambda e: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self._gone)
        self.show_file()
        make_modal(self, app.root)

    # ------------------------------------------------------------ the pieces

    def _clear(self, phase):
        self.phase = phase
        for w in self.body.winfo_children() + self.buttons.winfo_children():
            w.destroy()

    def _say(self, text, style=None, **pack):
        # Narrow at first, or a long sentence would make the window as wide as itself.
        label = ttk.Label(self.body, text=text, justify=tk.LEFT, wraplength=400,
                          **({"style": style} if style else {}))
        label.pack(side=tk.TOP, fill=tk.X, **dict(dict(pady=(0, 6)), **pack))
        label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - 4)))
        return label

    def _warning(self, text):
        """Red and larger than the rest, between two exclamation marks."""
        size = abs(tkfont.nametofont("TkDefaultFont").actual("size"))
        row = ttk.Frame(self.body)
        row.pack(side=tk.TOP, fill=tk.X, pady=(2, 10))
        for side in (tk.LEFT, tk.RIGHT):
            ttk.Label(row, text="!", style="Warning.TLabel",
                      font=("TkDefaultFont", size * 3, "bold")).pack(side=side, padx=12)
        label = ttk.Label(row, text=text, style="Warning.TLabel", justify=tk.CENTER,
                          anchor=tk.CENTER, wraplength=400,
                          font=("TkDefaultFont", size + 3, "bold"))
        label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - 4)))

    def _headline(self, text):
        self._say(text).configure(font=("TkDefaultFont", 11, "bold"))

    def _box(self, text, title="", height=None, expand=True):
        """A read-only text with scrollbars."""
        if title:
            ttk.Label(self.body, text=title).pack(side=tk.TOP, anchor=tk.W, pady=(8, 2))
        frame = ttk.Frame(self.body)
        frame.pack(side=tk.TOP, fill=tk.BOTH, expand=expand)
        box = tk.Text(frame, wrap=tk.NONE, font="TkFixedFont", undo=False, width=40,
                      height=height or 10)
        ys = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=box.yview)
        xs = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=box.xview)
        box.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        box.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        box.insert("1.0", text)
        box.configure(state=tk.DISABLED)
        return box

    def _code(self, line=None):
        """The text of the macro with line numbers, one of them marked."""
        lines = self.source.splitlines() or [""]
        width = len(str(len(lines)))
        self.text = self._box("\n".join("{:>{}}  {}".format(i + 1, width, t)
                                        for i, t in enumerate(lines)))
        if line:
            self.text.tag_configure("wrong", background="#ffcdd2", foreground="#000000")
            self.text.tag_add("wrong", "{}.0".format(line), "{}.0".format(line + 1))
            self.text.see("{}.0".format(line))

    def _button(self, text, command):
        b = ttk.Button(self.buttons, text=text, command=command)
        b.pack(side=tk.RIGHT, padx=4)
        b.bind("<Return>", lambda e: (b.invoke(), "break")[1])
        return b

    # ------------------------------------------------------------- the steps

    def show_file(self, changed=False):
        self._clear("read")
        try:
            self.source = macro_run.read_source(self.path)
        except ValueError as e:
            self._headline(str(e))
            self._button("Close", self.close).focus_set()
            self._button("Try again", self.show_file)
            return
        self._headline("The file has changed. Run it as it is now?" if changed
                       else "Run this macro?")
        self._say(self.path, "Muted.TLabel")
        self._warning(TRUST)
        if not macro_run.uses_project(self.source):
            self._say(macro_run.NOT_A_MACRO, "Attention.TLabel")
        self._code()
        self._button("Cancel", self.close)
        self._button("Run", self.run)
        # Not on Run: the Enter that chose the file should not run it as well.
        self.text.focus_set()

    def run(self, note=""):
        """Run what is shown, on the project as it is now."""
        self._clear("running")
        self._headline(note or "The macro is running ...")
        bar = ttk.Progressbar(self.body, mode="indeterminate")
        bar.pack(side=tk.TOP, fill=tk.X, pady=(0, 8))
        bar.start(15)
        self._code()
        self._button("Stop", self.stop).focus_set()
        tab = self.app.molecules_tab
        if tab is not None:
            tab.flush_comments()        # the files say what the table says
        self._run = macro_run.Run(self.source, self.path, self.app.project, self.app.recipes,
                                  states(self.app))
        self._after = self.after(30, self._look)

    def _look(self):
        self._after = None
        result = self._run.poll()
        if result is None:
            self._after = self.after(60, self._look)
        else:
            self.result = result
            self.show_error() if result.error else self.show_preview()

    def stop(self):
        if self._run is not None and self.phase == "running":
            self._run.stop()

    def show_error(self):
        self._clear("error")
        e = self.result.error
        self._headline("Nothing has changed. " + ("Line {}:".format(e["line"]) if e["line"]
                                                  else ""))
        self._say(e["text"])
        self._code(e["line"])
        said = self.result.output
        if said.strip():
            self._box(said, "What the macro printed until then:", 5, expand=False)
        if e["details"]:
            self._box(e["details"], "Details:", 6, expand=False)
        self._button("Close", self.close)
        self._button("Run again", self.again).focus_set()

    def again(self):
        """After an error: the file has probably been corrected in an editor."""
        try:
            same = macro_run.read_source(self.path) == self.source
        except ValueError:
            same = False
        if same:
            self.run()
        else:
            self.show_file(changed=True)

    def show_preview(self):
        self._clear("preview")
        changes = self.result.changes
        self._headline(changes.headline() + ".")
        if not macro_run.uses_project(self.source):
            self._say(macro_run.NOT_A_MACRO + " If it writes any, it has already done so.",
                      "Attention.TLabel")
        for note in self.result.notes:
            self._say(note, pady=(0, 3))
        rows = changes.rows()
        if rows:
            self._table(rows)
        if self.result.output.strip():
            self._box(self.result.output, "What the macro printed:", 6, expand=not rows)
        if changes.empty:
            self._button("Close", self.close).focus_set()
        else:
            self._button("Cancel", self.close)
            self._button("Apply", self.apply).focus_set()

    def _table(self, rows):
        frame = ttk.Frame(self.body)
        frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, pady=(4, 0))
        self.table = ttk.Treeview(frame, columns=("what", "mol", "how"), show="headings",
                                  height=8, selectmode="browse")
        ys = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.table.yview)
        self.table.configure(yscrollcommand=ys.set)
        for col, text, width, grows in (("what", "Change", 130, False),
                                        ("mol", "Molecule", 190, False),
                                        ("how", "Details", 520, True)):
            self.table.heading(col, text=text, anchor=tk.W)
            self.table.column(col, width=int(width * self.winfo_fpixels("1i") / 96.0),
                              minwidth=60, stretch=grows)
        self.table.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        for row in rows:
            self.table.insert("", tk.END, values=row)
        # What does not fit into the column can be read here.
        line = self._say("", "Muted.TLabel", pady=(4, 0))
        self.table.bind("<<TreeviewSelect>>", lambda e: line.configure(text="  ".join(
            str(v) for i in self.table.selection() for v in self.table.item(i, "values"))))

    def apply(self):
        app, changes = self.app, self.result.changes
        if macro_run.fingerprint(app.project) != self._run.fingerprint:
            self.run("The project has changed in the meantime. The macro runs once more ...")
            return
        name = os.path.basename(self.path)
        tab = "calculations" if changes.new_calcs or not changes.new_molecules else "molecules"
        try:
            with app.history.step("the macro {}".format(name), tab):
                changes.write_files(app.project.root(), app.history)
                touched = changes.put_into(app.project)
        except OSError as e:
            self.result.error = {"line": None, "code": "", "details": "",
                                 "text": "The files of the molecules could not be written: "
                                         "{}".format(e)}
            self.show_error()
            return
        self.destroy()
        app.mark_dirty()
        app.refresh_all_tabs()
        molecules = app._ensure_tab("molecules_tab")
        for mol in touched:
            molecules._sync_comments(mol)
        names = [m.filename for m in changes.new_molecules]
        if names:
            molecules.select_rows(names)
        if changes.new_calcs:
            app._ensure_tab("calculations_tab").select_rows([c.id for c in changes.new_calcs])
        app._select_tab(tab + "_tab")
        app.set_status("{}: {}. Ctrl+Z takes it back.".format(name, changes.headline()))

    # --------------------------------------------------------------- the end

    def close(self):
        self.destroy()

    def _gone(self, event):
        if event.widget is self:
            if self._after is not None:
                self.after_cancel(self._after)
                self._after = None
            if self._run is not None:
                self._run.stop()
