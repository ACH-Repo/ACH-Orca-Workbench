"""Dialog to edit geometry constraints + relaxed surface scans for OPT jobs.

Edits core.geomspec spec dicts: freeze bonds/angles/dihedrals/Cartesian positions
(optionally at a value) and/or relaxed scans of a coordinate over a range. Shows
the molecule's atom list for reference (ORCA indices are 0-based). Used by the
Calculations tab, for one calculation or several at once, and by the Workflow
Optimize node.

With several calculations the atoms are the same for all. A value is either the
same for all or one per calculation, in a small table below the constraints.
"""

import re
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from orca_workbench.core import geomspec as G
from orca_workbench.core.molom_link import SEND_BUTTON_LABEL
from orca_workbench.ui.modal import ScrollArea, make_modal
from orca_workbench.ui.notice import COLOURS
from orca_workbench.ui.tooltip import tip

# combobox display -> coordinate-type letter
_TYPE_CHOICES = ["B: bond (2 atoms)", "A: angle (3)", "D: dihedral (4)", "C: cartesian (1)"]
_SCAN_CHOICES = ["B: bond", "A: angle", "D: dihedral"]


def _letter(choice):
    return (choice or "B")[0]


def _choice_for(letter):
    for c in _TYPE_CHOICES:
        if c[0] == letter:
            return c
    return _TYPE_CHOICES[0]


def _scan_choice_for(letter):
    for c in _SCAN_CHOICES:
        if c[0] == letter:
            return c
    return _SCAN_CHOICES[0]


def _parse_atoms(text):
    return [int(x) for x in re.split(r"[,\s]+", (text or "").strip()) if x != ""]


def _atoms_or_none(text):
    """The atom numbers while they are being typed; None if that is not numbers."""
    try:
        return _parse_atoms(text) or None
    except ValueError:
        return None


def _value(text):
    """A number if it is one (also with a decimal comma, as Excel copies it), else the
    formula as it was typed."""
    text = (text or "").strip()
    if re.match(r"^[+-]?\d*,\d+$", text):
        text = text.replace(",", ".")
    return float(text) if _isnum(text) else text


class GeomSpecDialog(tk.Toplevel):
    """`targets`: [(name, atoms, spec), ...], one for each calculation. on_save gets
    the list of their new specs. view_xyz(i) shows the geometry of target i;
    define_in_molom(i, on_spec) asks MoloM for a spec for it."""

    def __init__(self, parent, targets, on_save,
                 title="Geometry constraints / scan", view_xyz=None,
                 define_in_molom=None):
        # type: (tk.Misc, list, callable, str, callable, callable) -> None
        super().__init__(parent)
        self.title(title)
        self._targets = [(name, atoms or [], spec) for name, atoms, spec in targets]
        self._many = len(self._targets) > 1
        self._shown = 0             # whose atoms are listed
        self._on_save = on_save
        self._view_xyz = view_xyz   # optional: opens the reference geometry in 3D
        # Optional: launches MoloM with a request and calls back with the spec
        # it sends. Offered only when the configured 3D editor IS MoloM - see
        # core.molom_link.looks_like_molom.
        self._define_in_molom = define_in_molom
        self._rows = []             # the constraints, see _add_row
        self._waiting = None        # a pending redraw of the table of values

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Save for all {}".format(len(self._targets)) if self._many else
                   "Save", command=self._save).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Clear all", command=self._clear_all).pack(side=tk.LEFT)
        ttk.Label(btns, text="Enter goes to the next field, Ctrl+Enter saves.",
                  style="Muted.TLabel").pack(side=tk.LEFT, padx=8)

        area = ScrollArea(self)      # so that Save stays in reach with many rows
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._area, self._body = area, area.inner
        ttk.Label(self._body, text=(
            "Hold bonds, angles, dihedrals or atoms during the optimisation, or scan them over "
            "a range. Atom numbers start at 0. An empty value keeps what the starting geometry "
            "has.\n"
            "A value is a number or a formula with current, B(i,j), A(i,j,k) and D(i,j,k,l), "
            "which are measured in the starting geometry, e.g. current + 1.5."),
            justify=tk.LEFT, wraplength=640, style="Muted.TLabel").pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(12, 6))
        self._build_atom_reference()
        self._build_constraints()
        self._build_scan()

        self._load([t[2] for t in self._targets])
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Control-Return>", lambda e: (self._save(), "break")[1])
        make_modal(self, parent)

    def _launch_molom(self):
        """Hand the question to MoloM and load whatever it sends back.

        The reply REPLACES what is in the dialog rather than merging with it:
        MoloM was shown this same spec and the user has been editing it
        there, so its answer is the newer one - and merging two lists of
        constraints on the same coordinates would produce a contradiction
        neither program asked for.
        """
        if self._define_in_molom is None:
            return

        def _loaded(spec):
            if not self.winfo_exists():
                return
            self._load([spec] * len(self._targets))

        self._define_in_molom(self._shown, _loaded)

    # ---- atom reference -------------------------------------------------

    def _build_atom_reference(self):
        frame = ttk.LabelFrame(self._body, text="Atoms (index : element  x  y  z)")
        frame.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        if self._many:
            pick = ttk.Frame(frame)
            pick.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(2, 0))
            ttk.Label(pick, text="Atoms of").pack(side=tk.LEFT)
            names = [t[0] for t in self._targets]
            cb = ttk.Combobox(pick, values=names, state="readonly", width=44)
            cb.current(0)
            cb.pack(side=tk.LEFT, padx=6)
            cb.bind("<<ComboboxSelected>>", lambda e: self._show_atoms(cb.current()))
        if self._view_xyz is not None:
            bar = ttk.Frame(frame)
            bar.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(2, 0))
            ttk.Button(bar, text="View geometry (3D)...",
                       command=lambda: self._view_xyz(self._shown)).pack(side=tk.LEFT)
            ttk.Label(bar, text="to read off the atom numbers",
                      style="Muted.TLabel").pack(side=tk.LEFT, padx=6)
        if self._define_in_molom is not None:
            bar2 = ttk.Frame(frame)
            bar2.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(2, 0))
            ttk.Button(bar2, text="Define in MoloM...",
                       command=self._launch_molom).pack(side=tk.LEFT)
            ttk.Label(bar2, text="pick the atoms there and press '{}' - this "
                      "dialog fills in".format(SEND_BUTTON_LABEL),
                      style="Muted.TLabel").pack(side=tk.LEFT, padx=6)
        cols = ("idx", "el", "x", "y", "z")
        tv = self._atom_list = ttk.Treeview(
            frame, columns=cols, show="headings",
            height=min(6, max(3, len(self._targets[0][1]))))
        for c, w in (("idx", 50), ("el", 50), ("x", 90), ("y", 90), ("z", 90)):
            tv.heading(c, text=c)
            tv.column(c, width=w, anchor=tk.W)
        sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, pady=4)
        self._show_atoms(0)

    def _show_atoms(self, which):
        self._shown = which
        self._atom_list.delete(*self._atom_list.get_children(""))
        for i, a in enumerate(self._targets[which][1]):
            self._atom_list.insert("", tk.END, values=(i, a[0]) + tuple(
                "%.4f" % v for v in a[1:4]))

    # ---- constraints ----------------------------------------------------

    def _build_constraints(self):
        outer = ttk.LabelFrame(self._body, text="Constraints (freeze coordinates)")
        outer.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        self._cons_frame = ttk.Frame(outer)
        self._cons_frame.pack(side=tk.TOP, fill=tk.X, padx=4, pady=2)
        for col, text in enumerate(("type", "atoms (e.g. 0 1)", "value (optional)")):
            ttk.Label(self._cons_frame, text=text).grid(row=0, column=col, sticky=tk.W, padx=2)
        # Shown only while there are no constraint rows, so an empty spec doesn't
        # look like a stray (and inert) default bond constraint.
        self._cons_empty = ttk.Label(outer, text="No constraints yet. \"+ Add constraint\" freezes "
                                     "a bond, angle, dihedral or atom.", style="Muted.TLabel")
        self._cons_empty.pack(side=tk.TOP, anchor=tk.W, padx=6, pady=(0, 2))
        bar = ttk.Frame(outer)
        bar.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(2, 4))
        ttk.Button(bar, text="+ Add constraint", command=lambda: self._add_row(focus=True)).pack(
            side=tk.LEFT)
        b = ttk.Button(bar, text="Paste from an input", command=self._paste)
        b.pack(side=tk.LEFT, padx=6)
        tip(b, "Takes constraints and scans from a copied ORCA input, or from copied lines "
               "like { D 0 1 2 3 180 C } alone.")
        self._odd = tk.Label(outer, justify=tk.LEFT, anchor=tk.W, wraplength=620,
                             background=COLOURS["look"][0], foreground=COLOURS["look"][1])
        self._table = ttk.LabelFrame(outer, text="One value for each calculation")

    def _add_row(self, ctype="B", atoms="", value="", values=None, focus=False):
        """A constraint with one `value`, or with `values`, one for each calculation."""
        type_var = tk.StringVar(value=_choice_for(ctype))
        atoms_var = tk.StringVar(value=atoms)
        value_var = tk.StringVar(value="" if value is None else str(value))
        each = tk.BooleanVar(value=values is not None)
        rec = {"type_var": type_var, "atoms_var": atoms_var, "value_var": value_var,
               "each": each, "values": [tk.StringVar(value="" if v is None else str(v))
                                        for v in (values or [])]}
        f = self._cons_frame
        cb = ttk.Combobox(f, textvariable=type_var, values=_TYPE_CHOICES, state="readonly",
                          width=16)
        rec["atoms"] = ttk.Entry(f, textvariable=atoms_var, width=18)
        rec["value"] = ttk.Entry(f, textvariable=value_var, width=14)
        rec["widgets"] = [cb, rec["atoms"], rec["value"]]
        if self._many:
            box = ttk.Checkbutton(f, text="one each", variable=each,
                                  command=lambda: self._one_each(rec))
            tip(box, "A value of its own for each calculation, in the table below.")
            rec["widgets"].append(box)
        rec["widgets"].append(ttk.Button(f, text="X", width=3,
                                         command=lambda: self._del_row(rec)))
        self._rows.append(rec)
        for col, w in enumerate(rec["widgets"]):
            w.grid(row=len(self._rows) + 1000, column=col, sticky=tk.W, padx=2, pady=1)
        for e in (rec["atoms"], rec["value"]):
            e.bind("<Return>", lambda ev, r=rec: self._enter(ev, r))
        atoms_var.trace_add("write", lambda *_: self._atoms_typed(rec))
        type_var.trace_add("write", lambda *_: self._changed())
        self._changed()
        if focus:
            rec["atoms"].focus_set()
        return rec

    def _del_row(self, rec):
        for w in rec["widgets"]:
            w.destroy()
        self._rows = [r for r in self._rows if r is not rec]
        self._changed()

    def _atoms_typed(self, rec):
        """Two atoms are a bond, three an angle, four a dihedral."""
        kind = G.type_for(len(_atoms_or_none(rec["atoms_var"].get()) or ()))
        if kind and _letter(rec["type_var"].get()) != "C":
            rec["type_var"].set(_choice_for(kind))
        self._changed()

    def _enter(self, event, rec):
        """From the atoms to the value, from there to the next constraint."""
        if event.state & 4:             # Ctrl+Enter saves
            return None
        if event.widget is rec["atoms"] and rec["value"].instate(["!disabled"]):
            rec["value"].focus_set()
            return "break"
        i = self._rows.index(rec) + 1
        if i < len(self._rows):
            self._rows[i]["atoms"].focus_set()
        elif rec["atoms_var"].get().strip():
            self._add_row(focus=True)
        return "break"

    def _one_each(self, rec):
        """Start the column with the value the constraint has for all."""
        if rec["each"].get():
            while len(rec["values"]) < len(self._targets):
                rec["values"].append(tk.StringVar(value=rec["value_var"].get()))
        self._changed()
        self.update_idletasks()
        if rec["each"].get() and rec.get("entries"):
            self._area.see(self._table)         # below the edge on a small screen
            rec["entries"][0].focus_set()

    def _paste(self):
        try:
            spec = G.read_lines(self.clipboard_get())
        except tk.TclError:
            spec = None
        if spec is None:
            messagebox.showinfo("Paste from an input", "The copied text holds no constraints or "
                                "scans that can be read. Copy an ORCA input, its %geom block, or "
                                "lines like { D 0 1 2 3 180 C }.", parent=self)
            return
        for c in spec["constraints"]:
            for r in list(self._rows):
                if (_letter(r["type_var"].get()), _atoms_or_none(r["atoms_var"].get())) == (
                        c["type"], c["atoms"]) or not r["atoms_var"].get().strip():
                    self._del_row(r)
            self._add_row(c["type"], " ".join(str(a) for a in c["atoms"]), c.get("value"))
        for scan in G.scans_of(spec):
            self._load_scan(scan)

    # ---- one value for each calculation

    def _changed(self):
        if self._waiting is None:
            self._waiting = self.after_idle(self._draw_table)

    def _draw_table(self):
        self._waiting = None
        try:
            if self._rows:
                self._cons_empty.pack_forget()
            elif not self._cons_empty.winfo_manager():
                self._cons_empty.pack(side=tk.TOP, anchor=tk.W, padx=6, pady=(0, 2),
                                      after=self._cons_frame)
        except tk.TclError:
            return
        for r in self._rows:
            off = r["each"].get() or _letter(r["type_var"].get()) == "C"
            r["value"].configure(state="disabled" if off else "normal")
        self._show_odd()
        columns = [r for r in self._rows if r["each"].get() and _letter(r["type_var"].get()) != "C"]
        # Only new columns are drawn anew: the field being typed in stays.
        shape = [(id(r), r["type_var"].get()[0], r["atoms_var"].get()) for r in columns]
        if shape == getattr(self, "_drawn", None):
            return
        self._drawn = shape
        for w in self._table.winfo_children():
            w.destroy()
        if not columns:
            self._table.pack_forget()
            return
        self._table.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(2, 6))
        for i, (name, _atoms, _spec) in enumerate(self._targets):
            ttk.Label(self._table, text=name).grid(row=i + 2, column=0, sticky=tk.W, padx=(4, 8))
        for k, rec in enumerate(columns):
            atoms, kind = _atoms_or_none(rec["atoms_var"].get()), _letter(rec["type_var"].get())
            ttk.Label(self._table, text="{} {}".format(
                kind, rec["atoms_var"].get().strip() or "?")).grid(
                row=0, column=2 * k + 1, columnspan=2, sticky=tk.W, padx=4)
            if k:
                b = ttk.Button(self._table, text="same as left", command=lambda a=columns[k - 1],
                               r=rec: [v.set(w.get()) for v, w in zip(r["values"], a["values"])])
                b.grid(row=1, column=2 * k + 1, columnspan=2, sticky=tk.W, padx=4)
            rec["entries"] = []
            for i, (_name, geometry, _spec) in enumerate(self._targets):
                e = ttk.Entry(self._table, textvariable=rec["values"][i], width=12)
                e.grid(row=i + 2, column=2 * k + 1, sticky=tk.W, padx=(4, 2), pady=1)
                e.bind("<<Paste>>", lambda ev, r=rec, j=i: self._paste_column(r, j))
                e.bind("<Return>", lambda ev, r=rec, j=i: self._enter_below(ev, r, j))
                e.bind("<FocusIn>", lambda ev: self._area.see(ev.widget))
                rec["entries"].append(e)
                ttk.Label(self._table, text=_now(kind, atoms, geometry),
                          style="Muted.TLabel").grid(row=i + 2, column=2 * k + 2, sticky=tk.W,
                                                     padx=(0, 12))
        ttk.Label(self._table, text="In grey: what the starting geometry has. An empty field keeps "
                  "that, a - leaves the constraint out for this calculation. A column copied from "
                  "Excel can be pasted into its first field.", style="Muted.TLabel",
                  wraplength=620, justify=tk.LEFT).grid(
            row=len(self._targets) + 2, column=0, columnspan=2 * len(columns) + 1, sticky=tk.W,
            padx=4, pady=(2, 4))

    def _show_odd(self):
        """The same atom numbers can be other atoms in another molecule."""
        lines = []
        for r in self._rows + self._scan_rows:
            idxs = _atoms_or_none(r["atoms_var"].get())
            odd = G.other_elements(idxs, [t[1] for t in self._targets]) if idxs else []
            if odd:
                (_, usual), (i, other) = odd[0], odd[1]
                lines.append("Atoms {} are {} in {}, but {} in {}{}.".format(
                    " ".join(str(a) for a in idxs), usual, self._targets[0][0], other,
                    self._targets[i][0], " and {} more".format(len(odd) - 2)
                    if len(odd) > 2 else ""))
        self._odd.configure(text="Check the atom numbers. " + " ".join(lines))
        if lines:
            self._odd.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(0, 4))
        else:
            self._odd.pack_forget()

    def _paste_column(self, rec, first):
        """Several copied lines fill the fields below."""
        try:
            lines = self.clipboard_get().strip("\r\n").splitlines()
        except tk.TclError:
            return None
        if len(lines) < 2:
            return None
        for var, line in zip(rec["values"][first:], lines):
            var.set(line.split("\t")[0].strip())
        return "break"

    def _enter_below(self, event, rec, i):
        if event.state & 4:
            return None
        below = rec["entries"][i + 1:i + 2]
        (below[0] if below else event.widget.tk_focusNext()).focus_set()
        return "break"

    # ---- scans ----------------------------------------------------------

    def _build_scan(self):
        """A LIST of scans, mirroring the constraints above.

        ORCA runs several: two `Scan` lines were measured as a 3 x 3 grid on
        ORCA 6.0.1, with the FIRST line the outer loop. A single-scan editor
        would have been a GUI more restrictive than the program it drives -
        Christian: "the entire point of it is being a GUI for orca".
        """
        outer = ttk.LabelFrame(self._body, text="Relaxed surface scans (optional)")
        outer.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        self._scan_frame = ttk.Frame(outer)
        self._scan_frame.pack(side=tk.TOP, fill=tk.X, padx=4, pady=2)
        self._scan_rows = []
        self._scans_differ = False      # several calculations, not all with the same
        self._scan_empty = ttk.Label(outer, style="Muted.TLabel")
        self._scan_empty.pack(side=tk.TOP, anchor=tk.W, padx=6, pady=(0, 2))
        ttk.Button(outer, text="+ Add scan", command=self._add_scan).pack(
            side=tk.TOP, anchor=tk.W, padx=4, pady=(2, 4))
        self._scan_note = ttk.Label(
            outer, text="", style="Muted.TLabel", wraplength=560,
            justify=tk.LEFT)
        self._scan_note.pack(side=tk.TOP, anchor=tk.W, padx=4, pady=(0, 2))
        ttk.Label(outer, text="Distances in \u00c5, angles in degrees. \"points\" counts the "
                  "geometries: from -180 to -60 in 4 points is -180, -140, -100, -60.",
                  style="Muted.TLabel", wraplength=560, justify=tk.LEFT).pack(
                      side=tk.TOP, anchor=tk.W, padx=4, pady=(0, 4))

    def _add_scan(self, ctype="B", atoms="", start="", end="", steps=10):
        row = ttk.Frame(self._scan_frame)
        row.pack(side=tk.TOP, fill=tk.X, pady=1)
        type_var = tk.StringVar(value=_scan_choice_for(ctype))
        cb = ttk.Combobox(row, textvariable=type_var, values=_SCAN_CHOICES,
                          state="readonly", width=12)
        cb.pack(side=tk.LEFT)
        atoms_var = tk.StringVar(value=atoms)
        ttk.Label(row, text="atoms:").pack(side=tk.LEFT, padx=(8, 2))
        ttk.Entry(row, textvariable=atoms_var, width=12).pack(side=tk.LEFT)
        start_var = tk.StringVar(value=str(start))
        ttk.Label(row, text="from").pack(side=tk.LEFT, padx=(8, 2))
        ttk.Entry(row, textvariable=start_var, width=7).pack(side=tk.LEFT)
        end_var = tk.StringVar(value=str(end))
        ttk.Label(row, text="to").pack(side=tk.LEFT, padx=2)
        ttk.Entry(row, textvariable=end_var, width=7).pack(side=tk.LEFT)
        steps_var = tk.StringVar(value=str(steps))
        ttk.Label(row, text="points").pack(side=tk.LEFT, padx=(8, 2))
        e = ttk.Entry(row, textvariable=steps_var, width=5)
        e.pack(side=tk.LEFT)
        steps_var.trace_add("write", lambda *_a: self._sync_scan_note())
        atoms_var.trace_add("write", lambda *_a: self._scan_typed(rec))
        rec = {"frame": row, "type_var": type_var, "atoms_var": atoms_var,
               "start_var": start_var, "end_var": end_var,
               "steps_var": steps_var}
        ttk.Button(row, text="X", width=3,
                   command=lambda r=rec: self._del_scan(r)).pack(side=tk.LEFT,
                                                                 padx=4)
        self._scan_rows.append(rec)
        self._sync_scan()

    def _scan_typed(self, rec):
        kind = G.type_for(len(_atoms_or_none(rec["atoms_var"].get()) or ()))
        if kind:
            rec["type_var"].set(_scan_choice_for(kind))
        self._changed()

    def _del_scan(self, rec):
        rec["frame"].destroy()
        self._scan_rows = [r for r in self._scan_rows if r is not rec]
        self._sync_scan()

    def _sync_scan(self):
        self._scan_empty.configure(text=(
            "These calculations have different scans, which stay as they are. A scan added here "
            "replaces them." if self._scans_differ else
            "No scan. \"+ Add scan\" walks a coordinate while everything else relaxes."))
        if self._scan_rows:
            self._scan_empty.pack_forget()
        elif not self._scan_empty.winfo_manager():
            self._scan_empty.pack(side=tk.TOP, anchor=tk.W, padx=6, pady=(0, 2),
                                  after=self._scan_frame)
        self._sync_scan_note()
        self._changed()

    def _sync_scan_note(self):
        """Say what the GRID costs, because it multiplies.

        ORCA runs every combination, so two 10-point scans is a hundred
        optimisations and not twenty - which is the one thing about a
        multi-dimensional scan that surprises people.
        """
        if len(self._scan_rows) < 2:
            try:
                self._scan_note.configure(text="")
            except (AttributeError, tk.TclError):
                pass
            return
        total = 1
        for r in self._scan_rows:
            total *= max(1, _int(r["steps_var"].get()) or 1)
        try:
            self._scan_note.configure(
                text="ORCA runs the full grid: {} optimisations. The FIRST "
                     "scan is the outer loop.".format(total))
        except (AttributeError, tk.TclError):
            pass

    # ---- load / collect / save -----------------------------------------

    def _load(self, specs):
        # CLEARED FIRST. `_load` is not only the constructor's - MoloM's
        # reply comes back through it - and appending to what is on screen
        # would double every row the second time.
        self._clear_all()
        rows, scans = G.to_table(specs)
        for r in rows:
            values = r["values"]
            same = all(v == values[0] for v in values)
            self._add_row(r["type"], " ".join(str(a) for a in r["atoms"]),
                          values[0] if same else "", None if same else values)
        self._scans_differ = scans is None
        for scan in scans or []:
            self._load_scan(scan)
        self._sync_scan()

    def _load_scan(self, s):
        self._add_scan(s.get("type", "B"), " ".join(str(a) for a in (s.get("atoms") or [])),
                       s.get("start", ""), s.get("end", ""), s.get("steps", 10))

    def _clear_all(self):
        for r in list(self._rows):
            self._del_row(r)
        for r in list(self._scan_rows):
            self._del_scan(r)
        self._scans_differ = False
        self._sync_scan()

    def _collect(self):
        """The spec of each calculation. Raises ValueError for atoms that are no numbers."""
        n, rows, scans = len(self._targets), [], []

        def atoms_of(r):
            try:
                return _parse_atoms(r["atoms_var"].get())       # none: a blank row, skipped
            except ValueError:
                raise ValueError("'{}' are not atom numbers. Write for example 0 1 2.".format(
                    r["atoms_var"].get().strip()))
        for r in self._rows:
            atoms = atoms_of(r)
            if atoms:
                values = [_value(v.get()) for v in r["values"]] if r["each"].get() else \
                    [_value(r["value_var"].get())] * n
                if G.ABSENT in values and not r["each"].get():
                    raise ValueError("The value '{}' is not a number. To drop a constraint, "
                                     "press its X.".format(G.ABSENT))
                rows.append({"type": _letter(r["type_var"].get()), "atoms": atoms,
                             "values": values})
        for r in self._scan_rows:
            atoms = atoms_of(r)
            if atoms:
                scans.append({"type": _letter(r["type_var"].get()), "atoms": atoms,
                              "start": _value(r["start_var"].get()),
                              "end": _value(r["end_var"].get()),
                              "steps": _int(r["steps_var"].get())})
        keep = self._scans_differ and not scans
        return G.from_table(rows, None if keep else scans, [t[2] for t in self._targets])

    def _save(self):
        try:
            specs = self._collect()
        except ValueError as e:
            messagebox.showerror("Check the constraints", str(e), parent=self)
            return
        found = {}      # the problem -> the calculations that have it
        for (name, atoms, _old), spec in zip(self._targets, specs):
            for err in G.validate(spec, n_atoms=len(atoms), atoms=atoms):
                found.setdefault(err, []).append(name)
        if found:
            lines = [err if len(names) == len(self._targets) else
                     "{}: {}".format(", ".join(names[:3]) + (" and {} more".format(len(names) - 3)
                                                             if len(names) > 3 else ""), err)
                     for err, names in found.items()]
            messagebox.showerror("Check the constraints", "\n".join(lines), parent=self)
            return
        self.destroy()
        self._on_save(specs)


def _now(kind, atoms, geometry):
    # type: (str, Optional[list], list) -> str
    """What the starting geometry has, for the grey text beside a value."""
    if not atoms or G.type_for(len(atoms)) != kind or max(atoms) >= len(geometry) or \
            min(atoms) < 0 or len(set(atoms)) < len(atoms):
        return ""
    try:
        return "{:.{}f}".format(G.measure(kind, atoms, geometry), 3 if kind == "B" else 1)
    except (ValueError, ZeroDivisionError):     # atoms on top of each other
        return ""


def _isnum(v):
    try:
        float(v); return True
    except (TypeError, ValueError):
        return False


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return v
