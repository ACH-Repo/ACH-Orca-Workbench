"""Calculations tab — the unified job lifecycle: plan, derive, build, submit, monitor.

A calculation moves through: planned -> built -> submitted -> running -> done,
and others can start from its geometry (e.g. a FREQ from an OPT). Such a follow-up:
  - lives in a sibling folder under the same category as its parent
    (calcs/<mol>/<category>/OPT/...  ->  .../FREQ/...),
  - takes the parent's geometry (geometry_source = "parent:<id>", found by
    core/parent_geometry.py),
  - can't be built until the parent has finished (natural gate).

New calculations come from one window, "Add..." (ui/add_dialog.py, planned by
core/batch_add.py); "Derive..." is the same window with the selected calculations
as the start. The section on the right edits one or several of them
(core/calc_fields.py). Build and submit never write over a running job, and over
finished results only after a question (core/run_folders.py).

Merged from the former separate Calculations + Run tabs so a calc's whole state
lives in one place.
"""

import dataclasses
import os
import platform
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Dict, List, Optional, Tuple

from orca_workbench.core import batch_add, calc_fields
from orca_workbench.core import config as config_mod
from orca_workbench.core import coords as coords_mod
from orca_workbench.core import discovery as discovery_mod
from orca_workbench.core import geomspec as geomspec_mod
from orca_workbench.core import molom_link
from orca_workbench.core import procs
from orca_workbench.core import inputs as inputs_mod
from orca_workbench.ui.shortcuts import forget_edits, install_tree_shift_select
from orca_workbench.core import local_runner as local_runner_mod
from orca_workbench.core import orca_parser
from orca_workbench.core import orca_plot as orca_plot_mod
from orca_workbench.core import parent_geometry
from orca_workbench.core import provenance as provenance_mod
from orca_workbench.core import restart as restart_mod
from orca_workbench.core import run_folders
from orca_workbench.core import slurm as slurm_mod
from orca_workbench.core import slurm_runtime
from orca_workbench.core import workflow as wf_mod
from orca_workbench.core.project import Molecule, PlannedCalc, new_calc_id
from orca_workbench.ui import extprog as extprog_mod
from orca_workbench.ui import notice, results_dialog
from orca_workbench.ui.add_dialog import AddDialog
from orca_workbench.ui.mixed import DIFFERENT, make_room
from orca_workbench.ui.modal import make_modal
from orca_workbench.ui.plot_window import LivePlotWindow
from orca_workbench.ui.progress import ProgressDialog
from orca_workbench.ui.tooltip import tip


# Sentinel job id for jobs run by the local runner (vs a numeric SLURM id).
LOCAL_JOB = "local"

ALWAYS = "(always)"     # no condition
FIELD_NAMES = {"molecule": "molecule", "recipe": "recipe", "category": "category",
               "geometry": "starting geometry", "parent": "starting geometry",
               "path": "geometry file", "orbitals": "starting orbitals",
               "keywords": "extra keywords", "condition": "condition"}

# States a calc can't move on from on its own (the pipeline driver stops on them).
_TERMINAL_TAGS = ("done", "error", "skipped", "interrupted")


# Row background by lifecycle state.
_TAGS = {
    "notbuilt": "#fffde7",     # pale yellow — planned / has issue
    "waiting": "#eeeeee",      # grey — derived, waiting on parent / condition
    "built": "",               # white — built, not submitted
    "running": "#e3f2fd",      # pale blue — queued / running
    "done": "#e8f5e9",         # pale green — terminated normally
    "error": "#ffebee",        # pale red — error in output
    "skipped": "#ede7f6",      # pale purple — condition not met, won't run
    "interrupted": "#ffe0b2",  # pale orange — stopped before finishing
    "check": "#ffe0b2",        # the same orange: would write into another one's folder
}


# Reading job outputs: how many files at once. On the gateway, the day after
# the power cut (2026-12-14), the first redraw of a 50-calc project took 77 s
# and the second, after the cache was emptied, 134 s (with squeue). Parsing a
# 256 KB tail takes ~0.03 s, zero-byte runs included, so the time is waiting
# on the shared filesystem - and waits overlap in threads.
READ_WORKERS = 8


def run_in_threads(func, items, workers=READ_WORKERS):
    # type: (object, list, int) -> int
    """Call func(item) for every item, up to `workers` at a time. Errors are
    swallowed: this only warms a cache, and the caller reads again whatever
    failed. Returns how many items there were."""
    items = list(items)

    def quiet(item):
        try:
            func(item)
        except Exception:
            pass
    if len(items) <= 1 or workers <= 1:
        for item in items:
            quiet(item)
        return len(items)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as ex:
        list(ex.map(quiet, items))
    return len(items)


# The right-click menu's spectrum plots, in menu order: (kind, what it needs).
# ENDOR is drawn from the same EPR calcs as EPR.
SPECTRUM_KINDS = (("IR", "FREQ"), ("NMR", "NMR"), ("UV-Vis", "TD-DFT"),
                  ("EPR", "EPR"), ("ENDOR", "EPR"))
# Shown greyed out when the selection has nothing to plot. Every other kind is
# left out of the menu then (Christian, 2026-12-14: greyed entries "will only
# clutter the screen the more plot types are added ... except for IR because it
# is so common").
ALWAYS_SHOWN_SPECTRA = ("IR",)


def spectrum_menu_entries(counts):
    # type: (Dict[str, int]) -> List[Tuple[str, str, bool]]
    """(label, kind, enabled) for each spectrum entry of the right-click menu,
    given how many finished calcs of the selection each kind can plot."""
    out = []
    for kind, needs in SPECTRUM_KINDS:
        n = counts.get(kind, 0)
        if n:
            out.append(("Plot {} spectrum ({} selected)".format(kind, n), kind, True))
        elif kind in ALWAYS_SHOWN_SPECTRA:
            out.append(("Plot {} spectrum  (select finished {})".format(kind, needs),
                        kind, False))
    return out


class CalculationsTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self._editor_for = []           # the calculations the fields show
        self._editor_shows = None       # and which of them were locked (_editor_state)
        self._differing = set()         # fields in which they differ
        self._suppress = False
        self._squeue_states = None  # type: Optional[dict]
        self._clipboard_ids = []  # type: List[str]
        # Parse cache: path -> (mtime, size, parsed dict). Avoids re-reading a
        # (possibly huge) .out on every refresh when it hasn't changed.
        self._parse_cache = {}
        # Local-run support: surfaced when sbatch isn't available (i.e. a PC).
        self._local_mode = not slurm_runtime.sbatch_available()
        self._local_runner = None      # type: Optional[local_runner_mod.LocalRunner]
        self._local_poll_id = None
        # Live pipeline driver (Workflow tab "Run pipeline"): calc ids under
        # automatic build→run→gate-evaluate control, plus its polling handle.
        self._pipeline_ids = set()     # type: set
        self._pipeline_poll_id = None
        self._pipeline_reports = []    # type: list
        # Interrupt button (cluster mode): whether we've queried squeue since the
        # last submit/open. False => the button is "disarmed" and a press refreshes
        # status first; True => it reflects real active-job state.
        self._status_known = False
        self._btn_interrupt = None     # type: Optional[tk.Button]
        # Calc id -> finished outputs in its folder that the user agreed to replace.
        self._may_replace = {}         # type: Dict[str, tuple]
        self._left_out = []            # type: list
        self._tail_ended = {}          # (path, time, size) -> the end of that output
        self._shared = {}              # calc id -> whose folder it would write into
        self._build()

    def reconcile_after_load(self):
        """Called after a project is opened: query job status so calcs that were
        'running' when the app last closed are re-evaluated (a local job, or a
        cluster job no longer in the queue, shows as 'interrupted' rather than
        forever 'running'). The parse cache is NOT emptied here: it was filled
        moments ago by `prefetch_outputs`, and every lookup checks the file's
        time and size, so nothing stale is used. Emptying it made opening a
        project read every .out twice (on the gateway: 77 s, then 134 s)."""
        self.on_refresh_status()
        self._maybe_prompt_detect()

    def prefetch_outputs(self, note=False):
        """Read the .out of every submitted calc into the parse cache, several
        at a time, so the redraws that follow only look the results up. Files
        unchanged since the last read cost one stat each."""
        calcs = [c for c in self.app.project.planned_calcs if c.job_id and c.rundir]
        if not calcs:
            return
        if note:
            procs.note("reading {} job output(s), {} at a time".format(
                len(calcs), READ_WORKERS))
        t0 = time.time()
        run_in_threads(self._parse_out, calcs)
        if note:
            procs.note("read {} job output(s) in {:.1f} s".format(len(calcs), time.time() - t0))

    def _maybe_prompt_detect(self):
        """If the freshly-opened project has calcs that were clearly submitted
        outside the app (output files on disk but no job_id), offer to link them
        — so a `submit_all.sh` run doesn't leave them invisible to monitoring."""
        try:
            pending = discovery_mod.unlinked_with_output(self.app.project)
        except Exception:
            return
        if not pending:
            return
        procs.note("asking: detect {} submitted job(s)?".format(len(pending)))
        if messagebox.askyesno(
                "Detect submitted jobs?",
                "{} calculation(s) look submitted (output files are on disk) but "
                "aren't linked to the app, so their status and results won't "
                "show.\n\nDetect and link them now?".format(len(pending))):
            self.on_detect_jobs()

    # ------------------------------------------------------------------ UI

    def _build(self):
        # Primary toolbar, arranged left→right by typical chronology of use:
        #   create -> build ......... monitor | launch
        # One grid holds both toolbar rows: column 0 is the left-hand row frames
        # (bar, bar2), the columns after it are the right-hand cluster, so a
        # second-row button can sit exactly under a first-row one (Status
        # report under Detect jobs).
        top = ttk.Frame(self)
        top.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(4, 4))
        top.columnconfigure(0, weight=1)
        bar = ttk.Frame(top)
        bar.grid(row=0, column=0, sticky="ew")

        # Most-used entry point, most prominent, leftmost.
        b_add = tk.Button(bar, text="Add...", command=self.on_add,
                          font=("TkDefaultFont", 10, "bold"))
        b_add.pack(side=tk.LEFT, padx=(0, 2))
        b_derive = ttk.Button(bar, text="Derive...", command=self.on_derive)
        b_remove = ttk.Button(bar, text="Remove", command=self.on_remove)
        for b in (b_derive, b_remove):
            b.pack(side=tk.LEFT, padx=2)
        b_deconstruct = tk.Button(bar, text="DECONSTRUCT", command=self.on_deconstruct,
                                  bg="#c0392b", activebackground="#a93226",
                                  fg="white", activeforeground="white")
        b_deconstruct.pack(side=tk.LEFT, padx=2)
        tip(b_deconstruct, "Remove the selected calculations AND delete their run folders from "
                           "disk. This cannot be undone.")
        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8, pady=2)
        b_build = tk.Button(bar, text="Build", command=self.on_build,
                            font=("TkDefaultFont", 10, "bold"))
        b_build.pack(side=tk.LEFT, padx=2)

        # Right-hand cluster, left→right: Detect jobs | Refresh | launch.
        # Monitoring: distinct, bigger/bolder, light shade, just left of the launch action.
        b_detect = ttk.Button(top, text="Detect jobs", command=self.on_detect_jobs)
        b_detect.grid(row=0, column=1, sticky="ew", padx=2)
        b_status = tk.Button(top, text="Refresh (F5)", command=self.on_refresh_status,
                             font=("TkDefaultFont", 11, "bold"),
                             bg="#d3e6f5", activebackground="#c3dcf0")
        b_status.grid(row=0, column=2, padx=2)

        # Launch action: own place, far right, signal (amber) colour. The label
        # and behaviour adapt to the environment — sbatch present → cluster
        # Submit; absent (a PC) → run ORCA locally through a serial queue.
        if self._local_mode:
            ttk.Label(top, text="run at once:").grid(row=0, column=3, padx=(8, 0))
            self.concurrency_var = tk.IntVar(value=1)
            sp = ttk.Spinbox(top, from_=1, to=16, width=3, textvariable=self.concurrency_var)
            sp.grid(row=0, column=4, padx=(2, 2))
            b_stop = tk.Button(top, text="Stop", command=self.on_stop_local)
            b_stop.grid(row=0, column=5, padx=(6, 2))
            b_submit = tk.Button(top, text="Run locally >", command=self.on_run_local,
                                 font=("TkDefaultFont", 10, "bold"),
                                 bg="#e0a35a", activebackground="#e8b673", fg="#222222")
            b_submit.grid(row=0, column=6, padx=(6, 0))
            tip(b_submit, "Run the built calculations with ORCA on this computer, one after "
                          "another.")
            tip(b_stop, "Stop the running job and empty the queue.")
            tip(sp, "How many ORCA jobs run at the same time. Keep 1 unless the computer has "
                    "cores to spare.")
        else:
            b_unatt = tk.Button(top, text=">> Unattended", command=self.on_submit_unattended,
                                bg="#cdebc5", activebackground="#bfe2b6")
            b_unatt.grid(row=0, column=3, padx=(6, 0))
            b_submit = tk.Button(top, text="Submit >", command=self.on_submit,
                                 font=("TkDefaultFont", 10, "bold"),
                                 bg="#e0a35a", activebackground="#e8b673", fg="#222222")
            b_submit.grid(row=0, column=4, padx=(6, 0))
            tip(b_submit, "Send the selected calculations to SLURM, or all built ones if none "
                          "is selected.")
            tip(b_unatt, "Submit OPT and follow-ups at once; each follow-up waits for its "
                         "parent. You can then close the app.")
        # Second row of the right-hand cluster: Status report under Detect jobs,
        # both stretched to one width.
        b_report = ttk.Button(top, text="Status report...", command=self.on_status_report)
        b_report.grid(row=1, column=1, sticky="ew", padx=2, pady=(2, 0))
        tip(b_report, "Write a text report on all calculations: their state, and what went "
                      "wrong in those that failed.")
        tip(b_detect, "Find the SLURM job numbers of calculations that were submitted outside "
                      "the app.")

        # Interrupt (cluster only; local mode already has its own Stop button). A
        # two-stage cancel that appears once calcs have been submitted and floats in
        # the gap between Build and the right-hand cluster. _update_interrupt_button()
        # shows/hides, colours and arms it.
        if not self._local_mode:
            self._btn_interrupt = tk.Button(bar, text="Interrupt", command=self.on_interrupt,
                                            font=("TkDefaultFont", 10, "bold"))
            tip(self._btn_interrupt,
                "Cancel the running and queued jobs. The first click looks which ones there "
                "are, the second cancels them.")
            self._update_interrupt_button()

        tip(b_add, "Add calculations: one or several recipes for the selected molecules, or for "
                   "all if none is selected.")
        tip(b_derive, "Add a follow-up, e.g. a FREQ, that starts from the optimised geometry "
                      "of the selected calculations (Ctrl+C, Ctrl+V).")
        tip(b_remove, "Remove the selected calculations from the project (Delete). Their files "
                      "stay on disk.")
        tip(b_build, "Write the ORCA input and the job script of the selected calculations, or "
                     "of all if none is selected.")
        tip(b_submit, "Send the selected calculations to SLURM, or all built ones if none is "
                      "selected.")
        tip(b_status, "Ask SLURM for the state of the jobs (F5).")

        # Secondary row: less-frequent options.
        bar2 = ttk.Frame(top)
        bar2.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        b_open = ttk.Button(bar2, text="Open project folder", command=self.on_open_folder)
        b_open.pack(side=tk.LEFT, padx=2)
        b_import = ttk.Button(bar2, text="Import calcs...", command=self.on_import_calcs)
        b_import.pack(side=tk.LEFT, padx=2)
        tip(b_import, "Take over calculations from a folder with ORCA inputs and outputs.")
        self.write_submit_var = tk.BooleanVar(value=True)
        cb = ttk.Checkbutton(bar2, text="write submit_all.sh on Build", variable=self.write_submit_var)
        cb.pack(side=tk.LEFT, padx=12)
        tip(b_open, "Open the project folder in the file manager.")
        tip(cb, "Also write submit_all.sh, a script that submits every built calculation from "
                "a terminal.")

        # Main split: tree | editor
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=4, pady=4)
        self.notices = notice.Notices(ttk.Frame(self), paned)

        left = ttk.Frame(paned)
        paned.add(left, weight=3)
        columns = ("type", "molecule", "recipe", "parent", "state", "job", "path")
        self.tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="extended")
        self._col_labels = {
            "type": "Type", "molecule": "Molecule", "recipe": "Recipe",
            "parent": "Parent", "state": "State", "job": "Job", "path": "Target dir",
        }
        for col, width, anchor in [
            ("type", 55, tk.W), ("molecule", 90, tk.W), ("recipe", 150, tk.W),
            ("parent", 90, tk.W), ("state", 180, tk.W), ("job", 70, tk.W),
            ("path", 240, tk.W),
        ]:
            self.tree.heading(col, text=self._col_labels[col],
                              command=lambda c=col: self._on_header_click(c))
            self.tree.column(col, width=width, anchor=anchor)
        # Sort state: None = project order. Within any sort, finished calcs rank
        # to the top of each group and unbuilt/interrupted ones to the bottom.
        self._sort_col = None
        self._sort_desc = False
        # Pack the scrollbar BEFORE the tree: this table is wider than its pane, so
        # an expand=True tree packed first would consume the whole cavity and leave
        # the scrollbar zero width (scrollable by wheel, but no draggable bar).
        sb = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        for tag, color in _TAGS.items():
            self.tree.tag_configure(tag, background=color)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Control-a>", self._select_all)
        self.tree.bind("<Control-A>", self._select_all)
        install_tree_shift_select(self.tree)
        self.tree.bind("<Control-c>", lambda e: self._copy())
        self.tree.bind("<Control-C>", lambda e: self._copy())
        self.tree.bind("<Control-v>", lambda e: self._paste())
        self.tree.bind("<Control-V>", lambda e: self._paste())
        self.tree.bind("<Delete>", lambda e: (self.on_remove(), "break")[1])
        self.tree.bind("<Double-1>", self._on_double_click)
        # Ctrl+Enter (rebindable: Settings > Keyboard shortcuts) = the launch
        # action, same as the amber button (Run locally on a PC, Submit on the
        # cluster). Bound on the calc TABLE only, so a text field elsewhere can
        # never launch jobs; both actions confirm before doing anything.
        from orca_workbench.core import keymap
        for seq in keymap.sequence_variants(keymap.sequence("calc.launch")):
            self.tree.bind(seq, lambda e: (self._launch_shortcut(), "break")[1])
        self.tree.bind("<Button-3>", self._on_right_click)
        self.tree.bind("<Enter>", lambda e: self.tree.focus_set(), add="+")
        tip(self.tree,
            "Double-click shows the progress of a calculation, right-click its plots and "
            "results. More: Help > Tables and keys.")

        right = ttk.Frame(paned)
        paned.add(right, weight=2)
        self._build_editor(right)

        log_frame = ttk.LabelFrame(self, text="Log")
        log_frame.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(0, 4))
        self.log = tk.Text(log_frame, height=6, wrap="word", state=tk.DISABLED, font=("Courier", 9))
        _logsb = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log.yview)
        self.log.configure(yscrollcommand=_logsb.set)
        _logsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def _build_editor(self, right):
        """The section for everything that belongs to a calculation. With several rows
        selected it changes all of them; a field they do not agree on shows DIFFERENT."""
        editor = self._editor_box = ttk.LabelFrame(right, text="Edit selected calculation")
        editor.pack(side=tk.TOP, fill=tk.X, padx=2, pady=2)
        editor.columnconfigure(1, weight=1)
        self.mol_var, self.recipe_var = tk.StringVar(), tk.StringVar()
        self.category_var = tk.StringVar(value="gen")
        self.geom_mode_var = tk.StringVar(value="initial")
        self.geom_path_var, self.parent_var = tk.StringVar(), tk.StringVar()
        self.orbitals_var = tk.StringVar(value="0")
        self.keywords_var, self.constraints_var = tk.StringVar(), tk.StringVar()
        self.gate_var, self.gate_source_var = tk.StringVar(), tk.StringVar()
        self._sources = []              # see calc_fields.source_options
        row = [0]

        def line(text, widget):
            lbl = ttk.Label(editor, text=text)
            lbl.grid(row=row[0], column=0, sticky=tk.NW, padx=4, pady=3)
            widget.grid(row=row[0], column=1, sticky=tk.EW, padx=4, pady=2)
            row[0] += 1
            return lbl

        def combo(var, field, parent=editor):
            cb = ttk.Combobox(parent, textvariable=var, state="readonly", width=20)
            cb.bind("<<ComboboxSelected>>", lambda e: self._on_field_change(field))
            return cb

        self._editor_note = ttk.Label(editor, justify=tk.LEFT)
        self._editor_note.grid(row=0, column=0, columnspan=2, sticky=tk.EW, padx=4, pady=(0, 2))
        self._editor_note.bind("<Configure>", lambda e: self._editor_note.configure(
            wraplength=max(200, e.width)))
        row[0] = 1

        self.mol_combo = combo(self.mol_var, "molecule")
        tip(line("Molecule:", self.mol_combo),
            "The molecule this calculation is for.")
        self.recipe_combo = combo(self.recipe_var, "recipe")
        tip(line("Recipe:", self.recipe_combo),
            "The ORCA input this calculation uses, from the Recipes tab.")
        self.cat_entry = self._entry(editor, self.category_var, "category")
        tip(line("Category:", self.cat_entry),
            "A folder level below the molecule, to keep groups of calculations apart.")

        geom = ttk.Frame(editor)
        geom.columnconfigure(1, weight=1)

        def radio(text, value):
            return ttk.Radiobutton(geom, text=text, variable=self.geom_mode_var, value=value,
                                   command=lambda: self._on_field_change("geometry"))
        self.rb_init = radio("the molecule's own coordinates", "initial")
        self.rb_parent = radio("of calculation:", "parent")
        self.rb_file = radio("file:", "file")
        tip(self.rb_init, "Start from the coordinates on the Molecules tab.")
        tip(self.rb_parent, "Start from the geometry that another calculation of this molecule "
                            "ends with, once it has finished.")
        tip(self.rb_file, "Start from a file of your own (.xyz or .inp).")
        self.rb_init.grid(row=0, column=0, columnspan=3, sticky=tk.W)
        self.rb_parent.grid(row=1, column=0, sticky=tk.W)
        self.parent_combo = combo(self.parent_var, "parent", geom)
        self.parent_combo.grid(row=1, column=1, columnspan=2, sticky=tk.EW, pady=1)
        self.orbitals_box = ttk.Checkbutton(
            geom, text="and its orbitals (MOREAD)", variable=self.orbitals_var,
            onvalue="1", offvalue="0", command=lambda: self._on_field_change("orbitals"))
        self.orbitals_box.grid(row=2, column=1, columnspan=2, sticky=tk.W)
        tip(self.orbitals_box, "Converges much faster. Both recipes must use the same basis set.")
        self.rb_file.grid(row=3, column=0, sticky=tk.W)
        self.geom_entry = self._entry(geom, self.geom_path_var, "path")
        self.geom_entry.grid(row=3, column=1, sticky=tk.EW)
        self.geom_browse = ttk.Button(geom, text="Browse...", command=self.on_browse_geom)
        self.geom_browse.grid(row=3, column=2, padx=(2, 0))
        tip(line("Geometry:", geom),
            "What the calculation starts from.")

        cons = ttk.Frame(editor)
        self.cons_button = ttk.Button(cons, text="Constraints / scan...",
                                      command=lambda: self._edit_geom_specs(self._changeable()))
        self.cons_button.pack(side=tk.RIGHT)
        ttk.Label(cons, textvariable=self.constraints_var).pack(side=tk.LEFT)
        tip(self.cons_button, "Hold or scan bonds, angles and dihedrals of the selected "
                              "optimisations.")
        tip(line("Constraints:", cons),
            "What is held or scanned during an optimisation.")
        self.keywords_entry = self._entry(editor, self.keywords_var, "keywords")
        tip(line("Extra keywords:", self.keywords_entry),
            "Added to the ! line of the input, e.g. UseSym or TightSCF.")
        gate = ttk.Frame(editor)
        gate.columnconfigure(1, weight=1)
        self.gate_combo = combo(self.gate_var, "condition", gate)
        self.gate_combo.configure(values=[ALWAYS] + list(wf_mod.PREDICATES.values()))
        self.gate_combo.grid(row=0, column=0, columnspan=2, sticky=tk.EW)
        ttk.Label(gate, text="in").grid(row=1, column=0, sticky=tk.W, padx=(0, 4))
        self.gate_source = combo(self.gate_source_var, "condition", gate)
        self.gate_source.grid(row=1, column=1, sticky=tk.EW, pady=(1, 0))
        tip(line("Run only if:", gate),
            "The calculation is skipped if this does not hold for the other one.")

        info = ttk.LabelFrame(right, text="Resolved info")
        info.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=2, pady=2)
        self.info_text = tk.Text(info, height=6, wrap="word", state=tk.DISABLED, font=("Courier", 9))
        _infosb = ttk.Scrollbar(info, orient=tk.VERTICAL, command=self.info_text.yview)
        self.info_text.configure(yscrollcommand=_infosb.set)
        _infosb.pack(side=tk.RIGHT, fill=tk.Y)
        self.info_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._load_editor()

    def _entry(self, parent, var, field):
        """A text field that writes while it is typed in."""
        e = ttk.Entry(parent, textvariable=var)

        def show(text):
            self._suppress = True
            try:
                var.set(text)
            finally:
                self._suppress = False
        make_room(e, var, lambda: field in self._differing, show)
        var.trace_add("write", lambda *_: self._on_field_change(field))
        return e

    # ------------------------------------------------------------- refresh

    def refresh(self):
        self.mol_combo["values"] = [m.filename for m in self.app.project.molecules]
        self.recipe_combo["values"] = [r.name for r in self.app.recipes]
        # Update rows *in place* rather than delete+reinsert: a full rebuild every
        # poll tick would wipe the current selection and the shift-click anchor,
        # so range-selecting while a pipeline runs would keep breaking.
        self._shared = run_folders.shared(self.app.project.planned_calcs, self._folder_of)
        self._show_shared()
        want_ids = [c.id for c in self.app.project.planned_calcs]
        want_set = set(want_ids)
        for iid in self.tree.get_children(""):
            if iid not in want_set:
                self.tree.delete(iid)
        for idx, c in enumerate(self.app.project.planned_calcs):
            values = self._row_values(c)
            tag = self._row_tag(c)
            if self.tree.exists(c.id):
                self.tree.item(c.id, values=values, tags=(tag,))
                if self.tree.index(c.id) != idx:
                    self.tree.move(c.id, "", idx)
            else:
                self.tree.insert("", idx, iid=c.id, values=values, tags=(tag,))
        self._apply_sort()   # reorder the display if a column sort is active
        # In-place updates keep the selection. The fields are filled anew when rows have
        # gone, or when one of them can no longer be changed (a job has started).
        if self._editor_state() != self._editor_shows:
            self._load_editor()
        self._update_interrupt_button()

    # -------------------------------------------------------------- sorting

    # Lower rank = nearer the top of its group: finished first, then in-progress,
    # then not-yet-run, with interrupted/error/skipped pushed to the bottom.
    _SORT_RANK = {"done": 0, "running": 1, "waiting": 2, "built": 2,
                  "notbuilt": 3, "check": 3, "skipped": 4, "interrupted": 5, "error": 6}

    def _completion_rank(self, calc):
        return self._SORT_RANK.get(self._display_state(calc)[1], 9)

    def _on_header_click(self, col):
        """Ascending, descending, and with the third click the project's order."""
        if self._sort_col != col:
            self._sort_col, self._sort_desc = col, False
        elif not self._sort_desc:
            self._sort_desc = True
        else:
            self._sort_col, self._sort_desc = None, False
        self._refresh_heading_arrows()
        self.refresh()      # puts the rows into the project's order, then sorts

    def _refresh_heading_arrows(self):
        for col, label in self._col_labels.items():
            arrow = ""
            if col == self._sort_col:
                arrow = " ▼" if self._sort_desc else " ▲"
            self.tree.heading(col, text=label + arrow)

    def _apply_sort(self):
        if not self._sort_col:
            return  # project order (already applied in place by refresh)
        cols = ("type", "molecule", "recipe", "parent", "state", "job", "path")
        ci = cols.index(self._sort_col)

        def primary(calc):
            if self._sort_col == "state":
                return self._completion_rank(calc)
            return str(self._row_values(calc)[ci]).lower()

        calcs = list(self.app.project.planned_calcs)
        # Stable two-pass: completion rank first (always finished-on-top within a
        # group), then the chosen column — so reversing the column doesn't flip
        # the finished-first secondary order.
        calcs.sort(key=self._completion_rank)
        calcs.sort(key=primary, reverse=self._sort_desc)
        for idx, c in enumerate(calcs):
            if self.tree.exists(c.id):
                self.tree.move(c.id, "", idx)

    def _row_values(self, calc):
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.app.get_recipe(calc.recipe_name)
        calctype = recipe.calctype if recipe else "?"
        parent = self.app.project.calc_by_id(calc.parent_id) if calc.parent_id else None
        parent_disp = self._short(parent) if parent else ""
        state, _ = self._display_state(calc)
        path = self._target_dir(calc, mol, recipe)
        return (calctype, calc.molecule_filename, calc.recipe_name, parent_disp,
                state, calc.job_id or "", path)

    def _row_tag(self, calc):
        return self._display_state(calc)[1]

    def _short(self, calc):
        if calc is None:
            return ""
        recipe = self.app.get_recipe(calc.recipe_name)
        t = recipe.calctype if recipe else "?"
        return "{} {}".format(t, calc.molecule_filename)

    # --------------------------------------------------------- lifecycle

    def _own_state(self, calc):
        # type: (PlannedCalc) -> Tuple[str, str, bool, bool]
        """(label, tag, done, active). done = finished OK; active = queued/running."""
        if not calc.exported:
            return ("planned", "notbuilt", False, False)
        if not calc.job_id:
            return ("built, not submitted", "built", False, False)
        # Local-run jobs: only THIS app's runner can have one running. If the
        # runner isn't tracking it as live, it can't still be running (local jobs
        # die with the app) — so an incomplete .out means it was interrupted.
        if calc.job_id == LOCAL_JOB:
            if self._local_runner is not None:
                st = self._local_runner.state(calc.id)
                if st == local_runner_mod.QUEUED:
                    return ("local: queued", "running", False, True)
                if st == local_runner_mod.RUNNING:
                    return ("local: running", "running", False, True)
                if st == local_runner_mod.CANCELLED:
                    return ("local: cancelled", "interrupted", False, False)
            parsed = self._parse_out(calc)
            if parsed is None:
                return ("interrupted — no output (local run was lost)", "interrupted", False, False)
            if parsed.get("has_error"):
                return ("error in output", "error", False, False)
            if parsed.get("terminated_normally"):
                return ("done — terminated normally", "done", True, False)
            return ("interrupted — local run stopped before finishing",
                    "interrupted", False, False)
        # Cluster job (numeric id). squeue is the source of truth for "running".
        sq = self._squeue_states
        if sq and calc.job_id in sq:
            return ("queue: {}".format(sq[calc.job_id]), "running", False, True)
        parsed = self._parse_out(calc)
        if parsed is not None:
            if parsed.get("has_error"):
                return ("error in output", "error", False, False)
            if parsed.get("terminated_normally"):
                return ("done — terminated normally", "done", True, False)
            # .out exists but incomplete. If we've actually queried squeue and the
            # job isn't there, it left the queue without finishing = interrupted.
            if sq is not None:
                return ("interrupted — job left the queue before finishing",
                        "interrupted", False, False)
            return ("running — {}".format(orca_parser.short_status(parsed)), "running", False, True)
        # No .out. If squeue was queried and the job is gone, it never produced
        # output = interrupted; otherwise it's freshly submitted.
        if sq is not None:
            return ("interrupted — job not in queue, no output", "interrupted", False, False)
        return ("submitted (job {})".format(calc.job_id), "running", False, True)

    def _gate_status(self, calc):
        # type: (PlannedCalc) -> str
        """Conditional gate state: 'none' (no gate) | 'pending' | 'open' | 'closed'.

        A gate ({source: calc_id, predicate: name}) comes from a Workflow
        Condition node: this calc runs only once the source calc finishes and
        the predicate holds on its output.
        """
        gate = getattr(calc, "gate", None)
        if not gate:
            return "none"
        source = self.app.project.calc_by_id(gate.get("source"))
        if source is None:
            return "open"  # source vanished — don't trap the calc forever
        _, src_tag, sdone, sactive = self._own_state(source)
        if sdone:
            return wf_mod.gate_outcome(gate.get("predicate", "terminated_ok"), True,
                                       self._read_out(source))
        # The source failed/was interrupted and isn't coming back → the condition
        # can never be satisfied, so the gate is permanently closed.
        if not sactive and src_tag in ("error", "interrupted"):
            return "closed"
        return "pending"

    def _gate_label(self, calc):
        gate = getattr(calc, "gate", None)
        if not gate:
            return ""
        source = self.app.project.calc_by_id(gate.get("source"))
        pred = wf_mod.PREDICATES.get(gate.get("predicate", ""), gate.get("predicate", "condition"))
        return "{} → {}".format(self._short(source) if source else "?", pred)

    def _display_state(self, calc):
        # type: (PlannedCalc) -> Tuple[str, str]
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.app.get_recipe(calc.recipe_name)
        ok, issue = self._validate(calc, mol, recipe)
        other = self._shared.get(calc.id)
        if other is not None and not calc.job_id:
            return ("same folder as {}{}".format(
                self._short(other), " (submitted)" if other.job_id else ""), "check")
        # Conditional gate takes precedence while the calc hasn't run: a closed
        # gate means it never will; a pending one means it's waiting on a sibling.
        if not calc.job_id:
            gst = self._gate_status(calc)
            if gst == "closed":
                return ("skipped — condition not met", "skipped")
            if gst == "pending":
                gate = calc.gate or {}
                src = self.app.project.calc_by_id(gate.get("source"))
                return ("waiting for condition ({})".format(self._short(src) if src else "?"),
                        "waiting")
        if not calc.exported:
            if calc.parent_id:
                parent = self.app.project.calc_by_id(calc.parent_id)
                if parent is not None:
                    _, ptag, pdone, pactive = self._own_state(parent)
                    if not pdone:
                        if not pactive and ptag in ("error", "interrupted"):
                            return ("skipped — upstream didn't finish", "skipped")
                        return ("waiting for parent ({})".format(self._short(parent)), "waiting")
            if not ok:
                return (issue, "notbuilt")
            return ("ready to build", "notbuilt")
        label, tag, _done, _active = self._own_state(calc)
        return (label, tag)

    # Status only needs the end of the file (termination/error markers, the last
    # SCF block, the latest opt cycle), so we parse just the tail of big outputs.
    # An ORCA opt of a large molecule can be tens of MB; reading the whole thing
    # for every row was the main reason opening a 40-calc project took minutes.
    _STATUS_TAIL_BYTES = 256 * 1024

    def _parse_out(self, calc):
        path = self._out_path(calc)
        if not path or not os.path.isfile(path):
            return None
        try:
            st = os.stat(path)
            sig = (st.st_mtime, st.st_size)
        except OSError:
            return None
        cached = self._parse_cache.get(path)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]  # unchanged since last parse — reuse
        try:
            with open(path, "rb") as f:
                if sig[1] > self._STATUS_TAIL_BYTES:
                    f.seek(-self._STATUS_TAIL_BYTES, os.SEEK_END)
                data = f.read()
            parsed = orca_parser.parse_orca_output(data.decode("utf-8", errors="replace"))
        except (IOError, OSError):
            return None
        # Bound the cache (one entry per output file is plenty for any project).
        if len(self._parse_cache) > 500:
            self._parse_cache.clear()
        self._parse_cache[path] = (sig[0], sig[1], parsed)
        return parsed

    def _out_path(self, calc):
        if not calc.job_id or not calc.rundir:
            return None
        rundir_abs = os.path.join(self.app.project.root(), calc.rundir)
        return slurm_runtime.find_output_file(rundir_abs, calc.molecule_filename, calc.job_id,
                                              replaced=calc.replaced_job_ids())

    def _open_out_text(self, path):
        """Open an ORCA .out in the user's configured text editor (Settings > External
        programs > Text editor). Prompts for one if unset; never crashes on a bad path."""
        from orca_workbench.ui import extprog
        extprog.open_with(self, "text_editor_path", path, "text editor",
                          "Choose a plain-text editor for ORCA .out / .inp files "
                          "(e.g. Notepad++, VS Code, gedit).")

    # ------------------------------------------------------- selection/editor

    def _on_select(self, _event):
        if self._selected() != self._editor_for:
            forget_edits(self)      # Ctrl+Z in a field must not bring another row's text
        self._load_editor()

    def _locked(self, calc):
        # type: (PlannedCalc) -> str
        """Why `calc` is not to be changed, "" if it may be. One that stopped with an error
        may: the change is used when it is built again."""
        if not calc.job_id:
            return ""
        _label, _tag, done, active = self._own_state(calc)
        return "finished" if done else "queued or running" if active else ""

    def _changeable(self):
        # type: () -> List[PlannedCalc]
        return [c for c in self._selected() if not self._locked(c)]

    def _editor_state(self):
        """What the fields depend on, to notice a change that was not made in them."""
        return [(c.id, self._locked(c), dataclasses.astuple(dataclasses.replace(
            c, inp_path=None, slurm_path=None, restarts=None))) for c in self._selected()]

    def _load_editor(self):
        """Show the selected calculations in the fields."""
        chosen = self._editor_for = self._selected()
        calcs = self._changeable() or chosen        # the values are those of what would change
        self._editor_shows = self._editor_state()
        self._differing = set()
        one, free = len(calcs) == 1, bool(self._changeable())

        def show(var, field, values):
            value = calc_fields.common(values) if calcs else ""
            if value is calc_fields.DIFFERS:
                self._differing.add(field)
                value = DIFFERENT
            var.set(value or "")
        self._suppress = True
        try:
            show(self.mol_var, "molecule", [c.molecule_filename for c in calcs])
            show(self.recipe_var, "recipe", [c.recipe_name for c in calcs])
            show(self.category_var, "category", [c.category for c in calcs])
            modes = [calc_fields.geometry_mode(c) for c in calcs]
            mode = calc_fields.common(modes) if calcs else "initial"
            self.geom_mode_var.set("" if mode is calc_fields.DIFFERS else mode)
            show(self.geom_path_var, "path",
                 [c.geometry_source[len("file:"):] if m == "file" else ""
                  for c, m in zip(calcs, modes)])
            self._sources = calc_fields.source_options(
                calcs, self.app.project.planned_calcs, self._calctype_of)
            self._show_option(self.parent_var, {c.id: c.parent_id for c in calcs})
            orbitals = calc_fields.common([bool(c.orbital_source) for c in calcs])
            self.orbitals_var.set("1" if calcs and orbitals is True else "0")
            show(self.keywords_var, "keywords", [c.extra_keywords or "" for c in calcs])
            gates = [wf_mod.PREDICATES.get((c.gate or {}).get("predicate"), ALWAYS) for c in calcs]
            show(self.gate_var, "condition", gates)
            self._show_option(self.gate_source_var,
                              {c.id: (c.gate or {}).get("source") for c in calcs})
            self.constraints_var.set(self._constraints_text(calcs) if calcs else "")
        finally:
            self._suppress = False
        self.parent_combo["values"] = self.gate_source["values"] = [t for t, _m in self._sources]

        def enable(widget, on, readonly=False):
            widget.configure(state=("readonly" if readonly else "normal") if free and on
                             else "disabled")
        for w in (self.recipe_combo, self.gate_combo):
            enable(w, True, readonly=True)
        enable(self.mol_combo, one, readonly=True)
        for w in (self.cat_entry, self.rb_init, self.rb_file, self.geom_entry, self.geom_browse,
                  self.keywords_entry):
            enable(w, True)
        enable(self.rb_parent, self._sources)
        enable(self.parent_combo, self._sources, readonly=True)
        enable(self.orbitals_box, "parent" in modes)
        self.orbitals_box.state(["alternate" if calcs and orbitals is calc_fields.DIFFERS
                                 else "!alternate"])
        enable(self.gate_source, self._sources and any(g != ALWAYS for g in gates), readonly=True)
        enable(self.cons_button, True)
        self._editor_box.configure(text="Edit selected calculation" if len(chosen) < 2 else
                                   "Edit {} selected calculations".format(len(chosen)))
        note = calc_fields.left_out_text(
            [w for w in (self._locked(c) for c in chosen) if w], len(chosen))
        if not chosen:
            note = "Select one or several rows. Several are changed together."
        self._editor_note.configure(text=note)
        (self._editor_note.grid if note else self._editor_note.grid_remove)()
        if len(chosen) == 1:
            self._update_info(chosen[0])
        else:
            self._set_info(self._overview(chosen) if chosen else "")

    def _show_option(self, var, current):
        text = calc_fields.chosen_option(self._sources, current)
        if text is calc_fields.DIFFERS:
            gone = [i for i in current.values() if i and self.app.project.calc_by_id(i) is None]
            text = "(no longer there)" if gone and len(current) == 1 else DIFFERENT
        var.set(text)

    def _constraints_text(self, calcs):
        # type: (list) -> str
        specs = [c.geom_spec for c in calcs]
        texts = [geomspec_mod.describe(s) for s in specs]
        text = calc_fields.common(texts)
        if text is calc_fields.DIFFERS:
            have = sum(1 for s in specs if not geomspec_mod.is_empty(s))
            return DIFFERENT if have == len(specs) else "{} of {} have some".format(
                have, len(specs))
        if calc_fields.common(specs) is calc_fields.DIFFERS:
            text += ", values differ"
        return "none" if text == "(none)" else text

    def _overview(self, calcs):
        # type: (list) -> str
        """The states of several calculations, for the box below the fields."""
        states = {}     # type: Dict[str, int]
        for c in calcs:
            label = self._display_state(c)[0].split(" (")[0]     # without which parent
            states[label] = states.get(label, 0) + 1
        return "\n".join(["{} calculations selected. Build, Submit, Remove and the fields above "
                          "act on all of them.".format(len(calcs)), ""] +
                         ["{:>4}  {}".format(n, label) for label, n in
                          sorted(states.items(), key=lambda kv: -kv[1])])

    def _step(self, label, key=None):
        """Everything that happens inside is one Ctrl+Z (core/undo.py)."""
        return self.app.history.step(label, "calculations", key=key)

    def _name_of(self, calcs):
        # type: (list) -> str
        """"'000' with 'OPT'" for one calculation, "3 calculations" for more."""
        if len(calcs) == 1:
            return "'{}' with '{}'".format(calcs[0].molecule_filename, calcs[0].recipe_name)
        return "{} calculations".format(len(calcs))

    def _on_field_change(self, field):
        """Write one field, and only this one, to all selected calculations."""
        if self._suppress:
            return
        calcs = self._changeable()
        if not calcs:
            return
        if field == "geometry" and self.geom_mode_var.get() == "file" and \
                self.geom_path_var.get().strip() in ("", DIFFERENT):
            self.geom_entry.focus_set()     # nothing to write before there is a file
            return
        done, skipped = [], []
        with self._step("change of the {} of {}".format(FIELD_NAMES[field], self._name_of(calcs)),
                        key=("calculation", tuple(c.id for c in calcs), field)):
            for c in calcs:
                ok = self._write_field(c, field)
                (skipped if ok is None else done).append(c)
                if ok and not c.job_id:
                    c.exported = False      # what was built no longer fits
        self._differing.discard(field)
        self._editor_shows = self._editor_state()
        self.app.mark_dirty()
        self.refresh()
        if field in ("category", "path", "keywords"):       # leave the field being typed in alone
            if len(self._editor_for) == 1:
                self._update_info(self._editor_for[0])
        else:
            self._load_editor()
        text = ""
        if skipped:
            text = "Changed {} of {}; the other{} no calculation to take it from.".format(
                len(done), len(calcs), " has" if len(skipped) == 1 else "s have")
        elif any(c.job_id for c in done):
            text = "Used when {} built again.".format("it is" if len(calcs) == 1 else "they are")
        elif len(calcs) > 1:
            text = "Changed the {} of {}.".format(FIELD_NAMES[field], self._name_of(calcs))
        if text:
            self.app.set_status(text)

    def _write_field(self, calc, field):
        # type: (PlannedCalc, str) -> Optional[bool]
        """Whether this changed `calc`; None if there is nothing it could take."""
        before = dataclasses.asdict(calc)
        if field == "molecule":
            calc.molecule_filename = self.mol_var.get()
        elif field == "recipe":
            calc.recipe_name = self.recipe_var.get()
        elif field == "category":
            calc.category = self.category_var.get().strip() or "gen"
        elif field == "keywords":
            calc.extra_keywords = self.keywords_var.get().strip() or None
        elif field == "path":
            if self.geom_mode_var.get() == "file" or self.geom_path_var.get().strip():
                self.geom_mode_var.set("file")
                calc_fields.set_geometry(calc, "file", path=self.geom_path_var.get().strip())
        elif field in ("geometry", "parent"):
            mode = "parent" if field == "parent" else self.geom_mode_var.get()
            source = None
            if mode == "parent":
                options = dict(self._sources)
                mapping = options.get(self.parent_var.get()) or next(iter(options.values()), {})
                source = mapping.get(calc.id)
                if source is None:
                    return None
            path = "" if self.geom_path_var.get() == DIFFERENT else self.geom_path_var.get()
            calc_fields.set_geometry(calc, mode, source, path.strip())
        elif field == "orbitals":
            if calc_fields.geometry_mode(calc) != "parent":
                return None
            calc.orbital_source = "parent:" + calc.parent_id \
                if self.orbitals_var.get() == "1" else None
        elif field == "condition":
            return self._write_condition(calc)
        return dataclasses.asdict(calc) != before

    def _write_condition(self, calc):
        now = calc.gate or {}
        predicate = next((k for k, v in wf_mod.PREDICATES.items() if v == self.gate_var.get()),
                         None if self.gate_var.get() == ALWAYS else now.get("predicate"))
        if predicate is None:
            calc.gate = None
            return bool(now)
        options, chosen = dict(self._sources), self.gate_source_var.get()
        if chosen in options:
            source = options[chosen].get(calc.id)
        else:
            source = now.get("source") or options.get(calc_fields.option_for_condition(
                self._sources, predicate, {c.id: c.parent_id for c in self._changeable()}),
                {}).get(calc.id)
        if source is None:
            return None
        calc.gate = {"source": source, "predicate": predicate}
        return calc.gate != now

    # ------------------------------------------------------------ validation

    def _validate(self, calc, mol, recipe):
        # type: (PlannedCalc, Optional[Molecule], Optional[inputs_mod.Recipe]) -> Tuple[bool, str]
        if mol is None:
            return False, "molecule missing"
        if recipe is None:
            return False, "recipe missing"
        if mol.charge_unknown:
            return False, "charge not set (Molecules tab)"
        src = calc.geometry_source
        if src == "initial":
            if not mol.generated or not mol.xyz_path:
                return False, "molecule XYZ not generated"
        elif src.startswith("parent:"):
            parent = self.app.project.calc_by_id(src[len("parent:"):])
            if parent is None:
                return False, "parent calc not found"
            pgeo = self._parent_geometry_path(parent, mol)
            if not pgeo or not os.path.isfile(pgeo):
                return False, "parent geometry not ready"
            if calc.orbital_source and not self._own_state(parent)[2]:
                return False, "parent orbitals not ready"
        elif src.startswith("file:"):
            abs_p = os.path.join(self.app.project.root(), src[len("file:"):])
            if not os.path.isfile(abs_p):
                return False, "geometry file not found"
        else:
            return False, "unknown geometry source"
        if not self.app.usermail:
            return True, "no user email set"
        return True, ""

    def _parent_geometry_path(self, parent, mol):
        return parent_geometry.find(self.app.project, parent, self.app.get_recipe)

    def _target_dir(self, calc, mol, recipe):
        if mol is None or recipe is None:
            return "(unresolved)"
        return run_folders.target_folder(calc, mol, recipe)

    def _folder_of(self, calc):
        # type: (PlannedCalc) -> Optional[str]
        """The run folder `calc` is or would be built into; None if it has no
        molecule or recipe."""
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.app.get_recipe(calc.recipe_name)
        if mol is None or recipe is None:
            return None
        return run_folders.target_folder(calc, mol, recipe)

    # ------------------------------------------- results must not be replaced

    def _show_shared(self):
        """The line above the table while calculations would write into the folder of
        another one."""
        n = len(self._shared)
        if not n:
            self.notices.hide("shared")
            return
        text = ("{} (orange) would write into the folder of another one and replace its files. "
                "{} another category to keep both.".format(
                    "1 calculation" if n == 1 else "{} calculations".format(n),
                    "It needs" if n == 1 else "They need"))
        if self.notices.text("shared") != text:
            self.notices.show("shared", text, [
                ("Show {}".format("it" if n == 1 else "them"), self._select_shared),
                ("Give {} another category".format("it" if n == 1 else "them"),
                 self._separate_shared)], close=False)

    def _select_shared(self):
        ids = [i for i in self.tree.get_children("") if i in self._shared]
        if ids:
            self.tree.selection_set(ids)
            self.tree.see(ids[0])
            self.tree.focus(ids[0])
            self.tree.focus_set()

    def _separate_shared(self):
        """gen -> gen_2 (or the next free one) for every calculation that shares a
        folder. What was already built has to be built again: its folder changes."""
        calcs = [c for c in self.app.project.planned_calcs if c.id in self._shared]
        with self._step("new category of {}".format(self._name_of(calcs))):
            for c in calcs:
                self._to_free_category(c)
        self.app.mark_dirty()
        self.refresh()
        self._select_shared()
        self.tree.selection_set([c.id for c in calcs])
        self.app.set_status("{} now {} another category.".format(
            self._name_of(calcs), "has" if len(calcs) == 1 else "have"))

    def _to_free_category(self, calc):
        # type: (PlannedCalc) -> None
        recipe = self.app.get_recipe(calc.recipe_name)
        taken = {run_folders.key(f) for f in (
            c.rundir if c.job_id else self._folder_of(c)
            for c in self.app.project.planned_calcs if c is not calc) if f}

        calc.category = run_folders.free_category(
            calc.category, lambda category: run_folders.key(run_folders.folder(
                calc.molecule_filename, category, recipe)) in taken)
        calc.exported = False

    def _finished_in(self, folder, calc):
        # type: (str, PlannedCalc) -> tuple
        def read(path):
            """Like orca_parser.read_tail, but no file is read twice."""
            try:
                st = os.stat(path)
            except OSError:
                return ""
            key = (path, st.st_mtime, st.st_size)
            if key not in self._tail_ended:
                self._tail_ended[key] = orca_parser.read_tail(path)[-4000:]
            return self._tail_ended[key]
        return run_folders.finished_outputs(os.path.join(self.app.project.root(), folder),
                                            calc.molecule_filename, read=read)

    def _without_replacing(self, calcs, verb, ask=True):
        # type: (list, str, bool) -> Optional[list]
        """Those of `calcs` that may go ahead with `verb` ("build", "submit", "run").
        Asks before finished results are replaced; None if the user cancels. Without
        `ask` they are left out. `_log_left_out` then says what was."""
        free, held = run_folders.check(
            calcs, self.app.project.planned_calcs,
            folder_of=lambda c: (c.rundir if verb != "build" and c.exported else None)
            or self._folder_of(c),
            is_active=lambda c: self._own_state(c)[3],
            finished_in=self._finished_in,
            allowed=lambda c: self._may_replace.get(c.id, ()))
        self._left_out = [h for h in held if h.kind != run_folders.RESULTS]
        results = [h for h in held if h.kind == run_folders.RESULTS]
        if results:
            answer = results_dialog.LEAVE if not ask else results_dialog.ask(
                self, results, len(calcs), verb, self._name_of)
            if answer is None:
                return None
            if answer == results_dialog.REPLACE:
                for h in results:
                    self._may_replace[h.calc.id] = h.files
                go = {c.id for c in free} | {h.calc.id for h in results}
                free = [c for c in calcs if c.id in go]
            else:
                self._left_out += results
        return free

    def _log_left_out(self):
        # type: () -> str
        """Write down what `_without_replacing` left out. Returns the words for the
        status line, "" if there was nothing."""
        for h in self._left_out:
            self._log("LEFT OUT {}: {}".format(
                self._name_of([h.calc]), run_folders.why(h, lambda c: self._name_of([c]))))
        n, self._left_out = len(self._left_out), []
        return " {} left out, see the log.".format(n) if n else ""

    def _stop_at_results(self, calc, folder):
        # type: (PlannedCalc, str) -> None
        """The last check, in the one function that writes an input: whoever got
        here without asking does not get further."""
        _free, held = run_folders.check(
            [calc], self.app.project.planned_calcs, folder_of=lambda c: folder if c is calc
            else self._folder_of(c), is_active=lambda c: self._own_state(c)[3],
            finished_in=self._finished_in,
            allowed=lambda c: self._may_replace.get(c.id, ()))
        if held:
            raise ValueError(run_folders.why(held[0], lambda c: self._name_of([c])))

    def _target_key(self, calc):
        """A key for the directory a calc builds into: two calcs with the same
        key would write to (and clobber) the same folder — i.e. they are the
        same calculation."""
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.app.get_recipe(calc.recipe_name)
        d = self._target_dir(calc, mol, recipe)
        if d == "(unresolved)":
            return ("u", calc.molecule_filename, calc.category, calc.recipe_name)
        return d

    def _pick_keeper(self, members):
        """Of several calcs that build into the same dir, keep the most
        progressed one (a finished result beats a planned stub)."""
        def rank(c):
            _, _, done, active = self._own_state(c)
            if done:
                return 5
            if active:
                return 4
            if c.job_id:
                return 3
            if c.exported:
                return 2
            if getattr(c, "origin_node", None):
                return 1
            return 0
        return max(members, key=rank)

    def dedupe_by_target(self):
        """Collapse planned calcs that build into the same directory into one
        row (keeping the most-progressed), rewiring any parent_id / gate.source
        references onto the survivor. Returns how many rows were removed."""
        groups = {}
        for c in self.app.project.planned_calcs:
            groups.setdefault(self._target_key(c), []).append(c)
        remap = {}   # removed id -> survivor id
        for members in groups.values():
            if len(members) < 2:
                continue
            keeper = self._pick_keeper(members)
            for c in members:
                if c.id != keeper.id:
                    remap[c.id] = keeper.id
        if not remap:
            return 0
        for c in self.app.project.planned_calcs:
            if c.parent_id in remap:
                c.parent_id = remap[c.parent_id]
            if c.gate and c.gate.get("source") in remap:
                c.gate["source"] = remap[c.gate["source"]]
        self.app.project.planned_calcs = [c for c in self.app.project.planned_calcs
                                          if c.id not in remap]
        self._pipeline_ids = {remap.get(i, i) for i in self._pipeline_ids}
        self.app.mark_dirty()
        return len(remap)

    def _update_info(self, calc):
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        recipe = self.app.get_recipe(calc.recipe_name)
        lines = []
        state, _ = self._display_state(calc)
        lines.append("State: {}".format(state))
        if mol is None:
            lines.append("Molecule not found: " + calc.molecule_filename)
        else:
            lines.append("Molecule: {} (q={}, mult={})".format(
                mol.name, "not set" if mol.charge_unknown else mol.charge, mol.multiplicity))
        if recipe is None:
            lines.append("Recipe not found: " + calc.recipe_name)
        else:
            lines.append("Recipe: {} ({} / {}{})".format(
                recipe.name, recipe.calctype, recipe.method_label,
                "/" + recipe.variant if recipe.variant else ""))
        lines.append("Target: " + self._target_dir(calc, mol, recipe))
        src = calc.geometry_source
        if src.startswith("parent:"):
            parent = self.app.project.calc_by_id(src[len("parent:"):])
            if parent is None:
                lines.append("Geometry: parent calc MISSING")
            else:
                pgeo = self._parent_geometry_path(parent, mol) if mol else None
                ready = pgeo and os.path.isfile(pgeo)
                lines.append("Geometry: from parent {} [{}]".format(
                    self._short(parent), "ready" if ready else "NOT ready yet"))
        elif src.startswith("file:"):
            lines.append("Geometry: file {}".format(src[len("file:"):]))
        else:
            lines.append("Geometry: molecule's initial XYZ")
        for c in (calc.geom_spec or {}).get("constraints") or []:
            lines.append("Held: {}".format(geomspec_mod.coord_describe(c)))
        for scan in geomspec_mod.scans_of(calc.geom_spec):
            lines.append("Scanned: {}".format(geomspec_mod.describe({"scans": [scan]})))
        if calc.origin_node and not calc.job_id:
            lines.append("Comes from the Workflow tab: generating there again sets it back to "
                         "what its node says.")
        if calc.job_id:
            lines.append("Job id: {}".format(calc.job_id))
            op = self._out_path(calc)
            lines.append("Output: {}".format(op or "(not found yet)"))
            # Tail of the output so the last-known state (final energy, a convergence
            # line, or an error) is visible without opening the file. read_tail only
            # pulls the end of the file, so it's cheap even for a huge .out on a shared
            # FS. On the cluster ORCA's stdout streams to this shared-FS .out live (the
            # SLURM template line-buffers it), so the tail updates for a RUNNING job;
            # only the aux files (_trj.xyz/.gbw) wait for copyback.
            if op and os.path.isfile(op):
                tail = "\n".join(orca_parser.read_tail(op).splitlines()[-20:])
                if tail.strip():
                    lines.append("")
                    lines.append("--- {} (last 20 lines) ---".format(os.path.basename(op)))
                    lines.append(tail)
        self._set_info("\n".join(lines))

    def busy(self, calc):
        # type: (PlannedCalc) -> Optional[str]
        """Why undo must leave `calc` alone for now."""
        if self._pipeline_poll_id is not None and calc.id in self._pipeline_ids:
            return "{} is part of the pipeline that is running".format(self._name_of([calc]))
        return None

    def after_undo(self, outcome):
        """The table is drawn anew already: show the rows."""
        if outcome.step.tab != "calculations":
            return
        rows = [i for i in outcome.rows if self.tree.exists(i)]
        if rows:
            if not set(rows) <= set(self.tree.selection()):     # else all of them stay selected
                self.tree.selection_set(rows)
            self.tree.see(rows[-1])
            self.tree.see(rows[0])
        self._load_editor()             # also if these rows were selected before

    def _set_info(self, text):
        self.info_text.configure(state=tk.NORMAL)
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert("1.0", text)
        self.info_text.configure(state=tk.DISABLED)

    # --------------------------------------------------------------- actions

    def on_add(self):
        """Add calculations for the molecules that are selected here, else for those
        selected on the Molecules tab, else for all."""
        if not self.app.project.molecules:
            self.app.set_status("There are no molecules yet. Add them on the Molecules tab.")
            return
        wanted = [c.molecule_filename for c in self._selected()]
        if not wanted:
            tree = getattr(self.app.molecules_tab, "tree", None)
            wanted = list(tree.selection()) if tree is not None else []
        AddDialog(self, self.app, self._add_planned, state_of=lambda c: self._own_state(c)[0],
                  preselected=wanted or [m.filename for m in self.app.project.molecules])

    def on_derive(self):
        parents = self._selected()
        if not parents:
            self.app.set_status("Select the calculations whose geometry the new ones start from.")
            return
        AddDialog(self, self.app, self._add_planned, parents=parents,
                  state_of=lambda c: self._own_state(c)[0])

    def _add_planned(self, entries, constraints_next):
        # type: (list, bool) -> None
        """What the Add window planned, as one step of undo."""
        new = batch_add.create(entries)
        with self._step("adding {}".format(self._name_of(new))):
            self.app.project.planned_calcs.extend(new)
        self.app.mark_dirty()
        self.refresh()
        self.tree.selection_set([c.id for c in new])
        self.tree.see(new[-1].id)
        self.tree.see(new[0].id)
        self.tree.focus(new[0].id)
        self.tree.focus_set()
        self.app.set_status("Added {}. They are selected.".format(batch_add.count(entries)))
        if constraints_next:
            self._edit_geom_specs([c for c in new if self._is_opt(c)])

    def _selected(self):
        # type: () -> List[PlannedCalc]
        calcs = (self.app.project.calc_by_id(i) for i in self.tree.selection())
        return [c for c in calcs if c is not None]

    def _is_opt(self, calc):
        return batch_add.is_opt(self.app.get_recipe(calc.recipe_name))

    def _make_child(self, parent, recipe_name, read_orbitals=False):
        child = PlannedCalc(
            id=new_calc_id(),
            molecule_filename=parent.molecule_filename,
            recipe_name=recipe_name,
            category=parent.category,
            geometry_source="parent:" + parent.id,
            parent_id=parent.id,
            orbital_source=("parent:" + parent.id) if read_orbitals else None,
        )
        self.app.project.planned_calcs.append(child)
        return child

    def on_remove(self):
        sel = list(self.tree.selection())
        if not sel:
            messagebox.showinfo("No selection", "Select one or more calculations to remove.")
            return
        calcs = [self.app.project.calc_by_id(i) for i in sel]
        calcs = [c for c in calcs if c is not None]
        # Guard: don't remove a running job.
        active = [c for c in calcs if self._own_state(c)[3]]
        if active:
            messagebox.showwarning(
                "Job running",
                "{} of the selected calculations have active jobs. Cancel them in SLURM first "
                "(scancel) before removing.".format(len(active)))
            return
        # Warn about orphaning children.
        sel_ids = set(sel)
        orphans = [c for c in self.app.project.planned_calcs
                   if c.parent_id in sel_ids and c.id not in sel_ids]
        msg = "Remove {} calculation(s)?".format(len(calcs))
        if orphans:
            msg += ("\n\n{} derived calc(s) depend on these and will lose their parent geometry "
                    "link. They will also be removed.".format(len(orphans)))
        if not messagebox.askyesno("Remove", msg):
            return
        remove_ids = sel_ids | {c.id for c in orphans}
        with self._step("removal of {}".format(self._name_of(calcs + orphans))):
            self.app.project.planned_calcs = [c for c in self.app.project.planned_calcs
                                              if c.id not in remove_ids]
        self.app.mark_dirty()
        self.refresh()
        self.app.set_status("Removed {} calculation(s). Ctrl+Z brings {} back.".format(
            len(remove_ids), "it" if len(remove_ids) == 1 else "them"))

    def on_deconstruct(self):
        """Remove the selected calc(s) from the project AND delete their run
        directories from disk. The destructive counterpart to Remove — for
        clearing out failed/abandoned calcs (and their .inp/.slurm/.out) entirely."""
        import shutil
        sel = list(self.tree.selection())
        if not sel:
            messagebox.showinfo("No selection", "Select one or more calculations to deconstruct.")
            return
        calcs = [c for c in (self.app.project.calc_by_id(i) for i in sel) if c is not None]
        active = [c for c in calcs if self._own_state(c)[3]]
        if active:
            messagebox.showwarning(
                "Job running",
                "{} of the selected calculations have active jobs. Cancel them in SLURM "
                "(scancel) before deconstructing.".format(len(active)))
            return
        sel_ids = set(sel)
        orphans = [c for c in self.app.project.planned_calcs
                   if c.parent_id in sel_ids and c.id not in sel_ids]
        remove = calcs + orphans
        root_abs = os.path.abspath(self.app.project.root())
        # Resolve on-disk rundirs to delete — but ONLY directories strictly inside
        # the project root (never the root itself, an absolute path, or a `..`
        # escape). This is irreversible, so the path guard matters.
        to_delete = []
        for c in remove:
            if not c.rundir:
                continue
            d = os.path.abspath(os.path.join(root_abs, c.rundir))
            if d == root_abs or not d.startswith(root_abs + os.sep):
                continue
            if os.path.isdir(d):
                to_delete.append((c, d))
        msg = ("Permanently DELETE {} run director{} from disk (their .inp/.slurm/.out "
               "and all results) and remove {} calculation(s) from the project?\n\n"
               "This cannot be undone.".format(
                   len(to_delete), "y" if len(to_delete) == 1 else "ies", len(remove)))
        if orphans:
            msg += "\n\n({} derived calc(s) depend on the selection and are included.)".format(
                len(orphans))
        if not messagebox.askyesno("Deconstruct", msg, icon="warning"):
            return
        n_dirs = 0
        for c, d in to_delete:
            try:
                shutil.rmtree(d)
                n_dirs += 1
                self._log("DELETED dir {}".format(c.rundir))
                self._prune_empty_parents(d, root_abs)
            except OSError as e:
                self._log("DELETE FAILED {}: {}".format(c.rundir, e))
        remove_ids = sel_ids | {c.id for c in orphans}
        left = [c for c in self.app.project.planned_calcs if c.id not in remove_ids]
        if n_dirs:
            self.app.project.planned_calcs = left
            self.app.history.note("Deconstructed calculations cannot be brought back: their run "
                                  "folders are deleted.")
        else:
            with self._step("removal of {}".format(self._name_of(remove))):
                self.app.project.planned_calcs = left
        self.app.mark_dirty()
        self.refresh()
        self.app.set_status(
            "Deconstructed {} calc(s); deleted {} run dir(s) from disk.".format(
                len(remove_ids), n_dirs))

    def _prune_empty_parents(self, start_dir, root_abs):
        """After deleting a calc's run dir, remove any parent dirs that are now
        empty, walking up toward the project root — so deconstructing a molecule's
        only calc doesn't leave empty scaffolding (calcs/<mol>/<category>/OPT/ ->
        ... -> calcs/<mol>/) behind. os.rmdir removes a dir only when it's empty,
        so the walk stops at the first ancestor that still has siblings; the
        project root itself is never removed."""
        parent = os.path.dirname(os.path.abspath(start_dir))
        while parent != root_abs and parent.startswith(root_abs + os.sep):
            try:
                os.rmdir(parent)   # succeeds only if empty -> natural stop on siblings
            except OSError:
                break
            self._log("pruned empty dir {}".format(
                os.path.relpath(parent, root_abs).replace("\\", "/")))
            parent = os.path.dirname(parent)

    def on_browse_geom(self):
        path = filedialog.askopenfilename(
            title="Choose geometry file (.xyz or .inp)",
            filetypes=[("XYZ / ORCA inp", "*.xyz *.inp"), ("All files", "*.*")],
            initialdir=self.app.project.root())
        if not path:
            return
        self.geom_path_var.set(os.path.relpath(path, self.app.project.root()).replace("\\", "/"))

    # --------------------------------------------------------- copy / paste

    def _copy(self):
        self._clipboard_ids = list(self.tree.selection())
        if self._clipboard_ids:
            self.app.set_status("Copied {} calc(s) — Ctrl+V to derive children from them."
                                .format(len(self._clipboard_ids)))
        return "break"

    def _paste(self):
        if not self._clipboard_ids:
            return "break"
        parents = [c for c in (self.app.project.calc_by_id(i) for i in self._clipboard_ids)
                   if c is not None]
        with self._step("pasting of {}".format(self._name_of(parents))):
            # Placeholder recipe = parent's recipe; user then edits it to FREQ/NMR/etc.
            made = [self._make_child(parent, parent.recipe_name) for parent in parents]
        if made:
            self.app.mark_dirty()
            self.refresh()
            self.tree.selection_set([c.id for c in made])
            self.tree.see(made[-1].id)
            self.tree.see(made[0].id)
            self.app.set_status("Pasted {}. {} from the geometry of the copied one. Choose the "
                                "recipe on the right.".format(
                                    self._name_of(made),
                                    "It starts" if len(made) == 1 else "Each starts"))
        return "break"

    # ------------------------------------------------------------- build

    def on_build(self):
        # With nothing selected, Build means "what still has to be built". Finished
        # ones are passed over then: nobody asked for them.
        self._build_calcs(self._selected_or_all(), ask=bool(self.tree.selection()))

    def _build_calcs(self, targets, ask=True):
        # type: (List[PlannedCalc], bool) -> int
        """Build `targets` (write .inp + .slurm). Returns how many were built."""
        n_all = len(targets)
        targets = self._without_replacing(
            [c for c in targets if not self._own_state(c)[3]], "build", ask=ask)
        if targets is None:
            return 0
        n_active = n_all - len(targets) - len(self._left_out)
        self._log_clear()
        left_out = self._log_left_out()
        if n_active:
            self._log("{} not rebuilt: the job is queued or running.".format(
                "1 calculation was" if n_active == 1 else
                "{} calculations were".format(n_active)))
        try:
            template = slurm_mod.load_template()
        except Exception as e:
            messagebox.showerror("Slurm template missing", str(e))
            return 0
        self._note_template_fixes()
        n_ok, n_skip = 0, n_active
        slurm_paths = []  # type: List[str]
        pd = ProgressDialog(self, "Building calculations", total=len(targets)) if targets else None
        for calc in targets:
            if pd is not None:
                pd.step("Building {}".format(self._short(calc)))
                if pd.cancelled:
                    self._log("Build cancelled by user.")
                    break
            mol = self.app.project.molecule_by_filename(calc.molecule_filename)
            recipe = self.app.get_recipe(calc.recipe_name)
            # Guard: conditional gate from a workflow Condition node.
            gst = self._gate_status(calc)
            if gst == "closed":
                self._log("SKIP {}: condition not met — won't run".format(self._short(calc)))
                n_skip += 1
                continue
            if gst == "pending":
                self._log("SKIP {}: waiting on condition ({})".format(
                    self._short(calc), self._gate_label(calc)))
                n_skip += 1
                continue
            ok, issue = self._validate(calc, mol, recipe)
            if not ok:
                self._log("SKIP {}: {}".format(self._short(calc), issue))
                n_skip += 1
                continue
            try:
                inp_rel, slurm_rel, rundir_rel = self._build_one(calc, mol, recipe, template)
                calc.inp_path = inp_rel
                calc.slurm_path = slurm_rel
                calc.rundir = rundir_rel
                calc.exported = True
                # A rebuild means any old job id no longer matches this input.
                calc.job_id = None
                slurm_paths.append(slurm_rel)
                self._log("BUILT {}  ->  {}".format(self._short(calc), inp_rel))
                n_ok += 1
            except Exception as e:
                self._log("FAIL {}: {}".format(self._short(calc), e))
                n_skip += 1
        if pd is not None:
            pd.close()
        if self.write_submit_var.get() and slurm_paths:
            try:
                self._log("Wrote {}".format(self._write_submit_all(slurm_paths)))
            except Exception as e:
                self._log("submit_all.sh failed: {}".format(e))
        self.app.mark_dirty()
        self.refresh()
        self.app.set_status("Build: {} ok, {} skipped.{}".format(n_ok, n_skip, left_out))
        return n_ok

    def _build_one(self, calc, mol, recipe, slurm_template, xyz_ref=None, preamble=""):
        mol.require_charge()
        root = self.app.project.root()
        target_dir_rel = self._target_dir(calc, mol, recipe)  # sanitised components
        self._stop_at_results(calc, target_dir_rel)
        target_dir_abs = os.path.join(root, target_dir_rel)
        os.makedirs(target_dir_abs, exist_ok=True)

        if xyz_ref:
            # Unattended chain: read the geometry from a file at run time (the
            # parent writes it before this job starts), rather than embedding it.
            inp_text = inputs_mod.render_inp_xyzfile(recipe, xyz_ref, mol.charge, mol.multiplicity)
            atoms = None
        else:
            atoms = self._resolve_geometry(calc, mol)
            inp_text = inputs_mod.render_inp(recipe, atoms, mol.charge, mol.multiplicity)
        # Restart from a parent's converged orbitals (MOREAD), if requested. The .gbw
        # is referenced by absolute path on the shared FS so it's read at run time
        # (the parent finishes first via the dependency on its geometry).
        osrc = getattr(calc, "orbital_source", None)
        if osrc and osrc.startswith("parent:"):
            par = self.app.project.calc_by_id(osrc[len("parent:"):])
            if par is not None and par.rundir:
                gbw_abs = os.path.join(root, par.rundir, par.molecule_filename + ".gbw")
                inp_text = inputs_mod.add_moread(inp_text, gbw_abs)
            else:
                self._log("MOREAD skipped for {}: orbital parent not built yet (no rundir)."
                          .format(self._short(calc)))
        # Geometry constraints / a relaxed surface scan (%geom) for an OPT job, if the
        # calc carries a spec. Injected as a %geom block; the recipe supplies `! Opt`.
        gspec = getattr(calc, "geom_spec", None)
        if not geomspec_mod.is_empty(gspec):
            # Resolve geometry-derived scan/constraint values (e.g. scan start =
            # "current" bond length, or "B(2,4)+1.5") against the INPUT geometry —
            # available now, so a scan can start from the molecule's own coordinates
            # without waiting for a parent OPT to finish (the scan then runs on the
            # parent's optimised geometry via xyzfile). In the chained case `atoms` is
            # None, so measure from the molecule's stored geometry instead.
            try:
                meas_atoms = atoms if atoms is not None else self._resolve_geometry(calc, mol)
            except Exception:
                meas_atoms = None
            try:
                inp_text = inputs_mod.add_geom_block(
                    inp_text, geomspec_mod.build_geom_inner(gspec, meas_atoms))
            except ValueError as e:
                self._log("Geometry spec for {} not applied: {}".format(self._short(calc), e))
        # Extra ORCA keywords appended to the `!` line (e.g. UseSym), if the calc carries any.
        xkw = getattr(calc, "extra_keywords", None)
        if xkw:
            inp_text = inputs_mod.add_keywords(inp_text, xkw)
        # Global hardware defaults (Settings > Default cores / memory per job): if set,
        # override the recipe's %pal nprocs / %maxcore so a user changes their PC specs
        # in ONE place instead of editing every recipe. 0 = leave the recipe's own. The
        # SLURM core count is derived from the input below, so it stays in sync.
        gcores = int(config_mod.get("default_cores", 0) or 0)
        if gcores > 0:
            inp_text = inputs_mod.set_cores(inp_text, gcores)
        gmax = int(config_mod.get("default_maxcore_mb", 0) or 0)
        if gmax > 0:
            inp_text = inputs_mod.set_maxcore(inp_text, gmax)
        if gcores > 0 or gmax > 0:
            # Log the override so the global default isn't a silent, hidden change.
            self._log("Global default applied to {}:{}{}.".format(
                self._short(calc),
                " {} cores".format(gcores) if gcores > 0 else "",
                " {} MB/core".format(gmax) if gmax > 0 else ""))
        # When running on this machine (not a cluster), don't let a recipe ask for
        # more cores than the CPU has — otherwise a first local job over-subscribes
        # and crawls. Clamp %pal nprocs to the detected core count.
        if self._local_mode:
            avail = inputs_mod.detect_cores()
            want = inputs_mod.parse_cores(inp_text)
            if want > avail:
                inp_text = inputs_mod.set_cores(inp_text, avail)
                self._log("Capped {} to {} core(s) (this machine has {}).".format(
                    self._short(calc), avail, avail))
        # Stamp a provenance header so this .inp can be re-associated with its
        # molecule/recipe if the project save file is ever lost (see core/discovery).
        inp_text = provenance_mod.format_block({
            "molecule": mol.filename,
            "name": mol.name,
            "smiles": mol.smiles,
            "gen_smiles": mol.gen_smiles,
            "charge": mol.charge,
            "mult": mol.multiplicity,
            "recipe": recipe.name,
            "calctype": recipe.calctype,
            "method": recipe.method_label,
            "variant": recipe.variant,
            "category": calc.category,
            "geometry_source": calc.geometry_source,
            "orbital_source": getattr(calc, "orbital_source", None),
            "initial_xyz": mol.xyz_path,
            "origin_node": calc.origin_node,
        }) + inp_text
        inp_filename = mol.filename + ".inp"
        with open(os.path.join(target_dir_abs, inp_filename), "w", encoding="utf-8") as f:
            f.write(inp_text)

        cores = inputs_mod.parse_cores(inp_text)
        slurm_text = slurm_mod.render_slurm(slurm_template, inp_filename=inp_filename,
                                            rundir=target_dir_rel, jobname=mol.filename,
                                            cores=cores, usermail=self.app.usermail,
                                            preamble=preamble)
        with open(os.path.join(target_dir_abs, mol.filename + ".slurm"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write(slurm_text)

        inp_rel = (target_dir_rel + "/" + inp_filename)
        slurm_rel = (target_dir_rel + "/" + mol.filename + ".slurm")
        return inp_rel, slurm_rel, target_dir_rel

    def _resolve_geometry(self, calc, mol):
        root = self.app.project.root()
        src = calc.geometry_source
        if src == "initial":
            xyz = mol.xyz_path
            if not xyz:
                raise ValueError("molecule has no XYZ")
            if not os.path.isabs(xyz):
                xyz = os.path.join(root, xyz)
            atoms, _ = coords_mod.read_xyz(xyz)
            return atoms
        if src.startswith("parent:"):
            parent = self.app.project.calc_by_id(src[len("parent:"):])
            if parent is None:
                raise ValueError("parent calc not found")
            pgeo = self._parent_geometry_path(parent, mol)
            if not pgeo or not os.path.isfile(pgeo):
                raise ValueError("parent '{}' hasn't produced an optimised geometry yet "
                                 "(it must finish first)".format(self._short(parent)))
            return parent_geometry.read(pgeo)
        if src.startswith("file:"):
            abs_p = os.path.join(root, src[len("file:"):])
            if abs_p.endswith(".xyz"):
                atoms, _ = coords_mod.read_xyz(abs_p)
                return atoms
            if abs_p.endswith(".inp"):
                with open(abs_p, "r", encoding="utf-8") as f:
                    return inputs_mod.extract_atoms_from_inp(f.read())
            raise ValueError("unsupported geometry file extension")
        raise ValueError("unknown geometry source: " + src)

    def _write_submit_all(self, slurm_paths):
        path = os.path.join(self.app.project.root(), "submit_all.sh")
        lines = ["#!/bin/bash",
                 "# Generated by Orcastrator. Run from the project root.",
                 "set -e", ""]
        lines += ['sbatch "{}"'.format(sp) for sp in slurm_paths]
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass
        return path

    # ------------------------------------------------------------- submit

    def _submit_delay_s(self):
        """Seconds to pause between sbatch calls. Submitting many jobs back-to-back
        can trip the controller's submission rate limit and silently drop some, so
        we throttle by default (config 'submit_delay_ms', 100 ms; 0 disables)."""
        try:
            ms = int(config_mod.get("submit_delay_ms", 100))
        except (TypeError, ValueError):
            ms = 100
        return max(0, ms) / 1000.0

    def on_submit(self):
        self._status_known = False   # new jobs go out; state is unknown until re-queried
        root = self.app.project.root()
        targets = self._selected_or_all()
        candidates = [c for c in targets if c.exported and c.slurm_path and not c.job_id
                      and self._gate_status(c) != "closed"]
        if not candidates:
            messagebox.showinfo("Nothing to submit",
                                "No built, un-submitted calculations matched. Build first; "
                                "already-submitted jobs aren't re-submitted. Calcs whose "
                                "workflow condition failed are skipped.")
            return
        if not slurm_runtime.sbatch_available():
            messagebox.showerror("sbatch not found",
                                 "sbatch isn't available here — submit only works on the cluster "
                                 "login node. You can still run submit_all.sh manually.")
            return
        candidates = self._without_replacing(candidates, "submit")
        if candidates is None:
            return
        left_out = self._log_left_out()
        if not candidates:
            self.app.set_status("Nothing submitted." + left_out)
            return
        # Advisory: warn about derived calcs whose parent isn't done.
        not_ready = []
        for c in candidates:
            if c.parent_id:
                parent = self.app.project.calc_by_id(c.parent_id)
                if parent is not None and not self._own_state(parent)[2]:
                    not_ready.append(c)
        warn = ""
        if not_ready:
            warn = ("\n\nNote: {} of these derive from a parent that hasn't finished — their "
                    "geometry may be stale or missing.".format(len(not_ready)))
        if not messagebox.askyesno("Submit", "Submit {} job(s) via sbatch?{}".format(len(candidates), warn)):
            return
        n_ok = 0
        delay = self._submit_delay_s()
        pd = ProgressDialog(self, "Submitting jobs", total=len(candidates))
        for i, calc in enumerate(candidates):
            if i and delay:
                time.sleep(delay)        # throttle: stay under the submission rate limit
            pd.step("Submitting {}".format(self._short(calc)))
            if pd.cancelled:
                self._log("Submit cancelled — {} already sent.".format(n_ok))
                break
            job_id, err = slurm_runtime.submit(calc.slurm_path, root)
            if job_id:
                calc.job_id = job_id
                self._log("SUBMITTED {} -> job {}".format(self._short(calc), job_id))
                n_ok += 1
            else:
                self._log("SUBMIT FAILED {}: {}".format(self._short(calc), err))
        pd.close()
        self.app.mark_dirty()
        self._note_jobs(n_ok, "submitted")
        self.on_refresh_status()
        self.app.set_status("Submitted {}/{} job(s).{}".format(n_ok, len(candidates), left_out))

    def _note_jobs(self, n, what):
        # type: (int, str) -> None
        """Ctrl+Z cannot call jobs back. It says so once, then goes on."""
        if n:
            self.app.history.note("{} {} and cannot be undone.".format(
                "1 calculation was" if n == 1 else "{} calculations were".format(n), what))

    def on_refresh_status(self):
        states = slurm_runtime.query_states()
        self._squeue_states = states
        self._status_known = True   # we've now queried the queue this session
        if states is None and not self._local_mode:
            self._log("squeue not available — using .out files for status.")
        self.prefetch_outputs()     # changed outputs re-read in parallel
        self.refresh()

    # ---- Interrupt: two-stage cancel of running/queued cluster jobs -----------
    def _active_submitted_calcs(self):
        """Cluster calcs currently queued/running, per our latest status query."""
        return [c for c in self.app.project.planned_calcs
                if c.job_id and c.job_id != LOCAL_JOB and self._own_state(c)[3]]

    def _update_interrupt_button(self):
        """Show/hide, colour and arm the Interrupt button. Hidden until calcs are
        submitted; 'disarmed' (muted) until we've queried the queue this session;
        'armed' (red) when jobs are actually active. Floats centred in the gap
        between Build and the right-hand cluster."""
        btn = self._btn_interrupt
        if btn is None:
            return
        started = [c for c in self.app.project.planned_calcs
                   if c.job_id and c.job_id != LOCAL_JOB]
        if not started:
            self._interrupt_state = "hidden"
            btn.pack_forget()
            return
        if not self._status_known:
            self._interrupt_state = "disarmed"
            btn.configure(text="Interrupt (refresh first)",
                          bg="#ece7c9", activebackground="#e2dcb8", fg="#7a7a55")
        else:
            active = self._active_submitted_calcs()
            if not active:
                self._interrupt_state = "hidden"
                btn.pack_forget()
                return
            self._interrupt_state = "armed"
            btn.configure(text="INTERRUPT ({} running)".format(len(active)),
                          bg="#d9534f", activebackground="#c9302c", fg="white")
        if btn.winfo_manager() != "pack":
            btn.pack(side=tk.LEFT, expand=True)

    def on_interrupt(self):
        state = getattr(self, "_interrupt_state", "hidden")
        if state == "disarmed":
            self._log("Interrupt: refreshing status before arming...")
            self.on_refresh_status()   # sets _status_known + re-runs _update_interrupt_button
            if getattr(self, "_interrupt_state", "hidden") == "armed":
                self.app.set_status("Active jobs found — press INTERRUPT again to cancel them.")
            else:
                self.app.set_status("No active jobs found — nothing to interrupt.")
            return
        if state == "armed":
            self._do_interrupt()

    def _do_interrupt(self):
        active = self._active_submitted_calcs()
        if not active:
            self._update_interrupt_button()
            messagebox.showinfo("Interrupt", "No active jobs to interrupt.")
            return
        job_ids = sorted({c.job_id for c in active})
        listing = "\n".join("  {}  [job {}]".format(self._short(c), c.job_id)
                            for c in active[:20])
        if len(active) > 20:
            listing += "\n  ... and {} more".format(len(active) - 20)
        if not messagebox.askyesno(
                "Interrupt calculations",
                "Cancel {} running/queued calculation(s)?\n\nThis kills the SLURM job(s) "
                "with scancel — it CANNOT be undone (partial output is kept). You can "
                "rebuild and resubmit afterwards.\n\n{}".format(len(active), listing)):
            return
        self._stop_pipeline()   # stop any live pipeline driver from resubmitting them
        n, errs = slurm_runtime.cancel_jobs(job_ids)
        self.on_refresh_status()
        msg = "Interrupted {} job(s) (scancel).".format(n)
        if errs:
            msg += "\n\nscancel reported:\n" + "\n".join(errs[:6])
        self._log(msg.replace("\n", " "))
        messagebox.showinfo("Interrupt", msg)

    def on_detect_jobs(self):
        """Reconnect calcs submitted outside the app by recovering their job ids
        from the run-dir output files and (for still-pending jobs) squeue."""
        if not self.app.project.planned_calcs:
            messagebox.showinfo("Detect jobs", "No calculations in this project yet.")
            return
        namemap = slurm_runtime.query_name_map()  # None if squeue unavailable
        s = discovery_mod.relink_project(self.app.project, name_to_jobid=namemap)
        self._log("Detect jobs: {} linked from output files, {} from squeue, "
                  "{} already linked, {} still unlinked.".format(
                      s["from_files"], s["from_queue"], s["already"], len(s["unlinked"])))
        if s["unlinked"]:
            show = ", ".join(s["unlinked"][:8]) + (" ..." if len(s["unlinked"]) > 8 else "")
            self._log("  not yet linkable (likely still PENDING — re-run later): " + show)
        if s["changed"]:
            self.app.mark_dirty()
            self.app.history.note("The jobs found by Detect jobs stay linked.")
        self.on_refresh_status()  # re-query states now that ids are known
        note = "" if namemap is not None else (
            "\n\nsqueue wasn't available, so only jobs that have started writing "
            "output were linked. Re-run on the login node to pick up pending jobs.")
        messagebox.showinfo(
            "Detect jobs",
            "Linked {} calc(s) ({} from files, {} from squeue).\n"
            "{} already linked, {} still unlinked.{}".format(
                s["changed"], s["from_files"], s["from_queue"],
                s["already"], len(s["unlinked"]), note))

    def on_import_calcs(self):
        """Import a directory of standalone .inp (+ outputs) as molecules/calcs,
        then auto-detect job ids. One-shot recovery for a project whose save file
        was lost: point it at the parent dir holding calcs/ (and XYZ_INI/)."""
        src = filedialog.askdirectory(title="Import ORCA .inp files from directory")
        if not src:
            return

        def _persist(recipe):
            # Save a newly-reconstructed recipe and register it, unless that name
            # already exists (re-import) — then reuse it.
            if self.app.get_recipe(recipe.name) is not None:
                return
            # Into the project's own folder: they are made for these calculations, and
            # the first recipe folder is the program's own unless somebody changed it.
            try:
                inputs_mod.save_recipe(recipe, os.path.join(
                    self.app.project.root(), inputs_mod.PROJECT_RECIPES))
            except OSError as e:
                self._log("Import: could not save recipe {!r}: {}".format(recipe.name, e))
            self.app.recipes.append(recipe)     # the same list as existing_recipes below

        self._take_recipes_along(os.path.join(src, inputs_mod.PROJECT_RECIPES))

        s = discovery_mod.import_dir(self.app.project, src, save_recipe=_persist,
                                     existing_recipes=self.app.recipes)
        self._log("Import: scanned {}, imported {} calc(s) in {} molecule(s), "
                  "skipped {} (already present), {} had outputs, {} reconstructed "
                  "geometry, {} new recipe(s).".format(
                      s["scanned"], s["imported"], s["molecules"], s["skipped"],
                      s["with_output"], s["reconstructed_xyz"], len(s["new_recipes"])))
        self._log("Import: {} with constraints or a scan, {} linked to the calculation that "
                  "they take their geometry from.".format(s["with_constraints"], s["linked"]))
        for err in s["errors"]:
            self._log("  ! " + err)

        if any(r.source_path for r in s["new_recipes"].values()):
            self.app.add_recipe_dir(inputs_mod.PROJECT_RECIPES)
        relinked = 0
        if s["imported"]:
            self.app.mark_dirty()
            self.app.history.note("Imported calculations are not taken out again by undo. Remove "
                                  "their rows instead.")
            # Combined import + detect: recover job ids in the same action.
            namemap = slurm_runtime.query_name_map()
            rs = discovery_mod.relink_project(self.app.project, name_to_jobid=namemap)
            relinked = rs["changed"]
            self._log("Detect jobs: linked {} ({} from files, {} from queue).".format(
                rs["changed"], rs["from_files"], rs["from_queue"]))
            self.app.refresh_all_tabs()
        self.on_refresh_status()
        parts = ["Imported {} calculation(s) and {} new molecule(s) from {}.".format(
            s["imported"], s["molecules"], src)]
        for n, what in ((s["skipped"], "were here already"),
                        (s["with_constraints"], "have constraints or a scan"),
                        (s["linked"], "are linked to the one they take their geometry from"),
                        (s["with_output"], "have an output")):
            if n:
                parts.append("{} {}.".format(n, what))
        if s["errors"]:
            parts.append("{} problem(s), see the log.".format(len(s["errors"])))
        self.notices.show("import", " ".join(parts), kind="look" if s["errors"] else "good")

    # --------------------------------------------------- unattended (dependency chain)

    def on_submit_unattended(self):
        """Calculations-tab entry to the SLURM dependency-chain submit (the same
        engine the Workflow tab uses, but driven by the calcs' own parent/gate
        links instead of a node graph). Topologically orders the selected calcs so
        parents precede children, then hands them to submit_unattended — which
        builds each derived calc with an `* xyzfile` geometry reference and an
        `afterok:` dependency, so a whole OPT -> NMR set can be queued at once and
        the app / SSH session closed."""
        targets = self._selected_or_all()
        cand = [c for c in targets
                if not self._own_state(c)[2] and self._gate_status(c) != "closed"]
        if not cand:
            messagebox.showinfo(
                "Nothing to submit",
                "No unfinished calculations selected. Unattended submission builds and "
                "queues calcs as a SLURM dependency chain (parents before children), so "
                "the cluster runs the whole set with no app open.")
            return
        self.submit_unattended([c.id for c in self._topo_order(cand)])

    def _take_recipes_along(self, folder):
        # type: (str) -> None
        """Recipes that lie beside imported calculations go into this project's own
        recipe folder, so that the calculations have them after the next start too."""
        if not os.path.isdir(folder):
            return
        own = os.path.join(self.app.project.root(), inputs_mod.PROJECT_RECIPES)
        here = os.path.isdir(own) and os.path.samefile(folder, own)
        have = {r.name for r in self.app.recipes}
        new = [r for r in inputs_mod.load_recipes_from_dir(folder) if r.name not in have]
        if not new:
            return
        try:
            for r in () if here else new:
                r.source_path = None            # a new file, the old one stays
                inputs_mod.save_recipe(r, own)
        except OSError as e:
            self._log("Import: could not copy the recipes into {}: {}".format(own, e))
            self.app.recipes.extend(new)
            return
        self.app.add_recipe_dir(inputs_mod.PROJECT_RECIPES)
        self.app.reload_recipes()
        self._log("Import: took {} recipe(s) from {}".format(len(new), folder))

    def _topo_order(self, calcs):
        # type: (list) -> list
        """Order calcs dependency-first: each calc's geometry parent and gate
        source come before it. Dependencies outside `calcs` impose no ordering —
        submit_unattended reads an already-finished parent's geometry off disk."""
        byid = {c.id: c for c in calcs}
        order, perm, temp = [], set(), set()

        def deps(c):
            out = []
            if c.geometry_source.startswith("parent:"):
                pid = c.geometry_source.split(":", 1)[1]
                if pid in byid:
                    out.append(pid)
            gate = getattr(c, "gate", None)
            if gate and gate.get("source") in byid:
                out.append(gate["source"])
            return out

        def visit(c):
            if c.id in perm or c.id in temp:
                return            # already placed, or a cycle we refuse to loop on
            temp.add(c.id)
            for pid in deps(c):
                visit(byid[pid])
            temp.discard(c.id)
            perm.add(c.id)
            order.append(c)

        for c in calcs:
            visit(c)
        return order

    def submit_unattended(self, calc_ids, reports=None):
        # type: (list, Optional[list]) -> None
        """Submit a workflow's calcs as a SLURM dependency chain: each step is
        held by SLURM until its parent geometry job (afterok) and any gate-source
        job finish, and a Condition becomes a shell guard inside the job. SLURM
        then drives the whole pipeline with no GUI running — submit and
        disconnect. `calc_ids` must be in topological order (parents/sources
        first), as produced by the workflow expansion."""
        self._status_known = False   # dependency chain goes out; state now unknown
        root = self.app.project.root()
        if not slurm_runtime.sbatch_available():
            messagebox.showerror("sbatch not found",
                                 "Unattended submission needs sbatch — run this on the cluster "
                                 "login node.")
            return
        try:
            template = slurm_mod.load_template()
        except Exception as e:
            messagebox.showerror("Slurm template missing", str(e))
            return
        self._note_template_fixes()
        ids = [cid for cid in calc_ids if self.app.project.calc_by_id(cid) is not None]
        if not ids:
            return
        self._squeue_states = slurm_runtime.query_states()
        # Finished ones and running jobs are passed over below; the others must not
        # write over results.
        go = self._without_replacing(
            [c for c in map(self.app.project.calc_by_id, ids)
             if not self._own_state(c)[2] and not self._own_state(c)[3]], "submit")
        if go is None:
            return
        stay = {h.calc.id for h in self._left_out}
        ids = [i for i in ids if i not in stay]
        if not go:
            self.app.set_status("Nothing submitted." + self._log_left_out())
            return
        if not messagebox.askyesno(
                "Submit unattended",
                "Submit {} calculation(s) as a SLURM dependency chain?\n\n"
                "Each step is held until the job it depends on finishes, and a Condition "
                "node becomes a check inside the job. SLURM runs the whole pipeline on its "
                "own — you can close Orcastrator (and MobaXterm) once it's submitted.\n\n"
                "Note: merged Report files are written by the app, so reopen the project and "
                "use the Report tab once the jobs are done.".format(len(go))):
            return
        self._log_clear()
        left_out = self._log_left_out()
        jobmap = {}   # calc id -> job id (submitted, or already active, in this batch)
        n_sub = n_skip = n_done = 0
        delay = self._submit_delay_s()
        pd = ProgressDialog(self, "Submitting dependency chain", total=len(ids))
        for cid in ids:
            calc = self.app.project.calc_by_id(cid)
            if calc is None:
                continue
            pd.step("Submitting {}".format(self._short(calc)))
            if pd.cancelled:
                self._log("Cancelled — {} already submitted.".format(n_sub))
                break
            mol = self.app.project.molecule_by_filename(calc.molecule_filename)
            recipe = self.app.get_recipe(calc.recipe_name)
            if mol is None or recipe is None:
                self._log("SKIP {}: molecule or recipe missing".format(self._short(calc)))
                n_skip += 1
                continue
            _, _, done, active = self._own_state(calc)
            if done:
                n_done += 1
                continue            # already finished; children read its geometry off disk
            if active:
                jobmap[cid] = calc.job_id   # already queued/running; usable as a dependency
                continue
            deps = []
            xyz_ref = None
            preamble = ""
            # geometry parent
            if calc.geometry_source.startswith("parent:"):
                parent = self.app.project.calc_by_id(calc.geometry_source[len("parent:"):])
                if parent is None:
                    self._log("SKIP {}: parent calc missing".format(self._short(calc)))
                    n_skip += 1
                    continue
                pxyz = self._parent_geometry_path(parent, mol)
                # An input with the coordinates in it (the parent does not optimise)
                # is there already: they are copied, not read when the job starts.
                xyz_ref = None if (pxyz or "").endswith(".inp") else pxyz
                pj = jobmap.get(parent.id)
                if pj:
                    deps.append(pj)
                elif not (self._own_state(parent)[2] and pxyz and os.path.isfile(pxyz)):
                    self._log("SKIP {}: parent '{}' isn't finished or in this batch".format(
                        self._short(calc), self._short(parent)))
                    n_skip += 1
                    continue
            # conditional gate
            gate = getattr(calc, "gate", None)
            if gate:
                src = self.app.project.calc_by_id(gate.get("source"))
                if src is not None:
                    sj = jobmap.get(src.id)
                    if sj:
                        deps.append(sj)
                        preamble = slurm_mod.gate_guard(
                            gate.get("predicate", "terminated_ok"),
                            self._unattended_source_out(src, mol, sj, root))
                    elif self._own_state(src)[2]:
                        if self._gate_status(calc) == "closed":
                            self._log("SKIP {}: condition already not met".format(self._short(calc)))
                            n_skip += 1
                            continue
                        # condition already satisfied -> no guard needed
                    else:
                        self._log("SKIP {}: gate source '{}' isn't finished or in this batch"
                                  .format(self._short(calc), self._short(src)))
                        n_skip += 1
                        continue
            deps = list(dict.fromkeys(deps))   # dedupe (parent could equal gate source)
            try:
                inp_rel, slurm_rel, rundir_rel = self._build_one(
                    calc, mol, recipe, template, xyz_ref=xyz_ref, preamble=preamble)
                calc.inp_path = inp_rel
                calc.slurm_path = slurm_rel
                calc.rundir = rundir_rel
                calc.exported = True
                calc.job_id = None
            except Exception as e:
                self._log("BUILD FAILED {}: {}".format(self._short(calc), e))
                n_skip += 1
                continue
            dep = ("afterok:" + ":".join(deps)) if deps else None
            jobid, err = slurm_runtime.submit(calc.slurm_path, root, dependency=dep)
            if jobid:
                calc.job_id = jobid
                jobmap[cid] = jobid
                n_sub += 1
                self._log("SUBMITTED {} -> job {}{}".format(
                    self._short(calc), jobid, "   [{}]".format(dep) if dep else ""))
            else:
                self._log("SUBMIT FAILED {}: {}".format(self._short(calc), err))
                n_skip += 1
            if delay:
                time.sleep(delay)        # throttle between dependency-chain submits
        pd.close()
        self.app.mark_dirty()
        self._note_jobs(n_sub, "submitted")
        self.on_refresh_status()
        self.app.set_status(
            "Unattended: {} submitted, {} skipped, {} already done — safe to disconnect.{}"
            .format(n_sub, n_skip, n_done, left_out))

    def _unattended_source_out(self, src, mol, src_jobid, root):
        """Absolute path to a gate source's .out (named <jobname>-<jobid>.out by
        the slurm template), read by the gated job's condition guard."""
        rundir = src.rundir
        if not rundir:
            rundir = self._target_dir(src, mol, self.app.get_recipe(src.recipe_name))
        name = slurm_mod._sanitize_jobname(mol.filename)
        return os.path.abspath(os.path.join(root, rundir, "{}-{}.out".format(name, src_jobid)))

    # ----------------------------------------------------------- run locally

    def _launch_shortcut(self):
        """Ctrl+Enter on the calc table: the environment's launch action —
        run locally on a PC, sbatch on the cluster (same as the amber button)."""
        if self._local_mode:
            self.on_run_local()
        else:
            self.on_submit()

    def _cap_local_cores(self, calc, inp_abs):
        """Cap a built .inp to this PC's physical cores before a LOCAL run — ORCA/MPI
        won't oversubscribe more procs than the machine has. Rewrites the .inp in place
        (a Rebuild would regenerate it from the recipe / global default anyway) and logs
        it. NOT applied to cluster submits: a compute node may have more cores than the
        machine that built the job."""
        try:
            avail = inputs_mod.detect_cores()
            with open(inp_abs, "r", encoding="utf-8", errors="replace") as fh:
                txt = fh.read()
            if inputs_mod.parse_cores(txt) > avail:
                with open(inp_abs, "w", encoding="utf-8") as fh:
                    fh.write(inputs_mod.set_cores(txt, avail))
                self._log("Capped {} to {} core(s) — this PC has {}.".format(
                    self._short(calc), avail, avail))
        except Exception as e:
            self._log("Core-cap check skipped for {}: {}".format(self._short(calc), e))

    def on_run_local(self):
        root = self.app.project.root()
        targets = self._selected_or_all()
        candidates = [c for c in targets if c.exported and c.inp_path and not c.job_id
                      and self._gate_status(c) != "closed"]
        if not candidates:
            messagebox.showinfo(
                "Nothing to run",
                "No built, un-run calculations matched. Build first; calcs that already have a "
                "result aren't re-run (rebuild them to run again). Calcs whose workflow "
                "condition failed are skipped.")
            return
        candidates = self._without_replacing(candidates, "run")
        if candidates is None:
            return
        left_out = self._log_left_out()
        if not candidates:
            self.app.set_status("Nothing started." + left_out)
            return
        orca = self._ensure_orca_path()
        if not orca:
            return
        # Advisory for derived calcs whose parent hasn't finished.
        not_ready = [c for c in candidates if c.parent_id
                     and self.app.project.calc_by_id(c.parent_id) is not None
                     and not self._own_state(self.app.project.calc_by_id(c.parent_id))[2]]
        warn = ("\n\nNote: {} derive from a parent that hasn't finished — build them after the "
                "parent completes.".format(len(not_ready))) if not_ready else ""
        conc = max(1, int(self.concurrency_var.get()))
        if not messagebox.askyesno(
                "Run locally",
                "Run {} calculation(s) with local ORCA, {} at a time?{}".format(
                    len(candidates), conc, warn)):
            return
        if self._local_runner is None or self._local_runner.orca_exe != orca:
            self._local_runner = local_runner_mod.LocalRunner(orca, max_concurrent=conc)
        else:
            self._local_runner.max_concurrent = conc
        # Diagnostic: the exact executable ORCA is launched with. It MUST be an
        # absolute path — ORCA rejects a bare name for parallel runs.
        self._log("Local ORCA executable: {}".format(
            getattr(self._local_runner, "_orca_abs", orca)))
        n = 0
        for calc in candidates:
            # Only run buildable ones (skip derived whose geometry isn't ready).
            mol = self.app.project.molecule_by_filename(calc.molecule_filename)
            recipe = self.app.get_recipe(calc.recipe_name)
            if self._gate_status(calc) == "pending":
                self._log("SKIP {}: waiting on condition ({})".format(
                    self._short(calc), self._gate_label(calc)))
                continue
            ok, issue = self._validate(calc, mol, recipe)
            if not ok:
                self._log("SKIP {}: {}".format(self._short(calc), issue))
                continue
            rundir_abs = os.path.join(root, calc.rundir)
            inp_abs = os.path.join(root, calc.inp_path)
            self._cap_local_cores(calc, inp_abs)
            out_abs = os.path.join(rundir_abs, calc.molecule_filename + "-" + LOCAL_JOB + ".out")
            calc.job_id = LOCAL_JOB
            self._local_runner.forget(calc.id)
            self._local_runner.submit(calc.id, inp_abs, out_abs, rundir_abs)
            self._log("QUEUED {} (local)".format(self._short(calc)))
            n += 1
        self.app.mark_dirty()
        self._note_jobs(n, "started")
        self.refresh()
        self.app.set_status("Local run: {} job(s) queued ({} at a time).{}".format(
            n, conc, left_out))
        self._start_local_poll()

    def on_stop_local(self):
        if self._local_runner is None or not self._local_runner.busy():
            self.app.set_status("No local run in progress.")
            return
        if not messagebox.askyesno("Stop local run",
                                   "Stop the running job and clear the local queue?"):
            return
        self._stop_pipeline()
        self._local_runner.cancel_all()
        self._local_runner.poll()
        self.refresh()
        self.app.set_status("Local run stopped. Unfinished calcs are marked interrupted — "
                            "re-run the pipeline to resume them.")

    def _stop_pipeline(self):
        """Halt the live pipeline driver (leaves calc states as-is; a later
        Run pipeline resumes the unfinished ones)."""
        if self._pipeline_poll_id is not None:
            try:
                self.after_cancel(self._pipeline_poll_id)
            except Exception:
                pass
            self._pipeline_poll_id = None
        self._pipeline_ids = set()

    def _start_local_poll(self):
        if self._local_poll_id is not None:
            try:
                self.after_cancel(self._local_poll_id)
            except Exception:
                pass
        self._local_poll()

    def _local_poll(self):
        self._local_poll_id = None
        if self._local_runner is None:
            return
        changed = self._local_runner.poll()
        if changed:
            self.refresh()
        if self._local_runner.busy():
            self._local_poll_id = self.after(1500, self._local_poll)
        else:
            self.refresh()
            self.app.set_status("Local run finished.")

    def _ensure_orca_path(self):
        # type: () -> Optional[str]
        """Return a usable ORCA executable as an ABSOLUTE path, prompting (and
        remembering) on first use. ORCA must be launched by full pathname for parallel
        runs, so we resolve/store the absolute form here as well as at invocation."""
        import shutil
        from orca_workbench.core.local_runner import resolve_orca_exe
        path = config_mod.get("orca_path", "")
        if path and os.path.isfile(path):
            ap = resolve_orca_exe(path)     # make a bare/relative config absolute
            if ap != path:
                config_mod.set_value("orca_path", ap)
            return ap
        found = shutil.which("orca")
        if found:
            found = os.path.abspath(found)
            config_mod.set_value("orca_path", found)
            return found
        chosen = filedialog.askopenfilename(
            title="Locate the ORCA executable (orca / orca.exe)",
            parent=self)
        if not chosen:
            return None
        chosen = os.path.abspath(chosen)
        config_mod.set_value("orca_path", chosen)
        return chosen

    # ------------------------------------------------- live pipeline driver

    def start_pipeline(self, calc_ids, reports=None):
        # type: (list, Optional[list]) -> None
        """Take a set of calcs under automatic control: build and launch each as
        its parent geometry and conditional gate allow, evaluating Condition
        gates live as their source calcs finish. Re-running is a *resume*: calcs
        already finished are left alone, ones still genuinely running keep going,
        and interrupted/unfinished ones are re-armed so only they restart — no
        duplicate queueing. Called by the Workflow tab's "Run pipeline" button."""
        ids = [cid for cid in calc_ids if self.app.project.calc_by_id(cid) is not None]
        if not ids:
            return
        self._pipeline_ids = set(ids)
        self._pipeline_reports = list(reports or [])
        if self._local_mode:
            # Make sure we have an ORCA exe before we start the engine.
            orca = self._ensure_orca_path()
            if not orca:
                self._pipeline_ids = set()
                self._log("Pipeline cancelled — no ORCA executable selected.")
                return
            conc = 1
            if hasattr(self, "concurrency_var"):
                conc = max(1, int(self.concurrency_var.get()))
            if self._local_runner is None or self._local_runner.orca_exe != orca:
                self._local_runner = local_runner_mod.LocalRunner(orca, max_concurrent=conc)
            else:
                self._local_runner.max_concurrent = conc
            self._log("Local ORCA executable: {}".format(
                getattr(self._local_runner, "_orca_abs", orca)))
            self._local_runner.poll()
        elif not slurm_runtime.sbatch_available():
            messagebox.showerror("sbatch not found",
                                 "Pipeline execution needs sbatch (cluster) or a local ORCA. "
                                 "Neither is available here.")
            self._pipeline_ids = set()
            return
        else:
            # Know which jobs are genuinely still queued before deciding what to resume.
            self._squeue_states = slurm_runtime.query_states()
        go = self._without_replacing(
            [c for c in map(self.app.project.calc_by_id, ids)
             if not self._own_state(c)[2] and not self._own_state(c)[3]], "run")
        if go is None:
            self._pipeline_ids = set()
            return
        self._pipeline_ids -= {h.calc.id for h in self._left_out}
        n_resume = self._rearm_pipeline()
        self._log_clear()
        left_out = self._log_left_out()
        if left_out:
            self.app.set_status("Pipeline started." + left_out)
        self._log("Pipeline started: {} calc(s) under automatic control{}.".format(
            len(ids), " (resuming {} unfinished)".format(n_resume) if n_resume else ""))
        self._note_jobs(len(ids), "started")
        self._pipeline_tick()

    def _rearm_pipeline(self):
        """Reset interrupted/unfinished calcs so the driver re-runs only them.
        Leaves finished and genuinely-active calcs untouched. Returns how many
        were re-armed."""
        n = 0
        for cid in self._pipeline_ids:
            calc = self.app.project.calc_by_id(cid)
            if calc is None or not calc.exported or not calc.job_id:
                continue
            _, _, done, active = self._own_state(calc)
            if done or active:
                continue
            # interrupted / cancelled / errored → clear the job id to re-launch
            calc.job_id = None
            n += 1
        return n

    def pipeline_active(self):
        return bool(self._pipeline_ids)

    def _pipeline_tick(self):
        self._pipeline_poll_id = None
        # Refresh the status sources the driver reads to decide readiness.
        if self._local_mode:
            if self._local_runner is not None:
                self._local_runner.poll()
        else:
            self._squeue_states = slurm_runtime.query_states()

        try:
            template = slurm_mod.load_template()
        except Exception as e:
            self._log("Pipeline halted — slurm template missing: {}".format(e))
            self.refresh()
            return

        acted = False           # built or launched something this tick
        active_exists = False   # something is genuinely queued/running
        for cid in list(self._pipeline_ids):
            calc = self.app.project.calc_by_id(cid)
            if calc is None:
                self._pipeline_ids.discard(cid)
                continue
            _, tag = self._display_state(calc)
            if tag in _TERMINAL_TAGS:
                continue  # done / error / skipped / interrupted — settled
            if calc.exported and self._own_state(calc)[3]:
                active_exists = True
                continue
            gst = self._gate_status(calc)
            if gst in ("pending", "closed"):
                continue  # gate decides later (pending) or never (closed→skipped)

            mol = self.app.project.molecule_by_filename(calc.molecule_filename)
            recipe = self.app.get_recipe(calc.recipe_name)
            if not calc.exported:
                ok, _issue = self._validate(calc, mol, recipe)
                if not ok:
                    continue  # parent geometry not ready yet — wait
                if not self._pipeline_build(calc, mol, recipe, template):
                    continue
                acted = True
            if calc.exported and not calc.job_id:
                self._pipeline_launch(calc, mol)
                acted = True

        self.app.mark_dirty()
        self.refresh()
        if hasattr(self.app, "workflow_tab"):
            try:
                self.app.workflow_tab.refresh_live()
            except Exception:
                pass

        # Keep ticking while anything is running or we just kicked something off.
        # When nothing is active and a full pass launched nothing, we're settled
        # (any still-unfinished calc is blocked by a failed upstream).
        if active_exists or acted:
            self._pipeline_poll_id = self.after(2000, self._pipeline_tick)
        else:
            self._finish_pipeline()

    def _finish_pipeline(self):
        done = sum(1 for cid in self._pipeline_ids
                   if self.app.project.calc_by_id(cid) is not None
                   and self._own_state(self.app.project.calc_by_id(cid))[2])
        total = len(self._pipeline_ids)
        self._log("Pipeline settled — {}/{} finished OK.".format(done, total))
        try:
            self._generate_pipeline_reports()
        except Exception as e:
            self._log("Report generation failed: {}".format(e))
        self.app.set_status("Pipeline finished ({}/{} OK).".format(done, total))

    def _generate_pipeline_reports(self):
        """When the pipeline settles, write one merged JSON (+CSV) per Report
        node, gathering every calc wired into it plus its geometry-ancestor
        chain (so a Report fed by NMR also captures the OPT/FREQ it came from)."""
        import re
        from orca_workbench.core import reporting
        specs = getattr(self, "_pipeline_reports", None)
        if not specs:
            return
        root = self.app.project.root()
        for spec in specs:
            node_ids = spec.get("node_ids") or []
            contrib = {}  # calc id -> calc
            for c in self.app.project.planned_calcs:
                if getattr(c, "origin_node", None) in node_ids:
                    cur, guard = c, 0
                    while cur is not None and guard < 50:
                        guard += 1
                        contrib[cur.id] = cur
                        cur = (self.app.project.calc_by_id(cur.parent_id)
                               if cur.parent_id else None)
            if not contrib:
                continue
            contexts = []
            for c in contrib.values():
                recipe = self.app.get_recipe(c.recipe_name)
                rundir_abs = os.path.join(root, c.rundir) if c.rundir else None
                contexts.append(reporting.CalcContext(
                    calc_id=c.id,
                    label="{} {}".format(recipe.calctype if recipe else "?", c.molecule_filename),
                    molecule=c.molecule_filename,
                    calctype=recipe.calctype if recipe else "?",
                    method=recipe.method_label if recipe else "?",
                    out_path=self._out_path(c),
                    rundir_abs=rundir_abs,
                ))
            ekeys = spec.get("extractors")   # None => all (Report node's selection)
            keys = ekeys if ekeys is not None else [e.key for e in reporting.EXTRACTORS]
            report = reporting.assemble_report(contexts, keys)
            name = re.sub(r"[^A-Za-z0-9_.-]+", "_", (spec.get("name") or "report").strip()) or "report"
            fmt = spec.get("format", "both")
            wrote = []
            if fmt in ("both", "json"):
                json_path = os.path.join(root, name + ".json")
                reporting.write_json(report, json_path)
                wrote.append(json_path)
            if fmt in ("both", "csv"):
                try:
                    csv_path = os.path.join(root, name + ".csv")
                    reporting.write_csv(report, csv_path,
                                        columns=spec.get("csv_columns"),
                                        missing=spec.get("csv_missing", ""))
                    wrote.append(csv_path)
                except Exception as e:
                    self._log("Report CSV failed for {}: {}".format(name, e))
            self._log("Report written: {} ({} calc(s))".format(
                ", ".join(os.path.basename(p) for p in wrote), len(contexts)))

    def _pipeline_build(self, calc, mol, recipe, template):
        try:
            inp_rel, slurm_rel, rundir_rel = self._build_one(calc, mol, recipe, template)
            calc.inp_path = inp_rel
            calc.slurm_path = slurm_rel
            calc.rundir = rundir_rel
            calc.exported = True
            calc.job_id = None
            self._log("PIPELINE built {}".format(self._short(calc)))
            return True
        except Exception as e:
            self._log("PIPELINE build failed {}: {}".format(self._short(calc), e))
            return False

    def _pipeline_launch(self, calc, mol):
        root = self.app.project.root()
        if self._local_mode:
            if self._local_runner is None:
                return
            rundir_abs = os.path.join(root, calc.rundir)
            inp_abs = os.path.join(root, calc.inp_path)
            self._cap_local_cores(calc, inp_abs)
            out_abs = os.path.join(rundir_abs, calc.molecule_filename + "-" + LOCAL_JOB + ".out")
            calc.job_id = LOCAL_JOB
            self._local_runner.forget(calc.id)
            self._local_runner.submit(calc.id, inp_abs, out_abs, rundir_abs)
            self._log("PIPELINE running {} (local)".format(self._short(calc)))
        else:
            job_id, err = slurm_runtime.submit(calc.slurm_path, root)
            if job_id:
                calc.job_id = job_id
                self._log("PIPELINE submitted {} -> job {}".format(self._short(calc), job_id))
            else:
                self._log("PIPELINE submit failed {}: {}".format(self._short(calc), err))

    # ------------------------------------------------------- double-click plot

    def _on_double_click(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        calc = self.app.project.calc_by_id(row)
        if calc is None:
            return
        if not calc.job_id:
            messagebox.showinfo("Not submitted",
                                "Submit this calculation first, then double-click to watch its "
                                "progress.")
            return
        out_path = self._out_path(calc)
        if not out_path:
            messagebox.showinfo("No output yet",
                                "The job's .out file hasn't appeared yet. Give it a moment after "
                                "submission and try again.")
            return
        LivePlotWindow(self, "{} (job {})".format(self._short(calc), calc.job_id), out_path,
                       app=self.app, trj_path=self._expected_trj(calc),
                       geom_path=self._expected_geom(calc))

    def _expected_trj(self, calc):
        """The path where an OPT job's _trj.xyz will appear (whether or not it
        exists yet) — for mid-run current-geometry viewing. None for non-OPT."""
        return self._expected_opt_file(calc, "_trj.xyz")

    def _expected_geom(self, calc):
        """The path where an OPT job's converged <mol>.xyz will appear (whether or
        not it exists yet) — for the progress window's optimised-geometry button.
        None for non-OPT."""
        return self._expected_opt_file(calc, ".xyz")

    def _expected_opt_file(self, calc, suffix):
        recipe = self.app.get_recipe(calc.recipe_name)
        if recipe is None or "OPT" not in (recipe.calctype or "").upper():
            return None
        if not calc.rundir:
            return None
        return os.path.join(self.app.project.root(), calc.rundir,
                            calc.molecule_filename + suffix)

    # --------------------------------------------------- right-click: spectra

    def _on_right_click(self, event):
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            # Right-clicking an unselected row selects just it (standard behaviour);
            # right-clicking within an existing multi-selection keeps it.
            self.tree.selection_set(row)
        sel = list(self.tree.selection())
        calcs = [self.app.project.calc_by_id(i) for i in sel]
        calcs = [c for c in calcs if c is not None]
        menu = tk.Menu(self, tearoff=0)

        finished_freq = [c for c in calcs if self._is_finished_type(c, "FREQ")]
        finished_opt = [c for c in calcs if self._is_finished_type(c, "OPT")]

        # Finished OPT: the optimised geometry FIRST — it's what you come here for
        # after a job converges, so it leads the menu rather than hiding below the
        # spectra ("Geometry constraints / scan…" reads like an input setting, and
        # it is one). molden on the gateway, local Avogadro/PyMOL otherwise.
        if len(finished_opt) == 1:
            geom = self._calc_file(finished_opt[0], finished_opt[0].molecule_filename + ".xyz")
            trj = self._calc_file(finished_opt[0], finished_opt[0].molecule_filename + "_trj.xyz")
            if geom:
                menu.add_command(label="Open optimized geometry (3D)",
                                 command=lambda p=geom: self._open_3d(p))
            if trj:
                menu.add_command(label="Open trajectory as movie",
                                 command=lambda p=trj: self._open_3d(p, slot="traj_viewer_path"))
            # A relaxed surface scan (OPT + %geom Scan) leaves an energy surface in the
            # .out — offer to plot it as an energy profile.
            oc = finished_opt[0]
            op = self._out_path(oc)
            if op and os.path.isfile(op):
                try:
                    if orca_parser.parse_relaxed_scan(orca_parser.read_tail(op) or ""):
                        menu.add_command(label="Plot scan energy profile",
                                         command=lambda c=oc: self._plot_scan(c))
                except Exception:
                    pass
            if geom or trj:
                menu.add_separator()

        # Constraints / relaxed scans, as in the section on the right.
        free = [c for c in calcs if not self._locked(c)]
        held = [c for c in (free or calcs) if self._is_opt(c)] or free
        if held:
            text = "Constraints / scan{}...  [{}]".format(
                "" if len(held) == 1 else " of {} calculations".format(len(held)),
                self._constraints_text(held))
            if free:
                menu.add_command(label=text, command=lambda cs=list(held):
                                 self._edit_geom_specs(cs))
            else:
                menu.add_command(label=text.replace("...", ""), state=tk.DISABLED)
            menu.add_separator()

        finished_nmr = [c for c in calcs if self._is_finished_type(c, "NMR")]
        finished_uvvis = [c for c in calcs if self._is_finished_type(c, "TDDFT")]
        finished_epr = [c for c in calcs if self._is_finished_type(c, "EPR")]

        plotters = {"IR": (finished_freq, self._plot_ir),
                    "NMR": (finished_nmr, self._plot_nmr),
                    "UV-Vis": (finished_uvvis, self._plot_uvvis),
                    "EPR": (finished_epr, self._plot_epr),
                    "ENDOR": (finished_epr, self._plot_endor)}
        for label, kind, enabled in spectrum_menu_entries(
                {k: len(v[0]) for k, v in plotters.items()}):
            if enabled:
                cs, plot = plotters[kind]
                menu.add_command(label=label,
                                 command=lambda cs=list(cs), plot=plot: plot(cs))
            else:
                menu.add_command(label=label, state=tk.DISABLED)

        # Final SCF energies across the selection, as a grouped bar chart (bars
        # grouped by molecule, one per calc type). Any finished calc contributes.
        finished_any = [c for c in calcs if self._own_state(c)[2]]
        if finished_any:
            menu.add_command(
                label="Plot final SCF energies (bar chart) ({} finished)".format(
                    len(finished_any)),
                command=lambda cs=list(finished_any): self._plot_scf_energies(cs))
        else:
            menu.add_command(label="Plot final SCF energies  (select finished calcs)",
                             state=tk.DISABLED)

        if len(calcs) == 1 and calcs[0].job_id:
            menu.add_separator()
            menu.add_command(label="Open live progress plot",
                             command=lambda c=calcs[0]: self._open_live(c))
            op1 = self._out_path(calcs[0])
            if op1 and os.path.isfile(op1):
                menu.add_command(label="Open output (.out) in text editor",
                                 command=lambda p=op1: self._open_out_text(p))
            else:
                menu.add_command(label="Open output (.out)  (no output yet)",
                                 state=tk.DISABLED)

        # What is on record about calcs that did not finish (read-only).
        failed_sel = self._failed_calcs(calcs)
        failed_all = self._failed_calcs(self.app.project.planned_calcs)
        if failed_sel or failed_all:
            menu.add_separator()
            if failed_sel:
                menu.add_command(
                    label="Failure report ({} failed)...".format(len(failed_sel)),
                    command=lambda cs=list(failed_sel): self._failure_report(cs))
            if len(failed_all) > len(failed_sel):
                menu.add_command(
                    label="Failure report for all {} failed calcs...".format(len(failed_all)),
                    command=lambda cs=list(failed_all): self._failure_report(cs))
            if failed_sel:
                menu.add_command(
                    label="Restart from the .out ({} failed)...".format(len(failed_sel)),
                    command=lambda cs=list(failed_sel): self._restart_from_out(cs))
            if len(failed_all) > len(failed_sel):
                menu.add_command(
                    label="Restart all {} failed calcs from the .out...".format(len(failed_all)),
                    command=lambda cs=list(failed_all): self._restart_from_out(cs))

        # A still-RUNNING (or interrupted) OPT whose trajectory is already on
        # disk (local runs; cluster jobs stage on node /scratch until copyback):
        # view the current geometry without waiting for convergence.
        if len(calcs) == 1 and not self._own_state(calcs[0])[2]:
            trj_now = self._calc_file(calcs[0], calcs[0].molecule_filename + "_trj.xyz")
            if trj_now:
                menu.add_separator()
                menu.add_command(label="Open current geometry (last opt step)",
                                 command=lambda c=calcs[0]: self._open_current_geometry(c))

        # Finished FREQ: open the .out in the 3D viewer to animate the normal modes
        # (Avogadro reads ORCA output directly; a bare .xyz has no mode data).
        if len(finished_freq) == 1:
            out = self._out_path(finished_freq[0])
            if out and os.path.isfile(out):
                if not finished_opt:
                    menu.add_separator()
                menu.add_command(label="Open normal modes (3D viewer)",
                                 command=lambda p=out: self._open_3d(p))

        # Finished calc with a converged wavefunction: generate a Gaussian-cube
        # (electron density / spin density / a molecular orbital) post-hoc with
        # orca_plot and open it in the external viewer. Only offered when the .gbw
        # is actually present in the run dir.
        if len(calcs) == 1 and self._own_state(calcs[0])[2] and \
                self._calc_file(calcs[0], calcs[0].molecule_filename + ".gbw"):
            menu.add_separator()
            menu.add_command(label="Generate density/MO cube...",
                             command=lambda c=calcs[0]: self._generate_cube(c))
            menu.add_command(label="Export Molden file (for Multiwfn)...",
                             command=lambda c=calcs[0]: self._export_molden(c))

        # Manual dependency re-linking — e.g. after importing a project whose save
        # file was lost, point a flat NMR/FREQ calc at its OPT as the parent so it
        # inherits the optimised geometry. (Affects future rebuilds, not the run
        # that already happened.)
        if calcs:
            menu.add_separator()
            if len(calcs) == 1:
                menu.add_command(label="Set parent (inherit another calc's geometry)...",
                                 command=lambda cs=list(calcs): self._set_parent_interactive(cs))
            else:
                menu.add_command(label="Set parent for {} selected...".format(len(calcs)),
                                 command=lambda cs=list(calcs): self._set_parent_interactive(cs))
            if any(c.parent_id for c in calcs):
                label = "Clear parent" if len(calcs) == 1 else \
                    "Clear parent ({} selected)".format(len(calcs))
                menu.add_command(label=label,
                                 command=lambda cs=list(calcs): self._clear_parent(cs))

        # tk_popup grabs the menu so a click anywhere dismisses it. On X11 tk_popup
        # returns immediately (unlike Windows, where it blocks), so releasing the grab
        # right after leaves the menu posted but UNgrabbed — it then only closes when
        # you click ON an item, never when you click away (exactly the reported bug).
        # Defer the release to when the menu actually unmaps instead of doing it now.
        menu.bind("<Unmap>", lambda _e, m=menu: m.grab_release(), add="+")
        menu.tk_popup(event.x_root, event.y_root)

    def _descendant_ids(self, calc):
        """Ids of calcs reachable from `calc` via parent_id links (to avoid making
        a calc its own ancestor when re-linking)."""
        out = set()
        stack = [calc.id]
        while stack:
            cur = stack.pop()
            for c in self.app.project.planned_calcs:
                if c.parent_id == cur and c.id not in out:
                    out.add(c.id)
                    stack.append(c.id)
        return out

    def _calctype_of(self, calc):
        r = self.app.get_recipe(calc.recipe_name)
        return r.calctype if r else "?"

    def _set_parent_interactive(self, calcs):
        """Set the geometry parent for one or many selected calcs. A single calc
        gets the precise exact-calc chooser; a multi-selection picks a parent
        *recipe* and each calc links to its OWN molecule's calc of that recipe (so
        N derived calcs — even across molecules — wire up in one action)."""
        calcs = [c for c in calcs if c is not None]
        if not calcs:
            return
        if len(calcs) == 1:
            self._set_parent_single(calcs[0])
        else:
            self._set_parent_bulk(calcs)

    def _set_parent_single(self, calc):
        desc = self._descendant_ids(calc)
        cands = [c for c in self.app.project.planned_calcs
                 if c.molecule_filename == calc.molecule_filename
                 and c.id != calc.id and c.id not in desc]
        if not cands:
            messagebox.showinfo(
                "Set parent",
                "No other calculation for molecule '{}' to use as a parent.".format(
                    calc.molecule_filename))
            return
        items = [("{} | {} | {}".format(self._calctype_of(c), c.recipe_name, c.category), c)
                 for c in cands]
        prompt = ("Use which calculation's geometry as the parent?\n"
                  "(Molecule '{}'.)".format(calc.molecule_filename))
        chosen = _ChooseOneDialog(self, "Choose parent calculation", prompt, items,
                                  ok_label="Set parent").result
        if chosen is None:
            return
        with self._step("parent of {}".format(self._name_of([calc]))):
            calc.parent_id = chosen.id
            calc.geometry_source = "parent:" + chosen.id
            if not calc.job_id:
                calc.exported = False   # a not-yet-run calc must rebuild from the new geom
        self.app.mark_dirty()
        self.refresh()
        self._log("Set parent of {} -> {}".format(self._short(calc), self._short(chosen)))

    def _set_parent_bulk(self, calcs):
        mols = sorted({c.molecule_filename for c in calcs})
        # Pool = every calc in the involved molecules (INCLUDING selected ones, so a
        # selected OPT can still parent a selected NMR). The chosen recipe is matched
        # per-molecule; self/descendant links are skipped by match_parents_by_recipe.
        pool = [c for c in self.app.project.planned_calcs if c.molecule_filename in mols]
        seen = set()
        items = []
        for c in sorted(pool, key=lambda c: (self._calctype_of(c), c.recipe_name)):
            if c.recipe_name in seen:
                continue
            seen.add(c.recipe_name)
            items.append(("{} | {}".format(self._calctype_of(c), c.recipe_name), c.recipe_name))
        if not items:
            messagebox.showinfo("Set parent",
                                "No candidate parent calculation in the selected molecule(s).")
            return
        prompt = ("Set the parent for {} selected calc(s) across {} molecule(s).\n"
                  "Pick the parent recipe — each selected calc links to its OWN "
                  "molecule's calc of that recipe (a calc that IS that recipe is "
                  "skipped):".format(len(calcs), len(mols)))
        recipe_name = _ChooseOneDialog(self, "Set parent for selection", prompt, items,
                                       ok_label="Set parents").result
        if recipe_name is None:
            return
        mapping = discovery_mod.match_parents_by_recipe(
            calcs, self.app.project.planned_calcs, recipe_name)
        linked = 0
        with self._step("parent of {}".format(self._name_of(calcs))):
            for c in calcs:
                pid = mapping.get(c.id)
                if not pid:
                    continue
                c.parent_id = pid
                c.geometry_source = "parent:" + pid
                if not c.job_id:
                    c.exported = False
                linked += 1
        skipped = len(calcs) - linked
        if linked:
            self.app.mark_dirty()
            self.refresh()
        note = "" if not skipped else "; {} skipped (no match / is that recipe)".format(skipped)
        self._log("Set parent: linked {} calc(s) to '{}'{}".format(linked, recipe_name, note))
        if not linked:
            messagebox.showinfo("Set parent",
                                "Nothing linked — no selected calc had a matching "
                                "parent of that recipe in its molecule.")

    def _clear_parent(self, calcs):
        n = 0
        with self._step("clearing the parent of {}".format(self._name_of(calcs))):
            for c in calcs:
                if not (c.parent_id or c.geometry_source.startswith("parent:")):
                    continue
                c.parent_id = None
                if c.geometry_source.startswith("parent:"):
                    c.geometry_source = "initial"
                if not c.job_id:
                    c.exported = False
                n += 1
        if n:
            self.app.mark_dirty()
            self.refresh()
            self._log("Cleared parent of {} calc(s)".format(n))

    def _calc_file(self, calc, name):
        """Absolute path to <rundir>/<name> if it exists, else None."""
        if not calc.rundir:
            return None
        p = os.path.join(self.app.project.root(), calc.rundir, name)
        return p if os.path.isfile(p) else None

    def _open_3d(self, path, slot="viewer_3d_path"):
        from orca_workbench.ui.molecules_tab import open_xyz_3d
        open_xyz_3d(self, self.app, path, slot=slot)

    def _open_current_geometry(self, calc):
        """Extract the LAST frame of a (running) OPT's _trj.xyz to a temp file
        and open it — the job's current geometry, mid-optimisation."""
        trj = self._calc_file(calc, calc.molecule_filename + "_trj.xyz")
        if not trj:
            return
        try:
            import tempfile
            from orca_workbench.core import coords as coords_mod
            frames = coords_mod._read_xyz_frames(trj)
            if not frames:
                raise ValueError("no frames in {}".format(trj))
            atoms, _meta = frames[-1]
            tdir = tempfile.mkdtemp(prefix="orca_wb_current_")
            cur = os.path.join(tdir, "current_step_{:03d}.xyz".format(len(frames)))
            coords_mod.write_xyz(cur, atoms, {"name": calc.molecule_filename,
                                              "comment": "opt step {} (mid-run)".format(
                                                  len(frames))})
        except Exception as e:
            messagebox.showwarning("Current geometry", str(e))
            return
        self._open_3d(cur)

    def _geometry_file(self, calc):
        # type: (PlannedCalc) -> Optional[str]
        """The molecule's own .xyz, whose atom numbers the constraints refer to."""
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        if mol is None or not mol.xyz_path:
            return None
        return os.path.join(self.app.project.root(), mol.xyz_path)

    def _edit_geom_specs(self, calcs):
        # type: (list) -> None
        """Edit the constraints / relaxed scans of one calculation or of several at once
        (they go into the %geom block of the input when it is built)."""
        from orca_workbench.ui.geomspec_dialog import GeomSpecDialog
        optimisations = [c for c in calcs if self._is_opt(c)]
        if optimisations:
            calcs = optimisations
        elif calcs and not messagebox.askyesno(
                "Not an optimization",
                "Constraints and relaxed scans only take effect during a geometry "
                "optimization (`! Opt`), but {} {} no optimization. Set them anyway?".format(
                    self._name_of(calcs), "is" if len(calcs) == 1 else "are")):
            return
        targets, paths, without = [], [], []
        for c in calcs:
            path, atoms = self._geometry_file(c), None
            try:
                atoms = coords_mod.read_xyz(path)[0] if path else None
            except Exception:
                pass
            if atoms:
                targets.append((c, atoms))
                paths.append(path)
            else:
                without.append(c.molecule_filename)
        if without:
            self.app.set_status("Without a geometry there are no atom numbers: {} left out. "
                                "Generate the XYZ on the Molecules tab first.".format(
                                    ", ".join(sorted(set(without))[:5])))
        if not targets:
            return
        calcs = [c for c, _atoms in targets]
        # One row per calculation; its molecule is enough as a name if that is unique.
        mols = [c.molecule_filename for c in calcs]
        names = [c.molecule_filename if mols.count(c.molecule_filename) == 1 else
                 "{}  {}  {}".format(c.molecule_filename, c.recipe_name, c.category) for c in calcs]

        def _save(specs):
            with self._step("constraints of {}".format(self._name_of(calcs))):
                for c, spec in zip(calcs, specs):
                    if spec != c.geom_spec:
                        c.geom_spec = spec
                        if not c.job_id:
                            c.exported = False      # what was built no longer fits
            self.app.mark_dirty()
            self.refresh()
            self.app.set_status("Constraints of {} saved: {}.".format(
                self._name_of(calcs), self._constraints_text(calcs)))

        def _define(which, on_spec):
            from orca_workbench.ui.molecules_tab import define_geom_in_molom
            define_geom_in_molom(self, self.app, paths[which], on_spec)

        # The button is offered only when the configured 3D EDITOR is MoloM.
        # Anything else would be handed a question it cannot answer, and the
        # user would be left waiting for a reply that is never coming.
        editor = (extprog_mod.program_path("editor_3d_path")
                  or extprog_mod.program_path("viewer_3d_path"))
        GeomSpecDialog(self, [(name, atoms, c.geom_spec)
                              for name, (c, atoms) in zip(names, targets)], _save,
                       title="Geometry constraints / scan for {}".format(self._name_of(calcs)),
                       view_xyz=lambda which: self._open_3d(paths[which]),
                       define_in_molom=_define if molom_link.looks_like_molom(editor) else None)

    def _plot_scan(self, calc):
        """Plot the relaxed-scan energy profile from a finished OPT+Scan calc's .out."""
        from orca_workbench.ui.plot_window import open_scan_plot
        op = self._out_path(calc)
        txt = ""
        if op and os.path.isfile(op):
            try:
                with open(op, "r", encoding="utf-8", errors="replace") as f:
                    txt = f.read()
            except IOError:
                pass
        open_scan_plot(self, self._short(calc), txt, xlabel=self._scan_xlabel(calc),
                       history=getattr(calc, "restarts", None))

    @staticmethod
    def _scan_xlabel(calc):
        # The FIRST scan names the plot's x axis: with several, ORCA's
        # surface table puts the outer loop first and that is this one.
        scans = geomspec_mod.scans_of(getattr(calc, "geom_spec", None))
        s = scans[0] if scans else None
        if s:
            atoms = "-".join(str(a) for a in (s.get("atoms") or []))
            unit = {"B": "Å", "A": "°", "D": "°"}.get(s.get("type"), "")
            name = {"B": "bond", "A": "angle", "D": "dihedral"}.get(s.get("type"), "coordinate")
            return "{} {} ({})".format(name, atoms, unit)
        return "scan coordinate"

    # ---- post-hoc density / MO cubes (orca_plot on a finished .gbw) -----------
    def _generate_cube(self, calc):
        """Run orca_plot on a finished calc's .gbw to write a Gaussian cube (total
        electron density / spin density / one molecular orbital) and open it in the
        external 3D viewer. orca_plot is a light post-processor — no sbatch; it runs
        directly (on the cluster inside the same module env the SLURM jobs use)."""
        gbw = self._calc_file(calc, calc.molecule_filename + ".gbw")
        if not gbw:
            messagebox.showinfo(
                "No wavefunction file",
                "This calculation has no {}.gbw in its run dir, so there's nothing "
                "to plot. Re-run it, or pick a job type that writes a .gbw.".format(
                    calc.molecule_filename))
            return
        kind = _ask_choice(
            self, "Generate cube",
            "What to plot from {}.gbw:".format(calc.molecule_filename),
            ["Electron density (total)", "Spin density (open-shell)",
             "Molecular orbital..."])
        if not kind:
            return
        if kind.startswith("Electron"):
            stdin = orca_plot_mod.plot_stdin("density")
        elif kind.startswith("Spin"):
            stdin = orca_plot_mod.plot_stdin("spin")
        else:
            idx = simpledialog.askinteger(
                "Molecular orbital",
                "Orbital index (0-based). The HOMO is the highest occupied MO — for "
                "a closed-shell molecule with N electrons that's index N/2 - 1; the "
                "LUMO is the next one up.",
                parent=self, minvalue=0)
            if idx is None:
                return
            stdin = orca_plot_mod.plot_stdin("mo", mo_index=idx)
        rundir_abs = os.path.join(self.app.project.root(), calc.rundir)
        gbw_name = calc.molecule_filename + ".gbw"
        self._log("orca_plot: generating cube from {} ...".format(gbw_name))
        threading.Thread(target=self._run_cube_worker,
                         args=(rundir_abs, gbw_name, stdin), daemon=True).start()

    def _run_cube_worker(self, rundir_abs, gbw_name, stdin):
        try:
            cube, err = self._run_orca_plot(rundir_abs, gbw_name, stdin)
        except Exception as e:   # surface, don't crash the worker thread
            cube, err = None, "{}: {}".format(type(e).__name__, e)
        self.after(0, lambda: self._cube_done(rundir_abs, cube, err))

    def _orca_aux_command(self, tool, tool_args, rundir_abs):
        """Build (args, run_kwargs, error) to launch an ORCA aux tool (orca_plot /
        orca_2mkl) in `rundir_abs`. On the cluster, wrap it in a login shell that
        loads the SAME `module load` lines the SLURM template uses, so the shared
        ORCA libraries resolve exactly as in a real job. Locally, use the tool that
        sits beside the configured ORCA executable. On failure, args/kwargs are None
        and error is a message."""
        if self._local_mode:
            orca = config_mod.get("orca_path", "")
            if not orca:
                return None, None, ("No local ORCA executable is configured, so {} "
                                    "can't be located. Run a job locally once (it "
                                    "prompts for the ORCA path), then retry.".format(tool))
            exe = os.path.join(os.path.dirname(orca), tool)
            if os.name == "nt" and not exe.lower().endswith(".exe"):
                exe += ".exe"
            if not os.path.isfile(exe):
                return None, None, "{} not found next to the ORCA executable:\n{}".format(tool, exe)
            return [exe] + list(tool_args), dict(cwd=rundir_abs, **procs.hidden()), None
        import shlex
        template = slurm_mod.load_template()
        modules = "\n".join(ln for ln in template.splitlines()
                            if ln.strip().startswith("module load"))
        inner = " ".join([tool] + [shlex.quote(a) for a in tool_args])
        script = "{}\ncd {} && {}".format(modules, shlex.quote(rundir_abs), inner)
        return ["bash", "-lc", script], {}, None

    def _run_orca_plot(self, rundir_abs, gbw_name, stdin):
        """Run orca_plot in `rundir_abs`, feeding `stdin` to its wizard. Returns
        (cube_basename, error_text)."""
        args, kw, err = self._orca_aux_command("orca_plot", [gbw_name, "-i"], rundir_abs)
        if err:
            return None, err
        # Bound the run: if the wizard ever desyncs (a future ORCA adds a prompt),
        # it loops forever on EOF printing "Invalid input" — the timeout kills it.
        try:
            proc = subprocess.run(
                args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                universal_newlines=True, timeout=180, **kw)
        except subprocess.TimeoutExpired as e:
            tail = "\n".join((e.output or "").splitlines()[-10:])
            return None, ("orca_plot timed out (180 s) — likely a menu mismatch with "
                          "this ORCA version. Last output:\n{}".format(tail))
        out = proc.stdout or ""
        cube = orca_plot_mod.parse_output_cube(out)
        if cube:
            return cube, None
        tail = "\n".join(out.splitlines()[-10:]) or "(no output)"
        return None, "orca_plot exited {} and wrote no .cube. Last output:\n{}".format(
            proc.returncode, tail)

    # ---- Molden / Multiwfn hand-off (orca_2mkl on a finished .gbw) ------------
    def _export_molden(self, calc):
        """Run orca_2mkl on a finished calc's .gbw to write a Molden-format file
        (<mol>.molden.input) for hand-off to Multiwfn (ELF/LOL/NCI/Fukui/charges) or
        molden. Like the cube path, orca_2mkl is a light converter — no sbatch."""
        gbw = self._calc_file(calc, calc.molecule_filename + ".gbw")
        if not gbw:
            messagebox.showinfo(
                "No wavefunction file",
                "This calculation has no {}.gbw in its run dir, so there's nothing to "
                "convert.".format(calc.molecule_filename))
            return
        rundir_abs = os.path.join(self.app.project.root(), calc.rundir)
        base = calc.molecule_filename
        self._log("orca_2mkl: writing {}.molden.input ...".format(base))
        threading.Thread(target=self._run_molden_worker,
                         args=(rundir_abs, base), daemon=True).start()

    def _run_molden_worker(self, rundir_abs, base):
        path, err = None, None
        try:
            args, kw, err = self._orca_aux_command("orca_2mkl", [base, "-molden"], rundir_abs)
            if not err:
                proc = subprocess.run(
                    args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    universal_newlines=True, timeout=120, **kw)
                molden = os.path.join(rundir_abs, base + ".molden.input")
                if os.path.isfile(molden):
                    path = molden
                else:
                    tail = "\n".join((proc.stdout or "").splitlines()[-10:])
                    err = "orca_2mkl wrote no .molden.input. Last output:\n{}".format(tail)
        except Exception as e:
            err = "{}: {}".format(type(e).__name__, e)
        self.after(0, lambda: self._molden_done(path, err))

    def _molden_done(self, path, err):
        if err:
            self._log("orca_2mkl failed: {}".format(err.splitlines()[0]))
            messagebox.showerror("orca_2mkl", err)
            return
        self._log("orca_2mkl wrote {}".format(os.path.basename(path)))
        messagebox.showinfo(
            "Molden file written",
            "Wrote:\n{}\n\nLoad it into Multiwfn (ELF / LOL / NCI / Fukui / charges / "
            "bond orders) or open it in molden.".format(path))

    def _cube_done(self, rundir_abs, cube, err):
        if err:
            self._log("orca_plot failed: {}".format(err.splitlines()[0]))
            messagebox.showerror("orca_plot", err)
            return
        path = os.path.join(rundir_abs, cube)
        self._log("orca_plot wrote {}".format(cube))
        self._open_3d(path)

    # Calc types whose richer content (vibrational modes) lives in the ORCA .out,
    # which Avogadro/molden read and animate — a bare .xyz can't show it. (Density/
    # MO visualisation needs explicit print keywords or a .gbw, so those aren't a
    # blanket rule here; FREQ is the always-correct case.)
    _OUT_VIEWER_CALCTYPES = {"FREQ"}

    def viewer_file_for_calc(self, calc):
        """Best file to open in a 3D molecular viewer for a finished calc. For a
        FREQ job that's the ORCA .out — Avogadro (and molden) animate the normal
        modes from it, which a bare .xyz can't. For everything else it's the
        geometry: the optimised <mol>.xyz in the run dir, then the .out, then the
        molecule's input .xyz. Returns an absolute path or None."""
        recipe = self.app.get_recipe(calc.recipe_name)
        ctype = (recipe.calctype if recipe else "").upper()
        if ctype in self._OUT_VIEWER_CALCTYPES:
            out = self._out_path(calc)
            if out and os.path.isfile(out):
                return out
        geom = self._calc_file(calc, calc.molecule_filename + ".xyz")
        if geom:
            return geom
        out = self._out_path(calc)
        if out and os.path.isfile(out):
            return out
        mol = self.app.project.molecule_by_filename(calc.molecule_filename)
        if mol and mol.xyz_path:
            root = self.app.project.root()
            p = mol.xyz_path if os.path.isabs(mol.xyz_path) else os.path.join(root, mol.xyz_path)
            if os.path.isfile(p):
                return p
        return None

    def _is_finished_type(self, calc, calctype):
        recipe = self.app.get_recipe(calc.recipe_name)
        if not recipe or recipe.calctype.upper() != calctype:
            return False
        return self._own_state(calc)[2]  # done

    # ---------------------------------------------------------- failure report

    def _failed_calcs(self, calcs):
        """Submitted calcs that stopped without finishing: "error in output" or
        interrupted. Not queued/running ones, not finished ones."""
        out = []
        for c in calcs:
            if c is None or not c.job_id:
                continue
            _label, tag, done, active = self._own_state(c)
            if tag in ("error", "interrupted") and not done and not active:
                out.append(c)
        return out

    def on_status_report(self):
        """Every calc in one report: an overview line each, and the full
        failure-report section for each submitted calc that has not finished
        (queued, running, interrupted, error). Changes nothing."""
        calcs = list(self.app.project.planned_calcs)
        if not calcs:
            self.app.set_status("No calculations in this project yet.")
            return
        if not self._status_known:
            self.on_refresh_status()      # states from squeue, not from the last save
        details = [bool(c.job_id) and not self._own_state(c)[2] for c in calcs]
        self._show_report(calcs, details, "status report", "status_report")

    def _failure_report(self, calcs):
        """Collect everything on record about `calcs` (core/failure_report.py)
        and show it in a window with Save as... / Copy. Changes nothing."""
        self._show_report(calcs, [True] * len(calcs), "failure report", "failure_report")

    # ---- Restart from the .out (core/restart.py) ------------------------------
    def _restart_plan(self, calc):
        """How `calc` would restart, from its .out. The plan carries the calc's
        geometry spec with every value worked out (`resolved`), because the
        restart changes the geometry those values were measured on."""
        if self._own_state(calc)[3]:
            return restart_mod.Plan("skip", [], reason="the job is still queued or running "
                                                       "(press Refresh if it is not)")
        src = calc.geometry_source or ""
        if src.startswith("parent:"):
            parent = self.app.project.calc_by_id(src[len("parent:"):])
            if parent is not None and not self._own_state(parent)[2]:
                # Its .xyz would be a half-optimised geometry (or none at all).
                return restart_mod.Plan(
                    "skip", [], reason="it starts from the geometry of {}, which has "
                                       "not finished: restart that one first, and this "
                                       "one once it is done".format(self._short(parent)))
        op = self._out_path(calc)
        if not op or not os.path.isfile(op):
            return restart_mod.Plan("skip", [], reason="no .out found")
        try:
            text = restart_mod.read_out(op)
        except (IOError, OSError) as e:
            return restart_mod.Plan("skip", [], reason="the .out cannot be read: {}".format(e))
        spec = getattr(calc, "geom_spec", None)
        resolved = None
        if not geomspec_mod.is_empty(spec):
            mol = self.app.project.molecule_by_filename(calc.molecule_filename)
            try:
                atoms = self._resolve_geometry(calc, mol)
            except Exception:
                atoms = None
            try:
                resolved = geomspec_mod._resolve(spec, atoms)
            except ValueError as e:
                return restart_mod.Plan(
                    "skip", [], reason="its scan/constraint values cannot be worked out "
                                       "without its starting geometry: {}".format(e))
        plan = restart_mod.plan_restart(text, resolved)
        plan.resolved = resolved
        return plan

    def _restart_from_out(self, calcs):
        """Restart stopped calcs from what their .out holds: an optimisation from
        its last geometry, a scan from where it stopped, anything else from the
        beginning. Shows the plan first, then records the restart on each calc
        and builds it. Submitting stays a separate click."""
        from orca_workbench.ui.text_report import ask_with_text
        root = self.app.project.root()
        plans = []
        pd = ProgressDialog(self, "Restart from the .out", total=len(calcs))
        try:
            for c in calcs:
                pd.step("Reading the .out of {}".format(self._short(c)))
                if pd.cancelled:
                    return
                plans.append((c, self._restart_plan(c)))
        finally:
            pd.close()
        go = [(c, p) for c, p in plans if p.kind != "skip"]
        lines = []
        for c, p in plans:
            lines.append("{}  (job {})".format(self._short(c), c.job_id or "-"))
            if p.kind == "skip":
                lines.append("    NOT restarted: " + p.reason)
            else:
                lines.extend("    " + ln for ln in p.lines)
            lines.append("")
        if not go:
            ask_with_text(self, "Restart from the .out",
                          "None of these can be restarted from its .out:",
                          "\n".join(lines), ok_label="OK")
            return
        intro = ("{} of {} calc(s) can restart as below. The old .out stays where it is. "
                 "Each calc is then rebuilt; press Submit to send it.".format(
                     len(go), len(plans)))
        if not ask_with_text(self, "Restart from the .out", intro, "\n".join(lines),
                             ok_label="Restart {}".format(len(go))):
            return
        stamp = time.strftime("%Y-%m-%d %H:%M")
        for c, p in go:
            history = list(getattr(c, "restarts", None) or [])
            entry = {"when": stamp, "job_id": c.job_id, "kind": p.kind,
                     "summary": "; ".join(p.lines),
                     "geometry_source": c.geometry_source, "geom_spec": c.geom_spec,
                     "kept_points": [[v, e] for v, e in p.kept]}
            if p.atoms:
                rel = "{}/{}.restart{}.xyz".format(c.rundir, c.molecule_filename,
                                                   len(history) + 1)
                coords_mod.write_xyz(os.path.join(root, rel), p.atoms,
                                     metadata={"restart_of_job": c.job_id})
                c.geometry_source = "file:" + rel
                self._log("Restart geometry of {} -> {}".format(self._short(c), rel))
            if p.kind == "scan":
                c.geom_spec = {"constraints": p.constraints, "scans": p.scans}
            elif getattr(p, "resolved", None) is not None:
                c.geom_spec = p.resolved
            c.restarts = history + [entry]
            # The old job is history now. Unbuilt until the rebuild below
            # succeeds, so Submit can never send the old input instead.
            c.job_id = None
            c.exported = False
        self.app.mark_dirty()
        self.app.history.note("{} set up for a restart, which cannot be undone.".format(
            "1 calculation was" if len(go) == 1 else "{} calculations were".format(len(go))))
        built = self._build_calcs([c for c, _ in go])
        for c, p in go:
            self._log("RESTART {}: {}".format(self._short(c), "; ".join(p.lines)))
        self.app.set_status("Restarted {} calc(s) from the .out; {} built. Press Submit to "
                            "send them.".format(len(go), built))

    def _show_report(self, calcs, details, title, save_prefix):
        import orca_workbench
        from orca_workbench.core import failure_report as fr_mod
        from orca_workbench.ui.text_report import TextReportWindow
        root = self.app.project.root()
        infos = []
        for c, detail in zip(calcs, details):
            if not detail:                # an overview line only: no file lookups
                infos.append(fr_mod.CalcInfo(self._short(c), c.job_id, self._own_state(c)[0],
                                             None, details=False))
                continue
            rundir_abs = os.path.normpath(os.path.join(root, c.rundir)) if c.rundir else None
            extra = []
            spec = getattr(c, "geom_spec", None)
            if spec:
                extra.append(("geometry spec", geomspec_mod.describe(spec)))
            if c.parent_id:
                extra.append(("parent", self._short(self.app.project.calc_by_id(c.parent_id))
                              or c.parent_id))
            for n, e in enumerate(getattr(c, "restarts", None) or [], 1):
                extra.append(("restart {}".format(n), "{}, from job {}: {}".format(
                    e.get("when", "?"), e.get("job_id") or "-", e.get("summary", ""))))
            infos.append(fr_mod.CalcInfo(
                self._short(c), c.job_id, self._own_state(c)[0], rundir_abs,
                molecule=c.molecule_filename,
                out_path=self._out_path(c),
                err_path=slurm_runtime.find_err_file(rundir_abs, c.molecule_filename,
                                                     c.job_id),
                inp_path=os.path.join(root, c.inp_path) if c.inp_path else None,
                extra=extra))
        n_detail = sum(1 for i in infos if i.details)
        pd = ProgressDialog(self, title.capitalize(), total=n_detail + 1)
        pd.step("Asking SLURM for the jobs' records (sacct)...")

        def progress(_i, label):
            pd.step("Reading {}".format(label))
            return pd.cancelled

        try:
            facts, records, problem = fr_mod.collect(infos, progress=progress)
            text = fr_mod.build_report(
                facts, records, problem, project_path=self.app.project.path,
                app_version=getattr(orca_workbench, "__version__", "?"), title=title)
        finally:
            pd.close()
        stamp = time.strftime("%Y%m%d-%H%M")
        note = "Read-only: nothing was changed."
        read = sum(1 for f in facts if f["calc"].details)
        if read < n_detail:
            note = "Stopped early: {} of {} calcs read.".format(read, n_detail)
        TextReportWindow(self, "{} - {} calc(s)".format(title.capitalize(), len(facts)), text,
                         save_dir=root, save_name="{}_{}.txt".format(save_prefix, stamp),
                         note=note)
        self._log("{}: {} calc(s), {} in detail.".format(title.capitalize(), len(facts), read))

    def _open_live(self, calc):
        op = self._out_path(calc)
        if op:
            LivePlotWindow(self, "{} (job {})".format(self._short(calc), calc.job_id), op,
                           app=self.app, trj_path=self._expected_trj(calc),
                           geom_path=self._expected_geom(calc))

    def _plot_scf_energies(self, calcs):
        # Grouped bar chart of final SCF energies for the finished calcs in the
        # selection (any calc type). Groups by molecule, colour-codes by calc type.
        entries = []
        for c in calcs:
            text = self._read_out(c)
            if not text:
                continue
            hits = orca_parser._FINAL_E.findall(text)
            if not hits:
                continue
            mol = self.app.project.molecule_by_filename(c.molecule_filename)
            entries.append({
                "molecule": c.molecule_filename,
                "name": (mol.name if mol else c.molecule_filename),
                "smiles": mol.smiles if mol else None,
                "calctype": self._calctype_of(c),
                "energy": float(hits[-1]),
            })
        if not entries:
            messagebox.showinfo(
                "No SCF energies",
                "None of the selected calculations has a FINAL SINGLE POINT ENERGY in "
                "its output.")
            return
        from orca_workbench.ui.spectra import SCFEnergyBarWindow
        mols = {e["molecule"] for e in entries}
        title = (entries[0]["molecule"] if len(mols) == 1
                 else "{} molecules".format(len(mols)))
        SCFEnergyBarWindow(self, title, entries)

    def _plot_ir(self, calcs):
        # Accepts one or more finished FREQ calcs; stacks them as colour-matched
        # traces in a single IR window.
        entries = []
        for c in calcs:
            text = self._read_out(c)
            if text is None:
                continue
            ir = orca_parser.parse_ir(text)
            if not ir:
                continue
            mol = self.app.project.molecule_by_filename(c.molecule_filename)
            entries.append({
                "name": "{} / {}".format(c.molecule_filename, c.recipe_name),
                "smiles": mol.smiles if mol else None,
                "centers": [row["freq_cm"] for row in ir],
                "intensities": [row["intensity_km_mol"] for row in ir],
                "freqs": orca_parser.parse_frequencies(text),
            })
        if not entries:
            messagebox.showinfo("No IR data",
                                "No IR spectrum found in the selected calculation(s) — are they Freq runs?")
            return
        from orca_workbench.ui.spectra import IRSpectrumWindow
        title = (entries[0]["name"].split(" / ")[0] if len(entries) == 1
                 else "{} molecules".format(len(entries)))
        IRSpectrumWindow(self, title, entries)

    def _plot_uvvis(self, calcs):
        # One or more finished TD-DFT calcs; stacks them as colour-matched traces.
        entries = []
        for c in calcs:
            text = self._read_out(c)
            if text is None:
                continue
            states = orca_parser.parse_absorption_spectrum(text)
            if not states:
                continue
            mol = self.app.project.molecule_by_filename(c.molecule_filename)
            entries.append({
                "name": "{} / {}".format(c.molecule_filename, c.recipe_name),
                "smiles": mol.smiles if mol else None,
                "states": states,
            })
        if not entries:
            messagebox.showinfo("No UV-Vis data",
                                "No TD-DFT absorption spectrum found in the selected calculation(s) "
                                "— are they TD-DFT runs (a %tddft block)?")
            return
        from orca_workbench.ui.spectra import UVVisSpectrumWindow
        title = (entries[0]["name"].split(" / ")[0] if len(entries) == 1
                 else "{} molecules".format(len(entries)))
        UVVisSpectrumWindow(self, title, entries)

    def _epr_entries(self, calcs):
        """[{name, smiles, epr}] for the finished EPR calcs that parsed a g-tensor."""
        entries = []
        for c in calcs:
            text = self._read_out(c)
            epr = orca_parser.parse_epr(text) if text else None
            if not epr or not (epr.get("g_tensor") or {}).get("g_iso"):
                continue
            mol = self.app.project.molecule_by_filename(c.molecule_filename)
            entries.append({
                "name": "{} / {}".format(c.molecule_filename, c.recipe_name),
                "smiles": mol.smiles if mol else None,
                "epr": epr,
            })
        return entries

    def _plot_epr(self, calcs):
        # One or more finished EPR calcs, stacked as colour-matched traces.
        entries = self._epr_entries(calcs)
        if not entries:
            messagebox.showinfo(
                "No EPR data",
                "No EPR g-tensor found in the selected calculation(s) — are they %eprnmr "
                "runs on open-shell (radical) species?")
            return
        from orca_workbench.ui.spectra import EPRSpectrumWindow
        title = (entries[0]["name"].split(" / ")[0] if len(entries) == 1
                 else "{} molecules".format(len(entries)))
        EPRSpectrumWindow(self, title, entries)

    def _plot_endor(self, calcs):
        # ENDOR from the SAME hyperfine data (no new calc); needs resolvable couplings.
        entries = [e for e in self._epr_entries(calcs)
                   if any(abs(h.get("A_iso") or 0.0) > 1.0
                          for h in (e["epr"].get("hyperfine") or []))]
        if not entries:
            messagebox.showinfo(
                "No ENDOR data",
                "No resolvable hyperfine couplings in the selected calculation(s). ENDOR "
                "needs computed A-tensors — use the B3LYP EPR recipe (a minimal basis like "
                "STO-3G gives ~0 hyperfine).")
            return
        from orca_workbench.ui.spectra import ENDORSpectrumWindow
        title = (entries[0]["name"].split(" / ")[0] if len(entries) == 1
                 else "{} molecules".format(len(entries)))
        ENDORSpectrumWindow(self, title, entries)

    def _plot_nmr(self, calcs):
        from orca_workbench.ui.spectra import NMROptionsDialog, NMRSpectrumWindow
        # Gather shieldings per calc, and the set of available elements.
        per_calc = []
        elements = []
        for c in calcs:
            text = self._read_out(c)
            if text is None:
                continue
            sh = orca_parser.parse_nmr_shieldings(text)
            if not sh:
                continue
            mol = self.app.project.molecule_by_filename(c.molecule_filename)
            per_calc.append({"calc": c, "mol": mol, "shieldings": sh})
            for row in sh:
                if row["element"] not in elements:
                    elements.append(row["element"])
        if not per_calc:
            messagebox.showinfo("No NMR data",
                                "No chemical shieldings found in the selected calculations.")
            return
        dlg = NMROptionsDialog(self, elements)
        if not dlg.result:
            return
        element, nucleus_label, reference = dlg.result
        entries = []
        for pc in per_calc:
            sig = [row["isotropic_ppm"] for row in pc["shieldings"] if row["element"] == element]
            if not sig:
                continue
            mol = pc["mol"]
            entries.append({
                "name": "{} / {}".format(pc["calc"].molecule_filename, pc["calc"].recipe_name),
                "smiles": mol.smiles if mol else None,
                "shieldings": sig,
            })
        if not entries:
            messagebox.showinfo("No data for nucleus",
                                "None of the selected calculations has {} shieldings.".format(nucleus_label))
            return
        NMRSpectrumWindow(self, entries, nucleus_label, reference)

    def _read_out(self, calc):
        op = self._out_path(calc)
        if not op or not os.path.isfile(op):
            return None
        try:
            with open(op, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except IOError:
            return None

    # --------------------------------------------------------------- misc

    def _selected_or_all(self):
        sel = list(self.tree.selection())
        if sel:
            out = [self.app.project.calc_by_id(i) for i in sel]
            return [c for c in out if c is not None]
        return list(self.app.project.planned_calcs)

    def on_open_folder(self):
        root = self.app.project.root()
        if not os.path.isdir(root):
            messagebox.showerror("No folder", "Project root does not exist: " + root)
            return
        try:
            if platform.system() == "Windows":
                os.startfile(root)  # type: ignore[attr-defined]
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", root])
            else:
                subprocess.Popen(["xdg-open", root])
        except Exception as e:
            messagebox.showerror("Open failed", str(e))

    def _select_all(self, _event=None):
        items = self.tree.get_children("")
        if items:
            self.tree.selection_set(items)
        return "break"

    def _note_template_fixes(self):
        """A user's own saved submit script that lacks fixes of the packaged one:
        say so in the log at every build, and once per session in a window. The
        saved script is never changed by the app."""
        missing = slurm_mod.override_missing_fixes()
        if not missing:
            return
        self._log("NOTE your own SLURM submit script (Settings > SLURM submit script) "
                  "lacks {} fix(es) of the packaged one:".format(len(missing)))
        for why in missing:
            self._log("  - " + why)
        if getattr(self, "_warned_template_fixes", False):
            return
        self._warned_template_fixes = True
        messagebox.showwarning(
            "Your submit script is missing fixes",
            "Jobs are built from your own SLURM submit script (Settings > SLURM submit "
            "script), saved from an older version. It lacks:\n\n{}\n\nThe jobs still "
            "build. To get the fixes, open Settings > SLURM submit script, press "
            "'Reset to packaged default' and put your own changes (partition, --mem, ...) "
            "back in.".format("\n\n".join("- " + w for w in missing)),
            parent=self)

    def _log(self, msg):
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, msg + "\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def _log_clear(self):
        self.log.configure(state=tk.NORMAL)
        self.log.delete("1.0", tk.END)
        self.log.configure(state=tk.DISABLED)


def _ask_choice(parent, title, prompt, choices):
    # type: (tk.Widget, str, str, list) -> Optional[str]
    """Small modal dialog with a single combobox + OK/Cancel."""
    top = tk.Toplevel(parent)
    top.title(title)
    ttk.Label(top, text=prompt).pack(padx=12, pady=(12, 4))
    var = tk.StringVar(value=choices[0] if choices else "")
    cb = ttk.Combobox(top, textvariable=var, values=choices, state="readonly", width=40)
    cb.pack(padx=12, pady=4)
    result = {"value": None}

    def ok():
        result["value"] = var.get()
        top.destroy()

    def cancel():
        top.destroy()

    btns = ttk.Frame(top)
    btns.pack(pady=8)
    ttk.Button(btns, text="OK", command=ok).pack(side=tk.LEFT, padx=4)
    ttk.Button(btns, text="Cancel", command=cancel).pack(side=tk.LEFT, padx=4)
    make_modal(top, parent)
    top.wait_window()
    return result["value"]


class _ChooseOneDialog(tk.Toplevel):
    """Pick one item from a labelled list. `items` is a list of (label, value);
    self.result is the chosen value, or None if cancelled."""

    def __init__(self, parent, title, prompt, items, ok_label="OK"):
        super().__init__(parent)
        self.result = None
        self._values = [v for _lbl, v in items]
        self.title(title)
        ttk.Label(self, text=prompt, justify=tk.LEFT).pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(12, 6))
        frame = ttk.Frame(self)
        frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12)
        self.lb = tk.Listbox(frame, height=min(14, max(3, len(items))), width=56)
        for lbl, _v in items:
            self.lb.insert(tk.END, lbl)
        sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.lb.yview)
        self.lb.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.lb.selection_set(0)
        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text=ok_label, command=self._ok).pack(side=tk.RIGHT, padx=4)
        self.lb.bind("<Double-Button-1>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self._cancel())
        make_modal(self, parent)
        self.wait_window()

    def _ok(self):
        sel = self.lb.curselection()
        if not sel:
            return
        self.result = self._values[sel[0]]
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()
