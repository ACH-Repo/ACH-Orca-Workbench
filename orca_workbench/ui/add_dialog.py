"""The window behind "Add..." and "Derive..." on the Calculations tab: several
molecules (or finished calculations) times several recipes, in one go.

Made so that it costs an expert one key: the molecules are preselected, the last
choice is remembered, and Enter adds. What would be added is listed row by row
(core/batch_add.py), so there is nothing to confirm afterwards.
"""

import tkinter as tk
from tkinter import ttk

from orca_workbench.core import batch_add
from orca_workbench.core import config as config_mod
from orca_workbench.ui.modal import make_modal
from orca_workbench.ui.shortcuts import install_tree_shift_select
from orca_workbench.ui.tooltip import tip

NO_FOLLOW_UP = "(nothing)"
SAME = "(as before)"        # the category when the calculations it starts from differ
ANY_KIND = "all kinds"


class PickList(ttk.Frame):
    """A searchable list in which one or several rows are chosen, with the usual
    clicks and keys. `rows`: [(id, values, kind)]."""

    def __init__(self, parent, columns, rows, on_change, height=9, kinds=False, one=False):
        super().__init__(parent)
        self._rows, self._on_change, self._one = rows, on_change, one
        bar = ttk.Frame(self)
        bar.pack(side=tk.TOP, fill=tk.X, pady=(0, 2))
        self.kind = tk.StringVar(value=ANY_KIND)
        if kinds:
            names = sorted({r[2] for r in rows})
            cb = ttk.Combobox(bar, textvariable=self.kind, values=[ANY_KIND] + names,
                              state="readonly", width=10)
            cb.pack(side=tk.LEFT, padx=(0, 4))
            cb.bind("<<ComboboxSelected>>", lambda e: self._fill())
        ttk.Label(bar, text="Search:").pack(side=tk.LEFT)
        self.text = tk.StringVar()
        self.search = ttk.Entry(bar, textvariable=self.text, width=16)
        self.search.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))
        self.text.trace_add("write", lambda *_: self._fill())
        self.search.bind("<Down>", self._to_list)
        if not one:
            ttk.Button(bar, text="All", width=5, command=self.all).pack(side=tk.LEFT, padx=(4, 0))
        body = ttk.Frame(self)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(body, columns=[c[0] for c in columns], show="headings",
                                 selectmode="extended", height=height)
        for name, width in columns:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor=tk.W, stretch=name == columns[-1][0])
        sb = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        for seq in ("<Control-a>", "<Control-Lock-A>"):
            self.tree.bind(seq, lambda e: self.all())
        install_tree_shift_select(self.tree)
        self._fill()
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_change())

    def _fill(self):
        """Show the rows that fit the search. What is chosen stays chosen while it is
        shown; a search in the recipes chooses its first hit."""
        chosen, words = self.chosen(), self.text.get().lower().split()
        self.tree.delete(*self.tree.get_children(""))
        for rid, values, kind in self._rows:
            text = " ".join(str(v) for v in values).lower()
            if all(w in text for w in words) and self.kind.get() in (ANY_KIND, kind):
                self.tree.insert("", tk.END, iid=rid, values=values)
        left = [r for r in chosen if self.tree.exists(r)]
        if not left and self._one and (words or self.kind.get() != ANY_KIND):
            left = self.tree.get_children("")[:1]
        self.choose(left)
        self._on_change()

    def _to_list(self, _event=None):
        rows = self.chosen() or self.tree.get_children("")[:1]
        if rows:
            self.choose(rows)
            self.tree.focus(rows[0])
            self.tree.focus_set()
        return "break"

    def choose(self, ids):
        ids = [i for i in ids if self.tree.exists(i)]
        self.tree.selection_set(ids)
        if ids:
            self.tree.see(ids[0])

    def chosen(self):
        have = set(self.tree.selection())
        return [r for r in self.tree.get_children("") if r in have]

    def all(self):
        self.tree.selection_set(self.tree.get_children(""))
        return "break"


class AddDialog(tk.Toplevel):
    """`parents` empty: new calculations for `molecules`, `preselected` of them
    chosen. Otherwise: calculations that start from the geometry of `parents`.

    on_add(entries, constraints_next) gets the plan when the user confirms.
    state_of(calc) is the text in the State column for a calculation."""

    def __init__(self, parent, app, on_add, preselected=(), parents=(), state_of=None):
        super().__init__(parent)
        self._app, self._on_add, self._parents = app, on_add, list(parents)
        self._state_of = state_of or (lambda c: "")
        self._molecules = {m.filename: m for m in app.project.molecules}
        self._recipes = {r.name: r for r in app.recipes}
        self._choice, self._entries, self._waiting = {}, [], None
        self._memory = "derive_calculations" if parents else "add_calculations"
        last = config_mod.get(self._memory) or {}
        self.title("Derive calculations" if parents else "Add calculations")

        btns = ttk.Frame(self)
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(6, 10))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        self._add_button = ttk.Button(btns, text="Add", command=self.add)
        self._add_button.pack(side=tk.RIGHT, padx=4)
        ttk.Label(btns, text="Enter adds, Escape closes. Ctrl+click and Shift+click choose "
                  "several.", style="Muted.TLabel").pack(side=tk.LEFT)

        self._build_lists(last, preselected)
        self._build_options(last)
        self._build_preview()

        self.bind("<Return>", self._on_return)
        self.bind("<Escape>", lambda e: self.destroy())
        self._replan()
        self._recipe_list.search.focus_set()
        make_modal(self, parent)

    # ---- what

    def _build_lists(self, last, preselected):
        top = ttk.Frame(self)
        top.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12, pady=(10, 4))
        for c in (0, 1):
            top.columnconfigure(c, weight=1, uniform="half")
        top.rowconfigure(0, weight=1)
        left = ttk.LabelFrame(top, text="Start from" if self._parents else "Molecules")
        right = ttk.LabelFrame(top, text="Recipes")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        if self._parents:
            kinds = [getattr(self._recipes.get(c.recipe_name), "calctype", None) or "?"
                     for c in self._parents]
            rows = [(c.id, (k, c.molecule_filename, c.category, self._state_of(c)), k)
                    for c, k in zip(self._parents, kinds)]
            columns = (("Type", 60), ("Molecule", 150), ("Category", 80), ("State", 190))
            preselected = [c.id for c in self._parents]
        else:
            rows = [(m.filename, (m.filename, m.name if m.name != m.filename else "",
                                  m.comment or ""), "") for m in self._app.project.molecules]
            columns = (("Molecule", 200), ("Name", 120), ("Comment", 150))
        self._start_list = PickList(left, columns, rows, self._changed)
        self._start_list.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self._start_list.choose(preselected)
        rows = [(r.name, (r.calctype or "?", r.name), r.calctype or "?")
                for r in self._app.recipes]
        self._recipe_list = PickList(right, (("Type", 60), ("Recipe", 400)), rows, self._changed,
                                     kinds=True, one=True)
        self._recipe_list.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self._recipe_list.choose(last.get("recipes") or [])

    # ---- how

    def _build_options(self, last):
        f = ttk.Frame(self)
        f.pack(side=tk.TOP, fill=tk.X, padx=12, pady=4)
        f.columnconfigure(5, weight=1)
        self.orbitals = tk.BooleanVar(value=bool(last.get("orbitals")))
        self.follow_orbitals = tk.BooleanVar(value=bool(last.get("follow_orbitals")))
        self.constraints = tk.BooleanVar(value=bool(last.get("constraints")))
        used = sorted({c.category for c in self._app.project.planned_calcs} | {"gen"})
        if self._parents:
            cats = {c.category for c in self._parents}
            category = cats.pop() if len(cats) == 1 else SAME
            used = [SAME] + used if category == SAME else used
        else:
            category = last.get("category") or "gen"
        self.category = tk.StringVar(value=category)
        ttk.Label(f, text="Category:").grid(row=0, column=0, sticky=tk.W)
        cb = ttk.Combobox(f, textvariable=self.category, values=used, width=14)
        cb.grid(row=0, column=1, sticky=tk.W, padx=(4, 16), pady=2)
        tip(cb, "A folder level below the molecule, to keep groups of calculations apart.")
        self.category.trace_add("write", lambda *_: self._changed())
        if self._parents:
            b = ttk.Checkbutton(f, text="start from their orbitals too (MOREAD)",
                                variable=self.orbitals, command=self._changed)
            b.grid(row=0, column=2, columnspan=3, sticky=tk.W)
            tip(b, "Converges much faster. The recipe must use the same basis set as the "
                   "calculation it starts from.")
        ttk.Label(f, text="After each OPT:").grid(row=1, column=0, sticky=tk.W)
        names = [r.name for r in sorted(
            self._app.recipes, key=lambda r: ((r.calctype or "").upper() != "FREQ",
                                              batch_add.is_opt(r)))]
        self.follow_up = tk.StringVar(value=last.get("follow_up") if last.get("follow_up") in names
                                      else NO_FOLLOW_UP)
        self._follow = ttk.Combobox(f, textvariable=self.follow_up, state="readonly", width=44,
                                    values=[NO_FOLLOW_UP] + names)
        self._follow.grid(row=1, column=1, columnspan=2, sticky=tk.W, padx=(4, 12), pady=2)
        self._follow.bind("<<ComboboxSelected>>", lambda e: self._changed())
        tip(self._follow, "A second calculation that starts from the optimised geometry, "
                          "usually a FREQ.")
        self._follow_orb = ttk.Checkbutton(f, text="from its orbitals (MOREAD)",
                                           variable=self.follow_orbitals, command=self._changed)
        self._follow_orb.grid(row=1, column=3, sticky=tk.W, padx=(0, 12))
        self._next = ttk.Checkbutton(f, text="then set constraints or a scan",
                                     variable=self.constraints)
        self._next.grid(row=1, column=4, sticky=tk.W)
        tip(self._next, "Opens the constraints window for the new optimisations, all at once.")

    # ---- the result

    def _build_preview(self):
        self._summary = tk.StringVar()
        ttk.Label(self, textvariable=self._summary).pack(side=tk.TOP, anchor=tk.W, padx=12,
                                                         pady=(6, 2))
        body = ttk.Frame(self)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=12)
        columns = (("add", "", 40), ("molecule", "Molecule", 180), ("type", "Type", 60),
                   ("recipe", "Recipe", 240), ("category", "Category", 90),
                   ("geometry", "Starts from", 150), ("note", "", 230))
        self.preview = ttk.Treeview(body, columns=[c[0] for c in columns], show="headings",
                                    height=8, selectmode="extended")
        for name, text, width in columns:
            self.preview.heading(name, text=text)
            self.preview.column(name, width=width, anchor=tk.W, stretch=name in ("recipe", "note"))
        sb = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.preview.yview)
        self.preview.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.preview.bind("<Button-1>", self._click_preview)
        self.preview.bind("<space>", lambda e: self._toggle(self.preview.selection()))
        tip(self.preview, "Click [x], or press Space, to leave a row out or to take it in.")

    def _changed(self):
        if self._waiting is None:
            self._waiting = self.after_idle(self._replan)

    def _replan(self):
        self._waiting = None
        if not hasattr(self, "preview"):
            return
        recipes = [self._recipes[n] for n in self._recipe_list.chosen()]
        picked = self._start_list.chosen()
        if self._parents:
            starts = [(self._molecules.get(c.molecule_filename), c)
                      for c in self._parents if c.id in picked]
            starts = [s for s in starts if s[0] is not None]
        else:
            starts = [(self._molecules[n], None) for n in picked]
        has_opt = any(batch_add.is_opt(r) for r in recipes)
        follow = self._recipes.get(self.follow_up.get()) if has_opt else None
        category = self.category.get().strip()
        self._entries = batch_add.plan(
            self._app.project, self._recipes.get, starts, recipes,
            category=None if category in ("", SAME) else category, follow_up=follow,
            orbitals=self.orbitals.get(), follow_orbitals=self.follow_orbitals.get(),
            choice=self._choice)
        self._follow.configure(state="readonly" if has_opt else "disabled")
        self._follow_orb.configure(state="normal" if follow is not None else "disabled")
        self._next.configure(state="normal" if has_opt else "disabled")
        self._show(starts, recipes)

    def _show(self, starts, recipes):
        keep = set(self.preview.selection())
        self.preview.delete(*self.preview.get_children(""))
        for i, e in enumerate(self._entries):
            p = e.parent
            origin = "molecule" if p is None else "{} above".format(p.recipe.calctype) \
                if isinstance(p, batch_add.Entry) else self._origin(p)
            if not e.possible:
                origin, note = "", "its OPT is not added"
            elif e.existing is not None:
                note = "exists already{}".format(", so in a category of its own" if e.wanted else
                                                 ": " + self._state_of(e.existing))
            else:
                note = ""
            self.preview.insert("", tk.END, iid=str(i), values=(
                "[x]" if e.wanted else "[ ]", e.molecule.filename, e.recipe.calctype or "?",
                e.recipe.name, e.category, origin, note))
        self.preview.selection_set([i for i in keep if self.preview.exists(i)])
        n = sum(1 for e in self._entries if e.wanted)
        out = sum(1 for e in self._entries if e.existing is not None and not e.wanted)
        if not starts or not recipes:
            text = "Choose {}.".format(" and ".join(
                w for w, missing in (("calculations to start from" if self._parents
                                      else "molecules", not starts), ("a recipe", not recipes))
                if missing))
        else:
            text = "Adds {}.".format(batch_add.count(self._entries))
            if out:
                text += " {} already and {} left out.".format(
                    "1 exists" if out == 1 else "{} exist".format(out), "is" if out == 1 else "are")
        waiting = sum(1 for _m, c in starts if c is not None and
                      not self._state_of(c).startswith("done"))
        if waiting:
            text += " {} of the {} to start from {} not finished: what follows waits for {}.".format(
                waiting, len(starts), "has" if waiting == 1 else "have",
                "it" if waiting == 1 else "them")
        self._summary.set(text)
        self._add_button.configure(text="Add {}".format(n) if n else "Add",
                                   state="normal" if n else "disabled")

    def _origin(self, calc):
        kind = getattr(self._recipes.get(calc.recipe_name), "calctype", None) or "?"
        return "{} ({})".format(kind, calc.category)

    def _click_preview(self, event):
        if self.preview.identify_column(event.x) == "#1":
            row = self.preview.identify_row(event.y)
            if row:
                chosen = self.preview.selection()
                self._toggle(chosen if row in chosen else (row,))
                return "break"
        return None

    def _toggle(self, rows):
        entries = [self._entries[int(r)] for r in rows]
        entries = [e for e in entries if e.possible]
        if entries:
            wanted = not entries[0].wanted
            for e in entries:
                self._choice[e.key] = wanted
            self._replan()
        return "break"

    # ---- done

    def _on_return(self, event):
        if isinstance(event.widget, (ttk.Button, tk.Button)):
            event.widget.invoke()
        else:
            self.add()
        return "break"

    def add(self):
        if self._waiting is not None:
            self.after_cancel(self._waiting)
        self._replan()
        if not any(e.wanted for e in self._entries):
            return
        memory = {"recipes": self._recipe_list.chosen(), "orbitals": self.orbitals.get(),
                  "follow_up": self.follow_up.get(), "follow_orbitals": self.follow_orbitals.get(),
                  "constraints": self.constraints.get()}
        if not self._parents:
            memory["category"] = self.category.get().strip() or "gen"
        config_mod.set_value(self._memory, memory)
        constraints = self.constraints.get() and self._next.instate(["!disabled"])
        self.destroy()
        self._on_add(self._entries, constraints)
