"""Molecules tab — add/edit molecules, generate 3D coordinates from SMILES."""

import os
import platform
import re
import subprocess
import tempfile
import threading
import time
import uuid
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import List, Optional

from orca_workbench import APP_NAME
from orca_workbench.core import calc_fields
from orca_workbench.core import config as config_mod
from orca_workbench.core import coords as coords_mod
from orca_workbench.core import geometry_edit
from orca_workbench.core import molom_link
from orca_workbench.core import resolve as resolve_mod
from orca_workbench.core import roundtrip as roundtrip_mod
from orca_workbench.core import rowcopy
from orca_workbench.core import species as species_mod
from orca_workbench.core.project import Molecule
from orca_workbench.ui import charge_dialog
from orca_workbench.ui import extprog as extprog_mod
from orca_workbench.ui import geometry_trip
from orca_workbench.ui import notice
from orca_workbench.ui import starting as starting_mod
from orca_workbench.ui.depict import smiles_to_photoimage
from orca_workbench.ui.mixed import DIFFERENT, make_room
from orca_workbench.ui.modal import fit_to_content, make_modal
from orca_workbench.ui.shortcuts import (forget_edits, install_text_shortcuts,
                                         install_tree_shift_select)
from orca_workbench.ui.text_report import TextReportWindow
from orca_workbench.ui.tooltip import tip


def _many(rows):
    # type: (list) -> str
    """"'000'" for one molecule (or file name), "3 molecules" for more."""
    if len(rows) == 1:
        return "'{}'".format(getattr(rows[0], "filename", rows[0]))
    return "{} molecules".format(len(rows))


def imported_stem(base, idx, multi):
    # type: (str, int, bool) -> str
    """Filename stem for an imported structure. A multi-record source encodes the
    conformer index (genuine identity); a single-structure source keeps the clean
    basename. (Any residual collision is then handled by the _2/_3 deduper.)"""
    return "{}_conf{}".format(base, idx) if multi else base


class _Found(object):
    """A structure read from a file or the clipboard, not yet a molecule."""

    def __init__(self, atoms, meta, comment, stem, origin, label, source=None):
        self.atoms = atoms
        self.comment = comment              # the comment line of the .xyz as it stands there
        # The JSON string of the comment line, or what plain text there says.
        said = species_mod.read_comment(comment)
        plain = comment.strip() and not comment.strip().startswith("{")
        self.charge_from_text = bool(plain and "charge" in said)
        if plain and said.get("smiles") and not species_mod.smiles_describes(
                said["smiles"], atoms):
            del said["smiles"]              # MoloM leaves formal charges out of it
        self.info = dict(said)
        self.info.update(meta or {})
        if plain:
            self.info.setdefault("file_comment", comment.strip())
        self.stem = stem                    # wanted file name; None = the next number
        self.origin = origin                # goes into the molecule's comment
        self.label = label                  # what to call it in a question
        self.source = source


def imported_comment(base_name, idx, multi):
    # type: (str, int, bool) -> str
    """Provenance note stamped into an imported molecule's Comment (and .xyz
    metadata) so it's traceable back to its source file even when the filename is
    a deduped basename."""
    suffix = " (conformer {})".format(idx) if multi else ""
    return "imported from {}{}".format(base_name, suffix)


class MoleculesTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self._focus_filename = None  # type: Optional[str]
        self._draft = None  # type: Optional[Molecule]
        self._suppress_field_writes = False
        self._suppress_select_events = False
        # When the user has manually touched these in the draft, we stop
        # auto-overwriting them from the SMILES on subsequent SMILES edits.
        self._user_touched_charge = False
        self._user_touched_mult = False
        # Filename of a freshly-added row that still auto-fills charge/mult from its
        # SMILES (like a draft does), until the user navigates away. Lets "Add" make
        # a real, selected row while keeping the draft-mode SMILES auto-fill.
        self._autofill_row = None  # type: Optional[str]
        # Drag-to-reorder state (see _drag_start/_drag_motion/_drag_release).
        self._drag_item = None  # type: Optional[str]
        self._drag_moved = False
        self._drag_y0 = 0
        # Row whose charge the user is entering for the first time (it was unknown):
        # the multiplicity follows the number of electrons until it is typed itself.
        self._auto_mult_row = None  # type: Optional[str]
        # Several rows selected: the molecules the form writes to, and which of its
        # fields they do not agree on.
        self._batch = []            # type: List[Molecule]
        self._batch_differing = set()
        self._batch_atoms = {}
        self._batch_unknown = []    # type: List[Molecule]
        self._form_of = None        # the molecule the fields show
        # Molecules whose .xyz comment line is behind the record (see _sync_comments).
        self._comment_behind = []
        self._comment_after = None
        self._lock_strokes = 0      # one drag over the Lock column is one undo step
        # Depiction cache {smiles: PhotoImage} so switching rows is instant.
        self._depict_cache = {}
        self._depict_image = None  # current displayed image (kept from GC)
        self._prerender_queue = []
        self._prerendering = False
        self._build()
        self._enter_drafting_mode()

    def _build(self):
        toolbar = ttk.Frame(self)
        toolbar.pack(side=tk.TOP, fill=tk.X, padx=4, pady=4)
        b_add = ttk.Button(toolbar, text="Add", command=self.on_add)
        b_remove = ttk.Button(toolbar, text="Remove", command=self.on_remove)
        b_gen = ttk.Button(toolbar, text="Generate XYZ", command=self.on_generate)
        b_gen_all = ttk.Button(toolbar, text="Generate Pending", command=self.on_generate_all)
        b_import = ttk.Button(toolbar, text="Import files...", command=self.on_import_files)
        b_import_dir = ttk.Button(toolbar, text="Import folder...", command=self.on_import_folder)
        b_paste = ttk.Button(toolbar, text="Paste SMILES...", command=self.on_paste)
        b_name = ttk.Button(toolbar, text="Add by name...", command=self.on_add_by_name)
        for b in (b_add, b_remove, b_gen, b_gen_all, b_import, b_import_dir, b_paste, b_name):
            b.pack(side=tk.LEFT, padx=2)
        tip(b_name, "Find a molecule by name, CAS number, InChI or SMILES on the web (OPSIN, "
                    "PubChem). Shortcut: Ctrl+Shift+N.")
        tip(b_paste, "Add molecules from copied rows, a SMILES list or .xyz text on the "
                     "clipboard. Shortcut: Ctrl+V in the list.")
        tip(b_add, "Add an empty molecule. Type a SMILES on the right, or double-click its row "
                   "to draw it.")
        tip(b_remove, "Remove the selected molecules and their planned calculations (Delete). "
                      "Ctrl+Z brings them back.")
        tip(b_gen, "Make 3D coordinates from the SMILES of the selected molecules "
                   "(Ctrl+Enter).")
        tip(b_gen_all, "Make 3D coordinates for every molecule that has a SMILES but no "
                       "coordinates yet.")
        tip(b_import, "Add structures from files (.xyz, .sdf, .mol, .pdb, .cif, ...) or from a "
                      "SMILES list (.smi, .csv). Shortcut: Ctrl+Shift+O.")
        tip(b_import_dir, "Add every structure file of a folder.")

        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self.paned = paned
        # Lines above the table: molecules without a charge, files that could not be
        # read. Below them: which molecule is open in the 3D editor, and what came back.
        self.notices = notice.Notices(ttk.Frame(self), paned)
        self.trips = geometry_trip.Trips(self, ttk.Frame(self))

        left = ttk.Frame(paned)
        paned.add(left, weight=2)

        # Status column leftmost so it's never hidden by horizontal squeeze.
        # Narrow columns are fixed-width (stretch=False); name and smiles
        # absorb whatever horizontal space is left, so resizing the window
        # widens the readable fields instead of squeezing the labels.
        columns = ("status", "name", "filename", "smiles", "charge", "mult", "lock")
        self.tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="extended")
        col_specs = [
            # (id, label, width, minwidth, stretch)
            ("status",   "Status",   80,  60,  False),
            ("name",     "Name",     140, 80,  True),
            ("filename", "Filename", 80,  60,  False),
            ("smiles",   "SMILES",   200, 100, True),
            ("charge",   "Q",        35,  30,  False),
            ("mult",     "M",        35,  30,  False),
            ("lock",     "Lock",     45,  40,  False),
        ]
        self._lock_col_id = "#{}".format(len(columns))   # display id of the Lock column
        self._lock_painting = False
        self._lock_paint = False
        self._col_labels = {c: lbl for c, lbl, _w, _mw, _s in col_specs}
        for col, label, width, minw, stretch in col_specs:
            self.tree.heading(col, text=label,
                              command=lambda c=col: self._on_header_click(c))
            self.tree.column(col, width=width, minwidth=minw, anchor=tk.W, stretch=stretch)
        # Sort state: None = insertion order. Generated molecules group on top.
        self._sort_col = None
        self._sort_desc = False
        # Row coloring by gen_status (set via per-row tags below in refresh()).
        # ok = no background; pending = pale yellow; failed = pale red.
        self.tree.tag_configure("pending", background="#fffde7")  # pale yellow
        self.tree.tag_configure("failed", background="#ffebee")   # pale red
        self.tree.tag_configure("ok", background="")
        self.tree.tag_configure("locked", background="#dcdcdc")   # grey = user-locked
        self.tree.tag_configure("check", background="#ffe0b2")    # SMILES needs a look
        self.tree.tag_configure("nocharge", background="#fff04d")  # yellow, as the bar above
        scroll = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        # Scrollbar before the tree: a wide table packed first would leave the bar
        # zero-width (wheel-scrollable but not draggable).
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        # Keyboard shortcuts active while the tree has focus (auto-focused on
        # mouse-enter via the <Enter> binding below):
        #   Ctrl+C       — copy the selected rows
        #   Ctrl+V       — paste copied rows, else a SMILES list or .xyz text
        #   Ctrl+A       — select all rows
        #   Delete       — remove selected (single or bulk)
        #   Ctrl+Enter   — generate XYZ for selected (single or bulk)
        for key in ("<Control-c>", "<Control-C>"):
            self.tree.bind(key, lambda e: (self.on_copy(), "break")[1])
        for key in ("<Control-v>", "<Control-V>"):
            self.tree.bind(key, lambda e: (self.on_paste(), "break")[1])
        self.tree.bind("<Control-a>", self._select_all)
        self.tree.bind("<Control-A>", self._select_all)
        self.tree.bind("<Delete>", lambda e: (self.on_remove(), "break")[1])
        self.tree.bind("<Control-Return>", lambda e: (self.on_generate(), "break")[1])
        self.tree.bind("<Control-KP_Enter>", lambda e: (self.on_generate(), "break")[1])
        install_tree_shift_select(self.tree)
        # Lock column: Ctrl+L toggles lock on the selection; click or drag the Lock
        # cell to flip it (drag-paint, like the Report tab). Locked rows grey out and
        # are protected from removal.
        self.tree.bind("<Control-l>", self._toggle_lock_selected, add="+")
        self.tree.bind("<Control-L>", self._toggle_lock_selected, add="+")
        self.tree.bind("<Button-1>", self._lock_press, add="+")
        self.tree.bind("<B1-Motion>", self._lock_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._lock_release, add="+")
        # Drag a row up/down to reorder; on drop the filenames renumber 000.. top to
        # bottom (unless calcs are already built against them — see _renumber_molecules).
        # Alt+Up/Down do the same by keyboard (reliable everywhere, incl. remote/ThinLinc).
        self.tree.bind("<Button-1>", self._drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._drag_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._drag_release, add="+")
        self.tree.bind("<Alt-Up>", lambda e: self._move_focused(-1), add="+")
        self.tree.bind("<Alt-Down>", lambda e: self._move_focused(+1), add="+")
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_row_right_click)
        self.tree.bind("<Enter>", lambda e: self.tree.focus_set(), add="+")
        tip(self.tree, "Double-click opens the molecule in the 3D program, right-click has "
                       "a menu. More: Help > Tables and keys.")

        right = ttk.Frame(paned)
        paned.add(right, weight=3)

        edit = ttk.LabelFrame(right, text="New molecule (click Add to create)")
        edit.pack(side=tk.TOP, fill=tk.X, padx=2, pady=2)
        self._edit_frame = edit

        self.name_var = tk.StringVar()
        self.filename_var = tk.StringVar()
        self.smiles_var = tk.StringVar()
        self.gen_smiles_var = tk.StringVar()
        self.charge_var = tk.StringVar(value="0")
        self.mult_var = tk.StringVar(value="1")
        self.comment_var = tk.StringVar()

        lab, ent = self._field_row(edit, 0, "Name:", self.name_var)
        self._name_entry = ent
        _nt = "Any name you like. It is shown in the tables."
        tip(lab, _nt); tip(ent, _nt)
        lab, ent = self._field_row(edit, 2, "Filename (no .xyz):", self.filename_var)
        _ft = ("Name of the .xyz file and of the folder for its calculations. Use letters, "
               "digits, _ and - only.")
        tip(lab, _ft); tip(ent, _ft)
        lab, ent = self._field_row(edit, 4, "SMILES:", self.smiles_var)
        _st = ("The chemical structure. Charge and multiplicity are filled in from it.")
        tip(lab, _st); tip(ent, _st)
        lab, ent = self._field_row(edit, 6, "Coord-gen SMILES (optional):", self.gen_smiles_var)
        _gst = ("Used instead of the SMILES when coordinates are made, e.g. with Mg in place "
                "of a metal that RDKit does not know.")
        tip(lab, _gst); tip(ent, _gst)
        lab, ent = self._field_row(edit, 8, "Charge:", self.charge_var, width=12)
        self._batch_vars = {"charge": self.charge_var, "mult": self.mult_var,
                            "comment": self.comment_var}
        self._batch_entries = {"charge": ent}
        _ct = ("Total charge of the molecule, e.g. -1 for acetate.")
        tip(lab, _ct); tip(ent, _ct)
        lab, ent = self._field_row(edit, 10, "Multiplicity:", self.mult_var, width=12)
        self._batch_entries["mult"] = ent
        _mt = ("Number of unpaired electrons plus one: 1 = all paired, 2 = radical, 3 = "
               "triplet.")
        tip(lab, _mt); tip(ent, _mt)
        lab, ent = self._field_row(edit, 12, "Comment:", self.comment_var)
        self._batch_entries["comment"] = ent
        for field, e in self._batch_entries.items():
            make_room(e, self._batch_vars[field], lambda f=field: f in self._batch_differing,
                      lambda text, f=field: self._show_in(self._batch_vars[f], text))
        _ctt = ("A note for yourself. It is kept in the .xyz file, and ORCA ignores it.")
        tip(lab, _ctt); tip(ent, _ctt)

        edit.columnconfigure(1, weight=1)
        self._build_notes(edit)

        # Per-field traces so we know which field fired (lets us auto-fill
        # charge/mult on SMILES change, and detect manual touches).
        self.name_var.trace_add("write", lambda *_: self._on_field_change("name"))
        self.filename_var.trace_add("write", lambda *_: self._on_field_change("filename"))
        self.smiles_var.trace_add("write", lambda *_: self._on_field_change("smiles"))
        self.gen_smiles_var.trace_add("write", lambda *_: self._on_field_change("gen_smiles"))
        self.charge_var.trace_add("write", lambda *_: self._on_field_change("charge"))
        self.mult_var.trace_add("write", lambda *_: self._on_field_change("mult"))
        self.comment_var.trace_add("write", lambda *_: self._on_field_change("comment"))

        # Vertical split: 2D structure on top (gets ~2/3), plaintext XYZ
        # preview below (~1/3; it's scrollable so it doesn't need much).
        vpaned = ttk.PanedWindow(right, orient=tk.VERTICAL)
        vpaned.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=2, pady=2)
        self._vpaned = vpaned

        depict_frame = ttk.LabelFrame(vpaned, text="Structure (from SMILES)")
        vpaned.add(depict_frame, weight=2)
        # Round-trip: open the current 2D structure in an external editor (ChemDraw /
        # Marvin / …), edit, and read the new SMILES back. Molecules-tab only (prepping).
        edit_bar = ttk.Frame(depict_frame)
        edit_bar.pack(side=tk.BOTTOM, fill=tk.X)
        self._edit_smiles_btn = ttk.Button(edit_bar, text="Edit 2D structure...",
                                           command=self.on_edit_smiles_external)
        self._edit_smiles_btn.pack(side=tk.RIGHT, padx=4, pady=(0, 2))
        tip(self._edit_smiles_btn,
            "Draw or change the structure in the 2D editor and take over its SMILES.")
        self.depict_label = tk.Label(depict_frame, anchor=tk.CENTER, background="white",
                                     text="(no structure)", foreground="#888")
        self.depict_label.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        # Double-click the depiction to edit the structure in the external 2D editor.
        self.depict_label.bind("<Double-1>", lambda e: self.on_edit_smiles_external())
        # Re-render the current structure to fit when the panel is resized, so
        # it scales uniformly into the box instead of being clipped.
        self._current_depict_smiles = ""
        self._depict_resize_after = None
        self.depict_label.bind("<Configure>", self._on_depict_resize)
        tip(self.depict_label, "Drawn from the SMILES. Double-click to change it in the 2D "
                               "editor.")

        preview_frame = ttk.LabelFrame(vpaned, text="XYZ preview")
        vpaned.add(preview_frame, weight=1)
        self.preview = tk.Text(preview_frame, wrap="none", font=("Courier", 9))
        self.preview.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        pscroll = ttk.Scrollbar(preview_frame, orient=tk.VERTICAL, command=self.preview.yview)
        pscroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview.configure(yscrollcommand=pscroll.set, state=tk.DISABLED)

        # ttk weights only govern how extra space is shared on resize, not the
        # initial sash position — pin it to ~2/3 once the pane has a real height.
        self.after(200, self._init_vpane_sash)

    def _build_notes(self, edit):
        """Lines between the fields that show up only when something is wrong:
        a SMILES from before a geometry edit, a charge that is not known."""
        self._smiles_note = ttk.Frame(edit)
        self._smiles_note_text = tk.StringVar()
        ttk.Button(self._smiles_note, text="Use it anyway",
                   command=self.on_keep_old_smiles).pack(side=tk.RIGHT)
        ttk.Label(self._smiles_note, textvariable=self._smiles_note_text,
                  style="Attention.TLabel", wraplength=420, justify=tk.LEFT).pack(
            side=tk.LEFT, fill=tk.X, expand=True)
        self._charge_note_text = tk.StringVar()
        self._charge_note = ttk.Label(edit, textvariable=self._charge_note_text,
                                      style="Attention.TLabel", wraplength=520,
                                      justify=tk.LEFT)

    def _field_row(self, parent, row, label, var, width=None):
        lbl = ttk.Label(parent, text=label)
        lbl.grid(row=row, column=0, sticky=tk.W, padx=4, pady=2)
        kw = {"textvariable": var}
        if width is not None:
            kw["width"] = width
        entry = ttk.Entry(parent, **kw)
        entry.grid(row=row, column=1, sticky=tk.EW, padx=4, pady=2)
        return lbl, entry

    # -------------------------------------------------------------- sorting

    _MOL_STATUS_RANK = {"ok": 0, "pending": 1, "failed": 2}

    def _on_header_click(self, col):
        """Ascending, descending, and with the third click the table's own order
        again (the one in which rows can be moved)."""
        if self._sort_col != col:
            self._sort_col, self._sort_desc = col, False
        elif not self._sort_desc:
            self._sort_desc = True
        else:
            self._sort_col, self._sort_desc = None, False
        for c, label in self._col_labels.items():
            arrow = (" ▼" if self._sort_desc else " ▲") if c == self._sort_col else ""
            self.tree.heading(c, text=label + arrow)
        self.refresh()

    def _sorted_molecules(self):
        mols = list(self.app.project.molecules)
        if not self._sort_col:
            return mols
        cols = ("status", "name", "filename", "smiles", "charge", "mult", "lock")
        ci = cols.index(self._sort_col)

        def primary(mol):
            if self._sort_col == "status":
                return self._MOL_STATUS_RANK.get(mol.gen_status, 9)
            return str(self._row_values(mol)[ci]).lower()

        # Generated molecules group to the top within each key (stable two-pass).
        mols.sort(key=lambda m: self._MOL_STATUS_RANK.get(m.gen_status, 9))
        mols.sort(key=primary, reverse=self._sort_desc)
        return mols

    def refresh(self):
        several = self.tree.selection()
        sel = self._focus_filename or (several[0] if len(several) == 1 else None)
        self._focus_filename = sel
        self.tree.delete(*self.tree.get_children())
        for mol in self._sorted_molecules():
            if self.tree.exists(mol.filename):
                continue  # defensive: skip a duplicate filename rather than crash
            self.tree.insert(
                "", tk.END, iid=mol.filename,
                values=self._row_values(mol),
                tags=self._row_tags(mol),
            )
        self._update_charge_bar()
        # Warm the depiction cache in the background so row clicks are instant.
        self._prerender_depictions()
        if sel and self.app.project.molecule_by_filename(sel):
            mol = self.app.project.molecule_by_filename(sel)
            self.tree.selection_set(sel)
            self.tree.see(sel)
            self._set_form_state("normal")
            self._populate_form_from(mol)
            self._edit_frame.configure(text="Edit selected molecule")
            # Refresh the preview too — selection_set won't re-fire
            # <<TreeviewSelect>> if the selection is unchanged (e.g. right
            # after Generate XYZ), so update it explicitly here.
            self._update_preview(mol)
        else:
            self._focus_filename = None
            several = [f for f in several if self.tree.exists(f)]
            if len(several) > 1:
                self.tree.selection_set(several)
                self._draft = None
                self._enter_multi_select_mode()
            elif self._draft is None:
                self._enter_drafting_mode()
            else:
                # If the draft's auto-numeric filename now collides with a
                # real molecule (e.g. after opening a project), bump it.
                if self._draft.filename and self.app.project.molecule_by_filename(self._draft.filename):
                    self._draft.filename = self._next_numeric_filename()
                self._set_form_state("normal")
                self._populate_form_from(self._draft)
                self._edit_frame.configure(text="New molecule (click Add to create)")
                self._set_preview("(not generated yet — draft)")

    def _on_select(self, _event):
        if self._suppress_select_events:
            return
        sel = self.tree.selection()
        n = len(sel)
        if n == 0:
            # Selection cleared — return to drafting mode.
            if self._draft is not None and self._focus_filename is None:
                return  # already drafting
            self._focus_filename = None
            self._enter_drafting_mode()
            return
        if n == 1:
            # Single-row edit mode.
            new_focus = sel[0]
            if self._focus_filename == new_focus and self._draft is None:
                return  # no change
            if new_focus != self._autofill_row:
                self._autofill_row = None   # left the freshly-added row
            self._focus_filename = new_focus
            self._draft = None
            mol = self.app.project.molecule_by_filename(new_focus)
            if mol is None:
                return
            self._set_form_state("normal")
            self._populate_form_from(mol)
            self._edit_frame.configure(text="Edit selected molecule")
            self._update_preview(mol)
            # A locked molecule's fields are read-only until it's unlocked.
            self._refresh_lock_form_state()
            return
        # Multi-select mode.
        self._focus_filename = None
        self._draft = None
        self._enter_multi_select_mode()

    def _enter_drafting_mode(self):
        """Discard any current draft and start a fresh blank one bound to the form."""
        self._focus_filename = None
        self._autofill_row = None
        self._draft = Molecule(name="", filename=self._next_numeric_filename())
        self._user_touched_charge = False
        self._user_touched_mult = False
        self._suppress_select_events = True
        try:
            self.tree.selection_remove(self.tree.selection())
        finally:
            self._suppress_select_events = False
        self._set_form_state("normal")
        self._populate_form_from(self._draft)
        self._edit_frame.configure(text="New molecule (click Add to create)")
        self._set_preview("(not generated yet — draft)")
        self._update_depiction("")

    def _enter_multi_select_mode(self):
        """Several rows selected: charge, multiplicity and comment can be changed for all
        of them that are not locked. The other fields belong to one molecule."""
        chosen = [self.app.project.molecule_by_filename(i) for i in self.tree.selection()]
        chosen = [m for m in chosen if m is not None]
        mols = self._batch = [m for m in chosen if not m.locked]
        self._batch_atoms = {}
        self._batch_unknown = [m for m in mols if m.charge_unknown]    # the multiplicity follows
        for v in (self.name_var, self.filename_var, self.smiles_var, self.gen_smiles_var):
            self._show_in(v, "")
        self._set_form_state("disabled")
        for field in self._batch_entries:
            self._show_common(field, mols or chosen)
            self._batch_entries[field].configure(state="normal" if mols else "disabled")
        self._form_of = None
        forget_edits(self._edit_frame)
        self._update_notes(None)
        n, locked = len(chosen), len(chosen) - len(mols)
        self._edit_frame.configure(text="Edit {} selected molecules{}".format(
            n, "" if not locked else " (all locked - Ctrl+L to unlock)" if not mols else
            " ({} locked, left out)".format(locked)))
        self._set_preview("(several rows selected)")
        self._update_depiction("")

    def _show_in(self, var, text):
        """Put text into a field without writing it to a molecule."""
        self._suppress_field_writes = True
        try:
            var.set(text)
        finally:
            self._suppress_field_writes = False

    def _show_common(self, field, mols):
        value = calc_fields.common([
            m.comment if field == "comment" else str(m.multiplicity) if field == "mult" else
            "" if m.charge_unknown else str(m.charge) for m in mols])
        if value is calc_fields.DIFFERS:
            self._batch_differing.add(field)
            value = DIFFERENT
        else:
            self._batch_differing.discard(field)
        self._show_in(self._batch_vars[field], value)

    def _take_batch(self, field):
        """Write charge, multiplicity or comment to all selected molecules."""
        mols, text = self._batch, self._batch_vars[field].get()
        if field != "comment":
            try:
                number = int(text)
            except ValueError:
                return                  # "-" on the way to "-3"
            if field == "mult" and number < 1:
                return
        odd = []
        with self._step("change of {} of {}".format(self._FIELD_NAMES[field], _many(mols)),
                        key=("molecules", tuple(id(m) for m in mols), field)):
            for m in mols:
                if field == "comment":
                    m.comment = text
                    continue
                atoms = self._batch_atoms.get(id(m))
                if atoms is None:
                    atoms = self._batch_atoms[id(m)] = self._atoms_of(m)
                if field == "mult":
                    m.multiplicity = number
                else:
                    m.charge, m.charge_unknown = number, False
                    if atoms and any(u is m for u in self._batch_unknown):
                        m.multiplicity = species_mod.lowest_multiplicity(atoms, number)
                geometry_edit.settle(m, atoms)
                if atoms and not species_mod.multiplicity_fits(atoms, m.charge, m.multiplicity):
                    odd.append(m)
        self._batch_differing.discard(field)
        if field == "mult":
            self._batch_unknown = []
        elif field == "charge":
            self._show_common("mult", mols)
        for m in mols:
            if m.generated:
                self._sync_comments(m)
            if field == "charge":
                self.trips.charge_given(m)
            self._update_row(m)
        self._update_charge_bar()
        self.app.mark_dirty()
        self._show_charge_note("" if not odd else "The multiplicity does not fit the electrons "
                               "of {}{}.".format(
                                   ", ".join(m.filename for m in odd[:3]),
                                   " and {} more".format(len(odd) - 3) if len(odd) > 3 else ""))
        self.app.set_status("Changed {} of {}.".format(self._FIELD_NAMES[field], _many(mols)))

    def _set_form_state(self, state):
        # type: (str) -> None
        """Enable or disable all the Entry widgets in the edit frame."""
        for child in self._edit_frame.winfo_children():
            if isinstance(child, ttk.Entry):
                child.configure(state=state)

    def _refresh_lock_form_state(self):
        """When a single (locked) molecule is selected, grey out its edit fields so
        they can't be changed until it's unlocked (Ctrl+L). Called on selection and
        whenever a lock is toggled."""
        if len(self.tree.selection()) > 1:
            self._enter_multi_select_mode()
        if len(self.tree.selection()) != 1 or self._draft is not None:
            return
        mol = self.app.project.molecule_by_filename(self._focus_filename)
        if mol is None:
            return
        locked = getattr(mol, "locked", False)
        self._set_form_state("disabled" if locked else "normal")
        self._edit_frame.configure(text="Edit selected molecule"
                                   + (" (locked - Ctrl+L to unlock)" if locked else ""))

    def select_rows(self, filenames):
        # type: (List[str]) -> None
        """Select these rows and bring the first one into view."""
        rows = [f for f in filenames if self.tree.exists(f)]
        if rows:
            self.tree.selection_set(rows)
            self.tree.see(rows[-1])
            self.tree.see(rows[0])

    def settle(self):
        """Ctrl+Z is about to run: let the files catch up with the records."""
        self.flush_comments()

    def busy(self, mol):
        # type: (Molecule) -> Optional[str]
        """Why `mol` cannot be taken out of the list, or its file renamed, now."""
        trip = self.trips.of(mol)
        if trip is None:
            return None
        return "'{}' is open in {}, close it there first".format(mol.filename, trip.editor)

    def after_undo(self, outcome):
        """The table is drawn anew already. Bring the files and the lines of the
        3D editor in line with the records, and show the rows."""
        for mol in outcome.records:
            if isinstance(mol, Molecule):
                if mol.generated:
                    self._sync_comments(mol)
                self.trips.went_back(mol)
        # Rows that are selected stay selected, also those this step did not touch.
        if outcome.step.tab == "molecules" and \
                not set(outcome.rows) <= set(self.tree.selection()):
            self.select_rows(outcome.rows)

    def _select_all(self, _event=None):
        all_items = self.tree.get_children("")
        if all_items:
            self.tree.selection_set(all_items)
        return "break"

    def _populate_form_from(self, mol):
        # type: (Molecule) -> None
        self._batch = []
        self._batch_differing.clear()
        self._suppress_field_writes = True
        try:
            self.name_var.set(mol.name)
            self.filename_var.set(mol.filename)
            self.smiles_var.set(mol.smiles or "")
            self.gen_smiles_var.set(mol.gen_smiles or "")
            self.charge_var.set(str(mol.charge))
            self.mult_var.set(str(mol.multiplicity))
            self.comment_var.set(mol.comment)
            if mol.charge_unknown:
                self.charge_var.set("")      # not 0: nobody has said so
        finally:
            self._suppress_field_writes = False
        self._auto_mult_row = mol.filename if mol.charge_unknown else None
        if self._form_of is not mol:
            self._form_of = mol
            forget_edits(self._edit_frame)
        self._update_notes(mol)

    def _update_notes(self, mol):
        # type: (Optional[Molecule]) -> None
        """Show or hide the two notes in the form for `mol`."""
        smiles = charge = ""
        if mol is not None:
            if mol.outdated_smiles:
                smiles = "Outdated since the geometry was edited: {}".format(mol.outdated_smiles)
            if mol.charge_unknown:
                charge = "The charge is not known. Please enter it."
            elif mol.generated and mol.gen_status == "ok":
                atoms = self._atoms_of(mol)
                if atoms and not species_mod.multiplicity_fits(atoms, mol.charge,
                                                               mol.multiplicity):
                    charge = geometry_edit.describe_charge(mol, atoms)
        self._smiles_note_text.set(smiles)
        if smiles:
            self._smiles_note.grid(row=5, column=1, sticky=tk.EW, padx=4)
        else:
            self._smiles_note.grid_remove()
        self._show_charge_note(charge)

    def _show_charge_note(self, text):
        self._charge_note_text.set(text)
        if text:
            self._charge_note.grid(row=11, column=1, sticky=tk.W, padx=4)
        else:
            self._charge_note.grid_remove()

    def on_keep_old_smiles(self):
        """The user knows better: the SMILES from before the edit still holds."""
        mol = self._current_target()
        if mol is None or not mol.outdated_smiles or getattr(mol, "locked", False):
            return
        self.smiles_var.set(mol.outdated_smiles)     # runs _on_field_change

    def _abs_xyz(self, mol):
        # type: (Molecule) -> Optional[str]
        if not mol.xyz_path:
            return None
        return mol.xyz_path if os.path.isabs(mol.xyz_path) else \
            os.path.join(self.app.project.root(), mol.xyz_path)

    def _read_file_of(self, mol):
        # type: (Molecule) -> tuple
        """(atoms, comment line) of the molecule's file, or ([], "")."""
        path = self._abs_xyz(mol)
        return (coords_mod.read_complete_xyz(path) if path else None) or ([], "")

    def _atoms_of(self, mol):
        # type: (Molecule) -> list
        return self._read_file_of(mol)[0]

    # -------------------------------------------------- the .xyz comment line

    def _sync_comments(self, mol):
        # type: (Molecule) -> None
        """The JSON string in the .xyz states the charge for whoever imports the
        file next, so it follows the record, one second after the last edit."""
        if not any(m is mol for m in self._comment_behind):
            self._comment_behind.append(mol)
        if self._comment_after is not None:
            self.after_cancel(self._comment_after)
        self._comment_after = self.after(1000, self._write_comments)

    def flush_comments(self):
        """Write them now: somebody is about to read the files."""
        if self._comment_after is not None:
            self.after_cancel(self._comment_after)
            self._write_comments()

    def _write_comments(self):
        self._comment_after = None
        todo, self._comment_behind = self._comment_behind, []
        for mol in todo:
            if any(m is mol for m in self.app.project.molecules):
                self._write_comment(mol)
                if mol.filename == self._focus_filename and self._draft is None:
                    self._update_preview(mol)           # shows the line just written

    def _write_comment(self, mol, file_info=None):
        # type: (Molecule, Optional[dict]) -> None
        path = self._abs_xyz(mol)
        if not path or not os.path.isfile(path):
            return
        try:
            metadata = dict(file_info or {})
            metadata.update(mol.xyz_metadata())
            if coords_mod.set_xyz_comment(path, metadata, keep_text=file_info is None):
                self.trips.wrote(path)
        except OSError:
            pass       # a read-only file: the record in the project still holds

    def destroy(self):
        self.trips.stop()
        super().destroy()

    # ------------------------------------------------------------ the form

    _FIELD_NAMES = {"name": "the name", "filename": "the file name", "smiles": "the SMILES",
                    "gen_smiles": "the coord-gen SMILES", "charge": "the charge",
                    "mult": "the multiplicity", "comment": "the comment"}

    def _step(self, label, key=None, **more):
        """Everything that happens inside is one Ctrl+Z (core/undo.py)."""
        return self.app.history.step(label, "molecules", key=key, **more)

    def _on_field_change(self, field=None):
        if self._suppress_field_writes:
            return
        if self._batch:
            if field in self._batch_vars:
                self._take_batch(field)
            return
        target = self._current_target()
        if target is None:
            return
        with self._step("change of {} of '{}'".format(
                self._FIELD_NAMES.get(field, "a field"), target.filename),
                key=("molecule", id(target), field)):
            self._take_field(field, target)
        if field in ("charge", "mult"):
            self.trips.charge_given(target)

    def _take_field(self, field, target):
        # Apply form -> target
        target.name = self.name_var.get()
        new_fname = self.filename_var.get().strip()
        target.smiles = self.smiles_var.get().strip() or None
        if field == "smiles" and target.smiles:
            target.outdated_smiles = None
        target.gen_smiles = self.gen_smiles_var.get().strip() or None
        try:
            target.charge = int(self.charge_var.get())
            if field == "charge":
                target.charge_unknown = False
        except ValueError:
            pass
        if field == "charge" and self._auto_mult_row == target.filename \
                and not target.charge_unknown:
            self._fill_multiplicity(target)
        elif field == "mult":
            self._auto_mult_row = None
        try:
            target.multiplicity = int(self.mult_var.get())
        except ValueError:
            pass
        target.comment = self.comment_var.get()

        # Track manual touches (only meaningful for drafts; mark on real edits too,
        # so we don't auto-clobber if the user types SMILES into a selected molecule).
        if field == "charge":
            self._user_touched_charge = True
        elif field == "mult":
            self._user_touched_mult = True

        if self._focus_filename is not None:
            # Editing a real molecule — handle filename rename and refresh the row.
            if new_fname and new_fname != target.filename:
                if self.app.project.molecule_by_filename(new_fname) is None:
                    self._rename_file(target, new_fname)
            # SMILES change on a real molecule invalidates the existing geometry —
            # but NOT for imported (locked) coords: their geometry is the original
            # file, independent of any SMILES the user records for reference.
            if (field == "smiles" and target.gen_status == "ok"
                    and not target.coords_locked):
                target.generated = False
                target.gen_status = "pending"
                target.gen_error = None
            if field in ("charge", "mult"):
                if not target.smiles and geometry_edit.settle(target, self._atoms_of(target)):
                    self._suppress_field_writes = True
                    self.smiles_var.set(target.smiles)
                    self._suppress_field_writes = False
                    self._update_depiction(target.smiles)
            if field in ("smiles", "charge", "mult"):
                self._update_notes(target)
            if target.generated:
                self._sync_comments(target)
            self.app.mark_dirty()
            self._refresh_row(target)
        else:
            # Editing a draft — just store the filename literally; uniqueness check on commit.
            target.filename = new_fname

        # Auto-fill charge/mult from SMILES in draft mode, or on a freshly-added
        # row that hasn't been navigated away from yet (so "Add" then typing a
        # SMILES still auto-fills, even though the row is already committed).
        if field == "smiles" and (self._focus_filename is None
                                  or self._focus_filename == self._autofill_row):
            self._maybe_auto_charge_mult(target)
            self._maybe_annotate_mass(target)
            if self._focus_filename is not None:
                self._refresh_row(target)   # reflect the new charge/mult in the table

        # Live-update the 2D depiction when the SMILES changes.
        if field == "smiles":
            self._update_depiction(target.smiles or "")

    def _rename_file(self, mol, new):
        # type: (Molecule, str) -> None
        """Give `mol` another file name. Its planned calculations follow; once one
        of them is built, its files carry the name and it stays."""
        mine = [c for c in self.app.project.planned_calcs
                if c.molecule_filename == mol.filename]
        if any(c.exported or c.job_id or c.rundir for c in mine):
            self.app.set_status("'{}' keeps its file name: there are calculations built "
                                "under it.".format(mol.filename))
            return
        if self._autofill_row == mol.filename:
            self._autofill_row = new        # keep SMILES auto-fill alive
        for c in mine:
            c.molecule_filename = new
        mol.filename = new
        self._focus_filename = new

    def _fill_multiplicity(self, mol):
        # type: (Molecule) -> None
        """The charge of an imported structure was just entered: the lowest
        multiplicity that its electrons allow, unless the present one fits."""
        atoms = self._atoms_of(mol)
        if atoms:
            mol.multiplicity = species_mod.lowest_multiplicity(atoms, mol.charge)
            self._suppress_field_writes = True
            self.mult_var.set(str(mol.multiplicity))
            self._suppress_field_writes = False

    def _maybe_auto_charge_mult(self, target):
        # type: (Molecule) -> None
        """In draft mode, compute charge/mult from SMILES and update the form
        UNLESS the user has already touched those fields."""
        if not target.smiles:
            return
        if self._user_touched_charge and self._user_touched_mult:
            return
        charge, mult = coords_mod.smiles_charge_and_mult(target.smiles)
        if charge is None:
            return  # RDKit absent or SMILES unparseable; leave user's values
        self._suppress_field_writes = True
        try:
            if not self._user_touched_charge:
                self.charge_var.set(str(charge))
                target.charge = charge
            if not self._user_touched_mult:
                self.mult_var.set(str(mult))
                target.multiplicity = mult
        finally:
            self._suppress_field_writes = False

    # A managed "MW=<x> g/mol" token appended to the comment. Matched (with an
    # optional leading separator) so a SMILES edit REPLACES it rather than stacking
    # duplicates; the user's free-text comment is preserved around it.
    _MW_TOKEN_RE = re.compile(r"\s*;?\s*MW\s*=\s*[0-9.]+\s*g/mol", re.IGNORECASE)

    def _maybe_annotate_mass(self, target):
        # type: (Molecule) -> None
        """Record the SMILES molecular weight in the comment as a managed
        'MW=<x> g/mol' token. No-op if RDKit is absent or the SMILES won't parse,
        so a half-typed SMILES leaves the comment untouched."""
        if not target.smiles:
            return
        mw = coords_mod.smiles_mol_weight(target.smiles)
        if mw is None:
            return
        base = self._MW_TOKEN_RE.sub("", target.comment or "").strip().rstrip(";").strip()
        token = "MW={:.2f} g/mol".format(mw)
        new_comment = "{}; {}".format(base, token) if base else token
        if new_comment == (target.comment or ""):
            return
        self._suppress_field_writes = True
        try:
            self.comment_var.set(new_comment)
            target.comment = new_comment
        finally:
            self._suppress_field_writes = False

    def _current_target(self):
        # type: () -> Optional[Molecule]
        if self._focus_filename is not None:
            return self.app.project.molecule_by_filename(self._focus_filename)
        return self._draft

    def _refresh_row(self, mol):
        if self.tree.exists(mol.filename):
            self.tree.item(
                mol.filename,
                values=self._row_values(mol),
                tags=self._row_tags(mol),
            )
            self._update_charge_bar()
        else:
            self.refresh()

    def _row_values(self, mol):
        # type: (Molecule) -> tuple
        """Build the Treeview values tuple for one molecule, matching the configured
        column order (status, name, filename, smiles, charge, mult, lock)."""
        if mol.gen_status == "ok":
            status = "ok ({})".format(mol.method or "?")
        elif mol.gen_status == "failed":
            status = "failed"
        else:
            status = "pending"
        lock = "[x]" if getattr(mol, "locked", False) else "[ ]"
        smiles = mol.smiles or (
            "(outdated) " + mol.outdated_smiles if mol.outdated_smiles else "")
        charge = "?" if mol.charge_unknown else mol.charge
        return (status, mol.name, mol.filename, smiles, charge, mol.multiplicity, lock)

    def _row_tags(self, mol):
        # A locked row greys out (overriding the gen_status colour) so it's obvious.
        if getattr(mol, "locked", False):
            return ("locked",)
        if mol.charge_unknown:
            return ("nocharge",)
        if mol.gen_status == "ok" and mol.outdated_smiles:
            return ("check",)
        return (mol.gen_status,)

    def _update_row(self, mol):
        if self.tree.exists(mol.filename):
            self.tree.item(mol.filename, values=self._row_values(mol), tags=self._row_tags(mol))

    # ---------------------------------------------- molecules without a charge

    def _update_charge_bar(self):
        """The yellow line above the table. It comes with the first molecule whose
        charge is not known and goes with the last."""
        unknown = [m for m in self.app.project.molecules if m.charge_unknown]
        if not unknown:
            self.notices.hide("charge")
            return
        locked = sum(1 for m in unknown if getattr(m, "locked", False))
        one = len(unknown) == 1
        text = "{} has no charge yet (yellow). Its calculations are not built until it has " \
               "one.".format(_many(unknown)) if one else \
               "{} have no charge yet (yellow). Their calculations are not built until they " \
               "have one.".format(_many(unknown))
        if locked:
            text += " {} locked.".format("It is" if one else "{} of them {}".format(
                locked, "is" if locked == 1 else "are"))
        if self.notices.text("charge") != text:
            self.notices.show("charge", text, [("Set charges...", self.on_set_charges)],
                              kind="yellow", close=False)

    def on_set_charges(self):
        """The charge window for all molecules whose charge is not known."""
        mols = [m for m in self.app.project.molecules
                if m.charge_unknown and not getattr(m, "locked", False)]
        if not mols:
            self.app.set_status("The molecules without a charge are locked. Ctrl+L unlocks the "
                                "selected rows.")
            return
        files = [self._read_file_of(m) for m in mols]
        atoms = [a for a, _comment in files]
        answers = charge_dialog.ask_charges(
            self, [{"name": m.name or m.filename, "atoms": a,
                    "note": species_mod.read_comment(comment).get("file_comment") or m.comment}
                   for m, (a, comment) in zip(mols, files)],
            "Set charges",
            "Neither the files nor a SMILES say which charge these molecules have. The "
            "multiplicity follows the number of electrons until you type one. A molecule left "
            "empty stays yellow.", later="Cancel")
        given = [(m, a, q, mult) for m, a, (q, mult) in zip(mols, atoms, answers)
                 if q is not None and any(x is m for x in self.app.project.molecules)]
        if given:
            self._give_charges(given)
            self.app.set_status("Set the charge of {}.".format(_many([g[0] for g in given])))

    def _give_charges(self, given):
        # type: (list) -> None
        """`given`: (molecule, its atoms, charge, multiplicity)."""
        with self._step("charge of {}".format(_many([g[0] for g in given]))):
            for mol, atoms, charge, mult in given:
                mol.charge, mol.multiplicity, mol.charge_unknown = charge, mult, False
                geometry_edit.settle(mol, atoms)
        for mol, _atoms, _charge, _mult in given:
            self.geometry_changed(mol)
            self.trips.charge_given(mol)

    def _toggle_lock_selected(self, _event=None):
        """Ctrl+L: lock the selected molecules, or unlock them if they're all locked."""
        mols = [self.app.project.molecule_by_filename(i) for i in self.tree.selection()]
        mols = [m for m in mols if m is not None]
        if not mols:
            return "break"
        target = not all(getattr(m, "locked", False) for m in mols)
        with self._step("{} of {}".format("lock" if target else "unlock", _many(mols))):
            for m in mols:
                m.locked = target
                self._update_row(m)
        self._update_charge_bar()
        self.app.mark_dirty()
        self._refresh_lock_form_state()
        self.app.set_status("{} {} molecule(s).".format(
            "Locked" if target else "Unlocked", len(mols)))
        return "break"

    def _lock_press(self, event):
        # Click on a Lock cell: flip it and start a drag-paint at that value. Return
        # "break" so the click doesn't also change the row selection.
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        if self.tree.identify_column(event.x) != self._lock_col_id:
            return None
        mol = self.app.project.molecule_by_filename(self.tree.identify_row(event.y))
        if mol is None:
            return None
        self._lock_paint = not getattr(mol, "locked", False)
        self._lock_painting = True
        self._lock_strokes += 1
        self._paint_lock(mol)
        self._refresh_lock_form_state()
        return "break"

    def _paint_lock(self, mol):
        with self._step("change of locks", key=("lock", self._lock_strokes), within=None):
            mol.locked = self._lock_paint
        self._update_row(mol)
        self._update_charge_bar()
        self.app.mark_dirty()

    def _lock_motion(self, event):
        if not self._lock_painting:
            return None
        mol = self.app.project.molecule_by_filename(self.tree.identify_row(event.y))
        if mol is not None and getattr(mol, "locked", False) != self._lock_paint:
            self._paint_lock(mol)
        return "break"

    def _lock_release(self, _event):
        if self._lock_painting:
            self._lock_painting = False
            return "break"
        return None

    # --------------------------------------------------------- drag-to-reorder

    def _drag_start(self, event):
        """Arm a potential row drag. Returns None so the normal click-selection still
        happens; the drag only 'takes' once the pointer moves past a small threshold."""
        self._drag_item = None
        self._drag_moved = False
        self._drag_y0 = event.y
        # Reordering only makes sense in insertion order — a column sort imposes its
        # own order, so don't reorder then (the release says how to clear it).
        if self._sort_col is not None:
            return None
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        row = self.tree.identify_row(event.y)
        if not row or row.startswith("__"):
            return None
        self._drag_item = row
        return None

    def _drag_motion(self, event):
        """Note that a drag is in progress. We deliberately do NOT reposition rows
        per motion event — that redraw-per-event storm lags out over a remote X11
        framebuffer (ThinLinc). The actual reorder happens once, on release, from the
        drop position. Returns 'break' while armed to suppress the Treeview's native
        band-selection (which would otherwise multi-select as the pointer moves)."""
        if not self._drag_item or self._lock_painting:
            return None
        if abs(event.y - getattr(self, "_drag_y0", event.y)) > 4:
            if not self._drag_moved:
                self._drag_moved = True
                try:
                    self.tree.configure(cursor="hand2")   # visual "dragging" cue
                except tk.TclError:
                    pass
        if self._drag_moved:
            # A thin insertion line at the drop gap (like the Transform op editor) —
            # ONE place() per motion, no tree mutation, so it's ThinLinc-safe.
            self._show_reorder_line(event.y)
        return "break"

    def _show_reorder_line(self, y):
        """Place a 2px insertion line at the row gap nearest y (before the upper
        half of a row, after the lower half; past the last row = the end)."""
        line = getattr(self, "_reorder_line", None)
        if line is None or not line.winfo_exists():
            line = tk.Frame(self.tree, height=2, bg="#1f6fb2")
            self._reorder_line = line
        kids = [i for i in self.tree.get_children("") if not i.startswith("__")]
        if not kids:
            return
        row = self.tree.identify_row(y)
        if not row or row.startswith("__"):
            bb = self.tree.bbox(kids[-1])
            ly = (bb[1] + bb[3]) if bb else 0
        else:
            bb = self.tree.bbox(row)
            if not bb:
                return
            ly = bb[1] if y < bb[1] + bb[3] / 2 else bb[1] + bb[3]
        line.place(in_=self.tree, x=0, relwidth=1.0, y=max(0, ly - 1))

    def _hide_reorder_line(self):
        line = getattr(self, "_reorder_line", None)
        if line is not None and line.winfo_exists():
            line.place_forget()

    def _drag_release(self, event):
        """On drop, move the grabbed row to the drop position and renumber. Uses the
        release Y (not accumulated motion) so it survives coalesced/dropped motion
        events over the remote link; a move past the press point counts as a drag even
        if no intermediate <B1-Motion> arrived."""
        item = self._drag_item
        moved = self._drag_moved or abs(event.y - getattr(self, "_drag_y0", event.y)) > 4
        self._drag_item = None
        self._drag_moved = False
        self._hide_reorder_line()
        try:
            self.tree.configure(cursor="")
        except tk.TclError:
            pass
        if not (item and moved):
            return None
        order = [i for i in self.tree.get_children("") if not i.startswith("__")]
        if item not in order:
            return None
        order.remove(item)
        target = self.tree.identify_row(event.y)
        if target and target in order:
            insert_at = order.index(target)
            try:                       # dropped on the lower half of a row → after it
                bx = self.tree.bbox(target)
                if bx and event.y > bx[1] + bx[3] / 2:
                    insert_at += 1
            except (tk.TclError, TypeError):
                pass
            order.insert(insert_at, item)
        else:
            order.append(item)         # dropped past the last row → end
        self._apply_new_order(order, keep_focus=item)
        return "break"

    def _move_focused(self, delta):
        """Alt+Up / Alt+Down: move the focused (or selected) row one step and renumber.
        A keyboard alternative to drag that's fully reliable over remote/ThinLinc, where
        drag events can be finicky."""
        if self._sort_col is not None:
            self.app.set_status("The table is sorted. Click the sorted heading until its arrow "
                                "is gone, then the rows can be moved.")
            return "break"
        order = [i for i in self.tree.get_children("") if not i.startswith("__")]
        cur = self._focus_filename if self._focus_filename in order else None
        if cur is None:
            sel = [i for i in self.tree.selection() if i in order]
            cur = sel[0] if sel else None
        if cur is None:
            return "break"
        i = order.index(cur)
        j = i + delta
        if j < 0 or j >= len(order):
            return "break"
        order.insert(j, order.pop(i))
        self._apply_new_order(order, keep_focus=cur)
        return "break"

    def _apply_new_order(self, ordered_filenames, keep_focus=None):
        """Reorder project.molecules to the given filename order, then renumber the
        filenames 000.. top to bottom (when safe). Refreshes this + dependent tabs."""
        by_fn = {m.filename: m for m in self.app.project.molecules}
        new_list = [by_fn[f] for f in ordered_filenames if f in by_fn]
        for m in self.app.project.molecules:      # keep any stragglers (defensive)
            if m not in new_list:
                new_list.append(m)
        with self._step("new order of the molecules"):
            self.app.project.molecules = new_list
            remap = self._renumber_molecules()
        self.app.mark_dirty()
        if keep_focus is not None:
            self._focus_filename = remap.get(keep_focus, keep_focus)
        self.refresh()
        self.app.refresh_all_tabs()   # calcs reference molecules by filename
        n = len(new_list)
        if remap:
            self.app.set_status("Reordered and renumbered {} molecule(s) (000..).".format(n))
        else:
            self.app.set_status("Reordered {} molecule(s).".format(n))

    def _renumber_molecules(self):
        # type: () -> dict
        """Reassign molecule filenames to sequential zero-padded numerics (000, 001,
        ...) top to bottom — the fixed %03d convention — renaming the XYZ_INI .xyz
        files on disk and updating planned-calc references. Returns {old: new} for the
        names that changed (empty dict when nothing changed or it was skipped).

        Skipped entirely if any planned calculation is already exported or submitted:
        those are keyed to the current filename on disk (rundir, .inp/.slurm/.gbw), so
        renaming would orphan them. In that case only the row order changes."""
        mols = self.app.project.molecules
        for c in self.app.project.planned_calcs:
            if c.exported or c.job_id or c.rundir:
                return {}
        if self.trips.any_open:
            # The editor saves to the old file name; another molecule may have
            # that name after renumbering.
            return {}
        desired = ["{:03d}".format(i) for i in range(len(mols))]
        remap = {m.filename: new for m, new in zip(mols, desired) if m.filename != new}
        if not remap:
            return {}
        root = self.app.project.root()
        tag = ".reorder-{}.tmp".format(uuid.uuid4().hex[:8])
        # Phase 1: stage each changing molecule's .xyz to a unique temp path, so a
        # permutation (e.g. swapping 000<->001) can't clobber a name in flight.
        plan = []  # (mol, new_name, tmp_abs_or_None, final_abs, final_rel)
        for m, new in zip(mols, desired):
            if m.filename == new:
                continue
            final_abs = os.path.join(root, "XYZ_INI", new + ".xyz")
            final_rel = os.path.relpath(final_abs, root).replace("\\", "/")
            tmp_abs = None
            if m.xyz_path:
                old_abs = (m.xyz_path if os.path.isabs(m.xyz_path)
                           else os.path.join(root, m.xyz_path))
                if os.path.isfile(old_abs):
                    tmp_abs = old_abs + tag
                    try:
                        os.replace(old_abs, tmp_abs)
                        self.app.history.move(old_abs, final_abs)
                    except OSError:
                        tmp_abs = None
            plan.append((m, new, tmp_abs, final_abs, final_rel))
        # Phase 2: assign the new names and move the staged files into place.
        for m, new, tmp_abs, final_abs, final_rel in plan:
            m.filename = new
            if tmp_abs is not None:
                try:
                    os.makedirs(os.path.dirname(final_abs) or ".", exist_ok=True)
                    os.replace(tmp_abs, final_abs)
                    m.xyz_path = final_rel
                except OSError:
                    # Keep the reference valid even if the final move failed.
                    m.xyz_path = os.path.relpath(tmp_abs, root).replace("\\", "/")
        # Repoint planned-calc references (safe: none are exported — guarded above).
        for c in self.app.project.planned_calcs:
            if c.molecule_filename in remap:
                c.molecule_filename = remap[c.molecule_filename]
            gs = c.geometry_source or ""
            if gs.startswith("file:"):
                for old, new in remap.items():
                    token = "XYZ_INI/{}.xyz".format(old)
                    if token in gs:
                        c.geometry_source = gs.replace(
                            token, "XYZ_INI/{}.xyz".format(new))
                        break
        return remap

    def on_add(self):
        """Create a new molecule row immediately, select it, and focus the Name
        field so it can be edited right away — one press yields one real, editable
        row. If the user had typed into the form without a row selected (an
        uncommitted draft), that draft becomes the new row; otherwise a fresh blank
        row is created, with the filename doubling as the initial name."""
        draft = self._draft
        has_content = draft is not None and any([
            (draft.name or "").strip(),
            (draft.smiles or "").strip(),
            (draft.gen_smiles or "").strip(),
            (draft.comment or "").strip(),
        ])
        if has_content:
            mol = draft
            fname = (mol.filename or "").strip() or self._next_numeric_filename()
        else:
            fname = self._next_numeric_filename()
            # Name defaults to the filename so the row isn't blank; the focused Name
            # field is select-all'd, so the first keystroke replaces it.
            mol = Molecule(name=fname, filename=fname)
        mol.filename = self._unique_filename(fname)
        with self._step("new molecule '{}'".format(mol.filename)):
            self.app.project.molecules.append(mol)
        self.app.mark_dirty()
        self._draft = None
        self._focus_filename = mol.filename
        self._autofill_row = mol.filename
        self._user_touched_charge = False
        self._user_touched_mult = False
        self.refresh()   # inserts the row and selects it (focus_filename is set)
        self._focus_name_field()
        self.app.set_status("Added molecule '{}'. Edit its details on the right.".format(mol.filename))

    def _focus_name_field(self):
        """Put keyboard focus in the Name entry with its text selected, so the user
        can type the new molecule's name immediately (first keystroke replaces the
        default filename-name)."""
        try:
            self._name_entry.focus_set()
            self._name_entry.select_range(0, tk.END)
            self._name_entry.icursor(tk.END)
        except (tk.TclError, AttributeError):
            pass

    def _next_numeric_filename(self, width=3):
        # type: (int) -> str
        """Next zero-padded numeric filename not already in the project.
        Picks max(existing numerics) + 1 so deletions don't backfill — keeps
        numbering monotonic. Non-numeric filenames are ignored."""
        max_n = -1
        for m in self.app.project.molecules:
            try:
                n = int(m.filename)
                if n > max_n:
                    max_n = n
            except (ValueError, TypeError):
                pass
        fmt = "{{:0{}d}}".format(width)
        return fmt.format(max_n + 1)

    def on_remove(self):
        selected = list(self.tree.selection())
        if not selected:
            messagebox.showinfo("No selection", "Select one or more molecules to remove.")
            return
        # Locked molecules are protected — drop them from the removal set with a note.
        locked = [i for i in selected
                  if getattr(self.app.project.molecule_by_filename(i), "locked", False)]
        if locked:
            selected = [i for i in selected if i not in locked]
            if not selected:
                messagebox.showinfo(
                    "Locked",
                    "{} selected molecule(s) are locked. Unlock them (Ctrl+L or the Lock "
                    "column) before removing.".format(len(locked)))
                return
            messagebox.showinfo(
                "Locked",
                "{} locked molecule(s) will be kept; removing the other {}.".format(
                    len(locked), len(selected)))
        n = len(selected)
        if n == 1:
            mol = self.app.project.molecule_by_filename(selected[0])
            prompt = "Remove '{}'?".format(mol.name if mol else selected[0])
        else:
            prompt = "Remove {} selected molecules?".format(n)
        sel_set = set(selected)
        calcs = [c for c in self.app.project.planned_calcs if c.molecule_filename in sel_set]
        if calcs:
            prompt += "\n\n{} with {} will be removed too.".format(
                "1 calculation" if len(calcs) == 1 else "{} calculations".format(len(calcs)),
                "it" if n == 1 else "them")
        if not messagebox.askyesno("Remove molecules", prompt):
            return
        with self._step("removal of {}".format(_many(selected))):
            self.app.project.molecules = [
                m for m in self.app.project.molecules if m.filename not in sel_set]
            self.app.project.planned_calcs = [
                c for c in self.app.project.planned_calcs if c.molecule_filename not in sel_set]
        self._focus_filename = None
        self.app.mark_dirty()
        self.app.refresh_all_tabs()
        self.app.set_status("Removed {}. Ctrl+Z brings {} back.".format(
            _many(selected), "it" if n == 1 else "them"))

    def on_generate(self):
        selected = list(self.tree.selection())
        if len(selected) > 1:
            # Bulk generate selected. Skip imported (locked) coords — they're the
            # original geometry and must not be overwritten by SMILES generation.
            mols = [self.app.project.molecule_by_filename(f) for f in selected]
            mols = [m for m in mols if m is not None and m.smiles and not m.coords_locked]
            if not mols:
                messagebox.showinfo("Nothing to generate",
                                    "None of the selected molecules has a SMILES to generate "
                                    "from (imported structures are locked to their original "
                                    "coordinates).")
                return
            failures = self._generate_several(mols)
            self.refresh()
            if failures:
                messagebox.showwarning("Some generations failed", "Failed for:\n" + "\n".join(failures))
            else:
                self.app.set_status("Generated XYZ for {} molecules.".format(len(mols)))
            return
        if self._focus_filename is None:
            # Drafting mode — commit the draft first if it has any SMILES content.
            if self._draft is None or not (self._draft.smiles or "").strip():
                messagebox.showinfo("No molecule", "Type a SMILES into the form first, or select an existing molecule.")
                return
            self.on_add()  # commits the draft as a real row and selects it
            if not self.app.project.molecules:
                return
            mol = self.app.project.molecules[-1]
        else:
            mol = self.app.project.molecule_by_filename(self._focus_filename)
            if mol is None:
                return
        self._generate_one(mol, interactive=True)

    def on_generate_all(self):
        # Only true 'pending' rows — leave 'failed' alone (they need user
        # intervention: edit SMILES, set a gen_smiles swap, or import .xyz).
        # To retry a failed row, the user can select it and press Ctrl+Enter,
        # or edit its SMILES (which resets it to pending and then this picks
        # it up on the next run).
        pending = [m for m in self.app.project.molecules
                   if m.gen_status == "pending" and m.smiles and not m.coords_locked]
        if not pending:
            messagebox.showinfo("Nothing to do",
                                "No molecules with status 'pending' have a SMILES to generate from.")
            return
        failures = self._generate_several(pending)
        self.refresh()
        if failures:
            messagebox.showwarning(
                "Some generations failed",
                "Failed for:\n" + "\n".join(failures),
            )
        else:
            self.app.set_status("Generated XYZ for {} molecules.".format(len(pending)))

    def _generate_several(self, mols):
        # type: (List[Molecule]) -> List[str]
        """Coordinates for all of `mols`, as one step. Returns the names that failed."""
        with self._step("coordinates of {}".format(_many(mols))):
            return [m.name for m in mols if not self._generate_one(m, interactive=False)]

    def _generate_one(self, mol, interactive):
        # type: (Molecule, bool) -> bool
        # Coordinates imported from a file are the original geometry — never
        # overwrite them by re-generating from SMILES. (To use SMILES instead,
        # delete this entry and add a fresh one.) Leave status untouched.
        if mol.coords_locked:
            if interactive:
                origin = {"edited": "was edited in a 3D editor",
                          "drawn": "was drawn in a 3D editor"}.get(
                    mol.method, "was imported from a file")
                messagebox.showinfo(
                    "Generation blocked",
                    "The geometry of '{}' {}, so it is not overwritten by one made from the "
                    "SMILES.\n\nTo start from the SMILES instead, add it as a new molecule."
                    .format(mol.name or mol.filename, origin))
            return False
        with self._step("coordinates of '{}'".format(mol.filename)):
            problem = self._make_coordinates(mol)
        self.app.mark_dirty()
        if problem is not None:
            if interactive:
                messagebox.showerror(*problem)
            return False
        if interactive:
            self.refresh()
            note = " [via gen_smiles swap]" if mol.gen_smiles else ""
            self.app.set_status("Generated {} ({}){}.".format(mol.xyz_path, mol.method, note))
        return True

    def _make_coordinates(self, mol):
        # type: (Molecule) -> Optional[tuple]
        """Write the .xyz of `mol` from its SMILES. None, or (title, text) of what
        went wrong."""
        # Use the alternate gen_smiles if set (metal-swap hack), else the real SMILES.
        gen_was_used = bool((mol.gen_smiles or "").strip())
        smiles_for_gen = (mol.gen_smiles or "").strip() or mol.smiles
        if not smiles_for_gen:
            mol.gen_status = "failed"
            mol.gen_error = "No SMILES to generate from."
            return "No SMILES", mol.gen_error
        # When the user supplied a gen_smiles, they're doing a deliberate
        # workaround (typically a metal-swap). OpenBabel's UFF embed butchers
        # ringed systems — falling back to it would silently produce a worse
        # geometry that masks the original RDKit failure. Force RDKit-only in
        # that case so the user sees the real error.
        out_path = os.path.join(self.app.project.root(), "XYZ_INI", mol.filename + ".xyz")
        try:
            atoms, method = coords_mod.smiles_to_xyz(
                smiles_for_gen, prefer_rdkit_only=gen_was_used,
            )
        except coords_mod.CoordGenError as e:
            mol.generated = False
            mol.gen_status = "failed"
            mol.gen_error = str(e)
            return "Generation failed", str(e)
        except ImportError as e:
            mol.generated = False
            mol.gen_status = "failed"
            mol.gen_error = "Missing dependency: " + str(e)
            return ("Missing dependency",
                    "Install rdkit and/or openbabel:\n  pip install --user rdkit "
                    "openbabel-wheel\n\n{}".format(e))
        mol.method = method
        metadata = mol.xyz_metadata()
        if mol.gen_smiles:
            metadata["gen_note"] = "Coords generated from gen_smiles (e.g. metal-swap hack); atoms may need manual edit before ORCA."
        self.app.history.file(out_path)
        coords_mod.write_xyz(out_path, atoms, metadata)
        mol.generated = True
        mol.gen_status = "ok"
        mol.gen_error = None
        mol.xyz_path = os.path.relpath(out_path, self.app.project.root()).replace("\\", "/")
        return None

    def on_import_files(self):
        """Import one or many structure files (multi-select). Any format OpenBabel/
        RDKit can read is converted to .xyz; .xyz is read natively."""
        paths = filedialog.askopenfilenames(
            title="Import structure files",
            filetypes=coords_mod.import_dialog_filetypes(),
        )
        if not paths:
            return
        self._import_paths(list(paths))

    def on_import_folder(self):
        """Import every supported structure file in a chosen folder."""
        d = filedialog.askdirectory(title="Import all structure files from folder")
        if not d:
            return
        try:
            names = sorted(os.listdir(d))
        except OSError as e:
            messagebox.showerror("Import folder", str(e))
            return
        paths = [os.path.join(d, n) for n in names
                 if os.path.isfile(os.path.join(d, n))
                 and (coords_mod.is_supported_import_file(n)
                      or coords_mod.is_smiles_list_file(n))]
        if not paths:
            messagebox.showinfo(
                "Import folder",
                "No supported coordinate or SMILES-list files found in\n{}\n\n"
                "Supported: {}".format(
                    d, ", ".join([ext for ext, _f, _l in coords_mod.SUPPORTED_IMPORT_FORMATS]
                                 + [ext for ext, _l in coords_mod.SMILES_LIST_FORMATS])))
            return
        self._import_paths(paths)

    def _import_paths(self, paths):
        """Shared batch importer: read each file (converting non-xyz formats), let
        the user pick one / several / all structures from a multi-record file
        (once, or remembered for the rest of the batch), write XYZ_INI/<name>.xyz per
        chosen structure, and add a Molecule. One refresh + status at the end, and
        one undo step."""
        self.notices.hide("import")
        errors = []
        listed = []               # (SMILES, name) from SMILES-list files
        found = []                # type: List[_Found]
        remembered_spec = None    # raw index spec ("all", "0,2", "-1", ...) reused for the batch
        for path in paths:
            base_name = os.path.basename(path)
            # SMILES-list files (.smi/.smiles/.csv) hold SMILES, not coordinates:
            # add them as pending molecules to GENERATE, not locked structures.
            if coords_mod.is_smiles_list_file(path):
                try:
                    listed.extend(coords_mod.read_smiles_file(path))
                except Exception as e:
                    errors.append("{}: {}".format(base_name, e))
                continue
            try:
                structs = coords_mod.read_structures(path)
            except Exception as e:
                errors.append("{}: {}".format(base_name, e))
                continue
            n = len(structs)
            if n == 1:
                indices = [0]
            else:
                spec = remembered_spec
                if spec is None:
                    res = ConformerSelectDialog(self, base_name, n).result
                    if res is None:
                        continue          # user skipped this file
                    spec, remember = res
                    if remember:
                        remembered_spec = spec
                indices = coords_mod.parse_structure_selection(spec, n)
                if not indices:
                    errors.append("{}: no valid structure index in '{}' (file has {})".format(
                        base_name, spec, n))
                    continue
            base = re.sub(r"[^A-Za-z0-9_.-]+", "_",
                          os.path.splitext(base_name)[0]) or "mol"
            multi = n > 1
            comments = []
            if path.lower().endswith(".xyz"):
                try:
                    comments = coords_mod.read_xyz_comments(path)
                except OSError:
                    pass
            for idx in indices:
                atoms, meta = structs[idx]
                if not atoms:
                    errors.append("{} [#{}]: structure has no atoms".format(base_name, idx))
                    continue
                found.append(_Found(
                    atoms, meta, comments[idx] if idx < len(comments) else "",
                    stem=imported_stem(base, idx, multi),
                    origin=imported_comment(base_name, idx, multi), source=path,
                    label=base_name + (" #{}".format(idx) if multi else "")))
        species = self._charges_of(found)
        with self._step("import") as step:
            names = self._add_smiles_entries(listed)
            more, charges = self._add_structures(found, species, errors)
            names += more
            step.label = "import of {}".format(_many(names))
        if names:
            self.app.mark_dirty()
            self.refresh()
            self.select_rows(names[:1])
        self.app.set_status("Imported {}.{}{}".format(
            _many(names), charges, " {} failed.".format(len(errors)) if errors else ""))
        self._report_errors("import", errors, "could not be imported")

    def _report_errors(self, key, errors, what):
        # type: (str, List[str], str) -> None
        """Say in a line above the table what went wrong, with the full list behind
        a button."""
        if not errors:
            self.notices.hide(key)
            return
        if len(errors) == 1:
            self.notices.show(key, "1 structure {}. {}".format(what, errors[0]))
            return
        self.notices.show(key, "{} structures {}.".format(len(errors), what), [
            ("Show...", lambda: TextReportWindow(
                self, "What {}".format(what), "\n".join(errors),
                save_dir=self.app.project.root(), save_name="not_imported.txt"))])

    def _charges_of(self, found):
        # type: (List[_Found]) -> list
        """(charge or None, multiplicity, source) of each structure. One that says
        nothing about its charge is asked about; several are not, so that a batch
        is not held up: they come in as they are, in yellow, with a line above
        the table that opens the charge window for all of them."""
        species = [species_mod.charge_and_multiplicity(f.atoms, f.info) for f in found]
        silent = [i for i, (q, _m, _src) in enumerate(species) if q is None]
        if len(silent) == 1:
            i = silent[0]
            (q, m), = charge_dialog.ask_charges(
                self, [{"name": found[i].label, "atoms": found[i].atoms,
                        "note": found[i].comment}],
                "Charge not given",
                "This file does not say which charge the structure has, and there is no SMILES "
                "to read it from. Please enter it here. If you leave it empty, the molecule is "
                "marked in yellow and not built until it has a charge.")
            species[i] = (q, m if q is not None else species[i][1], "user")
        return species

    def _add_structures(self, found, species, errors):
        # type: (List[_Found], list, list) -> tuple
        """Add structures read from files or the clipboard as molecules, with the
        charges from _charges_of. Returns (file names, what to say about the
        charges)."""
        root = self.app.project.root()
        names, unknown, read = [], 0, 0
        for f, (charge, mult, _src) in zip(found, species):
            fname = self._unique_filename(f.stem or self._next_numeric_filename())
            target = os.path.join(root, "XYZ_INI", fname + ".xyz")
            info = f.info
            # If the stored name is just the SMILES (common for structures the app
            # generated from SMILES), don't echo it in the Name column; the SMILES
            # still shows in its own column.
            name = info.get("name")
            if name and name == info.get("smiles"):
                name = None
            mol = Molecule(
                name=str(name or fname),
                filename=fname,
                smiles=info.get("smiles"),
                gen_smiles=info.get("gen_smiles"),
                charge=charge if charge is not None else 0,
                multiplicity=mult,
                charge_unknown=charge is None,
                # Where it came from, unless the file has a comment of its own.
                comment=str(info.get("comment") or f.origin),
                generated=True,
                gen_status="ok",
                method="imported",
                coords_locked=True,   # the imported .xyz is the original: SMILES
                                      # generation must not overwrite it
                xyz_path=os.path.relpath(target, root).replace("\\", "/"),
            )
            # A file that is already where it would be copied to (a project started
            # in the folder whose XYZ_INI it is) stays as it is.
            in_place = bool(f.source) and (os.path.normcase(os.path.abspath(target))
                                           == os.path.normcase(os.path.abspath(f.source)))
            if not in_place:
                meta = dict(info)
                meta.pop("charge", None)
                meta.pop("multiplicity", None)
                meta.update(mol.xyz_metadata())
                try:
                    self.app.history.file(target)
                    self.app.history.wrote(target, coords_mod.write_xyz(target, f.atoms, meta))
                except Exception as e:
                    errors.append("{}: write failed: {}".format(f.label, e))
                    continue
            self.app.project.molecules.append(mol)
            names.append(fname)
            unknown += charge is None
            read += f.charge_from_text
        say = ""
        if read:
            say += " Charge of {} read from the text of the comment line.".format(read)
        if unknown:
            say += " {} without a charge (yellow).".format(unknown)
        return names, say

    def _unique_filename(self, base):
        """A molecule filename not already used in the project (base, base_2, ...)."""
        fname = base
        i = 2
        while self.app.project.molecule_by_filename(fname):
            fname = "{}_{}".format(base, i)
            i += 1
        return fname

    def _update_preview(self, mol):
        # Keep the structure depiction in sync with the previewed molecule.
        self._update_depiction(mol.smiles or "")
        if not mol.smiles and mol.outdated_smiles:
            self.depict_label.configure(text="(the old SMILES no longer fits the geometry)")
        if mol.gen_status == "failed":
            err = mol.gen_error or "(no error message recorded)"
            self._set_preview(
                "Coordinate generation FAILED for this molecule.\n\n"
                "{}\n\n"
                "What to try next:\n"
                "  - Verify the SMILES parses (paste into ChemDraw / Avogadro).\n"
                "  - For exotic metal complexes, set a 'Coord-gen SMILES' that swaps the\n"
                "    metal for one RDKit knows (Mg often works); manually swap back in the\n"
                "    resulting .xyz, ORCA's OPT will relax the bond lengths.\n"
                "  - Or import a pre-built .xyz from Avogadro/ChemDraw via 'Import .xyz...'.".format(err)
            )
            return
        if not mol.generated or not mol.xyz_path:
            self._set_preview("(not generated yet — click Generate XYZ)")
            return
        abs_path = mol.xyz_path
        if not os.path.isabs(abs_path):
            abs_path = os.path.join(self.app.project.root(), abs_path)
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                text = f.read()
        except IOError as e:
            text = "(failed to read XYZ: {})".format(e)
        if mol.coords_locked:
            text = "# kept as they are (not made from the SMILES again)\n" + text
        self._set_preview(text)

    def _set_preview(self, text):
        self.preview.configure(state=tk.NORMAL)
        self.preview.delete("1.0", tk.END)
        self.preview.insert("1.0", text)
        self.preview.configure(state=tk.DISABLED)

    def _depict_size(self):
        # type: () -> tuple
        """Current draw size from the panel, bucketed to the nearest 40px so
        minor resizes reuse cached renders. RDKit fits the molecule into this
        box preserving aspect, so a wide box gets a wide-fitted structure and a
        tall box a tall-fitted one — no clipping either way."""
        try:
            w = self.depict_label.winfo_width()
            h = self.depict_label.winfo_height()
        except tk.TclError:
            w = h = 0
        if w < 40 or h < 40:
            return (360, 240)  # not laid out yet — sensible default
        bucket = lambda v: max(120, int(round(v / 40.0)) * 40)
        return (bucket(w - 8), bucket(h - 8))

    def _update_depiction(self, smiles):
        # type: (str) -> None
        """Show the 2D structure for the given SMILES, scaled to fit the panel.
        Cached by (smiles, width, height) so revisiting a molecule at the same
        panel size is an instant dict lookup."""
        smi = (smiles or "").strip()
        self._current_depict_smiles = smi
        if not smi:
            self._depict_image = None
            self.depict_label.configure(image="", text="(no structure)")
            return
        w, h = self._depict_size()
        key = (smi, w, h)
        cached = self._depict_cache.get(key)
        if cached is not None:
            self._depict_image = cached
            self.depict_label.configure(image=cached, text="")
            return
        img, err = smiles_to_photoimage(smi, size=(w, h), master=self.depict_label)
        if img is not None:
            self._cache_put(key, img)
            self._depict_image = img
            self.depict_label.configure(image=img, text="")
        else:
            self._depict_image = None
            self.depict_label.configure(image="", text=err or "(no structure)")

    def _on_depict_resize(self, event):
        # Debounce: re-render the current structure at the new size after the
        # user stops dragging the sash / resizing the window.
        if self._depict_resize_after is not None:
            try:
                self.after_cancel(self._depict_resize_after)
            except Exception:
                pass
        self._depict_resize_after = self.after(150, self._rerender_current_depiction)

    def _rerender_current_depiction(self):
        self._depict_resize_after = None
        if not self.winfo_exists():
            return
        if self._current_depict_smiles:
            self._update_depiction(self._current_depict_smiles)

    def _init_vpane_sash(self):
        if not self.winfo_exists():
            return
        try:
            self._vpaned.update_idletasks()
            h = self._vpaned.winfo_height()
            if h > 50:
                self._vpaned.sashpos(0, int(h * 2 / 3))
            else:
                # Pane not sized yet; try again shortly.
                self.after(200, self._init_vpane_sash)
        except tk.TclError:
            pass

    def _cache_put(self, key, img):
        # Soft cap to bound memory; depictions are cheap to regenerate if evicted.
        if len(self._depict_cache) > 400:
            self._depict_cache.clear()
        self._depict_cache[key] = img

    def _prerender_depictions(self):
        """Warm the depiction cache for all generated molecules in the
        background at the current panel size, so even the first click on a row
        is instant. Renders one per idle tick to keep the UI responsive."""
        w, h = self._depict_size()
        pending = []
        seen = set()
        for m in self.app.project.molecules:
            smi = (m.smiles or "").strip()
            key = (smi, w, h)
            if smi and key not in self._depict_cache and smi not in seen:
                seen.add(smi)
                pending.append(smi)
        self._prerender_queue = pending
        if pending and not self._prerendering:
            self._prerendering = True
            self.after(100, self._prerender_step)

    def _prerender_step(self):
        if not self.winfo_exists():
            self._prerendering = False
            return
        if not self._prerender_queue:
            self._prerendering = False
            return
        smi = self._prerender_queue.pop(0)
        w, h = self._depict_size()
        key = (smi, w, h)
        if key not in self._depict_cache:
            img, _ = smiles_to_photoimage(smi, size=(w, h), master=self.depict_label)
            if img is not None:
                self._cache_put(key, img)
        if self._prerender_queue:
            try:
                self.after(60, self._prerender_step)
            except tk.TclError:
                self._prerendering = False
        else:
            self._prerendering = False

    # ------------------------------------------------- geometry: edit, draw, view

    def _on_double_click(self, event):
        if self.tree.identify_column(event.x) == self._lock_col_id:
            return None
        mol = self.app.project.molecule_by_filename(self.tree.identify_row(event.y))
        if mol is not None:
            self.open_geometry(mol)
        return "break"

    def _geometry_editor(self):
        # type: () -> Optional[str]
        """The program for the round trip, or None if none is set up on this
        machine that can save an edited geometry (the gateway has molden only)."""
        for key, as_editor in (("editor_3d_path", True), ("avogadro_path", True),
                               ("viewer_3d_path", False)):
            program = extprog_mod.strip_path_quotes(config_mod.get(key, "") or "")
            if program and (os.path.isfile(program) or _on_path(program)) and \
                    roundtrip_mod.can_edit_geometry(program, as_editor):
                return program
        return None

    def open_geometry(self, mol):
        # type: (Molecule) -> None
        """Open a molecule in the 3D editor; what is saved there comes back by itself
        (ui/geometry_trip.py). Without coordinates the editor opens so that the
        geometry can be drawn. View-only for a locked molecule, and where no
        program is set that can save a geometry back."""
        has_xyz = bool(mol.generated and mol.xyz_path)
        if getattr(mol, "locked", False):
            if has_xyz:
                self._view_geometry(mol)
                self.app.set_status("'{}' is locked, so it was opened to view only. Ctrl+L "
                                    "unlocks it.".format(mol.filename))
            else:
                self.app.set_status("'{}' is locked. Unlock it with Ctrl+L to give it a "
                                    "geometry.".format(mol.filename))
            return
        if self.trips.running(mol):
            self.trips.flash(mol)
            self.app.set_status("'{}' is already open in {}.".format(
                mol.filename, self.trips.of(mol).editor))
            return
        program = self._geometry_editor()
        if program is None:
            if has_xyz:
                self._view_geometry(mol)
                self.app.set_status("Opened to view only: no 3D editor is set under "
                                    "Settings > External programs.")
            else:
                self.app.set_status(
                    "'{}' has no coordinates yet. Ctrl+Enter makes them from a SMILES. To draw "
                    "it, set MoloM or Avogadro as 3D editor under Settings > External programs."
                    .format(mol.filename))
            return
        self.notices.hide("open")
        why = ""
        try:
            if has_xyz:
                path = self._abs_xyz(mol)
            else:
                path, why = self._file_to_draw_in(mol)
            if not os.path.isfile(path):
                raise OSError("The file {} is not there any more.".format(path))
            self.trips.begin(mol, path, program, why)
        except Exception as e:
            self.notices.show("open", "'{}' could not be opened in {}. {}".format(
                mol.filename, roundtrip_mod.friendly_name(program), e))

    def _file_to_draw_in(self, mol):
        # type: (Molecule) -> tuple
        """(path, why it is empty) of an .xyz for a molecule without coordinates:
        made from its SMILES if it has one and that works, else an empty one."""
        why = ""
        if (mol.gen_smiles or mol.smiles or "").strip():
            if self._generate_one(mol, interactive=False):
                self.refresh()
                return self._abs_xyz(mol), ""
            self._refresh_row(mol)
            why = "No coordinates could be made from its SMILES: {}".format(
                " ".join((mol.gen_error or "").split()))
        folder = os.path.join(self.app.project.root(), "XYZ_INI")
        path, i = os.path.join(folder, mol.filename + ".xyz"), 2
        while os.path.exists(path):
            # Left behind by a molecule that was removed: not ours to empty.
            path, i = os.path.join(folder, "{}_{}.xyz".format(mol.filename, i)), i + 1
        roundtrip_mod.write_empty_xyz(path)
        return path, why

    def geometry_changed(self, mol, file_info=None):
        # type: (Molecule, Optional[dict]) -> None
        """A new geometry, charge or SMILES of `mol` came from outside the form.
        `file_info`: an editor has just written the file; its comment line is
        replaced, and this is what else belongs into it."""
        self._write_comment(mol, file_info)
        self.app.mark_dirty()
        self._refresh_row(mol)
        if self._focus_filename == mol.filename:
            self._populate_form_from(mol)
            self._update_preview(mol)
            self._refresh_lock_form_state()

    def ask_charge(self, mol):
        # type: (Molecule) -> bool
        """Ask for charge and multiplicity of one molecule. False if cancelled."""
        atoms = self._atoms_of(mol)
        (charge, mult), = charge_dialog.ask_charges(
            self, [{"name": mol.name or mol.filename, "atoms": atoms, "note": mol.comment,
                    "charge": None if mol.charge_unknown else mol.charge}],
            "Charge of {}".format(mol.filename),
            "Charge and multiplicity of the new geometry. The multiplicity follows the number "
            "of electrons until you type one.", later="Cancel")
        if charge is None:
            return False
        self._give_charges([(mol, atoms, charge, mult)])
        return True

    def _on_row_right_click(self, event):
        """Row context menu: edit / view the geometry, edit the 2D structure."""
        row = self.tree.identify_row(event.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        mol = self.app.project.molecule_by_filename(row) if row else None
        menu = self._row_menu(mol)
        # Defer grab_release to <Unmap> so the menu dismisses on click-away (on X11
        # releasing it right after tk_popup leaves it posted-but-ungrabbed).
        menu.bind("<Unmap>", lambda _e, m=menu: m.grab_release(), add="+")
        menu.tk_popup(event.x_root, event.y_root)

    def _row_menu(self, mol):
        # type: (Optional[Molecule]) -> tk.Menu
        menu = tk.Menu(self, tearoff=0)
        has_xyz = bool(mol and mol.generated and mol.xyz_path)
        free = mol is not None and not getattr(mol, "locked", False)
        program = self._geometry_editor()
        name = roundtrip_mod.friendly_name(program) if program else "a 3D editor"
        menu.add_command(label="{} geometry in {}".format("Edit" if has_xyz or not mol else "Draw",
                                                          name),
                         state=tk.NORMAL if free and program else tk.DISABLED,
                         command=lambda: self.open_geometry(mol))
        menu.add_command(label="View geometry only (3D)",
                         state=tk.NORMAL if has_xyz else tk.DISABLED,
                         command=lambda: self._view_geometry(mol))
        menu.add_separator()
        menu.add_command(label="Edit 2D structure (round-trip)...",
                         state=tk.NORMAL if mol is not None else tk.DISABLED,
                         command=self.on_edit_smiles_external)
        menu.add_separator()
        menu.add_command(label="Copy", accelerator="Ctrl+C", command=self.on_copy,
                         state=tk.NORMAL if mol is not None else tk.DISABLED)
        menu.add_command(label="Paste", accelerator="Ctrl+V", command=self.on_paste)
        return menu

    def _view_geometry(self, mol):
        # type: (Molecule) -> None
        """Open the molecule's .xyz in the configured 3D viewer (or the gateway path
        dialog / molden fallback). Nothing saved there comes back."""
        open_xyz_3d(self, self.app, mol.xyz_path)

    # -------------------------------------------------- SMILES round-trip (2D editor)

    def on_edit_smiles_external(self):
        """Launch an external 2D editor on the current structure, then read the edited
        SMILES back. Works on the selected molecule or the draft; SMILES-only (never
        touches the 3D geometry). With no SMILES yet, opens a blank canvas to draw one."""
        target = self._current_target()
        if target is None:
            messagebox.showinfo("No molecule", "Select a molecule (or start a draft) first.")
            return
        editor = self._resolve_structure_editor()
        if not editor:
            return
        smiles = (self.smiles_var.get() or "").strip()
        tmpdir = tempfile.mkdtemp(prefix="owb_smiles_")
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", target.filename or "structure") or "structure"
        molpath = os.path.join(tmpdir, stem + ".mol")
        try:
            roundtrip_mod.write_smiles_molfile(smiles, molpath)
        except ImportError:
            messagebox.showerror("RDKit needed",
                                 "Editing SMILES externally needs RDKit to build the 2D file.\n"
                                 "Install it:  pip install --user rdkit")
            return
        except ValueError as e:
            messagebox.showerror("Bad SMILES", str(e))
            return
        try:
            starting_mod.start(self.app, [editor, molpath], label=target.filename)
        except Exception as e:
            messagebox.showerror("Launch failed",
                                 "Could not launch the 2D editor:\n{}\n\n{}".format(editor, e))
            return
        launched_at = time.time()
        EditRoundtripDialog(
            self,
            title="Edit structure in the 2D editor",
            message=("Editing the structure of '{}'.\n\n"
                     "In the editor: draw/modify the structure, then Save (an MDL molfile / .mol "
                     "is ideal; ChemDraw's .cdxml is also read). Then click Import to read the "
                     "SMILES back.\n\nThis updates the SMILES only, not the 3D geometry.\n\n"
                     "Working file:\n{}".format(target.filename or "(draft)", molpath)),
            action_label="Import edited structure",
            on_action=lambda: self._import_edited_smiles(molpath, tmpdir, launched_at))

    def _resolve_structure_editor(self):
        # type: () -> Optional[str]
        """Path to the external 2D editor (the `editor_2d_path` slot): the configured one,
        else auto-detect ChemDraw, else ask (and remember). None if the user cancels."""
        p = extprog_mod.program_path("editor_2d_path")
        if p and (os.path.isfile(p) or _on_path(p)):
            return p
        for cand in _CHEMDRAW_CANDIDATES:
            if os.path.isfile(cand):
                config_mod.set_value("editor_2d_path", cand)
                self.app.set_status("Using 2D editor: {}".format(cand))
                return cand
        messagebox.showinfo(
            "Pick a 2D editor",
            "No 2D structure editor is set yet. Choose the executable of ChemDraw, Marvin, "
            "or another editor that can open an .mol file. It'll be remembered (Settings > "
            "External programs).")
        path = filedialog.askopenfilename(
            title="Locate the 2D structure editor executable",
            filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if not path:
            return None
        config_mod.set_value("editor_2d_path", path)
        return path

    def _import_edited_smiles(self, molpath, tmpdir, launched_at):
        # type: (str, str, float) -> bool
        """Read whatever the editor saved (the .mol we handed it, or a .cdxml/etc. it chose)
        back into a SMILES and, if changed, update the field after a confirm. Returns True
        to close the dialog."""
        src = roundtrip_mod.newest_structure_file(tmpdir, after=launched_at)
        if src is None:
            src = molpath if os.path.isfile(molpath) else None
        if src is None:
            messagebox.showwarning(
                "Nothing to import",
                "No saved structure file was found in\n{}\n\nMake sure you saved in the editor "
                "(an .mol molfile is safest).".format(tmpdir), parent=self)
            return False
        new_smiles = roundtrip_mod.read_structure_smiles(src)
        if not new_smiles:
            messagebox.showwarning(
                "Unreadable",
                "Couldn't read a structure from:\n{}\n\nIf it's a ChemDraw .cdxml, OpenBabel is "
                "needed to read it — try saving as an MDL molfile (.mol) instead.".format(
                    os.path.basename(src)), parent=self)
            return False
        old = (self.smiles_var.get() or "").strip()
        if new_smiles == old:
            self.app.set_status("Structure unchanged - SMILES kept.")
            return True
        if not messagebox.askyesno(
                "Update SMILES",
                "Replace the SMILES from the edited structure?\n\n"
                "Old:  {}\nNew:  {}".format(old or "(none)", new_smiles), parent=self):
            return False
        # Setting the var runs _on_field_change: updates the molecule/draft, redraws the
        # depiction, invalidates a generated geometry (-> pending), and (draft/fresh row)
        # re-fills charge/mult.
        target = self._current_target()
        before = coords_mod.smiles_charge_and_mult(old) if old else (None, None)
        follows = target is not None and (target.charge, target.multiplicity) == before
        note = ""
        after = coords_mod.smiles_charge_and_mult(new_smiles)
        with self._step("new structure of '{}'".format(target.filename if target else "")):
            self.smiles_var.set(new_smiles)
            if follows and after[0] is not None and after != before:
                # Charge and multiplicity were those of the old SMILES, not typed in.
                self.charge_var.set(str(after[0]))
                self.mult_var.set(str(after[1]))
                note = " Charge {}, multiplicity {}.".format(*after)
        self.app.set_status("Imported edited SMILES: {}.{}".format(new_smiles, note))
        return True

    def on_add_by_name(self):
        """Resolve a chemical name/identifier to a structure over the web and add it."""
        ResolveNameDialog(self, self.app, on_commit=self._add_resolved)

    def _add_resolved(self, res):
        # type: (resolve_mod.Resolution) -> None
        """Add a molecule from a successful Resolution, recording its provenance
        (source + date) in the comment so the structure's origin is auditable."""
        smiles = (res.smiles or "").strip()
        if not smiles:
            return
        fname = self._next_numeric_filename()
        charge, mult = coords_mod.smiles_charge_and_mult(smiles)
        mol = Molecule(
            name=(res.query or smiles).strip(), filename=fname, smiles=smiles,
            charge=charge if charge is not None else (res.charge or 0),
            multiplicity=mult if mult is not None else 1,
            comment=res.provenance())
        with self._step("new molecule '{}'".format(fname)):
            self.app.project.molecules.append(mol)
        self.app.mark_dirty()
        self.refresh()
        self.app.set_status("Added {} (resolved from '{}').".format(fname, res.query))

    # ---------------------------------------------------------- copy and paste

    def on_copy(self):
        """Ctrl+C: the selected molecules, with their coordinates, as text on the
        clipboard (core/rowcopy.py)."""
        chosen = set(self.tree.selection())
        mols = [m for m in self._sorted_molecules() if m.filename in chosen]
        if not mols:
            self.app.set_status("Select the molecules to copy first.")
            return
        self.flush_comments()
        items = []
        for m in mols:
            path, xyz = self._abs_xyz(m), None
            if m.generated and path and coords_mod.read_complete_xyz(path):
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    xyz = fh.read()
            items.append(rowcopy.molecule_item(m, xyz))
        self.clipboard_clear()
        self.clipboard_append(rowcopy.to_text("molecules", items))
        self.app.set_status("Copied {}. Ctrl+V pastes {} here or in another {} window.".format(
            _many(mols), "it" if len(mols) == 1 else "them", APP_NAME))

    def on_paste(self):
        """Ctrl+V: copied rows first (their text says what it is), then .xyz text,
        else the window for a SMILES list."""
        try:
            clip = self.clipboard_get()
        except tk.TclError:
            clip = ""
        try:
            rows, elsewhere = rowcopy.split(rowcopy.from_text(clip), "molecules")
        except ValueError as e:
            self.app.set_status(str(e))
            return
        if elsewhere:
            self.app.set_status(elsewhere)
        elif rows:
            self._paste_rows(rows)
        else:
            self._paste_text(clip)

    def _paste_rows(self, items):
        # type: (List[dict]) -> None
        """Copied molecules as new rows at the end, each with a file of its own.
        Not copied: the lock, and the calculations that belong to the originals."""
        project = self.app.project
        root = project.root()
        new, errors, unfinished = [], [], 0
        with self._step("pasting of {} molecules".format(len(items))) as step:
            for item in items:
                fname = rowcopy.copy_filename(str(item.get("filename") or ""),
                                              {m.filename for m in project.molecules})
                try:
                    mol = rowcopy.molecule_from(item, fname, {m.name for m in project.molecules})
                    if item.get("xyz"):
                        target = os.path.join(root, "XYZ_INI", fname + ".xyz")
                        self.app.history.file(target)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with open(target, "w", encoding="utf-8", newline="\n") as fh:
                            fh.write(item["xyz"])
                        mol.xyz_path = os.path.relpath(target, root).replace("\\", "/")
                        self._write_comment(mol)
                except (OSError, TypeError, ValueError) as e:
                    errors.append("{}: {}".format(item.get("filename"), e))
                    continue
                unfinished += not mol.generated
                project.molecules.append(mol)
                new.append(fname)
            step.label = "pasting of {}".format(_many(new))
        if new:
            self.app.mark_dirty()
            self.refresh()
            self.select_rows(new)
        say = "Pasted {}{}, without calculations.".format(
            "1 molecule as " if len(new) == 1 else "", _many(new))
        if unfinished:
            say += " {} without coordinates.".format(unfinished)
        self.app.set_status(say)
        self._report_errors("paste", errors, "could not be pasted")

    def _paste_text(self, clip):
        # type: (str) -> None
        """Text that somebody else put on the clipboard. If it is an XYZ file string
        (a bare atom-count line then coordinates), add it directly as an imported,
        coords-locked structure; SMILES autodetection would otherwise mistake the
        atom lines for one-atom SMILES. Otherwise open the paste-SMILES dialog."""
        usable = [(atoms, meta, comment) for (atoms, meta), comment in zip(
            coords_mod.parse_xyz_frames_text(clip), coords_mod.xyz_comments(clip)) if atoms]
        if usable:
            self._add_xyz_structures(usable)
            return
        PasteSmilesDialog(self, self.app, initial_text=clip, on_commit=self._add_pasted_molecules)

    def _add_xyz_structures(self, frames):
        # type: (list) -> None
        """Add XYZ frames (from a pasted file string) as imported, coords-locked
        molecules — same treatment as Import files, but the source is the clipboard.
        A single geometry adds one molecule; a multi-frame paste adds one per frame."""
        multi = len(frames) > 1
        found, errors = [], []
        for idx, (atoms, meta, comment) in enumerate(frames):
            if atoms:
                tail = " (frame {})".format(idx) if multi else ""
                found.append(_Found(atoms, meta, comment, stem=None,
                                    origin="pasted from clipboard" + tail,
                                    label="from the clipboard" + tail))
        species = self._charges_of(found)
        with self._step("pasting") as step:
            added, charges = self._add_structures(found, species, errors)
            step.label = "pasting of {}".format(_many(added))
        self._report_errors("paste", errors, "could not be pasted")
        if added:
            self.app.mark_dirty()
            self.refresh()
            self.select_rows(added[:1])
            self.app.set_status(
                "Added {} structure(s) from clipboard XYZ ({} atoms).{}".format(
                    len(added), len(frames[0][0]), charges))
        else:
            self.app.set_status("Clipboard XYZ had no usable atoms.")

    def _add_smiles_entries(self, entries):
        # type: (list) -> list
        """Append (smiles, name_or_None) pairs as new PENDING molecules (to be
        generated from SMILES). Filenames are the next zero-padded numeric (so
        paths stay free of whitespace/special characters SLURM/SUSE may choke on);
        the name column becomes the display name. Charge & multiplicity are
        auto-filled from each SMILES via RDKit. Returns the new filenames.
        Shared by the paste-SMILES dialog and SMILES-list file import."""
        added = []
        for smiles, name in entries:
            smiles = (smiles or "").strip()
            if not smiles:
                continue
            fname = self._next_numeric_filename()
            charge, mult = coords_mod.smiles_charge_and_mult(smiles)
            display_name = (name or "").strip() or smiles
            self.app.project.molecules.append(Molecule(
                name=display_name,
                filename=fname,
                smiles=smiles,
                charge=charge if charge is not None else 0,
                multiplicity=mult if mult is not None else 1,
                charge_unknown=charge is None,
            ))
            added.append(fname)
        return added

    def _add_pasted_molecules(self, entries):
        # type: (list) -> None
        """Add a list of (smiles, name_or_None) pairs as new molecules."""
        with self._step("pasting") as step:
            added = self._add_smiles_entries(entries)
            step.label = "pasting of {}".format(_many(added))
        if added:
            self.app.mark_dirty()
            self.refresh()
            preview = ", ".join(added[:5]) + (", ..." if len(added) > 5 else "")
            self.app.set_status("Pasted {} molecule(s): {}".format(len(added), preview))
        else:
            self.app.set_status("Paste produced no usable SMILES.")

    @staticmethod
    def _slug_from_name(name, max_len=24):
        # type: (Optional[str], int) -> str
        s = re.sub(r"[^A-Za-z0-9_.-]+", "_", (name or "").strip()).strip("_")
        return s[:max_len]


def _on_path(name):
    # type: (str) -> bool
    """True if `name` resolves to an executable on PATH (like `which`)."""
    import shutil
    try:
        return shutil.which(name) is not None
    except Exception:
        return False


# Common install locations of ChemDraw, tried when no 2D editor is configured yet.
# (Revvity/PerkinElmer/CambridgeSoft across recent versions.) The user can override
# via Settings > 2D structure editor.
_CHEMDRAW_CANDIDATES = [
    r"C:\Program Files\RevvitySignalsSoftware\ChemDrawApplications\ChemDraw\ChemDraw.exe",
    r"C:\Program Files (x86)\RevvitySignalsSoftware\ChemDrawApplications\ChemDraw\ChemDraw.exe",
    r"C:\Program Files\PerkinElmerInformatics\ChemOffice\ChemDraw\ChemDraw.exe",
    r"C:\Program Files (x86)\PerkinElmerInformatics\ChemOffice\ChemDraw\ChemDraw.exe",
    r"C:\Program Files\CambridgeSoft\ChemOffice\ChemDraw\ChemDraw.exe",
    r"C:\Program Files (x86)\CambridgeSoft\ChemOffice\ChemDraw\ChemDraw.exe",
]


class EditRoundtripDialog(tk.Toplevel):
    """Non-modal 'edit, then import' handshake for the 2D editor (ChemDraw ...).

    Shows instructions while the editor is open; the button runs `on_action`,
    which returns True when the window can close. The 3D round trip needs no
    window: see ui/geometry_trip.py."""

    def __init__(self, parent, title, message, action_label, on_action):
        super().__init__(parent)
        self.title(title)
        self._on_action = on_action
        ttk.Label(self, text=message, justify=tk.LEFT, wraplength=460).pack(
            side=tk.TOP, fill=tk.X, padx=16, pady=(14, 8))
        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(0, 12))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text=action_label, command=self._do).pack(side=tk.RIGHT, padx=4)
        self.bind("<Escape>", lambda e: self.destroy())
        fit_to_content(self)
        try:
            self.transient(parent.winfo_toplevel())
        except tk.TclError:
            pass
        self.lift()

    def _do(self):
        try:
            ok = self._on_action()
        except Exception as e:
            messagebox.showerror("Failed", str(e), parent=self)
            return
        if ok:
            self.destroy()


def open_in_molden(parent, xyz_path):
    # type: (tk.Misc, str) -> None
    """First-attempt launch of molden on the Lido gateway, displayed over the
    X-forwarded session. molden is a cluster *module*, so it isn't on PATH until
    loaded — we run it through a login shell that does `module load molden`.
    The molden module name can be overridden via the 'molden_module' config key.
    Linux/gateway only; on Windows there's no molden to launch."""
    if platform.system() == "Windows":
        messagebox.showinfo(
            "Gateway only",
            "molden runs on the Lido gateway (over X-forwarding), not on Windows. "
            "On your PC, open the .xyz with your local Avogadro instead.")
        return
    import shlex
    module = config_mod.get("molden_module", "molden") or "molden"
    # `bash -lc` sources the login profile so `module` is defined; load molden,
    # then exec it on the file. 2>/dev/null hides the module chatter.
    cmd = "module load {} 2>/dev/null; exec molden {}".format(
        shlex.quote(module), shlex.quote(xyz_path))
    try:
        subprocess.Popen(["bash", "-lc", cmd])
    except Exception as e:
        messagebox.showerror(
            "molden launch failed",
            "Could not start molden:\n{}\n\n"
            "Check it's available with `module avail molden`, and that you're in an "
            "X-forwarded session.".format(e))


def open_xyz_3d(parent, app, xyz_path, slot="viewer_3d_path"):
    """Open an .xyz read-only in an external program if it's present on THIS machine,
    otherwise the OpenXyzDialog (which offers molden on the gateway + hands you the
    path). `slot` selects which configured program: `viewer_3d_path` (default) for a
    single geometry, `traj_viewer_path` for a multi-frame optimisation trajectory
    (PyMOL by preference) — each falls back to the 3D viewer if unset. Shared by the
    Molecules / Calculations / Workflow tabs."""
    abs_xyz = xyz_path
    if not os.path.isabs(abs_xyz):
        abs_xyz = os.path.join(app.project.root(), abs_xyz)
    if not os.path.isfile(abs_xyz):
        messagebox.showerror("File missing", "File not found:\n{}".format(abs_xyz))
        return
    # Only launch directly if the program is on the machine the app *runs* on (on the
    # gateway it isn't — the local viewer is on the Windows PC, unreachable from a
    # cluster process), in which case the dialog hands you the path / offers molden.
    viewer = extprog_mod.program_path(slot)
    if viewer and (os.path.isfile(viewer) or _on_path(viewer)):
        try:
            starting_mod.start(app, [viewer, abs_xyz], env=molom_link.plain_env(),
                               label=os.path.basename(abs_xyz))
            app.set_status("Opened {} in the external viewer.".format(os.path.basename(abs_xyz)))
            return
        except Exception as e:
            messagebox.showerror("Launch failed",
                                 "Could not launch the viewer:\n{}\n\n{}".format(viewer, e))
            return
    OpenXyzDialog(parent, abs_xyz)


def define_geom_in_molom(parent, app, xyz_path, on_spec, slot="editor_3d_path"):
    """Launch MoloM to DEFINE a `%geom` block, and load its answer back.

    The other direction of the geometry round trip. `open_xyz_3d` hands a
    geometry out; this asks a question and waits for the reply, which arrives
    as JSON in `core.geomspec`'s own spec shape - see `core.molom_link` for
    why it goes through the environment rather than the command line.

    **POLLED, NOT BLOCKED.** Tk has one thread and one main loop, so waiting
    on the child would freeze the app for as long as somebody is thinking
    about their constraint. `after()` looks for the answer once a second and
    stops when the child exits; the user can carry on using OWB meanwhile,
    and the dialog simply fills in when the reply lands.
    """
    abs_xyz = xyz_path
    if not os.path.isabs(abs_xyz):
        abs_xyz = os.path.join(app.project.root(), abs_xyz)
    if not os.path.isfile(abs_xyz):
        messagebox.showerror("File missing",
                             "File not found:\n{}".format(abs_xyz))
        return
    program = extprog_mod.program_path(slot) or \
        extprog_mod.program_path("viewer_3d_path")
    if not (program and (os.path.isfile(program) or _on_path(program))):
        messagebox.showinfo(
            "MoloM not configured",
            "Set the 3D editor program in Settings to MoloM's launcher "
            "first.\n\nRun `molom --where` to find it.")
        return

    scratch = tempfile.mkdtemp(prefix="orca_wb_geomspec_")
    target = molom_link.request_path(scratch)
    try:
        child = starting_mod.start(app, [program, abs_xyz],
                                   env=molom_link.launch_env(target),
                                   label=os.path.basename(abs_xyz))
    except Exception as exc:
        messagebox.showerror("Launch failed",
                             "Could not launch:\n{}\n\n{}".format(program,
                                                                    exc))
        return
    app.set_status("MoloM opened - define the constraints there and press "
                   "'{}'.".format(molom_link.SEND_BUTTON_LABEL))

    def _poll():
        spec = molom_link.read_spec(target)
        if spec is not None:
            try:
                os.remove(target)
            except OSError:
                pass
            on_spec(spec)
            app.set_status("Geometry spec received from MoloM.")
            return
        if child.poll() is None:
            parent.after(1000, _poll)
            return
        # The child is gone and nothing arrived. Said once, here, rather than
        # on every poll - and it is not an error: closing MoloM without
        # sending anything is a perfectly ordinary way to change your mind.
        app.set_status("MoloM closed without sending a geometry spec.")

    parent.after(1000, _poll)

class OpenXyzDialog(tk.Toplevel):
    """Shown when no local Avogadro is available (the usual cluster case).

    The app runs on the gateway, so it can't launch the Avogadro on your PC.
    Instead we hand you the file's path: open it from MobaXterm's file browser
    (double-click there) and MobaXterm downloads it and opens it with your local
    Avogadro. A 'Copy path' button makes navigating MobaXterm's SFTP pane easy.
    """

    def __init__(self, parent, xyz_path):
        super().__init__(parent)
        self.title("Open structure")
        self.geometry("620x300")
        self._parent = parent
        self._xyz_path = xyz_path

        msg = ("Avogadro isn't available on the machine running Orcastrator, so the app "
               "can't open it for you (this is normal when running on the Lido gateway — "
               "your Avogadro is on your Windows PC).\n\n"
               "Options: open the path below from MobaXterm's file browser (it downloads the "
               "file and opens your local Avogadro), or try molden directly on the gateway "
               "(it displays over the X-forwarded session — needs `module load molden`).")
        ttk.Label(self, text=msg, justify=tk.LEFT, wraplength=580).pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(12, 6))

        path_frame = ttk.LabelFrame(self, text="File path on the cluster")
        path_frame.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        entry = ttk.Entry(path_frame)
        entry.insert(0, xyz_path)
        entry.configure(state="readonly")
        entry.pack(side=tk.TOP, fill=tk.X, padx=6, pady=6)

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Close", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Copy path", command=self._copy).pack(side=tk.RIGHT, padx=4)
        b_molden = ttk.Button(btns, text="Open in molden (gateway)", command=self._open_molden)
        b_molden.pack(side=tk.LEFT, padx=4)
        ttk.Button(btns, text="Avogadro is on THIS machine...",
                   command=self._set_local).pack(side=tk.LEFT, padx=4)
        tip(b_molden, "Open the file in molden on the gateway. This needs the molden module "
                      "and a remote desktop.")

        self.bind("<Escape>", lambda e: self.destroy())
        make_modal(self, parent)

    def _open_molden(self):
        open_in_molden(self, self._xyz_path)

    def _copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self._xyz_path)
        except tk.TclError:
            pass

    def _set_local(self):
        # For users who actually do have Avogadro where the app runs.
        dlg = AvogadroPathDialog(self)
        if dlg.result:
            self.destroy()
            try:
                starting_mod.start(None, [dlg.result, self._xyz_path],
                                   env=molom_link.plain_env())
            except Exception as e:
                messagebox.showerror("Launch failed", str(e))


class AvogadroPathDialog(tk.Toplevel):
    """Prompt for the Avogadro executable path and remember it in app config.
    self.result holds the chosen path (or None if cancelled)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.result = None  # type: Optional[str]
        self.title("Set Avogadro path")
        self.resizable(False, False)

        msg = ("Set this ONLY if Avogadro is installed on the same machine the app is "
               "running on. If you run Orcastrator on the Lido gateway via MobaXterm, your "
               "Avogadro is on your Windows PC and the app can't reach it from the cluster — "
               "use MobaXterm's file browser to open .xyz files instead (Cancel this).\n\n"
               "If you DO have Avogadro here (a local Windows run, or an Avogadro module on "
               "the cluster), enter its path/command. Remembered in ~/.orca_workbench.json. "
               "On Windows: full path to Avogadro2.exe. On Linux: 'avogadro'/'avogadro2' if "
               "it's on PATH.")
        ttk.Label(self, text=msg, wraplength=460, justify=tk.LEFT).pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(12, 6))

        row = ttk.Frame(self)
        row.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        ttk.Label(row, text="Avogadro path / command:").pack(side=tk.LEFT)
        self.var = tk.StringVar(value=config_mod.get("avogadro_path", "") or "")
        entry = ttk.Entry(row, textvariable=self.var, width=44)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 4))
        ttk.Button(row, text="Browse...", command=self._browse).pack(side=tk.LEFT)

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Save & open", command=self._ok).pack(side=tk.RIGHT, padx=4)

        entry.focus_set()
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self._cancel())
        make_modal(self, parent)
        self.wait_window()

    def _browse(self):
        path = filedialog.askopenfilename(title="Locate the Avogadro executable")
        if path:
            self.var.set(path)

    def _ok(self):
        path = extprog_mod.strip_path_quotes(self.var.get())
        if not path:
            messagebox.showinfo("Empty", "Enter a path or command, or Cancel.", parent=self)
            return
        if not (os.path.isfile(path) or _on_path(path)):
            if not messagebox.askyesno(
                "Not found",
                "'{}' isn't a file and isn't on your PATH. Save it anyway?".format(path),
                parent=self,
            ):
                return
        config_mod.set_value("avogadro_path", path)
        self.result = path
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class ConformerSelectDialog(tk.Toplevel):
    """Ask which structure(s) to import from a multi-record file (multi-conformer
    SDF, multi-molecule file, multi-frame xyz, ...).

    self.result is (spec, remember) or None if skipped. `spec` is the raw text
    the user entered (see _parse_index_spec for the accepted forms); `remember`
    re-applies it to the rest of the current import batch without prompting."""

    def __init__(self, parent, filename, n_structures):
        super().__init__(parent)
        self.result = None  # type: Optional[tuple]
        self._n = int(n_structures)
        self.title("Select structures")
        self.resizable(False, False)

        msg = ("'{}' contains {} structures (indices 0..{}).\n\n"
               "Which to import? You can pick one, several, or all:").format(
                   filename, self._n, self._n - 1)
        ttk.Label(self, text=msg, wraplength=440, justify=tk.LEFT).pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(12, 4))
        ttk.Label(self, text="Examples:   0      0,2,5      0-3      all      -1 (last)",
                  justify=tk.LEFT, foreground="#555555").pack(
            side=tk.TOP, fill=tk.X, padx=12, pady=(0, 6))

        row = ttk.Frame(self)
        row.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        ttk.Label(row, text="Structures:").pack(side=tk.LEFT)
        self.var = tk.StringVar(value="0")
        self.entry = ttk.Entry(row, textvariable=self.var, width=24)
        self.entry.pack(side=tk.LEFT, padx=(6, 0))

        self.remember_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="Remember this selection for the rest of this import",
                        variable=self.remember_var).pack(
            side=tk.TOP, anchor=tk.W, padx=12, pady=(4, 0))

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=10)
        ttk.Button(btns, text="Skip file", command=self._cancel).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Import", command=self._ok).pack(side=tk.RIGHT, padx=4)

        self.entry.focus_set()
        self.entry.select_range(0, tk.END)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self._cancel())
        make_modal(self, parent)
        self.wait_window()

    def _ok(self):
        spec = self.var.get().strip()
        chosen = coords_mod.parse_structure_selection(spec, self._n)
        if not chosen:
            messagebox.showinfo(
                "Nothing selected",
                "'{}' didn't resolve to any structure in 0..{}.\n"
                "Try e.g. 0, or 0,2,5, or 0-3, or all, or -1.".format(spec, self._n - 1),
                parent=self)
            return
        self.result = (spec, bool(self.remember_var.get()))
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class ResolveNameDialog(tk.Toplevel):
    """Resolve a chemical name / SMILES / InChI / CAS to a structure over the web
    (OPSIN + PubChem), preview the 2D depiction, and add it on confirm.

    The network call runs on a worker thread so the UI never freezes; the worker
    only stashes the result and the main thread picks it up via after() polling
    (no cross-thread Tk access). Degrades gracefully with no internet."""

    def __init__(self, parent, app, on_commit=None):
        tk.Toplevel.__init__(self, parent)
        self.app = app
        self._on_commit = on_commit
        self._cache = {}            # reused across lookups in this dialog
        self._result = None
        self._svc = None
        self._pending = False
        self._img = None            # keep a ref so the PhotoImage isn't GC'd
        self.title("Add molecule by name")

        top = ttk.Frame(self)
        top.pack(fill=tk.X, padx=10, pady=(10, 4))
        ttk.Label(top, text="Name / SMILES / InChI / CAS:").pack(side=tk.LEFT)
        self.query_var = tk.StringVar()
        ent = ttk.Entry(top, textvariable=self.query_var, width=40)
        ent.pack(side=tk.LEFT, padx=6)
        ent.bind("<Return>", lambda e: self._start_resolve())
        ttk.Button(top, text="Resolve", command=self._start_resolve).pack(side=tk.LEFT)
        ttk.Button(top, text="Test connection", command=self._test_services).pack(side=tk.LEFT, padx=(6, 0))

        self.status_var = tk.StringVar(value="Type an identifier and press Resolve.")
        ttk.Label(self, textvariable=self.status_var, foreground="#555").pack(anchor=tk.W, padx=10)

        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
        self.depict_label = ttk.Label(body)
        self.depict_label.pack(side=tk.LEFT, padx=(0, 10))
        det = ttk.Frame(body)
        det.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.detail_var = tk.StringVar(value="")
        ttk.Label(det, textvariable=self.detail_var, justify=tk.LEFT, wraplength=300).pack(anchor=tk.NW)
        self.sugg_frame = ttk.Frame(det)
        self.sugg_frame.pack(anchor=tk.NW, pady=4)
        # Fragment chooser, shown only for multi-component results (salts, complexes).
        self.frag_var = tk.StringVar(value="")
        self.frag_frame = ttk.Frame(det)
        self.frag_frame.pack(anchor=tk.NW, fill=tk.X, pady=2)

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=10, pady=(4, 10))
        self.add_btn = ttk.Button(btns, text="Add", command=self._commit, state=tk.DISABLED)
        self.add_btn.pack(side=tk.RIGHT)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=6)

        self.geometry("560x340")
        ent.focus_set()
        make_modal(self, parent)

    def _start_resolve(self):
        q = self.query_var.get().strip()
        if not q or self._pending:
            return
        self._result = None
        self.add_btn.config(state=tk.DISABLED)
        self._clear_suggestions()
        self._clear_fragments()
        self.detail_var.set("")
        self.depict_label.config(image="")
        self._img = None
        self.status_var.set("Resolving '{}' …".format(q))
        self._pending = True
        threading.Thread(target=self._worker, args=(q,), daemon=True).start()
        self.after(100, self._poll)

    def _worker(self, q):
        # No Tk calls here — only stash the result for the main thread to read.
        try:
            self._result = resolve_mod.resolve(q, cache=self._cache)
        except Exception as e:
            self._result = resolve_mod.Resolution(query=q, error="resolver error: {}".format(e))
        self._pending = False

    def _poll(self):
        if self._pending:
            self.after(100, self._poll)
            return
        if self.winfo_exists():
            self._show(self._result)

    def _show(self, res):
        if res is None:
            return
        self._clear_fragments()
        if not res.ok:
            self.status_var.set("No structure found.")
            self.detail_var.set(res.error or "could not resolve.")
            self._show_suggestions(res.candidates)
            fit_to_content(self)
            return
        self.status_var.set("Resolved via {}.".format(res.source or "?"))
        self._refresh_detail(res)
        self._render_fragments(res)
        self.add_btn.config(state=tk.NORMAL)
        # The chooser/suggestions are added after the async resolve, so grow the
        # dialog to fit them — otherwise they sit below the initial fixed size and
        # are hidden until the window is dragged larger.
        fit_to_content(self)

    def _refresh_detail(self, res):
        """(Re)draw the detail text + 2D depiction for the result's current
        SMILES — called on first show and whenever the fragment choice changes."""
        lines = ["SMILES:  {}".format(res.smiles),
                 "Formula: {}    charge {}".format(
                     res.formula or "?", res.charge if res.charge is not None else "?")]
        if res.note:
            lines.append("Note: " + res.note)
        lines.append(res.provenance())
        self.detail_var.set("\n".join(lines))
        img, _err = smiles_to_photoimage(res.smiles, size=(220, 200), master=self.depict_label)
        self._img = img
        self.depict_label.config(image=img if img else "")

    def _render_fragments(self, res):
        """When the structure had several components, offer a radio choice of
        which fragment to keep (default = the largest, matching res.smiles), plus
        'keep all'. Fragments containing a metal are flagged so a coordination
        complex isn't mistaken for a counter-ion to discard."""
        self._clear_fragments()
        frags = res.fragments or []
        if len(frags) <= 1:
            return
        ttk.Label(self.frag_frame, text="Multiple fragments — choose which to keep:",
                  foreground="#555").pack(anchor=tk.W)
        self.frag_var.set(res.smiles)   # default = largest (already in res.smiles)
        for f in frags:
            metal = " [metal]" if f.get("has_metal") else ""
            label = "{}  charge {}{}".format(f.get("formula") or f["smiles"],
                                             f.get("charge"), metal)
            ttk.Radiobutton(self.frag_frame, text=label, value=f["smiles"],
                            variable=self.frag_var,
                            command=lambda r=res: self._select_fragment(r)).pack(anchor=tk.W)
        ttk.Radiobutton(self.frag_frame, text="Keep ALL fragments (multi-component)",
                        value="__all__", variable=self.frag_var,
                        command=lambda r=res: self._select_fragment(r)).pack(anchor=tk.W)

    def _select_fragment(self, res):
        choice = self.frag_var.get()
        frags = res.fragments or []
        if choice == "__all__":
            res.smiles = ".".join(f["smiles"] for f in frags)
            res.charge = sum(int(f.get("charge") or 0) for f in frags)
            res.formula = None
            res.note = "kept ALL {} fragments (multi-component)".format(len(frags))
        else:
            f = next((f for f in frags if f["smiles"] == choice), None)
            if f is None:
                return
            res.smiles, res.formula, res.charge = f["smiles"], f.get("formula"), f.get("charge")
            if f is frags[0]:
                res.note = ("stripped {} extra fragment(s) (salt/solvent); kept the "
                            "largest".format(len(frags) - 1))
            else:
                res.note = ("kept the selected fragment; dropped the other {}"
                            .format(len(frags) - 1))
        self._refresh_detail(res)

    def _clear_fragments(self):
        for w in self.frag_frame.winfo_children():
            w.destroy()

    def _show_suggestions(self, names):
        self._clear_suggestions()
        if not names:
            return
        ttk.Label(self.sugg_frame, text="Did you mean:").pack(anchor=tk.W)
        row = ttk.Frame(self.sugg_frame)
        row.pack(anchor=tk.W)
        for n in names[:5]:
            ttk.Button(row, text=n, command=lambda nn=n: self._retry(nn)).pack(side=tk.LEFT, padx=2)

    def _test_services(self):
        """Probe OPSIN / PubChem / RDKit so the user can tell whether Add-by-name
        will work here (e.g. firewalled gateway). Threaded, like the resolve path."""
        if self._pending:
            return
        self._svc = None
        self._clear_suggestions()
        self._clear_fragments()
        self.add_btn.config(state=tk.DISABLED)
        self.status_var.set("Testing OPSIN / PubChem reachability …")
        self._pending = True
        threading.Thread(target=self._svc_worker, daemon=True).start()
        self.after(100, self._svc_poll)

    def _svc_worker(self):
        try:
            self._svc = resolve_mod.check_services()
        except Exception as e:
            self._svc = [("connectivity", False, str(e))]
        self._pending = False

    def _svc_poll(self):
        if self._pending:
            self.after(100, self._svc_poll)
            return
        if not self.winfo_exists():
            return
        rows = self._svc or []
        allok = all(ok for _, ok, _ in rows)
        self.status_var.set("Connectivity OK - Add by name will work here." if allok
                            else "Some services unreachable - Add by name may not work here.")
        self.detail_var.set("\n".join(
            "{} {}  ({})".format("OK  " if ok else "FAIL", label, detail)
            for label, ok, detail in rows))
        fit_to_content(self)

    def _retry(self, name):
        self.query_var.set(name)
        self._start_resolve()

    def _clear_suggestions(self):
        for w in self.sugg_frame.winfo_children():
            w.destroy()

    def _commit(self):
        if self._result and self._result.ok and self._on_commit:
            self._on_commit(self._result)
        self.destroy()


class PasteSmilesDialog(tk.Toplevel):
    """Modal dialog: edit a paste of SMILES, preview parsed rows, commit on OK.

    The text area is pre-populated from the clipboard. Re-parse happens whenever
    you click the Preview button or change the text and tab out. Charge & mult
    are computed from each SMILES via RDKit when available.
    """

    def __init__(self, parent, app, initial_text="", on_commit=None):
        super().__init__(parent)
        self.title("Paste SMILES")
        self.geometry("780x540")
        self.app = app
        self._on_commit = on_commit

        intro = ("Paste SMILES below. Accepts: dot-separated single line (ChemDraw multi-mol "
                 "copy), one SMILES per line, or two columns of SMILES + name in either order "
                 "(whitespace/comma/tab/semicolon delimited). Lines starting with '#' are skipped.")
        ttk.Label(self, text=intro, wraplength=740, justify=tk.LEFT, foreground="#444").pack(
            side=tk.TOP, fill=tk.X, padx=8, pady=(8, 4))

        text_frame = ttk.LabelFrame(self, text="Clipboard contents (editable)")
        text_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.text = tk.Text(text_frame, wrap="word", height=8, font=("Courier", 10), undo=True)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ts = ttk.Scrollbar(text_frame, orient=tk.VERTICAL, command=self.text.yview)
        ts.pack(side=tk.RIGHT, fill=tk.Y)
        self.text.configure(yscrollcommand=ts.set)
        install_text_shortcuts(self.text)
        self.text.insert("1.0", initial_text or "")

        mid = ttk.Frame(self)
        mid.pack(side=tk.TOP, fill=tk.X, padx=8, pady=4)
        ttk.Button(mid, text="Preview / re-parse", command=self.on_preview).pack(side=tk.LEFT)
        self.summary_var = tk.StringVar(value="")
        ttk.Label(mid, textvariable=self.summary_var, foreground="#444").pack(side=tk.LEFT, padx=10)

        prev_frame = ttk.LabelFrame(self, text="Parsed rows (will be added on OK)")
        prev_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=4)
        columns = ("smiles", "name", "valid", "charge", "mult")
        self.preview_tree = ttk.Treeview(prev_frame, columns=columns, show="headings", height=8)
        for col, label, width in [
            ("smiles", "SMILES", 320),
            ("name", "Name", 150),
            ("valid", "Valid?", 60),
            ("charge", "Q", 40),
            ("mult", "M", 40),
        ]:
            self.preview_tree.heading(col, text=label)
            self.preview_tree.column(col, width=width, anchor=tk.W)
        self.preview_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        psb = ttk.Scrollbar(prev_frame, orient=tk.VERTICAL, command=self.preview_tree.yview)
        psb.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview_tree.configure(yscrollcommand=psb.set)

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        self.ok_btn = ttk.Button(btns, text="Add to project", command=self.on_ok)
        self.ok_btn.pack(side=tk.RIGHT, padx=4)

        self._entries = []  # type: list
        self.on_preview()
        make_modal(self, parent)

    def on_preview(self):
        text = self.text.get("1.0", tk.END)
        entries = coords_mod.parse_smiles_list(text)
        self._entries = entries
        self.preview_tree.delete(*self.preview_tree.get_children())
        n_valid = 0
        for i, (s, n) in enumerate(entries):
            valid = coords_mod.smiles_is_valid(s)
            if valid:
                n_valid += 1
                ch, mu = coords_mod.smiles_charge_and_mult(s)
            else:
                ch, mu = (None, None)
            self.preview_tree.insert("", tk.END, iid=str(i), values=(
                s, n or "", "yes" if valid else "?",
                "" if ch is None else ch, "" if mu is None else mu,
            ))
        if entries:
            self.summary_var.set(
                "{} row(s), {} parse as valid SMILES via RDKit.".format(len(entries), n_valid)
            )
        else:
            self.summary_var.set("No rows parsed.")

    def on_ok(self):
        if not self._entries:
            self.destroy()
            return
        if self._on_commit is not None:
            self._on_commit(self._entries)
        self.destroy()
